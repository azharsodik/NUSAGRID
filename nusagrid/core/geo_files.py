"""Berkas geografis: membaca KML, KMZ, dan GeoJSON menjadi daftar `GeoFeature`, dan menulis KML.

Tanpa Qt dan tanpa pandapower. Koordinat hasil baca berupa (lat, lon) derajat tanpa ketinggian dan belum
dibulatkan; pemakai yang menyimpannya melewatkannya ke `geo.normalize_geo`.

Penulis KML (`to_kml`, `export_kml`) memakai fitur yang sama dengan ekspor GeoJSON (`excel_io.to_geojson`), jadi
titik, rute, dan label hasil studinya sama.
"""
from __future__ import annotations

import json
import math
import os
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from xml.parsers import expat

from ..fmt import fm
from ..tokens import LIGHT

MAX_BYTES = 50 * 1024 * 1024

_TOO_BIG = "Berkas lebih besar dari 50 MB."
_KMZ_COMPRESSION = "Berkas KMZ memakai kompresi yang tidak didukung. Simpan ulang dengan kompresi biasa (Deflate)."
_NOT_GEOJSON = "Berkas JSON ini bukan GeoJSON."
_GEOJSON_NAME_KEYS = ("nama", "name", "Name", "kode", "id")
# tipe GeoJSON -> (jenis fitur, apakah berisi banyak bagian)
_GEOJSON_PARTS = {"Point": ("point", False), "MultiPoint": ("point", True),
                  "LineString": ("line", False), "MultiLineString": ("line", True)}
_GEOJSON_SKIPPED = ("Polygon", "MultiPolygon", "GeometryCollection")
_KML_SKIPPED = ("Polygon", "LinearRing", "Model", "Track", "MultiTrack")


@dataclass(frozen=True)
class GeoFeature:
    kind: str       # "point" atau "line"
    name: str       # "" bila tidak ada nama
    props: dict     # {nama: teks}
    coords: tuple   # ((lat, lon), ...): satu pasangan untuk point, paling sedikit dua untuk line


class GeoFileError(Exception):
    """Berkas ditolak; pesannya siap ditampilkan."""


class _Reader:
    """Penampung fitur dan peringatan selama satu berkas dibaca."""

    def __init__(self):
        self.features: list = []
        self._warnings: list = []
        self._skipped: dict = {}   # jenis geometri -> jumlah

    def skip(self, kind: str) -> None:
        self._skipped[kind] = self._skipped.get(kind, 0) + 1

    def add(self, kind: str, name: str, props: dict, pairs) -> None:
        """`pairs` berisi (bujur, lintang) mentah; None bila bentuknya sudah tidak sah."""
        coords = _latlon(pairs)
        if coords is None or (len(coords) != 1 if kind == "point" else len(coords) < 2):
            self._warnings.append(f"{name or '(tanpa nama)'}: koordinat tidak sah, dilewati.")
            return
        self.features.append(GeoFeature(kind, name, dict(props), coords))

    def result(self) -> tuple:
        return self.features, self._warnings + [f"{n} {k} dilewati." for k, n in self._skipped.items()]


def _latlon(pairs):
    """(bujur, lintang) -> tuple (lat, lon); None bila ada pasangan yang di luar jangkauan."""
    if pairs is None:
        return None
    out = []
    for lon, lat in pairs:
        # NaN dan tak hingga ikut tertolak oleh perbandingan ini
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return None
        out.append((float(lat), float(lon)))
    return tuple(out)


def read_geo_file(path: str) -> tuple[list[GeoFeature], list[str]]:
    """Baca .kml, .kmz, .geojson, atau .json -> (fitur, peringatan). Galat berkas: `GeoFileError`."""
    ext = os.path.splitext(path)[1].lower()
    read = {".kml": _read_kml, ".kmz": _read_kmz, ".geojson": _read_geojson, ".json": _read_geojson}.get(ext)
    if read is None:
        raise GeoFileError("Jenis berkas tidak didukung. Pilih .kml, .kmz, atau .geojson.")
    out = _Reader()
    try:
        read(path, out)
    except OSError as e:
        raise GeoFileError(f"Berkas tidak dapat dibuka: {e}") from e
    return out.result()


def _file_bytes(path: str) -> bytes:
    if os.path.getsize(path) > MAX_BYTES:
        raise GeoFileError(_TOO_BIG)
    with open(path, "rb") as f:
        return f.read()


# ---------------------------------------------------------------- KML / KMZ

def _read_kml(path: str, out: _Reader) -> None:
    _parse_kml(_file_bytes(path), out)


def _read_kmz(path: str, out: _Reader) -> None:
    try:
        with zipfile.ZipFile(path) as z:
            kmls = [i for i in z.infolist() if _is_kml_entry(i)]
            if len(kmls) != 1:
                raise GeoFileError("Berkas KMZ harus berisi tepat satu berkas KML.")
            info = kmls[0]
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise GeoFileError(_KMZ_COMPRESSION)
            if info.file_size > MAX_BYTES:
                raise GeoFileError(_TOO_BIG)
            # ukuran di header bisa palsu: baca paling banyak MAX_BYTES + 1 byte, jangan ekstrak seluruhnya
            with z.open(info) as f:
                data = f.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise GeoFileError(_TOO_BIG)
    except (GeoFileError, OSError):
        raise
    except Exception as e:  # arsip rusak, bersandi, atau kompresi tidak dikenal
        raise GeoFileError(f"Berkas KMZ tidak dapat dibaca: {e}") from e
    _parse_kml(data, out)


def _is_kml_entry(info) -> bool:
    """Berkas .kml di dalam KMZ, tanpa berkas bayangan macOS (`__MACOSX/`, `._*`)."""
    name = info.filename
    return (not info.is_dir() and name.lower().endswith(".kml") and not name.startswith("__MACOSX/")
            and not name.rsplit("/", 1)[-1].startswith("._"))


def _local(tag) -> str:
    """Nama tag tanpa namespace."""
    return tag.rsplit("}", 1)[-1]


def _child_text(el, name: str) -> str:
    for c in el:
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


class _RootReached(Exception):
    """Elemen akar tercapai: DOCTYPE hanya boleh ada sebelumnya, jadi pemeriksaan selesai."""


def _reject_doctype(data: bytes) -> None:
    """Tolak DOCTYPE (serangan entitas XML; <!ENTITY hanya sah di dalamnya).

    Dikenali oleh pengurai XML sendiri, jadi pengodean, komentar, dan CDATA ditangani dengan benar. Handler
    dipanggil sebelum isi DOCTYPE diproses, sehingga belum ada entitas yang dideklarasikan.
    """
    def doctype(*_):
        raise GeoFileError("Berkas KML memuat deklarasi DOCTYPE yang tidak didukung.")

    def root(*_):
        raise _RootReached

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = doctype
    parser.StartElementHandler = root
    try:
        parser.Parse(data, True)
    except _RootReached:
        pass


def _parse_kml(data: bytes, out: _Reader) -> None:
    try:
        _reject_doctype(data)
        root = ET.fromstring(data)
    # ValueError/LookupError: pengodean tak didukung
    except (expat.ExpatError, ET.ParseError, ValueError, LookupError) as e:
        raise GeoFileError(f"Berkas KML tidak dapat dibaca: {e}") from e
    for pm in root.iter():
        if _local(pm.tag) != "Placemark":
            continue
        name, props = _child_text(pm, "name"), _extended_data(pm)
        for child in pm:
            _kml_geometry(child, name, props, out)


def _extended_data(pm) -> dict:
    props: dict = {}
    for ext in pm:
        if _local(ext.tag) != "ExtendedData":
            continue
        for el in ext.iter():
            kind, key = _local(el.tag), el.get("name")
            if key is None:
                continue
            if kind == "Data":
                props[key] = _child_text(el, "value")
            elif kind == "SimpleData":
                props[key] = (el.text or "").strip()
    return props


def _kml_geometry(el, name: str, props: dict, out: _Reader) -> None:
    """Satu anak Placemark; elemen yang bukan geometri diabaikan."""
    stack = [el]  # tumpukan sendiri, bukan rekursi: MultiGeometry bisa bersarang sangat dalam
    while stack:
        el = stack.pop()
        kind = _local(el.tag)
        if kind == "MultiGeometry":
            stack.extend(reversed(el))  # urutan dokumen dipertahankan
        elif kind in ("Point", "LineString"):
            out.add("point" if kind == "Point" else "line", name, props,
                    _kml_pairs(_child_text(el, "coordinates")))
        elif kind in _KML_SKIPPED:
            out.skip(kind)


def _kml_pairs(text: str):
    """"lon,lat[,alt] lon,lat[,alt] ..." -> [(lon, lat)]; None bila ada yang bukan angka."""
    pairs = []
    for token in text.split():
        parts = token.split(",")
        try:
            pairs.append((float(parts[0]), float(parts[1])))
        except (IndexError, ValueError):
            return None
    return pairs


# ---------------------------------------------------------------- GeoJSON

def _read_geojson(path: str, out: _Reader) -> None:
    try:
        _parse_geojson(_file_bytes(path), out)
    # ValueError mencakup JSON dan UTF-8 rusak; RecursionError: sarang terlalu dalam, saat membaca atau menulis ulang
    except (ValueError, RecursionError) as e:
        raise GeoFileError(f"Berkas GeoJSON tidak dapat dibaca: {e}") from e


def _parse_geojson(raw: bytes, out: _Reader) -> None:
    data = json.loads(raw.decode("utf-8-sig"))
    kind = data.get("type") if isinstance(data, dict) else None
    if not isinstance(kind, str):
        raise GeoFileError(_NOT_GEOJSON)
    if kind == "FeatureCollection":
        features = data.get("features")
        if not isinstance(features, list):
            raise GeoFileError(_NOT_GEOJSON)
    elif kind == "Feature":
        features = [data]
    elif kind in _GEOJSON_PARTS or kind in _GEOJSON_SKIPPED:
        features = [{"type": "Feature", "geometry": data}]
    else:
        raise GeoFileError(_NOT_GEOJSON)
    for feature in features:
        _geojson_feature(feature, out)


def _geojson_feature(feature, out: _Reader) -> None:
    if not isinstance(feature, dict):
        raise GeoFileError(_NOT_GEOJSON)
    geom = feature.get("geometry")
    if geom is None:  # fitur tanpa geometri sah menurut GeoJSON
        return
    kind = geom.get("type") if isinstance(geom, dict) else None
    if not isinstance(kind, str):
        raise GeoFileError(_NOT_GEOJSON)
    if kind not in _GEOJSON_PARTS:
        out.skip(kind)
        return
    raw = feature.get("properties")
    props = {k: _text(v) for k, v in raw.items() if v is not None} if isinstance(raw, dict) else {}
    name = next((props[k].strip() for k in _GEOJSON_NAME_KEYS if props.get(k, "").strip()), "")
    what, multi = _GEOJSON_PARTS[kind]
    coords = geom.get("coordinates")
    if multi and not isinstance(coords, list):
        out.add(what, name, props, None)
        return
    for part in (coords if multi else [coords]):
        out.add(what, name, props, _geojson_pairs([part] if what == "point" else part))


def _text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _geojson_pairs(positions):
    """[[lon, lat(, alt)], ...] -> [(lon, lat)]; None bila bentuknya salah atau bukan angka."""
    if not isinstance(positions, list):
        return None
    pairs = []
    for p in positions:
        if not (isinstance(p, list) and len(p) >= 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in p[:2])):
            return None
        pairs.append((p[0], p[1]))
    return pairs


# ---------------------------------------------------------------- tulis KML

KML_NS = "http://www.opengis.net/kml/2.2"
# kelas tegangan -> token warna; sama dengan ui/canvas.KV_TOKEN (inti tidak mengimpor Qt)
_KV_TOKEN = {500: "kv-500", 275: "kv-275", 150: "kv-150", 70: "kv-70", 20: "kv-20"}
_SITE_DATA = ("kode", "bus", "tegangan_kv", "status", "hasil", "status_hasil")
_LINE_DATA = ("kode", "dari", "ke", "tegangan_kv", "panjang_km", "status", "hasil", "status_hasil")


def kml_color(kv: float) -> str:
    """Warna garis KML (`aabbggrr`) untuk kelas tegangan terdekat, aturan `ui/canvas.kv_color`, dari tema terang."""
    try:
        kv = float(kv or 0)
    except (TypeError, ValueError):
        kv = 0.0
    if not math.isfinite(kv) or kv < 1:
        token = "kv-lv"
    else:
        token = _KV_TOKEN[min(_KV_TOKEN, key=lambda c: abs(math.log(kv / c)))]
    rgb = LIGHT[token].lstrip("#").lower()
    return "ff" + rgb[4:6] + rgb[2:4] + rgb[0:2]


def _kml_text(v) -> str:
    """Nilai ExtendedData: angka berformat Indonesia, daftar dipisah titik koma."""
    if isinstance(v, (list, tuple)):
        return "; ".join(_kml_text(x) for x in v)
    if isinstance(v, bool) or v is None:
        return "" if v is None else str(v)
    if isinstance(v, (int, float)):
        t = fm(v, 3)
        return t.rstrip("0").rstrip(",") if "," in t else t
    return str(v)


def _kml_coords(positions) -> str:
    """[[bujur, lintang], ...] -> "bujur,lintang ..." dengan presisi penuh (repr float)."""
    return " ".join(f"{lon!r},{lat!r}" for lon, lat in positions)


def _sub(parent, tag: str, text=None):
    el = ET.SubElement(parent, tag)   # tanpa awalan namespace: namespace bawaan dipasang di akar
    if text is not None:
        el.text = text
    return el


def _placemark(folder, name: str, props: dict, keys: tuple):
    pm = _sub(folder, "Placemark")
    _sub(pm, "name", name)
    ext = _sub(pm, "ExtendedData")
    for k in keys:
        if k in props:
            _sub(_sub_named(ext, k), "value", _kml_text(props[k]))
    return pm


def _sub_named(parent, name: str):
    el = _sub(parent, "Data")
    el.set("name", name)
    return el


def to_kml(net, year: int, view=None) -> str:
    """Jaringan sebagai dokumen KML: folder "Gardu induk" (Point) dan "Saluran" (LineString berwarna kelas kV).

    view: hasil studi yang sah atau None, seperti `excel_io.to_geojson`.
    """
    from .excel_io import to_geojson   # impor tertunda: excel_io memuat openpyxl

    gj = to_geojson(net, year, view)
    root = ET.Element("kml", xmlns=KML_NS)
    doc = _sub(root, "Document")
    _sub(doc, "name", gj["name"])
    sites, lines = _sub(doc, "Folder"), _sub(doc, "Folder")
    _sub(sites, "name", "Gardu induk")
    _sub(lines, "name", "Saluran")
    for f in gj["features"]:
        props, geom = f["properties"], f["geometry"]
        if geom["type"] == "Point":
            pm = _placemark(sites, str(props["nama"]), props, _SITE_DATA)
            _sub(_sub(pm, "Point"), "coordinates", _kml_coords([geom["coordinates"]]))
        else:
            pm = _placemark(lines, str(props["kode"]), props, _LINE_DATA)
            style = _sub(_sub(pm, "Style"), "LineStyle")
            _sub(style, "color", kml_color(props["tegangan_kv"]))
            _sub(style, "width", "3")
            ls = _sub(pm, "LineString")
            _sub(ls, "tessellate", "1")
            _sub(ls, "coordinates", _kml_coords(geom["coordinates"]))
    ET.indent(root, space=" ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def export_kml(net, path: str, year: int, view=None) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(to_kml(net, year, view))

"""Peta dasar vektor bawaan dari Natural Earth (domain publik): pemuat aset dan pemilih tingkat detail.

Tanpa Qt dan tanpa pandapower; tidak pernah mengunduh apa pun. Aset nusagrid/assets/basemap/ne.json.gz
dibuat sekali oleh tools/build_basemap.py (format dijelaskan di sana).

Koordinat selalu (lat, lon) derajat. Poligon: daftar cincin (cincin pertama tepi luar, sisanya lubang;
titik pertama tidak diulang di akhir). Garis: daftar titik. Titik (kota): satu titik.
bbox fitur = (lat_min, lon_min, lat_max, lon_max); untuk titik (lat, lon, lat, lon).

Tingkat detail per jenis dan zoom tampilan:
    land, border  110m bila zoom < 4, 50m bila 4 <= zoom < 6, 10m bila zoom >= 6
    lake          tidak tampil bila zoom < 4, 50m bila 4 <= zoom < 6, 10m bila zoom >= 6
    river         tidak tampil bila zoom < 5, 50m bila 5 <= zoom < 6, 10m bila zoom >= 6
    province      10m bila zoom >= 5
    city          10m; kota tampil bila zoom >= scalerank / 2 + 2, urut dari yang terpenting

load() hanya membuka dan mengurai JSON aset. Tiap (jenis, LOD) baru diterjemahkan menjadi Feature saat pertama
diminta, sehingga membuka peta pada satu zoom hanya membayar lapisan zoom itu. Penerjemahan aman dari utas mana pun;
antarmuka memanggil prepare(zoom) di utas latar lalu menggambar setelah ready(zoom).
"""
from __future__ import annotations

import gzip
import json
import math
import operator
import re
import threading
import time
from dataclasses import dataclass, field
from itertools import accumulate, repeat
from pathlib import Path

ASSET_PATH = Path(__file__).resolve().parent.parent / "assets" / "basemap" / "ne.json.gz"
KINDS = ("land", "lake", "river", "border", "province", "city")
ATTRIBUTION = "Peta dasar: Natural Earth"

_FORMAT = 1
_GEOM = {"land": "polygon", "lake": "polygon", "river": "line", "border": "line",
         "province": "line", "city": "point"}
_CELL_DEG = 10.0  # sel indeks kisi query()
_N_LAT, _N_LON = 18, 36


@dataclass(frozen=True, slots=True)
class Feature:
    """Satu fitur peta dasar. coords dalam (lat, lon); untuk poligon berupa daftar cincin."""
    kind: str
    lod: str
    geom: str
    coords: list
    name: str = ""
    rank: int = 0
    bbox: tuple[float, float, float, float] | None = field(default=None)

    def __post_init__(self) -> None:
        if self.bbox is None:
            object.__setattr__(self, "bbox", _bbox_of(self.geom, self.coords))


def _bbox_of(geom: str, coords: list) -> tuple[float, float, float, float]:
    pts = [p for ring in coords for p in ring] if geom == "polygon" else coords
    lats = [p[0] for p in pts]
    lons = [p[1] for p in pts]
    return (min(lats), min(lons), max(lats), max(lons))


def _lod(kind: str, zoom: float) -> str | None:
    if kind in ("land", "border"):
        return "110m" if zoom < 4 else "50m" if zoom < 6 else "10m"
    if kind == "lake":
        return None if zoom < 4 else "50m" if zoom < 6 else "10m"
    if kind == "river":
        return None if zoom < 5 else "50m" if zoom < 6 else "10m"
    if kind == "province":
        return None if zoom < 5 else "10m"
    if kind == "city":
        return "10m"
    raise ValueError(f"jenis peta dasar tidak dikenal: {kind!r}")


def _city_min_zoom(rank: int) -> float:
    return rank / 2.0 + 2.0


def _decode(flat: list[int], scale: float) -> tuple[list[tuple[float, float]], tuple[float, float, float, float]]:
    """Daftar selisih bilangan bulat [lat0, lon0, dlat, dlon, ...] -> titik (lat, lon) derajat dan bbox."""
    lat_i = list(accumulate(flat[0::2]))
    lon_i = list(accumulate(flat[1::2]))
    pts = list(zip(map(operator.truediv, lat_i, repeat(scale)), map(operator.truediv, lon_i, repeat(scale))))
    return pts, (min(lat_i) / scale, min(lon_i) / scale, max(lat_i) / scale, max(lon_i) / scale)


def _decode_layer(kind: str, lod: str, items: list, scale: float) -> list[Feature]:
    geom = _GEOM[kind]
    feats: list[Feature] = []
    if geom == "polygon":
        for rings in items:
            decoded = [_decode(r, scale) for r in rings]
            feats.append(Feature(kind, lod, geom, [d[0] for d in decoded], bbox=decoded[0][1]))
    elif geom == "line":
        for flat in items:
            pts, box = _decode(flat, scale)
            feats.append(Feature(kind, lod, geom, pts, bbox=box))
    else:
        for name, rank, lat_i, lon_i in items:
            lat, lon = lat_i / scale, lon_i / scale
            feats.append(Feature(kind, lod, geom, [(lat, lon)], name=name, rank=int(rank),
                                 bbox=(lat, lon, lat, lon)))
        feats.sort(key=lambda f: (f.rank, f.name))
    return feats


def _cells(bbox: tuple[float, float, float, float]) -> tuple[range, range]:
    """Rentang sel kisi (baris lintang, kolom bujur) yang disentuh bbox."""
    la0, lo0, la1, lo1 = bbox

    def cell(v: float, origin: float, n: int) -> int:
        return min(n - 1, max(0, math.floor((v - origin) / _CELL_DEG)))

    return (range(cell(la0, -90.0, _N_LAT), cell(la1, -90.0, _N_LAT) + 1),
            range(cell(lo0, -180.0, _N_LON), cell(lo1, -180.0, _N_LON) + 1))


def _grid(feats: list[Feature]) -> dict[tuple[int, int], list[int]]:
    """Indeks kisi 10 derajat: sel -> nomor fitur yang kotaknya menyentuh sel itu (urut naik)."""
    grid: dict[tuple[int, int], list[int]] = {}
    for i, f in enumerate(feats):
        rows, cols = _cells(f.bbox)
        for r in rows:
            for c in cols:
                grid.setdefault((r, c), []).append(i)
    return grid


class Basemap:
    """Fitur peta dasar per jenis dan tingkat detail; dibuat oleh load(). Lapisan diterjemahkan saat pertama diminta."""

    def __init__(self, raw: dict[str, dict[str, list]], scale: float):
        self._raw = raw  # data aset mentah per jenis dan LOD; dibuang setelah lapisannya diterjemahkan
        self._scale = scale
        self._layers: dict[tuple[str, str], list[Feature]] = {}
        self._index: dict[tuple[str, str], dict[tuple[int, int], list[int]]] = {}
        self._lock = threading.Lock()

    def _layer(self, kind: str, lod: str) -> list[Feature]:
        key = (kind, lod)
        feats = self._layers.get(key)
        if feats is None:
            with self._lock:
                feats = self._layers.get(key)
                if feats is None:
                    feats = _decode_layer(kind, lod, self._raw.get(kind, {}).pop(lod, []), self._scale)
                    self._index[key] = _grid(feats)
                    self._layers[key] = feats  # terakhir: lapisan tampak siap hanya bila indeksnya juga siap
        return feats

    def prepare(self, zoom: float) -> None:
        """Terjemahkan semua lapisan yang tampil pada zoom ini (boleh dari utas latar)."""
        for kind in KINDS:
            lod = _lod(kind, zoom)
            if lod is not None:
                self._layer(kind, lod)

    def ready(self, zoom: float) -> bool:
        """Benar bila semua lapisan untuk zoom ini sudah diterjemahkan, sehingga features dan query tidak menunggu."""
        lods = ((kind, _lod(kind, zoom)) for kind in KINDS)
        return all(lod is None or (kind, lod) in self._layers for kind, lod in lods)

    def features(self, kind: str, zoom: float) -> list[Feature]:
        """Fitur jenis `kind` yang tampil pada zoom tampilan (LOD dan ambang zoom kota diterapkan)."""
        lod = _lod(kind, zoom)
        if lod is None:
            return []
        feats = self._layer(kind, lod)
        if kind == "city":
            return [f for f in feats if zoom >= _city_min_zoom(f.rank)]
        return list(feats)

    def query(self, kind: str, zoom: float, bbox: tuple[float, float, float, float]) -> list[Feature]:
        """Seperti features(), tetapi hanya fitur yang kotaknya beririsan dengan bbox (lat_min, lon_min, lat_max, lon_max)."""
        lod = _lod(kind, zoom)
        if lod is None:
            return []
        feats = self._layer(kind, lod)
        grid = self._index[(kind, lod)]
        la0, lo0, la1, lo1 = bbox
        rows, cols = _cells(bbox)
        if len(rows) * len(cols) * 2 >= _N_LAT * _N_LON:
            cand = range(len(feats))  # kotak hampir sedunia: telusuri semuanya
        else:
            hit: set[int] = set()
            for r in rows:
                for c in cols:
                    hit.update(grid.get((r, c), ()))
            cand = sorted(hit)  # urutan asli dijaga (kota: dari yang terpenting)
        out = []
        for i in cand:
            f = feats[i]
            b = f.bbox
            if b[0] <= la1 and la0 <= b[2] and b[1] <= lo1 and lo0 <= b[3]:
                if kind == "city" and zoom < _city_min_zoom(f.rank):
                    continue
                out.append(f)
        return out


_WS = re.compile(r"[ \t\n\r]*")
_YIELD_S = 0.002  # pengurai melepas GIL kira-kira tiap selang ini


def _parse(text: str) -> dict:
    """Sama dengan json.loads untuk aset ini, tetapi larik fitur tiap lapisan diurai per fitur dan GIL dilepas
    berkala. json.loads atas 10 MB menahan GIL setengah detik dalam satu panggilan C, sehingga utas Qt ikut membeku
    walau pemuatan berjalan di utas latar."""
    dec = json.JSONDecoder()
    ws = _WS.match
    last = [time.perf_counter()]

    def skip(i: int) -> int:
        return ws(text, i).end()

    def expect(i: int, ch: str) -> int:
        i = skip(i)
        if text[i] != ch:
            raise ValueError(f"aset peta dasar rusak di posisi {i}: harap {ch!r}")
        return i + 1

    def obj(i: int, value) -> tuple[dict, int]:
        out: dict = {}
        i = expect(i, "{")
        i = skip(i)
        if text[i] == "}":
            return out, i + 1
        while True:
            key, i = dec.raw_decode(text, skip(i))
            out[key], i = value(key, expect(i, ":"))
            i = skip(i)
            if text[i] == "}":
                return out, i + 1
            i = expect(i, ",")

    def array(i: int) -> tuple[list, int]:
        out: list = []
        i = expect(i, "[")
        i = skip(i)
        if text[i] == "]":
            return out, i + 1
        while True:
            item, i = dec.raw_decode(text, skip(i))
            out.append(item)
            if len(out) % 64 == 0 and time.perf_counter() - last[0] >= _YIELD_S:
                time.sleep(0)  # beri utas lain giliran GIL
                last[0] = time.perf_counter()
            i = skip(i)
            if text[i] == "]":
                return out, i + 1
            i = expect(i, ",")

    def top(key, i):
        if key == "layers":
            return obj(i, lambda _kind, j: obj(j, lambda _lod, k: array(k)))
        return dec.raw_decode(text, skip(i))

    doc, _end = obj(0, top)
    return doc


def _build(doc: dict) -> Basemap:
    if doc.get("format") != _FORMAT:
        raise ValueError(f"format aset peta dasar tidak dikenal: {doc.get('format')!r}")
    raw = {kind: dict(lods) for kind, lods in doc["layers"].items()}
    return Basemap(raw, float(doc["scale"]))


_CACHE: Basemap | None = None
_LOAD_LOCK = threading.Lock()


def load() -> Basemap:
    """Muat peta dasar bawaan sekali; panggilan berikutnya mengembalikan objek yang sama. Aman dari utas mana pun."""
    global _CACHE
    if _CACHE is None:
        with _LOAD_LOCK:
            if _CACHE is None:
                text = gzip.decompress(ASSET_PATH.read_bytes()).decode("utf-8")
                _CACHE = _build(_parse(text))
    return _CACHE


def loaded() -> Basemap | None:
    """Peta dasar yang sudah dimuat, atau None bila load() belum selesai; tidak pernah menunggu."""
    return _CACHE

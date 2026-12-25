"""Pembaca KML, KMZ, dan GeoJSON (`core/geo_files.py`)."""
import json
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass

import pytest

from nusagrid.core import geo_files
from nusagrid.core.excel_io import export_geojson
from nusagrid.core.geo_files import GeoFeature, GeoFileError, export_kml, kml_color, read_geo_file, to_kml
from nusagrid.core.geo_match import build_import_plan
from nusagrid.core.route import site_coords
from nusagrid.core.sample import init_model

KML_GE = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Folder><name>GI</name>
<Placemark><name>GI Pontianak 150 kV</name><Point><coordinates>109.34,-0.03,0</coordinates></Point></Placemark>
<Placemark><name>Pontianak - Singkawang</name><MultiGeometry>
 <LineString><coordinates>109.34,-0.03,0
   109.2,0.4,0 108.99,0.91,0</coordinates></LineString>
 <Polygon><outerBoundaryIs><LinearRing><coordinates>1,1 2,2 3,1 1,1</coordinates></LinearRing></outerBoundaryIs></Polygon>
</MultiGeometry></Placemark></Folder></Document></kml>"""


def write(tmp_path, name, content, encoding="utf-8"):
    p = tmp_path / name
    p.write_text(content, encoding=encoding)
    return str(p)


def check_kml_ge(feats, warns):
    assert [f.kind for f in feats] == ["point", "line"]
    assert feats[0].name == "GI Pontianak 150 kV" and feats[0].coords == ((-0.03, 109.34),)
    assert feats[1].name == "Pontianak - Singkawang"
    assert feats[1].coords == ((-0.03, 109.34), (0.4, 109.2), (0.91, 108.99))
    assert warns == ["1 Polygon dilewati."]


def test_kml_google_earth_namespace_dan_ketinggian(tmp_path):
    check_kml_ge(*read_geo_file(write(tmp_path, "a.kml", KML_GE)))


def test_kml_namespace_lama_dan_extended_data(tmp_path):
    kml = """<kml xmlns="http://earth.google.com/kml/2.1"><Document><Placemark>
<ExtendedData><Data name="kode"><value>L1</value></Data>
<SchemaData schemaUrl="#s"><SimpleData name="dari">A</SimpleData></SchemaData></ExtendedData>
<LineString><coordinates>109,0 110,1</coordinates></LineString></Placemark></Document></kml>"""
    feats, warns = read_geo_file(write(tmp_path, "a.KML", kml))
    assert feats == [GeoFeature("line", "", {"kode": "L1", "dari": "A"}, ((0.0, 109.0), (1.0, 110.0)))]
    assert warns == []


def test_kmz_satu_kml(tmp_path):
    p = tmp_path / "a.kmz"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("doc.kml", KML_GE)
        z.writestr("files/ikon.png", b"x")
    check_kml_ge(*read_geo_file(str(p)))


def test_geojson_feature_collection_dan_multi(tmp_path):
    data = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"nama": "Pontianak"},
         "geometry": {"type": "Point", "coordinates": [109.34, -0.03, 5]}},
        {"type": "Feature", "properties": {"kode": "L1", "dari": "Pontianak", "ke": "Singkawang"},
         "geometry": {"type": "MultiLineString",
                      "coordinates": [[[109.34, -0.03], [109.2, 0.4]], [[109.2, 0.4], [108.99, 0.91]]]}},
    ]}
    feats, warns = read_geo_file(write(tmp_path, "a.geojson", json.dumps(data), "utf-8-sig"))
    assert [(f.kind, f.name) for f in feats] == [("point", "Pontianak"), ("line", "L1"), ("line", "L1")]
    assert feats[0].coords == ((-0.03, 109.34),)
    assert feats[2].coords == ((0.4, 109.2), (0.91, 108.99))
    assert feats[1].props == {"kode": "L1", "dari": "Pontianak", "ke": "Singkawang"}
    assert warns == []


def test_geojson_geometri_tunggal_multipoint_dan_polygon(tmp_path):
    single = write(tmp_path, "a.json", '{"type": "MultiPoint", "coordinates": [[109, 0], [110, 1]]}')
    feats, warns = read_geo_file(single)
    assert [f.coords for f in feats] == [((0.0, 109.0),), ((1.0, 110.0),)]
    assert [f.name for f in feats] == ["", ""] and warns == []

    ring = [[[0, 0], [1, 0], [1, 1], [0, 0]]]
    poly = {"type": "Feature", "properties": None, "geometry": {"type": "Polygon", "coordinates": ring}}
    data = {"type": "FeatureCollection", "features": [poly, poly, {"type": "Feature", "geometry": None}]}
    assert read_geo_file(write(tmp_path, "b.geojson", json.dumps(data))) == ([], ["2 Polygon dilewati."])


def test_koordinat_tidak_sah_dilewati(tmp_path):
    def feat(name, kind, coords):
        return {"type": "Feature", "properties": {"name": name},
                "geometry": {"type": kind, "coordinates": coords}}

    data = {"type": "FeatureCollection", "features": [
        feat("A", "Point", [200, 10]),
        feat("B", "Point", [10, 91]),
        feat("C", "Point", ["109", 0]),
        feat("D", "Point", [float("nan"), 0]),
        feat("E", "LineString", [[109, 0]]),
        feat("F", "LineString", [[109, 0], [109]]),
        feat("G", "Point", [109, 0]),
    ]}
    feats, warns = read_geo_file(write(tmp_path, "a.geojson", json.dumps(data)))
    assert [f.name for f in feats] == ["G"]
    assert warns == [f"{n}: koordinat tidak sah, dilewati." for n in "ABCDEF"]


def test_koordinat_kml_tidak_sah_dilewati(tmp_path):
    kml = """<kml><Placemark><name>X</name><Point><coordinates>200,10</coordinates></Point></Placemark>
<Placemark><Point><coordinates>abc</coordinates></Point></Placemark></kml>"""
    assert read_geo_file(write(tmp_path, "a.kml", kml)) == (
        [], ["X: koordinat tidak sah, dilewati.", "(tanpa nama): koordinat tidak sah, dilewati."])


@pytest.mark.parametrize("name,content,msg", [
    ("x.kml", '<?xml version="1.0"?><!DOCTYPE kml [<!ENTITY a "b">]><kml/>',
     "Berkas KML memuat deklarasi DOCTYPE yang tidak didukung."),
    ("x.kml", "<kml><Document>", "Berkas KML tidak dapat dibaca:"),
    ("x.geojson", "{bukan json", "Berkas GeoJSON tidak dapat dibaca:"),
    ("x.json", '{"buses": []}', "Berkas JSON ini bukan GeoJSON."),
    ("x.json", "[1, 2]", "Berkas JSON ini bukan GeoJSON."),
    ("x.geojson", '{"type": "FeatureCollection", "features": [1]}', "Berkas JSON ini bukan GeoJSON."),
    ("x.kmz", "bukan zip", "Berkas KMZ tidak dapat dibaca:"),
    ("x.geojson", '{"type": []}', "Berkas JSON ini bukan GeoJSON."),
    ("x.geojson", '{"type": {}}', "Berkas JSON ini bukan GeoJSON."),
    ("x.txt", "apa saja", "Jenis berkas tidak didukung. Pilih .kml, .kmz, atau .geojson."),
])
def test_berkas_ditolak_dengan_pesan(tmp_path, name, content, msg):
    with pytest.raises(GeoFileError) as e:
        read_geo_file(write(tmp_path, name, content))
    assert str(e.value).startswith(msg)


def test_doctype_utf16_ditolak(tmp_path):
    p = write(tmp_path, "a.kml", '<!DOCTYPE kml [<!ENTITY a "b">]><kml/>', "utf-16")
    with pytest.raises(GeoFileError, match="DOCTYPE"):
        read_geo_file(p)


def test_berkas_tidak_ada(tmp_path):
    with pytest.raises(GeoFileError, match="^Berkas tidak dapat dibuka:"):
        read_geo_file(str(tmp_path / "tidak-ada.kml"))


def test_kmz_dua_kml_dan_berkas_besar_ditolak(tmp_path, monkeypatch):
    two = tmp_path / "dua.kmz"
    with zipfile.ZipFile(two, "w") as z:
        z.writestr("a.kml", "<kml/>")
        z.writestr("b.kml", "<kml/>")
    with pytest.raises(GeoFileError) as e:
        read_geo_file(str(two))
    assert str(e.value) == "Berkas KMZ harus berisi tepat satu berkas KML."

    monkeypatch.setattr(geo_files, "MAX_BYTES", 100)
    big = write(tmp_path, "besar.kml", "<kml>" + " " * 189 + "</kml>")
    # KMZ: yang dibatasi ukuran KML setelah diekstrak, bukan ukuran arsipnya
    bomb = tmp_path / "besar.kmz"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("doc.kml", "<kml>" + " " * 500 + "</kml>")
    for path in (big, str(bomb)):
        with pytest.raises(GeoFileError) as e:
            read_geo_file(path)
        assert str(e.value) == "Berkas lebih besar dari 50 MB."


def test_doctype_di_dalam_cdata_diterima(tmp_path):
    kml = """<?xml version="1.0"?><kml><Placemark><name>A</name>
<description><![CDATA[<!DOCTYPE html>
<html><body><!ENTITY x></body></html>]]></description>
<Point><coordinates>109,0</coordinates></Point></Placemark></kml>"""
    feats, warns = read_geo_file(write(tmp_path, "a.kml", kml))
    assert [f.name for f in feats] == ["A"] and warns == []


@pytest.mark.parametrize("prolog", [
    '<!DOCTYPE kml [<!ENTITY a "b">]>',
    # pembuka CDATA di dalam komentar atau instruksi pemrosesan bukan CDATA: tidak boleh menutupi DOCTYPE
    '<!-- <![CDATA[ --><!DOCTYPE kml [<!ENTITY a "b">]><!-- ]]> -->',
    '<?x <![CDATA[ ?><!DOCTYPE kml [<!ENTITY a "b">]><?x ]]> ?>',
])
def test_doctype_di_prolog_tetap_ditolak(tmp_path, prolog):
    kml = f'<?xml version="1.0"?>{prolog}<kml><d><![CDATA[x]]></d></kml>'
    with pytest.raises(GeoFileError) as e:
        read_geo_file(write(tmp_path, "a.kml", kml))
    assert str(e.value) == "Berkas KML memuat deklarasi DOCTYPE yang tidak didukung."


def test_kmz_dari_macos(tmp_path):
    p = tmp_path / "mac.kmz"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("doc.kml", KML_GE)
        z.writestr("__MACOSX/._doc.kml", b"\x00\x05\x16\x07")
        z.writestr("folder/._doc.kml", b"\x00\x05\x16\x07")
    check_kml_ge(*read_geo_file(str(p)))


def test_doctype_tidak_tertutup_byte_utf16(tmp_path):
    # Byte UTF-16 huruf-huruf ini, tanpa byte nol, terbaca "--> <![CDATA[ " bila dipindai mentah
    kml = ('<?xml version="1.0" encoding="UTF-16"?>'
           "<!-- \u2d2d\u203e\u213c\u435b\u4144\u4154\u205b -->"
           '<!DOCTYPE kml [<!ENTITY a "EXPANDED">]>'
           "<kml><Placemark><name>&a;</name><Point><coordinates>109,0</coordinates></Point></Placemark></kml>")
    with pytest.raises(GeoFileError) as e:
        read_geo_file(write(tmp_path, "a.kml", kml, "utf-16"))
    assert str(e.value) == "Berkas KML memuat deklarasi DOCTYPE yang tidak didukung."


def test_doctype_di_dalam_komentar_diterima(tmp_path):
    kml = """<?xml version="1.0"?><!-- <!DOCTYPE html> --><kml><!-- <!DOCTYPE html> -->
<Placemark><name>A</name><Point><coordinates>109,0</coordinates></Point></Placemark></kml>"""
    feats, warns = read_geo_file(write(tmp_path, "a.kml", kml))
    assert [f.name for f in feats] == ["A"] and warns == []


@pytest.mark.parametrize("encoding", ["rot13", "utf-32", "undefined", "base64", "tidak-ada"])
def test_pengodean_kml_tidak_didukung(tmp_path, encoding):
    kml = f'<?xml version="1.0" encoding="{encoding}"?><kml/>'
    with pytest.raises(GeoFileError, match="^Berkas KML tidak dapat dibaca:"):
        read_geo_file(write(tmp_path, "a.kml", kml))


def test_multigeometry_bersarang_dalam(tmp_path):
    def point(lon):
        return f"<Point><coordinates>{lon},0</coordinates></Point>"

    n = 3000
    kml = (f"<kml><Placemark><MultiGeometry>{point(1)}" + "<MultiGeometry>" * n + point(2)
           + "</MultiGeometry>" * n + f"{point(3)}</MultiGeometry></Placemark></kml>")
    feats, warns = read_geo_file(write(tmp_path, "a.kml", kml))
    assert [f.coords[0][1] for f in feats] == [1.0, 2.0, 3.0] and warns == []


@pytest.mark.parametrize("depth", [500, 1000, 2000, 3000, 5000, 8000, 10000, 20000, 100000])
def test_properti_geojson_bersarang_dalam(tmp_path, depth):
    text = ('{"type": "Feature", "geometry": {"type": "Point", "coordinates": [1, 1]}, "properties": {"a": '
            + "[" * depth + "]" * depth + "}}")
    try:
        feats, _ = read_geo_file(write(tmp_path, "a.geojson", text))
    except GeoFileError as e:
        assert str(e).startswith("Berkas GeoJSON tidak dapat dibaca:")
    else:
        assert len(feats) == 1


# ---------------------------------------------------------------- ekspor KML dan hasil studi
@dataclass
class FakeTag:
    text: str
    short: str
    status: str
    tip: str


class FakeView:
    """Antarmuka hasil studi (site, branch) tanpa engine."""

    def site(self, bus_ids):
        return FakeTag("1,000 pu", "1,000 pu", "ok", "")

    def branch(self, kind, ident):
        return FakeTag("40 MW · 55 %", "55 %", "caution", "") if kind == "line" else None


KML = "http://www.opengis.net/kml/2.2"


def model_berute():
    net = init_model()
    net.get("line", "L-01").route = ((0.2, 109.2), (0.5, 109.123457))  # 6 desimal, seperti hasil Document
    net.get("line", "L-03").route = ((0.1, 110.0),)
    return net


def test_kml_color():
    assert kml_color(150) == "ffb07f0b" and kml_color(0.4) == "ff827667"   # kv-lv #677682
    assert kml_color(500) == "ff832e4b" and kml_color(0) == "ff827667"     # kv-500 #4B2E83


def test_ekspor_impor_bolak_balik(tmp_path):
    net = model_berute()
    before = net.to_dict()
    for name, write_file in (("j.kml", export_kml), ("j.geojson", export_geojson)):
        p = str(tmp_path / name)
        write_file(net, p, 2026)
        feats, warns = read_geo_file(p)
        assert warns == []
        plan = build_import_plan(net, feats, warns)
        assert plan.overwritten_sites == [] and plan.overwritten_lines == [] and plan.unmatched == [], name
        assert plan.ambiguous == [] and plan.duplicates == [], name
        assert plan.site_matches == len(site_coords(net)) > 0, name
        assert plan.line_matches > 0 and plan.circuits > 0, name
        assert plan.is_empty(), (name, plan.sites, plan.routes)
    assert net.to_dict() == before


def test_kml_isi_dokumen():
    text = to_kml(model_berute(), 2026)
    assert "<!DOCTYPE" not in text
    root = ET.fromstring(text)
    ns = {"k": "http://www.opengis.net/kml/2.2"}
    assert root.find("k:Document/k:name", ns).text == "NUSAGRID jaringan 2026"
    folders = root.findall("k:Document/k:Folder", ns)
    assert [f.find("k:name", ns).text for f in folders] == ["Gardu induk", "Saluran"]
    gi = folders[0].findall("k:Placemark", ns)
    assert len(gi) == len(site_coords(model_berute()))
    data = {d.get("name"): d.find("k:value", ns).text for d in gi[0].iter("{%s}Data" % ns["k"])}
    assert set(data) == {"kode", "bus", "tegangan_kv", "status"}
    l01 = next(p for p in folders[1].findall("k:Placemark", ns) if p.find("k:name", ns).text == "L-01")
    assert l01.find("k:LineString/k:coordinates", ns).text.split() == [
        "109.34,-0.03", "109.2,0.2", "109.123457,0.5", "108.99,0.91"]
    ls = l01.find("k:Style/k:LineStyle", ns)
    assert ls.find("k:color", ns).text == kml_color(150) and ls.find("k:width", ns).text == "3"
    data = {d.get("name") for d in l01.iter("{%s}Data" % ns["k"])}
    assert data == {"kode", "dari", "ke", "tegangan_kv", "panjang_km", "status"}


def test_kml_teks_di_escape():
    net = init_model()
    net.buses[0].nm = "GI <A & B>"
    net.lines[0].id = "L&<1>"
    ET.fromstring(to_kml(net, 2026))   # tetap XML sah


def test_kml_hasil_studi_bila_ada_view():
    def data(text):
        root = ET.fromstring(text)
        return [{d.get("name"): d.find(f"{{{KML}}}value").text for d in pm.iter(f"{{{KML}}}Data")}
                for pm in root.iter(f"{{{KML}}}Placemark")]

    net = init_model()
    placemarks = data(to_kml(net, 2026, FakeView()))
    sites = [d for d in placemarks if "bus" in d]
    lines = [d for d in placemarks if "dari" in d]
    # GI dan saluran rencana tidak diberi label, seperti di peta
    for d in sites + lines:
        if d["status"] == "Rencana":
            assert "hasil" not in d and "status_hasil" not in d
        else:
            assert (d["hasil"], d["status_hasil"]) == (("1,000 pu", "ok") if "bus" in d else ("40 MW · 55 %", "caution"))
    assert any("hasil" in d for d in sites) and any("hasil" in d for d in lines)
    assert any(d["status"] == "Rencana" for d in lines)
    assert "hasil" not in to_kml(net, 2026)


def _patch_sizes(path, size):
    """Tulis ulang ukuran asli entri pertama di header lokal dan direktori pusat arsip zip."""
    import struct
    data = bytearray(open(path, "rb").read())
    loc = data.find(b"PK\x03\x04")
    cen = data.find(b"PK\x01\x02")
    struct.pack_into("<I", data, loc + 22, size)
    struct.pack_into("<I", data, cen + 24, size)
    open(path, "wb").write(bytes(data))


def test_kmz_ukuran_palsu_tidak_diekstrak_seluruhnya(tmp_path, monkeypatch):
    """Ukuran yang dinyatakan di arsip tidak dipercaya: pembacaan dibatasi MAX_BYTES + 1 byte."""
    import tracemalloc
    monkeypatch.setattr(geo_files, "MAX_BYTES", 1000)
    bomb = tmp_path / "bom.kmz"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("doc.kml", b"<kml>" + b" " * (16 * 1024 * 1024) + b"</kml>")
    _patch_sizes(bomb, 500)
    tracemalloc.start()
    try:
        with pytest.raises(GeoFileError):
            read_geo_file(str(bomb))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024


@pytest.mark.parametrize("comp", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_kmz_kompresi_tidak_didukung_ditolak(tmp_path, comp):
    p = tmp_path / "bz.kmz"
    with zipfile.ZipFile(p, "w", comp) as z:
        z.writestr("doc.kml", KML_GE)
    with pytest.raises(GeoFileError) as e:
        read_geo_file(str(p))
    assert str(e.value) == "Berkas KMZ memakai kompresi yang tidak didukung. Simpan ulang dengan kompresi biasa (Deflate)."

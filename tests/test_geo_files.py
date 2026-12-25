"""Pembaca KML, KMZ, dan GeoJSON (`core/geo_files.py`)."""
import json
import zipfile

import pytest

from nusagrid.core import geo_files
from nusagrid.core.geo_files import GeoFeature, GeoFileError, read_geo_file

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

"""Tes pemuat peta dasar bawaan core/basemap.py (tanpa Qt, tanpa internet)."""
import time

import pytest

from nusagrid.core import basemap
from nusagrid.core.basemap import KINDS


def _n_points(feats) -> int:
    total = 0
    for f in feats:
        if f.geom == "polygon":
            total += sum(len(r) for r in f.coords)
        else:
            total += len(f.coords)
    return total


def _overlaps(a, b) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _in_ring(lat, lon, ring) -> bool:
    inside = False
    n = len(ring)
    for i in range(n):
        y1, x1 = ring[i]
        y2, x2 = ring[i - 1]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _on_land(lat, lon, zoom=6) -> bool:
    bm = basemap.load()
    for f in bm.query("land", zoom, (lat, lon, lat, lon)):
        if sum(_in_ring(lat, lon, r) for r in f.coords) % 2 == 1:
            return True
    return False


def test_aset_ada_dan_kecil():
    assert basemap.ASSET_PATH.is_file()
    assert basemap.ASSET_PATH.stat().st_size <= 15 * 1024 * 1024


def test_muat_sekali():
    basemap._CACHE = None
    assert basemap.loaded() is None
    bm = basemap.load()
    assert basemap.load() is bm and basemap.loaded() is bm


@pytest.mark.slow
def test_muat_cepat():
    """Membuka aset plus lapisan zoom kerja (10m) dari nol; hanya berjalan dengan NUSAGRID_PERF=1."""
    basemap._CACHE = None
    t0 = time.perf_counter()
    bm = basemap.load()
    t1 = time.perf_counter()
    bm.prepare(8)
    t2 = time.perf_counter()
    print(f"\npeta dasar: muat {t1 - t0:.2f} s, lapisan zoom 8 {t2 - t1:.2f} s")
    assert t1 - t0 <= 2.0


def test_lapisan_diterjemahkan_saat_diminta():
    basemap._CACHE = None
    bm = basemap.load()
    assert not bm.ready(3) and not bm.ready(8)
    bm.prepare(3)
    assert bm.ready(3) and not bm.ready(8)
    assert bm.features("land", 3)
    bm.query("land", 8, (-1, 109, 0, 110))  # menerjemahkan satu lapisan saja
    assert not bm.ready(8)
    bm.prepare(8)
    assert bm.ready(8) and bm.ready(12)


def test_query_kisi_sama_dengan_telusur_penuh():
    bm = basemap.load()
    boxes = [(-3, 108, 2, 114), (-90, -180, 90, 180), (40, -10, 60, 30), (-50, 170, -30, 180), (0, 0, 0, 0)]
    for kind in KINDS:
        for z in (3, 5, 7):
            every = bm.features(kind, z)
            for box in boxes:
                assert bm.query(kind, z, box) == [f for f in every if _overlaps(f.bbox, box)], (kind, z, box)


def test_lapisan_lengkap():
    bm = basemap.load()
    for kind in KINDS:
        assert bm.features(kind, 6), kind


def test_lod_daratan():
    bm = basemap.load()
    assert _n_points(bm.features("land", 3)) < _n_points(bm.features("land", 5))
    assert _n_points(bm.features("land", 5)) < _n_points(bm.features("land", 6))
    assert {f.lod for f in bm.features("land", 3)} == {"110m"}
    assert {f.lod for f in bm.features("border", 4.5)} == {"50m"}
    assert {f.lod for f in bm.features("river", 5)} == {"50m"}
    assert bm.features("river", 4.9) == [] and bm.features("lake", 3.9) == []
    assert bm.features("province", 4.9) == [] and bm.features("province", 5)


def test_kota_ikut_zoom():
    bm = basemap.load()
    z2 = bm.features("city", 2)
    z8 = bm.features("city", 8)
    assert len(z2) < len(z8)
    assert {f.name for f in z2} <= {f.name for f in z8}
    assert all(f.rank / 2 + 2 <= 2 for f in z2)
    assert [f.rank for f in z8] == sorted(f.rank for f in z8)
    assert "Jakarta" in {f.name for f in bm.features("city", 6)}
    f = next(f for f in z8 if f.name == "Jakarta")
    assert f.geom == "point" and f.bbox == (f.coords[0][0], f.coords[0][1]) * 2


def test_query_kotak():
    bm = basemap.load()
    box = (-3, 108, 2, 114)
    hits = bm.query("land", 6, box)
    assert hits
    assert len(hits) < len(bm.features("land", 6))
    assert all(_overlaps(f.bbox, box) for f in hits)


def test_titik_daratan_dan_laut():
    assert _on_land(-0.03, 109.33)
    assert not _on_land(-5.0, 110.0)   # Laut Jawa
    assert _on_land(48.85, 2.35)       # Paris
    # (-3,0; 108,0) yang disebut rencana sebagai Laut Jawa ternyata di Pulau Belitung.
    assert _on_land(-3.0, 108.0)


def test_urai_bertahap_sama_dengan_json():
    """Pengurai bertahap (melepas GIL di sela fitur) menghasilkan dokumen yang sama dengan json.loads."""
    import gzip
    import json

    text = gzip.decompress(basemap.ASSET_PATH.read_bytes()).decode("utf-8")
    assert basemap._parse(text) == json.loads(text)
    sample = ' { "format" : 1 , "layers" : { "land" : { "110m" : [ [ [1, 2] ] , [ ] ] }, "city": {} } , "scale" : 10 } '
    assert basemap._parse(sample) == json.loads(sample)

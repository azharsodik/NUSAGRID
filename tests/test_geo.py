"""Tes modul geodesi core/geo.py (tanpa Qt)."""
import pytest

from nusagrid.core import geo
from nusagrid.core.geo import MAX_LAT, fit_view, haversine_km, polyline_km, project, unproject
from nusagrid.core.sample import init_model


@pytest.mark.parametrize("lat,lon,z", [(0, 0, 1), (-0.03, 109.3, 8.5), (51.5, -0.12, 12), (-33.9, 151.2, 17)])
def test_proyeksi_bolak_balik(lat, lon, z):
    la, lo = unproject(*project(lat, lon, z), z)
    assert la == pytest.approx(lat, abs=1e-9)
    assert lo == pytest.approx(lon, abs=1e-9)


def test_proyeksi_titik_acuan():
    assert project(0, 0, 0) == (128.0, 128.0)
    x, y = project(MAX_LAT, -180, 0)
    assert x == pytest.approx(0, abs=1e-6) and y == pytest.approx(0, abs=1e-6)


def test_proyeksi_dipotong_di_kutub():
    assert project(89, 10, 3)[1] == project(MAX_LAT, 10, 3)[1]
    assert project(-89, 10, 3)[1] == project(-MAX_LAT, 10, 3)[1]
    assert project(0, 190, 2) == project(0, -170, 2)


def test_haversine_acuan():
    assert haversine_km(-6.2, 106.8, -0.03, 109.33) == pytest.approx(741.3, abs=0.5)
    assert haversine_km(1.0, 2.0, 1.0, 2.0) == 0.0


def test_panjang_polyline():
    assert polyline_km([(0, 0), (0, 1), (0, 2)]) == pytest.approx(2 * 111.195, abs=0.01)
    assert polyline_km([(0, 0)]) == 0.0


def _inside(pts, view, w, h, margin):
    lat, lon, z = view
    cx, cy = project(lat, lon, z)
    for la, lo in pts:
        x, y = project(la, lo, z)
        sx, sy = x - cx + w / 2, y - cy + h / 2
        if not (margin - 1e-6 <= sx <= w - margin + 1e-6 and margin - 1e-6 <= sy <= h - margin + 1e-6):
            return False
    return True


def test_fit_memuat_semua_titik():
    pts = [(b.lat, b.lon) for b in init_model().buses if b.lat is not None and b.lon is not None]
    assert len(pts) > 2
    w, h, m = 800, 600, 48
    view = fit_view(pts, w, h, m)
    assert 1 <= view[2] <= 14
    assert _inside(pts, view, w, h, m)
    assert not _inside(pts, (view[0], view[1], view[2] + 0.25), w, h, m)


def test_fit_satu_titik_dan_kosong():
    lat, lon, z = fit_view([(-0.03, 109.33)], 800, 600)
    assert z == 10
    assert lat == pytest.approx(-0.03, abs=1e-9) and lon == pytest.approx(109.33, abs=1e-9)
    assert fit_view([(1.0, 2.0), (1.0, 2.0)], 800, 600)[2] == 10
    assert fit_view([], 800, 600) == (0, 0, 1.5)


def test_fit_sebaris_dan_batas_zoom():
    # semua titik di satu garis lintang: tidak ada pembagian nol
    assert 1 <= fit_view([(0, 100), (0, 101)], 800, 600)[2] <= 14
    # titik sangat berdekatan dibatasi max_zoom
    assert fit_view([(0, 100), (0, 100.00001)], 800, 600)[2] == 14
    # dunia penuh dibatasi zoom minimum 1
    assert fit_view([(-80, -170), (80, 170)], 200, 150)[2] == 1


def test_metres_per_px():
    # memakai jari-jari bumi yang sama dengan haversine, agar skala konsisten dengan panjang saluran
    assert geo.metres_per_px(0, 0) == pytest.approx(2 * 3.141592653589793 * 6371008.8 / 256, rel=1e-9)
    assert geo.metres_per_px(60, 5) == pytest.approx(geo.metres_per_px(0, 5) / 2, rel=1e-9)

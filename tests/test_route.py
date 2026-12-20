"""Titik dan panjang rute saluran, serta bentuk kamus dan sidik model."""
import json

from nusagrid.core.geo import haversine_km, normalize_geo, polyline_km
from nusagrid.core.model import Bus, Line, Network
from nusagrid.core.route import line_points, line_route_km, site_coords
from nusagrid.engine.postprocess import model_hash


def _net(route=None, lon_b=2.0):
    n = Network()
    n.buses = [Bus("a", "A", 150, "PQ", 2026, site="ga", lat=0.0, lon=0.0), Bus("b", "B", 150, "PQ", 2026, site="gb", lat=0.0, lon=lon_b)]
    n.lines = [Line("L1", "a", "b", 150, 10, None, None, None, None, 2026, route=route)]
    return n


def _maps(n):
    return {b.id: b for b in n.buses}, site_coords(n)


def test_titik_dan_panjang_rute():
    n = _net(route=[(1.0, 1.0)])
    bm, co = _maps(n)
    pts = line_points(n.lines[0], bm, co)
    assert pts == ((0.0, 0.0), (1.0, 1.0), (0.0, 2.0))
    assert line_route_km(n.lines[0], bm, co) == polyline_km(list(pts))
    n = _net()
    bm, co = _maps(n)
    assert line_route_km(n.lines[0], bm, co) == haversine_km(0, 0, 0, 2)


def test_rute_tanpa_koordinat_atau_satu_gi():
    n = _net()
    n.buses[1].lat = n.buses[1].lon = None
    bm, co = _maps(n)
    assert line_points(n.lines[0], bm, co) is None and line_route_km(n.lines[0], bm, co) is None
    n = _net()
    n.buses[1].site = "ga"
    bm, co = _maps(n)
    assert line_points(n.lines[0], bm, co) is None and line_route_km(n.lines[0], bm, co) is None
    assert line_points(Line("X", "a", "zz", 150, 1, None, None, None, None, 2026), bm, co) is None


def test_rute_kamus_bolak_balik():
    n = _net(route=[(1.0, 1.0), (2.0, 1.5)])
    n2 = Network.from_dict(json.loads(json.dumps(n.to_dict())))
    assert n2.lines[0].route == ((1.0, 1.0), (2.0, 1.5))
    assert isinstance(n2.lines[0].route, tuple) and isinstance(n2.lines[0].route[0], tuple)
    assert "route" not in _net().to_dict()["lines"][0]
    assert Line("L", "a", "b", 150, 1, None, None, None, None, 2026, route=[]).route is None


def test_rute_tidak_mengubah_sidik():
    n = _net()
    h = model_hash(n)
    n.lines[0].route = ((1.0, 1.0),)
    assert model_hash(n) == h


def test_normalize_geo():
    assert normalize_geo(90.0, 190.0) == (85.051129, -170.0)
    assert normalize_geo(1.23456789, 110.5) == (1.234568, 110.5)
    assert normalize_geo(0.0, 180.0) == (0.0, -180.0)
    assert normalize_geo(0.0, -180.0) == (0.0, -180.0)
    assert normalize_geo(0.0, 179.9999999) == (0.0, -180.0)

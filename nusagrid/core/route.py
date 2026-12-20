"""Titik dan panjang rute saluran: satu-satunya sumber bagi peta, panel, diagnosis, dan ekspor.

Rute = GI a, titik belok (`Line.route`), GI b, semuanya (lat, lon). Tanpa Qt dan tanpa pandapower.
"""
from __future__ import annotations

from typing import Optional

from .geo import haversine_km, polyline_km


def site_coords(net, sites=None) -> dict:
    """Koordinat bus pertama yang berkoordinat di tiap GI: {site: (lat, lon)}. Dengan `sites`, hanya GI itu."""
    out: dict = {}
    for b in net.buses:
        if (sites is None or b.site in sites) and b.site not in out and b.lat is not None and b.lon is not None:
            out[b.site] = (b.lat, b.lon)
    return out


def line_points(line, bus_map: dict, coords: dict) -> Optional[tuple]:
    """GI a, titik belok, GI b sebagai (lat, lon). None bila ada ujung tanpa koordinat atau bus tidak ada,
    atau kedua ujung di GI yang sama."""
    a, b = bus_map.get(line.a), bus_map.get(line.b)
    if a is None or b is None or a.site == b.site:
        return None
    pa, pb = coords.get(a.site), coords.get(b.site)
    if pa is None or pb is None:
        return None
    return (pa, *(line.route or ()), pb)


def line_route_km(line, bus_map: dict, coords: dict) -> Optional[float]:
    """Panjang rute dalam km (haversine per ruas); tanpa titik belok = jarak lurus. None bila tidak ada titik."""
    pts = line_points(line, bus_map, coords)
    if pts is None:
        return None
    return haversine_km(*pts[0], *pts[-1]) if len(pts) == 2 else polyline_km(list(pts))

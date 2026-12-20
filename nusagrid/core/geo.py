"""Geodesi murni: proyeksi Web Mercator (EPSG:3857), jarak haversine, dan pencocokan tampilan peta.

Tanpa Qt dan tanpa pandapower. Piksel dunia berasal dari pojok kiri atas (180° B, 85,05° LU);
ukuran dunia pada zoom z adalah 256 x 2^z piksel (zoom pecahan diperbolehkan).
"""
from __future__ import annotations

import math

MAX_LAT = 85.0511287798
EARTH_R_KM = 6371.0088
TILE = 256

_DEFAULT_ZOOM_ONE_POINT = 10.0
_DEFAULT_VIEW = (0.0, 0.0, 1.5)


def world_px(zoom: float) -> float:
    """Ukuran sisi dunia dalam piksel pada zoom tertentu."""
    return TILE * 2.0 ** zoom


def _norm_lon(lon: float) -> float:
    return (lon + 180.0) % 360.0 - 180.0


GEO_DECIMALS = 6  # koordinat disimpan 6 desimal (sekitar 0,1 m)


def normalize_geo(lat: float, lon: float) -> tuple[float, float]:
    """Koordinat siap simpan: lintang dipotong ke ±MAX_LAT, bujur dinormalkan ke [-180, 180), keduanya 6 desimal.

    Pembulatan dilakukan setelah penormalan, jadi bujur 179,9999999 dibulatkan ke 180 lalu dikembalikan ke -180.
    """
    lat = round(max(-MAX_LAT, min(MAX_LAT, lat)), GEO_DECIMALS)
    lon = round(_norm_lon(lon), GEO_DECIMALS)
    if lon >= 180.0:
        lon = -180.0
    return lat, lon


def project(lat: float, lon: float, zoom: float) -> tuple[float, float]:
    """(lat, lon) derajat -> piksel dunia (x, y). Lintang dipotong ke ±MAX_LAT, bujur dinormalkan ke [-180, 180)."""
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    lon = _norm_lon(lon)
    size = world_px(zoom)
    x = (lon + 180.0) / 360.0 * size
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1.0 + s) / (1.0 - s)) / (4.0 * math.pi)) * size
    return x, y


def unproject(x: float, y: float, zoom: float) -> tuple[float, float]:
    """Piksel dunia (x, y) -> (lat, lon) derajat."""
    size = world_px(zoom)
    lon = x / size * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / size))))
    return lat, lon


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Jarak lingkaran besar dalam km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * EARTH_R_KM * math.asin(min(1.0, math.sqrt(h)))


def polyline_km(pts: list[tuple[float, float]]) -> float:
    """Panjang polyline dari titik-titik (lat, lon), dalam km."""
    return sum(haversine_km(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:]))


def fit_view(points: list[tuple[float, float]], width_px: float, height_px: float,
             margin_px: float = 48, max_zoom: float = 14) -> tuple[float, float, float]:
    """Tampilan (lat pusat, lon pusat, zoom) yang memuat semua titik (lat, lon) dalam margin.

    Kosong -> peta dunia (0, 0, 1,5); satu titik (atau semua titik sama) -> zoom 10 di titik itu.
    Zoom dibatasi ke [1, max_zoom].
    """
    if not points:
        return _DEFAULT_VIEW
    proj = [project(la, lo, 0) for la, lo in points]
    xs = [p[0] for p in proj]
    ys = [p[1] for p in proj]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    lat, lon = unproject(cx, cy, 0)
    ex, ey = x1 - x0, y1 - y0
    if ex <= 0.0 and ey <= 0.0:
        return lat, lon, min(max(_DEFAULT_ZOOM_ONE_POINT, 1.0), max_zoom)
    avail_w = max(width_px - 2.0 * margin_px, 1.0)
    avail_h = max(height_px - 2.0 * margin_px, 1.0)
    zooms = []
    if ex > 0.0:
        zooms.append(math.log2(avail_w / ex))
    if ey > 0.0:
        zooms.append(math.log2(avail_h / ey))
    return lat, lon, max(1.0, min(max_zoom, min(zooms)))


def metres_per_px(lat: float, zoom: float) -> float:
    """Meter per piksel layar pada lintang dan zoom tertentu."""
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    return 2.0 * math.pi * EARTH_R_KM * 1000.0 * math.cos(math.radians(lat)) / world_px(zoom)

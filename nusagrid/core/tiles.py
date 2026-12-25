"""Lapisan ubin: pemeriksaan templat URL, pembentukan URL, dan ubin yang terlihat.

Tanpa Qt dan tanpa pandapower. Koordinat adegan adalah piksel dunia Web Mercator (lihat core.geo).
"""
from __future__ import annotations

import hashlib
import math
from typing import Optional
from urllib.parse import quote, unquote, urlsplit

from .geo import world_px

OSM_REJECT = ("Server ubin publik OpenStreetMap tidak boleh dipakai aplikasi komersial. "
              "Pakai penyedia ubin dengan kunci API atau berkas MBTiles.")
_OSM_HOST = "tile.openstreetmap.org"
_BAD_SCHEME = "Templat URL harus diawali http:// atau https://."
_NO_HOST = "Templat URL tidak memuat nama server yang sah."


def check_template(url: str) -> Optional[str]:
    """None bila templat sah, atau pesan galat."""
    url = url.strip()
    try:
        parts = urlsplit(url)
        host = unquote(parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return _NO_HOST
    if parts.scheme not in ("http", "https"):
        return _BAD_SCHEME
    if not host:
        return _NO_HOST
    if host == _OSM_HOST or host.endswith("." + _OSM_HOST):
        return OSM_REJECT
    missing = [p for p in ("{z}", "{x}", "{y}") if p not in url]
    if missing:
        return f"Templat URL harus memuat {', '.join(missing)}."
    return None


def tile_url(template: str, z: int, x: int, y: int, key: str = "") -> str:
    """URL satu ubin. Kunci API di-percent-encode."""
    url = template.strip().replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
    return url.replace("{key}", quote(key, safe="-._~"))


def source_id(template: str) -> str:
    """Pengenal sumber untuk cache; dihitung dari templat, jadi tidak bergantung pada kunci API."""
    return hashlib.sha1(template.strip().encode()).hexdigest()[:12]


def tile_zoom(zoom: float, minzoom: int, maxzoom: int) -> int:
    """Zoom ubin untuk zoom tampilan."""
    return max(minzoom, min(maxzoom, round(zoom)))


def layer_zoom(zoom: float, minzoom: int, maxzoom: int) -> Optional[int]:
    """Zoom ubin yang digambar lapisan, atau None bila zoom tampilan lebih dari satu tingkat di bawah minzoom.

    Jauh di bawah minzoom ubin minzoom yang menutup layar berjumlah ribuan (16x per sumbu pada selisih 4); lapisan
    tidak menggambar dan tidak meminta apa pun, dan peta dasar yang terlihat. Pada minzoom - 1 (setelah dibulatkan)
    ubin minzoom tetap digambar: karena zoom tampilan dibulatkan, zoom tampilan bisa sampai minzoom - 1,5, jadi
    ubinnya paling banyak sekitar 2,8x (2 ** 1,5) per sumbu dibanding ubin selebar 256 px."""
    if round(zoom) < minzoom - 1:
        return None
    return tile_zoom(zoom, minzoom, maxzoom)


def tile_rect(z: int, x: int, y: int, scene_zoom: float) -> tuple[float, float, float]:
    """(kiri, atas, sisi) ubin dalam koordinat adegan."""
    side = world_px(scene_zoom) / 2 ** z
    return x * side, y * side, side


def visible_tiles(x0: float, y0: float, x1: float, y1: float, scene_zoom: float,
                  z: int) -> list[tuple[int, int, int]]:
    """Ubin (z, x, y) yang menyentuh persegi adegan, diurutkan dari tengah persegi keluar."""
    n = 2 ** z
    side = world_px(scene_zoom) / n
    cols = range(max(0, math.floor(x0 / side)), min(n, math.ceil(x1 / side)))
    rows = range(max(0, math.floor(y0 / side)), min(n, math.ceil(y1 / side)))
    cx, cy = (x0 + x1) / 2 / side - 0.5, (y0 + y1) / 2 / side - 0.5
    return sorted(((z, x, y) for x in cols for y in rows),
                  key=lambda t: (t[1] - cx) ** 2 + (t[2] - cy) ** 2)

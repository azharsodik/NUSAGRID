"""Pengaturan lapisan ubin: disimpan di QSettings pengguna, tidak pernah di berkas model.

Kunci API hanya disimpan di sini dan hanya dikirim ke server ubin yang diatur pengguna.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass

from PySide6.QtCore import QSettings, QStandardPaths

from nusagrid.core.tile_store import CACHE_MB_RANGE, DEFAULT_CACHE_MB

MODES = ("none", "xyz", "mbtiles")
OPACITY_RANGE = (30, 100)
MAXZOOM_RANGE = (0, 22)
CACHE_ENV = "NUSAGRID_TILE_CACHE"


@dataclass
class TileSettings:
    mode: str = "none"  # "none", "xyz" atau "mbtiles"
    url: str = ""
    key: str = ""
    attribution: str = ""
    maxzoom: int = 19
    mbtiles: str = ""
    opacity: int = 100
    offline: bool = False
    cache_mb: int = DEFAULT_CACHE_MB

    def __repr__(self) -> str:  # kunci API tidak boleh muncul di log atau pesan galat
        return (f"TileSettings(mode={self.mode!r}, url={self.url!r}, key={'***' if self.key else ''!r}, "
                f"attribution={self.attribution!r}, maxzoom={self.maxzoom}, mbtiles={self.mbtiles!r}, "
                f"opacity={self.opacity}, offline={self.offline}, cache_mb={self.cache_mb})")


def _str(s: QSettings, key: str, default: str = "") -> str:
    v = s.value(key, default)
    return default if v is None else str(v)


def _int(s: QSettings, key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(s.value(key, default))
    except (TypeError, ValueError):
        return default
    return v if lo <= v <= hi else default


def _bool(s: QSettings, key: str, default: bool) -> bool:
    v = s.value(key, default)
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes")
    try:
        return bool(int(v))
    except (TypeError, ValueError):
        return default


def load_tile_settings(s: QSettings) -> TileSettings:
    """Pengaturan dari QSettings. Nilai yang salah atau di luar rentang diganti nilai bawaan."""
    d = TileSettings()
    mode = _str(s, "tiles/mode", d.mode)
    return TileSettings(
        mode=mode if mode in MODES else d.mode,
        url=_str(s, "tiles/url"),
        key=_str(s, "tiles/key"),
        attribution=_str(s, "tiles/attribution"),
        maxzoom=_int(s, "tiles/maxzoom", d.maxzoom, *MAXZOOM_RANGE),
        mbtiles=_str(s, "tiles/mbtiles"),
        opacity=_int(s, "tiles/opacity", d.opacity, *OPACITY_RANGE),
        offline=_bool(s, "tiles/offline", d.offline),
        cache_mb=_int(s, "tiles/cacheMB", d.cache_mb, *CACHE_MB_RANGE),
    )


def save_tile_settings(s: QSettings, t: TileSettings) -> None:
    s.setValue("tiles/mode", t.mode)
    s.setValue("tiles/url", t.url)
    s.setValue("tiles/key", t.key)
    s.setValue("tiles/attribution", t.attribution)
    s.setValue("tiles/maxzoom", int(t.maxzoom))
    s.setValue("tiles/mbtiles", t.mbtiles)
    s.setValue("tiles/opacity", int(t.opacity))
    s.setValue("tiles/offline", bool(t.offline))
    s.setValue("tiles/cacheMB", int(t.cache_mb))


def cache_path() -> str:
    """Berkas cache ubin. ``NUSAGRID_TILE_CACHE`` (path berkas) menggantikan lokasi bawaan."""
    env = os.environ.get(CACHE_ENV, "").strip()
    if env:
        return env
    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
    return os.path.join(folder or os.path.join(tempfile.gettempdir(), "NUSAGRID"), "tiles.sqlite")

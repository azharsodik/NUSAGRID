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
"""
from __future__ import annotations

import gzip
import json
import operator
from dataclasses import dataclass, field
from itertools import accumulate, repeat
from pathlib import Path

ASSET_PATH = Path(__file__).resolve().parent.parent / "assets" / "basemap" / "ne.json.gz"
KINDS = ("land", "lake", "river", "border", "province", "city")
ATTRIBUTION = "Peta dasar: Natural Earth"

_FORMAT = 1
_GEOM = {"land": "polygon", "lake": "polygon", "river": "line", "border": "line",
         "province": "line", "city": "point"}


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


class Basemap:
    """Fitur peta dasar per jenis dan tingkat detail; dibuat oleh load()."""

    def __init__(self, layers: dict[str, dict[str, list[Feature]]]):
        self._layers = layers

    def features(self, kind: str, zoom: float) -> list[Feature]:
        """Fitur jenis `kind` yang tampil pada zoom tampilan (LOD dan ambang zoom kota diterapkan)."""
        lod = _lod(kind, zoom)
        if lod is None:
            return []
        feats = self._layers.get(kind, {}).get(lod, [])
        if kind == "city":
            return [f for f in feats if zoom >= _city_min_zoom(f.rank)]
        return list(feats)

    def query(self, kind: str, zoom: float, bbox: tuple[float, float, float, float]) -> list[Feature]:
        """Seperti features(), tetapi hanya fitur yang kotaknya beririsan dengan bbox (lat_min, lon_min, lat_max, lon_max)."""
        la0, lo0, la1, lo1 = bbox
        return [f for f in self.features(kind, zoom)
                if f.bbox[0] <= la1 and la0 <= f.bbox[2] and f.bbox[1] <= lo1 and lo0 <= f.bbox[3]]


def _build(doc: dict) -> Basemap:
    if doc.get("format") != _FORMAT:
        raise ValueError(f"format aset peta dasar tidak dikenal: {doc.get('format')!r}")
    scale = float(doc["scale"])
    layers: dict[str, dict[str, list[Feature]]] = {}
    for kind, lods in doc["layers"].items():
        geom = _GEOM[kind]
        for lod, items in lods.items():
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
            layers.setdefault(kind, {})[lod] = feats
    return Basemap(layers)


_CACHE: Basemap | None = None


def load() -> Basemap:
    """Muat peta dasar bawaan sekali; panggilan berikutnya mengembalikan objek yang sama."""
    global _CACHE
    if _CACHE is None:
        with gzip.open(ASSET_PATH, "rt", encoding="utf-8") as f:
            _CACHE = _build(json.load(f))
    return _CACHE

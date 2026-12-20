"""Membuat aset peta dasar bawaan nusagrid/assets/basemap/ne.json.gz dari Natural Earth (domain publik).

Hanya pengembang yang perlu menjalankannya, dan hanya bila aset harus dibuat ulang (butuh internet):

    python tools/build_basemap.py --out nusagrid/assets/basemap/ne.json.gz [--cache DIR]

GeoJSON sumber diunduh dari repositori nvkelso/natural-earth-vector ke folder cache (bawaan: folder sementara),
batas provinsi disederhanakan Douglas-Peucker 0,01 derajat, koordinat dibulatkan ke 1e-4 derajat, lalu ditulis
sebagai JSON gzip. Bila ukuran melewati 15 MB, lapisan 10m daratan, batas negara, danau, dan sungai
disederhanakan bertahap (0,001 sampai 0,005 derajat) sampai muat; toleransinya dicatat di LICENSE.txt.
Aplikasi tidak pernah menjalankan skrip ini dan tidak pernah mengunduh apa pun.

Format aset (format 1), dibaca oleh nusagrid/core/basemap.py:
    {"format": 1, "scale": 10000, "layers": {jenis: {lod: [fitur, ...]}}}
    - poligon: daftar cincin; cincin dan garis: daftar bilangan bulat datar
      [lat0, lon0, dlat1, dlon1, ...] dalam 1e-4 derajat, selisih terhadap titik sebelumnya
      (cincin tanpa mengulang titik pertama);
    - kota: [nama, scalerank, lat, lon] dengan lat/lon bilangan bulat 1e-4 derajat.
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
import tempfile
import urllib.request
from pathlib import Path

SOURCE_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/{name}.geojson"
SCALE = 10000
MAX_BYTES = 15 * 1024 * 1024
PROVINCE_TOL = 0.01
FALLBACK_TOLS = (0.001, 0.002, 0.003, 0.004, 0.005)

# (jenis, lod, nama berkas, geometri)
SOURCES = [
    ("land", "110m", "ne_110m_land", "polygon"),
    ("land", "50m", "ne_50m_land", "polygon"),
    ("land", "10m", "ne_10m_land", "polygon"),
    ("lake", "50m", "ne_50m_lakes", "polygon"),
    ("lake", "10m", "ne_10m_lakes", "polygon"),
    ("river", "50m", "ne_50m_rivers_lake_centerlines", "line"),
    ("river", "10m", "ne_10m_rivers_lake_centerlines", "line"),
    ("border", "110m", "ne_110m_admin_0_boundary_lines_land", "line"),
    ("border", "50m", "ne_50m_admin_0_boundary_lines_land", "line"),
    ("border", "10m", "ne_10m_admin_0_boundary_lines_land", "line"),
    ("province", "10m", "ne_10m_admin_1_states_provinces_lines", "line"),
    ("city", "10m", "ne_10m_populated_places_simple", "point"),
]
# Lapisan yang disederhanakan bila ukuran melewati batas.
FALLBACK_LAYERS = {("land", "10m"), ("border", "10m"), ("lake", "10m"), ("river", "10m")}


def download(name: str, cache: Path) -> dict:
    path = cache / f"{name}.geojson"
    if not path.exists():
        url = SOURCE_URL.format(name=name)
        print(f"  unduh {url}", flush=True)
        with urllib.request.urlopen(url, timeout=120) as resp:
            data = resp.read()
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _seg_dist2(p, a, b) -> float:
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    px, py = p[0] - ax, p[1] - ay
    d2 = dx * dx + dy * dy
    if d2 > 0.0:
        t = max(0.0, min(1.0, (px * dx + py * dy) / d2))
        px -= t * dx
        py -= t * dy
    return px * px + py * py


def douglas_peucker(pts: list, tol: float) -> list:
    """Douglas-Peucker iteratif; titik pertama dan terakhir selalu dipertahankan (juga untuk cincin tertutup)."""
    n = len(pts)
    if n < 3 or tol <= 0.0:
        return list(pts)
    keep = [False] * n
    keep[0] = keep[-1] = True
    tol2 = tol * tol
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b = pts[i], pts[j]
        best, best_d = -1, tol2
        for k in range(i + 1, j):
            d = _seg_dist2(pts[k], a, b)
            if d > best_d:
                best, best_d = k, d
        if best >= 0:
            keep[best] = True
            stack.append((i, best))
            stack.append((best, j))
    return [p for p, k in zip(pts, keep) if k]


def _round_dedupe(pts: list) -> list[tuple[int, int]]:
    """GeoJSON [lon, lat] -> [(lat, lon)] bilangan bulat 1e-4 derajat, tanpa titik berurutan kembar."""
    out: list[tuple[int, int]] = []
    for lon, lat, *_ in pts:
        q = (round(lat * SCALE), round(lon * SCALE))
        if not out or out[-1] != q:
            out.append(q)
    return out


def _delta(pts: list[tuple[int, int]]) -> list[int]:
    flat: list[int] = []
    plat = plon = 0
    for lat, lon in pts:
        flat.append(lat - plat)
        flat.append(lon - plon)
        plat, plon = lat, lon
    return flat


def _encode_ring(ring: list, tol: float) -> list[int] | None:
    pts = _round_dedupe(douglas_peucker(ring, tol))
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3:
        return None
    return _delta(pts)


def _encode_line(line: list, tol: float) -> list[int] | None:
    pts = _round_dedupe(douglas_peucker(line, tol))
    if len(pts) < 2:
        return None
    return _delta(pts)


def _geoms(feature: dict, single: str, multi: str) -> list:
    g = feature.get("geometry") or {}
    if g.get("type") == single:
        return [g["coordinates"]]
    if g.get("type") == multi:
        return list(g["coordinates"])
    return []


def encode_layer(gj: dict, geom: str, tol: float) -> list:
    out: list = []
    for feat in gj["features"]:
        if geom == "polygon":
            for poly in _geoms(feat, "Polygon", "MultiPolygon"):
                if not poly:
                    continue
                outer = _encode_ring(poly[0], tol)
                if outer is None:
                    continue
                rings = [outer]
                for hole in poly[1:]:
                    r = _encode_ring(hole, tol)
                    if r is not None:
                        rings.append(r)
                out.append(rings)
        elif geom == "line":
            for line in _geoms(feat, "LineString", "MultiLineString"):
                enc = _encode_line(line, tol)
                if enc is not None:
                    out.append(enc)
        else:
            g = feat.get("geometry") or {}
            if g.get("type") != "Point":
                continue
            props = feat.get("properties") or {}
            lon, lat = g["coordinates"][:2]
            out.append([str(props.get("name") or ""), int(props.get("scalerank") or 0),
                        round(lat * SCALE), round(lon * SCALE)])
    return out


def _compress(doc: dict) -> bytes:
    raw = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return gzip.compress(raw, compresslevel=9, mtime=0)


def build(cache: Path) -> tuple[bytes, float, dict]:
    sources = {}
    for kind, lod, name, geom in SOURCES:
        sources[(kind, lod)] = (download(name, cache), geom)

    def layers_for(fallback_tol: float) -> dict:
        layers: dict = {}
        for kind, lod, _name, geom in SOURCES:
            gj, _ = sources[(kind, lod)]
            if kind == "province":
                tol = PROVINCE_TOL
            elif (kind, lod) in FALLBACK_LAYERS:
                tol = fallback_tol
            else:
                tol = 0.0
            layers.setdefault(kind, {})[lod] = encode_layer(gj, geom, tol)
        return layers

    for tol in (0.0, *FALLBACK_TOLS):
        layers = layers_for(tol)
        data = _compress({"format": 1, "scale": SCALE, "layers": layers})
        print(f"toleransi Douglas-Peucker 10m = {tol:g} derajat: {len(data) / 1048576:.2f} MB", flush=True)
        if len(data) <= MAX_BYTES:
            return data, tol, layers
    raise SystemExit(f"GAGAL: aset {len(data) / 1048576:.2f} MB melewati batas 15 MB "
                     f"meski disederhanakan {FALLBACK_TOLS[-1]:g} derajat.")


def license_text(tol: float) -> str:
    lines = [
        "Peta dasar bawaan NUSAGRID (ne.json.gz)",
        "",
        "Sumber: Natural Earth (https://www.naturalearthdata.com/), lewat repositori",
        "https://github.com/nvkelso/natural-earth-vector (berkas geojson/<nama>.geojson).",
        "Natural Earth berstatus domain publik: \"All versions of Natural Earth raster + vector map",
        "data found on this website are in the public domain. You may use the maps in any manner,",
        "including modifying the content and design, electronic dissemination, and offset printing.\"",
        "Atribusi tidak diwajibkan; NUSAGRID tetap menampilkan \"Peta dasar: Natural Earth\".",
        "",
        "Berkas sumber:",
    ]
    lines += [f"  {name}.geojson" for _k, _l, name, _g in SOURCES]
    lines += [
        "",
        "Pengolahan (tools/build_basemap.py):",
        f"  - batas provinsi disederhanakan Douglas-Peucker {PROVINCE_TOL:g} derajat;",
        "  - daratan, batas negara, danau, dan sungai 10m disederhanakan Douglas-Peucker "
        + (f"{tol:g} derajat" if tol > 0 else "0 derajat (tidak disederhanakan)") + ";",
        "  - koordinat dibulatkan ke 1e-4 derajat; cincin < 3 titik dan garis < 2 titik dibuang;",
        "  - atribut yang disimpan hanya name dan scalerank untuk kota.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True, type=Path, help="berkas keluaran ne.json.gz")
    ap.add_argument("--cache", type=Path, default=None, help="folder unduhan GeoJSON (bawaan: folder sementara)")
    args = ap.parse_args(argv)
    cache = args.cache or Path(tempfile.gettempdir()) / "nusagrid-natural-earth"
    cache.mkdir(parents=True, exist_ok=True)

    data, tol, layers = build(cache)
    for kind, lods in layers.items():
        for lod, feats in lods.items():
            size = len(_compress({kind: {lod: feats}}))
            print(f"  {kind:9s} {lod:5s} {len(feats):7d} fitur  {size / 1024:9.1f} KB")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(data)
    (args.out.parent / "LICENSE.txt").write_text(license_text(tol), encoding="utf-8", newline="\n")
    print(f"total {len(data) / 1048576:.2f} MB -> {args.out} (toleransi 10m {tol:g} derajat)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

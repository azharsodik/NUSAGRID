"""Geometri garis bersiku di layar, tanpa widget: panjang, titik pada pecahan panjang, geser sejajar, potong ke
persegi, dan ruas terdekat. Titik = (x, y) dalam piksel; ruas berpanjang nol dilewati di mana perlu.
"""
from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QRectF

MITER_LIMIT = 2.0  # sudut geser sejajar: titik miter paling jauh MITER_LIMIT x |d| dari sudut, selebihnya dipotong


def _dedupe(pts) -> list:
    """Titik tanpa kembaran berurutan (ruas nol dibuang)."""
    out: list = []
    for p in pts:
        q = (float(p[0]), float(p[1]))
        if not out or q != out[-1]:
            out.append(q)
    return out


def length(pts) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def point_at(pts, t: float) -> tuple[tuple, tuple]:
    """(titik, normal satuan) pada pecahan panjang `t` (0..1). Normal = arah jalan diputar ke (-dy, dx); garis tanpa
    panjang memberi titik pertamanya dan normal (0, 1)."""
    t = max(0.0, min(1.0, t))
    target = t * length(pts)
    acc = 0.0
    last = None
    for a, b in zip(pts, pts[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy)
        if n == 0.0:
            continue
        last = (a, dx, dy, n)
        if acc + n >= target:
            u = (target - acc) / n
            return (a[0] + dx * u, a[1] + dy * u), (-dy / n, dx / n)
        acc += n
    if last is None:
        return (float(pts[0][0]), float(pts[0][1])), (0.0, 1.0)
    a, dx, dy, n = last  # sisa pembulatan: ujung garis
    return (a[0] + dx, a[1] + dy), (-dy / n, dx / n)


def offset(pts, d: float) -> list:
    """Garis sejajar sejauh `d` px ke arah normal (lihat point_at). Sudut disambung miter; bila titik miter lebih
    jauh dari MITER_LIMIT x |d| dari sudutnya, sudut dipotong dengan dua titik."""
    q = _dedupe(pts)
    if len(q) < 2 or d == 0.0:
        return q
    normals = []
    for a, b in zip(q, q[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy)
        normals.append((-dy / n, dx / n))
    out = [(q[0][0] + normals[0][0] * d, q[0][1] + normals[0][1] * d)]
    for i in range(1, len(q) - 1):
        (ax, ay), (bx, by) = normals[i - 1], normals[i]
        mx, my = ax + bx, ay + by
        m2 = mx * mx + my * my  # = 4 cos^2(setengah sudut belok)
        x, y = q[i]
        if m2 * MITER_LIMIT * MITER_LIMIT >= 4.0:  # panjang miter |d| / cos <= MITER_LIMIT x |d|
            k = 2.0 * d / m2
            out.append((x + mx * k, y + my * k))
        else:
            out.append((x + ax * d, y + ay * d))
            out.append((x + bx * d, y + by * d))
    out.append((q[-1][0] + normals[-1][0] * d, q[-1][1] + normals[-1][1] * d))
    return out


def _clip_t(a, b, rect: QRectF):
    """(t0, t1) bagian ruas a-b di dalam `rect` (Liang-Barsky), atau None."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for q, e in ((a[0] - rect.left(), -dx), (rect.right() - a[0], dx), (a[1] - rect.top(), -dy), (rect.bottom() - a[1], dy)):
        if e == 0:
            if q < 0:
                return None
            continue
        t = q / e
        if e < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return None
    return t0, t1


def clip_spans(pts, rect: QRectF) -> list:
    """Potongan bersambung di dalam `rect`: [(panjang dari awal garis ke awal potongan, titik)].
    Ruas berurutan yang tetap di dalam `rect` menyambung dalam satu potongan."""
    out: list = []
    cur = None
    acc = 0.0
    for a, b in zip(pts, pts[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy)
        ts = _clip_t(a, b, rect)
        if ts is None:
            cur = None
        else:
            t0, t1 = ts
            start = (float(a[0]), float(a[1])) if t0 == 0.0 else (a[0] + dx * t0, a[1] + dy * t0)
            end = (float(b[0]), float(b[1])) if t1 == 1.0 else (a[0] + dx * t1, a[1] + dy * t1)
            if cur is not None and t0 == 0.0:
                cur[1].append(end)
            else:
                cur = [acc + n * t0, [start, end]]
                out.append(cur)
            if t1 != 1.0:
                cur = None
        acc += n
    return [tuple(c) for c in out]


def clip(pts, rect: QRectF) -> list[list]:
    """Potongan bersambung garis di dalam `rect`, masing-masing daftar titik."""
    return [piece for _s, piece in clip_spans(pts, rect)]


def strokes(pts, ext: float, dash: Optional[tuple] = None, s0: float = 0.0) -> list:
    """Garis sebagai ruas lepas [(a, b)] untuk digambar dengan pena berujung datar: Qt menggambar path yang subpath-nya
    satu ruas jauh lebih cepat daripada path yang memuat satu saja subpath bersiku (terukur: 2.000 saluran empat ruas
    sekitar 50 ms per bingkai, dibanding 4 ms sebagai ruas lepas). Di titik belok tiap ruas diperpanjang `ext`
    (setengah tebal pena) supaya sudutnya tetap tertutup; ujung garis tidak diperpanjang.

    Dengan `dash` = (panjang garis, periode) hanya bagian bergaris pola putus-putus yang dihasilkan, dihitung dari
    panjang `s0` di titik pertama (panjang dari awal saluran sampai awal potongan): pola menyambung di titik belok dan
    tidak bergeser saat garis dipotong ulang."""
    segs = []
    for a, b in zip(pts, pts[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy)
        if n > 0.0:
            segs.append((a, dx / n, dy / n, n))
    out: list = []
    last = len(segs) - 1
    s = s0
    for j, (a, ux, uy, n) in enumerate(segs):
        if dash is None:
            spans = [(0.0, n)]
        else:
            on, period = dash
            spans = []
            k = math.floor(s / period)
            while k * period < s + n:
                lo, hi = max(k * period - s, 0.0), min(k * period + on - s, n)
                if hi > lo:
                    spans.append((lo, hi))
                k += 1
        for lo, hi in spans:
            if lo == 0.0 and j > 0:
                lo = -ext
            if hi == n and j < last:
                hi = n + ext
            out.append(((a[0] + ux * lo, a[1] + uy * lo), (a[0] + ux * hi, a[1] + uy * hi)))
        s += n
    return out


def nearest_segment(pts, p) -> int:
    """Indeks ruas `pts` yang terdekat ke titik `p` (seri: ruas pertama)."""
    best, best_d = 0, math.inf
    for i, (a, b) in enumerate(zip(pts, pts[1:])):
        dx, dy = b[0] - a[0], b[1] - a[1]
        n2 = dx * dx + dy * dy
        u = 0.0 if n2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n2))
        d = math.hypot(p[0] - a[0] - dx * u, p[1] - a[1] - dy * u)
        if d < best_d:
            best, best_d = i, d
    return best

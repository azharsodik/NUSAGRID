"""Geometri garis bersiku di layar (nusagrid.ui.polyline): panjang, titik pada pecahan panjang, geser sejajar,
potong ke persegi, dan ruas terdekat. Diuji pada garis lurus, garis L, dan garis dengan ruas nol."""
import math

import pytest
from PySide6.QtCore import QRectF

from nusagrid.ui.polyline import clip, length, nearest_segment, offset, point_at, strokes

STRAIGHT = [(0.0, 0.0), (10.0, 0.0)]
L = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0)]
ZERO = [(0.0, 0.0), (10.0, 0.0), (10.0, 0.0), (10.0, 10.0)]  # garis L dengan ruas nol di sikunya


def flat(pts) -> list:
    """Titik-titik sebagai satu daftar angka, untuk pytest.approx."""
    return [v for q in pts for v in q]


def line_dist(p, a, b) -> float:
    """Jarak `p` ke garis tak hingga melalui a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    return abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / math.hypot(dx, dy)


def test_panjang():
    assert length(STRAIGHT) == 10.0
    assert length(L) == 20.0
    assert length(ZERO) == 20.0
    assert length([(3.0, 4.0)]) == 0.0


def test_titik_pada_pecahan_panjang():
    assert point_at(STRAIGHT, 0.25) == ((2.5, 0.0), (0.0, 1.0))
    (x, y), _n = point_at(L, 0.5)
    assert (x, y) == pytest.approx((10.0, 0.0))
    assert point_at(L, 0.75)[0] == pytest.approx((10.0, 5.0))
    assert point_at(L, 0.75)[1] == pytest.approx((-1.0, 0.0))  # normal satuan ruas kedua
    assert point_at(L, 0.0)[0] == (0.0, 0.0) and point_at(L, 1.0)[0] == pytest.approx((10.0, 10.0))
    assert point_at(ZERO, 0.75) == point_at(L, 0.75)  # ruas nol dilewati
    p, n = point_at([(5.0, 5.0), (5.0, 5.0)], 0.5)  # garis tanpa panjang: titiknya, normal tetap satuan
    assert p == (5.0, 5.0) and math.hypot(*n) == pytest.approx(1.0)


@pytest.mark.parametrize("pts", [STRAIGHT, L, ZERO])
@pytest.mark.parametrize("d", [2.0, -2.0])
def test_geser_sejajar_berjarak_d_dari_tiap_ruas(pts, d):
    out = offset(pts, d)
    segs = [(a, b) for a, b in zip(pts, pts[1:]) if a != b]
    assert len(out) == len(segs) + 1  # sudut siku di bawah batas miter: satu titik per sudut
    for (a, b), (p, q) in zip(segs, zip(out, out[1:])):
        assert line_dist(p, a, b) == pytest.approx(abs(d)) and line_dist(q, a, b) == pytest.approx(abs(d))


def test_geser_garis_l_miter_dan_sisi():
    assert flat(offset(L, 2.0)) == pytest.approx(flat([(0.0, 2.0), (8.0, 2.0), (8.0, 10.0)]))  # ke kiri arah jalan (normal (-dy, dx))
    assert flat(offset(L, -2.0)) == pytest.approx(flat([(0.0, -2.0), (12.0, -2.0), (12.0, 10.0)]))
    assert offset(L, 0.0) == L


def test_geser_sudut_tajam_dibatasi_miter():
    """Sudut yang sangat tajam: titik miter akan jauh sekali; di atas 2 x |d| sudut dipotong (dua titik)."""
    sharp = [(0.0, 0.0), (100.0, 0.0), (0.0, 5.0)]
    out = offset(sharp, 2.0)
    assert len(out) == 4
    assert all(math.hypot(p[0] - 100.0, p[1]) == pytest.approx(2.0) for p in out[1:3])  # tiap ruas tetap berjarak 2
    assert line_dist(out[0], *sharp[:2]) == pytest.approx(2.0) and line_dist(out[3], *sharp[1:]) == pytest.approx(2.0)


def test_potong_garis_yang_keluar_lalu_masuk_lagi():
    rect = QRectF(0, 0, 10, 10)
    u = [(2.0, 2.0), (2.0, 20.0), (8.0, 20.0), (8.0, 2.0)]  # keluar lewat bawah, masuk lagi
    pieces = clip(u, rect)
    assert len(pieces) == 2
    assert flat(pieces[0]) == pytest.approx(flat([(2.0, 2.0), (2.0, 10.0)]))
    assert flat(pieces[1]) == pytest.approx(flat([(8.0, 10.0), (8.0, 2.0)]))


def test_potong_menyambung_ruas_berurutan():
    rect = QRectF(-1, -1, 20, 20)
    assert clip(L, rect) == [L]  # seluruhnya di dalam: satu potongan dengan semua titik
    assert clip(ZERO, rect) == [ZERO]
    out = clip([(-10.0, 0.0), (5.0, 0.0), (5.0, 5.0), (30.0, 5.0)], QRectF(0, -1, 10, 10))
    assert len(out) == 1 and flat(out[0]) == pytest.approx(flat([(0.0, 0.0), (5.0, 0.0), (5.0, 5.0), (10.0, 5.0)]))
    assert clip(L, QRectF(50, 50, 10, 10)) == []


def test_ruas_terdekat():
    assert nearest_segment(STRAIGHT, (5.0, 3.0)) == 0
    assert nearest_segment(L, (2.0, 1.0)) == 0
    assert nearest_segment(L, (11.0, 8.0)) == 1
    assert nearest_segment(ZERO, (11.0, 8.0)) == 2  # indeks ruas dalam `pts`, ruas nol ikut dihitung


def test_ruas_lepas_garis_penuh_diperpanjang_di_titik_belok():
    assert strokes(STRAIGHT, 1.0) == [((0.0, 0.0), (10.0, 0.0))]  # ujung garis tidak diperpanjang
    assert strokes(L, 1.0) == [((0.0, 0.0), (11.0, 0.0)), ((10.0, -1.0), (10.0, 10.0))]
    assert strokes(ZERO, 1.0) == strokes(L, 1.0)


def test_ruas_lepas_pola_putus_menyambung_di_titik_belok():
    """Pola (3 garis, periode 5) dihitung dari panjang kumulatif: garis yang melewati siku berlanjut di ruas berikutnya."""
    assert strokes(L, 0.0, (3.0, 5.0)) == [((0.0, 0.0), (3.0, 0.0)), ((5.0, 0.0), (8.0, 0.0)),
                                            ((10.0, 0.0), (10.0, 3.0)), ((10.0, 5.0), (10.0, 8.0))]
    got = strokes(L, 0.0, (3.0, 5.0), s0=2.0)  # potongan yang mulai 2 px setelah awal saluran
    assert got == [((0.0, 0.0), (1.0, 0.0)), ((3.0, 0.0), (6.0, 0.0)), ((8.0, 0.0), (10.0, 0.0)),
                   ((10.0, 0.0), (10.0, 1.0)), ((10.0, 3.0), (10.0, 6.0)), ((10.0, 8.0), (10.0, 10.0))]

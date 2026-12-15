"""Uji acak berbenih untuk "Perbaiki semua": kesalahan tunggal dan pasangan disuntikkan ke model contoh plus feeder
20 kV, lalu semua patch berkeyakinan tinggi diterapkan bersama.

Syarat yang dikunci:
- setiap nilai yang diubah patch tinggi sama dengan nilai asli sebelum kesalahan disuntikkan;
- tidak ada dua patch tinggi yang mengubah kolom yang sama (jenis, id, kolom);
- patch tinggi hanya berisi operasi "set", dan Document.apply_patches menerimanya bersama.

Versi bawaan (sekitar 6 detik) menjalankan semua kesalahan tunggal pada 2026 dan 2035 serta 3.000 pasangan acak
pada 2026. Versi lengkap (NUSAGRID_PERF=1) menjalankan 6.000 pasangan pada kedua tahun.
"""
import itertools
import random

import pytest

from nusagrid.core.diagnose import diagnose
from nusagrid.core.document import Document
from nusagrid.core.model import Bus, Line, Load
from nusagrid.core.sample import init_model
from test_diagnose import _feeder

SEED = 20261213


def _base():
    n = _feeder(init_model())
    for t in n.trafos:
        if t.id in ("T-01", "T-02"):
            t.kv_hv, t.kv_lv = 275, 150
    n.loads.append(Load("D-21", "Beban D2", "d2", 8.0, 0.9))
    n.loads.append(Load("D-22", "Beban D3", "d3", 0.5, 0.9))
    # bus rencana berbeban: pada 2026 DG01 belum bisa memeriksa silang kV-nya, pada 2035 sudah
    n.buses.append(Bus("pl", "GI Rencana", 150, "PQ", 2030))
    n.lines.append(Line("L-PL", "pnk", "pl", 150, 20.0, "hawk", 0.119, 0.397, 200.0, 2030))
    n.loads.append(Load("D-PL", "Beban rencana", "pl", 250.0, 0.9))
    return n


def _mutations(n) -> list:
    """(jenis, id, kolom, nilai salah): salah skala, salah ketik tegangan, dan konduktor tertukar."""
    out = []
    for b in n.buses:
        for f in (1000, 0.001, 0.1, 10):
            out.append(("bus", b.id, "kv", b.kv * f))
        for alt in (20, 150, 275, 0.5, 0.4):
            if alt != b.kv:
                out.append(("bus", b.id, "kv", alt))
    for l in n.lines:
        for fld in ("kv", "len", "r", "x", "rate"):
            v = getattr(l, fld)
            if v is None:
                continue
            for f in (1000, 0.001, 100, 0.01):
                out.append(("line", l.id, fld, v * f))
        for alt in (20, 150, 275):
            if alt != l.kv:
                out.append(("line", l.id, "kv", alt))
        for c in ("hawk", "dove", "zebra", "xlpe", "aaac-150"):
            if c != l.cond:
                out.append(("line", l.id, "cond", c))
    for d in n.loads:
        for f in (1000, 0.001, 100):
            out.append(("load", d.id, "mw", d.mw * f))
        out.append(("load", d.id, "pf", d.pf * 100))
    for t in n.trafos:
        out.append(("trafo", t.id, "vk", t.vk / 100))
        out.append(("trafo", t.id, "vk", t.vk * 100))
        if t.kv_hv:
            out.append(("trafo", t.id, "kv_hv", t.kv_lv))
    return out


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 1e-6 * max(1.0, abs(b))
    return a == b


def _check(muts, n0, year) -> list:
    """Daftar pelanggaran untuk satu kombinasi kesalahan; kosong bila semua patch tinggi benar."""
    n = n0.clone()
    for kind, ident, field, value in muts:
        setattr(n.get(kind, ident), field, value)
    high = [i for i in diagnose(n, year) if i.confidence == "tinggi" and i.patch is not None]
    if not high:
        return []
    bad = []
    seen: dict = {}
    for i in high:
        for op in i.patch.ops:
            if op.action != "set":
                bad.append((muts, year, i.rule, "bukan set", op.action, op.kind, op.id))
                continue
            key = (op.kind, op.id, op.field)
            if key in seen:
                bad.append((muts, year, "dua patch tinggi pada kolom sama", key, seen[key], i.rule))
            seen[key] = i.rule
            orig = getattr(n0.get(op.kind, op.id), op.field, None)
            if not _same(op.new, orig):
                bad.append((muts, year, i.rule, key, f"{op.old} -> {op.new}, asli {orig}"))
    if not bad and not Document(n.clone(), year, sample=False).apply_patches([i.patch for i in high], "uji"):
        bad.append((muts, year, "apply_patches menolak", [(i.rule, i.id) for i in high]))
    return bad


def _run(years_pairs: dict) -> list:
    n0 = _base()
    for year in years_pairs:
        assert not [i for i in diagnose(n0, year) if i.confidence in ("tinggi", "sedang")], year
    ms = _mutations(n0)
    pairs = [p for p in itertools.combinations(ms, 2) if p[0][:3] != p[1][:3]]
    random.Random(SEED).shuffle(pairs)
    bad = []
    for year, n_pairs in years_pairs.items():
        for m in ms:
            bad += _check([m], n0, year)
        for p in pairs[:n_pairs]:
            bad += _check(list(p), n0, year)
    return bad


def test_perbaiki_semua_tinggi_mengembalikan_nilai_asli():
    bad = _run({2026: 3000, 2035: 0})
    assert bad == [], bad[:10]


@pytest.mark.slow
def test_perbaiki_semua_tinggi_mengembalikan_nilai_asli_lengkap():
    bad = _run({2026: 6000, 2035: 6000})
    assert bad == [], bad[:10]

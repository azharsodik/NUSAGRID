"""Pustaka konduktor global dan kisaran nilai wajar (core/plausible.py)."""
import math

from nusagrid.core.constants import CONDUCTORS, GROW
from nusagrid.core.plausible import LIBRARY, conductors_for_kv, lib_conductor, mva_at, range_for
from nusagrid.core.sample import init_model

KV_GLOBAL = (0.4, 11, 13.8, 20, 33, 34.5, 66, 69, 110, 132, 138, 150, 220, 230, 275, 345, 380, 400, 500)


def test_entri_lama_sama_dengan_constants():
    for c in CONDUCTORS:
        lc = lib_conductor(c.id)
        assert lc is not None and (lc.r, lc.x) == (c.r, c.x)


def test_setiap_baris_bersumber_dan_rentang_sah():
    ids = [lc.id for lc in LIBRARY]
    assert len(ids) == len(set(ids))
    for lc in LIBRARY:
        assert lc.source and lc.kv_min <= lc.kv_max and lc.amp > 0 and lc.r > 0 and lc.x > 0
        assert lc.kind in ("ACSR", "AAAC", "XLPE")
        assert lc.c is None or lc.c > 0


def test_kelas_tegangan_global_tercakup():
    for kv in KV_GLOBAL:
        assert any(c.kv_min <= kv <= c.kv_max for c in LIBRARY), kv
        assert all(c.kv_min <= kv <= c.kv_max for c in conductors_for_kv(kv)), kv
    assert {c.kind for c in LIBRARY} == {"ACSR", "AAAC", "XLPE"}


def test_kisaran_wajar_ditemukan_dan_bersumber():
    r = range_for("line", "r", 150)
    assert r is not None and r.lo < 0.119 < r.hi and r.source
    assert range_for("load", "pf", 20).lo == 0.5
    assert range_for("load", "pf", 20).hi == 1.0
    assert range_for("bus", "kv", 150).lo == 0.2 and range_for("bus", "kv", 150).hi == 800
    assert range_for("nonsense", "r", 150) is None


def test_range_for_kelas_terdekat_jarak_log():
    # 70 kV paling dekat (jarak log) dengan kelas 66, bukan 110
    assert range_for("line", "r", 70) == range_for("line", "r", 66)
    assert range_for("line", "r", 0.4) is not None


def test_mva_at_rumus():
    c = lib_conductor("hawk")
    assert math.isclose(mva_at(c, 150), math.sqrt(3) * 150 * c.amp / 1000)


def test_mva_pustaka_konsisten_dengan_constants_di_kv_sampel():
    kv_sampel = {"hawk": 150, "dove": 150, "zebra": 275, "xlpe": 150}
    amp_lama = {"hawk": 800, "dove": 520, "zebra": 1250, "xlpe": 850}  # dikunci; ubah hanya setelah tinjauan engineer
    for c in CONDUCTORS:
        lc = lib_conductor(c.id)
        kv = kv_sampel[c.id]
        assert lc.amp == amp_lama[c.id], c.id
        assert lc.kv_min <= kv <= lc.kv_max
        # Batas 2.0 = rate_ratio DG08 (core/diagnose.py): pustaka tidak boleh membuat model contoh berpotensi
        # ditandai rating-vs-kapasitas-arus.
        ratio = mva_at(lc, kv) / c.mva
        assert 1 / 2.0 < ratio < 2.0, (c.id, ratio)


def test_tabel_kisaran_sama_panjang_dengan_kelas_kv():
    from nusagrid.core import plausible as p
    for tbl in (p._R, p._X, p._C, p._MW, p._VK):
        assert len(tbl) == len(p.KV_CLASSES)
    for kind, field in {(k, f) for k, f, _ in p.RANGES}:
        assert all((kind, field, kv) in p.RANGES for kv in p.KV_CLASSES), (kind, field)


def test_lib_conductor_tidak_dikenal():
    assert lib_conductor(None) is None and lib_conductor("tidak-ada") is None


def test_model_contoh_semua_nilai_dalam_kisaran():
    net = init_model()
    kv_bus = {b.id: b.kv for b in net.buses}

    def inside(kind, field, kv, val):
        r = range_for(kind, field, kv)
        assert r is not None, (kind, field, kv)
        assert r.lo <= val <= r.hi, (kind, field, kv, val, r)

    for b in net.buses:
        inside("bus", "kv", b.kv, b.kv)
    for ln in net.lines:
        for f in ("r", "x"):
            inside("line", f, ln.kv, getattr(ln, f))
        if ln.c is not None:
            inside("line", "c", ln.kv, ln.c)
        lc = lib_conductor(ln.cond)
        assert lc is not None and lc.kv_min <= ln.kv <= lc.kv_max, ln.id
        assert 1 / 2.0 < ln.rate / mva_at(lc, ln.kv) < 2.0  # batas rate_ratio DG08, ln.id
    for t in net.trafos:
        inside("trafo", "vk", max(kv_bus[t.a], kv_bus[t.b]), t.vk)
    for ld in net.loads:
        for g in GROW.values():  # 2026, 2030, 2035
            inside("load", "mw", kv_bus[ld.bus], ld.mw * g)
        inside("load", "pf", kv_bus[ld.bus], ld.pf)


def test_kesalahan_skala_umum_jatuh_di_luar_kisaran():
    vk = range_for("trafo", "vk", 150)
    assert 0.125 < vk.lo and 12.5 < vk.hi
    mw = range_for("load", "mw", 150)
    assert 37.9 * 1000 > mw.hi  # kW terketik sebagai MW
    r = range_for("line", "r", 150)
    assert 0.119 * 1000 > r.hi  # per m, bukan per km

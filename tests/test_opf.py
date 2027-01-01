"""Mesin OPF (engine/opf.py): pemetaan per GenSlot, pemecah AC/DC, LMP, kendala mengikat, dan validasi IEEE."""
import copy
import math

import pytest

from nusagrid.core.import_mpc import import_matpower
from nusagrid.core.model import Bus, Gen, Line, Load
from nusagrid.engine import pp_net
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.schema import AVAIL_DEFAULT, PowerFlowOptions
from opf_ref import DATA, REF_COST, chain118, contoh_opf, ref_net

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")
pytestmark = needs_pp

YEAR = 2026
FULL = {tp: 1.0 for tp in AVAIL_DEFAULT}  # ketersediaan 1 untuk semua jenis (uji IEEE)

def _opt(**kw):
    """Opsi OPF; tes di berkas ini memakai "Level tetap" (kondisi jam profil diuji di test_opf_verify.py)."""
    from nusagrid.engine.opf import OpfOptions

    kw.setdefault("cond", "level")
    return OpfOptions(**kw)


def _ieee(case: str):
    return import_matpower(str(DATA / f"{case}.m")).net


def _run(net, year=YEAR, **kw):
    from nusagrid.engine.opf import run_opf

    return run_opf(net, year, _opt(**kw))


def _rules(res):
    return [i.rule for i in res.issues]


@pytest.mark.parametrize("mode", ["ac", "dc"])
@pytest.mark.parametrize("case", ["case14", "case_ieee30", "case118"])
def test_ieee_biaya(case, mode):
    # Kasus IEEE tanpa RATE_A (tanpa batas termal, §12.6), tetapi importer mengisi rating trafo dengan basis daya
    # (100 MVA, sudah ada sebelumnya); termal tak berhingga supaya trafo tidak dibatasi.
    res = _run(_ieee(case), mode=mode, v_min=0.94, v_max=1.06, thermal=math.inf,
               pf=PowerFlowOptions(availability=dict(FULL)))
    assert res.status == "optimal"
    assert res.cost == pytest.approx(REF_COST[(case, mode)], rel=1e-4)
    assert res.gen_mw == pytest.approx(sum(g.p for g in res.gens))
    if mode == "dc":
        assert res.loss_mw == pytest.approx(0.0, abs=1e-6)


def test_acuan_case118_slack_berkendali():
    import pandapower as pp

    n = ref_net("case118.m")
    n.ext_grid["controllable"] = True
    with pp_net.quiet():
        pp.runopp(n, init="pf", numba=False)
    assert n.res_cost == pytest.approx(REF_COST[("case118", "ac")], rel=1e-5)


def test_chain118_bentuk():
    """Tolok ukur kinerja Task 7: 17 salinan case118 dalam satu pulau dengan satu slack."""
    net = chain118()
    assert (len(net.buses), len(net.gens)) == (2006, 918)
    assert sum(b.tp == "Slack" for b in net.buses) == 1
    assert len({b.id for b in net.buses}) == 2006


def test_ieee_sama_dengan_acuan():
    import pandapower as pp

    n = ref_net("case_ieee30.m")
    with pp_net.quiet():
        pp.runopp(n, init="pf", numba=False)
    res = _run(_ieee("case_ieee30"), v_min=0.94, v_max=1.06, pf=PowerFlowOptions(availability=dict(FULL)))
    assert res.status == "optimal"
    # satu pembangkit per bus pada case_ieee30: bandingkan P menurut bus (indeks bus acuan = nomor bus MATPOWER)
    p_ref = {f"case_ieee30-{b}": p for b, p in zip(list(n.ext_grid.bus) + list(n.gen.bus),
                                                       list(n.res_ext_grid.p_mw) + list(n.res_gen.p_mw))}
    p_got = {g.bus: g.p for g in res.gens}
    assert set(p_got) == set(p_ref)
    for bus, p in p_ref.items():
        # abs: pembangkit di pmin = 0 berhenti dalam toleransi pemecah (orde 1e-4 MW) dari nol
        assert p_got[bus] == pytest.approx(p, rel=1e-4, abs=1e-3)
    lmp = {b.id: b.lmp for b in res.buses}
    assert len(lmp) == len(n.bus)
    for i, lam in zip(n.res_bus.index, n.res_bus.lam_p):
        assert lmp[f"case_ieee30-{i}"] == pytest.approx(lam, abs=1e-3)


def _no_slack_island(net):
    """Tambah pulau terpisah tanpa bus slack: dua bus PQ, satu pembangkit, satu beban."""
    net.buses += [Bus("x1", "Pulau X1", 20, "PQ", 2000), Bus("x2", "Pulau X2", 20, "PQ", 2000)]
    net.lines.append(Line("LX", "x1", "x2", 20, 5.0, None, 0.3, 0.4, 20.0, 2000))
    net.gens.append(Gen("GX", "PLTD X", "diesel", 10.0, 2000, None, "x1"))
    net.loads.append(Load("DX", "Beban X", "x2", 3.0, 0.9))
    return net


def test_pulau_dilewati():
    res = _run(_no_slack_island(contoh_opf()))
    assert res.status == "optimal"
    skipped = [i for i in res.issues if i.rule == "OPF02"]
    assert len(skipped) == 1 and skipped[0].id == "x1" and "X1" in skipped[0].det
    ids = {g.id for g in res.gens}
    assert "GX" not in ids and "G-01" in ids
    assert "x1" not in {b.id for b in res.buses} and "pnk" in {b.id for b in res.buses}


def test_pembangkit_tahun_varian():
    net = contoh_opf()
    res = _run(net)
    assert res.status == "optimal"
    ids = {g.id for g in res.gens}
    assert "G-11" not in ids  # COD 2029
    assert "G-01" in ids
    # Pensiun: G-01 dipensiunkan pada 2027 (salinan fixture). Tahun 2036 asli tidak layak OPF, jadi tidak dipakai.
    next(g for g in net.gens if g.id == "G-01").ret = 2027
    res = _run(net, 2027)
    assert res.status == "optimal"
    ids = {g.id for g in res.gens}
    assert "G-01" not in ids
    assert "G-03" in ids  # pembangkit lain di bus dan pulau yang sama tetap ikut


def test_dua_plts_di_bus_pq():
    """Dua pembangkit di satu bus PQ: masing-masing punya P sendiri, Q tetap, dan pengali pmax menempel pada id-nya."""
    net = contoh_opf()
    net.gens += [Gen("SA", "PLTS uji A", "solar", 10.0, 2020, None, "sg2", c1=5.0),
                 Gen("SB", "PLTS uji B", "solar", 25.0, 2020, None, "sg2", c1=20.0)]
    res = _run(net)
    assert res.status == "optimal"
    gens = {g.id: g for g in res.gens}
    lmp = next(b for b in res.buses if b.id == "sg2").lmp
    mu = {b.id: b.mu for b in res.bindings if b.kind == "gen" and b.what == "pmax"}
    for gid, mw, c1 in (("SA", 10.0, 5.0), ("SB", 25.0, 20.0)):
        g = gens[gid]
        assert g.p == pytest.approx(mw * AVAIL_DEFAULT["solar"], abs=1e-4)  # kapasitas tersedia sendiri
        assert g.q == pytest.approx(0.0, abs=1e-6)  # Q tetap seperti aliran daya (faktor daya 1)
        assert g.at == ("pmax",)
        # biaya dibuat berbeda supaya pengali kedua unit berbeda: mu = LMP bus - biaya marginal unit itu
        assert mu[gid] > 0
        assert mu[gid] == pytest.approx(lmp - c1, abs=1e-2)


def test_biaya_tipikal_opf03():
    net = contoh_opf()
    net.gens[0].c0, net.gens[0].c1, net.gens[0].c2 = 0.0, 35.0, 0.01
    res = _run(net)
    n_typ = sum(1 for g in res.gens if g.typical)
    assert n_typ == len(res.gens) - 1
    typ = [i for i in res.issues if i.rule == "OPF03"]
    assert len(typ) == 1 and str(n_typ) in typ[0].msg + typ[0].det
    own = next(g for g in res.gens if g.id == "G-01")
    assert not own.typical
    assert own.mc == pytest.approx(35.0 + 2 * 0.01 * own.p)
    assert own.cost == pytest.approx(35.0 * own.p + 0.01 * own.p**2)
    assert res.cost == pytest.approx(sum(g.cost for g in res.gens))


def test_bess_diabaikan_opf05():
    net = contoh_opf()
    net.gens.append(Gen("GB", "BESS uji", "bess", 30.0, 2000, None, "sgk", c1=0.0))
    res = _run(net, pf=PowerFlowOptions(availability=dict(FULL)))
    assert res.status == "optimal"
    bess = next(g for g in res.gens if g.id == "GB")
    assert bess.p == pytest.approx(0.0, abs=1e-6)
    assert "OPF05" in _rules(res)


def test_model_tidak_berubah():
    net = contoh_opf()
    before, dump = model_hash(net), copy.deepcopy(net)
    res = _run(net)
    assert res.status == "optimal"
    assert model_hash(net) == before
    assert net == dump


def test_biaya_tidak_cembung_opf09(monkeypatch):
    from nusagrid.engine import opf

    net = contoh_opf()
    net.gens[0].c1, net.gens[0].c2 = 30.0, -0.05
    called = []
    monkeypatch.setattr(opf, "_solve", lambda *a, **k: called.append(1))
    res = _run(net)
    assert res.status == "failed"
    bad = [i for i in res.issues if i.rule == "OPF09"]
    assert len(bad) == 1 and bad[0].sev == "alarm" and "G-01" in bad[0].det
    assert not called
    assert res.gens == [] and res.cost is None


def test_hasil_dasar_contoh_opf():
    """Model contoh AC: LMP, batas tegangan dipenuhi, kendala mengikat terurut, sidik dan opsi tercatat."""
    from nusagrid.engine.opf import opf_is_current

    net = contoh_opf()
    opt = _opt()
    from nusagrid.engine.opf import run_opf

    res = run_opf(net, YEAR, opt)
    assert res.status == "optimal" and res.mode == "ac" and res.year == YEAR
    assert res.currency == "USD" and res.model_hash == model_hash(net)
    assert res.model_cost is not None and res.model_cost >= res.cost - 1e-6
    assert all(0.95 - 1e-6 <= b.vm <= 1.05 + 1e-6 for b in res.buses)
    assert all(math.isfinite(b.lmp) for b in res.buses)
    mus = [abs(b.mu) for b in res.bindings]
    assert mus == sorted(mus, reverse=True)
    assert res.gen_mw == pytest.approx(sum(g.p for g in res.gens))
    assert res.loss_mw > 0
    assert opf_is_current(res, net, YEAR, opt)
    assert not opf_is_current(res, net, YEAR + 1, opt)
    assert not opf_is_current(res, net, YEAR, _opt(mode="dc"))
    net.loads[0].mw += 1
    assert not opf_is_current(res, net, YEAR, opt)


@pytest.mark.parametrize("mode", ["dc", "ac"])
def test_batas_termal(mode):
    """Batas termal mengikat: cabang di batas muncul sebagai kendala 'thermal' dan pembebanannya (daya semu, seperti
    aliran daya NUSAGRID) tidak melebihi batas."""
    net = contoh_opf()
    base = _run(net, mode=mode)
    top = max((b for b in base.branches if b.loading is not None), key=lambda b: b.loading)
    lim = top.loading * 0.8
    res = _run(net, mode=mode, thermal=lim)
    assert res.status == "optimal"
    assert all(b.loading <= lim + 1e-3 for b in res.branches if b.loading is not None)
    thermal = [b for b in res.bindings if b.what == "thermal"]
    assert thermal and all(b.mu > 0 for b in thermal)
    got = {(b.kind, b.id): b.loading for b in res.branches}
    assert all(got[(b.kind, b.id)] >= lim - 0.011 for b in thermal)
    assert res.cost >= base.cost - 1e-6


def test_urutan_inisialisasi(monkeypatch):
    """AC: pf gagal, flat gagal, lalu dc (sudut awal DC-OPF, init "results") berhasil (§12.5). Kegagalan dipalsukan
    hanya pada pulau utama; pulau satu bus KTP dan PTB berhasil dengan pf."""
    import pandapower as pp

    calls = []
    real = pp.runopp

    def fake(net, init="flat", **kw):
        calls.append(init)
        if init in ("pf", "flat") and len(net.bus) > 2:
            raise pp.OPFNotConverged("uji")
        return real(net, init=init, **kw)

    monkeypatch.setattr(pp, "runopp", fake)
    res = _run(contoh_opf())
    assert res.status == "optimal"
    assert calls == ["pf", "flat", "results", "pf", "pf"]
    assert "OPF08" not in _rules(res)


def test_tidak_konvergen_opf08(monkeypatch):
    import pandapower as pp

    def fail(net, **kw):
        raise pp.OPFNotConverged("uji")

    monkeypatch.setattr(pp, "runopp", fail)
    res = _run(contoh_opf())
    assert res.status == "failed" and res.cost is None and res.gens == []
    bad = [i for i in res.issues if i.rule == "OPF08"]
    assert len(bad) == 3 and all(i.sev == "alarm" and "pf, flat, dan dc" in i.det for i in bad)


def test_pulau_tanpa_cabang():
    """Pulau satu bus (tanpa cabang) tetap dioptimalkan: LMP = biaya marginal pembangkit termurah yang belum penuh."""
    res = _run(contoh_opf())
    ptb = next(b for b in res.buses if b.id == "ptb")
    g = next(x for x in res.gens if x.id == "G-05")
    assert ptb.lmp == pytest.approx(g.mc, abs=5e-3)  # toleransi pemecah titik interior


def test_kondisi_bawaan_profil():
    from nusagrid.engine.opf import OpfOptions

    assert OpfOptions().cond == "profile"
    with pytest.raises(ValueError, match="Jam mulai"):
        _run(contoh_opf(), cond="profile", hour=8760)


def test_batal():
    from nusagrid.engine.opf import run_opf

    assert run_opf(contoh_opf(), YEAR, _opt(), cancel=lambda: True) is None

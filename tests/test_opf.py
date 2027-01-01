"""Mesin OPF (engine/opf.py): pemetaan per GenSlot, pemecah AC/DC, LMP, kendala mengikat, dan validasi IEEE."""
import copy
import math

import pytest

from nusagrid.core.import_mpc import import_matpower
from nusagrid.core.model import Bus, Gen, Line, Load
from nusagrid.core.sample import init_model
from nusagrid.engine import pp_net
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.schema import AVAIL_DEFAULT, PowerFlowOptions
from opf_ref import DATA, REF_COST, ref_net

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")
pytestmark = needs_pp

YEAR = 2026
FULL = {tp: 1.0 for tp in AVAIL_DEFAULT}  # ketersediaan 1 untuk semua jenis (uji IEEE)

# Nilai acuan uji biaya. case118 AC: slack berkendali (§12.1, ext_grid berkendali) memberi 129.660,70 USD/jam, sama
# dengan hasil MATPOWER yang dipublikasikan dan dengan runopp(ref_net) bila ext_grid acuan dijadikan berkendali
# (`test_acuan_case118_slack_berkendali`). REF_COST 129.693,38 berasal dari ref_net dengan ext_grid tidak berkendali
# (tegangan slack ditahan 1,035 pu). Lihat laporan Task 3.
EXPECT = dict(REF_COST)
EXPECT[("case118", "ac")] = 129660.70


def contoh():
    """Model contoh yang layak OPF pada 2026. Pada model asli, pulau KTP (beban 98,5 MW, G-04 tersedia 51 MW) dan PTB
    (37,9 MW, G-05 16 MW) hanya terlayani karena slack aliran daya tidak berbatas P; OPF membatasi P di MW x
    ketersediaan, jadi kedua pembangkit itu diperbesar."""
    net = init_model()
    g = {x.id: x for x in net.gens}
    g["G-04"].mw, g["G-05"].mw = 130.0, 50.0
    return net


def _opt(**kw):
    from nusagrid.engine.opf import OpfOptions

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
    # trafo hasil impor tanpa RATE_A memakai basis daya sebagai rating; kasus IEEE tidak punya batas termal (§12.6)
    res = _run(_ieee(case), mode=mode, v_min=0.94, v_max=1.06, thermal=math.inf,
               pf=PowerFlowOptions(availability=dict(FULL)))
    assert res.status == "optimal"
    assert res.cost == pytest.approx(EXPECT[(case, mode)], rel=1e-4)
    assert res.gen_mw == pytest.approx(sum(g.p for g in res.gens))
    if mode == "dc":
        assert res.loss_mw == pytest.approx(0.0, abs=1e-6)


def test_acuan_case118_slack_berkendali():
    import pandapower as pp

    n = ref_net("case118.m")
    n.ext_grid["controllable"] = True
    with pp_net.quiet():
        pp.runopp(n, init="pf", numba=False)
    assert n.res_cost == pytest.approx(EXPECT[("case118", "ac")], rel=1e-5)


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
    res = _run(_no_slack_island(contoh()))
    assert res.status == "optimal"
    skipped = [i for i in res.issues if i.rule == "OPF02"]
    assert len(skipped) == 1 and skipped[0].id == "x1" and "X1" in skipped[0].det
    ids = {g.id for g in res.gens}
    assert "GX" not in ids and "G-01" in ids
    assert "x1" not in {b.id for b in res.buses} and "pnk" in {b.id for b in res.buses}


def test_pembangkit_tahun_varian():
    net = contoh()
    res = _run(net)
    ids = {g.id for g in res.gens}
    assert "G-11" not in ids  # COD 2029
    assert "G-01" in ids
    # pembangkit pensiun: G-03 (ret 2036) tidak ikut pada 2036
    res = _run(net, 2036)
    assert "G-03" not in {g.id for g in res.gens}


def test_biaya_tipikal_opf03():
    net = contoh()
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
    net = contoh()
    net.gens.append(Gen("GB", "BESS uji", "bess", 30.0, 2000, None, "sgk", c1=0.0))
    res = _run(net, pf=PowerFlowOptions(availability=dict(FULL)))
    assert res.status == "optimal"
    bess = next(g for g in res.gens if g.id == "GB")
    assert bess.p == pytest.approx(0.0, abs=1e-6)
    assert "OPF05" in _rules(res)


def test_model_tidak_berubah():
    net = contoh()
    before, dump = model_hash(net), copy.deepcopy(net)
    res = _run(net)
    assert res.status == "optimal"
    assert model_hash(net) == before
    assert net == dump


def test_biaya_tidak_cembung_opf09(monkeypatch):
    from nusagrid.engine import opf

    net = contoh()
    net.gens[0].c1, net.gens[0].c2 = 30.0, -0.05
    called = []
    monkeypatch.setattr(opf, "_solve", lambda *a, **k: called.append(1))
    res = _run(net)
    assert res.status == "failed"
    bad = [i for i in res.issues if i.rule == "OPF09"]
    assert len(bad) == 1 and bad[0].sev == "alarm" and "G-01" in bad[0].det
    assert not called
    assert res.gens == [] and res.cost is None


def test_hasil_dasar_contoh():
    """Model contoh AC: LMP, batas tegangan dipenuhi, kendala mengikat terurut, sidik dan opsi tercatat."""
    from nusagrid.engine.opf import opf_is_current

    net = contoh()
    opt = _opt()
    from nusagrid.engine.opf import run_opf

    res = run_opf(net, YEAR, opt)
    assert res.status == "optimal" and res.mode == "ac" and res.year == YEAR
    assert res.currency == "USD" and res.model_hash == model_hash(net)
    assert res.model_cost is None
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
    net = contoh()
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
    res = _run(contoh())
    assert res.status == "optimal"
    assert calls == ["pf", "flat", "results", "pf", "pf"]
    assert "OPF08" not in _rules(res)


def test_tidak_konvergen_opf08(monkeypatch):
    import pandapower as pp

    def fail(net, **kw):
        raise pp.OPFNotConverged("uji")

    monkeypatch.setattr(pp, "runopp", fail)
    res = _run(contoh())
    assert res.status == "failed" and res.cost is None and res.gens == []
    bad = [i for i in res.issues if i.rule == "OPF08"]
    assert len(bad) == 3 and all(i.sev == "alarm" and "pf, flat, dan dc" in i.det for i in bad)


def test_pulau_tanpa_cabang():
    """Pulau satu bus (tanpa cabang) tetap dioptimalkan: LMP = biaya marginal pembangkit termurah yang belum penuh."""
    res = _run(contoh())
    ptb = next(b for b in res.buses if b.id == "ptb")
    g = next(x for x in res.gens if x.id == "G-05")
    assert ptb.lmp == pytest.approx(g.mc, abs=5e-3)  # toleransi pemecah titik interior


def test_profil_belum_tersedia():
    with pytest.raises(ValueError, match="Task 4"):
        _run(contoh(), cond="profile")


def test_batal():
    from nusagrid.engine.opf import run_opf

    assert run_opf(contoh(), YEAR, _opt(), cancel=lambda: True) is None

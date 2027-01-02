"""OPF periode (tahap 3), Task 2: LP DC satu jendela dengan BESS dan batas laju (engine/opf_period.py)."""
import dataclasses

import numpy as np
import pytest

from nusagrid.core.import_mpc import import_matpower
from nusagrid.core.profiles import hour_index
from nusagrid.engine import pp_net
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.schema import PowerFlowOptions
from opf_period_ref import FULL, YEAR, bus1_arbitrase, dua_laju
from opf_ref import DATA, contoh_opf

pytestmark = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")


def _opt(**kw):
    from nusagrid.engine.opf import OpfOptions

    kw.setdefault("mode", "dc")
    kw.setdefault("cond", "period")
    return OpfOptions(**kw)


def _period(net, year=YEAR, **kw):
    from nusagrid.engine.opf_period import run_opf_period

    kw.setdefault("pf", PowerFlowOptions(availability=dict(FULL)))
    return run_opf_period(net, year, _opt(**kw))


def _rules(res):
    return [i.rule for i in res.issues]


def _col(res, gid):
    return res.gen_p[:, res.gen_ids.index(gid)]


# ------------------------------------------------------------------ setara tahap 1
@pytest.mark.parametrize("case", ["contoh", "contoh_macet", "ieee30"])
def test_satu_jam_sama_dengan_tahap1(case):
    from nusagrid.engine.opf import run_opf

    if case.startswith("contoh"):
        net, h, linear = contoh_opf(), hour_index(YEAR, 6, 15) + 12, True
        if case == "contoh_macet":  # L-01 membawa ~126 MW pada jam ini: batas 100 MW mengikat, LMP berbeda per bus
            next(x for x in net.lines if x.id == "L-01").rate = 100.0
    else:
        net, h, linear = import_matpower(str(DATA / "case_ieee30.m")).net, 19, False
    ref = run_opf(net, YEAR, _opt(cond="profile", hour=h))
    assert ref.status == "optimal"
    if case == "contoh_macet":
        assert any(b.kind == "line" and b.id == "L-01" for b in ref.bindings)
    assert not any(g.tp == "bess" for g in ref.gens)  # tanpa BESS beroperasi pada tahun itu
    res = _period(net, start=h, hours=1, pf=PowerFlowOptions())
    assert res.status == "optimal" and res.hours == 1
    if linear:
        assert res.cost == pytest.approx(ref.cost, rel=1e-3)
    else:
        # c2 > 0 dengan 10 potongan garis sama lebar (§6.1): biaya polinomial pada P hasil tidak di bawah optimum
        # sejati dan paling banyak jumlah galat potongan c2 w^2 / 4 di atasnya. Pada IEEE 30 jam ini galat itu
        # ~1,4e-3 relatif, di atas 1e-3 (§8); dicatat untuk perancang (laporan Task 2).
        from nusagrid.engine.typical import gen_cost

        gm = {g.id: g for g in net.gens}
        bound = sum(gen_cost(gm[g.id])[0][2] * ((g.p_hi - g.p_lo) / 10) ** 2 / 4 for g in ref.gens)
        assert ref.cost - 1e-6 <= res.cost <= ref.cost + bound
        assert res.cost == pytest.approx(ref.cost, rel=2e-3)
    assert res.hour_cost[0] == pytest.approx(res.cost, rel=1e-12)
    ref_p = {g.id: g.p for g in ref.gens if g.tp != "bess"}
    assert set(res.gen_ids) == set(ref_p)
    seg = {g.id: (g.p_hi - g.p_lo) / 10 for g in ref.gens}  # lebar potongan garis c2 (§6.1)
    for gid, p in ref_p.items():
        # biaya linear: P sama 1e-2 MW; c2 > 0: P hasil potongan garis berada pada titik patah terdekat
        tol = 1e-2 if linear else seg[gid] + 1e-2
        assert _col(res, gid)[0] == pytest.approx(p, abs=tol), gid
    if linear:
        lam = {b.id: b.lmp for b in ref.buses}
        for k, b in enumerate(res.bus_ids):
            assert res.bus_lmp[0, k] == pytest.approx(lam[b], rel=1e-2, abs=1e-6), b
        assert res.lmp_min[0] == pytest.approx(min(lam.values()), rel=1e-2)
        assert res.lmp_max[0] == pytest.approx(max(lam.values()), rel=1e-2)


# ------------------------------------------------------------------ BESS
def test_arbitrase_tangan():
    net, y = bus1_arbitrase()
    res = _period(net, y, start=0, hours=24)
    assert res.status == "optimal", [i.det for i in res.issues]
    assert res.bess_ids == ["B1"]
    p = res.gen_p
    pb = np.asarray(res.hour_bess)
    # Hitungan tangan: eta = akar 0,81 = 0,9; E 40 MWh, SOC 0,5 -> 1 boleh diisi (20 MWh tersimpan) pada jam murah
    # (GM punya sisa 10 MW, biaya 10), lalu dibuang sampai SOC akhir 0,5 pada jam mahal (menggantikan GX, biaya 100).
    charge_grid = 20.0 / 0.9  # MWh diambil dari jaringan = 22,22
    discharge = 20.0 * 0.9  # MWh diberikan ke jaringan = 18
    no_bess = 12 * 40 * 10 + 12 * (50 * 10 + 30 * 100)  # 46.800
    expected = no_bess + 10 * charge_grid - 100 * discharge  # 45.222,22
    assert res.cost == pytest.approx(expected, rel=1e-6)
    assert float(res.hour_cost.sum()) == pytest.approx(res.cost, rel=1e-9)
    assert res.charge_mwh == pytest.approx(charge_grid, rel=1e-6)
    assert res.discharge_mwh == pytest.approx(discharge, rel=1e-6)
    assert np.all(pb[:12] <= 1e-7) and np.all(pb[12:] >= -1e-7)  # isi hanya jam 0-11, buang hanya jam 12-23
    assert np.all(np.abs(pb) <= 10.0 + 1e-9)
    soc = res.soc[:, 0]
    assert soc[-1] >= 0.5 - 1e-9
    assert np.all(soc >= -1e-9) and np.all(soc <= 1.0 + 1e-9)
    assert p.shape == (24, 2)
    b = res.bess[0]
    assert b.id == "B1" and b.e_mwh == pytest.approx(40.0)
    assert b.cycles == pytest.approx(discharge / 40.0, rel=1e-6)
    assert b.lmp_charge == pytest.approx(10.0, rel=1e-6) and b.lmp_discharge == pytest.approx(100.0, rel=1e-6)
    assert "OPF13" not in _rules(res) and "OPF05" not in _rules(res)


def test_bess_tahun_varian():
    """Review Focus 2: G-10 (BESS 25 MW) COD 2027. Pada 2026 bukan variabel; pada 2027 ikut dioptimalkan."""
    net = contoh_opf()
    res = _period(net, 2026, start=0, hours=24)
    assert "G-10" not in res.bess_ids and "G-10" not in res.gen_ids
    assert all(b.id != "G-10" for b in res.bess)
    res27 = _period(net, 2027, start=0, hours=24)
    assert "G-10" in res27.bess_ids and "G-10" not in res27.gen_ids
    k = res27.bess_ids.index("G-10")
    assert np.all(np.isfinite(res27.soc[:, k]))


# ------------------------------------------------------------------ laju
def test_laju_mengikat():
    net, y = dua_laju(ramp=1.0)
    res = _period(net, y, start=0, hours=2)
    assert res.status == "optimal"
    coal, gas = _col(res, "GC"), _col(res, "GG")
    assert coal[0] == pytest.approx(20.0, abs=1e-6)
    assert coal[1] <= coal[0] + 60.0 + 1e-6
    assert coal[1] == pytest.approx(80.0, abs=1e-6)
    assert coal[1] + gas[1] == pytest.approx(100.0, abs=1e-6)
    assert res.ramp_hours >= 1
    gc = next(g for g in res.gens if g.id == "GC")
    assert gc.h_ramp >= 1 and not gc.typical_ramp
    free = _period(dua_laju(ramp=100.0)[0], y, start=0, hours=2)
    assert free.cost < res.cost - 1.0
    assert res.cost == pytest.approx(20 * 10 + 80 * 10 + 20 * 100, rel=1e-9)
    assert free.ramp_hours == 0


def test_laju_tipikal_opf10():
    net, y = dua_laju(ramp=None)
    res = _period(net, y, start=0, hours=2)
    opf10 = [i for i in res.issues if i.rule == "OPF10"]
    assert len(opf10) == 1 and "GC" in opf10[0].det and "GG" not in opf10[0].det
    assert next(g for g in res.gens if g.id == "GC").typical_ramp
    assert "OPF10" not in _rules(_period(dua_laju(ramp=1.0)[0], y, start=0, hours=2))


def test_laju_nol_tetap():
    net, y = dua_laju(ramp=0.0)
    res = _period(net, y, start=0, hours=24)
    coal = _col(res, "GC")
    assert np.all(np.abs(coal - coal[0]) <= 1e-6)
    # PLTU tertahan: jam 0 (beban 20 MW) dan jam lain (100 MW) tidak bisa sama-sama dilayani hanya oleh PLTU
    assert res.status in ("optimal", "check")


# ------------------------------------------------------------------ jam tidak layak
def test_jam_tidak_layak_opf12():
    # kapasitas 100 + 10 = 110 MW; beban 30 MW jam 0 dan 150 MW jam lain, tetapi hanya 2 jam: jam 1 tidak layak
    net, y = dua_laju(ramp=100.0, gas_mw=10.0, load_mw=150.0)
    res = _period(net, y, start=0, hours=2)
    assert res.status == "check"
    assert list(res.hour_status) == ["ok", "infeasible"]
    opf12 = [i for i in res.issues if i.rule == "OPF12"]
    assert len(opf12) == 1 and opf12[0].sev == "alarm"
    assert "jam ke-1 " in opf12[0].det and "jam ke-0 " not in opf12[0].det
    assert "beban melebihi kapasitas" in opf12[0].det
    assert res.unserved_mwh == pytest.approx(40.0, abs=1e-6)
    assert res.infeasible_hours == 1
    assert res.cost == pytest.approx(30 * 10 + 100 * 10 + 10 * 100, rel=1e-9)  # tanpa VOLL


def test_pmin_melebihi_beban_opf12():
    """Review Focus 4: pmin PLTU 50 MW melebihi beban 20 MW jam 0: kelebihan 30 MW dibuang hanya pada jam itu."""
    net, y = dua_laju(ramp=100.0, pmin=50.0)
    res = _period(net, y, start=0, hours=24)
    assert res.status == "check"
    assert res.hour_status[0] == "infeasible" and all(s == "ok" for s in res.hour_status[1:])
    assert res.spill_mwh == pytest.approx(30.0, abs=1e-6) and res.unserved_mwh == pytest.approx(0.0, abs=1e-9)
    opf12 = [i for i in res.issues if i.rule == "OPF12"]
    assert len(opf12) == 1 and "pmin melebihi beban" in opf12[0].det
    assert "jam ke-0 " in opf12[0].det and "jam ke-1 " not in opf12[0].det
    coal = _col(res, "GC")
    assert coal[0] == pytest.approx(50.0, abs=1e-6) and np.all(np.abs(coal[1:] - 100.0) <= 1e-6)


# ------------------------------------------------------------------ model dan antarmuka run_opf
def test_model_tidak_berubah():
    net, y = bus1_arbitrase()
    before = model_hash(net)
    snap = dataclasses.asdict(net.gens[2])
    _period(net, y, start=0, hours=24)
    assert model_hash(net) == before
    assert dataclasses.asdict(net.gens[2]) == snap
    net = contoh_opf()
    before = model_hash(net)
    _period(net, 2027, start=0, hours=24)
    assert model_hash(net) == before


def test_run_opf_cond_period():
    from nusagrid.engine.opf import CONDS, OpfOptions, run_opf
    from nusagrid.engine.opf_period import OpfPeriodResult

    assert "period" in CONDS
    assert OpfOptions().start == 0 and OpfOptions().hours == 24
    net, y = bus1_arbitrase()
    res = run_opf(net, y, OpfOptions(cond="period", mode="dc", start=0, hours=24,
                                     pf=PowerFlowOptions(availability=dict(FULL))))
    assert isinstance(res, OpfPeriodResult)
    assert res.hours == 24 and res.mode == "dc" and res.year == y
    assert res.hour_cost.shape == (24,) and res.gen_p.shape == (24, 2) and res.soc.shape == (24, 1)
    assert res.bus_lmp is not None and res.bus_lmp.shape == (24, 1)
    assert res.value is None and res.cost_nobess is None
    assert res.options["cond"] == "period"
    assert any("SOC akhir" in a for a in res.assumptions)


def test_belum_didukung():
    """P1: jendela berurutan dan mode AC menyusul (Task 3)."""
    net, y = bus1_arbitrase()
    with pytest.raises(NotImplementedError):
        _period(net, y, start=0, hours=169)
    with pytest.raises(NotImplementedError):
        _period(net, y, start=0, hours=24, mode="ac")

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
    """Laju 0: P PLTU sama di semua jam. Melayani jam 0 (20 MW) dengan PLTU 20 MW berarti gas 80 MW selama 23 jam
    ((100 - 10) x 80 x 23 = 165.600), lebih mahal daripada membuang 80 MW pada jam 0 dengan VOLL 1.000 (80.000), jadi
    pemecah memilih PLTU 100 MW dan jam 0 tidak layak berjenis batas laju (akibat nilai VOLL spesifikasi §6.1)."""
    net, y = dua_laju(ramp=0.0)
    res = _period(net, y, start=0, hours=24)
    coal = _col(res, "GC")
    assert np.all(np.abs(coal - coal[0]) <= 1e-6)
    assert coal[0] == pytest.approx(100.0, abs=1e-6)
    assert res.status == "check"
    assert res.hour_status[0] == "infeasible" and all(s == "ok" for s in res.hour_status[1:])
    assert res.spill_mwh == pytest.approx(80.0, abs=1e-6) and res.unserved_mwh == pytest.approx(0.0, abs=1e-9)
    opf12 = [i for i in res.issues if i.rule == "OPF12"]
    assert len(opf12) == 1 and "batas laju" in opf12[0].det and "jam ke-0 " in opf12[0].det
    # Laju mengikat dihitung hanya bila pembangkit bergerak sebesar batas lajunya; laju 0 (tanpa gerak) tidak pernah
    # terhitung, dan akibatnya tampak dari OPF12 batas laju di atas (kriteria lama: 23 jam)
    assert res.ramp_hours == 0
    # Beban datar: laju 0 tidak menahan perubahan apa pun
    net.profiles["harian"] = net.profiles["harian"].__class__("harian", "Datar", "beban", day=((1.0,) * 24,) * 2)
    flat = _period(net, y, start=0, hours=24)
    assert flat.status == "optimal" and flat.ramp_hours == 0
    assert next(g for g in flat.gens if g.id == "GC").h_ramp == 0


def test_laju_dilepas_opf11():
    """Ketetapan T2-d: PLTU pmin 90 MW, laju 60 MW/jam, tersedia 100 MW x profil (1; 0,2 pada jam 1; 1). Jam 1 batas
    P [20, 20] di bawah 90 - 60, jam 2 [90, 100] di atas 20 + 60: laju kedua jam itu dilepas, LP tetap layak."""
    day = [1.0, 0.2] + [1.0] * 22
    net, y = dua_laju(ramp=1.0, pmin=90.0, load_mw=100.0, coal_day=day)
    net.profiles["harian"] = net.profiles["pltu"].__class__("harian", "Datar", "beban", day=((1.0,) * 24,) * 2)
    res = _period(net, y, start=0, hours=4)
    assert res.status == "optimal", [(i.rule, i.det) for i in res.issues]
    coal = _col(res, "GC")
    assert coal[1] == pytest.approx(20.0, abs=1e-6) and coal[2] >= 90.0 - 1e-6
    assert list(res.hour_status) == ["ok", "relaxed", "relaxed", "ok"]
    opf11 = [i for i in res.issues if i.rule == "OPF11"]
    assert len(opf11) == 1 and "GC" in opf11[0].det and "GG" not in opf11[0].det
    assert "jam ke-1 " in opf11[0].det and "jam ke-2 " in opf11[0].det and "jam ke-3 " not in opf11[0].det
    assert "OPF13" not in _rules(res) and "OPF08" not in _rules(res)


def test_laju_dilepas_p_prev():
    """T2-d lewat `p_prev`: P sebelum jendela 100 MW, jam pertama batas atas 20 MW, laju 60: jam 0 dilepas."""
    from nusagrid.engine.opf_period import build_inputs, solve_window

    net, y = dua_laju(ramp=1.0, coal_day=[0.2] * 24)
    inp = build_inputs(net, y, _opt(start=0, hours=3, pf=PowerFlowOptions(availability=dict(FULL))))
    w = solve_window(inp, 0, 0, 3, None, np.array([100.0, 0.0]), True, True)
    assert w.status == 0
    assert w.ramp_relaxed[:, 0].tolist() == [True, False, False] and not w.ramp_relaxed[:, 1].any()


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


def test_pmin_bess_tanpa_isi_buang_bersamaan():
    """Tinjauan I1: pmin 50 MW di atas beban 20 MW jam 0 dengan BESS penuh (soc0 1). LP dapat mengisi dan membuang
    bersamaan untuk membakar kelebihan; jadwal hasil harus satu arah per jam dengan SOC sama, dan sisanya dibuang."""
    from nusagrid.engine.opf_period import build_inputs, solve_window

    bess = dict(e_mwh=40.0, eff=0.81, soc0=1.0, soc_min=0.0, soc_max=1.0)
    net, y = dua_laju(ramp=100.0, pmin=50.0, bess=bess)
    res = _period(net, y, start=0, hours=24)
    assert "OPF13" not in _rules(res), [i.det for i in res.issues if i.rule == "OPF13"]
    assert res.status == "check" and res.hour_status[0] == "infeasible"
    assert res.spill_mwh == pytest.approx(30.0, abs=1e-6)  # BESS penuh: seluruh kelebihan 30 MW dibuang
    b = res.bess[0]
    assert b.charge_mwh <= 1e-6 and b.discharge_mwh <= 1e-6 and b.cycles <= 1e-6
    inp = build_inputs(net, y, _opt(start=0, hours=24, pf=PowerFlowOptions(availability=dict(FULL))))
    w = solve_window(inp, 0, 0, 24, None, None, True, True)
    assert np.all(np.minimum(w.dis, w.chg) == 0.0)
    # SOC LP sama dengan SOC yang dihitung ulang dari jadwal bersih
    eta, e, s = 0.9, 40.0, 1.0
    for t in range(24):
        pb = float(w.pb[t, 0])
        s = s - pb / (eta * e) if pb > 0 else s - pb * eta / e
        assert s == pytest.approx(float(w.soc[t, 0]), abs=1e-9)


def test_bess_bukan_pembuang_laju():
    """Tinjauan ulang: BESS penuh tidak boleh menjadi pembuang energi gratis (isi dan buang bersamaan) yang membiarkan
    PLTU berlaju 60 MW/jam tetap tinggi. Arah BESS dikunci lalu LP diulang: sama dengan tanpa BESS, tanpa OPF12."""
    bess = dict(e_mwh=40.0, eff=0.81, soc0=1.0, soc_min=0.0, soc_max=1.0)
    res = _period(dua_laju(ramp=1.0, bess=bess)[0], YEAR, start=0, hours=24)
    base = _period(dua_laju(ramp=1.0)[0], YEAR, start=0, hours=24)
    assert base.status == "optimal"
    assert res.status == "optimal", [(i.rule, i.det) for i in res.issues]
    assert "OPF12" not in _rules(res) and "OPF13" not in _rules(res)
    assert res.spill_mwh == pytest.approx(0.0, abs=1e-9) and res.unserved_mwh == pytest.approx(0.0, abs=1e-9)
    assert res.cost <= base.cost + 1e-6
    assert _col(res, "GC")[0] == pytest.approx(20.0, abs=1e-6) and _col(res, "GC")[1] == pytest.approx(80.0, abs=1e-6)


def test_arah_bess_fallback(monkeypatch):
    """Batas ulangan arah: dengan DIR_ROUNDS 0 semua jam langsung dikunci (cadangan); jadwal tetap fisik, tanpa
    pembuangan palsu."""
    import nusagrid.engine.opf_period as op
    from nusagrid.engine.opf_period import build_inputs, solve_window

    monkeypatch.setattr(op, "DIR_ROUNDS", 0)
    bess = dict(e_mwh=40.0, eff=0.81, soc0=1.0, soc_min=0.0, soc_max=1.0)
    net, y = dua_laju(ramp=1.0, bess=bess)
    inp = build_inputs(net, y, _opt(start=0, hours=24, pf=PowerFlowOptions(availability=dict(FULL))))
    w = solve_window(inp, 0, 0, 24, None, None, True, True)
    assert w.status == 0 and np.all(np.minimum(w.dis, w.chg) == 0.0)
    assert float(w.spill.sum()) == pytest.approx(0.0, abs=1e-9)


def _arah_rakus():
    """Tinjauan ulang 2: kunci arah rakus memberi kelonggaran palsu; MILP berbiner arah tanpa kelonggaran."""
    from opf_period_ref import bus1, gen
    from nusagrid.core.model import Gen

    gens = [gen("GC", "coal", 100.0, 10.0, ramp=0.3, pmin=20.0), gen("GG", "gas", 200.0, 100.0, ramp=100.0),
            Gen("B1", "BESS B1", "bess", 60.0, 2000, None, "a", c0=0.0, c1=0.0, c2=0.0, e_mwh=60.0, eff=0.9,
                soc0=0.5, soc_min=0.0, soc_max=1.0)]
    return bus1(gens, [0.155] * 6 + [1.0] * 6 + [0.454] * 6 + [1.0] * 6, 100.0)


def test_arah_bess_milp():
    """Ketetapan T2-g: sesudah kunci arah masih ada kelonggaran, jendela diselesaikan ulang dengan MILP."""
    import scipy.optimize as so

    calls = []
    real = so.milp

    def spy(*a, **k):
        calls.append(1)
        return real(*a, **k)

    so.milp = spy
    try:
        res = _period(_arah_rakus(), YEAR, start=0, hours=24)
    finally:
        so.milp = real
    assert calls, "MILP tidak dipakai"
    assert res.status == "optimal", [(i.rule, i.det) for i in res.issues]
    assert "OPF12" not in _rules(res) and "OPF13" not in _rules(res)
    assert res.spill_mwh == pytest.approx(0.0, abs=1e-9) and res.unserved_mwh == pytest.approx(0.0, abs=1e-9)
    assert not any("heuristik" in a for a in res.assumptions)


def test_arah_bess_milp_ulang():
    """Tinjauan ulang 3: MILP memindahkan isi-buang bersamaan ke jam-BESS tanpa biner; jam itu ditambahkan ke
    himpunan biner dan MILP diulang, bukan dibuang sebagai heuristik (OPF12 palsu)."""
    import scipy.optimize as so
    from opf_period_ref import bus1, gen
    from nusagrid.core.model import Gen

    gens = [gen("GC", "coal", 100.0, 10.0, ramp=0.1, pmin=60.0), gen("GG", "gas", 200.0, 100.0, ramp=100.0),
            Gen("B1", "BESS B1", "bess", 90.0, 2000, None, "a", c0=0.0, c1=0.0, c2=0.0, e_mwh=360.0, eff=0.64,
                soc0=0.0, soc_min=0.0, soc_max=1.0)]
    day = [0.413] * 4 + [1.0] + [0.62] * 3 + [0.687] * 4 + [0.47] * 4 + [0.77] * 4 + [0.58] * 4
    calls = []
    real = so.milp

    def spy(*a, **k):
        r = real(*a, **k)
        calls.append(r.status)
        return r

    so.milp = spy
    try:
        res = _period(bus1(gens, day, 80.0), YEAR, start=0, hours=24)
    finally:
        so.milp = real
    assert len(calls) >= 2 and all(s == 0 for s in calls), calls
    assert res.status == "optimal", [(i.rule, i.det) for i in res.issues]
    assert "OPF12" not in _rules(res)
    assert res.spill_mwh == pytest.approx(0.0, abs=1e-9) and res.unserved_mwh == pytest.approx(0.0, abs=1e-9)
    assert not any("heuristik" in a for a in res.assumptions)


def test_arah_bess_milp_gagal(monkeypatch):
    """MILP gagal (atau lewat waktu): hasil LP kunci rakus dipakai dan ditandai "arah BESS heuristik"."""
    import scipy.optimize as so

    monkeypatch.setattr(so, "milp", lambda *a, **k: so.OptimizeResult(status=1, x=None, message="batas waktu"))
    res = _period(_arah_rakus(), YEAR, start=0, hours=24)
    assert res.status == "check"
    opf12 = [i for i in res.issues if i.rule == "OPF12"]
    assert opf12 and all("arah BESS heuristik" in i.det for i in opf12)
    assert any("arah BESS heuristik" in a for a in res.assumptions)
    assert res.spill_mwh > 1e-6


def test_arah_bess_milp_batas_waktu(monkeypatch):
    """Batas waktu MILP 0 s: tidak ada MILP yang dijalankan, jalur heuristik dipakai."""
    import nusagrid.engine.opf_period as op

    monkeypatch.setattr(op, "MILP_TIME_S", 0.0)
    res = _period(_arah_rakus(), YEAR, start=0, hours=24)
    assert any("arah BESS heuristik" in i.det for i in res.issues if i.rule == "OPF12")


def test_isi_buang_bersih():
    """`_net_bess`: perubahan SOC tetap, satu arah, dan selisih injeksi menjadi kelebihan dibuang."""
    from nusagrid.engine.opf_period import _net_bess

    eta = np.array([0.9])
    d, c, waste = _net_bess(np.array([[8.1], [2.0], [0.0]]), np.array([[10.0], [10.0], [3.0]]), eta)
    dsoc_old = -np.array([8.1, 2.0, 0.0]) / 0.9 + np.array([10.0, 10.0, 3.0]) * 0.9
    dsoc_new = -d[:, 0] / 0.9 + c[:, 0] * 0.9
    assert dsoc_new == pytest.approx(dsoc_old, abs=1e-12)
    assert np.all(np.minimum(d, c) == 0.0)
    assert waste == pytest.approx((d - c)[:, 0] - (np.array([8.1, 2.0, 0.0]) - np.array([10.0, 10.0, 3.0])))
    d, c, waste = _net_bess(np.array([[9.0]]), np.array([[1.0]]), eta)  # sisa buang
    assert c[0, 0] == 0.0 and d[0, 0] == pytest.approx(9.0 - 0.81) and waste[0] == pytest.approx(0.19)


def test_status_gagal_tetap(monkeypatch):
    """Tinjauan minor 3: pulau pertama gagal, pulau kedua tidak layak pada jam 1: jam itu tetap "failed"."""
    import nusagrid.engine.opf_period as op

    net, y = dua_laju(ramp=100.0, gas_mw=10.0, load_mw=150.0)
    two = op.build_inputs(net, y, _opt(start=0, hours=2, pf=PowerFlowOptions(availability=dict(FULL))))
    two.islands = [two.islands[0], two.islands[0]]
    real = op.solve_window
    calls = []

    def fake(inp, pi, *a, **k):
        calls.append(1)
        w = real(inp, pi, *a, **k)
        if len(calls) == 1:
            return op._failed_window(2, len(pi.gens), len(pi.bess), len(pi.bus_ids), len(pi.lim), 2, "uji")
        return w

    monkeypatch.setattr(op, "build_inputs", lambda *a, **k: two)
    monkeypatch.setattr(op, "solve_window", fake)
    res = _period(net, y, start=0, hours=2)
    assert res.status == "failed"
    assert list(res.hour_status) == ["failed", "failed"]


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
    assert res.value == pytest.approx(46800.0 - res.cost, rel=1e-9) and res.cost_nobess == pytest.approx(46800.0)
    assert res.options["cond"] == "period"
    assert any("SOC akhir" in a for a in res.assumptions)


def test_belum_didukung():
    """P1: mode AC menyusul (Task 4); jendela berurutan ada sejak Task 3."""
    net, y = bus1_arbitrase()
    assert _period(net, y, start=0, hours=169).hours == 169
    with pytest.raises(NotImplementedError):
        _period(net, y, start=0, hours=24, mode="ac")
    with pytest.raises(ValueError):
        _period(net, y, start=-1, hours=500)

"""Mesin pandapower per elemen sebagai mesin utama aliran daya: kecocokan dengan mesin native, batas Q,
cek silang, pulau gagal, frekuensi, dan pemilihan mesin bawaan."""
import numpy as np
import pytest

from nusagrid.core.constants import GROW
from nusagrid.core.model import Bus, Cap, Gen, Line, Load, Network, Trafo
from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions, build_plan, run_power_flow
from nusagrid.engine import native as nv
from nusagrid.engine.external import PandapowerEngine
from nusagrid.engine.shortcircuit import available

needs_pp = pytest.mark.skipif(not available(), reason="pandapower tidak terpasang")

NO_Q = PowerFlowOptions(enforce_q_limits=False)


def mini(**gen2) -> Network:
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000), Bus("c", "GI C", 275, "PV", 2000)],
        lines=[Line("L-1", "a", "b", 150, 50.0, "hawk", 0.1, 0.4, 200.0, 2000, 1)],
        trafos=[Trafo("T-1", "IBT C", "c", "b", 100.0, 10.0, 2000)],
        gens=[Gen("G-1", "PLTU A", "coal", 100.0, 2000, None, "a"), Gen("G-2", "PLTU C", "coal", 50.0, 2000, None, "c")],
        loads=[Load("D-1", "Beban B", "b", 60.0, 0.9)],
        caps=[Cap("K-1", "Kapasitor B", "b", 10.0, 2000)],
    )
    for k, v in gen2.items():
        setattr(net.gens[1], k, v)
    return net


def rules(res) -> list:
    return [i.rule for i in res.issues]


def max_diff(a, b) -> tuple:
    assert set(a.buses) == set(b.buses)
    dv = max(abs(a.buses[k].vm_pu - b.buses[k].vm_pu) for k in a.buses)
    da = max(abs(a.buses[k].va_deg - b.buses[k].va_deg) for k in a.buses)
    return dv, da


@needs_pp
@pytest.mark.parametrize("year", [2026, 2030, 2035])
def test_model_contoh_pandapower_cocok_native(year):
    net = init_model()
    a = run_power_flow(net, year, NO_Q, engine="native")
    b = run_power_flow(net, year, NO_Q, engine="pandapower")
    assert b.meta["engine"] == "pandapower" and a.status == b.status == "ok"
    dv, da = max_diff(a, b)
    assert dv <= 1e-6 and da <= 1e-4
    assert b.meta["crosscheck"]["ok"] is True and b.meta["crosscheck"]["engine"] == "native"
    assert sorted(rules(a)) == sorted(rules(b))


@needs_pp
def test_kapasitansi_saluran_cocok_native():
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
        lines=[Line("L-1", "a", "b", 150, 120.0, "hawk", 0.07, 0.4, 300.0, 2000, 2, c=9.5)],
        gens=[Gen("G-1", "PLTU A", "coal", 300.0, 2000, None, "a")],
        loads=[Load("D-1", "Beban B", "b", 40.0, 0.95)],
    )
    a = run_power_flow(net, 2026, engine="native")
    b = run_power_flow(net, 2026, engine="pandapower")
    dv, da = max_diff(a, b)
    assert dv <= 1e-6 and da <= 1e-4
    assert b.meta["crosscheck"]["ok"] is True
    # pengisian saluran benar-benar berpengaruh: tanpa C, tegangan ujung lebih rendah
    net.lines[0].c = None
    assert run_power_flow(net, 2026, engine="pandapower").buses["b"].vm_pu < b.buses["b"].vm_pu - 1e-3


def trafo_net(swap: bool, **kw) -> Network:
    t = Trafo("T-1", "Trafo A", "a", "b", 60.0, 12.0, 2000)
    if swap:
        t.a, t.b = "b", "a"
    for key, val in kw.items():
        setattr(t, key, val)
    return Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 20, "PQ", 2000), Bus("d", "GI D", 20, "PQ", 2000)],
        lines=[Line("L-1", "b", "d", 20, 5.0, "hawk", 0.1, 0.35, 30.0, 2000, 1)],
        trafos=[t],
        gens=[Gen("G-1", "PLTU A", "coal", 100.0, 2000, None, "a")],
        loads=[Load("D-1", "Beban B", "b", 20.0, 0.9), Load("D-2", "Beban D", "d", 8.0, 0.85)],
    )


@needs_pp
@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("side", ["hv", "lv"])
def test_trafo_off_nominal_cocok_pandapower(side, swap):
    data = dict(kv_hv=154.0, tap_side=side, tap_pos=2, tap_neutral=0, tap_step=1.25, pfe=60.0, i0=0.5, shift=30.0)
    net = trafo_net(swap, **data)
    res = run_power_flow(net, 2026, engine="pandapower")
    cc = res.meta["crosscheck"]
    assert res.status == "ok" and cc["ok"] is True, cc
    assert cc["dv_pu"] <= 1e-6 and cc["dva_deg"] <= 1e-4
    nat = run_power_flow(net, 2026, engine="native")
    dv, da = max_diff(nat, res)
    assert dv <= 1e-6 and da <= 1e-4
    # data trafo benar-benar sampai ke pandapower: tanpa tap, rating, magnetisasi dan geser fasa hasilnya berbeda
    plain = run_power_flow(trafo_net(swap), 2026, engine="pandapower")
    assert abs(plain.buses["b"].vm_pu - res.buses["b"].vm_pu) > 1e-3
    assert abs(plain.buses["b"].va_deg - res.buses["b"].va_deg) > 20.0


def wrap(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


@pytest.mark.parametrize("engine", ["native", pytest.param("pandapower", marks=needs_pp)])
@pytest.mark.parametrize("shift", [150.0, 210.0, -90.0])
@pytest.mark.parametrize("swap", [False, True])
def test_geser_fasa_besar_hanya_memutar_sudut(engine, shift, swap):
    # Pada jaringan radial, geser fasa trafo (mis. Dyn5 = 150°) hanya memutar sudut bus di belakangnya; besar tegangan
    # sama dengan tanpa geser fasa. Start datar murni runtuh pada geser sebesar ini.
    base = run_power_flow(trafo_net(swap), 2026, engine=engine)
    res = run_power_flow(trafo_net(swap, shift=shift), 2026, engine=engine)
    assert res.status == "ok"
    for b in ("b", "d"):
        assert res.buses[b].vm_pu == pytest.approx(base.buses[b].vm_pu, abs=1e-8)
        assert wrap(res.buses[b].va_deg - base.buses[b].va_deg + shift) == pytest.approx(0.0, abs=1e-6)
    if engine == "pandapower":
        assert res.meta["crosscheck"]["ok"] is True


def test_tanpa_geser_fasa_start_tetap_datar():
    res = run_power_flow(trafo_net(False), 2026, engine="native")
    assert "start datar:" in res.islands[0].solver_log[0]


def q_net(qmax: float = 5.0) -> Network:
    net = mini(qmax=qmax)
    net.loads[0].pf = 0.7  # beban reaktif besar
    return net


@needs_pp
def test_batas_q_menjadikan_pq_dan_pf14():
    free = run_power_flow(q_net(), 2026, NO_Q, engine="pandapower")
    assert free.gens["G-2"].q_mvar > 5.0 + 1.0  # tanpa batas, pembangkit melebihi 5 Mvar
    res = run_power_flow(q_net(), 2026, engine="pandapower")
    assert res.status == "ok"
    g2 = res.gens["G-2"]
    assert g2.at_q_limit == "max" and g2.q_mvar == pytest.approx(5.0, abs=1e-6)
    assert res.buses["c"].vm_pu < 1.01 - 1e-4  # tegangan tidak lagi tertahan di setpoint
    pf14 = [i for i in res.issues if i.rule == "PF14"]
    assert [(i.id, i.sev) for i in pf14] == [("G-2", "info")]
    assert res.meta["crosscheck"]["ok"] is True and "PF15" not in rules(res)
    assert res.gens["G-1"].at_q_limit == ""
    assert abs(res.islands[0].balance_error_mw) < 1e-6


@needs_pp
def test_batas_q_minimum():
    net = mini(qmin=-1.0, qmax=50.0, vset=0.98)
    net.loads[0].mw, net.caps[0].mvar = 5.0, 80.0  # kapasitor besar: tegangan naik, pembangkit C harus menyerap Q
    res = run_power_flow(net, 2026, engine="pandapower")
    g2 = res.gens["G-2"]
    assert g2.at_q_limit == "min" and g2.q_mvar == pytest.approx(-1.0, abs=1e-6)
    assert [i.id for i in res.issues if i.rule == "PF14"] == ["G-2"] and "minimum" in next(i.msg for i in res.issues if i.rule == "PF14")
    assert res.meta["crosscheck"]["ok"] is True


@needs_pp
def test_semua_pv_mentok_tetap_tersusun():
    net = q_net(qmax=2.0)
    net.buses.append(Bus("d", "GI D", 150, "PV", 2000))
    net.lines.append(Line("L-2", "b", "d", 150, 30.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    net.gens.append(Gen("G-3", "PLTG D", "gas", 40.0, 2000, None, "d", qmin=-1.0, qmax=1.0))
    net.gens.append(Gen("G-4", "PLTG D2", "gas", 20.0, 2000, None, "d", qmin=-0.2, qmax=0.2))  # batas tidak sebanding kapasitas
    res = run_power_flow(net, 2026, engine="pandapower")
    assert res.status == "ok" and res.islands[0].status == "solved"
    pf14 = sorted(i.id for i in res.issues if i.rule == "PF14")
    assert pf14 == ["G-2", "G-3", "G-4"]  # satu temuan per pembangkit
    assert res.gens["G-3"].q_mvar == pytest.approx(1.0, abs=1e-6) and res.gens["G-4"].q_mvar == pytest.approx(0.2, abs=1e-6)
    assert res.buses["d"].q_gen_mvar == pytest.approx(1.2, abs=1e-6)
    assert res.meta["crosscheck"]["ok"] is True
    # bus slack menanggung sisa Q; hasil tetap seimbang
    assert abs(res.islands[0].balance_error_mw) < 1e-6
    # pulau hanya dengan bus slack (tanpa PV lain) juga tersusun
    solo = q_net()
    solo.gens = solo.gens[:1]
    res = run_power_flow(solo, 2026, engine="pandapower")
    assert res.status == "ok" and "PF14" not in rules(res) and res.meta["crosscheck"]["ok"] is True


@needs_pp
def test_satu_pulau_gagal_pulau_lain_tetap():
    net = mini()
    net.loads[0].mw = 4000.0  # jauh melampaui kemampuan saluran
    net.buses.append(Bus("s", "GI S", 150, "Slack", 2000))
    net.buses.append(Bus("t", "GI T", 150, "PQ", 2000))
    net.lines.append(Line("L-2", "s", "t", 150, 10.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    net.gens.append(Gen("G-9", "PLTU S", "coal", 100.0, 2000, None, "s"))
    net.loads.append(Load("D-2", "Beban T", "t", 20.0, 0.95))
    res = run_power_flow(net, 2026, engine="pandapower")
    assert res.status == "partial"
    bad, good = res.islands
    assert (bad.status, good.status) == ("not_converged", "solved")
    assert set(res.buses) == {"s", "t"}
    pf07 = [i for i in res.issues if i.rule == "PF07"]
    assert len(pf07) == 1 and pf07[0].sev == "alarm"
    assert "pandapower tidak konvergen" in pf07[0].det.lower()
    assert "LoadflowNotConverged" not in pf07[0].det and "Power Flow" not in pf07[0].det
    assert any("pandapower" in line for line in bad.solver_log)


@needs_pp
def test_frekuensi_60_ke_pandapower():
    def net(f):
        n = mini()
        n.f_hz = f
        n.lines[0].c, n.lines[0].len = 12.0, 150.0
        return n

    a = run_power_flow(net(60.0), 2026, engine="native")
    b = run_power_flow(net(60.0), 2026, engine="pandapower")
    dv, da = max_diff(a, b)
    assert dv <= 1e-6 and da <= 1e-4 and b.meta["options"]["f_hz"] == 60.0
    c = run_power_flow(net(50.0), 2026, engine="pandapower")
    assert abs(c.buses["b"].vm_pu - b.buses["b"].vm_pu) > 1e-4


@needs_pp
def test_mesin_bawaan_pandapower_bila_ada():
    res = run_power_flow(mini(), 2026)
    assert res.meta["engine"] == "pandapower" and res.meta["crosscheck"]["ok"] is True
    assert "PF16" not in rules(res)
    assert run_power_flow(mini(), 2026, PowerFlowOptions(engine="native")).meta["engine"] == "native"
    off = run_power_flow(mini(), 2026, PowerFlowOptions(crosscheck=False))
    assert off.meta["engine"] == "pandapower" and off.meta["crosscheck"] is None


@needs_pp
def test_batas_q_tanpa_pembatasan_tidak_ditandai():
    res = run_power_flow(q_net(), 2026, NO_Q, engine="pandapower")
    assert "PF14" not in rules(res) and res.gens["G-2"].at_q_limit == ""
    assert res.buses["c"].vm_pu == pytest.approx(1.01, abs=1e-9)


@needs_pp
def test_build_island_net_per_elemen():
    from nusagrid.engine import pp_pf

    net = q_net()
    plan = build_plan(net, 2026)
    ppn = pp_pf.build_island_net(plan.islands[0], net, plan)
    pn = ppn.net
    assert len(pn.bus) == 3 and len(pn.line) == 1 and len(pn.trafo) == 1
    assert len(pn.ext_grid) == 1 and len(pn.gen) == 1 and len(pn.load) == 1 and len(pn.shunt) == 1
    assert pn.shunt.q_mvar.iloc[0] == pytest.approx(-10.0)
    assert pn.gen.max_q_mvar.iloc[0] == pytest.approx(5.0)
    assert pn.f_hz == 50.0


def test_tanpa_pandapower_native_dan_pf16(monkeypatch):
    monkeypatch.setattr(PandapowerEngine, "available", lambda self: False)
    def with_oltc():
        net = mini()
        t = net.trafos[0]
        t.oltc, t.tap_min, t.tap_max, t.tap_pos, t.tap_neutral, t.tap_step = True, -9, 9, 0, 0, 1.25
        net.gens[0].slack_w = net.gens[1].slack_w = 1.0
        return net

    ds = PowerFlowOptions(distributed_slack=True)
    res = run_power_flow(with_oltc(), 2026, ds)
    assert res.meta["engine"] == "native" and res.status == "ok" and res.buses
    pf16 = [i for i in res.issues if i.rule == "PF16"]
    assert len(pf16) == 1 and pf16[0].sev == "caution"
    # tahap 2 deret waktu: native menjalankan OLTC; PF16 hanya untuk slack terdistribusi
    assert pf16[0].msg == "Kontrol otomatis tidak dijalankan" and "slack terdistribusi" in pf16[0].det
    assert "batas daya reaktif" not in pf16[0].det and "OLTC" not in pf16[0].det
    assert "pip install pandapower" in pf16[0].msg + pf16[0].det
    assert res.meta["crosscheck"] is None
    assert "PF16" not in rules(run_power_flow(mini(), 2026))  # hanya data batas Q: native menjalankannya
    # dua pulau: PF16 tetap sekali
    two = with_oltc()
    two.buses += [Bus("s", "GI S", 150, "Slack", 2000), Bus("t", "GI T", 150, "PV", 2000)]
    two.lines.append(Line("L-2", "s", "t", 150, 10.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    two.gens += [Gen("G-8", "PLTU S", "coal", 100.0, 2000, None, "s"), Gen("G-9", "PLTU T", "coal", 30.0, 2000, None, "t")]
    two.loads.append(Load("D-2", "Beban T", "t", 20.0, 0.95))
    assert rules(run_power_flow(two, 2026, ds)).count("PF16") == 1


def test_cek_silang_native_tidak_konvergen_tanpa_inf():
    from nusagrid.engine import pp_pf
    from nusagrid.engine.schema import RawSolution

    class Fake:
        """Mesin non-native yang mengaku konvergen pada kasus yang tidak dapat diselesaikan native."""

        id, name, version, solver = "palsu", "Mesin palsu", "1.0", "tetap"

        def available(self):
            return True

        def solve(self, case, tol, max_iter):
            return RawSolution(True, np.ones(case.n, dtype=complex), 1, 0.0, ["palsu"])

    net = mini()
    net.loads[0].mw = 4000.0  # native tidak konvergen
    plan = build_plan(net, 2026)
    cc = pp_pf.crosscheck(plan.islands[0].case, Fake().solve(plan.islands[0].case, 1e-8, 30))
    assert cc["ok"] is False and cc["reason"] == "native tidak konvergen" and cc["dv_pu"] is None
    assert isinstance(cc["bus"], str)
    res = run_power_flow(net, 2026, engine=Fake())
    pf15 = [i for i in res.issues if i.rule == "PF15"]
    assert len(pf15) == 1 and "tidak dapat memastikan" in pf15[0].msg and "tidak konvergen" in pf15[0].det
    assert "inf" not in (pf15[0].msg + pf15[0].det).lower()
    m = res.meta["crosscheck"]
    assert m["ok"] is False and m["reason"] == "native tidak konvergen" and m["dv_pu"] is None


@needs_pp
def test_galat_setelah_runpp_tidak_mentah_di_pf07(monkeypatch):
    from nusagrid.engine import pp_pf

    def boom(*a, **k):
        raise RuntimeError("galat mentah XYZ")

    monkeypatch.setattr(pp_pf, "_read", boom)
    res = run_power_flow(mini(), 2026, engine="pandapower")
    assert res.status == "partial" and res.islands[0].status == "not_converged"
    pf07 = [i for i in res.issues if i.rule == "PF07"]
    assert len(pf07) == 1 and "XYZ" not in pf07[0].msg + pf07[0].det and "RuntimeError" not in pf07[0].det
    assert "tidak dapat dibaca" in pf07[0].det
    assert any("galat mentah XYZ" in line for line in res.islands[0].solver_log)


@needs_pp
def test_galat_mesin_per_pulau_tidak_mentah_di_pf07():
    class Boom(PandapowerEngine):
        def solve_island(self, isl, net, plan, tol=1e-8, max_iter=30):
            raise ValueError("galat mentah ABC")

    res = run_power_flow(mini(), 2026, engine=Boom())
    pf07 = [i for i in res.issues if i.rule == "PF07"]
    assert len(pf07) == 1 and "ABC" not in pf07[0].msg + pf07[0].det
    assert any("galat mentah ABC" in line for line in res.islands[0].solver_log)


@needs_pp
def test_cek_silang_yang_gagal_dijalankan_menjadi_pf15(monkeypatch):
    from nusagrid.engine import pp_pf

    def boom(*a, **k):
        raise FloatingPointError("galat mentah QRS")

    monkeypatch.setattr(pp_pf, "_compare", boom)
    res = run_power_flow(mini(), 2026, engine="pandapower")  # tidak melempar
    assert res.status == "ok" and res.buses
    pf15 = [i for i in res.issues if i.rule == "PF15"]
    assert len(pf15) == 1 and "gagal dijalankan" in pf15[0].det and "QRS" not in pf15[0].msg + pf15[0].det
    m = res.meta["crosscheck"]
    assert m["ok"] is False and m["reason"] == "cek silang gagal dijalankan" and m["dv_pu"] is None
    assert any("galat mentah QRS" in line for line in res.islands[0].solver_log)


def chain_2000() -> Network:
    """Rantai radial 2.000 bus 150 kV dengan C saluran dan pembangkit PV setiap 20 bus (spec §14)."""
    n = 2000
    buses = [Bus(f"b{i}", f"B{i}", 150, "Slack" if i == 0 else ("PV" if i % 20 == 0 else "PQ"), 2000) for i in range(n)]
    lines = [Line(f"L{i}", f"b{i-1}", f"b{i}", 150, 5.0, None, 0.05, 0.3, 300.0, 2000, 1, c=10.0) for i in range(1, n)]
    gens = [Gen(f"G{i}", f"G{i}", "coal", 30.0 if i else 200.0, 2000, None, f"b{i}") for i in range(0, n, 20)]
    loads = [Load(f"D{i}", f"D{i}", f"b{i}", 0.5, 0.9) for i in range(1, n)]
    return Network(buses, lines, [], gens, loads, [])


@needs_pp
@pytest.mark.slow
def test_waktu_2000_bus_paling_lama_3_detik():
    """Satu aliran daya 2.000 bus dengan opsi bawaan (pandapower dan cek silang) selesai dalam 3 s.
    Impor pandapower (sekali per proses, sekitar 4 s di mesin pengembang) tidak ikut diukur."""
    import time

    import pandapower  # noqa: F401  impor sekali per proses, di luar yang diukur

    net = chain_2000()
    t = time.perf_counter()
    res = run_power_flow(net, 2026, PowerFlowOptions())
    dt = time.perf_counter() - t
    assert res.status == "ok" and res.meta["engine"] == "pandapower" and res.meta["crosscheck"]["ok"] is True
    assert dt <= 3.0, f"{dt:.2f} s"


@needs_pp
def test_load_q_menggantikan_pf_di_pandapower():
    from nusagrid.engine.pp_pf import build_island_net

    net = mini()
    net.loads[0].mw, net.loads[0].pf, net.loads[0].q = 10.0, 0.9, -5.0
    plan = build_plan(net, 2030)
    pn = build_island_net(plan.islands[0], net, plan).net
    assert pn.load.q_mvar.tolist() == pytest.approx([-5.0 * GROW[2030]])


@needs_pp
def test_saluran_r_nol_cocok_pandapower_dan_native():
    net = mini()
    net.lines[0].r = 0.0
    res = run_power_flow(net, 2026, NO_Q)
    assert res.status == "ok" and res.meta["crosscheck"]["ok"]


def _q_min_net() -> Network:
    net = mini(qmin=-1.0, qmax=50.0, vset=0.98)
    net.loads[0].mw, net.caps[0].mvar = 5.0, 80.0
    return net


def _semua_pv_mentok() -> Network:
    net = q_net(qmax=2.0)
    net.buses.append(Bus("d", "GI D", 150, "PV", 2000))
    net.lines.append(Line("L-2", "b", "d", 150, 30.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    net.gens.append(Gen("G-3", "PLTG D", "gas", 40.0, 2000, None, "d", qmin=-1.0, qmax=1.0))
    net.gens.append(Gen("G-4", "PLTG D2", "gas", 20.0, 2000, None, "d", qmin=-0.2, qmax=0.2))
    return net


@needs_pp
@pytest.mark.parametrize("make", [q_net, _q_min_net, _semua_pv_mentok])
def test_native_batas_q_sama_dengan_pandapower(make):
    net = make()
    a = run_power_flow(net, 2026, engine="native")
    b = run_power_flow(net, 2026, engine="pandapower")
    assert a.status == b.status == "ok"
    assert set(a.buses) == set(b.buses) and set(a.gens) == set(b.gens)
    assert max(abs(a.buses[k].vm_pu - b.buses[k].vm_pu) for k in a.buses) <= 1e-6
    assert max(abs(a.gens[k].q_mvar - b.gens[k].q_mvar) for k in a.gens) <= 1e-4
    assert {k: g.at_q_limit for k, g in a.gens.items()} == {k: g.at_q_limit for k, g in b.gens.items()}
    assert any(g.at_q_limit for g in a.gens.values())  # batasnya benar-benar mengikat
    pf14 = lambda res: sorted((i.id, i.sev, i.msg, i.det) for i in res.issues if i.rule == "PF14")
    assert pf14(a) == pf14(b) and pf14(a)


def test_batas_q_tidak_tuntas_menghasilkan_pf24(monkeypatch):
    normal = run_power_flow(q_net(qmax=2.0), 2026, engine="native")
    assert "PF14" in rules(normal) and "PF24" not in rules(normal)

    monkeypatch.setattr(nv, "Q_MAX_ROUNDS", 0)
    res = run_power_flow(q_net(qmax=2.0), 2026, engine="native")
    (pf24,) = [i for i in res.issues if i.rule == "PF24"]
    assert (pf24.sev, pf24.k, pf24.id) == ("caution", "bus", "c")
    assert pf24.msg == "Batas Q pembangkit tidak tuntas diberlakukan"
    assert "C" in pf24.det and "0 putaran" in pf24.det
    (line,) = [a for a in res.meta["assumptions"] if a.startswith("Kontrol otomatis")]
    assert "batas daya reaktif tidak tuntas diberlakukan pada 1 pulau (lihat PF24)" in line
    assert "batas daya reaktif diberlakukan" not in line

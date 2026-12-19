"""Slack terdistribusi: bobot pembangkit pengatur (`slack_w`), pembagian P oleh pandapower
(`runpp(distributed_slack=True)`), kasus terkendali untuk cek silang, temuan PF21, dan opsi yang mati secara bawaan."""
import pytest

from nusagrid.core.model import Bus, Cap, Gen, Line, Load, Network, Trafo, load_q
from nusagrid.engine import PowerFlowOptions, pp_net, pp_pf, run_power_flow
from nusagrid.engine.convert import build_plan
from nusagrid.fmt import fm

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")
YEAR = 2026
W = {"G-S": 1.0, "G-A": 2.0, "G-B": 1.0}  # bobot slack : PV a : PV b = 1 : 2 : 1


def _net(weights=W, qmax_b=100.0) -> Network:
    """Empat bus 150 kV melingkar: slack s, PV a (P 50 MW), PV b (P 40 MW), dan bus beban d (200 MW)."""
    w = dict(weights or {})
    return Network(
        buses=[
            Bus("s", "GI Sumber", 150, "Slack", 2000),
            Bus("a", "GI A", 150, "PV", 2000),
            Bus("b", "GI B", 150, "PV", 2000),
            Bus("d", "GI Beban", 150, "PQ", 2000),
        ],
        lines=[
            Line("L-1", "s", "a", 150, 40.0, "hawk", 0.12, 0.42, 300.0, 2000, 1, c=9.0),
            Line("L-2", "a", "d", 150, 50.0, "hawk", 0.12, 0.42, 300.0, 2000, 1, c=9.0),
            Line("L-3", "b", "d", 150, 40.0, "hawk", 0.12, 0.42, 300.0, 2000, 1, c=9.0),
            Line("L-4", "s", "b", 150, 60.0, "hawk", 0.12, 0.42, 300.0, 2000, 1, c=9.0),
        ],
        trafos=[],
        gens=[
            Gen("G-S", "PLTU Sumber", "coal", 500.0, 2000, None, "s", slack_w=w.get("G-S")),
            Gen("G-A", "PLTU A", "coal", 200.0, 2000, None, "a", p=50.0, vset=1.01, qmin=-100.0, qmax=100.0,
                slack_w=w.get("G-A")),
            Gen("G-B", "PLTG B", "gas", 150.0, 2000, None, "b", p=40.0, vset=1.0, qmin=-100.0, qmax=qmax_b,
                slack_w=w.get("G-B")),
        ],
        loads=[Load("D-1", "Beban", "d", 200.0, 0.9)],
    )


def _opts(**kw):
    kw.setdefault("enforce_q_limits", False)
    return PowerFlowOptions(vm_setpoint=1.0, **kw)


def _pp_direct(net: Network) -> tuple:
    """({id pembangkit: P MW}, {id bus: V pu}) dari pandapower langsung dengan slack_weight yang sama."""
    import pandapower as pp

    pn = pp.create_empty_network(f_hz=net.f_hz, sn_mva=100.0)
    ix = {b.id: pp.create_bus(pn, vn_kv=b.kv) for b in net.buses}
    for l in net.lines:
        pp.create_line_from_parameters(
            pn, ix[l.a], ix[l.b], length_km=l.len, r_ohm_per_km=l.r, x_ohm_per_km=l.x, c_nf_per_km=l.c, max_i_ka=1.0,
        )
    gf = net.growth_factor(YEAR)
    for d in net.loads:
        pp.create_load(pn, ix[d.bus], p_mw=d.mw * gf, q_mvar=load_q(d, gf))
    g_s, g_a, g_b = net.gens
    eg = pp.create_ext_grid(pn, ix["s"], vm_pu=1.0, va_degree=0.0, slack_weight=g_s.slack_w)
    gi = {g.id: pp.create_gen(pn, ix[g.bus], p_mw=g.p, vm_pu=g.vset, slack_weight=g.slack_w) for g in (g_a, g_b)}
    with pp_net.quiet():
        pp.runpp(pn, distributed_slack=True, calculate_voltage_angles=True, tolerance_mva=1e-10, init="flat", numba=False)
    p = {g: float(pn.res_gen.p_mw[i]) for g, i in gi.items()}
    p["G-S"] = float(pn.res_ext_grid.p_mw[eg])
    return p, {b: float(pn.res_bus.vm_pu[i]) for b, i in ix.items()}


def _runpp_spy(monkeypatch) -> list:
    """Catat argumen setiap panggilan pandapower.runpp."""
    import pandapower as pp

    calls = []
    real = pp.runpp

    def spy(net, **kw):
        calls.append(dict(kw))
        return real(net, **kw)

    monkeypatch.setattr(pp, "runpp", spy)
    return calls


@needs_pp
def test_slack_terdistribusi_cocok_pandapower_langsung():
    net = _net()
    p_ref, v_ref = _pp_direct(net)
    res = run_power_flow(net, YEAR, _opts(distributed_slack=True))
    assert res.status == "ok"
    for g, p in p_ref.items():
        assert abs(res.gens[g].p_mw - p) <= 1e-6, (g, res.gens[g].p_mw, p)
    assert max(abs(res.buses[b].vm_pu - v) for b, v in v_ref.items()) <= 1e-6
    # P benar-benar dibagi 1 : 2 : 1 terhadap jadwal (slack dijadwalkan 0)
    d_s, d_a, d_b = p_ref["G-S"], p_ref["G-A"] - 50.0, p_ref["G-B"] - 40.0
    assert d_s > 1.0 and abs(d_a - 2 * d_s) <= 1e-6 and abs(d_b - d_s) <= 1e-6
    # bus PV melaporkan P hasil pembagian, dan neraca pulau tetap tertutup
    assert abs(res.buses["a"].p_gen_mw - p_ref["G-A"]) <= 1e-6
    assert abs(res.islands[0].balance_error_mw) < 1e-6
    assert res.meta["options"]["distributed_slack"] is True
    assert "slack terdistribusi" in " ".join(res.islands[0].solver_log).lower()
    assert not [i for i in res.issues if i.rule in ("PF15", "PF21")]


@needs_pp
def test_slack_terdistribusi_mati_bawaan(monkeypatch):
    calls = _runpp_spy(monkeypatch)
    res = run_power_flow(_net(), YEAR, _opts())
    assert calls and all("distributed_slack" not in kw for kw in calls)
    ref = run_power_flow(_net(weights=None), YEAR, _opts())
    assert res.meta["options"]["distributed_slack"] is False
    assert res.gens["G-A"].p_mw == 50.0 and res.gens["G-B"].p_mw == 40.0
    assert {g: r.p_mw for g, r in res.gens.items()} == {g: r.p_mw for g, r in ref.gens.items()}
    assert {b: r.vm_pu for b, r in res.buses.items()} == {b: r.vm_pu for b, r in ref.buses.items()}
    assert res.islands[0].solver_log == ref.islands[0].solver_log
    assert not [i for i in res.issues if i.rule == "PF21"]


def test_bobot_pada_pembangkit_pq_pf21_info():
    net = _net()
    net.gens.append(Gen("G-P", "PLTS Beban", "solar", 20.0, 2000, None, "d", slack_w=3.0))
    plan = build_plan(net, YEAR, _opts(distributed_slack=True))
    (pf21,) = [i for i in plan.issues if i.rule == "PF21"]
    assert pf21.sev == "info" and pf21.k == "gen" and pf21.id == "G-P"
    assert plan.islands[0].controls.slack_w == W
    assert not plan.blocked


def test_bobot_negatif_pf21_dianggap_nol():
    plan = build_plan(_net(weights={"G-S": 1.0, "G-A": -2.0, "G-B": 1.0}), YEAR, _opts(distributed_slack=True))
    (pf21,) = [i for i in plan.issues if i.rule == "PF21"]
    assert pf21.sev == "caution" and pf21.id == "G-A"
    assert plan.islands[0].controls.slack_w == {"G-S": 1.0, "G-B": 1.0}


def test_bobot_diabaikan_bila_opsi_mati():
    net = _net(weights={"G-S": 1.0, "G-A": -2.0})
    net.gens.append(Gen("G-P", "PLTS Beban", "solar", 20.0, 2000, None, "d", slack_w=3.0))
    plan = build_plan(net, YEAR, _opts())
    assert not [i for i in plan.issues if i.rule == "PF21"]
    assert plan.islands[0].controls.slack_w == {}


@needs_pp
def test_semua_bobot_nol_tidak_berpengaruh(monkeypatch):
    calls = _runpp_spy(monkeypatch)
    res = run_power_flow(_net(weights={"G-S": 0.0}), YEAR, _opts(distributed_slack=True))
    assert calls and all("distributed_slack" not in kw for kw in calls)
    ref = run_power_flow(_net(weights=None), YEAR, _opts())
    assert {g: r.p_mw for g, r in res.gens.items()} == {g: r.p_mw for g, r in ref.gens.items()}
    assert {b: r.vm_pu for b, r in res.buses.items()} == {b: r.vm_pu for b, r in ref.buses.items()}
    extra = [line for line in res.islands[0].solver_log if line not in ref.islands[0].solver_log]
    assert len(extra) == 1 and "slack terdistribusi" in extra[0].lower(), extra


@needs_pp
def test_bobot_slack_nol_sudut_tetap_acuan():
    # bus slack tidak ikut menanggung selisih (bobot 0), tetapi tetap menjadi acuan sudut
    res = run_power_flow(_net(weights={"G-A": 1.0, "G-B": 1.0}), YEAR, _opts(distributed_slack=True))
    assert res.status == "ok"
    assert abs(res.gens["G-S"].p_mw) <= 1e-6
    assert res.buses["s"].va_deg == 0.0
    assert abs((res.gens["G-A"].p_mw - 50.0) - (res.gens["G-B"].p_mw - 40.0)) <= 1e-6
    assert res.meta["crosscheck"]["ok"]
    assert not [i for i in res.issues if i.rule in ("PF08", "PF13")]


@needs_pp
@pytest.mark.parametrize("enforce", [False, True])
def test_cek_silang_slack_terdistribusi_lolos(enforce):
    net = _net(qmax_b=5.0)  # dengan batas Q diberlakukan, G-B mentok dan bus b menjadi PQ
    res = run_power_flow(net, YEAR, _opts(distributed_slack=True, enforce_q_limits=enforce))
    assert res.status == "ok"
    cc = res.meta["crosscheck"]
    assert cc["ok"], cc
    assert cc["dv_pu"] <= pp_pf.CC_DV_PU and cc["dva_deg"] <= pp_pf.CC_DVA_DEG
    assert res.gens["G-A"].p_mw > 50.0 + 1.0 and res.gens["G-B"].p_mw > 40.0 + 1.0
    assert (res.gens["G-B"].at_q_limit == "max") is enforce
    assert res.islands[0].residual_pu < 1e-7
    assert abs(res.islands[0].balance_error_mw) < 1e-6


def _net_kontrol() -> Network:
    """Jaringan slack terdistribusi ditambah shunt terkendali di bus d dan trafo OLTC d -> e (beban 20 kV)."""
    net = _net()
    net.buses.append(Bus("e", "GD Beban", 20, "PQ", 2000))
    net.trafos.append(
        Trafo(
            "T-1", "Trafo GI", "d", "e", 60.0, 12.0, 2000, vkr=0.4, kv_hv=150.0, kv_lv=20.0, tap_side="hv", tap_pos=0.0,
            tap_neutral=0.0, tap_min=-9.0, tap_max=9.0, tap_step=1.25, oltc=True, ctrl_vmin=0.985, ctrl_vmax=1.015,
        )
    )
    net.loads.append(Load("D-2", "Beban 20 kV", "e", 40.0, 0.9))
    net.caps.append(Cap("K-1", "Shunt GI Beban", "d", 10.0, 2000, steps=6, step=0, ctrl=True, ctrl_vmin=0.99, ctrl_vmax=1.03))
    return net


@needs_pp
@pytest.mark.parametrize("enforce", [False, True])
def test_cek_silang_slack_terdistribusi_dengan_oltc_dan_shunt(enforce):
    net = _net_kontrol()
    res = run_power_flow(net, YEAR, _opts(distributed_slack=True, enforce_q_limits=enforce))
    assert res.status == "ok"
    assert res.branches["trafo:T-1"].tap_pos != 0.0 and res.shunts["K-1"].step > 0  # kedua kontrol bekerja
    assert res.gens["G-A"].p_mw > 50.0 + 1.0
    assert res.meta["crosscheck"]["ok"], res.meta["crosscheck"]
    assert not [i for i in res.issues if i.rule in ("PF15", "PF21")]
    assert abs(res.islands[0].balance_error_mw) < 1e-6


@needs_pp
def test_slack_terdistribusi_tetap_pada_hitungan_ulang_tanpa_pengendali(monkeypatch):
    """Pengendali tidak mencapai keadaan tetap: pulau dihitung ulang tanpa pengendali OLTC dan shunt, tetapi slack
    terdistribusi (bukan pengendali) tetap berjalan; P akhir dan kasus untuk cek silang mengikuti hitungan ulang."""

    class ControllerNotConverged(Exception):
        pass

    real = pp_pf._runpp

    def fake(ppn, plan, tol, max_iter, init, run_control=False, **kw):
        if run_control:
            raise ControllerNotConverged("uji")
        return real(ppn, plan, tol, max_iter, init, run_control=run_control, **kw)

    monkeypatch.setattr(pp_pf, "_runpp", fake)
    net = _net_kontrol()
    opts = _opts(distributed_slack=True)
    plan = build_plan(net, YEAR, opts)
    (isl,) = plan.islands
    sol = pp_pf.solve_island(isl, net, plan)
    assert sol.converged
    assert len(sol.state.skipped) == 2 and set(sol.state.gen_p) == {"G-S", "G-A", "G-B"}
    ia, ib = isl.case.bus_ids.index("a"), isl.case.bus_ids.index("b")
    assert abs(sol.case.pg[ia] - sol.state.gen_p["G-A"]) <= 1e-12 and sol.state.gen_p["G-A"] > 51.0
    assert abs(sol.case.pg[ib] - sol.state.gen_p["G-B"]) <= 1e-12
    res = run_power_flow(net, YEAR, opts)
    assert res.meta["crosscheck"]["ok"], res.meta["crosscheck"]
    assert abs(res.gens["G-A"].p_mw - sol.state.gen_p["G-A"]) <= 1e-9
    assert sorted(i.id for i in res.issues if i.rule == "PF21") == ["K-1", "T-1"]


def test_mesin_native_slack_tunggal():
    net = _net()
    res = run_power_flow(net, YEAR, _opts(distributed_slack=True), engine="native")
    ref = run_power_flow(_net(weights=None), YEAR, _opts(), engine="native")
    assert res.status == "ok"
    assert {g: r.p_mw for g, r in res.gens.items()} == {g: r.p_mw for g, r in ref.gens.items()}
    assert res.gens["G-A"].p_mw == 50.0


def _net_lebih() -> Network:
    """G-B (kapasitas 60 MW) satu-satunya pembangkit berbobot: menanggung seluruh selisih, sekitar 157 MW."""
    net = _net(weights={"G-S": 0.0, "G-A": 0.0, "G-B": 5.0})
    net.gens[2].mw = 60.0
    return net


@needs_pp
def test_pf22_p_melebihi_kapasitas_setelah_slack_terdistribusi():
    res = run_power_flow(_net_lebih(), YEAR, _opts(distributed_slack=True))
    p = res.gens["G-B"].p_mw
    assert p > 150.0
    (pf22,) = [i for i in res.issues if i.rule == "PF22"]
    assert pf22.sev == "caution" and pf22.k == "gen" and pf22.id == "G-B"
    text = pf22.msg + " " + pf22.det
    assert fm(p, 1) in text and fm(60.0, 1) in text and fm(p - 60.0, 1) in text and "," in fm(p, 1)


@needs_pp
def test_pf22_tidak_muncul_dalam_kapasitas():
    res = run_power_flow(_net(), YEAR, _opts(distributed_slack=True))
    assert all(r.p_mw <= r.cap_mw for r in res.gens.values())
    assert not [i for i in res.issues if i.rule == "PF22"]


@needs_pp
def test_pf22_tidak_untuk_pembangkit_yang_tidak_ikut_slack_terdistribusi():
    """Pembangkit di bus beban dengan P terjadwal di atas kapasitas tidak ikut slack terdistribusi: hanya PF20
    (P terjadwal), bukan PF22."""
    net = _net()
    net.gens.append(Gen("G-P", "PLT Beban", "coal", 20.0, 2000, None, "d", p=30.0))
    res = run_power_flow(net, YEAR, _opts(distributed_slack=True))
    assert res.status == "ok"
    assert [i.id for i in res.issues if i.rule == "PF20"] == ["G-P"]
    assert not [i for i in res.issues if i.rule == "PF22"]


@needs_pp
def test_pf22_tidak_muncul_bila_opsi_mati():
    res = run_power_flow(_net_lebih(), YEAR, _opts())
    assert not [i for i in res.issues if i.rule == "PF22"]

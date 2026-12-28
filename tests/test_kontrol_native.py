"""Kendali OLTC dan shunt bertingkat di mesin native (`engine.native_ctrl`): aturan langkah sama dengan
`DiscreteTapControl` dan `DiscreteShuntController` pandapower 3.5.6, jaring pengaman PF21 yang sama, PF16 native yang
kini hanya menyebut slack terdistribusi, dan hasil model tanpa data kendali yang tidak berubah."""
import numpy as np
import pytest

from nusagrid.core.model import Bus, Cap, Gen, Load, Network, Trafo
from nusagrid.engine import PowerFlowOptions, run_power_flow
from nusagrid.engine.convert import build_plan
from nusagrid.engine.native import NativeEngine, solve_newton

from test_engine_pp_pf import q_net
from test_engine_run import _net_kontrol
from test_kontrol_oltc import YEAR, _net as oltc_net, needs_pp
from test_kontrol_shunt import _net as shunt_net, _reaktor

NATIVE = frozenset({"tap_control", "shunt_control"})


def _opts(**kw):
    return PowerFlowOptions(vm_setpoint=1.0, enforce_q_limits=False, **kw)


def _pf17(res) -> list:
    return sorted((i.k, i.id, i.msg, i.det) for i in res.issues if i.rule == "PF17")


def _pf21(res) -> list:
    return sorted((i.k, i.id, i.msg, i.det) for i in res.issues if i.rule == "PF21")


def _both(net: Network, opt: PowerFlowOptions) -> tuple:
    nat = run_power_flow(net, YEAR, opt, engine="native")
    ref = run_power_flow(net, YEAR, opt, engine="pandapower")
    assert nat.status == ref.status and nat.status in ("ok", "partial")
    return nat, ref


def _same_v(nat, ref, tol: float = 1e-6) -> None:
    assert set(nat.buses) == set(ref.buses)
    dv = max(abs(nat.buses[b].vm_pu - ref.buses[b].vm_pu) for b in ref.buses)
    assert dv <= tol, dv


# tap_side x bus kendali (sisi rendah "d" atau sisi tinggi "m") x tanda langkah tap; pita sisi tinggi dibuat di bawah
# tegangan bus m supaya tap juga melangkah ke arah sebaliknya
CASES = [
    (side, ctrl, step, band)
    for side in ("hv", "lv")
    for ctrl, band in ((None, (0.985, 1.015)), ("m", (0.985, 1.015)), ("m", (0.90, 0.95)))
    for step in (1.25, -1.25)
]


@needs_pp
@pytest.mark.parametrize("tap_side, ctrl, step, band", CASES)
def test_oltc_native_sama_pandapower(tap_side, ctrl, step, band):
    net = oltc_net(tap_side=tap_side, tap_step=step, ctrl_bus=ctrl, ctrl_vmin=band[0], ctrl_vmax=band[1])
    nat, ref = _both(net, _opts(tap_control=True))
    tap = ref.branches["trafo:T-1"].tap_pos
    assert tap != 0.0  # pengendali benar-benar melangkah
    assert nat.branches["trafo:T-1"].tap_pos == tap
    _same_v(nat, ref)
    assert _pf17(nat) == _pf17(ref)
    assert not [i for i in nat.issues if i.rule in ("PF07", "PF16", "PF21")]
    log = " ".join(nat.islands[0].solver_log)
    assert "Kontrol tap OLTC (native)" in log


@needs_pp
@pytest.mark.parametrize(
    "net",
    [
        shunt_net(),  # kapasitor: tegangan rendah, tingkat naik
        shunt_net(mw=120.0),  # kapasitor mentok di tingkat maks (PF17)
        _reaktor(),  # reaktor: tegangan tinggi, tingkat naik
        _reaktor(steps=1, mvar=-2.0),  # reaktor mentok (PF17)
        shunt_net(step=6, mw=10.0),  # kapasitor yang tingkatnya turun
    ],
    ids=["kapasitor", "kapasitor-mentok", "reaktor", "reaktor-mentok", "kapasitor-turun"],
)
def test_shunt_native_sama_pandapower(net):
    nat, ref = _both(net, _opts(shunt_control=True))
    assert nat.shunts["K-1"].step == ref.shunts["K-1"].step
    _same_v(nat, ref)
    assert _pf17(nat) == _pf17(ref)
    assert not [i for i in nat.issues if i.rule in ("PF07", "PF16", "PF21")]
    assert "Kontrol tingkat shunt (native)" in " ".join(nat.islands[0].solver_log)


def test_shunt_native_mentok_ada_pf17():
    nat = run_power_flow(shunt_net(mw=120.0), YEAR, _opts(), engine="native")
    assert nat.shunts["K-1"].step == 6
    assert [i.id for i in nat.issues if i.rule == "PF17"] == ["K-1"]


def _oltc_shunt() -> Network:
    net = oltc_net()
    net.caps.append(Cap("K-1", "Shunt GI Tengah", "m", 10.0, 2000, steps=6, step=0, ctrl=True, ctrl_vmin=0.98, ctrl_vmax=1.02))
    return net


@needs_pp
def test_oltc_dan_shunt_bersama_native():
    nat, ref = _both(_oltc_shunt(), _opts())
    assert ref.shunts["K-1"].step > 0 and ref.branches["trafo:T-1"].tap_pos != 0.0
    assert nat.shunts["K-1"].step == ref.shunts["K-1"].step
    assert nat.branches["trafo:T-1"].tap_pos == ref.branches["trafo:T-1"].tap_pos
    _same_v(nat, ref)
    assert _pf17(nat) == _pf17(ref)
    (line,) = [a for a in nat.meta["assumptions"] if a.startswith("Kontrol otomatis")]
    assert "OLTC dijalankan pada 1 trafo" in line and "kendali tingkat shunt dijalankan pada 1 shunt" in line


@needs_pp
def test_qv_dengan_oltc_dan_shunt_sama_pandapower():
    """Q(V) di dalam Newton bersama OLTC, shunt, dan beban ZIP di bus d: keadaan diskret akhir dan tegangan native
    sama dengan pandapower. Putaran luar lama (mulai dari kurva pada 1 pu) berakhir di tingkat shunt 2 dengan Q 3,71 Mvar.
    pandapower mulai dari q native, jadi nilai keadaannya juga dipatok di sini, bukan hanya paritasnya."""
    net = _oltc_shunt()
    net.gens.append(Gen("G-QV", "PLTS", "solar", 20.0, 2000, None, "d", p=15.0, q_mode="qv", qv_v1=0.99, qv_v2=1.01,
                        qv_q=0.4))
    net.loads.append(Load("D-Z", "Beban ZIP", "d", 5.0, 0.9, zp=50.0, ip=20.0))
    nat, ref = _both(net, _opts(tap_control=True, shunt_control=True))
    assert nat.shunts["K-1"].step == ref.shunts["K-1"].step == 1
    assert nat.branches["trafo:T-1"].tap_pos == ref.branches["trafo:T-1"].tap_pos == -3.0
    assert nat.gens["G-QV"].q_mvar == pytest.approx(7.671, abs=1e-3)
    assert nat.gens["G-QV"].q_mvar == pytest.approx(ref.gens["G-QV"].q_mvar, abs=1e-4)
    _same_v(nat, ref)


@needs_pp
def test_kendali_berayun_native_pf21():
    """Kasus berayun dari test_shunt_berayun_dihitung_ulang_pf21: satu tingkat reaktor menggeser tegangan lebih dari
    lebar pita. Native juga habis putaran, menghitung pulau pada tingkat tercatat, dan memberi PF21 yang sama."""
    net = _reaktor(mvar=-10.0, steps=4, step=1)
    nat, ref = _both(net, _opts())
    tanpa = run_power_flow(_reaktor(mvar=-10.0, steps=4, step=1, ctrl=None), YEAR, _opts(), engine="native")
    assert nat.islands[0].status == "solved"
    assert _pf21(nat) == _pf21(ref) and [i.id for i in nat.issues if i.rule == "PF21"] == ["K-1"]
    assert nat.shunts["K-1"].step == 1
    assert max(abs(nat.buses[b].vm_pu - tanpa.buses[b].vm_pu) for b in tanpa.buses) <= 1e-12
    log = " ".join(nat.islands[0].solver_log)
    assert "dihitung ulang tanpa pengendali" in log and "30 langkah" in log
    (line,) = [a for a in nat.meta["assumptions"] if a.startswith("Kontrol otomatis")]
    assert "kendali tingkat shunt dijalankan pada 0 shunt (1 dilewati, lihat PF21)" in line


@needs_pp
def test_kendali_berayun_oltc_dan_shunt_native_pf21():
    net = _reaktor(mvar=-10.0, steps=4, step=1)
    net.buses.append(Bus("e", "GD Beban", 20, "PQ", 2000))
    net.trafos.append(
        Trafo(
            "T-1", "Trafo GI", "d", "e", 60.0, 12.0, 2000, vkr=0.4, kv_hv=150.0, kv_lv=20.0, tap_side="hv", tap_pos=0.0,
            tap_neutral=0.0, tap_min=-9.0, tap_max=9.0, tap_step=1.25, oltc=True, ctrl_vmin=0.985, ctrl_vmax=1.015,
        )
    )
    nat, ref = _both(net, _opts())
    assert _pf21(nat) == _pf21(ref)
    assert sorted((k, i) for k, i, _, _ in _pf21(nat)) == [("cap", "K-1"), ("trafo", "T-1")]
    assert nat.shunts["K-1"].step == 1 and nat.branches["trafo:T-1"].tap_pos == 0.0


def _slack_trafo() -> Network:
    """OLTC langsung di bus slack: bus kendali sisi tinggi = bus REF (tegangannya tetap 1,05 pu, di atas pita)."""
    return Network(
        buses=[Bus("s", "GI Sumber", 150, "Slack", 2000), Bus("d", "GD Beban", 20, "PQ", 2000)],
        lines=[],
        trafos=[
            Trafo(
                "T-1", "Trafo GI", "s", "d", 60.0, 12.0, 2000, vkr=0.4, kv_hv=150.0, kv_lv=20.0, tap_side="hv",
                tap_pos=0.0, tap_neutral=0.0, tap_min=-9.0, tap_max=9.0, tap_step=1.25, oltc=True, ctrl_bus="s",
                ctrl_vmin=0.985, ctrl_vmax=1.015,
            )
        ],
        gens=[Gen("G-1", "PLTU Sumber", "coal", 500.0, 2000, None, "s")],
        loads=[Load("D-1", "Beban 20 kV", "d", 30.0, 0.9)],
    )


def test_oltc_bus_kendali_slack_tidak_bekerja():
    opt = PowerFlowOptions(vm_setpoint=1.05, enforce_q_limits=False)
    nat = run_power_flow(_slack_trafo(), YEAR, opt, engine="native")
    assert nat.status == "ok"
    assert nat.buses["s"].vm_pu == pytest.approx(1.05)
    assert nat.branches["trafo:T-1"].tap_pos == 0.0
    assert not [i for i in nat.issues if i.rule in ("PF16", "PF17", "PF21")]
    plan = build_plan(_slack_trafo(), YEAR, opt, run_controls=NATIVE)
    (isl,) = [i for i in plan.islands if i.status == "ready"]
    assert len(isl.controls.taps) == 1  # dijalankan, tetapi tidak bekerja: bus kendali REF


@needs_pp
def test_oltc_bus_kendali_slack_sama_pandapower():
    opt = PowerFlowOptions(vm_setpoint=1.05, enforce_q_limits=False)
    nat, ref = _both(_slack_trafo(), opt)
    assert nat.branches["trafo:T-1"].tap_pos == ref.branches["trafo:T-1"].tap_pos == 0.0
    _same_v(nat, ref)


def test_pf16_native_hanya_slack_terdistribusi():
    net = _net_kontrol()
    res = run_power_flow(net, 2026, PowerFlowOptions(distributed_slack=True), engine="native")
    (pf16,) = [i for i in res.issues if i.rule == "PF16"]
    assert "slack terdistribusi" in pf16.det
    assert "OLTC" not in pf16.det and "shunt" not in pf16.det
    (line,) = [a for a in res.meta["assumptions"] if a.startswith("Kontrol otomatis")]
    assert line.count("tidak dijalankan mesin native") == 1
    assert "OLTC dijalankan pada 1 trafo" in line and "kendali tingkat shunt dijalankan pada 1 shunt" in line
    net.gens[0].slack_w = net.gens[1].slack_w = None
    res = run_power_flow(net, 2026, PowerFlowOptions(distributed_slack=True), engine="native")
    assert not [i for i in res.issues if i.rule == "PF16"]


def test_build_plan_run_controls_himpunan():
    net = _net_kontrol()
    opt = PowerFlowOptions(distributed_slack=True)
    (isl,) = [i for i in build_plan(net, 2026, opt, run_controls=NATIVE).islands if i.status == "ready"]
    assert len(isl.controls.taps) == 1 and len(isl.controls.shunts) == 1 and not isl.controls.slack_w
    (isl,) = [i for i in build_plan(net, 2026, opt, run_controls=True).islands if i.status == "ready"]
    assert len(isl.controls.taps) == 1 and len(isl.controls.shunts) == 1 and isl.controls.slack_w
    (isl,) = [i for i in build_plan(net, 2026, opt, run_controls=frozenset({"shunt_control"})).islands if i.status == "ready"]
    assert not isl.controls.taps and len(isl.controls.shunts) == 1 and not isl.controls.slack_w
    (isl,) = [i for i in build_plan(net, 2026, opt, run_controls=False).islands if i.status == "ready"]
    assert not (isl.controls.taps or isl.controls.shunts or isl.controls.slack_w)


def test_engine_controls():
    from nusagrid.engine import manager

    assert manager.ENGINE_CONTROLS["pandapower"] == (
        "enforce_q_limits", "tap_control", "shunt_control", "distributed_slack",
    )
    assert manager.ENGINE_CONTROLS["native"] == ("enforce_q_limits", "tap_control", "shunt_control")
    assert manager.NATIVE_CONTROLS == manager.ENGINE_CONTROLS["native"]
    from nusagrid.engine import native_ctrl

    assert native_ctrl.CTRL_MAX_STEPS == 30


@pytest.mark.parametrize("which", ["sample", "q_net"])
def test_native_tanpa_data_kendali_tidak_berubah(which):
    from nusagrid.core.sample import init_model

    net = init_model() if which == "sample" else q_net()
    opt = PowerFlowOptions(tap_control=True, shunt_control=True, distributed_slack=True, enforce_q_limits=True)
    plan = build_plan(net, YEAR, opt, run_controls=NATIVE)
    cnet = plan.topo.net if plan.topo is not None else net
    ready = [i for i in plan.islands if i.status == "ready"]
    assert ready
    eng = NativeEngine()
    for isl in ready:
        assert not isl.controls.taps and not isl.controls.shunts
        sol = eng.solve_island(isl, cnet, plan, opt.tolerance, opt.max_iter)
        ref = solve_newton(isl.case, opt.tolerance, opt.max_iter, enforce_q=True)
        assert sol.converged == ref.converged
        assert np.array_equal(sol.v, ref.v)
        assert sol.state is None


def test_solve_controlled_kasus_dan_keadaan_awal():
    """`solve_controlled` menerima kasus lain (deret waktu) dan keadaan awal; tembolok admitansi dipakai ulang."""
    from nusagrid.engine.native_ctrl import solve_controlled
    from nusagrid.engine.schema import ControlState

    net = oltc_net()
    opt = _opts(tap_control=True)
    plan = build_plan(net, YEAR, opt, run_controls=NATIVE)
    (isl,) = [i for i in plan.islands if i.status == "ready"]
    cnet = plan.topo.net if plan.topo is not None else net
    cache: dict = {}
    sol = solve_controlled(isl, cnet, plan, adm_cache=cache)
    assert sol.converged and sol.state is not None and sol.case is not None
    final = sol.state.taps[isl.controls.taps[0].k]
    assert final != 0.0 and cache
    # mulai dari posisi akhir: tidak ada langkah lagi, hasil sama
    again = solve_controlled(isl, cnet, plan, state0=ControlState(taps=dict(sol.state.taps)), v0=sol.v, adm_cache=cache)
    assert again.state.taps == sol.state.taps
    assert np.max(np.abs(np.abs(again.v) - np.abs(sol.v))) <= 1e-8
    # kasus lain (beban setengah): posisi akhir berbeda, kasus akhir memakai beban kasus itu
    import dataclasses

    half = dataclasses.replace(isl.case, pd=isl.case.pd * 0.5, qd=isl.case.qd * 0.5)
    other = solve_controlled(isl, cnet, plan, case=half)
    assert other.converged and np.array_equal(other.case.pd, half.pd)
    assert other.state.taps[isl.controls.taps[0].k] != final


@needs_pp
def test_oltc_dengan_batas_q_sama_pandapower():
    """OLTC IBT C (bus kendali C sisi tinggi) bersama batas Q pembangkit C yang mengikat: tap akhir dan tegangan native
    sama dengan pandapower."""
    net = q_net()
    t = net.trafos[0]
    for k, v in dict(vkr=0.4, kv_hv=275.0, kv_lv=150.0, tap_side="hv", tap_pos=0.0, tap_neutral=0.0, tap_min=-9.0,
                     tap_max=9.0, tap_step=1.25, oltc=True, ctrl_bus="c", ctrl_vmin=0.99, ctrl_vmax=1.02).items():
        setattr(t, k, v)
    opt = PowerFlowOptions(enforce_q_limits=True, tap_control=True)
    nat, ref = _both(net, opt)
    assert ref.gens["G-2"].at_q_limit == "max" and nat.gens["G-2"].at_q_limit == "max"
    assert ref.branches["trafo:T-1"].tap_pos not in (0.0, -9.0, 9.0)
    assert nat.branches["trafo:T-1"].tap_pos == ref.branches["trafo:T-1"].tap_pos
    _same_v(nat, ref)

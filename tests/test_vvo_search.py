"""VVO tahap 2, Task 1: tuas per pulau, penilaian keadaan, dan pencarian bertahap berpanduan kepekaan."""
import itertools
import math

import numpy as np
import pytest

from nusagrid.engine import vvo
from nusagrid.engine.admittance import branch_flows
from nusagrid.engine.convert import build_plan, controlled_case
from nusagrid.engine.native import solve_newton
from nusagrid.engine.schema import ControlState, PowerFlowOptions
from vvo_ref import YEAR, contoh_vvo, small_vvo_net

CTRL = frozenset({"tap_control", "shunt_control"})


def _islands(net, opt: vvo.VvoOptions, year: int = YEAR) -> list:
    """[(konteks, tuas, temuan)] per pulau siap hitung, mulai dari posisi tercatat."""
    plan = build_plan(net, year, opt.pf, run_controls=CTRL)
    cnet = plan.topo.net if plan.topo is not None else net
    out = []
    for isl in plan.islands:
        if isl.status != "ready":
            continue
        ctx = vvo.island_ctx(isl, cnet, plan, opt)
        levers, issues = vvo.island_levers(isl, opt, np.array([s.p for s in isl.gens]), {})
        out.append((ctx, levers, issues))
    return out


def _small(**kw):
    opt = vvo.VvoOptions(**kw)
    ((ctx, levers, issues),) = _islands(small_vvo_net(), opt)
    return opt, ctx, levers, issues


def test_opsi_dan_konstanta():
    o = vvo.VvoOptions()
    assert (o.objective, o.scope, o.cond, o.hour, o.start, o.hours) == ("loss", "hour", "profile", None, 0, 24)
    assert (o.taps, o.caps, o.gen_v, o.grid_v, o.inv_q) == (True, True, True, False, True)
    assert (o.pf_min, o.v_min, o.v_max, o.thermal, o.threshold) == (0.9, None, None, None, 0.001)
    assert isinstance(o.pf, PowerFlowOptions)
    assert vvo.OBJECTIVES == ("loss", "flat")
    assert (vvo.K_TRIES, vvo.MAX_PF, vvo.V_STEP, vvo.Q_FRAC, vvo.REFINE) == (5, 200, 0.005, 0.05, 2)


def test_bruteforce_kecil():
    opt, ctx, levers, _ = _small(gen_v=False, inv_q=False, grid_v=False, v_min=0.85, v_max=1.15)
    assert sorted(lv.kind for lv in levers) == ["cap", "tap", "tap"]
    isl, plan = ctx.isl, ctx.plan
    taps = {c.trafo.id: c.k for c in isl.controls.taps}
    losses = []
    for t1, t2, st in itertools.product(range(-2, 3), range(-2, 3), range(4)):
        state = ControlState(taps={taps["T-1"]: float(t1), taps["T-2"]: float(t2)}, steps={"K-A": st})
        case = controlled_case(isl, ctx.cnet, plan, state)
        sol = solve_newton(case, 1e-8, 30, enforce_q=True)
        assert sol.converged
        vm = np.abs(sol.v)
        assert vm.min() > 0.85 and vm.max() < 1.15  # tanpa pelanggaran: optimum = rugi minimum
        sf, st_ = branch_flows(case, sol.v)
        losses.append(float(np.sum(sf.real + st_.real)))
    assert len(losses) == 100
    out = vvo.search_island(ctx, levers, opt)
    assert out.after.loss_mw <= min(losses) * 1.01
    assert out.after.viol <= out.before.viol
    assert out.after.loss_mw < out.before.loss_mw  # posisi tercatat bukan optimum


@pytest.mark.parametrize("objective", vvo.OBJECTIVES)
def test_tidak_lebih_buruk(objective):
    opt = vvo.VvoOptions(objective=objective)
    done = 0
    for ctx, levers, _ in _islands(contoh_vvo(), opt):
        out = vvo.search_island(ctx, levers, opt)
        assert not vvo.better(out.before, out.after, 0.0)
        assert out.after.converged and out.after.viol <= out.before.viol + 1e-12
        if objective == "loss" and out.after.viol == out.before.viol:
            assert out.after.loss_mw <= out.before.loss_mw + 1e-9
        done += bool(levers)
    assert done  # pulau utama punya tuas


def test_posisi_bulat_dan_dalam_batas():
    opt = vvo.VvoOptions(v_min=0.96, v_max=1.04)
    seen = set()
    for ctx, levers, _ in _islands(contoh_vvo(), opt):
        out = vvo.search_island(ctx, levers, opt)
        for lv in levers:
            p = out.pos[lv.key]
            seen.add(lv.kind)
            assert lv.lo - 1e-12 <= p <= lv.hi + 1e-12
            if lv.kind in ("tap", "cap"):
                assert float(p).is_integer()
            if lv.kind == "vset":
                assert (lv.lo, lv.hi) == (0.96, 1.04)
    assert {"tap", "cap", "vset"} <= seen


def test_batas_q_pf_min():
    tan09 = math.tan(math.acos(0.9))
    opt, ctx, levers, _ = _small(taps=False, caps=False, gen_v=False)
    (q,) = [lv for lv in levers if lv.kind == "q"]
    assert q.key == "gen:G-PV:q" and q.gens == ("G-PV",)
    assert q.hi == pytest.approx(3.0 * tan09) and q.lo == pytest.approx(-3.0 * tan09)
    assert q.step == pytest.approx(vvo.Q_FRAC * 3.0 * tan09)
    out = vvo.search_island(ctx, levers, opt)
    assert abs(out.pos[q.key]) <= 3.0 * tan09 + 1e-9
    assert out.pos[q.key] != q.start  # Q dipakai untuk menaikkan tegangan ujung B
    opt95, ctx95, levers95, _ = _small(taps=False, caps=False, gen_v=False, pf_min=0.95)
    (q95,) = [lv for lv in levers95 if lv.kind == "q"]
    assert q95.hi < q.hi
    out95 = vvo.search_island(ctx95, levers95, opt95)
    assert abs(out95.pos[q95.key]) <= 3.0 * math.tan(math.acos(0.95)) + 1e-9


def test_q_malam_tanpa_tuas_vvo07():
    opt = vvo.VvoOptions()
    plan = build_plan(small_vvo_net(), YEAR, opt.pf, run_controls=CTRL)
    (isl,) = [i for i in plan.islands if i.status == "ready"]
    p = np.array([0.0 if s.id == "G-PV" else s.p for s in isl.gens])
    levers, issues = vvo.island_levers(isl, opt, p, {})
    assert not [lv for lv in levers if lv.kind == "q"]
    assert [(i.rule, i.sev, i.id) for i in issues] == [("VVO07", "info", "G-PV")]
    _, issues_period = vvo.island_levers(isl, vvo.VvoOptions(scope="period"), p, {})
    assert not issues_period


def test_kelompok_mati_tetap():
    opt = vvo.VvoOptions(taps=False)
    moved = False
    for ctx, levers, _ in _islands(contoh_vvo(), opt):
        assert not [lv for lv in levers if lv.kind == "tap"]
        out = vvo.search_island(ctx, levers, opt)
        for c in ctx.isl.controls.taps:  # tap tetap pada posisi awal (tercatat)
            assert out.pos.get(f"trafo:{c.trafo.id}", c.trafo.tap_pos) == c.trafo.tap_pos
        moved |= any(out.pos[lv.key] != lv.start for lv in levers)
    assert moved
    # posisi awal dari `start` dipakai sebagai posisi "sebelum"
    opt_s, ctx, levers, _ = _small()
    start_levers, _ = vvo.island_levers(ctx.isl, opt_s, np.array([s.p for s in ctx.isl.gens]), {"trafo:T-1": 2.0})
    assert {lv.key: lv.start for lv in start_levers}["trafo:T-1"] == 2.0


def test_grid_v_bawaan_mati():
    _, _, levers, _ = _small()
    assert "bus:s:v" not in {lv.key for lv in levers}
    _, _, levers_on, _ = _small(grid_v=True)
    (v,) = [lv for lv in levers_on if lv.key == "bus:s:v"]
    assert v.kind == "vset" and v.ident == "s" and v.gens == ("G-IMP",) and v.step == vvo.V_STEP
    assert (v.lo, v.hi) == (0.95, 1.05)
    # bus PV/slack pembangkit biasa masuk kelompok gen_v
    opt = vvo.VvoOptions()
    keys = {lv.key for _, levers, _ in _islands(contoh_vvo(), opt) for lv in levers}
    assert "bus:pnk:v" in keys and "bus:ses:v" not in keys  # ses: impor G-09
    keys_off = {lv.key for _, levers, _ in _islands(contoh_vvo(), vvo.VvoOptions(gen_v=False)) for lv in levers}
    assert not [k for k in keys_off if k.endswith(":v")]


def test_tuas_tahun_varian_dan_pf21():
    from nusagrid.core.model import Cap, Trafo

    net = small_vvo_net()
    base = {k: getattr(net.trafos[1], k) for k in ("vkr", "kv_hv", "kv_lv", "tap_side", "tap_pos", "tap_neutral",
                                                    "tap_min", "tap_max", "tap_step", "oltc")}
    net.trafos.append(Trafo("T-3", "Belum COD", "m", "c", 30.0, 12.0, YEAR + 1, ctrl_vmin=0.97, ctrl_vmax=1.03, **base))
    net.trafos.append(Trafo("T-4", "Pita salah", "m", "c", 30.0, 12.0, 2000, ctrl_vmin=1.03, ctrl_vmax=0.97, **base))
    net.caps.append(Cap("K-B", "Belum COD", "d", 1.0, YEAR + 1, steps=2, step=0, ctrl=True, ctrl_vmin=0.97,
                        ctrl_vmax=1.03))
    opt = vvo.VvoOptions()
    plan = build_plan(net, YEAR, opt.pf, run_controls=CTRL)
    assert [i.id for i in plan.issues if i.rule == "PF21"] == ["T-4"]
    (isl,) = [i for i in plan.islands if i.status == "ready"]
    levers, _ = vvo.island_levers(isl, opt, np.array([s.p for s in isl.gens]), {})
    keys = {lv.key for lv in levers}
    assert {"trafo:T-1", "trafo:T-2", "cap:K-A"} <= keys
    assert not keys & {"trafo:T-3", "trafo:T-4", "cap:K-B"}


def test_batas_pf_vvo05(monkeypatch):
    monkeypatch.setattr(vvo, "MAX_PF", 3)
    opt = vvo.VvoOptions()
    outs = [vvo.search_island(ctx, levers, opt) for ctx, levers, _ in _islands(contoh_vvo(), opt) if levers]
    main = max(outs, key=lambda o: len(o.pos))  # pulau utama; pulau satu bus tidak punya calon yang membaik
    assert main.capped and main.after.viol <= main.before.viol
    for out in outs:
        assert out.n_pf <= 3
        assert not vvo.better(out.before, out.after, 0.0)


def test_tujuan_rata():
    opt_f, ctx_f, levers_f, _ = _small(objective="flat")
    flat = vvo.search_island(ctx_f, levers_f, opt_f)
    vm_b, vm_a = np.abs(flat.before.v), np.abs(flat.after.v)
    assert flat.after.obj == pytest.approx(float(np.sum((vm_a - 1.0) ** 2)))
    assert flat.before.obj == pytest.approx(float(np.sum((vm_b - 1.0) ** 2)))
    assert flat.after.obj <= flat.before.obj
    opt_l, ctx_l, levers_l, _ = _small()
    loss = vvo.search_island(ctx_l, levers_l, opt_l)
    assert loss.pos != flat.pos
    assert flat.after.obj < loss.after.obj - 1e-6  # Σ(V-1)² lebih kecil daripada pada hasil "loss"
    vm_l = np.abs(loss.after.v)
    assert float(np.sum((vm_l - 1.0) ** 2)) > flat.after.obj


def test_better_urutan_leksikografis():
    def ev(viol, obj, loss=10.0, kind="loss"):
        return vvo.Evaluation(True, np.ones(1), loss, viol, obj, np.zeros(0), kind)

    assert vvo.better(ev(0.0, 5.0), ev(0.01, 1.0), 0.0)  # pelanggaran didahulukan
    assert not vvo.better(ev(0.01, 1.0), ev(0.0, 5.0), 0.0)
    assert vvo.better(ev(0.0, 4.9), ev(0.0, 5.0), 0.05)
    assert not vvo.better(ev(0.0, 4.96), ev(0.0, 5.0), 0.05)  # perbaikan di bawah ambang
    # tegangan rata: ambang relatif, bagian yang sama dari tujuan seperti ambang MW dari rugi jam itu
    assert not vvo.better(ev(0.0, 0.0999, kind="flat"), ev(0.0, 0.1, kind="flat"), 0.1)  # 0,1 % < 1 %
    assert vvo.better(ev(0.0, 0.098, kind="flat"), ev(0.0, 0.1, kind="flat"), 0.1)
    bad = vvo.Evaluation(False, np.ones(1), math.inf, math.inf, math.inf, np.zeros(0))
    assert not vvo.better(bad, ev(1.0, 1.0), 0.0) and vvo.better(ev(1.0, 1.0), bad, 0.0)

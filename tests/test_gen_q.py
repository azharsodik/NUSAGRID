"""Mode Q PLTS/PLTB (deret waktu tahap 3, Ketetapan 3 dan 4): faktor daya tetap dan Q(V) pada bus PQ, di kedua mesin
aliran daya, beserta PF25 (mode Q diabaikan di bus pengatur) dan PF26 (Q(V) tidak mencapai keadaan tetap)."""
import dataclasses
import hashlib
import math

import numpy as np
import pytest

from nusagrid.core.model import Bus, Gen, Line, Load, Network
from nusagrid.core.sample import init_model
from nusagrid.engine import build_plan, run_power_flow
from nusagrid.engine.gen_q import (
    QV_DAMP, QV_MAX_ITER, QV_TOL_MVAR, apply_q, pf_q, qv_curve, qv_slots, solve_qv,
)
from nusagrid.engine.schema import RawSolution

pp = pytest.importorskip("pandapower")


def _set(net: Network, gid: str, **kw) -> Network:
    net.gens = [dataclasses.replace(g, **kw) if g.id == gid else g for g in net.gens]
    return net


def _rules(res) -> list:
    return sorted(i.rule for i in res.issues)


def _digest(res) -> str:
    """Sidik hasil: status, seluruh hasil bus, cabang, pembangkit, dan shunt (repr float tepat), temuan, dan asumsi."""
    parts = [res.status]
    for d in (res.buses, res.branches, res.gens, res.shunts):
        for k in sorted(d):
            parts.append(repr(dataclasses.astuple(d[k])))
    parts += [repr((i.sev, i.rule, i.msg, i.det, i.k, i.id)) for i in res.issues]
    parts += [repr(a) for a in res.meta.get("assumptions", [])]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


# ------------------------------------------------------------------ fungsi dasar
def test_pf_q():
    assert pf_q(10, 0.9) == pytest.approx(4.8432, abs=1e-4)
    assert pf_q(10, -0.9) == pytest.approx(-4.8432, abs=1e-4)
    assert pf_q(10, 1.0) == 0.0 and pf_q(10, -1.0) == 0.0


def test_kurva_qv():
    args = (0.97, 1.03, 3.3)
    assert qv_curve(0.96, *args) == pytest.approx(3.3)
    assert qv_curve(1.00, *args) == pytest.approx(0.0, abs=1e-12)
    assert qv_curve(1.03, *args) == pytest.approx(-3.3)
    assert qv_curve(1.015, *args) == pytest.approx(-1.65)
    v = np.array([0.96, 1.0, 1.03, 1.015, 1.2])
    assert np.allclose(qv_curve(v, *args), [3.3, 0.0, -3.3, -1.65, -3.3])


def _fake(conv: bool = True):
    return RawSolution(conv, np.ones(2, dtype=complex), 3, 0.0, [], None, "")


def test_putaran_qv_berhenti_pada_batas_iterasi():
    """Umpan balik yang berayun (Q naik membuat V naik jauh): putaran berhenti tepat pada QV_MAX_ITER hitungan."""
    calls = []

    def solve(q):
        calls.append(q.copy())
        sol = _fake()
        sol.v = np.array([1.0, 1.0 + 0.1 * q[0]], dtype=complex)  # kepekaan besar terhadap kurva curam
        return sol

    items = [(0, 1, (0.999, 1.001, 5.0))]
    sol, q, done = solve_qv(solve, items, np.array([1.0]))
    assert not done and len(calls) == QV_MAX_ITER
    assert np.array_equal(q, calls[-1])  # q akhir = q hitungan yang dilaporkan


def test_putaran_qv_selesai_dan_redaman():
    calls = []

    def solve(q):
        calls.append(q.copy())
        sol = _fake()
        sol.v = np.array([1.0, 0.98 + 0.001 * q[0]], dtype=complex)
        return sol

    items = [(0, 1, (0.97, 1.03, 3.3))]
    sol, q, done = solve_qv(solve, items, np.zeros(1))
    assert done and len(calls) < QV_MAX_ITER
    v = abs(sol.v[1])
    assert abs(qv_curve(v, 0.97, 1.03, 3.3) - q[0]) <= QV_TOL_MVAR
    # langkah pertama: q1 = q0 + QV_DAMP (kurva(V0) - q0)
    v0 = 0.98
    assert calls[1][0] == pytest.approx(QV_DAMP * qv_curve(v0, 0.97, 1.03, 3.3))


def test_putaran_qv_berhenti_bila_tidak_konvergen():
    n = []

    def solve(q):
        n.append(1)
        return _fake(False)

    sol, q, done = solve_qv(solve, [(0, 1, (0.97, 1.03, 3.3))], np.array([1.0]))
    assert not sol.converged and not done and len(n) == 1 and q[0] == 1.0


# ------------------------------------------------------------------ konverter
def test_konverter_isi_q_dan_qd():
    base = build_plan(init_model(), 2030)
    net = _set(init_model(), "G-16", q_mode="pf", pf_g=0.95)
    plan = build_plan(net, 2030)
    isl, isl0 = plan.islands[0], base.islands[0]
    s = next(s for s in isl.gens if s.id == "G-16")
    assert s.qmode == "pf" and s.pf_g == 0.95 and s.qv is None
    assert s.q == pytest.approx(pf_q(s.p, 0.95))
    i = isl.bus_ids.index("smb")
    assert isl.case.qd[i] == pytest.approx(isl0.case.qd[i] - s.q)
    assert qv_slots(isl) == []
    # mode Q tidak berlaku pada jenis lain: kolomnya diabaikan
    net2 = _set(init_model(), "G-14", tp="bio", q_mode="pf", pf_g=0.9)
    s2 = next(s for s in build_plan(net2, 2030).islands[0].gens if s.id == "G-14")
    assert s2.q == 0.0 and s2.qmode is None


def test_apply_q_mengganti_q_bus_pq():
    net = _set(init_model(), "G-16", q_mode="qv")
    isl = build_plan(net, 2030).islands[0]
    items = qv_slots(isl)
    assert len(items) == 1
    k, b, (v1, v2, qmax) = items[0]
    assert isl.gens[k].id == "G-16" and isl.bus_ids[b] == "smb"
    assert (v1, v2, qmax) == (0.97, 1.03, pytest.approx(0.33 * 70))
    assert isl.gens[k].q == pytest.approx(qv_curve(1.0, v1, v2, qmax))
    q = np.array([s.q for s in isl.gens])
    q[k] = 5.0
    case = apply_q(isl.case, isl, q)
    assert case.qd[b] == pytest.approx(isl.case.qd[b] + isl.gens[k].q - 5.0)
    others = np.arange(isl.case.n) != b
    assert np.array_equal(case.qd[others], isl.case.qd[others])


# ------------------------------------------------------------------ kedua mesin
def test_mode_pf_sama_kedua_mesin():
    net = _set(init_model(), "G-16", q_mode="pf", pf_g=0.95)
    a = run_power_flow(net, 2030, engine="native")
    b = run_power_flow(net, 2030, engine="pandapower")
    assert a.status == b.status == "ok"
    assert max(abs(a.buses[k].vm_pu - b.buses[k].vm_pu) for k in a.buses) <= 1e-6
    p = a.gens["G-16"].p_mw
    assert a.gens["G-16"].q_mvar == pytest.approx(pf_q(p, 0.95))
    assert b.gens["G-16"].q_mvar == pytest.approx(pf_q(p, 0.95))
    # sgen pandapower membawa Q itu
    from nusagrid.engine.pp_pf import build_island_net

    plan = build_plan(net, 2030)
    pn = build_island_net(plan.islands[0], plan.topo.net, plan).net
    row = pn.sgen[pn.sgen.name == "G-16"].iloc[0]
    assert float(row.q_mvar) == pytest.approx(pf_q(float(row.p_mw), 0.95))
    # tegangan bus PLTS naik karena Q diberikan
    base = run_power_flow(init_model(), 2030, engine="native")
    assert a.buses["smb"].vm_pu > base.buses["smb"].vm_pu
    assert any("Mode Q" in s and "G-16" in s for s in a.meta["assumptions"])


def test_qv_selesai_dan_sama_pandapower():
    net = _set(init_model(), "G-16", q_mode="qv")
    a = run_power_flow(net, 2030, engine="native")
    b = run_power_flow(net, 2030, engine="pandapower")
    assert a.status == b.status == "ok"
    assert "PF26" not in _rules(a) and "PF26" not in _rules(b)
    for res in (a, b):
        q, v = res.gens["G-16"].q_mvar, res.buses["smb"].vm_pu
        assert abs(q - qv_curve(v, 0.97, 1.03, 0.33 * 70)) <= QV_TOL_MVAR + 1e-9
        assert q > 0  # tegangan di bawah 1 pu: PLTS memberi Q
    assert max(abs(a.buses[k].vm_pu - b.buses[k].vm_pu) for k in a.buses) <= 1e-5
    assert any("Q(V)" in line for isl in a.islands for line in isl.solver_log)


def _lemah() -> Network:
    """Jaringan lemah dua bus: PLTS di ujung saluran panjang berimpedansi tinggi."""
    return Network(
        buses=[Bus("a", "GI A", 20, "Slack", 2000), Bus("b", "GI B", 20, "PQ", 2000)],
        lines=[Line("L-1", "a", "b", 20, 20.0, "x", 0.3, 0.4, 20.0, 2000, 1)],
        gens=[
            Gen("G-1", "Grid", "import", 100.0, 2000, None, "a"),
            Gen("G-2", "PLTS B", "solar", 2.0, 2000, None, "b", p=1.0, q_mode="qv", qv_v1=0.999, qv_v2=1.001, qv_q=5.0),
        ],
        loads=[Load("D-1", "Beban B", "b", 2.0, 0.9)],
    )


def _native_qv_fails(monkeypatch) -> None:
    """Hitungan native dengan Q(V) di dalam Newton dipaksa tidak konvergen: manager memakai putaran luar sejak 1 pu."""
    from nusagrid.engine import manager

    real = manager._solve_island

    def failing(eng, isl, cnet, plan, per_island):
        if isl.case.qv is not None:
            return _fake(False)
        return real(eng, isl, cnet, plan, per_island)

    monkeypatch.setattr(manager, "_solve_island", failing)


@pytest.mark.parametrize("engine", ["native", "pandapower"])
def test_qv_lemah_selesai_di_dalam_newton(engine):
    """Jaringan lemah yang membuat putaran luar berayun: Q(V) di dalam Newton native konvergen (tanpa PF26), dan
    pandapower yang mulai dari q hasil native langsung tetap."""
    res = run_power_flow(_lemah(), 2030, engine=engine)
    assert res.status == "ok" and "PF26" not in _rules(res)
    q, v = res.gens["G-2"].q_mvar, res.buses["b"].vm_pu
    assert abs(q - qv_curve(v, 0.999, 1.001, 5.0 * 2.0)) <= QV_TOL_MVAR + 1e-9


@pytest.mark.parametrize("engine", ["native", "pandapower"])
def test_qv_berayun_pf26(engine, monkeypatch):
    """Putaran luar (cadangan bila Newton native dengan Q(V) gagal) yang berayun memberi PF26."""
    _native_qv_fails(monkeypatch)
    res = run_power_flow(_lemah(), 2030, engine=engine)
    assert "PF26" in _rules(res)
    pf26 = next(i for i in res.issues if i.rule == "PF26")
    assert pf26.sev == "caution" and pf26.msg.startswith("Q(V) tidak mencapai keadaan tetap")
    assert res.status == "ok" and set(res.buses) == {"a", "b"}  # hasil tetap dilaporkan
    assert math.isfinite(res.gens["G-2"].q_mvar)
    log = " ".join(res.islands[0].solver_log)
    assert f"{QV_MAX_ITER} putaran" in log


def test_mode_q_di_bus_pv_pf25():
    base = run_power_flow(init_model(), 2030, engine="native")
    net = _set(init_model(), "G-07", q_mode="pf", pf_g=0.9)
    res = run_power_flow(net, 2030, engine="native")
    pf25 = [i for i in res.issues if i.rule == "PF25"]
    assert len(pf25) == 1 and pf25[0].sev == "info" and pf25[0].id == "G-07"
    assert pf25[0].msg.startswith("Mode Q diabaikan: pembangkit mengatur tegangan bus")
    for d0, d1 in ((base.buses, res.buses), (base.gens, res.gens), (base.branches, res.branches)):
        assert {k: dataclasses.astuple(v) for k, v in d0.items()} == {k: dataclasses.astuple(v) for k, v in d1.items()}
    assert [i for i in res.issues if i.rule != "PF25"] == base.issues


# Sidik hasil model contoh sebelum mode Q dipasang (HEAD 2d279ae): harus tetap sama persis.
BEFORE = {
    ("native", 2030): "cf47b89007c5f5a0132b2953f47d4206a22e2772542f7c7fc8288f140f72738f",
    ("native", 2035): "c38d4f5aa799839041a9c819a7521e2e8c2fd4897c0a66ed02dfd7ed8c66f3b6",
    ("pandapower", 2030): "b349e64719ef9216a86d2bdbbac2abf46893cc4ecbb107213301a23059680876",
    ("pandapower", 2035): "fa978e5d51c60cc96241be29ef7f2a59648bdbe961cc699bc36b20c74e1eae15",
}


@pytest.mark.parametrize("engine,year", list(BEFORE))
def test_tanpa_mode_q_tidak_berubah(engine, year):
    res = run_power_flow(init_model(), year, engine=engine)
    assert _digest(res) == BEFORE[(engine, year)]


def test_kode_temuan_mode_q():
    from nusagrid.engine.convert import RULES

    assert RULES["PF25"] == ("info", "Mode Q diabaikan: pembangkit mengatur tegangan bus")
    assert RULES["PF26"] == ("caution", "Q(V) tidak mencapai keadaan tetap")


def test_qv_bersama_oltc_dan_shunt():
    """Putaran Q(V) membungkus hitungan pulau terkendali: OLTC dan shunt berjalan di setiap hitungan, kedua mesin sama."""
    from test_kontrol_native import _oltc_shunt, _opts
    from test_kontrol_oltc import YEAR

    net = _oltc_shunt()
    net.gens.append(Gen("G-S", "PLTS", "solar", 20.0, 2000, None, "m", p=10.0, q_mode="qv"))
    nat = run_power_flow(net, YEAR, _opts(), engine="native")
    ref = run_power_flow(net, YEAR, _opts(), engine="pandapower")
    for res in (nat, ref):
        assert res.status == "ok" and "PF26" not in _rules(res)
        q, v = res.gens["G-S"].q_mvar, res.buses["m"].vm_pu
        assert abs(q - qv_curve(v, 0.97, 1.03, 0.33 * 20)) <= QV_TOL_MVAR + 1e-9
    assert nat.shunts["K-1"].step == ref.shunts["K-1"].step
    assert nat.branches["trafo:T-1"].tap_pos == ref.branches["trafo:T-1"].tap_pos
    assert max(abs(nat.buses[b].vm_pu - ref.buses[b].vm_pu) for b in nat.buses) <= 1e-5


def test_putaran_qv_gagal_di_tengah_memakai_hasil_konvergen_terakhir():
    """Hitungan ke-k > 1 tidak konvergen: hasil hitungan konvergen sebelumnya dipakai (selesai False, jadi PF26)."""
    calls = []

    def solve(q):
        calls.append(q.copy())
        if len(calls) == 3:
            return _fake(False)
        sol = _fake()
        sol.v = np.array([1.0, 0.98 + 0.001 * q[0]], dtype=complex)
        return sol

    sol, q, done = solve_qv(solve, [(0, 1, (0.97, 1.03, 3.3))], np.zeros(1))
    assert len(calls) == 3 and sol.converged and not done
    assert np.array_equal(q, calls[1])  # q hitungan konvergen terakhir


def test_qv_gagal_di_tengah_pf26_bukan_pf07(monkeypatch):
    """Di manager: hitungan ke-2 Q(V) tidak konvergen -> hasil hitungan pertama dilaporkan dengan PF26, tanpa PF07."""
    from nusagrid.engine import manager

    real, n = manager._solve_island, []

    def flaky(eng, isl, cnet, plan, per_island):
        if isl.case.qv is not None:  # Newton dengan Q(V) gagal: putaran luar
            return _fake(False)
        if any(s.qv is not None for s in isl.gens):
            n.append(1)
            if len(n) == 2:
                return _fake(False)
        return real(eng, isl, cnet, plan, per_island)

    monkeypatch.setattr(manager, "_solve_island", flaky)
    res = run_power_flow(_set(init_model(), "G-16", q_mode="qv"), 2030, engine="native")
    assert len(n) == 2 and res.status == "ok"
    assert "PF26" in _rules(res) and "PF07" not in _rules(res)
    assert res.gens["G-16"].q_mvar == pytest.approx(qv_curve(1.0, 0.97, 1.03, 0.33 * 70))  # q hitungan pertama


# ------------------------------------------------------------------ Q(V) di dalam Newton native, pembatalan
def _old_loop(net: Network, year: int = 2030):
    """Hasil putaran luar lama di manager (mesin native, per pulau) untuk pulau pertama: (pulau, solusi, q, selesai)."""
    from nusagrid.engine.gen_q import with_q
    from nusagrid.engine.manager import _solve_island
    from nusagrid.engine.native import NativeEngine

    plan = build_plan(net, year)
    isl = plan.islands[0]
    items = qv_slots(isl)
    base = np.array([s.q for s in isl.gens])

    def full(qv):
        q = base.copy()
        for (k, _, _), x in zip(items, qv):
            q[k] = x
        return q

    sol, qv, done = solve_qv(
        lambda qv: _solve_island(NativeEngine(), with_q(isl, full(qv)), plan.topo.net, plan, True),
        items, np.array([isl.gens[k].q for k, _, _ in items]),
    )
    return isl, items, sol, qv, done


def _count_islands(monkeypatch, engine_id: str) -> list:
    from nusagrid.engine import manager

    real, n = manager._solve_island, []

    def counted(eng, isl, cnet, plan, per_island):
        if eng.id == engine_id and any(s.qv is not None for s in isl.gens):  # hanya pulau ber-Q(V)
            n.append(isl.case.qv is not None)
        return real(eng, isl, cnet, plan, per_island)

    monkeypatch.setattr(manager, "_solve_island", counted)
    return n


def test_qv_native_satu_hitungan(monkeypatch):
    from nusagrid.engine.gen_q import item_q, native_qv_case
    from nusagrid.engine.native import solve_newton

    net = _set(init_model(), "G-16", q_mode="qv")
    isl, items, old, q_old, done = _old_loop(net)
    assert done
    case = native_qv_case(isl.case, isl, items)
    assert case.qv is not None and case.qv[0].tolist() == [items[0][1]]
    assert case.qd[items[0][1]] == pytest.approx(isl.case.qd[items[0][1]] + isl.gens[items[0][0]].q)
    sol = solve_newton(case, enforce_q=True)
    assert sol.converged
    q_new = item_q(items, np.abs(sol.v))
    assert np.max(np.abs(q_new - q_old)) <= QV_TOL_MVAR
    assert np.max(np.abs(np.abs(sol.v) - np.abs(old.v))) <= 1e-4
    # di manager: satu hitungan native, q hasil pada kurva tegangan hasil
    n = _count_islands(monkeypatch, "native")
    res = run_power_flow(net, 2030, engine="native")
    assert n == [True] and res.status == "ok" and "PF26" not in _rules(res)
    q, v = res.gens["G-16"].q_mvar, res.buses["smb"].vm_pu
    assert abs(q - qv_curve(v, 0.97, 1.03, 0.33 * 70)) <= 1e-6
    assert abs(q - q_old[0]) <= QV_TOL_MVAR
    assert any("di dalam Newton" in line for i in res.islands for line in i.solver_log)


@pytest.mark.parametrize("qv_q", [0.33, 0.0])
def test_qv_native_di_sudut_kurva(qv_q):
    """V1 tepat di tegangan bus PLTS ketika Q = Qmaks (sudut kurva: keadaan tetap tepat di V1), dan Qmaks = 0 dengan V1
    tepat di tegangan tanpa Q: Newton native konvergen dan sama dengan putaran lama."""
    base = run_power_flow(init_model(), 2030, engine="native")
    v1 = base.buses["smb"].vm_pu
    if qv_q:  # Q tetap Qmaks (V1 jauh di atas): tegangan bus PLTS pada Q = Qmaks
        at_max = _set(init_model(), "G-16", q_mode="qv", qv_v1=1.5, qv_v2=1.6, qv_q=qv_q)
        v1 = run_power_flow(at_max, 2030, engine="native").buses["smb"].vm_pu
    net = _set(init_model(), "G-16", q_mode="qv", qv_v1=v1, qv_v2=v1 + 0.06, qv_q=qv_q)
    _isl, _items, old, q_old, done = _old_loop(net)
    assert done
    res = run_power_flow(net, 2030, engine="native")
    assert res.status == "ok" and "PF26" not in _rules(res)
    q = res.gens["G-16"].q_mvar
    assert abs(q - q_old[0]) <= QV_TOL_MVAR
    assert abs(q - qv_curve(res.buses["smb"].vm_pu, v1, v1 + 0.06, qv_q * 70)) <= 1e-6
    vm_old = np.abs(old.v)
    assert max(abs(res.buses[b].vm_pu - vm_old[i]) for i, b in enumerate(_isl.bus_ids) if b in res.buses) <= 1e-4
    if qv_q == 0.0:
        assert q == 0.0
        assert max(abs(res.buses[b].vm_pu - base.buses[b].vm_pu) for b in base.buses) <= 1e-9


def test_pandapower_mulai_dari_q_native(monkeypatch):
    n = _count_islands(monkeypatch, "pandapower")
    res = run_power_flow(_set(init_model(), "G-16", q_mode="qv"), 2030, engine="pandapower")
    assert res.status == "ok" and "PF26" not in _rules(res)
    assert 1 <= len(n) <= 3
    q, v = res.gens["G-16"].q_mvar, res.buses["smb"].vm_pu
    assert abs(q - qv_curve(v, 0.97, 1.03, 0.33 * 70)) <= QV_TOL_MVAR + 1e-9


def test_batal_di_dalam_putaran_qv(monkeypatch):
    from nusagrid.engine import timeseries
    from nusagrid.engine.gen_q import Cancelled
    from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series

    calls = []

    def solve(q):
        calls.append(q.copy())
        sol = _fake()
        sol.v = np.array([1.0, 1.0 + 0.1 * q[0]], dtype=complex)  # berayun
        return sol

    items = [(0, 1, (0.999, 1.001, 5.0))]
    with pytest.raises(Cancelled):
        solve_qv(solve, items, np.array([1.0]), cancel=lambda: len(calls) >= 2)
    assert len(calls) == 2
    calls.clear()
    solve_qv(solve, items, np.array([1.0]), cancel=lambda: False)
    assert len(calls) == QV_MAX_ITER

    # deret waktu: jalur Q(V) di dalam Newton dipaksa gagal, putaran lama berayun; batal sesudah hitungan pertama
    monkeypatch.setattr(timeseries, "_qv_in_newton", lambda *a, **k: None)
    real, n = timeseries.solve_newton, []

    def counted(*a, **k):
        n.append(1)
        return real(*a, **k)

    monkeypatch.setattr(timeseries, "solve_newton", counted)
    from nusagrid.engine import PowerFlowOptions

    opts = TimeSeriesOptions(start=0, hours=1, pf=PowerFlowOptions(crosscheck=False))
    full = run_time_series(_lemah(), 2030, opts)
    assert full is not None and len(n) > 3  # tanpa batal, jam itu perlu lebih dari 3 hitungan
    n.clear()
    assert run_time_series(_lemah(), 2030, opts, cancel=lambda: len(n) >= 1) is None
    assert 1 <= len(n) <= 3

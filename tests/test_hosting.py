"""Kapasitas tampung (engine/hosting.py): jam kandidat, evaluasi satu titik, kemandirian dari urutan evaluasi,
pencarian per bus, dan `run_hosting_capacity`."""
import copy
import dataclasses
from pathlib import Path

import numpy as np
import pytest

from nusagrid.core.import_mpc import mpc_to_network
from nusagrid.core.matpower import parse_mpc
from nusagrid.core.model import Bus, Gen, Line, Load, Network
from nusagrid.core.profiles import TYPICAL, Profile, hourly
from nusagrid.engine import PowerFlowOptions
from nusagrid.engine import hosting as H
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.schema import ControlState
from nusagrid.engine.timeseries import TimeSeriesOptions, prepare_period, run_time_series

YEAR = 2026


def radial(load: float = 2.0, rate: float = 50.0) -> Network:
    """Radial 20 kV: slack a (PLTU) -> L1 -> b -> L2 -> c dengan satu beban; saluran ber-rating `rate` MVA. Beban
    memakai profil bawaan model (tipikal tip-campuran)."""
    return Network(
        buses=[Bus("a", "GI A", 20, "Slack", 2000), Bus("b", "Bus B", 20, "PQ", 2000), Bus("c", "Bus C", 20, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 20, 5.0, None, 0.3, 0.4, rate, 2000),
               Line("L2", "b", "c", 20, 5.0, None, 0.3, 0.4, rate, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 50.0, 2000, None, "a")],
        loads=[Load("D1", "Beban C", "c", load, 0.9)],
        caps=[],
        growth={YEAR: 1.0},
    )


def period(net: Network, pf=None):
    return prepare_period(net, YEAR, TimeSeriesOptions(0, 8760, pf or PowerFlowOptions(engine="native"), curtail=False))


def setup(net: Network, kind: str, pf=None, **kw):
    per = period(net, pf)
    pr = per.preps[0]
    opt = H.HostingOptions(**kw)
    return per, pr, opt, H.candidates(per, pr, kind, opt)


def bus_of(pr, b: str) -> int:
    return pr.isl.case.bus_ids.index(b)


def sunniest(cands):
    return max(cands, key=lambda c: c.scale)


def test_konstanta():
    assert H.RULES["HC01"] == ("info", "Profil tipikal dipakai untuk memilih jam kandidat")
    assert H.RULES["HC02"] == ("caution", "Elemen sudah melanggar di kasus dasar")
    assert H.RULES["HC03"] == ("caution", "Jam kandidat tidak konvergen di kasus dasar")
    assert H.RULES["HC04"] == ("info", "Kapasitas tampung mencapai batas atas pencarian")
    assert H.RULES["HC05"] == ("info", "Bus dilewati")
    assert (H.K_HOURS, H.RES_MW, H.RES_REL, H.MONO_POINTS) == (6, 0.1, 0.01, 8)
    assert (H.BASE_TOL_V, H.BASE_TOL_LOAD, H.P_MAX_FACTOR, H.P_MAX_NO_RATING, H.STEP_PCT) == (0.005, 1.0, 2.0, 1000.0, 3.0)
    assert H.CRIT_TEXT[H.STEP] == "Perubahan tegangan saat lepas" and H.CRIT_TEXT[H.DIVERGE] == "Tidak konvergen"


def test_kolom_profil_bawaan():
    per = period(radial())
    assert np.array_equal(H.pv_column(per, per.cnet), hourly(TYPICAL["tip-pv"], YEAR))
    assert np.array_equal(H.load_column(per, per.cnet), hourly(TYPICAL["tip-campuran"], YEAR))


def test_kandidat_pv_siang_beban_rendah():
    per, pr, opt, cands = setup(radial(), "pv")
    pv = hourly(TYPICAL["tip-pv"], YEAR)
    rows = [c.row for c in cands]
    assert 1 <= len(rows) <= H.K_HOURS + 1 and rows == sorted(set(rows))
    assert all(pv[r] >= 0.5 * pv.max() for r in rows)
    assert int(np.argmax(pv)) in rows  # jam produksi PLTS maksimum
    for c in cands:
        assert c.scale == pv[c.row] and np.array_equal(c.f, per.P[c.row]) and c.base.converged
    # K baris beban bersih terendah di antara jam siang
    load = hourly(TYPICAL["tip-campuran"], YEAR)
    sunny = np.flatnonzero(pv >= 0.5 * pv.max())
    low = sorted(load[sunny])[H.K_HOURS - 1]
    assert sum(load[r] <= low for r in rows) >= H.K_HOURS


def test_kandidat_beban_puncak():
    _per, _pr, _opt, cands = setup(radial(), "load")
    load = hourly(TYPICAL["tip-campuran"], YEAR)
    rows = [c.row for c in cands]
    assert int(np.argmax(load)) in rows and len(rows) <= H.K_HOURS + 1
    assert all(load[r] >= np.sort(load)[-H.K_HOURS - 1] for r in rows)


def test_kandidat_level_tetap():
    per, pr, opt, cands = setup(radial(), "pv", mode="level")
    assert [(c.row, c.label, c.scale) for c in cands] == [(-1, "Level tetap", 1.0)]
    assert np.all(cands[0].f[pr.lcol] == 0.3)
    load = H.candidates(per, pr, "load", opt)
    assert load[0].scale == 1.0 and np.all(load[0].f[pr.lcol] == 1.0)


def test_kandidat_tidak_konvergen_dicatat():
    per, pr, opt, _ = setup(radial(load=400.0), "load")
    failed = []
    assert H.candidates(per, pr, "load", opt, failed) == []
    assert failed and all(isinstance(r, int) and label for r, label in failed)


def test_evaluate_nol_lolos():
    for kind in ("pv", "load"):
        per, pr, opt, cands = setup(radial(), kind)
        for c in cands:
            check = H.evaluate(pr, c, bus_of(pr, "c"), kind, 0.0, opt, per.pf.limits)
            assert check.ok is True and check.crit is None
            assert np.allclose(np.abs(check.v), np.abs(c.base_v), atol=1e-8)


def test_evaluate_tegangan_tinggi():
    per, pr, opt, cands = setup(radial(), "pv")
    check = H.evaluate(pr, sunniest(cands), bus_of(pr, "c"), "pv", 40.0, opt, per.pf.limits)
    assert (check.ok, check.crit, check.element) == (False, "v_high", "c")
    assert check.value > 1.05


def test_evaluate_termal():
    per, pr, opt, cands = setup(radial(rate=5.0), "pv", use_v=False)
    check = H.evaluate(pr, sunniest(cands), bus_of(pr, "c"), "pv", 20.0, opt, per.pf.limits)
    assert (check.ok, check.crit, check.element) == (False, "thermal", "line:L2")
    assert check.value > 100.0


def test_evaluate_lepas():
    per, pr, opt, cands = setup(radial(load=6.0), "pv")
    c = min(cands, key=lambda c: c.scale)
    check = H.evaluate(pr, c, bus_of(pr, "c"), "pv", 15.0, opt, per.pf.limits)
    assert np.all((np.abs(check.v) >= 0.95) & (np.abs(check.v) <= 1.05))  # tegangan masih dalam batas
    assert (check.ok, check.crit, check.element) == (False, "step", "c")
    assert check.value > 3.0
    off = dataclasses.replace(opt, use_step=False)
    assert H.evaluate(pr, c, bus_of(pr, "c"), "pv", 15.0, off, per.pf.limits).ok


def test_evaluate_beban_tegangan_rendah():
    per, pr, opt, cands = setup(radial(), "load")
    check = H.evaluate(pr, cands[0], bus_of(pr, "c"), "load", 6.0, opt, per.pf.limits)
    assert (check.ok, check.crit, check.element) == (False, "v_low", "c")
    assert check.value < 0.95


def test_sudah_melanggar_dinilai_dari_dasar():
    """Bus c sudah di bawah 0,95 pu di dasar: tambahan kecil lolos, memburuk lebih dari 0,005 pu melanggar."""
    per, pr, opt, cands = setup(radial(load=6.0), "load")
    c = cands[0]
    base = float(np.abs(c.base_v)[bus_of(pr, "c")])
    assert base < 0.95
    small = H.evaluate(pr, c, bus_of(pr, "c"), "load", 0.1, opt, per.pf.limits)
    assert small.ok and np.abs(small.v)[bus_of(pr, "c")] < base
    big = H.evaluate(pr, c, bus_of(pr, "c"), "load", 1.0, opt, per.pf.limits)
    assert big.crit == "v_low" and big.value < base - H.BASE_TOL_V


def test_evaluate_tidak_konvergen():
    per, pr, opt, cands = setup(radial(), "load")
    check = H.evaluate(pr, cands[0], bus_of(pr, "c"), "load", 500.0, opt, per.pf.limits)
    assert (check.ok, check.crit, check.element, check.v) == (False, "diverge", None, None)


def test_bess_p_jadwal_dan_pangkas():
    from nusagrid.engine.ts_storage import Battery

    pr = period(radial()).preps[0]
    pr = dataclasses.replace(pr, bats=[
        Battery("B1", 0, 10.0, 20.0, 0.95, 0.1, 0.9, 0.5, "jadwal", prof_col=0),
        Battery("B2", 0, 10.0, 20.0, 0.95, 0.1, 0.9, 0.5, "pangkas", target=1.0, vf=0.0),
        Battery("B3", 0, 10.0, 20.0, 0.95, 0.1, 0.9, 0.5, "jadwal", prof_col=0, idle=True),
    ])
    assert H.bess_p(pr, np.array([-0.4])).tolist() == [-4.0, 0.0, 0.0]


def oltc_qv() -> Network:
    """Slack 150 kV -> saluran -> trafo OLTC 150/20 kV -> bus d dengan beban ZIP dan PLTS Q(V) (profil tip-pv)."""
    from test_kontrol_oltc import _net as oltc_net

    net = oltc_net()
    net.growth = {YEAR: 1.0}
    net.loads = [dataclasses.replace(net.loads[0], zp=30.0, ip=20.0)]
    net.gens.append(Gen("PV1", "PLTS D", "solar", 10.0, 2000, None, "d", q_mode="qv", qv_v1=0.98, qv_v2=1.02))
    return net


def test_hasil_tidak_bergantung_urutan_dan_keadaan_jam():
    """Titik yang sama memberi Check identik sebelum dan sesudah evaluasi lain, juga bila keadaan per jam pulau deret
    waktu (q_last, state, last_v) diubah di antaranya."""
    pf = PowerFlowOptions(engine="native", tap_control=True, vm_setpoint=1.0, enforce_q_limits=False, crosscheck=False)
    per, pr, opt, cands = setup(oltc_qv(), "pv", pf=pf)
    assert pr.ctrl and pr.qv_items and len(cands) >= 2
    assert all(c.state is not None and c.qv is not None for c in cands)
    d = bus_of(pr, "d")
    lims = per.pf.limits

    def point():
        return H.evaluate(pr, cands[0], d, "pv", 12.0, opt, lims)

    first = point()
    for c in reversed(cands):
        for mw in (30.0, 3.0, 60.0):
            H.evaluate(pr, c, d, "pv", mw, opt, lims)
    for c in H.candidates(per, pr, "load", opt):
        H.evaluate(pr, c, d, "load", 20.0, opt, lims)
    middle = point()
    k = pr.taps[0].k
    pr.q_last = pr.q_last + 5.0
    pr.state = ControlState(taps={k: 9.0}, steps={})
    pr.last_v = np.full(pr.isl.case.n, 0.5 + 0.1j)
    last = point()
    for other in (middle, last):
        assert (other.ok, other.crit, other.element, other.value) == (first.ok, first.crit, first.element, first.value)
        assert np.array_equal(other.v, first.v)


def test_candidates_dan_evaluate_tidak_mengubah_keadaan_pulau():
    pf = PowerFlowOptions(engine="native", tap_control=True, vm_setpoint=1.0, enforce_q_limits=False, crosscheck=False)
    per = period(oltc_qv(), pf)
    pr = per.preps[0]
    before = (pr.q_last.copy(), pr.state, pr.last_v, pr.last_in, pr.ops.copy(), dict(pr.y_refs))
    opt = H.HostingOptions()
    for kind in ("pv", "load"):
        for c in H.candidates(per, pr, kind, opt):
            H.evaluate(pr, c, bus_of(pr, "d"), kind, 10.0, opt, per.pf.limits)
    assert np.array_equal(pr.q_last, before[0]) and pr.state is before[1] and pr.last_v is before[2]
    assert pr.last_in is before[3] and np.array_equal(pr.ops, before[4]) and pr.y_refs == before[5]


# ------------------------------------------------------------------ evaluasi: tindak lanjut tinjauan Task 2
def test_lepas_tidak_konvergen_hanya_bila_tanpa_pelanggaran_lain(monkeypatch):
    """Ketetapan T2-c: kasus lepas yang tidak konvergen dilaporkan STEP tanpa elemen bila tidak ada pelanggaran dengan
    PLTS; bila ada, pelanggaran dengan PLTS yang dilaporkan."""
    per, pr, opt, cands = setup(radial(), "pv")
    c, d = sunniest(cands), bus_of(pr, "c")
    real = H._without

    def broken(cs, sol, vm, bus, p, q):
        c0 = real(cs, sol, vm, bus, p, q)
        return dataclasses.replace(c0, pd=c0.pd * 1e4, qd=c0.qd * 1e4)

    monkeypatch.setattr(H, "_without", broken)
    small = H.evaluate(pr, c, d, "pv", 1.0, opt, per.pf.limits)
    assert (small.ok, small.crit, small.element, small.value) == (False, "step", None, None)
    assert small.v is not None
    big = H.evaluate(pr, c, d, "pv", 40.0, opt, per.pf.limits)
    assert (big.ok, big.crit, big.element) == (False, "v_high", "c")


def test_lepas_menahan_tap_hasil_dengan_plts(monkeypatch):
    """Kasus lepas memakai posisi tap hasil kendali dengan PLTS dan diselesaikan tanpa kendali ulang."""
    pf = PowerFlowOptions(engine="native", tap_control=True, vm_setpoint=1.0, enforce_q_limits=False, crosscheck=False)
    per, pr, opt, cands = setup(oltc_qv(), "pv", pf=pf, use_v=False, use_thermal=False, pf_pv=0.8)
    c, d = sunniest(cands), bus_of(pr, "d")
    seen = []
    real_without, real_newton = H._without, H.solve_newton

    def without(cs, sol, vm, bus, p, q):
        c0 = real_without(cs, sol, vm, bus, p, q)
        seen.append((cs, sol, c0))
        return c0

    trips = []

    def newton(case, *a, **kw):
        if seen and case is seen[-1][2]:
            trips.append(case)
        return real_newton(case, *a, **kw)

    monkeypatch.setattr(H, "_without", without)
    monkeypatch.setattr(H, "solve_newton", newton)
    H.evaluate(pr, c, d, "pv", 40.0, opt, per.pf.limits)
    cs, sol, c0 = seen[-1]
    k = pr.taps[0].k
    assert sol.state.taps[k] != c.state.taps[k]  # tap bergerak karena PLTS
    assert np.array_equal(c0.tap, cs.tap) and np.array_equal(c0.tap, sol.case.tap)
    assert trips == [c0]  # kasus lepas diselesaikan Newton biasa, tanpa kendali


def test_elemen_terburuk_bukan_indeks_terakhir():
    """Elemen yang dilaporkan adalah pelanggaran terbesar, juga bila elemen itu bukan pelanggar terakhir."""
    # tegangan: bus c (ujung) di depan bus b dalam urutan model
    net = radial(load=2.0)
    net.buses = [net.buses[0], net.buses[2], net.buses[1]]
    per, pr, opt, cands = setup(net, "pv", mode="level", use_thermal=False, use_step=False)
    chk = H.evaluate(pr, cands[0], bus_of(pr, "c"), "pv", 30.0, opt, per.pf.limits)
    vm = np.abs(chk.v)
    over = [i for i in pr.in_bus if vm[i] > 1.05]
    assert len(over) >= 2 and int(np.argmax(vm)) != over[-1]
    assert (chk.crit, chk.element) == ("v_high", "c") and chk.value == pytest.approx(vm.max())
    # termal: L2 (b-c) lebih berat daripada L1 karena beban di b, dan L2 di depan L1
    net = Network(
        buses=[Bus("a", "GI A", 20, "Slack", 2000), Bus("b", "Bus B", 20, "PQ", 2000), Bus("c", "Bus C", 20, "PQ", 2000)],
        lines=[Line("L2", "b", "c", 20, 2.0, None, 0.3, 0.4, 5.0, 2000),
               Line("L1", "a", "b", 20, 2.0, None, 0.3, 0.4, 5.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 50.0, 2000, None, "a")],
        loads=[Load("D1", "Beban B", "b", 2.0, 0.9)], caps=[], growth={YEAR: 1.0},
    )
    per, pr, opt, cands = setup(net, "pv", mode="level", use_v=False, use_step=False)
    chk = H.evaluate(pr, cands[0], bus_of(pr, "c"), "pv", 12.0, opt, per.pf.limits)
    assert [e.id for _k, e in pr.isl.branches] == ["L2", "L1"]
    keys = np.asarray(per.res.branch_keys)[pr.out_br]
    sol, case, _qv = H._solve(pr, per, cands[0].f, (bus_of(pr, "c"), 12.0, 0.0), cands[0].base_v, None, None)
    load = H._outcome(pr, sol, case)[3]
    assert np.all(load > 100.0) and load[0] > load[1]
    assert (chk.crit, chk.element) == ("thermal", "line:L2") and chk.value == pytest.approx(load[0])
    assert keys[0] == "line:L2"


def test_sudah_melanggar_termal_dinilai_dari_dasar():
    """Cabang yang sudah di atas rating di dasar: tambahan kecil lolos, memburuk lebih dari 1 poin persen melanggar."""
    per, pr, opt, cands = setup(radial(load=6.0, rate=5.0), "load", mode="level", use_v=False)
    c = cands[0]
    base = dict(zip(np.asarray(per.res.branch_keys)[pr.out_br], c.base_load))
    assert min(base.values()) > 100.0  # L1 dan L2
    small = H.evaluate(pr, c, bus_of(pr, "c"), "load", 0.01, opt, per.pf.limits)
    assert small.ok
    big = H.evaluate(pr, c, bus_of(pr, "c"), "load", 1.0, opt, per.pf.limits)
    assert big.crit == "thermal" and big.value > base[big.element] + H.BASE_TOL_LOAD


# ------------------------------------------------------------------ pencarian
def ieee14(rate=None) -> Network:
    """IEEE 14 bus (MATPOWER case14, 138 kV); `rate` (MVA) dipasang pada saluran ke bus 14."""
    text = (Path(__file__).parent / "data" / "matpower" / "case14.m").read_text(encoding="utf-8")
    net = mpc_to_network(parse_mpc(text, name="case14"), 138.0)[0]
    net.growth = {YEAR: 1.0}
    if rate is not None:
        net.lines = [dataclasses.replace(l, rate=rate) if "case14-14" in (l.a, l.b) else l for l in net.lines]
    return net


def sweep(pr, cands, bus, kind, opt, lims, step=0.05, limit=2000):
    """(MW, Check) pelanggaran pertama penyapuan dari 0 dengan langkah `step` di semua kandidat."""
    for k in range(1, limit):
        x = k * step
        for c in cands:
            chk = H.evaluate(pr, c, bus, kind, x, opt, lims)
            if not chk.ok:
                return x, chk
    raise AssertionError("tidak ada pelanggaran dalam penyapuan")


SWEEP_CASES = [
    ("3bus-tegangan", radial, "c", "pv", dict(use_step=False), "v_high"),
    ("3bus-tegangan-profil", radial, "c", "pv", dict(use_step=False, mode="profile", k_hours=2), "v_high"),
    ("3bus-termal", lambda: radial(rate=5.0), "c", "pv", dict(use_v=False, use_step=False), "thermal"),
    ("3bus-lepas", radial, "c", "pv", dict(use_v=False, use_thermal=False), "step"),
    ("ieee14-tegangan", ieee14, "case14-12", "pv", {}, "v_high"),
    ("ieee14-termal", lambda: ieee14(rate=12.0), "case14-14", "load", dict(use_v=False), "thermal"),
    ("ieee14-lepas", ieee14, "case14-14", "pv", dict(use_v=False, use_thermal=False, step_pct=0.5), "step"),
]


def check_sweep(per, pr, opt, cands, b, kind, crit):
    i = bus_of(pr, b)
    kr = H.search(pr, cands, i, kind, opt, per.pf.limits)
    x, chk = sweep(pr, cands, i, kind, opt, per.pf.limits)
    assert kr.status == "ok" and kr.crit == chk.crit == crit and kr.element == chk.element
    assert abs(kr.mw - x) <= H.resolution(kr.mw)
    return kr


@pytest.mark.parametrize("name,make,b,kind,kw,crit", SWEEP_CASES, ids=[c[0] for c in SWEEP_CASES])
def test_cocok_dengan_sapuan(name, make, b, kind, kw, crit):
    per, pr, opt, cands = setup(make(), kind, **{"mode": "level", **kw})
    check_sweep(per, pr, opt, cands, b, kind, crit)


def test_tidak_monoton_ambil_pelanggaran_pertama(monkeypatch):
    # aliran balik: pembebanan L2 (sudah di atas rating) turun lalu naik lagi melewati dasar + 1 poin persen
    per, pr, opt, cands = setup(radial(load=6.0, rate=5.0), "pv", mode="level", level_pv=1.0, use_v=False,
                                use_step=False, p_max=30.0)
    assert cands[0].base_load[1] > 100.0
    kr = check_sweep(per, pr, opt, cands, "c", "pv", "thermal")
    assert kr.element == "line:L2" and kr.mw > 6.0  # melewati lembah aliran nol
    # lembah buatan: termal dilanggar di [a, b], lolos lagi di atasnya sampai batas tegangan sebenarnya
    per, pr, opt, cands = setup(radial(), "pv", mode="level", use_step=False)
    c = bus_of(pr, "c")
    real = H.search(pr, cands, c, "pv", opt, per.pf.limits)
    assert real.crit == "v_high"
    a, b = 0.30 * real.mw, 0.55 * real.mw
    evaluate = H.evaluate

    def valley(pr_, cand, bus, kind, mw, opt_, lims):
        if a <= mw <= b:
            return H.Check(False, H.THERMAL, "line:L1", 120.0)
        return evaluate(pr_, cand, bus, kind, mw, opt_, lims)

    monkeypatch.setattr(H, "evaluate", valley)
    kr = H.search(pr, cands, c, "pv", opt, per.pf.limits)
    assert kr.status == "ok" and (kr.crit, kr.element, kr.value) == ("thermal", "line:L1", 120.0)
    assert a - H.resolution(a) <= kr.mw < a


def test_oltc_dan_zip():
    pf = PowerFlowOptions(engine="native", tap_control=True, vm_setpoint=1.0, enforce_q_limits=False, crosscheck=False)
    net = oltc_qv()
    res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(kinds=("pv", "load"), k_hours=1, pf=pf))
    assert res is not None and all(b.skip == "bus slack" or (b.pv and b.load) for b in res.buses)
    per, pr, opt, cands = setup(net, "load", pf=pf, mode="level", v_min=0.965)
    assert pr.ctrl and pr.qv_items and net.loads[0].zp == 30.0
    check_sweep(per, pr, opt, cands, "d", "load", "v_low")


# ------------------------------------------------------------------ run_hosting_capacity
NATIVE = PowerFlowOptions(engine="native", crosscheck=False)


def by_id(res):
    return {b.id: b for b in res.buses}


def rules(res, rule):
    return [i for i in res.issues if i.rule == rule]


def test_kesetaraan_deret_waktu():
    net = radial()
    opt = H.HostingOptions(kinds=("pv",), buses=("c",), k_hours=2, use_step=False, pf=NATIVE)
    kr = by_id(H.run_hosting_capacity(net, YEAR, opt))["c"].pv
    assert kr.status == "ok" and kr.crit == "v_high" and kr.row >= 0

    def hour(mw):
        other = copy.deepcopy(net)
        other.gens.append(Gen("PVX", "PLTS X", "solar", mw, 2000, None, "c"))
        ts = run_time_series(other, YEAR, TimeSeriesOptions(kr.row, 1, NATIVE, curtail=False))
        assert ts.ok[0]
        return dict(zip(ts.bus_ids, ts.vm[0].astype(float))), dict(zip(ts.branch_keys, ts.loading[0].astype(float)))

    vm, load = hour(kr.mw)
    assert all(0.95 <= v <= 1.05 for v in vm.values()) and all(x <= 100.0 for x in load.values())
    vm, _load = hour(kr.mw + 2 * H.resolution(kr.mw))
    assert vm[kr.element] > 1.05 and max(vm, key=vm.get) == kr.element


def test_sudah_melanggar_tidak_nol():
    net = Network(
        buses=[Bus("a", "GI A", 20, "Slack", 2000), Bus("g", "GI G", 20, "PV", 2000),
               Bus("b", "Bus B", 20, "PQ", 2000), Bus("c", "Bus C", 20, "PQ", 2000)],
        lines=[Line("LG", "a", "g", 20, 3.0, None, 0.3, 0.4, 50.0, 2000),
               Line("L1", "a", "b", 20, 5.0, None, 0.3, 0.4, 50.0, 2000),
               Line("L2", "b", "c", 20, 5.0, None, 0.3, 0.4, 50.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 50.0, 2000, None, "a"),
              Gen("G2", "PLTD G", "diesel", 10.0, 2000, None, "g", p=3.0, vset=1.06, qmin=-50.0, qmax=50.0)],
        loads=[Load("D1", "Beban C", "c", 2.0, 0.9)], caps=[], growth={YEAR: 1.0},
    )
    res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(kinds=("pv",), mode="level", buses=("c",), pf=NATIVE))
    per, pr, _opt, cands = setup(net, "pv", mode="level")
    assert abs(cands[0].base_v[bus_of(pr, "g")]) == pytest.approx(1.06, abs=1e-6)
    kr = by_id(res)["c"].pv
    assert kr.status == "ok" and kr.mw > 1.0
    hc02 = rules(res, "HC02")
    assert len(hc02) == 1 and hc02[0].sev == "caution" and "g" in hc02[0].det.split(": ")[1].split(".")[0].split(", ")


def three_islands() -> Network:
    """Pulau A: radial a-b-c. Pulau B: slack x dan beban y. Pulau C: p dan q tanpa bus slack (tak siap). Bus z tidak
    beroperasi pada tahun studi."""
    net = radial()
    net.buses += [Bus("x", "GI X", 20, "Slack", 2000), Bus("y", "Bus Y", 20, "PQ", 2000),
                  Bus("p", "Bus P", 20, "PQ", 2000), Bus("q", "Bus Q", 20, "PQ", 2000), Bus("z", "Bus Z", 20, "PQ", 2099)]
    net.lines += [Line("LX", "x", "y", 20, 8.0, None, 0.3, 0.4, 20.0, 2000),
                  Line("LP", "p", "q", 20, 2.0, None, 0.3, 0.4, 20.0, 2000)]
    net.gens += [Gen("GX", "PLTD X", "diesel", 20.0, 2000, None, "x"), Gen("GP", "PLTD P", "diesel", 5.0, 2000, None, "p")]
    net.loads += [Load("DY", "Beban Y", "y", 4.0, 0.9), Load("DQ", "Beban Q", "q", 1.0, 0.9)]
    return net


def test_pulau_ganda():
    opt = H.HostingOptions(kinds=("pv", "load"), mode="level", pf=NATIVE)
    full = H.run_hosting_capacity(three_islands(), YEAR, opt)
    res = by_id(full)
    alone = by_id(H.run_hosting_capacity(radial(), YEAR, opt))
    for b in ("b", "c"):  # pulau lain tidak mengubah hasil pulau A
        for kind in ("pv", "load"):
            x, y = getattr(res[b], kind), getattr(alone[b], kind)
            assert (x.mw, x.crit, x.element) == (y.mw, y.crit, y.element)
    assert res["y"].pv.element in ("x", "y", "line:LX") and res["y"].island != res["c"].island
    assert {b: res[b].skip for b in ("a", "x", "p", "q", "z")} == {
        "a": "bus slack", "x": "bus slack", "p": "pulau tak siap", "q": "pulau tak siap", "z": "tak berenergi"}
    assert res["p"].pv is None and res["p"].load is None
    (hc05,) = rules(full, "HC05")
    assert "pulau tak siap (2): p, q" in hc05.det and "tak berenergi (1): z" in hc05.det
    assert full.summary["computed"] == 3 and full.summary["skipped"] == 5


def test_slack_dilewati():
    res = H.run_hosting_capacity(radial(), YEAR, H.HostingOptions(mode="level", pf=NATIVE))
    a = by_id(res)["a"]
    assert a.skip == "bus slack" and a.pv is None and a.load is None
    (hc05,) = rules(res, "HC05")
    assert hc05.sev == "info" and "bus slack (1): a" in hc05.det


def test_batas_atas():
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 0.1, None, 0.01, 0.05, None, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 50.0, 2000, None, "a")],
        loads=[Load("D1", "Beban B", "b", 5.0, 0.9)], caps=[], growth={YEAR: 1.0},
    )
    per = period(net)
    assert H.p_upper(per.preps[0], bus_of(per.preps[0], "b"), H.HostingOptions()) == H.P_MAX_NO_RATING
    res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(mode="level", pf=NATIVE))
    kr = by_id(res)["b"].pv
    assert (kr.status, kr.mw, kr.crit, kr.element) == ("upper", H.P_MAX_NO_RATING, None, None)
    (hc04,) = rules(res, "HC04")
    assert hc04.sev == "info" and hc04.det.endswith(": b.")


def test_batas_atas_dari_rating():
    per, pr, opt, _ = setup(radial(rate=7.0), "pv")
    assert H.p_upper(pr, bus_of(pr, "b"), opt) == 2 * (7.0 + 7.0)
    assert H.p_upper(pr, bus_of(pr, "c"), opt) == 2 * 7.0
    assert H.p_upper(pr, bus_of(pr, "c"), dataclasses.replace(opt, p_max=3.0)) == 3.0


def test_jam_dasar_gagal_hc03():
    spike = [0.005] * 8760
    spike[4000] = 1.0
    net = radial(load=400.0)
    net.profiles = {"beban-spike": Profile("beban-spike", "Beban lonjakan", "beban", hours=tuple(spike))}
    net.load_prof = "beban-spike"
    res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(kinds=("load",), buses=("c",), pf=NATIVE))
    (hc03,) = rules(res, "HC03")
    assert hc03.sev == "caution" and "jam ke-4.000" in hc03.det
    kr = by_id(res)["c"].load
    assert kr is not None and kr.row != 4000 and kr.mw > 0


def test_model_tidak_berubah():
    pf = PowerFlowOptions(engine="native", tap_control=True, vm_setpoint=1.0, enforce_q_limits=False, crosscheck=False)
    net = oltc_qv()
    before = model_hash(net)
    res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(kinds=("pv", "load"), mode="level", pf=pf))
    assert model_hash(net) == before == res.meta["model_hash"]


def test_batal_di_tengah_bus(monkeypatch):
    count = [0]
    evaluate = H.evaluate

    def counted(*a, **kw):
        count[0] += 1
        return evaluate(*a, **kw)

    monkeypatch.setattr(H, "evaluate", counted)
    seen = []
    res = H.run_hosting_capacity(radial(), YEAR, H.HostingOptions(kinds=("pv", "load"), pf=NATIVE),
                                 progress=lambda i, n: seen.append((i, n)), cancel=lambda: count[0] >= 3)
    assert res is None and count[0] <= 4 and seen == []


def test_hasil_ringkasan_asumsi_dan_progres():
    seen = []
    res = H.run_hosting_capacity(radial(), YEAR, H.HostingOptions(kinds=("pv", "load"), k_hours=2, pf=NATIVE),
                                 progress=lambda i, n: seen.append((i, n)))
    assert seen == [(1, 2), (2, 2)]
    s = res.summary
    assert (s["computed"], s["skipped"]) == (2, 1)
    pv = [by_id(res)[b].pv.mw for b in ("b", "c")]
    assert s["pv"] == {"count": 2, "median": float(np.median(pv)), "min": min(pv), "max": max(pv)}
    text = " ".join(res.assumptions)
    for part in ("K = 2", "PLTS 1,00", "beban 0,95 induktif", "0,95 sampai 1,05 pu", "Pembatasan produksi",
                 "BESS strategi jadwal", "satu bus itu saja", "Cek monoton"):
        assert part in text, part
    (hc01,) = rules(res, "HC01")
    assert "tip-pv" in hc01.det and "tip-campuran" in hc01.det
    assert res.meta["engine"] == "native" and res.meta["options"]["k_hours"] == 2
    assert all(isinstance(rows, list) and rows for rows in res.meta["candidates"].values())
    level = H.run_hosting_capacity(radial(), YEAR, H.HostingOptions(mode="level", pf=NATIVE))
    assert not rules(level, "HC01")


def test_pilihan_bus_dan_kv():
    net = oltc_qv()
    pf = PowerFlowOptions(engine="native", crosscheck=False)
    res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(mode="level", kv=150.0, use_step=False, pf=pf))
    assert [b.id for b in res.buses] == ["s", "m"]
    res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(mode="level", buses=("d", "tidak-ada"), pf=pf))
    assert [b.id for b in res.buses] == ["d"]


def test_teks_elemen():
    assert H.element_text("c") == "c"
    assert H.element_text("line:L2") == "L2" and H.element_text("trafo:T-1") == "T-1"
    assert H.element_text("trafo3:T:hv") == "T (hv)"
    assert H.element_text(None) == ""


def test_nol_bila_resolusi_pun_melanggar():
    per, pr, opt, cands = setup(radial(load=6.0, rate=5.0), "load", mode="level", use_v=False)
    kr = H.search(pr, cands, bus_of(pr, "c"), "load", opt, per.pf.limits)
    assert (kr.mw, kr.status, kr.crit) == (0.0, "zero", "thermal") and kr.element in ("line:L1", "line:L2")


def test_perkiraan_awal_tidak_mengubah_hasil():
    per, pr, opt, cands = setup(radial(), "pv", use_step=False, k_hours=2)
    c, lims = bus_of(pr, "c"), per.pf.limits
    ref = H.search(pr, cands, c, "pv", opt, lims)
    for guess, row in ((ref.mw, ref.row), (0.5 * ref.mw, cands[0].row), (1.7 * ref.mw, ref.row), (500.0, -5)):
        kr = H.search(pr, cands, c, "pv", opt, lims, start=(guess, row))
        assert (kr.status, kr.crit, kr.element) == (ref.status, ref.crit, ref.element)
        assert abs(kr.mw - ref.mw) <= H.resolution(ref.mw)


# ------------------------------------------------------------------ penyaringan linear (Task 4)
def ieee14_oltc() -> Network:
    """IEEE 14 bus dengan OLTC aktif pada T8 (4-7, pita 1,045-1,065 pu): tap bergerak dengan tambahan, dan tiga
    pembangkit di batas Q bawah pada kasus dasar."""
    net = ieee14()
    net.trafos = [dataclasses.replace(t, oltc=True, tap_min=-9, tap_max=9, tap_step=-1.0, tap_pos=2, ctrl_vmin=1.045,
                                      ctrl_vmax=1.065) if t.id == "T8" else t for t in net.trafos]
    return net


OLTC_PF = PowerFlowOptions(engine="native", crosscheck=False)


def test_model_penyaringan_oltc_dan_batas_q():
    per, pr, _opt, cands = setup(ieee14_oltc(), "pv", pf=OLTC_PF, mode="level")
    assert pr.ctrl and cands[0].base.limited  # pembangkit menyentuh batas Q di kasus dasar
    tap0 = cands[0].state.taps
    chk = H.evaluate(pr, cands[0], bus_of(pr, "case14-7"), "pv", 30.0, _opt, per.pf.limits)
    sol = H._solve(pr, per, cands[0].f, (bus_of(pr, "case14-7"), 30.0, 0.0), cands[0].base_v, cands[0].state,
                   cands[0].qv)[0]
    assert chk.v is not None and sol.state.taps != tap0  # tap melangkah


def test_screen_perkiraan_dan_jam_pembatas():
    per, pr, opt, cands = setup(ieee14_oltc(), "pv", pf=OLTC_PF, k_hours=2)
    buses = [i for i in range(pr.isl.case.n) if i != pr.ref]
    est = H.screen(pr, cands, buses, "pv", opt, per.pf.limits)
    assert sorted(est) == buses
    rows = {c.row for c in cands}
    for i, (mw, row) in est.items():
        assert 0.0 <= mw <= H.p_upper(pr, i, opt) and row in rows
    # perkiraan dekat hasil penuh di bus beban radial
    i = bus_of(pr, "case14-14")
    kr = H.search(pr, cands, i, "pv", opt, per.pf.limits)
    assert 0.5 * kr.mw <= est[i][0] <= 2.0 * kr.mw


def test_screen_tanpa_kepekaan_ke_batas():
    """Tanpa kriteria aktif tidak ada kepekaan yang menuju batas: perkiraannya batas atas."""
    per, pr, opt, cands = setup(radial(), "pv", mode="level", use_v=False, use_thermal=False, use_step=False)
    c = bus_of(pr, "c")
    assert H.screen(pr, cands, [c], "pv", opt, per.pf.limits) == {c: (H.p_upper(pr, c, opt), cands[0].row)}


def run_both(net, pf, **kw):
    out = {}
    count = [0]
    real = H.evaluate

    def counted(*a, **k):
        count[0] += 1
        return real(*a, **k)

    H.evaluate = counted
    try:
        for screen in (False, True):
            count[0] = 0
            res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(kinds=("pv", "load"), screen=screen, pf=pf, **kw))
            out[screen] = (res, count[0])
    finally:
        H.evaluate = real
    return out


@pytest.fixture(scope="module")
def ieee14_both():
    return run_both(ieee14_oltc(), OLTC_PF, k_hours=1)


def valley_between(net, pf, b, kind, lo, hi, step=0.1, **kw):
    """Ada titik lolos sesudah titik melanggar di [lo, hi] pada salah satu kandidat: tidak monoton (mis. tap OLTC
    melangkah), sehingga dua pencarian sah boleh berhenti di sisi lembah yang berbeda."""
    per, pr, opt, cands = setup(net, kind, pf=pf, **kw)
    i = bus_of(pr, b)
    for c in cands:
        seen_fail = False
        for x in np.arange(lo, hi + step, step):
            ok = H.evaluate(pr, c, i, kind, float(x), opt, per.pf.limits).ok
            if ok and seen_fail:
                return True
            seen_fail = seen_fail or not ok
    return False


def test_penyaringan_tidak_mengubah_hasil(ieee14_both):
    (off, _), (on, _) = ieee14_both[False], ieee14_both[True]
    a, b = by_id(off), by_id(on)
    n, valleys = 0, []
    for bid in a:
        assert a[bid].skip == b[bid].skip
        for kind in ("pv", "load"):
            x, y = getattr(a[bid], kind), getattr(b[bid], kind)
            if x is None:
                assert y is None
                continue
            n += 1
            assert (x.status, x.crit) == (y.status, y.crit), (bid, kind)
            if abs(x.mw - y.mw) > H.resolution(max(x.mw, y.mw)):
                # hanya bila hasil penyaringan dan tanpa penyaringan dipisah lembah tidak monoton yang nyata
                # penyaringan tidak pernah kurang konservatif daripada rujukan
                assert y.mw <= x.mw + H.resolution(x.mw), (bid, kind, x.mw, y.mw)
                lo, hi = sorted((x.mw, y.mw))
                assert valley_between(ieee14_oltc(), OLTC_PF, bid, kind, lo, hi + H.resolution(hi), k_hours=1), (
                    bid, kind, x.mw, y.mw)
                valleys.append((bid, kind))
    assert n == 26 and len(valleys) <= 2, valleys


def test_penyaringan_lebih_sedikit_hitungan(ieee14_both):
    assert ieee14_both[True][1] < ieee14_both[False][1]


def test_perkiraan_rapat_dari_start(monkeypatch):
    """Perkiraan tepat: hasil sama dalam resolusi dengan hitungan jauh lebih sedikit daripada tanpa perkiraan."""
    per, pr, opt, cands = setup(radial(), "pv", mode="level", use_step=False)
    c, lims = bus_of(pr, "c"), per.pf.limits
    seen = []
    real = H.evaluate

    def counted(pr_, cand, bus, kind, mw, opt_, lims_):
        seen.append(mw)
        return real(pr_, cand, bus, kind, mw, opt_, lims_)

    monkeypatch.setattr(H, "evaluate", counted)
    ref = H.search(pr, cands, c, "pv", opt, lims)
    n_ref, seen[:] = len(seen), []
    kr = H.search(pr, cands, c, "pv", opt, lims, start=(1.03 * ref.mw, cands[0].row))
    assert (kr.status, kr.crit, kr.element) == (ref.status, ref.crit, ref.element)
    assert abs(kr.mw - ref.mw) <= H.resolution(ref.mw)
    # tidak ada titik jauh di atas perkiraan: langkah kecil, bukan berlipat dua dari perkiraan
    assert max(seen) <= 1.03 * ref.mw * 1.001 and len(seen) < n_ref


def test_temuan_persiapan_diteruskan():
    net = radial()
    net.loads.append(Load("D2", "Beban B", "b", 1.0, 0.9))
    res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(k_hours=1, buses=("c",), pf=NATIVE))
    per = period(net, NATIVE)
    assert per.issues and all(i in res.issues for i in per.issues)
    keys = [(i.rule, i.msg, i.det, i.k, i.id) for i in res.issues]
    assert len(keys) == len(set(keys))


def test_rencana_terhalang_alasan_hc05():
    net = radial()
    net.loads.append(Load("DX", "Beban X", "tidak-ada", 1.0, 0.9))  # PF01: rencana terhalang
    net.buses.append(Bus("z", "Bus Z", 20, "PQ", 2099))
    res = H.run_hosting_capacity(net, YEAR, H.HostingOptions(mode="level", pf=NATIVE))
    per = period(net, NATIVE)
    assert per.plan.blocked
    why = [i for i in per.plan.issues if i.sev == "alarm"]
    (hc05,) = rules(res, "HC05")
    assert why and all(i.msg in hc05.det for i in why) and "PF01" in hc05.det
    assert all(i in res.issues for i in why)
    skip = {b.id: b.skip for b in res.buses}
    assert skip == {"a": "pulau tak siap", "b": "pulau tak siap", "c": "pulau tak siap", "z": "tak berenergi"}


def test_id_dengan_titik_dua():
    assert H.element_text("line:L:2") == "L:2" and H.element_text("trafo:T:1") == "T:1"
    assert H.element_text("trafo3:T:A:hv") == "T:A (hv)"
    assert H.element_text("a:b") == "a:b"
    assert H._target("a:b") == ("bus", "a:b") and H._target("line:L:2") == ("line", "L:2")
    assert H._target("trafo3:T:A:hv") == ("trafo3", "T:A") and H._target("c") == ("bus", "c")


def test_baris_kandidat_vektor_sama_dengan_putaran():
    from nusagrid.engine.timeseries import _net_load

    per, pr, opt, _ = setup(oltc_qv(), "pv")
    loop = np.array([_net_load(pr, per.P[r]) for r in range(len(per.P))])
    assert np.allclose(H._net_loads(per, pr), loop, rtol=0, atol=1e-9)


# ------------------------------------------------------------------ tindak lanjut tinjauan Task 4
def test_lembah_case14_11_tidak_terlewati():
    """case14-11 beban: gagal di 60,8-61,2 MW (tap melangkah), lolos lagi di 61,4-61,6. Hasil dengan penyaringan
    tidak boleh melewati pelanggaran pertama itu: <= rujukan 60,39 MW dalam resolusi."""
    net = ieee14_oltc()
    opt = H.HostingOptions(kinds=("load",), k_hours=1, pf=OLTC_PF, buses=("case14-11",))
    kr = by_id(H.run_hosting_capacity(net, YEAR, opt))["case14-11"].load
    assert kr.status == "ok" and kr.crit == "v_low"
    assert kr.mw <= 60.39 + H.resolution(60.39)
    per, pr, o, cands = setup(net, "load", pf=OLTC_PF, k_hours=1)
    assert not H.evaluate(pr, cands[0], bus_of(pr, "case14-11"), "load", 61.0, o, per.pf.limits).ok  # lembah nyata


def test_lembah_terlompati_ditangkap_uji_titik_tengah(monkeypatch):
    """Pita melanggar sempit di antara dua titik lolos sekan dan di antara titik cek monoton: uji titik tengah lompatan
    terakhir menemukannya, hasilnya pelanggaran pertama."""
    per, pr, opt, cands = setup(radial(), "pv", mode="level", use_step=False)
    c, lims = bus_of(pr, "c"), per.pf.limits
    real = H.search(pr, cands, c, "pv", opt, lims)
    seen = []
    evaluate = H.evaluate

    def logged(pr_, cand, bus, kind, mw, opt_, lims_):
        seen.append(mw)
        return evaluate(pr_, cand, bus, kind, mw, opt_, lims_)

    monkeypatch.setattr(H, "evaluate", logged)
    H.search(pr, cands, c, "pv", opt, lims, start=(0.3 * real.mw, cands[0].row))
    passes = sorted(x for x in seen if x < real.mw)
    # lompatan terakhir ke lo dan titik tengahnya
    lo_prev = max(x for x in passes if x < 0.9 * real.mw)
    a, b = lo_prev + 0.45 * (real.mw - lo_prev), lo_prev + 0.55 * (real.mw - lo_prev)
    assert not any(j * real.mw / 8 <= b and j * real.mw / 8 >= a for j in range(1, 8))  # cek monoton tidak melihatnya

    def band(pr_, cand, bus, kind, mw, opt_, lims_):
        if a <= mw <= b:
            return H.Check(False, H.THERMAL, "line:L1", 120.0)
        return evaluate(pr_, cand, bus, kind, mw, opt_, lims_)

    monkeypatch.setattr(H, "evaluate", band)
    kr = H.search(pr, cands, c, "pv", opt, lims, start=(0.3 * real.mw, cands[0].row))
    assert (kr.crit, kr.element) == ("thermal", "line:L1")
    assert a - H.resolution(a) <= kr.mw < a


def test_kandidat_dilewati_memang_lolos(monkeypatch):
    """Kandidat yang dilewati di cek nol (perkiraan >= SKIP_FACTOR x resolusi) memang lolos di sana; verifikasi `lo`
    tetap di semua kandidat (spesifikasi §7); hasilnya sama dengan tanpa melewati."""
    per, pr, opt, cands = setup(radial(), "pv", k_hours=6)
    lims = per.pf.limits
    c = bus_of(pr, "c")
    detail = {}
    est = H.screen(pr, cands, [c], "pv", opt, lims, detail)
    start = (*est[c], detail[c])
    asked = []
    evaluate = H.evaluate

    def logged(pr_, cand, bus, kind, mw, opt_, lims_):
        asked.append((cand.row, mw))
        return evaluate(pr_, cand, bus, kind, mw, opt_, lims_)

    monkeypatch.setattr(H, "evaluate", logged)
    kr = H.search(pr, cands, c, "pv", opt, lims, start=start)
    mine = list(asked)
    full = H.search(pr, cands, c, "pv", opt, lims, start=est[c])  # tanpa perkiraan per kandidat: tanpa melewati
    monkeypatch.setattr(H, "evaluate", evaluate)
    assert (kr.status, kr.crit, kr.element, kr.row) == (full.status, full.crit, full.element, full.row)
    assert abs(kr.mw - full.mw) <= H.resolution(full.mw)
    lead = est[c][1]
    skipped = [x for x in cands if x.row != lead and detail[c][x.row] >= H.SKIP_FACTOR * H.RES_MW]
    assert len(skipped) == len(cands) - 1  # uji bermakna: cek nol hanya di kandidat pembatas
    for x in skipped:
        assert (x.row, H.RES_MW) not in mine
        assert H.evaluate(pr, x, c, "pv", H.RES_MW, opt, lims).ok
    assert kr.status == "ok"
    for x in cands:  # verifikasi di hasil akhir: semua kandidat
        assert x.row == kr.row or (x.row, kr.mw) in mine


def test_kandidat_dilewati_yang_melanggar_tetap_nol(monkeypatch):
    """Kandidat yang dilewati di cek nol padahal sudah melanggar di sana: hasil dan status sama dengan tanpa melewati
    ("zero", kandidat itu)."""
    per, pr, opt, cands = setup(radial(), "pv", k_hours=6)
    lims = per.pf.limits
    c = bus_of(pr, "c")
    detail = {}
    est = H.screen(pr, cands, [c], "pv", opt, lims, detail)
    bad = next(x for x in cands if x.row != est[c][1])
    evaluate = H.evaluate

    def broken(pr_, cand, bus, kind, mw, opt_, lims_):
        if cand is bad:
            return H.Check(False, H.THERMAL, "line:L1", 120.0)
        return evaluate(pr_, cand, bus, kind, mw, opt_, lims_)

    monkeypatch.setattr(H, "evaluate", broken)
    fake = {row: 1e6 for row in detail[c]}  # perkiraan menyesatkan: semua kandidat dilewati di cek nol
    kr = H.search(pr, cands, c, "pv", opt, lims, start=(*est[c], fake))
    ref = H.search(pr, cands, c, "pv", opt, lims, start=est[c])
    assert (kr.mw, kr.status, kr.row, kr.crit, kr.element) == (ref.mw, ref.status, ref.row, ref.crit, ref.element)
    assert (kr.status, kr.row) == ("zero", bad.row)


def test_nol_dini_memeriksa_kandidat_dilewati_sebelumnya(monkeypatch):
    """Cek nol berhenti di kandidat tak-dilewati yang melanggar, padahal kandidat sebelumnya (dilewati) juga melanggar:
    hasil "zero" tetap melaporkan kandidat pertama menurut urutan, sama dengan tanpa melewati."""
    per, pr, opt, cands = setup(radial(), "pv", k_hours=6)
    lims = per.pf.limits
    c = bus_of(pr, "c")
    detail = {}
    est = H.screen(pr, cands, [c], "pv", opt, lims, detail)
    lead = next(x for x in cands if x.row == est[c][1])
    others = [x for x in cands if x is not lead]
    first, late = others[0], others[-1]
    assert cands.index(first) < cands.index(late)
    evaluate = H.evaluate

    def broken(pr_, cand, bus, kind, mw, opt_, lims_):
        if cand is first:
            return H.Check(False, H.V_HIGH, "a", 1.2)
        if cand is late:
            return H.Check(False, H.THERMAL, "line:L1", 120.0)
        return evaluate(pr_, cand, bus, kind, mw, opt_, lims_)

    monkeypatch.setattr(H, "evaluate", broken)
    fake = {row: 1e6 for row in detail[c]}
    fake[late.row] = 0.0  # hanya `late` (dan pembatas) yang diuji di cek nol; `first` dilewati
    kr = H.search(pr, cands, c, "pv", opt, lims, start=(*est[c], fake))
    ref = H.search(pr, cands, c, "pv", opt, lims, start=est[c])
    assert (kr.mw, kr.status, kr.row, kr.crit, kr.element) == (ref.mw, ref.status, ref.row, ref.crit, ref.element)
    assert (kr.status, kr.row, kr.crit) == ("zero", first.row, H.V_HIGH)


def test_proses_ganda_identik(monkeypatch):
    monkeypatch.setattr(H, "MP_CHUNK", 1)  # satu bus per tugas: kedua pekerja mendapat bagian
    opt = H.HostingOptions(kinds=("pv", "load"), mode="level", pf=NATIVE)
    one = H.run_hosting_capacity(three_islands(), YEAR, dataclasses.replace(opt, workers=1))
    seen = []
    two = H.run_hosting_capacity(three_islands(), YEAR, dataclasses.replace(opt, workers=2),
                                 progress=lambda i, n: seen.append((i, n)))
    assert [dataclasses.asdict(b) for b in one.buses] == [dataclasses.asdict(b) for b in two.buses]
    assert one.issues == two.issues and one.summary == two.summary and seen[-1] == (3, 3)


def test_proses_ganda_batal():
    opt = H.HostingOptions(kinds=("pv", "load"), pf=NATIVE, workers=2)
    assert H.run_hosting_capacity(three_islands(), YEAR, opt, cancel=lambda: True) is None


def test_batal_sebelum_pekerja_dimunculkan(monkeypatch):
    def never(*a, **k):
        raise AssertionError("pekerja tidak boleh dimunculkan setelah Batal")

    monkeypatch.setattr(H, "_run_parallel", never)
    opt = H.HostingOptions(pf=NATIVE, workers=2)
    assert H.run_hosting_capacity(three_islands(), YEAR, opt, cancel=lambda: True) is None


def test_pekerja_otomatis():
    opt = H.HostingOptions()
    assert H._workers(opt, H.MP_MIN_BUSES - 1) == 1
    assert H._workers(dataclasses.replace(opt, workers=3), 2) == 2
    assert 1 <= H._workers(opt, 2000) <= H.MP_MAX_WORKERS

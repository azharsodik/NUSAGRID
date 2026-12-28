"""Kapasitas tampung (engine/hosting.py): jam kandidat, evaluasi satu titik, dan kemandirian dari urutan evaluasi."""
import dataclasses

import numpy as np

from nusagrid.core.model import Bus, Gen, Line, Load, Network
from nusagrid.core.profiles import TYPICAL, hourly
from nusagrid.engine import PowerFlowOptions
from nusagrid.engine import hosting as H
from nusagrid.engine.schema import ControlState
from nusagrid.engine.timeseries import TimeSeriesOptions, prepare_period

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

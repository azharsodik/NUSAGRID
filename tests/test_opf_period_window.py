"""OPF periode (tahap 3), Task 3: jendela berurutan, pembanding tanpa BESS, dan nilai BESS (engine/opf_period.py)."""
import numpy as np
import pytest

from nusagrid.core.profiles import HOURS, hour_index
from nusagrid.engine import pp_net
from nusagrid.engine.schema import PowerFlowOptions
from opf_period_ref import FULL, YEAR, bus1_arbitrase, bus1_voll, contoh_bess, dua_laju

pytestmark = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")


def _opt(**kw):
    from nusagrid.engine.opf import OpfOptions

    kw.setdefault("mode", "dc")
    kw.setdefault("cond", "period")
    kw.setdefault("pf", PowerFlowOptions(availability=dict(FULL)))
    return OpfOptions(**kw)


def _period(net, year=YEAR, cancel=None, progress=None, **kw):
    from nusagrid.engine.opf_period import run_opf_period

    return run_opf_period(net, year, _opt(**kw), cancel=cancel, progress=progress)


def _rules(res):
    return [i.rule for i in res.issues]


def _spy_windows(monkeypatch):
    """Catat (t0, t1, bess_on, final_soc) setiap panggilan solve_window."""
    import nusagrid.engine.opf_period as op

    real, calls = op.solve_window, []

    def spy(inp, island, t0, t1, soc_start, p_prev, final_soc, bess_on, cancel=None, seed=None):
        calls.append((t0, t1, bess_on, final_soc))
        return real(inp, island, t0, t1, soc_start, p_prev, final_soc, bess_on, cancel, seed)

    monkeypatch.setattr(op, "solve_window", spy)
    return calls


# ------------------------------------------------------------------ jendela
def test_jendela_dekat_lp_penuh():
    """§6.1/§8: 336 jam berjendela (168 + 24) pada model contoh dengan 2 BESS, dibandingkan dengan satu LP penuh 336
    jam: tidak lebih murah (LP penuh optimum) dan paling banyak 1 % lebih mahal."""
    from nusagrid.engine.opf_period import build_inputs, solve_window

    net, y = contoh_bess()
    opt = _opt(start=0, hours=336, pf=PowerFlowOptions())
    from nusagrid.engine.opf_period import run_opf_period

    res = run_opf_period(net, y, opt)
    assert res.status == "optimal", [i.det for i in res.issues]
    assert res.hours == 336 and res.bus_lmp is None  # LMP penuh hanya untuk <= 168 jam
    assert {"B-A", "B-B"} <= set(res.bess_ids)
    assert float(res.discharge_mwh) > 1.0  # BESS bekerja
    inp = build_inputs(net, y, opt)
    full = 0.0
    for pi in inp.islands:
        w = solve_window(inp, pi, 0, 336, None, None, True, True)
        assert w.status == 0
        c0, c1, c2 = pi.costs[:, 0], pi.costs[:, 1], pi.costs[:, 2]
        full += float((c0[None, :] + c1[None, :] * w.p + c2[None, :] * w.p ** 2).sum())
        full += float(sum((w.dis[:, i] * b.wear).sum() for i, b in enumerate(pi.bess)))
        assert float(w.shed.sum() + w.spill.sum()) <= 1e-6
    assert res.cost >= full * (1 - 1e-6)
    assert res.cost <= full * 1.01
    k = [res.bess_ids.index(b) for b in ("B-A", "B-B")]
    assert np.all(res.soc[-1, k] >= 0.5 - 1e-7)  # SOC akhir periode >= soc0
    assert any("jendela" in a.lower() for a in res.assumptions)
    assert "OPF13" not in _rules(res)


def test_jendela_serah_terima(monkeypatch):
    """§13.3: jendela berikutnya mulai dari SOC dan P jam ke-168; ketetapan T3-a: SOC di ujung setiap jendela (termasuk
    pandangan ke depan) >= soc0."""
    calls = _spy_windows(monkeypatch)
    net, y = bus1_arbitrase()
    res = _period(net, y, start=0, hours=400)
    assert res.status == "optimal"
    main = [c for c in calls if c[2]]
    assert [(t0, t1) for t0, t1, _b, _f in main] == [(0, 192), (168, 360), (336, 400)]
    assert [f for *_x, f in main] == [True, True, True]
    assert res.soc[-1, 0] >= 0.5 - 1e-7
    # SOC jam-jam berurutan mengikuti rumus ts_storage melewati batas jendela (tanpa loncatan)
    pb, soc = res.hour_bess, res.soc[:, 0]
    prev = np.r_[0.5, soc[:-1]]
    step = np.where(pb > 0, -pb / (0.9 * 40.0), -pb * 0.9 / 40.0)
    assert np.allclose(soc, prev + step, atol=1e-6)
    # arbitrase harian berulang: biaya per hari sama (kecuali hari terakhir yang terpotong)
    assert "OPF13" not in _rules(res)


# ------------------------------------------------------------------ nilai BESS
def test_nilai_bess_arbitrase():
    net, y = bus1_arbitrase()
    res = _period(net, y, start=0, hours=24)
    assert res.status == "optimal"
    no_bess = 12 * 40 * 10 + 12 * (50 * 10 + 30 * 100)  # 46.800
    with_bess = no_bess + 10 * (20.0 / 0.9) - 100 * (20.0 * 0.9)  # 45.222,22 (test_arbitrase_tangan)
    assert res.cost == pytest.approx(with_bess, rel=1e-6)
    assert res.cost_nobess == pytest.approx(no_bess, rel=1e-6)
    assert res.value == pytest.approx(no_bess - with_bess, rel=1e-6)
    assert res.value_voll is False
    assert res.hour_cost_nobess is not None and res.hour_cost_nobess.shape == (24,)
    assert float(res.hour_cost_nobess.sum()) == pytest.approx(no_bess, rel=1e-9)
    assert res.unserved_avoided_mwh == pytest.approx(0.0, abs=1e-6)
    assert "OPF13" not in _rules(res)


def test_nilai_bess_voll():
    """§13.1: tanpa BESS 10 MWh dilepas pada jam 12; dengan BESS terlayani. Nilai termasuk VOLL, tanpa OPF13."""
    net, y = bus1_voll()
    res = _period(net, y, start=0, hours=24)
    assert res.status == "optimal", [i.det for i in res.issues]
    assert res.unserved_mwh == pytest.approx(0.0, abs=1e-6)
    no_bess = 23 * 30 * 10 + 50 * 10 + 1000.0 * 10  # pembangkitan + VOLL x 10 MWh dilepas
    with_bess = 23 * 30 * 10 + 50 * 10 + 10 * (10.0 / 0.81)  # isi ulang 10 / 0,81 MWh dengan biaya 10
    assert res.cost == pytest.approx(with_bess, rel=1e-6)
    assert res.cost_nobess == pytest.approx(23 * 30 * 10 + 50 * 10, rel=1e-6)  # biaya tanpa VOLL
    assert res.value == pytest.approx(no_bess - with_bess, rel=1e-6)
    assert res.value_voll is True
    assert res.unserved_avoided_mwh == pytest.approx(10.0, rel=1e-6)
    assert "OPF13" not in _rules(res) and "OPF12" not in _rules(res)


def test_nilai_bess_negatif_opf13(monkeypatch):
    """§13.1: nilai negatif tanpa kelonggaran pada kedua hitungan memberi OPF13."""
    import nusagrid.engine.opf_period as op

    real = op.solve_window

    def costly(inp, island, t0, t1, soc_start, p_prev, final_soc, bess_on, cancel=None, seed=None):
        w = real(inp, island, t0, t1, soc_start, p_prev, final_soc, bess_on, cancel, seed)
        if not bess_on:  # pembanding dibuat lebih murah daripada kenyataan: GX ditiadakan, GM menanggung semua
            w.p[:, 0] += w.p[:, 1]
            w.p[:, 1] = 0.0
        return w

    monkeypatch.setattr(op, "solve_window", costly)
    net, y = bus1_arbitrase()
    res = _period(net, y, start=0, hours=24)
    assert res.value < 0 and res.value_voll is False
    assert any(i.rule == "OPF13" and "nilai bess" in i.det.lower() for i in res.issues)


def test_tanpa_bess_tanpa_pembanding(monkeypatch):
    """Review Focus 1: model tanpa BESS: pembanding dilewati, nilai None, tanpa OPF13."""
    calls = _spy_windows(monkeypatch)
    net, y = dua_laju(ramp=100.0)
    res = _period(net, y, start=0, hours=24)
    assert res.status == "optimal"
    assert res.bess_ids == []
    assert res.value is None and res.cost_nobess is None and res.hour_cost_nobess is None
    assert res.unserved_avoided_mwh is None and res.value_voll is False
    assert "OPF13" not in _rules(res)
    assert all(b for _t0, _t1, b, _f in calls) and len(calls) == 1


def test_periode_dipotong_akhir_tahun():
    """Review Focus 3: mulai 28 Desember selama 7 hari: dipotong di jam 8.759 (4 hari), hours = jam nyata."""
    net, y = bus1_arbitrase()
    start = hour_index(YEAR, 12, 28)
    res = _period(net, y, start=start, hours=168)
    assert res.hours == HOURS - start == 96
    assert res.start == start
    assert res.hour_cost.shape == (96,) and res.soc.shape == (96, 1) and res.hour_status.shape == (96,)
    assert res.hour_cost_nobess.shape == (96,)
    assert res.status == "optimal"
    assert any("dipotong" in a and "168" in a and "96" in a for a in res.assumptions)
    full = _period(net, y, start=start, hours=96)
    assert not any("dipotong" in a for a in full.assumptions)


def test_kemajuan_per_jendela(monkeypatch):
    calls = _spy_windows(monkeypatch)
    seen = []
    net, y = bus1_arbitrase()
    res = _period(net, y, start=0, hours=400, progress=lambda d, n: seen.append((d, n)))
    assert seen == [(1, 3), (2, 3), (3, 3)]
    assert res.cost_nobess is not None  # pembanding ikut dalam langkah kemajuan yang sama
    assert sum(1 for c in calls if not c[2]) == 3 and sum(1 for c in calls if c[2]) == 3


def test_batal_antar_jendela(monkeypatch):
    calls = _spy_windows(monkeypatch)
    flag = []
    net, y = bus1_arbitrase()
    res = _period(net, y, start=0, hours=400, cancel=lambda: bool(flag), progress=lambda d, n: flag.append(d))
    assert res is None
    assert flag == [1]
    assert max(t0 for t0, *_x in calls) == 0  # jendela kedua tidak dimulai


def test_soc_akhir_dapat_dicapai():
    """Jendela terakhir pendek sesudah serah terima SOC rendah: batas SOC akhir >= soc0 diturunkan ke SOC yang dapat
    dicapai (isi penuh 2 jam: 0 + 2 x 10 x 0,9 / 40 = 0,45), bukan LP tidak layak."""
    from nusagrid.engine.opf_period import build_inputs, solve_window

    net, y = bus1_arbitrase()
    inp = build_inputs(net, y, _opt(start=0, hours=24))
    w = solve_window(inp, 0, 0, 2, np.array([0.0]), None, True, True)
    assert w.status == 0
    assert w.soc[-1, 0] == pytest.approx(0.45, abs=1e-7)
    assert float(w.shed.sum() + w.spill.sum()) <= 1e-6
    w = solve_window(inp, 0, 0, 24, np.array([0.0]), None, True, True)  # cukup waktu: soc0 tercapai
    assert w.soc[-1, 0] >= 0.5 - 1e-7


# ------------------------------------------------------------------ kolom kelonggaran bertahap (kinerja)
def _both(monkeypatch, fn):
    """Hasil `fn()` dengan semua kolom kelonggaran sejak awal (pulau kecil, bawaan) dan dengan kolom bertahap
    (LAZY_SLACK_BUSES = 0)."""
    import nusagrid.engine.opf_period as op

    full = fn()
    monkeypatch.setattr(op, "LAZY_SLACK_BUSES", 0)
    lazy = fn()
    monkeypatch.undo()
    return full, lazy


@pytest.mark.parametrize("case", ["contoh_bess", "voll", "laju_nol", "pmin", "macet"])
def test_kelonggaran_bertahap_sama(monkeypatch, case):
    """Kolom kelonggaran per bus bertahap memberi biaya, kelonggaran, dan status yang sama dengan semua kolom (LP
    tidak layak tanpa kolom: semua kolom; optimum: harga bayangan)."""
    from opf_ref import contoh_opf

    if case == "contoh_bess":
        net, y = contoh_bess()
        kw = dict(start=0, hours=48, pf=PowerFlowOptions())
    elif case == "voll":
        net, y = bus1_voll()
        kw = dict(start=0, hours=24)
    elif case == "laju_nol":
        net, y = dua_laju(ramp=0.0)
        kw = dict(start=0, hours=24)
    elif case == "pmin":
        net, y = dua_laju(ramp=100.0, pmin=50.0)
        kw = dict(start=0, hours=24)
    else:  # L-04 5 MVA: beban di belakangnya sebagian dilepas (kemacetan; tanpa kolom kelonggaran LP tidak layak)
        net, y = contoh_opf(), YEAR
        next(x for x in net.lines if x.id == "L-04").rate = 5.0
        kw = dict(start=0, hours=24, pf=PowerFlowOptions())
    full, lazy = _both(monkeypatch, lambda: _period(net, y, **kw))
    assert lazy.status == full.status
    assert list(lazy.hour_status) == list(full.hour_status)
    assert lazy.unserved_mwh == pytest.approx(full.unserved_mwh, abs=1e-6)
    assert lazy.spill_mwh == pytest.approx(full.spill_mwh, abs=1e-6)
    for a, b in ((lazy.cost, full.cost), (lazy.cost_nobess, full.cost_nobess), (lazy.value, full.value)):
        assert (a is None) == (b is None)
        if a is not None:
            assert a == pytest.approx(b, rel=1e-7, abs=1e-6)
    assert sorted(_rules(lazy)) == sorted(_rules(full))
    if case == "macet":
        assert full.unserved_mwh > 100.0 and full.status == "check"


def test_kelonggaran_bertahap_harga_bayangan(monkeypatch):
    """VOLL di bawah biaya GX (50 < 100): LP tanpa kolom kelonggaran layak (GX melayani puncak), tetapi biaya tereduksi
    kolom dilepas negatif (VOLL - LMP 100), jadi kolom itu ditambahkan dan beban puncak di atas GM dilepas."""
    import nusagrid.engine.opf_period as op

    net, y = bus1_arbitrase()
    inp = op.build_inputs(net, y, _opt(start=0, hours=24))
    inp.islands[0].voll = 50.0
    full = op.solve_window(inp, 0, 0, 24, None, None, True, False)
    monkeypatch.setattr(op, "LAZY_SLACK_BUSES", 0)
    lazy = op.solve_window(inp, 0, 0, 24, None, None, True, False)
    assert full.shed.sum() == pytest.approx(12 * 30.0, rel=1e-9)
    assert lazy.shed.sum() == pytest.approx(full.shed.sum(), rel=1e-9)
    assert np.allclose(lazy.p, full.p, atol=1e-7)
    assert np.allclose(lazy.lmp, full.lmp, atol=1e-7)


def test_aliran_pemeriksaan_ulang_sekaligus():
    """Pemeriksaan ulang termal: aliran DC semua jam sekaligus sama dengan `opf._dc_flows` jam demi jam, dan
    pelanggaran tetap ditemukan."""
    from nusagrid.engine.opf import _dc_flows
    from nusagrid.engine.opf_period import _dc_flows_hours, _recheck, build_inputs, solve_window
    from opf_ref import contoh_opf

    net = contoh_opf()
    next(x for x in net.lines if x.id == "L-01").rate = 100.0
    inp = build_inputs(net, YEAR, _opt(start=0, hours=24, pf=PowerFlowOptions()))
    pi = max(inp.islands, key=lambda x: len(x.bus_ids))
    rng = np.random.default_rng(3)
    hours = np.array([0, 5, 17, 23])
    inj = rng.normal(0.0, 30.0, (len(hours), len(pi.bus_ids)))
    got = _dc_flows_hours(pi, 0, hours, inj)
    for r, h in enumerate(hours):
        assert np.allclose(got[r], _dc_flows(pi.hour_plans[h][0].case, inj[r]), atol=1e-9)
    w = solve_window(inp, pi, 0, 24, None, None, True, True)
    assert _recheck(pi, w, 0, 24, None, None, w.ramp_relaxed) == []
    k = int(np.flatnonzero(np.isfinite(pi.lim))[0])
    lim = pi.lim.copy()
    pi.lim = np.where(np.arange(len(lim)) == k, 1e-3, lim)  # batas hampir nol: cabang itu melanggar
    try:
        bad = _recheck(pi, w, 0, 24, None, None, w.ramp_relaxed)
    finally:
        pi.lim = lim
    assert any(b.startswith("aliran") for b in bad)


def test_benih_kendala_cabang_sama():
    """Benih kendala cabang (jendela sebelumnya) tidak mengubah optimum: biaya, P, dan LMP sama dengan tanpa benih,
    dan `flow_set` memuat benihnya."""
    from nusagrid.engine.opf_period import build_inputs, solve_window
    from opf_ref import contoh_opf

    net = contoh_opf()
    next(x for x in net.lines if x.id == "L-01").rate = 100.0
    inp = build_inputs(net, YEAR, _opt(start=0, hours=48, pf=PowerFlowOptions()))
    pi = max(inp.islands, key=lambda x: len(x.bus_ids))
    a = solve_window(inp, pi, 0, 24, None, None, False, True)
    assert a.flow_set is not None and a.flow_set.any()  # L-01 mengikat
    b = solve_window(inp, pi, 24, 48, a.soc[-1], a.p[-1], True, True)
    seeded = solve_window(inp, pi, 24, 48, a.soc[-1], a.p[-1], True, True, seed=a.flow_set)
    all_rows = solve_window(inp, pi, 24, 48, a.soc[-1], a.p[-1], True, True, seed=np.ones_like(a.flow_set))
    for w in (seeded, all_rows):
        assert w.status == 0
        cost = lambda x: float((pi.costs[None, :, 1] * x.p).sum())  # noqa: E731  biaya linear
        assert cost(w) == pytest.approx(cost(b), rel=1e-9)
        assert np.allclose(w.lmp, b.lmp, atol=1e-6)
        assert np.all(w.flow_set >= a.flow_set if w is seeded else w.flow_set)


def test_nilai_bess_biaya_sama_tidak_negatif():
    """Ketetapan T3-a: semua pembangkit berbiaya sama, jadi BESS tidak bernilai. Tanpa SOC >= soc0 di ujung setiap
    jendela, jendela tengah menghabiskan BESS dan jendela terakhir membayar rugi efisiensi untuk mengisinya kembali
    (nilai negatif, OPF13). Dengan ketetapan itu nilai BESS >= 0 (dalam toleransi) dan tanpa OPF13."""
    from opf_period_ref import bus1, gen
    from nusagrid.core.model import Gen

    gens = [gen("G1", "gas", 60.0, 10.0, ramp=100.0), gen("G2", "gas", 60.0, 10.0, ramp=100.0),
            Gen("B1", "BESS B1", "bess", 10.0, 2000, None, "a", c0=0.0, c1=0.0, c2=0.0, e_mwh=40.0, eff=0.81,
                soc0=0.5, soc_min=0.0, soc_max=1.0)]
    net = bus1(gens, [0.5] * 12 + [1.0] * 12, 80.0)
    res = _period(net, YEAR, start=0, hours=400)
    assert res.status == "optimal", [i.det for i in res.issues]
    assert res.value >= -1e-6 * res.cost_nobess
    assert "OPF13" not in _rules(res)


def test_kelonggaran_bertahap_status_lain(monkeypatch):
    """Tinjauan minor 1: LP terbatas yang berakhir bukan optimal dengan status selain 2 (mis. 4, tidak layak atau tak
    terbatas) juga beralih ke semua kolom kelonggaran, bukan menggagalkan jendela."""
    import scipy.optimize as so

    import nusagrid.engine.opf_period as op

    net, y = bus1_voll()
    inp = op.build_inputs(net, y, _opt(start=0, hours=24))
    ref = op.solve_window(inp, 0, 0, 24, None, None, True, False)
    monkeypatch.setattr(op, "LAZY_SLACK_BUSES", 0)
    real, calls = so.linprog, []

    def fake(*a, **k):
        calls.append(1)
        r = real(*a, **k)
        if len(calls) == 1:
            r.status, r.x = 4, None
        return r

    monkeypatch.setattr(so, "linprog", fake)
    w = op.solve_window(inp, 0, 0, 24, None, None, True, False)
    assert w.status == 0 and len(calls) >= 2
    assert w.shed.sum() == pytest.approx(ref.shed.sum(), rel=1e-9) == pytest.approx(10.0, rel=1e-9)


def test_pembanding_dimatikan():
    """"Bandingkan tanpa BESS" mati: pembanding tidak dihitung, nilai None, tanpa OPF13 dari nilai, satu asumsi."""
    net, y = bus1_arbitrase()
    res = _period(net, y, start=0, hours=24, compare=False)
    assert res.status == "optimal", [i.det for i in res.issues]
    assert res.value is None and res.cost_nobess is None and res.hour_cost_nobess is None
    assert res.discharge_mwh > 1.0 and "OPF13" not in _rules(res)
    assert sum("Pembanding tanpa BESS dimatikan" in a for a in res.assumptions) == 1
    assert res.options["compare"] is False


def test_nilai_bess_voll_dari_kelonggaran():
    """`value_voll` mengikuti kelonggaran hitungan dengan BESS, bukan status jam: jam berkelonggaran yang ditandai
    "failed" (jam AC gagal pulau lain) tetap membuat nilai BESS termasuk VOLL."""
    from types import SimpleNamespace

    from nusagrid.engine.opf_period import OpfPeriodResult, _compare

    T = 3

    def track(shed):
        shed = np.asarray(shed, dtype=float)
        return SimpleNamespace(status=0, shed=shed, spill=np.zeros(T), hour_cost=lambda: np.full(T, 10.0),
                               slack_mwh=lambda: float(shed.sum()))

    tr, tn = track([0.0, 2.0, 0.0]), track([0.0, 2.0, 0.0])
    tn.shed = np.zeros(T)
    tn.slack_mwh = lambda: 0.0
    inp = SimpleNamespace(hours=T, islands=[SimpleNamespace(voll=1000.0, ref="B1", names="B1")])
    res = OpfPeriodResult("failed", "ac", YEAR, 0, T, "uji")
    res.cost, res.unserved_mwh, res.infeasible_hours = 30.0, 2.0, 0  # jam itu ditandai "failed", bukan "infeasible"
    _compare(res, inp, [(tr, tn)], 2000.0, [], ac_failed=True)
    assert res.value_voll is True
    assert any("termasuk VOLL" in a for a in res.assumptions)

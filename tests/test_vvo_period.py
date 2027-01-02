"""VVO tahap 2, Task 3: VVO periode lewat kait per jam `run_time_series(hour_hook=...)` (`engine/vvo_period.py`)."""
import dataclasses
import math

import numpy as np
import pytest

from nusagrid.core.profiles import Profile
from nusagrid.engine import vvo, vvo_period
from nusagrid.engine.convert import recorded_tap
from nusagrid.engine.schema import PowerFlowOptions
from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series
from vvo_ref import YEAR, contoh_vvo

START = 24 * 10  # 11 Januari, hari kerja


def _period(**kw) -> vvo.VvoOptions:
    return vvo.VvoOptions(scope="period", start=kw.pop("start", START), hours=kw.pop("hours", 24), **kw)


def _flat(net):
    """Semua profil beban dan PLTS/PLTB bernilai 1 setiap jam."""
    one = (tuple([1.0] * 24), tuple([1.0] * 24))
    net.profiles = {"datar-b": Profile("datar-b", "Datar", "beban", day=one),
                    "datar-g": Profile("datar-g", "Datar", "pembangkit", day=one)}
    net.load_prof = "datar-b"
    for ld in net.loads:
        ld.prof = None
    for g in net.gens:
        if g.tp in ("solar", "wind"):
            g.prof = "datar-g"
    return net


def test_kait_bawaan_tidak_mengubah():
    net = contoh_vvo()
    topt = TimeSeriesOptions(start=START, hours=24, pf=PowerFlowOptions(crosscheck=False))
    a = run_time_series(net, YEAR, topt)
    calls = []
    b = run_time_series(net, YEAR, topt, hour_hook=lambda pr, r, f: calls.append(r))
    assert calls and sorted(set(calls)) == list(range(24))
    for name in ("vm", "loss_mw", "ctrl_pos", "loading", "gen_p"):
        assert np.array_equal(getattr(a, name), getattr(b, name), equal_nan=True), name
    assert a.ctrl_ops == b.ctrl_ops


def test_24jam_rugi_tidak_naik():
    net = contoh_vvo()
    res = vvo_period.run_vvo_period(net, YEAR, _period())
    assert res is not None and res.scope == "period" and res.levers == []
    per = res.period
    assert isinstance(per, vvo_period.VvoPeriod)
    assert (per.start, per.hours) == (START, 24)
    assert per.loss_base.shape == per.loss_vvo.shape == (24,)
    assert per.loss_vvo.sum() <= per.loss_base.sum() + 1e-9
    assert per.loss_vvo.sum() < per.loss_base.sum()  # ada penghematan nyata
    assert per.viol_h_vvo <= per.viol_h_base
    assert res.loss_before == pytest.approx(float(np.nansum(per.loss_base)))
    assert res.loss_after == pytest.approx(float(np.nansum(per.loss_vvo)))
    assert per.failed_hours == [] and 0 <= per.fallback_hours <= 24
    # "tanpa VVO" = deret waktu biasa pada periode yang sama
    ts = run_time_series(net, YEAR, TimeSeriesOptions(start=START, hours=24))
    assert np.allclose(per.loss_base, ts.loss_mw, atol=1e-9)
    # kait VVO yang sebenarnya tidak mengubah deret waktu: sama bit demi bit dengan jalan tanpa kait (cek silang mati)
    plain = run_time_series(net, YEAR, TimeSeriesOptions(start=START, hours=24, pf=PowerFlowOptions(crosscheck=False)))
    assert np.array_equal(per.loss_base, plain.loss_mw)
    tap_base = sum(v for k, v in ts.ctrl_ops.items() if k.startswith("trafo:"))
    cap_base = sum(v for k, v in ts.ctrl_ops.items() if k.startswith("cap:"))
    assert (per.tap_ops_base, per.cap_ops_base) == (round(tap_base), round(cap_base))
    assert set(per.lever_ops) == set(ts.ctrl_keys)
    for key, (ops, common) in per.lever_ops.items():
        col = per.ctrl_keys.index(key)
        assert ops >= 0 and common in set(per.ctrl_pos[:, col].tolist())
    assert per.tap_ops_vvo == sum(o for k, (o, _) in per.lever_ops.items() if k.startswith("trafo:"))
    assert per.cap_ops_vvo == sum(o for k, (o, _) in per.lever_ops.items() if k.startswith("cap:"))
    assert res.status in ("ok", "check") and res.n_pf > 0
    # dispatch lewat run_vvo memberi hasil yang sama
    again = vvo.run_vvo(net, YEAR, _period())
    assert again.period is not None and np.array_equal(again.period.loss_vvo, per.loss_vvo)
    # opsi periode ikut menentukan hasil masih berlaku
    assert vvo.vvo_is_current(res, net, YEAR, _period())
    assert not vvo.vvo_is_current(res, net, YEAR, _period(start=START + 24))
    assert not vvo.vvo_is_current(res, net, YEAR, _period(hours=168))


def test_operasi_tap_dihitung(monkeypatch):
    net = contoh_vvo()
    seen: list = []
    real = vvo_period._island_hour

    def spy(run, pr, r, f):
        out = real(run, pr, r, f)
        seen.append((r, dict(out)))
        return out

    monkeypatch.setattr(vvo_period, "_island_hour", spy)
    res = vvo_period.run_vvo_period(net, YEAR, _period())
    per = res.period
    prev = {f"trafo:{t.id}": recorded_tap(t) for t in net.trafos}
    tap_ops = 0.0
    for r, pos in sorted(seen, key=lambda x: x[0]):
        for k, p in pos.items():
            if k in prev:
                tap_ops += abs(p - prev[k])
                prev[k] = p
    assert seen and per.tap_ops_vvo == round(tap_ops)
    assert any(k.startswith("trafo:") for _, pos in seen for k in pos)


def test_ambang_cegah_naik_turun():
    net = _flat(contoh_vvo())
    res = vvo_period.run_vvo_period(net, YEAR, _period())
    per = res.period
    taps = [j for j, k in enumerate(per.ctrl_keys) if k.startswith("trafo:")]
    assert taps
    after_first = np.abs(np.diff(per.ctrl_pos[:, taps], axis=0)).sum()
    assert after_first == 0
    assert per.loss_vvo.sum() <= per.loss_base.sum() + 1e-9


def test_kemajuan_dan_batal():
    net = contoh_vvo()
    seen = []
    res = vvo_period.run_vvo_period(net, YEAR, _period(hours=6), progress=lambda a, b: seen.append((a, b)))
    assert res is not None and seen == [(i + 1, 6) for i in range(6)]
    seen.clear()
    res = vvo_period.run_vvo_period(net, YEAR, _period(hours=6), cancel=lambda: len(seen) >= 3,
                                    progress=lambda a, b: seen.append((a, b)))
    assert res is None and len(seen) == 3


def test_jam_lebih_buruk_pakai_jam_biasa(monkeypatch):
    """Bila hasil VVO satu jam lebih buruk dari jam deret waktu biasa, keadaan jam biasa yang dipakai."""
    real = vvo_period.search_island

    def worse(ctx, levers, opt, threshold_mw=0.0, cancel=None, v0=None, **kw):
        out = real(ctx, levers, opt, threshold_mw, cancel, v0=v0, **kw)
        bad = dataclasses.replace(out.after, loss_mw=out.after.loss_mw + 1.0, obj=out.after.obj + 1.0)
        return dataclasses.replace(out, after=bad)

    monkeypatch.setattr(vvo_period, "search_island", worse)
    res = vvo_period.run_vvo_period(contoh_vvo(), YEAR, _period(hours=4))
    per = res.period
    assert per.fallback_hours == 4
    assert np.array_equal(per.loss_vvo, per.loss_base)
    assert per.tap_ops_vvo == per.tap_ops_base and per.cap_ops_vvo == per.cap_ops_base


def test_tidak_konvergen_vvo04(monkeypatch):
    """Posisi awal VVO (posisi akhir jam sebelumnya) tidak konvergen pada jam itu: jam itu dicatat VVO04 dan memakai
    keadaan jam deret waktu biasa (satu-satunya keadaan jam itu yang konvergen)."""
    real = vvo_period.search_island
    calls = []
    keys: set = set()

    def diverge(ctx, levers, opt, threshold_mw=0.0, cancel=None, v0=None, **kw):
        out = real(ctx, levers, opt, threshold_mw, cancel, v0=v0, **kw)
        calls.append(ctx.isl.index)
        if calls.count(ctx.isl.index) == 2 and ctx.isl.index == calls[0]:  # jam kedua pulau pertama
            keys.update(f"trafo:{c.trafo.id}" for c in ctx.isl.controls.taps)
            keys.update(f"cap:{c.cap.id}" for c in ctx.isl.controls.shunts)
            bad = dataclasses.replace(out.before, converged=False, loss_mw=np.inf, viol=np.inf, obj=np.inf)
            return dataclasses.replace(out, before=bad, after=bad, pos={lv.key: lv.start for lv in levers})
        return out

    monkeypatch.setattr(vvo_period, "search_island", diverge)
    res = vvo_period.run_vvo_period(contoh_vvo(), YEAR, _period(hours=3))
    per = res.period
    assert per.failed_hours == [START + 1]
    assert "VVO04" in [i.rule for i in res.issues]
    assert np.isfinite(per.loss_vvo).all()
    assert per.loss_vvo[1] == per.loss_base[1]  # jam itu memakai keadaan jam biasa
    ts = run_time_series(contoh_vvo(), YEAR, TimeSeriesOptions(start=START, hours=3))
    assert keys
    for k in keys:  # posisi OLTC/shunt pulau itu pada jam itu = posisi jam biasa
        assert per.ctrl_pos[1, per.ctrl_keys.index(k)] == ts.ctrl_pos[1, ts.ctrl_keys.index(k)]


def _first_ctrl_island(opt):
    from nusagrid.engine.convert import build_plan

    net = contoh_vvo()
    plan = build_plan(net, YEAR, opt.pf, run_controls=frozenset({"tap_control", "shunt_control"}))
    cnet = plan.topo.net if plan.topo is not None else net
    isl = next(i for i in plan.islands if i.status == "ready" and i.controls.taps)
    ctx = vvo.island_ctx(isl, cnet, plan, opt)
    levers, _ = vvo.island_levers(isl, opt, np.array([s.p for s in isl.gens]), {})
    return isl, ctx, levers


def test_mode_periode_tanpa_start_datar_akhir(monkeypatch):
    """Mode periode (Ketetapan T3-a): tanpa start datar akhir, setiap langkah yang diterima memperbaiki lebih dari
    ambang, dan "sesudah" = keadaan terbaik terverifikasi Newton penuh. Satu jam tetap memakai start datar akhir."""
    opt = vvo.VvoOptions(scope="period")
    _isl, ctx, levers = _first_ctrl_island(opt)
    real = vvo.evaluate
    calls = []

    def spy(ctx_, levers_, pos, objective="loss", v0=None, limited0=None):
        out = real(ctx_, levers_, pos, objective, v0, limited0)
        calls.append((v0 is None, dict(pos), out[0]))
        return out

    monkeypatch.setattr(vvo, "evaluate", spy)
    thr = 1e-3
    out = vvo.search_island(ctx, levers, opt, thr, period=True)
    start = {lv.key: lv.start for lv in levers}
    assert out.pos != start and out.n_pf == len(calls)
    assert [flat for flat, _, _ in calls] == [True] + [False] * (len(calls) - 1)  # hanya "sebelum" dari start datar
    last = [ev for _, pos, ev in calls if pos == out.pos][-1]
    assert out.after is last and out.after.converged
    assert out.before.loss_mw - out.after.loss_mw > thr
    # tiap langkah yang diterima lebih baik dari terbaik sebelumnya lebih dari ambang
    best = calls[0][2]
    for _, _, ev in calls[1:]:
        if vvo.better(ev, best, thr):
            assert best.loss_mw - ev.loss_mw > thr or ev.viol < best.viol
            best = ev
    assert best is out.after
    calls.clear()
    hour = vvo.search_island(ctx, levers, vvo.VvoOptions(), 0.0)
    assert calls[-1][0] and calls[-1][1] == hour.pos  # satu jam: cek akhir start datar


def test_mode_periode_pakai_sebelum_yang_ada():
    """M9: "sebelum" yang sudah dinilai (keadaan jam biasa) tidak dihitung ulang."""
    opt = vvo.VvoOptions(scope="period")
    _isl, ctx, levers = _first_ctrl_island(opt)
    pre = vvo.evaluate(ctx, levers, {}, "loss")
    a = vvo.search_island(ctx, levers, opt, 1e-3, period=True)
    b = vvo.search_island(ctx, levers, opt, 1e-3, period=True, pre=pre)
    assert b.before is pre[0] and b.n_pf == a.n_pf - 1 and b.pos == a.pos


def test_rencana_tuas_sama_island_levers():
    """I1: rencana tuas per pulau + pelengkap per jam = `island_levers`."""
    from nusagrid.engine.convert import build_plan

    net = contoh_vvo()
    for opt in (vvo.VvoOptions(), vvo.VvoOptions(scope="period", grid_v=True, taps=False)):
        plan = build_plan(net, YEAR, opt.pf, run_controls=frozenset({"tap_control", "shunt_control"}))
        for isl in (i for i in plan.islands if i.status == "ready"):
            lp = vvo.lever_plan(isl, opt)
            for scale in (1.0, 0.0, 0.5):
                p = np.array([s.p * scale for s in isl.gens])
                start = {"trafo:T-01": 2.0}
                assert vvo.hour_levers(lp, opt, p, start) == vvo.island_levers(isl, opt, p, start)
            assert all(lv.start == lv0.start for lv, lv0 in zip(vvo.hour_levers(lp, opt, p, {})[0], lp.fixed))


@pytest.mark.parametrize("enforce_q", [False, True])
def test_newton_padat_sama_native(enforce_q):
    """Newton padat lokal VVO = `native.solve_newton` dalam 1e-9 pu pada pulau `contoh_vvo`, dengan dan tanpa batas Q,
    dari start datar dan awal hangat, juga pada posisi tuas yang digeser."""
    from nusagrid.engine.convert import build_plan
    from nusagrid.engine.native import solve_newton

    net = contoh_vvo()
    opt = vvo.VvoOptions()
    plan = build_plan(net, YEAR, opt.pf, run_controls=frozenset({"tap_control", "shunt_control"}))
    cnet = plan.topo.net if plan.topo is not None else net
    n = 0
    for isl in (i for i in plan.islands if i.status == "ready"):
        ctx = vvo.island_ctx(isl, cnet, plan, opt)
        levers, _ = vvo.island_levers(isl, opt, np.array([s.p for s in isl.gens]), {})
        moved = {lv.key: lv.hi for lv in levers}
        for pos in ({}, moved):
            case, _ = vvo.state_case(ctx, levers, pos)
            assert case.n <= vvo.DENSE_MAX
            ref = solve_newton(case, 1e-8, 30, enforce_q=enforce_q)
            for v0 in (None, ref.v * 1.01):
                got = vvo.dense_solve_newton(case, 1e-8, 30, v0=v0, enforce_q=enforce_q)
                ref2 = solve_newton(case, 1e-8, 30, v0=v0, enforce_q=enforce_q)
                assert got.converged == ref2.converged
                if ref2.converged:
                    assert np.max(np.abs(got.v - ref2.v)) < 1e-9
                    assert got.limited == ref2.limited
                    n += 1
    assert n >= 6


@pytest.mark.parametrize("objective", vvo.OBJECTIVES)
def test_kepekaan_padat_sama_jarang(monkeypatch, objective):
    """Kepekaan (`_Sens`) padat pada pulau kecil = jalur matriks jarang, dengan pelanggaran aktif."""
    opt = vvo.VvoOptions(v_min=0.99, v_max=1.01, objective=objective)
    _isl, ctx, levers = _first_ctrl_island(opt)
    ev, case, sol = vvo.evaluate(ctx, levers, {}, objective)
    assert ev.viol > 0
    got = []
    for dense_max in (vvo.DENSE_MAX, 0):
        monkeypatch.setattr(vvo, "DENSE_MAX", dense_max)
        sens = vvo._Sens(ctx, case, sol, ev, objective)
        assert sens.dense == (dense_max > 0)
        got.append([sens.estimate(lv, lv.start, lv.start + lv.step) for lv in levers])
    assert np.allclose(np.array(got[0]), np.array(got[1]), rtol=1e-9, atol=1e-12)


def _optimum(opt, thr):
    """Tuas `_first_ctrl_island` dengan posisi awal = hasil pencarian periode (semua calon berikutnya ditolak)."""
    _isl, ctx, levers = _first_ctrl_island(opt)
    out = vvo.search_island(ctx, levers, opt, thr, period=True)
    return ctx, [dataclasses.replace(lv, start=out.pos[lv.key]) for lv in levers]


def test_memo_penolakan():
    """T6-a (1): jam dengan posisi awal yang sama dengan jam penolakan dan taksiran perbaikan <= MEMO_GAIN x
    taksiran jam itu tidak mencoba calon; taksiran yang jauh lebih besar, atau pelanggaran, dicari penuh."""
    opt = vvo.VvoOptions(scope="period")
    ctx, levers = _optimum(opt, 1e-3)
    pre = vvo.evaluate(ctx, levers, {}, "loss")
    full = vvo.search_island(ctx, levers, opt, 1e-3, period=True, pre=pre)
    start = {lv.key: lv.start for lv in levers}
    assert full.tried > 0 and full.pos == start and full.gain0 > 0 and not full.skipped  # semua ditolak
    memo = vvo.search_island(ctx, levers, opt, 1e-3, period=True, pre=pre, memo_gain=full.gain0)
    assert memo.skipped and memo.tried == 0 and memo.n_pf == 0 and memo.pos == start
    assert memo.after is memo.before is pre[0] and memo.gain0 == full.gain0
    grown = vvo.search_island(ctx, levers, opt, 1e-3, period=True, pre=pre,
                              memo_gain=full.gain0 / (vvo.MEMO_GAIN * 1.01))
    assert not grown.skipped and grown.tried == full.tried
    one_hour = vvo.search_island(ctx, levers, opt, 1e-3, pre=pre, memo_gain=full.gain0)  # satu jam: tanpa memo
    assert not one_hour.skipped
    # pelanggaran: tanpa memo
    opt_v = vvo.VvoOptions(scope="period", v_min=0.99, v_max=1.01)
    _isl, ctx_v, levers_v = _first_ctrl_island(opt_v)
    pre_v = vvo.evaluate(ctx_v, levers_v, {}, "loss")
    assert pre_v[0].viol > 0
    got = vvo.search_island(ctx_v, levers_v, opt_v, 1e-3, period=True, pre=pre_v, memo_gain=1e9)
    assert not got.skipped and got.tried > 0


def test_memo_periode_lewati_dan_tidak_lebih_buruk(monkeypatch):
    """Periode dengan memo: ada pulau-jam yang dilewati, hasil tiap jam tetap tidak lebih buruk dari jam biasa, dan
    jam ke-MEMO_HOURS sesudah pencarian penuh dicari penuh lagi."""
    net = _flat(contoh_vvo())
    seen = []
    real = vvo_period.search_island

    def spy(*a, **k):
        out = real(*a, **k)
        seen.append((k.get("memo_gain") is not None, out.skipped, out.tried))
        return out

    monkeypatch.setattr(vvo_period, "search_island", spy)
    res = vvo_period.run_vvo_period(net, YEAR, _period(hours=12))
    per = res.period
    assert any(s for _, s, _ in seen)
    assert all(m for m, s, _ in seen if s)  # dilewati hanya dengan memo
    assert all(t == 0 for _, s, t in seen if s)
    # tidak pernah lebih dari MEMO_HOURS - 1 jam berturut-turut dilewati
    run = longest = 0
    for _, s, _ in seen:
        run = run + 1 if s else 0
        longest = max(longest, run)
    assert longest <= vvo.MEMO_HOURS - 1
    assert np.all(per.loss_vvo <= per.loss_base + 1e-9)


def test_batas_tolak_per_jam(monkeypatch):
    """T6-a (3): mode periode berhenti setelah PERIOD_REJECTS percobaan ditolak; satu jam tidak dibatasi."""
    opt = vvo.VvoOptions(scope="period")
    _isl, ctx, levers = _first_ctrl_island(opt)
    free = vvo.search_island(ctx, levers, opt, 1e-3, period=True)
    monkeypatch.setattr(vvo, "PERIOD_REJECTS", 2)
    capped = vvo.search_island(ctx, levers, opt, 1e-3, period=True)
    assert free.tried > capped.tried
    real = vvo.evaluate
    verdicts = []

    def spy(ctx_, levers_, pos, objective="loss", v0=None, limited0=None):
        out = real(ctx_, levers_, pos, objective, v0, limited0)
        verdicts.append(out[0])
        return out

    monkeypatch.setattr(vvo, "evaluate", spy)
    vvo.search_island(ctx, levers, opt, 1e-3, period=True)
    best, rejected = verdicts[0], 0
    for ev in verdicts[1:]:
        if vvo.better(ev, best, 1e-3):
            best = ev
        else:
            rejected += 1
    assert rejected == 2
    hour = vvo.search_island(ctx, levers, vvo.VvoOptions(), 1e-3)
    assert hour.tried > 2


@pytest.mark.parametrize("enforce_q", [False, True])
def test_newton_pola_tetap_sama_native(enforce_q):
    """T6-a (4): Jacobian berpola tetap = `native._jacobian` sampai 1e-12 (relatif), juga dengan turunan beban ZIP, dan
    `pattern_solve_newton` = `native.solve_newton` dalam 1e-9 pu pada pulau besar (IEEE 118 dengan OLTC), dengan dan
    tanpa batas Q, dari start datar dan awal hangat, juga pada posisi tuas yang digeser."""
    from nusagrid.engine.admittance import build_admittance
    from nusagrid.engine.convert import build_plan
    from nusagrid.engine.native import _jacobian, solve_newton
    from nusagrid.engine.schema import PQ, PV
    from vvo_ref import chain_vvo

    net = chain_vvo(1)
    opt = vvo.VvoOptions(scope="period")
    plan = build_plan(net, YEAR, opt.pf, run_controls=frozenset({"tap_control", "shunt_control"}))
    cnet = plan.topo.net if plan.topo is not None else net
    isl = max((i for i in plan.islands if i.status == "ready"), key=lambda i: i.case.n)
    ctx = vvo.island_ctx(isl, cnet, plan, opt)
    levers, _ = vvo.island_levers(isl, opt, np.array([s.p for s in isl.gens]), {})
    moved = {lv.key: lv.lo for lv in levers if lv.kind in ("tap", "cap")}
    jac, n = {}, 0
    rng = np.random.default_rng(7)
    for pos in ({}, moved):
        case, _ = vvo.state_case(ctx, levers, pos)
        assert case.n > vvo.DENSE_MAX
        adm = build_admittance(case)
        pv, pq = np.flatnonzero(case.kind == PV), np.flatnonzero(case.kind == PQ)
        V = (1.0 + 0.03 * rng.standard_normal(case.n)) * np.exp(1j * 0.1 * rng.standard_normal(case.n))
        for dspec in (None, 0.2 * rng.standard_normal(case.n) + 0.1j * rng.standard_normal(case.n)):
            ref = _jacobian(adm[0], V, np.r_[pv, pq], pq, dspec).toarray()
            got = vvo._jac_pattern(jac, adm[0], pv, pq).jacobian(adm[0], V, dspec).toarray()
            assert np.max(np.abs(got - ref)) <= 1e-12 * np.max(np.abs(ref))
        ref0 = solve_newton(case, 1e-8, 30, adm, enforce_q=enforce_q)
        for v0 in (None, ref0.v * 1.01):
            ref = solve_newton(case, 1e-8, 30, adm, v0=v0, enforce_q=enforce_q)
            got = vvo.pattern_solve_newton(case, 1e-8, 30, adm, v0=v0, enforce_q=enforce_q, jac=jac)
            assert got.converged == ref.converged
            if ref.converged:
                assert np.max(np.abs(got.v - ref.v)) < 1e-9 and got.limited == ref.limited
                assert got.iterations == ref.iterations
                n += 1
    assert n >= 4 and 0 < len(jac) <= vvo.JAC_CACHE_MAX


def test_satu_jam_tanpa_newton_pola_tetap(monkeypatch):
    """Satu jam tetap memakai `native.solve_newton` (hasil satu jam tidak berubah oleh T6-a)."""
    from vvo_ref import chain_vvo

    def boom(*a, **k):
        raise AssertionError("Newton pola tetap dipakai pada satu jam")

    monkeypatch.setattr(vvo, "_pattern_solve", boom)
    res = vvo.run_vvo(chain_vvo(1), YEAR, vvo.VvoOptions(cond="level", v_min=0.94, v_max=1.06, thermal=math.inf))
    assert res.status in ("ok", "check") and res.n_pf > 1

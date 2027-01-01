"""VVO tahap 2, Task 3: VVO periode lewat kait per jam `run_time_series(hour_hook=...)` (`engine/vvo_period.py`)."""
import dataclasses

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

    def worse(ctx, levers, opt, threshold_mw=0.0, cancel=None, v0=None):
        out = real(ctx, levers, opt, threshold_mw, cancel, v0=v0)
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

    def diverge(ctx, levers, opt, threshold_mw=0.0, cancel=None, v0=None):
        out = real(ctx, levers, opt, threshold_mw, cancel, v0=v0)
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


def test_ambang_pada_cek_akhir(monkeypatch):
    """Dengan ambang (periode), keadaan akhir start datar harus lebih baik dari "sebelum" lebih dari ambang; bila
    perbaikannya di bawah ambang, posisi "sebelum" yang dipakai. Tanpa ambang (satu jam) aturannya tetap."""
    from nusagrid.engine.convert import build_plan

    net = contoh_vvo()
    opt = vvo.VvoOptions(scope="period")
    plan = build_plan(net, YEAR, opt.pf, run_controls=frozenset({"tap_control", "shunt_control"}))
    cnet = plan.topo.net if plan.topo is not None else net
    isl = next(i for i in plan.islands if i.status == "ready" and i.controls.taps)
    ctx = vvo.island_ctx(isl, cnet, plan, opt)
    levers, _ = vvo.island_levers(isl, opt, np.array([s.p for s in isl.gens]), {})
    free = vvo.search_island(ctx, levers, opt, 1e-6)
    assert free.pos != {lv.key: lv.start for lv in levers}  # ada langkah yang diterima
    gain = free.before.loss_mw - free.after.loss_mw
    assert gain > 0
    real = vvo.evaluate
    flat = []

    def final_close(ctx_, levers_, pos, objective="loss", v0=None, limited0=None):
        ev, case, sol = real(ctx_, levers_, pos, objective, v0, limited0)
        if v0 is None:
            flat.append(1)
            if len(flat) == 2:  # cek akhir start datar: hanya sedikit lebih baik dari "sebelum"
                first = flat_before[0]
                ev = dataclasses.replace(first, loss_mw=first.loss_mw - 1e-4, obj=first.obj - 1e-4)
            else:
                flat_before.append(ev)
        return ev, case, sol

    flat_before: list = []
    monkeypatch.setattr(vvo, "evaluate", final_close)
    out = vvo.search_island(ctx, levers, opt, 1e-3)  # ambang 1e-3 MW > perbaikan 1e-4 MW
    assert len(flat) == 2  # pencarian menerima langkah, lalu cek akhir dijalankan
    assert out.pos == {lv.key: lv.start for lv in levers} and out.after is out.before
    flat.clear()
    flat_before.clear()
    out0 = vvo.search_island(ctx, levers, opt, 0.0)  # satu jam: perbaikan 1e-4 MW diterima
    assert len(flat) == 2 and out0.pos != {lv.key: lv.start for lv in levers}

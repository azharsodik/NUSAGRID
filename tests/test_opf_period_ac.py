"""OPF periode (tahap 3), Task 4: mode AC per jam dengan jadwal BESS dari LP DC dan batas laju (engine/opf_period.py)."""
import time

import numpy as np
import pytest

from nusagrid.engine import pp_net
from nusagrid.engine.schema import PowerFlowOptions
from opf_period_ref import FULL, YEAR, contoh_bess, dua_laju

pytestmark = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")

# Biaya AC-OPF satu jam model contoh (`opf_ref.contoh_opf`, tahun 2026) sebelum Task 4: jam beban puncak dan jam ke-14.
REF_AC_PEAK = 75723.22577007467
REF_AC_H14 = 42307.79438964145


def _opt(**kw):
    from nusagrid.engine.opf import OpfOptions

    kw.setdefault("mode", "ac")
    kw.setdefault("cond", "period")
    kw.setdefault("pf", PowerFlowOptions(availability=dict(FULL)))
    return OpfOptions(**kw)


def _period(net, year=YEAR, cancel=None, progress=None, **kw):
    from nusagrid.engine.opf_period import run_opf_period

    return run_opf_period(net, year, _opt(**kw), cancel=cancel, progress=progress)


def _rules(res):
    return [i.rule for i in res.issues]


def test_ac_24_jam_contoh(monkeypatch):
    """§8: 24 jam AC model contoh dengan 2 BESS: tiap jam AC (ok atau laju dilepas) dan terverifikasi aliran daya,
    P BESS keluaran pemecah AC = jadwal LP DC hitungan yang sama, nilai BESS tidak negatif (toleransi verifikasi), dan
    ada rugi-rugi."""
    import nusagrid.engine.opf_period as op

    real_hour, held = op._ac_hour, []

    def spy(net_, inp, pi, tr, t, pf, typ, cancel):
        """Catat (jam, hitungan dengan BESS, P BESS jadwal, P BESS dibaca dari jaringan AC yang sudah dipecahkan)."""
        real_solve = op._ac_solve
        out = {}

        def solve(*a, **kw):
            got, errors = real_solve(*a, **kw)
            if got is not None:
                out.update({g.id: g.p for g in got[0] if g.tp == "bess"})
            return got, errors

        monkeypatch.setattr(op, "_ac_solve", solve)
        try:
            real_hour(net_, inp, pi, tr, t, pf, typ, cancel)
        finally:
            monkeypatch.setattr(op, "_ac_solve", real_solve)
        held.append((t, tr is runs_of[0], {b.id: float(tr.pb[t, i]) for i, b in enumerate(pi.bess)}, out))

    runs_of = []
    real_islands = op._run_islands

    def islands(*a, **kw):
        runs = real_islands(*a, **kw)
        runs_of.extend(tr for tr, _tn in runs)
        return runs

    monkeypatch.setattr(op, "_ac_hour", spy)
    monkeypatch.setattr(op, "_run_islands", islands)
    net, y = contoh_bess()
    t = time.perf_counter()
    res = _period(net, y, start=0, hours=24, pf=PowerFlowOptions())
    took = time.perf_counter() - t
    print(f"\n24 jam AC contoh: {took:.1f} s")
    dc = _period(net, y, start=0, hours=24, pf=PowerFlowOptions(), mode="dc")
    assert res.mode == "ac" and res.hours == 24
    assert set(res.hour_status) <= {"ok", "relaxed"}, res.hour_status
    assert "OPF07" not in _rules(res) and "OPF14" not in _rules(res), [i.det for i in res.issues]
    assert res.status in ("optimal", "check")
    # jadwal BESS hitungan AC sama dengan DC-OPF periode yang sama: P total per jam dan SOC per BESS
    assert res.bess_ids == dc.bess_ids and len(res.bess_ids) == 2
    assert np.allclose(res.hour_bess, dc.hour_bess, atol=1e-6, rtol=0)
    assert np.allclose(res.soc, dc.soc, atol=1e-6, rtol=0)
    # P BESS keluaran pemecah AC (jaringan pandapower hasil) sama dengan jadwal itu, pada kedua hitungan
    with_bess = [h for h in held if h[1] and h[2]]
    assert len(with_bess) == 24 and len([h for h in held if h[2] and not h[1]]) == 24
    for _t, _on, sched, got in held:
        assert set(got) >= set(sched)
        assert all(abs(got[b] - p) <= 1e-6 for b, p in sched.items()), (sched, got)
    assert sum(abs(p) for _t, _on, sched, _g in with_bess for p in sched.values()) > 1.0  # BESS bekerja
    assert np.allclose([sum(h[3][b] for b in h[2]) for h in sorted(with_bess, key=lambda h: h[0])], dc.hour_bess,
                       atol=1e-6)
    assert res.value is not None and res.cost is not None and res.cost_nobess is not None
    assert res.value >= -1e-3 * res.cost
    assert res.loss_mwh > 0
    # AC: pembangkitan = beban + P BESS bersih + rugi-rugi (kurang lebih), jadi lebih dari DC
    assert res.gen_mwh > dc.gen_mwh
    assert res.hour_cost_nobess is not None and res.hour_cost_nobess.shape == (24,)
    assert any("tanpa rugi" in a for a in res.assumptions)


def test_ac_laju_dipakai():
    """Jam kedua: PLTU paling banyak naik 60 MW/jam dari P AC jam pertama (beban 20 -> 100 MW); kemajuan per jam."""
    net, y = dua_laju()
    seen = []
    res = _period(net, y, start=0, hours=2, progress=lambda k, n: seen.append((k, n)))
    assert res.status in ("optimal", "check"), [i.det for i in res.issues]
    assert set(res.hour_status) == {"ok"}
    gc = res.gen_ids.index("GC")
    p0, p1 = res.gen_p[0, gc], res.gen_p[1, gc]
    assert p0 == pytest.approx(20.0, abs=1e-3)
    assert p1 <= p0 + 60.0 + 1e-6
    assert p1 == pytest.approx(p0 + 60.0, abs=1e-3)  # laju mengikat: gas mahal menutup sisanya
    assert res.ramp_hours == 1
    assert res.gens[gc].h_ramp == 1
    # kemajuan: jendela DC lalu satu langkah per jam AC, naik sampai selesai
    assert seen and seen[-1][0] == seen[-1][1]
    assert [k for k, _n in seen] == sorted(k for k, _n in seen)
    assert len(seen) >= 1 + 2


def test_ac_ditolak_lebih_744():
    net, y = dua_laju()
    with pytest.raises(ValueError, match="Periode AC paling banyak 744 jam; pakai DC untuk periode lebih panjang."):
        _period(net, y, start=0, hours=745)


def test_ac_jam_gagal_pakai_dc(monkeypatch):
    """Pemecah AC dipaksa gagal pada jam ke-2 (kedua hitungan): jam itu memakai hasil DC dengan status "failed" dan
    OPF14, jam lain AC; nilai BESS tetap dihitung tanpa OPF13."""
    import nusagrid.engine.opf as opf
    from nusagrid.engine.opf_period import build_inputs

    net, y = contoh_bess()
    opt = _opt(start=0, hours=6, pf=PowerFlowOptions())
    inp = build_inputs(net, y, opt)
    bad_hour = 2
    targets = [float(pi.load[bad_hour].sum()) for pi in inp.islands]
    others = [float(pi.load[t].sum()) for pi in inp.islands for t in range(6) if t != bad_hour]
    assert all(min(abs(o - x) for o in others) > 1e-3 for x in targets)  # beban jam itu khas
    real = opf._solve

    def solve(pn, mode, cancel):
        total = float(pn.load.p_mw[pn.load.in_service].sum())
        if any(abs(total - x) < 1e-6 for x in targets):
            return None, ["dipaksa gagal (uji)"]
        return real(pn, mode, cancel)

    monkeypatch.setattr(opf, "_solve", solve)
    from nusagrid.engine.opf_period import run_opf_period

    res = run_opf_period(net, y, opt)
    assert res.hour_status[bad_hour] == "failed"
    assert all(s in ("ok", "relaxed") for t, s in enumerate(res.hour_status) if t != bad_hour), res.hour_status
    opf14 = [i for i in res.issues if i.rule == "OPF14"]
    assert opf14 and all("jam" in i.det for i in opf14)
    assert "OPF13" not in _rules(res)
    assert res.value is not None
    assert res.status == "check"
    # jam gagal memakai hasil DC: P pembangkit jam itu sama dengan DC-OPF periode yang sama
    dc = run_opf_period(net, y, _opt(start=0, hours=6, pf=PowerFlowOptions(), mode="dc"))
    assert np.allclose(res.gen_p[bad_hour], dc.gen_p[bad_hour], atol=1e-6)
    assert not np.allclose(res.gen_p[bad_hour - 1], dc.gen_p[bad_hour - 1], atol=1e-3)  # jam lain AC


def test_ac_laju_dilepas_opf11(monkeypatch):
    """AC-OPF yang gagal dengan batas laju diulang tanpa laju jam itu: status "relaxed", OPF11 (AC), dan PLTU boleh
    melompat melebihi laju."""
    import nusagrid.engine.opf as opf

    real = opf._solve

    def solve(pn, mode, cancel):
        for tab in ("ext_grid", "gen", "sgen"):
            row = pn[tab][pn[tab].name == "GC"]
            if len(row) and float(row.max_p_mw.iloc[0]) < 100.0 - 1e-9:  # batas laju terpasang
                return None, ["dipaksa gagal dengan laju (uji)"]
        return real(pn, mode, cancel)

    monkeypatch.setattr(opf, "_solve", solve)
    net, y = dua_laju()
    res = _period(net, y, start=0, hours=2)
    assert list(res.hour_status) == ["ok", "relaxed"]
    opf11 = [i for i in res.issues if i.rule == "OPF11"]
    assert len(opf11) == 1 and "(AC)" in opf11[0].msg, [(i.msg, i.det) for i in opf11]
    assert "tidak layak dengan batas laju" in opf11[0].det
    assert "OPF14" not in _rules(res) and "OPF13" not in _rules(res)
    gc = res.gen_ids.index("GC")
    assert res.gen_p[1, gc] == pytest.approx(100.0, abs=1e-3)  # tanpa laju: PLTU murah penuh
    assert res.ramp_hours == 0


def test_ac_batal():
    """Batal di tengah jam AC: None."""
    net, y = dua_laju()
    state = {"n": 0}

    def progress(k, n):
        state["n"] += 1

    res = _period(net, y, start=0, hours=6, progress=progress, cancel=lambda: state["n"] >= 2)
    assert res is None
    assert state["n"] == 2  # satu jendela DC, satu jam AC, lalu berhenti


@pytest.mark.parametrize("hour,ref", [(None, REF_AC_PEAK), (14, REF_AC_H14)])
def test_satu_jam_ac_tidak_berubah(hour, ref):
    """OPF satu jam tahap 1 mode AC tidak berubah oleh Task 4."""
    from nusagrid.engine.opf import OpfOptions, run_opf
    from opf_ref import contoh_opf

    res = run_opf(contoh_opf(), YEAR, OpfOptions(mode="ac", hour=hour))
    assert res.status == "optimal"
    assert res.cost == pytest.approx(ref, rel=1e-9)


def _fail_compare_only(monkeypatch, hour: int, check: bool = False):
    """Jam ke-`hour` hanya pada pembanding tanpa BESS: pemecah AC gagal (`check` False) atau verifikasi aliran daya
    melanggar (`check` True)."""
    import nusagrid.engine.opf_period as op

    real_hour, real_islands, nobess = op._ac_hour, op._run_islands, []

    def islands(*a, **kw):
        runs = real_islands(*a, **kw)
        nobess.extend(tn for _tr, tn in runs if tn is not None)
        return runs

    def spy(net_, inp, pi, tr, t, pf, typ, cancel):
        real_hour(net_, inp, pi, tr, t, pf, typ, cancel)
        if t == hour and any(tr is tn for tn in nobess):
            if check:
                tr.ac_check[t] = ["tegangan bus uji di luar batas"]
            else:
                tr.ac_failed[t] = True
                tr.ac_errors[t] = ["dipaksa gagal (uji)"]

    monkeypatch.setattr(op, "_run_islands", islands)
    monkeypatch.setattr(op, "_ac_hour", spy)


def test_ac_pembanding_gagal_perlu_diperiksa(monkeypatch):
    """Jam AC gagal hanya pada pembanding tanpa BESS: OPF14 pembanding dan status "check", bukan "Optimal"; jam hasil
    dengan BESS tetap sah."""
    _fail_compare_only(monkeypatch, 2)
    net, y = contoh_bess()
    res = _period(net, y, start=0, hours=6, pf=PowerFlowOptions())
    opf14 = [i for i in res.issues if i.rule == "OPF14"]
    assert opf14 and all("pembanding tanpa BESS" in i.msg for i in opf14), [(i.msg, i.det) for i in opf14]
    assert res.status == "check"
    assert set(res.hour_status) <= {"ok", "relaxed"}, res.hour_status


def test_ac_pembanding_opf07(monkeypatch):
    """Verifikasi aliran daya yang melanggar hanya pada pembanding tanpa BESS: OPF07 pembanding dan status "check"."""
    _fail_compare_only(monkeypatch, 1, check=True)
    net, y = contoh_bess()
    res = _period(net, y, start=0, hours=4, pf=PowerFlowOptions())
    opf07 = [i for i in res.issues if i.rule == "OPF07"]
    assert opf07 and all("pembanding tanpa BESS" in i.msg for i in opf07), [(i.msg, i.det) for i in opf07]
    assert "tegangan bus uji" in opf07[0].det
    assert res.status == "check"

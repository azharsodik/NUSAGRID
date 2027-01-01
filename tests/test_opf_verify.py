"""Mesin OPF tahap 1, Task 4: kondisi jam dari profil, verifikasi aliran daya native (OPF07), petunjuk tidak layak
(OPF01), dan biaya dispatch model (§12.3)."""
import copy
import re

import numpy as np
import pytest

from nusagrid.core.model import Gen
from nusagrid.core.profiles import assigned, hour_index, hour_label, hourly, lookup
from nusagrid.engine import pp_net
from nusagrid.engine.schema import PowerFlowOptions
from nusagrid.engine.typical import gen_cost
from opf_ref import contoh_opf

pytestmark = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")

YEAR = 2026
PF_OFF = dict(tap_control=False, shunt_control=False)  # kendali tap/shunt mati (§12.4)


def _run(net, year=YEAR, **kw):
    from nusagrid.engine.opf import OpfOptions, run_opf

    return run_opf(net, year, OpfOptions(**kw))


def _rules(res):
    return [i.rule for i in res.issues]


def _prof(net, g, year, h):
    vals = hourly(lookup(net, assigned(net, "gen", g)[0]), year)
    return float(vals[h] / vals.max()) if vals.max() > 1.0 else float(vals[h])


def _pf(net, **kw):
    from nusagrid.engine.manager import run_power_flow

    return run_power_flow(net, YEAR, PowerFlowOptions(**PF_OFF, **kw), engine="native")


def _cost(g, p):
    (c0, c1, c2), _ = gen_cost(g)
    return c0 + c1 * p + c2 * p * p


# ------------------------------------------------------------------ kondisi jam
def test_jam_profil_sama_dengan_deret_waktu():
    from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series

    net = contoh_opf()
    h = hour_index(YEAR, 6, 15) + 12  # siang: PLTS berproduksi
    res = _run(net, hour=h)
    assert res.status == "optimal"
    ts = run_time_series(net, YEAR, TimeSeriesOptions(start=h, hours=1, curtail=False,
                                                      pf=PowerFlowOptions(**PF_OFF)))
    assert res.load_mw == pytest.approx(float(ts.load_mw[0]), rel=1e-9)
    gm = {g.id: g for g in net.gens}
    got = {g.id: g for g in res.gens}
    for gid in ("G-07", "G-08"):  # PLTS berprofil di bus PV sgk, biaya 0: tersedia penuh = MW x profil(h)
        pmax = gm[gid].mw * _prof(net, gm[gid], YEAR, h)
        assert 0 < pmax < gm[gid].mw
        assert got[gid].p == pytest.approx(pmax, abs=1e-4)
        assert got[gid].at == ("pmax",)
    assert hour_label(YEAR, h) in res.hour_label


def test_jam_puncak_bawaan():
    from nusagrid.engine.opf import peak_hour

    net = contoh_opf()
    h = peak_hour(net, YEAR)
    # acuan sendiri: jumlah MW beban x profil bebannya (pertumbuhan tahun seragam, tidak mengubah jam puncak)
    total = np.zeros(8760)
    for d in net.loads:
        vals = hourly(lookup(net, assigned(net, "load", d)[0]), YEAR)
        total += d.mw * (vals / vals.max() if vals.max() > 1.0 else vals)
    assert h == int(np.argmax(total))
    res = _run(net)
    assert res.status == "optimal"
    assert res.options["cond"] == "profile" and res.options["hour"] is None
    assert hour_label(YEAR, h) in res.hour_label and "puncak" in res.hour_label
    assert res.load_mw == pytest.approx(_run(net, hour=h).load_mw, rel=1e-12)


# ------------------------------------------------------------------ verifikasi dan penerapan
def test_terapkan_lalu_aliran_daya():
    """§9 konsistensi: terapkan p (semua) dan vset (slack/PV) ke salinan model, aliran daya biasa pada level sama dengan
    kendali tap/shunt mati mengulang hasil OPF (§12.1, §12.4)."""
    from nusagrid.core.additions import pf_q

    net = contoh_opf()
    net.gens += [
        Gen("SP", "PLTS bus PQ", "solar", 30.0, 2020, None, "sg2", q_mode="pf", pf_g=0.95),  # bus PQ, mode Q pf
        Gen("GS", "PLTG ses", "gas", 80.0, 2020, None, "ses", c1=60.0),  # pembangkit kedua di bus PV ses (G-09)
    ]
    res = _run(net, cond="level")
    assert res.status == "optimal" and "OPF07" not in _rules(res)
    got = {g.id: g for g in res.gens}
    vm = {b.id: b.vm for b in res.buses}
    # Q PLTS mode pf mengikuti P hasil (bukan P pro rata rencana)
    assert got["SP"].q == pytest.approx(pf_q(got["SP"].p, 0.95), abs=1e-3)

    applied = copy.deepcopy(net)
    tp = {b.id: b.tp for b in net.buses}
    gm = {g.id: g for g in applied.gens}
    for g in res.gens:
        gm[g.id].p = g.p
        if tp[g.bus] in ("Slack", "PV"):
            gm[g.id].vset = vm[g.bus]
    pf = _pf(applied)
    assert pf.status == "ok"
    for b in pf.buses.values():
        assert 0.95 - 1e-3 <= b.vm_pu <= 1.05 + 1e-3, b
    for br in pf.branches.values():
        assert br.loading_pct is None or br.loading_pct <= 100.0 + 0.5, br
    slack_opf, slack_pf = {}, {}
    q_opf, q_pf = {}, {}
    cost = 0.0
    for g in res.gens:
        r = pf.gens[g.id]
        # Q per bus: aliran daya membagi Q bus PV antar pembangkitnya sendiri; PQ: Q mode pf dari P
        q_opf[g.bus] = q_opf.get(g.bus, 0.0) + g.q
        q_pf[g.bus] = q_pf.get(g.bus, 0.0) + r.q_mvar
        if r.slack:
            slack_opf[g.bus] = slack_opf.get(g.bus, 0.0) + g.p
            slack_pf[g.bus] = slack_pf.get(g.bus, 0.0) + r.p_mw
            continue
        assert r.p_mw == pytest.approx(g.p, abs=1e-6)
        cost += _cost(gm[g.id], r.p_mw)
    assert pf.gens["SP"].q_mvar == pytest.approx(got["SP"].q, abs=1e-3)  # titik tetap OPF: PF_Q_TOL
    for bus, q in q_opf.items():
        assert q_pf[bus] == pytest.approx(q, abs=0.1), bus
    for bus, p in slack_opf.items():  # P total bus slack sama; aliran daya membaginya pro rata antar pembangkit
        assert slack_pf[bus] == pytest.approx(p, rel=1e-3, abs=1e-3)
    for g in res.gens:
        if pf.gens[g.id].slack:
            scale = slack_pf[g.bus] / slack_opf[g.bus] if slack_opf[g.bus] else 1.0
            cost += _cost(gm[g.id], g.p * scale)
    assert cost == pytest.approx(res.cost, rel=1e-3)


def test_zip_dan_tap_tanpa_opf07_palsu():
    net = contoh_opf()
    ld = {d.id: d for d in net.loads}
    ld["D-02"].zp, ld["D-02"].ip = 40.0, 30.0
    ld["D-04"].zp = 60.0
    t = net.trafos[0]  # T-01 sg2 -> sgk
    t.kv_hv, t.kv_lv, t.tap_side, t.tap_pos, t.tap_neutral = 275.0, 150.0, "hv", 3.0, 0.0
    t.tap_min, t.tap_max, t.tap_step, t.oltc, t.ctrl_vmin, t.ctrl_vmax = -9.0, 9.0, 1.25, True, 0.99, 1.0
    cap = next(c for c in net.caps if c.id == "K-03")  # sgg
    cap.mvar, cap.steps, cap.step, cap.ctrl, cap.ctrl_vmin, cap.ctrl_vmax = 40.0, 4, 3, True, 1.03, 1.04
    for kw in (dict(cond="level"), dict(), dict(cond="level", mode="dc")):
        res = _run(net, **kw)
        assert res.status == "optimal", (kw, res.issues)
        assert "OPF06" in _rules(res) and "OPF07" not in _rules(res)


def test_verifikasi_gagal_opf07(monkeypatch):
    from nusagrid.engine import opf

    real = opf._res_p
    # pemecah "melaporkan" P setengahnya untuk pembangkit gen (bus PV): bus slack harus menutup sisanya
    monkeypatch.setattr(opf, "_res_p", lambda pn, e: real(pn, e) * (0.5 if e.et == "gen" else 1.0))
    res = _run(contoh_opf(), cond="level")
    assert res.status == "check"
    bad = [i for i in res.issues if i.rule == "OPF07"]
    assert len(bad) == 1 and bad[0].sev == "caution" and "P bus slack" in bad[0].det
    assert res.cost is not None  # hasil pemecah ada, tetapi perlu diperiksa


# ------------------------------------------------------------------ tidak layak
def test_tidak_layak_beban_berlebih():
    net = contoh_opf()
    base = _run(net, cond="level")
    for d in net.loads:
        d.mw *= 10
    res = _run(net, cond="level")
    assert res.status == "infeasible" and res.cost is None and res.model_cost is None
    hints = [i for i in res.issues if i.rule == "OPF01"]
    assert len(hints) == 3 and all(i.sev == "alarm" for i in hints)
    loads = 0.0
    for i in hints:
        m = re.search(r"beban melebihi kapasitas tersedia \(beban ([\d.,]+) MW, kapasitas tersedia ([\d.,]+) MW\)",
                      i.det)
        assert m, i.det
        load, cap = (float(x.replace(".", "").replace(",", ".")) for x in m.groups())
        assert load > cap
        loads += load
    assert loads == pytest.approx(10 * base.load_mw, abs=0.2)
    assert "OPF08" not in _rules(res)


def test_contoh_asli_tidak_layak():
    """Model contoh asli 2026: pulau KTP dan PTB melebihi kapasitas (hanya terlayani slack aliran daya)."""
    from nusagrid.core.sample import init_model

    res = _run(init_model(), cond="level")
    assert res.status == "infeasible"
    hints = {i.id: i.det for i in res.issues if i.rule == "OPF01"}
    assert set(hints) == {"ktp", "ptb"}
    assert all("beban melebihi kapasitas tersedia" in d for d in hints.values())
    assert "G-01" in {g.id for g in res.gens}  # pulau utama tetap dioptimalkan


def test_tidak_layak_batas_tegangan():
    res = _run(contoh_opf(), cond="level", v_min=1.0, v_max=1.0)
    assert res.status == "infeasible" and res.cost is None
    hints = [i for i in res.issues if i.rule == "OPF01"]
    assert hints and all("batas tegangan terlalu sempit" in i.det for i in hints)


def test_tidak_layak_cabang_radial():
    """smb hanya tersambung lewat L-02 dan tidak punya pembangkit pada 2026: rating 30 MVA < beban 45,4 MW."""
    net = contoh_opf()
    next(x for x in net.lines if x.id == "L-02").rate = 30.0
    res = _run(net, cond="level", mode="dc")
    assert res.status == "infeasible"
    hint = next(i for i in res.issues if i.rule == "OPF01")
    assert "cabang tanpa jalur lain" in hint.det and "line L-02" in hint.det and "45,4 MW" in hint.det


def test_tidak_konvergen_petunjuk_umum(monkeypatch):
    import pandapower as pp

    def fail(net, **kw):
        raise pp.OPFNotConverged("uji")

    monkeypatch.setattr(pp, "runopp", fail)
    res = _run(contoh_opf(), cond="level")
    assert res.status == "failed"
    hints = [i for i in res.issues if i.rule == "OPF01"]
    assert len(hints) == 3 and all("batas terlalu ketat untuk dispatch mana pun" in i.det for i in hints)


# ------------------------------------------------------------------ biaya dispatch model
def test_biaya_model():
    net = contoh_opf()
    res = _run(net, cond="level")
    pf = _pf(net)
    gm = {g.id: g for g in net.gens}
    expect = sum(_cost(gm[g.id], pf.gens[g.id].p_mw) for g in res.gens)
    assert res.model_cost == pytest.approx(expect, rel=1e-6)
    assert res.model_cost >= res.cost - 1e-6
    prof = _run(net)
    assert prof.model_cost is not None and prof.model_cost >= prof.cost - 1e-6

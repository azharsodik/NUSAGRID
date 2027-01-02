"""VVO tahap 2, Task 2: studi satu jam (`run_vvo`), hasil, temuan VVO01-VVO07, dan `vvo_is_current`."""
import dataclasses
import math

import numpy as np
import pytest

from nusagrid.core.import_mpc import import_matpower
from nusagrid.core.model import Bus, Line, Load
from nusagrid.engine import vvo
from nusagrid.engine.manager import run_power_flow
from nusagrid.engine.opf import peak_hour
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.schema import AVAIL_DEFAULT, PowerFlowOptions
from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series
from opf_ref import DATA
from vvo_ref import TS_HOUR, YEAR, contoh_vvo, small_vvo_net, ts_vvo_net


def _rules(res) -> list:
    return [i.rule for i in res.issues]


def test_jam_puncak_bawaan():
    net = contoh_vvo()
    res = vvo.run_vvo(net, YEAR)
    assert res is not None and res.scope == "hour" and res.objective == "loss"
    assert "beban puncak" in res.label and f"jam ke-{peak_hour(net, YEAR)}" in res.label.replace(".", "")
    assert res.status in ("ok", "check")
    assert res.viol_after <= res.viol_before + 1e-12
    assert res.loss_after <= res.loss_before + 1e-9
    assert res.loss_after < res.loss_before  # ada perbaikan nyata
    assert any(lv.after != lv.before for lv in res.levers)
    assert res.n_pf > 0 and res.elapsed_s > 0
    assert any("VVO06" in a for a in res.assumptions)
    assert res.period is None
    kinds = {lv.kind for lv in res.levers}
    assert {"tap", "cap", "vset"} <= kinds
    for lv in res.levers:
        assert lv.lo - 1e-12 <= lv.after <= lv.hi + 1e-12
        if lv.kind in ("tap", "cap"):
            assert float(lv.after).is_integer()
        assert (lv.p_mw is not None) == (lv.kind == "q")
    ids = {b.id for b in net.buses}
    assert res.buses and {b.id for b in res.buses} <= ids
    # rugi dan tegangan hasil = aliran daya pada posisi hasil (diverifikasi start datar)
    assert all(0.5 < b.v_after < 1.5 and 0.5 < b.v_before < 1.5 for b in res.buses)


def test_sebelum_sama_aliran_daya():
    net = contoh_vvo()
    pf = PowerFlowOptions(level=0.8)
    res = vvo.run_vvo(net, YEAR, vvo.VvoOptions(cond="level", pf=pf))
    assert res.label.startswith("Level tetap")
    ref = run_power_flow(net, YEAR, dataclasses.replace(pf, engine="native"))
    assert res.loss_before == pytest.approx(ref.total("loss_mw"), abs=1e-6)
    seen = 0
    for b in res.buses:
        assert b.v_before == pytest.approx(ref.buses[b.id].vm_pu, abs=1e-6)
        seen += 1
    assert seen == len(ref.buses)
    assert res.loss_after <= res.loss_before + 1e-9


@pytest.mark.parametrize("hour", [None, 3])
def test_sebelum_sama_deret_waktu(hour):
    net = contoh_vvo()
    h = peak_hour(net, YEAR) if hour is None else hour
    res = vvo.run_vvo(net, YEAR, vvo.VvoOptions(cond="profile", hour=hour))
    ts = run_time_series(net, YEAR, TimeSeriesOptions(start=h, hours=1, pf=PowerFlowOptions()))
    assert ts.ok[0]
    assert res.loss_before == pytest.approx(float(ts.loss_mw[0]), abs=1e-6)
    col = {b: j for j, b in enumerate(ts.bus_ids)}
    for b in res.buses:
        assert b.v_before == pytest.approx(float(ts.vm[0, col[b.id]]), abs=1e-6)  # vm float32
    assert ("beban puncak" in res.label) == (hour is None)


def test_sebelum_sama_deret_waktu_semua_masukan():
    """Jam profil dengan BESS berjadwal ber-P tak nol, PLTS mode Q(V) dan "pf", pembatasan yang memotong MW, dan OLTC
    yang dipindah kendali otomatis: "sebelum" = jam deret waktu biasa (kontrak `timeseries.hour_inputs`)."""
    from nusagrid.engine.timeseries import _solve_hour, hour_inputs, hour_voltage, prepare_period

    net = ts_vvo_net()
    topt = TimeSeriesOptions(start=TS_HOUR, hours=1, pf=PowerFlowOptions())
    ts = run_time_series(net, YEAR, topt)
    assert ts.ok[0]
    g = {gid: j for j, gid in enumerate(ts.gen_ids)}
    assert ts.gen_p[0, g["B1"]] < -1.0  # BESS mengisi
    assert ts.curt_mw[0, g["PV1"]] > 1.0  # pembatasan memotong MW
    assert ts.ctrl_pos[0, ts.ctrl_keys.index("trafo:T1")] != ts.ctrl_start["trafo:T1"]  # OLTC dipindah kendali
    per = prepare_period(net, YEAR, topt)
    (pr,) = per.preps
    pf = per.pf
    assert _solve_hour(pr, per.P[0], 0, pf.tolerance, pf.max_iter, True, per.res, per.cnet, per.plan) is not None
    pb, qv, cut, state = hour_inputs(pr)
    assert pb is not None and pb[0] < 0 and qv is not None and qv[0] != 0 and cut is not None and cut.max() > 1.0
    assert state is not None and len(pr.qpf_k) == 1 and len(pr.qv_items) == 1  # PLTS mode pf dan Q(V)
    v = hour_voltage(pr)  # M3: tegangan jam itu lewat pengakses hanya-baca, pasangan hour_inputs
    assert v is pr.last_v and len(v) == pr.isl.case.n and np.all(np.isfinite(v))

    res = vvo.run_vvo(net, YEAR, vvo.VvoOptions(cond="profile", hour=TS_HOUR))
    assert res.loss_before == pytest.approx(float(ts.loss_mw[0]), abs=1e-6)
    col = {b: j for j, b in enumerate(ts.bus_ids)}
    assert {b.id for b in res.buses} == set(ts.bus_ids)
    for b in res.buses:
        assert b.v_before == pytest.approx(float(ts.vm[0, col[b.id]]), abs=1e-6)  # vm float32
    lv = {x.key: x for x in res.levers}
    assert lv["trafo:T1"].before == float(ts.ctrl_pos[0, ts.ctrl_keys.index("trafo:T1")])
    # tuas Q PLTS "pf": P jam itu sesudah pembatasan, posisi awal = Q faktor daya jam itu
    p_pf = float(ts.gen_p[0, g["PV-PF"]])
    assert lv["gen:PV-PF:q"].p_mw == pytest.approx(p_pf)
    assert lv["gen:PV-PF:q"].before == pytest.approx(p_pf * math.tan(math.acos(0.95)))
    assert "gen:PV-QV:q" not in lv  # Q(V) tetap (§2.2)
    assert res.loss_after <= res.loss_before + 1e-9 and res.viol_after <= res.viol_before + 1e-12


def test_asumsi_sebelum_menurut_kondisi():
    """M2: teks asumsi "sebelum" jam profil menyebut jam deret waktu biasa; keadaan level menyebut posisi tersimpan."""
    prof = vvo.run_vvo(ts_vvo_net(), YEAR, vvo.VvoOptions(cond="profile", hour=TS_HOUR))
    lev = vvo.run_vvo(small_vvo_net(), YEAR, vvo.VvoOptions(cond="level"))
    p_txt = next(a for a in prof.assumptions if a.startswith('"Sebelum"'))
    l_txt = next(a for a in lev.assumptions if a.startswith('"Sebelum"'))
    assert "jam deret waktu biasa" in p_txt and "posisi tersimpan" not in p_txt
    assert "posisi tersimpan" in l_txt and "deret waktu" not in l_txt


def test_tanpa_tuas_vvo01():
    opt = vvo.VvoOptions(taps=False, caps=False, gen_v=False, grid_v=False, inv_q=False)
    res = vvo.run_vvo(small_vvo_net(), YEAR, opt)
    assert res.status == "ok" and "VVO01" in _rules(res)
    assert res.levers == []
    assert res.loss_after == res.loss_before and res.viol_after == res.viol_before
    assert all(b.v_after == b.v_before for b in res.buses)


def test_pulau_tanpa_slack_vvo02():
    net = small_vvo_net()
    net.buses += [Bus("x", "Pulau X", 20, "PQ", 2000), Bus("y", "Pulau Y", 20, "PQ", 2000)]
    net.lines.append(Line("L-X", "x", "y", 20, 2.0, None, 0.25, 0.35, 15.0, 2000))
    net.loads.append(Load("D-X", "Beban X", "y", 1.0, 0.9))
    res = vvo.run_vvo(net, YEAR)
    vvo02 = [i for i in res.issues if i.rule == "VVO02"]
    assert len(vvo02) == 1 and vvo02[0].sev == "caution"
    assert res.status in ("ok", "check")
    assert any(lv.after != lv.before for lv in res.levers)
    assert not {"x", "y"} & {b.id for b in res.buses}


def test_pelanggaran_tersisa_vvo03():
    res = vvo.run_vvo(small_vvo_net(), YEAR, vvo.VvoOptions(v_min=0.999, v_max=1.001))
    assert res.status == "check" and res.viol_after > 0
    assert res.viol_after <= res.viol_before
    (iss,) = [i for i in res.issues if i.rule == "VVO03"]
    assert iss.k == "bus" and iss.id in {b.id for b in res.buses}
    assert iss.id.upper() in iss.det


@pytest.mark.parametrize("case", ["case14", "case_ieee30"])
def test_ieee_tidak_lebih_buruk(case):
    net = import_matpower(str(DATA / f"{case}.m")).net
    pf = PowerFlowOptions(availability={tp: 1.0 for tp in AVAIL_DEFAULT})
    res = vvo.run_vvo(net, YEAR, vvo.VvoOptions(cond="level", v_min=0.94, v_max=1.06, thermal=math.inf, pf=pf))
    assert res.levers and {lv.kind for lv in res.levers} == {"vset"}
    # tegangan "sebelum" (setelan MATPOWER) melampaui 1,06 pu: pelanggaran didahulukan (§2.1), rugi boleh naik
    assert res.viol_before > 0 and res.viol_after < res.viol_before
    # tanpa pelanggaran "sebelum" (batas longgar): rugi tidak naik, dan turun
    wide = vvo.run_vvo(net, YEAR, vvo.VvoOptions(cond="level", v_min=0.9, v_max=1.1, thermal=math.inf, pf=pf))
    assert wide.viol_before == 0 and wide.viol_after == 0 and wide.status == "ok"
    assert wide.loss_after <= wide.loss_before + 1e-9
    assert wide.loss_after < wide.loss_before


def test_batal_jam():
    assert vvo.run_vvo(contoh_vvo(), YEAR, cancel=lambda: True) is None
    calls = []

    def later():  # batal di tengah pencarian
        calls.append(1)
        return len(calls) > 3

    assert vvo.run_vvo(contoh_vvo(), YEAR, vvo.VvoOptions(cond="level"), cancel=later) is None


def test_model_tidak_berubah():
    import copy

    net = contoh_vvo()
    before, dump = model_hash(net), copy.deepcopy(net)
    for cond in ("profile", "level"):
        vvo.run_vvo(net, YEAR, vvo.VvoOptions(cond=cond))
    assert model_hash(net) == before and net == dump


def test_usang():
    net = small_vvo_net()
    opt = vvo.VvoOptions(cond="level")
    res = vvo.run_vvo(net, YEAR, opt)
    assert vvo.vvo_is_current(res, net, YEAR, opt)
    assert vvo.vvo_is_current(res, net, YEAR, vvo.VvoOptions(cond="level"))
    assert not vvo.vvo_is_current(None, net, YEAR, opt)
    assert not vvo.vvo_is_current(res, net, YEAR + 1, opt)
    assert not vvo.vvo_is_current(res, net, YEAR, vvo.VvoOptions(cond="level", objective="flat"))
    assert not vvo.vvo_is_current(res, net, YEAR, vvo.VvoOptions(cond="level", pf=PowerFlowOptions(level=0.5)))
    net.loads[0].mw = 7.0
    assert not vvo.vvo_is_current(res, net, YEAR, opt)


def test_opsi_tidak_dikenal_dan_periode():
    net = small_vvo_net()
    for bad in (dict(objective="x"), dict(scope="x"), dict(cond="x")):
        with pytest.raises(ValueError):
            vvo.run_vvo(net, YEAR, vvo.VvoOptions(**bad))
    res = vvo.run_vvo(net, YEAR, vvo.VvoOptions(scope="period", hours=2))  # diteruskan ke vvo_period
    assert res is not None and res.scope == "period" and res.period is not None and res.period.hours == 2


def test_tabel_tuas_dan_progres():
    opt = vvo.VvoOptions(cond="level")
    seen = []
    res = vvo.run_vvo(small_vvo_net(), YEAR, opt, progress=lambda a, b: seen.append((a, b)))
    assert seen and seen[-1][0] == seen[-1][1]
    keys = {lv.key for lv in res.levers}
    assert {"trafo:T-1", "trafo:T-2", "cap:K-A", "gen:G-PV:q"} <= keys  # tuas yang tidak berubah tetap tercantum
    (q,) = [lv for lv in res.levers if lv.kind == "q"]
    assert q.p_mw == pytest.approx(3.0) and q.gens == ("G-PV",)
    tan09 = math.tan(math.acos(0.9))
    assert abs(q.after) <= 3.0 * tan09 + 1e-9
    assert res.options == dataclasses.asdict(opt) and res.model_hash == model_hash(small_vvo_net())
    assert np.isfinite(res.obj_before) and res.obj_after <= res.obj_before + 1e-9

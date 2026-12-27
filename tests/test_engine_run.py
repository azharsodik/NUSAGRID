"""Mesin hitung secara utuh: run_power_flow pada model contoh dan model kecil, temuan PF05 sampai PF13,
metadata keterlacakan, pemilihan mesin, dan perbandingan silang dengan pandapower."""
import dataclasses
import json
from datetime import datetime, timezone

import numpy as np
import pytest
from engine_cases import five_bus, load_case, mini

from nusagrid.core.model import Bus, Gen, Line, Load, Network
from nusagrid.core.sample import init_model
from nusagrid.engine import (
    ENGINES,
    EngineError,
    Limits,
    PowerFlowOptions,
    build_plan,
    engine_info,
    get_engine,
    model_hash,
    run_power_flow,
    solve_newton,
    status_loading,
)
from nusagrid.engine.schema import RawSolution


def rules(res) -> list:
    return sorted(i.rule for i in res.issues)


def plain(obj) -> bool:
    """Seluruh nilai bertipe Python biasa (bukan numpy), supaya hasil aman untuk JSON dan penyimpanan."""
    if isinstance(obj, dict):
        return all(isinstance(k, str) and plain(v) for k, v in obj.items())
    if isinstance(obj, (list, tuple)):
        return all(plain(v) for v in obj)
    return obj is None or type(obj) in (int, float, str, bool)


# ------------------------------------------------------------------ model contoh: hasil dan kekekalan daya
@pytest.mark.parametrize("year", [2026, 2030, 2035])
def test_model_contoh_terhitung_seimbang_dan_konsisten(year):
    net = init_model()
    res = run_power_flow(net, year)
    assert res.status == "ok" and res.unsolved_buses == [] and res.unserved_mw == 0.0
    for isl in res.islands:
        assert isl.status == "solved" and isl.converged and isl.residual_pu <= 1e-8
        assert abs(isl.balance_error_mw) < 1e-6  # pembangkitan = beban + rugi
        assert isl.solver_log and "konvergen" in isl.solver_log[0]
    # setiap bus beroperasi mendapat hasil; elemen rencana tidak
    assert set(res.buses) == {b.id for b in net.buses if b.cod <= year}
    assert set(res.branches) == {f"{k}:{e.id}" for k, e in net.links() if e.cod <= year}
    # slack: sudut nol dan tegangan setpoint; bus PV memegang setpoint
    for isl in res.islands:
        assert res.buses[isl.slack].va_deg == pytest.approx(0.0, abs=1e-9) and res.buses[isl.slack].kind == "Slack"
    assert all(b.vm_pu == pytest.approx(1.01, abs=1e-9) for b in res.buses.values() if b.kind in ("Slack", "PV"))
    # jumlah keluaran pembangkit sama dengan pembangkitan pulau, dan beban hasil sama dengan beban pulau
    for isl in res.islands:
        ids = set(isl.bus_ids)
        assert sum(g.p_mw for g in res.gens.values() if g.bus in ids) == pytest.approx(isl.gen_mw, abs=1e-6)
        assert sum(b.p_load_mw for b in res.buses.values() if b.id in ids) == pytest.approx(isl.load_mw, abs=1e-9)
    assert plain(dataclasses.asdict(res))
    json.dumps(dataclasses.asdict(res))


def test_model_contoh_angka_regresi():
    """Cuplikan hasil untuk mendeteksi perubahan tak sengaja. Kebenaran angka dijamin oleh uji acuan dan perbandingan pandapower."""
    # R trafo tipikal 0,3 % (spec §18.2): dengan Vkr 0 angka lama (rugi 21,7603 / 21,4580 / 33,7473 MW) tetap terulang
    expected = {
        2026: dict(loss=21.9514, vmin=("stg", 0.90378), vmax=("se1", 1.01409), load=("L-08", 53.125), gen=779.451),
        2030: dict(loss=21.6138, vmin=("stg", 0.89790), vmax=("se1", 1.01445), load=("L-08", 47.584), gen=949.551),
        2035: dict(loss=33.9394, vmin=("stg", 0.91501), vmax=("se1", 1.01422), load=("L-05", 74.859), gen=1229.274),
    }
    net = init_model()
    for year, e in expected.items():
        res = run_power_flow(net, year)
        assert res.total("loss_mw") == pytest.approx(e["loss"], abs=5e-4)
        assert res.total("gen_mw") == pytest.approx(e["gen"], abs=5e-3)
        mv, xv, ml = res.min_voltage(), res.max_voltage(), res.max_loading()
        assert (mv.id, xv.id, ml.id) == (e["vmin"][0], e["vmax"][0], e["load"][0])
        assert mv.vm_pu == pytest.approx(e["vmin"][1], abs=5e-6) and xv.vm_pu == pytest.approx(e["vmax"][1], abs=5e-6)
        assert ml.loading_pct == pytest.approx(e["load"][1], abs=5e-3)


def test_sudut_tegangan_dilaporkan_dalam_derajat_sesuai_penyelesaian_mandiri():
    net = init_model()
    res, plan = run_power_flow(net, 2035), build_plan(net, 2035)
    for isl in plan.islands:
        sol = solve_newton(isl.case)
        for bus_id, v in zip(isl.case.bus_ids, sol.v):
            assert res.buses[bus_id].va_deg == pytest.approx(float(np.degrees(np.angle(v))), abs=1e-8)
    assert min(b.va_deg for b in res.buses.values()) < -10.0  # dalam radian nilainya tak mungkin sebesar ini


def test_slack_menyerap_rugi_dan_pembangkit_bus_slack_dibagi_sesuai_kapasitas_tersedia():
    res = run_power_flow(init_model(), 2026)
    pnk = res.buses["pnk"]
    slack_gens = [g for g in res.gens.values() if g.slack and g.bus == "pnk"]
    assert {g.id for g in slack_gens} == {"G-01", "G-03"}
    assert sum(g.p_mw for g in slack_gens) == pytest.approx(pnk.p_gen_mw)
    ratio = [g.p_mw / g.avail_mw for g in slack_gens]
    assert ratio[0] == pytest.approx(ratio[1])  # satu faktor yang sama pada seluruh pembangkit bus slack
    # pembangkit non-slack mengikuti penjadwalan pro rata (jumlah beban pulau / kapasitas tersedia total)
    g2 = res.gens["G-02"]
    assert g2.p_mw == pytest.approx(g2.avail_mw * 621.1 / 842.8, rel=2e-3)


def test_pembebanan_cabang_dihitung_dari_aliran_terbesar_terhadap_rating():
    net = init_model()
    res = run_power_flow(net, 2026)
    for key, br in res.branches.items():
        assert br.s_max_mva == pytest.approx(max(np.hypot(br.p_from_mw, br.q_from_mvar), np.hypot(br.p_to_mw, br.q_to_mvar)))
        assert br.loss_mw == pytest.approx(br.p_from_mw + br.p_to_mw)
        assert br.loading_pct == pytest.approx(br.s_max_mva / br.rating_mva * 100)
        assert br.loss_mw >= -1e-9 and br.p_from_mw * br.p_to_mw <= 1e-9  # rugi tidak negatif; daya aktif berlawanan arah di kedua ujung
    assert res.branches["trafo:T-01"].rating_mva == 500.0 and res.branches["line:L-01"].rating_mva == 260.0


def test_level_beban_menskalakan_beban_dan_rugi():
    net = init_model()
    full = run_power_flow(net, 2026)
    half = run_power_flow(net, 2026, PowerFlowOptions(level=0.5))
    assert half.total("load_mw") == pytest.approx(full.total("load_mw") / 2)
    assert half.total("loss_mw") < full.total("loss_mw") / 2  # rugi turun lebih cepat daripada beban (kuadrat arus)
    assert half.meta["level"] == 0.5 and half.level == 0.5


def test_tidak_mengubah_model_dan_hasil_dapat_diulang():
    net = init_model()
    before = net.to_dict()
    now = datetime(2026, 12, 5, 6, 0, 0, tzinfo=timezone.utc)
    a, b = run_power_flow(net, 2030, now=now), run_power_flow(net, 2030, now=now)
    assert net.to_dict() == before
    assert dataclasses.asdict(a) == dataclasses.asdict(b)


# ------------------------------------------------------------------ metadata keterlacakan
def test_metadata_memuat_seluruh_unsur_keterlacakan():
    net = init_model()
    now = datetime(2026, 12, 5, 13, 30, 0, tzinfo=timezone.utc)
    res = run_power_flow(net, 2030, PowerFlowOptions(level=0.9, vm_setpoint=1.02), engine="native", now=now)
    m = res.meta
    assert m["engine"] == "native" and m["engine_version"] and "Newton-Raphson" in m["solver"]
    assert m["tolerance_pu"] == 1e-8 and m["max_iter"] == 30 and m["base_mva"] == 100.0
    assert (m["year"], m["level"], m["growth"]) == (2030, 0.9, 1.225)
    assert m["options"]["vm_setpoint"] == 1.02 and m["options"]["availability"]["bess"] == 0.0
    assert m["options"]["limits"]["v_caution_low"] == 0.95 and m["options"]["dispatch"] is None
    assert m["timestamp"] == "2026-12-05T13:30:00+00:00"
    assert m["model_hash"] == model_hash(net) and len(m["model_hash"]) == 12
    assert any("Pengisian saluran" in a for a in m["assumptions"])
    assert set(m["input_check"]) == {"alarm", "caution", "info"}
    assert sum(m["input_check"].values()) == len(res.issues)
    assert "pandapower" in m["engine_validation"] and "IEEE" in m["engine_validation"]
    assert plain(m)


def test_hash_model_berubah_bila_data_berubah_dan_sama_untuk_salinan():
    net = init_model()
    h = model_hash(net)
    assert model_hash(net.clone()) == h
    net.lines[0].rate = 999.0
    assert model_hash(net) != h
    assert run_power_flow(net, 2026).meta["model_hash"] == model_hash(net)


# ------------------------------------------------------------------ temuan PF05 sampai PF13
def test_pf07_tidak_konvergen_menyebut_bus_tersangka_dan_hasil_parsial():
    net = mini()
    net.loads[0].mw = 4000.0  # jauh melampaui kemampuan saluran
    net.buses.append(Bus("s", "GI S", 150, "Slack", 2000))
    net.buses.append(Bus("t", "GI T", 150, "PQ", 2000))
    net.lines.append(Line("L-2", "s", "t", 150, 10.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    net.gens.append(Gen("G-9", "PLTU S", "coal", 100.0, 2000, None, "s"))
    net.loads.append(Load("D-2", "Beban T", "t", 20.0, 0.95))
    res = run_power_flow(net, 2026)
    assert res.status == "partial"
    bad, good = res.islands[0], res.islands[1]
    assert (bad.status, good.status) == ("not_converged", "solved") and not bad.converged
    assert set(res.buses) == {"s", "t"} and sorted(res.unsolved_buses) == ["a", "b", "c"]
    assert res.unserved_mw == pytest.approx(4000.0)
    pf07 = next(i for i in res.issues if i.rule == "PF07")
    assert pf07.sev == "alarm" and pf07.k == "bus" and pf07.id in ("a", "b", "c") and "galat terbesar" in pf07.det
    assert any("gagal" in line for line in bad.solver_log)
    assert res.issues[0].rule == "PF07"  # temuan terparah paling atas
    assert plain(dataclasses.asdict(res))


def test_pf08_defisit_pembangkitan_pada_slack_pulau_terpisah():
    res = run_power_flow(init_model(), 2026)
    pf08 = [i for i in res.issues if i.rule == "PF08"]
    assert sorted(i.id for i in pf08) == ["ktp", "ptb"] and all(i.sev == "alarm" for i in pf08)
    ktp = next(i for i in pf08 if i.id == "ktp")
    assert "98,5 MW" in ktp.det and "51,0 MW" in ktp.det
    # sistem yang cukup tidak memicu PF08
    assert not [i for i in run_power_flow(mini(), 2026).issues if i.rule == "PF08"]


def test_pf13_slack_menyerap_daya_bila_jadwal_pembangkit_berlebih():
    res = run_power_flow(mini(), 2026, PowerFlowOptions(dispatch={"G-2": 120.0}))
    pf13 = [i for i in res.issues if i.rule == "PF13"]
    assert len(pf13) == 1 and pf13[0].sev == "caution" and pf13[0].id == "a"
    assert res.buses["a"].p_gen_mw < 0 and res.gens["G-1"].p_mw < 0 and res.gens["G-2"].p_mw == 120.0
    assert abs(res.islands[0].balance_error_mw) < 1e-6


def test_pf10_tegangan_rendah_mengikuti_batas_waspada_dan_galat():
    base = run_power_flow(mini(), 2026)
    vb = base.buses["b"].vm_pu
    assert vb < 1.0 and not [i for i in base.issues if i.rule in ("PF10", "PF11")]
    caution = run_power_flow(mini(), 2026, PowerFlowOptions(limits=Limits(v_caution_low=vb + 0.01, v_alarm_low=vb - 0.5)))
    assert [(i.id, i.sev, i.k) for i in caution.issues if i.rule == "PF10"] == [("b", "caution", "bus")]
    assert caution.buses["b"].status == "caution" and caution.buses["a"].status == "ok"
    alarm = run_power_flow(mini(), 2026, PowerFlowOptions(limits=Limits(v_alarm_low=vb + 0.01)))
    assert [(i.id, i.sev) for i in alarm.issues if i.rule == "PF10"] == [("b", "alarm")] and alarm.buses["b"].status == "alarm"
    msg = next(i for i in alarm.issues if i.rule == "PF10")
    assert "rendah" in msg.msg and "pu" in msg.msg and "batas bawah" in msg.det


def test_pf11_tegangan_tinggi_pada_bus_yang_memegang_setpoint():
    lim = Limits(v_caution_high=1.005, v_alarm_high=1.02, v_caution_low=0.0, v_alarm_low=0.0)
    res = run_power_flow(mini(), 2026, PowerFlowOptions(limits=lim))
    pf11 = [i for i in res.issues if i.rule == "PF11"]
    assert sorted(i.id for i in pf11) == ["a", "c"] and all(i.sev == "caution" for i in pf11)  # slack dan PV pada 1,01 pu
    assert res.buses["a"].status == "caution" and res.buses["b"].status == "ok" and "tinggi" in pf11[0].msg
    lim2 = Limits(v_caution_high=1.0, v_alarm_high=1.005, v_caution_low=0.0, v_alarm_low=0.0)
    assert {i.sev for i in run_power_flow(mini(), 2026, PowerFlowOptions(limits=lim2)).issues if i.rule == "PF11"} == {"alarm"}


def test_pf12_pembebanan_mengikuti_ambang_80_dan_100_persen():
    base = run_power_flow(mini(), 2026).branches["line:L-1"]
    for target, sev in ((90.0, "caution"), (120.0, "alarm")):
        net = mini()
        net.lines[0].rate = base.s_max_mva / (target / 100)  # aliran tetap, rating dipilih agar pembebanan = target
        res = run_power_flow(net, 2026)
        br = res.branches["line:L-1"]
        assert br.loading_pct == pytest.approx(target) and br.status == sev
        pf12 = [i for i in res.issues if i.rule == "PF12" and i.id == "L-1"]
        assert len(pf12) == 1 and pf12[0].sev == sev and pf12[0].k == "line" and "terbebani" in pf12[0].msg
        assert res.violations() == pf12
    ok = run_power_flow(mini(), 2026)
    assert ok.branches["line:L-1"].status == "ok" and ok.violations() == []


def test_batas_pembebanan_tepat_100_persen_adalah_galat_dan_80_persen_waspada():
    lim = Limits()
    assert [status_loading(p, lim) for p in (None, 79.99, 80.0, 99.99, 100.0, 140.0)] == [
        "ok", "ok", "caution", "caution", "alarm", "alarm",
    ]


def test_saluran_tanpa_rating_tetap_dihitung_tanpa_pembebanan():
    net = mini()
    net.lines[0].rate = None
    res = run_power_flow(net, 2026)
    br = res.branches["line:L-1"]
    assert res.status == "ok" and br.loading_pct is None and br.rating_mva is None and br.status == "ok"
    assert res.max_loading().id == "T-1"


def test_pulau_tanpa_slack_dan_tanpa_pembangkit_menjadi_hasil_parsial_dengan_beban_tak_terlayani():
    net = mini()
    net.buses[0].tp = "PQ"
    res = run_power_flow(net, 2026)
    assert res.status == "partial" and res.buses == {} and sorted(res.unsolved_buses) == ["a", "b", "c"]
    assert res.unserved_mw == pytest.approx(60.0) and res.islands[0].status == "no_slack"
    assert rules(res) == ["PF05"]
    net2 = mini()
    net2.gens = []
    res2 = run_power_flow(net2, 2026)
    assert res2.islands[0].status == "no_generation" and rules(res2) == ["PF06"] and res2.status == "partial"


def test_data_tidak_lengkap_menghasilkan_status_blocked_tanpa_angka():
    net = mini()
    net.trafos[0].vk = None
    res = run_power_flow(net, 2026, engine="native")
    assert res.status == "blocked" and res.buses == {} and res.branches == {} and res.gens == {} and res.islands == []
    assert rules(res) == ["PF01"] and res.meta["engine"] == "native" and res.meta["model_hash"]
    assert res.min_voltage() is None and res.max_loading() is None


def test_temuan_diurutkan_dari_yang_terparah():
    res = run_power_flow(init_model(), 2030)
    order = {"alarm": 3, "caution": 2, "info": 1}
    ranks = [order[i.sev] for i in res.issues]
    assert ranks == sorted(ranks, reverse=True)
    assert {"PF03", "PF08", "PF10"} <= {i.rule for i in res.issues}


def test_pf03_info_tidak_mempengaruhi_status_ok():
    res = run_power_flow(init_model(), 2035)
    assert res.status == "ok" and any(i.rule == "PF03" for i in res.issues)


# ------------------------------------------------------------------ pemilihan mesin
def test_daftar_mesin_dan_pemilihan():
    info = {e["id"]: e for e in engine_info()}
    assert info["native"]["available"] and info["native"]["version"]
    assert set(info) == set(ENGINES)
    assert get_engine("native").id == "native"
    with pytest.raises(EngineError, match="tidak dikenal"):
        get_engine("tidak-ada")
    with pytest.raises(EngineError):
        run_power_flow(mini(), 2026, engine="tidak-ada")


class StubEngine:
    id, name, version, solver = "stub", "Mesin uji", "9.9", "Newton bawaan, dibungkus"

    def __init__(self, fail=False, fake_nonconverge=False):
        self.fail, self.fake = fail, fake_nonconverge
        self.calls = 0

    def available(self):
        return True

    def solve(self, case, tol, max_iter):
        self.calls += 1
        if self.fail:
            raise RuntimeError("meledak")
        if self.fake:
            return RawSolution(False, np.full(case.n, np.nan + 0j), 3, 0.25, ["tidak konvergen"], 1, "tidak konvergen")
        return solve_newton(case, tol, max_iter)


def test_mesin_kustom_dipakai_dan_dicatat_pada_metadata():
    stub = StubEngine()
    res = run_power_flow(mini(), 2026, engine=stub)
    assert stub.calls == 1 and res.status == "ok"
    assert (res.meta["engine"], res.meta["engine_version"], res.meta["solver"]) == ("stub", "9.9", stub.solver)


def test_galat_pada_mesin_dilaporkan_sebagai_pf07_bukan_melempar():
    res = run_power_flow(mini(), 2026, engine=StubEngine(fail=True))
    assert res.status == "partial" and res.islands[0].status == "not_converged" and rules(res) == ["PF07"]
    # pesan mentah mesin hanya di log solver, bukan di temuan
    assert "meledak" not in res.issues[0].msg + res.issues[0].det and "log solver" in res.issues[0].det
    assert any("meledak" in line for line in res.islands[0].solver_log)
    res2 = run_power_flow(mini(), 2026, engine=StubEngine(fake_nonconverge=True))
    assert rules(res2) == ["PF07"] and res2.islands[0].iterations == 3 and res2.islands[0].residual_pu == 0.25


def test_toleransi_dan_iterasi_maksimum_diteruskan_ke_mesin():
    seen = {}

    class Spy(StubEngine):
        def solve(self, case, tol, max_iter):
            seen.update(tol=tol, max_iter=max_iter)
            return super().solve(case, tol, max_iter)

    run_power_flow(mini(), 2026, PowerFlowOptions(tolerance=1e-6, max_iter=12), engine=Spy())
    assert seen == dict(tol=1e-6, max_iter=12)


# ------------------------------------------------------------------ perbandingan silang dengan pandapower
@pytest.fixture(scope="module")
def pandapower_engine():
    pytest.importorskip("pandapower")
    return get_engine("pandapower")


@pytest.mark.parametrize("year", [2026, 2030, 2035])
def test_model_contoh_native_sama_dengan_pandapower(pandapower_engine, year):
    net = init_model()
    # batas Q aktif (spec §18.2): native tidak memberlakukan batas Q, jadi keduanya dibandingkan tanpa batas Q
    a = run_power_flow(net, year, PowerFlowOptions(enforce_q_limits=False), engine="native")
    b = run_power_flow(net, year, PowerFlowOptions(enforce_q_limits=False), engine=pandapower_engine)
    assert a.status == b.status == "ok" and set(a.buses) == set(b.buses)
    assert b.meta["engine"] == "pandapower" and b.meta["engine_version"]
    assert max(abs(a.buses[k].vm_pu - b.buses[k].vm_pu) for k in a.buses) < 1e-8
    assert max(abs(a.buses[k].va_deg - b.buses[k].va_deg) for k in a.buses) < 1e-6
    assert a.total("loss_mw") == pytest.approx(b.total("loss_mw"), abs=1e-6)
    assert max(abs(a.gens[k].p_mw - b.gens[k].p_mw) for k in a.gens) < 1e-5
    assert max(abs(a.gens[k].q_mvar - b.gens[k].q_mvar) for k in a.gens) < 1e-5
    for k in a.branches:
        x, y = a.branches[k], b.branches[k]
        assert abs(x.p_from_mw - y.p_from_mw) < 1e-5 and abs(x.q_from_mvar - y.q_from_mvar) < 1e-5
        assert abs(x.p_to_mw - y.p_to_mw) < 1e-5 and abs(x.q_to_mvar - y.q_to_mvar) < 1e-5
    assert rules(a) == rules(b)


@pytest.mark.parametrize("name", ["ieee9", "wscc9", "ieee14", "ieee30"])
def test_kasus_acuan_native_sama_dengan_adapter_pandapower(pandapower_engine, name):
    case = load_case(name)
    a = solve_newton(case)
    b = pandapower_engine.solve(case, 1e-8, 30)
    assert a.converged and b.converged
    assert np.abs(a.v - b.v).max() < 1e-7
    assert b.residual < 1e-8  # tegangan pandapower memenuhi persamaan NUSAGRID


def test_lima_bus_dengan_tap_dan_pergeseran_fase_native_sama_dengan_pandapower(pandapower_engine):
    case = five_bus()
    a, b = solve_newton(case), pandapower_engine.solve(case, 1e-8, 30)
    assert a.converged and b.converged and np.abs(a.v - b.v).max() < 1e-7
    # pergeseran fase benar-benar berpengaruh: tanpa pergeseran, sudut berbeda
    shifted = np.degrees(np.angle(a.v))
    case0 = five_bus()
    case0.shift[:] = 0.0
    assert np.abs(np.degrees(np.angle(solve_newton(case0).v)) - shifted).max() > 0.5


def test_adapter_melaporkan_tidak_konvergen_tanpa_melempar(pandapower_engine):
    from engine_cases import two_bus

    raw = pandapower_engine.solve(two_bus(900.0), 1e-8, 30)
    assert not raw.converged and raw.message and not np.any(np.isfinite(raw.v.real))
    res = run_power_flow(
        Network(
            buses=[Bus("a", "A", 150, "Slack", 2000), Bus("b", "B", 150, "PQ", 2000)],
            lines=[Line("L-1", "a", "b", 150, 100.0, "hawk", 0.1, 0.4, 200.0, 2000, 1)],
            gens=[Gen("G-1", "PLTU", "coal", 100.0, 2000, None, "a")],
            loads=[Load("D-1", "Beban", "b", 9000.0, 0.9)],
        ),
        2026,
        engine=pandapower_engine,
    )
    assert res.status == "partial" and rules(res) == ["PF07"]


# ------------------------------------------------------------------ batas Q, tap, cek silang, nilai tipikal (tahap 1)
class RawEngine(StubEngine):
    """Mesin Newton bawaan yang menambahkan keluaran `limited` dan `crosscheck` pada hasil mentah."""

    def __init__(self, limited=None, crosscheck=None):
        super().__init__()
        self.limited, self.crosscheck = limited, crosscheck

    def solve(self, case, tol, max_iter):
        sol = super().solve(case, tol, max_iter)
        if self.limited:
            sol.limited = {case.bus_ids.index(b): side for b, side in self.limited.items()}
        sol.crosscheck = self.crosscheck
        return sol


def test_hasil_pembangkit_memuat_batas_q():
    res = run_power_flow(init_model(), 2026, engine="native")
    assert res.gens
    for g in res.gens.values():
        assert g.q_min < g.q_max and g.at_q_limit == ""
    assert any(g.vset is not None for g in res.gens.values())


def test_pf14_dari_raw_limited():
    res = run_power_flow(mini(), 2026, engine=RawEngine(limited={"c": "max"}))
    pf14 = [i for i in res.issues if i.rule == "PF14"]
    assert len(pf14) == 1 and pf14[0].sev == "info" and pf14[0].id == "G-2"
    assert "maks" in pf14[0].msg + pf14[0].det
    assert res.gens["G-2"].at_q_limit == "max" and res.gens["G-1"].at_q_limit == ""


@pytest.mark.parametrize("bus", ["b", 1])
def test_pf15_saat_cek_silang_gagal(bus):
    cc = {"dv_pu": 3e-4, "dva_deg": 0.01, "bus": bus, "ok": False, "engine": "pandapower"}
    res = run_power_flow(mini(), 2026, engine=RawEngine(crosscheck=cc))
    pf15 = [i for i in res.issues if i.rule == "PF15"]
    assert len(pf15) == 1 and pf15[0].sev == "caution" and "b" in pf15[0].msg + pf15[0].det
    assert res.meta["crosscheck"]["ok"] is False
    ok = dict(cc, ok=True)
    res = run_power_flow(mini(), 2026, engine=RawEngine(crosscheck=ok))
    assert "PF15" not in rules(res) and res.meta["crosscheck"]["ok"] is True


class PerIslandCC(StubEngine):
    """Mesin Newton bawaan dengan hasil cek silang per pulau (kunci: bus pertama pulau)."""

    def __init__(self, by_bus):
        super().__init__()
        self.by_bus = by_bus

    def solve(self, case, tol, max_iter):
        sol = super().solve(case, tol, max_iter)
        sol.crosscheck = dict(self.by_bus[case.bus_ids[0]])
        return sol


def two_islands() -> Network:
    net = mini()
    net.buses += [Bus("x", "GI X", 150, "Slack", 2000), Bus("y", "GI Y", 150, "PQ", 2000)]
    net.lines.append(Line("L-2", "x", "y", 150, 30.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    net.gens.append(Gen("G-9", "PLTU X", "coal", 80.0, 2000, None, "x"))
    net.loads.append(Load("D-9", "Beban Y", "y", 20.0, 0.9))
    return net


def test_cek_silang_banyak_pulau_menunjuk_bus_pulau_yang_gagal():
    """Bus cek silang pada metadata diambil dari pulau yang gagal, bukan dari pulau lolos dengan |dV| lebih besar;
    di antara pulau yang gagal dipakai skor ternormalisasi yang sama dengan pp_pf (|dV|/1e-6, sudut/1e-4)."""
    from nusagrid.core.validate import components

    net = two_islands()
    first = {isl[0] for isl in components(net, 2026)}
    a, x = sorted(first)  # "a" (pulau model mini) dan "x"
    passing = {"dv_pu": 9e-7, "dva_deg": 0.0, "bus": "b", "ok": True, "engine": "native"}
    failing = {"dv_pu": 1e-9, "dva_deg": 5e-3, "bus": "y", "ok": False, "engine": "native"}
    res = run_power_flow(net, 2026, engine=PerIslandCC({a: passing, x: failing}))
    cc = res.meta["crosscheck"]
    assert cc["ok"] is False and cc["bus"] == "y"
    assert [i.id for i in res.issues if i.rule == "PF15"] == ["y"]
    # dua pulau gagal: sudut 50x batas lebih parah daripada |dV| 3x batas
    worse = {"dv_pu": 3e-6, "dva_deg": 0.0, "bus": "b", "ok": False, "engine": "native"}
    res = run_power_flow(net, 2026, engine=PerIslandCC({a: worse, x: failing}))
    assert res.meta["crosscheck"]["bus"] == "y"
    # pembanding yang tidak konvergen (tanpa selisih) tetap dianggap paling parah
    none = {"dv_pu": None, "dva_deg": None, "bus": "b", "ok": False, "engine": "native", "reason": "native tidak konvergen"}
    res = run_power_flow(net, 2026, engine=PerIslandCC({a: none, x: failing}))
    assert res.meta["crosscheck"]["bus"] == "b" and res.meta["crosscheck"]["reason"] == "native tidak konvergen"


def test_pf18_nilai_tipikal():
    res = run_power_flow(mini(), 2026, engine="native")
    pf18 = [i for i in res.issues if i.rule == "PF18"]
    t1 = [i for i in pf18 if i.k == "trafo" and i.id == "T-1"]
    assert len(t1) == 1 and t1[0].sev == "info" and "Vkr" in t1[0].det
    # Q min/maks hanya dicatat untuk pembangkit pengatur di bus PV, bukan di bus slack
    assert not any(i.id == "G-1" and "Q" in i.det for i in pf18)
    assert any(i.id == "G-2" and "Q maks" in i.det for i in pf18)
    assert res.meta["options"]["enforce_q_limits"] is True and res.meta["options"]["f_hz"] == 50.0


def test_tap_efektif_pada_hasil_cabang():
    net = mini()
    assert run_power_flow(net, 2026, engine="native").branches["trafo:T-1"].tap_pos is None
    net.trafos[0].tap_neutral = 5
    res = run_power_flow(net, 2026, engine="native")
    assert res.branches["trafo:T-1"].tap_pos == 5 and res.branches["line:L-1"].tap_pos is None
    net.trafos[0].tap_pos = 6
    assert run_power_flow(net, 2026, engine="native").branches["trafo:T-1"].tap_pos == 6


# ---------------------------------------------------------------- tahap 3: PF16 untuk semua kontrol, opsi di metadata
def _net_kontrol(**tr) -> Network:
    """Slack s, PV a (batas Q, bobot slack), bus beban d dengan shunt terkendali, dan trafo OLTC d -> e (20 kV)."""
    from nusagrid.core.model import Cap, Trafo

    kw = dict(
        vkr=0.4, kv_hv=150.0, kv_lv=20.0, tap_side="hv", tap_pos=0.0, tap_neutral=0.0, tap_min=-9.0, tap_max=9.0,
        tap_step=1.25, oltc=True, ctrl_vmin=0.985, ctrl_vmax=1.015,
    )
    kw.update(tr)
    return Network(
        buses=[
            Bus("s", "GI Sumber", 150, "Slack", 2000), Bus("a", "GI A", 150, "PV", 2000),
            Bus("d", "GI Beban", 150, "PQ", 2000), Bus("e", "GD Beban", 20, "PQ", 2000),
        ],
        lines=[
            Line("L-1", "s", "a", 150, 40.0, "hawk", 0.12, 0.42, 300.0, 2000, 1, c=9.0),
            Line("L-2", "a", "d", 150, 50.0, "hawk", 0.12, 0.42, 300.0, 2000, 1, c=9.0),
        ],
        trafos=[Trafo("T-1", "Trafo GI", "d", "e", 60.0, 12.0, 2000, **kw)],
        gens=[
            Gen("G-S", "PLTU Sumber", "coal", 500.0, 2000, None, "s", slack_w=1.0),
            Gen("G-A", "PLTU A", "coal", 200.0, 2000, None, "a", p=50.0, vset=1.01, qmin=-50.0, qmax=50.0, slack_w=1.0),
        ],
        loads=[Load("D-1", "Beban", "d", 80.0, 0.9), Load("D-2", "Beban 20 kV", "e", 30.0, 0.9)],
        caps=[Cap("K-1", "Shunt GI Beban", "d", 10.0, 2000, steps=4, step=1, ctrl=True, ctrl_vmin=0.99, ctrl_vmax=1.03)],
    )


def test_pf16_native_menyebut_kontrol_yang_tidak_dijalankan():
    # tahap 2 deret waktu: native menjalankan batas Q, OLTC, dan shunt; PF16 hanya menyebut slack terdistribusi
    net = _net_kontrol()
    res = run_power_flow(net, 2026, PowerFlowOptions(distributed_slack=True), engine="native")
    assert res.status == "ok" and res.buses
    (pf16,) = [i for i in res.issues if i.rule == "PF16"]
    assert pf16.sev == "caution" and pf16.msg == "Kontrol otomatis tidak dijalankan"
    assert "slack terdistribusi" in pf16.det
    for name in ("batas daya reaktif", "OLTC", "kendali tingkat shunt"):
        assert name not in pf16.det, name  # dijalankan mesin native
    assert "pandapower" in pf16.det
    # slack tunggal: P pembangkit PV tetap pada P terjadwal
    assert res.gens["G-A"].p_mw == 50.0
    # asumsi hasil mencatat status setiap kontrol
    (line,) = [a for a in res.meta["assumptions"] if a.startswith("Kontrol otomatis")]
    assert line.count("tidak dijalankan mesin native") == 1 and "batas daya reaktif diberlakukan" in line
    assert "slack terdistribusi tidak dijalankan mesin native" in line
    # judul PF16 pada daftar kode
    from nusagrid.engine.convert import RULES

    assert RULES["PF16"] == ("caution", "Kontrol otomatis tidak dijalankan")


def test_pf16_hanya_menyebut_kontrol_yang_diminta_dan_berdata():
    net = _net_kontrol()
    # tahap 2 deret waktu: OLTC dan shunt dijalankan native, jadi tidak disebut PF16
    opt = PowerFlowOptions(enforce_q_limits=False, tap_control=True, shunt_control=True, distributed_slack=False)
    assert "PF16" not in rules(run_power_flow(net, 2026, opt, engine="native"))
    off = PowerFlowOptions(enforce_q_limits=False, tap_control=False, shunt_control=False, distributed_slack=True)
    net.gens[0].slack_w = net.gens[1].slack_w = None  # slack terdistribusi diminta tetapi tanpa bobot: tidak disebut
    assert "PF16" not in rules(run_power_flow(net, 2026, off, engine="native"))


def test_pf21_kontrol_hanya_bila_kontrol_dijalankan():
    """Data OLTC tidak lengkap dilaporkan PF21 hanya bila OLTC benar-benar dijalankan (opsi aktif dan mesinnya
    menjalankan OLTC; sejak tahap 2 deret waktu juga mesin native). Bila opsinya mati, dilewati tanpa temuan."""
    net = _net_kontrol(tap_max=None)
    native = run_power_flow(net, 2026, PowerFlowOptions(), engine="native")
    assert [i.id for i in native.issues if i.rule == "PF21"] == ["T-1"] and "PF16" not in rules(native)
    off = run_power_flow(net, 2026, PowerFlowOptions(tap_control=False, shunt_control=False, enforce_q_limits=False), engine="native")
    assert "PF21" not in rules(off) and "PF16" not in rules(off)
    assert [i.id for i in build_plan(net, 2026, PowerFlowOptions()).issues if i.rule == "PF21"] == ["T-1"]
    assert not [i for i in build_plan(net, 2026, PowerFlowOptions(), run_controls=False).issues if i.rule == "PF21"]
    assert not [i for i in build_plan(net, 2026, PowerFlowOptions(tap_control=False)).issues if i.rule == "PF21"]


def test_opsi_kontrol_masuk_meta():
    opt = PowerFlowOptions(tap_control=False, shunt_control=False, distributed_slack=True, enforce_q_limits=False)
    mo = run_power_flow(_net_kontrol(), 2026, opt, engine="native").meta["options"]
    assert (mo["tap_control"], mo["shunt_control"], mo["distributed_slack"], mo["enforce_q_limits"]) == (False, False, True, False)
    mo = run_power_flow(_net_kontrol(), 2026, engine="native").meta["options"]
    assert (mo["tap_control"], mo["shunt_control"], mo["distributed_slack"], mo["enforce_q_limits"]) == (True, True, False, True)

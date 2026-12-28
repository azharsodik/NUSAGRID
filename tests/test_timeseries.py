"""Mesin deret waktu (engine/timeseries.py): satu jam sama dengan aliran daya biasa yang setara, awal hangat, neraca
energi, pembangkit berprofil di bus slack, pulau yang tidak dihitung, pembangkitan berlebih (TS04), jam gagal (TS03),
normalisasi profil (TS06), dispatch yang diabaikan, slack terdistribusi (TS05), kendali OLTC dan shunt per jam (TS07),
statistik per elemen, dan batal."""
import dataclasses

import numpy as np
import pytest

from nusagrid.core.model import Bus, Gen, Line, Load, Network
from nusagrid.core.profiles import HOURS, TYPICAL, Profile, hour_label, hourly
from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions, run_power_flow
from nusagrid.engine.external import PandapowerEngine
from nusagrid.engine.timeseries import PERIODS, TimeSeriesOptions, run_time_series, ts_is_current

YEAR = 2026
# Profil beban model: bentuk tip-campuran (puncak 1,0 pukul 19:00 hari kerja Oktober)
CAMPURAN = TYPICAL["tip-campuran"]


def model_profile(scale: float = 1.0, pid: str = "beban-x") -> Profile:
    return Profile(pid, "Beban X", "beban", day=tuple(tuple(v * scale for v in row) for row in CAMPURAN.day),
                   month=CAMPURAN.month)


def two_islands(**kw) -> Network:
    """Dua pulau. Pulau 1: slack a (PLTU), bus PV b dengan PLTS (tip-pv), bus c dengan beban ZIP. Pulau 2: slack d
    (PLTD) dan beban e. Semua beban memakai profil model beban-x (load_prof)."""
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PV", 2000), Bus("c", "GI C", 150, "PQ", 2000),
               Bus("d", "GI D", 150, "Slack", 2000), Bus("e", "GI E", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 200.0, 2000), Line("L2", "b", "c", 150, 40.0, None, 0.1, 0.4, 150.0, 2000),
               Line("L3", "d", "e", 150, 20.0, None, 0.1, 0.4, 100.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 200.0, 2000, None, "a"), Gen("PV1", "PLTS B", "solar", 60.0, 2000, None, "b"),
              Gen("G3", "PLTD D", "diesel", 80.0, 2000, None, "d")],
        loads=[Load("D1", "Beban C", "c", 80.0, 0.9, zp=30.0, ip=20.0), Load("D2", "Beban B", "b", 20.0, 0.95),
               Load("D3", "Beban E", "e", 40.0, 0.95)],
        caps=[],
        growth={YEAR: 1.0},
    )
    net.profiles = {"beban-x": model_profile()}
    net.load_prof = "beban-x"
    for k, v in kw.items():
        setattr(net, k, v)
    return net


def col(ids, x) -> int:
    return list(ids).index(x)


def ts(net, start=0, hours=24, pf=None, curtail=True, **kw):
    opt = TimeSeriesOptions(start=start, hours=hours, pf=pf or PowerFlowOptions(), curtail=curtail)
    return run_time_series(net, YEAR, opt, **kw)


def rules(res, rule) -> list:
    return [i for i in res.issues if i.rule == rule]


def test_periode():
    assert PERIODS == (("day", "Hari", 24), ("week", "Minggu", 168), ("year", "Tahun", 8760))


def test_satu_jam_sama_dengan_aliran_daya():
    net = two_islands()
    res = ts(net, start=0, hours=24)
    load = hourly(net.profiles["beban-x"], YEAR)
    pv = hourly(TYPICAL["tip-pv"], YEAR)
    for t in (10, 12, 14):
        assert pv[t] > 0.3
        pf = run_power_flow(net, YEAR, PowerFlowOptions(level=float(load[t]), dispatch={"PV1": 60.0 * float(pv[t])}, engine="native"))
        assert pf.status == "ok"
        for b, r in pf.buses.items():
            assert res.vm[t, col(res.bus_ids, b)] == pytest.approx(r.vm_pu, abs=1e-6)
        for key, br in pf.branches.items():
            assert res.loading[t, col(res.branch_keys, key)] == pytest.approx(br.loading_pct, abs=1e-4)
        for g, gr in pf.gens.items():
            assert res.gen_p[t, col(res.gen_ids, g)] == pytest.approx(gr.p_mw, abs=1e-6)
        assert res.loss_mw[t] == pytest.approx(pf.total("loss_mw"), abs=1e-6)
        assert res.load_mw[t] == pytest.approx(pf.total("load_mw"), abs=1e-6)
    assert res.ok.all() and res.status != "error"
    assert res.meta["engine"] == "native"
    assert res.profiles["load:D1"] == ("beban-x", "model")
    assert res.profiles["gen:PV1"] == ("tip-pv", "tipikal")
    assert "gen:G1" not in res.profiles
    assert res.vm.dtype == np.float32 and res.loading.dtype == np.float32 and res.gen_p.dtype == np.float64
    assert res.vm.shape == (24, 5) and res.loading.shape == (24, 3) and res.gen_p.shape == (24, 3)


def test_awal_hangat_tidak_mengubah_hasil():
    net = two_islands()
    day = ts(net, start=0, hours=24)
    for t in (3, 12, 19):
        one = ts(net, start=t, hours=1)
        assert one.hours == 1 and one.start == t
        np.testing.assert_allclose(day.vm[t], one.vm[0], atol=1e-6)
        np.testing.assert_allclose(day.gen_p[t], one.gen_p[0], atol=1e-6)


def test_neraca_energi():
    res = ts(two_islands(), start=0, hours=48)
    gen = np.nansum(res.gen_p, axis=1) + res.rest_mw
    need = res.load_mw + res.loss_mw
    np.testing.assert_allclose(gen, need, rtol=1e-6)
    assert gen.sum() == pytest.approx(need.sum(), rel=1e-6)
    assert np.all(res.loss_mw > 0)


def slack_pv(with_coal: bool = True) -> Network:
    gens = [Gen("PV1", "PLTS A", "solar", 50.0, 2000, None, "a")]
    if with_coal:
        gens.insert(0, Gen("G1", "PLTU A", "coal", 100.0, 2000, None, "a"))
    return Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 200.0, 2000)],
        gens=gens, loads=[Load("D1", "Beban B", "b", 60.0, 0.9)], trafos=[], caps=[], growth={YEAR: 1.0},
    )


def test_pv_di_bus_slack():
    pv = hourly(TYPICAL["tip-pv"], YEAR)[:24]
    res = ts(slack_pv(), hours=24)
    assert res.ok.all()
    p_pv = res.gen_p[:, col(res.gen_ids, "PV1")]
    np.testing.assert_allclose(p_pv, 50.0 * pv, atol=1e-9)
    assert p_pv.sum() == pytest.approx(50.0 * pv.sum())
    slack_total = res.load_mw + res.loss_mw  # satu-satunya bus pembangkit adalah slack
    np.testing.assert_allclose(res.gen_p[:, col(res.gen_ids, "G1")], slack_total - p_pv, atol=1e-6)
    np.testing.assert_allclose(res.rest_mw, 0.0, atol=1e-12)

    alone = ts(slack_pv(with_coal=False), hours=24)
    assert alone.ok.all()
    np.testing.assert_allclose(alone.gen_p[:, col(alone.gen_ids, "PV1")], 50.0 * pv, atol=1e-9)
    np.testing.assert_allclose(alone.rest_mw, alone.load_mw + alone.loss_mw - 50.0 * pv, atol=1e-6)


def test_model_contoh_tanpa_profil():
    net = init_model()
    res = run_time_series(net, YEAR, TimeSeriesOptions(start=0, hours=24))
    assert res.status != "error"
    bm = net.bus_map()
    live = [i for i, b in enumerate(res.bus_ids) if bm[b].cod <= YEAR]
    assert not np.isnan(res.vm[:, live]).any()
    dead = [i for i, b in enumerate(res.bus_ids) if bm[b].cod > YEAR]
    assert np.isnan(res.vm[:, dead]).all()
    n_loads = sum(1 for d in net.loads if bm[d.bus].cod <= YEAR)
    assert sum(1 for k in res.profiles if k.startswith("load:")) == n_loads
    assert all(v == ("tip-campuran", "tipikal") for k, v in res.profiles.items() if k.startswith("load:"))
    ts01 = rules(res, "TS01")
    assert len(ts01) == 1 and ts01[0].sev == "info" and f"{n_loads} beban" in ts01[0].msg
    assert "tip-campuran" in ts01[0].det
    assert ts_is_current(res, net, YEAR, 0, 24)
    assert not ts_is_current(res, net, YEAR, 24, 24) and not ts_is_current(res, net, 2030, 0, 24)
    net.loads[0].mw = (net.loads[0].mw or 0) + 1.0
    assert not ts_is_current(res, net, YEAR, 0, 24)
    assert res.meta["elapsed_s"] >= 0 and res.meta["model_hash"]


def test_pulau_tanpa_pembangkit():
    net = two_islands()
    net.gens = [g for g in net.gens if g.id != "G3"]  # pulau d-e tanpa pembangkit
    res = ts(net, hours=6)
    assert rules(res, "PF06")
    assert res.status == "error"
    for b in ("d", "e"):
        assert np.isnan(res.vm[:, col(res.bus_ids, b)]).all()
    assert np.isnan(res.loading[:, col(res.branch_keys, "line:L3")]).all()
    for b in ("a", "b", "c"):
        assert np.isfinite(res.vm[:, col(res.bus_ids, b)]).all()
    assert res.ok.all()

    net.buses[0].tp = "PQ"  # pulau a-b-c tanpa slack (PF05) dan d-e tanpa pembangkit: tidak ada yang dihitung
    res = ts(net, hours=3)
    assert res.status == "error" and rules(res, "PF05") and np.isnan(res.vm).all() and not res.ok.any()

    net = two_islands()
    net.lines[0].x = None  # data tidak lengkap: rencana terblokir
    res = ts(net, hours=3)
    assert res.status == "error" and rules(res, "PF01") and np.isnan(res.vm).all() and not res.ok.any()


def test_pv_berlebih_ts04():
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 300.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 10.0, 2000, None, "a"), Gen("PV1", "PLTS B", "solar", 100.0, 2000, None, "b")],
        loads=[Load("D1", "Beban B", "b", 20.0, 0.9)], trafos=[], caps=[], growth={YEAR: 1.0},
    )
    res = ts(net, hours=24, curtail=False)  # dengan pembatasan: tests/test_ts_curtail.py
    assert res.ok.all()
    ts04 = rules(res, "TS04")
    assert len(ts04) == 1 and ts04[0].sev == "caution"
    slack = res.gen_p[:, col(res.gen_ids, "G1")]
    over = int(np.sum(slack < -9.0 - 1e-6))  # kapasitas tersedia PLTU 10 x 0,9
    assert over > 0 and f"{over} jam" in ts04[0].det
    first = int(np.flatnonzero(slack < -9.0 - 1e-6)[0])
    assert hour_label(YEAR, first) in ts04[0].det
    gen = np.nansum(res.gen_p, axis=1) + res.rest_mw
    np.testing.assert_allclose(gen, res.load_mw + res.loss_mw, rtol=1e-6)


def test_jam_gagal_ts03():
    vals = np.full(HOURS, 0.1)
    vals[19] = 1.0  # puncak hanya pada jam 19
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 100.0, None, 0.1, 0.4, 300.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 2000.0, 2000, None, "a")],
        loads=[Load("D1", "Beban B", "b", 1000.0, 1.0, prof="puncak")], trafos=[], caps=[], growth={YEAR: 1.0},
    )
    net.profiles = {"puncak": Profile("puncak", "Puncak", "beban", hours=tuple(vals))}
    res = ts(net, hours=24)
    assert not res.ok[19] and res.ok[np.arange(24) != 19].all()
    assert np.isnan(res.vm[19]).all() and np.isfinite(res.vm[20]).all()
    assert np.isnan(res.loss_mw[19]) and np.isfinite(res.loss_mw[18])
    ts03 = rules(res, "TS03")
    assert len(ts03) == 1 and ts03[0].sev == "caution"
    assert hour_label(YEAR, 19) in ts03[0].det and "1 jam" in ts03[0].det
    assert res.status == "warning"


def test_ts06_normalisasi():
    net = two_islands()
    base = ts(net, hours=24)
    net.profiles = {"beban-x": model_profile(250.0)}
    big = ts(net, hours=24)
    np.testing.assert_allclose(big.vm, base.vm, atol=1e-9)
    np.testing.assert_allclose(big.gen_p, base.gen_p, atol=1e-6)
    ts06 = rules(big, "TS06")
    assert len(ts06) == 1 and "250" in ts06[0].det and "beban-x" in ts06[0].det
    assert not rules(base, "TS06")


def test_ts02_profil_tidak_dikenal():
    net = two_islands()
    net.loads[0].prof = "tidak-ada"
    net.gens[0].prof = "tip-campuran"  # profil beban pada pembangkit: jenis tidak cocok
    net.gens.append(Gen("B1", "BESS A", "bess", 20.0, 2000, None, "a", prof="beban-x"))
    res = ts(net, hours=2)
    ts02 = {i.id: i for i in rules(res, "TS02")}
    assert set(ts02) == {"D1", "G1", "B1"}
    assert res.profiles["load:D1"] == ("tip-campuran", "tidak-dikenal")
    assert "gen:G1" not in res.profiles and "gen:B1" not in res.profiles
    assert np.allclose(res.gen_p[:, col(res.gen_ids, "B1")], 0.0)


def test_dispatch_diabaikan_dicatat():
    from engine_cases import mini

    net = mini()
    net.growth = {YEAR: 1.0}
    plain = ts(net, hours=6)
    assert not rules(plain, "TS05")
    assert not any("dispatch" in a.lower() and "diabaikan" in a for a in plain.assumptions)
    res = ts(net, hours=6, pf=PowerFlowOptions(dispatch={"G-2": 10.0}))
    np.testing.assert_allclose(res.vm, plain.vm, atol=0)
    np.testing.assert_allclose(res.gen_p, plain.gen_p, atol=0)
    assert any("dispatch" in a.lower() and "diabaikan" in a for a in res.assumptions)


def test_ts05_hanya_slack_terdistribusi():
    """OLTC dan shunt terkendali dijalankan per jam (tanpa TS05); TS05 kini hanya untuk slack terdistribusi."""
    from engine_cases import mini

    net = mini()
    net.growth = {YEAR: 1.0}
    net.trafos[0].oltc = True
    net.caps[0].ctrl = True
    assert not rules(ts(net, hours=6), "TS05")
    net.gens[0].slack_w = net.gens[1].slack_w = 1.0
    assert not rules(ts(net, hours=6), "TS05")  # opsi slack terdistribusi mati
    res = ts(net, hours=6, pf=PowerFlowOptions(distributed_slack=True))
    (ts05,) = rules(res, "TS05")
    assert ts05.sev == "info" and "slack terdistribusi" in ts05.det
    assert "OLTC" not in ts05.det and "shunt" not in ts05.det


def test_minggu_terpotong_di_akhir_tahun():
    res = ts(two_islands(), start=HOURS - 24, hours=168)
    assert res.hours == 24 and res.vm.shape[0] == 24
    assert any("8.759" in a or "31 Des" in a for a in res.assumptions)


def test_batal():
    calls = []

    def progress(done, total):
        calls.append((done, total))

    res = ts(two_islands(), hours=24, progress=progress, cancel=lambda: len(calls) >= 3)
    assert res is None
    assert len(calls) == 3 and calls[-1] == (3, 24)
    done = []
    res = ts(two_islands(), hours=5, progress=lambda d, n: done.append(d))
    assert res is not None and done[-1] == 5


def test_model_tidak_berubah():
    net = two_islands()
    before = dataclasses.asdict(net.loads[0]), net.to_dict()
    ts(net, hours=3)
    assert (dataclasses.asdict(net.loads[0]), net.to_dict()) == before


def test_topologi_saklar_dan_trafo3():
    """Bus anggota saklar mendapat |V| wakilnya, belitan trafo tiga belitan berkunci trafo3:<id>:<sisi>, dan bus
    bintang tidak dicatat; satu jam tetap sama dengan aliran daya biasa."""
    from engine_cases import topo_net

    net = topo_net()
    res = ts(net, hours=24)
    assert res.ok.all() and res.vm.shape[1] == len(net.buses)
    assert {"trafo3:T3-01:hv", "trafo3:T3-01:mv", "trafo3:T3-01:lv"} <= set(res.branch_keys)
    assert res.vm[:, col(res.bus_ids, "M2")].tolist() == res.vm[:, col(res.bus_ids, "M")].tolist()
    t = 19
    level = float(hourly(TYPICAL["tip-campuran"], YEAR)[t])
    pf = run_power_flow(net, YEAR, PowerFlowOptions(level=level, engine="native"))
    for b, r in pf.buses.items():
        assert res.vm[t, col(res.bus_ids, b)] == pytest.approx(r.vm_pu, abs=1e-6)
    for key, br in pf.branches.items():
        if br.loading_pct is not None:
            assert res.loading[t, col(res.branch_keys, key)] == pytest.approx(br.loading_pct, abs=1e-4)
    for g, gr in pf.gens.items():
        assert res.gen_p[t, col(res.gen_ids, g)] == pytest.approx(gr.p_mw, abs=1e-6)


def test_bess_di_bus_slack_tetap_nol():
    """BESS tanpa profil di bus slack tetap 0 MW (Ketetapan 4); P slack sisa menjadi slack/selisih bila tidak ada
    pembangkit tanpa profil lain di bus itu."""
    net = slack_pv(with_coal=False)
    net.gens.append(Gen("B1", "BESS A", "bess", 20.0, 2000, None, "a"))
    res = ts(net, hours=24)
    assert res.ok.all()
    np.testing.assert_array_equal(res.gen_p[:, col(res.gen_ids, "B1")], 0.0)
    pv = 50.0 * hourly(TYPICAL["tip-pv"], YEAR)[:24]
    np.testing.assert_allclose(res.rest_mw, res.load_mw + res.loss_mw - pv, atol=1e-6)
    assert np.abs(res.rest_mw).max() > 1.0


def mixed() -> Network:
    """Satu pulau dengan pertumbuhan 1,3, tiga profil beban (model, tip-rumah, tip-industri) dan beban ZIP, PLTU
    berkolom P di bus PV, PLTB berprofil di bus beban, PLTG pengatur tanpa profil di bus PV, dan PLTS berprofil di bus
    slack bersama PLTU slack."""
    return Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PV", 2000), Bus("c", "GI C", 150, "PQ", 2000),
               Bus("d", "GI D", 150, "PV", 2000), Bus("e", "GI E", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 300.0, 2000), Line("L2", "b", "c", 150, 40.0, None, 0.1, 0.4, 200.0, 2000),
               Line("L3", "c", "d", 150, 25.0, None, 0.1, 0.4, 200.0, 2000), Line("L4", "a", "e", 150, 35.0, None, 0.1, 0.4, 200.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 150.0, 2000, None, "a"), Gen("PVA", "PLTS A", "solar", 20.0, 2000, None, "a"),
              Gen("GP", "PLTU B", "coal", 60.0, 2000, None, "b", p=35.0), Gen("GD", "PLTG D", "gas", 80.0, 2000, None, "d"),
              Gen("W1", "PLTB E", "wind", 30.0, 2000, None, "e")],
        loads=[Load("DA", "Beban A", "a", 50.0, None, q=12.0), Load("DC", "Beban C", "c", 70.0, 0.9, zp=30.0, ip=20.0),
               Load("DR", "Beban E", "e", 40.0, 0.95, prof="tip-rumah"), Load("DI", "Beban D", "d", 45.0, 0.92, prof="tip-industri")],
        caps=[], trafos=[], growth={YEAR: 1.3}, profiles={"beban-x": model_profile()}, load_prof="beban-x",
    )


def test_satu_jam_campuran_sama_dengan_aliran_daya():
    """Kesetaraan per jam pada model campuran. Model aliran daya setara: MW (dan Q tetap) tiap beban dikali profilnya,
    PLTB lewat dispatch, dan PLTS di bus slack diganti pengurangan beban DA di bus slack sebesar P PLTS."""
    net = mixed()
    res = ts(net, hours=24)
    assert res.ok.all()
    gf = 1.3
    f = {"DA": hourly(net.profiles["beban-x"], YEAR), "DC": hourly(net.profiles["beban-x"], YEAR),
         "DR": hourly(TYPICAL["tip-rumah"], YEAR), "DI": hourly(TYPICAL["tip-industri"], YEAR)}
    pv, wind = hourly(TYPICAL["tip-pv"], YEAR), hourly(TYPICAL["tip-angin"], YEAR)
    for t in (3, 12, 19):
        eq = mixed()
        eq.profiles = eq.load_prof = None
        eq.gens = [g for g in eq.gens if g.id != "PVA"]
        p_pv = 20.0 * float(pv[t])
        for d in eq.loads:
            d.prof = None
            d.mw = d.mw * float(f[d.id][t])
            if d.q is not None:
                d.q = d.q * float(f[d.id][t])
            if d.id == "DA":  # PLTS di bus slack: beban bersih bus slack, Q tetap
                d.mw -= p_pv / gf
        assert eq.loads[0].mw > 0
        pf = run_power_flow(eq, YEAR, PowerFlowOptions(dispatch={"W1": 30.0 * float(wind[t])}, engine="native"))
        assert pf.status == "ok"
        for b, r in pf.buses.items():
            assert res.vm[t, col(res.bus_ids, b)] == pytest.approx(r.vm_pu, abs=1e-6)
        for key, br in pf.branches.items():
            assert res.loading[t, col(res.branch_keys, key)] == pytest.approx(br.loading_pct, abs=1e-4)
        for g, gr in pf.gens.items():
            assert res.gen_p[t, col(res.gen_ids, g)] == pytest.approx(gr.p_mw, abs=1e-6)
        assert res.gen_p[t, col(res.gen_ids, "PVA")] == pytest.approx(p_pv)
        assert res.gen_p[t, col(res.gen_ids, "GP")] == 35.0  # kolom P menang atas pro rata
        assert res.loss_mw[t] == pytest.approx(pf.total("loss_mw"), abs=1e-6)
        assert res.load_mw[t] == pytest.approx(pf.total("load_mw") + p_pv, abs=1e-6)
    assert res.profiles["load:DR"] == ("tip-rumah", "elemen") and res.profiles["load:DA"] == ("beban-x", "model")
    assert res.profiles["gen:W1"] == ("tip-angin", "tipikal") and "gen:GP" not in res.profiles
    assert np.ptp(res.gen_p[:, col(res.gen_ids, "GD")]) > 1.0  # PLTG pengatur mengikuti sisa beban


def test_ulang_dari_start_datar(monkeypatch):
    """Jam yang gagal dari awal hangat dihitung ulang dari start datar dan hasilnya dipakai."""
    from nusagrid.engine import timeseries
    from nusagrid.engine.schema import RawSolution

    net = two_islands()
    base = ts(net, hours=6)
    real = timeseries.solve_newton
    calls = {"warm": 0, "flat": 0}

    def fake(case, tol, max_iter, adm=None, *, v0=None, enforce_q=False):
        if v0 is not None:
            calls["warm"] += 1
            return RawSolution(False, np.full(case.n, np.nan + 0j), 0, float("nan"), [], None, "uji")
        calls["flat"] += 1
        return real(case, tol, max_iter, adm, enforce_q=enforce_q)

    monkeypatch.setattr(timeseries, "solve_newton", fake)
    res = ts(net, hours=6)
    assert calls["warm"] == 2 * 5 and calls["flat"] == 2 * 6  # dua pulau; jam pertama langsung start datar
    assert res.ok.all() and not rules(res, "TS03")
    np.testing.assert_allclose(res.vm, base.vm, atol=1e-6)


def test_bess_berkolom_p_di_luar_slack():
    """BESS berkolom P di bus PV dan bus beban menyuntik P itu, sama dengan aliran daya biasa; BESS di bus slack 0 MW."""
    net = two_islands()
    net.gens += [Gen("BB", "BESS B", "bess", 10.0, 2000, None, "b", p=5.0),
                 Gen("BC", "BESS C", "bess", 10.0, 2000, None, "c", p=4.0),
                 Gen("BA", "BESS A", "bess", 10.0, 2000, None, "a", p=3.0)]
    res = ts(net, hours=24)
    assert res.ok.all()
    np.testing.assert_array_equal(res.gen_p[:, col(res.gen_ids, "BB")], 5.0)
    np.testing.assert_array_equal(res.gen_p[:, col(res.gen_ids, "BC")], 4.0)
    np.testing.assert_array_equal(res.gen_p[:, col(res.gen_ids, "BA")], 0.0)
    load = hourly(net.profiles["beban-x"], YEAR)
    pv = hourly(TYPICAL["tip-pv"], YEAR)
    for t in (3, 12):
        pf = run_power_flow(net, YEAR, PowerFlowOptions(level=float(load[t]), dispatch={"PV1": 60.0 * float(pv[t])}, engine="native"))
        for b, r in pf.buses.items():
            assert res.vm[t, col(res.bus_ids, b)] == pytest.approx(r.vm_pu, abs=1e-6)
        for g in ("BB", "BC", "G1", "G3"):
            assert res.gen_p[t, col(res.gen_ids, g)] == pytest.approx(pf.gens[g].p_mw, abs=1e-6)


# ---------------------------------------------------------------- statistik, energi, cek silang
needs_pp = pytest.mark.skipif(not PandapowerEngine().available(), reason="pandapower tidak terpasang")


def stressed() -> Network:
    """Beban 20 MW, 70 MW pada jam 10-12 (tegangan < 0,95 dan saluran lewat rating), 1000 MW pada jam 19 (gagal)."""
    vals = np.full(HOURS, 0.02)
    vals[10:13] = (0.07, 0.075, 0.072)
    vals[19] = 1.0
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 100.0, None, 0.1, 0.4, 50.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 2000.0, 2000, None, "a")],
        loads=[Load("D1", "Beban B", "b", 1000.0, 0.9, prof="puncak")], trafos=[], caps=[], growth={YEAR: 1.0},
    )
    net.profiles = {"puncak": Profile("puncak", "Puncak", "beban", hours=tuple(vals))}
    return net


def test_statistik_bus_cabang():
    start = 24 * 3
    net = stressed()
    vals = np.array(net.profiles["puncak"].hours)
    vals[start + 10:start + 13] = (0.07, 0.075, 0.072)
    vals[start + 19] = 1.0
    net.profiles = {"puncak": Profile("puncak", "Puncak", "beban", hours=tuple(vals))}
    res = ts(net, start=start, hours=24)
    assert not res.ok[19] and res.ok.sum() == 23
    lim = PowerFlowOptions().limits
    rows = np.flatnonzero(res.ok)
    for b, bs in res.bus_stats.items():
        v = res.vm[rows, col(res.bus_ids, b)].astype(float)
        assert bs.vmin == pytest.approx(v.min(), abs=1e-6) and bs.vmax == pytest.approx(v.max(), abs=1e-6)
        assert bs.vmin_h == start + rows[np.argmin(v)] and bs.vmax_h == start + rows[np.argmax(v)]
        assert bs.h_low == int(np.sum(v < lim.v_caution_low)) and bs.h_high == int(np.sum(v > lim.v_caution_high))
    assert res.bus_stats["b"].h_low == 3 and res.bus_stats["b"].vmin_h == start + 11
    br = res.branch_stats["line:L1"]
    load = res.loading[rows, col(res.branch_keys, "line:L1")].astype(float)
    assert br.max_pct == pytest.approx(load.max(), abs=1e-3) and br.max_h == start + 11
    assert br.h_over == int(np.sum(load >= lim.load_alarm)) == 3
    assert res.energy.failed_hours == 1


def test_statistik_melewati_elemen_tanpa_hasil():
    res = ts(init_model(), hours=24)
    assert set(res.bus_stats) == {b for i, b in enumerate(res.bus_ids) if np.isfinite(res.vm[:, i]).any()}
    assert set(res.branch_stats) == {k for i, k in enumerate(res.branch_keys) if np.isfinite(res.loading[:, i]).any()}
    none = ts(two_islands(lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, None, 200.0, 2000)]), hours=3)
    assert none.bus_stats == {} and none.branch_stats == {}
    assert none.energy.load_mwh == 0 and none.energy.peak_h is None and none.energy.failed_hours == 3
    assert none.energy.loss_pct is None and none.energy.renewable_share is None


def test_ringkasan_energi():
    start = 48
    net = two_islands()
    res = ts(net, start=start, hours=24)
    e = res.energy
    assert e.load_mwh == pytest.approx(res.load_mw.sum()) and e.loss_mwh == pytest.approx(res.loss_mw.sum())
    assert e.loss_pct == pytest.approx(e.loss_mwh / e.load_mwh * 100)
    assert e.peak_h == start + int(np.argmax(res.load_mw)) and e.peak_mw == pytest.approx(res.load_mw.max())
    assert e.failed_hours == 0 and e.rest_mwh == pytest.approx(res.rest_mw.sum(), abs=1e-9)
    assert set(e.gen_mwh) == {"G1", "PV1", "G3"}
    for g, v in e.gen_mwh.items():
        assert v == pytest.approx(res.gen_p[:, col(res.gen_ids, g)].sum())
    assert e.type_mwh == {"coal": pytest.approx(e.gen_mwh["G1"]), "solar": pytest.approx(e.gen_mwh["PV1"]),
                          "diesel": pytest.approx(e.gen_mwh["G3"])}
    assert e.renewable_share == pytest.approx(e.gen_mwh["PV1"] / (sum(e.gen_mwh.values()) + e.rest_mwh))

    alone = ts(slack_pv(with_coal=False), hours=24).energy  # slack/selisih ikut total pembangkitan
    assert alone.rest_mwh > 0
    assert alone.renewable_share == pytest.approx(alone.gen_mwh["PV1"] / (alone.gen_mwh["PV1"] + alone.rest_mwh))


@needs_pp
def test_cek_silang_jam_puncak_dan_lembah():
    res = ts(init_model(), hours=24)
    cc = res.meta["crosscheck"]
    peak, low = int(np.argmax(res.load_mw)), int(np.argmin(res.load_mw))
    assert cc["hours"] == [peak, low] and cc["engine"] == "pandapower"
    assert cc["ok"] and cc["dv_pu"] <= 1e-6 and {c["hour"] for c in cc["checks"]} == {peak, low}
    assert not rules(res, "PF15")
    assert any("Cek silang" in a and hour_label(YEAR, peak) in a for a in res.assumptions)
    off = ts(init_model(), hours=24, pf=PowerFlowOptions(crosscheck=False))
    assert off.meta["crosscheck"] is None


@needs_pp
def test_cek_silang_zip_saklar_trafo3_dan_pembangkit_berprofil():
    from engine_cases import topo_net

    for net in (two_islands(), mixed(), topo_net()):
        res = ts(net, hours=24)
        assert res.meta["crosscheck"]["ok"], res.meta["crosscheck"]
        assert not rules(res, "PF15")


@needs_pp
def test_cek_silang_selisih_memberi_pf15(monkeypatch):
    from nusagrid.engine import pp_pf

    real = pp_pf.solve_island

    def forged(*a, **kw):
        sol = real(*a, **kw)
        v = sol.v.copy()
        v[1] *= 1.001
        sol.v = v
        return sol

    monkeypatch.setattr(pp_pf, "solve_island", forged)
    res = ts(two_islands(), hours=24)
    pf15 = rules(res, "PF15")
    peak = int(np.argmax(res.load_mw))
    assert pf15 and any(hour_label(YEAR, peak) in i.det for i in pf15)
    assert not res.meta["crosscheck"]["ok"] and res.status == "warning"


def test_teks_bess_dan_kolom_p():
    """Teks TS02 menyebut P yang benar-benar dipakai."""
    net = two_islands()
    net.gens += [Gen("BB", "BESS B", "bess", 10.0, 2000, None, "b", p=5.0, prof="beban-x"),
                 Gen("GP", "PLTU B", "coal", 60.0, 2000, None, "b", p=10.0, prof="tidak-ada")]
    res = ts(net, hours=2)
    ts02 = {i.id: i.det for i in rules(res, "TS02")}
    assert "BESS dihitung 5 MW" in ts02["BB"]
    assert "kolom P" in ts02["GP"] and "dipakai tip" not in ts02["GP"]
    assert any("BESS tanpa kolom P, atau di bus slack, 0 MW." in a for a in res.assumptions)
    assert not any("BESS berstrategi" in a for a in res.assumptions)


def test_mark_bersama_kanvas():
    from nusagrid.engine import overlay
    from nusagrid.ui import canvas

    assert canvas.MARK is overlay.MARK


@needs_pp
@pytest.mark.parametrize("forge", [0.9, np.exp(0.01j)], ids=["besar", "sudut"])
def test_cek_silang_memeriksa_solusi_per_jam(monkeypatch, forge):
    """Cek silang membandingkan pandapower dengan hasil deret waktu itu sendiri: penyelesaian per jam yang dipalsukan
    harus menghasilkan PF15."""
    from nusagrid.engine import timeseries

    real = timeseries.solve_newton

    def forged(case, *a, **kw):
        sol = real(case, *a, **kw)
        v = sol.v.copy()
        v[list(case.bus_ids).index("c" if "c" in case.bus_ids else "e")] *= forge
        sol.v = v
        return sol

    monkeypatch.setattr(timeseries, "solve_newton", forged)
    res = ts(two_islands(), hours=24)
    assert not res.meta["crosscheck"]["ok"] and rules(res, "PF15") and res.status == "warning"


def test_porsi_terbarukan_saat_surplus():
    """Surplus yang diserap slack (pembatasan mati) tidak mengecilkan pembagi: porsi terbarukan paling besar 1."""
    for net in (slack_pv(with_coal=False), slack_pv()):
        net.gens[-1].mw = 500.0
        res = ts(net, hours=24, curtail=False)
        e = res.energy
        pos = np.nansum(np.maximum(res.gen_p, 0.0), axis=0)
        rest_pos = np.maximum(res.rest_mw, 0.0).sum()
        assert e.rest_mwh < 0 or e.gen_mwh["G1"] < 0
        assert e.renewable_share == pytest.approx(pos[col(res.gen_ids, "PV1")] / (pos.sum() + rest_pos))
        assert 0 < e.renewable_share <= 1
        assert e.rest_pos_mwh == pytest.approx(rest_pos)
        assert e.gen_pos_mwh["PV1"] == pytest.approx(pos[col(res.gen_ids, "PV1")])


def test_surplus_satu_pulau_tidak_menutup_selisih_pulau_lain():
    """Slack/selisih positif dijepit per pulau, bukan sesudah dijumlah antarpulau (pembatasan mati: surplus tetap)."""
    def net(names) -> Network:
        parts = {
            "a": (500.0, [Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
                  Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 200.0, 2000), Load("D1", "Beban B", "b", 60.0, 0.9)),
            "c": (1.0, [Bus("c", "GI C", 150, "Slack", 2000), Bus("d", "GI D", 150, "PQ", 2000)],
                  Line("L2", "c", "d", 150, 30.0, None, 0.1, 0.4, 200.0, 2000), Load("D2", "Beban D", "d", 60.0, 0.9)),
        }
        return Network(
            buses=[b for k in names for b in parts[k][1]], lines=[parts[k][2] for k in names],
            gens=[Gen(f"PV-{k}", f"PLTS {k}", "solar", parts[k][0], 2000, None, k) for k in names],
            loads=[parts[k][3] for k in names], trafos=[], caps=[], growth={YEAR: 1.0},
        )

    both = ts(net("ac"), hours=24, curtail=False).energy
    alone = [ts(net(k), hours=24, curtail=False).energy for k in "ac"]
    assert alone[0].rest_mwh < alone[0].rest_pos_mwh  # pulau a: ada surplus siang hari
    assert both.rest_mwh == pytest.approx(sum(e.rest_mwh for e in alone))
    assert both.rest_pos_mwh == pytest.approx(sum(e.rest_pos_mwh for e in alone))
    produced = sum(sum(e.gen_pos_mwh.values()) for e in alone)
    assert both.renewable_share == pytest.approx(produced / (produced + both.rest_pos_mwh))


@needs_pp
def test_cek_silang_mencatat_pulau_dilewati(monkeypatch):
    from nusagrid.engine import timeseries

    assert ts(two_islands(), hours=2).meta["crosscheck"]["skipped"] == 0
    monkeypatch.setattr(timeseries, "CC_MAX_BUS", 2)  # pulau 1 (3 bus) dilewati, pulau 2 (2 bus) dicek
    assert ts(two_islands(), hours=2).meta["crosscheck"]["skipped"] == 1


@needs_pp
@pytest.mark.parametrize("mismatch", [False, True], ids=["tidak_konvergen", "juga_tidak_cocok"])
def test_cek_silang_tidak_konvergen(monkeypatch, mismatch):
    """"reason" hanya bila tidak ada pulau yang benar-benar tidak cocok."""
    from nusagrid.engine import pp_pf

    real = pp_pf.solve_island

    def forged(isl, *a, **kw):
        sol = real(isl, *a, **kw)
        if "a" in isl.case.bus_ids:
            sol.converged = False
        elif mismatch:
            sol.v = sol.v * np.array([1.0, 1.001])
        return sol

    monkeypatch.setattr(pp_pf, "solve_island", forged)
    cc = ts(two_islands(), hours=2).meta["crosscheck"]
    assert not cc["ok"]
    assert cc.get("reason") == (None if mismatch else "pandapower tidak konvergen")
    assert (cc["dv_pu"] is None) == (not mismatch)


# ---------------------------------------------------------------- kendali per jam (tahap 2)
CTRL_PF = dict(vm_setpoint=1.0, enforce_q_limits=False, crosscheck=False)


def oltc_ts(vals=None, **tr) -> Network:
    """Model OLTC uji kendali (slack -> saluran -> trafo 150/20 kV OLTC -> beban 40 MW) dengan profil beban model
    (bentuk tip-campuran, atau 8.760 nilai `vals`)."""
    from test_kontrol_oltc import _net as oltc_net

    net = oltc_net(**tr)
    net.growth = {YEAR: 1.0}
    if vals is None:
        net.profiles = {"beban-x": model_profile()}
    else:
        net.profiles = {"beban-x": Profile("beban-x", "Beban X", "beban", hours=tuple(vals))}
    net.load_prof = "beban-x"
    return net


def test_deret_oltc_jam_sama_dengan_aliran_daya():
    """Setiap jam sama dengan aliran daya native ber-OLTC pada level jam itu, dengan tap awal = posisi akhir jam
    sebelumnya (jam pertama: posisi tercatat model)."""
    net = oltc_ts()
    opt = PowerFlowOptions(tap_control=True, **CTRL_PF)
    res = ts(net, hours=24, pf=opt)
    assert res.ok.all() and res.ctrl_keys == ["trafo:T-1"] and res.ctrl_start == {"trafo:T-1": 0.0}
    assert res.ctrl_pos.dtype == np.float32 and res.ctrl_pos.shape == (24, 1)
    load = hourly(net.profiles["beban-x"], YEAR)
    prev = 0.0
    for t in range(24):
        eq = oltc_ts(tap_pos=prev)
        pf = run_power_flow(eq, YEAR, dataclasses.replace(opt, level=float(load[t])), engine="native")
        assert pf.status == "ok"
        for b, r in pf.buses.items():
            assert res.vm[t, col(res.bus_ids, b)] == pytest.approx(r.vm_pu, abs=1e-6)
        for key, br in pf.branches.items():
            assert res.loading[t, col(res.branch_keys, key)] == pytest.approx(br.loading_pct, abs=1e-4)
        assert res.loss_mw[t] == pytest.approx(pf.total("loss_mw"), abs=1e-6)
        assert float(res.ctrl_pos[t, 0]) == pf.branches["trafo:T-1"].tap_pos
        prev = pf.branches["trafo:T-1"].tap_pos
    assert len(set(res.ctrl_pos[:, 0].tolist())) > 1  # tap benar-benar berpindah sepanjang hari
    assert not rules(res, "TS05") and not rules(res, "TS07")
    assert any("OLTC" in a and "jam" in a for a in res.assumptions)


def test_tanpa_kendali_hasil_kosong():
    res = ts(two_islands(), hours=3)
    assert res.ctrl_keys == [] and res.ctrl_pos.shape == (3, 0) and res.ctrl_ops == {} and res.ctrl_start == {}
    off = ts(oltc_ts(), hours=3, pf=PowerFlowOptions(tap_control=False, **CTRL_PF))
    assert off.ctrl_keys == [] and np.all(np.isfinite(off.vm))


def test_operasi_tap_dihitung():
    vals = np.full(HOURS, 0.3)
    vals[1:24:2] = 1.0  # rendah dan tinggi bergantian
    res = ts(oltc_ts(vals), hours=24, pf=PowerFlowOptions(tap_control=True, **CTRL_PF))
    assert res.ok.all()
    pos = np.concatenate([[0.0], res.ctrl_pos[:, 0].astype(float)])
    ops = float(np.abs(np.diff(pos)).sum())
    assert ops >= 2 * 23  # tap naik turun setiap jam
    assert res.ctrl_ops == {"trafo:T-1": ops}


def hunting_net() -> Network:
    """Reaktor 4 x 10 Mvar berpita sempit (0,98 sampai 1,00 pu), tercatat tingkat 0. Pada beban 0,6 tingkatnya 1;
    pada beban penuh (jam 5 dan 13) satu tingkat menggeser tegangan melewati pita, sehingga pengendali berayun."""
    from test_kontrol_shunt import _reaktor

    vals = np.full(HOURS, 0.6)
    vals[[5, 13]] = 1.0
    net = _reaktor(mvar=-10.0, steps=4, step=0)
    net.growth = {YEAR: 1.0}
    net.profiles = {"p": Profile("p", "Uji", "beban", hours=tuple(vals))}
    net.load_prof = "p"
    return net


def test_kendali_berayun_ts07():
    from test_kontrol_shunt import _reaktor

    res = ts(hunting_net(), hours=24, pf=PowerFlowOptions(**CTRL_PF))
    assert res.ok.all() and res.ctrl_keys == ["cap:K-1"]
    steps = res.ctrl_pos[:, 0]
    assert steps[0] == 1.0 and np.all(steps == 1.0)  # jam berayun tetap pada posisi jam sebelumnya
    assert res.ctrl_ops == {"cap:K-1": 1.0}  # hanya langkah 0 -> 1 pada jam pertama
    (ts07,) = rules(res, "TS07")
    assert ts07.sev == "caution" and "2 jam" in ts07.det
    assert hour_label(YEAR, 5) in ts07.det and hour_label(YEAR, 13) in ts07.det
    assert hour_label(YEAR, 6) not in ts07.det
    assert not rules(res, "PF21")  # teks PF21 aliran daya biasa tidak dipakai deret waktu
    # jam berayun dihitung pada posisi awal jam itu: sama dengan aliran daya tanpa kendali pada tingkat 1
    fixed = run_power_flow(_reaktor(mvar=-10.0, steps=4, step=1, ctrl=None), YEAR,
                           PowerFlowOptions(level=1.0, **CTRL_PF), engine="native")
    for b, r in fixed.buses.items():
        assert res.vm[5, col(res.bus_ids, b)] == pytest.approx(r.vm_pu, abs=1e-6)
    assert res.status == "warning"


@needs_pp
def test_cek_silang_dengan_kendali():
    res = ts(oltc_ts(), hours=24, pf=PowerFlowOptions(tap_control=True, vm_setpoint=1.0, enforce_q_limits=False))
    cc = res.meta["crosscheck"]
    peak, low = int(np.argmax(res.load_mw)), int(np.argmin(res.load_mw))
    assert cc["hours"] == [peak, low] and cc["ok"], cc
    assert res.ctrl_pos[peak, 0] != res.ctrl_pos[low, 0]  # posisi tap kedua jam berbeda
    assert not rules(res, "PF15")


def test_statistik_pulau_gagal_tidak_menghapus_pulau_lain():
    """Pulau a-b gagal pada jam 19 (beban 1000 MW); pulau d-e (bentuk tip-campuran, puncak pukul 19:00) tetap
    dihitung pada jam itu dan statistiknya memakainya. Energi mengeluarkan jam 19."""
    vals = np.full(HOURS, 0.02)
    vals[19] = 1.0
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000),
               Bus("d", "GI D", 150, "Slack", 2000), Bus("e", "GI E", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 100.0, None, 0.1, 0.4, 300.0, 2000),
               Line("L3", "d", "e", 150, 60.0, None, 0.1, 0.4, 100.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 2000.0, 2000, None, "a"), Gen("G3", "PLTD D", "diesel", 200.0, 2000, None, "d")],
        loads=[Load("D1", "Beban B", "b", 1000.0, 1.0, prof="puncak"), Load("D3", "Beban E", "e", 80.0, 0.9)],
        trafos=[], caps=[], growth={YEAR: 1.0},
    )
    net.profiles = {"puncak": Profile("puncak", "Puncak", "beban", hours=tuple(vals)), "beban-x": model_profile()}
    net.load_prof = "beban-x"
    res = ts(net, hours=24)
    assert not res.ok[19] and res.ok.sum() == 23
    assert np.isfinite(res.vm[19, col(res.bus_ids, "e")]) and np.isnan(res.vm[19, col(res.bus_ids, "b")])
    e = res.bus_stats["e"]
    v = res.vm[:, col(res.bus_ids, "e")].astype(float)
    assert e.vmin_h == 19 and e.vmin == pytest.approx(v.min(), abs=1e-6)
    assert res.branch_stats["line:L3"].max_h == 19
    assert res.bus_stats["b"].vmin_h != 19  # pulau gagal: jam itu tidak ada nilainya
    assert res.energy.failed_hours == 1 and res.energy.peak_h != 19
    assert res.energy.load_mwh == pytest.approx(np.nansum(res.load_mw[res.ok]))


@needs_pp
@pytest.mark.parametrize("mismatch", [False, True], ids=["kosong_saja", "juga_tidak_cocok"])
def test_cek_silang_bus_kosong_tidak_menutup_selisih(monkeypatch, mismatch):
    """Tegangan kosong satu bus tidak menutupi selisih bus lain di pulau yang sama; "tidak dapat dipastikan" hanya bila
    tidak ada bus terbanding yang berbeda."""
    from nusagrid.engine import timeseries

    real = timeseries._compare_hour

    def forged(plan, res, r, case, v, other):
        if "a" in case.bus_ids:
            res.vm[r, col(res.bus_ids, case.bus_ids[1])] = np.nan
            if mismatch:
                other = other.copy()
                other[2] *= 1.001
        return real(plan, res, r, case, v, other)

    monkeypatch.setattr(timeseries, "_compare_hour", forged)
    res = ts(two_islands(), hours=2)
    cc = res.meta["crosscheck"]
    pf15 = rules(res, "PF15")
    assert not cc["ok"] and pf15
    if mismatch:
        assert "reason" not in cc and cc["dv_pu"] > 1e-4
        assert all("tidak cocok" in i.msg for i in pf15)
    else:
        assert cc["reason"] == "hasil deret waktu kosong" and cc["dv_pu"] is None
        assert all("tidak dapat dipastikan" in i.msg for i in pf15)


def test_asumsi_admitansi_menyebut_kendali():
    for pf in (PowerFlowOptions(tap_control=True, **CTRL_PF), PowerFlowOptions(**CTRL_PF)):
        text = " ".join(ts(oltc_ts(), hours=2, pf=pf).assumptions)
        assert "admitansi tetap" not in text and "disusun ulang" in text


def q_net() -> Network:
    """two_islands dengan bus b PQ: PV1 berfaktor daya 0,9 (memberi Q) dan PV2 bermode Q(V), keduanya di bus b. Bukan di
    bus c: beban ZIP D1 di sana, dan pandapower menerapkan pembagian ZIP per bus pada beban bersih bus (termasuk sgen),
    sehingga cek silang tidak sebanding pada bus ZIP yang ber-sgen."""
    net = two_islands()
    net.buses = [dataclasses.replace(b, tp="PQ") if b.id == "b" else b for b in net.buses]
    net.gens = [dataclasses.replace(g, q_mode="pf", pf_g=0.9) if g.id == "PV1" else g for g in net.gens]
    net.gens.append(Gen("PV2", "PLTS B2", "solar", 20.0, 2000, None, "b", q_mode="qv", qv_v1=0.98, qv_v2=1.0))
    return net


def test_mode_q_per_jam_sama_dengan_aliran_daya():
    """Q mode Q per jam: faktor daya dari P jam itu, Q(V) diselesaikan per jam (mulai dari Q jam sebelumnya); hasil
    jam sama dengan aliran daya biasa yang setara (Q(V) sampai toleransi putarannya)."""
    net = q_net()
    res = ts(net, hours=24, pf=PowerFlowOptions(crosscheck=False))
    plain = ts(two_islands(), hours=24, pf=PowerFlowOptions(crosscheck=False))
    assert res.ok.all() and not rules(res, "PF26")
    load = hourly(net.profiles["beban-x"], YEAR)
    pv = hourly(TYPICAL["tip-pv"], YEAR)
    for t in (10, 12, 14):
        pf = run_power_flow(net, YEAR, PowerFlowOptions(
            level=float(load[t]), dispatch={"PV1": 60.0 * float(pv[t]), "PV2": 20.0 * float(pv[t])}, engine="native"))
        for b, r in pf.buses.items():
            assert res.vm[t, col(res.bus_ids, b)] == pytest.approx(r.vm_pu, abs=2e-4)
    q_only = dataclasses.replace(net, gens=[g for g in net.gens if g.id != "PV2"])
    one = ts(q_only, hours=24, pf=PowerFlowOptions(crosscheck=False))
    for t in (10, 12, 14):
        pf = run_power_flow(q_only, YEAR, PowerFlowOptions(level=float(load[t]), dispatch={"PV1": 60.0 * float(pv[t])},
                                                           engine="native"))
        for b, r in pf.buses.items():
            assert one.vm[t, col(one.bus_ids, b)] == pytest.approx(r.vm_pu, abs=1e-6)
    c = col(res.bus_ids, "c")
    assert np.abs(one.vm[:, c] - plain.vm[:, c]).max() > 1e-4  # Q faktor daya benar-benar dipakai
    assert any("Mode Q per jam" in a for a in res.assumptions)


def test_q_v_tidak_tetap_pf26_sekali_per_pulau(monkeypatch):
    """Putaran cadangan (Newton dengan Q(V) dipaksa gagal) yang habis: PF26 sekali per pulau dengan jam-jamnya."""
    from nusagrid.engine import gen_q, timeseries

    monkeypatch.setattr(timeseries, "_qv_in_newton", lambda *a, **k: None)
    monkeypatch.setattr(gen_q, "QV_MAX_ITER", 1)
    res = ts(q_net(), hours=24, pf=PowerFlowOptions(crosscheck=False))
    assert res.ok.all()
    pf26 = rules(res, "PF26")
    assert len(pf26) == 1 and pf26[0].sev == "caution" and pf26[0].id == "PV2"
    assert "24 jam" in pf26[0].det and hour_label(YEAR, 0) in pf26[0].det


@needs_pp
def test_cek_silang_mode_q_tanpa_pf15():
    """Q mode Q per jam (faktor daya dari P jam itu, Q(V) hasil putaran jam itu) dipakai juga oleh pulau pandapower
    jam yang dicek, sehingga cek silang cocok."""
    res = ts(q_net(), hours=24)
    assert res.meta["crosscheck"]["ok"], res.meta["crosscheck"]
    assert not rules(res, "PF15")


# Temuan yang disusun sesudah putaran jam (bukan bagian persiapan periode).
HOUR_RULES = {"TS03", "TS04", "TS07", "TS08", "TS09", "PF15", "PF18", "PF24", "PF26"}


def test_prepare_period_sama_dengan_run(monkeypatch):
    """`prepare_period` memberi matriks profil dan pulau yang sama dengan yang dipakai `run_time_series`, dan temuan
    persiapannya sama dengan temuan non-jam hasil `run_time_series`."""
    from nusagrid.engine import timeseries

    net = init_model()
    opt = TimeSeriesOptions(start=0, hours=24, pf=PowerFlowOptions(crosscheck=False))
    per = timeseries.prepare_period(net, YEAR, opt)
    assert per.start == 0 and per.hours == 24 and per.P.shape[0] == 24
    seen_f, seen_pr = [], set()
    solve = timeseries._solve_hour

    def spy(pr, f, r, *a, **k):
        seen_pr.add(id(pr))
        if len(seen_f) == r:
            seen_f.append(np.array(f))
        return solve(pr, f, r, *a, **k)

    monkeypatch.setattr(timeseries, "_solve_hour", spy)
    res = run_time_series(net, YEAR, opt)
    assert len(seen_pr) == len(per.preps) > 0
    assert np.array_equal(np.vstack(seen_f), per.P)
    assert sorted(i.rule for i in per.issues) == sorted(i.rule for i in res.issues if i.rule not in HOUR_RULES)
    assert per.res.hours == 24 and np.isnan(per.res.vm).all()


def _period_island():
    from nusagrid.engine import timeseries

    per = timeseries.prepare_period(init_model(), YEAR, TimeSeriesOptions(start=0, hours=24))
    for pr in per.preps:
        if pr.a_total > 0 and pr.gfree.any() and pr.isl.case.n > 1:
            return timeseries, per, pr
    raise AssertionError("tidak ada pulau dengan pembangkit pengatur")


def test_hour_case_add_nol_identik():
    timeseries, per, pr = _period_island()
    f = per.P[12]
    b = (pr.ref + 1) % pr.isl.case.n
    c0, p0, ld0, _ = timeseries.hour_case(pr, f)
    c1, p1, ld1, _ = timeseries.hour_case(pr, f, add=(b, 0.0, 0.0))
    for x, y in ((c0.pd, c1.pd), (c0.qd, c1.qd), (c0.pg, c1.pg), (p0, p1), (ld0, ld1)):
        assert np.array_equal(x, y)


def test_hour_case_add_pro_rata():
    timeseries, per, pr = _period_island()
    f = per.P[12]
    b = (pr.ref + 1) % pr.isl.case.n
    c0, p0, ld0, _ = timeseries.hour_case(pr, f)
    assert 0.0 < p0[pr.gfree].sum() - 5.0 and p0[pr.gfree].sum() < pr.a_total - 1e-6  # tidak jenuh
    c1, p1, ld1, _ = timeseries.hour_case(pr, f, add=(b, 5.0, 2.0))
    assert p0[pr.gfree].sum() - p1[pr.gfree].sum() == pytest.approx(5.0, abs=1e-9)
    assert c0.pd[b] - c1.pd[b] == pytest.approx(5.0, abs=1e-9)
    assert c0.qd[b] - c1.qd[b] == pytest.approx(2.0, abs=1e-12)
    assert np.array_equal(ld0, ld1)  # beban bus tanpa injeksi tidak berubah
    other = np.arange(pr.isl.case.n) != b
    assert np.array_equal(c0.qd[other], c1.qd[other])


def test_hour_case_add_mode_q():
    """Pulau bermode Q: Q tambahan juga masuk qd yang disusun ulang dari Q pembangkit."""
    from nusagrid.engine import timeseries

    per = timeseries.prepare_period(q_net(), YEAR, TimeSeriesOptions(start=0, hours=24))
    pr = next(pr for pr in per.preps if len(pr.q_k))
    f, b = per.P[12], (pr.ref + 1) % pr.isl.case.n
    c0, _p0, ld0, q0 = timeseries.hour_case(pr, f)
    c1, _p1, ld1, q1 = timeseries.hour_case(pr, f, add=(b, 0.0, -3.0))
    assert c1.qd[b] - c0.qd[b] == pytest.approx(3.0, abs=1e-12)
    assert np.array_equal(ld0, ld1) and np.array_equal(q0, q1)

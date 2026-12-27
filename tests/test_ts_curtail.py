"""Pembatasan daya PLTS/PLTB di deret waktu (engine/ts_curtail.py, Ketetapan 6 dan 7): surplus yang tidak dapat
diserap slack (kondisi TS04) dibagi pro rata, tegangan bus PQ di atas batas perhatian dibatasi dengan metode sekan,
TS08, energi terbarukan sesudah pembatasan, dan opsi aktif tanpa pembatasan yang identik dengan opsi mati."""
import numpy as np
import pytest

from nusagrid.core.model import Bus, Gen, Line, Load, Network, Trafo
from nusagrid.core.profiles import TYPICAL, hourly
from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions
from nusagrid.engine.schema import Limits
from nusagrid.engine.timeseries import (
    RULES, TimeSeriesOptions, run_time_series, ts_is_current,
)
from nusagrid.engine.ts_curtail import CURT_SURPLUS_PASSES, CURT_V_PASSES, CURT_V_TOL_PU

from test_timeseries import YEAR, col, rules, two_islands

NO_CC = PowerFlowOptions(crosscheck=False)
# batas tegangan longgar: uji surplus tanpa pembatasan tegangan
LOOSE = PowerFlowOptions(crosscheck=False, limits=Limits(v_caution_high=1.2, v_alarm_high=1.3))
FIELDS = ("vm", "loading", "gen_p", "load_mw", "loss_mw", "rest_mw", "ok", "rest_pos_mw", "ctrl_pos")


def run(net, hours=24, start=0, pf=NO_CC, curtail=True, **kw):
    return run_time_series(net, YEAR, TimeSeriesOptions(start=start, hours=hours, pf=pf, curtail=curtail), **kw)


def surplus_net() -> Network:
    """Slack a (PLTU 10 MW, tersedia 9 MW), PLTS 100 MW di bus PQ b dan PLTS 50 MW di bus slack a, beban 20 MW di
    b: siang hari PLTS jauh melebihi beban, slack tidak dapat menyerapnya (TS04 tanpa pembatasan)."""
    return Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 300.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 10.0, 2000, None, "a"), Gen("PV1", "PLTS B", "solar", 100.0, 2000, None, "b"),
              Gen("PV2", "PLTS A", "solar", 50.0, 2000, None, "a")],
        loads=[Load("D1", "Beban B", "b", 20.0, 0.9)], trafos=[], caps=[], growth={YEAR: 1.0},
    )


def bess_curt_net() -> Network:
    """`surplus_net` dengan BESS B1 20 MW pangkas puncak beban neto pulau (target 10 MW, energi tipikal 40 MWh) di bus
    b: siang PLTS dibatasi karena surplus dan BESS mengisi, malam BESS membuang sampai SOC habis (TS09)."""
    net = surplus_net()
    net.gens.append(Gen("B1", "BESS B", "bess", 20.0, 2000, None, "b", bs_mode="pangkas", ps_target=10.0))
    return net


def balance(res) -> None:
    gen = np.nansum(res.gen_p, axis=1) + res.rest_mw
    np.testing.assert_allclose(gen, res.load_mw + res.loss_mw, rtol=1e-6)


def test_konstanta():
    assert (CURT_SURPLUS_PASSES, CURT_V_PASSES, CURT_V_TOL_PU) == (3, 4, 1e-3)
    assert RULES["TS08"] == ("info", "PLTS/PLTB dibatasi")
    assert TimeSeriesOptions().curtail is True


def test_surplus_dibatasi():
    net = surplus_net()
    off = run(net, pf=LOOSE, curtail=False)
    assert rules(off, "TS04")
    res = run(net, pf=LOOSE)
    assert res.ok.all()
    assert not rules(res, "TS04")
    ts08 = rules(res, "TS08")
    assert len(ts08) == 1 and ts08[0].sev == "info" and "surplus" in ts08[0].det
    assert res.curt_mw.dtype == np.float32 and res.curt_mw.shape == (24, 3)
    pv = hourly(TYPICAL["tip-pv"], YEAR)[:24]
    c1, c2, g1 = (col(res.gen_ids, g) for g in ("PV1", "PV2", "G1"))
    noon = int(np.argmax(pv))
    assert res.curt_mw[noon, c1] > 0 and res.curt_mw[noon, c2] > 0
    np.testing.assert_array_equal(res.curt_mw[:, g1], 0.0)
    np.testing.assert_array_equal(res.curt_mw[pv == 0], 0.0)
    # pro rata P jam itu: profil sama, jadi bagian terbatas sama
    hit = res.curt_mw[:, c1] > 0
    np.testing.assert_allclose(res.curt_mw[hit, c1] / (100.0 * pv[hit]), res.curt_mw[hit, c2] / (50.0 * pv[hit]),
                               rtol=1e-5)
    # P sesudah pembatasan + P dibatasi = P profil
    np.testing.assert_allclose(res.gen_p[:, c1] + res.curt_mw[:, c1], 100.0 * pv, rtol=1e-6, atol=1e-6)
    np.testing.assert_allclose(res.gen_p[:, c2] + res.curt_mw[:, c2], 50.0 * pv, rtol=1e-6, atol=1e-6)
    assert np.all(res.gen_p[:, c1] >= 0) and np.all(res.gen_p[:, c2] >= 0)
    # P slack sisa tidak di bawah minus kapasitas slack (PLTU 10 MW x 0,9)
    assert np.all(res.gen_p[:, g1] >= -9.0 - 1e-6)
    balance(res)
    assert res.curt_why == {"PV1": ("surplus",), "PV2": ("surplus",)}
    e = res.energy
    assert e.curt_mwh["PV1"] == pytest.approx(float(res.curt_mw[:, c1].sum()), rel=1e-6)
    assert set(e.curt_mwh) == {"PV1", "PV2"}
    assert res.meta["options"]["curtail"] is True


def test_surplus_tanpa_opsi():
    net = surplus_net()
    res = run(net, pf=LOOSE, curtail=False)
    assert res.ok.all()
    ts04 = rules(res, "TS04")
    assert len(ts04) == 1 and "mati" in ts04[0].det
    assert res.curt_mw.shape == (24, 0) and res.curt_why == {} and res.energy.curt_mwh == {}
    assert not rules(res, "TS08")
    pv = hourly(TYPICAL["tip-pv"], YEAR)[:24]
    np.testing.assert_allclose(res.gen_p[:, col(res.gen_ids, "PV1")], 100.0 * pv, atol=1e-9)
    balance(res)
    assert res.meta["options"]["curtail"] is False
    assert ts_is_current(res, net, YEAR, 0, 24, {"curtail": False})
    assert not ts_is_current(res, net, YEAR, 0, 24, {"curtail": True})


def test_surplus_tanpa_yang_dapat_dibatasi():
    """Surplus dari pembangkit berkolom P (bukan PLTS/PLTB berprofil): TS04 tetap dan rinciannya menyebut pembatasan
    sudah dicoba."""
    net = surplus_net()
    net.gens = [Gen("G1", "PLTU A", "coal", 10.0, 2000, None, "a"),
                Gen("G2", "PLTD B", "diesel", 100.0, 2000, None, "b", p=60.0)]
    res = run(net, hours=4, pf=LOOSE)
    ts04 = rules(res, "TS04")
    assert len(ts04) == 1 and "dicoba" in ts04[0].det
    assert res.curt_mw.shape == (4, 0) and not rules(res, "TS08")


def feeder(pv_mw: float = 20.0) -> Network:
    """Penyulang 20 kV 15 km: slack a (PLTU), PLTS dan beban kecil di ujung b (bus PQ). Siang hari tegangan b jauh di
    atas 1,05 pu."""
    return Network(
        buses=[Bus("a", "GH A", 20, "Slack", 2000), Bus("b", "GH B", 20, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 20, 15.0, None, 0.3, 0.35, 400.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 60.0, 2000, None, "a"), Gen("PV1", "PLTS B", "solar", pv_mw, 2000, None, "b")],
        loads=[Load("D1", "Beban B", "b", 2.0, 0.95)], trafos=[], caps=[], growth={YEAR: 1.0},
    )


def test_tegangan_dibatasi_sekan():
    net = feeder()
    off = run(net, curtail=False)
    b, c = col(off.bus_ids, "b"), col(off.gen_ids, "PV1")
    high = off.vm[:, b] > 1.05 + CURT_V_TOL_PU
    assert high.sum() >= 3 and off.vm[:, b].max() > 1.07
    res = run(net)
    assert res.ok.all()
    assert np.all(res.vm[:, b] <= 1.05 + CURT_V_TOL_PU)
    # dua sisi: jam terbatas berakhir dekat batas, tidak jauh di bawahnya (tidak dibatasi berlebihan)
    np.testing.assert_allclose(res.vm[high, b], 1.05, atol=CURT_V_TOL_PU)
    assert np.all(res.curt_mw[high, c] > 0) and np.all(res.curt_mw[~high, c] == 0)
    assert np.all(res.gen_p[:, c] >= 0)
    pv = hourly(TYPICAL["tip-pv"], YEAR)[:24]
    np.testing.assert_allclose(res.gen_p[:, c] + res.curt_mw[:, c], 20.0 * pv, rtol=1e-6, atol=1e-6)
    assert res.curt_why == {"PV1": ("tegangan",)}
    ts08 = rules(res, "TS08")
    assert len(ts08) == 1 and "tegangan" in ts08[0].det and f"{int(high.sum())} jam" in ts08[0].det
    assert not rules(res, "TS04")
    balance(res)


def count_solves(monkeypatch) -> list:
    from nusagrid.engine import timeseries

    calls = []
    real = timeseries.solve_newton

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(timeseries, "solve_newton", counted)
    return calls


def test_tegangan_sekan_paling_banyak_empat_hitungan(monkeypatch):
    net = feeder()
    pv = hourly(TYPICAL["tip-pv"], YEAR)
    noon = int(np.argmax(pv[:24]))
    calls = count_solves(monkeypatch)
    res = run(net, start=noon, hours=1)
    assert res.ok.all() and res.curt_mw[0, col(res.gen_ids, "PV1")] > 0
    assert 2 <= len(calls) <= CURT_V_PASSES


def stiff() -> Network:
    """PLTS di bus PQ c yang tegangannya ditentukan trafo ke bus PV b (setpoint 1,08 pu): menurunkan P PLTS hampir
    tidak menurunkan tegangan c."""
    return Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PV", 2000), Bus("c", "GD C", 20, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 300.0, 2000)],
        trafos=[Trafo("T1", "Trafo C", "b", "c", 60.0, 12.0, 2000, vkr=0.4, kv_hv=150.0, kv_lv=20.0)],
        gens=[Gen("G1", "PLTU A", "coal", 300.0, 2000, None, "a"),
              Gen("G2", "PLTU B", "coal", 100.0, 2000, None, "b", vset=1.08, qmin=-500.0, qmax=500.0),
              Gen("PV1", "PLTS C", "solar", 10.0, 2000, None, "c")],
        loads=[Load("D1", "Beban C", "c", 5.0, 0.95)], caps=[], growth={YEAR: 1.0},
    )


def test_tegangan_tidak_peka(monkeypatch):
    """Review Focus 3 (ketetapan R4b): tegangan bus tidak turun dengan pembatasan, jadi P dibiarkan penuh dan TS08
    menyebutnya; paling banyak 4 hitungan per jam, tanpa galat."""
    net = stiff()
    pv = hourly(TYPICAL["tip-pv"], YEAR)
    noon = int(np.argmax(pv[:24]))
    calls = count_solves(monkeypatch)
    one = run(net, start=noon, hours=1)
    assert one.ok.all() and len(calls) <= CURT_V_PASSES
    res = run(net)
    assert res.ok.all() and res.status != "error"
    c, cb = col(res.gen_ids, "PV1"), col(res.bus_ids, "c")
    np.testing.assert_allclose(res.gen_p[:, c], 10.0 * pv[:24], atol=1e-9)  # P penuh
    assert res.curt_mw.shape == (24, 0) and res.curt_why == {} and res.energy.curt_mwh == {}
    assert res.vm[:, cb].min() > 1.05  # tegangan tetap di atas batas: tidak peka terhadap P
    sunny = int((pv[:24] > 0).sum())
    ts08 = rules(res, "TS08")
    assert len(ts08) == 1 and ts08[0].id == "PV1" and ts08[0].sev == "info"
    assert "P dibiarkan penuh" in ts08[0].det and f"{sunny} jam" in ts08[0].det
    assert "tidak dibatasi" in ts08[0].msg
    balance(res)


def test_dua_plts_sebus_tidak_berlebih():
    """Dua PLTS 10 MW sebus bergerak bersama: tegangan akhir di dekat batas dan pembatasan total sama dengan satu PLTS
    20 MW."""
    one = run(feeder())
    net = feeder()
    net.gens = [net.gens[0], Gen("PV1", "PLTS B1", "solar", 10.0, 2000, None, "b"),
                Gen("PV2", "PLTS B2", "solar", 10.0, 2000, None, "b")]
    two = run(net)
    b = col(two.bus_ids, "b")
    hit = one.curt_mw[:, col(one.gen_ids, "PV1")] > 0
    np.testing.assert_allclose(two.vm[hit, b], 1.05, atol=CURT_V_TOL_PU)
    total = two.curt_mw[:, col(two.gen_ids, "PV1")] + two.curt_mw[:, col(two.gen_ids, "PV2")]
    np.testing.assert_allclose(total, one.curt_mw[:, col(one.gen_ids, "PV1")], rtol=1e-3, atol=1e-3)
    np.testing.assert_allclose(two.curt_mw[:, col(two.gen_ids, "PV1")], two.curt_mw[:, col(two.gen_ids, "PV2")])


def test_energi_terbarukan_sesudah_pembatasan():
    net = surplus_net()
    off = run(net, pf=LOOSE, curtail=False).energy
    res = run(net, pf=LOOSE)
    e = res.energy
    for g in ("PV1", "PV2"):
        assert e.gen_mwh[g] == pytest.approx(off.gen_mwh[g] - e.curt_mwh[g], rel=1e-6)
        assert e.gen_pos_mwh[g] == pytest.approx(float(np.nansum(res.gen_p[:, col(res.gen_ids, g)])), rel=1e-9)
    pos = np.nansum(np.maximum(res.gen_p, 0.0), axis=0)
    ren = pos[col(res.gen_ids, "PV1")] + pos[col(res.gen_ids, "PV2")]
    assert e.renewable_share == pytest.approx(ren / (pos.sum() + e.rest_pos_mwh))
    assert e.gen_mwh["PV1"] < off.gen_mwh["PV1"]


@pytest.mark.parametrize("make", [init_model, two_islands])
def test_curtail_aktif_tanpa_surplus_identik(make):
    on = run(make(), hours=48, curtail=True)
    off = run(make(), hours=48, curtail=False)
    for k in FIELDS:
        assert np.array_equal(getattr(on, k), getattr(off, k), equal_nan=True), k
    assert on.curt_mw.shape == (48, 0) and on.curt_why == {} and on.energy.curt_mwh == {}
    assert not rules(on, "TS08")
    assert on.assumptions == off.assumptions


def test_jam_gagal_nan():
    """Jam pulau gagal: P dibatasi NaN pada pembangkit pulau itu."""
    from nusagrid.core.profiles import HOURS, Profile

    vals = np.full(HOURS, 0.004)  # 20 MW
    vals[12] = 1.0  # beban 5.000 MW hanya pada jam 12: tidak konvergen
    net = surplus_net()
    net.loads = [Load("D1", "Beban B", "b", 5000.0, 0.9, prof="puncak")]
    net.profiles = {"puncak": Profile("puncak", "Puncak", "beban", hours=tuple(vals))}
    res = run(net, pf=LOOSE)
    assert not res.ok[12]
    assert res.curt_mw.shape[1] == 3
    assert np.isnan(res.curt_mw[12]).all()
    assert np.isfinite(res.curt_mw[np.arange(24) != 12]).all()


@pytest.mark.skipif(not __import__("nusagrid.engine.external", fromlist=["x"]).PandapowerEngine().available(),
                    reason="pandapower tidak terpasang")
@pytest.mark.parametrize("make, pf", [(surplus_net, PowerFlowOptions(limits=LOOSE.limits)), (feeder, PowerFlowOptions())])
def test_cek_silang_memakai_p_sesudah_pembatasan(make, pf):
    """Beban puncak pukul 12:00, jadi jam yang dicek pandapower adalah jam terbatas."""
    from nusagrid.core.profiles import Profile

    net = make()
    row = tuple(1.0 if h == 12 else 0.5 for h in range(24))
    net.profiles = {"siang": Profile("siang", "Siang", "beban", day=(row, row))}
    net.load_prof = "siang"
    res = run(net, pf=pf)
    c = col(res.gen_ids, "PV1")
    assert 12 in res.meta["crosscheck"]["hours"] and res.curt_mw[12, c] > 0
    assert res.meta["crosscheck"]["ok"], res.meta["crosscheck"]
    assert not rules(res, "PF15")


@pytest.mark.parametrize("volt, end_p, n_calls, stuck", [
    (lambda p: 1.0 + 0.005 * p, 10.0, 2, False),  # linear: 75 %, lalu tepat di batas
    (lambda p: 1.0 + 0.003 * p, 50.0 / 3.0, 2, False),  # 75 % terlalu rendah: P dinaikkan kembali ke batas
    (lambda p: 1.08 + 0.0 * p, 20.0, 1, True),  # tidak peka: P dibiarkan penuh (R4b)
    (lambda p: 1.10 - 0.001 * p, 20.0, 1, True),  # terbalik: tegangan naik bila P turun
    (lambda p: 1.06 + 0.0005 * p, 0.0, 2, False),  # peka tetapi tidak cukup: P menuju 0, tegangan tetap tinggi
])
def test_sekan_satuan(volt, end_p, n_calls, stuck):
    from nusagrid.engine.ts_curtail import Hour, curtail_hour

    avail = np.array([20.0, 5.0])  # pembangkit kedua di bus PV (tidak dibatasi karena tegangan)
    calls = []

    def solve(cut):
        calls.append(cut.copy())
        p = avail - cut
        return Hour(None, 0.0, np.array([volt(p[0]), 1.2]))

    got = curtail_hour(solve(np.zeros(2)), solve, avail, 100.0, 1e-6, np.array([True, False]), 1.05)
    calls.pop(0)
    assert len(calls) == n_calls <= CURT_V_PASSES - 1
    p = avail - got.cut
    assert p[0] == pytest.approx(end_p) and p[0] >= 0 and got.cut[1] == 0
    assert got.stuck.tolist() == [stuck, False] and not got.surplus.any() and got.surplus_left is None
    assert got.voltage.tolist() == [end_p < 20.0, False]
    assert got.v_open[0] == (end_p < 20.0 and volt(p[0]) > 1.05 + CURT_V_TOL_PU)
    assert not got.v_failed


def test_hitungan_ulang_gagal_dan_alasan_ts04():
    """m1: alasan syarat TS04 tersisa dan hitungan ulang tegangan yang gagal dilaporkan apa adanya."""
    from nusagrid.engine.timeseries import _ts04_tail
    from nusagrid.engine.ts_curtail import FAILED, NO_ROOM, PASSES, Hour, curtail_hour

    avail = np.array([30.0, 10.0])
    v_mask = np.array([True, True])
    flat = np.full(2, 1.0)
    first = Hour(None, -30.0, flat)
    got = curtail_hour(first, lambda cut: None, avail, 9.0, 1e-6, v_mask, 1.05)
    assert got.surplus_left == FAILED and not got.cut.any()
    # P slack naik hanya 0,3 MW per MW dibatasi (di luar rentang kenaikan): 3 hitungan ulang tidak cukup
    weak = lambda cut: Hour(None, -30.0 + 0.3 * float(cut.sum()), flat)  # noqa: E731
    big = np.array([300.0, 100.0])
    got = curtail_hour(first, weak, big, 9.0, 1e-6, v_mask, 1.05)
    assert got.surplus_left == PASSES and got.cut.sum() < big.sum()
    got = curtail_hour(first, weak, np.array([3.0, 1.0]), 9.0, 1e-6, v_mask, 1.05)
    assert got.surplus_left == NO_ROOM
    # tegangan: hitungan 75 % gagal -> P penuh, v_failed
    high = Hour(None, 0.0, np.array([1.08, 1.0]))
    got = curtail_hour(high, lambda cut: None, avail, 100.0, 1e-6, v_mask, 1.05)
    assert got.v_failed and not got.cut.any() and got.surplus_left is None
    text = _ts04_tail([NO_ROOM, PASSES, PASSES, FAILED])
    assert "pada 1 jam tidak ada lagi" in text and "pada 2 jam batas 3 hitungan ulang" in text
    assert "pada 1 jam hitungan ulang pembatasan tidak konvergen" in text
    assert _ts04_tail(["mati", "mati"]).endswith("opsi Batasi PLTS/PLTB mati.")


def test_surplus_satuan_kepekaan_rugi():
    """P slack naik 0,9 MW per MW dibatasi: hitungan ulang kedua memakai kenaikan teramati sehingga tepat di batas."""
    from nusagrid.engine.ts_curtail import Hour, curtail_hour

    avail = np.array([30.0, 10.0])

    def solve(cut):
        return Hour(None, -30.0 + 0.9 * float(cut.sum()), np.full(2, 1.0))

    got = curtail_hour(solve(np.zeros(2)), solve, avail, 9.0, 1e-6, np.array([True, True]), 1.05)
    assert got.hour.p_rest == pytest.approx(-9.0, abs=1e-9)
    assert got.cut[0] / avail[0] == pytest.approx(got.cut[1] / avail[1])
    assert got.surplus.all() and not got.voltage.any()
    # tidak ada yang dapat dibatasi lagi: semua dibatasi, syarat TS04 tetap
    got = curtail_hour(solve(np.zeros(2)), solve, np.array([3.0, 1.0]), 9.0, 1e-6, np.array([True, True]), 1.05)
    np.testing.assert_allclose(got.cut, [3.0, 1.0])


@pytest.mark.parametrize("sens, v0, strong", [
    ([[0.002, 0.0018], [0.0018, 0.002]], [1.0712, 1.0665], True),
    ([[0.0012, 0.0006], [0.0006, 0.0007]], [1.065, 1.055], False),
])
def test_bus_berdekatan_satu_pecahan(sens, v0, strong):
    """R4d: PLTS di bus berbeda yang berdekatan dibatasi dengan satu pecahan bersama; tidak ada yang dipotong ke 0
    karena tetangganya menaikkan tegangannya."""
    from nusagrid.engine.ts_curtail import Hour, curtail_hour

    S, V0 = np.array(sens), np.array(v0)
    avail = np.array([20.0, 20.0])
    calls = []

    def solve(cut):
        calls.append(cut.copy())
        return Hour(None, 0.0, V0 - S @ cut)

    got = curtail_hour(solve(np.zeros(2)), solve, avail, 100.0, 1e-6, np.array([True, True]), 1.05)
    assert len(calls) <= CURT_V_PASSES
    p = avail - got.cut
    assert np.all(p > 1.0) and not got.stuck.any() and not got.v_failed
    np.testing.assert_allclose(p[0] / avail[0], p[1] / avail[1])  # pecahan bersama
    vmax = float((V0 - S @ got.cut).max())
    assert vmax <= 1.05 + CURT_V_TOL_PU
    if strong:
        assert abs(vmax - 1.05) <= CURT_V_TOL_PU


def test_surplus_dan_tegangan_satu_jam_tidak_peka_tetap():
    """Surplus dan tegangan pada jam yang sama: pembangkit tidak peka tegangan (P dibiarkan penuh sesudah langkah
    surplus) memakai MW dibatasi surplus apa adanya, tanpa galat pembulatan yang menandainya dibatasi karena tegangan."""
    from nusagrid.engine.ts_curtail import Hour, curtail_hour

    avail = np.array([30.9, 14.9])  # 14,9 - (14,9 - s) != s dalam float64 untuk MW dibatasi surplus jam ini

    def solve(cut):
        p = avail - cut
        return Hour(None, -30.0 + float(cut.sum()), np.array([1.0 + 0.01 * p[0], 1.08]))

    got = curtail_hour(solve(np.zeros(2)), solve, avail, 9.0, 1e-6, np.array([True, True]), 1.05)
    assert got.surplus.all() and got.surplus_left is None
    assert got.stuck.tolist() == [False, True]
    assert got.voltage.tolist() == [True, False]
    assert got.cut[1] == pytest.approx(14.9 * 21.0 / 45.8)

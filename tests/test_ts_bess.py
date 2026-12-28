"""BESS ber-SOC di deret waktu (engine/ts_storage.py, Ketetapan 5 dan 7): SOC dengan efisiensi satu arah, strategi
jadwal dan pangkas puncak (beban pulau atau cabang), BESS berurutan, temuan TS09, TS10, TS11, jam gagal, dan hasil
model tanpa data tahap 3 yang identik dengan main."""
import dataclasses
import hashlib
import math

import numpy as np
import pytest

from nusagrid.core.model import (
    GEN_T3_KEYS, Bus, Gen, Line, Load, Network, Trafo, gen_data_bad_keys, gen_data_error,
)
from nusagrid.core.profiles import HOURS, TYPICAL, Profile, hour_label, hourly
from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions
from nusagrid.engine.external import PandapowerEngine
from nusagrid.engine.timeseries import RULES, TimeSeriesOptions, run_time_series
from nusagrid.engine.ts_storage import Battery, advance, limit, request

from test_timeseries import CTRL_PF, YEAR, col, mixed, model_profile, oltc_ts, rules, ts, two_islands

needs_pp = pytest.mark.skipif(not PandapowerEngine().available(), reason="pandapower tidak terpasang")
NO_CC = PowerFlowOptions(crosscheck=False)


def bess_net(*bess: Gen, load_mw: float = 60.0) -> Network:
    """Satu pulau: slack a (PLTU 300 MW), saluran L1 a-b 150 kV, trafo T1 b-c 150/20 kV, beban D1 di c dengan profil
    beban-x (bentuk tip-campuran), dan BESS yang diberikan."""
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000), Bus("c", "GD C", 20, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 300.0, 2000)],
        trafos=[Trafo("T1", "Trafo C", "b", "c", 120.0, 12.0, 2000, vkr=0.4, kv_hv=150.0, kv_lv=20.0)],
        gens=[Gen("G1", "PLTU A", "coal", 300.0, 2000, None, "a"), *bess],
        loads=[Load("D1", "Beban C", "c", load_mw, 0.95)], caps=[], growth={YEAR: 1.0},
    )
    net.profiles = {"beban-x": model_profile()}
    net.load_prof = "beban-x"
    return net


def bess(gid: str = "B1", mw: float = 20.0, bus: str = "c", **kw) -> Gen:
    return Gen(gid, f"BESS {gid}", "bess", mw, 2000, None, bus, **kw)


def load_f(hours: int = 24) -> np.ndarray:
    return hourly(model_profile(), YEAR)[:hours]


# ---------------------------------------------------------------- satuan SOC
def battery(**kw) -> Battery:
    base = dict(id="B", col=0, mw=5.0, e_mwh=10.0, eta=0.9, soc_min=0.1, soc_max=0.9, soc=0.5, mode="jadwal",
                prof_col=0, target=None, vf=None, branch_col=-1)
    return Battery(**{**base, **kw})


def test_soc_buang_isi_efisiensi():
    """E 10 MWh, efisiensi bolak-balik 0,81 (satu arah 0,9), SOC 0,5."""
    b = battery()
    p = limit(b, 4.0)  # buang 4 MW: ruang (0,5 - 0,1) x 10 x 0,9 = 3,6 MW
    assert p == pytest.approx(3.6)
    advance(b, p)
    assert b.soc == pytest.approx(0.1, abs=1e-12)
    assert limit(b, 4.0) == pytest.approx(0.0, abs=1e-12)

    b = battery()
    p = limit(b, -4.0)  # isi 4 MW: ruang (0,9 - 0,5) x 10 / 0,9 = 4,44 MW
    assert p == pytest.approx(-4.0)
    advance(b, p)
    assert b.soc == pytest.approx(0.5 + 4.0 * 0.9 / 10.0)
    assert limit(b, -9.0) == pytest.approx(-(0.9 - 0.86) * 10.0 / 0.9)  # dipotong ke mw lalu ke ruang SOC
    assert limit(battery(soc=0.5), 9.0) == pytest.approx(3.6)
    assert limit(battery(soc=0.5, e_mwh=100.0), 9.0) == pytest.approx(5.0)  # dipotong ke mw


def test_permintaan_strategi():
    f = np.array([0.5, -0.25])
    assert request(battery(mw=10.0), f, 0.0, None) == pytest.approx(5.0)
    assert request(battery(mw=10.0, prof_col=1), f, 0.0, None) == pytest.approx(-2.5)
    pk = battery(mode="pangkas", target=50.0, vf=30.0)
    assert request(pk, f, 58.0, None) == pytest.approx(8.0)
    assert request(pk, f, 40.0, None) == 0.0
    assert request(pk, f, 25.0, None) == pytest.approx(-5.0)
    br = battery(mode="pangkas", target=50.0, vf=50.0, branch_col=3)
    assert request(br, f, 999.0, 55.0) == pytest.approx(5.0)
    assert request(br, f, 999.0, 45.0) == pytest.approx(-5.0)


# ---------------------------------------------------------------- strategi di deret waktu
def bess_profile() -> Profile:
    row = [0.0] * 24
    for h in (18, 19, 20, 21):
        row[h] = 0.5
    for h in (10, 11, 12, 13):
        row[h] = -0.5
    return Profile("jadwal-b", "Jadwal BESS", "bess", day=(tuple(row), tuple(row)))


def test_jadwal_mengikuti_profil():
    net = bess_net(bess(prof="jadwal-b", bs_mode="jadwal", e_mwh=200.0))
    net.profiles["jadwal-b"] = bess_profile()
    res = ts(net, hours=24, pf=NO_CC)
    assert res.ok.all()
    assert res.bess_ids == ["B1"] and res.soc.shape == (24, 1) and res.soc.dtype == np.float32
    p = res.gen_p[:, col(res.gen_ids, "B1")]
    for h in (18, 19, 20, 21):
        assert p[h] == pytest.approx(10.0)
    for h in (10, 11, 12, 13):
        assert p[h] == pytest.approx(-10.0)
    assert np.abs(p[[0, 5, 9, 14, 17, 22, 23]]).max() == 0.0
    soc = res.soc[:, 0].astype(float)
    eta = math.sqrt(0.9)
    assert soc[9] == pytest.approx(0.5, abs=1e-6)
    assert soc[10] == pytest.approx(0.5 + 10.0 * eta / 200.0, abs=1e-6)
    assert np.all(np.diff(soc[9:14]) > 0) and np.all(np.diff(soc[17:22]) < 0)
    assert soc[23] == pytest.approx(0.5 + 40.0 * eta / 200.0 - 40.0 / (eta * 200.0), abs=1e-6)
    gen = np.nansum(res.gen_p, axis=1) + res.rest_mw
    np.testing.assert_allclose(gen, res.load_mw + res.loss_mw, rtol=1e-6)
    buang, isi = res.energy.bess_mwh["B1"]
    assert buang == pytest.approx(40.0) and isi == pytest.approx(40.0)
    assert res.profiles["gen:B1"] == ("jadwal-b", "elemen")
    assert not rules(res, "TS02") and not rules(res, "TS10") and not rules(res, "TS11")


def test_jadwal_profil_dipotong_ts06():
    vals = np.zeros(HOURS)
    vals[2], vals[3] = 1.5, -2.0
    net = bess_net(bess(prof="liar", bs_mode="jadwal", e_mwh=200.0))
    net.profiles["liar"] = Profile("liar", "Liar", "bess", hours=tuple(vals))
    res = ts(net, hours=6, pf=NO_CC)
    p = res.gen_p[:, col(res.gen_ids, "B1")]
    assert p[2] == pytest.approx(20.0) and p[3] == pytest.approx(-20.0)
    ts06 = rules(res, "TS06")
    assert len(ts06) == 1 and "liar" in ts06[0].det and "−1" in ts06[0].det


def test_pangkas_beban_pulau():
    f = load_f()
    peak_h = int(np.argmax(f))
    target = 0.8 * 60.0 * f[peak_h]
    net = bess_net(bess(bs_mode="pangkas", ps_target=target, vf_target=0.0, e_mwh=200.0))
    res = ts(net, hours=24, pf=NO_CC)
    base = ts(bess_net(bess()), hours=24, pf=NO_CC)
    assert res.ok.all() and base.ok.all()
    p = res.gen_p[:, col(res.gen_ids, "B1")]
    want = np.maximum(60.0 * f - target, 0.0)
    np.testing.assert_allclose(p, want, atol=1e-9)
    assert p[peak_h] == pytest.approx(0.2 * 60.0 * f[peak_h])
    g1 = col(res.gen_ids, "G1")
    drop = base.gen_p[peak_h, g1] - res.gen_p[peak_h, g1]
    assert drop == pytest.approx(p[peak_h], rel=0.03)
    gen = np.nansum(res.gen_p, axis=1) + res.rest_mw
    np.testing.assert_allclose(gen, res.load_mw + res.loss_mw, rtol=1e-6)
    assert gen.sum() == pytest.approx((res.load_mw + res.loss_mw).sum(), rel=1e-6)
    assert not rules(res, "TS09")


def test_pangkas_isi_lembah():
    f = load_f()
    vf = 60.0 * float(np.median(f))
    net = bess_net(bess(bs_mode="pangkas", ps_target=1e3, vf_target=vf, e_mwh=400.0))
    res = ts(net, hours=24, pf=NO_CC)
    p = res.gen_p[:, col(res.gen_ids, "B1")]
    np.testing.assert_allclose(p, -np.minimum(np.maximum(vf - 60.0 * f, 0.0), 20.0), atol=1e-9)
    assert (p < 0).any() and np.all(np.diff(res.soc[:, 0].astype(float)) >= -1e-9)


def test_soc_habis_ts09():
    f = load_f()
    target = 0.6 * 60.0 * f.max()
    net = bess_net(bess(bs_mode="pangkas", ps_target=target, vf_target=0.0, e_mwh=8.0))
    res = ts(net, hours=24, pf=NO_CC)
    assert res.ok.all()
    soc = res.soc[:, 0]  # float32: batas dibandingkan pada float32 (SOC dihitung float64 dan dipotong ke batas)
    assert soc.min() >= np.float32(0.1) - 1e-9 and soc.max() <= np.float32(0.9) + 1e-9
    p = res.gen_p[:, col(res.gen_ids, "B1")]
    want = np.maximum(60.0 * f - target, 0.0)
    short = [int(h) for h in np.flatnonzero(p < want - 1e-6)]
    assert short and soc[short[-1]] == np.float32(0.1)
    ts09 = rules(res, "TS09")
    assert len(ts09) == 1 and ts09[0].sev == "caution" and ts09[0].k == "gen" and ts09[0].id == "B1"
    assert f"{len(short)} jam" in ts09[0].det and hour_label(YEAR, short[0]) in ts09[0].det


def test_dua_bess_pangkas_berurutan():
    f = load_f()
    peak_h = int(np.argmax(f))
    target = 60.0 * f[peak_h] - 15.0
    net = bess_net(bess("B1", mw=5.0, bs_mode="pangkas", ps_target=target, vf_target=0.0, e_mwh=500.0),
                   bess("B2", mw=20.0, bs_mode="pangkas", ps_target=target, vf_target=0.0, e_mwh=500.0))
    res = ts(net, hours=24, pf=NO_CC)
    assert res.bess_ids == ["B1", "B2"]
    p1, p2 = res.gen_p[:, col(res.gen_ids, "B1")], res.gen_p[:, col(res.gen_ids, "B2")]
    assert p1[peak_h] == pytest.approx(5.0) and p2[peak_h] == pytest.approx(10.0)
    np.testing.assert_allclose(p1 + p2, np.maximum(60.0 * f - target, 0.0), atol=1e-9)
    assert not rules(res, "TS09")


def test_pangkas_cabang():
    f = load_f()
    peak_h = int(np.argmax(f))
    base = ts(bess_net(bess()), hours=24, pf=NO_CC)
    t1 = col(base.branch_keys, "trafo:T1")
    target = 50.0
    net = bess_net(bess(bs_mode="pangkas", ps_target=target, vf_target=0.0, ps_branch="trafo:T1", e_mwh=200.0))
    res = ts(net, hours=24, pf=NO_CC)
    assert res.ok.all()
    p = res.gen_p[:, col(res.gen_ids, "B1")]
    assert p[peak_h] > 1.0
    # aliran sisi asal trafo jam puncak: pembebanan x MVA ~ |S|; P pada beban berfaktor daya 0,95
    flow = _branch_p(net, res, peak_h)
    assert flow == pytest.approx(target, rel=0.02)
    assert _branch_p(net, base, peak_h) > target + 1.0
    assert res.loading[peak_h, t1] < base.loading[peak_h, t1]
    text = " ".join(res.assumptions)
    assert "dua hitungan" in text and "kepekaan" in text
    gen = np.nansum(res.gen_p, axis=1) + res.rest_mw
    np.testing.assert_allclose(gen, res.load_mw + res.loss_mw, rtol=1e-6)


def test_dua_bess_cabang_sama_berbagi_target():
    """Dua BESS 10 MW pada cabang target yang sama (E total sama, SOC tidak membatasi) = satu BESS 20 MW: sisa
    aliran dilayani berurutan, bukan setiap BESS menanggapi seluruh kelebihan."""
    one = bess_net(bess("B1", 20.0, bs_mode="pangkas", ps_target=40.0, vf_target=0.0, ps_branch="trafo:T1",
                        e_mwh=1000.0))
    two = bess_net(bess("B1", 10.0, bs_mode="pangkas", ps_target=40.0, vf_target=0.0, ps_branch="trafo:T1",
                        e_mwh=500.0),
                   bess("B2", 10.0, bs_mode="pangkas", ps_target=40.0, vf_target=0.0, ps_branch="trafo:T1",
                        e_mwh=500.0))
    r1, r2 = ts(one, hours=24, pf=NO_CC), ts(two, hours=24, pf=NO_CC)
    assert r1.ok.all() and r2.ok.all()
    p1 = r1.gen_p[:, col(r1.gen_ids, "B1")].astype(float)
    p2 = (r2.gen_p[:, col(r2.gen_ids, "B1")] + r2.gen_p[:, col(r2.gen_ids, "B2")]).astype(float)
    assert p1.max() > 10.0
    np.testing.assert_allclose(p2, p1, atol=1e-4)
    k = col(r1.branch_keys, "trafo:T1")
    np.testing.assert_allclose(r2.loading[:, k], r1.loading[:, k], atol=1e-3)
    assert [x.id for x in rules(r2, "TS09")] == [x.id for x in rules(r1, "TS09")]


def _branch_p(net, res, r) -> float:
    """|P| sisi asal trafo T1 pada baris r: dihitung ulang dari tegangan hasil dengan aliran daya biasa yang setara."""
    from nusagrid.engine import run_power_flow

    p_b = {g: float(res.gen_p[r, col(res.gen_ids, g)]) for g in res.gen_ids if g != "G1"}
    plain = dataclasses.replace(net, gens=[dataclasses.replace(g, bs_mode=None, p=p_b.get(g.id)) for g in net.gens])
    pf = run_power_flow(plain, YEAR, PowerFlowOptions(level=float(load_f(24)[r]), engine="native", crosscheck=False))
    br = pf.branches["trafo:T1"]
    assert br.loading_pct == pytest.approx(float(res.loading[r, col(res.branch_keys, "trafo:T1")]), abs=1e-3)
    return abs(br.p_from_mw)


def test_cabang_target_tidak_sah_ts10():
    net = two_islands()
    net.lines.append(Line("L9", "a", "c", 150, 30.0, None, 0.1, 0.4, 200.0, 2030))  # belum beroperasi
    net.gens += [Gen("BX", "BESS X", "bess", 10.0, 2000, None, "c", bs_mode="pangkas", ps_target=1.0, ps_branch="line:L3"),
                 Gen("BY", "BESS Y", "bess", 10.0, 2000, None, "c", bs_mode="pangkas", ps_target=1.0, ps_branch="line:L9"),
                 Gen("BZ", "BESS Z", "bess", 10.0, 2000, None, "c", bs_mode="pangkas", ps_target=1.0, ps_branch="line:L77")]
    res = ts(net, hours=24, pf=NO_CC)
    assert res.ok.all()
    for g in ("BX", "BY", "BZ"):
        np.testing.assert_array_equal(res.gen_p[:, col(res.gen_ids, g)], 0.0)
        np.testing.assert_allclose(res.soc[:, res.bess_ids.index(g)], 0.5)
    ts10 = {i.id: i for i in rules(res, "TS10")}
    assert set(ts10) == {"BX", "BY", "BZ"} and all(i.sev == "caution" and i.k == "gen" for i in ts10.values())
    assert "line:L3" in ts10["BX"].det and "0 MW" in ts10["BX"].det
    assert "tidak dikenal" in ts10["BZ"].det
    assert not rules(res, "TS09")


def test_data_bess_tidak_lengkap_ts10():
    net = bess_net(bess("B1", bs_mode="pangkas"), bess("B2", bs_mode="jadwal"),
                   bess("B3", bs_mode="jadwal", prof="tidak-ada"), bess("B4", bs_mode="jadwal", eff=1.5))
    res = ts(net, hours=4, pf=NO_CC)
    assert res.ok.all() and res.bess_ids == ["B1", "B2", "B3", "B4"]
    ts10 = {i.id: i.det for i in rules(res, "TS10")}
    assert set(ts10) == {"B1", "B2", "B3", "B4"}
    assert "Target puncak" in ts10["B1"] and "tidak-ada" in ts10["B3"] and "Efisiensi" in ts10["B4"]
    for g in res.bess_ids:
        np.testing.assert_array_equal(res.gen_p[:, col(res.gen_ids, g)], 0.0)
    assert np.isnan(res.soc[:, 3]).all() and np.isfinite(res.soc[:, :3]).all()
    assert not [i for i in rules(res, "TS02") if i.id in ts10]


def test_e_mwh_tipikal_ts11():
    net = bess_net(bess(mw=10.0, prof="semua", bs_mode="jadwal"))
    net.profiles["semua"] = Profile("semua", "Buang", "bess", day=((0.5,) * 24, (0.5,) * 24))
    res = ts(net, hours=2, pf=NO_CC)
    eta = math.sqrt(0.9)
    assert float(res.soc[0, 0]) == pytest.approx(0.5 - 5.0 / (eta * 20.0), abs=1e-6)
    ts11 = rules(res, "TS11")
    assert len(ts11) == 1 and ts11[0].sev == "info" and ts11[0].id == "B1" and "20 MWh" in ts11[0].det
    assert RULES["TS09"][0] == "caution" and RULES["TS10"][0] == "caution" and RULES["TS11"][0] == "info"


def test_soc_awal_dipotong_dan_nilai_tipikal_dilaporkan():
    net = bess_net(bess(prof="nol", bs_mode="jadwal", soc_min=0.6, soc_max=0.95, e_mwh=50.0))
    net.profiles["nol"] = Profile("nol", "Nol", "bess", day=((0.0,) * 24, (0.0,) * 24))
    res = ts(net, hours=2, pf=NO_CC)
    np.testing.assert_allclose(res.soc[:, 0], 0.6)
    text = " ".join(res.assumptions)
    assert "B1" in text and "SOC awal" in text and "efisiensi" in text.lower()


def test_jam_gagal_soc_tetap():
    vals = np.full(HOURS, 0.1)
    vals[5] = 1.0  # beban 1.000 MW hanya pada jam 5: tidak konvergen
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 100.0, None, 0.1, 0.4, 300.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 2000.0, 2000, None, "a"),
              Gen("B1", "BESS B", "bess", 10.0, 2000, None, "b", prof="buang", bs_mode="jadwal", e_mwh=100.0)],
        loads=[Load("D1", "Beban B", "b", 1000.0, 1.0, prof="puncak")], trafos=[], caps=[], growth={YEAR: 1.0},
    )
    net.profiles = {"puncak": Profile("puncak", "Puncak", "beban", hours=tuple(vals)),
                    "buang": Profile("buang", "Buang", "bess", day=((0.5,) * 24, (0.5,) * 24))}
    res = ts(net, hours=8, pf=NO_CC)
    assert not res.ok[5] and res.ok[np.arange(8) != 5].all()
    p = res.gen_p[:, col(res.gen_ids, "B1")]
    assert np.isnan(p[5]) and p[4] == pytest.approx(5.0) and p[6] == pytest.approx(5.0)
    soc = res.soc[:, 0]
    assert soc[5] == soc[4] and soc[6] < soc[5]
    assert res.energy.bess_mwh["B1"][0] == pytest.approx(5.0 * 7)


def test_bess_di_bus_slack_dan_pv_berstrategi():
    """BESS berstrategi di bus slack mengurangi injeksi slack dan di bus PV menambah pg (bukan aturan tahap 1)."""
    net = two_islands()
    net.profiles["semua"] = Profile("semua", "Buang", "bess", day=((0.5,) * 24, (0.5,) * 24))
    net.gens += [Gen("BA", "BESS A", "bess", 10.0, 2000, None, "a", prof="semua", bs_mode="jadwal", e_mwh=500.0),
                 Gen("BB", "BESS B", "bess", 8.0, 2000, None, "b", prof="semua", bs_mode="jadwal", e_mwh=500.0, p=1.0)]
    res = ts(net, hours=6, pf=NO_CC)
    assert res.ok.all()
    np.testing.assert_allclose(res.gen_p[:, col(res.gen_ids, "BA")], 5.0)
    np.testing.assert_allclose(res.gen_p[:, col(res.gen_ids, "BB")], 4.0)
    gen = np.nansum(res.gen_p, axis=1) + res.rest_mw
    np.testing.assert_allclose(gen, res.load_mw + res.loss_mw, rtol=1e-6)
    base = ts(two_islands(), hours=6, pf=NO_CC)
    g1 = col(res.gen_ids, "G1")
    np.testing.assert_allclose(base.gen_p[:, g1] - res.gen_p[:, g1], 9.0, atol=0.2)


@needs_pp
def test_cek_silang_dengan_bess():
    f = load_f()
    net = bess_net(bess(bs_mode="pangkas", ps_target=0.8 * 60.0 * f.max(), vf_target=0.0, e_mwh=200.0),
                   bess("B2", bus="b", prof="jadwal-b", bs_mode="jadwal", e_mwh=200.0))
    net.profiles["jadwal-b"] = bess_profile()
    res = ts(net, hours=24)
    assert res.meta["crosscheck"]["ok"], res.meta["crosscheck"]
    assert not rules(res, "PF15")


# ---------------------------------------------------------------- model tanpa data tahap 3 identik dengan main
FIELDS = ("vm", "loading", "gen_p", "load_mw", "loss_mw", "rest_mw", "ok", "rest_pos_mw", "ctrl_pos")
# sidik larik hasil (sha256, 16 heksa pertama) yang dihitung pada main 5760b05 sebelum tahap 3
MAIN_HASH = {
    "contoh": "d60e9b064c4407f9",
    "dua_pulau": "c1483b7e9d02afb1",
    "campuran": "64c6dcea3008d2ef",
    "oltc": "581d7d9738818a0b",
}


def _digest(res) -> str:
    h = hashlib.sha256()
    for k in FIELDS:
        a = np.ascontiguousarray(getattr(res, k))
        h.update(f"{k}{a.shape}{a.dtype}".encode())
        h.update(a.tobytes())
    return h.hexdigest()[:16]


@pytest.mark.parametrize("name", list(MAIN_HASH))
def test_tanpa_data_tahap3_identik(name):
    mk, pf, start = {
        "contoh": (init_model, PowerFlowOptions(crosscheck=False), 0),
        "dua_pulau": (two_islands, PowerFlowOptions(crosscheck=False), 0),
        "campuran": (mixed, PowerFlowOptions(crosscheck=False), 4000),
        "oltc": (oltc_ts, PowerFlowOptions(tap_control=True, **CTRL_PF), 0),
    }[name]
    res = run_time_series(mk(), YEAR, TimeSeriesOptions(start=start, hours=48, pf=pf))
    assert _digest(res) == MAIN_HASH[name]
    assert res.bess_ids == [] and res.soc.shape == (48, 0) and res.energy.bess_mwh == {}


def test_asumsi_hanya_strategi_yang_dipakai():
    net = bess_net(bess(prof="jadwal-b", bs_mode="jadwal", e_mwh=200.0))
    net.profiles["jadwal-b"] = bess_profile()
    text = " ".join(ts(net, hours=2, pf=NO_CC).assumptions)
    assert "Jadwal:" in text and "Pangkas puncak:" not in text
    net = bess_net(bess(bs_mode="pangkas", ps_target=40.0, e_mwh=200.0))
    text = " ".join(ts(net, hours=2, pf=NO_CC).assumptions)
    assert "Pangkas puncak:" in text and "Jadwal:" not in text
    net = bess_net(bess(bs_mode="pangkas", e_mwh=200.0))  # tanpa target: diam (TS10)
    text = " ".join(ts(net, hours=2, pf=NO_CC).assumptions)
    assert "BESS berstrategi" in text and "Pangkas puncak:" not in text and "Jadwal:" not in text


def test_bess_diam_tidak_mencatat_profil():
    """BESS jadwal yang diam karena TS10 (efisiensi tidak sah) tidak tercatat memakai profilnya."""
    net = bess_net(bess(prof="jadwal-b", bs_mode="jadwal", e_mwh=200.0, eff=1.5))
    net.profiles["jadwal-b"] = bess_profile()
    res = ts(net, hours=2, pf=NO_CC)
    assert rules(res, "TS10") and "gen:B1" not in res.profiles


# ---------------------------------------------------------------- isian tahap 3 yang salah: pesan dan kuncinya
def _gen(**kw):
    return Gen("G-9", "uji", "bess", 10.0, 2026, None, "b1", **kw)


def test_target_lembah_lebih_besar_ditolak():
    g = _gen(ps_target=40, vf_target=50)
    assert gen_data_error(g) == "Target lembah (50,00) tidak boleh lebih besar dari Target puncak (40,00)."
    assert gen_data_bad_keys(g) == ("vf_target",)
    for ok in (_gen(ps_target=40, vf_target=40), _gen(vf_target=50), _gen(ps_target=40)):
        assert gen_data_error(ok) is None and gen_data_bad_keys(ok) == ()


@pytest.mark.parametrize("isi, kunci", [
    ({"ps_target": float("nan")}, ("ps_target",)),
    ({"eff": "x"}, ("eff",)),
    ({"bs_mode": "lain"}, ("bs_mode",)),
    ({"q_mode": "lain"}, ("q_mode",)),
    ({"e_mwh": 0.0}, ("e_mwh",)),
    ({"eff": 1.5}, ("eff",)),
    ({"soc_min": 0.9, "soc_max": 0.1}, ("soc_min", "soc_max")),
    ({"soc_min": 0.95}, ("soc_min",)),
    ({"soc_max": 1.2}, ("soc_max",)),
    ({"soc0": 0.95}, ("soc0",)),
    ({"pf_g": 0.0}, ("pf_g",)),
    ({"qv_v1": 1.05, "qv_v2": 1.0}, ("qv_v1", "qv_v2")),
    ({"qv_v1": 1.05}, ("qv_v1",)),
    ({"qv_v2": 0.9}, ("qv_v2",)),
    ({"qv_q": -0.1}, ("qv_q",)),
    ({"ps_target": 1.0, "vf_target": 2.0}, ("vf_target",)),
])
def test_gen_data_bad_keys_tiap_aturan(isi, kunci):
    g = _gen(**isi)
    assert gen_data_error(g) is not None and gen_data_bad_keys(g) == kunci


def test_gen_t3_keys_tetap():
    assert GEN_T3_KEYS == (
        "e_mwh", "eff", "soc_min", "soc_max", "soc0", "bs_mode", "ps_target", "ps_branch", "vf_target",
        "q_mode", "pf_g", "qv_v1", "qv_v2", "qv_q",
    )


# ---------------------------------------------------------------- satu urutan, arah aliran, TS12, trafo3
def test_target_berbeda_satu_urutan():
    """Dua BESS pangkas beban pulau, target 50 dan 45 MW, beban puncak 60 MW: satu urutan; BESS kedua hanya
    menutup sisa sesudah BESS pertama (total 15 MW, bukan 10 + 15)."""
    f = load_f()
    peak_h = int(np.argmax(f))
    load_mw = 60.0 / f[peak_h]
    net = bess_net(bess("B1", 20.0, bs_mode="pangkas", ps_target=50.0, vf_target=0.0, e_mwh=500.0),
                   bess("B2", 20.0, bs_mode="pangkas", ps_target=45.0, vf_target=0.0, e_mwh=500.0), load_mw=load_mw)
    res = ts(net, hours=24, pf=NO_CC)
    assert res.ok.all()
    p1, p2 = res.gen_p[:, col(res.gen_ids, "B1")], res.gen_p[:, col(res.gen_ids, "B2")]
    assert p1[peak_h] == pytest.approx(10.0) and p2[peak_h] == pytest.approx(5.0)
    np.testing.assert_allclose(p1 + p2, np.maximum(load_mw * f - 45.0, 0.0), atol=1e-6)
    assert not rules(res, "TS09")


def test_cabang_aliran_balik_mengisi():
    """BESS di sisi hilir trafo T1 (bus c); PLTS 200 MW di c membuat aliran T1 berbalik di siang hari melebihi target:
    BESS mengisi (P < 0) dan SOC naik di jam itu; malam dengan aliran maju di atas target: membuang."""
    target = 30.0
    net = bess_net(bess("B1", 20.0, bs_mode="pangkas", ps_target=target, vf_target=0.0, ps_branch="trafo:T1",
                        e_mwh=400.0))
    net.gens.append(Gen("PV9", "PLTS C", "solar", 200.0, 2000, None, "c"))
    res = ts(net, hours=24, pf=NO_CC, curtail=False)
    assert res.ok.all()
    f, pv = load_f(), hourly(TYPICAL["tip-pv"], YEAR)[:24]
    back = 200.0 * pv - 60.0 * f  # aliran T1 dari c ke b (tanpa rugi)
    p = res.gen_p[:, col(res.gen_ids, "B1")].astype(float)
    soc = res.soc[:, 0].astype(float)
    rev = [h for h in range(24) if back[h] > target + 5.0]
    fwd = [h for h in range(24) if -back[h] > target + 5.0]
    assert rev and fwd
    for h in rev:
        assert p[h] < -1.0
        before = soc[h - 1] if h else 0.5
        assert soc[h] > before
    for h in fwd:
        assert p[h] > 1.0
    assert not rules(res, "TS12") and not rules(res, "TS10")


def test_cabang_di_jaring_tertutup_ts12():
    """Cabang target T1 di jaring tertutup (trafo T2 a-c sejajar jalur L1-T1): arah tidak dapat ditentukan, satu TS12
    (info), besar aliran dipakai seperti sebelumnya."""
    net = bess_net(bess("B1", 20.0, bs_mode="pangkas", ps_target=10.0, vf_target=0.0, ps_branch="trafo:T1",
                        e_mwh=1000.0))
    net.trafos.append(Trafo("T2", "Trafo C2", "a", "c", 120.0, 12.0, 2000, vkr=0.4, kv_hv=150.0, kv_lv=20.0))
    res = ts(net, hours=24, pf=NO_CC)
    assert res.ok.all()
    ts12 = rules(res, "TS12")
    assert len(ts12) == 1 and ts12[0].sev == "info" and ts12[0].k == "gen" and ts12[0].id == "B1"
    assert "arah aliran cabang target tidak dapat ditentukan" in ts12[0].msg
    assert "jaring tertutup" in ts12[0].det and "besar aliran" in ts12[0].det.lower()
    assert RULES["TS12"] == ("info", "Arah aliran cabang target tidak dapat ditentukan")
    p = res.gen_p[:, col(res.gen_ids, "B1")]
    assert (p > 1.0).all()
    assert not rules(res, "TS10")


def test_cabang_paralel_arah_dapat_ditentukan():
    """Cabang target T1 paralel dengan T2 (bus b-c sama), BESS di sisi beban c: bukan jaring tertutup lewat bus lain,
    jadi arah tetap terbaca (sisi +1) dan tidak ada TS12."""
    net = bess_net(bess("B1", 20.0, bs_mode="pangkas", ps_target=10.0, vf_target=0.0, ps_branch="trafo:T1",
                        e_mwh=1000.0))
    net.trafos.append(Trafo("T2", "Trafo C2", "b", "c", 120.0, 12.0, 2000, vkr=0.4, kv_hv=150.0, kv_lv=20.0))
    res = ts(net, hours=24, pf=NO_CC)
    assert res.ok.all()
    assert not rules(res, "TS12") and not rules(res, "TS10")
    assert (res.gen_p[:, col(res.gen_ids, "B1")] > 1.0).all()


def test_branch_side_paralel_dan_jaring():
    """Semua cabang dengan pasangan ujung yang sama (arah mana pun) diabaikan; jalur lain lewat bus lain tetap 0."""
    from types import SimpleNamespace

    from nusagrid.engine.ts_storage import branch_side

    def case(*pairs):
        return SimpleNamespace(f=np.array([a for a, _ in pairs]), t=np.array([c for _, c in pairs]))

    radial = case((0, 1), (1, 2), (2, 1))  # cabang 1 dan 2 paralel, arah berlawanan
    for k in (1, 2):
        assert branch_side(radial, k, 2) == (1 if k == 1 else -1)
        assert branch_side(radial, k, 0) == (-1 if k == 1 else 1)
    mesh = case((0, 1), (1, 2), (1, 2), (0, 2))
    assert branch_side(mesh, 1, 2) == 0


def test_dispatch_arah_aliran():
    """`flows` bertanda: side +1 memakai P, side -1 memakai -P, side 0 memakai |P|; BESS sesisi berbagi sisa."""
    from nusagrid.engine.ts_storage import dispatch

    f = np.zeros(1)

    def br(side, **kw):
        return battery(mode="pangkas", target=40.0, vf=0.0, branch_col=2, group=2, side=side, mw=100.0,
                       e_mwh=1e4, **kw)

    assert dispatch([br(1)], f, 0.0, {0: 55.0})[0][0] == pytest.approx(15.0)
    assert dispatch([br(-1)], f, 0.0, {0: 55.0})[0][0] == pytest.approx(-55.0)
    assert dispatch([br(-1)], f, 0.0, {0: -55.0})[0][0] == pytest.approx(15.0)
    assert dispatch([br(0)], f, 0.0, {0: -55.0})[0][0] == pytest.approx(15.0)
    p, short = dispatch([br(-1, soc=0.1), br(-1)], f, 0.0, {0: -55.0, 1: -55.0})
    assert p[0] == 0.0 and p[1] == pytest.approx(15.0) and short == []


def test_ts09_per_bess():
    """Dua BESS bertarget sama yang tidak cukup: TS09 untuk keduanya."""
    f = load_f()
    peak_h = int(np.argmax(f))
    target = 60.0 * f[peak_h] - 30.0
    net = bess_net(bess("B1", 5.0, bs_mode="pangkas", ps_target=target, vf_target=0.0, e_mwh=500.0),
                   bess("B2", 5.0, bs_mode="pangkas", ps_target=target, vf_target=0.0, e_mwh=500.0))
    res = ts(net, hours=24, pf=NO_CC)
    assert res.ok.all()
    ts09 = {i.id: i for i in rules(res, "TS09")}
    assert set(ts09) == {"B1", "B2"}
    assert res.bess_short["B1"] == res.bess_short["B2"] > 0
    assert "BESS B1, BESS B2" in ts09["B2"].det


def test_target_trafo3():
    """BESS dengan cabang target trafo3:T3 dikenali (tanpa TS10) dan memakai aliran belitan HV (beban MV + LV),
    bukan aliran belitan MV tempat BESS terpasang."""
    from nusagrid.core.model import Trafo3

    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000),
               Bus("m", "GD M", 20, "PQ", 2000), Bus("l", "GD L", 6, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 300.0, 2000)],
        trafo3s=[Trafo3("T3", "IBT T3", "b", "m", "l", 100.0, 100.0, 80.0, 12.0, 20.0, 8.0, 2000)],
        gens=[Gen("G1", "PLTU A", "coal", 300.0, 2000, None, "a"),
              bess("B1", 30.0, bus="m", bs_mode="pangkas", ps_target=30.0, vf_target=0.0, ps_branch="trafo3:T3",
                   e_mwh=500.0)],
        loads=[Load("D1", "Beban M", "m", 10.0, 0.95), Load("D2", "Beban L", "l", 40.0, 0.95)],
        caps=[], growth={YEAR: 1.0},
    )
    net.profiles = {"beban-x": model_profile()}
    net.load_prof = "beban-x"
    res = ts(net, hours=24, pf=NO_CC)
    assert res.ok.all()
    assert not rules(res, "TS10") and not rules(res, "TS12")
    f = load_f()
    peak_h = int(np.argmax(f))
    p = res.gen_p[:, col(res.gen_ids, "B1")].astype(float)
    # aliran HV jam puncak ~ 50 x 0,95 = 47,5 MW (+ rugi) -> buang ~ 17,5 MW; aliran MV (~9,5 MW) tidak akan membuang
    assert 15.0 < p[peak_h] < 20.0
    hv = 50.0 * f
    assert (p[hv > 32.0] > 0.0).all()

"""Pandapower pada bus ber-ZIP: beban ZIP berbobot per bus, dan beban di bus bantu bila busnya punya sgen atau generator
PV. pandapower 3.5.6 mengalikan bagian ZIP bus dengan P bersih (beban dikurangi sgen, juga dikurangi generator yang
mentok batas Q) dan merata-ratakan persentase beban tanpa bobot."""
import numpy as np
import pytest

from nusagrid.core.model import Bus, Gen, Line, Load, Network, Trafo
from nusagrid.engine import PowerFlowOptions, build_plan, run_power_flow
from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series

pp = pytest.importorskip("pandapower")

YEAR = 2000  # faktor pertumbuhan 1: beban model = beban hitung


def _net(solar=(6.0,), loads=((10.0, 40.0, 30.0),), **solar_kw) -> Network:
    """Slack - saluran - bus "c" 20 kV. `solar`: P tiap PLTS (MW); `loads`: (MW, zp, ip) tiap beban."""
    return Network(
        buses=[Bus("s", "GI S", 20, "Slack", 2000), Bus("c", "GI C", 20, "PQ", 2000)],
        lines=[Line("L-1", "s", "c", 20, 20.0, "x", 0.06, 0.2, 40.0, 2000, 2)],
        gens=[Gen("G-1", "Grid", "import", 200.0, 2000, None, "s")]
        + [Gen(f"G-{i + 2}", f"PLTS {i}", "solar", p, 2000, None, "c", p=p, **solar_kw) for i, p in enumerate(solar)],
        loads=[Load(f"D-{i + 1}", f"Beban {i}", "c", mw, 0.9, zp=z, ip=c) for i, (mw, z, c) in enumerate(loads)],
    )


def _sama(net: Network):
    a = run_power_flow(net, YEAR, engine="native")
    b = run_power_flow(net, YEAR, engine="pandapower")
    assert a.status == b.status == "ok"
    dv = max(abs(a.buses[k].vm_pu - b.buses[k].vm_pu) for k in a.buses)
    assert dv <= 1e-6, f"|dV| = {dv:.3e} pu"
    assert "PF15" not in [i.rule for i in b.issues]
    assert b.meta["crosscheck"]["ok"] is True
    return a, b


def test_zip_sgen_sama_native():
    _sama(_net())


@pytest.mark.parametrize("p", [25.0, 10.0])  # beban bersih negatif dan tepat nol
def test_zip_sgen_ekspor(p):
    _sama(_net(solar=(p,)))


def test_dua_beban_zip_berbeda_sebus():
    _sama(_net(solar=(), loads=((8.0, 100.0, 0.0), (2.0, 0.0, 0.0))))


def test_persen_berbobot_tidak_melewati_100():
    """Pembulatan rata-rata berbobot tidak boleh membuat Z + I > 100 (pandapower menolaknya)."""
    _sama(_net(loads=((0.1, 70.1, 29.9), (0.2, 70.1, 29.9), (0.7, 33.3, 66.7))))


def test_bus_bantu_tidak_tampil():
    a, b = _sama(_net(solar=(6.0, 3.0)))
    assert set(a.buses) == set(b.buses) == {"s", "c"}
    assert set(a.branches) == set(b.branches)
    assert b.gens["G-2"].p_mw == pytest.approx(6.0) and b.gens["G-3"].p_mw == pytest.approx(3.0)


def test_bus_bantu_hanya_di_bus_ber_zip():
    from nusagrid.engine.pp_pf import build_island_net

    def build(net):
        plan = build_plan(net, YEAR)
        return build_island_net(plan.islands[0], plan.topo.net, plan)

    ppn = build(_net(solar=(6.0, 3.0)))
    pn = ppn.net
    assert len(pn.bus) == 3 and sorted(pn.bus.name) == ["c", "s", "~c"]
    aux = int(pn.bus.index[pn.bus.name == "~c"][0])
    real = ppn.idx_of["c"]
    assert aux not in ppn.bus_of and set(ppn.idx_of) == {"s", "c"}
    assert pn.load.bus.tolist() == [aux]
    assert pn.sgen.bus.tolist() == [real, real] and pn.ext_grid.bus.tolist() == [ppn.idx_of["s"]]
    plain = build(_net(loads=((10.0, None, None),))).net  # tanpa ZIP: jaringan seperti sebelumnya
    assert len(plain.bus) == 2 and len(plain.switch) == 0 and len(plain.impedance) == 0
    alone = build(_net(solar=())).net  # ber-ZIP tanpa sgen atau generator PV: jaringan seperti sebelumnya
    assert len(alone.bus) == 2 and len(alone.impedance) == 0


def test_bus_bantu_dengan_geser_fasa():
    """Start runpp dengan sudut awal geser fasa: bus bantu memakai sudut bus asalnya."""
    net = _net()
    net.buses = [Bus("t", "GI T", 150, "Slack", 2000), Bus("s", "GI S", 20, "PQ", 2000), net.buses[1]]
    net.gens[0].bus = "t"
    net.trafos = [Trafo("T-1", "TD", "t", "s", 100.0, 10.0, 2000, shift=150.0)]
    _sama(net)


def test_kerugian_tidak_memuat_penyambung():
    a, b = _sama(_net(solar=(25.0,), q_mode="pf", pf_g=0.9))
    assert b.branches["line:L-1"].loss_mw == pytest.approx(a.branches["line:L-1"].loss_mw, abs=1e-6)
    assert np.isclose(sum(x.loss_mw for x in a.branches.values()), sum(x.loss_mw for x in b.branches.values()), atol=1e-6)


def test_cek_silang_deret_waktu_dengan_bus_bantu():
    """Cek silang jam puncak dan lembah membangun jaringan pandapower yang sama (dengan bus bantu)."""
    res = run_time_series(_net(solar=(25.0,)), YEAR, TimeSeriesOptions(start=0, hours=24))
    cc = res.meta["crosscheck"]
    assert cc["ok"] and cc["engine"] == "pandapower" and cc["dv_pu"] <= 1e-6, cc
    assert set(res.bus_ids) == {"s", "c"}


def test_slack_terdistribusi_dengan_bus_bantu():
    net = _net()
    net.gens[0].slack_w = 1.0
    b = run_power_flow(net, YEAR, PowerFlowOptions(distributed_slack=True), engine="pandapower")
    assert b.status == "ok" and b.meta["crosscheck"]["ok"], b.meta["crosscheck"]
    assert set(b.buses) == {"s", "c"}


def test_persen_berbobot_dan_tanda_campuran():
    """Bobot P untuk bagian P dan bobot Q untuk bagian Q; bertanda campuran: persentase per beban dipertahankan."""
    from nusagrid.engine.pp_pf import _zip_percent

    a, b = Load("D-1", "A", "c", 1.0, 0.9, zp=100.0), Load("D-2", "B", "c", 1.0, 0.9, ip=40.0)
    (zp, ip, zq, iq), zipped = _zip_percent([(a, 8.0, 1.0), (b, 2.0, 3.0)])
    assert zipped == {"c"}
    assert zp == pytest.approx([80.0, 80.0]) and ip == pytest.approx([8.0, 8.0])
    assert zq == pytest.approx([25.0, 25.0]) and iq == pytest.approx([30.0, 30.0])
    (zp, ip, zq, iq), _ = _zip_percent([(a, 8.0, 1.0), (b, -2.0, 3.0)])
    assert zp == [100.0, 0.0] and ip == [0.0, 40.0]  # P campuran: per beban
    assert zq == pytest.approx([25.0, 25.0])  # Q bertanda sama: berbobot


def _net_pv(qmax: float) -> Network:
    """Bus "c" bertipe PV dengan PLTD pengatur tegangan di samping beban ZIP."""
    net = _net(solar=())
    net.buses[1] = Bus("c", "GI C", 20, "PV", 2000)
    net.gens.append(Gen("G-9", "PLTD", "diesel", 10.0, 2000, None, "c", qmin=-qmax, qmax=qmax, vset=1.03, p=5.0))
    return net


@pytest.mark.parametrize("qmax", [1.0, 500.0])  # mentok batas Q dan tetap mengatur tegangan
def test_generator_pv_di_bus_ber_zip(qmax):
    a, b = _sama(_net_pv(qmax))
    assert a.gens["G-9"].at_q_limit == b.gens["G-9"].at_q_limit == ("max" if qmax == 1.0 else "")
    assert b.gens["G-9"].q_mvar == pytest.approx(a.gens["G-9"].q_mvar, abs=1e-4)
    assert set(a.buses) == set(b.buses) == {"s", "c"}
    for k in a.buses:  # beban hasil tetap di bus model
        assert b.buses[k].p_load_mw == pytest.approx(a.buses[k].p_load_mw, abs=1e-5)
        assert b.buses[k].q_load_mvar == pytest.approx(a.buses[k].q_load_mvar, abs=1e-5)
    if qmax != 1.0:
        assert b.buses["c"].vm_pu == pytest.approx(1.03, abs=1e-9)  # pengaturan di bus asli

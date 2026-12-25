"""Mesin hubung singkat semua bus native (engine/sc_native.py): Ik", ip, Ith seluruh bus satu pulau sekaligus.

Acuan:
  * per bus: `fault_native.solve_fault` (Ik" IEC, arus sumber) harus sama dalam 1e-9;
  * pandapower 3.5.6 `calc_sc` (lewat `run_short_circuit`, yang pada tahap ini masih memakai pandapower): Ik" 3F dan
    2F dalam 1e-3, 1F dalam 1e-2, ip dan Ith (kappa metode C, fc/f = 0,4) dalam 5e-3.
"""
import math
import random
import time
import warnings
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("pandapower")

from nusagrid.core.import_mpc import import_matpower  # noqa: E402
from nusagrid.core.model import Bus, Gen, Line, Network  # noqa: E402
from nusagrid.core.sample import init_model  # noqa: E402
from nusagrid.core.topology import reduce  # noqa: E402
from nusagrid.core.validate import components  # noqa: E402
from nusagrid.engine.fault_case import FaultPoint, build_fault_case  # noqa: E402
from nusagrid.engine.fault_native import KINDS, _factors, _zcol, solve_fault  # noqa: E402
from nusagrid.engine.sc_native import FC_F, all_bus  # noqa: E402
from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit  # noqa: E402
from nusagrid.engine.typical import Typicals  # noqa: E402
from test_engine_shortcircuit import t3_net  # noqa: E402

DATA = Path(__file__).parent / "data" / "matpower"
FAULTS = ("3ph", "2ph", "1ph")


def ieee14() -> Network:
    return import_matpower(str(DATA / "case14.m")).net


def ieee30() -> Network:
    return import_matpower(str(DATA / "case_ieee30.m")).net


def source_islands(net: Network, year: int) -> list:
    """Pulau model hitung yang memiliki sumber tegangan (jaringan luar atau mesin sinkron)."""
    topo = reduce(net, year)
    out = []
    for ids in components(topo.net, year):
        idx = set(ids)
        if any(g.bus in idx and g.cod <= year for g in topo.net.gens):
            out.append(ids)
    return out


def cases(net: Network, year: int, ids: list, case: str = "max", typ=None):
    typ = typ or Typicals()
    topo = reduce(net, year)
    first = next(b for b in ids if b not in topo.stars)
    point = FaultPoint("bus", first)
    fc = build_fault_case(net, year, ids, point, case, typ)
    fcc = build_fault_case(net, year, ids, point, case, typ, method_c=FC_F)
    return fc, fcc


def rel(a: float, b: float) -> float:
    return abs(a - b) / abs(b)


# ---------------------------------------------------------------- sama dengan penyelesai satu titik
@pytest.mark.parametrize("name,net,year", [
    ("contoh", init_model(), 2030), ("ieee14", ieee14(), 2026), ("t3", t3_net(vk0_hm=10.0, vk0_hl=15.0, vk0_ml=5.0), 2026),
    ("t3 Yd", t3_net(vg="YNd5d5"), 2026),  # sisi delta: bus tanpa jalur urutan nol, 1 fasa = 0
])
def test_sama_dengan_solve_fault_per_bus(name, net, year):
    rnd = random.Random(7)
    for ids in source_islands(net, year):
        fc, fcc = cases(net, year, ids)
        res = all_bus(fc, fcc, KINDS, 1.0, float(net.f_hz))
        n = len(fc.buses)
        for k in rnd.sample(range(n), min(10, n)):
            for f in KINDS:
                sol = solve_fault(fc, f, at=k)
                ref = sol.ikss_iec_pu
                got = res.ikss_pu[f][k]
                if ref == 0.0:
                    assert got == 0.0, (name, k, f, got)
                else:
                    assert rel(got, ref) < 1e-9, (name, k, f, got, ref)
            sol = solve_fault(fc, "3ph", at=k)
            assert np.allclose(res.i_src[k], sol.i_vsrc[1], rtol=1e-9, atol=1e-12), (name, k)
            z1 = _zcol(_factors(fc).lu[1], n, k)[k]
            assert abs(res.z1[k] - z1) <= 1e-9 * abs(z1), (name, k)
            assert rel(res.ikss1_pu[k] + res.ikss2_pu[k], sol.ikss_iec_pu) < 1e-9


# ---------------------------------------------------------------- sama dengan pandapower
def _compare(net: Network, year: int, case: str, f_ith=None) -> dict:
    """Selisih relatif terburuk native vs pandapower per besaran pada semua pulau bersumber. `f_ith`: frekuensi untuk
    m pada Ith (bawaan frekuensi sistem; pandapower `_calc_ith` selalu memakai 50 Hz)."""
    ref = run_short_circuit(net, year, ShortCircuitOptions(case=case, ip=True, ith=True, tk_s=1.0))
    worst = {"3ph": 0.0, "2ph": 0.0, "1ph": 0.0, "ip": 0.0, "ith": 0.0}
    checked = 0
    for ids in source_islands(net, year):
        fc, fcc = cases(net, year, ids, case)
        res = all_bus(fc, fcc, FAULTS, 1.0, float(f_ith or net.f_hz))
        for i, bid in enumerate(fc.model_bus):
            if not bid or bid not in ref.buses:
                continue
            row = ref.buses[bid]
            ib = fc.base_mva / (math.sqrt(3) * fc.kv[i])
            for f in FAULTS:
                want = row.ikss_ka.get(f)
                got = res.ikss_pu[f][i] * ib
                if want is None or want < 1e-6:
                    assert got < 1e-6, (bid, f, got, want)
                    continue
                worst[f] = max(worst[f], rel(got, want))
            if row.ip_ka is not None:  # pulau yang dihitung pandapower
                worst["ip"] = max(worst["ip"], rel(res.ip_pu[i] * ib, row.ip_ka))
                worst["ith"] = max(worst["ith"], rel(res.ith_pu[i] * ib, row.ith_ka))
                checked += 1
    assert checked > 0
    return worst


@pytest.mark.parametrize("name,make,year,case", [
    ("contoh 2026 max", init_model, 2026, "max"),
    ("contoh 2026 min", init_model, 2026, "min"),
    ("contoh 2030 max", init_model, 2030, "max"),
    ("contoh 2030 min", init_model, 2030, "min"),
    ("ieee14 max", ieee14, 2026, "max"),
    ("ieee30 max", ieee30, 2026, "max"),
    ("ieee30 min", ieee30, 2026, "min"),
])
def test_sama_dengan_pandapower(name, make, year, case):
    """Model 60 Hz (IEEE): m pada Ith memakai frekuensi sistem sesuai IEC 60909-0, pandapower selalu 50 Hz. Ith
    dibandingkan dengan m 50 Hz (cara pandapower) dalam 5e-3; selisih dengan m 60 Hz dicetak dan dilaporkan."""
    net = make()
    worst = _compare(net, year, case, f_ith=50.0)
    print(f"\n{name}: " + ", ".join(f"{k} {v:.2e}" for k, v in worst.items()))
    assert worst["3ph"] < 1e-3 and worst["2ph"] < 1e-3, worst
    assert worst["1ph"] < 1e-2, worst
    assert worst["ip"] < 5e-3 and worst["ith"] < 5e-3, worst
    if net.f_hz != 50.0:
        iec = _compare(net, year, case)
        print(f"{name}: Ith dengan m {net.f_hz:g} Hz (IEC) vs pandapower (m 50 Hz): {iec['ith']:.2e}")
        assert iec["ith"] < 1e-2, iec


def test_ith_memakai_frekuensi_sistem():
    """m = (e^(4 f Tk ln(kappa - 1)) - 1) / (2 f Tk ln(kappa - 1)) dengan f frekuensi sistem."""
    from nusagrid.engine.sc_native import ith_m

    kappa = np.array([1.02, 1.3, 1.8, 1.99, 1.995, 2.0])
    for f in (50.0, 60.0):
        for tk in (0.1, 1.0):
            lg = np.log(kappa[:4] - 1)
            want = (np.exp(4 * f * tk * lg) - 1) / (2 * f * tk * lg)
            got = ith_m(kappa, tk, f)
            assert np.allclose(got[:4], want, rtol=1e-12, atol=0)
            assert np.all(got[4:] == 0.0)


# ---------------------------------------------------------------- kontribusi sumber
@pytest.mark.parametrize("make,year", [(init_model, 2030), (ieee14, 2026)])
def test_kontribusi_sumber_jumlahnya_arus_gangguan(make, year):
    net = make()
    for ids in source_islands(net, year):
        fc, _ = cases(net, year, ids)
        res = all_bus(fc, None, ("3ph",), 1.0, float(net.f_hz))
        assert res.kappa is None and res.ip_pu is None and res.ith_pu is None
        for k in range(len(fc.buses)):
            sol = solve_fault(fc, "3ph", at=k)
            u = res.i_inv[k] if res.i_inv is not None else np.zeros(0)
            total = res.i_src[k].sum() + u.sum()
            assert abs(total - sol.i_seq[1]) <= 1e-6 * abs(sol.i_seq[1]), (k, total, sol.i_seq[1])


def test_inverter_ikut_dalam_kontribusi_dan_ip():
    """Pulau dengan inverter: arus sumber + injeksi inverter = arus gangguan, dan ip memuat bagian sumber arus."""
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 30, None, 0.119, 0.397, 200, 2020, 1)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=2000.0),
              Gen("PV", "Surya", "solar", 50, 2020, None, "B")],
    )
    ids = source_islands(net, 2026)[0]
    fc, fcc = cases(net, 2026, ids)
    assert fc.isources
    res = all_bus(fc, fcc, FAULTS, 1.0, 50.0)
    for k in range(len(fc.buses)):
        sol = solve_fault(fc, "3ph", at=k)
        total = res.i_src[k].sum() + res.i_inv[k].sum()
        assert abs(total - sol.i_seq[1]) <= 1e-6 * abs(sol.i_seq[1])
        assert res.ikss2_pu[k] > 0
        assert rel(res.ip_pu[k], math.sqrt(2) * (res.kappa[k] * res.ikss1_pu[k] + res.ikss2_pu[k])) < 1e-12
    worst = _compare(net, 2026, "max")
    assert worst["ip"] < 5e-3 and worst["ith"] < 5e-3, worst


# ---------------------------------------------------------------- R nol (Review Focus 2)
def test_r_nol_tidak_nan():
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 1, None, 0.0, 12.0, 200, 2020, 1, eq=True)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0)],
    )
    typ = Typicals(grid_rx=0.0)
    ids = source_islands(net, 2026)[0]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        fc, fcc = cases(net, 2026, ids, typ=typ)
        res = all_bus(fc, fcc, FAULTS, 1.0, 50.0)
    assert np.all(res.rx_c == 0.0)
    assert np.all(res.kappa <= 2.0) and np.all(np.isfinite(res.kappa))
    assert np.all(np.isfinite(res.ith_pu)) and np.all(np.isfinite(res.ip_pu))
    # pandapower: m = 0 bila kappa > 1,99, jadi Ith = Ik"
    assert np.allclose(res.ith_pu, res.ikss_pu["3ph"], rtol=1e-12)


def test_metode_c_bawaan_tidak_mengubah_kasus():
    """method_c=None (bawaan) menghasilkan matriks yang identik bit demi bit dengan pemanggilan lama."""
    net = init_model()
    ids = source_islands(net, 2030)[0]
    topo = reduce(net, 2030)
    first = next(b for b in ids if b not in topo.stars)
    a = build_fault_case(net, 2030, ids, FaultPoint("bus", first), "max", Typicals())
    b = build_fault_case(net, 2030, ids, FaultPoint("bus", first), "max", Typicals(), method_c=None)
    for s in range(3):
        assert (a.Y[s] != b.Y[s]).nnz == 0
    c = build_fault_case(net, 2030, ids, FaultPoint("bus", first), "max", Typicals(), method_c=FC_F)
    assert (a.Y[1] != c.Y[1]).nnz > 0
    assert a.buses == c.buses


# ---------------------------------------------------------------- kinerja
@pytest.mark.slow
def test_kinerja_2000_bus():
    from nusagrid.engine.pp_net import PPNet, add_bus, add_line, add_sc_source, empty
    from nusagrid.engine.shortcircuit import _pandapower_island
    from nusagrid.engine.typical import TypicalLog
    from test_perf_pf import spread_2000

    net = spread_2000()
    year = 2026
    ids = source_islands(net, year)[0]
    opt = ShortCircuitOptions()
    typ = opt.typicals
    topo = reduce(net, year)
    cnet = topo.net
    bm = cnet.bus_map()
    idx = set(ids)

    def ppn_build():
        log = TypicalLog()
        ppn = PPNet(empty(opt.base_mva))
        for b in ids:
            add_bus(ppn, bm[b])
        for l in cnet.lines:
            if l.a in idx and l.b in idx:
                add_line(ppn, l, typ, log, zero_seq=True)
        for g in cnet.gens:
            if g.bus in idx:
                add_sc_source(ppn, g, bm[g.bus], typ, log)
        return ppn

    all_bus(*cases(net, year, ids), FAULTS, opt.tk_s, float(net.f_hz))  # pemanasan
    t_pp, t_nat, t_build = [], [], []
    for _ in range(3):  # penyusunan jaringan tidak diukur di kedua sisi; faktor LU dihitung ulang tiap kali
        ppn = ppn_build()
        t = time.perf_counter()
        _pandapower_island(ppn, FAULTS, opt, {})
        t_pp.append(time.perf_counter() - t)
        t = time.perf_counter()
        fc, fcc = cases(net, year, ids)
        t_build.append(time.perf_counter() - t)
        t = time.perf_counter()
        all_bus(fc, fcc, FAULTS, opt.tk_s, float(net.f_hz))
        t_nat.append(time.perf_counter() - t)
    pp_med, nat_med, build_med = sorted(t_pp)[1], sorted(t_nat)[1], sorted(t_build)[1]
    print(f"\nhubung singkat semua bus {len(ids)} bus: native all_bus {nat_med:.3f} s "
          f"(+ susun 2 kasus {build_med:.3f} s), pandapower {pp_med:.3f} s")
    assert nat_med <= 1.5 * pp_med, (nat_med, pp_med)

"""Mesin hubung singkat semua bus native (engine/sc_native.py): Ik", ip, Ith seluruh bus satu pulau sekaligus.

Acuan:
  * per bus: `fault_native.solve_fault` (Ik" IEC, arus sumber) harus sama dalam 1e-9;
  * pandapower 3.5.6 `calc_sc` (jaringan `island_ppnet` + `_pandapower_island`): Ik" 3F dan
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
from nusagrid.core.model import Bus, Gen, Line, Network, in_service  # noqa: E402
from nusagrid.core.sample import init_model  # noqa: E402
from nusagrid.core.topology import reduce  # noqa: E402
from nusagrid.core.validate import components  # noqa: E402
from nusagrid.engine.fault_case import FaultPoint, build_fault_case  # noqa: E402
from nusagrid.engine.fault_native import KINDS, _factors, _zcol, solve_fault  # noqa: E402
from nusagrid.engine.fault_case import ISource  # noqa: E402
from nusagrid.engine.sc_native import FC_F, all_bus, ith_m  # noqa: E402
from nusagrid.engine import pp_net  # noqa: E402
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
        _check_per_bus(name, fc, fcc, float(net.f_hz), rnd)


def _check_per_bus(name, fc, fcc, f_hz, rnd):
    res = all_bus(fc, fcc, KINDS, 1.0, f_hz)
    assert res.shift_inconsistent == _factors(fc).shift_inconsistent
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


@pytest.mark.parametrize("inverter", [False, True])
def test_geser_fasa_tidak_konsisten_per_bus(inverter):
    """Loop dengan geser fasa yang tidak saling meniadakan (kasus `test_fault_native`): prafault memuat arus sirkulasi;
    semua bus tetap sama dengan penyelesai satu titik, dengan dan tanpa inverter."""
    from test_fault_native import ZL0, ZL1, ZS, grid, line, make_case, trafo_ynd

    zt = 0.01 + 0.1j
    inv = [ISource("PV", 1, 0.3)] if inverter else []
    fc = make_case(
        3, [(0, 1, trafo_ynd(zt, 30.0)), (0, 2, trafo_ynd(zt, 0.0)), (1, 2, line(ZL1, ZL0))], [grid(0, *ZS)], inv,
        fault_bus=2,
    )
    assert _factors(fc).shift_inconsistent
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _check_per_bus("loop", fc, None, 50.0, random.Random(3))


# ---------------------------------------------------------------- sama dengan pandapower
def _pandapower_rows(net: Network, year: int, case: str, typ=None) -> dict:
    """id bus model hitung -> (Ik" per jenis, ip, Ith) pandapower pada semua pulau bersumber."""
    from nusagrid.engine.shortcircuit import _pandapower_island

    opt = ShortCircuitOptions(case=case, ip=True, ith=True, tk_s=1.0, typicals=typ or Typicals())
    out: dict = {}
    for ids in source_islands(net, year):
        extra: dict = {}
        values = _pandapower_island(_island_ppnet(net, year, ids, opt), FAULTS, opt, extra)
        out.update({b: (v, *extra[b]) for b, v in values.items()})
    return out


def _compare(net: Network, year: int, case: str) -> dict:
    """Selisih relatif terburuk native vs pandapower per besaran pada semua pulau bersumber.

    Ith: m native memakai frekuensi sistem (IEC 60909-0), pandapower `_calc_ith` selalu 50 Hz. Ith pandapower
    dikoreksi dengan akar((m_f + 1) / (m_50 + 1)) dari kappa native ("ith"); selisih tanpa koreksi di "ith_raw"."""
    ref = _pandapower_rows(net, year, case)
    worst = {"3ph": 0.0, "2ph": 0.0, "1ph": 0.0, "ip": 0.0, "ith": 0.0, "ith_raw": 0.0}
    checked = 0
    f_hz = float(net.f_hz)
    for ids in source_islands(net, year):
        fc, fcc = cases(net, year, ids, case)
        res = all_bus(fc, fcc, FAULTS, 1.0, f_hz)
        scale = np.sqrt((ith_m(res.kappa, 1.0, f_hz) + 1.0) / (ith_m(res.kappa, 1.0, 50.0) + 1.0))
        for i, bid in enumerate(fc.model_bus):
            if not bid or bid not in ref:
                continue
            ikss_ref, ip_ref, ith_ref = ref[bid]
            ib = fc.base_mva / (math.sqrt(3) * fc.kv[i])
            for f in FAULTS:
                want = ikss_ref.get(f)
                got = res.ikss_pu[f][i] * ib
                if want is None or want < 1e-6:
                    assert got < 1e-6, (bid, f, got, want)
                    continue
                worst[f] = max(worst[f], rel(got, want))
            if ip_ref is not None:
                worst["ip"] = max(worst["ip"], rel(res.ip_pu[i] * ib, ip_ref))
                worst["ith"] = max(worst["ith"], rel(res.ith_pu[i] * ib, ith_ref * scale[i]))
                worst["ith_raw"] = max(worst["ith_raw"], rel(res.ith_pu[i] * ib, ith_ref))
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
    """Model 60 Hz (IEEE): m pada Ith memakai frekuensi sistem sesuai IEC 60909-0, pandapower selalu 50 Hz; Ith
    pandapower dikoreksi ke m 60 Hz (lihat `_compare`), selisih tanpa koreksi dicetak."""
    net = make()
    worst = _compare(net, year, case)
    print(f"\n{name}: " + ", ".join(f"{k} {v:.2e}" for k, v in worst.items()))
    assert worst["3ph"] < 1e-3 and worst["2ph"] < 1e-3, worst
    assert worst["1ph"] < 1e-2, worst
    assert worst["ip"] < 5e-3 and worst["ith"] < 5e-3, worst
    if net.f_hz == 50.0:
        assert worst["ith_raw"] == worst["ith"]


def test_ith_memakai_frekuensi_sistem():
    """m = (e^(4 f Tk ln(kappa - 1)) - 1) / (2 f Tk ln(kappa - 1)) dengan f frekuensi sistem."""
    kappa = np.array([1.02, 1.3, 1.8, 1.99, 1.995, 2.0])
    for f in (50.0, 60.0):
        for tk in (0.1, 1.0):
            lg = np.log(kappa[:4] - 1)
            want = (np.exp(4 * f * tk * lg) - 1) / (2 * f * tk * lg)
            got = ith_m(kappa, tk, f)
            assert np.allclose(got[:4], want, rtol=1e-12, atol=0)
            assert np.all(got[4:] == 0.0)


@pytest.mark.parametrize("tk", [0.0, -1.0, float("nan")])
def test_ith_tk_tidak_positif_m_nol(tk):
    """Lama gangguan nol, negatif, atau NaN: m = 0 (Ith = Ik"), tanpa peringatan pembagian 0/0."""
    with warnings.catch_warnings(), np.errstate(all="raise"):
        warnings.simplefilter("error")
        m = ith_m(np.array([1.02, 1.5, 2.0]), tk, 50.0)
    assert np.all(m == 0.0)


def test_metode_c_sumber_tanpa_konduktansi_sesuai_iec():
    """Jaringan luar R/X = 0: metode C mengalikan semua reaktansi, termasuk shunt sumber tanpa konduktansi, dengan
    fc/f (IEC 60909-0). R/X metode C di bus B = R saluran / (Xs + XL). pandapower `_kappa_method_c` hanya mengalikan
    X shunt yang konduktansinya tidak nol, sehingga X jaringan luar tetap: R/X lebih kecil, kappa dan ip lebih besar
    (selisih ip sekitar 7 % pada kasus ini). Arah selisih diperiksa agar perubahan pandapower ketahuan."""
    net = Network(
        buses=[Bus("A", "A", 150, "Slack", 2020), Bus("B", "B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 30, None, 0.119, 0.397, 200, 2020, 1)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=2000.0)],
    )
    typ = Typicals(grid_rx=0.0)
    fc, fcc = cases(net, 2026, source_islands(net, 2026)[0], typ=typ)
    res = all_bus(fc, fcc, ("3ph",), 1.0, 50.0)
    k = fc.model_bus.index("B")
    zb = 150.0**2 / 100.0
    xs = 1.1 * 100.0 / 2000.0  # pu: c Sbase / Sk", R/X 0
    rl, xl = 0.119 * 30 / zb, 0.397 * 30 / zb
    rx = rl / ((xs + xl) * FC_F) * FC_F
    assert rel(res.rx_c[k], rx) < 1e-9
    assert rel(res.kappa[k], 1.02 + 0.98 * math.exp(-3.0 * rx)) < 1e-9
    ref = _pandapower_rows(net, 2026, "max", typ)
    ib = 100.0 / (math.sqrt(3) * 150.0)
    ip_native, ip_pp = res.ip_pu[k] * ib, ref["B"][1]
    print(f"\nip B: native {ip_native:.3f} kA, pandapower {ip_pp:.3f} kA ({ip_pp / ip_native - 1:+.1%})")
    assert ip_pp > 1.01 * ip_native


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
def _sub_network(net: Network, size: int) -> Network:
    """Sub-jaringan deterministik: `size` bus pertama penelusuran BFS dari bus pertama (urutan tetangga menurut
    urutan saluran), dengan saluran, beban, dan pembangkit di dalamnya."""
    adj: dict = {b.id: [] for b in net.buses}
    for l in net.lines:
        adj[l.a].append(l.b)
        adj[l.b].append(l.a)
    start = net.buses[0].id
    seen, order, queue = {start}, [start], [start]
    while queue and len(order) < size:
        b = queue.pop(0)
        for o in adj[b]:
            if o not in seen and len(order) < size:
                seen.add(o)
                order.append(o)
                queue.append(o)
    keep = set(order)
    return Network(
        [b for b in net.buses if b.id in keep], [l for l in net.lines if l.a in keep and l.b in keep], [],
        [g for g in net.gens if g.bus in keep], [d for d in net.loads if d.bus in keep], [],
    )


def _island_ppnet(net: Network, year: int, ids: list, opt):
    from nusagrid.engine.shortcircuit import island_ppnet, island_trafo3
    from nusagrid.engine.typical import TypicalLog

    topo = reduce(net, year)
    cnet = topo.net
    idx = set(ids)
    return island_ppnet(
        topo, ids, cnet.bus_map(), {b.id: float(b.kv) for b in cnet.buses},
        [l for l in cnet.lines if l.cod <= year and l.a in idx and l.b in idx],
        [t for t in cnet.trafos if t.cod <= year and t.a in idx and t.b in idx and t.id not in topo.windings],
        island_trafo3(net, topo, ids), [g for g in cnet.gens if in_service(g, year) and g.bus in idx],
        opt.typicals, TypicalLog(), opt.base_mva,
    )


@pytest.mark.slow
def test_kinerja_2000_bus():
    """(a) Model 2.000 bus: susun 2 kasus + all_bus 3 jenis gangguan dengan ip/Ith, median 3 kali, <= 3,0 s.
    (b) Sub-pulau 300 bus dengan pembangkitnya: native (susun + all_bus) <= 1,5 x pandapower (`_pandapower_island`
    sekali, penyusunan jaringan pandapower tidak diukur). pandapower pada 2.000 bus memakan beberapa menit (satu ppci
    per pembangkit power station unit), jadi rasio diukur pada sub-pulau."""
    from nusagrid.engine.shortcircuit import _pandapower_island
    from test_perf_pf import spread_2000

    opt = ShortCircuitOptions()
    year = 2026

    def native(net, ids):
        t = time.perf_counter()
        fc, fcc = cases(net, year, ids)
        all_bus(fc, fcc, FAULTS, opt.tk_s, float(net.f_hz))
        return time.perf_counter() - t

    big = spread_2000()
    ids = source_islands(big, year)[0]
    native(big, ids)  # pemanasan
    t_big = sorted(native(big, ids) for _ in range(3))[1]

    sub = _sub_network(big, 300)
    sids = source_islands(sub, year)
    assert len(sids) == 1 and len(sids[0]) == 300
    sids = sids[0]
    ppn = _island_ppnet(sub, year, sids, opt)
    t = time.perf_counter()
    _pandapower_island(ppn, FAULTS, opt, {})
    t_pp = time.perf_counter() - t
    native(sub, sids)
    t_sub = sorted(native(sub, sids) for _ in range(3))[1]
    n_gen = sum(1 for g in sub.gens)
    print(f"\n2.000 bus: native {t_big:.3f} s; sub-pulau 300 bus ({n_gen} pembangkit): native {t_sub:.3f} s, "
          f"pandapower {t_pp:.3f} s")
    assert t_big <= 3.0, t_big
    assert t_sub <= 1.5 * t_pp, (t_sub, t_pp)


# ---------------------------------------------------------------- Ib, idc, Ib asimetris (IEC 60909-0:2016 §9.1, §4.4)
def _breaking_setup(net: Network, year: int, tmin: float, case: str = "max"):
    """Kasus biasa, AllBus, kasus metode C untuk rasio idc yang dibutuhkan, Sn pu dan penanda mesin sinkron."""
    from nusagrid.engine.sc_native import idc_ratio, source_ratings
    from nusagrid.engine.typical import TypicalLog

    typ = Typicals()
    ids = source_islands(net, year)[0]
    fc, _ = cases(net, year, ids, case, typ)
    topo = reduce(net, year)
    point = FaultPoint("bus", next(b for b in ids if b not in topo.stars))
    ab = all_bus(fc, None, ("3ph",), 1.0, float(net.f_hz))
    n = len(fc.buses)
    tm = np.full(n, tmin)
    by_ratio = {r: build_fault_case(net, year, ids, point, case, typ, method_c=r, dc=True)
                for r in set(idc_ratio(float(net.f_hz), tm).tolist())}
    sn_pu, sync = source_ratings(fc, {g.id: g for g in topo.net.gens}, typ, TypicalLog())
    return fc, ab, by_ratio, tm, sn_pu, sync


def test_jauh_dari_generator_ib_sama_ik():
    from nusagrid.engine.sc_native import breaking
    from test_engine_shortcircuit import two_bus

    net = two_bus()
    fc, ab, by_ratio, tm, sn_pu, sync = _breaking_setup(net, 2026, 0.1)
    assert not sync.any()
    ib, idc, asym = breaking(fc, by_ratio, ab, tm, 50.0, sn_pu, sync)
    ik = ab.ikss_pu["3ph"]
    assert np.all(np.abs(ib - ik) <= 1e-9 * ik)
    assert np.allclose(asym, np.sqrt(ib**2 + idc**2), rtol=1e-12)


def test_mu_hitung_tangan():
    """Satu mesin sinkron 100 MVA, X"d 0,2 di bus 150 kV sebagai power station unit (trafo step-up tipikal
    tersembunyi): Ib dihitung tangan dari nilai tipikal, tanpa memakai arus atau admitansi dari kasus."""
    from nusagrid.engine.sc_native import breaking, mu

    assert abs(mu(5.0, 0.1) - (0.62 + 0.72 * math.exp(-0.32 * 5.0))) < 1e-15
    assert mu(2.0, 0.1) == 1.0 and mu(1.0, 0.02) == 1.0  # x <= 2: tanpa reduksi
    sn, xd, base, c = 100.0, 0.20, 100.0, 1.1
    net = Network(buses=[Bus("A", "GI A", 150, "Slack", 2020)],
                  gens=[Gen("G1", "PLTU", "coal", 85, 2020, None, "A", sn=sn, xdss=xd)])
    fc, ab, by_ratio, tm, sn_pu, sync = _breaking_setup(net, 2026, 0.1)
    assert sync.tolist() == [True] and sn_pu.tolist() == [sn / base]
    typ = Typicals()
    ks = c / (1.0 + xd * math.sqrt(1.0 - typ.cos_phi**2))  # IEC 60909-0:2016 pers. (21)
    zg = ks * complex(typ.rg_ratio * xd, xd) * base / sn
    zt = ks * complex(typ.gsu_vkr, math.sqrt(typ.gsu_vk**2 - typ.gsu_vkr**2)) / 100.0 * base / sn
    ikg = c / abs(zg + zt)  # satu-satunya sumber: I"kG = Ik"
    du = ikg * ks * xd * base / sn  # pers. (75): delta U"G = I"kG x X"dK
    x = ikg / (sn / base)
    m = 0.62 + 0.72 * math.exp(-0.32 * x)  # kurva tmin 0,10 s, x > 2
    assert x > 2
    want = ikg * (1.0 - du / c * (1.0 - m))
    k = fc.model_bus.index("A")
    assert rel(ab.ikss_pu["3ph"][k], ikg) < 1e-9
    ib, _idc, _asym = breaking(fc, by_ratio, ab, tm, 50.0, sn_pu, sync)
    assert rel(ib[k], want) < 1e-6
    assert ib[k] < ikg


def test_breaking_baris_ganda_tmin_berbeda():
    """Satu bus dipakai beberapa baris dengan tmin berbeda (bus model digabung saklar): Ib turun monoton terhadap
    tmin dan tetap di atas 0,25 s; tiap baris sama dengan hitungan baris tunggal."""
    from nusagrid.engine.sc_native import breaking, idc_ratio

    net = Network(buses=[Bus("A", "GI A", 150, "Slack", 2020)],
                  gens=[Gen("G1", "PLTU", "coal", 85, 2020, None, "A", sn=100.0, xdss=0.20)])
    fc, ab, by_ratio, _tm, sn_pu, sync = _breaking_setup(net, 2026, 0.1)
    k = fc.model_bus.index("A")
    tmin = np.array([0.01, 0.02, 0.035, 0.05, 0.075, 0.1, 0.25, 1.0])
    rows = np.full(tmin.size, k)
    ids = source_islands(net, 2026)[0]
    point = FaultPoint("bus", "A")
    for r in set(idc_ratio(50.0, tmin).tolist()) - set(by_ratio):
        by_ratio[r] = build_fault_case(net, 2026, ids, point, "max", Typicals(), method_c=r, dc=True)
    ib, idc, asym = breaking(fc, by_ratio, ab, tmin, 50.0, sn_pu, sync, rows=rows)
    assert ib.shape == (tmin.size,)
    assert np.all(np.diff(ib[1:7]) < 0)  # 0,02 .. 0,25 s: turun
    assert ib[0] == ib[1] and abs(ib[7] - ib[6]) < 1e-12 * ib[6]  # di luar tabel: kurva ujung
    assert np.all(ib <= ab.ikss_pu["3ph"][k])
    for i, t in enumerate(tmin):
        one = breaking(fc, by_ratio, ab, np.array([t]), 50.0, sn_pu, sync, rows=np.array([k]))
        assert one[0][0] == ib[i] and one[1][0] == idc[i] and one[2][0] == asym[i]


def test_interpolasi_mu():
    from nusagrid.engine.sc_native import mu

    for x in (2.5, 5.0, 9.0):
        a, b = mu(x, 0.05), mu(x, 0.10)
        assert abs(mu(x, 0.075) - (a + b) / 2) < 1e-12
        assert mu(x, 0.01) == mu(x, 0.02) and mu(x, 5.0) == mu(x, 0.25)  # di luar tabel: kurva ujung
    xs = np.array([1.0, 3.0, 50.0])
    assert np.all(mu(xs, np.array([0.03, 0.2, 0.6])) <= 1.0)


def test_idc_rumus():
    """Jaringan luar R/X 0,1 dan saluran tanpa R; f tmin = 5 memberi fc/f = 0,055 (IEC 60909-0:2016 §4.4)."""
    from nusagrid.engine.sc_native import breaking, idc_ratio
    from test_engine_shortcircuit import two_bus, z_grid

    assert idc_ratio(50.0, np.array([0.01, 0.02, 0.049, 0.05, 0.099, 0.1, 5.0])).tolist() == [
        0.27, 0.15, 0.15, 0.092, 0.092, 0.055, 0.055]
    net = two_bus(r=0.0)
    fc, ab, by_ratio, tm, sn_pu, sync = _breaking_setup(net, 2026, 0.1)
    assert list(by_ratio) == [0.055]
    _ib, idc, _asym = breaking(fc, by_ratio, ab, tm, 50.0, sn_pu, sync)
    zq, xl = z_grid(3000.0), 0.397 * 50
    zc = complex(zq.real, (zq.imag + xl) * 0.055)  # metode C: semua X dikali fc/f, R tetap
    rx = zc.real / zc.imag * 0.055
    k = fc.model_bus.index("B")
    ik = ab.ikss_pu["3ph"][k]
    assert rel(idc[k], math.sqrt(2) * ik * math.exp(-2 * math.pi * 50 * 0.1 * rx)) < 1e-6


def test_arus_mesin_untuk_ib_tanpa_bagian_inverter():
    """Superposisi seperti Ik" = Ik"1 + Ik"2: i_src - i_src_inv sama dengan arus sumber pada kasus tanpa inverter,
    dan jumlah fasornya sebesar Ik"1."""
    from dataclasses import replace

    net = init_model()
    ids = source_islands(net, 2030)[0]
    fc, _ = cases(net, 2030, ids)
    assert fc.isources
    ab = all_bus(fc, None, ("3ph",), 1.0, 50.0)
    bare = all_bus(replace(fc, isources=[]), None, ("3ph",), 1.0, 50.0)
    assert bare.i_src_inv is None
    vs = ab.i_src - ab.i_src_inv
    assert np.allclose(vs, bare.i_src, rtol=1e-9, atol=1e-12)
    assert np.allclose(np.abs(vs.sum(axis=1)), ab.ikss1_pu, rtol=1e-9)


def test_breaking_tolak_kasus_bukan_dc():
    """Kasus rasio idc harus jaringan komponen DC (dc=True), bukan jaringan metode C untuk kappa."""
    from nusagrid.engine.sc_native import breaking
    from test_engine_shortcircuit import two_bus

    fc, ab, by_ratio, tm, sn_pu, sync = _breaking_setup(two_bus(), 2026, 0.1)
    assert all(c.dc for c in by_ratio.values())
    for c in by_ratio.values():
        c.dc = False
    with pytest.raises(ValueError):
        breaking(fc, by_ratio, ab, tm, 50.0, sn_pu, sync)


@pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")
def test_k_sc_dipakai_juga_oleh_cek_silang():
    """`k_sc` berlaku juga pada jaringan pandapower cek silang: tanpa SC07 palsu dan tanpa SC01 k tipikal."""
    net = Network(
        buses=[Bus("A", "A", 150, "Slack", 2020)],
        gens=[Gen("G", "Impor", "import", 100, 2020, None, "A", sk=500.0),
              Gen("S", "PLTS", "solar", 200, 2020, None, "A", sn=200.0, k_sc=2.0)],
    )
    res = run_short_circuit(net, 2026, ShortCircuitOptions())
    assert res.status == "ok"
    assert not [i for i in res.issues if i.rule == "SC07"]
    assert not any("k arus hubung singkat" in i.det + i.msg for i in res.issues if i.id == "S")


# ---------------------------------------------------------------- inverter mode grid code (tahap 3 Task 3)
def gridcode_model(k2: float = 0.5) -> Network:
    """Model contoh dengan dua inverter mode grid code di pulau utama (yang kedua dengan urutan negatif k2)."""
    from dataclasses import replace as dc_replace

    net = init_model()
    ids = set(source_islands(net, 2030)[0])
    topo = reduce(net, 2030)
    done = 0
    for i, g in enumerate(net.gens):
        if g.tp in ("solar", "wind", "bess") and topo.alias.get(g.bus, g.bus) in ids and in_service(g, 2030) and done < 2:
            net.gens[i] = dc_replace(g, sc_mode="gridcode", k2=k2 if done else None)
            done += 1
    assert done == 2
    return net


def test_all_bus_gridcode_sama_dengan_satu_titik():
    """Dua inverter grid code (satu dengan k2): Ik" semua jenis gangguan di 5 bus sama dengan `solve_fault` per bus
    dalam 1e-9 relatif, juga arus sumber tegangan dan injeksi inverter gangguan 3 fasa; semua konvergen."""
    net = gridcode_model()
    ids = source_islands(net, 2030)[0]
    fc, fcc = cases(net, 2030, ids)
    assert sum(s.mode == "gridcode" for s in fc.isources) == 2 and any(s.k2 > 0 for s in fc.isources)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        res = all_bus(fc, fcc, KINDS, 1.0, 50.0)
    assert res.gridcode and res.converged.all() and 0 < res.iterations.max() <= 20
    n = len(fc.buses)
    for k in random.Random(4).sample(range(n), 5):
        for f in KINDS:
            sol = solve_fault(fc, f, at=k)
            assert sol.converged and sol.iterations <= res.iterations[k], (k, f)
            ref, got = sol.ikss_iec_pu, res.ikss_pu[f][k]
            if ref == 0.0:
                assert got == 0.0, (k, f)
            else:
                assert rel(got, ref) < 1e-9, (k, f, got, ref)
        sol = solve_fault(fc, "3ph", at=k)
        assert np.allclose(res.i_src[k], sol.i_vsrc[1], rtol=1e-9, atol=1e-12), k
        assert np.allclose(res.i_inv[k], sol.i_inv, rtol=1e-9, atol=1e-12), k
    # bagian inverter (ip, Ib) sebagai besaran; Ith dari Ik" fasor
    assert np.all(res.ikss2_pu > 0)
    assert np.allclose(res.ith_pu, res.ikss_pu["3ph"] * np.sqrt(ith_m(res.kappa, 1.0, 50.0) + 1.0), rtol=1e-12)
    assert np.allclose(res.ip_pu, np.sqrt(2) * (res.kappa * res.ikss1_pu + res.ikss2_pu), rtol=1e-12)


def test_all_bus_gridcode_tanpa_inverter_grid_code_tetap():
    """Tanpa inverter grid code: penanda konvergen semua True, iterasi 0, i_src sama seperti sebelumnya."""
    net = init_model()
    fc, fcc = cases(net, 2030, source_islands(net, 2030)[0])
    res = all_bus(fc, fcc, FAULTS, 1.0, 50.0)
    assert not res.gridcode and res.converged.all() and not res.iterations.any() and not res.residual.any()


def test_breaking_gridcode_ib_tidak_melebihi_ik():
    from nusagrid.engine.sc_native import breaking, idc_ratio, source_ratings
    from nusagrid.engine.typical import TypicalLog

    net = gridcode_model(0.0)
    year = 2030
    ids = source_islands(net, year)[0]
    fc, _ = cases(net, year, ids)
    topo = reduce(net, year)
    point = FaultPoint("bus", next(b for b in ids if b not in topo.stars))
    ab = all_bus(fc, None, ("3ph",), 1.0, 50.0)
    tm = np.full(len(fc.buses), 0.02)
    by_ratio = {r: build_fault_case(net, year, ids, point, "max", Typicals(), method_c=r, dc=True)
                for r in set(idc_ratio(50.0, tm).tolist())}
    sn_pu, sync = source_ratings(fc, {g.id: g for g in topo.net.gens}, Typicals(), TypicalLog())
    ib, idc, asym = breaking(fc, by_ratio, ab, tm, 50.0, sn_pu, sync)
    assert np.all(ib <= ab.ikss_pu["3ph"] * (1 + 1e-12)) and np.all(ib > 0)
    assert np.all(np.isfinite(idc)) and np.allclose(asym, np.sqrt(ib**2 + idc**2))


@pytest.mark.slow
def test_kinerja_gridcode_2000():
    """spread_2000 dengan separuh pembangkit diganti PLTS mode grid code (50 inverter, In 0,9 sampai 2,4 pu basis
    sistem): `run_short_circuit` tanpa cek silang <= 3 s (IEC dan ANSI, median 3 kali), semua konvergen (tanpa
    SC11). Model asli (tanpa inverter grid code) <= 1,5 x waktu main: IEC 0,86 s, ANSI 1,23 s."""
    from dataclasses import replace as dc_replace

    from test_perf_pf import spread_2000

    def timed(net, std):
        opt = ShortCircuitOptions(standard=std, cross_check=False)
        run_short_circuit(net, 2026, opt)  # pemanasan
        ts, r = [], None
        for _ in range(3):
            t = time.perf_counter()
            r = run_short_circuit(net, 2026, opt)
            ts.append(time.perf_counter() - t)
        return sorted(ts)[1], r

    base = spread_2000()
    gc = spread_2000()
    gc.gens[:] = [dc_replace(g, tp="solar", sc_mode="gridcode") if i % 2 else g for i, g in enumerate(gc.gens)]
    out = {}
    for std, main_s in (("iec", 0.86), ("ansi", 1.23)):
        t_base, _r = timed(base, std)
        t_gc, r = timed(gc, std)
        out[std] = (t_base, t_gc)
        assert r.status == "ok" and not any(i.rule in ("SC11", "SC05") for i in r.issues), std
        assert t_gc <= 3.0, (std, t_gc)
        assert t_base <= 1.5 * main_s, (std, t_base)
    print(f"\nspread_2000: IEC {out['iec'][0]:.3f} s, ANSI {out['ansi'][0]:.3f} s; 50 inverter grid code: "
          f"IEC {out['iec'][1]:.3f} s, ANSI {out['ansi'][1]:.3f} s")


def test_all_bus_gridcode_geser_fasa_sama_dengan_satu_titik():
    """Trafo 150/20 kV dengan geser fasa 30 derajat, dua inverter grid code (satu dengan k2): semua jenis gangguan di
    semua bus sama dengan `solve_fault` dalam 1e-9 relatif; Ith dan batas Ib memakai Ik" 3 fasa fasor walau 3 fasa
    tidak diminta."""
    from test_engine_shortcircuit import trafo_net

    net = trafo_net(shift=30.0)
    net.gens += [Gen("PV", "PLTS C", "solar", 8, 2020, None, "C", sn=10.0, sc_mode="gridcode"),
                 Gen("PV2", "PLTS B", "solar", 12, 2020, None, "B", sn=15.0, sc_mode="gridcode", k2=0.5)]
    fc, fcc = cases(net, 2026, source_islands(net, 2026)[0])
    u = _factors(fc).u
    assert np.max(np.abs(np.angle(u))) > 0.5  # geser fasa nyata
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        res = all_bus(fc, fcc, KINDS, 1.0, 50.0)
        only1 = all_bus(fc, fcc, ("1ph",), 1.0, 50.0)
    assert res.converged.all()
    for k in range(len(fc.buses)):
        for f in KINDS:
            sol = solve_fault(fc, f, at=k)
            ref, got = sol.ikss_iec_pu, res.ikss_pu[f][k]
            assert (got == 0.0) if ref == 0.0 else rel(got, ref) < 1e-9, (k, f, got, ref)
        sol = solve_fault(fc, "3ph", at=k)
        assert np.allclose(res.i_src[k], sol.i_vsrc[1], rtol=1e-9, atol=1e-12), k
    assert np.array_equal(only1.ikss3_gc, res.ikss_pu["3ph"])
    assert np.array_equal(only1.ith_pu, res.ith_pu)

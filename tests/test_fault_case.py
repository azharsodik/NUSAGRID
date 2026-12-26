"""Jaringan urutan IEC 60909 untuk gangguan satu titik (engine/fault_case.py).

Impedansi elemen harus sama dengan pandapower `calc_sc`: diagonal Zbus urutan positif dan nol dibandingkan dengan
`res_bus_sc` (rk_ohm, xk_ohm, rk0_ohm, xk0_ohm) pada model contoh dan IEEE 14 bus. Pentanahan netral dan trafo tiga
belitan diuji dengan rumus tangan.
"""
import cmath
import math
from pathlib import Path

import numpy as np
import pytest

from nusagrid.core.import_mpc import import_matpower
from nusagrid.core.model import Bus, Gen, Line, Network, Trafo, Trafo3, in_service
from nusagrid.core.sample import init_model
from nusagrid.core.topology import reduce
from nusagrid.core.validate import components
from nusagrid.engine.fault_case import FaultPoint, build_fault_case
from nusagrid.engine.typical import Typicals

BASE = 100.0
DATA = Path(__file__).parent / "data"


def island_of(net: Network, year: int, bus_id: str) -> list:
    topo = reduce(net, year)
    rep = topo.alias.get(bus_id, bus_id)
    return next(ids for ids in components(topo.net, year) if rep in ids)


def build(net, year, bus_id, case="max", point=None, typ=None):
    point = point or FaultPoint("bus", bus_id)
    return build_fault_case(net, year, island_of(net, year, bus_id), point, case, typ or Typicals())


def zbus(Y) -> np.ndarray:
    return np.linalg.inv(Y.toarray())


def zdiag(Y) -> np.ndarray:
    """Diagonal Zbus; bus tanpa satu pun admitansi (mis. terminal mesin pada urutan nol) diberi NaN."""
    A = Y.toarray()
    keep = np.flatnonzero(np.any(A != 0, axis=1))
    out = np.full(A.shape[0], np.nan, dtype=complex)
    out[keep] = np.diag(np.linalg.inv(A[np.ix_(keep, keep)]))
    return out


def zbase(kv: float) -> float:
    return kv**2 / BASE


def kt(vk: float, vkr: float) -> float:
    """Faktor koreksi trafo IEC 60909-0 (kasus maks, c maks 1,1)."""
    return 0.95 * 1.1 / (1 + 0.6 * math.sqrt(vk**2 - vkr**2) / 100)


def zt(vk: float, vkr: float, sn: float) -> complex:
    """Impedansi trafo pu basis sistem dari vk, vkr (%) pada daya sn."""
    return complex(vkr, math.sqrt(vk**2 - vkr**2)) / 100 * BASE / sn


# ------------------------------------------------------------------ acuan pandapower
def ieee14() -> Network:
    return import_matpower(str(DATA / "matpower" / "case14.m")).net


MODELS = [
    pytest.param(init_model, 2010, id="contoh-2010"),
    pytest.param(init_model, 2018, id="contoh-2018"),
    pytest.param(init_model, 2026, id="contoh-2026"),
    pytest.param(ieee14, 2026, id="ieee14"),
]


def pandapower_z(net: Network, year: int, ids: list, case: str) -> dict:
    """{id bus: (Z1 ohm, Z0 ohm)} dari pandapower calc_sc, jaringan disusun persis seperti hitungan semua bus."""
    import pandapower.shortcircuit as sc

    from nusagrid.engine.pp_net import PPNet, add_bus, add_line, add_sc_source, add_trafo, empty, quiet
    from nusagrid.engine.shortcircuit import _mark_reference
    from nusagrid.engine.typical import TypicalLog

    typ, log = Typicals(), TypicalLog()
    cnet = reduce(net, year).net
    bm = cnet.bus_map()
    kv_of = {b.id: float(b.kv) for b in cnet.buses}
    idx = set(ids)
    ppn = PPNet(empty(BASE))
    for b in ids:
        add_bus(ppn, bm[b])
    for l in cnet.lines:
        if l.cod <= year and l.a in idx and l.b in idx:
            add_line(ppn, l, typ, log, zero_seq=True)
    for t in cnet.trafos:
        if t.cod <= year and t.a in idx and t.b in idx:
            add_trafo(ppn, t, kv_of, typ, log, vkr_typical=True, zero_seq=True)
    for g in cnet.gens:
        if in_service(g, year) and g.bus in idx:
            add_sc_source(ppn, g, bm[g.bus], typ, log)
    _mark_reference(ppn)
    out = {}
    with quiet():
        sc.calc_sc(ppn.net, fault="3ph", case=case)
        z1 = {b: complex(ppn.net.res_bus_sc.at[i, "rk_ohm"], ppn.net.res_bus_sc.at[i, "xk_ohm"]) for i, b in ppn.bus_of.items()}
        sc.calc_sc(ppn.net, fault="1ph", case=case)
        rb = ppn.net.res_bus_sc
        for i, b in ppn.bus_of.items():
            out[b] = (z1[b], complex(rb.at[i, "rk0_ohm"], rb.at[i, "xk0_ohm"]))
    return out


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("make, year", MODELS)
def test_impedansi_sama_dengan_pandapower(make, year, case):
    pytest.importorskip("pandapower")
    net = make()
    topo = reduce(net, year)
    checked = 0
    for ids in components(topo.net, year):
        fc = build_fault_case(net, year, ids, FaultPoint("bus", ids[0]), case, Typicals())
        if not fc.vsources:  # pulau tanpa sumber tegangan (hanya inverter atau tanpa sumber): tidak ada Zbus
            continue
        ref = pandapower_z(net, year, ids, case)
        Z1, Z0 = zdiag(fc.Y[1]), zdiag(fc.Y[0])
        for b in ids:
            k = fc.buses.index(b)
            z1, z0 = Z1[k] * zbase(fc.kv[k]), Z0[k] * zbase(fc.kv[k])
            assert np.isfinite(ref[b][0]) and np.isfinite(ref[b][1])
            assert abs(z1 - ref[b][0]) <= 1e-3 * abs(ref[b][0]), (b, z1, ref[b][0])
            assert abs(z0 - ref[b][1]) <= 1e-3 * abs(ref[b][1]), (b, z0, ref[b][1])
            checked += 1
    assert checked > 0


def test_faktor_c_dan_urutan_negatif():
    net = Network(
        buses=[Bus("A", "A", 150, "Slack", 2020), Bus("B", "B", 0.4, "PQ", 2020)],
        trafos=[Trafo("T1", "T1", "A", "B", 1.0, 6.0, 2020, vkr=1.0, vg="Dyn5", shift=150.0)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0)],
    )
    mx, mn = build(net, 2026, "A", "max"), build(net, 2026, "A", "min")
    assert list(mx.c) == [1.1, 1.1] and list(mn.c) == [1.0, 0.9]
    # geser fasa: +shift pada urutan positif, -shift pada urutan negatif; sumber sama di kedua urutan
    Y1, Y2 = mx.Y[1].toarray(), mx.Y[2].toarray()
    assert abs(Y1[0, 1] - Y2[0, 1]) > 1e-6
    assert abs(Y1[0, 1] * cmath.exp(-1j * math.radians(150)) - Y2[0, 1] * cmath.exp(1j * math.radians(150))) < 1e-9
    assert np.allclose(np.diag(Y1), np.diag(Y2))


# ------------------------------------------------------------------ titik di saluran
def two_bus(ckt=1, length=50.0) -> Network:
    return Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, length, None, 0.119, 0.397, 200, 2020, ckt, r0=0.3, x0=1.2)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0)],
    )


def series_z(fc, i: int, seq: int = 1) -> complex:
    br = fc.branches[i]
    return -1.0 / fc.Yf[seq][i, br.t]


def test_titik_saluran_memecah_satu_sirkuit():
    net = two_bus(ckt=2)
    fc = build(net, 2026, "A", point=FaultPoint("line", "L1", 30.0, 1))
    rows = [(b.kind, b.id, b.part, b.circuit) for b in fc.branches]
    assert rows == [("line", "L1", "", 0), ("line", "L1", "a", 1), ("line", "L1", "b", 1)]
    assert len(fc.buses) == 3 and fc.model_bus[fc.fault_bus] == ""
    assert fc.branches[1].t == fc.fault_bus == fc.branches[2].f
    zb = zbase(150)
    for seq, zc in ((1, complex(0.119, 0.397) * 50 / zb), (0, complex(0.3, 1.2) * 50 / zb)):
        za, zbb, agg = series_z(fc, 1, seq), series_z(fc, 2, seq), series_z(fc, 0, seq)
        assert abs(za - 0.3 * zc) < 1e-12 and abs(zbb - 0.7 * zc) < 1e-12
        assert abs(za + zbb - zc) < 1e-12 and abs(agg - zc) < 1e-12  # sirkuit lain tetap satu sirkuit utuh


def test_titik_saluran_ujung_tanpa_bus_bantu():
    net = two_bus()
    for pos, end in ((0.0, "A"), (100.0, "B")):
        fc = build(net, 2026, "A", point=FaultPoint("line", "L1", pos, 1))
        assert len(fc.buses) == 2
        assert fc.fault_bus == fc.buses.index(end)
        assert len(fc.branches) == 1 and fc.branches[0].circuit == 1


def test_titik_di_luar_pulau_ditolak():
    net = two_bus()
    net.buses.append(Bus("C", "Bus C", 150, "PQ", 2020))
    with pytest.raises(ValueError, match="tidak berada pada pulau"):
        build_fault_case(net, 2026, ["A", "B"], FaultPoint("bus", "C"), "max", Typicals())
    with pytest.raises(ValueError, match="Saluran"):
        build_fault_case(net, 2026, ["A", "B"], FaultPoint("line", "L9", 50.0), "max", Typicals())
    with pytest.raises(ValueError, match="sirkuit"):
        build_fault_case(net, 2026, ["A", "B"], FaultPoint("line", "L1", 50.0, 2), "max", Typicals())


# ------------------------------------------------------------------ pentanahan netral
def ynd(rn_hv=None, xn_hv=None) -> Network:
    """Trafo YNd11 150/20 kV; sumber di sisi delta (20 kV), jadi urutan nol di sisi HV hanya lewat netral trafo."""
    return Network(
        buses=[Bus("H", "H", 150, "PQ", 2020), Bus("L", "L", 20, "Slack", 2020)],
        trafos=[Trafo("T1", "T1", "H", "L", 60.0, 12.0, 2020, vkr=0.4, vg="YNd11", rn_hv=rn_hv, xn_hv=xn_hv)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "L", sk=500.0)],
    )


def test_netral_menambah_tiga_zn():
    z0k_ohm = kt(12.0, 0.4) * zt(12.0, 0.4, 60.0) * zbase(150)  # Vk0 = Vk tipikal
    plain = build(ynd(), 2026, "H")
    h = plain.buses.index("H")
    assert abs(zbus(plain.Y[0])[h, h] * zbase(150) - z0k_ohm) < 1e-9 * abs(z0k_ohm)
    grounded = build(ynd(rn_hv=40.0), 2026, "H")
    assert abs(zbus(grounded.Y[0])[h, h] * zbase(150) - (z0k_ohm + 3 * 40.0)) < 1e-9 * abs(z0k_ohm)
    reactor = build(ynd(rn_hv=10.0, xn_hv=25.0), 2026, "H")
    assert abs(zbus(reactor.Y[0])[h, h] * zbase(150) - (z0k_ohm + 3 * complex(10.0, 25.0))) < 1e-9 * abs(z0k_ohm)
    # urutan positif tidak berubah; netral kosong atau nol sama persis dengan sebelumnya
    assert (grounded.Y[1] != plain.Y[1]).nnz == 0
    assert (build(ynd(rn_hv=0.0), 2026, "H").Y[0] != plain.Y[0]).nnz == 0
    assert not any("Rn HV" in u.fields for u in plain.log.items())


def test_netral_negatif_dianggap_kosong_dan_dicatat():
    plain = build(ynd(), 2026, "H")
    bad = build(ynd(rn_hv=-5.0, xn_hv=float("nan")), 2026, "H")
    assert (bad.Y[0] != plain.Y[0]).nnz == 0
    use = next(u for u in bad.log.items() if u.kind == "trafo" and u.id == "T1")
    assert "Rn HV" in use.fields and "Xn HV" in use.fields


# ------------------------------------------------------------------ trafo tiga belitan
def three_winding(vg="YNyn0d5", **kw) -> Network:
    """Trafo 3 belitan 150/70/20 kV; jaringan luar di MV (70 kV)."""
    t3 = Trafo3(
        "X1", "Trafo X1", "H", "M", "L", 100.0, 100.0, 50.0, 12.0, 18.0, 6.0, 2020,
        vkr_hm=0.3, vkr_hl=0.4, vkr_ml=0.2, vg=vg, **kw,
    )
    return Network(
        buses=[Bus("H", "H", 150, "PQ", 2020), Bus("M", "M", 70, "Slack", 2020), Bus("L", "L", 20, "PQ", 2020)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "M", sk=1500.0)],
        trafo3s=[t3],
    )


def star_windings(vk: tuple, vkr: tuple, sn: tuple, max_case=True) -> tuple:
    """Impedansi bintang (hv, mv, lv) pu basis sistem dari pasangan (hm, ml, hl), dengan KT per pasangan (pandapower)."""
    f = [kt(k, r) if max_case else 1.0 for k, r in zip(vk, vkr)]
    vk = [k * c for k, c in zip(vk, f)]
    vkr = [r * c for r, c in zip(vkr, f)]
    mins = (min(sn[0], sn[1]), min(sn[1], sn[2]), min(sn[0], sn[2]))
    d = [complex(r, math.sqrt(k * k - r * r)) * sn[0] / m for k, r, m in zip(vk, vkr, mins)]
    hm, ml, hl = d
    star = (0.5 * (hm + hl - ml), 0.5 * sn[1] / sn[0] * (ml + hm - hl), 0.5 * sn[2] / sn[0] * (hl + ml - hm))
    # vki dan vkr masing-masing ke bintang: komponen nyata dan khayal terpisah sama dengan bilangan kompleks
    return tuple(z / 100 * BASE / s for z, s in zip(star, sn))


def grid_z(sk: float, c=1.1) -> tuple:
    x1 = c * BASE / sk / math.sqrt(1 + 0.1**2)
    z1 = complex(0.1 * x1, x1)
    return z1, complex(0.1 * x1, x1)  # nilai tipikal X0/X = 1, R0/X0 = 0,1


def test_trafo3_ynyn0d5_urutan_nol():
    fc = build(three_winding(), 2026, "H")
    zhv, zmv, zlv = star_windings((12.0, 6.0, 18.0), (0.3, 0.2, 0.4), (100.0, 100.0, 50.0))
    _, zg0 = grid_z(1500.0)
    expect = zhv + zlv * (zmv + zg0) / (zlv + zmv + zg0)
    h, lv = fc.buses.index("H"), fc.buses.index("L")
    Y0 = fc.Y[0].toarray()
    # bus LV mengambang pada urutan nol (delta memutus ke sisi luar): baris dan kolomnya kosong
    assert not np.any(Y0[lv]) and not np.any(Y0[:, lv])
    keep = [i for i in range(len(fc.buses)) if i != lv]
    Z0 = np.linalg.inv(Y0[np.ix_(keep, keep)])
    assert abs(Z0[keep.index(h), keep.index(h)] - expect) < 1e-9 * abs(expect)
    rows = [(b.kind, b.id, b.part) for b in fc.branches]
    assert rows == [("trafo3", "X1", "hv"), ("trafo3", "X1", "mv"), ("trafo3", "X1", "lv")]
    star = fc.buses.index("X1*")
    assert all(b.t == star for b in fc.branches) and fc.model_bus[star] == ""
    use = next(u for u in fc.log.items() if u.kind == "trafo3")
    assert "Vk0" in use.fields


def test_trafo3_vector_group_kosong_memakai_tipikal():
    fc = build(three_winding(vg=None), 2026, "H")
    typical = build(three_winding(vg="YNyn0d5"), 2026, "H")
    assert (fc.Y[0] != typical.Y[0]).nnz == 0
    assert "vector group" in next(u for u in fc.log.items() if u.kind == "trafo3").fields
    assert Typicals().trafo3_vector_group == "YNyn0d5"


def test_trafo3_netral_dan_belitan_y_terbuka():
    # netral pada belitan MV menambah 3 Zn (basis 70 kV) pada jalur MV; belitan Y (tanpa N) terbuka
    fc = build(three_winding(rn_mv=20.0), 2026, "H")
    zhv, zmv, zlv = star_windings((12.0, 6.0, 18.0), (0.3, 0.2, 0.4), (100.0, 100.0, 50.0))
    _, zg0 = grid_z(1500.0)
    zmv = zmv + 3 * 20.0 / zbase(70)
    expect = zhv + zlv * (zmv + zg0) / (zlv + zmv + zg0)
    Y0 = fc.Y[0].toarray()
    keep = [i for i, b in enumerate(fc.buses) if b != "L"]
    Z0 = np.linalg.inv(Y0[np.ix_(keep, keep)])
    h = keep.index(fc.buses.index("H"))
    assert abs(Z0[h, h] - expect) < 1e-9 * abs(expect)
    open_y = build(three_winding(vg="YNy0d5"), 2026, "H")
    m = open_y.buses.index("M")
    Y0y = open_y.Y[0].toarray()
    assert abs(Y0y[m, m] - 1 / zg0) < 1e-9  # hanya sumber: belitan MV terbuka


@pytest.mark.parametrize("case", ["max", "min"])
def test_trafo3_sama_dengan_pandapower_3ph(case):
    pytest.importorskip("pandapower")
    import pandapower as pp
    import pandapower.shortcircuit as sc

    from nusagrid.engine.pp_net import quiet

    net = three_winding(vk0_hm=10.0, vk0_hl=15.0, vk0_ml=5.0, vkr0_hm=0.3, vkr0_hl=0.4, vkr0_ml=0.2)
    fc = build(net, 2026, "H", case)
    pnet = pp.create_empty_network(sn_mva=BASE)
    b = {k: pp.create_bus(pnet, vn_kv=kv) for k, kv in (("H", 150), ("M", 70), ("L", 20))}
    pp.create_ext_grid(pnet, b["M"], s_sc_max_mva=1500.0, s_sc_min_mva=1200.0, rx_max=0.1, rx_min=0.1,
                       x0x_max=1.0, x0x_min=1.0, r0x0_max=0.1, r0x0_min=0.1)
    pp.create_transformer3w_from_parameters(
        pnet, b["H"], b["M"], b["L"], 150, 70, 20, 100.0, 100.0, 50.0,
        vk_hv_percent=12.0, vk_mv_percent=6.0, vk_lv_percent=18.0,
        vkr_hv_percent=0.3, vkr_mv_percent=0.2, vkr_lv_percent=0.4, pfe_kw=0.0, i0_percent=0.0,
        vector_group="YNynd", vk0_hv_percent=10.0, vk0_mv_percent=5.0, vk0_lv_percent=15.0,
        vkr0_hv_percent=0.3, vkr0_mv_percent=0.2, vkr0_lv_percent=0.4,
    )
    Z1, Z0 = zbus(fc.Y[1]), None
    with quiet():
        sc.calc_sc(pnet, fault="3ph", case=case)
        r1 = pnet.res_bus_sc.copy()
        sc.calc_sc(pnet, fault="1ph", case=case)
        r0 = pnet.res_bus_sc.copy()
    keep = [i for i, n in enumerate(fc.buses) if n != "L"]
    Z0 = np.linalg.inv(fc.Y[0].toarray()[np.ix_(keep, keep)])
    for name in ("H", "M", "L"):
        k = fc.buses.index(name)
        ref = complex(r1.at[b[name], "rk_ohm"], r1.at[b[name], "xk_ohm"])
        z1 = Z1[k, k] * zbase(fc.kv[k])
        assert abs(z1 - ref) <= 1e-3 * abs(ref), (name, z1, ref)
    for name in ("H", "M"):  # gangguan tanah di sisi HV dan MV; sisi LV (delta) tanpa jalur urutan nol
        k = keep.index(fc.buses.index(name))
        ref = complex(r0.at[b[name], "rk0_ohm"], r0.at[b[name], "xk0_ohm"])
        z0 = Z0[k, k] * zbase(fc.kv[fc.buses.index(name)])
        assert abs(z0 - ref) <= 1e-3 * abs(ref), (name, z0, ref)


# ------------------------------------------------------------------ putaran perbaikan 1
def c0_net(ckt=2, c0=300.0) -> Network:
    """Saluran 150 kV 100 km dengan C0; jaringan luar di A, saluran kedua B-C."""
    return Network(
        buses=[Bus("A", "A", 150, "Slack", 2020), Bus("B", "B", 150, "PQ", 2020), Bus("C", "C", 150, "PQ", 2020)],
        lines=[
            Line("L1", "A", "B", 150, 100.0, None, 0.119, 0.397, 200, 2020, ckt, r0=0.3, x0=1.2, c0=c0),
            Line("L2", "B", "C", 150, 40.0, None, 0.119, 0.397, 200, 2020, 1, r0=0.3, x0=1.2, c0=c0),
        ],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0)],
    )


@pytest.mark.parametrize("case", ["max", "min"])
def test_c0_saluran_sama_dengan_pandapower(case):
    pytest.importorskip("pandapower")
    net = c0_net()
    fc = build(net, 2026, "A", case)
    ref = pandapower_z(net, 2026, ["A", "B", "C"], case)
    Z0 = zdiag(fc.Y[0])
    plain = zdiag(build(c0_net(c0=0.0), 2026, "A", case).Y[0])
    for name in ("B", "C"):
        k = fc.buses.index(name)
        z0 = Z0[k] * zbase(150)
        assert abs(z0 - ref[name][1]) <= 1e-3 * abs(ref[name][1]), (name, z0, ref[name][1])
        assert abs(plain[k] * zbase(150) - z0) > 1e-2 * abs(z0)  # C0 benar-benar berpengaruh


def test_c0_terbagi_menurut_sirkuit_dan_belahan():
    fc = build(c0_net(ckt=3), 2026, "A", point=FaultPoint("line", "L1", 30.0, 1))
    b0 = 2 * math.pi * 50 * 300e-9 * zbase(150) * 100.0  # satu sirkuit, pu

    def shunt_f(i):  # shunt di ujung f = Yf0[i, f] + Yf0[i, t]
        br = fc.branches[i]
        return fc.Yf[0][i, br.f] + fc.Yf[0][i, br.t]

    rows = {(b.id, b.part, b.circuit): i for i, b in enumerate(fc.branches)}
    assert abs(shunt_f(rows[("L1", "", 0)]) - 0.5j * b0 * 2) < 1e-12  # dua sirkuit sehat
    assert abs(shunt_f(rows[("L1", "a", 1)]) - 0.5j * b0 * 0.3) < 1e-12
    assert abs(shunt_f(rows[("L1", "b", 1)]) - 0.5j * b0 * 0.7) < 1e-12
    assert all(abs(fc.Yf[1][i, fc.branches[i].f] + fc.Yf[1][i, fc.branches[i].t]) < 1e-12 for i in range(3))


def test_mesin_sinkron_y0_di_bus_model():
    net = Network(
        buses=[Bus("A", "A", 150, "Slack", 2020)],
        gens=[Gen("G1", "PLTU", "coal", 100, 2020, None, "A")],
    )
    fc = build(net, 2026, "A")
    v = fc.vsources[0]
    assert fc.buses[v.at] == "G1:terminal" and fc.buses[v.at0] == "A"
    # y0 = shunt urutan nol trafo step-up YNd (Zk0 x KS); satu-satunya admitansi urutan nol
    typ = Typicals()
    ks = 1.1 / (1 + typ.xdss["coal"] * math.sqrt(1 - typ.cos_phi**2))
    sn = 100 / typ.cos_phi
    assert abs(v.y[0] - 1 / (zt(typ.gsu_vk, typ.gsu_vkr, sn) * ks)) < 1e-9 * abs(v.y[0])
    Y0 = fc.Y[0].toarray()
    assert abs(Y0[v.at0, v.at0] - v.y[0]) < 1e-12 and not np.any(Y0[v.at])


def test_ynyn_netral_tiap_belitan_pada_kakinya():
    """Keputusan E: 3 Zn tiap belitan masuk ke kaki T belitan itu (pandapower menjumlahkannya sebelum dibagi si0)."""
    net = Network(
        buses=[Bus("H", "H", 150, "PQ", 2020), Bus("L", "L", 20, "Slack", 2020)],
        trafos=[Trafo("T1", "T1", "H", "L", 60.0, 12.0, 2020, vkr=0.4, vg="YNyn0", rn_hv=40.0, rn_lv=5.0, xn_lv=2.0)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "L", sk=500.0)],
    )
    fc = build(net, 2026, "H")
    z0k = kt(12.0, 0.4) * zt(12.0, 0.4, 60.0)
    zmag = 1j * 12.0 / 100 * BASE / 60.0  # mag0 100 %
    z_hv = 0.9 * z0k + 3 * 40.0 / zbase(150)
    z_lv = 0.1 * z0k + 3 * complex(5.0, 2.0) / zbase(20)
    x1 = 1.1 * BASE / 500.0 / math.sqrt(1.01)
    zg0 = complex(0.1 * x1, x1)
    expect = z_hv + zmag * (z_lv + zg0) / (zmag + z_lv + zg0)
    h = fc.buses.index("H")
    assert abs(zdiag(fc.Y[0])[h] - expect) < 1e-9 * abs(expect)


@pytest.mark.parametrize(
    "vg, pp_vg, side, src, rn, xn", [("YNd11", "YNd", "hv", "L", 40.0, 10.0), ("Dyn5", "Dyn", "lv", "H", 5.0, 1.5)]
)
def test_netral_sama_dengan_pandapower(vg, pp_vg, side, src, rn, xn):
    pytest.importorskip("pandapower")
    import pandapower as pp
    import pandapower.shortcircuit as sc

    from nusagrid.engine.pp_net import quiet

    def model(**neutral):
        return Network(
            buses=[Bus("H", "H", 150, "PQ", 2020), Bus("L", "L", 20, "PQ", 2020)],
            trafos=[Trafo("T1", "T1", "H", "L", 60.0, 12.0, 2020, vkr=0.4, vg=vg, **neutral)],
            gens=[Gen("G1", "Impor", "import", 100, 2020, None, src, sk=500.0)],
        )

    fc = build(model(**{f"rn_{side}": rn, f"xn_{side}": xn}), 2026, "H")
    plain = build(model(), 2026, "H")
    pnet = pp.create_empty_network(sn_mva=BASE)
    b = {"H": pp.create_bus(pnet, vn_kv=150), "L": pp.create_bus(pnet, vn_kv=20)}
    pp.create_ext_grid(pnet, b[src], s_sc_max_mva=500.0, s_sc_min_mva=400.0, rx_max=0.1, rx_min=0.1,
                       x0x_max=1.0, x0x_min=1.0, r0x0_max=0.1, r0x0_min=0.1)
    pp.create_transformer_from_parameters(
        pnet, b["H"], b["L"], 60.0, 150, 20, 0.4, 12.0, 0.0, 0.0, vector_group=pp_vg,
        vk0_percent=12.0, vkr0_percent=0.4, mag0_percent=100.0, mag0_rx=0.0, si0_hv_partial=0.9, rn_ohm=rn, xn_ohm=xn,
    )
    with quiet():
        sc.calc_sc(pnet, fault="1ph", case="max")
    earthed = "H" if side == "hv" else "L"
    ref = complex(pnet.res_bus_sc.at[b[earthed], "rk0_ohm"], pnet.res_bus_sc.at[b[earthed], "xk0_ohm"])
    k = fc.buses.index(earthed)
    z0 = zdiag(fc.Y[0])[k] * zbase(fc.kv[k])
    assert abs(z0 - ref) <= 1e-3 * abs(ref), (z0, ref)
    assert abs(zdiag(plain.Y[0])[k] * zbase(fc.kv[k]) - z0) > 1.0  # netral benar-benar berpengaruh


# ------------------------------------------------------------------ jaringan ANSI (tahap 2, Task 5)
def test_jaringan_ansi_x_dan_r_tanpa_c_kt():
    """ansi="x": hanya reaktansi; ansi="r": hanya resistansi. Tanpa faktor c pada tegangan dan KT, geser fasa diabaikan (Y2 = Y1,
    simetris), Y1 belitan trafo tiga belitan dari pasangan tanpa KT."""
    from dataclasses import replace

    net = three_winding()
    ids = island_of(net, 2026, "M")
    zs = star_windings((12.0, 6.0, 18.0), (0.3, 0.2, 0.4), (100.0, 100.0, 50.0), max_case=False)
    xg = 1.1 * BASE / 1500.0 / math.sqrt(1 + 0.1**2)  # |Zq| fisik = c maks Un^2 / Sk"
    want = {"x": (xg + zs[1].imag + zs[2].imag), "r": (0.1 * xg + zs[1].real + zs[2].real)}
    for mode, val in want.items():
        fc = build_fault_case(net, 2026, ids, FaultPoint("bus", "L"), "max", Typicals(), ansi=mode)
        assert fc.ansi == mode and fc.shorts == () and np.all(fc.c == 1.0)
        Y1, Y2 = fc.Y[1].toarray(), fc.Y[2].toarray()
        assert np.array_equal(Y1, Y2) and np.allclose(Y1, Y1.T, rtol=0, atol=1e-12)
        z = zbus(fc.Y[1])[fc.buses.index("L"), fc.buses.index("L")]
        part, other = (z.imag, z.real) if mode == "x" else (z.real, z.imag)
        assert abs(part - val) < 1e-9 * val and abs(other) < 1e-12

    shifted = Network(
        buses=[Bus("A", "A", 150, "Slack", 2020), Bus("B", "B", 20, "PQ", 2020)],
        trafos=[Trafo("T1", "T1", "A", "B", 60.0, 12.0, 2020, vkr=0.0, vg="Dyn5", shift=150.0)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0)],
    )
    typ = replace(Typicals(), grid_rx=0.0)
    ids = island_of(shifted, 2026, "A")
    fr = build_fault_case(shifted, 2026, ids, FaultPoint("bus", "A"), "max", typ, ansi="r")
    a, b = fr.buses.index("A"), fr.buses.index("B")
    assert sorted(fr.shorts) == sorted([(a, -1), (a, b)])  # jaringan luar R = 0 dan trafo Vkr = 0: hubung pendek
    assert fr.Y[1].nnz == 0
    fx = build_fault_case(shifted, 2026, ids, FaultPoint("bus", "A"), "max", typ, ansi="x")
    assert fx.shorts == () and np.array_equal(fx.Y[1].toarray(), fx.Y[2].toarray())

    with pytest.raises(ValueError):
        build_fault_case(net, 2026, island_of(net, 2026, "M"), FaultPoint("bus", "M"), "max", Typicals(), ansi="z")
    with pytest.raises(ValueError):
        build_fault_case(net, 2026, island_of(net, 2026, "M"), FaultPoint("bus", "M"), "min", Typicals(), ansi="x")
    with pytest.raises(ValueError):
        build_fault_case(net, 2026, island_of(net, 2026, "M"), FaultPoint("bus", "M"), "max", Typicals(), ansi="x",
                         method_c=0.4)


# ------------------------------------------------------------------ R stator nyata generator (tinjauan akhir tahap 2)
def test_jaringan_dc_dan_ansi_memakai_r_stator_nyata():
    """Jaringan metode C komponen DC (dc=True) dan jaringan R ANSI: shunt mesin R = X"d / gen_xr (dicatat SC01);
    jaringan metode C untuk kappa tetap R"Gf, jaringan biasa tetap rg_ratio, keduanya tanpa catatan X/R mesin."""
    net = Network(buses=[Bus("G", "G", 20, "Slack", 2020)],
                  gens=[Gen("U1", "Unit", "coal", 102, 2020, None, "G", sn=120.0, xdss=0.2)])
    ids = island_of(net, 2026, "G")
    pt = FaultPoint("bus", "G")
    typ = Typicals()

    def gen_z(fc):
        (v,) = fc.vsources
        return 1.0 / v.y[1]

    def logged(fc):
        return any('X/R mesin (X"d/Ra)' in u.fields for u in fc.log.items())

    dc = build_fault_case(net, 2026, ids, pt, "max", typ, method_c=0.27, dc=True)
    kap = build_fault_case(net, 2026, ids, pt, "max", typ, method_c=0.27)
    plain = build_fault_case(net, 2026, ids, pt, "max", typ)
    zr = gen_z(build_fault_case(net, 2026, ids, pt, "max", typ, ansi="r"))
    z_dc, z_kap, z_plain = gen_z(dc), gen_z(kap), gen_z(plain)
    assert z_dc.real / (z_dc.imag / 0.27) == pytest.approx(1 / 40.0, rel=1e-12)
    assert z_kap.real / (z_kap.imag / 0.27) == pytest.approx(0.05, rel=1e-12)  # R"Gf, Sn >= 100 MVA
    assert z_plain.real / z_plain.imag == pytest.approx(typ.rg_ratio, rel=1e-12)
    assert zr.imag == 0 and zr.real == pytest.approx(0.2 / 40.0 * BASE / 120.0, rel=1e-12)  # ANSI tanpa KS
    assert logged(dc) and not logged(kap) and not logged(plain)
    with pytest.raises(ValueError):
        build_fault_case(net, 2026, ids, pt, "max", typ, dc=True)


# ------------------------------------------------------------------ data hubung singkat pembangkit (tahap 3)
def _inverter_net(**kw) -> Network:
    return Network(buses=[Bus("A", "A", 150, "Slack", 2020)],
                   gens=[Gen("S1", "PLTS", "solar", 50, 2020, None, "A", sn=60.0, **kw)])


def _logged(fc, name: str) -> bool:
    return any(name in u.fields for u in fc.log.items())


def test_k_sc_menggantikan_tipikal():
    (s,) = (fc := build(_inverter_net(k_sc=1.5), 2026, "A")).isources
    assert s.i_pu == 1.5 * 60.0 / BASE and (s.k, s.in_pu) == (1.5, 60.0 / BASE)
    assert (s.mode, s.k_q, s.k2) == ("iec", 2.0, 0.0)
    assert not _logged(fc, "k arus hubung singkat") and not _logged(fc, "k_q grid code")

    for empty in (None, 0.0, -1.0):
        (s,) = (fc := build(_inverter_net(k_sc=empty), 2026, "A")).isources
        assert s.k == 1.2 and s.i_pu == 1.2 * 60.0 / BASE
        assert _logged(fc, "k arus hubung singkat")


def test_mode_gridcode_diteruskan_ke_isource():
    """Tahap ini: i_pu tetap k x In; mesin belum menghitung grid code."""
    (s,) = (fc := build(_inverter_net(sc_mode="gridcode"), 2026, "A")).isources
    assert (s.mode, s.k_q, s.k2) == ("gridcode", 2.0, 0.0) and s.i_pu == s.k * s.in_pu
    assert _logged(fc, "k_q grid code")
    (s,) = (fc := build(_inverter_net(sc_mode="gridcode", k_q=0.0, k2=1.5), 2026, "A")).isources
    assert (s.k_q, s.k2) == (0.0, 1.5) and not _logged(fc, "k_q grid code")
    (s,) = build(_inverter_net(sc_mode="abc", k_q=-1.0, k2=-2.0), 2026, "A").isources
    assert (s.mode, s.k_q, s.k2) == ("iec", 2.0, 0.0)


def test_xr_g_menggantikan_tipikal():
    net = Network(buses=[Bus("G", "G", 20, "Slack", 2020)],
                  gens=[Gen("U1", "Unit", "coal", 102, 2020, None, "G", sn=120.0, xdss=0.2, xr_g=80.0)])
    ids = island_of(net, 2026, "G")
    pt = FaultPoint("bus", "G")
    typ = Typicals()
    dc = build_fault_case(net, 2026, ids, pt, "max", typ, method_c=0.27, dc=True)
    ansi = build_fault_case(net, 2026, ids, pt, "max", typ, ansi="r")
    z_dc, z_r = 1.0 / dc.vsources[0].y[1], 1.0 / ansi.vsources[0].y[1]
    assert z_dc.real / (z_dc.imag / 0.27) == pytest.approx(1 / 80.0, rel=1e-12)
    assert z_r.imag == 0 and z_r.real == pytest.approx(0.2 / 80.0 * BASE / 120.0, rel=1e-12)
    assert not _logged(dc, 'X/R mesin (X"d/Ra)') and not _logged(ansi, 'X/R mesin (X"d/Ra)')
    assert dc.dc and not ansi.dc and not build_fault_case(net, 2026, ids, pt, "max", typ, method_c=0.27).dc

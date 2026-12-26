"""Hasil hubung singkat ANSI/IEEE C37 pendekatan (engine/sc_ansi.py) lewat `run_short_circuit(standard="ansi")`.

Nilai acuan dihitung tangan dari data masukan (ohm pada kV bus, E = 1,0 pu = Un/akar3, tanpa faktor c, KT, KS):
  jaringan luar  |Z| = 1,1 Un^2 / Sk" (impedansi fisik IEC 60909-0 pers. (6), c maks), X = |Z| / akar(1 + (R/X)^2), R = R/X x X
  saluran        R = r x panjang, X = x x panjang
  trafo          R = Vkr/100 x Un^2/Sn, X = akar(Vk^2 - Vkr^2)/100 x Un^2/Sn
  mesin + GSU    X = (X"d + akar(Vk^2 - Vkr^2)/100) x Un^2/Sn
  Isym = Un / (akar3 X); faktor-faktor dari rumus Global Constraints (X/R uji 17 dan 6,6).
"""
import math
import warnings
from dataclasses import replace

import pytest

from nusagrid.core.model import Bus, Gen, Line, Network, Trafo
from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit
from nusagrid.engine.typical import Typicals

SQ2, SQ3 = math.sqrt(2.0), math.sqrt(3.0)


def ansi(net: Network, typ: Typicals = None, **kw):
    opt = ShortCircuitOptions(standard="ansi", cross_check=False, typicals=typ or Typicals(), **kw)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return run_short_circuit(net, 2026, opt)


def grid_net(kv=150.0, sk=3000.0, **bus) -> Network:
    return Network(buses=[Bus("A", "Bus A", kv, "Slack", 2020, **bus)],
                   gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=sk)])


def grid_xr(kv: float, sk: float, rx: float) -> tuple:
    z = 1.1 * kv * kv / sk
    x = z / math.sqrt(1.0 + rx * rx)
    return x, rx * x


def rel(a: float, b: float) -> float:
    return abs(a - b) / abs(b)


def asym(xr: float, cyc: float) -> float:
    return math.sqrt(1.0 + 2.0 * math.exp(-4.0 * math.pi * cyc / xr))


# ---------------------------------------------------------------- jaringan X dan R terpisah
def test_jaringan_x_dan_r_terpisah_hitung_tangan():
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020),
               Bus("C", "Bus C", 20, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 50, None, 0.119, 0.397, 200, 2020)],
        trafos=[Trafo("T1", "Trafo T1", "B", "C", 60.0, 12.0, 2020, vkr=0.5, vg="Dyn5", shift=150.0)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0)],
    )
    r = ansi(net)
    xg, rg = grid_xr(150.0, 3000.0, Typicals().grid_rx)
    xb, rb = xg + 0.397 * 50, rg + 0.119 * 50
    b = r.buses["B"].ansi
    assert rel(b.x_ohm, xb) < 1e-9 and rel(b.r_ohm, rb) < 1e-9
    assert rel(b.xr, xb / rb) < 1e-9
    assert rel(b.i_sym_ka, 150.0 / (SQ3 * xb)) < 1e-9
    # sisi 20 kV: impedansi dirujuk dengan rasio pengenal (kV bus), geser fasa Dyn5 tidak mengubah besaran
    k2 = (20.0 / 150.0) ** 2
    zt = 20.0**2 / 60.0
    xc = xb * k2 + math.sqrt(12.0**2 - 0.5**2) / 100 * zt
    rc = rb * k2 + 0.5 / 100 * zt
    c = r.buses["C"].ansi
    assert rel(c.x_ohm, xc) < 1e-9 and rel(c.r_ohm, rc) < 1e-9
    assert rel(c.i_sym_ka, 20.0 / (SQ3 * xc)) < 1e-9
    assert c.lv is False and c.rating == "sym" and c.cycles == 3.0


# ---------------------------------------------------------------- faktor
def test_faktor_hitung_tangan():
    typ = replace(Typicals(), grid_rx=1.0 / 15.0)
    x, _r = grid_xr(150.0, 3000.0, 1.0 / 15.0)
    isym = 150.0 / (SQ3 * x)

    a = ansi(grid_net(), typ).buses["A"].ansi
    assert rel(a.xr, 15.0) < 1e-9 and a.cycles == 3.0 and a.rating == "sym" and a.lv is False
    assert rel(a.i_sym_ka, isym) < 1e-9
    mf_sym = asym(15.0, 3.0) / asym(17.0, 3.0)
    assert mf_sym < 1.0 and a.mf == 1.0  # dibulatkan ke 1
    assert rel(a.i_int_ka, isym) < 1e-9
    assert rel(a.i_fc_asym_ka, isym * math.sqrt(1.0 + 2.0 * math.exp(-4.0 * math.pi * 0.5 / 15.0))) < 1e-9
    assert rel(a.i_peak_ka, SQ2 * isym * (1.02 + 0.98 * math.exp(-3.0 / 15.0))) < 1e-9

    tot = ansi(grid_net(ansi_rating="total"), typ).buses["A"].ansi
    assert tot.rating == "total" and rel(tot.mf, asym(15.0, 3.0)) < 1e-12
    assert rel(tot.i_int_ka, asym(15.0, 3.0) * isym) < 1e-9

    # X/R 40, waktu buka 0,05 s pada 50 Hz = 2,5 siklus: MF sym > 1
    typ40 = replace(Typicals(), grid_rx=1.0 / 40.0)
    b = ansi(grid_net(t_open=0.05), typ40).buses["A"].ansi
    assert b.cycles == pytest.approx(2.5, abs=1e-12)
    want = asym(40.0, 2.5) / asym(17.0, 2.5)
    assert want > 1.0 and rel(b.mf, want) < 1e-9


def test_tegangan_rendah_c37_13():
    """Review Focus 5: bus <= 1 kV memakai MF C37.13 (X/R uji 6,6) dan E = 1,0 tanpa c 0,9/1,1."""
    for kv in (0.4, 1.0):
        r = ansi(grid_net(kv=kv, sk=20.0, ansi_rating="total", t_open=0.5))
        a = r.buses["A"].ansi
        x, _r = grid_xr(kv, 20.0, 0.1)
        assert a.lv is True and rel(a.xr, 10.0) < 1e-9
        assert rel(a.i_sym_ka, kv / (SQ3 * x)) < 1e-9
        mf = (1.0 + math.exp(-math.pi / 10.0)) / (1.0 + math.exp(-math.pi / 6.6))
        assert mf > 1.0 and rel(a.mf, mf) < 1e-12
        assert rel(a.i_int_ka, mf * a.i_sym_ka) < 1e-12
    hv = ansi(grid_net(kv=1.01, sk=20.0)).buses["A"].ansi
    assert hv.lv is False


def test_xr_tak_hingga():
    """Review Focus 2: R = 0 di titik gangguan (jaringan luar R/X 0, trafo Vkr 0) memberi X/R tak hingga, faktor
    pada batasnya, tanpa pembagian dengan nol dan tanpa peringatan."""
    typ = replace(Typicals(), grid_rx=0.0)
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 20, "PQ", 2020),
               Bus("C", "Bus C", 0.4, "PQ", 2020), Bus("D", "Bus D", 150, "PQ", 2020, ansi_rating="total")],
        trafos=[Trafo("T1", "Trafo T1", "A", "B", 60.0, 12.0, 2020, vkr=0.0, vg="Dyn5"),
                Trafo("T2", "Trafo T2", "B", "C", 1.0, 6.0, 2020, vkr=0.0, vg="Dyn5")],
        lines=[Line("L1", "A", "D", 150, 10, None, 0.119, 0.397, 200, 2020)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0)],
    )
    r = ansi(net, typ)
    for bid in ("A", "B", "C"):
        a = r.buses[bid].ansi
        assert a.r_ohm == 0.0 and a.xr == math.inf, bid
        assert rel(a.i_fc_asym_ka, SQ3 * a.i_sym_ka) < 1e-12
        assert rel(a.i_peak_ka, SQ2 * 2.0 * a.i_sym_ka) < 1e-12
        assert math.isfinite(a.mf) and math.isfinite(a.i_int_ka)
    assert rel(r.buses["A"].ansi.mf, SQ3 / asym(17.0, 3.0)) < 1e-12
    assert rel(r.buses["C"].ansi.mf, 2.0 / (1.0 + math.exp(-math.pi / 6.6))) < 1e-12
    d = r.buses["D"].ansi
    assert rel(d.r_ohm, 0.119 * 10) < 1e-9 and math.isfinite(d.xr)
    assert rel(d.mf, asym(d.xr, 3.0)) < 1e-12


def test_konsisten_dengan_iec_jauh_dari_generator():
    """Jaringan luar saja, X/R >= 10: Isym x 1,1 dalam 1 % dari Ik" IEC maks (beda faktor c dan E/X vs E/Z)."""
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 30, None, 0.02, 0.40, 200, 2020)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0)],
    )
    r = ansi(net)
    for b in r.buses.values():
        assert b.ansi.xr >= 10.0 * (1 - 1e-12) and b.ansi.rating == "sym"
        assert rel(1.1 * b.ansi.i_sym_ka, b.ikss_ka["3ph"]) < 0.01, b.id


def test_nacd():
    """Jaringan luar dan mesin sinkron di bus A: NACD = |I luar| / (|I luar| + |I mesin|) di semua bus."""
    typ = Typicals()
    sn, xdss = 100.0, 0.20
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 20, None, 0.119, 0.397, 200, 2020)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0),
              Gen("M1", "PLTU", "coal", 85, 2020, None, "A", sn=sn, xdss=xdss)],
    )
    r = ansi(net, typ)
    xg, _ = grid_xr(150.0, 3000.0, typ.grid_rx)
    xm = (xdss + math.sqrt(typ.gsu_vk**2 - typ.gsu_vkr**2) / 100.0) * 150.0**2 / sn
    want = (1.0 / xg) / (1.0 / xg + 1.0 / xm)
    for bid in ("A", "B"):
        assert abs(r.buses[bid].ansi.nacd - want) < 1e-9, bid
    a = r.buses["A"].ansi
    assert rel(a.x_ohm, 1.0 / (1.0 / xg + 1.0 / xm)) < 1e-9
    assert rel(r.buses["B"].ansi.x_ohm, a.x_ohm + 0.397 * 20) < 1e-9


def test_inverter_dijumlah_sebagai_besaran():
    """Inverter k x In di bus gangguan ditambahkan sebagai besaran ke E/X, sumber jauh pada NACD, tanpa faktor
    asimetri."""
    typ = Typicals()
    sn, xdss = 100.0, 0.20
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 20, None, 0.119, 0.397, 200, 2020)],
        gens=[Gen("M1", "PLTU", "coal", 85, 2020, None, "A", sn=sn, xdss=xdss),
              Gen("S1", "PLTS", "solar", 50, 2020, None, "B", sn=50.0)],
    )
    r = ansi(net, typ)
    xm = (xdss + math.sqrt(typ.gsu_vk**2 - typ.gsu_vkr**2) / 100.0) * 150.0**2 / sn
    xb = xm + 0.397 * 20
    i_vs = 150.0 / (SQ3 * xb)
    i_inv = typ.inverter_k * 50.0 / (SQ3 * 150.0)
    b = r.buses["B"].ansi
    assert rel(b.x_ohm, xb) < 1e-9
    assert rel(b.i_sym_ka, i_vs + i_inv) < 1e-9
    assert abs(b.nacd - i_inv / (i_vs + i_inv)) < 1e-9
    xr = b.xr
    assert rel(b.i_peak_ka, SQ2 * (i_vs * (1.02 + 0.98 * math.exp(-3.0 / xr)) + i_inv)) < 1e-9
    assert rel(b.i_fc_asym_ka, i_vs * asym(xr, 0.5) + i_inv) < 1e-9


def test_ansi_gridcode_sumber_jauh():
    """Inverter mode grid code (k_q 0,5): arus ANSI di bus inverter = Iq hasil iterasi gangguan 3 fasa (terminal
    bertegangan 0, dV = 1, Iq = 0,5 In, bukan k In), sebagai besaran dan sumber jauh pada NACD; di bus mesin Iq dari
    titik tetap skalar yang dihitung tangan pada jaringan X."""
    typ = Typicals()
    sn, xdss, s_pv = 100.0, 0.20, 50.0
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 20, None, 0.119, 0.397, 200, 2020)],
        gens=[Gen("M1", "PLTU", "coal", 85, 2020, None, "A", sn=sn, xdss=xdss),
              Gen("S1", "PLTS", "solar", 50, 2020, None, "B", sn=s_pv, sc_mode="gridcode", k_q=0.5)],
    )
    r = ansi(net, typ)
    assert not any(i.rule == "SC11" for i in r.issues)
    xm = (xdss + math.sqrt(typ.gsu_vk**2 - typ.gsu_vkr**2) / 100.0) * 150.0**2 / sn
    xb = xm + 0.397 * 20
    i_vs = 150.0 / (SQ3 * xb)
    in_ka = s_pv / (SQ3 * 150.0)
    b = r.buses["B"].ansi
    assert b.converged and b.iterations >= 1
    i_inv = 0.5 * in_ka  # k_q dV In, dV = 1 - 0
    assert rel(b.i_sym_ka, i_vs + i_inv) < 1e-9
    assert abs(b.nacd - i_inv / (i_vs + i_inv)) < 1e-9
    assert rel(b.i_int_ka, b.mf * i_vs + i_inv) < 1e-9
    assert rel(b.i_peak_ka, SQ2 * (i_vs * (1.02 + 0.98 * math.exp(-3.0 / b.xr)) + i_inv)) < 1e-9
    # bus A: Z = jX pu, prafault 1, Iq inverter di B; V_B = 1 + X_BB Iq - X_BA (1 + X_AB Iq) / X_AA, X_AB = X_AA
    zb = 150.0**2 / 100.0
    xa_pu, xb_pu, in_pu = xm / zb, xb / zb, s_pv / 100.0
    lo, hi = 0.0, typ.inverter_k * in_pu
    for _ in range(200):  # Iq = min(k_q (1 - |V_B|), k) In: titik tetap tunggal, bisection pada Iq - F(Iq)
        iq = 0.5 * (lo + hi)
        vb = 1 + xb_pu * iq - xa_pu * (1 + xa_pu * iq) / xa_pu
        f = min(0.5 * max(0.0, 1 - abs(vb)), typ.inverter_k) * in_pu
        lo, hi = (iq, hi) if f > iq else (lo, iq)
    a = r.buses["A"].ansi
    i_a = xa_pu * iq / xa_pu * 100.0 / (SQ3 * 150.0)  # |X_AB Iq| / X_AA dalam kA
    assert rel(a.i_sym_ka, 150.0 / (SQ3 * xm) + i_a) < 1e-6
    # mode IEC: k In
    r_iec = ansi(Network(buses=net.buses, lines=net.lines,
                         gens=[net.gens[0], replace(net.gens[1], sc_mode=None)]), typ)
    assert rel(r_iec.buses["B"].ansi.i_sym_ka, i_vs + typ.inverter_k * in_ka) < 1e-9

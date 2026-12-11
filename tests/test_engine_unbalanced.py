"""Aliran daya tiga fasa tak seimbang: mesin native (bawaan) dan pandapower runpp_3ph (pembanding).

Tiga lapis acuan untuk mesin native:
  1. beban seimbang: tegangan fasa A sama dengan aliran daya seimbang mesin native;
  2. hukum Kirchhoff per fasa: matriks impedansi fasa dibangun sendiri di tes ini dari Z1 dan Z0
     (Zs = (Z0 + 2 Z1) / 3, Zm = (Z0 - Z1) / 3), lalu arus setiap fasa di setiap bus dihitung dari tegangan
     hasil mesin dan dicocokkan dengan beban, pembangkit, dan jalur sumber;
  3. pandapower runpp_3ph pada jaringan yang dimodelkan sama persis (jaringan luar, saluran, beban tak seimbang).
Kelompok "batasan pandapower" mendokumentasikan perilaku runpp_3ph yang menjadi alasan workaround pada mesin
pembanding; bila versi pandapower berikutnya memperbaikinya, tes itu gagal dan workaround dapat ditinjau ulang.
"""
import cmath
import importlib.util
import math

import numpy as np
import pytest

from nusagrid.core.model import Bus, Gen, Line, Load, Network, Trafo
from nusagrid.core.sample import init_model
from nusagrid.engine.convert import build_plan
from nusagrid.engine.manager import run_power_flow
from nusagrid.engine.schema import PV, PowerFlowOptions
from nusagrid.engine.unbalanced import (
    UnbalancedOptions, _Ctx, build_ub_case, phase_shares, run_unbalanced, winding_grounding,
)
from nusagrid.engine.unbalanced_native import solve_with_continuation

A = cmath.exp(2j * math.pi / 3)
BASE = 100.0


def has_pandapower() -> bool:
    return importlib.util.find_spec("pandapower") is not None


needs_pp = pytest.mark.skipif(not has_pandapower(), reason="pandapower tidak terpasang")
NO_Q = PowerFlowOptions(enforce_q_limits=False)


def opts(level: float = 1.0, **kw) -> UnbalancedOptions:
    return UnbalancedOptions(pf=PowerFlowOptions(level=level, **kw))


def load_of(net: Network, bus: str) -> Load:
    return next(d for d in net.loads if d.bus == bus)


def phasors(b) -> np.ndarray:
    return np.array([vm * cmath.exp(1j * math.radians(va)) for vm, va in zip(b.vm_pu, b.va_deg)])


def seq(x: np.ndarray) -> np.ndarray:
    """(I0, I1, I2) dari (Ia, Ib, Ic), Fortescue ditulis ulang di tes."""
    a, b, c = x
    return np.array([(a + b + c) / 3, (a + A * b + A * A * c) / 3, (a + A * A * b + A * c) / 3])


def pv_bus_with_load(net: Network, year: int, level: float) -> str:
    plan = build_plan(net, year, PowerFlowOptions(level=level))
    loaded = {d.bus for d in net.loads}
    for isl in plan.islands:
        for b, kind in isl.kinds.items():
            if kind == PV and b in loaded and b != isl.slack:
                return b
    pytest.skip("model contoh tidak punya bus PV berbeban")


# ---------------------------------------------------------------- 1. beban seimbang = aliran daya seimbang
@pytest.mark.parametrize("engine", ["native", pytest.param("pandapower", marks=needs_pp)])
@pytest.mark.parametrize("year", [2026, 2030, 2035])
def test_seimbang_sama_dengan_mesin_native(year, engine):
    net = init_model()
    before = net.to_dict()
    ub = run_unbalanced(net, year, engine=engine)
    ref = run_power_flow(net, year, NO_Q, engine="native")  # batas Q aktif (spec §18.2): studi tak seimbang tanpa batas Q
    assert net.to_dict() == before  # model tidak diubah
    assert ub.status == ref.status == "ok"
    assert set(ub.buses) == set(ref.buses)
    for bid, b in ub.buses.items():
        r = ref.buses[bid]
        assert abs(b.vm_pu[0] - r.vm_pu) < 1e-6, bid
        assert abs(b.va_deg[0] - r.va_deg) < 1e-3, bid
        assert max(b.vm_pu) - min(b.vm_pu) < 1e-6
        assert abs(((b.va_deg[0] - b.va_deg[1]) % 360) - 120) < 1e-3
        assert b.vuf_pct < 1e-3


def test_seimbang_aliran_cabang_sama_dengan_mesin_native():
    """Rugi sama; pembebanan fasa berbasis arus (arus fasa / arus pengenal pada tegangan nominal), jadi sama
    dengan |S| / |V| / rating dari aliran daya seimbang, bukan |S| / rating."""
    net = init_model()
    ub = run_unbalanced(net, 2026)
    ref = run_power_flow(net, 2026, NO_Q, engine="native")  # batas Q aktif (spec §18.2): studi tak seimbang tanpa batas Q
    for key, br in ub.branches.items():
        r = ref.branches[key]
        assert br.loss_mw == pytest.approx(r.loss_mw, abs=1e-6), key
        if r.rating_mva:
            i_f = abs(complex(r.p_from_mw, r.q_from_mvar)) / ref.buses[r.a].vm_pu
            i_t = abs(complex(r.p_to_mw, r.q_to_mvar)) / ref.buses[r.b].vm_pu
            expected = max(i_f, i_t) / r.rating_mva * 100
            assert max(br.loading_pct) == pytest.approx(expected, abs=1e-5), key
            assert max(br.loading_pct) - min(br.loading_pct) < 1e-6


def test_jumlah_beban_per_fasa_seimbang():
    net = init_model()
    ub = run_unbalanced(net, 2026)
    ref = run_power_flow(net, 2026, NO_Q, engine="native")  # batas Q aktif (spec §18.2): studi tak seimbang tanpa batas Q
    assert math.isclose(sum(ub.load_mw.values()), sum(b.p_load_mw for b in ref.buses.values()), rel_tol=1e-9)
    assert max(ub.load_mw.values()) - min(ub.load_mw.values()) < 1e-9


# ---------------------------------------------------------------- 2. hukum Kirchhoff per fasa
def kcl_net() -> Network:
    """A slack impor 150 kV; B PQ dengan PLTS dan beban tak seimbang; C PV dengan PLTD (data mesin lengkap);
    D 20 kV di belakang trafo YNyn dengan beban tak seimbang."""
    return Network(
        buses=[Bus("A", "A", 150, "Slack", 2020), Bus("B", "B", 150, "PQ", 2020),
               Bus("C", "C", 150, "PV", 2020), Bus("D", "D", 20, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 60, None, 0.119, 0.397, 200, 2020, 1, r0=0.30, x0=1.25),
               Line("L2", "B", "C", 150, 40, None, 0.119, 0.397, 200, 2020, 2, r0=0.28, x0=1.10)],
        trafos=[Trafo("T1", "Trafo 1", "B", "D", 60, 12.0, 2020, vg="YNyn0", vk0=10.0, vkr0=0.4)],
        gens=[Gen("G1", "Impor", "import", 300, 2020, None, "A", sk=2500.0),
              Gen("S1", "PLTS", "solar", 30, 2020, None, "B"),
              Gen("G2", "PLTD", "diesel", 40, 2020, None, "C", sn=50.0, xdss=0.18)],
        loads=[Load("D1", "Beban B", "B", 60, 0.9, pa=50.0, pb=30.0, pc=20.0),
               Load("D2", "Beban D", "D", 25, 0.85, pa=20.0, pb=45.0, pc=35.0),
               Load("D3", "Beban C", "C", 15, 0.95, pa=40.0, pb=40.0, pc=20.0)],
    )


def zabc(z1: complex, z0: complex) -> np.ndarray:
    zs, zm = (z0 + 2 * z1) / 3, (z0 - z1) / 3
    return np.array([[zs, zm, zm], [zm, zs, zm], [zm, zm, zs]])


def test_hukum_kirchhoff_per_fasa():
    net = kcl_net()
    o = opts(dispatch={"S1": 10.0, "G2": 20.0})
    ub = run_unbalanced(net, 2026, o)
    assert ub.status == "ok", [i.det for i in ub.issues if i.rule == "UB04"]
    assert not any(i.rule == "UB03" and i.k == "line" for i in ub.issues)  # data urutan nol saluran lengkap
    v = {bid: phasors(b) for bid, b in ub.buses.items()}

    # arus keluar bus ke jaringan, per fasa, dari matriks impedansi fasa yang dibangun di sini
    out = {b: np.zeros(3, dtype=complex) for b in v}

    def stamp(a, b, z1, z0):
        y = np.linalg.inv(zabc(z1, z0))
        out[a] += y @ (v[a] - v[b])
        out[b] += y @ (v[b] - v[a])

    for l in net.lines:
        zb = 150.0**2 / BASE
        k = l.len / l.ckt / zb
        stamp(l.a, l.b, complex(l.r, l.x) * k, complex(l.r0, l.x0) * k)
    t = net.trafos[0]

    def stamp_seq(a, b, y_series, y_sh_a, y_sh_b):
        """Dua-port per urutan (0, 1, 2) yang dikembalikan ke arus fasa: Ia = I0 + I1 + I2, Ib = I0 + a² I1 + a I2."""
        va, vb = seq(v[a]), seq(v[b])
        for bus, vs, vo, ysh in ((a, va, vb, y_sh_a), (b, vb, va, y_sh_b)):
            i012 = [y_series[k] * (vs[k] - vo[k]) + ysh[k] * vs[k] for k in range(3)]
            out[bus] += np.array([i012[0] + i012[1] + i012[2],
                                  i012[0] + A * A * i012[1] + A * i012[2],
                                  i012[0] + A * i012[1] + A * A * i012[2]])

    # Urutan positif dan negatif: R trafo tipikal 0,3 % (spec §18.2). Urutan nol: model T YNyn (Zk0 dibagi 0,9 / 0,1,
    # magnetisasi Zm0 = 100 % x |Zk0| reaktif di titik tengah), diubah ke pi.
    z1 = complex(0.3, math.sqrt(t.vk**2 - 0.3**2)) / 100 * BASE / t.mva
    zsc, rsc = t.vk0 / 100 * BASE / t.mva, t.vkr0 / 100 * BASE / t.mva
    zk = complex(rsc, math.sqrt(zsc**2 - rsc**2))
    zh, zl, zm = 0.9 * zk, 0.1 * zk, 1j * zsc
    s = zh * zl + zl * zm + zh * zm
    stamp_seq(t.a, t.b, (zm / s, 1 / z1, 1 / z1), (zl / s, 0, 0), (zh / s, 0, 0))
    # beban daya konstan per fasa: s_p = v_p conj(i_p), per-unit basis S/3 per fasa
    for d in net.loads:
        p, q = d.mw, d.mw * math.tan(math.acos(d.pf))
        for ph, share in enumerate((d.pa, d.pb, d.pc)):
            s = 3 * complex(p, q) * share / 100 / BASE
            out[d.bus][ph] += np.conj(s / v[d.bus][ph])
    I = {b: seq(x) for b, x in out.items()}
    V = {b: seq(x) for b, x in v.items()}

    # D: bus beban tanpa sumber, semua arus fasa seimbang dengan bebannya
    assert np.abs(out["D"]).max() < 1e-7
    # B: arus yang keluar ke jaringan dan beban dipasok PLTS sebagai arus urutan positif conj(S / V1) saja
    assert abs(I["B"][0]) < 1e-7 and abs(I["B"][2]) < 1e-7
    assert I["B"][1] == pytest.approx(np.conj(10.0 / BASE / V["B"][1]), abs=1e-7)
    # C: bus PV memegang |V1|, daya aktif urutan positif = dispatch; jalur urutan negatif dan nol mesin
    sn, xdss = 50.0, 0.18
    y2 = 1 / (1j * (xdss + 0.12) * BASE / sn)
    y0 = 1 / (complex(0.3, 12.0) / 100 * BASE / sn)
    assert abs(V["C"][1]) == pytest.approx(1.01, abs=1e-8)
    assert (V["C"][1] * np.conj(I["C"][1])).real == pytest.approx(20.0 / BASE, abs=1e-7)
    assert I["C"][2] == pytest.approx(-y2 * V["C"][2], abs=1e-7)
    assert I["C"][0] == pytest.approx(-y0 * V["C"][0], abs=1e-7)
    # A: slack, V1 = setpoint sudut 0; jaringan luar |Z1| = 1,1 x basis / Sk", R/X 0,1, X0 = X1, R0 = 0,1 X0
    assert V["A"][1] == pytest.approx(1.01, abs=1e-8)
    z1 = 1.1 * BASE / 2500.0 * complex(0.1, 1) / math.sqrt(1.01)
    z0 = complex(0.1 * z1.imag, z1.imag)
    assert I["A"][2] == pytest.approx(-V["A"][2] / z1, abs=1e-7)
    assert I["A"][0] == pytest.approx(-V["A"][0] / z0, abs=1e-7)
    # beban benar-benar tak seimbang
    assert ub.buses["D"].vuf_pct > 0.5


# ---------------------------------------------------------------- 3. pembanding pandapower
@needs_pp
def test_sama_dengan_pandapower_pada_jaringan_yang_sama():
    import pandapower as pp

    from nusagrid.engine.pp_net import quiet

    net = Network(
        buses=[Bus("A", "A", 150, "Slack", 2020), Bus("B", "B", 150, "PQ", 2020), Bus("C", "C", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 60, None, 0.119, 0.397, 200, 2020, 1, r0=0.30, x0=1.25),
               Line("L2", "B", "C", 150, 45, None, 0.119, 0.397, 200, 2020, 1, r0=0.30, x0=1.25)],
        gens=[Gen("G1", "Impor", "import", 300, 2020, None, "A", sk=2500.0)],
        loads=[Load("D1", "Beban B", "B", 50, 0.9, pa=50.0, pb=30.0, pc=20.0),
               Load("D2", "Beban C", "C", 30, 0.85, pa=25.0, pb=30.0, pc=45.0)],
    )
    ub = run_unbalanced(net, 2026)
    assert ub.status == "ok"

    n = pp.create_empty_network(f_hz=50.0, sn_mva=BASE)
    bi = {b.id: pp.create_bus(n, 150) for b in net.buses}
    pp.create_ext_grid(n, bi["A"], vm_pu=1.01, va_degree=0.0, s_sc_max_mva=2500.0, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    for l in net.lines:
        pp.create_line_from_parameters(n, bi[l.a], bi[l.b], l.len, l.r, l.x, 0.0, 1.0,
                                       r0_ohm_per_km=l.r0, x0_ohm_per_km=l.x0, c0_nf_per_km=0.0)
    for d in net.loads:
        q = d.mw * math.tan(math.acos(d.pf))
        pa, pb, pc = (d.mw * s / 100 for s in (d.pa, d.pb, d.pc))
        qa, qb, qc = (q * s / 100 for s in (d.pa, d.pb, d.pc))
        pp.create_asymmetric_load(n, bi[d.bus], p_a_mw=pa, p_b_mw=pb, p_c_mw=pc, q_a_mvar=qa, q_b_mvar=qb, q_c_mvar=qc)
    with quiet():
        pp.runpp_3ph(n, max_iteration=30)
    assert n.converged
    for bid, i in bi.items():
        row = n.res_bus_3ph.loc[i]
        b = ub.buses[bid]
        for k, ph in enumerate("abc"):
            assert b.vm_pu[k] == pytest.approx(float(row[f"vm_{ph}_pu"]), abs=1e-6), (bid, ph)
            assert b.va_deg[k] == pytest.approx(float(row[f"va_{ph}_degree"]), abs=1e-4), (bid, ph)
        assert b.vuf_pct == pytest.approx(float(row["unbalance_percent"]), abs=1e-4)
    for k, l in enumerate(net.lines):
        br = ub.branches[f"line:{l.id}"]
        row = n.res_line_3ph.loc[k]
        for p, ph in enumerate("abc"):
            assert br.i_ka[p] == pytest.approx(float(row[f"i_{ph}_from_ka"]), rel=1e-5)
        assert br.i_n_ka == pytest.approx(float(row["i_n_from_ka"]), rel=1e-4)
        assert br.loss_mw == pytest.approx(sum(float(row[f"pl_{ph}_mw"]) for ph in "abc"), abs=1e-5)


# ---------------------------------------------------------------- beban tak seimbang pada model contoh
def test_tak_seimbang_konvergen_dan_fisis():
    net = init_model()
    d = load_of(net, "smb")
    d.pa, d.pb, d.pc = 40.0, 32.0, 28.0
    ub = run_unbalanced(net, 2026)
    assert ub.status == "ok"
    b = ub.buses["smb"]
    assert b.vuf_pct > 0.5
    assert b.vm_pu[0] < b.vm_pu[1] < b.vm_pu[2]  # fasa A terberat bertegangan terendah
    bal = run_unbalanced(init_model(), 2026)
    assert math.isclose(sum(ub.load_mw.values()), sum(bal.load_mw.values()), rel_tol=1e-9)
    assert ub.load_mw["a"] > ub.load_mw["b"] > ub.load_mw["c"]
    lines = [br for br in ub.branches.values() if br.kind == "line" and "smb" in (br.a, br.b)]
    assert lines and any(br.i_n_ka and br.i_n_ka > 1e-4 for br in lines)
    if b.vuf_pct > 2.0:
        assert any(i.rule == "UB05" and i.id == "smb" for i in ub.issues)


def test_tak_seimbang_di_bus_pv():
    net = init_model()
    bid = pv_bus_with_load(net, 2026, 1.0)
    d = load_of(net, bid)
    d.pa, d.pb, d.pc = 45.0, 30.0, 25.0
    ub = run_unbalanced(net, 2026)
    assert ub.status == "ok"
    assert ub.buses[bid].vuf_pct > 0.1


@needs_pp
def test_native_menyelesaikan_kasus_yang_gagal_di_pandapower():
    """Model contoh 2026 beban 100 %, beban sgg 45/30/25: pandapower runpp_3ph divergen, mesin native konvergen
    dan memenuhi neraca. Bila pandapower berikutnya ikut konvergen, kedua hasil harus dekat."""
    net = init_model()
    d = load_of(net, "sgg")
    d.pa, d.pb, d.pc = 45.0, 30.0, 25.0
    nat = run_unbalanced(net, 2026)
    assert nat.status == "ok"
    assert nat.buses["sgg"].vuf_pct > 2.0
    ppr = run_unbalanced(net, 2026, engine="pandapower")
    assert ppr.status in ("ok", "partial")
    if ppr.status == "partial":
        assert any(i.rule == "UB04" for i in ppr.issues)


def three_bus(gen_type=None) -> Network:
    sh = (15 / 28 * 100, 8 / 28 * 100, 5 / 28 * 100)
    net = Network(
        buses=[Bus("A", "A", 150, "Slack", 2020), Bus("B", "B", 150, "PQ", 2020), Bus("C", "C", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 60, None, 0.119, 0.397, 200, 2020),
               Line("L2", "B", "C", 150, 60, None, 0.119, 0.397, 200, 2020)],
        gens=[Gen("G1", "Impor", "import", 200, 2020, None, "A", sk=3000.0)],
        loads=[Load("D1", "Beban C", "C", 28, 0.9, pa=sh[0], pb=sh[1], pc=sh[2])],
    )
    if gen_type:
        net.buses[2].tp = "PV"
        net.gens.append(Gen("G2", "Pembangkit C", gen_type, 20, 2020, None, "C"))
    return net


@pytest.mark.parametrize("engine", ["native", pytest.param("pandapower", marks=needs_pp)])
def test_mesin_sinkron_meredam_ketidakseimbangan(engine):
    """Mesin sinkron punya impedansi urutan negatif rendah sehingga menyerap sebagian arus urutan negatif:
    VUF di busnya turun dibanding tanpa mesin, dan tegangan urutan positif bus PV tetap pada setpoint."""
    without = run_unbalanced(three_bus(), 2026, engine=engine)
    with_gen = run_unbalanced(three_bus("diesel"), 2026, engine=engine)
    assert without.status == with_gen.status == "ok"
    assert with_gen.buses["C"].vuf_pct < without.buses["C"].vuf_pct
    assert any(i.rule == "UB03" and i.id == "G2" for i in with_gen.issues)
    v1 = seq(phasors(with_gen.buses["C"]))[1]
    assert abs(abs(v1) - PowerFlowOptions().vm_setpoint) < 1e-6


def full_trafo_net(side: str = "lv", f_hz: float = 60.0, mag: bool = True, data: bool = True) -> Network:
    """Saluran 150 kV dengan C pada frekuensi f_hz, lalu trafo dengan rating belitan 154 kV, tap off-nominal, geser fasa
    kecil, dan (bila mag) magnetisasi. data=False: trafo yang sama tanpa data lengkap (perilaku lama)."""
    t = Trafo("T-1", "IBT B", "B", "C", 100.0, 12.0, 2020, vg="Dyn11")
    if data:
        t.kv_hv, t.tap_side, t.tap_pos, t.tap_neutral, t.tap_step, t.shift = 154.0, side, 2, 0, 1.25, 5.0
        if mag:
            t.pfe, t.i0 = 60.0, 0.5
    net = Network(
        buses=[Bus("A", "GI A", 150, "Slack", 2020), Bus("B", "GI B", 150, "PQ", 2020), Bus("C", "GI C", 20, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 120.0, None, 0.07, 0.4, 300.0, 2020, 2, c=10.0, r0=0.2, x0=1.2)],
        trafos=[t],
        gens=[Gen("G1", "Impor", "import", 300, 2020, None, "A", sk=2500.0)],
        loads=[Load("D1", "Beban B", "B", 30, 0.9), Load("D2", "Beban C", "C", 40, 0.9)],
    )
    net.f_hz = f_hz
    return net


def ub_diff(a, b) -> tuple:
    assert a.status == b.status == "ok" and set(a.buses) == set(b.buses)
    dv = max(abs(x - y) for k in a.buses for x, y in zip(a.buses[k].vm_pu, b.buses[k].vm_pu))
    da = max(abs((x - y + 180) % 360 - 180) for k in a.buses for x, y in zip(a.buses[k].va_deg, b.buses[k].va_deg))
    return dv, da


@needs_pp
@pytest.mark.parametrize("side", ["hv", "lv"])
def test_pandapower_memakai_data_trafo_dan_frekuensi_seperti_native(side):
    """Mesin tak seimbang pandapower memakai data trafo lengkap (rating, tap, magnetisasi, geser fasa) dan frekuensi
    model, sama dengan mesin native yang memakai kasus aliran daya seimbang."""
    nomag = full_trafo_net(side, mag=False)
    dv, da = ub_diff(run_unbalanced(nomag, 2026), run_unbalanced(nomag, 2026, engine="pandapower"))
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)
    # Magnetisasi: runpp_3ph hanya mendukung model trafo T (model pi ditolak), mesin native memakai model pi seperti
    # aliran daya seimbang. Selisih kedua model pada trafo ini sekitar 4e-6 pu dan 5e-4 derajat.
    full = full_trafo_net(side)
    pp_full = run_unbalanced(full, 2026, engine="pandapower")
    dv, da = ub_diff(run_unbalanced(full, 2026), pp_full)
    assert dv <= 2e-5 and da <= 2e-3, (dv, da)
    # data benar-benar sampai ke pandapower: tanpa data trafo, atau pada 50 Hz, hasilnya jelas berbeda
    dv, _ = ub_diff(pp_full, run_unbalanced(full_trafo_net(side, data=False), 2026, engine="pandapower"))
    assert dv > 1e-3
    dv, _ = ub_diff(pp_full, run_unbalanced(full_trafo_net(side, f_hz=50.0), 2026, engine="pandapower"))
    assert dv > 1e-4


def test_inverter_tidak_meredam():
    """Inverter menginjeksi arus seimbang: tanpa jalur urutan negatif, VUF tidak turun seperti mesin sinkron."""
    net = three_bus()
    net.gens.append(Gen("S1", "PLTS", "solar", 20, 2020, None, "C"))
    with_pv = run_unbalanced(net, 2026)
    with_sync = run_unbalanced(three_bus("diesel"), 2026)
    assert with_pv.status == "ok"
    assert with_pv.buses["C"].vuf_pct > with_sync.buses["C"].vuf_pct


# ---------------------------------------------------------------- tidak ada penyelesaian: batas runtuh tegangan
def test_tanpa_penyelesaian_melaporkan_batas():
    """stg 68 MW di ujung saluran panjang, 45 % pada fasa A pada beban 80 %: fasa A runtuh. Kontinuasi
    menunjukkan ketidakseimbangan hanya dapat dilayani sampai sekitar 83 % dari yang diminta."""
    net = init_model()
    d = load_of(net, "stg")
    d.pa, d.pb, d.pc = 45.0, 30.0, 25.0
    ub = run_unbalanced(net, 2026, opts(0.8))
    assert ub.status == "partial"
    ub04 = [i for i in ub.issues if i.rule == "UB04"]
    assert ub04 and ub04[0].sev == "alarm"
    assert "kontinuasi berhenti pada 8" in ub04[0].det  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)
    assert "fasa A bus" in ub04[0].det
    lam = next(e["lam"] for e in ub.islands if "lam" in e)
    assert 0.80 < lam < 0.90  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)
    # dengan ketidakseimbangan lebih ringan titik itu dapat dilayani
    d.pa, d.pb, d.pc = 38.0, 32.0, 30.0
    assert run_unbalanced(net, 2026, opts(0.8)).status == "ok"


def test_kontinuasi_langsung():
    net = init_model()
    o = opts(0.8)
    shares = {x.id: phase_shares(x, 0.5)[0] for x in net.loads}
    d = load_of(net, "stg")
    d.pa, d.pb, d.pc = 45.0, 30.0, 25.0
    shares[d.id] = phase_shares(d, 0.5)[0]
    plan = build_plan(net, 2026, o.pf)
    case = build_ub_case(_Ctx(net, o, shares), plan.islands[0])
    raw = solve_with_continuation(case)
    assert not raw.converged and 0.80 < raw.lam < 0.90  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)
    case.s_load = np.repeat(case.s_load.sum(axis=1, keepdims=True) / 3, 3, axis=1)
    ok = solve_with_continuation(case)
    assert ok.converged and ok.lam == 1.0 and not ok.continuation and ok.iterations <= 6


# ---------------------------------------------------------------- urutan nol: vector group dan pentanahan
@pytest.mark.parametrize(
    "vg, expected",
    [("YNyn", ("grounded", "grounded")), ("YNd", ("grounded", "delta")), ("Dyn", ("delta", "grounded")),
     ("Yy", ("open", "open")), ("Yyn", ("open", "grounded")), ("Dd", ("delta", "delta")), ("ZNyn", ("grounded", "grounded")),
     ("xyz", (None, None))],
)
def test_vector_group(vg, expected):
    assert winding_grounding(vg) == expected


def floating_net(vg: str) -> Network:
    return Network(
        buses=[Bus("A", "A", 150, "Slack", 2020), Bus("B", "B", 20, "PQ", 2020)],
        trafos=[Trafo("T1", "Trafo 1", "A", "B", 60, 12.0, 2020, vg=vg)],
        gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=2500.0)],
        loads=[Load("D1", "Beban B", "B", 20, 0.9, pa=50.0, pb=30.0, pc=20.0)],
    )


def test_urutan_nol_tanpa_pentanahan():
    """Beban 20 kV di belakang trafo YNd: tidak ada jalur urutan nol, beban dihitung bintang tak ditanahkan."""
    ub = run_unbalanced(floating_net("YNd"), 2026)
    assert ub.status == "ok"
    assert any(i.rule == "UB08" and i.id == "B" for i in ub.issues)
    v0 = seq(phasors(ub.buses["B"]))[0]
    assert abs(v0) < 1e-9
    assert ub.buses["B"].vuf_pct > 0.1


def test_pembebanan_trafo_ynd_memakai_arus_terbesar_kedua_sisi():
    """Trafo YNd: sisi YN membawa arus urutan nol ke tanah, sisi delta tidak, jadi arus fasa kedua sisi berbeda.
    Pembebanan fasa = arus terbesar dari kedua sisi / arus pengenal. Sisi 20 kV dihitung di sini dari bebannya."""
    net = floating_net("YNd")
    net.loads.append(Load("D0", "Beban A", "A", 80, 0.9, pa=70.0, pb=20.0, pc=10.0))
    ub = run_unbalanced(net, 2026)
    assert ub.status == "ok"
    br = ub.branches["trafo:T1"]
    lv = phasors(ub.buses["B"])
    d = net.loads[0]
    s = [3 * complex(d.mw, d.mw * math.tan(math.acos(d.pf))) * x / 100 / BASE for x in (d.pa, d.pb, d.pc)]
    # bus B mengambang pada urutan nol (di belakang delta): beban bintang tak ditanahkan, tanpa arus urutan nol
    i_load = np.array([np.conj(s[p] / lv[p]) for p in range(3)])
    i_lv = list(np.abs(i_load - i_load.mean()))
    i_hv = [br.i_ka[p] / (BASE / (math.sqrt(3) * 150)) for p in range(3)]
    for p in range(3):
        assert br.loading_pct[p] == pytest.approx(max(i_lv[p], i_hv[p]) * BASE / 60 * 100, rel=1e-6)
    assert any(i_lv[p] > i_hv[p] + 1e-4 for p in range(3)) and any(i_hv[p] > i_lv[p] + 1e-4 for p in range(3))


def test_urutan_nol_trafo_yn_ditanahkan():
    """Trafo Dyn: sisi 20 kV ditanahkan lewat belitan bintang, arus urutan nol beban mengalir ke tanah di sana."""
    ub = run_unbalanced(floating_net("Dyn"), 2026)
    assert ub.status == "ok"
    assert not any(i.rule == "UB08" for i in ub.issues)
    assert abs(seq(phasors(ub.buses["B"]))[0]) > 1e-4


# ---------------------------------------------------------------- pembagian fasa dan temuan
def test_pembagian_fasa():
    d = Load("D", "x", "B", 10, 0.9)
    assert phase_shares(d, 0.5) == ((1 / 3, 1 / 3, 1 / 3), None)
    d.pa, d.pb, d.pc = 50.0, 30.0, 20.0
    s, issue = phase_shares(d, 0.5)
    assert issue is None and s == pytest.approx((0.5, 0.3, 0.2))
    d.pa, d.pb, d.pc = 50.0, 30.0, 30.0
    s, issue = phase_shares(d, 0.5)
    assert issue.rule == "UB02" and sum(s) == pytest.approx(1.0)
    for bad in ((50.0, None, 50.0), (-10.0, 60.0, 50.0), (0.0, 0.0, 0.0)):
        d.pa, d.pb, d.pc = bad
        s, issue = phase_shares(d, 0.5)
        assert s is None and issue.rule == "UB01" and issue.sev == "alarm"


def test_pembagian_tidak_valid_memblokir():
    net = init_model()
    net.loads[0].pa, net.loads[0].pb, net.loads[0].pc = 60.0, None, 40.0
    ub = run_unbalanced(net, 2026)
    assert ub.status == "blocked" and ub.buses == {}
    assert any(i.rule == "UB01" for i in ub.issues)


def test_pembagian_dinormalkan():
    net = init_model()
    d = load_of(net, "smb")
    d.pa, d.pb, d.pc = 40.0, 40.0, 40.0
    ub = run_unbalanced(net, 2026)
    assert ub.status == "ok"
    assert any(i.rule == "UB02" and i.id == d.id for i in ub.issues)
    assert ub.buses["smb"].vuf_pct < 1e-3


def test_nilai_tipikal_dan_metadata():
    ub = run_unbalanced(init_model(), 2026)
    ub03 = [i for i in ub.issues if i.rule == "UB03"]
    assert ub03 and len(ub03) == len(ub.typical)
    assert ub.meta["model_hash"]
    assert ub.meta["engine"].startswith("NUSAGRID native")
    assert "Newton-Raphson" in ub.meta["method"]


def test_mesin_tidak_dikenal():
    with pytest.raises(ValueError):
        run_unbalanced(init_model(), 2026, engine="lain")


def test_pulau_satu_bus():
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020)],
        gens=[Gen("G1", "PLTD", "diesel", 30, 2020, None, "A")],
        loads=[Load("D1", "Beban A", "A", 10, 0.9, pa=50.0, pb=25.0, pc=25.0)],
    )
    for engine in ("native",) + (("pandapower",) if has_pandapower() else ()):
        ub = run_unbalanced(net, 2026, engine=engine)
        assert ub.status == "ok" and set(ub.buses) == {"A"}


def test_dua_bus_arus_dan_rugi():
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 30, None, 0.119, 0.397, 200, 2020)],
        gens=[Gen("G1", "Impor", "import", 200, 2020, None, "A", sk=3000.0)],
        loads=[Load("D1", "Beban B", "B", 60, 0.9, pa=50.0, pb=30.0, pc=20.0)],
    )
    ub = run_unbalanced(net, 2026)
    assert ub.status == "ok"
    br = ub.branches["line:L1"]
    assert br.i_ka[0] > br.i_ka[1] > br.i_ka[2]
    assert br.i_n_ka > 0 and br.loss_mw > 0
    assert ub.buses["B"].vuf_pct > 0.1


# ---------------------------------------------------------------- batasan pandapower (alasan workaround)
def _pp_two_bus(pv: bool):
    import pandapower as pp

    n = pp.create_empty_network(f_hz=50.0, sn_mva=100.0)
    a = pp.create_bus(n, 150)
    m = pp.create_bus(n, 150)
    b = pp.create_bus(n, 150)
    pp.create_ext_grid(n, a, vm_pu=1.01, s_sc_max_mva=3000, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1)
    for f, t in ((a, m), (m, b)):
        pp.create_line_from_parameters(
            n, f, t, 60, 0.119, 0.397, 0.0, 1.0, r0_ohm_per_km=0.357, x0_ohm_per_km=1.191, c0_nf_per_km=0.0
        )
    if pv:
        pp.create_gen(n, b, p_mw=20, vm_pu=1.01)
    return n, a, b


@needs_pp
def test_batasan_pandapower_beban_asimetris_di_bus_pv_diabaikan():
    import pandapower as pp

    from nusagrid.engine.pp_net import quiet

    n, _, b = _pp_two_bus(pv=True)
    pp.create_asymmetric_load(n, b, p_a_mw=15, p_b_mw=8, p_c_mw=5)
    with quiet():
        pp.runpp_3ph(n, max_iteration=30)
    vm = n.res_bus_3ph[["vm_a_pu", "vm_b_pu", "vm_c_pu"]].to_numpy(dtype=float)
    assert n.converged
    assert abs(vm - 1.01).max() < 1e-3  # beban 15/8/5 MW tidak terlihat


@needs_pp
def test_batasan_pandapower_sgen_biasa_diabaikan():
    import pandapower as pp

    from nusagrid.engine.pp_net import quiet

    n, _, b = _pp_two_bus(pv=False)
    pp.create_asymmetric_load(n, b, p_a_mw=10, p_b_mw=10, p_c_mw=10)
    with quiet():
        pp.runpp_3ph(n)
    v0 = float(n.res_bus_3ph.loc[b, "vm_a_pu"])
    pp.create_sgen(n, b, p_mw=30)
    with quiet():
        pp.runpp_3ph(n)
    assert abs(float(n.res_bus_3ph.loc[b, "vm_a_pu"]) - v0) < 1e-9


# ---------------------------------------------------------------- setpoint pembangkit dan nilai tipikal studi
def _ub_agree(net, o):
    nat = run_unbalanced(net, 2026, o, engine="native")
    ppr = run_unbalanced(net, 2026, o, engine="pandapower")
    assert nat.status == ppr.status == "ok"
    for bid, b in nat.buses.items():
        assert abs(b.vm_pu[0] - ppr.buses[bid].vm_pu[0]) < 1e-6, bid
        assert abs(b.va_deg[0] - ppr.buses[bid].va_deg[0]) < 1e-3, bid
    return nat, ppr


@needs_pp
def test_native_dan_pandapower_sama_dengan_vset_pembangkit():
    net = init_model()
    for g in net.gens:
        if g.id in ("G-01", "G-03", "G-02"):  # pembangkit di bus slack PNK dan bus PV SGK
            g.vset = 1.02  # 1,035 di SGK membuat runpp_3ph pandapower 3.5.6 "konvergen" ke solusi tak fisik
    nat, ppr = _ub_agree(net, opts())
    assert nat.buses["pnk"].vm_pu[0] == pytest.approx(1.02, abs=1e-9)
    assert ppr.buses["sgk"].vm_pu[0] == pytest.approx(1.02, abs=1e-6)


@needs_pp
def test_native_dan_pandapower_sama_dengan_vkr_tipikal_studi():
    from nusagrid.engine.typical import Typicals

    o = opts()
    o.typicals = Typicals(trafo_vkr=0.6)
    _ub_agree(init_model(), o)


@needs_pp
def test_pandapower_konvergen_ke_tegangan_tak_wajar_dilaporkan_gagal():
    # pandapower 3.5.6 runpp_3ph menandai konvergen pada vset 1,035 di SGK padahal SE1 sekitar 0 pu (mesin native
    # konvergen ke ~0,90 pu); hasil seperti itu tidak boleh tampil sebagai "ok".
    net = init_model()
    for g in net.gens:
        if g.id in ("G-01", "G-03", "G-02"):
            g.vset = 1.035
    res = run_unbalanced(net, 2026, opts(), engine="pandapower")
    ub04 = [i for i in res.issues if i.rule == "UB04"]
    assert res.status != "ok" and ub04
    assert "tidak wajar" in ub04[0].det
    assert "se1" not in res.buses and "se1" in res.unsolved_buses
    assert all(0.5 <= v <= 1.5 for b in res.buses.values() for v in b.vm_pu)


@needs_pp
def test_galat_pandapower_tak_seimbang_tidak_mentah_di_ub04(monkeypatch):
    import pandapower as pp

    def boom(*_a, **_k):
        raise RuntimeError("raw english failure xyz")

    monkeypatch.setattr(pp, "runpp_3ph", boom)
    res = run_unbalanced(init_model(), 2026, opts(), engine="pandapower")
    ub04 = [i for i in res.issues if i.rule == "UB04"]
    assert ub04
    for i in ub04:
        assert "raw english" not in i.msg and "raw english" not in i.det
    assert all("raw english" not in (isl.get("message") or "") for isl in res.islands)
    assert any("raw english" in " ".join(isl.get("log", [])) for isl in res.islands)


@needs_pp
@pytest.mark.parametrize("vg", ["Dyn11", "YNyn0"])
def test_urutan_nol_trafo_sama_dengan_pandapower_pada_beban_tak_seimbang(vg):
    # Kedua mesin memakai model T urutan nol yang sama: impedansi bocor dibagi HV/LV (si0_hv_partial) dan impedansi
    # magnetisasi urutan nol (mag0) ke tanah di titik tengah, dengan nilai tipikal yang sama dengan hubung singkat.
    net = full_trafo_net("hv", mag=False, data=False)
    net.trafos[0].vg = vg
    for d in net.loads:
        if d.bus == "C":
            d.pa, d.pb, d.pc = 50.0, 30.0, 20.0
    dv, da = ub_diff(run_unbalanced(net, 2026), run_unbalanced(net, 2026, engine="pandapower"))
    assert dv <= 1e-5 and da <= 1e-3, (dv, da)


@needs_pp
@pytest.mark.parametrize("shift", [5.0, 30.0, 150.0])
def test_geser_fasa_urutan_negatif_berlawanan(shift):
    # Trafo bergeser fasa memutar urutan positif sebesar -shift dan urutan negatif sebesar +shift (pandapower membalik
    # tanda geser untuk urutan negatif). Dengan beban tak seimbang kedua mesin harus sama; bila urutan negatif memakai
    # geser yang sama dengan urutan positif, selisihnya 3e-3 pu (geser 5°) sampai 2e-2 pu (30°).
    net = full_trafo_net("hv", mag=False, data=False)
    net.trafos[0].shift = shift
    for d in net.loads:
        if d.bus == "C":
            d.pa, d.pb, d.pc = 50.0, 30.0, 20.0
    dv, da = ub_diff(run_unbalanced(net, 2026), run_unbalanced(net, 2026, engine="pandapower"))
    assert dv <= 1e-5 and da <= 1e-3, (dv, da)

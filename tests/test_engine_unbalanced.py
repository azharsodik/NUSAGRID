"""Aliran daya tiga fasa tak seimbang (pandapower runpp_3ph).

Acuan utama: pada beban seimbang hasil fasa A harus sama dengan aliran daya seimbang mesin native. Pada beban
tak seimbang diuji neraca daya per fasa dan arah fisisnya (fasa yang lebih berat bertegangan lebih rendah).
Kelompok "batasan pandapower" mendokumentasikan perilaku runpp_3ph yang menjadi alasan pemakaian bus bantu
dan asymmetric_sgen; bila versi pandapower berikutnya memperbaikinya, tes itu akan gagal dan workaround dapat
ditinjau ulang.
"""
import math

import pytest

pytest.importorskip("pandapower")

import cmath  # noqa: E402

from nusagrid.core.model import Bus, Gen, Line, Load, Network  # noqa: E402
from nusagrid.core.sample import init_model  # noqa: E402
from nusagrid.engine.convert import build_plan  # noqa: E402
from nusagrid.engine.manager import run_power_flow  # noqa: E402
from nusagrid.engine.schema import PV, PowerFlowOptions  # noqa: E402
from nusagrid.engine.unbalanced import UnbalancedOptions, phase_shares, run_unbalanced  # noqa: E402


def opts(level: float) -> UnbalancedOptions:
    return UnbalancedOptions(pf=PowerFlowOptions(level=level))


def load_of(net: Network, bus: str) -> Load:
    return next(d for d in net.loads if d.bus == bus)


def pv_bus_with_load(net: Network, year: int, level: float) -> str:
    plan = build_plan(net, year, PowerFlowOptions(level=level))
    loaded = {d.bus for d in net.loads}
    for isl in plan.islands:
        for b, kind in isl.kinds.items():
            if kind == PV and b in loaded and b != isl.slack:
                return b
    pytest.skip("model contoh tidak punya bus PV berbeban")


# ---------------------------------------------------------------- beban seimbang = aliran daya seimbang
@pytest.mark.parametrize("year", [2026, 2030, 2035])
def test_seimbang_sama_dengan_mesin_native(year):
    net = init_model()
    before = net.to_dict()
    ub = run_unbalanced(net, year)
    ref = run_power_flow(net, year)
    assert net.to_dict() == before  # model tidak diubah
    assert ub.status == ref.status == "ok"
    assert set(ub.buses) == set(ref.buses)
    for bid, b in ub.buses.items():
        r = ref.buses[bid]
        assert abs(b.vm_pu[0] - r.vm_pu) < 1e-6, bid
        assert abs(b.va_deg[0] - r.va_deg) < 1e-3, bid
        # fasa B dan C sama besar, bergeser 120 derajat
        assert max(b.vm_pu) - min(b.vm_pu) < 1e-6
        assert abs(((b.va_deg[0] - b.va_deg[1]) % 360) - 120) < 1e-3
        assert b.vuf_pct < 1e-3


def test_jumlah_beban_per_fasa_seimbang():
    net = init_model()
    ub = run_unbalanced(net, 2026)
    ref = run_power_flow(net, 2026)
    total = sum(ub.load_mw.values())
    assert math.isclose(total, sum(b.p_load_mw for b in ref.buses.values()), rel_tol=1e-9)
    assert max(ub.load_mw.values()) - min(ub.load_mw.values()) < 1e-9


# ---------------------------------------------------------------- beban tak seimbang
def test_tak_seimbang_konvergen_dan_fisis():
    net = init_model()
    d = load_of(net, "smb")
    d.pa, d.pb, d.pc = 40.0, 32.0, 28.0
    ub = run_unbalanced(net, 2026, opts(0.8))
    assert ub.status == "ok"
    b = ub.buses["smb"]
    assert b.vuf_pct > 0.5
    # fasa A paling berat: tegangannya paling rendah, fasa C paling ringan: paling tinggi
    assert b.vm_pu[0] < b.vm_pu[1] < b.vm_pu[2]
    # neraca beban per fasa mengikuti pembagian
    bal = run_unbalanced(init_model(), 2026, opts(0.8))
    total = sum(bal.load_mw.values())
    assert math.isclose(sum(ub.load_mw.values()), total, rel_tol=1e-9)
    assert ub.load_mw["a"] > ub.load_mw["b"] > ub.load_mw["c"]
    # arus netral saluran yang terhubung ke bus itu tidak nol
    lines = [br for br in ub.branches.values() if br.kind == "line" and "smb" in (br.a, br.b)]
    assert lines and any(br.i_n_ka and br.i_n_ka > 1e-4 for br in lines)
    if b.vuf_pct > 2.0:
        assert any(i.rule == "UB05" and i.id == "smb" for i in ub.issues)


def test_tak_seimbang_di_bus_pv():
    """Beban tak seimbang pada bus generator (PV) dipasang lewat bus bantu, jadi tetap terhitung."""
    net = init_model()
    bid = pv_bus_with_load(net, 2026, 1.0)
    d = load_of(net, bid)
    d.pa, d.pb, d.pc = 45.0, 30.0, 25.0
    ub = run_unbalanced(net, 2026)
    assert ub.status == "ok"
    assert ub.buses[bid].vuf_pct > 0.1  # pandapower tanpa bus bantu mengabaikan beban ini: VUF 0


def three_bus(gen_type=None) -> Network:
    """Impor di A, saluran 2 x 60 km, beban tak seimbang 15/8/5 MW di C; pembangkit 20 MW di C bila diminta."""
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


def test_mesin_sinkron_meredam_ketidakseimbangan():
    """Mesin sinkron punya impedansi urutan negatif rendah sehingga menyerap sebagian arus urutan negatif:
    VUF di busnya harus turun dibanding tanpa mesin. Tanpa jalur X2 (lihat X2_SHUNT) pandapower memberi
    kebalikannya (2,98 % dengan mesin, 2,61 % tanpa mesin)."""
    without = run_unbalanced(three_bus(), 2026)
    with_gen = run_unbalanced(three_bus("diesel"), 2026)
    assert without.status == with_gen.status == "ok"
    assert with_gen.buses["C"].vuf_pct < without.buses["C"].vuf_pct
    assert any(i.rule == "UB03" and i.id == "G2" for i in with_gen.issues)  # X"d dan trafo step-up tipikal
    # tegangan urutan positif bus PV tetap pada setpoint
    v = with_gen.buses["C"]
    a = 1j * 2 * math.pi / 3
    ph = [vm * cmath.exp(1j * math.radians(va)) for vm, va in zip(v.vm_pu, v.va_deg)]
    v1 = abs(ph[0] + cmath.exp(a) * ph[1] + cmath.exp(2 * a) * ph[2]) / 3
    assert abs(v1 - PowerFlowOptions().vm_setpoint) < 1e-6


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
    d = net.loads[0]
    d.pa, d.pb, d.pc = 60.0, None, 40.0
    ub = run_unbalanced(net, 2026)
    assert ub.status == "blocked"
    assert ub.buses == {}
    assert any(i.rule == "UB01" for i in ub.issues)


def test_pembagian_dinormalkan():
    net = init_model()
    d = load_of(net, "smb")
    d.pa, d.pb, d.pc = 40.0, 40.0, 40.0  # 120 %: dinormalkan menjadi seimbang
    ub = run_unbalanced(net, 2026, opts(0.8))
    assert ub.status == "ok"
    assert any(i.rule == "UB02" and i.id == d.id for i in ub.issues)
    assert ub.buses["smb"].vuf_pct < 1e-3


def test_nilai_tipikal_dilaporkan():
    ub = run_unbalanced(init_model(), 2026)
    ub03 = [i for i in ub.issues if i.rule == "UB03"]
    assert ub03 and len(ub03) == len(ub.typical)
    assert ub.meta["model_hash"] and "runpp_3ph" in ub.meta["engine"] + ub.meta.get("method", "")


def test_pulau_satu_bus():
    net = Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020)],
        gens=[Gen("G1", "PLTD", "diesel", 30, 2020, None, "A")],
        loads=[Load("D1", "Beban A", "A", 10, 0.9, pa=50.0, pb=25.0, pc=25.0)],
    )
    ub = run_unbalanced(net, 2026)
    assert ub.status == "ok"
    assert set(ub.buses) == {"A"}


def test_dua_bus_neraca_daya():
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
    assert br.i_n_ka > 0
    assert br.loss_mw > 0
    assert ub.buses["B"].vuf_pct > 0.1


# ---------------------------------------------------------------- keterbatasan yang dilaporkan
def test_divergen_dilaporkan_tanpa_galat():
    """runpp_3ph pandapower 3.5.6 divergen pada model contoh 100 % dengan beban sgg tak seimbang (titik operasi
    tertekan: tegangan stg sekitar 0,90 pu). Mesin harus melaporkan UB04, bukan melempar galat."""
    net = init_model()
    d = load_of(net, "sgg")
    d.pa, d.pb, d.pc = 45.0, 30.0, 25.0
    ub = run_unbalanced(net, 2026, opts(1.0))
    if ub.status == "ok":
        pytest.skip("pandapower versi ini sudah konvergen pada titik ini; tinjau ulang catatan keterbatasan")
    assert ub.status == "partial"
    assert any(i.rule == "UB04" and i.sev == "alarm" for i in ub.issues)
    assert ub.unsolved_buses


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


def test_batasan_pandapower_beban_asimetris_di_bus_pv_diabaikan():
    import pandapower as pp

    from nusagrid.engine.pp_net import quiet

    n, _, b = _pp_two_bus(pv=True)
    pp.create_asymmetric_load(n, b, p_a_mw=15, p_b_mw=8, p_c_mw=5)
    with quiet():
        pp.runpp_3ph(n, max_iteration=30)
    vm = n.res_bus_3ph[["vm_a_pu", "vm_b_pu", "vm_c_pu"]].to_numpy(dtype=float)
    assert n.converged
    assert abs(vm - 1.01).max() < 1e-3  # beban 15/8/5 MW tidak terlihat: semua bus tetap pada setpoint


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
    assert abs(float(n.res_bus_3ph.loc[b, "vm_a_pu"]) - v0) < 1e-9  # sgen 30 MW tidak berpengaruh

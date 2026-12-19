"""Reduksi topologi (tahap 4): saklar dan trafo tiga belitan menjadi model hitung tanpa keduanya."""
import math

import pytest

from nusagrid.core.model import Bus, Cap, Gen, Line, Load, Network, Switch, Trafo, Trafo3
from nusagrid.core.topology import Reduced, reduce, trafo3_windings
from nusagrid.core.validate import components
from nusagrid.engine import pp_net

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")

YEAR = 2026


def _bus(ident, kv=150, tp="PQ", cod=2020):
    return Bus(ident, f"Bus {ident}", kv, tp, cod)


def _line(ident, a, b, cod=2020):
    return Line(ident, a, b, 150, 10, None, 0.1, 0.4, 200, cod)


def _t3(ident="T3-01", hv="H", mv="M", lv="L", **kw):
    args = dict(mva_hv=100, mva_mv=100, mva_lv=50, vk_hm=12, vk_hl=20, vk_ml=8, cod=2020)
    args.update(kw)
    return Trafo3(ident, f"Trafo3 {ident}", hv, mv, lv, **args)


def _island_of(groups, bus_id):
    return next(g for g in groups if bus_id in g)


def test_reduce_tanpa_topologi_identitas():
    net = Network(
        buses=[_bus("A", tp="Slack"), _bus("B")],
        lines=[_line("L-01", "A", "B")],
        loads=[Load("D-01", "Beban", "B", 10, 0.9)],
    )
    before = net.to_dict()
    r = reduce(net, YEAR)
    assert isinstance(r, Reduced)
    assert r.net is net
    assert r.alias == {} and r.members == {} and r.stars == set() and r.windings == {} and r.opened == []
    assert net.to_dict() == before


def test_gabung_bus():
    net = Network(
        buses=[_bus("A"), _bus("B", tp="PV"), _bus("C", tp="Slack"), _bus("E", 20)],
        lines=[_line("L-01", "A", "C"), _line("L-02", "B", "C"), _line("L-03", "A", "B")],
        trafos=[Trafo("T-01", "Trafo", "B", "E", 60, 10, 2020, oltc=True, ctrl_bus="B")],
        gens=[Gen("G-01", "PLTU", "coal", 50, 2020, None, "B")],
        loads=[Load("D-01", "Beban", "B", 10, 0.9)],
        caps=[Cap("K-01", "Kapasitor", "B", 5, 2020)],
        switches=[Switch("S-01", "Kopel A–B", "A", "B", "bb", True, 2020)],
    )
    before = net.to_dict()
    r = reduce(net, YEAR)
    m = r.net
    assert r.alias == {"B": "A"}
    assert r.members == {"A": ["A", "B"]}
    # bus anggota keluar dari model hitung; wakil mengambil tipe terkuat (PV > PQ)
    assert [b.id for b in m.buses] == ["A", "C", "E"]
    assert m.bus("A").tp == "PV"
    assert m.gens[0].bus == "A" and m.loads[0].bus == "A" and m.caps[0].bus == "A"
    # ujung cabang dipindah ke wakil; L-03 (A–B) menjadi loop diri dan dikeluarkan
    assert [(l.id, l.a, l.b) for l in m.lines] == [("L-01", "A", "C"), ("L-02", "A", "C")]
    assert (m.trafos[0].a, m.trafos[0].b, m.trafos[0].ctrl_bus) == ("A", "E", "A")
    assert m.switches == [] and m.trafo3s == []
    assert r.opened == []
    # model asli tidak diubah
    assert net.to_dict() == before
    assert net.bus("A").tp == "PQ" and net.loads[0].bus == "B"


def test_gabung_bus_wakil_urutan_model_dan_slack():
    # tiga bus berantai lewat dua saklar; wakil adalah bus pertama dalam urutan model, tipe terkuat Slack
    net = Network(
        buses=[_bus("A", tp="PV"), _bus("B"), _bus("C", tp="Slack")],
        switches=[
            Switch("S-01", "S1", "C", "B", "bb", True, 2020),
            Switch("S-02", "S2", "B", "A", "bb", True, 2020),
        ],
    )
    r = reduce(net, YEAR)
    assert r.alias == {"B": "A", "C": "A"} and r.members == {"A": ["A", "B", "C"]}
    assert [(b.id, b.tp) for b in r.net.buses] == [("A", "Slack")]


def test_saklar_bb_terbuka_belum_cod_atau_diri_tidak_menggabung():
    net = Network(
        buses=[_bus("A", tp="Slack"), _bus("B"), _bus("C"), _bus("D", cod=2030)],
        lines=[_line("L-01", "A", "B")],
        switches=[
            Switch("S-01", "terbuka", "A", "B", "bb", False, 2020),
            Switch("S-02", "belum COD", "B", "C", "bb", True, 2030),
            Switch("S-03", "diri sendiri", "C", "C", "bb", True, 2020),  # kasus merosot: diabaikan
            Switch("S-04", "bus belum COD", "C", "D", "bb", True, 2020),
        ],
    )
    r = reduce(net, YEAR)
    assert r.alias == {} and r.members == {}
    assert [b.id for b in r.net.buses] == ["A", "B", "C", "D"]
    assert [(l.a, l.b) for l in r.net.lines] == [("A", "B")]
    assert r.net.switches == []


def test_saklar_bc_terbuka_keluarkan_cabang():
    net = Network(
        buses=[_bus("A", tp="Slack"), _bus("B"), _bus("E", 20)],
        lines=[_line("L-01", "A", "B"), _line("L-02", "A", "B"), _line("L-03", "A", "B", cod=2030)],
        trafos=[Trafo("T-01", "Trafo", "B", "E", 60, 10, 2020), Trafo("T-02", "Trafo", "B", "E", 60, 10, 2020)],
        switches=[
            Switch("S-01", "PMT L-01", "B", "L-01", "bc", False, 2020),
            Switch("S-02", "PMT L-02", "A", "L-02", "bc", True, 2020),  # tertutup: tidak berpengaruh
            Switch("S-03", "PMT T-01", "E", "T-01", "bc", False, 2020),
            Switch("S-04", "PMT T-02", "B", "T-02", "bc", False, 2030),  # belum COD: tidak berpengaruh
            Switch("S-05", "PMT L-03", "A", "L-03", "bc", False, 2020),  # cabang rencana: keluar, tidak dicatat
        ],
    )
    r = reduce(net, YEAR)
    assert [l.id for l in r.net.lines] == ["L-02"]
    assert [t.id for t in r.net.trafos] == ["T-02"]
    assert r.opened == [("line", "L-01"), ("trafo", "T-01")]
    assert r.alias == {} and r.net.switches == []
    assert len(net.lines) == 3 and len(net.trafos) == 2
    # components memakai aturan yang sama: T-02 (saklarnya belum COD) tetap menghubungkan B–E
    assert components(net, YEAR) == components(r.net, YEAR) == [["A", "B", "E"]]
    net.switches[3].cod = 2020  # kini T-01 dan T-02 sama-sama terbuka: E terpisah
    r = reduce(net, YEAR)
    assert r.opened == [("line", "L-01"), ("trafo", "T-01"), ("trafo", "T-02")]
    assert components(net, YEAR) == components(r.net, YEAR) == [["A", "B"], ["E"]]


def test_trafo3_dipecah():
    t = _t3(vkr_hm=0.3, vkr_hl=0.5, vkr_ml=0.2, shift_mv=30.0, shift_lv=150.0,
            tap_pos=2.0, tap_neutral=0.0, tap_min=-8.0, tap_max=8.0, tap_step=1.25)
    net = Network(buses=[_bus("H", 150, "Slack"), _bus("M", 70), _bus("L", 20)], trafo3s=[t])
    r = reduce(net, YEAR)
    m = r.net
    assert r.stars == {"T3-01*"}
    star = m.bus("T3-01*")
    assert star is not None and star.kv == 150 and star.tp == "PQ"
    assert [b.id for b in m.buses] == ["H", "M", "L", "T3-01*"]
    hv, mv, lv = m.trafos
    assert [w.id for w in m.trafos] == ["T3-01:hv", "T3-01:mv", "T3-01:lv"]
    assert r.windings == {"T3-01:hv": ("T3-01", "hv"), "T3-01:mv": ("T3-01", "mv"), "T3-01:lv": ("T3-01", "lv")}
    assert (hv.a, hv.b, mv.a, mv.b, lv.a, lv.b) == ("H", "T3-01*", "T3-01*", "M", "T3-01*", "L")
    assert (hv.kv_hv, hv.kv_lv, mv.kv_hv, mv.kv_lv, lv.kv_hv, lv.kv_lv) == (150, 150, 150, 70, 150, 20)
    assert (hv.mva, mv.mva, lv.mva) == (100, 100, 50)
    assert (hv.shift or 0.0, mv.shift, lv.shift) == (0.0, 30.0, 150.0)
    # tap hanya di belitan HV
    assert (hv.tap_side, hv.tap_pos, hv.tap_neutral, hv.tap_min, hv.tap_max, hv.tap_step) == ("hv", 2.0, 0.0, -8.0, 8.0, 1.25)
    for w in (mv, lv):
        assert w.tap_side is None and w.tap_pos is None and w.tap_step is None
    # vk belitan: delta dirujuk ke MVA HV, lalu bintang (rumus pandapower)
    vk_d = (12.0, 100 * 8 / 50, 100 * 20 / 50)  # hm, ml, hl
    vkr_d = (0.3, 100 * 0.2 / 50, 100 * 0.5 / 50)
    vki_d = [math.sqrt(a * a - b * b) for a, b in zip(vk_d, vkr_d)]

    def star_of(z):
        return (0.5 * (z[0] + z[2] - z[1]), 0.5 * (z[1] + z[0] - z[2]), 0.5 * 0.5 * (z[2] + z[1] - z[0]))

    vkr_w, vki_w = star_of(vkr_d), star_of(vki_d)
    for w, r_, i_ in zip((hv, mv, lv), vkr_w, vki_w):
        assert w.vkr == pytest.approx(r_, abs=1e-12)
        assert w.vk == pytest.approx(math.copysign(math.hypot(r_, i_), i_), abs=1e-12)
    assert mv.vk < 0  # data ini memberi reaktansi belitan MV negatif, seperti pandapower
    assert m.trafo3s == [] and net.trafo3s == [t]
    assert trafo3_windings(t, net.bus_map()) == (hv, mv, lv)


def test_trafo3_vkr_kosong_belitan_tanpa_vkr():
    t = _t3()
    hv, mv, lv = trafo3_windings(t, Network(buses=[_bus("H"), _bus("M", 70), _bus("L", 20)]).bus_map())
    assert (hv.vkr, mv.vkr, lv.vkr) == (None, None, None)
    assert (hv.vk, mv.vk, lv.vk) == pytest.approx((18.0, -6.0, 11.0))


def test_trafo3_bus_belum_cod():
    net = Network(
        buses=[_bus("H", 150, "Slack"), _bus("M", 70), _bus("L", 20, cod=2030)],
        trafo3s=[_t3()],
    )
    r = reduce(net, YEAR)
    assert r.stars == set() and r.windings == {} and r.net.trafos == [] and r.net.trafo3s == []
    assert [b.id for b in r.net.buses] == ["H", "M", "L"]
    groups = components(net, YEAR)
    assert _island_of(groups, "H") == ["H"] and _island_of(groups, "M") == ["M"]
    # setelah bus LV beroperasi, trafo dipecah
    r2 = reduce(net, 2030)
    assert r2.stars == {"T3-01*"} and len(r2.net.trafos) == 3


def test_trafo3_belum_cod_atau_bus_berulang_tidak_dipecah():
    net = Network(
        buses=[_bus("H", 150, "Slack"), _bus("M", 70), _bus("L", 20)],
        trafo3s=[_t3("T3-01", cod=2030), _t3("T3-02", "H", "M", "M")],  # T3-02 merosot: bus berulang
    )
    r = reduce(net, YEAR)
    assert r.stars == set() and r.windings == {} and r.net.trafos == [] and r.net.trafo3s == []


def test_trafo3_pada_bus_tergabung():
    net = Network(
        buses=[_bus("H", 150, "Slack"), _bus("H2", 150), _bus("M", 70), _bus("L", 20)],
        trafo3s=[_t3("T3-01", "H2", "M", "L")],
        switches=[Switch("S-01", "Kopel", "H", "H2", "bb", True, 2020)],
    )
    r = reduce(net, YEAR)
    assert r.alias == {"H2": "H"}
    assert r.net.trafos[0].a == "H"


# Kasus setara pandapower: pasangan vk/vkr berbeda (dasar), MVA belitan berbeda, geser fasa LV, tap HV.
BASE = dict(mva_hv=100, mva_mv=100, mva_lv=100, vk_hm=10, vk_hl=12, vk_ml=6, vkr_hm=0.3, vkr_hl=0.4, vkr_ml=0.25)
CASES = {
    "vk_vkr_per_pasangan": {},
    "mva_belitan_berbeda": dict(mva_mv=60, mva_lv=40),
    "shift_lv_150": dict(shift_lv=150.0, shift_mv=30.0),
    "tap_hv": dict(tap_pos=2.0, tap_neutral=0.0, tap_min=-8.0, tap_max=8.0, tap_step=1.25),
}


def _run(pn):
    import pandapower as pp

    with pp_net.quiet():
        pp.runpp(pn, trafo_model="pi", calculate_voltage_angles=True, tolerance_mva=1e-10, init="dc", numba=False)
    return pn


def _pp_trafo3w(net, t):
    """Jaringan pandapower dengan trafo3w asli."""
    import pandapower as pp

    pn = pp.create_empty_network(f_hz=net.f_hz, sn_mva=100.0)
    ix = {b.id: pp.create_bus(pn, vn_kv=b.kv) for b in net.buses}
    pp.create_ext_grid(pn, ix["H"], vm_pu=1.0, va_degree=0.0)
    tap = {}
    if t.tap_step is not None:
        tap = dict(tap_side="hv", tap_pos=t.tap_pos, tap_neutral=t.tap_neutral, tap_min=t.tap_min,
                   tap_max=t.tap_max, tap_step_percent=t.tap_step, tap_changer_type="Ratio")
    pp.create_transformer3w_from_parameters(
        pn, ix[t.hv], ix[t.mv], ix[t.lv], vn_hv_kv=150.0, vn_mv_kv=70.0, vn_lv_kv=20.0,
        sn_hv_mva=t.mva_hv, sn_mv_mva=t.mva_mv, sn_lv_mva=t.mva_lv,
        vk_hv_percent=t.vk_hm, vk_mv_percent=t.vk_ml, vk_lv_percent=t.vk_hl,
        vkr_hv_percent=t.vkr_hm, vkr_mv_percent=t.vkr_ml, vkr_lv_percent=t.vkr_hl,
        pfe_kw=0.0, i0_percent=0.0, shift_mv_degree=t.shift_mv or 0.0, shift_lv_degree=t.shift_lv or 0.0,
        tap_at_star_point=False, **tap,
    )
    for d in net.loads:
        pp.create_load(pn, ix[d.bus], p_mw=d.mw, q_mvar=d.q)
    return _run(pn), ix


def _pp_windings(net, t):
    """Jaringan pandapower dengan tiga trafo dua belitan hasil `trafo3_windings`, dibuat lewat `pp_pf.trafo_args`."""
    import pandapower as pp

    from nusagrid.engine.pp_pf import trafo_args
    from nusagrid.engine.typical import Typicals

    pn = pp.create_empty_network(f_hz=net.f_hz, sn_mva=100.0)
    bm = net.bus_map()
    star = Bus(f"{t.id}*", "bintang", bm[t.hv].kv, "PQ", t.cod)
    ws = trafo3_windings(t, bm)
    bm[star.id] = star
    ix = {b.id: pp.create_bus(pn, vn_kv=b.kv) for b in bm.values()}
    pp.create_ext_grid(pn, ix["H"], vm_pu=1.0, va_degree=0.0)
    for w in ws:
        a = trafo_args(w, bm, Typicals())
        pp.create_transformer_from_parameters(
            pn, ix[a["hv"]], ix[a["lv"]], sn_mva=a["sn_mva"], vn_hv_kv=a["vn_hv_kv"], vn_lv_kv=a["vn_lv_kv"],
            vkr_percent=a["vkr_percent"], vk_percent=a["vk_percent"], pfe_kw=a["pfe_kw"], i0_percent=a["i0_percent"],
            shift_degree=a["shift_degree"], **a["tap"],
        )
    for d in net.loads:
        pp.create_load(pn, ix[d.bus], p_mw=d.mw, q_mvar=d.q)
    return _run(pn), ix


@needs_pp
@pytest.mark.parametrize("case", list(CASES))
def test_trafo3_setara_pandapower(case):
    t = _t3(**{**BASE, **CASES[case]})
    net = Network(
        buses=[_bus("H", 150, "Slack"), _bus("M", 70), _bus("L", 20)],
        loads=[Load("D-01", "Beban MV", "M", 30, None, q=10), Load("D-02", "Beban LV", "L", 15, None, q=5)],
        trafo3s=[t],
    )
    ref, ix_ref = _pp_trafo3w(net, t)
    got, ix_got = _pp_windings(net, t)
    assert ref.converged and got.converged
    for b in ("H", "M", "L"):
        v_ref, a_ref = ref.res_bus.vm_pu[ix_ref[b]], ref.res_bus.va_degree[ix_ref[b]]
        v_got, a_got = got.res_bus.vm_pu[ix_got[b]], got.res_bus.va_degree[ix_got[b]]
        assert abs(v_got - v_ref) <= 1e-6, (b, v_got, v_ref)
        assert abs(a_got - a_ref) <= 1e-4, (b, a_got, a_ref)
    # kasus benar-benar membebani trafo (bukan tegangan datar)
    assert ref.res_bus.vm_pu[ix_ref["L"]] < 0.99

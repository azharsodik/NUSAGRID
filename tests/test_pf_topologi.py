"""Aliran daya dengan topologi (tahap 4): saklar bus-bus dan bus-cabang serta trafo tiga belitan, dibandingkan dengan
pandapower langsung (`trafo3w` dan `switch` asli), dan model lama tanpa topologi yang hasilnya tetap sama."""
import hashlib
from pathlib import Path

import pytest

from nusagrid.core.document import Document
from nusagrid.core.import_mpc import import_matpower
from nusagrid.core.model import Bus, Gen, Line, Load, Network, Switch, Trafo3
from nusagrid.core.validate import topology_issues, validate
from nusagrid.engine import PowerFlowOptions, build_plan, pp_net, run_power_flow

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")

YEAR = 2026
ENGINES = ["native", pytest.param("pandapower", marks=needs_pp)]
OPT = PowerFlowOptions(enforce_q_limits=False)


def _bus(ident, kv=150, tp="PQ", cod=2020):
    return Bus(ident, f"Bus {ident}", kv, tp, cod)


def _line(ident, a, b, kv=150, length=20.0, cod=2020):
    return Line(ident, a, b, kv, length, None, 0.1, 0.4, 300, cod)


def _grid(bus, ident="G-01", mw=500.0, **kw):
    return Gen(ident, f"Impor {ident}", "import", mw, 2020, None, bus, vset=kw.pop("vset", 1.0), **kw)


def _t3(ident="T3-01", hv="H", mv="M", lv="L", **kw):
    args = dict(mva_hv=100, mva_mv=100, mva_lv=50, vk_hm=12, vk_hl=20, vk_ml=8, cod=2020)
    args.update(kw)
    return Trafo3(ident, f"Trafo3 {ident}", hv, mv, lv, **args)


def _vdiff(res, ref, ix, buses):
    dv = max(abs(res.buses[b].vm_pu - ref.res_bus.vm_pu[ix[b]]) for b in buses)
    da = max(abs(res.buses[b].va_deg - ref.res_bus.va_degree[ix[b]]) for b in buses)
    return dv, da


def _runpp(pn):
    """runpp acuan. Start DC: dengan geser fasa belitan 150° start datar pandapower dapat konvergen ke solusi lain."""
    import pandapower as pp

    with pp_net.quiet():
        pp.runpp(pn, algorithm="nr", trafo_model="pi", calculate_voltage_angles=True, init="dc", numba=False,
                 tolerance_mva=1e-10, max_iteration=50)
    return pn


def _pp_base(net):
    """Jaringan pandapower langsung: bus, saluran, beban, dan jaringan luar di bus Slack (setpoint pembangkitnya)."""
    import pandapower as pp

    pn = pp.create_empty_network(f_hz=50.0, sn_mva=100.0)
    ix = {b.id: pp.create_bus(pn, vn_kv=b.kv, name=b.id) for b in net.buses}
    slack = next(b for b in net.buses if b.tp == "Slack")
    vset = next(g.vset for g in net.gens if g.bus == slack.id)
    pp.create_ext_grid(pn, ix[slack.id], vm_pu=vset, va_degree=0.0)
    for l in net.lines:
        pp.create_line_from_parameters(pn, ix[l.a], ix[l.b], l.len, l.r, l.x, 0.0, 1.0)
    gf = net.growth_factor(YEAR)
    for d in net.loads:
        pp.create_load(pn, ix[d.bus], p_mw=d.mw * gf, q_mvar=d.q * gf)
    return pn, ix


# ---------------------------------------------------------------- model tanpa topologi: hasil identik tahap 3

def _digest(res) -> str:
    """Sidik angka hasil, temuan (tanpa PF16 yang teksnya bergantung pada pandapower terpasang), asumsi, pulau, dan
    cek silang. Nilai acuan dihitung pada commit ef282c8 (sebelum aliran daya memakai reduksi topologi)."""
    rows = []
    for k in sorted(res.buses):
        b = res.buses[k]
        rows.append((k, b.name, b.kind, round(b.vm_pu, 9), round(b.va_deg, 7), round(b.p_gen_mw, 6), round(b.q_gen_mvar, 6)))
    for k in sorted(res.branches):
        r = res.branches[k]
        rows.append((k, round(r.p_from_mw, 6), round(r.q_from_mvar, 6), round(r.p_to_mw, 6), round(r.q_to_mvar, 6), r.tap_pos))
    rows.append(sorted((i.sev, i.rule, i.k, i.id, i.msg, i.det) for i in res.issues if i.rule != "PF16"))
    # sejak mesin native menjalankan batas Q, satu frasa asumsinya berubah; dipetakan kembali agar acuan lama tetap
    # membuktikan angkanya sama (batas Q tidak mengikat pada model-model ini)
    notes = list(res.meta["assumptions"])
    if res.meta["engine"] == "native":
        notes = [a.replace("batas daya reaktif diberlakukan", "batas daya reaktif tidak dijalankan mesin native") for a in notes]
    rows.append(notes)
    rows.append([(i.index, list(i.bus_ids), i.status) for i in res.islands])
    rows.append(res.meta["model_hash"])
    cc = res.meta["crosscheck"]
    rows.append(None if cc is None else (cc["ok"], cc["bus"]))
    return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()[:16]


DIGEST = {
    ("contoh", "native"): "6f631187a50fbf44",
    ("contoh", "pandapower"): "34541a14fb2c0428",
    ("ieee14", "native"): "a528fe905ccdbdef",
    ("ieee14", "pandapower"): "5ed7ab5462056118",
}


def _model(name):
    if name == "contoh":
        return Document().net
    res = import_matpower(str(Path(__file__).parent / "data" / "matpower" / "case14.m"))
    assert res.ok
    # acuan DIGEST dihitung sebelum impor mengisi biaya pembangkit; biaya hanya mengubah model_hash, bukan aliran daya
    for g in res.net.gens:
        g.c0 = g.c1 = g.c2 = None
    return res.net


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", ["contoh", "ieee14"])
def test_tanpa_topologi_hasil_sama(name, engine):
    net = _model(name)
    assert build_plan(net, YEAR).topo.net is net
    res = run_power_flow(net, YEAR, PowerFlowOptions(), engine=engine)
    assert res.status == "ok"
    if engine == "pandapower":
        assert res.meta["crosscheck"]["ok"] is True
    assert _digest(res) == DIGEST[(name, engine)]


# ---------------------------------------------------------------- trafo tiga belitan

# vk/vkr per pasangan berbeda (semua belitan positif); data umum 12/20/8 % pada 100/100/50 MVA (belitan MV negatif);
# geser fasa dan tap HV.
T3_CASES = {
    "positif": dict(mva_hv=100, mva_mv=100, mva_lv=100, vk_hm=10, vk_hl=12, vk_ml=6, vkr_hm=0.3, vkr_hl=0.4, vkr_ml=0.25),
    "mv_negatif_12_20_8": dict(vkr_hm=0.3, vkr_hl=0.5, vkr_ml=0.2),
    "geser_dan_tap": dict(vkr_hm=0.3, vkr_hl=0.5, vkr_ml=0.2, shift_mv=30.0, shift_lv=150.0,
                          tap_pos=2.0, tap_neutral=0.0, tap_min=-8.0, tap_max=8.0, tap_step=1.25),
}


def _net_t3(**kw):
    return Network(
        buses=[_bus("A", 150, "Slack"), _bus("H", 150), _bus("M", 70), _bus("L", 20)],
        lines=[_line("L-01", "A", "H")],
        gens=[_grid("A")],
        loads=[Load("D-01", "Beban MV", "M", 40.0, None, q=15.0), Load("D-02", "Beban LV", "L", 18.0, None, q=6.0)],
        trafo3s=[_t3(**kw)],
        growth={YEAR: 1.0},
    )


def _pp_trafo3w(net):
    import pandapower as pp

    pn, ix = _pp_base(net)
    t = net.trafo3s[0]
    bm = net.bus_map()
    tap = {}
    if t.tap_step is not None:
        tap = dict(tap_side="hv", tap_pos=t.tap_pos, tap_neutral=t.tap_neutral, tap_min=t.tap_min,
                   tap_max=t.tap_max, tap_step_percent=t.tap_step, tap_changer_type="Ratio")
    pp.create_transformer3w_from_parameters(
        pn, ix[t.hv], ix[t.mv], ix[t.lv], vn_hv_kv=bm[t.hv].kv, vn_mv_kv=bm[t.mv].kv, vn_lv_kv=bm[t.lv].kv,
        sn_hv_mva=t.mva_hv, sn_mv_mva=t.mva_mv, sn_lv_mva=t.mva_lv,
        vk_hv_percent=t.vk_hm, vk_mv_percent=t.vk_ml, vk_lv_percent=t.vk_hl,
        vkr_hv_percent=t.vkr_hm, vkr_mv_percent=t.vkr_ml, vkr_lv_percent=t.vkr_hl,
        pfe_kw=0.0, i0_percent=0.0, shift_mv_degree=t.shift_mv or 0.0, shift_lv_degree=t.shift_lv or 0.0,
        tap_at_star_point=False, **tap,
    )
    return _runpp(pn), ix


@needs_pp
@pytest.mark.parametrize("engine", ["native", "pandapower"])
@pytest.mark.parametrize("case", list(T3_CASES))
def test_trafo3_cocok_pandapower_langsung(case, engine):
    net = _net_t3(**T3_CASES[case])
    ref, ix = _pp_trafo3w(net)
    res = run_power_flow(net, YEAR, OPT, engine=engine)
    assert res.status == "ok", [(i.rule, i.msg) for i in res.issues]
    dv, da = _vdiff(res, ref, ix, ("A", "H", "M", "L"))
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)
    assert ref.res_bus.vm_pu[ix["L"]] < 0.99  # trafo benar-benar terbebani
    if engine == "pandapower":
        assert res.meta["crosscheck"]["ok"] is True
    # bus bintang tersembunyi; belitan dilaporkan dengan kunci trafo3:<id>:<belitan>
    assert set(res.buses) == {"A", "H", "M", "L"}
    keys = {k for k in res.branches if k.startswith("trafo")}
    assert keys == {"trafo3:T3-01:hv", "trafo3:T3-01:mv", "trafo3:T3-01:lv"}
    # aliran di terminal belitan sama dengan res_trafo3w pandapower; pembebanan = |S terminal| / MVA belitan
    rt = ref.res_trafo3w.iloc[0]
    t = net.trafo3s[0]
    for side, bus, mva in (("hv", "H", t.mva_hv), ("mv", "M", t.mva_mv), ("lv", "L", t.mva_lv)):
        br = res.branches[f"trafo3:T3-01:{side}"]
        assert br.kind == "trafo3" and br.a == bus
        assert br.p_from_mw == pytest.approx(rt[f"p_{side}_mw"], abs=1e-4)
        assert br.q_from_mvar == pytest.approx(rt[f"q_{side}_mvar"], abs=1e-4)
        s = abs(complex(br.p_from_mw, br.q_from_mvar))
        assert br.s_max_mva == pytest.approx(s) and br.rating_mva == mva
        assert br.loading_pct == pytest.approx(s / mva * 100.0)
    assert res.branches["trafo3:T3-01:hv"].tap_pos == (t.tap_pos if t.tap_pos is not None else None)
    assert res.branches["trafo3:T3-01:mv"].tap_pos is None


def test_trafo3_belitan_negatif_tanpa_vkr_tipikal():
    # 12/20/8 % pada 100/100/50 MVA: belitan MV bertanda negatif; Vkr data dipakai apa adanya (bukan tipikal)
    plan = build_plan(_net_t3(vkr_hm=0.3, vkr_hl=0.5, vkr_ml=0.2), YEAR, OPT)
    isl = next(i for i in plan.islands if i.status == "ready")
    k = next(k for k, (_, e) in enumerate(isl.branches) if e.id == "T3-01:mv")
    assert isl.case.x[k] < 0
    assert not any(i.rule == "PF18" for i in run_power_flow(_net_t3(vkr_hm=0.3, vkr_hl=0.5, vkr_ml=0.2), YEAR, OPT,
                                                              engine="native").issues)
    # Vkr kosong: nilai tipikal per belitan, dilaporkan pada trafo tiga belitan
    res = run_power_flow(_net_t3(), YEAR, OPT, engine="native")
    assert res.status == "ok"
    pf18 = [i for i in res.issues if i.rule == "PF18"]
    assert [(i.k, i.id) for i in pf18] == [("trafo3", "T3-01")]
    assert any("Vkr tipikal" in a for a in res.meta["assumptions"])


def test_trafo3_bus_belum_cod_pf09():
    net = _net_t3(vkr_hm=0.3, vkr_hl=0.5, vkr_ml=0.2)
    net.bus("L").cod = 2030
    net.loads = [d for d in net.loads if d.bus != "L"]
    res = run_power_flow(net, YEAR, OPT, engine="native")
    assert res.status != "blocked"
    assert any(i.rule == "PF09" and i.k == "trafo3" and i.id == "T3-01" for i in res.issues)
    assert not any(k.startswith("trafo3:") for k in res.branches)


# ---------------------------------------------------------------- saklar

def _net_saklar():
    return Network(
        buses=[_bus("A", tp="Slack"), _bus("B"), _bus("B2"), _bus("C")],
        lines=[_line("L-01", "A", "B"), _line("L-02", "B2", "C", length=30.0)],
        gens=[_grid("A")],
        loads=[Load("D-01", "Beban B2", "B2", 40.0, None, q=12.0), Load("D-02", "Beban C", "C", 60.0, None, q=20.0)],
        switches=[Switch("S-01", "Kopel B–B2", "B", "B2", "bb", True, 2020)],
        growth={YEAR: 1.0},
    )


@needs_pp
@pytest.mark.parametrize("engine", ["native", "pandapower"])
def test_saklar_cocok_pandapower_langsung(engine):
    import pandapower as pp

    net = _net_saklar()
    pn, ix = _pp_base(net)
    pp.create_switch(pn, ix["B"], ix["B2"], et="b", closed=True)
    ref = _runpp(pn)
    res = run_power_flow(net, YEAR, OPT, engine=engine)
    assert res.status == "ok"
    dv, da = _vdiff(res, ref, ix, ("A", "B", "B2", "C"))
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)
    b, b2 = res.buses["B"], res.buses["B2"]
    assert (b.vm_pu, b.va_deg) == (b2.vm_pu, b2.va_deg)
    assert (b.name, b2.name) == ("Bus B", "Bus B2")
    if engine == "pandapower":
        assert res.meta["crosscheck"]["ok"] is True
    assert [sorted(i.bus_ids) for i in res.islands] == [["A", "B", "B2", "C"]]
    # beban di bus anggota tetap dilaporkan pada busnya sendiri
    assert res.branches["line:L-02"].a == "B2"


def test_saklar_gabung_dua_slack():
    net = Network(
        buses=[_bus("A", tp="Slack"), _bus("B", tp="Slack"), _bus("C")],
        lines=[_line("L-01", "A", "C")],
        gens=[_grid("A", "G-01", 300.0, vset=1.0), _grid("B", "G-02", 200.0, vset=1.02)],
        loads=[Load("D-01", "Beban C", "C", 80.0, None, q=20.0)],
        switches=[Switch("S-01", "Kopel A–B", "A", "B", "bb", True, 2020)],
        growth={YEAR: 1.0},
    )
    res = run_power_flow(net, YEAR, OPT, engine="native")
    assert res.status == "ok"
    pf03 = [i for i in res.issues if i.rule == "PF03"]
    assert [(i.k, i.id) for i in pf03] == [("bus", "A")]
    assert "(tergabung oleh saklar: B)" in pf03[0].det
    pf19 = [i for i in res.issues if i.rule == "PF19"]
    assert [(i.k, i.id) for i in pf19] == [("bus", "A")] and "(tergabung oleh saklar: B)" in pf19[0].det
    assert res.buses["A"].vm_pu == res.buses["B"].vm_pu == pytest.approx(1.0)
    # pembangkit tetap dilaporkan pada busnya sendiri
    assert (res.gens["G-01"].bus, res.gens["G-02"].bus) == ("A", "B")


def test_saklar_terbuka_memecah_pulau():
    net = Network(
        buses=[_bus("A", tp="Slack"), _bus("C"), _bus("B")],
        lines=[_line("L-01", "A", "C"), _line("L-02", "C", "B")],
        gens=[_grid("A"), Gen("G-02", "PLTD B", "diesel", 20.0, 2020, None, "B")],
        loads=[Load("D-01", "Beban C", "C", 30.0, None, q=10.0), Load("D-02", "Beban B", "B", 10.0, None, q=3.0)],
        switches=[Switch("S-01", "PMT L-02", "B", "L-02", "bc", False, 2020)],
        growth={YEAR: 1.0},
    )
    res = run_power_flow(net, YEAR, OPT, engine="native")
    assert res.status == "partial"
    pf05 = [i for i in res.issues if i.rule == "PF05"]
    assert [(i.k, i.id) for i in pf05] == [("bus", "B")]
    assert set(res.buses) == {"A", "C"} and res.unsolved_buses == ["B"]
    assert "line:L-02" not in res.branches
    # saklar ditutup: satu pulau, semuanya dihitung
    net.switches[0].closed = True
    res = run_power_flow(net, YEAR, OPT, engine="native")
    assert res.status == "ok" and set(res.buses) == {"A", "B", "C"}


def test_saklar_bc_terbuka_asumsi():
    def net_of(closed):
        return Network(
            buses=[_bus("A", tp="Slack"), _bus("B")],
            lines=[_line("L-01", "A", "B"), _line("L-02", "A", "B")],
            gens=[_grid("A")],
            loads=[Load("D-01", "Beban B", "B", 50.0, None, q=15.0)],
            switches=[Switch("S-01", "PMT L-02", "A", "L-02", "bc", closed, 2020)],
            growth={YEAR: 1.0},
        )

    res = run_power_flow(net_of(False), YEAR, OPT, engine="native")
    assert res.status == "ok"
    line = [a for a in res.meta["assumptions"] if a.startswith("Saklar terbuka")]
    assert line and line[0].startswith("Saklar terbuka: 1 cabang dikeluarkan dari hitungan seluruhnya")
    assert "line:L-02" not in res.branches
    # sama dengan model tanpa saluran L-02
    ref_net = net_of(True)
    ref_net.lines, ref_net.switches = ref_net.lines[:1], []
    ref = run_power_flow(ref_net, YEAR, OPT, engine="native")
    assert res.buses["B"].vm_pu == pytest.approx(ref.buses["B"].vm_pu, abs=1e-12)
    closed = run_power_flow(net_of(True), YEAR, OPT, engine="native")
    assert not any(a.startswith("Saklar terbuka") for a in closed.meta["assumptions"])
    assert "line:L-02" in closed.branches


def test_keterangan_cabang_dikeluarkan_saklar():
    """Panel properti dan kolom Keterangan ekspor menyebut saklar yang mengeluarkan cabang dari hitungan."""
    from nusagrid.engine.export import result_tables
    from nusagrid.engine.overlay import Overlay

    net = Network(
        buses=[_bus("A", tp="Slack"), _bus("C"), _bus("B"), _bus("D")],
        lines=[_line("L-01", "A", "C"), _line("L-02", "C", "B"), _line("L-03", "A", "D"), _line("L-04", "C", "D")],
        gens=[_grid("A"), Gen("G-02", "PLTD B", "diesel", 20.0, 2020, None, "B")],
        loads=[Load("D-01", "Beban C", "C", 30.0, None, q=10.0), Load("D-02", "Beban B", "B", 10.0, None, q=3.0)],
        switches=[
            Switch("S-01", "PMT L-02", "B", "L-02", "bc", False, 2020),
            Switch("S-02", "Kopel C–D", "C", "D", "bb", True, 2020),
        ],
        growth={YEAR: 1.0},
    )
    res = run_power_flow(net, YEAR, OPT, engine="native")
    assert res.status == "partial"
    assert res.excluded == {
        "line:L-02": "dikeluarkan dari perhitungan oleh saklar S-01 yang terbuka",
        "line:L-04": "tidak dihitung karena kedua ujungnya tergabung oleh saklar S-02 yang tertutup",
    }
    ov = Overlay(res)
    opened = ("offline", "Saluran ini dikeluarkan dari perhitungan oleh saklar S-01 yang terbuka.")
    looped = ("offline", "Saluran ini tidak dihitung karena kedua ujungnya tergabung oleh saklar S-02 yang tertutup.")
    assert ov.detail("line", net.get("line", "L-02")).banner == opened
    assert ov.detail("line", net.get("line", "L-04")).banner == looped
    rows = {r[0]: r[-1] for r in next(t for t in result_tables(res, net) if t.key == "Saluran").rows}
    assert (rows["L-02"], rows["L-04"]) == (opened[1], looped[1])
    # model tanpa saklar tidak membawa cabang yang dikeluarkan
    assert run_power_flow(Network(buses=net.buses, lines=net.lines[:1], gens=net.gens[:1]), YEAR, OPT).excluded == {}


def test_pf07_tidak_menyebut_bus_bintang():
    import numpy as np

    from nusagrid.engine.postprocess import _unsolved_island
    from nusagrid.engine.schema import IslandResult, PowerFlowResult, RawSolution

    net = Network(
        buses=[_bus("A", 150, "Slack"), _bus("H", 150), _bus("M", 70), _bus("L", 20)],
        lines=[_line("L-01", "A", "H")],
        gens=[_grid("A")],
        loads=[Load("D-01", "Beban L", "L", 20.0, None, q=5.0)],
        trafo3s=[_t3()],
        growth={YEAR: 1.0},
    )
    plan = build_plan(net, YEAR, OPT)
    isl = next(i for i in plan.islands if "T3-01*" in i.bus_ids)
    res = PowerFlowResult("ok", YEAR, 1.0)
    for idx, expect in ((isl.bus_ids.index("T3-01*"), "titik bintang trafo 3 belitan T3-01"), (isl.bus_ids.index("H"), "H")):
        res.issues = []
        sol = RawSolution(False, np.zeros(len(isl.bus_ids), complex), 4, 0.5, suspect=idx, message="tidak konvergen")
        _unsolved_island(isl, sol, res, IslandResult(isl.index, [], None, "ready"), plan.topo)
        (pf07,) = [i for i in res.issues if i.rule == "PF07"]
        assert "*" not in pf07.msg + pf07.det and f"Bus dengan galat terbesar: {expect}." in pf07.det


# ---------------------------------------------------------------- PF01 trafo tiga belitan merosot

def _pf01_trafo3(net):
    return [i for i in topology_issues(net, YEAR) if i.rule == "PF01" and i.k == "trafo3"]


def test_pf01_trafo3_bus_berulang():
    net = Network(buses=[_bus("H", 150, "Slack"), _bus("M", 70), _bus("L", 20)], trafo3s=[_t3(lv="M")])
    hits = _pf01_trafo3(net)
    assert any("berulang" in i.msg for i in hits)
    assert any(i.rule == "PF01" and i.k == "trafo3" and "berulang" in i.msg for i in validate(net, YEAR))
    assert build_plan(net, YEAR).blocked
    assert not _pf01_trafo3(Network(buses=net.buses, trafo3s=[_t3()]))


def test_pf01_trafo3_belitan_vk_nol():
    # hm = hl = 10 %, ml = 20 % pada MVA sama: belitan HV tanpa impedansi (pandapower menolak trafo setara ini)
    buses = [_bus("H", 150, "Slack"), _bus("M", 70), _bus("L", 20)]
    net = Network(buses=buses, trafo3s=[_t3(mva_lv=100, vk_hm=10, vk_hl=10, vk_ml=20)])
    hits = _pf01_trafo3(net)
    assert any("impedansi nol" in i.msg and "HV" in i.msg for i in hits)
    assert build_plan(net, YEAR).blocked
    # Vkr nol pada setiap pasangan: belitan HV tetap tanpa impedansi
    net.trafo3s[0].vkr_hm = net.trafo3s[0].vkr_hl = net.trafo3s[0].vkr_ml = 0.0
    assert any("impedansi nol" in i.msg for i in _pf01_trafo3(net))
    # data umum (belitan MV negatif, bukan nol) tetap sah
    assert not _pf01_trafo3(Network(buses=buses, trafo3s=[_t3()]))


@needs_pp
def test_pf01_trafo3_vk_nol_sesuai_pandapower():
    import pandapower as pp

    # (vk hm, hl, ml, vkr semua pasangan, pandapower menolak)
    for vk_hm, vk_hl, vk_ml, vkr, raises in ((10, 10, 20, 0.0, True), (12, 20, 8, 0.3, False), (10, 10, 20, 0.3, False)):
        pn = pp.create_empty_network()
        b = [pp.create_bus(pn, vn_kv=kv) for kv in (150, 70, 20)]
        pp.create_ext_grid(pn, b[0])
        pp.create_transformer3w_from_parameters(
            pn, *b, vn_hv_kv=150, vn_mv_kv=70, vn_lv_kv=20, sn_hv_mva=100, sn_mv_mva=100, sn_lv_mva=100,
            vk_hv_percent=vk_hm, vk_mv_percent=vk_ml, vk_lv_percent=vk_hl,
            vkr_hv_percent=vkr, vkr_mv_percent=vkr, vkr_lv_percent=vkr, pfe_kw=0.0, i0_percent=0.0,
        )
        net = Network(buses=[_bus("H", 150, "Slack"), _bus("M", 70), _bus("L", 20)],
                      trafo3s=[_t3(mva_lv=100, vk_hm=vk_hm, vk_hl=vk_hl, vk_ml=vk_ml, vkr_hm=vkr, vkr_hl=vkr, vkr_ml=vkr)])
        assert bool(_pf01_trafo3(net)) is raises, (vk_hm, vk_hl, vk_ml, vkr)
        if raises:
            with pytest.raises(UserWarning, match="zero impedance"), pp_net.quiet():
                pp.runpp(pn)
        else:
            with pp_net.quiet():
                pp.runpp(pn)
            assert pn.converged

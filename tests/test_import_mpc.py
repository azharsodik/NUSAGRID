"""Pemetaan kasus MATPOWER ke model NUSAGRID: jumlah elemen, impedansi, trafo, elemen tak aktif, dan
kecocokan hasil aliran daya dengan pandapower `from_ppc` pada larik yang sama."""
import math
from pathlib import Path

import numpy as np
import pytest

from nusagrid.core import matpower as mp
from nusagrid.core.constants import VARIANTS
from nusagrid.core.import_mpc import import_matpower, mpc_to_network, needs_base_kv
from nusagrid.core.matpower import parse_mpc
from nusagrid.core.validate import validate
from nusagrid.engine import PowerFlowOptions, build_plan, run_power_flow
from nusagrid.engine.convert import _trafo_branch
from nusagrid.engine.shortcircuit import available
from nusagrid.engine.typical import TypicalLog, Typicals

DATA = Path(__file__).parent / "data" / "matpower"
CASES = ["case14", "case_ieee30", "case118"]
needs_pp = pytest.mark.skipif(not available(), reason="pandapower tidak terpasang")


def _case(name):
    return parse_mpc((DATA / f"{name}.m").read_text(encoding="utf-8"), name=name)


def _net(name, base_kv=138.0):
    return mpc_to_network(_case(name), base_kv)


def test_case14_jumlah_elemen():
    net, _ = _net("case14")
    assert len(net.buses) == 14
    assert len(net.lines) == 17
    assert len(net.trafos) == 3
    assert len(net.gens) == 5
    assert len(net.loads) == 11
    assert len(net.caps) == 1
    cap = net.caps[0]
    assert cap.bus == "case14-9" and cap.mvar == 19
    assert all(b.cod == 2026 for b in net.buses)
    assert all(g.tp == "other" and g.cod == 2026 and g.ret is None for g in net.gens)
    assert net.f_hz == 60
    assert net.growth == {y: 1.0 for y, _ in VARIANTS}
    assert [b.tp for b in net.buses[:4]] == ["Slack", "PV", "PV", "PQ"]
    assert all(b.kv == 138 for b in net.buses)
    assert net.buses[0].nm == "Bus 1     HV"
    d4 = next(d for d in net.loads if d.bus == "case14-4")
    assert (d4.id, d4.mw, d4.q) == ("D4", 47.8, -3.9)
    assert d4.pf == pytest.approx(47.8 / math.hypot(47.8, 3.9), rel=1e-12)
    g1 = net.gens[0]
    c = _case("case14")
    assert (g1.bus, g1.mw, g1.p, g1.vset, g1.qmin, g1.qmax) == (
        "case14-1", c.gen[0][mp.PMAX], c.gen[0][mp.PG], c.gen[0][mp.VG], c.gen[0][mp.QMIN], c.gen[0][mp.QMAX])


def test_impedansi_saluran_tepat():
    net, _ = _net("case14")
    l = next(l for l in net.lines if (l.a, l.b) == ("case14-1", "case14-2"))
    zb = 138.0**2 / 100.0
    r, x, b = 0.01938, 0.05917, 0.0528
    assert l.len == 1.0 and l.ckt == 1 and l.cond is None and l.rate is None
    assert l.r == pytest.approx(r * zb, rel=1e-12)
    assert l.x == pytest.approx(x * zb, rel=1e-12)
    assert l.c == pytest.approx(b / zb / (2 * math.pi * 60) * 1e9, rel=1e-12)


def test_trafo_case14_vk_vkr():
    net, _ = _net("case14")
    t = next(t for t in net.trafos if (t.a, t.b) == ("case14-4", "case14-7"))
    assert t.mva == 100
    assert t.vkr == 0
    assert t.vk == pytest.approx(abs(0.20912j) * 100, rel=1e-12)
    bf, bt, r, x, g, b, tap, shift, _ = _trafo_branch(t, net.bus_map(), 100.0, Typicals(), TypicalLog())
    assert (bf, bt) == ("case14-4", "case14-7")
    assert tap == pytest.approx(0.978, rel=1e-12)
    assert shift == 0
    assert (r, x) == (0.0, pytest.approx(0.20912, rel=1e-12))


MINI = """function mpc = mini
mpc.version = '2';
mpc.baseMVA = 100;
mpc.bus = [
    1 3 0  0  0  0 1 1 0 110 1 1.1 0.9;
    2 2 0  0  0  0 1 1 0 110 1 1.1 0.9;
    3 1 50 10 5  0 1 1 0 110 1 1.1 0.9;
    4 4 20 5  0  0 1 1 0 110 1 1.1 0.9;
    5 1 10 2  0  0 1 1 0 110 1 1.1 0.9;
];
mpc.gen = [
    1 0  0 100 -100 1.02 100 1 200 0;
    2 40 0 50  -50  1.01 100 0 80  0;
    4 10 0 10  -10  1.0  100 1 20  0;
];
mpc.branch = [
    1 2 0.01 0.1 0.02 0 0 0 0 0 1;
    2 3 0.01 0.1 0.02 0 0 0 0 0 1;
    1 3 0.01 0.1 0.02 0 0 0 0 0 0;
    3 4 0.01 0.1 0.02 0 0 0 0 0 1;
    3 5 0.01 0.1 0.02 0 0 0 0 0 1;
];
"""


def test_elemen_tak_aktif_dilewati_dengan_peringatan():
    net, issues = mpc_to_network(parse_mpc(MINI, name="mini"))
    assert [b.id for b in net.buses] == ["mini-1", "mini-2", "mini-3", "mini-5"]
    assert {(l.a, l.b) for l in net.lines} == {("mini-1", "mini-2"), ("mini-2", "mini-3"), ("mini-3", "mini-5")}
    assert [g.bus for g in net.gens] == ["mini-1"]
    assert {d.bus for d in net.loads} == {"mini-3", "mini-5"}
    assert net.bus("mini-2").tp == "PQ"
    texts = [i.msg for i in issues if i.level == "warning"]

    def one(*words):
        hits = [t for t in texts if all(w in t for w in words)]
        assert len(hits) == 1, (words, texts)

    one("Bus 4", "tipe 4", "1 cabang", "1 pembangkit", "1 beban")
    one("status 0", "1–3")
    one("status 0", "bus 2", "Pembangkit")
    one("GS 5 MW di bus 3 tidak dimodelkan")
    one("Bus 2", "PV", "PQ")
    res = run_power_flow(net, 2026, PowerFlowOptions(enforce_q_limits=False, engine="native"))
    assert not [i for i in res.issues if i.rule == "PF07"]
    assert res.status == "ok"


@pytest.mark.parametrize("name", CASES)
def test_model_impor_tanpa_galat_validasi(name):
    net, _ = _net(name)
    assert [i for i in validate(net, 2026) if i.sev == "alarm"] == []
    assert not build_plan(net, 2026).blocked


def test_import_matpower_berkas(tmp_path):
    res = import_matpower(str(DATA / "case14.m"))
    assert res.ok and res.title == "case14"
    assert res.placed == 14
    assert all(b.x or b.y for b in res.net.buses)
    msgs = [i.msg for i in res.warnings]
    assert any("Tegangan dasar 138 kV dipakai untuk 14 bus tanpa BASE_KV" in m for m in msgs)
    assert any("Frekuensi 60 Hz" in m for m in msgs)
    assert needs_base_kv(str(DATA / "case14.m"))
    assert not needs_base_kv(str(DATA / "case118.m"))
    res = import_matpower(str(DATA / "case_ieee30.m"), base_kv=20.0)
    assert not any("Tegangan dasar" in i.msg for i in res.warnings)


def test_import_matpower_berkas_rusak(tmp_path):
    bad = tmp_path / "rusak.m"
    bad.write_text("mpc.baseMVA = 100;\n", encoding="utf-8")
    res = import_matpower(str(bad))
    assert not res.ok and res.errors and "mpc.bus" in res.errors[0].msg
    res = import_matpower(str(tmp_path / "tidak_ada.m"))
    assert not res.ok and res.errors
    nan = tmp_path / "nan.m"
    nan.write_text(MINI.replace("0.01 0.1 0.02 0 0 0 0 0 1;\n    2 3", "0.01 NaN 0.02 0 0 0 0 0 1;\n    2 3"), encoding="utf-8")
    res = import_matpower(str(nan))
    assert not res.ok and "BR_X" in res.errors[0].msg and "berhingga" in res.errors[0].msg
    assert not needs_base_kv(str(bad))
    for val in ("Inf", "NaN"):
        f = tmp_path / f"base_{val}.m"
        f.write_text(MINI.replace("mpc.baseMVA = 100;", f"mpc.baseMVA = {val};"), encoding="utf-8")
        res = import_matpower(str(f))
        assert not res.ok and "mpc.baseMVA" in res.errors[0].msg
    qg = tmp_path / "qg.m"
    qg.write_text(MINI.replace("2 40 0 50", "2 40 NaN 50"), encoding="utf-8")
    res = import_matpower(str(qg))
    assert not res.ok and "QG" in res.errors[0].msg
    for kv in (0.0, -10.0, float("nan"), float("inf")):
        res = import_matpower(str(DATA / "case14.m"), base_kv=kv)
        assert not res.ok and "Tegangan dasar" in res.errors[0].msg


def _oracle(case, base_kv):
    """Tegangan (pu) dan sudut relatif slack (derajat) per nomor bus dari pandapower `from_ppc`."""
    import pandapower as pp
    from pandapower.converter.pypower.from_ppc import from_ppc

    bus = np.array(case.bus, dtype=float)
    bus[bus[:, mp.BASE_KV] == 0, mp.BASE_KV] = base_kv
    ppc = {"version": "2", "baseMVA": case.base_mva, "bus": bus,
           "gen": np.array(case.gen, dtype=float), "branch": np.array(case.branch, dtype=float)}
    pn = from_ppc(ppc, f_hz=60, validate_conversion=False)
    pp.runpp(pn, enforce_q_lims=False, tolerance_mva=1e-10, init="flat")
    slack = int(bus[bus[:, mp.BUS_TYPE] == 3][0, mp.BUS_I])
    va0 = pn.res_bus.va_degree[slack]
    return {int(i): (r.vm_pu, r.va_degree - va0) for i, r in pn.res_bus.iterrows()}, slack


def _compare(case, net, base_kv=138.0):
    ref, slack = _oracle(case, base_kv)
    res = run_power_flow(net, 2026, PowerFlowOptions(enforce_q_limits=False, level=1.0))
    stem = case.name
    va0 = res.buses[f"{stem}-{slack}"].va_deg
    dv = max(abs(res.buses[f"{stem}-{n}"].vm_pu - vm) for n, (vm, _) in ref.items())
    da = max(abs(res.buses[f"{stem}-{n}"].va_deg - va0 - va) for n, (_, va) in ref.items())
    return res, dv, da


@needs_pp
@pytest.mark.parametrize("name", CASES)
def test_cocok_dengan_pandapower_from_ppc(name):
    case = _case(name)
    net, _ = mpc_to_network(case)
    res, dv, da = _compare(case, net)
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)
    assert not [i for i in res.issues if i.rule in ("PF07", "PF15")]
    assert res.meta["crosscheck"]["ok"]


@needs_pp
def test_geser_fasa_cocok_dengan_pandapower_from_ppc():
    case = _case("case14")
    k = next(i for i, br in enumerate(case.branch) if (br[mp.F_BUS], br[mp.T_BUS]) == (4, 7))
    case.branch[k][mp.SHIFT] = 5.0
    net, _ = mpc_to_network(case)
    res, dv, da = _compare(case, net)
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)
    assert not [i for i in res.issues if i.rule in ("PF07", "PF15")]

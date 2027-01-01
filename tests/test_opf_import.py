"""Impor biaya pembangkit (gencost MATPOWER, poly_cost/pwl_cost pandapower) dan acuan OPF IEEE."""
from pathlib import Path

import pytest

from nusagrid.core.import_mpc import import_matpower, mpc_to_network
from nusagrid.core.matpower import parse_mpc
from nusagrid.engine import pp_net
from nusagrid.engine.import_pp import pp_to_network
from opf_ref import REF_COST, ref_net

DATA = Path(__file__).parent / "data" / "matpower"
needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")

KASUS = """function mpc = kasus
mpc.version = '2';
mpc.baseMVA = 100;
mpc.bus = [
    1 3 0  0 0 0 1 1 0 150 1 1.1 0.9;
    2 1 20 5 0 0 1 1 0 150 1 1.1 0.9;
];
mpc.gen = [
    1 10 0 50 -50 1 100 1 {pmax} {pmin};
];
mpc.branch = [ 1 2 0.01 0.1 0 100 0 0 0 0 1 ];
{gencost}
"""


def _impor(gencost="", pmin=0, pmax=50):
    net, issues = mpc_to_network(parse_mpc(KASUS.format(gencost=gencost, pmin=pmin, pmax=pmax)))
    return net.gens[0], [i for i in issues if i.table in ("mpc.gencost", "mpc.gen")]


def _biaya(g):
    return g.c0, g.c1, g.c2


def test_gencost_case14():
    res = import_matpower(str(DATA / "case14.m"))
    assert _biaya(res.net.gens[0]) == (0.0, 20.0, 0.0430292599)
    assert _biaya(res.net.gens[2]) == (0.0, 40.0, 0.01)
    assert res.net.gens[0].pmin is None


@pytest.mark.parametrize("baris, harap", [
    ("2 0 0 3 0.5 20 7", (7.0, 20.0, 0.5)),
    ("2 0 0 2 20 7", (7.0, 20.0, 0.0)),
    ("2 0 0 1 7", (7.0, 0.0, 0.0)),
])
def test_gencost_polinomial(baris, harap):
    g, w = _impor(f"mpc.gencost = [ {baris} ];")
    assert _biaya(g) == harap
    assert not w


def test_gencost_model1_peringatan():
    g, w = _impor("mpc.gencost = [ 1 0 0 3 10 300 20 400 40 900 ];")
    assert _biaya(g) == pytest.approx((100.0, 20.0, 0.0))
    assert len(w) == 1 and w[0].level == "warning"


def test_gencost_polinomial_orde_tinggi():
    # f(P) = 0,001 P^3 + 2 P + 5 pada 10..50 MW: garis lurus lewat kedua titik ujung
    g, w = _impor("mpc.gencost = [ 2 0 0 4 0.001 0 2 5 ];", pmin=10)
    f = lambda p: 0.001 * p**3 + 2 * p + 5
    c1 = (f(50) - f(10)) / 40
    assert _biaya(g) == pytest.approx((f(10) - c1 * 10, c1, 0.0))
    assert len(w) == 1


@pytest.mark.parametrize("baris", ["7 0 0 2 1 2", "2 0 0 3 1", "1 0 0 1 10 5", "1 0 0 2 10 5 10 9",
                                   "2 0 0 2 NaN 1"])
def test_gencost_tidak_sah_dilewati(baris):
    g, w = _impor(f"mpc.gencost = [ {baris} ];")
    assert _biaya(g) == (None, None, None)
    assert len(w) == 1


def test_gencost_baris_daya_reaktif_dan_kurang():
    g, w = _impor("mpc.gencost = [ 2 0 0 2 20 0; 2 0 0 2 9 9 ];")
    assert _biaya(g) == (0.0, 20.0, 0.0)
    assert len(w) == 1 and "reaktif" in w[0].msg
    g, w = _impor("mpc.gencost = [ ];")
    assert _biaya(g) == (None, None, None) and not w


def test_tanpa_gencost_identik():
    a, w = _impor()
    assert (*_biaya(a), a.pmin) == (None, None, None, None)
    assert not w


def test_pmin_diimpor():
    assert _impor(pmin=10)[0].pmin == 10
    g, w = _impor(pmin=80)
    assert g.pmin == 50 and len(w) == 1


def _pp_dasar():
    import pandapower as pp

    n = pp.create_empty_network()
    a, b = pp.create_bus(n, 150), pp.create_bus(n, 150)
    pp.create_ext_grid(n, a)
    pp.create_gen(n, b, p_mw=10, max_p_mw=50)
    pp.create_line_from_parameters(n, a, b, 10, 0.1, 0.4, 10, 1.0)
    pp.create_load(n, b, p_mw=20)
    return pp, n


@needs_pp
def test_pp_min_p():
    pp, n = _pp_dasar()
    n.gen.loc[0, "min_p_mw"] = 15.0
    n.ext_grid.loc[0, ["min_p_mw", "max_p_mw"]] = [80.0, 60.0]
    net, issues = pp_to_network(n)
    g = {x.id: x for x in net.gens}
    assert g["G0"].pmin == 15
    assert g["X0"].pmin == 60  # dipotong ke kapasitas, dengan peringatan
    assert len([i for i in issues if "min_p_mw" in i.msg]) == 1
    n.gen.loc[0, "min_p_mw"], n.ext_grid.loc[0, "min_p_mw"] = 0.0, float("inf")
    assert [x.pmin for x in pp_to_network(n)[0].gens] == [None, None]


@needs_pp
def test_pp_poly_cost():
    pp, n = _pp_dasar()
    pp.create_poly_cost(n, 0, "gen", cp1_eur_per_mw=30, cp0_eur=5, cp2_eur_per_mw2=0.2)
    pp.create_poly_cost(n, 0, "ext_grid", cp1_eur_per_mw=60)
    net, issues = pp_to_network(n)
    g = {x.id: x for x in net.gens}
    assert _biaya(g["G0"]) == (5.0, 30.0, 0.2)
    assert _biaya(g["X0"]) == (0.0, 60.0, 0.0)
    assert not [i for i in issues if "cost" in i.table]


@needs_pp
def test_pp_pwl_cost():
    pp, n = _pp_dasar()
    pp.create_pwl_cost(n, 0, "gen", [[10, 20, 5], [20, 40, 8]])
    net, issues = pp_to_network(n)
    g = {x.id: x for x in net.gens}
    # konvensi pandapower: biaya di titik awal = P x kemiringan segmen pertama -> (10; 50) dan (40; 260)
    assert _biaya(g["G0"]) == pytest.approx((-20.0, 7.0, 0.0))
    assert _biaya(g["X0"]) == (None, None, None)
    assert len([i for i in issues if i.table == "net.pwl_cost"]) == 1


@needs_pp
def test_pp_biaya_tidak_terpetakan():
    pp, n = _pp_dasar()
    pp.create_poly_cost(n, 0, "load", cp1_eur_per_mw=30)
    pp.create_poly_cost(n, 0, "gen", cp1_eur_per_mw=30, cq1_eur_per_mvar=2)
    net, issues = pp_to_network(n)
    msgs = [i.msg for i in issues if i.table == "net.poly_cost"]
    assert len(msgs) == 2
    assert {x.id: x.c1 for x in net.gens} == {"X0": None, "G0": 30.0}


@needs_pp
@pytest.mark.parametrize("kasus", ["case14"])
def test_acuan_case14(kasus):
    import pandapower as pp

    n = ref_net(f"{kasus}.m")
    with pp_net.quiet():
        pp.runopp(n, init="pf", numba=False)
    assert n.res_cost == pytest.approx(REF_COST[(kasus, "ac")], rel=1e-4)

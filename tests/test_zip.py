"""Beban ZIP pada aliran daya seimbang: mesin native dan pandapower, cek silang, neraca daya pada tegangan rendah,
dan kecocokan dengan hitungan pandapower langsung."""
import math

import numpy as np
import pytest

from nusagrid.core.model import Bus, Gen, Line, Load, Network
from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions, pp_net, run_power_flow
from nusagrid.engine.schema import load_at

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")
YEAR = 2026


def _net(loads, length=(40.0, 30.0)) -> Network:
    return Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000), Bus("c", "GI C", 150, "PQ", 2000)],
        lines=[
            Line("L-1", "a", "b", 150, length[0], "hawk", 0.1, 0.4, 400.0, 2000, 1),
            Line("L-2", "b", "c", 150, length[1], "hawk", 0.1, 0.4, 400.0, 2000, 1),
        ],
        trafos=[],
        gens=[Gen("G-1", "PLTU A", "coal", 500.0, 2000, None, "a")],
        loads=loads,
    )


def _zip_loads():
    return [
        Load("D-1", "Beban B", "b", 60.0, 0.9, zp=30.0, ip=20.0),
        Load("D-2", "Beban C", "c", 50.0, 0.95, q=12.0, zp=10.0, ip=40.0),
    ]


def _opts(**kw):
    return PowerFlowOptions(vm_setpoint=1.01, enforce_q_limits=False, level=1.0, **kw)


def _pp_voltages(net: Network) -> dict:
    import pandapower as pp

    from nusagrid.core.model import load_q

    pn = pp.create_empty_network(f_hz=net.f_hz, sn_mva=100.0)
    ix = {b.id: pp.create_bus(pn, vn_kv=b.kv) for b in net.buses}
    pp.create_ext_grid(pn, ix["a"], vm_pu=1.01, va_degree=0.0)
    for l in net.lines:
        pp.create_line_from_parameters(
            pn, ix[l.a], ix[l.b], length_km=l.len, r_ohm_per_km=l.r, x_ohm_per_km=l.x, c_nf_per_km=0.0, max_i_ka=1.0,
        )
    gf = net.growth_factor(YEAR)
    for d in net.loads:
        zp, ip = d.zp or 0.0, d.ip or 0.0
        pp.create_load(
            pn, ix[d.bus], p_mw=d.mw * gf, q_mvar=load_q(d, gf),
            const_z_p_percent=zp, const_i_p_percent=ip, const_z_q_percent=zp, const_i_q_percent=ip,
        )
    with pp_net.quiet():
        pp.runpp(pn, enforce_q_lims=False, trafo_model="pi", calculate_voltage_angles=True, tolerance_mva=1e-10, init="flat", numba=False)
    return {b: float(pn.res_bus.vm_pu[i]) for b, i in ix.items()}


@needs_pp
@pytest.mark.parametrize("engine", ["native", None])
def test_zip_native_cocok_pandapower_langsung(engine):
    net = _net(_zip_loads())
    ref = _pp_voltages(net)
    res = run_power_flow(net, YEAR, _opts(engine=engine))
    assert res.status == "ok"
    assert max(abs(res.buses[b].vm_pu - v) for b, v in ref.items()) <= 1e-6
    # ZIP benar-benar berpengaruh: hasil berbeda dari beban daya konstan
    base = run_power_flow(_net([Load("D-1", "B", "b", 60.0, 0.9), Load("D-2", "C", "c", 50.0, 0.95, q=12.0)]), YEAR, _opts(engine=engine))
    assert abs(base.buses["c"].vm_pu - res.buses["c"].vm_pu) > 1e-3


@needs_pp
def test_zip_cek_silang_lolos():
    res = run_power_flow(_net(_zip_loads()), YEAR, _opts())
    cc = res.meta["crosscheck"]
    assert cc["ok"], cc
    assert not [i for i in res.issues if i.rule == "PF15"]


@pytest.mark.parametrize("engine", ["native", None])
def test_zip_neraca_pada_tegangan_rendah(engine):
    if engine is None and not pp_net.available():
        pytest.skip("pandapower tidak terpasang")
    net = _net([Load("D-1", "Beban C", "c", 50.0, 0.9, zp=100.0)], length=(40.0, 120.0))
    res = run_power_flow(net, YEAR, _opts(engine=engine))
    assert res.status == "ok"
    vc = res.buses["c"].vm_pu
    assert 0.86 < vc < 0.93
    gf = net.growth_factor(YEAR)
    assert res.buses["c"].p_load_mw == pytest.approx(50.0 * gf * vc**2, abs=1e-9)
    assert res.buses["c"].p_load_mw < 50.0 * gf
    for isl in res.islands:
        assert abs(isl.balance_error_mw) < 1e-6


# nilai tegangan model contoh sebelum ZIP ditambahkan (mesin native, varian 2026)
_BASE_VM = {
    "pnk": 1.01, "sgk": 1.01, "sg2": 1.0090516348, "smb": 0.9523996993, "ses": 1.01,
    "se1": 1.0140887094, "sgg": 1.01, "stg": 0.9037806994, "ktp": 1.01, "ptb": 1.01,
}


def test_tanpa_zip_kasus_sama():
    net = init_model()
    from nusagrid.engine.convert import build_plan

    plan = build_plan(net, YEAR, PowerFlowOptions())
    total_p = total_q = 0.0
    for isl in plan.islands:
        c = isl.case
        for name in ("pz", "qz", "pi", "qi"):
            assert np.all(getattr(c, name) == 0.0), name
            assert getattr(c, name).shape == (c.n,)
        assert np.allclose(load_at(c, np.full(c.n, 0.7)), c.pd + 1j * c.qd)
        total_p += sum(p for _, p, _ in isl.loads)
        total_q += sum(q for _, _, q in isl.loads)
    # pd/qd = beban total dikurangi injeksi tetap pembangkit pada bus PQ
    inj = sum(s.p for isl in plan.islands for s in isl.gens if int(isl.case.kind[isl.case.bus_ids.index(s.bus)]) == 1)
    assert sum(c.pd.sum() for c in (i.case for i in plan.islands)) == pytest.approx(total_p - inj)
    res = run_power_flow(net, YEAR, PowerFlowOptions(engine="native"))
    for b, v in _BASE_VM.items():
        assert res.buses[b].vm_pu == pytest.approx(v, abs=1e-9)


def test_load_at_menghitung_komponen_zip():
    from nusagrid.engine.schema import PFCase

    c = PFCase(
        100.0, ["a", "b"], [100, 100], [3, 1], [0, 10.0], [0, 4.0], [0, 0], [0, 0], [1, 1], [0, 0],
        [0], [1], [0.01], [0.1], [0], [1], [0], pz=[0, 5.0], qz=[0, 2.0], pi=[0, 3.0], qi=[0, 1.0],
    )
    s = load_at(c, np.array([1.0, 0.9]))
    assert s[1].real == pytest.approx(10.0 + 5.0 * 0.81 + 3.0 * 0.9)
    assert s[1].imag == pytest.approx(4.0 + 2.0 * 0.81 + 1.0 * 0.9)
    assert s[0] == 0


@needs_pp
@pytest.mark.parametrize("zp, ip, shown", [(80.0, 50.0, ("80", "50")), (-10.0, 30.0, ("−10", "30")), (12.5, 90.0, ("12,5", "90"))])
def test_zip_di_luar_rentang_pf23_daya_konstan(zp, ip, shown):
    """Persentase ZIP tidak berlaku (negatif atau jumlah lebih dari 100): PF23, beban dihitung sebagai daya konstan
    pada kedua mesin, tidak PF07 (pandapower menolak persentase itu)."""
    bad = _net([Load("D-1", "Beban B", "b", 60.0, 0.9, zp=zp, ip=ip), Load("D-2", "Beban C", "c", 50.0, 0.95, zp=10.0)])
    plain = _net([Load("D-1", "Beban B", "b", 60.0, 0.9), Load("D-2", "Beban C", "c", 50.0, 0.95, zp=10.0)])
    out = {}
    for engine in ("native", "pandapower"):
        res = run_power_flow(bad, YEAR, _opts(engine=engine))
        ref = run_power_flow(plain, YEAR, _opts(engine=engine))
        assert res.status == "ok", (engine, [(i.rule, i.msg) for i in res.issues])
        assert not [i for i in res.issues if i.rule == "PF07"]
        (pf23,) = [i for i in res.issues if i.rule == "PF23"]
        assert pf23.sev == "caution" and pf23.k == "load" and pf23.id == "D-1"
        assert all(s in pf23.det for s in shown) and "daya konstan" in pf23.det
        assert max(abs(res.buses[b].vm_pu - ref.buses[b].vm_pu) for b in ref.buses) <= 1e-9
        out[engine] = res
    assert max(abs(out["native"].buses[b].vm_pu - out["pandapower"].buses[b].vm_pu) for b in out["native"].buses) <= 1e-6


def test_zip_berlaku_tanpa_pf23():
    from nusagrid.engine.convert import build_plan

    net = _net([Load("D-1", "B", "b", 60.0, 0.9, zp=60.0, ip=40.0), Load("D-2", "C", "c", 50.0, 0.95, zp=0.0, ip=100.0)])
    assert not [i for i in build_plan(net, YEAR, _opts()).issues if i.rule == "PF23"]


ZIP_TEXT = "beban ZIP dihitung sebagai daya konstan"


def test_asumsi_tak_seimbang_menyebut_zip_hanya_bila_ada():
    from nusagrid.engine.unbalanced import run_unbalanced

    net = init_model()
    plain = run_unbalanced(net, YEAR).meta["assumptions"]
    assert not any(ZIP_TEXT in a for a in plain)
    net.loads[0].zp = 30.0
    asm = run_unbalanced(net, YEAR).meta["assumptions"]
    assert sum(ZIP_TEXT in a for a in asm) == 1
    assert [a for a in asm if ZIP_TEXT not in a] == plain  # asumsi lain tidak berubah


@needs_pp
def test_asumsi_hubung_singkat_menyebut_zip_hanya_bila_ada():
    from nusagrid.engine.shortcircuit import run_short_circuit

    net = init_model()
    plain = run_short_circuit(net, YEAR).meta["assumptions"]
    assert not any(ZIP_TEXT in a for a in plain)
    net.loads[0].ip = 20.0
    asm = run_short_circuit(net, YEAR).meta["assumptions"]
    assert sum(ZIP_TEXT in a for a in asm) == 1
    assert [a for a in asm if ZIP_TEXT not in a] == plain

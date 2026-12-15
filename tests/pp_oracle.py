"""Pembanding bersama untuk tes impor dan validasi: pandapower `from_ppc` pada larik MATPOWER yang sama."""
import numpy as np

from nusagrid.core import matpower as mp
from nusagrid.engine import PowerFlowOptions, run_power_flow


def oracle(case, base_kv):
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


def deltas(case, res, ref, slack):
    """(maks |dV| pu, maks |dtheta| derajat) hasil `res` terhadap `ref` (kamus nomor bus -> (vm, va relatif slack))."""
    stem = case.name
    va0 = res.buses[f"{stem}-{slack}"].va_deg
    dv = max(abs(res.buses[f"{stem}-{n}"].vm_pu - vm) for n, (vm, _) in ref.items())
    da = max(abs(res.buses[f"{stem}-{n}"].va_deg - va0 - va) for n, (_, va) in ref.items())
    return dv, da


def compare(case, net, base_kv=138.0):
    ref, slack = oracle(case, base_kv)
    res = run_power_flow(net, 2026, PowerFlowOptions(enforce_q_limits=False, level=1.0))
    dv, da = deltas(case, res, ref, slack)
    return res, dv, da

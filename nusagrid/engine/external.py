"""Mesin eksternal pandapower.

Jalur utama adalah `solve_island`: setiap pulau dibangun sebagai jaringan pandapower per elemen (`pp_pf`),
sehingga batas Q pembangkit diberlakukan pandapower dan hasilnya dicek silang terhadap mesin native.
Jalur lama `solve(case)` menerjemahkan `PFCase` (netral) ke format MATPOWER `ppc`; dipakai uji kasus acuan.
Seluruh perhitungan turunan tetap dilakukan oleh pascaproses yang sama, sehingga perbedaan hasil antar
mesin hanya berasal dari solvernya. pandapower bersifat opsional: aplikasi berjalan tanpa pandapower,
dan mesin ini baru tersedia bila paketnya terpasang.
"""
from __future__ import annotations

import importlib.util
import warnings

import numpy as np

from .schema import PQ, PV, REF, EngineError, PFCase, RawSolution

NAME = "pandapower (per elemen, dicek silang mesin native)"


def case_to_ppc(case: PFCase) -> dict:
    """Terjemahkan kasus ke kamus ppc MATPOWER: bus, gen, dan branch dengan penomoran bus 1..n."""
    from pandapower.pypower import idx_brch as ibr
    from pandapower.pypower import idx_bus as ib
    from pandapower.pypower import idx_gen as ig

    if np.any(case.g != 0):
        raise EngineError("konduktansi cabang tidak didukung adapter ppc")
    if any(np.any(getattr(case, k) != 0) for k in ("pz", "qz", "pi", "qi")):
        raise EngineError("beban ZIP tidak didukung adapter ppc")
    n, m = case.n, case.nbr
    bus = np.zeros((n, 13))
    bus[:, ib.BUS_I] = np.arange(1, n + 1)
    bus[:, ib.BUS_TYPE] = case.kind
    bus[:, ib.PD], bus[:, ib.QD] = case.pd, case.qd
    bus[:, ib.GS], bus[:, ib.BS] = case.gs, case.bs
    bus[:, ib.BUS_AREA] = 1
    bus[:, ib.VM] = case.vm_set
    bus[:, ib.BASE_KV] = np.where(case.base_kv > 0, case.base_kv, 1.0)
    bus[:, ib.ZONE] = 1
    bus[:, ib.VMAX], bus[:, ib.VMIN] = 2.0, 0.5

    rows = []
    for i in np.flatnonzero((case.kind == REF) | (case.kind == PV)):
        g = np.zeros(21)
        g[ig.GEN_BUS] = i + 1
        g[ig.PG] = case.pg[i] if case.kind[i] == PV else 0.0
        g[ig.QMAX] = min(case.qmax[i], 99999.0)
        g[ig.QMIN] = max(case.qmin[i], -99999.0)
        g[ig.VG] = case.vm_set[i]
        g[ig.MBASE] = case.base_mva
        g[ig.GEN_STATUS] = 1
        g[ig.PMAX], g[ig.PMIN] = 99999.0, -99999.0
        rows.append(g)
    gen = np.array(rows)

    br = np.zeros((m, 13))
    if m:
        br[:, ibr.F_BUS], br[:, ibr.T_BUS] = case.f + 1, case.t + 1
        br[:, ibr.BR_R], br[:, ibr.BR_X], br[:, ibr.BR_B] = case.r, case.x, case.b
        br[:, ibr.RATE_A] = case.base_mva  # pandapower menurunkan sn_mva trafo dari RATE_A; sama dengan basis daya
        br[:, ibr.TAP], br[:, ibr.SHIFT] = case.tap, case.shift
        br[:, ibr.BR_STATUS] = 1
        br[:, ibr.ANGMIN], br[:, ibr.ANGMAX] = -360.0, 360.0
    return {"version": "2", "baseMVA": float(case.base_mva), "bus": bus, "gen": gen, "branch": br}


class PandapowerEngine:
    id = "pandapower"
    name = NAME
    solver = "pandapower runpp per elemen, algoritma Newton-Raphson, model trafo pi, start datar, tanpa numba"

    def available(self) -> bool:
        return importlib.util.find_spec("pandapower") is not None

    @property
    def version(self) -> str:
        import pandapower

        return str(pandapower.__version__)

    def solve_island(self, isl, net, plan, tol: float = 1e-8, max_iter: int = 30) -> RawSolution:
        """Hitung satu pulau dari data per elemen (lihat `pp_pf.solve_island`)."""
        if not self.available():
            raise EngineError("pandapower belum terpasang. Pasang dengan: pip install pandapower")
        from .pp_pf import solve_island

        return solve_island(isl, net, plan, tol, max_iter)

    def solve(self, case: PFCase, tol: float = 1e-8, max_iter: int = 30) -> RawSolution:
        if not self.available():
            raise EngineError("pandapower belum terpasang. Pasang dengan: pip install pandapower")
        import pandapower as pp
        from pandapower.converter.pypower.from_ppc import from_ppc

        from .admittance import build_admittance
        from .native import _mismatch, _sbus_spec, fmt_e

        nan_v = np.full(case.n, np.nan + 0j)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                net = from_ppc(case_to_ppc(case), f_hz=50)
                pp.runpp(
                    net,
                    algorithm="nr",
                    init="flat",
                    calculate_voltage_angles=True,
                    numba=False,
                    tolerance_mva=tol,  # pandapower membandingkan galat dalam per-unit dengan nilai ini
                    max_iteration=max_iter,
                )
        except pp.LoadflowNotConverged as exc:
            return RawSolution(False, nan_v, 0, float("nan"), ["pandapower: tidak konvergen."], None, f"pandapower tidak konvergen ({exc})")
        except Exception as exc:  # galat pada konversi atau penyusunan jaringan
            return RawSolution(False, nan_v, 0, float("nan"), [f"pandapower gagal: {exc}"], None, f"pandapower gagal ({exc})")

        # from_ppc memberi indeks bus pandapower sama dengan nomor bus ppc (1..n, urutan baris kasus)
        res = net.res_bus.loc[[i + 1 for i in range(case.n)]]
        vm = res["vm_pu"].to_numpy(dtype=float)
        va = np.radians(res["va_degree"].to_numpy(dtype=float))
        V = vm * np.exp(1j * va)
        Ybus = build_admittance(case)[0]
        pv = np.flatnonzero(case.kind == PV)
        pq = np.flatnonzero(case.kind == PQ)
        resid = float(np.linalg.norm(_mismatch(Ybus, V, _sbus_spec(case, np.abs(V)), np.r_[pv, pq], pq), np.inf))
        ppc_out = getattr(net, "_ppc", None)
        iters = int(ppc_out.get("iterations", 0) or 0) if isinstance(ppc_out, dict) else 0
        log = [
            f"pandapower {self.version}, runpp Newton-Raphson, start datar: konvergen dalam {iters} iterasi; "
            f"galat terhadap persamaan NUSAGRID {fmt_e(resid)} pu."
        ]
        return RawSolution(True, V, iters, resid, log)

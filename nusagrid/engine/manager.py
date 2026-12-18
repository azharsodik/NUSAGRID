"""Manajer mesin: memilih mesin, membangun rencana hitung, menjalankan solver per pulau, menyusun hasil.

Lapisan antarmuka hanya perlu memanggil `run_power_flow`. Mesin lain dapat didaftarkan pada `ENGINES`
selama memenuhi antarmuka kecil: `id`, `name`, `version`, `solver`, `available()` dan `solve(case, tol, max_iter)`.
Mesin yang juga punya `solve_island(isl, net, plan, tol, max_iter)` dipanggil per pulau dengan data per elemen.

Mesin bawaan: pandapower bila terpasang (batas Q pembangkit diberlakukan, hasil dicek silang dengan mesin native),
selain itu mesin native.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

import numpy as np

from ..core.model import Network
from ..core.validate import Issue
from . import pp_pf
from .convert import Plan, build_plan
from .external import PandapowerEngine
from .native import NativeEngine
from .postprocess import assemble
from .schema import PV, EngineError, PowerFlowOptions, PowerFlowResult, RawSolution

ENGINES = {"native": NativeEngine, "pandapower": PandapowerEngine}


def engine_info() -> list:
    """Daftar mesin terdaftar: id, nama, versi, dan ketersediaannya pada komputer ini."""
    out = []
    for key, cls in ENGINES.items():
        eng = cls()
        ok = eng.available()
        out.append({"id": key, "name": eng.name, "version": eng.version if ok else "", "available": ok})
    return out


def get_engine(engine) -> object:
    """Mesin dari id (teks) atau objek yang sudah berupa mesin."""
    if hasattr(engine, "solve"):
        return engine
    cls = ENGINES.get(engine)
    if cls is None:
        raise EngineError(f"Mesin hitung tidak dikenal: {engine}. Pilihan: {', '.join(ENGINES)}.")
    eng = cls()
    if not eng.available():
        raise EngineError(f"Mesin hitung {engine} tidak tersedia pada komputer ini.")
    return eng


def default_engine(opt: PowerFlowOptions) -> str:
    """Mesin bila tidak dipilih: `opt.engine`, lalu pandapower bila terpasang, selain itu native."""
    if opt.engine:
        return opt.engine
    return "pandapower" if PandapowerEngine().available() else "native"


def _pf16(plan: Plan) -> Optional[Issue]:
    """PF16 bila mesin native dipakai sementara batas Q diminta dan ada bus PV yang punya batas Q."""
    if not plan.options.enforce_q_limits:
        return None
    limited = any(
        isl.status == "ready"
        and np.any((isl.case.kind == PV) & (np.isfinite(isl.case.qmin) | np.isfinite(isl.case.qmax)))
        for isl in plan.islands
    )
    if not limited:
        return None
    if PandapowerEngine().available():
        det = (
            "Mesin native tidak memberlakukan batas Q, sehingga pembangkit di bus PV dapat melampaui batasnya. "
            "Pilih mesin pandapower untuk memberlakukan batas Q."
        )
    else:
        det = (
            "Mesin native tidak memberlakukan batas Q, sehingga pembangkit di bus PV dapat melampaui batasnya. "
            "Pasang pandapower dengan perintah pip install pandapower, lalu hitung ulang."
        )
    return Issue("caution", "PF16", "Batas daya reaktif pembangkit tidak diberlakukan", det, "bus", "")


def run_power_flow(
    net: Network,
    year: int,
    options: Optional[PowerFlowOptions] = None,
    engine=None,
    now: Optional[datetime] = None,
) -> PowerFlowResult:
    """Hitung aliran daya seluruh pulau jaringan pada varian `year` dan kembalikan hasil terstruktur.

    engine: id mesin atau objek mesin; None = `default_engine(options)`.
    Model tidak diubah. Hasil memuat temuan (kode PFxx) dan metadata keterlacakan.
    Kegagalan numerik tidak melempar galat: dilaporkan sebagai temuan PF07 pada hasil.
    """
    opt = options or PowerFlowOptions()
    eng = get_engine(engine if engine is not None else default_engine(opt))
    plan = build_plan(net, year, opt)
    raw: dict = {}
    if not plan.blocked:
        per_island = hasattr(eng, "solve_island")
        for isl in plan.islands:
            if isl.status != "ready":
                continue
            try:
                if per_island:
                    sol = eng.solve_island(isl, net, plan, opt.tolerance, opt.max_iter)
                else:
                    sol = eng.solve(isl.case, opt.tolerance, opt.max_iter)
            except EngineError:
                raise
            except Exception as exc:  # mesin eksternal gagal: laporkan, jangan jatuhkan aplikasi
                # pesan mentah hanya di log solver; temuan memakai pesan Indonesia tetap
                sol = RawSolution(
                    False, np.full(isl.case.n, np.nan + 0j), 0, float("nan"),
                    [f"Mesin {eng.id} gagal menghitung pulau ini.", f"Pesan asli: {type(exc).__name__}: {exc}"],
                    None, f"mesin {eng.id} gagal menghitung pulau ini (rincian di log solver)",
                )
            if opt.crosscheck and eng.id != "native" and sol.converged and sol.crosscheck is None:
                # atas kasus terkendali akhir (tap hasil kontrol) bila ada; tidak pernah melempar
                sol.crosscheck = pp_pf.crosscheck(sol.case or isl.case, sol, opt.tolerance, opt.max_iter)
                if sol.crosscheck.get("error"):
                    sol.log.append(f"Cek silang dengan mesin native gagal dijalankan: {sol.crosscheck['error']}")
            raw[isl.index] = sol
        if eng.id == "native":
            pf16 = _pf16(plan)
            if pf16 is not None:
                plan.issues.append(pf16)
    return assemble(plan, net, raw, eng, now)

"""Manajer mesin: memilih mesin, membangun rencana hitung, menjalankan solver per pulau, menyusun hasil.

Lapisan antarmuka hanya perlu memanggil `run_power_flow`. Mesin lain dapat didaftarkan pada `ENGINES`
selama memenuhi antarmuka kecil: `id`, `name`, `version`, `solver`, `available()` dan `solve(case, tol, max_iter)`.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

import numpy as np

from ..core.model import Network
from .convert import build_plan
from .external import PandapowerEngine
from .native import NativeEngine
from .postprocess import assemble
from .schema import EngineError, PowerFlowOptions, PowerFlowResult, RawSolution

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


def run_power_flow(
    net: Network,
    year: int,
    options: Optional[PowerFlowOptions] = None,
    engine="native",
    now: Optional[datetime] = None,
) -> PowerFlowResult:
    """Hitung aliran daya seluruh pulau jaringan pada varian `year` dan kembalikan hasil terstruktur.

    Model tidak diubah. Hasil memuat temuan (kode PF01 sampai PF13) dan metadata keterlacakan.
    Kegagalan numerik tidak melempar galat: dilaporkan sebagai temuan PF07 pada hasil.
    """
    opt = options or PowerFlowOptions()
    eng = get_engine(engine)
    plan = build_plan(net, year, opt)
    raw: dict = {}
    if not plan.blocked:
        for isl in plan.islands:
            if isl.status != "ready":
                continue
            try:
                raw[isl.index] = eng.solve(isl.case, opt.tolerance, opt.max_iter)
            except EngineError:
                raise
            except Exception as exc:  # mesin eksternal gagal: laporkan, jangan jatuhkan aplikasi
                raw[isl.index] = RawSolution(
                    False, np.full(isl.case.n, np.nan + 0j), 0, float("nan"), [f"Mesin {eng.id} gagal: {exc}"], None, f"mesin {eng.id} gagal ({exc})"
                )
    return assemble(plan, net, raw, eng, now)

"""Mode Q PLTS/PLTB pada bus PQ: faktor daya tetap dan kurva Q(V) (deret waktu tahap 3, Ketetapan 3 dan 4).

Konverter (`convert.build_plan`) mengisi `GenSlot.q` (Mvar, injeksi) untuk pembangkit "solar"/"wind" yang tidak
mengatur tegangan: mode "pf" langsung dari P, mode "qv" dari kurva pada V = 1 pu. Q itu dikurangkan dari `qd` bus PQ
seperti P dari `pd`, dan pandapower memakainya sebagai `q_mvar` sgen, sehingga kedua mesin memodelkan hal yang sama.

Q(V) bergantung pada tegangan hasil. Mesin native menyelesaikannya di dalam Newton: `native_qv_case` memberi kasus
dengan `PFCase.qv` (injeksi Q = kurva pada |V| bus, turunannya masuk Jacobian), sehingga satu hitungan cukup. Bila
hitungan itu tidak konvergen (mis. Newton tertahan di sudut kurva), dan untuk pandapower (mulai dari q hasil native),
dipakai putaran luar teredam `solve_qv` di sekitar hitungan satu pulau (aliran daya biasa lewat
`manager.run_power_flow`, dan deret waktu per jam). Kontrol otomatis (batas Q, OLTC, shunt) berjalan di dalam setiap
hitungan. Pulau tanpa pembangkit "qv" tidak memakai jalur ini.
"""
from __future__ import annotations

import dataclasses
import math
from typing import Callable, Optional

import numpy as np

from .schema import PQ, PFCase, RawSolution

QV_TOL_MVAR = 0.01  # selesai bila max |Q kurva(V) - q| <= batas ini
QV_MAX_ITER = 30  # hitungan aliran daya paling banyak per putaran
QV_DAMP = 0.5  # q <- q + QV_DAMP x (Q kurva(V) - q)
Q_TYPES = ("solar", "wind")  # jenis pembangkit yang mengenal mode Q


def pf_q(p: float, pf_g: float) -> float:
    """Q (Mvar, injeksi) pada faktor daya tetap bertanda: + memberi Q, - menyerap Q; |pf_g| = 1 memberi 0."""
    a = abs(float(pf_g))
    if a >= 1.0:
        return 0.0
    return math.copysign(1.0, pf_g) * float(p) * math.tan(math.acos(a))


def qv_curve(v, v1: float, v2: float, qmax: float):
    """Kurva Q(V) dua titik: +qmax bila V <= v1, -qmax bila V >= v2, linear di antaranya. `v` bilangan atau larik."""
    if isinstance(v, np.ndarray):
        return np.clip(qmax * (v1 + v2 - 2.0 * v) / (v2 - v1), -qmax, qmax)
    v = float(v)
    if v <= v1:
        return float(qmax)
    if v >= v2:
        return -float(qmax)
    return float(qmax) * (v1 + v2 - 2.0 * v) / (v2 - v1)


def qv_slots(isl) -> list:
    """Pembangkit Q(V) pulau: [(indeks di `isl.gens`, indeks bus kasus, (v1, v2, qmax Mvar))], urutan model."""
    if not any(s.qv is not None for s in isl.gens):
        return []
    idx = {b: i for i, b in enumerate(isl.bus_ids)}
    return [(k, idx[s.bus], s.qv) for k, s in enumerate(isl.gens) if s.qv is not None]


def apply_q(case: PFCase, isl, q: np.ndarray) -> PFCase:
    """Kasus dengan Q pembangkit bus PQ = `q` (Mvar, sejajar `isl.gens`) menggantikan Q pembangkit yang sudah ada di
    `case.qd` (yaitu `GenSlot.q` pada `isl.gens`). Pembangkit di bus PV/REF tidak berpengaruh."""
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    qd = case.qd.copy()
    for s, qn in zip(isl.gens, q):
        i = idx[s.bus]
        if int(case.kind[i]) == PQ and qn != s.q:
            qd[i] += s.q - float(qn)
    return dataclasses.replace(case, qd=qd)


def with_q(isl, q: np.ndarray):
    """Pulau dengan Q pembangkit `q` (sejajar `isl.gens`): `GenSlot.q` baru dan kasus dengan `qd` yang sesuai."""
    case = apply_q(isl.case, isl, q)
    gens = [s if float(qn) == s.q else dataclasses.replace(s, q=float(qn)) for s, qn in zip(isl.gens, q)]
    return dataclasses.replace(isl, case=case, gens=gens)


class Cancelled(Exception):
    """Hitungan dibatalkan pengguna di dalam putaran Q(V) (`solve_qv` dengan `cancel`)."""


def native_qv_case(case: PFCase, isl, items: list, q: Optional[np.ndarray] = None) -> PFCase:
    """Kasus untuk Newton native dengan Q(V) di dalam iterasi: Q pembangkit `items` (hasil `qv_slots`) di bus PQ
    dikeluarkan dari `qd` dan diganti `PFCase.qv` (kurva pada |V| bus). q: Q pembangkit itu yang kini termuat di
    `case.qd` (Mvar, sejajar `items`; None = `GenSlot.q` pada `isl.gens`, seperti `isl.case`). Pembangkit di bus
    PV/REF tidak berpengaruh (seperti `apply_q`); bila tidak ada yang di bus PQ, `qv` tetap None."""
    qd = case.qd.copy()
    rows = []
    for j, (k, b, (v1, v2, qmax)) in enumerate(items):
        if int(case.kind[b]) != PQ:
            continue
        qd[b] += float(isl.gens[k].q if q is None else q[j])
        rows.append((b, v1, v2, qmax))
    if not rows:
        return case
    bus, v1, v2, qmax = (np.array(c) for c in zip(*rows))
    return dataclasses.replace(case, qd=qd, qv=(bus, v1, v2, qmax))


def item_q(items: list, v: np.ndarray) -> np.ndarray:
    """Q kurva tiap pembangkit Q(V) pada tegangan bus `v` (besaran, pu)."""
    return np.array([qv_curve(float(v[b]), *c) for _, b, c in items])


def solve_qv(
    solve: Callable[[np.ndarray], RawSolution], items: list, q0: np.ndarray,
    cancel: Optional[Callable[[], bool]] = None,
) -> tuple[RawSolution, np.ndarray, bool]:
    """Putaran Q(V) teredam: hitung dengan q, lalu q <- q + QV_DAMP x (Q kurva(V) - q) sampai
    max |Q kurva(V) - q| <= QV_TOL_MVAR, paling banyak QV_MAX_ITER hitungan.

    solve: q (Mvar, sejajar `items`) -> solusi pulau. items: hasil `qv_slots`. q0: q awal.
    Kembalian: (solusi terakhir, q yang dipakai solusi itu, selesai). Hitungan yang tidak konvergen menghentikan
    putaran dengan selesai False: bila sudah ada hitungan konvergen sebelumnya, hasil itu (dan q-nya) yang dipakai;
    bila hitungan pertama gagal, solusi gagal itu dikembalikan (pemanggil melaporkannya seperti biasa).
    cancel: diperiksa sebelum hitungan kedua dan seterusnya; bila True, `Cancelled` dilempar."""
    q = np.asarray(q0, dtype=float).copy()
    sol = None
    good = None  # (solusi, q) konvergen terakhir
    for it in range(QV_MAX_ITER):
        if it and cancel is not None and cancel():
            raise Cancelled
        sol = solve(q)
        if not sol.converged:
            return (good[0], good[1], False) if good is not None else (sol, q, False)
        good = (sol, q)
        target = item_q(items, np.abs(sol.v))
        if float(np.max(np.abs(target - q))) <= QV_TOL_MVAR:
            return sol, q, True
        if it == QV_MAX_ITER - 1:
            break
        q = q + QV_DAMP * (target - q)
    return sol, q, False

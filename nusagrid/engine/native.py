"""Mesin native NUSAGRID: aliran daya AC metode Newton-Raphson.

Koordinat polar, Jacobian analitik berbentuk matriks jarang (scipy), start datar. Bila langkah penuh
tidak konvergen, solver mencoba ulang dengan langkah teredam (pencarian garis). Setiap strategi yang
dicoba tercatat pada log hasil, dan bus dengan galat terbesar dilaporkan sebagai tersangka.

Persamaan:  S_bus = V conj(Ybus V),  galat F = [Re(S - S_spec) di bus PV dan PQ; Im(S - S_spec) di bus PQ].
"""
from __future__ import annotations

import warnings
from typing import Optional

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from .admittance import build_admittance, shift_angles
from .schema import PQ, PV, PFCase, RawSolution, load_at

ENGINE_VERSION = "0.1.0"
NAME = "NUSAGRID Newton-Raphson (native)"


def _sbus_spec(case: PFCase, vm: Optional[np.ndarray] = None) -> np.ndarray:
    """Daya terjadwal per bus (pu): pembangkitan terjadwal dikurangi beban pada besar tegangan `vm` (None = 1 pu).
    Beban berbentuk ZIP: bagian impedansi konstan ikut vm^2 dan bagian arus konstan ikut vm."""
    vm = np.ones(case.n) if vm is None else vm
    load = load_at(case, vm)
    return (np.where(case.kind == PV, case.pg, 0.0) - load.real - 1j * load.imag) / case.base_mva


def _dspec_dvm(case: PFCase, vm: np.ndarray) -> np.ndarray:
    """Turunan S_spec terhadap |V| (pu per pu): -(2 Sz |V| + Si) / base. Nol bila kasus tanpa komponen ZIP."""
    return -((2.0 * (case.pz + 1j * case.qz) * vm) + (case.pi + 1j * case.qi)) / case.base_mva


def _mismatch(Ybus, V, Sspec, pvpq, pq) -> np.ndarray:
    mis = V * np.conj(Ybus @ V) - Sspec
    return np.r_[mis[pvpq].real, mis[pq].imag]


def _jacobian(Ybus, V, pvpq, pq, dspec=None):
    """Jacobian galat daya. dspec: turunan S_spec terhadap |V| per bus (beban ZIP); None = S_spec tidak bergantung V."""
    Ibus = Ybus @ V
    diagV = sparse.diags(V)
    diagIbus = sparse.diags(Ibus)
    diagVnorm = sparse.diags(V / np.abs(V))
    dS_dVm = diagV @ (Ybus @ diagVnorm).conj() + diagIbus.conj() @ diagVnorm
    if dspec is not None:
        dS_dVm = dS_dVm - sparse.diags(dspec)  # galat = S(V) - S_spec(V)
    dS_dVa = 1j * diagV @ (diagIbus - Ybus @ diagV).conj()
    dS_dVa = dS_dVa.tocsr()
    dS_dVm = dS_dVm.tocsr()
    J11 = dS_dVa[pvpq, :][:, pvpq].real
    J12 = dS_dVm[pvpq, :][:, pq].real
    J21 = dS_dVa[pq, :][:, pvpq].imag
    J22 = dS_dVm[pq, :][:, pq].imag
    return sparse.bmat([[J11, J12], [J21, J22]], format="csc")


def _suspect(Ybus, V, Sspec, pvpq, pq, n) -> int:
    mis = V * np.conj(Ybus @ V) - Sspec
    worst = np.zeros(n)
    worst[pvpq] = np.abs(mis[pvpq].real)
    worst[pq] = np.maximum(worst[pq], np.abs(mis[pq].imag))
    return int(np.argmax(worst))


def _newton(Ybus, Sspec, V0, pv, pq, tol, max_iter, damped, dspec=None):
    """Satu rangkaian iterasi. Mengembalikan (V, konvergen, iterasi, galat, alasan_gagal).
    Sspec: larik daya terjadwal tetap, atau fungsi |V| -> daya terjadwal (beban ZIP, dihitung ulang tiap evaluasi,
    termasuk dalam pencarian garis). dspec: fungsi |V| -> turunan S_spec terhadap |V| untuk Jacobian."""
    spec = Sspec if callable(Sspec) else (lambda vm: Sspec)
    pvpq = np.r_[pv, pq]
    npvpq = len(pvpq)
    V = V0.copy()
    F = _mismatch(Ybus, V, spec(np.abs(V)), pvpq, pq)
    norm = float(np.linalg.norm(F, np.inf)) if len(F) else 0.0
    it = 0
    while norm > tol and it < max_iter and npvpq:
        it += 1
        J = _jacobian(Ybus, V, pvpq, pq, dspec(np.abs(V)) if dspec else None)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                dx = splu(J).solve(-F)
        except RuntimeError:
            return V, False, it, norm, "matriks Jacobian singular"
        if not np.all(np.isfinite(dx)):
            return V, False, it, norm, "langkah Newton tidak berhingga"
        Vm, Va = np.abs(V), np.angle(V)
        alpha = 1.0
        while True:
            Va_n, Vm_n = Va.copy(), Vm.copy()
            Va_n[pvpq] += alpha * dx[:npvpq]
            Vm_n[pq] += alpha * dx[npvpq:]
            V_n = Vm_n * np.exp(1j * Va_n)
            F_n = _mismatch(Ybus, V_n, spec(np.abs(V_n)), pvpq, pq)
            norm_n = float(np.linalg.norm(F_n, np.inf))
            if (not damped) or norm_n < (1.0 - 1e-4 * alpha) * norm or alpha <= 1.0 / 64:
                break
            alpha *= 0.5
        V, F, norm = V_n, F_n, norm_n
        if not np.isfinite(norm) or float(np.min(np.abs(V))) < 1e-3:
            return V, False, it, norm, "tegangan runtuh"
    return V, norm <= tol, it, norm, ""


def fmt_e(x: float) -> str:
    """Angka ilmiah gaya Indonesia, mis. 5,5e-14."""
    return f"{x:.1e}".replace(".", ",")


def solve_newton(case: PFCase, tol: float = 1e-8, max_iter: int = 30, adm: Optional[tuple] = None) -> RawSolution:
    """Selesaikan satu kasus. Tidak pernah melempar galat numerik: kegagalan dilaporkan pada hasil.
    adm: (Ybus, Yf, Yt) kasus ini bila sudah dibangun (None = bangun)."""
    adm = adm if adm is not None else build_admittance(case)
    Ybus = adm[0]
    zip_on = bool(np.any(case.pz) or np.any(case.qz) or np.any(case.pi) or np.any(case.qi))
    Sspec = (lambda vm: _sbus_spec(case, vm)) if zip_on else _sbus_spec(case)
    dspec = (lambda vm: _dspec_dvm(case, vm)) if zip_on else None
    pv = np.flatnonzero(case.kind == PV)
    pq = np.flatnonzero(case.kind == PQ)
    va0 = shift_angles(case)
    V0 = np.where(case.kind == PQ, 1.0, case.vm_set) * np.exp(1j * np.radians(va0))
    start = "start datar" if not np.any(va0) else "start datar, sudut awal mengikuti geser fasa trafo"
    log: list = []
    last = None
    for label, damped, iters in (("langkah penuh", False, max_iter), ("langkah teredam (pencarian garis)", True, 2 * max_iter)):
        V, ok, it, norm, why = _newton(Ybus, Sspec, V0, pv, pq, tol, iters, damped, dspec)
        last = (V, it, norm, why)
        if ok:
            log.append(f"Newton-Raphson {label}, {start}: konvergen dalam {it} iterasi, galat maksimum {fmt_e(norm)} pu.")
            return RawSolution(True, V, it, norm, log, admittance=adm)
        reason = why or f"tidak konvergen setelah {it} iterasi"
        log.append(f"Newton-Raphson {label}, {start}: gagal ({reason}; galat maksimum {fmt_e(norm)} pu).")
    V, it, norm, why = last
    pvpq = np.r_[pv, pq]
    suspect = _suspect(Ybus, V, _sbus_spec(case, np.abs(V)), pvpq, pq, case.n) if np.all(np.isfinite(V)) else None
    return RawSolution(False, V, it, norm, log, suspect, why or "tidak konvergen")


class NativeEngine:
    id = "native"
    name = NAME
    solver = "Newton-Raphson koordinat polar, Jacobian analitik jarang, start datar, langkah teredam bila perlu"

    @property
    def version(self) -> str:
        return ENGINE_VERSION

    def available(self) -> bool:
        return True

    def solve(self, case: PFCase, tol: float = 1e-8, max_iter: int = 30) -> RawSolution:
        return solve_newton(case, tol, max_iter)

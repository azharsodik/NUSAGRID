"""Mesin native NUSAGRID: aliran daya AC metode Newton-Raphson.

Koordinat polar, Jacobian analitik berbentuk matriks jarang (scipy), start datar (atau dari tegangan awal yang
diberikan). Batas Q pembangkit diberlakukan dengan mengalihkan bus PV menjadi PQ (dan kembali). Bila langkah penuh
tidak konvergen, solver mencoba ulang dengan langkah teredam (pencarian garis). Beban ZIP dan PLTS/PLTB bermode Q(V)
(`PFCase.qv`) masuk sebagai injeksi yang bergantung |V|, lengkap dengan turunannya pada Jacobian. Setiap strategi yang
dicoba tercatat pada log hasil, dan bus dengan galat terbesar dilaporkan sebagai tersangka.

Persamaan:  S_bus = V conj(Ybus V),  galat F = [Re(S - S_spec) di bus PV dan PQ; Im(S - S_spec) di bus PQ].
"""
from __future__ import annotations

import dataclasses
import warnings
from typing import Optional

import numpy as np
from scipy import sparse
from scipy.sparse import SparseEfficiencyWarning
from scipy.sparse.linalg import MatrixRankWarning, splu

from .admittance import build_admittance, bus_injection, shift_angles
from .schema import PQ, PV, REF, PFCase, RawSolution, load_at

ENGINE_VERSION = "0.1.0"
NAME = "NUSAGRID Newton-Raphson (native)"

# Batas Q: kelebihan Q (Mvar) yang membuat bus PV dialihkan ke PQ, selisih |V| (pu) dari setpoint yang
# mengembalikannya menjadi PV, dan jumlah putaran pengalihan paling banyak.
Q_LIMIT_TOL_MVAR = 1e-4
Q_RELEASE_TOL_PU = 1e-6
Q_MAX_ROUNDS = 10

# Faktorisasi Jacobian yang hampir singular memberi peringatan scipy; kegagalannya sudah ditangani sebagai hasil gagal.
# Saringan tingkat modul (bukan warnings.catch_warnings, yang mengubah keadaan global dan tidak aman di utas latar).
warnings.filterwarnings("ignore", category=MatrixRankWarning)
warnings.filterwarnings("ignore", category=SparseEfficiencyWarning)


def _sbus_spec(case: PFCase, vm: Optional[np.ndarray] = None) -> np.ndarray:
    """Daya terjadwal per bus (pu): pembangkitan terjadwal dikurangi beban pada besar tegangan `vm` (None = 1 pu).
    Beban berbentuk ZIP: bagian impedansi konstan ikut vm^2 dan bagian arus konstan ikut vm."""
    vm = np.ones(case.n) if vm is None else vm
    load = load_at(case, vm)
    spec = (np.where(case.kind == PV, case.pg, 0.0) - load.real - 1j * load.imag) / case.base_mva
    if case.qv is not None:
        spec = spec + 1j * _qv_q(case, vm)[0] / case.base_mva
    return spec


def _qv_q(case: PFCase, vm: np.ndarray) -> tuple:
    """(Q injeksi Q(V) per bus, turunannya terhadap |V|), Mvar dan Mvar per pu. Kurva dua titik `gen_q.qv_curve`:
    +qmax di bawah v1, -qmax di atas v2, linear di antaranya; turunan -2 qmax / (v2 - v1) di [v1, v2] (sisi kurva
    terpotong: nol di luar)."""
    bus, v1, v2, qmax = case.qv
    v = vm[bus]
    slope = -2.0 * qmax / (v2 - v1)
    q = np.clip(qmax * (v1 + v2 - 2.0 * v) / (v2 - v1), -qmax, qmax)
    dq = np.where((v >= v1) & (v <= v2), slope, 0.0)
    return np.bincount(bus, q, case.n), np.bincount(bus, dq, case.n)


def _dspec_dvm(case: PFCase, vm: np.ndarray) -> np.ndarray:
    """Turunan S_spec terhadap |V| (pu per pu): -(2 Sz |V| + Si) / base, ditambah j dQ/d|V| / base pembangkit Q(V).
    Nol bila kasus tanpa komponen ZIP dan tanpa Q(V)."""
    d = -((2.0 * (case.pz + 1j * case.qz) * vm) + (case.pi + 1j * case.qi)) / case.base_mva
    if case.qv is not None:
        d = d + 1j * _qv_q(case, vm)[1] / case.base_mva
    return d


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


def final_case(case: PFCase, limited: dict, q_at: dict) -> PFCase:
    """Kasus dengan tipe bus akhir: bus PV yang mencapai batas Q menjadi PQ dengan injeksi tetap
    P = pg dan Q = q_at[i] (Mvar). Kasus asli tidak diubah."""
    if not limited:
        return case
    kind, pd, qd, pg = case.kind.copy(), case.pd.copy(), case.qd.copy(), case.pg.copy()
    for i in limited:
        i = int(i)
        kind[i] = PQ
        pd[i] -= pg[i]
        pg[i] = 0.0
        qd[i] -= float(q_at[i])
    return dataclasses.replace(case, kind=kind, pd=pd, qd=qd, pg=pg)


def q_at_limit(case: PFCase, limited: dict) -> dict:
    """Q pembangkitan (Mvar) bus yang mencapai batas: batas atas atau bawah bus itu."""
    return {int(i): float(case.qmax[int(i)] if side == "max" else case.qmin[int(i)]) for i, side in limited.items()}


def _switch_q(case: PFCase, V: np.ndarray, adm: tuple, limited: dict) -> dict:
    """Bus yang dibatasi pada putaran berikut (indeks -> "max"/"min"), dari tegangan konvergen `V` kasus dengan
    batasan `limited`. Bus PV yang Q-nya melewati batas dibatasi; bus terbatas yang |V|-nya sudah melewati setpoint
    ke sisi dalam (di atas pada batas maks, di bawah pada batas min) kembali menjadi PV. Semua sekaligus."""
    vm = np.abs(V)
    q = bus_injection(case, V, adm).imag + load_at(case, vm).imag  # Q pembangkitan per bus (Mvar)
    out: dict = {}
    for i in np.flatnonzero(case.kind == PV):
        i = int(i)
        side = limited.get(i)
        if side is None:
            if q[i] > case.qmax[i] + Q_LIMIT_TOL_MVAR:
                out[i] = "max"
            elif q[i] < case.qmin[i] - Q_LIMIT_TOL_MVAR:
                out[i] = "min"
        else:
            over = vm[i] - case.vm_set[i] if side == "max" else case.vm_set[i] - vm[i]
            if over <= Q_RELEASE_TOL_PU:
                out[i] = side
    return out


def solve_newton(
    case: PFCase, tol: float = 1e-8, max_iter: int = 30, adm: Optional[tuple] = None, *,
    v0: Optional[np.ndarray] = None, enforce_q: bool = False,
) -> RawSolution:
    """Selesaikan satu kasus. Tidak pernah melempar galat numerik: kegagalan dilaporkan pada hasil.
    adm: (Ybus, Yf, Yt) kasus ini bila sudah dibangun (None = bangun).
    v0: tegangan awal kompleks per bus (None = start datar); besar tegangan bus PV dan slack tetap dari setpoint.
    enforce_q: berlakukan batas Q. Tiap putaran pengalihan dimulai dari tegangan putaran sebelumnya; hasilnya
    memuat `limited` dan jumlah iterasi semua putaran. Bila putaran habis, `q_unsettled` berisi bus yang belum tuntas."""
    adm = adm if adm is not None else build_admittance(case)
    sol = _solve(case, tol, max_iter, adm, v0)
    if not enforce_q:
        return sol
    limited: dict = {}
    log, iterations, rounds = list(sol.log), sol.iterations, 0
    while sol.converged:  # batasan hanya dinilai dari tegangan yang konvergen
        new = _switch_q(case, sol.v, adm, limited)
        if new == limited:
            break
        if rounds == Q_MAX_ROUNDS:
            sol.q_unsettled = sorted(i for i in set(new) | set(limited) if new.get(i) != limited.get(i))
            log.append(
                f"Pengalihan batas daya reaktif belum tuntas setelah {rounds} putaran; hasil putaran terakhir dipakai."
            )
            break
        rounds += 1
        limited = new
        sol = _solve(final_case(case, limited, q_at_limit(case, limited)), tol, max_iter, adm, sol.v)
        log += sol.log
        iterations += sol.iterations
    if limited:
        ids = ", ".join(case.bus_ids[i] for i in sorted(limited))
        log.append(f"Batas daya reaktif diberlakukan: {len(limited)} bus PV dihitung sebagai PQ ({ids}).")
    sol.log, sol.iterations, sol.limited = log, iterations, limited
    return sol


def _solve(case: PFCase, tol: float, max_iter: int, adm: tuple, v0: Optional[np.ndarray]) -> RawSolution:
    """Newton-Raphson satu kasus bertipe bus tetap: langkah penuh, lalu langkah teredam."""
    Ybus = adm[0]
    # injeksi bergantung |V| (beban ZIP, Q(V)): S_spec dan turunannya dihitung ulang tiap evaluasi
    zip_on = case.qv is not None or bool(np.any(case.pz) or np.any(case.qz) or np.any(case.pi) or np.any(case.qi))
    Sspec = (lambda vm: _sbus_spec(case, vm)) if zip_on else _sbus_spec(case)
    dspec = (lambda vm: _dspec_dvm(case, vm)) if zip_on else None
    pv = np.flatnonzero(case.kind == PV)
    pq = np.flatnonzero(case.kind == PQ)
    va0 = shift_angles(case)
    V0 = np.where(case.kind == PQ, 1.0, case.vm_set) * np.exp(1j * np.radians(va0))
    start = "start datar" if not np.any(va0) else "start datar, sudut awal mengikuti geser fasa trafo"
    if v0 is not None:
        v0 = np.asarray(v0, dtype=complex)
        warm = np.where(case.kind == PQ, v0, case.vm_set * np.exp(1j * np.angle(v0)))
        V0 = np.where(case.kind == REF, V0, warm)
        start = "start dari tegangan awal"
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

    def solve_island(self, isl, cnet, plan, tol: float = 1e-8, max_iter: int = 30) -> RawSolution:
        """Satu pulau dengan batas Q (opsi) serta kendali OLTC dan shunt bertingkat (`native_ctrl`)."""
        from .native_ctrl import solve_controlled  # native_ctrl memakai modul ini

        return solve_controlled(isl, cnet, plan, tol=tol, max_iter=max_iter)

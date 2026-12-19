"""Matriks admitansi dan perhitungan aliran cabang dari tegangan bus (model pi cabang).

Dipakai bersama oleh mesin native dan pascaproses hasil mesin lain, sehingga aliran dan rugi-rugi
selalu dihitung dengan rumus yang sama dari tegangan yang diberikan.
"""
from __future__ import annotations

from typing import Optional

import numpy as np
from scipy import sparse

from .schema import REF, PFCase


def build_admittance(case: PFCase):
    """Kembalikan (Ybus, Yf, Yt) sebagai matriks jarang.

    Cabang dari f ke t dengan admitansi seri ys = 1/(r + jx), pengisian total b, konduktansi total g, dan rasio tap kompleks
    a = tap * exp(j shift) pada sisi f:
        Yff = (ys + (g + jb)/2) / |a|^2     Yft = -ys / conj(a)
        Ytf = -ys / a                 Ytt = ys + (g + jb)/2
    Shunt bus (gs + j bs) per-unit ditambahkan ke diagonal Ybus.
    """
    n, m = case.n, case.nbr
    ysh = (case.gs + 1j * case.bs) / case.base_mva
    if m == 0:
        zero = sparse.csr_matrix((0, n), dtype=complex)
        return sparse.diags(ysh).tocsr().astype(complex), zero, zero.copy()
    ys = 1.0 / (case.r + 1j * case.x)
    a = case.tap * np.exp(1j * np.deg2rad(case.shift))
    ytt = ys + (case.g + 1j * case.b) / 2.0
    yff = ytt / (a * np.conj(a))
    yft = -ys / np.conj(a)
    ytf = -ys / a
    il = np.arange(m)
    rows = np.r_[il, il]
    Yf = sparse.csr_matrix((np.r_[yff, yft], (rows, np.r_[case.f, case.t])), shape=(m, n))
    Yt = sparse.csr_matrix((np.r_[ytf, ytt], (rows, np.r_[case.f, case.t])), shape=(m, n))
    Cf = sparse.csr_matrix((np.ones(m), (il, case.f)), shape=(m, n))
    Ct = sparse.csr_matrix((np.ones(m), (il, case.t)), shape=(m, n))
    Ybus = (Cf.T @ Yf + Ct.T @ Yt + sparse.diags(ysh)).tocsr()
    return Ybus, Yf, Yt


def shift_angles(case: PFCase) -> np.ndarray:
    """Sudut awal tegangan (derajat) yang mengikuti geser fasa trafo, untuk start iterasi.

    Trafo dengan geser fasa (mis. Dyn5 = 150°) memutar sudut seluruh bus di belakangnya. Start datar murni (semua
    sudut nol) jauh dari solusi bila geser itu besar, dan Newton-Raphson dapat runtuh. Sudut awal di sini dihitung
    dengan menelusuri cabang dari bus referensi (pohon lebar-pertama): melewati cabang dari ujung f ke t sudut turun
    sebesar `shift`, dari t ke f naik sebesar `shift`. Bus yang tidak terjangkau tetap nol. Tanpa geser fasa hasilnya
    nol di semua bus, sama dengan start datar.
    """
    n = case.n
    va = np.zeros(n)
    if case.nbr == 0 or not np.any(case.shift != 0.0):
        return va
    adj: list = [[] for _ in range(n)]
    for k in range(case.nbr):
        f, t, s = int(case.f[k]), int(case.t[k]), float(case.shift[k])
        adj[f].append((t, -s))
        adj[t].append((f, s))
    seen = np.zeros(n, dtype=bool)
    queue = [int(i) for i in np.flatnonzero(case.kind == REF)]
    for i in queue:
        seen[i] = True
    while queue:
        i = queue.pop(0)
        for j, ds in adj[i]:
            if not seen[j]:
                seen[j] = True
                va[j] = va[i] + ds
                queue.append(j)
    return va


def branch_flows(case: PFCase, v: np.ndarray, adm: Optional[tuple] = None):
    """Daya kompleks (MVA) di ujung f dan ujung t setiap cabang, bertanda positif ke arah cabang.
    adm: (Ybus, Yf, Yt) yang sudah dibangun untuk kasus ini (None = bangun ulang)."""
    _, Yf, Yt = adm if adm is not None else build_admittance(case)
    if case.nbr == 0:
        return np.zeros(0, dtype=complex), np.zeros(0, dtype=complex)
    sf = v[case.f] * np.conj(Yf @ v) * case.base_mva
    st = v[case.t] * np.conj(Yt @ v) * case.base_mva
    return sf, st


def bus_injection(case: PFCase, v: np.ndarray, adm: Optional[tuple] = None) -> np.ndarray:
    """Daya kompleks (MVA) yang keluar dari tiap bus ke jaringan dan shunt: V conj(Ybus V)."""
    Ybus, _, _ = adm if adm is not None else build_admittance(case)
    return v * np.conj(Ybus @ v) * case.base_mva

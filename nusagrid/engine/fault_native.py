"""Penyelesai gangguan satu titik pada jaringan urutan `FaultCase` (IEC 60909, sumber tegangan ekuivalen c Un/akar 3
di titik gangguan), dengan superposisi kolom Zbus.

1. Tiap matriks Y urutan difaktorkan sekali (`splu`) dan disimpan pada kasus, sehingga gangguan di bus lain pada
   kasus yang sama memakai faktor yang sama. Komponen jaringan urutan nol tanpa shunt ke tanah (termasuk shunt
   kapasitif C0 saluran) dianggap mengambang: Z0 = tak hingga, tidak ikut difaktorkan.
2. Keadaan prafault: solusi jaringan dengan EMF sumber c[k] u[at], u = tegangan tanpa arus yang berputar mengikuti
   geser fasa trafo (sudut 0 di bus gangguan k), ditambah injeksi inverter Ij = -j i_pu (reaktif murni, tertinggal
   dari tegangan busnya). Vth = V1'[k]. Bila geser fasa pada suatu loop tidak saling meniadakan, solusi itu memuat
   arus sirkulasi dan `shift_inconsistent` bernilai True.
3. Arus urutan gangguan dari rumus Fortescue dengan Zf (ohm, dijadikan pu pada basis bus k); tegangan dan arus
   cabang dari kolom Zbus k tiap urutan.
4. `ikss_iec_pu` mengikuti pandapower 3.5.6 `shortcircuit/currents.py` (`_calc_ikss`, `_calc_ikss_1ph`,
   `_current_source_current`): Ik" mesin ditambah Ik" sumber arus sebagai besaran.
Modul ini hanya menghitung; tidak mengenal `Network` dan tidak membuat laporan.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
from scipy import sparse
from scipy.sparse import csgraph
from scipy.sparse.linalg import splu

from .fault_case import FaultCase
from .unbalanced_native import C

KINDS = ("3ph", "2ph", "2ph_g", "1ph")
_SHIFT_TOL = 1e-6  # geser fasa tidak konsisten bila tegangan tanpa beban menyimpang dari u lebih dari ini (relatif)
_SHUNT_TOL = 1e-12  # shunt ke tanah bila |jumlah baris Y0| > toleransi x jumlah |elemen baris|


@dataclass
class FaultSolution:
    i_seq: np.ndarray  # (3,) arus gangguan urutan 0/1/2, pu kompleks (solusi fasor)
    i_abc: np.ndarray  # (3,) arus gangguan fasa a/b/c, pu kompleks
    ikss_iec_pu: float  # Ik" IEC (sumber arus dijumlah sebagai besaran seperti pandapower); 2ph_g: maks |i_abc|
    v_seq: np.ndarray  # (3, n) tegangan urutan bus selama gangguan, pu
    i_f: np.ndarray  # (3, m) arus urutan yang masuk cabang di ujung f, pu
    i_t: np.ndarray  # (3, m) di ujung t
    i_vsrc: np.ndarray  # (3, len(vsources)) arus urutan yang diberikan tiap sumber tegangan ke jaringan
    floating0: bool  # bus gangguan tidak punya jalur urutan nol ke tanah
    shift_inconsistent: bool  # geser fasa trafo pada suatu loop tidak saling meniadakan: ada arus sirkulasi prafault


@dataclass
class _Factors:
    lu: tuple  # (LU Y0 bagian bertanah atau None, LU Y1, LU Y2)
    grounded0: np.ndarray  # (n,) bool: komponen urutan nol bus punya shunt ke tanah
    pos0: np.ndarray  # (n,) indeks bus pada matriks Y0 bertanah, -1 untuk bus mengambang
    u: np.ndarray  # (n,) tegangan prafault tanpa arus per satuan (geser fasa trafo), u[0] = 1
    z_inv: np.ndarray  # (n, len(isources)) kolom Z1 bus inverter
    w: np.ndarray  # (n,) tegangan tanpa beban: Z1 (sum y1 u[at] di bus at sumber), sama dengan u bila konsisten
    shift_inconsistent: bool


def _floating_zero(Y0) -> np.ndarray:
    """(n,) bool: bus yang komponen urutan nolnya punya shunt ke tanah (jumlah baris Y0 tidak nol)."""
    row = np.abs(np.asarray(Y0.sum(axis=1)).ravel())
    scale = np.asarray(abs(Y0).sum(axis=1)).ravel()
    shunt = row > _SHUNT_TOL * scale
    _, label = csgraph.connected_components(abs(Y0), directed=False)
    grounded = np.zeros(label.max() + 1, dtype=bool)
    grounded[label[shunt]] = True
    return grounded[label]


def _flat_profile(case: FaultCase) -> np.ndarray:
    """Tegangan urutan positif tanpa arus (besaran 1, sudut mengikuti geser fasa trafo), bus 0 = 1. Rasio per cabang
    bernama dari Yf1 (cabang seri: Yff Vf + Yft Vt = 0); cabang tersembunyi tanpa baris Yf (trafo step-up mesin)
    dari Y1: Vt/Vf = akar(Y[t, f] / Y[f, t])."""
    Y1, Yf1 = case.Y[1], case.Yf[1].tocsr()
    n = Y1.shape[0]
    ratio = {}
    for r, br in enumerate(case.branches):
        yff, yft = Yf1[r, br.f], Yf1[r, br.t]
        if yft != 0:
            q = -yff / yft
            ratio[(br.f, br.t)], ratio[(br.t, br.f)] = q, 1.0 / q
    u = np.ones(n, dtype=complex)
    Y1r = Y1.tocsr()
    graph = abs(Y1r)
    seen = np.zeros(n, dtype=bool)
    for root in range(n):
        if seen[root]:
            continue
        order, pred = csgraph.breadth_first_order(graph, root, directed=False, return_predecessors=True)
        seen[order] = True
        for node in order[1:]:
            p = pred[node]
            q = ratio.get((p, node))
            if q is None:
                q = np.sqrt(Y1r[node, p] / Y1r[p, node])
            u[node] = u[p] * q
    return u


def _factors(case: FaultCase) -> _Factors:
    cached = getattr(case, "_fault_factors", None)
    if cached is not None:
        return cached
    if not case.vsources:
        raise ValueError("Pulau hanya berisi sumber arus (inverter); tidak ada sumber tegangan untuk hubung singkat.")
    Y0 = case.Y[0]
    n = Y0.shape[0]
    grounded = _floating_zero(Y0)
    idx = np.flatnonzero(grounded)
    pos0 = np.full(n, -1)
    pos0[idx] = np.arange(idx.size)
    lu0 = splu(sparse.csc_matrix(Y0[idx][:, idx])) if idx.size else None
    lu1, lu2 = splu(sparse.csc_matrix(case.Y[1])), splu(sparse.csc_matrix(case.Y[2]))
    if case.isources:
        rhs = np.zeros((n, len(case.isources)), dtype=complex)
        for i, src in enumerate(case.isources):
            rhs[src.at, i] = 1.0
        z_inv = lu1.solve(rhs)
    else:
        z_inv = np.zeros((n, 0), dtype=complex)
    u = _flat_profile(case)
    inj = np.zeros(n, dtype=complex)
    for src in case.vsources:
        inj[src.at] += src.y[1] * u[src.at]
    w = lu1.solve(inj)
    inconsistent = bool(np.max(np.abs(w - u)) > _SHIFT_TOL * np.max(np.abs(u)))
    f = _Factors((lu0, lu1, lu2), grounded, pos0, u, z_inv, w, inconsistent)
    case._fault_factors = f
    return f


def prefault_profile(case: FaultCase) -> np.ndarray:
    """(n,) tegangan urutan positif prafault tanpa arus per satuan (sudut mengikuti geser fasa trafo, bus 0 = 1), sama
    dengan yang dipakai penyelesai. Bagi dengan nilai di bus gangguan untuk acuan sudut 0 di titik gangguan."""
    return _factors(case).u


def _zcol(lu, n: int, k: int) -> np.ndarray:
    e = np.zeros(n, dtype=complex)
    e[k] = 1.0
    return lu.solve(e)


def solve_fault(case: FaultCase, kind: str, zf_ohm: complex = 0j, at: Optional[int] = None) -> FaultSolution:
    """Gangguan `kind` di bus `at` (bawaan `case.fault_bus`) dengan impedansi gangguan `zf_ohm`. ValueError bila
    jenis tidak dikenal atau pulau tanpa sumber tegangan."""
    if kind not in KINDS:
        raise ValueError(f"Jenis gangguan tidak dikenal: {kind}.")
    fx = _factors(case)
    n = case.Y[1].shape[0]
    k = case.fault_bus if at is None else int(at)
    zf = complex(zf_ohm) / (case.kv[k] ** 2 / case.base_mva)
    e = float(case.c[k])
    u = fx.u / fx.u[k]

    # prafault: tegangan ekuivalen c[k] tanpa arus + injeksi inverter tertinggal 90 derajat dari tegangan busnya
    i_inv = np.array([-1j * s.i_pu * u[s.at] for s in case.isources], dtype=complex)
    # solusi jaringan sejati dengan EMF sumber c[k] u[at]; sama dengan c[k] u bila geser fasa konsisten
    v_pre = e * fx.w / fx.u[k] + fx.z_inv @ i_inv
    vth = v_pre[k]

    col = [None, _zcol(fx.lu[1], n, k), _zcol(fx.lu[2], n, k)]
    floating0 = not fx.grounded0[k]
    if not floating0:
        col0 = np.zeros(n, dtype=complex)
        col0[fx.grounded0] = _zcol(fx.lu[0], int(fx.grounded0.sum()), int(fx.pos0[k]))
        col[0] = col0
    z1, z2 = col[1][k], col[2][k]
    z0 = None if floating0 else col[0][k]

    i_seq = np.zeros(3, dtype=complex)
    if kind == "3ph":
        i_seq[1] = vth / (z1 + zf)
    elif kind == "2ph" or (kind == "2ph_g" and floating0):
        i_seq[1] = vth / (z1 + z2 + (zf if kind == "2ph" else 0.0))
        i_seq[2] = -i_seq[1]
    elif kind == "2ph_g":
        zg = z0 + 3.0 * zf
        i_seq[1] = vth / (z1 + z2 * zg / (z2 + zg))
        i_seq[2] = -i_seq[1] * zg / (z2 + zg)
        i_seq[0] = -i_seq[1] * z2 / (z2 + zg)
    elif not floating0:  # 1ph
        i_seq[:] = vth / (z0 + z1 + z2 + 3.0 * zf)
    i_abc = C.T @ i_seq

    v_seq = np.zeros((3, n), dtype=complex)
    v_seq[1] = v_pre
    for s in range(3):
        if col[s] is not None:
            v_seq[s] -= col[s] * i_seq[s]
    i_f = np.array([case.Yf[s] @ v_seq[s] for s in range(3)]).reshape(3, -1)
    i_t = np.array([case.Yt[s] @ v_seq[s] for s in range(3)]).reshape(3, -1)
    i_vsrc = np.zeros((3, len(case.vsources)), dtype=complex)
    for j, src in enumerate(case.vsources):
        y0, y1, y2 = src.y
        i_vsrc[0, j] = -y0 * v_seq[0, src.at0]
        i_vsrc[1, j] = y1 * (e * u[src.at] - v_seq[1, src.at])
        i_vsrc[2, j] = -y2 * v_seq[2, src.at]

    ikss = _ikss_iec(case, kind, fx, u, e, k, zf, z0, z1, z2, i_abc)
    return FaultSolution(i_seq, i_abc, ikss, v_seq, i_f, i_t, i_vsrc, floating0, fx.shift_inconsistent)


def _ikss_iec(case, kind, fx, u, e, k, zf, z0, z1, z2, i_abc) -> float:
    """Ik" IEC pu seperti pandapower: Ik" sumber tegangan (c di bus k, tanpa inverter) + |sum Z1[k, j] Ij| / |Z1[k, k]
    + Zf| sumber arus. Sudut arus inverter: -sudut Z1[j, j] untuk 3ph, -90 derajat untuk 2ph dan 1ph."""
    if kind == "2ph_g":
        return float(np.max(np.abs(i_abc)))
    if kind == "1ph" and z0 is None:
        return 0.0  # tanpa jalur urutan nol tidak ada arus gangguan
    if kind == "3ph":
        ik = abs(e / (z1 + zf))
    elif kind == "2ph":
        ik = np.sqrt(3.0) * abs(e / (z1 + z2 + zf))
    else:
        ik = 3.0 * abs(e / (z0 + z1 + z2 + 3.0 * zf))
    if case.isources:
        ang = np.ones(len(case.isources), dtype=complex)
        for i, s in enumerate(case.isources):
            ang[i] = np.exp(-1j * np.angle(fx.z_inv[s.at, i])) if kind == "3ph" else -1j
        i_inv = np.array([s.i_pu for s in case.isources]) * ang * u[[s.at for s in case.isources]]
        ik += abs(fx.z_inv[k] @ i_inv) / abs(z1 + zf)
    return float(ik)

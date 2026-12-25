"""Hubung singkat IEC 60909 semua bus satu pulau sekaligus pada jaringan urutan `FaultCase`: Ik" tiap jenis gangguan,
arus puncak ip dan arus termal Ith (gangguan 3 fasa), serta arus urutan positif tiap sumber tegangan.

1. Diagonal Zbus tiap urutan dari faktor LU kasus (`fault_native._factors`, dipakai ulang) dengan menyelesaikan blok
   kolom identitas (`_BLOCK` kolom per blok); hanya diagonal yang disimpan, bukan matriks penuh. Bila Y2 = Y1
   transpos (geser fasa trafo berlawanan tanda, selain itu sama), diagonal Z2 = diagonal Z1 tanpa hitungan lagi.
2. Ik" sama dengan `fault_native._ikss_iec` per bus (pandapower 3.5.6 `currents._calc_ikss`, `_calc_ikss_1ph`,
   `_current_source_current`): bagian sumber tegangan c/|Z| ditambah besaran bagian sumber arus (inverter).
   Bus tanpa jalur urutan nol ke tanah: Ik" 1 fasa = 0.
3. Arus sumber tegangan untuk gangguan 3 fasa tanpa Zf di setiap bus memakai baris Z1 di terminal sumber
   (`splu.solve(..., trans="T")`), dengan prafault dan injeksi inverter yang sama dengan `fault_native.solve_fault`.
4. kappa metode C (IEC 60909-0:2016 §8.1.3.3 c), seperti pandapower `kappa._kappa_method_c`): R/X dari diagonal Zbus
   jaringan metode C (`build_fault_case(..., method_c=FC_F)`) dikali fc/f, kappa = 1,02 + 0,98 e^(-3 R/X).
   ip = akar2 (kappa Ik"1 + Ik"2) (`currents._calc_ip`); Ith = (Ik"1 + Ik"2) akar(m + n), n = 1, m seperti
   `currents._calc_ith` dengan m = 0 bila kappa > 1,99. Beda dengan pandapower: frekuensi pada m memakai frekuensi
   sistem (pandapower selalu 50 Hz); untuk sistem 50 Hz hasilnya sama.
Modul ini hanya menghitung; tidak mengenal `Network`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from .fault_case import FaultCase
from .fault_native import KINDS, _factors
from .unbalanced_native import C

FC_F = 0.4  # fc/f metode C, IEC 60909-0:2016 §8.1.3.3 c): 20 Hz / 50 Hz, 24 Hz / 60 Hz (pandapower _kappa_method_c)
KAPPA_M0 = 1.99  # m = 0 bila kappa > 1,99 (pandapower currents._calc_ith)
_BLOCK = 256  # kolom identitas per blok penyelesaian diagonal Zbus (paling banyak)
_TEMP_ELEMS = 2**22  # elemen kompleks per larik sementara (64 MB): batas blok diagonal Zbus dan potongan baris i_src
_SQ2, _SQ3 = np.sqrt(2.0), np.sqrt(3.0)


@dataclass
class AllBus:
    ikss_pu: dict  # jenis gangguan -> (n,) Ik" IEC pu, sama dengan fault_native._ikss_iec per bus
    ikss1_pu: np.ndarray  # (n,) bagian sumber tegangan Ik" 3 fasa: c / |Z1[k, k]|
    ikss2_pu: np.ndarray  # (n,) bagian sumber arus (inverter) Ik" 3 fasa
    z1: np.ndarray  # (n,) Z1[k, k] kompleks pu
    rx_c: Optional[np.ndarray]  # (n,) R/X metode C, sudah dikali fc/f; None tanpa kasus metode C
    kappa: Optional[np.ndarray]  # (n,)
    ip_pu: Optional[np.ndarray]  # (n,)
    ith_pu: Optional[np.ndarray]  # (n,)
    i_src: np.ndarray  # (n, len(vsources)) arus urutan positif tiap sumber tegangan, gangguan 3 fasa tanpa Zf di bus k
    i_inv: np.ndarray  # (n, len(isources)) injeksi arus inverter pada gangguan yang sama (solusi fasor)
    shift_inconsistent: bool


def zbus_diag(lu, n: int, block: Optional[int] = None) -> np.ndarray:
    """(n,) diagonal Zbus = Y^-1 dari faktor LU `lu`, lewat blok kolom identitas. Lebar blok bawaan menyesuaikan n
    agar larik blok n x lebar tidak melebihi sekitar 64 MB (16 sampai 256 kolom)."""
    if block is None:
        block = max(16, min(_BLOCK, _TEMP_ELEMS // max(n, 1)))
    d = np.empty(n, dtype=complex)
    for s in range(0, n, block):
        e = min(n, s + block)
        cols = np.arange(e - s)
        rhs = np.zeros((n, e - s), dtype=complex)
        rhs[s + cols, cols] = 1.0
        d[s:e] = lu.solve(rhs)[s + cols, cols]
    return d


def _same_transposed(A, B) -> bool:
    D = (sparse.csr_matrix(A) - sparse.csr_matrix(B).T).tocsr()
    D.eliminate_zeros()
    return D.nnz == 0


def kappa_c(z_c: np.ndarray, fc_f: float) -> tuple:
    """(R/X x fc/f, kappa) dari diagonal Zbus jaringan metode C. X <= 0 (tidak terjadi pada jaringan pasif) dianggap
    resistif murni: kappa = 1,02."""
    r, x = z_c.real, z_c.imag
    pos = x > 0
    rx = np.full(z_c.shape, np.inf)
    rx[pos] = r[pos] / x[pos] * fc_f
    return rx, 1.02 + 0.98 * np.exp(-3.0 * rx)


def ith_m(kappa: np.ndarray, tk_s: float, f_hz: float) -> np.ndarray:
    """Faktor m efek termal komponen searah (pandapower `currents._calc_ith`): m = (e^(4 f Tk ln(kappa - 1)) - 1)
    / (2 f Tk ln(kappa - 1)), m = 0 bila kappa > 1,99 (termasuk R = 0, kappa = 2) tanpa pembagian dengan nol.
    Tk <= 0 memberi m = 0."""
    m = np.zeros(kappa.shape)
    if not tk_s > 0:  # lama gangguan nol, negatif, atau NaN: tanpa efek termal komponen searah, tanpa 0/0
        return m
    ok = kappa <= KAPPA_M0
    lg = np.log(kappa[ok] - 1.0)  # kappa >= 1,02: ln < 0, tidak nol
    with np.errstate(under="ignore"):
        m[ok] = np.expm1(4.0 * f_hz * tk_s * lg) / (2.0 * f_hz * tk_s * lg)
    return m


def all_bus(case: FaultCase, case_c: Optional[FaultCase], faults: tuple, tk_s: float, f_hz: float) -> AllBus:
    """Ik" semua bus pulau untuk tiap jenis gangguan `faults` (lihat `fault_native.KINDS`) tanpa impedansi gangguan.
    `case_c`: kasus metode C dengan urutan bus yang sama (kappa, ip, Ith); None = tidak dihitung. ValueError bila
    pulau tanpa sumber tegangan, jenis gangguan tidak dikenal, atau kasus metode C tidak cocok."""
    bad = [f for f in faults if f not in KINDS]
    if bad:
        raise ValueError(f"Jenis gangguan tidak dikenal: {', '.join(bad)}.")
    fx = _factors(case)
    n = case.Y[1].shape[0]
    e = np.asarray(case.c, dtype=float)
    u, w = fx.u, fx.w

    z1 = zbus_diag(fx.lu[1], n)
    need2 = any(f in faults for f in ("2ph", "2ph_g", "1ph"))
    need0 = any(f in faults for f in ("2ph_g", "1ph"))
    z2 = None
    if need2:
        z2 = z1 if _same_transposed(case.Y[1], case.Y[2]) else zbus_diag(fx.lu[2], n)
    z0 = np.full(n, np.nan + 0j)
    grounded = fx.grounded0
    if need0 and fx.lu[0] is not None:
        idx = np.flatnonzero(grounded)
        z0[idx] = zbus_diag(fx.lu[0], idx.size)[fx.pos0[idx]]

    # inverter: g = injeksi -j k In u[at] (tertinggal 90 derajat dari tegangan busnya), dibagi u[k] per bus gangguan
    ZI = fx.z_inv  # (n, m) kolom Z1 di bus inverter
    m_inv = len(case.isources)
    at_i = np.array([s.at for s in case.isources], dtype=int)
    i_pu = np.array([s.i_pu for s in case.isources], dtype=float)
    au = np.abs(u)
    if m_inv:
        a3 = np.exp(-1j * np.angle(ZI[at_i, np.arange(m_inv)]))  # 3 fasa: sudut -sudut Z1[j, j]
        inv3 = np.abs(ZI @ (i_pu * a3 * u[at_i])) / au
        inv_q = np.abs(ZI @ (i_pu * -1j * u[at_i])) / au  # 2 fasa dan 1 fasa: -90 derajat
        g = -1j * i_pu * u[at_i]
        i_inv = g[None, :] / u[:, None]
        v_inv = (ZI @ g) / u  # (n,) tegangan prafault di bus k akibat inverter
    else:
        inv3 = inv_q = np.zeros(n)
        i_inv = np.zeros((n, 0), dtype=complex)
        v_inv = np.zeros(n, dtype=complex)
    az1 = np.abs(z1)

    ikss1 = e / az1
    ikss2 = inv3 / az1
    ikss: dict = {}
    for f in faults:
        if f == "3ph":
            ikss[f] = ikss1 + ikss2
        elif f == "2ph":
            ikss[f] = _SQ3 * e / np.abs(z1 + z2) + inv_q / az1
        elif f == "1ph":
            ik = np.zeros(n)
            gnd = grounded
            ik[gnd] = 3.0 * e[gnd] / np.abs(z0[gnd] + z1[gnd] + z2[gnd]) + inv_q[gnd] / az1[gnd]
            ikss[f] = ik
        else:  # 2ph_g: maks |i_abc| solusi fasor, seperti solve_fault
            vth = e * w / u + v_inv
            i_seq = np.zeros((n, 3), dtype=complex)
            fl = ~grounded
            i_seq[fl, 1] = vth[fl] / (z1[fl] + z2[fl])
            i_seq[fl, 2] = -i_seq[fl, 1]
            gd = grounded
            zg, zz2 = z0[gd], z2[gd]
            i1 = vth[gd] / (z1[gd] + zz2 * zg / (zz2 + zg))
            i_seq[gd, 1] = i1
            i_seq[gd, 2] = -i1 * zg / (zz2 + zg)
            i_seq[gd, 0] = -i1 * zz2 / (zz2 + zg)
            ikss[f] = np.max(np.abs(i_seq @ C), axis=1)

    # arus sumber tegangan pada gangguan 3 fasa di bus k: y1 (c u[at] - V1[at]), V1 = prafault - Z1[:, k] I1
    vs = case.vsources
    at_v = np.array([s.at for s in vs], dtype=int)
    y1 = np.array([s.y[1] for s in vs], dtype=complex)
    rhs = np.zeros((n, len(vs)), dtype=complex)
    rhs[at_v, np.arange(len(vs))] = 1.0
    rows = fx.lu[1].solve(rhs, trans="T").T  # (nv, n): baris Z1 di terminal sumber, rows[j, k] = Z1[at_j, k]
    vth3 = e * w / u + v_inv
    i1 = vth3 / z1
    q = ZI[at_v] @ g if m_inv else np.zeros(len(vs), dtype=complex)  # tegangan inverter di terminal sumber
    dw = u[at_v] - w[at_v]  # nol bila geser fasa konsisten
    nv = len(vs)
    i_src = np.empty((n, nv), dtype=complex)
    step = max(1, _TEMP_ELEMS // max(nv, 1))  # potongan baris k: larik sementara <= sekitar 64 MB
    for s in range(0, n, step):
        k = slice(s, min(n, s + step))
        uk = u[k, None]
        i_src[k] = y1[None, :] * ((e[k, None] * dw[None, :] - q[None, :]) / uk + rows[:, k].T * i1[k, None])

    rx = kap = ip = ith = None
    if case_c is not None:
        if case_c.method_c is None or case_c.Y[1].shape != case.Y[1].shape or case_c.buses != case.buses:
            raise ValueError("Kasus metode C tidak cocok dengan kasus hubung singkat.")
        z_c = zbus_diag(splu(sparse.csc_matrix(case_c.Y[1])), n)
        rx, kap = kappa_c(z_c, case_c.method_c)
        ip = _SQ2 * (kap * ikss1 + ikss2)
        ith = (ikss1 + ikss2) * np.sqrt(ith_m(kap, tk_s, f_hz) + 1.0)

    return AllBus(ikss, ikss1, ikss2, z1, rx, kap, ip, ith, i_src, i_inv, fx.shift_inconsistent)

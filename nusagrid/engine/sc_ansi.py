"""Hasil hubung singkat ANSI/IEEE C37 dengan rumus pendekatan tertutup (spec §13.5), gangguan 3 fasa semua bus.

Bukan tabel kurva C37.010/C37.13; hasil berlabel pendekatan. Dihitung pada dua jaringan urutan positif terpisah dari
`fault_case.build_fault_case(..., ansi="x"|"r")`: jaringan X (R = 0) dan jaringan R (X = 0), tanpa faktor c, KT, KS
(E = 1,0 pu; impedansi jaringan luar tetap |Zq| = c maks Un^2 / Sk", IEC 60909-0 pers. (6)). Model tidak punya
motor, jadi jaringan first-cycle dan interrupting sama (generator X"d, faktor 1,0 C37.010; R generator = R stator
nyata X"d / (X/R mesin), X/R mesin dari data pembangkit `xr_g`, bila kosong tipikal 40; bukan R"Gf fiktif IEC).

Per bus gangguan k (X, R = diagonal Zbus jaringan X dan R; X/R tak hingga bila R = 0):
  Isym      = E / X + bagian inverter. Inverter (k x In) dijumlah sebagai besaran seperti Ik" IEC
              (`sc_native.all_bus`): |jumlah_j i_j X[k, j]| / X[k, k] pada jaringan X. Inverter mode grid code:
              i_j = Iq hasil iterasi gangguan 3 fasa di bus k pada jaringan X (`fault_native.iterate_rows`, E = 1,
              tegangan prafault 1 pu, arus tertinggal 90 derajat), berbeda per bus gangguan; tetap sumber jauh.
  First-cycle asimetris rms = Isym1 x akar(1 + 2 e^(-4 pi tau / (X/R))), tau = 0,5 siklus.
  Puncak    = akar2 x Isym1 x (1,02 + 0,98 e^(-3 / (X/R))).
  MF > 1 kV, rating "sym"   = max(1, akar(1 + 2 e^(-4 pi t / (X/R))) / akar(1 + 2 e^(-4 pi t / 17)))
              (X/R uji 17, C37.04/C37.010), t = siklus pisah kontak.
  MF > 1 kV, rating "total" = akar(1 + 2 e^(-4 pi t / (X/R))).
  MF <= 1 kV (C37.13, power circuit breaker tanpa sekring, X/R uji 6,6)
            = max(1, (1 + e^(-pi / (X/R))) / (1 + e^(-pi / 6,6))), dipakai pada arus first-cycle.
  Interrupting = MF x Isym1 + bagian inverter.
  Isym1 = bagian sumber tegangan E / X; bagian inverter tanpa faktor asimetri (seperti ip dan idc IEC).
  MF lokal = MF jauh (konservatif, tanpa kredit peluruhan AC). NACD = jumlah |arus sumber jauh| / jumlah |arus semua
  sumber| (jauh = jaringan luar dan inverter, lokal = mesin sinkron), dilaporkan saja.

Hubung pendek jaringan (`FaultCase.shorts`, elemen yang komponennya nol) ditangani dengan menggabungkan bus: bus yang
terhubung pendek bertegangan sama, bus yang terhubung pendek ke tanah ber-Z = 0. Modul ini hanya menghitung.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from .fault_case import FaultCase
from . import fault_native
from .fault_native import iterate_rows
from .sc_native import zbus_diag

TAU_FIRST_CYCLE = 0.5  # siklus, arus asimetris first-cycle
XR_TEST_HV = 17.0  # X/R uji pemutus > 1 kV berbasis arus simetris (C37.04 / C37.010)
XR_TEST_LV = 6.6  # X/R uji power circuit breaker tanpa sekring <= 1 kV (C37.13)
LV_KV = 1.0  # batas tegangan rendah C37.13 (kV, termasuk)
RATINGS = ("sym", "total")
_SQ2, _SQ3 = np.sqrt(2.0), np.sqrt(3.0)


@dataclass
class AnsiBus:
    x_ohm: float  # X Thevenin jaringan X
    r_ohm: float  # R Thevenin jaringan R
    xr: float  # X/R, inf bila R = 0
    i_sym_ka: float  # E/X + bagian inverter
    i_fc_asym_ka: float  # first-cycle asimetris rms (tau = 0,5 siklus)
    i_peak_ka: float  # first-cycle puncak
    cycles: float  # siklus pisah kontak
    mf: float  # faktor pengali interrupting (atau C37.13 untuk <= 1 kV)
    i_int_ka: float  # MF x E/X + bagian inverter
    nacd: float  # rasio kontribusi sumber jauh
    lv: bool  # bus <= 1 kV (C37.13)
    rating: str  # "sym" | "total"
    converged: bool = True  # iterasi inverter grid code konvergen (True tanpa inverter grid code)
    iterations: int = 0  # iterasi inverter grid code (0 tanpa inverter grid code)
    residual: float = 0.0  # sisa iterasi terakhir, pu


def _groups(n: int, shorts) -> tuple:
    """(g, ng): indeks kelompok per bus setelah hubung pendek digabung, -1 = terhubung pendek ke tanah."""
    parent = list(range(n))
    gnd = [False] * n

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for f, t in shorts:
        a = find(int(f))
        if t < 0:
            gnd[a] = True
            continue
        b = find(int(t))
        if a != b:
            parent[b] = a
            gnd[a] = gnd[a] or gnd[b]
    roots = [find(i) for i in range(n)]
    ids: dict = {}
    g = np.empty(n, dtype=int)
    for i, r in enumerate(roots):
        if gnd[r]:
            g[i] = -1
        else:
            g[i] = ids.setdefault(r, len(ids))
    return g, len(ids)


class _Net:
    """Matriks admitansi urutan positif satu jaringan ANSI setelah penggabungan hubung pendek, terfaktor."""

    def __init__(self, case: FaultCase) -> None:
        n = case.Y[1].shape[0]
        self.n = n
        if case.shorts:
            self.g, self.ng = _groups(n, case.shorts)
            keep = np.flatnonzero(self.g >= 0)
            P = sparse.csr_matrix((np.ones(keep.size), (keep, self.g[keep])), shape=(n, self.ng))
            Y = (P.T @ sparse.csc_matrix(case.Y[1]) @ P).tocsc()
        else:
            self.g, self.ng = np.arange(n), n
            Y = sparse.csc_matrix(case.Y[1])
        self.lu = splu(Y) if self.ng else None

    def diag(self) -> np.ndarray:
        """(n,) diagonal Zbus kompleks; bus terhubung pendek ke tanah: 0."""
        out = np.zeros(self.n, dtype=complex)
        if self.lu is not None:
            d = zbus_diag(self.lu, self.ng)
            ok = self.g >= 0
            out[ok] = d[self.g[ok]]
        return out

    def cols(self, at: np.ndarray, rows: np.ndarray) -> np.ndarray:
        """(len(rows), len(at)) Zbus[rows, at] (jaringan simetris: kolom = baris); hanya baris yang diminta disimpan."""
        out = np.zeros((rows.size, at.size), dtype=complex)
        if self.lu is None or not at.size:
            return out
        ga = self.g[at]
        use = np.flatnonzero(ga >= 0)
        if use.size:
            rhs = np.zeros((self.ng, use.size), dtype=complex)
            rhs[ga[use], np.arange(use.size)] = 1.0
            sol = self.lu.solve(rhs)
            gr = self.g[rows]
            ok = np.flatnonzero(gr >= 0)
            out[np.ix_(ok, use)] = sol[gr[ok]]
        return out


def _asym(xr: np.ndarray, cycles) -> np.ndarray:
    """akar(1 + 2 e^(-4 pi t / (X/R))); X/R tak hingga memberi akar3."""
    with np.errstate(under="ignore"):
        return np.sqrt(1.0 + 2.0 * np.exp(-4.0 * np.pi * np.asarray(cycles, dtype=float) / xr))


def multiplying_factor(xr: np.ndarray, cycles: np.ndarray, rating: list, lv: np.ndarray) -> np.ndarray:
    """MF per baris (lihat docstring modul)."""
    xr = np.asarray(xr, dtype=float)
    sym = np.maximum(1.0, _asym(xr, cycles) / _asym(np.full(xr.shape, XR_TEST_HV), cycles))
    total = _asym(xr, cycles)
    with np.errstate(under="ignore"):
        low = np.maximum(1.0, (1.0 + np.exp(-np.pi / xr)) / (1.0 + np.exp(-np.pi / XR_TEST_LV)))
    is_total = np.array([r == "total" for r in rating], dtype=bool)
    return np.where(lv, low, np.where(is_total, total, sym))


def ansi_all_bus(case_x: FaultCase, case_r: FaultCase, kv, cycles, rating: list, remote,
                 rows: Optional[np.ndarray] = None) -> list:
    """[AnsiBus] per baris. `rows`: indeks bus kasus per baris (bawaan semua bus); `kv`, `cycles`, `rating` per
    baris (bus model yang digabung saklar boleh berbagi baris kasus dengan siklus dan rating sendiri). `remote`:
    (len(vsources),) penanda sumber tegangan jauh (jaringan luar); inverter selalu jauh. ValueError bila kasus tidak
    cocok atau jaringan X tidak punya reaktansi Thevenin positif."""
    if case_x.ansi != "x" or case_r.ansi != "r" or case_x.buses != case_r.buses:
        raise ValueError("Kasus ANSI jaringan X dan R tidak cocok.")
    if any(t < 0 for _f, t in case_x.shorts):
        raise ValueError("Jaringan X ANSI memiliki sumber tanpa reaktansi.")
    n = case_x.Y[1].shape[0]
    rows = np.arange(n) if rows is None else np.asarray(rows, dtype=int)
    kv = np.asarray(kv, dtype=float)
    cycles = np.asarray(cycles, dtype=float)
    rating = [r if r in RATINGS else "sym" for r in rating]
    remote = np.asarray(remote, dtype=bool)
    if not (kv.shape == cycles.shape == rows.shape and len(rating) == rows.size):
        raise ValueError("kv, siklus, dan rating harus satu nilai per baris.")
    if remote.size != len(case_x.vsources):
        raise ValueError("Penanda sumber jauh harus satu per sumber tegangan.")

    nx, nr = _Net(case_x), _Net(case_r)
    x = nx.diag().imag[rows]
    r = nr.diag().real[rows]
    if not np.all(x > 0):
        raise ValueError("Reaktansi Thevenin jaringan X tidak positif.")

    # arus sumber tegangan pada gangguan di k (E = 1): y_j Z[at_j, k] / Z[k, k], jaringan X murni
    at_v = np.array([v.at for v in case_x.vsources], dtype=int)
    y = np.abs(np.array([v.y[1] for v in case_x.vsources], dtype=complex))
    at_i = np.array([s.at for s in case_x.isources], dtype=int)
    i_inv = np.array([s.i_pu for s in case_x.isources], dtype=float)
    cols = nx.cols(np.concatenate([at_v, at_i]), rows).imag
    xv, xi = cols[:, :at_v.size], cols[:, at_v.size:]
    i_src = y[None, :] * np.abs(xv) / x[:, None]  # (r, nv)
    gc = [i for i, s in enumerate(case_x.isources) if s.mode == "gridcode"]
    its, conv, res = np.zeros(rows.size, dtype=int), np.ones(rows.size, dtype=bool), np.zeros(rows.size)
    if gc:  # arus inverter grid code hasil iterasi gangguan 3 fasa per bus gangguan (baris unik)
        cur, its, conv, res = _gridcode_x(case_x, nx, rows, x, xi, i_inv, gc)
        i2 = np.abs(np.einsum("ij,ij->i", xi, cur)) / x
    else:
        i2 = np.abs(xi @ i_inv) / x if at_i.size else np.zeros(rows.size)
    i1 = 1.0 / x
    far = i_src[:, remote].sum(axis=1) + i2
    total = i_src.sum(axis=1) + i2
    nacd = np.where(total > 0, far / np.where(total > 0, total, 1.0), 0.0)

    with np.errstate(divide="ignore"):
        xr = np.where(r > 0, x / np.where(r > 0, r, 1.0), np.inf)
    lv = kv <= LV_KV
    with np.errstate(under="ignore"):
        kp = 1.02 + 0.98 * np.exp(-3.0 / xr)
    mf = multiplying_factor(xr, cycles, rating, lv)
    base = case_x.base_mva / (_SQ3 * kv)
    zb = kv * kv / case_x.base_mva
    i_sym = (i1 + i2) * base
    fc = (i1 * _asym(xr, TAU_FIRST_CYCLE) + i2) * base
    peak = _SQ2 * (i1 * kp + i2) * base
    i_int = (mf * i1 + i2) * base
    return [
        AnsiBus(float(x[i] * zb[i]), float(max(r[i], 0.0) * zb[i]), float(xr[i]), float(i_sym[i]), float(fc[i]),
                float(peak[i]), float(cycles[i]), float(mf[i]), float(i_int[i]), float(nacd[i]), bool(lv[i]),
                rating[i], bool(conv[i]), int(its[i]), float(res[i]))
        for i in range(rows.size)
    ]


def _gridcode_x(case_x: FaultCase, nx: _Net, rows: np.ndarray, x: np.ndarray, xi: np.ndarray, i_inv: np.ndarray,
                gc: list) -> tuple:
    """Besaran arus tiap inverter (baris, inverter) untuk Isym ANSI: k x In untuk mode IEC, Iq hasil iterasi gangguan
    3 fasa di bus baris itu untuk mode grid code, pada jaringan X murni (Z = jX, E = 1, tanpa geser fasa: Z simetris).
    Mengembalikan (arus, iterations, converged, residual) per baris."""
    uniq, first, inv = np.unique(rows, return_index=True, return_inverse=True)
    src = [case_x.isources[i] for i in gc]
    iec = [i for i in range(len(case_x.isources)) if i not in set(gc)]
    at_g = np.array([s.at for s in src], dtype=int)
    r, g = uniq.size, len(gc)
    zc = 1j * xi[first][:, gc]  # Z[k, at_j] = Z[at_j, k]
    zgg = 1j * nx.cols(at_g, at_g).imag
    z1 = 1j * x[first]
    # prafault E = 1 ditambah tegangan akibat injeksi inverter IEC -j k In (Z I = X k In)
    base_at = np.ones((r, g), dtype=complex)
    base_k = np.ones(r, dtype=complex)
    if iec:
        i_e = -1j * i_inv[iec]
        at_e = np.array([case_x.isources[i].at for i in iec], dtype=int)
        base_at += ((1j * nx.cols(at_e, at_g).imag) @ i_e)[None, :]
        base_k += (1j * xi[first][:, iec]) @ i_e
    ones = np.ones((r, g), dtype=complex)
    x0 = np.broadcast_to(-1j * i_inv[gc], (r, g)).astype(complex)
    cur1, _x2, its, conv, res = iterate_rows(
        "3ph", np.zeros(r, dtype=bool), np.zeros(r, dtype=complex), z1, z1, 0.0, base_at, base_k, zgg, zc,
        zc, None, None, None, ones, ones, x0, src, fault_native._MAX_ITER,
    )
    cur = np.empty((r, len(case_x.isources)))
    cur[:, iec] = i_inv[iec][None, :]
    cur[:, gc] = np.abs(cur1)  # -j Iq: besaran Iq
    return cur[inv], its[inv], conv[inv], res[inv]

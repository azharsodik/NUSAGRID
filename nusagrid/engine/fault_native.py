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
5. Inverter mode "gridcode" (spesifikasi §9, §13.4): arus reaktif Iq = min(k_q dV, k) In, dV = max(0, |V1pre| - |V1|)
   di terminal, V1pre = tegangan prafault jaringan tanpa injeksi inverter (c u, tanpa beban); I1 = -j Iq u/|u| (arah
   tetap pada sudut tegangan prafault terminal, sama dengan mode IEC; hanya besaran Iq yang diiterasi); urutan negatif
   opsional sebagai admitansi induktif y2 = -j k2 In, I2 = -y2 V2, dipotong agar |I1| + |I2| <= k In
   (`gridcode_current`). Karena V bergantung pada arus
   inverter, arus diselesaikan dengan iterasi titik tetap dengan redaman adaptif di atas faktor LU yang sama (lihat
   `_iterate`):
     x = (I1, I2) kompleks tiap inverter gridcode; x0 = (-j k In u[at], 0) = injeksi mode IEC; a = ALPHA0 = 1.
     ulangi it = 1.._MAX_ITER: V(x) dari superposisi (prafault + gangguan) -> f = gridcode_current(V);
       sisa r = max |f - x|; r <= TOL max(1, maks k In) -> konvergen (x dipakai, iterations = it); selain itu
       bila r > r sebelumnya, atau langkah d = f - x berbalik arah terhadap langkah sebelumnya (Re sum d conj(d_prev)
       < 0: lompatan melewati titik tetap, osilasi), a <- max(ALPHA_MIN, a / 2); x <- x + a d (iterasi pertama:
       x1 = f(x0)).
     tidak konvergen: x yang terakhir dievaluasi dipakai (tanpa langkah redaman terakhir) bersama sisanya r,
     converged = False, iterations = _MAX_ITER.
   Arus gangguan urutan memakai tegangan Thevenin urutan positif dan negatif (V2' != 0 karena injeksi I2). Ik" (`ikss_iec_pu`):
   besaran ala pandapower hanya untuk inverter mode IEC; mesin dan inverter gridcode lewat solusi fasor.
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
_MAX_ITER = 50  # batas iterasi inverter gridcode (tes boleh menurunkannya)
ALPHA0 = 1.0  # redaman awal iterasi gridcode: x <- x + a (f(x) - x), a mulai 1 (titik tetap biasa)
ALPHA_MIN = 0.125  # a dibagi dua setiap kali sisa membesar, tidak di bawah ini
TOL = 1e-6  # konvergen bila max |f(x) - x| <= TOL x max(1, maks k In) pu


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
    i_inv: np.ndarray = None  # (len(isources),) arus urutan positif yang disuntikkan tiap inverter, pu kompleks
    i_inv2: np.ndarray = None  # (len(isources),) arus urutan negatif (hanya gridcode dengan k2 > 0)
    iterations: int = 0  # iterasi inverter gridcode (0 = tanpa inverter gridcode)
    converged: bool = True
    residual: float = 0.0  # sisa max |f(x) - x| terakhir, pu


@dataclass
class _Factors:
    lu: tuple  # (LU Y0 bagian bertanah atau None, LU Y1, LU Y2)
    grounded0: np.ndarray  # (n,) bool: komponen urutan nol bus punya shunt ke tanah
    pos0: np.ndarray  # (n,) indeks bus pada matriks Y0 bertanah, -1 untuk bus mengambang
    u: np.ndarray  # (n,) tegangan prafault tanpa arus per satuan (geser fasa trafo), u[0] = 1
    z_inv: np.ndarray  # (n, len(isources)) kolom Z1 bus inverter
    w: np.ndarray  # (n,) tegangan tanpa beban: Z1 (sum y1 u[at] di bus at sumber), sama dengan u bila konsisten
    shift_inconsistent: bool
    z2_inv: Optional[np.ndarray] = None  # (n, len(isources)) kolom Z2 bus inverter, dihitung saat pertama diperlukan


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


def _z2_inv(case: FaultCase, fx: _Factors) -> np.ndarray:
    if fx.z2_inv is None:
        n = case.Y[2].shape[0]
        rhs = np.zeros((n, len(case.isources)), dtype=complex)
        for i, src in enumerate(case.isources):
            rhs[src.at, i] = 1.0
        fx.z2_inv = fx.lu[2].solve(rhs)
    return fx.z2_inv


def gridcode_current(v1, v2, u_ang, k, in_pu, k_q, k2, v_pre=1.0):
    """Arus (I1, I2) yang disuntikkan inverter mode gridcode ke jaringan pada tegangan terminal urutan (v1, v2), pu.
    Iq = min(k_q max(0, |v_pre| - |v1|), k) In, `v_pre` = tegangan prafault terminal tanpa injeksi inverter;
    I1 = -j Iq u_ang/|u_ang| (arah tetap pada sudut prafault, tidak bergantung pada sudut v1); I2 = j k2 In v2
    (admitansi induktif y2 = -j k2 In, I2 = -y2 v2), |I2| dipotong ke max(0, k In - |I1|). Fungsi murni; semua argumen
    boleh array numpy yang sebentuk (atau skalar), hasil berbentuk sama."""
    scalar = np.ndim(v1) == 0
    v1, v2 = np.asarray(v1, dtype=complex), np.asarray(v2, dtype=complex)
    u_ang = np.asarray(u_ang, dtype=complex)
    k, in_pu = np.asarray(k, dtype=float), np.asarray(in_pu, dtype=float)
    unit = np.broadcast_to(u_ang / np.abs(u_ang), v1.shape)
    lim = k * in_pu
    iq = np.minimum(k_q * np.maximum(0.0, np.abs(v_pre) - np.abs(v1)), k) * in_pu
    i1 = -1j * iq * unit
    i2 = 1j * k2 * in_pu * v2
    room = np.maximum(0.0, lim - iq)
    a2 = np.abs(i2)
    i2 = np.where(a2 > room, i2 * np.divide(room, a2, out=np.zeros_like(a2), where=a2 > 0), i2)
    if scalar:
        return complex(i1), complex(i2)
    return i1, i2


def _seq_currents(kind, floating0, vth, z0, z1, z2, zf, vth2=0j) -> np.ndarray:
    """Arus gangguan urutan (3,) dari tegangan Thevenin urutan positif `vth` (dan negatif `vth2`, hanya dari injeksi
    urutan negatif inverter gridcode) dan impedansi Thevenin urutan di bus gangguan."""
    i_seq = np.zeros(3, dtype=complex)
    if vth2 == 0:  # rumus asli tanpa perubahan: hasil mode IEC (dan gridcode tanpa urutan negatif) identik bit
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
        return i_seq
    # V_s = V_s' - z_s I_s (V0' = 0)
    if kind == "3ph":
        i_seq[1] = vth / (z1 + zf)
    elif kind == "2ph" or (kind == "2ph_g" and floating0):
        i_seq[1] = (vth - vth2) / (z1 + z2 + (zf if kind == "2ph" else 0.0))
        i_seq[2] = -i_seq[1]
    elif kind == "2ph_g":  # V1 = V2, V0 - V1 = 3 Zf I0, I0 + I1 + I2 = 0
        zg = z0 + 3.0 * zf
        v = (vth / z1 + vth2 / z2) / (1.0 / z1 + 1.0 / z2 + 1.0 / zg)
        i_seq[1] = (vth - v) / z1
        i_seq[2] = (vth2 - v) / z2
        i_seq[0] = -v / zg
    elif not floating0:  # 1ph
        i_seq[:] = (vth + vth2) / (z0 + z1 + z2 + 3.0 * zf)
    return i_seq


def solve_fault(case: FaultCase, kind: str, zf_ohm: complex = 0j, at: Optional[int] = None, *,
                _max_iter: Optional[int] = None) -> FaultSolution:
    """Gangguan `kind` di bus `at` (bawaan `case.fault_bus`) dengan impedansi gangguan `zf_ohm`. ValueError bila
    jenis tidak dikenal atau pulau tanpa sumber tegangan. `_max_iter` (privat, untuk tes) membatasi iterasi gridcode;
    bawaan `_MAX_ITER`."""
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

    gc = [i for i, s in enumerate(case.isources) if s.mode == "gridcode"]
    if not gc:
        i_seq = _seq_currents(kind, floating0, vth, z0, z1, z2, zf)
        i_inv2 = np.zeros(len(case.isources), dtype=complex)
        v_pre2 = None
        iterations, converged, residual = 0, True, 0.0
    else:
        neg = kind != "3ph" and any(case.isources[i].k2 > 0 for i in gc)  # 3ph: tanpa tegangan urutan negatif
        z2_inv = _z2_inv(case, fx) if neg else None
        i_inv, i_inv2, iterations, converged, residual = _iterate(
            case, kind, fx, u, e, k, zf, z0, z1, z2, floating0, col, i_inv, gc, z2_inv,
            _MAX_ITER if _max_iter is None else int(_max_iter),
        )
        v_pre = e * fx.w / fx.u[k] + fx.z_inv @ i_inv
        vth = v_pre[k]
        v_pre2 = z2_inv @ i_inv2 if neg else None
        i_seq = _seq_currents(kind, floating0, vth, z0, z1, z2, zf, 0j if v_pre2 is None else v_pre2[k])
    i_abc = C.T @ i_seq

    v_seq = np.zeros((3, n), dtype=complex)
    v_seq[1] = v_pre
    if v_pre2 is not None:
        v_seq[2] = v_pre2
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

    if not gc:
        ikss = _ikss_iec(case, kind, fx, u, e, k, zf, z0, z1, z2, i_abc)
    else:
        ikss = _ikss_gridcode(case, kind, fx, u, e, k, zf, z0, z1, z2, floating0, i_abc, i_inv, i_inv2, gc,
                              None if v_pre2 is None else _z2_inv(case, fx)[k])
    return FaultSolution(i_seq, i_abc, ikss, v_seq, i_f, i_t, i_vsrc, floating0, fx.shift_inconsistent,
                         i_inv, i_inv2, iterations, converged, residual)


def _iterate(case, kind, fx, u, e, k, zf, z0, z1, z2, floating0, col, i_inv, gc, z2_inv, max_iter):
    """Iterasi titik tetap arus inverter gridcode (lihat docstring modul, butir 5). Hanya baris bus inverter gridcode
    dan bus gangguan yang dihitung tiap iterasi. Mengembalikan (i_inv, i_inv2, iterations, converged, residual):
    i_inv lengkap (inverter IEC tetap), i_inv2 (len(isources),)."""
    src = [case.isources[i] for i in gc]
    at = np.array([s.at for s in src])
    rows = np.append(at, k)
    iec = [i for i in range(len(case.isources)) if i not in set(gc)]
    base1 = e * fx.w[rows] / fx.u[k] + fx.z_inv[np.ix_(rows, iec)] @ i_inv[iec]
    zg1 = fx.z_inv[np.ix_(rows, gc)]
    c1 = col[1][rows]
    zg2 = z2_inv[np.ix_(rows, gc)] if z2_inv is not None else None
    c2 = col[2][rows]
    kk = np.array([s.k for s in src])
    inp = np.array([s.in_pu for s in src])
    kq = np.array([s.k_q for s in src])
    k2 = np.array([s.k2 for s in src]) if zg2 is not None else np.zeros(len(src))
    ua = u[at]
    vpre = e * fx.w[at] / fx.u[k]  # tegangan prafault terminal tanpa injeksi inverter (acuan dV)
    tol = TOL * max(1.0, float(np.max(kk * inp)))
    x1 = i_inv[gc].copy()
    x2 = np.zeros(len(gc), dtype=complex)
    converged, it, r, r_prev, a = False, 0, 0.0, np.inf, ALPHA0
    d1_prev = d2_prev = None
    for it in range(1, max_iter + 1):
        vp1 = base1 + zg1 @ x1
        vp2 = zg2 @ x2 if zg2 is not None else np.zeros(rows.size, dtype=complex)
        iseq = _seq_currents(kind, floating0, vp1[-1], z0, z1, z2, zf, vp2[-1])
        v1 = vp1[:-1] - c1[:-1] * iseq[1]
        v2 = vp2[:-1] - c2[:-1] * iseq[2] if zg2 is not None else np.zeros(len(gc), dtype=complex)
        f1, f2 = gridcode_current(v1, v2, ua, kk, inp, kq, k2, vpre)
        r = float(max(np.max(np.abs(f1 - x1)), np.max(np.abs(f2 - x2))))
        if r <= tol:
            converged = True
            break
        if it == max_iter:  # tidak konvergen: x yang dievaluasi terakhir dipakai, konsisten dengan sisa r
            break
        d1, d2 = f1 - x1, f2 - x2
        # sisa membesar atau langkah berbalik arah (osilasi): redaman diperkuat untuk langkah ini dan berikutnya
        if r > r_prev or (d1_prev is not None and (np.vdot(d1_prev, d1) + np.vdot(d2_prev, d2)).real < 0):
            a = max(ALPHA_MIN, 0.5 * a)
        r_prev, d1_prev, d2_prev = r, d1, d2
        x1 = x1 + a * d1
        x2 = x2 + a * d2
    out1 = i_inv.copy()
    out1[gc] = x1
    out2 = np.zeros(len(case.isources), dtype=complex)
    out2[gc] = x2
    return out1, out2, it, converged, r


def _ikss_gridcode(case, kind, fx, u, e, k, zf, z0, z1, z2, floating0, i_abc, i_inv, i_inv2, gc, z2k) -> float:
    """Ik" pu dengan inverter gridcode: besaran arus gangguan fasor dari sumber tegangan (c di bus k) dan arus
    inverter gridcode hasil iterasi, ditambah sumbangan inverter IEC sebagai besaran seperti `_ikss_iec`."""
    if kind == "2ph_g":
        return float(np.max(np.abs(i_abc)))
    if kind == "1ph" and z0 is None:
        return 0.0
    vth = e + fx.z_inv[k, gc] @ i_inv[gc]
    vth2 = 0j if z2k is None else z2k[gc] @ i_inv2[gc]
    ia = C.T @ _seq_currents(kind, floating0, vth, z0, z1, z2, zf, vth2)
    ik = abs(ia[1]) if kind == "2ph" else abs(ia[0])
    iec = [i for i, s in enumerate(case.isources) if s.mode != "gridcode"]
    if iec:
        ik += _iec_term(case, kind, fx, u, k, zf, z1, iec)
    return float(ik)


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
        ik += _iec_term(case, kind, fx, u, k, zf, z1, list(range(len(case.isources))))
    return float(ik)


def _iec_term(case, kind, fx, u, k, zf, z1, idx) -> float:
    """Sumbangan Ik" inverter mode IEC `idx` sebagai besaran seperti pandapower: |sum Z1[k, j] Ij| / |Z1[k, k] + Zf|,
    sudut arus -sudut Z1[j, j] untuk 3ph, -90 derajat untuk 2ph dan 1ph."""
    src = [case.isources[i] for i in idx]
    ang = np.ones(len(idx), dtype=complex)
    for m, (i, s) in enumerate(zip(idx, src)):
        ang[m] = np.exp(-1j * np.angle(fx.z_inv[s.at, i])) if kind == "3ph" else -1j
    i_inv = np.array([s.i_pu for s in src]) * ang * u[[s.at for s in src]]
    return abs(fx.z_inv[k, idx] @ i_inv) / abs(z1 + zf)

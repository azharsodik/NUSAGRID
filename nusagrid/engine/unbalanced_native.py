"""Solver aliran daya tiga fasa tak seimbang native: Newton-Raphson pada ketiga jaringan urutan sekaligus.

Formulasi
---------
Per-unit memakai basis daya tiga fasa dan tegangan fasa-netral (sama dengan aliran daya seimbang), sehingga
daya tiga fasa = V0 conj(I0) + V1 conj(I1) + V2 conj(I2) dan pada keadaan seimbang hanya urutan positif
yang tersisa. Transformasi Fortescue untuk tegangan dan arus:

    x_a = x0 + x1 + x2,   x_b = x0 + a^2 x1 + a x2,   x_c = x0 + a x1 + a^2 x2,   a = exp(j 120 derajat)

Jaringan urutan positif adalah Ybus aliran daya seimbang (`PFCase`). Jaringan urutan negatif memakai cabang
yang sama ditambah admitansi sumber (mesin sinkron, jaringan luar). Jaringan urutan nol dibangun dari
impedansi urutan nol saluran dan trafo menurut vector group, ditambah jalur pentanahan sumber.

Beban berdaya konstan per fasa (bintang ditanahkan) mengopel ketiga urutan: arus fasa i_p = conj(s_p / v_p),
lalu diuraikan ke urutan. Pembangkit menginjeksi arus urutan positif saja (pembangkit pada bus PQ berdaya
konstan; bus PV memegang |V1| dan P). Persamaan untuk setiap bus dan urutan adalah KCL kompleks

    F = Y V + I_beban(conj V) - I_pembangkit = 0

kecuali urutan positif bus slack (V1 tetap) dan bus PV (P dan |V1| ditetapkan). Jacobian dihitung analitik
dengan turunan Wirtinger: dF/dV = Y (holomorfik) dan dF/dconj(V) dari beban dan pembangkit PQ.

Berbeda dengan iterasi titik tetap antarurutan (pandapower `runpp_3ph`), ketiga urutan diselesaikan dalam
satu sistem Newton, jadi konvergensinya kuadratik dan tidak bergantung pada urutan penyelesaian.

Modul ini hanya mengenal `UBCase` (larik angka), tidak bergantung pada model Network maupun pandapower.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Optional

import numpy as np
from scipy import sparse
from scipy.sparse import csgraph
from scipy.sparse.linalg import spsolve

from .admittance import build_admittance
from .schema import PQ, PV, REF, PFCase

A = np.exp(2j * np.pi / 3)
# koefisien fasa (a, b, c) untuk urutan 0, 1, 2: x_p = sum_s C[s, p] x_s
C = np.array([[1, 1, 1], [1, A**2, A], [1, A, A**2]], dtype=complex)
SEQ = 3


@dataclass
class UBCase:
    """Satu pulau jaringan tak seimbang siap dihitung.

    pf       kasus urutan positif (topologi, tipe bus, setpoint, pg bus PV, shunt kapasitor, impedansi cabang).
    s_load   (n, 3) daya beban per fasa a, b, c dalam MW + j Mvar.
    s_gen    (n,) daya pembangkit bus PQ (diinjeksi sebagai arus urutan positif), MW + j Mvar.
    y2_bus   (n,) admitansi shunt urutan negatif sumber (pu).
    y0_bus   (n,) admitansi shunt urutan nol pentanahan sumber (pu).
    z0       (nbr,) impedansi seri urutan nol cabang (pu); NaN = terbuka.
    y0_f, y0_t (nbr,) admitansi shunt urutan nol di ujung f dan t cabang (trafo YNd atau Dyn), pu.
    """

    pf: PFCase
    s_load: np.ndarray
    s_gen: np.ndarray
    y2_bus: np.ndarray
    y0_bus: np.ndarray
    z0: np.ndarray
    y0_f: np.ndarray
    y0_t: np.ndarray

    def __post_init__(self) -> None:
        n, m = self.pf.n, self.pf.nbr
        self.s_load = np.asarray(self.s_load, dtype=complex).reshape(n, 3)
        for name, size in (("s_gen", n), ("y2_bus", n), ("y0_bus", n), ("z0", m), ("y0_f", m), ("y0_t", m)):
            arr = np.asarray(getattr(self, name), dtype=complex)
            if arr.shape != (size,):
                raise ValueError(f"Larik {name} harus memiliki {size} elemen.")
            setattr(self, name, arr)


@dataclass
class UBRaw:
    converged: bool
    v012: np.ndarray  # (3, n) tegangan urutan 0, 1, 2 (pu)
    iterations: int
    residual: float
    floating0: np.ndarray  # (n,) bool: bus pada jaringan urutan nol tanpa pentanahan
    message: str = ""
    log: list = field(default_factory=list)
    lam: float = 1.0  # bagian ketidakseimbangan beban yang terselesaikan (1 = penuh)
    continuation: bool = False  # penyelesaian dicapai lewat kontinuasi


# ------------------------------------------------------------------ matriks jaringan
def zero_seq_admittance(case: UBCase):
    """(Y0bus, Yf0, Yt0) urutan nol: cabang seri yang tidak terbuka, shunt ujung cabang, dan shunt bus."""
    pf = case.pf
    n, m = pf.n, pf.nbr
    closed = np.isfinite(case.z0)
    ys = np.zeros(m, dtype=complex)
    ys[closed] = 1.0 / case.z0[closed]
    yff = ys + case.y0_f
    ytt = ys + case.y0_t
    il = np.arange(m)
    rows = np.r_[il, il]
    Yf = sparse.csr_matrix((np.r_[yff, -ys], (rows, np.r_[pf.f, pf.t])), shape=(m, n))
    Yt = sparse.csr_matrix((np.r_[-ys, ytt], (rows, np.r_[pf.f, pf.t])), shape=(m, n))
    Cf = sparse.csr_matrix((np.ones(m), (il, pf.f)), shape=(m, n))
    Ct = sparse.csr_matrix((np.ones(m), (il, pf.t)), shape=(m, n))
    Y = (Cf.T @ Yf + Ct.T @ Yt + sparse.diags(case.y0_bus)).tocsr()
    return Y, Yf, Yt


def floating_zero(case: UBCase) -> np.ndarray:
    """Bus yang komponen jaringan urutan nolnya tidak punya jalur ke tanah."""
    pf = case.pf
    n = pf.n
    closed = np.isfinite(case.z0)
    adj = sparse.csr_matrix((np.ones(int(closed.sum())), (pf.f[closed], pf.t[closed])), shape=(n, n))
    ncomp, label = csgraph.connected_components(adj, directed=False)
    grounded = np.zeros(ncomp, dtype=bool)
    grounded[label[np.abs(case.y0_bus) > 0]] = True
    grounded[label[pf.f[np.abs(case.y0_f) > 0]]] = True
    grounded[label[pf.t[np.abs(case.y0_t) > 0]]] = True
    return ~grounded[label]


def sequence_networks(case: UBCase):
    Y1, Yf1, Yt1 = build_admittance(case.pf)
    # Urutan negatif: jaringan yang sama, tetapi geser fasa trafo berlawanan tanda (Dyn11 memutar urutan positif -30°
    # dan urutan negatif +30°; sama dengan pandapower). Tanpa geser fasa matriksnya sama dengan urutan positif.
    if case.pf.nbr and np.any(case.pf.shift != 0.0):
        Y2b, Yf2, Yt2 = build_admittance(replace(case.pf, shift=-case.pf.shift))
    else:
        Y2b, Yf2, Yt2 = Y1, Yf1, Yt1
    Y2 = (Y2b + sparse.diags(case.y2_bus)).tocsr()
    Y0, Yf0, Yt0 = zero_seq_admittance(case)
    return (Y0, Y1, Y2), (Yf0, Yf1, Yf2), (Yt0, Yt1, Yt2)


# ------------------------------------------------------------------ arus beban dan pembangkit
def phase_voltages(v012: np.ndarray) -> np.ndarray:
    """(3 fasa, n) dari (3 urutan, n)."""
    return C.T @ v012


def to_sequence(x_abc: np.ndarray) -> np.ndarray:
    """(3 urutan, n) dari (3 fasa, n): x_s = sum_p conj(C[s, p]) x_p / 3."""
    return np.conj(C) @ x_abc / 3.0


def _injections(case: UBCase, v012: np.ndarray):
    """Arus beban dan pembangkit per urutan (3, n) beserta turunannya terhadap conj(V).

    Kembalikan (I, D) dengan I = I_beban - I_pembangkit, dan D[r, s, i] = dI_r,i / dconj(V_s,i).
    """
    pf = case.pf
    base = pf.base_mva
    v_abc = phase_voltages(v012)  # (3, n)
    s_pu = 3.0 * case.s_load.T / base  # (3 fasa, n), per-unit basis S/3 per fasa
    with np.errstate(divide="ignore", invalid="ignore"):
        i_abc = np.where(s_pu != 0, np.conj(s_pu / v_abc), 0.0)
        d_abc = np.where(s_pu != 0, -np.conj(s_pu) / np.conj(v_abc) ** 2, 0.0)  # di_p / dconj(v_p)
    I = to_sequence(i_abc)
    # dI_r/dconj(V_s) = sum_p conj(C[r,p]) / 3 * d_p * conj(C[s,p])
    D = np.einsum("rp,pi,sp->rsi", np.conj(C) / 3.0, d_abc, np.conj(C))
    # pembangkit bus PQ: arus urutan positif conj(s / V1)
    sg = case.s_gen / base
    with np.errstate(divide="ignore", invalid="ignore"):
        ig = np.where(sg != 0, np.conj(sg / v012[1]), 0.0)
        dg = np.where(sg != 0, -np.conj(sg) / np.conj(v012[1]) ** 2, 0.0)
    I[1] -= ig
    D[1, 1] -= dg
    # Bus urutan nol mengambang: solver mengganti persamaan urutan nolnya dengan V0 = 0 (tebakan awal juga 0),
    # jadi arus urutan nol beban di sana tidak dipakai (titik bintang beban mengambang terhadap tanah).
    return I, D


# ------------------------------------------------------------------ solver
def solve_with_continuation(
    case: UBCase, tol: float = 1e-8, max_iter: int = 30, v1_init: Optional[np.ndarray] = None, max_solves: int = 60
) -> UBRaw:
    """Newton langsung; bila gagal, kontinuasi pada ketidakseimbangan beban.

    Beban ditulis s(lam) = s_seimbang + lam (s - s_seimbang). Mulai dari lam = 0 (seimbang, selalu dekat
    penyelesaian aliran daya seimbang), lam dinaikkan dengan langkah adaptif memakai penyelesaian sebelumnya
    sebagai tebakan awal. Bila lam = 1 tercapai, hasilnya penyelesaian sah. Bila langkah mengecil tanpa mencapai
    1, titik operasi yang diminta tidak mempunyai penyelesaian (tegangan fasa terberat runtuh) dan `lam`
    melaporkan bagian ketidakseimbangan terbesar yang masih dapat dilayani.
    """
    raw = solve_unbalanced(case, tol, max_iter, v1_init)
    if raw.converged:
        return raw
    full = case.s_load
    balanced = np.repeat(full.sum(axis=1, keepdims=True) / 3.0, 3, axis=1)
    work = UBCase(case.pf, balanced, case.s_gen, case.y2_bus, case.y0_bus, case.z0, case.y0_f, case.y0_t)
    base_raw = solve_unbalanced(work, tol, max_iter, v1_init)
    if not base_raw.converged:
        raw.lam = 0.0
        raw.message += " Beban yang sama dalam keadaan seimbang pun tidak konvergen."
        return raw
    lam, step, v, best, solves = 0.0, 0.25, base_raw.v012, base_raw, 0
    while lam < 1.0 and step > 1e-3 and solves < max_solves:
        trial = min(1.0, lam + step)
        work.s_load = balanced + trial * (full - balanced)
        r = solve_unbalanced(work, tol, min(max_iter, 12), v)
        solves += 1
        if r.converged:
            lam, v, best = trial, r.v012, r
            step *= 1.5
        else:
            step *= 0.5
    if lam >= 1.0:
        best.continuation = True
        best.lam = 1.0
        best.message = f"Konvergen lewat kontinuasi ({solves} langkah)."
        return best
    raw.lam = lam
    raw.v012 = v  # penyelesaian sah terakhir, untuk diagnosis
    raw.message = (
        f"Tidak ada penyelesaian untuk ketidakseimbangan beban yang diminta: kontinuasi berhenti pada "
        f"{lam * 100:.0f} % ketidakseimbangan, tempat kepekaan tegangan terhadap beban membesar tanpa batas "
        "(titik runtuh tegangan fasa terberat)."
    )
    return raw


def solve_unbalanced(
    case: UBCase, tol: float = 1e-8, max_iter: int = 30, v_init: Optional[np.ndarray] = None
) -> UBRaw:
    """Newton-Raphson langsung. v_init: tegangan urutan positif (n,) atau ketiga urutan (3, n)."""
    pf = case.pf
    n = pf.n
    base = pf.base_mva
    Ys, _, _ = sequence_networks(case)
    Ybig = sparse.block_diag(Ys, format="csr")
    floating0 = floating_zero(case)

    kind = pf.kind
    ref = np.flatnonzero(kind == REF)
    pv = np.flatnonzero(kind == PV)
    pq = np.flatnonzero(kind == PQ)
    # baris persamaan kompleks: urutan 0 (kecuali bus mengambang), semua urutan 2, urutan 1 bus PQ
    zero_rows = np.flatnonzero(~floating0)
    rows_c = np.r_[zero_rows, 2 * n + np.arange(n), n + pq]
    fixed0 = np.flatnonzero(floating0)  # V0 = 0
    unknown = np.setdiff1d(np.arange(SEQ * n), n + ref)
    pos = {k: j for j, k in enumerate(unknown)}

    z = np.zeros(SEQ * n, dtype=complex)
    if v_init is not None and np.ndim(v_init) == 2:
        z[:] = np.asarray(v_init, dtype=complex).reshape(-1)
    else:
        z[n: 2 * n] = pf.vm_set.astype(complex) if v_init is None else np.asarray(v_init, dtype=complex)
    z[n + ref] = pf.vm_set[ref]
    z[np.flatnonzero(floating0)] = 0.0
    pg = pf.pg / base
    vset2 = pf.vm_set**2

    def residual(z):
        v012 = z.reshape(SEQ, n)
        I, D = _injections(case, v012)
        F = Ybig @ z + I.reshape(-1)
        Fpv = F[n + pv]
        g1 = (np.conj(z[n + pv]) * Fpv).real - pg[pv]
        g2 = np.abs(z[n + pv]) ** 2 - vset2[pv]
        r = np.r_[F[rows_c].real, F[rows_c].imag, g1, g2, z[fixed0].real, z[fixed0].imag]
        return r, F, D

    def jacobian(z, F, D):
        # dF/dz = Ybig; dF/dconj(z) = blok per bus dari D
        ii, jj, vv = [], [], []
        for r in range(SEQ):
            for s in range(SEQ):
                ii.append(r * n + np.arange(n))
                jj.append(s * n + np.arange(n))
                vv.append(D[r, s])
        Jzb = sparse.csr_matrix((np.concatenate(vv), (np.concatenate(ii), np.concatenate(jj))), shape=(SEQ * n, SEQ * n))
        Ax = (Ybig + Jzb).tocsc()[:, unknown]  # dF/dRe z
        Ay = (1j * (Ybig - Jzb)).tocsc()[:, unknown]  # dF/dIm z
        Ax, Ay = Ax.tocsr(), Ay.tocsr()
        top = sparse.hstack([Ax[rows_c].real, Ay[rows_c].real])
        mid = sparse.hstack([Ax[rows_c].imag, Ay[rows_c].imag])
        blocks = [top, mid]
        m = len(unknown)
        if len(pv):
            vpv = z[n + pv]
            Cv = sparse.diags(np.conj(vpv))
            g1x = (Cv @ Ax[n + pv]).real.tolil()
            g1y = (Cv @ Ay[n + pv]).real.tolil()
            g2x = sparse.lil_matrix((len(pv), m))
            g2y = sparse.lil_matrix((len(pv), m))
            for k, i in enumerate(pv):
                j = pos[n + i]
                g1x[k, j] += F[n + i].real
                g1y[k, j] += F[n + i].imag
                g2x[k, j] = 2 * vpv[k].real
                g2y[k, j] = 2 * vpv[k].imag
            blocks += [sparse.hstack([g1x, g1y]), sparse.hstack([g2x, g2y])]
        if len(fixed0):
            cols = np.array([pos[k] for k in fixed0])
            e = sparse.csr_matrix((np.ones(len(cols)), (np.arange(len(cols)), cols)), shape=(len(cols), m))
            zero = sparse.csr_matrix((len(cols), m))
            blocks += [sparse.hstack([e, zero]), sparse.hstack([zero, e])]
        return sparse.vstack(blocks).tocsc()

    log = []
    r, F, D = residual(z)
    err = float(np.max(np.abs(r))) if r.size else 0.0
    it = 0
    while err > tol and it < max_iter:
        it += 1
        J = jacobian(z, F, D)
        try:
            with np.errstate(all="ignore"):
                dx = spsolve(J, -r)
        except Exception as exc:  # pragma: no cover - spsolve melempar pada kasus sangat rusak
            return UBRaw(False, z.reshape(SEQ, n), it, err, floating0, f"Jacobian tidak dapat diselesaikan ({exc}).", log)
        if not np.all(np.isfinite(dx)):
            return UBRaw(False, z.reshape(SEQ, n), it, err, floating0, "Jacobian singular.", log)
        m = len(unknown)
        z[unknown] += dx[:m] + 1j * dx[m:]
        r, F, D = residual(z)
        err = float(np.max(np.abs(r)))
        log.append((it, err))
        if not np.isfinite(err):
            break
    ok = bool(np.isfinite(err) and err <= tol)
    msg = "" if ok else (
        f"Tidak konvergen dalam {max_iter} iterasi (galat {err:.2e} pu)." if np.isfinite(err) else "Iterasi divergen."
    )
    return UBRaw(ok, z.reshape(SEQ, n), it, err, floating0, msg, log)


# ------------------------------------------------------------------ hasil cabang
def branch_currents(case: UBCase, v012: np.ndarray):
    """Arus urutan (3, nbr) di ujung f dan t setiap cabang."""
    _, Yf, Yt = sequence_networks(case)
    i_f = np.vstack([Yf[s] @ v012[s] for s in range(SEQ)])
    i_t = np.vstack([Yt[s] @ v012[s] for s in range(SEQ)])
    return i_f, i_t

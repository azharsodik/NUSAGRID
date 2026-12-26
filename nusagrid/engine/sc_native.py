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
5. Arus pemutusan simetris Ib (IEC 60909-0:2016 §9.1.2, pers. (75), q = 1 karena tanpa motor asinkron):
   Ib = |I"k - jumlah_j (|dU"Gj| / c) (1 - mu_j) I"kGj| untuk bagian sumber tegangan, dU"Gj = I"kGj x X"dK,
   X"dK = Im(1 / y1_j) (reaktansi subtransien mesin seperti disusun, termasuk KS, tanpa R"G), mu_j dari x = |I"kGj| / IrG dan tmin (`mu`). Jaringan luar mu = 1. Seperti
   Ik" = Ik"1 + Ik"2, arus mesin I"kGj adalah bagian sumber tegangan saja (superposisi, tanpa bagian akibat injeksi
   inverter `AllBus.i_src_inv`); bagian inverter Ik"2 ditambahkan tanpa reduksi. Bagian sumber tegangan dibatasi
   Ib1 <= Ik"1, jadi Ib <= Ik". Komponen DC idc = akar2 Ik"1 e^(-2 pi f tmin R/X) (pers. (64)), R/X dari jaringan
   metode C komponen DC (`build_fault_case(..., method_c=r, dc=True)`: mesin sinkron dengan R stator nyata, bukan
   R"Gf yang hanya untuk ip, IEC 60909-0 §6.6.1) dengan fc/f menurut f tmin (§4.4: 0,27 / 0,15 / 0,092 / 0,055);
   inverter tanpa komponen DC (sama dengan ip). Ib asimetris = akar(Ib^2 + idc^2).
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
from .typical import GRID_TYPES, INVERTER_TYPES
from .unbalanced_native import C

FC_F = 0.4  # fc/f metode C, IEC 60909-0:2016 §8.1.3.3 c): 20 Hz / 50 Hz, 24 Hz / 60 Hz (pandapower _kappa_method_c)
KAPPA_M0 = 1.99  # m = 0 bila kappa > 1,99 (pandapower currents._calc_ith)
_BLOCK = 256  # kolom identitas per blok penyelesaian diagonal Zbus (paling banyak)
_TEMP_ELEMS = 2**22  # elemen kompleks per larik sementara (64 MB): batas blok diagonal Zbus dan potongan baris i_src
_SQ2, _SQ3 = np.sqrt(2.0), np.sqrt(3.0)
# mu = a + b e^(-c x) per tmin (detik), IEC 60909-0:2016 pers. (70); linear di antara tmin, di luar tabel kurva ujung
MU_CURVES = ((0.02, 0.84, 0.26, 0.26), (0.05, 0.71, 0.51, 0.30), (0.10, 0.62, 0.72, 0.32), (0.25, 0.56, 0.94, 0.38))
MU_X_MIN = 2.0  # mu = 1 bila I"kG / IrG <= 2
# fc/f untuk R/X komponen DC menurut f x tmin (IEC 60909-0:2016 §4.4, metode C): (batas atas f t, fc/f)
IDC_FC_F = ((1.0, 0.27), (2.5, 0.15), (5.0, 0.092), (np.inf, 0.055))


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
    i_src_inv: Optional[np.ndarray] = None  # (n, len(vsources)) bagian i_src akibat injeksi inverter; None tanpa inverter


def zbus_diag(lu, n: int, block: Optional[int] = None, idx: Optional[np.ndarray] = None) -> np.ndarray:
    """(n,) diagonal Zbus = Y^-1 dari faktor LU `lu`, lewat blok kolom identitas. Lebar blok bawaan menyesuaikan n
    agar larik blok n x lebar tidak melebihi sekitar 64 MB (16 sampai 256 kolom). `idx`: hanya elemen diagonal
    pada indeks ini, hasil (len(idx),)."""
    if block is None:
        block = max(16, min(_BLOCK, _TEMP_ELEMS // max(n, 1)))
    at = np.arange(n) if idx is None else np.asarray(idx, dtype=int)
    m = at.size
    d = np.empty(m, dtype=complex)
    for s in range(0, m, block):
        e = min(m, s + block)
        cols = np.arange(e - s)
        rows = at[s:e]
        rhs = np.zeros((n, e - s), dtype=complex)
        rhs[rows, cols] = 1.0
        d[s:e] = lu.solve(rhs)[rows, cols]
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
    i_src_inv = np.empty((n, nv), dtype=complex) if m_inv else None
    step = max(1, _TEMP_ELEMS // max(nv, 1))  # potongan baris k: larik sementara <= sekitar 64 MB
    for s in range(0, n, step):
        k = slice(s, min(n, s + step))
        uk = u[k, None]
        i_src[k] = y1[None, :] * ((e[k, None] * dw[None, :] - q[None, :]) / uk + rows[:, k].T * i1[k, None])
        if m_inv:  # superposisi: bagian inverter (prafault v_inv dan tegangan q di terminal sumber)
            i_src_inv[k] = y1[None, :] * (-q[None, :] / uk + rows[:, k].T * (v_inv[k] / z1[k])[:, None])

    rx = kap = ip = ith = None
    if case_c is not None:
        if case_c.method_c is None or case_c.Y[1].shape != case.Y[1].shape or case_c.buses != case.buses:
            raise ValueError("Kasus metode C tidak cocok dengan kasus hubung singkat.")
        z_c = zbus_diag(splu(sparse.csc_matrix(case_c.Y[1])), n)
        rx, kap = kappa_c(z_c, case_c.method_c)
        ip = _SQ2 * (kap * ikss1 + ikss2)
        ith = (ikss1 + ikss2) * np.sqrt(ith_m(kap, tk_s, f_hz) + 1.0)

    return AllBus(ikss, ikss1, ikss2, z1, rx, kap, ip, ith, i_src, i_inv, fx.shift_inconsistent, i_src_inv)


def mu(x, tmin):
    """Faktor peluruhan mu IEC 60909-0:2016 pers. (70) untuk x = I"kG / IrG dan waktu pisah minimum tmin (detik),
    broadcast. Interpolasi linear di antara kurva 0,02 / 0,05 / 0,10 / 0,25 s; tmin di bawah 0,02 memakai kurva
    0,02, di atas 0,25 kurva 0,25. mu = 1 bila x <= 2, dan tidak lebih dari 1."""
    x = np.asarray(x, dtype=float)
    t = np.clip(np.asarray(tmin, dtype=float), MU_CURVES[0][0], MU_CURVES[-1][0])
    xx = np.where(np.isfinite(x), x, 1e300)  # x tak hingga (Sn nol): kurva menuju a
    with np.errstate(under="ignore"):
        vals = [a + b * np.exp(-c * xx) for _t, a, b, c in MU_CURVES]
    ts = [c[0] for c in MU_CURVES]
    out = vals[-1] * np.ones(np.broadcast(xx, t).shape)
    for i in range(len(ts) - 2, -1, -1):  # segmen [ts[i], ts[i+1]]
        w = (t - ts[i]) / (ts[i + 1] - ts[i])
        seg = vals[i] + (vals[i + 1] - vals[i]) * w
        out = np.where(t <= ts[i + 1], seg, out)
    out = np.where(x <= MU_X_MIN, 1.0, np.minimum(out, 1.0))
    return float(out) if out.ndim == 0 else out


def idc_ratio(f_hz: float, tmin: np.ndarray) -> np.ndarray:
    """fc/f metode C untuk R/X komponen DC per bus menurut f x tmin (IEC 60909-0:2016 §4.4)."""
    ft = f_hz * np.asarray(tmin, dtype=float)
    out = np.full(ft.shape, IDC_FC_F[-1][1])
    for lim, r in reversed(IDC_FC_F[:-1]):
        out[ft < lim] = r
    return out


def source_ratings(case: FaultCase, gens: dict, typ, log) -> tuple:
    """(Sn pu basis sistem, penanda mesin sinkron) per sumber tegangan `case.vsources`. `gens`: id -> Gen model
    hitung. Jaringan luar: bukan mesin sinkron, Sn tidak dipakai (NaN). Sn tipikal dicatat ke `log`."""
    from .pp_net import machine_sn

    nv = len(case.vsources)
    sn = np.full(nv, np.nan)
    sync = np.zeros(nv, dtype=bool)
    for j, v in enumerate(case.vsources):
        g = gens[v.gen]
        if g.tp in GRID_TYPES or g.tp in INVERTER_TYPES:
            continue
        sync[j] = True
        sn[j] = machine_sn(g, typ, log) / case.base_mva
    return sn, sync


def breaking(case: FaultCase, case_c_by_ratio: dict, ab: AllBus, tmin: np.ndarray, f_hz: float, sn_pu: np.ndarray,
             sync: np.ndarray, rows: Optional[np.ndarray] = None) -> tuple:
    """(Ib, idc, Ib asimetris) pu gangguan 3 fasa (lihat docstring modul butir 5). `tmin`: waktu pisah minimum (s)
    per baris; `rows`: indeks bus kasus per baris (bawaan semua bus, `tmin` (n,)); satu bus boleh muncul berkali-kali
    dengan tmin berbeda (bus model yang digabung saklar). `case_c_by_ratio`: fc/f -> kasus metode C dengan urutan bus
    yang sama dan disusun dengan `dc=True`, untuk setiap rasio `idc_ratio(f_hz, tmin)`. `sn_pu`, `sync`: `source_ratings`."""
    n = case.Y[1].shape[0]
    rows = np.arange(n) if rows is None else np.asarray(rows, dtype=int)
    tmin = np.asarray(tmin, dtype=float)
    if tmin.shape != rows.shape:
        raise ValueError("tmin harus satu nilai per baris.")
    ikss1, ikss2 = ab.ikss1_pu[rows], ab.ikss2_pu[rows]

    # Ib: reduksi mu hanya pada mesin sinkron (jaringan luar dan inverter mu = 1)
    ib1 = ikss1.copy()
    sj = np.flatnonzero(np.asarray(sync, dtype=bool))
    if sj.size:
        # superposisi seperti Ik" = Ik"1 + Ik"2: arus sumber tegangan tanpa bagian akibat inverter
        isv = ab.i_src[rows] if ab.i_src_inv is None else ab.i_src[rows] - ab.i_src_inv[rows]
        ig = isv[:, sj]  # (r, s) I"kGj
        ivs = isv.sum(axis=1)  # fasor bagian sumber tegangan, |ivs| = Ik"1 bila geser fasa konsisten
        xdk = np.array([(1.0 / case.vsources[j].y[1]).imag for j in sj])  # X"dK pers. (75), tanpa R"G
        aig = np.abs(ig)
        snj = np.asarray(sn_pu, dtype=float)[sj]
        with np.errstate(divide="ignore"):
            x = np.where(snj > 0, aig / np.where(snj > 0, snj, 1.0), np.inf)
        dk = aig * xdk[None, :] / case.c[rows, None] * (1.0 - mu(x, tmin[:, None]))
        red = (dk * ig).sum(axis=1)
        aivs = np.abs(ivs)
        ok = aivs > 0
        ib1[ok] = np.minimum(ikss1[ok], ikss1[ok] * np.abs(ivs[ok] - red[ok]) / aivs[ok])
    ib = ib1 + ikss2

    # idc dengan R/X metode C per rasio fc/f yang dibutuhkan
    ratio = idc_ratio(f_hz, tmin)
    rx = np.empty(rows.size)
    for r in np.unique(ratio):
        cc = case_c_by_ratio.get(float(r))
        if cc is None or cc.method_c is None or abs(cc.method_c - r) > 1e-12 or cc.buses != case.buses or not cc.dc:
            raise ValueError(f"Kasus metode C fc/f = {r} tidak ada atau tidak cocok.")
        sel = ratio == r
        uniq, inv = np.unique(rows[sel], return_inverse=True)
        z_c = zbus_diag(splu(sparse.csc_matrix(cc.Y[1])), n, idx=uniq)
        rx[sel] = kappa_c(z_c, float(r))[0][inv]
    with np.errstate(under="ignore", over="ignore"):
        idc = _SQ2 * ikss1 * np.exp(-2.0 * np.pi * f_hz * tmin * rx)
    return ib, idc, np.sqrt(ib**2 + idc**2)

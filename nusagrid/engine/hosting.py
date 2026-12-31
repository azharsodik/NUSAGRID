"""Kapasitas tampung: MW PLTS dan MW beban terbesar yang bisa ditambahkan di satu bus tanpa melanggar kriteria.

Persiapan memakai ulang deret waktu (`timeseries.prepare_period`), sehingga jam t identik dengan deret waktu. Tambahan
di bus b masuk ke `hour_case` lewat `add` dan ikut neraca pro rata pembangkit pengatur (spec §12.1).

Modul ini menyediakan jam kandidat (`candidates`), evaluasi satu titik (`evaluate`), penyaringan linear dari Jacobian
kasus dasar (`screen`: perkiraan MW dan jam pembatas per bus), pencarian per bus (`search`: sekan pada margin dari perkiraan
atau bagi dua, cek monoton di jam pembatas, verifikasi di semua jam kandidat), dan studi lengkap
(`run_hosting_capacity`: pilihan bus, bus dilewati, temuan HC01-HC06, asumsi, ringkasan; kriteria hubung singkat
PLTS opsional dari `hosting_sc`). `candidates` dan `evaluate`
tidak mengubah dan tidak membaca keadaan per jam pulau deret waktu (`_Isl.q_last`, `state`, `last_v`, `last_in`,
`ops`, `y_refs`): Q(V), keadaan kendali awal, dan tegangan awal diberikan eksplisit dari `Candidate`, sehingga hasilnya
tidak bergantung pada urutan evaluasi. Satu-satunya isi pulau yang ditulis adalah tembolok admitansi per keadaan
kendali (`_Isl.cache`), yang isinya ditentukan keadaan itu saja.

Kasus dasar setiap kandidat mulai dari posisi tap dan tingkat shunt tercatat model dan start datar; evaluasi di
kandidat itu mulai dari keadaan kendali dan tegangan hasil dasarnya (spec §12.3). BESS jadwal mengikuti profil
jadwalnya pada jam itu dibatasi daya (tanpa SOC); BESS pangkas diam 0 MW (spec §12.6). Pembatasan produksi deret
waktu tidak dipakai.

Modul ini tanpa Qt.
"""
from __future__ import annotations

import dataclasses
import math
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Callable, Optional

import numpy as np
from scipy.sparse.linalg import splu

from ..core.constants import SEVERITY_RANK
from ..core.model import Network
from ..core.profiles import TYPICAL, assigned, hour_label, hourly, lookup
from ..core.topology import Winding
from ..core.validate import Issue
from ..fmt import fm
from . import gen_q
from .admittance import branch_flows, build_admittance
from .gen_q import pf_q, qv_curve
from .native import _dspec_dvm, _jacobian, _sbus_spec, final_case, q_at_limit, solve_newton
from .native_ctrl import solve_controlled
from .postprocess import branch_loading, model_hash
from .schema import PQ, PV, ControlState, PFCase, PowerFlowOptions, RawSolution, load_at
from .timeseries import Period, TimeSeriesOptions, _Isl, hour_case, prepare_period

# Kode temuan kapasitas tampung: kode -> (tingkat, arti singkat).
RULES = {
    "HC01": ("info", "Profil tipikal dipakai untuk memilih jam kandidat"),
    "HC02": ("caution", "Elemen sudah melanggar di kasus dasar"),
    "HC03": ("caution", "Jam kandidat tidak konvergen di kasus dasar"),
    "HC04": ("info", "Kapasitas tampung mencapai batas atas pencarian"),
    "HC05": ("info", "Bus dilewati"),
    "HC06": ("caution", "Kriteria hubung singkat tidak dinilai"),
}

K_HOURS = 6  # jumlah jam kandidat bawaan
RES_MW = 0.1  # resolusi mutlak (MW)
RES_REL = 0.01  # resolusi relatif terhadap hasil
MONO_POINTS = 8  # cek monoton: titik merata di (0, P)
BASE_TOL_V = 0.005  # pu: elemen yang sudah melanggar dinilai melanggar bila memburuk lebih dari ini
BASE_TOL_LOAD = 1.0  # poin persen
P_MAX_FACTOR = 2.0  # batas atas = faktor x jumlah rating MVA cabang tersambung
P_MAX_NO_RATING = 1000.0  # MW, bila tanpa rating
STEP_PCT = 3.0  # perubahan tegangan saat lepas (persen)
SCREEN_COLS = 256  # bus per blok penyelesaian penyaringan (batas memori)
SKIP_FACTOR = 3.0  # kandidat dilewati di cek nol bila perkiraan linearnya >= faktor x titik uji

# Kode kriteria, urutan pelaporan (`ORDER`), dan labelnya.
V_HIGH = "v_high"
V_LOW = "v_low"
THERMAL = "thermal"
STEP = "step"
DIVERGE = "diverge"
SC = "sc"
ORDER = (DIVERGE, V_HIGH, V_LOW, THERMAL, STEP, SC)
CRIT_TEXT = {
    "v_high": "Tegangan tinggi",
    "v_low": "Tegangan rendah",
    "thermal": "Pembebanan",
    "step": "Perubahan tegangan saat lepas",
    "diverge": "Tidak konvergen",
    "sc": "Arus hubung singkat",
}
KINDS = ("pv", "load")
LEVEL_LABEL = "Level tetap"


@dataclass
class HostingOptions:
    """Opsi studi kapasitas tampung. `kinds`: jenis tambahan ("pv", "load"). `mode`: "profile" (jam kandidat dari
    profil) atau "level" (satu keadaan: beban x `level_pv` untuk PLTS atau `level_load` untuk beban). `buses`: id bus
    (None = semua), `kv`: hanya bus pada tegangan itu. `pf_pv` dan `pf_load`: faktor daya tambahan (bertanda seperti
    `gen_q.pf_q`; beban positif = induktif). Batas None = dari `pf.limits`. `p_max`: batas atas pencarian (MW; None =
    bawaan). `screen`: penyaringan linear sebelum pencarian penuh. `workers`: jumlah proses (0 = otomatis: satu proses
    untuk studi kecil, proses ganda untuk studi besar; hasilnya identik). `sc`: kriteria hubung singkat (hanya PLTS;
    `hosting_sc`): Ik" 3 fasa tiap bus pulau <= (1 + `sc_rise_pct`/100) x dasar dan <= `Bus.ib`."""

    kinds: tuple = ("pv",)
    mode: str = "profile"
    k_hours: int = K_HOURS
    level_pv: float = 0.3
    level_load: float = 1.0
    buses: Optional[tuple] = None
    kv: Optional[float] = None
    pf_pv: float = 1.0
    pf_load: float = 0.95
    v_min: Optional[float] = None
    v_max: Optional[float] = None
    thermal: Optional[float] = None
    use_v: bool = True
    use_thermal: bool = True
    use_step: bool = True
    step_pct: float = STEP_PCT
    p_max: Optional[float] = None
    screen: bool = True
    workers: int = 0
    sc: bool = False
    sc_rise_pct: float = 10.0
    pf: PowerFlowOptions = field(default_factory=PowerFlowOptions)


@dataclass
class Candidate:
    """Satu jam kandidat satu pulau dan satu jenis tambahan, dengan kasus dasarnya (tanpa tambahan).

    `row`: baris `Period.P` (-1 = level tetap). `f`: nilai profil per kolom `Period.P`. `base`: solusi dasar; `base_case`:
    kasus dasar (terkendali bila ada kendali, sebelum batas Q); `base_v`: tegangan kompleks dasar per bus kasus;
    `base_load`: pembebanan dasar (%) sejajar `isl.branches` (NaN = tanpa rating); `state`: keadaan kendali dasar
    (None = tanpa kendali). `scale`: produksi atau beban tambahan per MW kapasitas pada jam itu (profil PLTS bawaan
    atau profil beban bawaan model pada baris itu; level tetap: 1 untuk PLTS, `level_load` untuk beban). `qv`: Q
    pembangkit Q(V) dasar (sejajar `_Isl.qv_items`; None bila tidak ada), awal putaran Q(V) cadangan. `period`:
    persiapan asal kandidat (rencana dan opsi aliran daya untuk hitungan). `ids`: (id bus model per bus pulau sejajar
    `pr.in_bus`, kunci cabang sejajar `isl.branches`), dibangun sekali per pulau dan dibagi semua kandidatnya."""

    row: int
    label: str
    f: np.ndarray
    base: Optional[RawSolution]
    base_case: object
    base_v: np.ndarray
    base_load: np.ndarray
    state: Optional[ControlState]
    scale: float = 1.0
    qv: Optional[np.ndarray] = None
    period: Optional[Period] = field(default=None, repr=False, compare=False)
    ids: Optional[tuple] = field(default=None, repr=False, compare=False)


@dataclass
class Check:
    """Hasil evaluasi satu titik. `ok`: tidak ada kriteria yang dilanggar. `crit`: kriteria pertama yang dilanggar
    (urutan `ORDER`), `element`: id bus model atau kunci cabang deret waktu ("line:L1", "trafo3:T:hv") dengan
    pelanggaran terbesar dalam kriteria itu, `value`: nilainya (pu, % rating, atau % perubahan tegangan). `v`:
    tegangan kompleks hasil per bus kasus pulau (None bila tidak konvergen). `margin`: kelebihan per elemen terhadap
    batasnya, dalam poin persen (tegangan: % pu; pembebanan: poin % rating; lepas: %), negatif = di dalam batas, NaN =
    tidak dinilai (tanpa rating, atau kasus lepas tidak dihitung); blok per kriteria aktif dengan susunan tetap
    (tegangan tinggi, tegangan rendah per bus pulau, pembebanan per cabang, lepas per bus pulau). None bila tidak
    konvergen. Elemen pertama yang nolnya terlewati adalah pelanggaran pertama, jadi pencarian memakainya untuk sekan
    per elemen."""

    ok: bool
    crit: Optional[str] = None
    element: Optional[str] = None
    value: Optional[float] = None
    v: Optional[np.ndarray] = None
    margin: Optional[np.ndarray] = field(default=None, repr=False, compare=False)


@dataclass
class KindResult:
    """Kapasitas tampung satu jenis di satu bus. `status`: "ok", "upper" (mencapai batas atas; `mw` = batas atas), atau
    "zero". `crit`, `element`, `value`: pelanggaran pertama yang membatasi; `row` dan `hour_label`: jam pembatas.
    Kriteria hubung singkat (`crit` "sc"): `element` = bus pembatas, `value` = Ik" kA di bus itu, `row` = -1,
    `hour_label` = "—"; P_sc di bawah `RES_MW` memberi "zero" (mw 0), seperti pelanggaran di titik uji resolusi."""

    mw: Optional[float]
    status: str
    crit: Optional[str]
    element: Optional[str]
    row: int
    hour_label: str
    value: Optional[float] = None


@dataclass
class HostingBus:
    """Hasil satu bus. `skip`: alasan dilewati ("bus slack", "tak berenergi", "pulau tak siap") atau None."""

    id: str
    name: str
    kv: float
    island: int
    pv: Optional[KindResult] = None
    load: Optional[KindResult] = None
    skip: Optional[str] = None


@dataclass
class HostingResult:
    """Hasil studi kapasitas tampung. `meta`: opsi (asdict), model_hash, engine "native", elapsed. `summary`: jumlah bus
    dihitung dan dilewati, median, terkecil, dan terbesar per jenis."""

    year: int
    options: HostingOptions
    buses: list
    issues: list = field(default_factory=list)
    assumptions: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    summary: dict = field(default_factory=dict)


# ------------------------------------------------------------------ profil tambahan
def _column(net, kind: str, elem, year: int, start: int, hours: int) -> np.ndarray:
    """Nilai per jam periode profil yang `timeseries._prepare` berikan pada elemen `elem` tanpa profil sendiri
    (dinormalkan bila maksimumnya di atas 1, seperti `prof_col`)."""
    pid = assigned(net, kind, elem)[0]
    vals = hourly(lookup(net, pid), year)
    peak = float(vals.max())
    if peak > 1.0:
        vals = vals / peak
    return vals[start:start + hours]


def pv_column(period: Period, net) -> np.ndarray:
    """Nilai per jam periode profil PLTS bawaan untuk pembangkit PLTS baru tanpa `prof` (`GEN_DEFAULT["solar"]`,
    milik model dulu lalu tipikal), pu kapasitas terpasang."""
    elem = SimpleNamespace(tp="solar", prof=None, bs_mode=None)  # assigned -> GEN_DEFAULT["solar"]
    return _column(net, "gen", elem, period.res.year, period.start, period.hours)


def load_column(period: Period, net) -> np.ndarray:
    """Nilai per jam periode profil beban bawaan model (`load_prof`, atau tipikal bawaan) untuk beban baru tanpa
    `prof`, pu beban puncak."""
    return _column(net, "load", SimpleNamespace(prof=None), period.res.year, period.start, period.hours)


def bess_p(pr: _Isl, f: np.ndarray) -> np.ndarray:
    """P BESS berstrategi pada jam dengan nilai profil `f` (MW, + buang, sejajar `pr.bats`): jadwal = profil jadwal x
    daya, dibatasi daya, tanpa SOC; pangkas dan BESS diam = 0 MW (spec §12.6)."""
    p = np.zeros(len(pr.bats))
    for i, b in enumerate(pr.bats):
        if b.mode == "jadwal" and not b.idle and b.prof_col >= 0:
            p[i] = min(max(float(f[b.prof_col]) * b.mw, -b.mw), b.mw)
    return p


# ------------------------------------------------------------------ hitungan satu keadaan
def _q0(pr: _Isl) -> Optional[np.ndarray]:
    """Q awal pembangkit Q(V) dari model (`GenSlot.q`), bukan `pr.q_last` yang berubah per jam."""
    if not pr.qv_items:
        return None
    return np.array([pr.isl.gens[k].q for k, _, _ in pr.qv_items])


def _solve(pr: _Isl, per: Period, f: np.ndarray, add: Optional[tuple], v0: Optional[np.ndarray],
           state0: Optional[ControlState], q0: Optional[np.ndarray]) -> tuple:
    """(solusi, kasus yang diselesaikan, q Q(V) atau None) pulau pada nilai profil `f` dengan tambahan `add`.
    Awal hangat `v0` lalu start datar; kendali mulai dari `state0` (None = posisi tercatat). Q(V) seperti
    `timeseries._solve_hour`: di dalam Newton dulu, lalu putaran cadangan `gen_q.solve_qv` mulai dari `q0`."""
    pf = per.pf
    tol, max_iter, enforce_q = pf.tolerance, pf.max_iter, bool(pf.enforce_q_limits)
    pb = bess_p(pr, f)
    if pr.ctrl:
        def solve(case, v):
            return solve_controlled(pr.isl, per.cnet, per.plan, case, tol, max_iter, state0=state0, v0=v,
                                    adm_cache=pr.cache)
    else:
        def solve(case, v):
            return solve_newton(case, tol, max_iter, pr.adm, v0=v, enforce_q=enforce_q)

    def warm_then_flat(case, v):
        sol = solve(case, v)
        if not sol.converged and v is not None:
            sol = solve(case, None)
        return sol

    if not pr.qv_items:
        case = hour_case(pr, f, pb, None, None, add)[0]
        return warm_then_flat(case, v0), case, None
    zero = np.zeros(len(pr.qv_items))
    case = gen_q.native_qv_case(hour_case(pr, f, pb, zero, None, add)[0], pr.isl, pr.qv_items, zero)
    sol = warm_then_flat(case, v0)
    if sol.converged:
        return sol, case, gen_q.item_q(pr.qv_items, np.abs(sol.v))
    warm = [v0]

    def solve_q(qv):
        s = warm_then_flat(hour_case(pr, f, pb, qv, None, add)[0], warm[0])
        if s.converged:
            warm[0] = s.v
        return s

    sol, qv, _done = gen_q.solve_qv(solve_q, pr.qv_items, q0, None)
    return sol, hour_case(pr, f, pb, qv, None, add)[0], qv


def _outcome(pr: _Isl, sol: RawSolution, case: PFCase) -> tuple:
    """(kasus akhir sebelum batas Q, admitansinya, |V| per bus kasus, pembebanan % sejajar `isl.branches`)."""
    cs = sol.case if sol.case is not None else case
    adm = sol.admittance if sol.admittance is not None else build_admittance(cs)
    sf, st = branch_flows(cs, sol.v, adm)
    return cs, adm, np.abs(sol.v), branch_loading(pr.isl, cs, sf, st)


def _added(kind: str, mw: float, scale: float, opt: HostingOptions) -> tuple:
    """(P, Q) injeksi tambahan (MW, Mvar): PLTS = +P dengan Q faktor daya; beban = -P dan -Q (induktif menyerap)."""
    p = float(mw) * float(scale)
    if kind == "pv":
        return p, pf_q(p, opt.pf_pv)
    return -p, -pf_q(p, opt.pf_load)


# ------------------------------------------------------------------ jam kandidat
def _level_f(period: Period, pr: _Isl, kind: str, opt: HostingOptions) -> np.ndarray:
    """Nilai profil level tetap: level jenis itu di kolom beban pulau, faktor ketersediaan jenis pembangkit di kolom
    pembangkit berprofil; kolom lain (termasuk profil jadwal BESS) 0."""
    f = np.zeros(period.P.shape[1])
    avail = period.pf.availability
    for j, s in enumerate(pr.isl.gens):
        if pr.gcol[j] >= 0:
            f[pr.gcol[j]] = float(avail.get(s.tp, 1.0))
    f[pr.lcol] = opt.level_pv if kind == "pv" else opt.level_load
    return f


def _net_loads(period: Period, pr: _Isl) -> np.ndarray:
    """`timeseries._net_load` untuk setiap baris `period.P` sekaligus: beban pulau (P pada 1 pu) dikurangi P PLTS/PLTB
    berprofil pulau."""
    P = period.P
    load = P[:, pr.lcol] @ pr.lmw
    if len(pr.ren):
        load = load - P[:, pr.gcol[pr.ren]] @ pr.gmw[pr.ren]
    return load


def _rows(period: Period, pr: _Isl, kind: str, opt: HostingOptions, col: np.ndarray) -> list:
    """Baris kandidat mode profil (spec §7.2), terurut, tanpa duplikat."""
    P, k = period.P, max(0, int(opt.k_hours))
    net = _net_loads(period, pr)
    if kind == "pv":
        idx = np.flatnonzero(col >= 0.5 * float(col.max()))
        pick = idx[np.argsort(net[idx], kind="stable")[:k]]
        extra = int(np.argmax(col))
    else:
        pick = np.argsort(-net, kind="stable")[:k]
        extra = int(np.argmax(P[:, pr.lcol] @ pr.lmw))  # beban puncak pulau
    return sorted({int(r) for r in pick} | {extra})


def candidates(period: Period, pr: _Isl, kind: str, opt: HostingOptions,
               failed: Optional[list] = None, cancel: Optional[Callable[[], bool]] = None) -> list:
    """Jam kandidat pulau `pr` untuk jenis `kind` ("pv"/"load") dengan kasus dasarnya. Kandidat yang dasarnya tidak
    konvergen dibuang dan dicatat (baris, label) di `failed` bila diberikan (HC03). Keadaan pulau tidak berubah.
    `cancel()` diperiksa sebelum setiap kasus dasar; bila True, melempar `gen_q.Cancelled`."""
    year = period.res.year
    if opt.mode == "level":
        items = [(-1, LEVEL_LABEL, _level_f(period, pr, kind, opt), 1.0 if kind == "pv" else float(opt.level_load))]
    else:
        col = pv_column(period, period.cnet) if kind == "pv" else load_column(period, period.cnet)
        items = [(r, hour_label(year, period.start + r), period.P[r], float(col[r]))
                 for r in _rows(period, pr, kind, opt, col)]
    out = []
    q0 = _q0(pr)
    ids = _ids(period, pr)
    for row, label, f, scale in items:
        if cancel is not None and cancel():
            raise gen_q.Cancelled()
        sol, case, qv = _solve(pr, period, f, None, None, None, q0)
        if not sol.converged:
            if failed is not None:
                failed.append((row, label))
            continue
        cs, _adm, _vm, load = _outcome(pr, sol, case)
        out.append(Candidate(row, label, np.asarray(f), sol, cs, sol.v, load, sol.state, scale, qv, period, ids))
    return out


def _ids(period: Period, pr: _Isl) -> tuple:
    """(id bus model sejajar `pr.in_bus`, kunci cabang sejajar `isl.branches`) sebagai larik objek."""
    return (np.asarray(period.res.bus_ids, dtype=object)[pr.out_bus],
            np.asarray(period.res.branch_keys, dtype=object)[pr.out_br])


# ------------------------------------------------------------------ evaluasi satu titik
def _worst(excess: np.ndarray, values: np.ndarray, ids) -> Optional[tuple]:
    """(id, nilai) elemen dengan pelanggaran terbesar (excess > 0), atau None."""
    bad = np.flatnonzero(np.nan_to_num(excess, nan=-np.inf) > 0.0)
    if not len(bad):
        return None
    i = int(bad[np.argmax(excess[bad])])
    return ids[i], float(values[i])


def _without(cs: PFCase, sol: RawSolution, vm: np.ndarray, bus: int, p: float, q: float) -> PFCase:
    """Kasus sesaat setelah PLTS tambahan lepas (spec §12.1): tap, shunt, dispatch, dan status Q kasus dengan PLTS
    ditahan (Q(V) ditahan pada Q hasil), lalu injeksi tambahan dikembalikan; bus slack menanggung selisih."""
    if cs.qv is not None:
        b, v1, v2, qmax = cs.qv
        cs = dataclasses.replace(cs, qd=cs.qd - np.bincount(b, qv_curve(vm[b], v1, v2, qmax), cs.n), qv=None)
    c0 = final_case(cs, sol.limited, q_at_limit(cs, sol.limited))
    pd, qd = c0.pd.copy(), c0.qd.copy()
    pd[bus] += p
    qd[bus] += q
    return dataclasses.replace(c0, pd=pd, qd=qd)


def evaluate(pr: _Isl, cand: Candidate, bus: int, kind: str, mw: float, opt: HostingOptions, lims) -> Check:
    """Nilai tambahan `mw` (MW kapasitas; produksi/beban = mw x `cand.scale`) jenis `kind` di bus kasus `bus` pada
    kandidat `cand` (spec §7.3). Aliran daya penuh berawal hangat dari `cand.base_v`, kendali dari `cand.state`, Q(V)
    cadangan dari `cand.qv`. Elemen yang sudah melanggar di dasar dinilai melanggar bila memburuk lebih dari
    `BASE_TOL_V` atau `BASE_TOL_LOAD`. Keadaan pulau tidak berubah."""
    per = cand.period
    p, q = _added(kind, mw, cand.scale, opt)
    sol, case, _qv = _solve(pr, per, cand.f, (int(bus), p, q), cand.base_v, cand.state, cand.qv)
    if not sol.converged:
        return Check(False, DIVERGE)
    cs, adm, vm, load = _outcome(pr, sol, case)
    found: dict = {}
    bus_ids, keys = cand.ids if cand.ids is not None else _ids(per, pr)
    v_min, v_max, lim = _limits(opt, lims)
    blocks: list = []

    def excess(x: np.ndarray, scale: float) -> np.ndarray:
        blocks.append(np.asarray(x, dtype=float) * scale)
        return x

    if opt.use_v:
        v, bv = vm[pr.in_bus], np.abs(cand.base_v)[pr.in_bus]
        hi = np.where(bv > v_max, bv + BASE_TOL_V, v_max)
        lo = np.where(bv < v_min, bv - BASE_TOL_V, v_min)
        found[V_HIGH] = _worst(excess(v - hi, 100.0), v, bus_ids)
        found[V_LOW] = _worst(excess(lo - v, 100.0), v, bus_ids)
    if opt.use_thermal:
        thr = np.where(cand.base_load > lim, cand.base_load + BASE_TOL_LOAD, lim)
        found[THERMAL] = _worst(excess(load - thr, 1.0), load, keys)
    # kasus lepas hanya bila tidak ada pelanggaran dengan PLTS: pelanggaran itu mendahului STEP (`ORDER`), dan kasus
    # lepas yang tidak konvergen dilaporkan sebagai STEP tanpa elemen (ketetapan T2-c)
    if kind == "pv" and opt.use_step and p != 0.0 and all(hit is None for hit in found.values()):
        c0 = _without(cs, sol, vm, int(bus), p, q)
        s0 = solve_newton(c0, per.pf.tolerance, per.pf.max_iter, adm, v0=sol.v, enforce_q=False)
        if not s0.converged:
            return Check(False, STEP, None, None, sol.v)
        v0 = np.abs(s0.v)[pr.in_bus]
        d = np.abs(vm[pr.in_bus] - v0) / v0
        found[STEP] = _worst(excess(d - opt.step_pct / 100.0, 100.0), d * 100.0, bus_ids)
    elif kind == "pv" and opt.use_step:
        blocks.append(np.full(len(pr.in_bus), np.nan))
    margin = np.concatenate(blocks) if blocks else None
    for crit in ORDER:
        hit = found.get(crit)
        if hit is not None:
            return Check(False, crit, hit[0], hit[1], sol.v, margin)
    return Check(True, v=sol.v, margin=margin)


# ------------------------------------------------------------------ pencarian per bus
KIND_TEXT = {"pv": "PLTS", "load": "beban"}
LIST_MAX = 10  # id yang disebut paling banyak pada rincian temuan


def _split_key(key: str) -> tuple:
    """(jenis, id, sisi) id elemen `Check.element`. Kunci cabang dikenali dari awalan "line:", "trafo:", dan "trafo3:"
    (sisi belitan setelah ":" terakhir); selain itu id bus. Id yang memuat ":" tetap utuh."""
    key = str(key)
    kind, sep, rest = key.partition(":")
    if sep and kind in ("line", "trafo") and rest:
        return kind, rest, None
    if sep and kind == "trafo3":
        ident, sep2, side = rest.rpartition(":")
        if sep2 and ident and side in ("hv", "mv", "lv"):
            return kind, ident, side
    return "bus", key, None


def element_text(key: Optional[str]) -> str:
    """Teks tampilan id elemen `Check.element`: id bus apa adanya, id saluran/trafo dari kunci cabang ("line:L2" ->
    "L2"), belitan trafo tiga belitan dengan sisinya ("trafo3:T:hv" -> "T (hv)"). Kosong bila None."""
    if key is None:
        return ""
    _kind, ident, side = _split_key(key)
    return f"{ident} ({side})" if side else ident


def _target(key: str) -> tuple:
    """(jenis, id) sasaran temuan untuk id elemen `Check.element`."""
    kind, ident, _side = _split_key(key)
    return kind, ident


def resolution(mw: float) -> float:
    """Resolusi pencarian di sekitar `mw`: max(`RES_MW`, `RES_REL` x mw)."""
    return max(RES_MW, RES_REL * float(mw))


def p_upper(pr: _Isl, bus: int, opt: HostingOptions) -> float:
    """Batas atas pencarian (MW) di bus kasus `bus`: `opt.p_max` bila diisi; selain itu `P_MAX_FACTOR` x jumlah rating
    MVA cabang pulau yang salah satu ujungnya `bus` (saluran: rating x jumlah sirkuit; trafo dan belitan: Sn), atau
    `P_MAX_NO_RATING` bila tidak ada rating."""
    if opt.p_max is not None:
        return max(0.0, float(opt.p_max))
    case = pr.isl.case
    f, t = np.asarray(case.f), np.asarray(case.t)
    total = sum(float(r) for r, a, b in zip(pr.isl.ratings, f, t) if r and r > 0 and bus in (int(a), int(b)))
    return P_MAX_FACTOR * total if total > 0 else P_MAX_NO_RATING


# ------------------------------------------------------------------ penyaringan linear
def _ends(pr: _Isl, case: PFCase) -> np.ndarray:
    """Ujung cabang yang menentukan pembebanan (`postprocess._branch_mva`), sejajar `isl.branches`: 0 = |S| terbesar
    kedua ujung, 1 = ujung f, 2 = ujung t (belitan trafo tiga belitan: ujung di terminalnya)."""
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    out = np.zeros(len(pr.isl.branches), dtype=int)
    for k, (_, e) in enumerate(pr.isl.branches):
        if isinstance(e, Winding):
            terminal = e.a if e.side == "hv" else e.b
            out[k] = 1 if int(case.f[k]) == idx[terminal] else 2
    return out


def _sensitivity(pr: _Isl, cand: Candidate, buses: np.ndarray, kind: str, opt: HostingOptions,
                 ends: np.ndarray) -> Optional[tuple]:
    """(dV/dP, dpembebanan/dP, jarak ke batas Q bus PV, dQ/dP bus PV) per MW kapasitas tambahan di setiap bus `buses`
    pada kasus dasar kandidat, dari Jacobian dasar yang difaktorkan sekali: |V| pu per MW (n, m), % rating per MW
    (cabang, m; NaN tanpa rating), sisa Q (Mvar) ke batas atas dan bawah per bus PV (2, n_pv), dan Q pembangkitan bus
    PV Mvar per MW (n_pv, m). Tambahan masuk ke neraca seperti `hour_case` (pembangkit pengatur pro rata, turunan satu
    sisi ke arah tambahan); tipe bus akhir kasus dasar (bus PV di batas Q menjadi PQ). None bila Jacobian singular."""
    sol, cs = cand.base, cand.base_case
    fc = final_case(cs, sol.limited, q_at_limit(cs, sol.limited))
    adm = sol.admittance if sol.admittance is not None else build_admittance(cs)
    V = np.asarray(cand.base_v)
    vm = np.abs(V)
    pv, pq = np.flatnonzero(fc.kind == PV), np.flatnonzero(fc.kind == PQ)
    pvpq = np.r_[pv, pq]
    n, npvpq = fc.n, len(pvpq)
    m = len(buses)
    dvm, dload = np.zeros((n, m)), np.full((len(ends), m), np.nan)
    base = fc.base_mva
    q_gen = (V * np.conj(adm[0] @ V)).imag * base + load_at(fc, vm).imag  # Q pembangkitan per bus (Mvar)
    room = np.vstack([fc.qmax[pv] - q_gen[pv], q_gen[pv] - fc.qmin[pv]])
    dq = np.zeros((len(pv), m))
    p1, q1 = _added(kind, 1.0, cand.scale, opt)
    if not npvpq or p1 == 0.0 or not m:
        return dvm, dload, room, dq
    try:
        lu = splu(_jacobian(adm[0], V, pvpq, pq, _dspec_dvm(fc, vm)))
    except RuntimeError:
        return None
    # bagian bersama: pembagian pro rata ulang pembangkit pengatur karena tambahan (tambahan di bus slack: injeksi
    # lokalnya tidak masuk persamaan)
    pb = bess_p(pr, cand.f)
    c0 = hour_case(pr, cand.f, pb, cand.qv, None, None)[0]
    c1 = hour_case(pr, cand.f, pb, cand.qv, None, (pr.ref, p1, q1))[0]
    common = _sbus_spec(c1) - _sbus_spec(c0)
    common[pr.ref] = 0.0
    rhs_common = np.r_[common[pvpq].real, common[pq].imag]
    dqd = c1.qd - c0.qd
    dqd[pr.ref] = 0.0
    pv_pos = np.full(n, -1)
    pv_pos[pv] = np.arange(len(pv))
    row_p = np.full(n, -1)
    row_p[pvpq] = np.arange(npvpq)
    row_q = np.full(n, -1)
    row_q[pq] = npvpq + np.arange(len(pq))
    rating = np.array([r if r else np.nan for r in pr.isl.ratings], dtype=float)
    f, t = np.asarray(fc.f), np.asarray(fc.t)
    _, Yf, Yt = adm
    sf, st = V[f] * np.conj(Yf @ V), V[t] * np.conj(Yt @ V)
    af, at = np.abs(sf), np.abs(st)
    use_f = (ends == 1) | ((ends == 0) & (af >= at))
    s_end = np.where(use_f, sf, st)
    a_end = np.where(use_f, af, at)
    for lo in range(0, m, SCREEN_COLS):
        cols = buses[lo:lo + SCREEN_COLS]
        k = np.arange(len(cols))
        rhs = np.repeat(rhs_common[:, None], len(cols), axis=1)
        sel = row_p[cols] >= 0
        rhs[row_p[cols][sel], k[sel]] += p1 / base
        sel = row_q[cols] >= 0
        rhs[row_q[cols][sel], k[sel]] += q1 / base
        dx = lu.solve(rhs)
        dth = np.zeros((n, len(cols)))
        dth[pvpq] = dx[:npvpq]
        dv = np.zeros((n, len(cols)))
        dv[pq] = dx[npvpq:]
        dvm[:, lo:lo + len(cols)] = dv
        dV = V[:, None] * (dv / vm[:, None] + 1j * dth)
        if len(pv):
            dqi = (dV[pv] * np.conj(adm[0] @ V)[pv][:, None] + V[pv][:, None] * np.conj((adm[0] @ dV)[pv])).imag
            block = dqi * base + dqd[pv][:, None]
            sel = pv_pos[cols] >= 0
            block[pv_pos[cols][sel], k[sel]] -= q1  # tambahan di bus PV itu sendiri: Q-nya ditanggung pembangkit
            dq[:, lo:lo + len(cols)] = block
        if len(f):
            dsf = dV[f] * np.conj(Yf @ V)[:, None] + V[f][:, None] * np.conj(Yf @ dV)
            dst = dV[t] * np.conj(Yt @ V)[:, None] + V[t][:, None] * np.conj(Yt @ dV)
            ds = np.where(use_f[:, None], dsf, dst)
            with np.errstate(divide="ignore", invalid="ignore"):
                da = np.where(a_end[:, None] > 0, (np.conj(s_end)[:, None] * ds).real / a_end[:, None], np.abs(ds))
            dload[:, lo:lo + len(cols)] = da * base / rating[:, None] * 100.0
    return dvm, dload, room, dq


def _first_reach(dist: np.ndarray, rate: np.ndarray) -> np.ndarray:
    """MW terkecil per kolom sampai batas: jarak (>= 0) / laju untuk baris dengan laju > 0 menuju batas; inf bila tidak
    ada."""
    with np.errstate(divide="ignore", invalid="ignore"):
        x = np.where(rate > 1e-12, np.maximum(dist, 0.0) / rate, np.inf)
    x = np.where(np.isnan(x), np.inf, x)
    return x.min(axis=0) if len(x) else np.full(rate.shape[1], np.inf)


def screen(pr: _Isl, cands: list, buses: list, kind: str, opt: HostingOptions, lims,
           detail: Optional[dict] = None, cancel: Optional[Callable[[], bool]] = None) -> dict:
    """Perkiraan linear kapasitas tampung jenis `kind` di bus kasus `buses` atas jam kandidat `cands`: bus kasus ->
    (perkiraan MW, baris kandidat pembatas). Per kandidat, Jacobian dasar difaktorkan sekali (`_sensitivity`);
    perkiraan per kriteria = jarak ke batas / kepekaan, hanya kepekaan yang menuju batas:

    - tegangan: batas `evaluate` (elemen yang sudah melanggar: dasar + toleransi);
    - pembebanan: naik sampai batas; turun berarti aliran berbalik, sehingga batas dicapai setelah melewati nol
      ((pembebanan + batas) / |laju|);
    - perubahan tegangan saat lepas (PLTS): |dV/dP| x P / V sampai `step_pct`;
    - batas Q pembangkit bus PV: sesudah batas itu bus PV menjadi PQ dan kepekaan tegangan berubah, sehingga perkiraan
      linear tidak berlaku lagi; perkiraan dibatasi di titik itu (perkiraan rendah murah, perkiraan tinggi yang tidak
      konvergen mahal).

    Diambil yang terkecil di semua kriteria dan kandidat, dibatasi [0, `p_upper`]; tanpa kepekaan yang menuju batas,
    perkiraannya `p_upper` di kandidat dengan `scale` terbesar. Hasil akhir tetap dari `search`. `detail` (bila
    diberikan) diisi bus kasus -> {baris kandidat: perkiraan MW kandidat itu} (inf = tanpa kepekaan menuju batas;
    kandidat yang Jacobiannya singular tidak dimuat). `cancel()` diperiksa per kandidat; bila True, melempar
    `gen_q.Cancelled`."""
    buses = [int(b) for b in buses]
    if not buses or not cands:
        return {}
    v_min, v_max, lim = _limits(opt, lims)
    arr = np.asarray(buses, dtype=int)
    top = np.array([p_upper(pr, b, opt) for b in buses])
    lead = max(cands, key=lambda c: c.scale)
    best = np.full(len(buses), np.inf)
    best_row = np.full(len(buses), lead.row)
    ends = _ends(pr, cands[0].base_case)
    if detail is not None:
        for b in buses:
            detail[b] = {}
    for c in cands:
        if cancel is not None and cancel():
            raise gen_q.Cancelled()
        sens = _sensitivity(pr, c, arr, kind, opt, ends)
        if sens is None:
            continue
        dvm, dload, room, dq = sens
        est = np.full(len(buses), np.inf)
        v, dv = np.abs(c.base_v)[pr.in_bus], dvm[pr.in_bus]
        if opt.use_v:
            hi = np.where(v > v_max, v + BASE_TOL_V, v_max)
            lo = np.where(v < v_min, v - BASE_TOL_V, v_min)
            est = np.minimum(est, _first_reach((hi - v)[:, None], dv))
            est = np.minimum(est, _first_reach((v - lo)[:, None], -dv))
        if opt.use_thermal:
            load = c.base_load
            thr = np.where(load > lim, load + BASE_TOL_LOAD, lim)
            est = np.minimum(est, _first_reach((thr - load)[:, None], dload))
            est = np.minimum(est, _first_reach((thr + load)[:, None], -dload))
        if kind == "pv" and opt.use_step:
            est = np.minimum(est, _first_reach(np.full((len(v), 1), opt.step_pct / 100.0), np.abs(dv) / v[:, None]))
        if len(dq):
            est = np.minimum(est, _first_reach(room[0][:, None], dq))
            est = np.minimum(est, _first_reach(room[1][:, None], -dq))
        if detail is not None:
            for b, x in zip(buses, est):
                detail[b][c.row] = float(x)
        better = est < best
        best = np.where(better, est, best)
        best_row = np.where(better, c.row, best_row)
    mw = np.where(np.isfinite(best), np.clip(best, 0.0, top), top)
    return {b: (float(x), int(r)) for b, x, r in zip(buses, mw, best_row)}


def search(pr: _Isl, cands: list, bus: int, kind: str, opt: HostingOptions, lims,
           start: Optional[tuple] = None, cancel: Optional[Callable[[], bool]] = None,
           top: Optional[float] = None) -> KindResult:
    """Kapasitas tampung jenis `kind` di bus kasus `bus` atas jam kandidat `cands` (tidak kosong; spec §7.4, §12.2).

    1. Tambahan sebesar resolusi dinilai di semua kandidat; bila ada yang melanggar, hasilnya "zero".
    2. Di kandidat pembatas (baris `start[1]` bila `start` = (MW perkiraan, baris[, {baris: perkiraan}]) diberikan,
       selain itu kandidat
       dengan `scale` terbesar), batas lolos terbesar `lo` dengan lebar apitan <= resolusi:
       - tanpa perkiraan: bagi dua di [resolusi, `p_upper`];
       - dengan perkiraan: sekan pada `Check.margin` mulai dari perkiraan. Sebelum terapit, titik berikut ekstrapolasi
         dua titik lolos terakhir (titik resolusi dari langkah 1 yang pertama), atau lipat dua bila margin tidak naik.
         Sesudah terapit, titik berikut akar sekan kedua ujung, paling sedikit 0,9 x resolusi dari kedua ujung (titik
         dekat ujung menutup apitan dalam satu hitungan). Bila sekan tidak tersedia (tidak konvergen, tanpa margin)
         atau apitan tidak menyempit separuh, bagi dua. Bila `lo` akhir dicapai dengan lompatan ke atas lebih dari
         2 x resolusi, titik tengah lompatan itu diuji; bila melanggar, bagi dua di bawahnya (lembah yang terlompati).
    3. Cek monoton di kandidat pembatas pada lo x j/8, j = 1..7; pada pelanggaran pertama j, bagi dua diulang di
       [lo x (j-1)/8, lo x j/8].
    4. `lo` diverifikasi di semua kandidat. Kandidat pertama yang melanggar menjadi pembatas dengan apitan [resolusi,
       `lo`] (bagi dua, atau sekan bila `start` diberikan), lalu cek monoton (langkah 3). Kandidat yang sudah pernah
       menjadi pembatas dan melanggar lagi tanpa cek monoton, sehingga setiap kandidat menjadi pembatas paling banyak
       sekali.
    5. `lo` >= `p_upper` berarti "upper". `top` (bila diberikan) menggantikan `p_upper` sebagai batas atas (kriteria
       hubung singkat: min(`p_upper`, P_sc)).

    Dengan perkiraan per kandidat (`start[2]`, dari `screen(detail=...)`), kandidat selain pembatas yang perkiraan
    linearnya >= `SKIP_FACTOR` x titik uji dilewati hanya di langkah 1 (titik uji resolusi). Kandidat yang sebenarnya
    melanggar di sana tertangkap di langkah 4, karena verifikasi `lo` selalu di semua kandidat (spesifikasi §7).
    Sebelum setiap hasil "zero" (dan bila hasil akhirnya tetap di titik uji resolusi), kandidat yang dilewati diuji
    ulang di sana menurut urutan kandidat, agar status, kandidat, dan kriteria "zero" sama dengan tanpa melewati.

    `crit`, `element`, dan `value` dari evaluasi di batas atas apitan terakhir (pelanggaran pertama). `cancel()`
    diperiksa sebelum setiap evaluasi; bila True, melempar `gen_q.Cancelled`."""
    if not cands:
        raise ValueError("search memerlukan paling sedikit satu jam kandidat")
    top = p_upper(pr, bus, opt) if top is None else max(0.0, float(top))
    r0 = min(RES_MW, top)

    def ev(c: Candidate, mw: float) -> Check:
        if cancel is not None and cancel():
            raise gen_q.Cancelled()
        return evaluate(pr, c, bus, kind, mw, opt, lims)

    def result(mw: float, status: str, c: Candidate, hit: Optional[Check]) -> KindResult:
        crit, elem, value = (hit.crit, hit.element, hit.value) if hit is not None else (None, None, None)
        return KindResult(float(mw), status, crit, elem, c.row, c.label, value)

    by_row = {c.row: c for c in cands}
    lead = by_row.get(start[1]) if start is not None else None
    if lead is None:
        lead = max(cands, key=lambda c: c.scale)
    ests = start[2] if start is not None and len(start) > 2 and start[2] else {}

    def far(c: Candidate, x: float) -> bool:
        """Kandidat bukan pembatas yang perkiraan linearnya jauh di atas `x` (boleh dilewati)."""
        est = ests.get(c.row)
        return c is not lead and est is not None and est >= SKIP_FACTOR * x

    # 1. tambahan sekecil resolusi
    g0: dict = {}  # id kandidat -> margin pada tambahan sekecil resolusi
    passed = []  # kandidat yang dilewati di cek nol
    for c in cands:
        if far(c, r0):
            passed.append(c)
            continue
        chk = ev(c, r0)
        if not chk.ok:
            for d in passed:  # kandidat sebelumnya yang dilewati: urutan kandidat sama dengan tanpa melewati
                dchk = ev(d, r0)
                if not dchk.ok:
                    return result(0.0, "zero", d, dchk)
            return result(0.0, "zero", c, chk)
        g0[id(c)] = chk.margin

    def bisect(c: Candidate, lo: float, hi: float, hit: Optional[Check]) -> tuple:
        """Bagi dua di [lo, hi]; `lo` lolos, `hi` melanggar dengan Check `hit` (None = `hi` belum dinilai)."""
        if lo >= hi:
            return lo, hi, hit
        if hit is None:
            chk = ev(c, hi)
            if chk.ok:
                return hi, hi, None
            hit = chk
        while hi - lo > resolution(lo):
            mid = 0.5 * (lo + hi)
            chk = ev(c, mid)
            if chk.ok:
                lo = mid
            else:
                hi, hit = mid, chk
        return lo, hi, hit

    def root(x0: float, g_0: Optional[np.ndarray], x1: float, g_1: Optional[np.ndarray]) -> Optional[float]:
        """Akar sekan pertama (terkecil) per elemen lewat margin (x0, g_0) dan (x1, g_1), x0 < x1: elemen yang
        marginnya naik; bila x1 melanggar, hanya elemen yang melintasi nol di [x0, x1]. None bila tidak ada."""
        if g_0 is None or g_1 is None or len(g_0) != len(g_1):
            return None
        with np.errstate(invalid="ignore"):
            up = np.isfinite(g_0) & np.isfinite(g_1) & (g_1 > g_0)
            if np.any(up & (g_1 > 0)):
                up &= (g_0 <= 0) & (g_1 > 0)
        if not np.any(up):
            return None
        a, b = g_0[up], g_1[up]
        return float(np.min(x1 - b * (x1 - x0) / (b - a)))

    def secant(c: Candidate, x: Optional[float], lo: float, glo: Optional[np.ndarray], hi: float,
               hit: Optional[Check]) -> tuple:
        """Seperti `bisect`, dengan titik dari sekan pada margin (langkah 2). `x`: titik pertama (None = dari sekan);
        `glo`: margin di `lo`."""
        old = None  # (MW, margin) titik lolos sebelum lo
        jump = None  # (lo sebelum, lo sesudah) kenaikan lo terakhir
        slow = False  # langkah sekan terakhir tidak menyempitkan apitan separuh: berikutnya bagi dua
        while lo < hi and (hit is None or hi - lo > resolution(lo)):
            rr = 0.9 * resolution(lo)
            if x is not None:
                x = float(x)
            elif hit is None:  # belum terapit: ekstrapolasi, atau lipat dua bila margin tidak naik
                xs = root(*old, lo, glo) if old is not None else None
                x = max(lo + rr, 2.0 * lo if xs is None else min(4.0 * lo, xs))
            elif slow:
                x = 0.5 * (lo + hi)
            else:
                xs = root(lo, glo, hi, hit.margin)
                x = 0.5 * (lo + hi) if xs is None else max(lo + rr, min(xs, hi - rr))
            if hit is None:
                x = min(x, hi)
            if x <= lo:  # hanya perkiraan awal di bawah lo
                x = None
                continue
            width = hi - lo
            chk = ev(c, x)
            if chk.ok:
                if x >= hi:  # batas atas lolos
                    return hi, hi, None
                old, jump, lo, glo = (lo, glo), (lo, x), x, chk.margin
            else:
                hi, hit = x, chk
            slow = not slow and hi - lo > 0.5 * width
            x = None
        if hit is not None and jump is not None and jump[1] == lo and lo - jump[0] > 2.0 * resolution(lo):
            mid = 0.5 * (jump[0] + lo)  # lembah yang mungkin terlompati
            chk = ev(c, mid)
            if not chk.ok:
                return bisect(c, jump[0], mid, chk)
        return lo, hi, hit

    def monotone(c: Candidate, lo: float, hi: float, hit: Optional[Check]) -> tuple:
        """Cek `MONO_POINTS` titik merata di (0, lo); pada pelanggaran pertama, bagi dua di bawahnya."""
        for j in range(1, MONO_POINTS):
            x = lo * j / MONO_POINTS
            if x <= r0:
                continue
            chk = ev(c, x)
            if not chk.ok:
                return bisect(c, max(r0, lo * (j - 1) / MONO_POINTS), x, chk)
        return lo, hi, hit

    used = {id(lead)}
    if start is not None:
        lo, hi, hit = secant(lead, start[0], r0, g0.get(id(lead)), top, None)
    else:
        lo, hi, hit = bisect(lead, r0, top, None)
    lo, hi, hit = monotone(lead, lo, hi, hit)
    while True:
        bad = None
        if lo > r0:
            for c in cands:
                if c is lead:
                    continue
                chk = ev(c, lo)
                if not chk.ok:
                    bad = (c, chk)
                    break
        if bad is None:
            break
        lead = bad[0]
        if start is not None:
            lo, hi, hit = secant(lead, None, r0, g0.get(id(lead)), lo, bad[1])
        else:
            lo, hi, hit = bisect(lead, r0, lo, bad[1])
        if id(lead) not in used:
            used.add(id(lead))
            lo, hi, hit = monotone(lead, lo, hi, hit)
    if hit is None:
        return result(top, "upper", lead, None)
    if lo <= r0:  # cek nol yang dilewati: ulangi, urutan kandidat sama, agar status "zero" sama dengan tanpa melewati
        for c in passed:
            chk = ev(c, r0)
            if not chk.ok:
                return result(0.0, "zero", c, chk)
    return result(lo, "ok", lead, hit)


# ------------------------------------------------------------------ studi
def _listed(ids: list) -> str:
    shown = ", ".join(str(i) for i in ids[:LIST_MAX])
    return shown + (f", dan {fm(len(ids) - LIST_MAX)} lainnya" if len(ids) > LIST_MAX else "")


def _issue(rule: str, msg: str, det: str, kind: str = "bus", ident: str = "") -> Issue:
    return Issue(RULES[rule][0], rule, msg, det, kind, ident)


def _limits(opt: HostingOptions, lims) -> tuple:
    """(v_min, v_max, batas termal %) yang dipakai."""
    return (lims.v_caution_low if opt.v_min is None else opt.v_min,
            lims.v_caution_high if opt.v_max is None else opt.v_max,
            lims.load_alarm if opt.thermal is None else opt.thermal)


def _base_violations(per: Period, pr: _Isl, cands: list, opt: HostingOptions, lims) -> list:
    """Elemen (id bus model atau kunci cabang) yang sudah di luar batas pada kasus dasar salah satu kandidat."""
    v_min, v_max, lim = _limits(opt, lims)
    bus_ids = np.asarray(per.res.bus_ids, dtype=object)[pr.out_bus]
    keys = np.asarray(per.res.branch_keys, dtype=object)[pr.out_br]
    out: list = []
    for c in cands:
        if opt.use_v:
            v = np.abs(c.base_v)[pr.in_bus]
            out += [str(b) for b in bus_ids[(v > v_max) | (v < v_min)]]
        if opt.use_thermal:
            out += [str(k) for k in keys[np.nan_to_num(c.base_load, nan=-np.inf) > lim]]
    return out


def _typical_pid(net: Network, kind: str) -> Optional[str]:
    """Id profil tipikal yang dipakai tambahan jenis `kind` (profil bawaan untuk elemen baru tanpa `prof`), atau None
    bila profilnya milik model."""
    elem = SimpleNamespace(tp="solar", prof=None, bs_mode=None) if kind == "pv" else SimpleNamespace(prof=None)
    pid = assigned(net, "gen" if kind == "pv" else "load", elem)[0]
    return pid if pid in TYPICAL and pid not in (net.profiles or {}) else None


def _num(x: float) -> str:
    s = fm(x, 3)
    return s.rstrip("0").rstrip(",") if "," in s else s


def _pf_text(pf: float, plus: str, minus: str) -> str:
    """Faktor daya bertanda sebagai teks, mis. "0,95 induktif"; 1 tanpa keterangan."""
    a = abs(float(pf))
    return fm(a, 2) if a >= 1.0 else f"{fm(a, 2)} {plus if pf > 0 else minus}"


def _assumptions(opt: HostingOptions, lims, year: int) -> list:
    v_min, v_max, lim = _limits(opt, lims)
    if opt.mode == "level":
        cond = (f"Kondisi: level tetap, beban model x {_num(opt.level_pv)} untuk PLTS dan x {_num(opt.level_load)} "
                f"untuk beban; beban tambahan juga dikali {_num(opt.level_load)} (MW hasil adalah MW beban puncak); "
                "PLTS tambahan menghasilkan kapasitas penuh, PLTS yang ada kapasitas x faktor ketersediaan.")
    else:
        cond = (f"Kondisi: profil varian {year}, K = {fm(opt.k_hours)} jam kandidat per pulau dan jenis (PLTS: jam "
                "dengan profil PLTS ≥ 0,5 × maksimumnya dan beban bersih terendah, plus jam produksi PLTS maksimum; "
                "beban: jam beban bersih tertinggi, plus jam beban puncak pulau).")
    crit = []
    if opt.use_v:
        crit.append(f"tegangan {fm(v_min, 2)} sampai {fm(v_max, 2)} pu")
    if opt.use_thermal:
        crit.append(f"pembebanan ≤ {_num(lim)} % rating")
    if opt.use_step and "pv" in opt.kinds:
        crit.append(f"perubahan tegangan saat PLTS lepas ≤ {_num(opt.step_pct)} % (tap, shunt, dispatch, dan status "
                    "Q ditahan; bus slack menanggung selisih)")
    crit_text = ("Kriteria aktif: " + "; ".join(crit) + "; tidak konvergen dinilai melanggar."
                 if crit else "Tidak ada kriteria batas aktif; hanya tidak konvergen yang dinilai melanggar.")
    return [
        cond,
        f"Faktor daya tambahan: PLTS {_pf_text(opt.pf_pv, 'memberi Q', 'menyerap Q')}, beban "
        f"{_pf_text(opt.pf_load, 'induktif', 'kapasitif')}.",
        crit_text,
        f"Elemen yang sudah di luar batas di kasus dasar dinilai melanggar bila memburuk lebih dari "
        f"{fm(BASE_TOL_V, 3)} pu (tegangan) atau {fm(BASE_TOL_LOAD, 0)} poin persen (pembebanan).",
        *_sc_assumption(opt),
        "Pembatasan produksi PLTS/PLTB deret waktu tidak dipakai; kapasitas tampung dihitung tanpa pembatasan.",
        "BESS strategi jadwal mengikuti nilai profil jadwalnya pada jam itu (dibatasi daya, tanpa SOC); BESS strategi "
        "pangkas dianggap diam (0 MW).",
        "Tambahan masuk ke neraca pulau: pembangkit pengatur tanpa profil dibagi pro rata ulang, seperti deret waktu.",
        "Hasil per bus berlaku bila tambahan dipasang di satu bus itu saja; hasil beberapa bus tidak dapat "
        "dijumlahkan.",
        f"Batas atas pencarian {fm(P_MAX_FACTOR, 0)} x jumlah rating MVA cabang yang tersambung ke bus, atau "
        f"{fm(P_MAX_NO_RATING, 0)} MW bila tanpa rating"
        + (f" (diganti {_num(opt.p_max)} MW)" if opt.p_max is not None else "")
        + f"; resolusi max({fm(RES_MW, 1)} MW, {fm(RES_REL * 100, 0)} % hasil).",
        f"Cek monoton ({fm(MONO_POINTS)} titik merata di bawah hasil) hanya dijalankan di jam pembatas; jam kandidat "
        "lain hanya diverifikasi pada hasil akhir.",
    ]


def _sc_assumption(opt: HostingOptions) -> list:
    """Baris asumsi kriteria hubung singkat (kosong bila tidak aktif atau PLTS tidak dihitung)."""
    if not (opt.sc and "pv" in opt.kinds):
        return []
    from .hosting_sc import SC_BASE_TOL
    from .typical import Typicals

    return [
        f"Kriteria hubung singkat (PLTS): Ik\" 3 fasa setiap bus pulau ≤ (1 + {_num(opt.sc_rise_pct)} %) × Ik\" "
        f"dasar, dan ≤ kapasitas pemutus bus bila terisi (bus yang di kasus dasar sudah melebihinya boleh naik ≤ "
        f"{fm(SC_BASE_TOL, 0)} %). PLTS tambahan adalah sumber arus k × In dengan k = {fm(Typicals().inverter_k, 1)}; "
        "dasar IEC 60909 kasus maksimum, gangguan 3 fasa, tanpa aliran daya. Hasil yang dibatasi kriteria ini tidak "
        "bergantung pada jam."
    ]


def _stats(values: list) -> Optional[dict]:
    if not values:
        return None
    a = np.array(values, dtype=float)
    return {"count": len(values), "median": float(np.median(a)), "min": float(a.min()), "max": float(a.max())}


def _setup(net: Network, year: int, opt: HostingOptions) -> SimpleNamespace:
    """Persiapan studi yang sama di proses utama dan setiap proses pekerja: periode, pilihan bus, bus dilewati, dan
    daftar bus yang dihitung (`todo`: (HostingBus, (persiapan pulau, bus kasus)), urutan model)."""
    per = prepare_period(net, year, TimeSeriesOptions(start=0, hours=8760, pf=opt.pf, curtail=False))
    topo, plan = per.topo, per.plan

    # bus model -> (persiapan pulau, bus kasus)
    where: dict = {}
    for pr in per.preps:
        for col, i in zip(pr.out_bus, pr.in_bus):
            where[per.res.bus_ids[int(col)]] = (pr, int(i))
    island_of: dict = {}  # id bus model -> IslandPlan (semua status)
    for isl in plan.islands:
        for b in isl.bus_ids:
            island_of[b] = isl
    alias = topo.alias if topo is not None else {}

    if opt.buses is not None:
        known = {b.id: b for b in net.buses}
        chosen = [known[b] for b in opt.buses if b in known]
    else:
        chosen = [b for b in net.buses if opt.kv is None or abs(float(b.kv) - float(opt.kv)) < 1e-9]

    rows: list = []
    todo: list = []
    skipped: dict = {"bus slack": [], "tak berenergi": [], "pulau tak siap": []}
    for b in chosen:
        hit = where.get(b.id)
        isl = island_of.get(alias.get(b.id, b.id))
        index = hit[0].isl.index if hit is not None else (isl.index if isl is not None else -1)
        hb = HostingBus(b.id, b.nm, float(b.kv), index)
        if hit is not None and hit[1] == hit[0].ref:
            hb.skip = "bus slack"
        elif hit is None:
            if plan.blocked:  # tanpa pulau: bus yang belum beroperasi tetap tak berenergi
                unready = int(b.cod) <= int(year)
            else:
                unready = isl is not None and isl.status != "empty"
            hb.skip = "pulau tak siap" if unready else "tak berenergi"
        else:
            todo.append((hb, hit))
        if hb.skip is not None:
            skipped[hb.skip].append(b.id)
        rows.append(hb)
    island_buses: dict = {}  # id persiapan pulau -> bus kasus yang dihitung
    for _hb, (pr, i) in todo:
        island_buses.setdefault(id(pr), []).append(i)
    sc_map: dict = {}  # id bus model -> hosting_sc.ScBase (kriteria hubung singkat)
    sc_issues: list = []
    if opt.sc and "pv" in opt.kinds and todo:
        from .hosting_sc import sc_base

        sc_map, sc_issues = sc_base(net, year, opt, {hb.id for hb, _hit in todo})
    return SimpleNamespace(per=per, lims=per.pf.limits, plan=plan, rows=rows, todo=todo, skipped=skipped,
                           kinds=[k for k in KINDS if k in opt.kinds], island_buses=island_buses, sc=sc_map,
                           sc_issues=sc_issues)


class _Searcher:
    """Jam kandidat dan perkiraan linear per (pulau, jenis), dihitung sekali saat pertama dibutuhkan, dan pencarian
    per bus. Perkiraan memakai semua bus `todo` pulau itu, sehingga sama di proses utama dan pekerja."""

    def __init__(self, st: SimpleNamespace, opt: HostingOptions):
        self.st, self.opt = st, opt
        self.cache: dict = {}  # (id persiapan pulau, jenis) -> (persiapan, kandidat, [(baris, label) gagal di dasar])
        self.starts: dict = {}  # (id persiapan pulau, jenis) -> {bus kasus: (perkiraan MW, baris, {baris: perkiraan})}

    def prepare(self, pr: _Isl, kind: str, cancel: Optional[Callable[[], bool]] = None) -> tuple:
        key = (id(pr), kind)
        if key not in self.cache:
            st, opt = self.st, self.opt
            lost: list = []
            cands = candidates(st.per, pr, kind, opt, lost, cancel)
            if opt.screen and cands:
                detail: dict = {}
                est = screen(pr, cands, st.island_buses[id(pr)], kind, opt, st.lims, detail, cancel)
                self.starts[key] = {b: (mw, row, detail[b]) for b, (mw, row) in est.items()}
            self.cache[key] = (pr, cands, lost)
        return key

    def bus(self, pr: _Isl, i: int, cancel: Optional[Callable[[], bool]] = None, bid: Optional[str] = None) -> dict:
        """{jenis: KindResult} bus kasus `i` pulau `pr` (jenis tanpa jam kandidat tidak dimuat). `bid`: id bus model,
        untuk kriteria hubung singkat PLTS: P_sc menjadi batas atas pencarian; bila pencarian mencapai P_sc, hasilnya
        dibatasi kriteria "sc"."""
        out: dict = {}
        for kind in self.st.kinds:
            key = self.prepare(pr, kind, cancel)
            cands = self.cache[key][1]
            if not cands:
                continue
            start = self.starts.get(key, {}).get(i)
            base = self.st.sc.get(bid) if kind == "pv" and bid is not None else None
            if base is None:
                out[kind] = search(pr, cands, i, kind, self.opt, self.st.lims, start, cancel)
                continue
            from .hosting_sc import sc_limit

            p_sc, k_bus, ik = sc_limit(base, bid, self.opt)
            up = p_upper(pr, i, self.opt)
            top = min(up, p_sc)
            res = search(pr, cands, i, kind, self.opt, self.st.lims, start, cancel, top=top)
            if res.status == "upper" and math.isfinite(p_sc) and p_sc <= up:
                if p_sc < RES_MW:  # di bawah resolusi: sama dengan pelanggaran aliran daya di titik uji resolusi
                    res = KindResult(0.0, "zero", SC, k_bus, -1, "—", float(ik))
                else:
                    res = KindResult(float(p_sc), "ok", SC, k_bus, -1, "—", float(ik))
            out[kind] = res
        return out


# ------------------------------------------------------------------ proses ganda (spec §11)
MP_MIN_BUSES = 64  # bus dihitung paling sedikit agar otomatis memakai proses ganda
MP_MAX_WORKERS = 8
MP_CHUNK = 8  # bus per tugas pekerja
_WORKER: Optional[tuple] = None  # (persiapan, _Searcher) di proses pekerja
_THREAD_ENV = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")


def _workers(opt: HostingOptions, n_todo: int) -> int:
    """Jumlah proses: `opt.workers` bila > 0; otomatis (0) satu proses untuk studi kecil, selain itu inti - 1 (paling
    banyak `MP_MAX_WORKERS`)."""
    if opt.workers > 0:
        return max(1, min(int(opt.workers), n_todo))
    if n_todo < MP_MIN_BUSES:
        return 1
    return max(1, min(MP_MAX_WORKERS, (os.cpu_count() or 1) - 1, n_todo))


def _worker_init(net: Network, year: int, opt: HostingOptions) -> None:
    global _WORKER
    st = _setup(net, year, opt)
    _WORKER = (st, _Searcher(st, opt))


def _worker_task(idx: list) -> list:
    st, run = _WORKER
    return [(k, run.bus(*st.todo[k][1], bid=st.todo[k][0].id)) for k in idx]


def _run_parallel(net: Network, year: int, opt: HostingOptions, st: SimpleNamespace, run: _Searcher, n_work: int,
                  found: list, progress, cancel) -> bool:
    """Bus `todo` dibagi ke `n_work` proses pekerja (spawn). Setiap pekerja menyiapkan periode, jam kandidat, dan
    perkiraan sendiri dengan masukan yang sama, sehingga hasil per bus identik dengan satu proses (`evaluate` tidak
    bergantung urutan). Proses utama menyiapkan jam kandidat untuk temuan HC02/HC03. False bila dibatalkan."""
    import multiprocessing

    todo = st.todo
    chunks = [list(range(a, min(a + MP_CHUNK, len(todo)))) for a in range(0, len(todo), MP_CHUNK)]
    ctx = multiprocessing.get_context("spawn")
    # satu utas BLAS per pekerja (diwarisi saat spawn): tanpa ini n_work proses x semua inti saling berebut
    saved = {k: os.environ.get(k) for k in _THREAD_ENV}
    os.environ.update({k: "1" for k in _THREAD_ENV})
    try:
        pool = ctx.Pool(n_work, _worker_init, (net, year, opt))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    with pool:
        parts = pool.imap_unordered(_worker_task, chunks)
        for pr in {id(pr): pr for _hb, (pr, _i) in todo}.values():
            for kind in st.kinds:
                run.prepare(pr, kind, cancel)
        done = 0
        while done < len(todo):
            try:
                part = parts.next(timeout=0.1)
            except multiprocessing.TimeoutError:
                if cancel is not None and cancel():
                    pool.terminate()
                    return False
                continue
            for k, res in part:
                found[k] = res
            done += len(part)
            if progress is not None:
                progress(done, len(todo))
            if cancel is not None and cancel():
                pool.terminate()
                return False
    return True


def hc_is_current(res: Optional[HostingResult], net: Network, year: int, options: HostingOptions) -> bool:
    """Hasil masih berlaku untuk model, tahun varian, dan opsi itu (termasuk opsi aliran daya `options.pf`). Hasil usang
    bila model, varian, atau opsi berubah."""
    if res is None:
        return False
    return res.year == year and res.options == options and res.meta.get("model_hash") == model_hash(net)


def run_hosting_capacity(
    net: Network,
    year: int,
    options: Optional[HostingOptions] = None,
    *,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
    now: Optional[datetime] = None,
) -> Optional[HostingResult]:
    """Kapasitas tampung per bus pada tahun varian `year`. Model tidak diubah.

    Bus slack, bus tak berenergi (tidak beroperasi atau di pulau tanpa pembangkit dan beban), dan bus pulau tak siap
    dilewati (HC05; bila rencana terhalang, rinciannya menyebut temuan penghalangnya). Jam kandidat, dan perkiraan
    linear (`screen`, bila `opt.screen`) untuk semua bus pulau itu, dihitung sekali per pulau dan jenis; perkiraan
    menjadi `start` pencarian. Temuan persiapan (`prepare_period`: PF dan TS) ikut di `issues` tanpa duplikat; pada
    mode level, temuan profil (TS01, TS06) tidak, karena nilai profil tidak dipakai. Studi besar dibagi ke proses
    ganda (`_workers`, `opt.workers`) dengan hasil identik. progress(selesai, jumlah bus dihitung) dipanggil setelah
    setiap bus (proses ganda: setiap kelompok `MP_CHUNK` bus); cancel() diperiksa sebelum setiap bus dan setiap
    evaluasi (proses ganda: setiap 0,1 s, lalu pekerja dihentikan); bila True fungsi mengembalikan None."""
    t0 = time.perf_counter()
    opt = options or HostingOptions()
    rise = float(opt.sc_rise_pct)
    if not (math.isfinite(rise) and rise > 0.0):
        raise ValueError("Kenaikan Ik\" maksimum (sc_rise_pct) harus lebih dari 0 %.")
    st = _setup(net, year, opt)
    per, lims, plan, rows, todo, skipped, kinds = st.per, st.lims, st.plan, st.rows, st.todo, st.skipped, st.kinds
    run = _Searcher(st, opt)
    found: list = [None] * len(todo)  # {jenis: KindResult} per bus todo
    try:
        n_work = _workers(opt, len(todo))
        if n_work > 1:
            if cancel is not None and cancel():  # Batal selama persiapan: jangan memunculkan pekerja
                return None
            if not _run_parallel(net, year, opt, st, run, n_work, found, progress, cancel):
                return None
        else:
            for n_done, (hb, (pr, i)) in enumerate(todo, 1):
                if cancel is not None and cancel():
                    return None
                found[n_done - 1] = run.bus(pr, i, cancel, hb.id)
                if progress is not None:
                    progress(n_done, len(todo))
    except gen_q.Cancelled:
        return None
    cache = run.cache
    upper: dict = {k: [] for k in kinds}
    for (hb, _hit), res in zip(todo, found):
        for kind, kr in res.items():
            setattr(hb, kind, kr)
            if kr.status == "upper":
                upper[kind].append(hb.id)

    issues: list = []
    if opt.mode == "profile" and todo and kinds:
        det = []
        for kind in kinds:
            pid = _typical_pid(per.cnet, kind)
            if pid is not None:
                det.append(f"{KIND_TEXT[kind]} tambahan memakai profil {pid} ({TYPICAL[pid].nm})")
        if per.used_typical:
            det.append("profil model yang menentukan jam kandidat: " + ", ".join(
                f"{pid} ({TYPICAL[pid].nm})" for pid in per.used_typical))
        if det:
            text = "; ".join(det)
            issues.append(_issue(
                "HC01", RULES["HC01"][1],
                text[0].upper() + text[1:] + ". Bentuk profil tipikal adalah data ilustrasi; jam kandidat dan hasil "
                "dapat berubah dengan profil terukur.",
            ))
    for kind in kinds:
        bad: list = []
        for (_key, k), (pr, cands, _lost) in cache.items():
            if k == kind:
                for e in _base_violations(per, pr, cands, opt, lims):
                    if e not in bad:
                        bad.append(e)
        if bad:
            issues.append(_issue(
                "HC02", f"{RULES['HC02'][1]} ({KIND_TEXT[kind]})",
                f"{fm(len(bad))} elemen sudah di luar batas pada kasus dasar jam kandidat {KIND_TEXT[kind]}: "
                f"{_listed([element_text(e) for e in bad])}. Elemen itu tidak membuat kapasitas tampung 0; dinilai "
                f"melanggar hanya bila memburuk lebih dari {fm(BASE_TOL_V, 3)} pu atau {fm(BASE_TOL_LOAD, 0)} poin "
                "persen.",
                *_target(bad[0]),
            ))
    for (_key, kind), (pr, cands, lost) in cache.items():
        if not lost:
            continue
        sb = pr.isl.case.bus_ids[pr.ref]
        hours = _listed([f"jam ke-{fm(r)} ({label})" if r >= 0 else label for r, label in lost])
        tail = (" Semua jam kandidat pulau ini gagal; bus pulau ini tidak dihitung untuk jenis ini."
                if not cands else " Bus pulau ini dihitung dari jam kandidat lain.")
        issues.append(_issue(
            "HC03", f"{RULES['HC03'][1]} ({KIND_TEXT[kind]}, pulau {sb})",
            f"{fm(len(lost))} jam kandidat {KIND_TEXT[kind]} dikeluarkan karena kasus dasarnya tidak konvergen: "
            f"{hours}.{tail}",
            "bus", sb,
        ))
    issues += st.sc_issues  # HC06 dan HC02 hubung singkat (kosong bila kriteria tidak aktif)
    for kind in kinds:
        if upper[kind]:
            issues.append(_issue(
                "HC04", f"{RULES['HC04'][1]} ({KIND_TEXT[kind]})",
                f"Kapasitas tampung {KIND_TEXT[kind]} di {fm(len(upper[kind]))} bus mencapai batas atas pencarian, "
                f"jadi nilainya paling sedikit sebesar batas itu: {_listed(upper[kind])}.",
                "bus", upper[kind][0],
            ))
    parts = [f"{why} ({fm(len(ids))}): {_listed(ids)}" for why, ids in skipped.items() if ids]
    if parts:
        first = next(ids[0] for ids in skipped.values() if ids)
        det = "Bus dilewati karena " + "; ".join(parts) + "."
        if plan.blocked and skipped["pulau tak siap"]:
            why = [i for i in plan.issues if i.sev == "alarm"]
            det += (" Kapasitas tampung tidak dihitung karena data model belum lengkap: "
                    + "; ".join(f"{i.rule} {i.msg}" for i in why[:LIST_MAX])
                    + (f"; dan {fm(len(why) - LIST_MAX)} temuan lainnya" if len(why) > LIST_MAX else "")
                    + ". Perbaiki temuan itu lalu jalankan ulang.")
        issues.append(_issue("HC05", RULES["HC05"][1], det, "bus", first))
    seen = set()
    for iss in per.issues:  # temuan persiapan, urutan deret waktu, tanpa duplikat
        key = (iss.sev, iss.rule, iss.msg, iss.det, iss.k, iss.id)
        if key in seen or (opt.mode == "level" and iss.rule in ("TS01", "TS06")):
            continue
        seen.add(key)
        issues.append(iss)
    issues.sort(key=lambda x: -SEVERITY_RANK[x.sev])

    summary: dict = {"computed": len(todo), "skipped": sum(len(v) for v in skipped.values())}
    for kind in kinds:
        summary[kind] = _stats([getattr(hb, kind).mw for hb, _ in todo if getattr(hb, kind) is not None])
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    meta = {
        "model_hash": model_hash(net),
        "engine": "native",
        "elapsed_s": time.perf_counter() - t0,
        "timestamp": stamp,
        "year": year,
        "options": asdict(opt),
        "candidates": {f"{pr.isl.index}:{kind}": [c.row for c in cands]
                       for (_key, kind), (pr, cands, _lost) in cache.items()},
    }
    return HostingResult(year, opt, rows, issues, _assumptions(opt, lims, year), meta, summary)

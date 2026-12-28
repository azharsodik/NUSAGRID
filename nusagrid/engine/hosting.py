"""Kapasitas tampung: MW PLTS dan MW beban terbesar yang bisa ditambahkan di satu bus tanpa melanggar kriteria.

Persiapan memakai ulang deret waktu (`timeseries.prepare_period`), sehingga jam t identik dengan deret waktu. Tambahan
di bus b masuk ke `hour_case` lewat `add` dan ikut neraca pro rata pembangkit pengatur (spec §12.1).

Modul ini menyediakan jam kandidat (`candidates`), evaluasi satu titik (`evaluate`), pencarian per bus (`search`:
apitan dari perkiraan atau bagi dua, cek monoton di jam pembatas, verifikasi di semua jam kandidat), dan studi lengkap
(`run_hosting_capacity`: pilihan bus, bus dilewati, temuan HC01-HC05, asumsi, ringkasan). `candidates` dan `evaluate`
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
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Callable, Optional

import numpy as np

from ..core.constants import SEVERITY_RANK
from ..core.model import Network
from ..core.profiles import TYPICAL, assigned, hour_label, hourly, lookup
from ..core.validate import Issue
from ..fmt import fm
from . import gen_q
from .admittance import branch_flows, build_admittance
from .gen_q import pf_q, qv_curve
from .native import final_case, q_at_limit, solve_newton
from .native_ctrl import solve_controlled
from .postprocess import branch_loading, model_hash
from .schema import ControlState, PFCase, PowerFlowOptions, RawSolution
from .timeseries import Period, TimeSeriesOptions, _Isl, _net_load, hour_case, prepare_period

# Kode temuan kapasitas tampung: kode -> (tingkat, arti singkat).
RULES = {
    "HC01": ("info", "Profil tipikal dipakai untuk memilih jam kandidat"),
    "HC02": ("caution", "Elemen sudah melanggar di kasus dasar"),
    "HC03": ("caution", "Jam kandidat tidak konvergen di kasus dasar"),
    "HC04": ("info", "Kapasitas tampung mencapai batas atas pencarian"),
    "HC05": ("info", "Bus dilewati"),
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

# Kode kriteria, urutan pelaporan (`ORDER`), dan labelnya.
V_HIGH = "v_high"
V_LOW = "v_low"
THERMAL = "thermal"
STEP = "step"
DIVERGE = "diverge"
ORDER = (DIVERGE, V_HIGH, V_LOW, THERMAL, STEP)
CRIT_TEXT = {
    "v_high": "Tegangan tinggi",
    "v_low": "Tegangan rendah",
    "thermal": "Pembebanan",
    "step": "Perubahan tegangan saat lepas",
    "diverge": "Tidak konvergen",
}
KINDS = ("pv", "load")
LEVEL_LABEL = "Level tetap"


@dataclass
class HostingOptions:
    """Opsi studi kapasitas tampung. `kinds`: jenis tambahan ("pv", "load"). `mode`: "profile" (jam kandidat dari
    profil) atau "level" (satu keadaan: beban x `level_pv` untuk PLTS atau `level_load` untuk beban). `buses`: id bus
    (None = semua), `kv`: hanya bus pada tegangan itu. `pf_pv` dan `pf_load`: faktor daya tambahan (bertanda seperti
    `gen_q.pf_q`; beban positif = induktif). Batas None = dari `pf.limits`. `p_max`: batas atas pencarian (MW; None =
    bawaan). `screen`: penyaringan linear sebelum pencarian penuh."""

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
    persiapan asal kandidat (rencana dan opsi aliran daya untuk hitungan)."""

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


@dataclass
class Check:
    """Hasil evaluasi satu titik. `ok`: tidak ada kriteria yang dilanggar. `crit`: kriteria pertama yang dilanggar
    (urutan `ORDER`), `element`: id bus model atau kunci cabang deret waktu ("line:L1", "trafo3:T:hv") dengan
    pelanggaran terbesar dalam kriteria itu, `value`: nilainya (pu, % rating, atau % perubahan tegangan). `v`:
    tegangan kompleks hasil per bus kasus pulau (None bila tidak konvergen)."""

    ok: bool
    crit: Optional[str] = None
    element: Optional[str] = None
    value: Optional[float] = None
    v: Optional[np.ndarray] = None


@dataclass
class KindResult:
    """Kapasitas tampung satu jenis di satu bus. `status`: "ok", "upper" (mencapai batas atas; `mw` = batas atas), atau
    "zero". `crit`, `element`, `value`: pelanggaran pertama yang membatasi; `row` dan `hour_label`: jam pembatas."""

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


def _rows(period: Period, pr: _Isl, kind: str, opt: HostingOptions, col: np.ndarray) -> list:
    """Baris kandidat mode profil (spec §7.2), terurut, tanpa duplikat."""
    P, k = period.P, max(0, int(opt.k_hours))
    net = np.array([_net_load(pr, P[r]) for r in range(len(P))])
    if kind == "pv":
        idx = np.flatnonzero(col >= 0.5 * float(col.max()))
        pick = idx[np.argsort(net[idx], kind="stable")[:k]]
        extra = int(np.argmax(col))
    else:
        pick = np.argsort(-net, kind="stable")[:k]
        extra = int(np.argmax(P[:, pr.lcol] @ pr.lmw))  # beban puncak pulau
    return sorted({int(r) for r in pick} | {extra})


def candidates(period: Period, pr: _Isl, kind: str, opt: HostingOptions,
               failed: Optional[list] = None) -> list:
    """Jam kandidat pulau `pr` untuk jenis `kind` ("pv"/"load") dengan kasus dasarnya. Kandidat yang dasarnya tidak
    konvergen dibuang dan dicatat (baris, label) di `failed` bila diberikan (HC03). Keadaan pulau tidak berubah."""
    year = period.res.year
    if opt.mode == "level":
        items = [(-1, LEVEL_LABEL, _level_f(period, pr, kind, opt), 1.0 if kind == "pv" else float(opt.level_load))]
    else:
        col = pv_column(period, period.cnet) if kind == "pv" else load_column(period, period.cnet)
        items = [(r, hour_label(year, period.start + r), period.P[r], float(col[r]))
                 for r in _rows(period, pr, kind, opt, col)]
    out = []
    q0 = _q0(pr)
    for row, label, f, scale in items:
        sol, case, qv = _solve(pr, period, f, None, None, None, q0)
        if not sol.converged:
            if failed is not None:
                failed.append((row, label))
            continue
        cs, _adm, _vm, load = _outcome(pr, sol, case)
        out.append(Candidate(row, label, np.asarray(f), sol, cs, sol.v, load, sol.state, scale, qv, period))
    return out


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
    bus_ids = np.asarray(per.res.bus_ids, dtype=object)[pr.out_bus]
    if opt.use_v:
        v_min = lims.v_caution_low if opt.v_min is None else opt.v_min
        v_max = lims.v_caution_high if opt.v_max is None else opt.v_max
        v, bv = vm[pr.in_bus], np.abs(cand.base_v)[pr.in_bus]
        hi = np.where(bv > v_max, bv + BASE_TOL_V, v_max)
        lo = np.where(bv < v_min, bv - BASE_TOL_V, v_min)
        found[V_HIGH] = _worst(v - hi, v, bus_ids)
        found[V_LOW] = _worst(lo - v, v, bus_ids)
    if opt.use_thermal:
        lim = lims.load_alarm if opt.thermal is None else opt.thermal
        thr = np.where(cand.base_load > lim, cand.base_load + BASE_TOL_LOAD, lim)
        found[THERMAL] = _worst(load - thr, load, np.asarray(per.res.branch_keys, dtype=object)[pr.out_br])
    # kasus lepas hanya bila tidak ada pelanggaran dengan PLTS: pelanggaran itu mendahului STEP (`ORDER`), dan kasus
    # lepas yang tidak konvergen dilaporkan sebagai STEP tanpa elemen (ketetapan T2-c)
    if kind == "pv" and opt.use_step and p != 0.0 and all(hit is None for hit in found.values()):
        c0 = _without(cs, sol, vm, int(bus), p, q)
        s0 = solve_newton(c0, per.pf.tolerance, per.pf.max_iter, adm, v0=sol.v, enforce_q=False)
        if not s0.converged:
            return Check(False, STEP, None, None, sol.v)
        v0 = np.abs(s0.v)[pr.in_bus]
        d = np.abs(vm[pr.in_bus] - v0) / v0
        found[STEP] = _worst(d - opt.step_pct / 100.0, d * 100.0, bus_ids)
    for crit in ORDER:
        hit = found.get(crit)
        if hit is not None:
            return Check(False, crit, hit[0], hit[1], sol.v)
    return Check(True, v=sol.v)


# ------------------------------------------------------------------ pencarian per bus
KIND_TEXT = {"pv": "PLTS", "load": "beban"}
LIST_MAX = 10  # id yang disebut paling banyak pada rincian temuan


def element_text(key: Optional[str]) -> str:
    """Teks tampilan id elemen `Check.element`: id bus apa adanya, id saluran/trafo dari kunci cabang ("line:L2" ->
    "L2"), belitan trafo tiga belitan dengan sisinya ("trafo3:T:hv" -> "T (hv)"). Kosong bila None."""
    if key is None:
        return ""
    parts = str(key).split(":")
    if len(parts) == 3 and parts[0] == "trafo3":
        return f"{parts[1]} ({parts[2]})"
    if len(parts) == 2 and parts[0] in ("line", "trafo"):
        return parts[1]
    return str(key)


def _target(key: str) -> tuple:
    """(jenis, id) sasaran temuan untuk id elemen `Check.element`."""
    parts = str(key).split(":")
    return (parts[0], parts[1]) if len(parts) >= 2 else ("bus", str(key))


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


def search(pr: _Isl, cands: list, bus: int, kind: str, opt: HostingOptions, lims,
           start: Optional[tuple] = None, cancel: Optional[Callable[[], bool]] = None) -> KindResult:
    """Kapasitas tampung jenis `kind` di bus kasus `bus` atas jam kandidat `cands` (tidak kosong; spec §7.4, §12.2).

    1. Tambahan sebesar resolusi dinilai di semua kandidat; bila ada yang melanggar, hasilnya "zero".
    2. Di kandidat pembatas (baris `start[1]` bila `start` = (MW perkiraan, baris) diberikan, selain itu kandidat
       dengan `scale` terbesar): dari perkiraan, langkah resolusi yang berlipat dua ke atas atau ke bawah sampai
       mengapit batas (atau dari [resolusi, `p_upper`] bila tanpa perkiraan), lalu bagi dua sampai lebar <= resolusi.
       Hasilnya batas lolos terbesar `lo`.
    3. Cek monoton di kandidat pembatas pada lo x j/8, j = 1..7; pada pelanggaran pertama j, bagi dua diulang di
       [lo x (j-1)/8, lo x j/8].
    4. `lo` diverifikasi di semua kandidat. Kandidat pertama yang melanggar menjadi pembatas dengan batas atas `lo`
       (langkah 2 dan 3 diulang). Kandidat yang sudah pernah menjadi pembatas dan melanggar lagi hanya dibagi dua ulang
       di bawah `lo` (tanpa cek monoton), sehingga setiap kandidat menjadi pembatas paling banyak sekali.
    5. `lo` >= `p_upper` berarti "upper".

    `crit`, `element`, dan `value` dari evaluasi di batas atas apitan terakhir (pelanggaran pertama). `cancel()`
    diperiksa sebelum setiap evaluasi; bila True, melempar `gen_q.Cancelled`."""
    if not cands:
        raise ValueError("search memerlukan paling sedikit satu jam kandidat")
    top = p_upper(pr, bus, opt)
    r0 = min(RES_MW, top)

    def ev(c: Candidate, mw: float) -> Check:
        if cancel is not None and cancel():
            raise gen_q.Cancelled()
        return evaluate(pr, c, bus, kind, mw, opt, lims)

    def result(mw: float, status: str, c: Candidate, hit: Optional[Check]) -> KindResult:
        crit, elem, value = (hit.crit, hit.element, hit.value) if hit is not None else (None, None, None)
        return KindResult(float(mw), status, crit, elem, c.row, c.label, value)

    # 1. tambahan sekecil resolusi
    for c in cands:
        chk = ev(c, r0)
        if not chk.ok:
            return result(0.0, "zero", c, chk)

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

    def bracket(c: Candidate, guess: float, lo: float, hi: float, hit: Optional[Check]) -> tuple:
        """Apit batas dari perkiraan `guess` dengan langkah resolusi yang berlipat dua, di dalam [lo, hi]."""
        x = min(max(float(guess), lo), hi)
        if x <= lo or (x >= hi and hit is not None):
            return lo, hi, hit
        chk = ev(c, x)
        step = resolution(x)
        if chk.ok:
            lo = x
            while lo < hi:
                y = min(lo + step, hi)
                if y >= hi and hit is not None:
                    break
                chk = ev(c, y)
                if not chk.ok:
                    return lo, y, chk
                lo, step = y, 2.0 * step
            return lo, hi, hit
        hi, hit = x, chk
        while True:
            y = hi - step
            if y <= lo:
                return lo, hi, hit
            chk = ev(c, y)
            if chk.ok:
                return y, hi, hit
            hi, hit, step = y, chk, 2.0 * step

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

    by_row = {c.row: c for c in cands}
    lead = by_row.get(start[1]) if start is not None else None
    if lead is None:
        lead = max(cands, key=lambda c: c.scale)
    used = {id(lead)}
    lo, hi, hit = r0, top, None
    if start is not None:
        lo, hi, hit = bracket(lead, start[0], lo, hi, hit)
    lo, hi, hit = monotone(lead, *bisect(lead, lo, hi, hit))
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
        lead, (lo, hi, hit) = bad[0], (r0, lo, bad[1])
        if id(lead) in used:
            lo, hi, hit = bisect(lead, lo, hi, hit)
        else:
            used.add(id(lead))
            lo, hi, hit = monotone(lead, *bisect(lead, lo, hi, hit))
    if hit is None:
        return result(top, "upper", lead, None)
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
        cond = (f"Kondisi: level tetap, beban x {_num(opt.level_pv)} untuk PLTS dan x {_num(opt.level_load)} untuk "
                "beban tambahan; PLTS tambahan menghasilkan kapasitas penuh, PLTS yang ada kapasitas x faktor "
                "ketersediaan.")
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


def _stats(values: list) -> Optional[dict]:
    if not values:
        return None
    a = np.array(values, dtype=float)
    return {"count": len(values), "median": float(np.median(a)), "min": float(a.min()), "max": float(a.max())}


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
    dilewati (HC05). Jam kandidat dihitung sekali per pulau dan jenis. progress(selesai, jumlah bus dihitung) dipanggil
    setelah setiap bus; cancel() diperiksa sebelum setiap bus dan setiap evaluasi; bila True fungsi mengembalikan
    None."""
    t0 = time.perf_counter()
    opt = options or HostingOptions()
    per = prepare_period(net, year, TimeSeriesOptions(start=0, hours=8760, pf=opt.pf, curtail=False))
    lims = per.pf.limits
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

    kinds = [k for k in KINDS if k in opt.kinds]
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
            unready = plan.blocked or (isl is not None and isl.status != "empty")
            hb.skip = "pulau tak siap" if unready else "tak berenergi"
        else:
            todo.append((hb, hit))
        if hb.skip is not None:
            skipped[hb.skip].append(b.id)
        rows.append(hb)

    cache: dict = {}  # (id persiapan pulau, jenis) -> (persiapan, kandidat, [(baris, label) gagal di dasar])
    upper: dict = {k: [] for k in kinds}
    try:
        for n_done, (hb, (pr, i)) in enumerate(todo, 1):
            if cancel is not None and cancel():
                return None
            for kind in kinds:
                key = (id(pr), kind)
                if key not in cache:
                    lost: list = []
                    cache[key] = (pr, candidates(per, pr, kind, opt, lost), lost)
                cands = cache[key][1]
                if not cands:
                    continue
                kr = search(pr, cands, i, kind, opt, lims, None, cancel)
                setattr(hb, kind, kr)
                if kr.status == "upper":
                    upper[kind].append(hb.id)
            if progress is not None:
                progress(n_done, len(todo))
    except gen_q.Cancelled:
        return None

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
        issues.append(_issue("HC05", RULES["HC05"][1], "Bus dilewati karena " + "; ".join(parts) + ".", "bus", first))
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

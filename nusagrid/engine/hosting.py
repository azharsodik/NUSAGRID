"""Kapasitas tampung: MW PLTS dan MW beban terbesar yang bisa ditambahkan di satu bus tanpa melanggar kriteria.

Persiapan memakai ulang deret waktu (`timeseries.prepare_period`), sehingga jam t identik dengan deret waktu. Tambahan
di bus b masuk ke `hour_case` lewat `add` dan ikut neraca pro rata pembangkit pengatur (spec §12.1).

Modul ini menyediakan jam kandidat (`candidates`) dan evaluasi satu titik (`evaluate`). Keduanya tidak mengubah dan
tidak membaca keadaan per jam pulau deret waktu (`_Isl.q_last`, `state`, `last_v`, `last_in`, `ops`, `y_refs`): Q(V),
keadaan kendali awal, dan tegangan awal diberikan eksplisit dari `Candidate`, sehingga hasilnya tidak bergantung pada
urutan evaluasi. Satu-satunya isi pulau yang ditulis adalah tembolok admitansi per keadaan kendali (`_Isl.cache`), yang
isinya ditentukan keadaan itu saja.

Kasus dasar setiap kandidat mulai dari posisi tap dan tingkat shunt tercatat model dan start datar; evaluasi di
kandidat itu mulai dari keadaan kendali dan tegangan hasil dasarnya (spec §12.3). BESS jadwal mengikuti profil
jadwalnya pada jam itu dibatasi daya (tanpa SOC); BESS pangkas diam 0 MW (spec §12.6). Pembatasan produksi deret
waktu tidak dipakai.

Modul ini tanpa Qt.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Optional

import numpy as np

from ..core.profiles import assigned, hour_label, hourly, lookup
from . import gen_q
from .admittance import branch_flows, build_admittance
from .gen_q import pf_q, qv_curve
from .native import final_case, q_at_limit, solve_newton
from .native_ctrl import solve_controlled
from .postprocess import branch_loading
from .schema import ControlState, PFCase, PowerFlowOptions, RawSolution
from .timeseries import Period, _Isl, _net_load, hour_case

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
    if kind == "pv" and opt.use_step and p != 0.0:
        c0 = _without(cs, sol, vm, int(bus), p, q)
        s0 = solve_newton(c0, per.pf.tolerance, per.pf.max_iter, adm, v0=sol.v, enforce_q=False)
        if not s0.converged:
            found[DIVERGE] = (None, None)
        else:
            v0 = np.abs(s0.v)[pr.in_bus]
            d = np.abs(vm[pr.in_bus] - v0) / v0
            found[STEP] = _worst(d - opt.step_pct / 100.0, d * 100.0, bus_ids)
    for crit in ORDER:
        hit = found.get(crit)
        if hit is not None:
            return Check(False, crit, hit[0], hit[1], sol.v)
    return Check(True, v=sol.v)

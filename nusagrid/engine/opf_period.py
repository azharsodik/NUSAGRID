"""OPF periode (tahap 3): dispatch termurah banyak jam sekaligus dengan BESS ber-SOC dan batas laju naik/turun.

Injeksi per jam sama dengan OPF tahap 1 "Jam dari profil": `timeseries.prepare_period` untuk seluruh periode, lalu
`opf._hour_plan` per pulau per jam (beban = MW x pertumbuhan x profil(t); PLTS/PLTB berprofil sampai MW x profil(t);
pembangkit lain sampai MW x ketersediaan). Batas P = `opf._p_limits`; BESS beroperasi (rencana, jadi COD/ret tahun
varian) menjadi variabel dalam [-mw, +mw] (+ membuang).

LP DC per pulau (HiGHS lewat `scipy.optimize.linprog`, metode "highs"), formulasi PTDF tanpa rugi dengan kendala
cabang bertahap (spesifikasi §6.1, §10). Variabel per jam, berurutan: kolom P pembangkit (satu kolom berbiaya c1, atau
`SEGMENTS` potongan garis sama lebar antara batas bawah dan atas bila c2 > 0), BESS buang d >= 0, isi c >= 0, SOC akhir
jam, beban dilepas per bus berbeban, dan kelebihan dibuang per bus berpembangkit atau berbeban. Kendala:

* keseimbangan pulau per jam (MW): sum P + d - c + dilepas - dibuang = beban + gs (DC tanpa rugi);
* termal cabang berating seperti DC tahap 1 (`_island_net`: rating x thermal/100, MW); cabang tanpa rating bebas.
  Aliran = PTDF x (injeksi - Pbusinj) + Pfinj (sama dengan `opf._dc_flows`, bus slack menyeimbangkan). LP mula-mula
  tanpa kendala cabang; cabang-jam yang melanggar ditambahkan lalu LP diulang sampai semua batas terpenuhi
  (`FLOW_ROUNDS`);
* LMP bus = dual keseimbangan pulau + jumlah dual kendala cabang aktif x PTDF (biaya/MWh), sama dengan dual
  keseimbangan per bus formulasi B-theta;
* SOC (`ts_storage`): SOC(t) = SOC(t-1) - d/(eta E) + c eta/E, eta = akar efisiensi; soc0 sebelum jam pertama;
  SOC dalam [soc_min, soc_max] pada akhir tiap jam; `final_soc` menambah SOC akhir jendela >= soc0;
* laju |P(t) - P(t-1)| <= `typical.ramp_limit` (MW/jam); jam pertama tanpa batas bila `p_prev` None.

Biaya objektif: potongan garis, keausan c1 BESS x MWh dibuang, dan VOLL x kelonggaran (VOLL = `VOLL_FACTOR` x c1
efektif tertinggi pulau, minimal `VOLL_MIN`). Biaya yang dilaporkan dihitung ulang dengan polinomial asli pada P hasil
ditambah keausan, tanpa VOLL. Jam dengan kelonggaran > `SLACK_EPS` tidak layak (OPF12). Hasil diperiksa ulang jam
demi jam (SOC, daya BESS, batas P, laju, keseimbangan, termal; `CHECK_TOL`), pelanggaran memberi OPF13.

Tugas ini: mode DC dengan satu jendela (periode <= `WINDOW` jam). Pembanding tanpa BESS, jendela berurutan, dan mode
AC menyusul. Modul ini tanpa Qt dan tanpa pandapower.
"""
from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

import numpy as np

from ..core.constants import BESS_DEFAULTS, BESS_HOURS_TYPICAL
from ..core.model import Network, gen_data_error
from ..core.profiles import HOURS, hour_label
from ..fmt import code, fm
from . import opf as _opf
from .opf import (
    AT_TOL, MODES, RULES, OpfOptions, _Cancelled, _bridge_overloads, _dc_flows, _hint, _hour_plan, _island_names,
    _issue, _limited, _limits, _listed, _model_issues, _p_limits, _pf_options, _ready_islands, _ref_bus,
    _sorted_issues,
)
from .postprocess import model_hash
from .schema import REF
from .timeseries import TimeSeriesOptions, _hours_text, _period_hours, prepare_period
from .typical import COST_TYPICAL, gen_cost, ramp_limit

SEGMENTS = 10  # potongan garis biaya c2 > 0
WINDOW = 168  # jam per jendela LP
LOOKAHEAD = 24  # jam pandangan ke depan jendela (Task 3)
AC_MAX_HOURS = 744
VOLL_FACTOR = 10.0
VOLL_MIN = 1000.0  # biaya/MWh
SLACK_EPS = 1e-6  # MW: kelonggaran di atas ini membuat jam tidak layak
CHECK_TOL = 1e-6  # toleransi pemeriksaan ulang (MW, pu SOC)
FLOW_TOL = 1e-4  # MW: cabang sejauh ini dari batasnya dianggap mengikat (jenis OPF12 kemacetan)
FLOW_ADD_TOL = 1e-7  # MW: cabang-jam di atas batas + ini ditambahkan sebagai kendala
FLOW_ROUNDS = 30  # ulangan LP paling banyak untuk kendala cabang bertahap
MILP_TIME_S = 30.0  # detik per jendela untuk MILP arah BESS (ketetapan T2-g)
DIR_ROUNDS = 5  # ulangan LP paling banyak untuk mengunci arah BESS pada jam isi-buang bersamaan
FLOW_NEAR = 0.05  # bila ada pelanggaran, cabang-jam di atas (1 - ini) x batas ikut ditambahkan (ulangan lebih sedikit)
PERIOD_LABEL = "Periode"

MILP_GAP = 1e-9  # celah relatif MILP: objektif didominasi VOLL, celah bawaan 1e-4 dapat menyisakan kelonggaran
HEURISTIC_NOTE = ("arah BESS heuristik: arah isi/buang BESS ditetapkan dengan penguncian bertahap karena MILP arah "
                  "gagal atau melewati batas waktu, sehingga kelonggaran jam itu mungkin dapat dihindari.")
KIND_CAP = "beban melebihi kapasitas"
KIND_PMIN = "pmin melebihi beban"
KIND_FLOW = "kemacetan cabang"
KIND_RAMP = "batas laju"


# ------------------------------------------------------------------ data
@dataclass
class PeriodBess:
    """BESS beroperasi yang menjadi variabel LP. `eta`: efisiensi satu arah. `typical`: data kosong diisi bawaan."""

    id: str
    bus: str
    mw: float
    e_mwh: float
    eff: float
    eta: float
    soc_min: float
    soc_max: float
    soc0: float
    wear: float  # c1 keausan (biaya/MWh dibuang)
    typical: list = field(default_factory=list)  # teks nilai bawaan yang dipakai


@dataclass
class PeriodIsland:
    """Satu pulau dioptimalkan sepanjang periode. `hour_plans[t]`: (pulau jam t, id slack terkurang) dari
    `opf._hour_plan`. Larik per jam: `lo`/`hi` (jam, pembangkit) batas P, `load` (jam, bus) beban bus (MW), `demand`
    beban + gs. `ramp` (pembangkit,) MW/jam, NaN = tanpa batas. DC: `rated` indeks cabang berating, `ptdf` (cabang
    berating, bus; kolom bus slack nol), `pfinj` (cabang,) dan `pbusinj` (bus,) dalam MW, `lim` batas termal MW (inf =
    bebas)."""

    isl: object
    ref: str
    names: str
    hour_plans: list
    bus_ids: list
    gens: list  # GenSlot non-BESS (urutan isl.gens)
    bess: list  # [PeriodBess]
    held: list  # id BESS yang ditahan 0 MW (data tidak sah atau daya nol)
    lo: np.ndarray
    hi: np.ndarray
    load: np.ndarray
    demand: np.ndarray
    costs: np.ndarray  # (pembangkit, 3): c0, c1, c2
    ramp: np.ndarray
    ramp_typical: list
    voll: float
    gbus: np.ndarray
    bbus_idx: np.ndarray  # bus tiap BESS
    rated: np.ndarray
    ptdf: np.ndarray
    pfinj: np.ndarray
    pbusinj: np.ndarray
    lim: np.ndarray
    ref_i: int


@dataclass
class PeriodInputs:
    """Masukan periode: tahun, jam mulai, jam nyata (dipotong di akhir tahun), rencana, pulau dioptimalkan, temuan
    persiapan, batas (v_min, v_max, thermal), biaya per pembangkit, dan penanda rencana terblokir."""

    year: int
    start: int
    hours: int
    plan: object
    islands: list
    issues: list
    lims: tuple
    costs: dict
    gm: dict
    blocked: bool = False


@dataclass
class WindowSolution:
    """Hasil satu LP jendela [t0, t1) satu pulau. `p` (jam, pembangkit), `pb` (jam, BESS; + membuang), `soc` SOC akhir
    jam, `shed`/`spill` (jam,) MW, `lmp` (jam, bus) biaya/MWh, `flow` (jam, cabang) MW, `ramp_bind` (jam,
    pembangkit): pembangkit bergerak sebesar batas lajunya pada jam itu (laju 0 tidak terhitung), `status` HiGHS (0 = optimal) dan
    pesannya, `ramp_relaxed` (jam, pembangkit): batas laju jam itu dilepas karena batas P jam itu bergerak lebih
    cepat daripada laju (OPF11). `dis`/`chg` tidak pernah keduanya positif pada jam yang sama (lihat
    `_net_bess`)."""

    p: np.ndarray
    pb: np.ndarray
    dis: np.ndarray
    chg: np.ndarray
    soc: np.ndarray
    shed: np.ndarray
    spill: np.ndarray
    lmp: np.ndarray
    flow: np.ndarray
    ramp_bind: np.ndarray
    status: int
    message: str = ""
    ramp_relaxed: Optional[np.ndarray] = None
    heuristic_dir: bool = False  # arah BESS dari kunci rakus tanpa MILP (MILP gagal atau lewat waktu)


@dataclass
class OpfPeriodGen:
    id: str
    bus: str
    tp: str
    mwh: float
    cost: float
    cf: float  # faktor kapasitas: MWh / (MW x jam)
    h_pmin: int  # jam menempel batas bawah
    h_pmax: int
    h_ramp: int  # jam laju mengikat
    typical_ramp: bool


@dataclass
class OpfPeriodBess:
    id: str
    bus: str
    e_mwh: float
    charge_mwh: float  # diambil dari jaringan
    discharge_mwh: float  # diberikan ke jaringan
    cycles: float  # MWh dibuang / E
    soc_lo: float
    soc_hi: float
    lmp_charge: Optional[float]  # LMP rata-rata tertimbang MW isi
    lmp_discharge: Optional[float]
    wear_cost: float


@dataclass
class OpfPeriodResult:
    """Hasil OPF periode. `status`: "optimal", "check" (jam tidak layak OPF12 atau pemeriksaan ulang OPF13), atau
    "failed". `cost` = biaya polinomial pembangkit + keausan BESS, tanpa VOLL. `hour_status`: "ok", "infeasible",
    "relaxed", atau "failed" per jam. `cost_nobess`, `value`, `hour_cost_nobess`, dan `unserved_avoided_mwh` diisi
    pembanding tanpa BESS (Task 3)."""

    status: str
    mode: str
    year: int
    start: int
    hours: int
    label: str
    cost: Optional[float] = None
    wear_cost: float = 0.0
    cost_nobess: Optional[float] = None
    value: Optional[float] = None
    value_voll: bool = False
    unserved_mwh: float = 0.0
    spill_mwh: float = 0.0
    unserved_avoided_mwh: Optional[float] = None
    gen_mwh: float = 0.0
    load_mwh: float = 0.0
    loss_mwh: float = 0.0
    charge_mwh: float = 0.0
    discharge_mwh: float = 0.0
    ramp_hours: int = 0
    infeasible_hours: int = 0
    hour_cost: np.ndarray = field(default_factory=lambda: np.zeros(0))
    hour_cost_nobess: Optional[np.ndarray] = None
    hour_gen: np.ndarray = field(default_factory=lambda: np.zeros(0))
    hour_load: np.ndarray = field(default_factory=lambda: np.zeros(0))
    hour_bess: np.ndarray = field(default_factory=lambda: np.zeros(0))
    lmp_min: np.ndarray = field(default_factory=lambda: np.zeros(0))
    lmp_avg: np.ndarray = field(default_factory=lambda: np.zeros(0))
    lmp_max: np.ndarray = field(default_factory=lambda: np.zeros(0))
    hour_status: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype="<U10"))
    gen_ids: list = field(default_factory=list)
    gen_p: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))
    bess_ids: list = field(default_factory=list)
    soc: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))
    bus_ids: list = field(default_factory=list)
    bus_lmp: Optional[np.ndarray] = None
    gens: list = field(default_factory=list)
    bess: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    assumptions: list = field(default_factory=list)
    model_hash: str = ""
    options: dict = field(default_factory=dict)
    currency: str = "USD"
    elapsed_s: float = 0.0


# ------------------------------------------------------------------ persiapan
def _bess_data(s, g) -> Optional[PeriodBess]:
    """Data BESS variabel LP, atau None bila ditahan 0 MW (data tidak sah atau daya nol). Aturan nilai kosong sama
    dengan `ts_storage.make_batteries`."""
    mw = float(s.cap)
    if gen_data_error(g) is not None or not mw > 0:
        return None
    used: list = []
    val = {}
    for key in ("eff", "soc_min", "soc_max", "soc0"):
        v = getattr(g, key)
        if v is None:
            v = BESS_DEFAULTS[key]
            used.append(key)
        val[key] = float(v)
    e = float(g.e_mwh) if g.e_mwh is not None else BESS_HOURS_TYPICAL * mw
    if g.e_mwh is None:
        used.append("e_mwh")
    if not e > 0:
        return None
    soc0 = min(max(val["soc0"], val["soc_min"]), val["soc_max"])
    (_c0, c1, _c2), _typ = gen_cost(g)
    return PeriodBess(s.id, s.bus, mw, e, val["eff"], math.sqrt(val["eff"]), val["soc_min"], val["soc_max"], soc0,
                      float(c1), used)


def _dc_matrices(case, isl, thermal: float) -> tuple:
    """(rated, ptdf, pfinj, pbusinj, lim) pulau (lihat `PeriodIsland`), dengan susunan B dan pergeseran fasa sama
    dengan `opf._dc_flows`."""
    from scipy import sparse
    from scipy.sparse.linalg import splu

    n, m = case.n, case.nbr
    base = float(case.base_mva)
    lim = np.full(m, np.inf)
    if math.isfinite(thermal):
        for k in range(m):
            if _limited(isl, k):
                lim[k] = float(isl.ratings[k]) * thermal / 100.0
    rated = np.flatnonzero(np.isfinite(lim))
    if m == 0:
        return rated, np.zeros((0, n)), np.zeros(0), np.zeros(n), lim
    tap = np.where(case.tap == 0, 1.0, case.tap)
    b = 1.0 / (case.x * tap)
    rows = np.arange(m)
    cft = sparse.csr_matrix((np.r_[np.ones(m), -np.ones(m)], (np.r_[rows, rows], np.r_[case.f, case.t])), (m, n))
    bf = (sparse.diags(b) @ cft).tocsr()
    bbus = (cft.T @ bf).tocsc()
    pfinj = -b * np.radians(case.shift)
    pbusinj = np.asarray(cft.T @ pfinj).ravel()
    ptdf = np.zeros((len(rated), n))
    ref = int(np.flatnonzero(case.kind == REF)[0])
    keep = np.flatnonzero(np.arange(n) != ref)
    if len(rated) and len(keep):
        lu = splu(bbus[keep][:, keep].tocsc())
        # PTDF_r = Bf_r B^-1: B simetris, jadi B^-1 Bf_r^T
        ptdf[:, keep] = lu.solve(np.asarray(bf[rated][:, keep].toarray().T)).T
    return rated, ptdf, pfinj * base, pbusinj * base, lim


def build_inputs(net: Network, year: int, opt: OpfOptions) -> PeriodInputs:
    """Persiapan periode: rencana tahun varian, pulau dioptimalkan (OPF02 untuk yang lain), pulau-jam per jam dari
    `opf._hour_plan`, batas P, beban, BESS beroperasi, laju, VOLL, dan matriks DC. Model tidak diubah."""
    lims = _limits(opt)
    pf = _pf_options(opt)
    per = prepare_period(net, year, TimeSeriesOptions(start=int(opt.start), hours=int(opt.hours), pf=pf,
                                                      curtail=False))
    plan = per.plan
    gm = {g.id: g for g in net.gens}
    ready, issues = _ready_islands(plan)
    inp = PeriodInputs(year, per.start, per.hours, plan, [], issues + list(per.issues), lims, {}, gm,
                       bool(plan.blocked))
    if plan.blocked:
        return inp
    preps = {pr.isl.index: pr for pr in per.preps}
    T = per.hours
    thermal = lims[2]
    for base in ready:
        pr = preps[base.index]
        hps = [_hour_plan(pr, per.P[t]) for t in range(T)]
        isl0 = hps[0][0] if hps else base
        case = isl0.case
        bidx = {b: i for i, b in enumerate(case.bus_ids)}
        gj = [j for j, s in enumerate(isl0.gens) if s.tp != "bess"]
        bj = [j for j, s in enumerate(isl0.gens) if s.tp == "bess"]
        gens = [isl0.gens[j] for j in gj]
        ng, n = len(gj), case.n
        lo, hi = np.zeros((T, ng)), np.zeros((T, ng))
        load = np.zeros((T, n))
        for t, (hisl, _netted) in enumerate(hps):
            for k, j in enumerate(gj):
                s = hisl.gens[j]
                lo[t, k], hi[t, k] = _p_limits(s, gm[s.id])
            for d, p, _q in hisl.loads:
                load[t, bidx[d.bus]] += float(p)
        demand = load + np.asarray(case.gs, dtype=float)[None, :]
        for s in isl0.gens:
            inp.costs[s.id] = gen_cost(gm[s.id])
        costs = np.array([inp.costs[s.id][0] for s in gens], dtype=float).reshape(ng, 3)
        ramp, rtyp = np.full(ng, np.nan), []
        for k, s in enumerate(gens):
            r, typical = ramp_limit(gm[s.id])
            if r is not None:
                ramp[k] = max(0.0, float(r))
            rtyp.append(bool(typical) and r is not None)
        bess, held = [], []
        for j in bj:
            s = isl0.gens[j]
            b = _bess_data(s, gm[s.id])
            (bess if b is not None else held).append(b if b is not None else s.id)
        mc = [c1 + 2.0 * max(c2, 0.0) * float(hi[:, k].max() if T else 0.0) for k, (_c0, c1, c2) in enumerate(costs)]
        mc += [b.wear for b in bess]
        voll = max(VOLL_MIN, VOLL_FACTOR * max(mc, default=0.0))
        rated, ptdf, pfinj, pbusinj, lim = _dc_matrices(case, isl0, thermal)
        ref = _ref_bus(isl0)
        inp.islands.append(PeriodIsland(
            isl0, ref, _island_names(isl0, plan), hps, list(case.bus_ids), gens, bess, held, lo, hi, load, demand,
            costs, ramp, rtyp, voll, np.array([bidx[s.bus] for s in gens], dtype=int),
            np.array([bidx[b.bus] for b in bess], dtype=int), rated, ptdf, pfinj, pbusinj, lim,
            int(np.flatnonzero(case.kind == REF)[0])))
    return inp


# ------------------------------------------------------------------ LP satu jendela
def solve_window(inp: PeriodInputs, island, t0: int, t1: int, soc_start, p_prev, final_soc: bool, bess_on: bool,
                 cancel: Optional[Callable[[], bool]] = None) -> WindowSolution:
    """Satu LP untuk jam [t0, t1) satu pulau (`island`: indeks di `inp.islands` atau `PeriodIsland`). `soc_start`:
    SOC sebelum jam t0 per BESS (None = soc0). `p_prev`: P pembangkit jam t0 - 1 (None = jam t0 tanpa batas laju).
    `final_soc`: SOC akhir jendela >= soc0. `bess_on` False menahan BESS 0 MW. cancel() True: `opf._Cancelled`
    (diperiksa sebelum setiap ulangan LP)."""
    from scipy import sparse
    from scipy.optimize import linprog

    pi = inp.islands[island] if isinstance(island, int) else island
    if cancel is not None and cancel():
        raise _Cancelled
    T = int(t1 - t0)
    n, ng, nb = len(pi.bus_ids), len(pi.gens), len(pi.bess)
    lo, hi = pi.lo[t0:t1], pi.hi[t0:t1]
    c1, c2 = pi.costs[:, 1], pi.costs[:, 2]
    quad = c2 > 0
    ncols = np.where(quad, SEGMENTS, 1)
    gstart = np.r_[0, np.cumsum(ncols)[:-1]].astype(int) if ng else np.zeros(0, dtype=int)
    ncol = int(ncols.sum())
    # bus kelonggaran: dilepas di bus berbeban positif, dibuang di bus berpembangkit/BESS atau berbeban
    dem = pi.demand[t0:t1]
    has_gen = np.zeros(n, dtype=bool)
    has_gen[pi.gbus] = True
    has_gen[pi.bbus_idx] = True
    shed_bus = np.flatnonzero((dem > 0).any(axis=0))
    spill_bus = np.flatnonzero(has_gen | (dem != 0).any(axis=0))
    nsh, nsp = len(shed_bus), len(spill_bus)
    o_g = 0
    o_d = o_g + ncol
    o_c, o_s = o_d + nb, o_d + 2 * nb
    o_sh = o_s + nb
    o_sp = o_sh + nsh
    nv = o_sp + nsp

    # ---- batas dan biaya per jam (T, nv)
    lb, ub, cost = np.zeros((T, nv)), np.zeros((T, nv)), np.zeros((T, nv))
    const = np.zeros((T, ng))  # P = const + jumlah kolom
    for k in range(ng):
        a = o_g + int(gstart[k])
        if quad[k]:
            w = np.maximum(hi[:, k] - lo[:, k], 0.0) / SEGMENTS
            const[:, k] = lo[:, k]
            for s in range(SEGMENTS):
                ub[:, a + s] = w
                cost[:, a + s] = c1[k] + c2[k] * (2.0 * lo[:, k] + (2 * s + 1) * w)
        else:
            lb[:, a], ub[:, a] = lo[:, k], np.maximum(hi[:, k], lo[:, k])
            cost[:, a] = c1[k]
    for i, b in enumerate(pi.bess):
        ub[:, o_d + i] = ub[:, o_c + i] = b.mw if bess_on else 0.0
        cost[:, o_d + i] = b.wear
        lb[:, o_s + i], ub[:, o_s + i] = b.soc_min, b.soc_max
        if final_soc and T:
            lb[T - 1, o_s + i] = max(b.soc_min, b.soc0)
    ub[:, o_sh:o_sp] = np.maximum(dem[:, shed_bus], 0.0)
    gen_cap = np.zeros((T, n))
    np.add.at(gen_cap, (slice(None), pi.gbus), np.maximum(hi, lo))
    for i, b in enumerate(pi.bess):
        gen_cap[:, pi.bbus_idx[i]] += b.mw
    ub[:, o_sp:] = gen_cap[:, spill_bus] + np.maximum(-dem[:, spill_bus], 0.0)
    cost[:, o_sh:] = pi.voll

    # ---- injeksi bus per variabel (bus x nv) dan kolom P per pembangkit (pembangkit x nv)
    gcol = np.concatenate([np.full(ncols[k], k) for k in range(ng)]) if ng else np.zeros(0, dtype=int)
    gsel = sparse.csr_matrix((np.ones(ncol), (gcol, o_g + np.arange(ncol))), (ng, nv))
    rb = np.arange(nb)
    inj = sparse.csr_matrix((np.r_[np.ones(ncol), np.ones(nb), -np.ones(nb), np.ones(nsh), -np.ones(nsp)],
                             (np.r_[pi.gbus[gcol] if ng else np.zeros(0, int), pi.bbus_idx, pi.bbus_idx, shed_bus,
                                    spill_bus],
                              np.r_[o_g + np.arange(ncol), o_d + rb, o_c + rb, o_sh + np.arange(nsh),
                                    o_sp + np.arange(nsp)])), (n, nv))
    const_bus = np.zeros((T, n))
    np.add.at(const_bus, (slice(None), pi.gbus), const)

    # ---- keseimbangan pulau per jam
    eye = sparse.identity(T, format="csr")
    a_bal = sparse.csr_matrix(np.asarray(inj.sum(axis=0)).reshape(1, nv))
    eq_rows = [sparse.kron(eye, a_bal, format="csr")]
    eq_rhs = [(dem - const_bus).sum(axis=1)]

    # ---- SOC: soc(t) - soc(t-1) + d/(eta E) - c eta/E = 0
    if nb:
        eta = np.array([b.eta for b in pi.bess])
        e = np.array([b.e_mwh for b in pi.bess])
        cur = sparse.csr_matrix((np.r_[np.ones(nb), 1.0 / (eta * e), -eta / e],
                                 (np.r_[rb, rb, rb], np.r_[o_s + rb, o_d + rb, o_c + rb])), (nb, nv))
        prev = sparse.csr_matrix((-np.ones(nb), (rb, o_s + rb)), (nb, nv))
        sub = sparse.eye(T, k=-1, format="csr")
        eq_rows.append(sparse.kron(eye, cur, format="csr") + sparse.kron(sub, prev, format="csr"))
        s0 = np.array([b.soc0 for b in pi.bess]) if soc_start is None else np.asarray(soc_start, dtype=float)
        rhs = np.zeros((T, nb))
        rhs[0] = s0
        eq_rhs.append(rhs.ravel())
    a_eq = sparse.vstack(eq_rows, format="csr")
    b_eq = np.concatenate(eq_rhs)

    # ---- laju: |P(t) - P(t-1)| <= R, hanya pembangkit yang lajunya dapat mengikat pada jendela ini
    ub_rows, ub_rhs = [], []
    prev_arr = None if p_prev is None else np.asarray(p_prev, dtype=float).reshape(ng)
    span = (np.maximum(hi, lo).max(axis=0) - lo.min(axis=0)) if T else np.zeros(ng)
    if prev_arr is not None and T:
        span = np.maximum(span, np.maximum(np.abs(np.maximum(hi, lo).max(axis=0) - prev_arr),
                                           np.abs(prev_arr - lo.min(axis=0))))
    ramped = np.flatnonzero(np.isfinite(pi.ramp) & (pi.ramp < span + AT_TOL))
    first = 0 if p_prev is not None else 1
    relaxed = _ramp_relax(lo, np.maximum(hi, lo), pi.ramp, ramped, prev_arr)
    ramp_t = ramp_k = np.zeros(0, dtype=int)  # jam dan pembangkit tiap baris laju (blok naik; blok turun sama)
    if len(ramped) and T > first:
        rsel = gsel[ramped]
        hrs = np.arange(first, T)  # jam tiap baris laju
        rows = len(hrs)
        back = hrs >= 1
        d = sparse.csr_matrix((np.r_[np.ones(rows), -np.ones(int(back.sum()))],
                               (np.r_[np.arange(rows), np.arange(rows)[back]], np.r_[hrs, hrs[back] - 1])), (rows, T))
        a_r = sparse.kron(d, rsel, format="csr")
        # P(t) - P(t-1) = kolom(t) - kolom(t-1) + const(t) - P tetap jam sebelumnya (const(t-1), atau p_prev di t0)
        before = np.vstack([prev_arr.reshape(1, ng) if prev_arr is not None else np.zeros((1, ng)), const[:-1]])
        dc = (const - before)[hrs]
        R = pi.ramp[ramped][None, :]
        keep = ~relaxed[hrs][:, ramped].ravel()  # baris laju yang dilepas tidak dipasang
        ramp_t = np.repeat(hrs, len(ramped))[keep]
        ramp_k = np.tile(ramped, rows)[keep]
        a_r = a_r[np.flatnonzero(keep)]
        ub_rows += [a_r, -a_r]
        ub_rhs += [(R - dc[:, ramped]).ravel()[keep], (R + dc[:, ramped]).ravel()[keep]]
    n_fixed = sum(r.shape[0] for r in ub_rows)

    # ---- cabang berating: aliran = H x(t) + f0(t); kendala ditambahkan bertahap
    # Perkalian matriks padat dihindari (semuanya lewat matriks jarang): BLAS berutas banyak berebut inti dengan utas
    # HiGHS yang masih hidup sesudah linprog, sehingga perkalian kecil pun menjadi berdetik-detik.
    nr = len(pi.rated)
    if nr:
        ptdf_s = sparse.csr_matrix(pi.ptdf)
        h_mat = (ptdf_s @ inj).tocsr()  # (berating, nv)
        h_mat.data[np.abs(h_mat.data) < 1e-12] = 0.0
        h_mat.eliminate_zeros()
        f0 = np.asarray(ptdf_s @ (const_bus - dem - pi.pbusinj[None, :]).T).T + pi.pfinj[pi.rated][None, :]
        lim = pi.lim[pi.rated]
    active = np.zeros((T, nr, 2), dtype=bool)  # (jam, cabang, arah +/-) sudah menjadi kendala
    flow_rows: list = []  # (jam, cabang, tanda)
    c_vec = cost.ravel()
    eta_b = np.array([b.eta for b in pi.bess])

    def ub_system() -> tuple:
        """(A_ub, b_ub) saat ini: laju dan kendala cabang yang sudah aktif."""
        rows_all = list(ub_rows)
        rhs_all = list(ub_rhs)
        if flow_rows:
            fr = np.array(flow_rows, dtype=int)
            tt, kk, sg = fr[:, 0], fr[:, 1], np.where(fr[:, 2] == 0, 1.0, -1.0)
            coo = (sparse.diags(sg) @ h_mat[kk]).tocoo()
            # kolom jam tt: geser indeks kolom ke blok jam itu
            rows_all.append(sparse.csr_matrix((coo.data, (coo.row, coo.col + tt[coo.row] * nv)), (len(fr), T * nv)))
            rhs_all.append(lim[kk] - sg * f0[tt, kk])
        if not rows_all:
            return sparse.csr_matrix((0, T * nv)), np.zeros(0)
        return sparse.vstack(rows_all, format="csr"), np.concatenate(rhs_all)

    def add_flow_rows(xv: np.ndarray) -> bool:
        """Tambahkan cabang-jam yang melanggar (dan yang dekat batasnya) sebagai kendala. True bila ada yang baru."""
        if not nr:
            return False
        fl = np.asarray(h_mat @ xv.reshape(T, nv).T).T + f0
        new_pos = (fl > lim[None, :] + FLOW_ADD_TOL) & ~active[:, :, 0]
        new_neg = (fl < -lim[None, :] - FLOW_ADD_TOL) & ~active[:, :, 1]
        if not new_pos.any() and not new_neg.any():
            return False
        # cabang yang melanggar ikut dibatasi pada semua jam jendela (arah itu); cabang lain yang sudah dekat batasnya
        # ditambahkan pada jam itu saja
        near = (1.0 - FLOW_NEAR) * lim[None, :]
        new_pos = (new_pos.any(axis=0)[None, :] | (fl > near)) & ~active[:, :, 0]
        new_neg = (new_neg.any(axis=0)[None, :] | (fl < -near)) & ~active[:, :, 1]
        for sign, mask in ((0, new_pos), (1, new_neg)):
            for t, k in zip(*np.nonzero(mask)):
                active[t, k, sign] = True
                flow_rows.append((int(t), int(k), sign))
        return True

    def solve_flows(ubv: np.ndarray):
        """LP dengan kendala cabang bertahap (daftar aktif dipakai ulang antarpanggilan). Kembali (sol, None) atau
        (None, WindowSolution gagal)."""
        bounds = np.column_stack([lb.ravel(), ubv.ravel()])
        sol = None
        for _round in range(FLOW_ROUNDS):
            if cancel is not None and cancel():
                raise _Cancelled
            a_ub, b_ub = ub_system()
            sol = linprog(c_vec, A_ub=a_ub if a_ub.shape[0] else None, b_ub=b_ub if a_ub.shape[0] else None,
                          A_eq=a_eq, b_eq=b_eq, bounds=bounds, method="highs")
            if sol.status != 0 or sol.x is None or not add_flow_rows(sol.x):
                break
        else:
            return None, _failed_window(T, ng, nb, n, len(pi.lim), -1,
                                        f"kendala cabang belum terpenuhi sesudah {FLOW_ROUNDS} ulangan")
        if sol is None or sol.status != 0 or sol.x is None:
            return None, _failed_window(T, ng, nb, n, len(pi.lim), -1 if sol is None else int(sol.status),
                                        "" if sol is None else str(sol.message))
        return sol, None

    def solve_milp(binmask: np.ndarray, ub_free: np.ndarray, ub_now: np.ndarray, deadline: float):
        """Ketetapan T2-g: MILP (`scipy.optimize.milp`, HiGHS) dengan biner arah u per jam-BESS pada `binmask`
        (buang <= mw u, isi <= mw (1 - u)); kunci arah LP pada jam itu dilepas, jam lain tetap kontinu. Kendala cabang
        bertahap seperti LP. Berhenti pada `deadline` (perf_counter). Kembali (batas atas baru dengan arah hasil MILP
        terkunci, x MILP), atau None bila MILP gagal atau melewati batas waktu."""
        from scipy.optimize import Bounds, LinearConstraint, milp

        pairs = np.argwhere(binmask)
        nbin = len(pairs)
        ubm = ub_now.copy()
        for t, i in pairs:
            ubm[t, o_d + i], ubm[t, o_c + i] = ub_free[t, o_d + i], ub_free[t, o_c + i]
        cap = np.array([max(ub_free[t, o_d + i], ub_free[t, o_c + i]) for t, i in pairs])
        r = np.arange(nbin)
        col_d = pairs[:, 0] * nv + o_d + pairs[:, 1]
        col_c = pairs[:, 0] * nv + o_c + pairs[:, 1]
        nx = T * nv
        a_bin = sparse.csr_matrix((np.r_[np.ones(nbin), -cap, np.ones(nbin), cap],
                                   (np.r_[r, r, nbin + r, nbin + r], np.r_[col_d, nx + r, col_c, nx + r])),
                                  (2 * nbin, nx + nbin))
        b_bin = np.r_[np.zeros(nbin), cap]
        c_m = np.r_[c_vec, np.zeros(nbin)]
        integ = np.r_[np.zeros(nx), np.ones(nbin)]
        bnd = Bounds(np.r_[lb.ravel(), np.zeros(nbin)], np.r_[ubm.ravel(), np.ones(nbin)])
        a_eq_m = sparse.hstack([a_eq, sparse.csr_matrix((a_eq.shape[0], nbin))], format="csr")
        for _round in range(FLOW_ROUNDS):
            if cancel is not None and cancel():
                raise _Cancelled
            left = deadline - time.perf_counter()
            if left <= 0:
                return None
            a_ub, b_ub = ub_system()
            a_ub_m = sparse.vstack([sparse.hstack([a_ub, sparse.csr_matrix((a_ub.shape[0], nbin))]), a_bin],
                                   format="csr")
            cons = [LinearConstraint(a_eq_m, b_eq, b_eq), LinearConstraint(a_ub_m, -np.inf, np.r_[b_ub, b_bin])]
            try:
                res = milp(c_m, integrality=integ, bounds=bnd, constraints=cons,
                           options={"time_limit": float(left), "disp": False, "mip_rel_gap": MILP_GAP})
            except Exception:  # galat pemecah diperlakukan sama dengan gagal
                return None
            if res.status != 0 or res.x is None:
                return None
            if not add_flow_rows(res.x[:nx]):
                break
        else:
            return None
        u = res.x[nx:] > 0.5
        out = ub_now.copy()
        for (t, i), up in zip(pairs, u):
            if up:  # buang boleh
                out[t, o_d + i], out[t, o_c + i] = ub_free[t, o_d + i], 0.0
            else:
                out[t, o_d + i], out[t, o_c + i] = 0.0, ub_free[t, o_c + i]
        return out, res.x[:nx]

    def overlap_of(xv: np.ndarray) -> tuple:
        """(jam-BESS tumpang tindih dengan pembuangan > SLACK_EPS, arah bersih isi, pembuangan per jam-BESS)."""
        xr = xv.reshape(T, nv)
        dd, cc = xr[:, o_d:o_c], xr[:, o_c:o_s]
        charge_dir = cc * eta_b[None, :] ** 2 >= dd  # arah bersih: isi
        waste = np.where(charge_dir, dd * (1.0 / eta_b[None, :] ** 2 - 1.0), cc * (1.0 - eta_b[None, :] ** 2))
        waste = np.where((dd > 0) & (cc > 0), waste, 0.0)
        return waste > SLACK_EPS, charge_dir, waste

    # Isi dan buang bersamaan adalah "pembuang" energi gratis bagi LP (kelebihan berbiaya VOLL). Jam BESS dengan
    # pembuangan bersih > SLACK_EPS dikunci ke arah bersihnya (batas atas buang atau isi = 0), lalu LP diulang sampai
    # tidak ada jam yang tumpang tindih. Sesudah DIR_ROUNDS ulangan, semua jam dikunci ke arah bersihnya (c eta^2 >= d:
    # buang dikunci, termasuk jam diam; selain itu isi dikunci) dan LP diulang sekali lagi; dengan semua arah terkunci
    # tumpang tindih tidak mungkin, jadi jadwal akhir selalu fisik dan optimum LP di bawah kunci arah itu.
    # Kunci rakus ini dapat memilih arah yang salah; bila sesudahnya masih ada kelonggaran > SLACK_EPS, jendela
    # diselesaikan ulang dengan MILP berbiner arah pada jam-BESS yang pernah tumpang tindih atau terkunci (T2-g), lalu
    # LP diulang dengan arah MILP terkunci untuk jadwal dan LMP. Jam-BESS tanpa biner tetap kontinu, jadi MILP (atau
    # LP ulangnya) dapat memindahkan isi-buang bersamaan ke jam lain: jam itu ditambahkan ke himpunan biner dan MILP
    # diulang dalam batas waktu `MILP_TIME_S` yang sama sampai tidak ada tumpang tindih (himpunan biner tumbuh tiap
    # ulangan, jadi berhingga). Hanya MILP gagal atau lewat waktu yang membuat hasil LP rakus dipakai dan ditandai
    # "arah BESS heuristik".
    ub_free = ub.copy()
    locked = np.zeros((T, nb), dtype=bool)
    heuristic = False
    for dir_round in range(DIR_ROUNDS + 2):
        sol, bad_w = solve_flows(ub)
        if bad_w is not None:
            return bad_w
        if not nb:
            break
        overlap, charge_dir, _w = overlap_of(sol.x)
        if not overlap.any() or dir_round == DIR_ROUNDS + 1:
            break
        lock = overlap if dir_round < DIR_ROUNDS else np.ones_like(overlap)
        locked |= lock
        for t, i in zip(*np.nonzero(lock)):
            if charge_dir[t, i]:
                ub[t, o_d + i] = 0.0
            else:
                ub[t, o_c + i] = 0.0
    if nb and locked.any():
        xr = sol.x.reshape(T, nv)
        slack = xr[:, o_sh:].sum(axis=1) + overlap_of(sol.x)[2].sum(axis=1)
        if (slack > SLACK_EPS).any():
            binmask = locked.copy()
            deadline = time.perf_counter() + MILP_TIME_S
            while True:
                got = solve_milp(binmask, ub_free, ub, deadline)
                if got is None:
                    heuristic = True  # MILP gagal atau lewat waktu: hasil LP rakus tetap
                    break
                ub_m, x_m = got
                grow = overlap_of(x_m)[0] & ~binmask
                if not grow.any():
                    sol_m, bad_w = solve_flows(ub_m)
                    if bad_w is not None:
                        heuristic = True  # LP dengan arah MILP gagal: hasil LP rakus tetap
                        break
                    grow = overlap_of(sol_m.x)[0] & ~binmask
                    if not grow.any():
                        sol, ub = sol_m, ub_m
                        break
                binmask |= grow
    x = sol.x.reshape(T, nv)
    p = const + (gsel @ x.T).T if ng else np.zeros((T, 0))
    p = np.asarray(p)
    soc = x[:, o_s:o_sh]
    shed, spill = x[:, o_sh:o_sp].sum(axis=1), x[:, o_sp:].sum(axis=1)
    dis, chg, waste = _net_bess(x[:, o_d:o_c], x[:, o_c:o_s], np.array([b.eta for b in pi.bess]))
    spill = spill + waste
    # LMP: dual keseimbangan pulau + dual kendala cabang aktif x PTDF (lihat docstring modul)
    lmp = np.repeat(np.asarray(sol.eqlin.marginals[:T], dtype=float)[:, None], n, axis=1)
    if flow_rows:
        mu = np.asarray(sol.ineqlin.marginals[n_fixed:], dtype=float)
        for (t, k, sign), m in zip(flow_rows, mu):
            if m:
                lmp[t] += (m if sign == 0 else -m) * pi.ptdf[k]
    flow = np.full((T, len(pi.lim)), np.nan)
    if nr:
        flow[:, pi.rated] = np.asarray(h_mat @ x.T).T + f0
    # Laju mengikat (jam, pembangkit): baris laju jam t dipasang dan pembangkit bergerak sebesar batas lajunya,
    # |P(t) - P(t-1)| >= R - AT_TOL dengan gerak > AT_TOL. Laju 0 tidak pernah terhitung: pembangkit itu tidak bergerak,
    # dan tanpa gerak batas laju tidak dapat dibedakan dari batas P atau ekonomi (dual baris laju dan LMP tidak tunggal
    # bila batas P juga aktif). Laju 0 yang membuat jam tidak layak tampak sebagai OPF12 berjenis batas laju.
    bind = np.zeros((T, ng), dtype=bool)
    if len(ramp_t):
        prev_p = np.vstack([prev_arr.reshape(1, ng) if prev_arr is not None else p[:1], p[:-1]])
        step = np.abs(p - prev_p)[ramp_t, ramp_k]
        hit = (step >= pi.ramp[ramp_k] - AT_TOL) & (step > AT_TOL)
        bind[ramp_t[hit], ramp_k[hit]] = True
    return WindowSolution(p, dis - chg, dis, chg, soc, shed, spill, lmp, flow, bind, 0, str(sol.message), relaxed,
                          heuristic)


def _ramp_relax(lo: np.ndarray, hi: np.ndarray, ramp: np.ndarray, ramped: np.ndarray, p_prev) -> np.ndarray:
    """(jam, pembangkit) True bila batas laju jam itu harus dilepas supaya LP layak (ketetapan T2-d). Rentang P yang
    dapat dicapai dirambatkan maju: jangkau(t) = [lo(t), hi(t)] ∩ [jangkau(t-1) - R, jangkau(t-1) + R]; bila kosong,
    laju jam t dilepas dan jangkau(t) = [lo(t), hi(t)]. Jam pertama dibandingkan dengan `p_prev` (None = tanpa laju).
    Dengan rambatan ini setiap jam punya P yang memenuhi semua baris laju yang tersisa, jadi laju tidak pernah membuat
    LP tidak layak."""
    T, ng = lo.shape
    out = np.zeros((T, ng), dtype=bool)
    if not len(ramped) or not T:
        return out
    R = ramp[ramped]
    lo_r, hi_r = lo[:, ramped], hi[:, ramped]
    if p_prev is None:
        rl, rh, t_first = lo_r[0].copy(), hi_r[0].copy(), 1
    else:
        rl = rh = np.asarray(p_prev, dtype=float)[ramped]
        t_first = 0
    for t in range(t_first, T):
        cl, ch = np.maximum(lo_r[t], rl - R), np.minimum(hi_r[t], rh + R)
        bad = cl > ch + 1e-9
        out[t, ramped[bad]] = True
        rl, rh = np.where(bad, lo_r[t], cl), np.where(bad, hi_r[t], ch)
    return out


def _net_bess(dis: np.ndarray, chg: np.ndarray, eta: np.ndarray) -> tuple:
    """(buang, isi, MW terbuang per jam) tanpa isi dan buang pada jam yang sama. LP dapat mengisi dan membuang
    bersamaan untuk "membakar" kelebihan daya (kelebihan berbiaya VOLL). Pada jam itu jadwal diganti dengan satu arah
    yang memberi perubahan SOC sama: bila c eta >= d / eta, isi' = c - d / eta^2 dan buang' = 0; selain itu buang' =
    d - c eta^2 dan isi' = 0. Injeksi bersih BESS naik sebesar selisihnya, yang dicatat sebagai kelebihan dibuang di
    bus BESS itu, sehingga keseimbangan, aliran cabang, dan SOC tidak berubah."""
    dis, chg = dis.copy(), chg.copy()
    if not dis.size:
        return dis, chg, np.zeros(dis.shape[0])
    both = (dis > 0) & (chg > 0)
    e2 = np.broadcast_to(eta * eta, dis.shape)
    up = both & (chg * e2 >= dis)  # sisa isi
    dn = both & ~up
    old = dis - chg
    chg = np.where(up, chg - dis / e2, chg)
    dis = np.where(up, 0.0, dis)
    dis = np.where(dn, dis - chg * e2, dis)
    chg = np.where(dn, 0.0, chg)
    chg, dis = np.maximum(chg, 0.0), np.maximum(dis, 0.0)
    waste = ((dis - chg) - old).sum(axis=1)
    return dis, chg, np.maximum(waste, 0.0)


def _failed_window(T: int, ng: int, nb: int, n: int, m: int, status: int, message: str) -> WindowSolution:
    nan = np.full
    return WindowSolution(nan((T, ng), np.nan), nan((T, nb), np.nan), nan((T, nb), np.nan), nan((T, nb), np.nan),
                          nan((T, nb), np.nan), nan(T, np.nan), nan(T, np.nan), nan((T, n), np.nan),
                          nan((T, m), np.nan), np.zeros((T, ng), dtype=bool), status or -1, message)


# ------------------------------------------------------------------ pemeriksaan ulang dan temuan
def _recheck(pi: PeriodIsland, w: WindowSolution, t0: int, t1: int, soc_start, p_prev, relaxed=None) -> list:
    """Pelanggaran pemeriksaan ulang (teks) satu jendela: SOC dengan rumus `ts_storage` dari P BESS, daya BESS, batas
    P, laju, keseimbangan pulau, dan termal dari aliran DC injeksi hasil."""
    out: list = []
    T = t1 - t0
    lo, hi = pi.lo[t0:t1], pi.hi[t0:t1]
    for i, b in enumerate(pi.bess):
        s = b.soc0 if soc_start is None else float(soc_start[i])
        for t in range(T):
            pb = float(w.pb[t, i])
            if abs(pb) > b.mw + CHECK_TOL:
                out.append(f"daya BESS {b.id} jam ke-{fm(t0 + t)} {fm(pb, 3)} MW (batas {fm(b.mw, 3)} MW)")
            s = s - pb / (b.eta * b.e_mwh) if pb > 0 else s - pb * b.eta / b.e_mwh
            if abs(s - float(w.soc[t, i])) > CHECK_TOL or s < b.soc_min - CHECK_TOL or s > b.soc_max + CHECK_TOL:
                out.append(f"SOC BESS {b.id} jam ke-{fm(t0 + t)} {fm(s, 4)} (LP {fm(float(w.soc[t, i]), 4)}, batas "
                           f"{fm(b.soc_min, 2)}–{fm(b.soc_max, 2)})")
                break
    for k, s in enumerate(pi.gens):
        p = w.p[:, k]
        bad = np.flatnonzero((p < lo[:, k] - CHECK_TOL) | (p > np.maximum(hi[:, k], lo[:, k]) + CHECK_TOL))
        if len(bad):
            out.append(f"P {s.id} jam ke-{fm(t0 + int(bad[0]))} di luar batas")
        if math.isfinite(pi.ramp[k]):
            prev = np.r_[float(p_prev[k]), p[:-1]] if p_prev is not None else np.r_[p[:1], p[:-1]]
            over = np.abs(p - prev) > pi.ramp[k] + CHECK_TOL * max(1.0, pi.ramp[k])
            if relaxed is not None:
                over &= ~relaxed[:, k]  # laju dilepas (OPF11)
            bad = np.flatnonzero(over)
            if len(bad):
                out.append(f"laju {s.id} jam ke-{fm(t0 + int(bad[0]))} melampaui {fm(pi.ramp[k], 2)} MW/jam")
    for t in range(T):
        hisl = pi.hour_plans[t0 + t][0]
        inj = -pi.load[t0 + t].copy()
        np.add.at(inj, pi.gbus, w.p[t])
        np.add.at(inj, pi.bbus_idx, w.pb[t])
        gs = float(np.sum(hisl.case.gs))
        total = float(inj.sum()) + float(w.shed[t] - w.spill[t])
        scale = max(1.0, float(pi.load[t0 + t].sum()))
        if abs(total - gs) > CHECK_TOL * scale:
            out.append(f"keseimbangan jam ke-{fm(t0 + t)} selisih {fm(total - gs, 6)} MW")
        rated = np.isfinite(pi.lim)
        if rated.any():
            # kelonggaran dianggap di bus slack; aliran diperiksa hanya pada jam tanpa kelonggaran
            if w.shed[t] + w.spill[t] <= SLACK_EPS:
                f = np.abs(_dc_flows(hisl.case, inj))
                over = np.flatnonzero(rated & (f > pi.lim * (1 + CHECK_TOL) + CHECK_TOL))
                if len(over):
                    k = int(over[0])
                    out.append(f"aliran {_opf._branch_label(*pi.isl.branches[k])} jam ke-{fm(t0 + t)} "
                               f"{fm(float(f[k]), 3)} MW (batas {fm(float(pi.lim[k]), 3)} MW)")
    return out


def _slack_kind(pi: PeriodIsland, w: WindowSolution, t: int, t0: int) -> str:
    """Jenis jam tidak layak (OPF12)."""
    h = t0 + t
    load = float(pi.load[h].sum())
    congested = bool(len(pi.lim)) and bool(
        (np.isfinite(pi.lim) & (np.abs(w.flow[t]) >= pi.lim - FLOW_TOL)).any())
    if w.shed[t] > SLACK_EPS:
        if load > float(np.maximum(pi.hi[h], pi.lo[h]).sum()) + SLACK_EPS:
            return KIND_CAP
        return KIND_FLOW if congested else KIND_RAMP
    if float(pi.lo[h].sum()) > load + SLACK_EPS:
        return KIND_PMIN
    return KIND_FLOW if congested else KIND_RAMP


def _kind_hint(pi: PeriodIsland, kind: str, h: int, lims: tuple) -> str:
    hisl = pi.hour_plans[h][0]
    p_lims = [(s, float(pi.lo[h, k]), float(pi.hi[h, k])) for k, s in enumerate(pi.gens)]
    load = float(pi.load[h].sum())
    if kind == KIND_CAP:
        return _hint(hisl, p_lims, lims, "dc") or "beban melebihi kapasitas tersedia."
    if kind == KIND_PMIN:
        return (f"P minimum total {fm(float(pi.lo[h].sum()), 1)} MW melebihi beban {fm(load, 1)} MW, sehingga "
                "kelebihannya dibuang. Turunkan pmin, atau periksa beban jam itu (unit commitment tidak dimodelkan).")
    if kind == KIND_FLOW:
        over = _bridge_overloads(hisl, p_lims, lims[2])
        if over:
            items = [f"{lab} sedikitnya {fm(need, 1)} MW, batas {fm(lim, 1)} MVA" for lab, need, lim in over]
            return f"cabang tanpa jalur lain membebani lebih dari batasnya: {_listed(items)}."
        return "batas termal cabang mencegah beban dilayani; tambah kapasitas cabang atau longgarkan batas termal."
    return ("batas laju naik/turun pembangkit tidak dapat mengikuti perubahan beban; periksa kolom laju (ramp) "
            "pembangkit.")


def _assumptions(inp: PeriodInputs, lims: tuple, typical_cost: bool, label: str) -> list:
    thermal = lims[2]
    th = "tanpa batas" if not math.isfinite(thermal) else f"{fm(thermal, 0)} % rating"
    out = [
        f"DC-OPF periode {label}: satu LP per pulau untuk seluruh periode (HiGHS). Beban dan batas atas P tiap jam sama "
        "dengan OPF satu jam Jam dari profil pada jam itu.",
        "DC tanpa rugi-rugi, tegangan, dan daya reaktif; batas pembebanan cabang berating "
        f"{th} (daya aktif); cabang tanpa rating tidak dibatasi.",
        "Unit commitment tidak dimodelkan: pmin berlaku pada setiap jam.",
        f"Biaya dengan c2 > 0 didekati {fm(SEGMENTS)} potongan garis sama lebar antara batas P bawah dan atas; biaya "
        "yang dilaporkan dihitung dengan polinomial asli pada P hasil.",
        "BESS dioptimalkan dalam ±MW dengan SOC: efisiensi satu arah = akar efisiensi bolak-balik; SOC awal sebelum jam "
        "pertama; SOC akhir periode ≥ SOC awal. Strategi BESS deret waktu (jadwal, pangkas puncak) diabaikan. Keausan "
        "c1 BESS dikenakan pada MWh dibuang dan termasuk biaya periode.",
        "Laju naik/turun |P(t) − P(t−1)| ≤ laju × 60 × MW / 100 per jam; jam pertama periode tidak dibatasi terhadap jam "
        "sebelumnya.",
        f"Beban dilepas dan kelebihan dibuang diberi biaya VOLL ({fm(VOLL_FACTOR, 0)} × biaya marginal tertinggi pulau, "
        f"minimal {fm(VOLL_MIN, 0)} per MWh); jam dengan kelonggaran tidak layak dan biaya periode tanpa VOLL.",
    ]
    if inp.hours < 1:
        out.append("Periode kosong.")
    if typical_cost:
        parts = ", ".join(f"{tp} {fm(c[1], 0)}" for tp, c in COST_TYPICAL.items())
        out.append(f"Biaya tipikal c1 per jenis (per MWh; c0 = c2 = 0): {parts}. Nilai ilustratif, bukan data pasar.")
    return out


# ------------------------------------------------------------------ studi
def run_opf_period(net: Network, year: int, opt: OpfOptions, cancel: Optional[Callable[[], bool]] = None,
                   progress: Optional[Callable[[int, int], None]] = None) -> Optional[OpfPeriodResult]:
    """OPF periode pada tahun varian `year`, mulai jam ke-`opt.start` sepanjang `opt.hours` jam (dipotong di akhir
    tahun). Model tidak diubah. cancel() True: None. `progress(done, total)` per jendela. Tugas ini: hanya DC dengan
    satu jendela (NotImplementedError untuk mode AC atau periode > `WINDOW` jam)."""
    t_begin = time.perf_counter()
    if opt.mode not in MODES:
        raise ValueError(f"mode OPF tidak dikenal: {opt.mode!r}")
    if opt.mode == "ac":
        raise NotImplementedError("OPF periode mode AC belum tersedia.")
    if not 0 <= int(opt.start) < HOURS:
        raise ValueError(f"Jam mulai {int(opt.start)} di luar 0 sampai {HOURS - 1}.")
    if _period_hours(int(opt.start), int(opt.hours)) > WINDOW:
        raise NotImplementedError(f"OPF periode lebih dari {WINDOW} jam belum tersedia.")
    if cancel is not None and cancel():
        return None
    inp = build_inputs(net, year, opt)
    T, start = inp.hours, inp.start
    label = (f"{hour_label(year, start)} sampai {hour_label(year, start + T - 1)} ({fm(T)} jam)" if T
             else hour_label(year, start))
    res = OpfPeriodResult("failed", opt.mode, year, start, T, label, model_hash=model_hash(net), options=asdict(opt),
                          currency=net.currency or "USD")
    issues: list = list(inp.issues)
    res.assumptions = _assumptions(inp, inp.lims, any(t for _, t in inp.costs.values()), label)
    if inp.blocked:
        res.issues = _sorted_issues(issues)
        res.elapsed_s = time.perf_counter() - t_begin
        return res
    concave = [gid for gid, ((_, _, c2), _) in inp.costs.items() if c2 < 0]
    if concave:
        issues.append(_issue(
            "OPF09", RULES["OPF09"][1],
            f"c2 negatif pada {fm(len(concave))} pembangkit: {_listed(concave)}. Biaya tidak cembung tidak dapat "
            "dioptimalkan dengan andal; perbaiki c2 (≥ 0) lalu jalankan ulang.", "gen", concave[0]))
        res.issues = _sorted_issues(issues)
        res.elapsed_s = time.perf_counter() - t_begin
        return res

    gen_ids = [s.id for pi in inp.islands for s in pi.gens]
    bess_ids = [b.id for pi in inp.islands for b in pi.bess]
    bus_ids = [b for pi in inp.islands for b in pi.bus_ids]
    res.gen_ids, res.bess_ids, res.bus_ids = gen_ids, bess_ids, bus_ids
    res.gen_p = np.zeros((T, len(gen_ids)))
    res.soc = np.zeros((T, len(bess_ids)))
    bus_lmp = np.full((T, len(bus_ids)), np.nan)
    hour_cost, hour_gen, hour_load, hour_bess = np.zeros(T), np.zeros(T), np.zeros(T), np.zeros(T)
    hour_status = np.array(["ok"] * T, dtype="<U10")
    ramp_any = np.zeros(T, dtype=bool)
    shed_t, spill_t = np.zeros(T), np.zeros(T)
    lmp_w = np.zeros(T)  # jumlah beban x LMP
    gi = bi = ci = 0
    failed = checked = heuristic = False
    total = len(inp.islands)
    done = 0
    try:
        for pi in inp.islands:
            w = solve_window(inp, pi, 0, T, None, None, True, True, cancel)
            done += 1
            if progress is not None:
                progress(done, total)
            ng, nb, n = len(pi.gens), len(pi.bess), len(pi.bus_ids)
            if w.status != 0:
                failed = True
                _mark(hour_status, np.ones(T, dtype=bool), "failed")
                issues.append(_issue(
                    "OPF08", f"{RULES['OPF08'][1]}: pulau {code(pi.ref)}",
                    f"LP periode pulau {pi.names} tidak selesai (HiGHS status {w.status}: {w.message}).", "bus",
                    pi.ref))
                gi, bi, ci = gi + ng, bi + nb, ci + n
                continue
            p = w.p
            res.gen_p[:, gi:gi + ng] = p
            res.soc[:, bi:bi + nb] = w.soc
            bus_lmp[:, ci:ci + n] = w.lmp
            c0, c1, c2 = pi.costs[:, 0], pi.costs[:, 1], pi.costs[:, 2]
            gcost = c0[None, :] + c1[None, :] * p + c2[None, :] * p * p
            wear = np.array([b.wear for b in pi.bess])
            hour_cost += gcost.sum(axis=1) + ((w.dis * wear[None, :]).sum(axis=1) if nb else 0.0)
            hour_gen += p.sum(axis=1)
            hour_load += pi.load.sum(axis=1)
            hour_bess += w.pb.sum(axis=1)
            ramp_any |= w.ramp_bind.any(axis=1)
            shed_t += w.shed
            spill_t += w.spill
            lmp_w += (pi.load * w.lmp).sum(axis=1)
            bad_rows: dict = {}
            relaxed = w.ramp_relaxed if w.ramp_relaxed is not None else np.zeros((T, ng), dtype=bool)
            _mark(hour_status, relaxed.any(axis=1), "relaxed")
            if relaxed.any():
                items = [f"{code(s.id)} ({_hours_text(year, start, [int(t) for t in np.flatnonzero(relaxed[:, k])])})"
                         for k, s in enumerate(pi.gens) if relaxed[:, k].any()]
                first = next(s.id for k, s in enumerate(pi.gens) if relaxed[:, k].any())
                issues.append(_issue(
                    "OPF11", f"{RULES['OPF11'][1]}: pulau {code(pi.ref)}",
                    f"Batas P jam itu bergerak lebih cepat daripada laju naik/turun, sehingga batas laju dilepas pada "
                    f"{fm(len(items))} pembangkit di pulau {pi.names}: {_listed(items)}. Periksa ketersediaan, profil, "
                    "pmin, atau laju pembangkit itu.", "gen", first))
            slack_rows = np.flatnonzero((w.shed > SLACK_EPS) | (w.spill > SLACK_EPS))
            _mark(hour_status, np.isin(np.arange(T), slack_rows), "infeasible")
            for t in slack_rows:
                bad_rows.setdefault(_slack_kind(pi, w, int(t), 0), []).append(int(t))
            for kind, rows in bad_rows.items():
                issues.append(_issue(
                    "OPF12", f"{RULES['OPF12'][1]}: pulau {code(pi.ref)} ({kind})",
                    f"Pulau {pi.names}, {kind} pada {fm(len(rows))} jam: {_hours_text(year, start, rows)}. "
                    f"{_kind_hint(pi, kind, rows[0], inp.lims)} Jam itu memakai kelonggaran berbiaya VOLL "
                    f"({fm(pi.voll, 0)} per MWh)." + (f" {HEURISTIC_NOTE}" if w.heuristic_dir else ""), "bus",
                    pi.ref))
            heuristic = heuristic or w.heuristic_dir
            bad = _recheck(pi, w, 0, T, None, None, relaxed)
            if bad:
                checked = True
                issues.append(_issue(
                    "OPF13", f"{RULES['OPF13'][1]}: pulau {code(pi.ref)}",
                    f"Pemeriksaan ulang hasil periode pulau {pi.names} melanggar: {_listed(bad)}.", "bus", pi.ref))
            for k, s in enumerate(pi.gens):
                mwh = float(p[:, k].sum())
                span = np.maximum(pi.hi[:, k], pi.lo[:, k]) - pi.lo[:, k]
                free = span > AT_TOL
                res.gens.append(OpfPeriodGen(
                    s.id, s.bus, s.tp, mwh, float(gcost[:, k].sum()),
                    mwh / (float(s.cap) * T) if s.cap and T else 0.0,
                    int((free & (p[:, k] <= pi.lo[:, k] + AT_TOL)).sum()),
                    int((free & (p[:, k] >= pi.hi[:, k] - AT_TOL)).sum()),
                    int(w.ramp_bind[:, k].sum()), bool(pi.ramp_typical[k])))
            for i, b in enumerate(pi.bess):
                ch, dis = float(w.chg[:, i].sum()), float(w.dis[:, i].sum())
                lam = w.lmp[:, list(pi.bus_ids).index(b.bus)]
                res.bess.append(OpfPeriodBess(
                    b.id, b.bus, b.e_mwh, ch, dis, dis / b.e_mwh, float(w.soc[:, i].min()) if T else b.soc0,
                    float(w.soc[:, i].max()) if T else b.soc0,
                    float(np.sum(w.chg[:, i] * lam) / ch) if ch > CHECK_TOL else None,
                    float(np.sum(w.dis[:, i] * lam) / dis) if dis > CHECK_TOL else None, b.wear * dis))
            gi, bi, ci = gi + ng, bi + nb, ci + n
    except _Cancelled:
        return None

    _period_issues(inp, issues)
    if heuristic:
        res.assumptions.append(f"Pada sedikitnya satu pulau {HEURISTIC_NOTE}")
    res.hour_cost, res.hour_gen, res.hour_load, res.hour_bess = hour_cost, hour_gen, hour_load, hour_bess
    res.hour_status = hour_status
    if len(bus_ids) and T:
        res.lmp_min = np.nanmin(bus_lmp, axis=1) if np.isfinite(bus_lmp).any() else np.full(T, np.nan)
        res.lmp_max = np.nanmax(bus_lmp, axis=1) if np.isfinite(bus_lmp).any() else np.full(T, np.nan)
        mean = np.nanmean(bus_lmp, axis=1) if np.isfinite(bus_lmp).any() else np.full(T, np.nan)
        res.lmp_avg = np.where(hour_load > 0, lmp_w / np.where(hour_load > 0, hour_load, 1.0), mean)
    else:
        res.lmp_min = res.lmp_max = res.lmp_avg = np.full(T, np.nan)
    res.bus_lmp = bus_lmp if T <= WINDOW else None
    res.unserved_mwh, res.spill_mwh = float(shed_t.sum()), float(spill_t.sum())
    res.gen_mwh, res.load_mwh = float(hour_gen.sum()), float(hour_load.sum())
    res.charge_mwh = float(sum(b.charge_mwh for b in res.bess))
    res.discharge_mwh = float(sum(b.discharge_mwh for b in res.bess))
    res.wear_cost = float(sum(b.wear_cost for b in res.bess))
    res.ramp_hours = int(ramp_any.sum())
    res.infeasible_hours = int((hour_status == "infeasible").sum())
    if failed or not inp.islands:
        res.status = "failed"
    else:
        res.status = "check" if checked or res.infeasible_hours else "optimal"
        res.cost = float(hour_cost.sum())
    res.issues = _sorted_issues(issues)
    res.elapsed_s = time.perf_counter() - t_begin
    return res


_STATUS_RANK = {"ok": 0, "relaxed": 1, "infeasible": 2, "failed": 3}


def _mark(hour_status: np.ndarray, rows: np.ndarray, status: str) -> None:
    """Status jam pada baris `rows` (bool) dinaikkan ke `status` tanpa menurunkan status yang lebih berat
    (gagal > tidak layak > laju dilepas > ok), supaya pulau berikutnya tidak menimpa pulau sebelumnya."""
    rank = _STATUS_RANK[status]
    for t in np.flatnonzero(rows):
        if _STATUS_RANK[str(hour_status[t])] < rank:
            hour_status[t] = status


def _period_issues(inp: PeriodInputs, issues: list) -> None:
    """OPF03, OPF04, OPF06 seperti tahap 1 (tanpa OPF05 untuk BESS yang dioptimalkan), OPF05 untuk BESS yang ditahan
    0 MW, dan OPF10 laju tipikal."""
    isls = [pi.isl for pi in inp.islands]
    found: list = []
    _model_issues(isls, inp.gm, inp.costs, OpfOptions(mode="dc"), found)
    issues.extend(i for i in found if i.rule != "OPF05")
    held = [b for pi in inp.islands for b in pi.held]
    if held:
        issues.append(_issue(
            "OPF05", RULES["OPF05"][1],
            f"{fm(len(held))} BESS ditahan 0 MW karena datanya tidak sah atau dayanya nol: {_listed(held)}.", "gen",
            held[0]))
    typical = [s.id for pi in inp.islands for k, s in enumerate(pi.gens) if pi.ramp_typical[k]]
    if typical:
        issues.append(_issue(
            "OPF10", f"{RULES['OPF10'][1]} ({fm(len(typical))} pembangkit)",
            f"{fm(len(typical))} pembangkit memakai laju naik/turun tipikal per jenis karena kolom laju kosong: "
            f"{_listed(typical)}. Nilai tipikal ilustratif (%/menit): PLTU 1, gas 5, diesel 10, air 20, bio 2, "
            "lainnya 5.", "gen", typical[0]))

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

Periode lebih dari `WINDOW` jam diselesaikan berjendela (`WINDOW` + `LOOKAHEAD` jam, serah terima SOC dan P jam
terakhir bagian yang dipakai, §13.3). Pembanding tanpa BESS memakai jendela dan batas laju yang sama; nilai BESS = biaya
tanpa BESS - biaya dengan BESS, masing-masing ditambah VOLL x kelonggaran (§13.1).

Mode AC (§6.2, paling banyak `AC_MAX_HOURS` jam): LP DC di atas lebih dulu (dengan pembanding), lalu per jam berurutan
dan per pulau AC-OPF satu jam tahap 1 (`opf._island_net`, `opf._solve`, `opf._read`, `opf._verify`) pada pulau jam itu
dengan P BESS ditahan pada jadwal LP DC hitungan yang sama (pembanding: 0 MW) dan batas P pembangkit dipersempit ke
[P_AC(t-1) - R, P_AC(t-1) + R] ∩ [p_lo, p_hi] (jam pertama periode tanpa laju). Pembangkit yang irisannya kosong dilepas
lajunya jam itu (OPF11, seperti `_ramp_relax`). AC-OPF yang gagal dengan batas laju diulang tanpa batas laju jam itu
(OPF11, status jam "relaxed"); bila masih gagal, jam itu memakai hasil DC (OPF14, "failed"). Jam yang LP DC-nya memakai
kelonggaran (OPF12) tidak dihitung AC. Setiap jam AC diverifikasi aliran daya native (OPF07 -> status "check"). Modul
ini tanpa Qt; pandapower hanya lewat `opf` pada mode AC.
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
from . import pp_net
from .opf import (
    AT_TOL, MODES, PF_Q_ROUNDS, RULES, OpfOptions, _Cancelled, _bridge_overloads, _dc_flows, _hint, _hour_plan,
    _island_names, _issue, _limited, _limits, _listed, _model_issues, _p_limits, _pf_options, _ready_islands,
    _ref_bus, _sorted_issues,
)
from .postprocess import model_hash
from .schema import REF
from .timeseries import TimeSeriesOptions, _hours_text, prepare_period
from .typical import COST_TYPICAL, TypicalLog, Typicals, gen_cost, ramp_limit

SEGMENTS = 10  # potongan garis biaya c2 > 0
WINDOW = 168  # jam per jendela LP
LOOKAHEAD = 24  # jam pandangan ke depan jendela (Task 3)
AC_MAX_HOURS = 744
AC_MAX_TEXT = "Periode AC paling banyak 744 jam; pakai DC untuk periode lebih panjang."
AC_VALUE_TOL = 1e-3  # relatif biaya: nilai BESS AC negatif melewati ini memberi OPF13 (toleransi verifikasi, §4)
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
EST_DC_S = 0.4e-3  # detik per bus·jam DC dengan pembanding (spread_2000_ts dengan 10 BESS: sekitar 116 menit)
EST_AC_S = 0.5  # detik per jam AC per EST_AC_BUSES bus, satu hitungan (kasar)
EST_AC_BUSES = 30
LAZY_SLACK_BUSES = 200  # pulau sebesar ini atau lebih: kolom kelonggaran per bus ditambahkan bertahap (harga bayangan)
PRICE_TOL = 1e-7  # relatif VOLL: kolom kelonggaran dengan biaya tereduksi di bawah -PRICE_TOL x VOLL ditambahkan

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
    ptdf_s: object = None  # PTDF sebagai matriks jarang, dibuat sekali dan dipakai ulang semua jendela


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
    flow_set: Optional[np.ndarray] = None  # (cabang berating, arah +/-): kendala cabang yang pernah dipasang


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
    "relaxed", atau "failed" per jam. `cost_nobess`, `value`, `hour_cost_nobess`, dan `unserved_avoided_mwh` (MWh
    dilepas tanpa BESS - dengan BESS) diisi pembanding tanpa BESS; None bila model tanpa BESS beroperasi atau hitungan
    gagal. `value` = (biaya + VOLL x kelonggaran) tanpa BESS - yang sama dengan BESS; `value_voll` True bila salah satu
    hitungan memakai kelonggaran (§13.1). `bus_lmp` hanya untuk periode <= `WINDOW` jam."""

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
                 cancel: Optional[Callable[[], bool]] = None, seed: Optional[np.ndarray] = None) -> WindowSolution:
    """Satu LP untuk jam [t0, t1) satu pulau (`island`: indeks di `inp.islands` atau `PeriodIsland`). `soc_start`:
    SOC sebelum jam t0 per BESS (None = soc0). `p_prev`: P pembangkit jam t0 - 1 (None = jam t0 tanpa batas laju).
    `final_soc`: SOC akhir jendela >= soc0. `bess_on` False menahan BESS 0 MW. cancel() True: `opf._Cancelled`
    (diperiksa sebelum setiap ulangan LP). `seed` (cabang berating, arah +/-): kendala cabang yang dipasang pada semua
    jam sejak LP pertama, biasanya `flow_set` jendela sebelumnya (kendala yang sah, jadi optimum tidak berubah; hanya
    ulangan yang berkurang)."""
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
            # SOC akhir >= soc0, diturunkan ke SOC yang dapat dicapai dengan mengisi penuh sepanjang jendela (jendela
            # terakhir pendek sesudah serah terima SOC rendah), supaya batas ini tidak membuat LP tidak layak
            s_in = b.soc0 if soc_start is None else float(soc_start[i])
            reach = s_in + T * (b.mw if bess_on else 0.0) * b.eta / b.e_mwh
            lb[T - 1, o_s + i] = min(max(b.soc_min, b.soc0), max(reach, b.soc_min), b.soc_max)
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
    # Kolom kelonggaran per bus bertahap (pulau >= LAZY_SLACK_BUSES bus). Baris PTDF padat: setiap kolom kelonggaran
    # per bus menambah satu bukan-nol pada hampir setiap baris cabang, dan pada jaringan besar kolom itu jauh lebih
    # banyak daripada kolom pembangkit. Kolom yang belum aktif ditahan 0 (batas atas 0) dan tidak masuk baris cabang.
    # Mula-mula aktif hanya pada jam yang keseimbangannya mustahil tanpa kelonggaran; sesudah LP konvergen, kolom
    # dengan biaya tereduksi negatif (dilepas: VOLL - LMP bus < 0; dibuang: VOLL + LMP bus < 0) ditambahkan dan LP
    # diulang. Bila tidak ada lagi, optimum LP ini juga optimum LP dengan semua kolom (pembangkitan kolom). LP tidak
    # layak, dan MILP arah BESS, memakai semua kolom.
    slack_full = ub[:, o_sh:].copy()
    nsl = nsh + nsp
    lazy = n >= LAZY_SLACK_BUSES and nsl > 0
    if lazy:
        act = np.zeros((T, nsl), dtype=bool)
        mw_b = sum(b.mw for b in pi.bess) if bess_on else 0.0
        tot = dem.sum(axis=1)
        short = tot > np.maximum(hi, lo).sum(axis=1) + mw_b - SLACK_EPS
        over = lo.sum(axis=1) - mw_b > tot - SLACK_EPS
        act[short | over] = True
    else:
        act = np.ones((T, nsl), dtype=bool)
    if nr:
        if pi.ptdf_s is None:
            pi.ptdf_s = sparse.csr_matrix(pi.ptdf)
        ptdf_s = pi.ptdf_s
        f0 = np.asarray(ptdf_s @ (const_bus - dem - pi.pbusinj[None, :]).T).T + pi.pfinj[pi.rated][None, :]
        lim = pi.lim[pi.rated]
    h_mat = None

    def build_h() -> None:
        """Baris aliran cabang berating per variabel satu jam (berating, nv), tanpa kolom kelonggaran yang belum
        aktif pada jam mana pun."""
        nonlocal h_mat
        if not nr:
            return
        keep = np.ones(nv)
        keep[o_sh:] = act.any(axis=0)
        h = (ptdf_s @ (inj @ sparse.diags(keep))).tocsr()
        h.data[np.abs(h.data) < 1e-12] = 0.0
        h.eliminate_zeros()
        h_mat = h

    build_h()
    active = np.zeros((T, nr, 2), dtype=bool)  # (jam, cabang, arah +/-) sudah menjadi kendala
    flow_rows: list = []  # (jam, cabang, tanda)
    if seed is not None and nr and T:
        for sign in (0, 1):
            for k in np.flatnonzero(seed[:, sign]):
                active[:, k, sign] = True
                flow_rows.extend((t, int(k), sign) for t in range(T))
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
        sol = None
        rounds = 0
        while True:
            if cancel is not None and cancel():
                raise _Cancelled
            if rounds >= FLOW_ROUNDS:
                break
            u = ubv.copy()
            u[:, o_sh:] = np.where(act, slack_full, 0.0)
            a_ub, b_ub = ub_system()
            sol = linprog(c_vec, A_ub=a_ub if a_ub.shape[0] else None, b_ub=b_ub if a_ub.shape[0] else None,
                          A_eq=a_eq, b_eq=b_eq, bounds=np.column_stack([lb.ravel(), u.ravel()]), method="highs")
            if sol.status != 0 and not act.all():  # tidak optimal tanpa sebagian kolom kelonggaran: semua kolom
                act[:] = True
                build_h()
                continue
            if sol.status != 0 or sol.x is None:
                break
            if add_flow_rows(sol.x):
                rounds += 1
                continue
            if not act.all() and price_slack(sol):
                build_h()
                continue
            break
        if rounds >= FLOW_ROUNDS:
            return None, _failed_window(T, ng, nb, n, len(pi.lim), -1,
                                        f"kendala cabang belum terpenuhi sesudah {FLOW_ROUNDS} ulangan")
        if sol is None or sol.status != 0 or sol.x is None:
            return None, _failed_window(T, ng, nb, n, len(pi.lim), -1 if sol is None else int(sol.status),
                                        "" if sol is None else str(sol.message))
        return sol, None

    def lmp_of(sol) -> np.ndarray:
        """LMP (jam, bus): dual keseimbangan pulau + dual kendala cabang aktif x PTDF (lihat docstring modul)."""
        lam = np.repeat(np.asarray(sol.eqlin.marginals[:T], dtype=float)[:, None], n, axis=1)
        if flow_rows:
            mu = np.asarray(sol.ineqlin.marginals[n_fixed:], dtype=float)
            for (t, k, sign), mk in zip(flow_rows, mu):
                if mk:
                    lam[t] += (mk if sign == 0 else -mk) * pi.ptdf[k]
        return lam

    def price_slack(sol) -> bool:
        """Aktifkan kolom kelonggaran dengan biaya tereduksi negatif. True bila ada yang baru."""
        lam = lmp_of(sol)
        red = np.hstack([pi.voll - lam[:, shed_bus], pi.voll + lam[:, spill_bus]])
        new = (red < -PRICE_TOL * pi.voll) & ~act & (slack_full > 0)
        if not new.any():
            return False
        act[new] = True
        return True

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
            if not act.all():  # MILP memakai semua kolom kelonggaran
                act[:] = True
                build_h()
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
    lmp = lmp_of(sol)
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
                          heuristic, active.any(axis=0))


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
def _recheck(pi: PeriodIsland, w: WindowSolution, t0: int, t1: int, soc_start, p_prev, relaxed=None,
             ac_rows=None) -> list:
    """Pelanggaran pemeriksaan ulang (teks) satu jendela: SOC dengan rumus `ts_storage` dari P BESS, daya BESS, batas
    P, laju, keseimbangan pulau, dan termal dari aliran DC injeksi hasil. `ac_rows` (jam,) True: jam hasil AC-OPF,
    yang keseimbangan (ada rugi-rugi) dan termalnya diverifikasi aliran daya native (OPF07), bukan di sini."""
    out: list = []
    T = t1 - t0
    dc_rows = np.ones(T, dtype=bool) if ac_rows is None else ~np.asarray(ac_rows, dtype=bool)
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
    # keseimbangan dan termal untuk semua jam sekaligus (injeksi bus hasil, aliran DC dengan faktorisasi B sendiri)
    inj = -pi.load[t0:t1].copy()
    if len(pi.gbus):
        np.add.at(inj, (slice(None), pi.gbus), w.p)
    if len(pi.bbus_idx):
        np.add.at(inj, (slice(None), pi.bbus_idx), w.pb)
    gs = np.array([float(np.sum(pi.hour_plans[t0 + t][0].case.gs)) for t in range(T)])
    total = inj.sum(axis=1) + (w.shed - w.spill)
    scale = np.maximum(1.0, pi.load[t0:t1].sum(axis=1))
    for t in np.flatnonzero((np.abs(total - gs) > CHECK_TOL * scale) & dc_rows):
        out.append(f"keseimbangan jam ke-{fm(t0 + int(t))} selisih {fm(float(total[t] - gs[t]), 6)} MW")
    rated = np.isfinite(pi.lim)
    if rated.any():
        # kelonggaran dianggap di bus slack; aliran diperiksa hanya pada jam tanpa kelonggaran
        clear = np.flatnonzero((w.shed + w.spill <= SLACK_EPS) & dc_rows)
        for c in range(0, len(clear), WINDOW):  # per 168 jam supaya larik aliran tetap kecil pada jaringan besar
            hours = clear[c:c + WINDOW]
            f = np.abs(_dc_flows_hours(pi, t0, hours, inj[hours]))
            bad = rated[None, :] & (f > pi.lim[None, :] * (1 + CHECK_TOL) + CHECK_TOL)
            for r in np.flatnonzero(bad.any(axis=1)):
                k = int(np.flatnonzero(bad[r])[0])
                out.append(f"aliran {_opf._branch_label(*pi.isl.branches[k])} jam ke-{fm(t0 + int(hours[r]))} "
                           f"{fm(float(f[r, k]), 3)} MW (batas {fm(float(pi.lim[k]), 3)} MW)")
    return out


def _dc_flows_hours(pi: PeriodIsland, t0: int, hours: np.ndarray, inj: np.ndarray) -> np.ndarray:
    """Aliran DC (jam, cabang) MW untuk injeksi bus `inj` (jam, bus) pada jam `t0 + hours`, sama dengan
    `opf._dc_flows` jam demi jam, tetapi B difaktorkan sekali untuk semua jam yang jaringannya sama dengan jam pertama
    (jam lain: `opf._dc_flows` sendiri-sendiri)."""
    from scipy import sparse
    from scipy.sparse.linalg import splu

    case = pi.hour_plans[t0 + int(hours[0])][0].case
    n, m = case.n, case.nbr
    if m == 0:
        return np.zeros((len(hours), 0))
    keys = ("f", "t", "x", "tap", "shift", "gs", "kind")
    same = np.array([all(np.array_equal(getattr(pi.hour_plans[t0 + int(h)][0].case, a), getattr(case, a))
                         for a in keys) and pi.hour_plans[t0 + int(h)][0].case.base_mva == case.base_mva
                     for h in hours])
    out = np.zeros((len(hours), m))
    for r in np.flatnonzero(~same):
        out[r] = _dc_flows(pi.hour_plans[t0 + int(hours[r])][0].case, inj[r])
    if not same.any():
        return out
    tap = np.where(case.tap == 0, 1.0, case.tap)
    b = 1.0 / (case.x * tap)
    rows = np.arange(m)
    cft = sparse.csr_matrix((np.r_[np.ones(m), -np.ones(m)], (np.r_[rows, rows], np.r_[case.f, case.t])), (m, n))
    bf = (sparse.diags(b) @ cft).tocsr()
    bbus = (cft.T @ bf).tocsc()
    pfinj = -b * np.radians(case.shift)
    p = (inj[same] - case.gs[None, :]) / case.base_mva - np.asarray(cft.T @ pfinj).ravel()[None, :]
    ref = int(np.flatnonzero(case.kind == REF)[0])
    keep = np.flatnonzero(np.arange(n) != ref)
    va = np.zeros((int(same.sum()), n))
    if len(keep):
        va[:, keep] = splu(bbus[keep][:, keep].tocsc()).solve(np.ascontiguousarray(p[:, keep].T)).T
    out[same] = (np.asarray(bf @ va.T).T + pfinj[None, :]) * case.base_mva
    return out


def _slack_kind(pi: PeriodIsland, w, t: int, t0: int) -> str:
    """Jenis jam tidak layak (OPF12). `w`: `_Track` (`congested` per jam: cabang berating sejauh `FLOW_TOL` dari
    batasnya)."""
    h = t0 + t
    load = float(pi.load[h].sum())
    congested = bool(w.congested[t])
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


def _assumptions(inp: PeriodInputs, lims: tuple, typical_cost: bool, label: str, asked: int) -> list:
    """Asumsi hasil periode. `asked`: panjang periode yang diminta (jam), untuk catatan pemotongan akhir tahun."""
    thermal = lims[2]
    th = "tanpa batas" if not math.isfinite(thermal) else f"{fm(thermal, 0)} % rating"
    if inp.hours <= WINDOW:
        lp = "satu LP per pulau untuk seluruh periode (HiGHS)"
    else:
        lp = (f"LP per pulau berjendela {fm(WINDOW)} jam ditambah {fm(LOOKAHEAD)} jam pandangan ke depan (HiGHS, "
              f"{fm(len(_windows(inp.hours)))} jendela). Jendela berikutnya mulai dari SOC dan P jam ke-{fm(WINDOW)} "
              "jendela sebelumnya; SOC di ujung LP setiap jendela (ujung pandangan ke depan) ≥ SOC awal, supaya "
              "energi BESS tidak dianggap gratis di ujung pandangan ke depan. Hasil berjendela dapat sedikit lebih "
              "mahal daripada satu LP untuk seluruh periode (diukur pada model contoh dengan 2 BESS, 336 jam: selisih "
              "di bawah 0,001 %)")
    out = [
        f"DC-OPF periode {label}: {lp}. Beban dan batas atas P tiap jam sama dengan OPF satu jam Jam dari profil pada "
        "jam itu.",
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
    elif asked > inp.hours:
        out.append(f"Periode dipotong di akhir tahun seperti deret waktu: diminta {fm(asked)} jam, dihitung "
                   f"{fm(inp.hours)} jam sampai jam terakhir tahun {inp.year}.")
    if typical_cost:
        parts = ", ".join(f"{tp} {fm(c[1], 0)}" for tp, c in COST_TYPICAL.items())
        out.append(f"Biaya tipikal c1 per jenis (per MWh; c0 = c2 = 0): {parts}. Nilai ilustratif, bukan data pasar.")
    return out


def _ac_assumptions(lims: tuple) -> list:
    """Asumsi tambahan mode AC (§6.2)."""
    v_min, v_max, thermal = lims
    th = "tanpa batas" if not math.isfinite(thermal) else f"{fm(thermal, 0)} % rating"
    return [
        "Mode AC: jadwal P BESS diputuskan LP DC di atas, yang tanpa rugi-rugi, tegangan, dan daya reaktif; lalu "
        "AC-OPF satu jam (seperti OPF Jam dari profil) per jam berurutan dengan P BESS ditahan pada jadwal itu. "
        "Rugi-rugi jaringan hanya ada pada hasil AC, sehingga jadwal BESS tidak mempertimbangkan rugi-rugi.",
        "AC per jam: batas P pembangkit dipersempit ke [P AC jam sebelumnya − laju, P AC jam sebelumnya + laju] ∩ "
        "[pmin, tersedia]. Jam AC yang tidak layak dengan batas laju diulang tanpa batas laju jam itu (OPF11); bila "
        "tetap gagal, jam itu memakai hasil DC (OPF14). Jam yang tidak layak pada LP DC (kelonggaran) tidak dihitung AC.",
        f"AC per jam: batas tegangan {fm(v_min, 3)}–{fm(v_max, 3)} pu dan pembebanan cabang {th} (daya semu); tap dan "
        "shunt ditahan; setiap jam AC diverifikasi aliran daya native (OPF07). LMP jam AC dari AC-OPF.",
        "Pembanding tanpa BESS mode AC memakai urutan AC per jam yang sama dengan BESS 0 MW, dengan batas laju dari P AC "
        "pembanding sendiri.",
    ]


# ------------------------------------------------------------------ studi
def _windows(T: int) -> list:
    """Jendela (jam mulai, akhir bagian yang dipakai, akhir LP) untuk periode T jam (§6.1). T <= `WINDOW`: satu LP.
    Lebih dari itu: tiap jendela memakai `WINDOW` jam dan LP-nya menambah `LOOKAHEAD` jam pandangan ke depan (dipotong
    di akhir periode)."""
    if T <= WINDOW:
        return [(0, T, T)]
    return [(c0, min(c0 + WINDOW, T), min(c0 + WINDOW + LOOKAHEAD, T)) for c0 in range(0, T, WINDOW)]


class _Track:
    """Hasil satu pulau sepanjang periode untuk satu hitungan (dengan atau tanpa BESS), disambung dari bagian jendela
    yang dipakai. Nama larik sama dengan `WindowSolution` (dibaca `_recheck`). LMP per bus disimpan penuh hanya bila
    `full_lmp`; selain itu hanya min, maks, jumlah tertimbang beban, dan LMP bus BESS per jam."""

    def __init__(self, pi: PeriodIsland, T: int, full_lmp: bool):
        ng, nb, n = len(pi.gens), len(pi.bess), len(pi.bus_ids)
        self.pi = pi
        self.p = np.zeros((T, ng))
        self.pb, self.dis, self.chg, self.soc = (np.zeros((T, nb)) for _ in range(4))
        self.shed, self.spill = np.zeros(T), np.zeros(T)
        self.ramp_bind = np.zeros((T, ng), dtype=bool)
        self.ramp_relaxed = np.zeros((T, ng), dtype=bool)
        self.congested = np.zeros(T, dtype=bool)
        self.lmp_min, self.lmp_max = np.full(T, np.nan), np.full(T, np.nan)
        self.lmp_w, self.lmp_sum = np.zeros(T), np.zeros(T)  # jumlah beban x LMP, jumlah LMP
        self.lmp_bess = np.full((T, nb), np.nan)
        self.lmp = np.full((T, n), np.nan) if full_lmp else None
        self.status, self.message, self.heuristic = 0, "", False
        self.soc_next = None  # SOC sebelum jendela berikutnya (None = soc0)
        self.p_next = None  # P jam sebelum jendela berikutnya (None = tanpa batas laju)
        self.soc_short = False  # SOC akhir periode di bawah soc0 (jendela terakhir terlalu pendek untuk mengisi)
        self.flow_set = None  # kendala cabang jendela terakhir, benih jendela berikutnya
        # mode AC (§6.2): jam hasil AC-OPF, rugi-rugi MW, jam diulang tanpa laju, jam gagal (hasil DC), pelanggaran
        # verifikasi per jam, dan pesan pemecah jam gagal
        self.ac = np.zeros(T, dtype=bool)
        self.loss = np.zeros(T)
        self.ac_relaxed = np.zeros(T, dtype=bool)
        # pembangkit yang lajunya dilepas karena AC-OPF jam itu gagal dengan laju (OPF11 AC, bukan `ramp_relaxed`
        # yang berpenyebab batas P bergerak lebih cepat daripada laju); hanya untuk pemeriksaan ulang dan laju mengikat
        self.ac_ramp_off = np.zeros((T, ng), dtype=bool)
        self.ac_bess_p = np.full((T, nb), np.nan)  # P BESS hasil pemecah AC (diperiksa terhadap jadwal `pb`)
        self.ac_failed = np.zeros(T, dtype=bool)
        self.ac_check: dict = {}
        self.ac_errors: dict = {}

    def take(self, w: WindowSolution, c0: int, c1: int) -> None:
        """Simpan jam [c0, c1) dari jendela `w` (yang mulai di c0) dan siapkan serah terima §13.3."""
        if w.status != 0:
            self.status, self.message = int(w.status), w.message
            return
        pi, k, sl = self.pi, c1 - c0, slice(c0, c1)
        self.p[sl], self.pb[sl], self.dis[sl], self.chg[sl] = w.p[:k], w.pb[:k], w.dis[:k], w.chg[:k]
        self.soc[sl], self.shed[sl], self.spill[sl] = w.soc[:k], w.shed[:k], w.spill[:k]
        self.ramp_bind[sl] = w.ramp_bind[:k]
        if w.ramp_relaxed is not None:
            self.ramp_relaxed[sl] = w.ramp_relaxed[:k]
        if len(pi.lim):
            self.congested[sl] = (np.isfinite(pi.lim)[None, :]
                                  & (np.abs(w.flow[:k]) >= pi.lim[None, :] - FLOW_TOL)).any(axis=1)
        self.put_lmp(sl, w.lmp[:k])
        self.heuristic = self.heuristic or w.heuristic_dir
        self.flow_set = w.flow_set
        if k:
            self.soc_next = w.soc[k - 1].copy()
            self.p_next = w.p[k - 1].copy()

    def put_lmp(self, sl: slice, lam: np.ndarray) -> None:
        """Simpan LMP (jam, bus) untuk jam `sl`: min, maks, jumlah tertimbang beban, LMP bus BESS, dan penuh bila ada."""
        pi = self.pi
        if lam.shape[1]:
            self.lmp_min[sl], self.lmp_max[sl] = lam.min(axis=1), lam.max(axis=1)
            self.lmp_w[sl] = (pi.load[sl] * lam).sum(axis=1)
            self.lmp_sum[sl] = lam.sum(axis=1)
            self.lmp_bess[sl] = lam[:, pi.bbus_idx]
        if self.lmp is not None:
            self.lmp[sl] = lam

    def hour_cost(self) -> np.ndarray:
        """Biaya polinomial pembangkit + keausan BESS per jam (tanpa VOLL, §13.2)."""
        c = self.pi.costs
        gcost = c[None, :, 0] + c[None, :, 1] * self.p + c[None, :, 2] * self.p * self.p
        wear = np.array([b.wear for b in self.pi.bess])
        return gcost.sum(axis=1) + ((self.dis * wear[None, :]).sum(axis=1) if len(wear) else 0.0)

    def slack_mwh(self) -> float:
        return float(self.shed.sum() + self.spill.sum())


def _run_islands(inp: PeriodInputs, cancel, progress, compare: bool) -> tuple:
    """Jendela berurutan (§6.1, §13.3) untuk setiap pulau: hitungan dengan BESS dan, bila `compare`, pembanding tanpa
    BESS. Jendela berikutnya mulai dari SOC dan P jam terakhir bagian yang dipakai; SOC di ujung LP setiap jendela
    (termasuk pandangan ke depan) >= soc0, diturunkan ke SOC yang dapat dicapai bila SOC serah terima rendah
    (ketetapan T3-a). `progress(k, n)` sesudah jendela ke-k semua pulau dan kedua hitungan.
    Pulau yang LP-nya gagal berhenti dihitung. Kembali (jejak dengan BESS, jejak tanpa BESS atau None) per pulau."""
    T = inp.hours
    wins = _windows(T)
    full_lmp = T <= WINDOW
    runs = [(_Track(pi, T, full_lmp), _Track(pi, T, False) if compare else None) for pi in inp.islands]
    for k, (c0, c1, e) in enumerate(wins):
        if cancel is not None and cancel():
            raise _Cancelled
        for pi, (tr, tn) in zip(inp.islands, runs):
            for track, on in ((tr, True), (tn, False)):
                if track is None or track.status != 0:
                    continue
                # benih kendala cabang: jendela sebelumnya hitungan yang sama, dan untuk pembanding juga jendela ini
                # hitungan dengan BESS (kendala yang sah; optimum tidak berubah, ulangan LP berkurang)
                seeds = [x for x in (track.flow_set, None if on else tr.flow_set) if x is not None]
                seed = np.logical_or.reduce(seeds) if seeds else None
                w = solve_window(inp, pi, c0, e, track.soc_next, track.p_next, True, on, cancel, seed)
                track.take(w, c0, c1)
        if progress is not None:
            progress(k + 1, len(wins))
    return runs


def period_hours(start: int, hours: int) -> int:
    """Jam periode yang dihitung: `hours` jam mulai jam ke-`start`, dipotong di akhir tahun."""
    return max(0, min(int(hours), HOURS - int(start)))


def ac_too_long(start: int, hours: int) -> bool:
    """Periode AC ditolak (`AC_MAX_TEXT`): lebih dari `AC_MAX_HOURS` jam sesudah dipotong di akhir tahun."""
    return period_hours(start, hours) > AC_MAX_HOURS


def period_steps(start: int, hours: int, mode: str) -> int:
    """Jumlah langkah kemajuan `run_opf_period`: jendela LP, ditambah jam pada mode AC (dipotong di akhir tahun)."""
    T = period_hours(start, hours)
    return len(_windows(T)) + (T if mode == "ac" else 0)


def estimate_period_s(n_bus: int, hours: int, compare: bool, mode: str) -> float:
    """Perkiraan lama hitungan (detik) sebelum dijalankan. DC: `EST_DC_S` per bus·jam dengan pembanding, separuhnya
    tanpa (dikalibrasi pada spread_2000_ts dengan BESS). AC: kasar saja, `EST_AC_S` per jam per `EST_AC_BUSES` bus,
    sebanding dengan jumlah bus, dua kali dengan pembanding; waktu nyata bergantung pada model dan mesin."""
    if mode == "ac":
        return EST_AC_S * n_bus / EST_AC_BUSES * hours * (2.0 if compare else 1.0)
    return EST_DC_S * n_bus * hours * (1.0 if compare else 0.5)


# ------------------------------------------------------------------ mode AC (§6.2)
def _ac_solve(net: Network, inp: PeriodInputs, hisl, p_over: dict, pf, typ, cancel) -> tuple:
    """AC-OPF tahap 1 satu pulau-jam dengan batas P `p_over` (id -> (bawah, atas) MW; lainnya `_p_limits`), termasuk
    ulangan Q mode "pf" seperti `run_opf`. Kembali ((gens, buses, rugi MW, pelanggaran verifikasi), []) atau (None,
    [pesan pemecah])."""
    with pp_net.quiet():
        ppn, elems = _opf._island_net(hisl, net, inp.plan, inp.gm, inp.costs, inp.lims, typ, TypicalLog(), p_over)
        init, errors = _opf._solve(ppn.net, "ac", cancel)
        rounds = 0
        while init is not None and rounds < PF_Q_ROUNDS and _opf._pf_q_update(ppn.net, elems):
            rounds += 1
            init, errors = _opf._solve(ppn.net, "ac", cancel)
        if init is None:
            return None, errors
        gens, buses, _branches, _bindings, loss = _opf._read(hisl, ppn, elems, inp.costs, "ac", inp.lims)
    bad = _opf._verify(hisl, elems, gens, buses, "ac", inp.lims, pf)
    return (gens, buses, float(loss), bad), []


def _ac_hour(net: Network, inp: PeriodInputs, pi: PeriodIsland, tr: "_Track", t: int, pf, typ, cancel) -> None:
    """Jam ke-t satu pulau untuk jejak `tr` (dengan atau tanpa BESS; P BESS = `tr.pb` jam itu dari LP DC). Batas P
    pembangkit dipersempit ke [P(t-1) - R, P(t-1) + R] ∩ [p_lo, p_hi] dengan P(t-1) jejak ini (AC, atau DC bila jam
    sebelumnya tidak dihitung AC); irisan kosong: laju pembangkit itu dilepas (`ramp_relaxed`). Gagal dengan laju: ulangi
    tanpa laju (`ac_relaxed`). Masih gagal: hasil DC jam itu tetap (`ac_failed`). Hasil AC menimpa P, LMP, rugi-rugi,
    dan laju mengikat jam itu."""
    hisl = pi.hour_plans[t][0]
    ng = len(pi.gens)
    lo, hi = pi.lo[t], np.maximum(pi.hi[t], pi.lo[t])
    fixed = {b.id: (float(tr.pb[t, i]), float(tr.pb[t, i])) for i, b in enumerate(pi.bess)}
    ramped: dict = {}
    narrowed = np.zeros(ng, dtype=bool)
    empty = np.zeros(ng, dtype=bool)
    if t > 0:
        prev = tr.p[t - 1]
        for k, s in enumerate(pi.gens):
            r = pi.ramp[k]
            if not math.isfinite(r):
                continue
            a, b = max(lo[k], prev[k] - r), min(hi[k], prev[k] + r)
            if a > b + 1e-9:  # batas P jam ini bergerak lebih cepat daripada laju (seperti `_ramp_relax`)
                empty[k] = True
                continue
            b = max(a, b)
            if a > lo[k] or b < hi[k]:
                narrowed[k] = True
                ramped[s.id] = (float(a), float(b))
    got, errors = _ac_solve(net, inp, hisl, {**fixed, **ramped}, pf, typ, cancel)
    relaxed = False
    if got is None and narrowed.any():
        got, more = _ac_solve(net, inp, hisl, fixed, pf, typ, cancel)
        errors = errors + more
        relaxed = True
    if got is None:
        tr.ac_failed[t] = True
        tr.ac_errors[t] = errors
        return
    gens, buses, loss, bad = got
    p_of = {g.id: g.p for g in gens}
    tr.p[t] = [p_of[s.id] for s in pi.gens]
    lam_of = {b.id: b.lmp for b in buses}
    tr.put_lmp(slice(t, t + 1), np.array([[lam_of[b] for b in pi.bus_ids]], dtype=float))
    tr.ac[t] = True
    tr.loss[t] = loss
    tr.ac_relaxed[t] = relaxed
    tr.ramp_relaxed[t] = empty
    tr.ac_ramp_off[t] = narrowed if relaxed else False
    tr.ac_bess_p[t] = [p_of[b.id] for b in pi.bess]
    off = empty | tr.ac_ramp_off[t]
    tr.ramp_bind[t] = False
    if t > 0:
        step = np.abs(tr.p[t] - tr.p[t - 1])
        r = np.where(np.isfinite(pi.ramp), pi.ramp, np.inf)
        tr.ramp_bind[t] = ~off & np.isfinite(r) & (step >= r - AT_TOL) & (step > AT_TOL)
    if bad:
        tr.ac_check[t] = bad


def _bess_held_check(pi: PeriodIsland, tr: "_Track") -> list:
    """Pelanggaran (teks) P BESS hasil pemecah AC yang berbeda dari jadwal LP DC lebih dari `CHECK_TOL` (§4)."""
    out: list = []
    for i, b in enumerate(pi.bess):
        diff = np.abs(tr.ac_bess_p[:, i] - tr.pb[:, i])
        rows = np.flatnonzero(tr.ac & (diff > CHECK_TOL))
        if len(rows):
            t = int(rows[0])
            out.append(f"P BESS {b.id} hasil AC jam ke-{fm(t)} {fm(float(tr.ac_bess_p[t, i]), 4)} MW, jadwal "
                       f"{fm(float(tr.pb[t, i]), 4)} MW")
    return out


def _run_ac(net: Network, inp: PeriodInputs, runs: list, pf, cancel, progress, done0: int) -> None:
    """AC-OPF per jam berurutan untuk semua pulau, pada hitungan dengan BESS dan pembanding tanpa BESS (urutan
    sama). Jam dengan kelonggaran LP DC dilewati (hasil DC, OPF12). `progress(done0 + t + 1, done0 + jam)` per jam."""
    typ = inp.plan.typicals if inp.plan.typicals is not None else Typicals()
    T = inp.hours
    for t in range(T):
        if cancel is not None and cancel():
            raise _Cancelled
        for pi, pair in zip(inp.islands, runs):
            for track in pair:
                if track is None or track.status != 0 or track.shed[t] + track.spill[t] > SLACK_EPS:
                    continue
                _ac_hour(net, inp, pi, track, t, pf, typ, cancel)
        if progress is not None:
            progress(done0 + t + 1, done0 + T)


def _ac_issues(pi: PeriodIsland, tr: "_Track", tn: Optional["_Track"], year: int, start: int, issues: list) -> None:
    """OPF11 (AC diulang tanpa laju), OPF14 (jam AC gagal, hasil DC), dan OPF07 (verifikasi aliran daya per jam) satu
    pulau; OPF14 dan OPF07 juga untuk pembanding tanpa BESS."""
    rows = [int(t) for t in np.flatnonzero(tr.ac_relaxed)]
    if rows:
        issues.append(_issue(
            "OPF11", f"{RULES['OPF11'][1]}: pulau {code(pi.ref)} (AC)",
            f"AC-OPF pulau {pi.names} tidak layak dengan batas laju pada {fm(len(rows))} jam: "
            f"{_hours_text(year, start, rows)}. Jam itu dihitung ulang tanpa batas laju (rugi-rugi dan tegangan tidak "
            "ada pada jadwal DC, sehingga ruang laju dapat tidak cukup).", "bus", pi.ref))
    for track, who in ((tr, ""), (tn, " pembanding tanpa BESS")):
        if track is None:
            continue
        rows = [int(t) for t in np.flatnonzero(track.ac_failed)]
        if not rows:
            continue
        errs = [e for t in rows[:1] for e in track.ac_errors.get(t, [])]
        issues.append(_issue(
            "OPF14", f"{RULES['OPF14'][1]}: pulau {code(pi.ref)}{who}",
            f"AC-OPF{who} pulau {pi.names} gagal pada {fm(len(rows))} jam: {_hours_text(year, start, rows)} (jam "
            "yang dibatasi laju sudah diulang tanpa batas laju). Jam itu memakai hasil DC (tanpa rugi-rugi)."
            + (f" Pesan asli pandapower jam pertama: {'; '.join(errs)}." if errs else ""), "bus", pi.ref))
    for track, who in ((tr, ""), (tn, " pembanding tanpa BESS")):
        if track is None or not track.ac_check:
            continue
        rows = sorted(track.ac_check)
        first = track.ac_check[rows[0]]
        issues.append(_issue(
            "OPF07", f"{RULES['OPF07'][1]}: pulau {code(pi.ref)}{who}",
            f"Aliran daya native pada dispatch AC-OPF{who} pulau {pi.names} melanggar batas pada {fm(len(rows))} "
            f"jam: {_hours_text(year, start, rows)}. Jam pertama: {_listed(first)}.", "bus", pi.ref))


def run_opf_period(net: Network, year: int, opt: OpfOptions, cancel: Optional[Callable[[], bool]] = None,
                   progress: Optional[Callable[[int, int], None]] = None) -> Optional[OpfPeriodResult]:
    """OPF periode pada tahun varian `year`, mulai jam ke-`opt.start` sepanjang `opt.hours` jam (dipotong di akhir
    tahun seperti deret waktu). Model tidak diubah. cancel() True: None. `progress(done, total)` per jendela LP DC
    (termasuk pembanding tanpa BESS) dan, pada mode AC, per jam AC. Mode AC lebih dari `AC_MAX_HOURS` jam sesudah
    dipotong di akhir tahun: ValueError."""
    t_begin = time.perf_counter()
    if opt.mode not in MODES:
        raise ValueError(f"mode OPF tidak dikenal: {opt.mode!r}")
    ac = opt.mode == "ac"
    if not 0 <= int(opt.start) < HOURS:
        raise ValueError(f"Jam mulai {int(opt.start)} di luar 0 sampai {HOURS - 1}.")
    if ac and ac_too_long(opt.start, opt.hours):
        raise ValueError(AC_MAX_TEXT)
    if cancel is not None and cancel():
        return None
    inp = build_inputs(net, year, opt)
    T, start = inp.hours, inp.start
    label = (f"{hour_label(year, start)} sampai {hour_label(year, start + T - 1)} ({fm(T)} jam)" if T
             else hour_label(year, start))
    res = OpfPeriodResult("failed", opt.mode, year, start, T, label, model_hash=model_hash(net), options=asdict(opt),
                          currency=net.currency or "USD")
    issues: list = list(inp.issues)
    res.assumptions = _assumptions(inp, inp.lims, any(t for _, t in inp.costs.values()), label, int(opt.hours))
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

    # pembanding dilewati bila dimatikan atau model tanpa BESS beroperasi
    compare = bool(opt.compare) and any(pi.bess for pi in inp.islands)
    nwin = len(_windows(T))
    dc_progress = progress
    if ac and progress is not None:
        def dc_progress(k: int, n: int) -> None:
            progress(k, n + T)
    try:
        runs = _run_islands(inp, cancel, dc_progress, compare)
        if ac:
            _run_ac(net, inp, runs, _pf_options(opt), cancel, progress, nwin)
    except _Cancelled:
        return None

    gen_ids = [s.id for pi in inp.islands for s in pi.gens]
    bess_ids = [b.id for pi in inp.islands for b in pi.bess]
    bus_ids = [b for pi in inp.islands for b in pi.bus_ids]
    res.gen_ids, res.bess_ids, res.bus_ids = gen_ids, bess_ids, bus_ids
    res.gen_p = np.zeros((T, len(gen_ids)))
    res.soc = np.zeros((T, len(bess_ids)))
    full_lmp = T <= WINDOW
    bus_lmp = np.full((T, len(bus_ids)), np.nan) if full_lmp else None
    hour_cost, hour_gen, hour_load, hour_bess = np.zeros(T), np.zeros(T), np.zeros(T), np.zeros(T)
    hour_status = np.array(["ok"] * T, dtype="<U10")
    ramp_any = np.zeros(T, dtype=bool)
    shed_t, spill_t = np.zeros(T), np.zeros(T)
    lmp_w, lmp_sum, lmp_cnt = np.zeros(T), np.zeros(T), 0  # jumlah beban x LMP, jumlah LMP, jumlah bus
    lmp_min, lmp_max = np.full(T, np.inf), np.full(T, -np.inf)
    gi = bi = ci = 0
    failed = checked = heuristic = soc_short = False
    ac_failed = False  # jam AC gagal (OPF14) pada salah satu hitungan
    voll_with = 0.0  # VOLL x kelonggaran hitungan dengan BESS (§13.1)
    for pi, (tr, tn) in zip(inp.islands, runs):
        ng, nb, n = len(pi.gens), len(pi.bess), len(pi.bus_ids)
        if tr.status != 0:
            failed = True
            _mark(hour_status, np.ones(T, dtype=bool), "failed")
            issues.append(_issue(
                "OPF08", f"{RULES['OPF08'][1]}: pulau {code(pi.ref)}",
                f"LP periode pulau {pi.names} tidak selesai (HiGHS status {tr.status}: {tr.message}).", "bus", pi.ref))
            gi, bi, ci = gi + ng, bi + nb, ci + n
            continue
        p = tr.p
        res.gen_p[:, gi:gi + ng] = p
        res.soc[:, bi:bi + nb] = tr.soc
        if bus_lmp is not None:
            bus_lmp[:, ci:ci + n] = tr.lmp
        c = pi.costs
        gcost = c[None, :, 0] + c[None, :, 1] * p + c[None, :, 2] * p * p
        hour_cost += tr.hour_cost()
        hour_gen += p.sum(axis=1)
        hour_load += pi.load.sum(axis=1)
        hour_bess += tr.pb.sum(axis=1)
        ramp_any |= tr.ramp_bind.any(axis=1)
        shed_t += tr.shed
        spill_t += tr.spill
        voll_with += pi.voll * tr.slack_mwh()
        if n:
            lmp_w += tr.lmp_w
            lmp_sum += tr.lmp_sum
            lmp_cnt += n
            lmp_min, lmp_max = np.minimum(lmp_min, tr.lmp_min), np.maximum(lmp_max, tr.lmp_max)
        relaxed = tr.ramp_relaxed
        _mark(hour_status, relaxed.any(axis=1) | tr.ac_relaxed, "relaxed")
        if relaxed.any():
            items = [f"{code(s.id)} ({_hours_text(year, start, [int(t) for t in np.flatnonzero(relaxed[:, k])])})"
                     for k, s in enumerate(pi.gens) if relaxed[:, k].any()]
            first = next(s.id for k, s in enumerate(pi.gens) if relaxed[:, k].any())
            issues.append(_issue(
                "OPF11", f"{RULES['OPF11'][1]}: pulau {code(pi.ref)}",
                f"Batas P jam itu bergerak lebih cepat daripada laju naik/turun, sehingga batas laju dilepas pada "
                f"{fm(len(items))} pembangkit di pulau {pi.names}: {_listed(items)}. Periksa ketersediaan, profil, "
                "pmin, atau laju pembangkit itu.", "gen", first))
        slack_rows = np.flatnonzero((tr.shed > SLACK_EPS) | (tr.spill > SLACK_EPS))
        _mark(hour_status, np.isin(np.arange(T), slack_rows), "infeasible")
        bad_rows: dict = {}
        for t in slack_rows:
            bad_rows.setdefault(_slack_kind(pi, tr, int(t), 0), []).append(int(t))
        for kind, rows in bad_rows.items():
            issues.append(_issue(
                "OPF12", f"{RULES['OPF12'][1]}: pulau {code(pi.ref)} ({kind})",
                f"Pulau {pi.names}, {kind} pada {fm(len(rows))} jam: {_hours_text(year, start, rows)}. "
                f"{_kind_hint(pi, kind, rows[0], inp.lims)} Jam itu memakai kelonggaran berbiaya VOLL "
                f"({fm(pi.voll, 0)} per MWh)." + (f" {HEURISTIC_NOTE}" if tr.heuristic else ""), "bus", pi.ref))
        heuristic = heuristic or tr.heuristic
        if ac:
            _mark(hour_status, tr.ac_failed, "failed")
            _ac_issues(pi, tr, tn, year, start, issues)
            ac_failed = ac_failed or bool(tr.ac_failed.any()) or (tn is not None and bool(tn.ac_failed.any()))
            # jam AC gagal atau verifikasi melanggar, juga pada pembanding (nilai BESS): perlu diperiksa
            checked = checked or any(bool(k.ac_check) or bool(k.ac_failed.any()) for k in (tr, tn) if k is not None)
            res.loss_mwh += float(tr.loss.sum())
            # laju jam hasil DC (gagal AC atau tidak layak) mengikuti P DC jam sebelumnya, bukan P AC: tidak diperiksa
            bad = _recheck(pi, tr, 0, T, None, None, relaxed | tr.ac_ramp_off | ~tr.ac[:, None], tr.ac)
            bad += _bess_held_check(pi, tr)
        else:
            bad = _recheck(pi, tr, 0, T, None, None, relaxed)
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
                int(tr.ramp_bind[:, k].sum()), bool(pi.ramp_typical[k])))
        for i, b in enumerate(pi.bess):
            ch, dis = float(tr.chg[:, i].sum()), float(tr.dis[:, i].sum())
            lam = tr.lmp_bess[:, i]
            if T and tr.soc[-1, i] < max(b.soc_min, b.soc0) - CHECK_TOL:
                soc_short = True
            res.bess.append(OpfPeriodBess(
                b.id, b.bus, b.e_mwh, ch, dis, dis / b.e_mwh, float(tr.soc[:, i].min()) if T else b.soc0,
                float(tr.soc[:, i].max()) if T else b.soc0,
                float(np.sum(tr.chg[:, i] * lam) / ch) if ch > CHECK_TOL else None,
                float(np.sum(tr.dis[:, i] * lam) / dis) if dis > CHECK_TOL else None, b.wear * dis))
        gi, bi, ci = gi + ng, bi + nb, ci + n

    _period_issues(inp, issues, opt.mode)
    if ac:
        res.assumptions += _ac_assumptions(inp.lims)
    if not opt.compare:
        res.assumptions.append(
            "Pembanding tanpa BESS dimatikan (pilihan \"Bandingkan tanpa BESS\"), sehingga nilai BESS tidak dihitung.")
    if heuristic:
        res.assumptions.append(f"Pada sedikitnya satu pulau {HEURISTIC_NOTE}")
    if soc_short:
        res.assumptions.append(
            "SOC akhir periode sedikitnya satu BESS di bawah SOC awal: jendela terakhir terlalu pendek untuk mengisinya "
            "kembali dengan daya BESS itu, sehingga batas SOC akhir diturunkan ke SOC yang dapat dicapai.")
    res.hour_cost, res.hour_gen, res.hour_load, res.hour_bess = hour_cost, hour_gen, hour_load, hour_bess
    res.hour_status = hour_status
    if lmp_cnt and T:
        ok = np.isfinite(lmp_min) & np.isfinite(lmp_max)
        res.lmp_min = np.where(ok, lmp_min, np.nan)
        res.lmp_max = np.where(ok, lmp_max, np.nan)
        mean = np.where(ok, lmp_sum / lmp_cnt, np.nan)
        res.lmp_avg = np.where(ok & (hour_load > 0), lmp_w / np.where(hour_load > 0, hour_load, 1.0), mean)
    else:
        res.lmp_min = res.lmp_max = res.lmp_avg = np.full(T, np.nan)
    res.bus_lmp = bus_lmp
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
        res.cost = float(hour_cost.sum())
        if compare:
            checked = _compare(res, inp, runs, voll_with, issues, ac_failed,
                               AC_VALUE_TOL if ac else CHECK_TOL) or checked
        res.status = "check" if checked or res.infeasible_hours else "optimal"
    res.issues = _sorted_issues(issues)
    res.elapsed_s = time.perf_counter() - t_begin
    return res


def _compare(res: OpfPeriodResult, inp: PeriodInputs, runs: list, voll_with: float, issues: list,
             ac_failed: bool = False, tol: float = CHECK_TOL) -> bool:
    """Pembanding tanpa BESS dan nilai BESS (§2.8, §13.1). Biaya pembanding = biaya + VOLL x (dilepas + dibuang) pada
    kedua hitungan. Kembali True bila nilai BESS negatif (di bawah -`tol` x biaya tanpa BESS) memberi OPF13 (hanya bila
    kedua hitungan tanpa kelonggaran dan, pada mode AC, tanpa jam AC gagal `ac_failed`)."""
    T = inp.hours
    hour_nb = np.zeros(T)
    shed_nb, voll_nb, slack_nb = 0.0, 0.0, False
    slack_with = False  # kelonggaran hitungan dengan BESS (dari kelonggaran itu sendiri, bukan status jam)
    for pi, (tr, tn) in zip(inp.islands, runs):
        slack_with = slack_with or bool(((tr.shed > SLACK_EPS) | (tr.spill > SLACK_EPS)).any())
        if tn.status != 0:
            issues.append(_issue(
                "OPF08", f"{RULES['OPF08'][1]}: pembanding tanpa BESS pulau {code(pi.ref)}",
                f"LP pembanding tanpa BESS pulau {pi.names} tidak selesai (HiGHS status {tn.status}: {tn.message}), "
                "sehingga nilai BESS tidak dihitung.", "bus", pi.ref))
            return False
        hour_nb += tn.hour_cost()
        shed_nb += float(tn.shed.sum())
        voll_nb += pi.voll * tn.slack_mwh()
        slack_nb = slack_nb or bool(((tn.shed > SLACK_EPS) | (tn.spill > SLACK_EPS)).any())
    res.hour_cost_nobess = hour_nb
    res.cost_nobess = float(hour_nb.sum())
    res.value = (res.cost_nobess + voll_nb) - (res.cost + voll_with)
    res.value_voll = slack_nb or slack_with
    res.unserved_avoided_mwh = shed_nb - res.unserved_mwh
    res.assumptions.append(
        "Pembanding tanpa BESS: periode, mode, dan batas laju sama dengan semua BESS ditahan 0 MW. Nilai BESS = biaya "
        "tanpa BESS − biaya dengan BESS, masing-masing ditambah VOLL × (MWh beban dilepas + MWh kelebihan dibuang)"
        + ("; kedua hitungan tanpa kelonggaran." if not res.value_voll else
           "; salah satu hitungan memakai kelonggaran, jadi nilai BESS termasuk VOLL."))
    if res.value_voll or ac_failed or res.value >= -tol * max(1.0, abs(res.cost_nobess)):
        return False
    issues.append(_issue(
        "OPF13", f"{RULES['OPF13'][1]}: nilai BESS negatif",
        f"Nilai BESS {fm(res.value, 2)} {res.currency} negatif: biaya dengan BESS {fm(res.cost, 2)} melebihi biaya tanpa "
        f"BESS {fm(res.cost_nobess, 2)}, padahal BESS boleh diam. Penyebabnya "
        + ("rugi-rugi AC yang tidak dipertimbangkan jadwal BESS DC, " if res.mode == "ac" else "")
        + ("keadaan serah terima antarjendela (SOC dan P jam ke-168) atau arah BESS heuristik"
           if res.hours > WINDOW else "arah BESS heuristik")
        + "; periksa hasil periode ini.", "gen", res.bess_ids[0] if res.bess_ids else ""))
    return True


_STATUS_RANK = {"ok": 0, "relaxed": 1, "infeasible": 2, "failed": 3}


def _mark(hour_status: np.ndarray, rows: np.ndarray, status: str) -> None:
    """Status jam pada baris `rows` (bool) dinaikkan ke `status` tanpa menurunkan status yang lebih berat
    (gagal > tidak layak > laju dilepas > ok), supaya pulau berikutnya tidak menimpa pulau sebelumnya."""
    rank = _STATUS_RANK[status]
    for t in np.flatnonzero(rows):
        if _STATUS_RANK[str(hour_status[t])] < rank:
            hour_status[t] = status


def _period_issues(inp: PeriodInputs, issues: list, mode: str = "dc") -> None:
    """OPF03, OPF04, OPF06 seperti tahap 1 mode itu (tanpa OPF05 untuk BESS yang dioptimalkan), OPF05 untuk BESS yang
    ditahan 0 MW, dan OPF10 laju tipikal."""
    isls = [pi.isl for pi in inp.islands]
    found: list = []
    _model_issues(isls, inp.gm, inp.costs, OpfOptions(mode=mode), found)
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

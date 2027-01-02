"""VVO (proyek 6 tahap 2): tuas tegangan/var per pulau, penilaian keadaan, dan pencarian bertahap berpanduan kepekaan
di atas aliran daya native (spesifikasi `2027-01-01-vvo-design.md` §2 dan §6; ketetapan §13).

Tuas (`island_levers`): tap OLTC dan tingkat shunt yang lolos pemeriksaan kendali aliran daya (`isl.controls`, §13.7),
setelan tegangan bus slack/PV (pembangkit jaringan luar `GRID_TYPES` kelompok tersendiri, bawaan mati, §13.5), dan Q
PLTS/PLTB bus PQ bermode Q kosong atau "pf" dengan |Q| <= P jam x tan(acos PF_min) (§13.1).

Penilaian (`evaluate`): Newton native penuh (`solve_newton`, batas Q dari `pf.enforce_q_limits`). Urutan keadaan
leksikografis (`better`): besar total pelanggaran (§13.2), lalu tujuan (rugi MW atau Σ(V-1)²).

Pencarian (`search_island`): mulai dari posisi "sebelum"; tiap putaran menaksir akibat satu langkah naik/turun setiap
tuas dengan metode adjoint di titik kerja, mencoba paling banyak `K_TRIES` calon dengan Newton penuh (langkah gabungan
semua tuas yang membaik dulu, §13.8, lalu paruhannya dan langkah tunggal; awal hangat dari tegangan dan bus tertahan
batas Q keadaan terbaik), dan menerima calon pertama yang lebih baik. Keadaan akhir diverifikasi dari start datar. Bila tidak ada yang diterima, langkah
tuas kontinu dihaluskan setengah, paling banyak `REFINE` kali. Paling banyak `MAX_PF` aliran daya per pulau (VVO05).
`K_TRIES` dan `MAX_PF` dibaca saat pemanggilan (uji boleh menggantinya).

Studi satu jam (`run_vvo`, §2.3, §6.1): "sebelum" per pulau adalah jam deret waktu biasa (kondisi profil:
`timeseries.prepare_period` satu jam dan `_solve_hour` yang sama, jadi P, BESS, pembatasan, Q mode Q, dan posisi
kendali jam itu identik) atau aliran daya native dengan opsi pengguna (kondisi level). Kasus jam itu dengan tap dan
tingkat tercatat menjadi dasar `IslandCtx`; posisi hasil kendali otomatis menjadi posisi awal tuas dan posisi tahan.
Temuan VVO01-VVO07 (`RULES`); `vvo_is_current` dengan aturan `opf.opf_is_current`.
"""
from __future__ import annotations

import copy
import dataclasses
import functools
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from ..core.model import Network, cap_steps, num
from ..core.profiles import HOURS, hour_label
from ..core.validate import Issue
from ..fmt import code, fm
from .admittance import branch_flows, build_admittance, shift_angles
from .convert import IslandPlan, Plan, _trafo_branch, build_plan, model_buses, recorded_tap
from .gen_q import Q_TYPES, Cancelled, pf_q, qv_slots
from .manager import _run_controls, _solve_island, _solve_qv_island
from .native import (
    Q_MAX_ROUNDS, NativeEngine, _dspec_dvm, _jacobian, _sbus_spec, _solve, _switch_q, final_case, q_at_limit,
    solve_newton,
)
from .native_ctrl import _state_case
from .opf import LEVEL_LABEL, PROFILE_LABEL, _branch_label, _listed, _sorted_issues, peak_hour
from .postprocess import branch_loading, model_hash
from .schema import PQ, PV, REF, PFCase, PowerFlowOptions, RawSolution
from .timeseries import TimeSeriesOptions, _solve_hour, hour_case, hour_inputs, prepare_period
from .typical import GRID_TYPES, TypicalLog, Typicals

OBJECTIVES = ("loss", "flat")
SCOPES = ("hour", "period")
CONDS = ("profile", "level")
K_TRIES = 5  # calon yang dicoba dengan Newton penuh per putaran
MAX_PF = 200  # aliran daya paling banyak per jam per pulau (VVO05)
V_STEP = 0.005  # langkah setelan tegangan (pu)
Q_FRAC = 0.05  # langkah Q inverter: pecahan batas |Q|
REFINE = 2  # penghalusan langkah kontinu (setengah) paling banyak
VIOL_EPS = 1e-9  # selisih pelanggaran yang dianggap sama
OBJ_EPS = 1e-9  # perbaikan tujuan paling kecil yang diakui (di atas ambang), penjaga derau numerik
ADM_CACHE_MAX = 64
# Langkah gabungan yang ditolak: coba paruhan teratas (menurut taksiran) paling banyak sekian kali sebelum langkah
# tunggal, semuanya di dalam K_TRIES. Perluasan §13.8 (perlu ketetapan); 0 = persis §13.8 (langsung langkah tunggal).
COMPOUND_HALVES = 3
TAP_H = 1e-3  # beda pusat turunan terhadap posisi tap (posisi)
# Pulau sampai sebesar ini (bus kasus) diselesaikan dengan Newton padat lokal VVO (`_dense_solve`): iterasi yang sama
# dengan `native._solve`, tetapi Jacobian padat dan `numpy.linalg.solve` (tanpa beban bangun matriks jarang). Pulau
# yang lebih besar memakai `native.solve_newton`.
DENSE_MAX = 100
# Mode periode saja (Ketetapan T6-a, §13.8). Memo penolakan: bila pencarian penuh terakhir pulau yang sama (paling lama
# MEMO_HOURS - 1 jam lalu) menolak semua calon pada posisi awal yang sama dengan jam ini, jam ini tidak mencoba calon
# selama "sebelum" tanpa pelanggaran dan taksiran perbaikan putaran pertama <= MEMO_GAIN x taksiran jam penolakan itu.
# Jam ke-MEMO_HOURS dicari penuh lagi.
MEMO_GAIN = 1.5
MEMO_HOURS = 3
# Percobaan ditolak paling banyak per pulau-jam pada periode: jaring pengaman di bawah MAX_PF. Pada model uji satu
# pulau-jam memakai paling banyak 82 percobaan (jam pertama yang bergerak jauh), jadi batas ini tidak mengubah hasilnya;
# batas yang lebih ketat (2 sampai 16) memotong rantai langkah yang diterima dan menurunkan penghematan.
PERIOD_REJECTS = 100

# Kode temuan VVO (spesifikasi §2.6): kode -> (tingkat, arti singkat). VVO06 (asumsi) hanya di `VvoResult.assumptions`.
RULES = {
    "VVO01": ("info", "Tidak ada tuas"),
    "VVO02": ("caution", "Pulau dilewati"),
    "VVO03": ("caution", "Pelanggaran tetap ada setelah VVO"),
    "VVO04": ("alarm", "Aliran daya tidak konvergen"),
    "VVO05": ("caution", "Batas iterasi pencarian tercapai"),
    "VVO06": ("info", "Asumsi VVO"),
    "VVO07": ("info", "Q inverter tidak diatur"),
}
OBJ_TEXT = {"loss": "rugi minimum", "flat": "tegangan rata"}


@dataclass
class VvoOptions:
    """Opsi studi VVO. `objective`: "loss" | "flat"; `scope`: "hour" | "period"; `cond`: "profile" (jam `hour`, None =
    jam puncak) | "level" (level `pf.level`). Periode: `start` (jam awal) dan `hours`. Kelompok tuas: `taps`, `caps`,
    `gen_v`, `grid_v` (tegangan jaringan luar, bawaan mati), `inv_q`. Batas None = `pf.limits` (seperti OPF).
    `threshold`: ambang periode, pecahan rugi jam itu (0,1 %)."""

    objective: str = "loss"
    scope: str = "hour"
    cond: str = "profile"
    hour: Optional[int] = None
    start: int = 0
    hours: int = 24
    taps: bool = True
    caps: bool = True
    gen_v: bool = True
    grid_v: bool = False
    inv_q: bool = True
    pf_min: float = 0.9
    v_min: Optional[float] = None
    v_max: Optional[float] = None
    thermal: Optional[float] = None
    threshold: float = 0.001
    pf: PowerFlowOptions = field(default_factory=PowerFlowOptions)


@dataclass
class Lever:
    """Satu tuas. `key`: "trafo:<id>", "cap:<id>", "bus:<id>:v", atau "gen:<id>:q"; `kind`: "tap" | "cap" | "vset" |
    "q"; `ident`: id elemen (vset: id bus); batas `lo`..`hi` dan langkah pencarian `step` (tap/tingkat 1; vset pu; q
    Mvar); `start`: posisi "sebelum"; `gens`: id pembangkit yang ditulis untuk vset/q."""

    key: str
    kind: str
    ident: str
    name: str
    lo: float
    hi: float
    step: float
    start: float
    gens: tuple = ()


@dataclass
class Evaluation:
    """Penilaian satu keadaan. `viol`: Σ pu tegangan di luar batas + Σ (pembebanan - batas)/100 cabang berrating;
    `obj`: rugi MW ("loss") atau Σ(V-1)² ("flat"), sesuai `kind`. Tidak konvergen: viol = obj = rugi = inf."""

    converged: bool
    v: np.ndarray
    loss_mw: float
    viol: float
    obj: float
    loading: np.ndarray
    kind: str


@dataclass
class SearchOut:
    pos: dict  # kunci tuas -> posisi akhir
    before: Evaluation
    after: Evaluation
    n_pf: int
    capped: bool  # batas MAX_PF tercapai (VVO05)
    gain0: float = 0.0  # taksiran perbaikan tujuan calon terbaik putaran pertama (periode: memo penolakan)
    tried: int = 0  # percobaan Newton penuh (tanpa penilaian "sebelum" dan verifikasi akhir)
    skipped: bool = False  # periode: percobaan dilewati oleh memo penolakan


@dataclass
class IslandCtx:
    """Konteks pencarian satu pulau pada satu jam. `base`: kasus jam dengan tap dan tingkat tercatat (posisi tuas lain
    seperti di kasus itu); `q0`: id pembangkit -> Q injeksi (Mvar) yang sudah ada di `base.qd`; `rec_taps`/`rec_steps`:
    posisi tercatat (cabang k / id shunt) untuk `native_ctrl._state_case`; `hold_taps`/`hold_steps`: posisi "sebelum"
    SEMUA OLTC dan shunt berkendali pulau (hasil kendali otomatis), dasar setiap keadaan: perangkat yang bukan tuas
    (kelompok dimatikan) tetap di posisi ini (§13.6), tuas menimpanya; `mask`: bus yang dinilai (tanpa bus bintang
    trafo tiga belitan). Tembolok admitansi per (tap, tingkat) dan data tetap pulau (peta bus, tipikal, turunan
    admitansi tap) dipakai bersama semua keadaan dan putaran."""

    isl: IslandPlan
    cnet: object
    plan: Plan
    base: PFCase
    rec_taps: dict
    rec_steps: dict
    q0: dict
    v_min: float
    v_max: float
    thermal: float
    tol: float = 1e-8
    max_iter: int = 30
    enforce_q: bool = True
    mask: Optional[np.ndarray] = None
    tap_k: dict = field(default_factory=dict)  # id trafo -> indeks cabang
    hold_taps: dict = field(default_factory=dict)  # indeks cabang -> posisi "sebelum"
    hold_steps: dict = field(default_factory=dict)  # id shunt -> tingkat "sebelum"
    adm: dict = field(default_factory=dict, repr=False)
    # data tetap pulau (diisi `island_ctx`)
    bm: dict = field(default_factory=dict, repr=False)
    typ: Optional[Typicals] = field(default=None, repr=False)
    idx: dict = field(default_factory=dict, repr=False)  # id bus -> indeks kasus
    bus_of: dict = field(default_factory=dict, repr=False)  # id pembangkit -> id bus
    cap_bus: dict = field(default_factory=dict, repr=False)  # id shunt berkendali -> id bus
    cap_mvar: dict = field(default_factory=dict, repr=False)  # id shunt berkendali -> Mvar per tingkat
    tap_dy: dict = field(default_factory=dict, repr=False)  # (cabang, posisi) -> dY/dposisi (yff, yft, ytf, ytt)
    # periode saja: tembolok pola Jacobian tetap (`_JacPattern`) untuk Newton jarang lokal VVO pada pulau besar;
    # None = `native.solve_newton` (satu jam, supaya hasil satu jam tidak berubah)
    jac: Optional[dict] = field(default=None, repr=False)


def study_limits(opt: VvoOptions) -> tuple:
    """(v_min, v_max, batas termal %) studi: nilai opsi, atau `pf.limits` (0,95/1,05 pu, `load_alarm`)."""
    lims = opt.pf.limits
    return (lims.v_caution_low if opt.v_min is None else float(opt.v_min),
            lims.v_caution_high if opt.v_max is None else float(opt.v_max),
            lims.load_alarm if opt.thermal is None else float(opt.thermal))


def island_ctx(isl: IslandPlan, cnet, plan: Plan, opt: VvoOptions, base: Optional[PFCase] = None,
               q0: Optional[dict] = None, before: Optional[dict] = None) -> IslandCtx:
    """Konteks pulau. `base` None = `isl.case`; `q0` None = `GenSlot.q` (Q yang dimuat konverter ke `qd`).
    `before`: kunci tuas ("trafo:<id>", "cap:<id>") -> posisi "sebelum" OLTC dan shunt berkendali (hasil kendali
    otomatis; sama dengan `start` untuk `island_levers`); yang tidak ada = tercatat."""
    v_min, v_max, thermal = study_limits(opt)
    stars = plan.topo.stars if plan.topo is not None else set()
    before = before or {}
    rec_taps = {c.k: recorded_tap(c.trafo) for c in isl.controls.taps}
    rec_steps = {c.cap.id: cap_steps(c.cap)[1] for c in isl.controls.shunts}
    base = base if base is not None else isl.case
    shunts = isl.controls.shunts
    return IslandCtx(
        isl, cnet, plan, base, rec_taps, rec_steps,
        dict(q0) if q0 is not None else {s.id: float(s.q) for s in isl.gens},
        v_min, v_max, thermal, float(opt.pf.tolerance), int(opt.pf.max_iter), bool(opt.pf.enforce_q_limits),
        np.array([b not in stars for b in isl.bus_ids]),
        {c.trafo.id: c.k for c in isl.controls.taps},
        {c.k: float(before.get(f"trafo:{c.trafo.id}", rec_taps[c.k])) for c in isl.controls.taps},
        {c.cap.id: int(round(before.get(f"cap:{c.cap.id}", rec_steps[c.cap.id]))) for c in shunts},
        bm=cnet.bus_map(), typ=plan.typicals if plan.typicals is not None else Typicals(),
        idx={b: i for i, b in enumerate(base.bus_ids)}, bus_of={s.id: s.bus for s in isl.gens},
        cap_bus={c.cap.id: c.cap.bus for c in shunts}, cap_mvar={c.cap.id: num(c.cap.mvar) for c in shunts},
    )


# ------------------------------------------------------------------ tuas
@dataclass
class LeverPlan:
    """Tuas satu pulau yang tidak bergantung jam: `fixed` = tuas tap, tingkat, dan setelan tegangan (posisi `start` =
    bawaan: tercatat atau setelan kasus pulau); `q` = (indeks pembangkit, slot, kunci) PLTS/PLTB yang boleh menjadi tuas
    Q bila P jam itu > 0. Disusun sekali per pulau (`lever_plan`); `hour_levers` melengkapinya per jam."""

    fixed: list
    q: list


def lever_plan(isl: IslandPlan, opt: VvoOptions) -> LeverPlan:
    """Bagian tuas pulau yang tetap sepanjang periode (kelompok yang dimatikan tidak menghasilkan tuas)."""
    v_min, v_max, _ = study_limits(opt)
    fixed: list = []
    if opt.taps:
        for c in isl.controls.taps:
            t = c.trafo
            fixed.append(Lever(f"trafo:{t.id}", "tap", t.id, t.nm or t.id, float(t.tap_min), float(t.tap_max), 1.0,
                               float(recorded_tap(t))))
    if opt.caps:
        for c in isl.controls.shunts:
            fixed.append(Lever(f"cap:{c.cap.id}", "cap", c.cap.id, c.cap.nm or c.cap.id, 0.0, float(c.steps), 1.0,
                               float(cap_steps(c.cap)[1])))
    if opt.gen_v or opt.grid_v:
        regs_of: dict = {}
        for s in isl.gens:
            if s.regulating:
                regs_of.setdefault(s.bus, []).append(s)
        for i, b in enumerate(isl.bus_ids):
            regs = regs_of.get(b)
            if isl.kinds.get(b) not in (REF, PV) or not regs:
                continue
            if not (opt.grid_v if any(s.tp in GRID_TYPES for s in regs) else opt.gen_v):
                continue
            v0 = float(isl.case.vm_set[i]) if isl.case is not None else float(regs[0].vset)
            fixed.append(Lever(f"bus:{b}:v", "vset", b, code(b), v_min, v_max, V_STEP, v0, tuple(s.id for s in regs)))
    q: list = []
    if opt.inv_q:
        for k, s in enumerate(isl.gens):
            if s.tp not in Q_TYPES or s.regulating or isl.kinds.get(s.bus) != PQ or s.qmode not in (None, "pf"):
                continue
            q.append((k, s, f"gen:{s.id}:q"))
    return LeverPlan(fixed, q)


def hour_levers(lp: LeverPlan, opt: VvoOptions, p_gen: np.ndarray, start: dict) -> tuple:
    """([Lever], [Issue]) jam itu dari rencana tuas `lp`: posisi "sebelum" dari `start` (kunci yang tidak ada: bawaan
    rencana; Q mode "pf" pada P jam itu atau nol), batas Q dari P jam itu (§13.1). VVO07 hanya untuk satu jam."""
    levers = []
    for lv in lp.fixed:
        lv = copy.copy(lv)  # lebih murah dari dataclasses.replace pada ratusan tuas per jam
        if lv.key in start:
            lv.start = float(start[lv.key])
        levers.append(lv)
    issues: list = []
    if lp.q:
        tan = math.tan(math.acos(min(max(float(opt.pf_min), 0.0), 1.0)))
        for k, s, key in lp.q:
            p = float(p_gen[k])
            if p <= 0.0:
                if opt.scope == "hour":
                    issues.append(Issue(
                        "info", "VVO07", f"{s.name}: Q inverter tidak diatur",
                        f"Daya aktif {s.name} pada jam ini {fm(p, 2)} MW. Batas Q mengikuti P (faktor daya minimum "
                        f"{fm(opt.pf_min, 2)}), jadi tidak ada ruang Q pada jam ini.",
                        "gen", s.id,
                    ))
                continue
            lim = p * tan
            if lim <= 0.0:
                continue
            q0 = pf_q(p, s.pf_g) if s.qmode == "pf" else 0.0
            levers.append(Lever(key, "q", s.id, s.name, -lim, lim, Q_FRAC * lim, float(start.get(key, q0)), (s.id,)))
    return levers, issues


def island_levers(isl: IslandPlan, opt: VvoOptions, p_gen: np.ndarray, start: dict) -> tuple:
    """([Lever], [Issue]) pulau. `p_gen`: P jam itu per pembangkit (sejajar `isl.gens`, MW); `start`: kunci -> posisi
    "sebelum" (kunci yang tidak ada: tap/tingkat tercatat, setelan tegangan kasus pulau, Q mode "pf" pada P jam itu atau
    nol). Kelompok yang dimatikan tidak menghasilkan tuas. VVO07 (info, hanya satu jam): PLTS/PLTB tanpa P jam itu.
    Sama dengan `hour_levers(lever_plan(isl, opt), ...)`; periode menyimpan rencana tuas per pulau."""
    return hour_levers(lever_plan(isl, opt), opt, p_gen, start)


# ------------------------------------------------------------------ keadaan dan penilaian
def _adm_of(ctx: IslandCtx, key: tuple, case: PFCase) -> tuple:
    adm = ctx.adm.pop(key, None)
    if adm is None:
        adm = build_admittance(case)
        while len(ctx.adm) >= ADM_CACHE_MAX:
            ctx.adm.pop(next(iter(ctx.adm)))
    ctx.adm[key] = adm
    return adm


def state_case(ctx: IslandCtx, levers: list, pos: dict) -> tuple:
    """(kasus, kunci admitansi) untuk posisi tuas `pos` (kunci tuas -> posisi); tuas tanpa posisi pada `start`.
    OLTC dan shunt berkendali yang bukan tuas tetap di posisi "sebelum" (`hold_taps`/`hold_steps`)."""
    taps, steps, vset, q = dict(ctx.hold_taps), dict(ctx.hold_steps), {}, {}
    for lv in levers:
        p = float(pos.get(lv.key, lv.start))
        if lv.kind == "tap":
            taps[ctx.tap_k[lv.ident]] = p
        elif lv.kind == "cap":
            steps[lv.ident] = int(round(p))
        elif lv.kind == "vset":
            vset[lv.ident] = p
        else:
            q[lv.ident] = p
    case = _state_case(ctx.base, ctx.isl, ctx.cnet, ctx.plan, taps, steps, ctx.rec_taps, ctx.rec_steps)
    if vset or q:
        idx = ctx.idx
        vm_set, qd = case.vm_set.copy(), case.qd.copy()
        for b, v in vset.items():
            vm_set[idx[b]] = v
        for g, qn in q.items():
            qd[idx[ctx.bus_of[g]]] += ctx.q0.get(g, 0.0) - qn
        case = dataclasses.replace(case, vm_set=vm_set, qd=qd)
    key = (tuple(sorted(taps.items())), tuple(sorted(steps.items())))
    return case, key


def _judge(ctx: IslandCtx, case: PFCase, sol, adm: tuple, objective: str) -> Evaluation:
    if not sol.converged:
        return Evaluation(False, sol.v, math.inf, math.inf, math.inf, np.zeros(0), objective)
    V = sol.v
    sf, st = branch_flows(case, V, adm)
    vm = np.abs(V)[ctx.mask]
    loading = branch_loading(ctx.isl, case, sf, st)
    viol = float(np.sum(np.maximum(ctx.v_min - vm, 0.0)) + np.sum(np.maximum(vm - ctx.v_max, 0.0)))
    if math.isfinite(ctx.thermal):
        over = loading[np.isfinite(loading)] - ctx.thermal
        viol += float(np.sum(over[over > 0.0])) / 100.0
    loss = float(np.sum(sf.real + st.real))
    obj = loss if objective == "loss" else float(np.sum((vm - 1.0) ** 2))
    return Evaluation(True, V, loss, viol, obj, loading, objective)


def evaluate(ctx: IslandCtx, levers: list, pos: dict, objective: str = "loss", v0=None,
             limited0: Optional[dict] = None) -> tuple:
    """(Evaluation, kasus, hasil Newton) keadaan `pos` dengan Newton native penuh (awal hangat `v0`). `limited0`:
    himpunan bus PV yang tertahan batas Q dari keadaan sebelumnya sebagai awal pengalihan (None = seperti
    `solve_newton`, mulai tanpa batasan)."""
    case, key = state_case(ctx, levers, pos)
    adm = _adm_of(ctx, key, case)
    sol = _newton_q(ctx, case, adm, v0, limited0)
    return _judge(ctx, case, sol, adm, objective), case, sol


def _newton_q(ctx: IslandCtx, case: PFCase, adm: tuple, v0, limited0: Optional[dict]):
    """Newton dengan batas Q, pengalihan PV->PQ dimulai dari `limited0` (awal hangat) lalu diulang sampai tetap,
    dengan aturan `native._switch_q` yang sama. Tanpa `limited0`, tanpa batas Q, atau bila tidak konvergen: persis
    `solve_newton`. Titik tetap bisa bergantung jalur, jadi keadaan akhir pencarian diverifikasi ulang dengan
    `solve_newton` dari start datar (seperti aliran daya biasa)."""
    if case.n <= DENSE_MAX:
        fixed = _dense_solve
    elif ctx.jac is not None:
        fixed = functools.partial(_pattern_solve, jac=ctx.jac)
    else:
        fixed = _solve
    if not (ctx.enforce_q and limited0):
        return _newton_full(case, ctx.tol, ctx.max_iter, adm, v0, ctx.enforce_q, ctx.jac)
    limited = {i: side for i, side in limited0.items() if int(case.kind[i]) == PV}
    sol = fixed(final_case(case, limited, q_at_limit(case, limited)), ctx.tol, ctx.max_iter, adm, v0)
    rounds = 0
    while sol.converged:
        new = _switch_q(case, sol.v, adm, limited)
        if new == limited or rounds == Q_MAX_ROUNDS:
            break
        rounds += 1
        limited = new
        sol = fixed(final_case(case, limited, q_at_limit(case, limited)), ctx.tol, ctx.max_iter, adm, sol.v)
    if not sol.converged:
        return _newton_full(case, ctx.tol, ctx.max_iter, adm, v0, True, ctx.jac)
    sol.limited = limited
    return sol


def _newton_full(case: PFCase, tol: float, max_iter: int, adm: tuple, v0, enforce_q: bool,
                 jac: Optional[dict] = None):
    """`native.solve_newton` (pulau besar; dengan `jac`: Newton jarang pola tetap lokal VVO) atau padanannya dengan
    Newton padat (`DENSE_MAX`)."""
    if case.n > DENSE_MAX:
        if jac is not None:
            return pattern_solve_newton(case, tol, max_iter, adm, v0=v0, enforce_q=enforce_q, jac=jac)
        return solve_newton(case, tol, max_iter, adm, v0=v0, enforce_q=enforce_q)
    return dense_solve_newton(case, tol, max_iter, adm, v0=v0, enforce_q=enforce_q)


def dense_solve_newton(case: PFCase, tol: float = 1e-8, max_iter: int = 30, adm: Optional[tuple] = None, *,
                       v0=None, enforce_q: bool = False) -> RawSolution:
    """Padanan `native.solve_newton` dengan Newton padat: putaran pengalihan batas Q yang sama (`_switch_q`,
    `Q_MAX_ROUNDS`), tanpa teks log. Hasil sama dengan mesin native dalam toleransi pembulatan (uji
    `test_vvo_period.test_newton_padat_sama_native`)."""
    return _q_rounds(_dense_solve, case, tol, max_iter, adm, v0, enforce_q)


def pattern_solve_newton(case: PFCase, tol: float = 1e-8, max_iter: int = 30, adm: Optional[tuple] = None, *,
                         v0=None, enforce_q: bool = False, jac: Optional[dict] = None) -> RawSolution:
    """Padanan `native.solve_newton` dengan Jacobian jarang berpola tetap (`_JacPattern`, tembolok `jac`): iterasi,
    pencarian garis, dan pengalihan batas Q sama; hanya pengisian Jacobian yang lain (hasil sama dalam toleransi
    pembulatan, uji `test_vvo_period.test_newton_pola_tetap_sama_native`). Dipakai VVO periode (Ketetapan T6-a)."""
    return _q_rounds(functools.partial(_pattern_solve, jac={} if jac is None else jac), case, tol, max_iter, adm,
                     v0, enforce_q)


def _q_rounds(solve: Callable, case: PFCase, tol: float, max_iter: int, adm: Optional[tuple], v0,
              enforce_q: bool) -> RawSolution:
    """Putaran pengalihan batas Q `native.solve_newton` dengan penyelesai tipe-bus-tetap `solve`, tanpa teks log."""
    adm = adm if adm is not None else build_admittance(case)
    sol = solve(case, tol, max_iter, adm, v0)
    if not enforce_q:
        return sol
    limited: dict = {}
    iterations, rounds = sol.iterations, 0
    while sol.converged:
        new = _switch_q(case, sol.v, adm, limited)
        if new == limited:
            break
        if rounds == Q_MAX_ROUNDS:
            sol.q_unsettled = sorted(i for i in set(new) | set(limited) if new.get(i) != limited.get(i))
            break
        rounds += 1
        limited = new
        sol = solve(final_case(case, limited, q_at_limit(case, limited)), tol, max_iter, adm, sol.v)
        iterations += sol.iterations
    sol.iterations, sol.limited = iterations, limited
    return sol


def _dense_jacobian(Y: np.ndarray, V: np.ndarray, pvpq, pq, dspec) -> np.ndarray:
    """Jacobian galat daya padat (rumus `native._jacobian`)."""
    Ibus = Y @ V
    Vn = V / np.abs(V)
    dVm = V[:, None] * np.conj(Y * Vn[None, :])
    dVm[np.diag_indices_from(dVm)] += np.conj(Ibus) * Vn
    if dspec is not None:
        dVm[np.diag_indices_from(dVm)] -= dspec
    dVa = -1j * V[:, None] * np.conj(Y * V[None, :])
    dVa[np.diag_indices_from(dVa)] += 1j * V * np.conj(Ibus)
    return np.block([[dVa[np.ix_(pvpq, pvpq)].real, dVm[np.ix_(pvpq, pq)].real],
                     [dVa[np.ix_(pq, pvpq)].imag, dVm[np.ix_(pq, pq)].imag]])


def _dense_newton(Y, spec, V0, pv, pq, tol, max_iter, damped, dspec) -> tuple:
    """`native._newton` dengan Jacobian padat. (V, konvergen, iterasi, galat, alasan gagal)."""
    pvpq = np.r_[pv, pq]
    npvpq = len(pvpq)

    def mismatch(V):
        mis = V * np.conj(Y @ V) - spec(np.abs(V))
        return np.r_[mis[pvpq].real, mis[pq].imag]

    V = V0.copy()
    F = mismatch(V)
    norm = float(np.linalg.norm(F, np.inf)) if len(F) else 0.0
    it = 0
    while norm > tol and it < max_iter and npvpq:
        it += 1
        J = _dense_jacobian(Y, V, pvpq, pq, dspec(np.abs(V)) if dspec else None)
        try:
            dx = np.linalg.solve(J, -F)
        except np.linalg.LinAlgError:
            return V, False, it, norm, "matriks Jacobian singular"
        if not np.all(np.isfinite(dx)):
            return V, False, it, norm, "langkah Newton tidak berhingga"
        Vm, Va = np.abs(V), np.angle(V)
        alpha = 1.0
        while True:
            Va_n, Vm_n = Va.copy(), Vm.copy()
            Va_n[pvpq] += alpha * dx[:npvpq]
            Vm_n[pq] += alpha * dx[npvpq:]
            V_n = Vm_n * np.exp(1j * Va_n)
            F_n = mismatch(V_n)
            norm_n = float(np.linalg.norm(F_n, np.inf))
            if (not damped) or norm_n < (1.0 - 1e-4 * alpha) * norm or alpha <= 1.0 / 64:
                break
            alpha *= 0.5
        V, F, norm = V_n, F_n, norm_n
        if not np.isfinite(norm) or float(np.min(np.abs(V))) < 1e-3:
            return V, False, it, norm, "tegangan runtuh"
    return V, norm <= tol, it, norm, ""


def _dense_solve(case: PFCase, tol: float, max_iter: int, adm: tuple, v0) -> RawSolution:
    """`native._solve` (tipe bus tetap; langkah penuh lalu teredam; awal hangat sama) dengan Newton padat."""
    Y = adm[0].toarray()
    zip_on = case.qv is not None or bool(np.any(case.pz) or np.any(case.qz) or np.any(case.pi) or np.any(case.qi))
    if zip_on:
        spec, dspec = (lambda vm: _sbus_spec(case, vm)), (lambda vm: _dspec_dvm(case, vm))
    else:
        fixed_spec = _sbus_spec(case)
        spec, dspec = (lambda vm: fixed_spec), None
    pv = np.flatnonzero(case.kind == PV)
    pq = np.flatnonzero(case.kind == PQ)
    V0 = np.where(case.kind == PQ, 1.0, case.vm_set) * np.exp(1j * np.radians(shift_angles(case)))
    if v0 is not None:
        v0 = np.asarray(v0, dtype=complex)
        warm = np.where(case.kind == PQ, v0, case.vm_set * np.exp(1j * np.angle(v0)))
        V0 = np.where(case.kind == REF, V0, warm)
    last = None
    for damped, iters in ((False, max_iter), (True, 2 * max_iter)):
        V, ok, it, norm, why = _dense_newton(Y, spec, V0, pv, pq, tol, iters, damped, dspec)
        last = (V, it, norm, why)
        if ok:
            return RawSolution(True, V, it, norm, [], admittance=adm)
    V, it, norm, why = last
    return RawSolution(False, V, it, norm, [], None, why or "tidak konvergen")


JAC_CACHE_MAX = 16  # pola Jacobian tetap per pulau (struktur Ybus dan himpunan bus PV/PQ)


class _JacPattern:
    """Pola tetap Jacobian galat daya (rumus `native._jacobian`) untuk satu struktur Ybus (CSR) dan himpunan bus
    PV/PQ: peta dari entri Ybus (ditambah diagonal) ke data CSC Jacobian dihitung sekali; tiap iterasi hanya mengisi
    nilai (tanpa bangun matriks jarang dan pengirisan)."""

    def __init__(self, Ybus, pv: np.ndarray, pq: np.ndarray):
        n = Ybus.shape[0]
        self.n = n
        self.rows = np.repeat(np.arange(n), np.diff(Ybus.indptr))
        self.cols = Ybus.indices.copy()
        self.m = m = len(self.cols)
        R, C = np.r_[self.rows, np.arange(n)], np.r_[self.cols, np.arange(n)]
        pvpq = np.r_[pv, pq]
        npvpq, npq = len(pvpq), len(pq)
        mp = np.full(n, -1)
        mp[pvpq] = np.arange(npvpq)
        mq = np.full(n, -1)
        mq[pq] = np.arange(npq)
        self.sel, jr, jc = [], [], []
        for rm, roff, cm, coff in ((mp, 0, mp, 0), (mp, 0, mq, npvpq), (mq, npvpq, mp, 0), (mq, npvpq, mq, npvpq)):
            k = np.flatnonzero((rm[R] >= 0) & (cm[C] >= 0))
            self.sel.append(k)
            jr.append(rm[R[k]] + roff)
            jc.append(cm[C[k]] + coff)
        N = self.N = npvpq + npq
        key = np.concatenate(jc).astype(np.int64) * N + np.concatenate(jr)
        uniq, self.inv = np.unique(key, return_inverse=True)
        self.nout = len(uniq)
        self.indices = (uniq % N).astype(np.int32)
        self.indptr = np.r_[0, np.cumsum(np.bincount(uniq // N, minlength=N))].astype(np.int32)

    def jacobian(self, Ybus, V: np.ndarray, dspec) -> sparse.csc_matrix:
        m = self.m
        y = Ybus.data
        Ibus = Ybus @ V
        Vn = V / np.abs(V)
        Vr = V[self.rows]
        dva = np.empty(m + self.n, dtype=complex)
        dvm = np.empty(m + self.n, dtype=complex)
        dva[:m] = -1j * Vr * np.conj(y * V[self.cols])
        dvm[:m] = Vr * np.conj(y * Vn[self.cols])
        dva[m:] = 1j * V * np.conj(Ibus)
        dvm[m:] = np.conj(Ibus) * Vn
        if dspec is not None:
            dvm[m:] -= dspec
        s11, s12, s21, s22 = self.sel
        data = np.concatenate((dva[s11].real, dvm[s12].real, dva[s21].imag, dvm[s22].imag))
        vals = np.bincount(self.inv, weights=data, minlength=self.nout)
        return sparse.csc_matrix((vals, self.indices, self.indptr), shape=(self.N, self.N))


def _jac_pattern(jac: dict, Ybus, pv: np.ndarray, pq: np.ndarray) -> _JacPattern:
    key = (Ybus.shape[0], Ybus.indptr.tobytes(), Ybus.indices.tobytes(), pv.tobytes(), pq.tobytes())
    pat = jac.get(key)
    if pat is None:
        while len(jac) >= JAC_CACHE_MAX:
            jac.pop(next(iter(jac)))
        pat = jac[key] = _JacPattern(Ybus, pv, pq)
    return pat


def _pattern_newton(Ybus, spec, V0, pv, pq, tol, max_iter, damped, dspec, pat: _JacPattern) -> tuple:
    """`native._newton` dengan Jacobian berpola tetap. (V, konvergen, iterasi, galat, alasan gagal)."""
    pvpq = np.r_[pv, pq]
    npvpq = len(pvpq)

    def mismatch(V):
        mis = V * np.conj(Ybus @ V) - spec(np.abs(V))
        return np.r_[mis[pvpq].real, mis[pq].imag]

    V = V0.copy()
    F = mismatch(V)
    norm = float(np.linalg.norm(F, np.inf)) if len(F) else 0.0
    it = 0
    while norm > tol and it < max_iter and npvpq:
        it += 1
        J = pat.jacobian(Ybus, V, dspec(np.abs(V)) if dspec else None)
        try:
            dx = splu(J).solve(-F)
        except RuntimeError:
            return V, False, it, norm, "matriks Jacobian singular"
        if not np.all(np.isfinite(dx)):
            return V, False, it, norm, "langkah Newton tidak berhingga"
        Vm, Va = np.abs(V), np.angle(V)
        alpha = 1.0
        while True:
            Va_n, Vm_n = Va.copy(), Vm.copy()
            Va_n[pvpq] += alpha * dx[:npvpq]
            Vm_n[pq] += alpha * dx[npvpq:]
            V_n = Vm_n * np.exp(1j * Va_n)
            F_n = mismatch(V_n)
            norm_n = float(np.linalg.norm(F_n, np.inf))
            if (not damped) or norm_n < (1.0 - 1e-4 * alpha) * norm or alpha <= 1.0 / 64:
                break
            alpha *= 0.5
        V, F, norm = V_n, F_n, norm_n
        if not np.isfinite(norm) or float(np.min(np.abs(V))) < 1e-3:
            return V, False, it, norm, "tegangan runtuh"
    return V, norm <= tol, it, norm, ""


def _pattern_solve(case: PFCase, tol: float, max_iter: int, adm: tuple, v0, jac: dict) -> RawSolution:
    """`native._solve` (tipe bus tetap; langkah penuh lalu teredam; awal hangat sama) dengan Jacobian berpola tetap,
    tanpa teks log."""
    Ybus = adm[0]
    zip_on = case.qv is not None or bool(np.any(case.pz) or np.any(case.qz) or np.any(case.pi) or np.any(case.qi))
    if zip_on:
        spec, dspec = (lambda vm: _sbus_spec(case, vm)), (lambda vm: _dspec_dvm(case, vm))
    else:
        fixed_spec = _sbus_spec(case)
        spec, dspec = (lambda vm: fixed_spec), None
    pv = np.flatnonzero(case.kind == PV)
    pq = np.flatnonzero(case.kind == PQ)
    pat = _jac_pattern(jac, Ybus, pv, pq)
    V0 = np.where(case.kind == PQ, 1.0, case.vm_set) * np.exp(1j * np.radians(shift_angles(case)))
    if v0 is not None:
        v0 = np.asarray(v0, dtype=complex)
        warm = np.where(case.kind == PQ, v0, case.vm_set * np.exp(1j * np.angle(v0)))
        V0 = np.where(case.kind == REF, V0, warm)
    last = None
    for damped, iters in ((False, max_iter), (True, 2 * max_iter)):
        V, ok, it, norm, why = _pattern_newton(Ybus, spec, V0, pv, pq, tol, iters, damped, dspec, pat)
        last = (V, it, norm, why)
        if ok:
            return RawSolution(True, V, it, norm, [], admittance=adm)
    V, it, norm, why = last
    return RawSolution(False, V, it, norm, [], None, why or "tidak konvergen")


def better(a: Evaluation, b: Evaluation, threshold_mw: float) -> bool:
    """`a` lebih baik dari `b`: pelanggaran lebih kecil lebih dari `VIOL_EPS`; bila sama, tujuan lebih kecil lebih dari
    ambang (dan paling sedikit `OBJ_EPS`, penjaga derau). Ambang "loss" = `threshold_mw` (MW). Ambang "flat" relatif:
    bagian tujuan `b` yang sama dengan bagian `threshold_mw` dari rugi `b`, yaitu b.obj x threshold_mw / b.loss_mw
    (ambang periode 0,1 % rugi jam itu = perbaikan Σ(V-1)² paling sedikit 0,1 %). Keadaan tidak konvergen terburuk."""
    assert a.kind == b.kind, "membandingkan keadaan dengan tujuan berbeda"
    if not a.converged:
        return False
    if not b.converged:
        return True
    if a.viol < b.viol - VIOL_EPS:
        return True
    if a.viol > b.viol + VIOL_EPS:
        return False
    return a.obj < b.obj - max(_margin(b, threshold_mw), OBJ_EPS)


def _margin(b: Evaluation, threshold_mw: float) -> float:
    """Ambang perbaikan tujuan terhadap keadaan `b` (satuan tujuan `b`), lihat `better`."""
    if b.kind == "flat":
        return b.obj * threshold_mw / b.loss_mw if threshold_mw > 0 and b.loss_mw > 0 else 0.0
    return threshold_mw


# ------------------------------------------------------------------ kepekaan (adjoint)
def _dS_dV(Ybus, V):
    """(dS/dVa, dS/dVm) injeksi jaringan S = V conj(Ybus V) per bus, matriks jarang penuh (semua bus)."""
    Ibus = Ybus @ V
    diagV = sparse.diags(V)
    diagVnorm = sparse.diags(V / np.abs(V))
    dVm = diagV @ (Ybus @ diagVnorm).conj() + sparse.diags(Ibus).conj() @ diagVnorm
    dVa = 1j * diagV @ (sparse.diags(Ibus) - Ybus @ diagV).conj()
    return dVa.tocsc(), dVm.tocsc()


def _dS_dV_dense(Y: np.ndarray, V) -> tuple:
    """`_dS_dV` padat (pulau kecil)."""
    Ibus = Y @ V
    Vn = V / np.abs(V)
    dVm = V[:, None] * np.conj(Y * Vn[None, :])
    dVm[np.diag_indices_from(dVm)] += np.conj(Ibus) * Vn
    dVa = -1j * V[:, None] * np.conj(Y * V[None, :])
    dVa[np.diag_indices_from(dVa)] += 1j * V * np.conj(Ibus)
    return dVa, dVm


def _branch_y(r, x, g, b, tap, shift) -> tuple:
    ys = 1.0 / (r + 1j * x)
    a = tap * np.exp(1j * np.deg2rad(shift))
    ytt = ys + (g + 1j * b) / 2.0
    return ytt / (a * np.conj(a)), -ys / np.conj(a), -ys / a, ytt


def _end_grad(yf_row: tuple, V, fi: int, ti: int, end_i: int) -> tuple:
    """(S ujung, {bus: dS/dVa}, {bus: dS/dVm}) satu ujung cabang (pu). yf_row: (Y ke bus f, Y ke bus t) ujung itu."""
    yf, yt = yf_row
    I = yf * V[fi] + yt * V[ti]
    Ve = V[end_i]
    S = Ve * np.conj(I)
    da, dm = {}, {}
    for j, y in ((fi, yf), (ti, yt)):
        da[j] = da.get(j, 0.0) - 1j * Ve * np.conj(y * V[j])
        dm[j] = dm.get(j, 0.0) + Ve * np.conj(y * V[j] / abs(V[j]))
    da[end_i] = da.get(end_i, 0.0) + 1j * S
    dm[end_i] = dm.get(end_i, 0.0) + V[end_i] / abs(V[end_i]) * np.conj(I)
    return S, da, dm


class _Sens:
    """Taksiran (Δpelanggaran, Δtujuan) satu langkah tuas di titik kerja (kasus, hasil Newton konvergen).

    Metode adjoint: dengan F(x, u) = galat daya native (x = sudut bus PV/PQ dan |V| bus PQ) dan Jacobian J di titik
    kerja, langkah tuas δu memberi Δx ≈ -J⁻¹ F(x, u+δu), sehingga Δf ≈ e - λᵀ F(x, u+δu) dengan Jᵀλ = ∂f/∂x dan e
    perubahan langsung f pada x tetap. Satu faktorisasi J dan satu (atau dua: tujuan dan pelanggaran) penyelesaian
    transpos per putaran; tiap calon hanya butuh F dan e lokal (bus tuas dan tetangganya), sehingga murah pada jaringan
    besar. Pelanggaran memakai subgradien (bus dan cabang yang sedang melanggar); taksiran hanya mengurutkan calon,
    penerimaan selalu dengan Newton penuh."""

    def __init__(self, ctx: IslandCtx, case: PFCase, sol, ev: Evaluation, objective: str):
        self.ctx, self.case, self.objective = ctx, case, objective
        wc = final_case(case, sol.limited, q_at_limit(case, sol.limited)) if sol.limited else case
        self.kind = wc.kind
        adm = sol.admittance if sol.admittance is not None else build_admittance(case)
        Ybus = adm[0]
        V = self.V = sol.v
        vm = self.vm = np.abs(V)
        n, base = case.n, case.base_mva
        pv, pq = np.flatnonzero(wc.kind == PV), np.flatnonzero(wc.kind == PQ)
        pvpq = np.r_[pv, pq]
        zip_on = wc.qv is not None or bool(np.any(wc.pz) or np.any(wc.qz) or np.any(wc.pi) or np.any(wc.qi))
        dspec = _dspec_dvm(wc, vm) if zip_on else None
        self.dense = n <= DENSE_MAX
        if self.dense:  # pulau kecil: turunan padat (rumus sama, tanpa beban bangun matriks jarang)
            dVa, dVm = _dS_dV_dense(Ybus.toarray(), V)
            if dspec is not None:
                dVm_g = dVm.copy()
                dVm_g[np.diag_indices_from(dVm_g)] -= dspec
            else:
                dVm_g = dVm
            self.dVm = dVm_g
        else:
            dVa, dVm = _dS_dV(Ybus, V)
            self.dVm = dVm if dspec is None else (dVm - sparse.diags(dspec)).tocsc()  # galat = S - S_spec(|V|)
        self.mask = ctx.mask
        # gradien tujuan terhadap semua sudut dan besar tegangan
        if objective == "loss":
            gA = base * np.asarray(dVa.sum(axis=0)).ravel().real
            gM = base * (np.asarray(dVm.sum(axis=0)).ravel().real - 2.0 * case.gs * vm / base)
        else:
            gA, gM = np.zeros(n), np.where(self.mask, 2.0 * (vm - 1.0), 0.0)
        self.gM = gM
        grads = [(gA, gM)]
        self.viol_on = ev.viol > 0.0
        if self.viol_on:
            hA, hM = np.zeros(n), np.zeros(n)
            hM += np.where(self.mask & (vm < ctx.v_min), -1.0, 0.0) + np.where(self.mask & (vm > ctx.v_max), 1.0, 0.0)
            self.thermal_grad(hA, hM, ev, base)
            self.hM = hM
            grads.append((hA, hM))
        self.lam = []
        npvpq = len(pvpq)
        if self.dense:
            Jt = _dense_jacobian(Ybus.toarray(), V, pvpq, pq, dspec).T if npvpq else None
            rhs = [np.r_[gA_[pvpq], gM_[pq]] for gA_, gM_ in grads]
            try:
                sols = list(np.linalg.solve(Jt, np.column_stack(rhs)).T) if Jt is not None else None
            except np.linalg.LinAlgError:
                sols = None
            lu = sols
        else:
            J = _jacobian(Ybus, V, pvpq, pq, dspec)
            try:
                lu = splu(J.tocsc()) if len(pvpq) else None
            except RuntimeError:
                lu = None
        for g_i, (gA_, gM_) in enumerate(grads):
            lamP, lamQ = np.zeros(n), np.zeros(n)
            if lu is not None:
                lam = lu[g_i] if self.dense else lu.solve(np.r_[gA_[pvpq], gM_[pq]], trans="T")
                if np.all(np.isfinite(lam)):
                    lamP[pvpq], lamQ[pq] = lam[:npvpq], lam[npvpq:]
            self.lam.append((lamP, lamQ))
        self.ok = lu is not None or not len(pvpq)  # tanpa bus PV/PQ: tegangan tetap, hanya perubahan langsung
        self.idx = ctx.idx

    def thermal_grad(self, hA, hM, ev: Evaluation, base: float) -> None:
        ctx, case, V = self.ctx, self.case, self.V
        if not math.isfinite(ctx.thermal) or not len(ev.loading):
            return
        for k in np.flatnonzero(np.nan_to_num(ev.loading, nan=-np.inf) > ctx.thermal):
            yff, yft, ytf, ytt = _branch_y(case.r[k], case.x[k], case.g[k], case.b[k], case.tap[k], case.shift[k])
            fi, ti = int(case.f[k]), int(case.t[k])
            ends = [_end_grad((yff, yft), V, fi, ti, fi), _end_grad((ytf, ytt), V, fi, ti, ti)]
            S, da, dm = max(ends, key=lambda e: abs(e[0]))
            if abs(S) == 0.0:
                continue
            scale = base / float(ctx.isl.ratings[k]) / abs(S)
            for j, d in da.items():
                hA[j] += scale * (np.conj(S) * d).real
            for j, d in dm.items():
                hM[j] += scale * (np.conj(S) * d).real

    def _adj(self, dS: dict, e: tuple) -> tuple:
        """(Δpelanggaran, Δtujuan) dari perubahan galat per bus `dS` (indeks -> kompleks, pu) dan perubahan langsung
        e = (tujuan, pelanggaran)."""
        out = []
        for (lamP, lamQ), ei in zip(self.lam, e):
            out.append(ei - sum(lamP[i] * d.real + lamQ[i] * d.imag for i, d in dS.items()))
        dobj = out[0]
        dviol = out[1] if self.viol_on else 0.0
        return dviol, dobj

    def estimate(self, lv: Lever, cur: float, new: float) -> tuple:
        if not self.ok:
            return 0.0, 0.0
        d = new - cur
        base = self.case.base_mva
        if lv.kind == "q":
            i = self.idx[self.ctx.bus_of[lv.ident]]
            return self._adj({i: -1j * d / base}, (0.0, 0.0))
        if lv.kind == "cap":
            i = self.idx[self.ctx.cap_bus[lv.ident]]
            return self._adj({i: -1j * d * self.ctx.cap_mvar[lv.ident] / base * self.vm[i] ** 2}, (0.0, 0.0))
        if lv.kind == "vset":
            i = self.idx[lv.ident]
            if int(self.kind[i]) == PQ:
                return 0.0, 0.0  # bus PV yang tertahan batas Q: setelan tidak berpengaruh
            if self.dense:
                col = self.dVm[:, i]
                dS = {int(j): complex(col[j]) * d for j in np.flatnonzero(col)}
            else:
                lo, hi = self.dVm.indptr[i], self.dVm.indptr[i + 1]
                dS = {int(j): complex(v) * d for j, v in zip(self.dVm.indices[lo:hi], self.dVm.data[lo:hi])}
            if self.objective == "loss" or not self.mask[i]:
                e_obj = self.gM[i] * d
            else:
                e_obj = (self.vm[i] + d - 1.0) ** 2 - (self.vm[i] - 1.0) ** 2
            e_viol = self.hM[i] * d if self.viol_on else 0.0
            return self._adj(dS, (e_obj, e_viol))
        return self._tap(lv, cur, new)

    def _tap(self, lv: Lever, cur: float, new: float) -> tuple:
        """Turunan terhadap posisi tap dengan beda pusat kecil (±`TAP_H` posisi) dikali langkah: taksiran orde satu
        yang simetris. Beda hingga satu langkah penuh pada tegangan tetap memuat suku orde dua yang besar (arus
        sirkulasi), sehingga kedua arah tampak memburuk."""
        ctx, case, V = self.ctx, self.case, self.V
        k = ctx.tap_k[lv.ident]
        base = case.base_mva
        fi, ti = int(case.f[k]), int(case.t[k])
        dy = ctx.tap_dy.get((k, cur))
        if dy is None:
            _, tr = ctx.isl.branches[k]
            ys = []
            for p in (cur - TAP_H, cur + TAP_H):
                moved = dataclasses.replace(tr, tap_pos=float(p))
                _, _, r, x, g, b, tap, shift, _ = _trafo_branch(moved, ctx.bm, base, ctx.typ, TypicalLog())
                ys.append(_branch_y(r, x, g, b, tap, shift))
            dy = ctx.tap_dy[(k, cur)] = tuple((hi - lo) / (2.0 * TAP_H) for lo, hi in zip(*ys))
        dff, dft, dtf, dtt = (v * (new - cur) for v in dy)
        dSf = V[fi] * np.conj(dff * V[fi] + dft * V[ti])
        dSt = V[ti] * np.conj(dtf * V[fi] + dtt * V[ti])
        e_obj = base * float((dSf + dSt).real) if self.objective == "loss" else 0.0
        e_viol = 0.0
        if self.viol_on and math.isfinite(ctx.thermal) and ctx.isl.ratings[k]:
            yff, yft, ytf, ytt = _branch_y(case.r[k], case.x[k], case.g[k], case.b[k], case.tap[k], case.shift[k])
            sf = V[fi] * np.conj(yff * V[fi] + yft * V[ti])
            st = V[ti] * np.conj(ytf * V[fi] + ytt * V[ti])
            S = sf if abs(sf) >= abs(st) else st
            dS_end = dSf if abs(sf) >= abs(st) else dSt
            if abs(S) * base / float(ctx.isl.ratings[k]) * 100.0 > ctx.thermal and abs(S) > 0.0:
                e_viol = base / float(ctx.isl.ratings[k]) * float((np.conj(S) * dS_end).real) / abs(S)
        dS = {fi: dSf, ti: dSt} if fi != ti else {fi: dSf + dSt}
        return self._adj(dS, (e_obj, e_viol))


# ------------------------------------------------------------------ pencarian
def _moves(lv: Lever, cur: float, scale: float) -> list:
    """Posisi calon satu langkah turun dan naik. Tap/tingkat: ±1 dalam batas; kontinu: ± langkah x skala, dijepit ke
    batas (posisi awal di luar batas bergerak ke batas)."""
    if lv.kind in ("tap", "cap"):
        return [p for p in (cur - 1.0, cur + 1.0) if lv.lo <= p <= lv.hi]
    out = []
    for p in (cur - lv.step * scale, cur + lv.step * scale):
        p = float(min(max(p, lv.lo), lv.hi))
        if abs(p - cur) > 1e-12 and p not in out:
            out.append(p)
    return out


def search_island(ctx: IslandCtx, levers: list, opt: VvoOptions, threshold_mw: float = 0.0,
                  cancel: Optional[Callable[[], bool]] = None, v0=None, *, period: bool = False,
                  pre: Optional[tuple] = None, memo_gain: Optional[float] = None) -> SearchOut:
    """Pencarian bertahap satu pulau dari posisi `Lever.start` (spesifikasi §6 langkah 2-6, §13.8). Hasil tidak pernah
    lebih buruk dari "sebelum" menurut `better`. `cancel()` diperiksa sebelum setiap aliran daya; bila benar,
    `Cancelled` dilempar. Keadaan "sebelum" yang tidak konvergen dikembalikan apa adanya (tanpa pencarian).

    Tiap putaran: calon pertama adalah langkah gabungan (setiap tuas yang taksirannya membaik digeser satu langkah ke
    arah taksiran terbaiknya, bila ada lebih dari satu tuas), lalu langkah tunggal dari taksiran teratas; paling
    banyak `K_TRIES` calon (langkah gabungan dihitung satu), yang pertama lebih baik (lebih dari ambang
    `threshold_mw`) diterima. Percobaan memakai tegangan dan himpunan bus tertahan batas Q keadaan terbaik sebagai awal
    hangat. Kepekaan dihitung ulang hanya setelah ada langkah yang diterima (putaran penghalusan memakai yang sama).

    Satu jam (`period` False): keadaan akhir yang berbeda dari "sebelum" diverifikasi dengan Newton dari start datar
    (seperti aliran daya biasa, §13.9; satu aliran daya dari anggaran `MAX_PF` disisihkan untuk itu) dan hasil
    verifikasi itulah "sesudah"; bila tidak konvergen atau lebih buruk dari "sebelum", posisi "sebelum" yang dipakai.

    Periode (`period` True, Ketetapan T3-a dan T6-a): hanya calon yang taksirannya dapat dihitung dan melewati ambang
    jam itu yang dicoba; pencarian berhenti setelah `PERIOD_REJECTS` percobaan ditolak; langkah kontinu dihaluskan hanya bila pada pemanggilan ini ada langkah
    tap/tingkat yang diterima; tanpa verifikasi start datar akhir (§13.9: hasil periode tidak diterapkan), jadi
    "sesudah" = keadaan terbaik yang sudah diverifikasi Newton penuh. `memo_gain` (memo penolakan, diisi pemanggil bila
    jam sebelumnya menolak semua calon pada posisi awal yang sama): bila "sebelum" tanpa pelanggaran dan taksiran
    perbaikan terbaik putaran pertama <= `MEMO_GAIN` x `memo_gain`, tidak ada calon yang dicoba (`skipped`).

    `v0`: awal hangat penilaian "sebelum" (periode: tegangan jam sebelumnya); bila gagal, diulang dari start datar.
    `pre`: (Evaluation, kasus, hasil Newton) "sebelum" yang sudah dinilai (periode: keadaan jam biasa), tanpa aliran
    daya tambahan."""
    objective = opt.objective
    start = {lv.key: float(lv.start) for lv in levers}
    pos = dict(start)
    n_pf = 0

    def check_cancel():
        if cancel is not None and cancel():
            raise Cancelled()

    if pre is not None:
        before, case, sol = pre
    else:
        check_cancel()
        before, case, sol = evaluate(ctx, levers, pos, objective, v0=v0)
        n_pf += 1
        if v0 is not None and not before.converged:
            check_cancel()
            before, case, sol = evaluate(ctx, levers, pos, objective)
            n_pf += 1
    best, best_case, best_sol = before, case, sol
    capped = False
    budget = MAX_PF if period else MAX_PF - 1  # satu jam: satu aliran daya untuk verifikasi start datar (§13.9)
    cont = any(lv.kind in ("vset", "q") for lv in levers)
    kind = {lv.key: lv.kind for lv in levers}
    scale, refined, discrete = 1.0, 0, False
    sens = None
    gain0, tried, skipped, first = 0.0, 0, False, True
    rejects = 0
    while levers and best.converged:
        if sens is None:
            sens = _Sens(ctx, best_case, best_sol, best, objective)
        if period and not sens.ok:
            break
        cands, gain = _candidates(sens, levers, pos, best, scale, _margin(best, threshold_mw))
        if first:
            gain0, first = gain, False
            if period and memo_gain is not None and best.viol <= VIOL_EPS and gain <= MEMO_GAIN * memo_gain:
                skipped = True
                break
        accepted = capped_rej = False
        for change in cands[:K_TRIES]:
            if n_pf >= budget:
                capped = True
                break
            if period and rejects >= PERIOD_REJECTS:
                capped_rej = True
                break
            check_cancel()
            trial = {**pos, **change}
            ev, c2, s2 = evaluate(ctx, levers, trial, objective, v0=best.v, limited0=best_sol.limited)
            n_pf += 1
            tried += 1
            if better(ev, best, threshold_mw):
                pos, best, best_case, best_sol, accepted = trial, ev, c2, s2, True
                discrete = discrete or any(kind[k] in ("tap", "cap") for k in change)
                break
            rejects += 1
        if capped or capped_rej:
            break
        if accepted:
            sens = None
        elif cont and refined < REFINE and (discrete or not period):
            refined += 1
            scale *= 0.5
        else:
            break
    if period:
        return SearchOut(pos, before, best, n_pf, capped, gain0, tried, skipped)
    if pos != start:
        check_cancel()
        cold, _, _ = evaluate(ctx, levers, pos, objective)
        n_pf += 1
        if better(before, cold, 0.0) or not cold.converged:
            pos, cold = start, before
        best = cold
    return SearchOut(pos, before, best, n_pf, capped, gain0, tried)


def _candidates(sens: "_Sens", levers: list, pos: dict, best: Evaluation, scale: float, margin: float) -> tuple:
    """(calon, perbaikan) satu putaran. Calon sebagai perubahan {kunci: posisi}: langkah gabungan dulu (bila lebih dari
    satu tuas punya langkah yang menjanjikan; tiap tuas ke arah taksiran terbaiknya), lalu paruhan teratas langkah
    gabungan (`COMPOUND_HALVES`, ukuran paling sedikit 2), lalu langkah tunggal urut taksiran terbaik. Perbaikan =
    -Δtujuan taksiran terbesar dari langkah gabungan penuh (jumlah taksiran per tuas) dan langkah tunggal terbaik (0 bila
    tidak ada calon yang menjanjikan); dipakai memo penolakan periode."""
    singles = []
    per_lever: dict = {}
    for lv in levers:
        cur = pos[lv.key]
        for new in _moves(lv, cur, scale):
            dviol, dobj = sens.estimate(lv, cur, new)
            if sens.ok and not _promising(best, dviol, dobj, margin):
                continue
            rank = (dviol if best.viol > 0.0 else 0.0, dobj)
            singles.append((rank, lv.key, new))
            if sens.ok and (lv.key not in per_lever or rank < per_lever[lv.key][0]):
                per_lever[lv.key] = (rank, new)
    singles.sort(key=lambda c: c[0])
    gain = max(0.0, -min((c[0][1] for c in singles), default=0.0),
               -sum(r[1] for r, _ in per_lever.values())) if sens.ok else 0.0
    out = [{key: new for key, (_, new) in per_lever.items()}] if len(per_lever) > 1 else []
    if COMPOUND_HALVES and len(per_lever) > 3:
        ranked = sorted(per_lever.items(), key=lambda kv: kv[1][0])
        size = len(ranked) // 2
        for _ in range(COMPOUND_HALVES):
            if size < 2:
                break
            out.append({key: new for key, (_, new) in ranked[:size]})
            size //= 2
    return out + [{key: new} for _, key, new in singles], gain


def _promising(best: Evaluation, dviol: float, dobj: float, margin: float) -> bool:
    """Calon layak dicoba menurut taksiran orde satu: mengurangi pelanggaran, atau (pelanggaran tidak naik) mengurangi
    tujuan lebih dari ambang `margin`. Pada fungsi cembung perubahan nyata >= taksiran orde satu, jadi calon yang
    taksirannya tidak melewati ambang juga tidak akan diterima `better`."""
    if best.viol > 0.0:
        if dviol < -1e-12:
            return True
        return dviol <= 1e-12 and dobj < -margin
    return dobj < -margin


# ------------------------------------------------------------------ studi satu jam
@dataclass
class VvoLeverResult:
    """Satu tuas pada hasil: posisi "sebelum" dan "sesudah", batas, pembangkit yang ditulis (vset/q), dan `p_mw` P
    pembangkit jam itu (hanya tuas q, untuk menulis faktor daya)."""

    key: str
    kind: str
    ident: str
    name: str
    before: float
    after: float
    lo: float
    hi: float
    gens: tuple = ()
    p_mw: Optional[float] = None


@dataclass
class VvoBus:
    id: str
    name: str
    v_before: float
    v_after: float


@dataclass
class VvoResult:
    """Hasil studi VVO. `status`: "ok", "check" (pelanggaran tersisa, VVO03), atau "failed" (tidak ada pulau yang
    dapat dihitung). Rugi (MW), tujuan, dan pelanggaran dijumlah atas pulau yang dihitung; "sesudah" = aliran daya
    native start datar pada posisi akhir (§13.9). `levers`: semua tuas (juga yang tidak berubah); `buses`: semua bus
    model pulau yang dihitung. `held`: kunci "trafo:<id>"/"cap:<id>" -> posisi "sebelum" perangkat berkendali yang
    bukan tuas (kelompoknya dimatikan, §13.6), untuk "Terapkan VVO". `options`: asdict(VvoOptions). `period`: hasil
    periode (`vvo_period.VvoPeriod`; lingkup "period", dengan `levers` dan `buses` kosong)."""

    status: str
    scope: str
    objective: str
    year: int
    label: str
    loss_before: float = 0.0
    loss_after: float = 0.0
    obj_before: float = 0.0
    obj_after: float = 0.0
    viol_before: float = 0.0
    viol_after: float = 0.0
    levers: list = field(default_factory=list)
    buses: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    assumptions: list = field(default_factory=list)
    model_hash: str = ""
    options: dict = field(default_factory=dict)
    elapsed_s: float = 0.0
    n_pf: int = 0
    period: Optional[object] = None  # vvo_period.VvoPeriod (lingkup "period")
    held: dict = field(default_factory=dict)


@dataclass
class _Before:
    """"Sebelum" satu pulau: pulau (Q mode Q akhir pada `GenSlot.q` untuk kondisi level), kasus dasar dengan tap dan
    tingkat tercatat, P jam itu per pembangkit, Q injeksi per pembangkit yang termuat di `base.qd`, dan posisi
    OLTC/shunt berkendali hasil kendali otomatis ("trafo:<id>"/"cap:<id>")."""

    isl: IslandPlan
    base: PFCase
    p_gen: np.ndarray
    q0: dict
    pos: dict


def _issue(rule: str, msg: str, det: str, kind: str = "bus", ident: str = "") -> Issue:
    return Issue(RULES[rule][0], rule, msg, det, kind, ident)


def vvo_is_current(res: Optional[VvoResult], net: Network, year: int, opt: VvoOptions) -> bool:
    """Hasil masih berlaku untuk model, tahun varian, dan opsi itu (termasuk opsi aliran daya `opt.pf`)."""
    if res is None:
        return False
    return res.year == year and res.options == asdict(opt) and res.model_hash == model_hash(net)


def _ctrl_pos(isl: IslandPlan, state) -> dict:
    """Posisi OLTC dan shunt berkendali pulau pada keadaan kendali `state` (None = tercatat)."""
    taps = state.taps if state is not None else {}
    steps = state.steps if state is not None else {}
    out = {f"trafo:{c.trafo.id}": float(taps.get(c.k, recorded_tap(c.trafo))) for c in isl.controls.taps}
    out.update({f"cap:{c.cap.id}": float(steps.get(c.cap.id, cap_steps(c.cap)[1])) for c in isl.controls.shunts})
    return out


def _profile_before(net: Network, year: int, opt: VvoOptions, cancel) -> tuple:
    """(rencana, model hitung, label, temuan persiapan, {indeks pulau: _Before atau None bila tidak konvergen}) untuk
    jam profil: jam deret waktu biasa (`prepare_period` satu jam dan `_solve_hour` yang sama dengan `run_time_series`),
    sehingga P, BESS, pembatasan, Q mode Q, dan posisi kendali jam itu sama persis."""
    h = peak_hour(net, year) if opt.hour is None else int(opt.hour)
    if not 0 <= h < HOURS:
        raise ValueError(f"Jam {h} di luar 0 sampai {HOURS - 1}.")
    per = prepare_period(net, year, TimeSeriesOptions(start=h, hours=1, pf=opt.pf))
    label = f"{hour_label(year, h)} (jam ke-{fm(h)}{', beban puncak' if opt.hour is None else ''})"
    pf, f = per.pf, per.P[0]
    out: dict = {}
    for pr in per.preps:
        if cancel is not None and cancel():
            raise Cancelled()
        got = _solve_hour(pr, f, 0, pf.tolerance, pf.max_iter, bool(pf.enforce_q_limits), per.res, per.cnet,
                          per.plan, cancel)
        if got is None:
            out[pr.isl.index] = None
            continue
        pb, qv, cut, state = hour_inputs(pr)
        case, p, _ld, q = hour_case(pr, f, pb, qv, cut)
        q0 = {s.id: 0.0 if q is None else float(q[k]) for k, s in enumerate(pr.isl.gens)}
        out[pr.isl.index] = _Before(pr.isl, case, p, q0, _ctrl_pos(pr.isl, state))
    return per.plan, per.cnet, label, list(per.issues), out


def _level_before(net: Network, year: int, opt: VvoOptions, cancel) -> tuple:
    """Seperti `_profile_before` untuk "Level tetap": aliran daya native dengan opsi pengguna (kendali OLTC/shunt
    native, Q(V) seperti `manager.run_power_flow`)."""
    plan = build_plan(net, year, opt.pf, run_controls=_run_controls("native"))
    cnet = plan.topo.net if plan.topo is not None else net
    label = f"{LEVEL_LABEL} {fm(opt.pf.level * 100, 0)} %"
    out: dict = {}
    eng = NativeEngine()
    for isl in plan.islands if not plan.blocked else []:
        if isl.status != "ready":
            continue
        if cancel is not None and cancel():
            raise Cancelled()
        items = qv_slots(isl)
        if items:
            isl, sol = _solve_qv_island(eng, isl, cnet, plan, items, True)
        else:
            sol = _solve_island(eng, isl, cnet, plan, True)
        if not sol.converged:
            out[isl.index] = None
            continue
        out[isl.index] = _Before(isl, isl.case, np.array([float(s.p) for s in isl.gens]),
                                 {s.id: float(s.q) for s in isl.gens}, _ctrl_pos(isl, sol.state))
    return plan, cnet, label, list(plan.issues), out


def _check_options(opt: VvoOptions) -> None:
    for name, value, allowed in (("tujuan", opt.objective, OBJECTIVES), ("lingkup", opt.scope, SCOPES),
                                 ("kondisi", opt.cond, CONDS)):
        if value not in allowed:
            raise ValueError(f"{name} VVO tidak dikenal: {value!r}")


def _assumptions(opt: VvoOptions, label: str) -> list:
    v_min, v_max, thermal = study_limits(opt)
    th = "tanpa batas" if not math.isfinite(thermal) else f"{fm(thermal, 0)} % rating"
    if opt.cond == "profile":
        cond = (f"VVO satu jam: {PROFILE_LABEL} {label}. Beban, P pembangkit, BESS, dan pembatasan PLTS/PLTB sama "
                "dengan deret waktu jam itu.")
    else:
        cond = (f"VVO satu keadaan: {LEVEL_LABEL}, beban × level {fm(opt.pf.level, 2)}. P pembangkit sama dengan "
                "aliran daya.")
    groups = [name for on, name in ((opt.taps, "tap OLTC"), (opt.caps, "tingkat kapasitor/reaktor"),
                                    (opt.gen_v, "tegangan pembangkit"), (opt.grid_v, "tegangan jaringan luar"),
                                    (opt.inv_q, f"Q PLTS/PLTB (faktor daya paling kecil {fm(opt.pf_min, 2)})")) if on]
    return [
        cond,
        f"Tujuan: {OBJ_TEXT[opt.objective]}. Pelanggaran didahulukan: batas tegangan semua bus {fm(v_min, 3)}–"
        f"{fm(v_max, 3)} pu; batas pembebanan cabang {th} (daya semu); cabang tanpa rating tidak dibatasi.",
        "Tuas: " + (", ".join(groups) if groups else "tidak ada (semua kelompok dimatikan)") + ". Hanya OLTC dan "
        "kapasitor yang berkendali di aliran daya yang diatur; perangkat berkendali dalam kelompok yang dimatikan "
        "ditahan pada posisi \"sebelum\".",
        ("\"Sebelum\" = jam deret waktu biasa itu (aliran daya native, posisi kendali otomatis OLTC/shunt deret "
         "waktu jam itu). " if opt.cond == "profile" else
         "\"Sebelum\" = aliran daya native pada kondisi ini dengan posisi tersimpan dan kendali otomatis OLTC/shunt "
         "menyala. ")
        + "Pencarian mulai dari posisi hasil kendali itu, dengan kendali otomatis mati.",
        "VVO06: beban ZIP dan BESS dihitung seperti "
        + ("deret waktu" if opt.cond == "profile" else "aliran daya")
        + "; P pembangkit dan pembatasan PLTS/PLTB ditahan dan tidak dihitung ulang terhadap tegangan hasil VVO; "
        "PLTS/PLTB bermode Q(V) ditahan pada Q hasil \"sebelum\".",
        "Keadaan akhir diverifikasi dengan aliran daya native dari start datar; hasilnya optimum lokal, tidak "
        "pernah lebih buruk dari \"sebelum\".",
    ]


def run_vvo(net: Network, year: int, opt: Optional[VvoOptions] = None, cancel: Optional[Callable[[], bool]] = None,
            progress: Optional[Callable[[int, int], None]] = None) -> Optional[VvoResult]:
    """Studi VVO pada tahun varian `year`. Model tidak diubah. Lingkup "hour": satu jam (profil) atau satu keadaan
    (level). Lingkup "period": `vvo_period.run_vvo_period` (progress per jam). `cancel()` diperiksa sebelum setiap
    pulau dan setiap aliran daya pencarian; bila True hasilnya None. `progress(selesai, jumlah)` per pulau. Opsi tidak
    dikenal: ValueError."""
    t0 = time.perf_counter()
    opt = opt or VvoOptions()
    _check_options(opt)
    if opt.scope == "period":
        from .vvo_period import run_vvo_period  # impor lokal: vvo_period mengimpor modul ini

        return run_vvo_period(net, year, opt, cancel, progress)
    if cancel is not None and cancel():
        return None
    try:
        return _run_hour(net, year, opt, cancel, progress, t0)
    except Cancelled:
        return None


def _run_hour(net: Network, year: int, opt: VvoOptions, cancel, progress, t0: float) -> VvoResult:
    get = _profile_before if opt.cond == "profile" else _level_before
    plan, cnet, label, pre_issues, befores = get(net, year, opt, cancel)
    res = VvoResult("failed", opt.scope, opt.objective, year, label, model_hash=model_hash(net), options=asdict(opt),
                    assumptions=_assumptions(opt, label))
    issues: list = []
    topo = plan.topo
    members = topo.members if topo is not None else {}
    stars = topo.stars if topo is not None else set()
    name_of = {b.id: b.nm for b in net.buses}
    v_min, v_max, thermal = study_limits(opt)

    def names(isl: IslandPlan) -> str:
        return _listed([code(i) for i in model_buses(isl.bus_ids, topo)])

    for isl in plan.islands:
        if isl.status in ("ready", "empty"):
            continue
        why = {"no_slack": "tanpa bus slack", "no_generation": "tanpa pembangkit"}.get(isl.status, "tidak siap hitung")
        issues.append(_issue("VVO02", f"{RULES['VVO02'][1]}: pulau {code(isl.bus_ids[0])}",
                             f"Pulau {names(isl)} {why}, sehingga tidak dioptimalkan; pulau lain tetap dioptimalkan.",
                             "bus", isl.bus_ids[0]))
    ready = [isl for isl in plan.islands if isl.status == "ready"] if not plan.blocked else []
    done = 0
    bad_bus: list = []
    bad_branch: list = []
    for n, isl0 in enumerate(ready):
        if cancel is not None and cancel():
            raise Cancelled()
        bf = befores.get(isl0.index)
        sb = isl0.slack or isl0.bus_ids[0]
        if bf is not None:
            isl = bf.isl
            ctx = island_ctx(isl, cnet, plan, opt, base=bf.base, q0=bf.q0, before=bf.pos)
            start = {**bf.pos, **{f"gen:{g}:q": q for g, q in bf.q0.items()}}
            levers, lv_issues = island_levers(isl, opt, bf.p_gen, start)
            out = search_island(ctx, levers, opt, 0.0, cancel)
            res.n_pf += out.n_pf
        if bf is None or not out.before.converged:
            issues.append(_issue(
                "VVO04", f"{RULES['VVO04'][1]}: pulau {code(sb)}",
                f"Aliran daya pulau {names(isl0)} pada kondisi ini tidak konvergen, sehingga pulau itu tidak "
                "dioptimalkan. Periksa aliran daya pulau itu lebih dulu.", "bus", sb))
            if progress is not None:
                progress(n + 1, len(ready))
            continue
        done += 1
        issues += lv_issues
        if out.capped:
            issues.append(_issue(
                "VVO05", f"{RULES['VVO05'][1]}: pulau {code(sb)}",
                f"Pencarian di pulau {names(isl)} berhenti pada batas {fm(MAX_PF)} aliran daya. Hasilnya tetap "
                "terverifikasi dan tidak lebih buruk dari \"sebelum\", tetapi mungkin belum optimum lokal.",
                "bus", sb))
        b, a = out.before, out.after
        res.loss_before += b.loss_mw
        res.loss_after += a.loss_mw
        res.obj_before += b.obj
        res.obj_after += a.obj
        res.viol_before += b.viol
        res.viol_after += a.viol
        p_of = {s.id: float(p) for s, p in zip(isl.gens, bf.p_gen)}
        for lv in levers:
            res.levers.append(VvoLeverResult(lv.key, lv.kind, lv.ident, lv.name, float(lv.start),
                                             float(out.pos[lv.key]), float(lv.lo), float(lv.hi), tuple(lv.gens),
                                             p_of[lv.ident] if lv.kind == "q" else None))
        keys = {lv.key for lv in levers}
        res.held.update({k: v for k, v in bf.pos.items() if k not in keys})
        vb, va = np.abs(b.v), np.abs(a.v)
        for i, bid in enumerate(bf.base.bus_ids):
            if bid in stars:
                continue
            for m in members.get(bid, (bid,)):
                res.buses.append(VvoBus(m, name_of.get(m, m), float(vb[i]), float(va[i])))
            if a.viol > 0.0 and not (v_min <= va[i] <= v_max):
                bad_bus += members.get(bid, [bid])
        if a.viol > 0.0 and math.isfinite(thermal):
            for k in np.flatnonzero(np.nan_to_num(a.loading, nan=-np.inf) > thermal):
                kind, e = isl.branches[k]
                bad_branch.append((kind, e))
        if progress is not None:
            progress(n + 1, len(ready))

    if done and not res.levers:
        issues.append(_issue(
            "VVO01", RULES["VVO01"][1],
            "Tidak ada tuas yang dapat diatur: tidak ada OLTC atau kapasitor berkendali, pembangkit pengatur tegangan, "
            "atau PLTS/PLTB dengan ruang Q, atau kelompok tuasnya dimatikan. Posisi tidak berubah.", "bus",
            ready[0].slack or ready[0].bus_ids[0]))
    if res.viol_after > 0.0:
        parts = []
        if bad_bus:
            parts.append(f"tegangan di luar {fm(v_min, 3)}–{fm(v_max, 3)} pu pada {fm(len(bad_bus))} bus: "
                         f"{_listed([code(x) for x in bad_bus])}")
        if bad_branch:
            parts.append(f"pembebanan di atas {fm(thermal, 0)} % pada {fm(len(bad_branch))} cabang: "
                         f"{_listed([_branch_label(k, e) for k, e in bad_branch])}")
        first = ("bus", bad_bus[0]) if bad_bus else (
            (bad_branch[0][0], bad_branch[0][1].id) if bad_branch else ("bus", ""))
        issues.append(_issue(
            "VVO03", RULES["VVO03"][1],
            "Sesudah VVO masih ada " + "; ".join(parts) + ". Tuas yang ada tidak cukup untuk menghapus pelanggaran; "
            "hasil tetap tidak lebih buruk dari \"sebelum\".", *first))
    if not done:
        res.status = "failed"
    else:
        res.status = "check" if res.viol_after > 0.0 else "ok"
    res.issues = _sorted_issues(issues + pre_issues)
    res.elapsed_s = time.perf_counter() - t0
    return res

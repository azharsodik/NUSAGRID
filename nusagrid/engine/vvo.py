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
"""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from ..core.model import cap_steps, num
from ..core.validate import Issue
from ..fmt import code, fm
from .admittance import branch_flows, build_admittance
from .convert import IslandPlan, Plan, _trafo_branch, recorded_tap
from .gen_q import Q_TYPES, Cancelled, pf_q
from .native import Q_MAX_ROUNDS, _dspec_dvm, _jacobian, _solve, _switch_q, final_case, q_at_limit, solve_newton
from .native_ctrl import _state_case
from .postprocess import branch_loading
from .schema import PQ, PV, REF, PFCase, PowerFlowOptions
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
def island_levers(isl: IslandPlan, opt: VvoOptions, p_gen: np.ndarray, start: dict) -> tuple:
    """([Lever], [Issue]) pulau. `p_gen`: P jam itu per pembangkit (sejajar `isl.gens`, MW); `start`: kunci -> posisi
    "sebelum" (kunci yang tidak ada: tap/tingkat tercatat, setelan tegangan kasus pulau, Q mode "pf" pada P jam itu atau
    nol). Kelompok yang dimatikan tidak menghasilkan tuas. VVO07 (info, hanya satu jam): PLTS/PLTB tanpa P jam itu."""
    v_min, v_max, _ = study_limits(opt)
    levers: list = []
    issues: list = []
    if opt.taps:
        for c in isl.controls.taps:
            t, key = c.trafo, f"trafo:{c.trafo.id}"
            levers.append(Lever(key, "tap", t.id, t.nm or t.id, float(t.tap_min), float(t.tap_max), 1.0,
                                float(start.get(key, recorded_tap(t)))))
    if opt.caps:
        for c in isl.controls.shunts:
            key = f"cap:{c.cap.id}"
            levers.append(Lever(key, "cap", c.cap.id, c.cap.nm or c.cap.id, 0.0, float(c.steps), 1.0,
                                float(start.get(key, cap_steps(c.cap)[1]))))
    idx = {b: i for i, b in enumerate(isl.bus_ids)}
    if opt.gen_v or opt.grid_v:
        for b in isl.bus_ids:
            regs = [s for s in isl.gens if s.bus == b and s.regulating]
            if isl.kinds.get(b) not in (REF, PV) or not regs:
                continue
            if not (opt.grid_v if any(s.tp in GRID_TYPES for s in regs) else opt.gen_v):
                continue
            key = f"bus:{b}:v"
            v0 = float(isl.case.vm_set[idx[b]]) if isl.case is not None else float(regs[0].vset)
            levers.append(Lever(key, "vset", b, code(b), v_min, v_max, V_STEP, float(start.get(key, v0)),
                                tuple(s.id for s in regs)))
    if opt.inv_q:
        tan = math.tan(math.acos(min(max(float(opt.pf_min), 0.0), 1.0)))
        for k, s in enumerate(isl.gens):
            if s.tp not in Q_TYPES or s.regulating or isl.kinds.get(s.bus) != PQ or s.qmode not in (None, "pf"):
                continue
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
            key = f"gen:{s.id}:q"
            q0 = pf_q(p, s.pf_g) if s.qmode == "pf" else 0.0
            levers.append(Lever(key, "q", s.id, s.name, -lim, lim, Q_FRAC * lim, float(start.get(key, q0)), (s.id,)))
    return levers, issues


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
    if not (ctx.enforce_q and limited0):
        return solve_newton(case, ctx.tol, ctx.max_iter, adm, v0=v0, enforce_q=ctx.enforce_q)
    limited = {i: side for i, side in limited0.items() if int(case.kind[i]) == PV}
    sol = _solve(final_case(case, limited, q_at_limit(case, limited)), ctx.tol, ctx.max_iter, adm, v0)
    rounds = 0
    while sol.converged:
        new = _switch_q(case, sol.v, adm, limited)
        if new == limited or rounds == Q_MAX_ROUNDS:
            break
        rounds += 1
        limited = new
        sol = _solve(final_case(case, limited, q_at_limit(case, limited)), ctx.tol, ctx.max_iter, adm, sol.v)
    if not sol.converged:
        return solve_newton(case, ctx.tol, ctx.max_iter, adm, v0=v0, enforce_q=True)
    sol.limited = limited
    return sol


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
        J = _jacobian(Ybus, V, pvpq, pq, dspec)
        try:
            lu = splu(J.tocsc()) if len(pvpq) else None
        except RuntimeError:
            lu = None
        npvpq = len(pvpq)
        for gA_, gM_ in grads:
            lamP, lamQ = np.zeros(n), np.zeros(n)
            if lu is not None:
                lam = lu.solve(np.r_[gA_[pvpq], gM_[pq]], trans="T")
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
                  cancel: Optional[Callable[[], bool]] = None) -> SearchOut:
    """Pencarian bertahap satu pulau dari posisi `Lever.start` (spesifikasi §6 langkah 2-6, §13.8). Hasil tidak pernah
    lebih buruk dari "sebelum" menurut `better`. `cancel()` diperiksa sebelum setiap aliran daya; bila benar,
    `Cancelled` dilempar. Keadaan "sebelum" yang tidak konvergen dikembalikan apa adanya (tanpa pencarian).

    Tiap putaran: calon pertama adalah langkah gabungan (setiap tuas yang taksirannya membaik digeser satu langkah ke
    arah taksiran terbaiknya, bila ada lebih dari satu tuas), lalu langkah tunggal dari taksiran teratas; paling
    banyak `K_TRIES` calon (langkah gabungan dihitung satu), yang pertama lebih baik diterima. Percobaan memakai
    tegangan dan himpunan bus tertahan batas Q keadaan terbaik sebagai awal hangat. Kepekaan dihitung ulang hanya
    setelah ada langkah yang diterima (putaran penghalusan memakai yang sama). Keadaan akhir yang berbeda dari
    "sebelum" diverifikasi dengan Newton dari start datar (seperti aliran daya biasa; satu aliran daya dari anggaran
    `MAX_PF` disisihkan untuk itu bila batas Q berlaku); bila hasil verifikasi lebih buruk dari "sebelum", posisi
    "sebelum" yang dipakai."""
    objective = opt.objective
    start = {lv.key: float(lv.start) for lv in levers}
    pos = dict(start)
    n_pf = 0

    def check_cancel():
        if cancel is not None and cancel():
            raise Cancelled()

    check_cancel()
    before, case, sol = evaluate(ctx, levers, pos, objective)
    n_pf += 1
    best, best_case, best_sol = before, case, sol
    capped = False
    budget = MAX_PF - (1 if ctx.enforce_q else 0)
    cont = any(lv.kind in ("vset", "q") for lv in levers)
    scale, refined = 1.0, 0
    sens = None
    while levers and best.converged:
        if sens is None:
            sens = _Sens(ctx, best_case, best_sol, best, objective)
        cands = _candidates(sens, levers, pos, best, scale, _margin(best, threshold_mw))
        accepted = False
        for change in cands[:K_TRIES]:
            if n_pf >= budget:
                capped = True
                break
            check_cancel()
            trial = {**pos, **change}
            ev, c2, s2 = evaluate(ctx, levers, trial, objective, v0=best.v, limited0=best_sol.limited)
            n_pf += 1
            if better(ev, best, threshold_mw):
                pos, best, best_case, best_sol, accepted = trial, ev, c2, s2, True
                break
        if capped:
            break
        if accepted:
            sens = None
        elif cont and refined < REFINE:
            refined += 1
            scale *= 0.5
        else:
            break
    if pos != start and ctx.enforce_q:
        check_cancel()
        cold, _, _ = evaluate(ctx, levers, pos, objective)
        n_pf += 1
        if better(before, cold, 0.0) or not cold.converged:
            pos, cold = start, before
        best = cold
    return SearchOut(pos, before, best, n_pf, capped)


def _candidates(sens: "_Sens", levers: list, pos: dict, best: Evaluation, scale: float, margin: float) -> list:
    """Calon satu putaran sebagai perubahan {kunci: posisi}: langkah gabungan dulu (bila lebih dari satu tuas punya
    langkah yang menjanjikan; tiap tuas ke arah taksiran terbaiknya), lalu paruhan teratas langkah gabungan
    (`COMPOUND_HALVES`, ukuran paling sedikit 2), lalu langkah tunggal urut taksiran terbaik."""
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
    out = [{key: new for key, (_, new) in per_lever.items()}] if len(per_lever) > 1 else []
    if COMPOUND_HALVES and len(per_lever) > 3:
        ranked = sorted(per_lever.items(), key=lambda kv: kv[1][0])
        size = len(ranked) // 2
        for _ in range(COMPOUND_HALVES):
            if size < 2:
                break
            out.append({key: new for key, (_, new) in ranked[:size]})
            size //= 2
    return out + [{key: new} for _, key, new in singles]


def _promising(best: Evaluation, dviol: float, dobj: float, margin: float) -> bool:
    """Calon layak dicoba menurut taksiran orde satu: mengurangi pelanggaran, atau (pelanggaran tidak naik) mengurangi
    tujuan lebih dari ambang `margin`. Pada fungsi cembung perubahan nyata >= taksiran orde satu, jadi calon yang
    taksirannya tidak melewati ambang juga tidak akan diterima `better`."""
    if best.viol > 0.0:
        if dviol < -1e-12:
            return True
        return dviol <= 1e-12 and dobj < -margin
    return dobj < -margin

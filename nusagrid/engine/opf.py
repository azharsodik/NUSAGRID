"""Aliran daya optimal (OPF) ekonomi satu jam: dispatch pembangkit termurah yang memenuhi batas tegangan, termal, P,
dan Q.

Kondisi jam dibangun seperti aliran daya (`convert.build_plan`, level dan ketersediaan dari `OpfOptions.pf`) dengan
kendali tap/shunt mati: tap OLTC dan langkah shunt ditahan pada nilai tersimpan model (spec §12.4). Setiap pulau siap
hitung dibangun sebagai jaringan pandapower per elemen (`pp_pf._build`). Pembangkit buatannya (ext_grid per bus slack,
gen gabungan per bus PV, sgen) diganti satu elemen berkendali per `GenSlot` (§12.1):

* bus slack: pembangkit dengan kapasitas terbesar menjadi ext_grid, pembangkit lain di bus itu menjadi gen dengan
  setpoint yang sama; P, Q, dan V dioptimalkan;
* bus PV: gen dengan batas Q `GenSlot.qmin/qmax`; P, Q, dan V dioptimalkan;
* bus PQ: sgen dengan Q tetap (`GenSlot.q`, sama dengan aliran daya); hanya P yang dioptimalkan.

Batas P = [pmin, `GenSlot.avail`] (§12.2); BESS ditahan 0 MW (OPF05). Biaya polinomial `gen_cost` (nilai kosong =
tipikal per jenis, OPF03). Beban ZIP dihitung sebagai daya konstan (OPF06). Cabang tanpa rating tidak dibatasi (OPF04).

Pemecah: `pandapower.runopp` (AC, batas aliran berupa daya semu seperti pembebanan NUSAGRID) dengan inisialisasi
berurutan "pf", "flat", lalu "dc" (§12.5; "dc" = sudut dari DC-OPF), atau `pandapower.rundcopp` (DC). LMP dibaca
dari `res_bus.lam_p`; pengali kendala dari matriks ppc hasil pemecah.

pandapower diimpor di dalam fungsi. Modul ini tanpa Qt.
"""
from __future__ import annotations

import dataclasses
import math
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

import numpy as np

from ..core.constants import SEVERITY_RANK
from ..core.model import Network, load_zip, num
from ..core.validate import Issue
from ..fmt import code, fm
from . import pp_net, pp_pf
from .convert import IslandPlan, Plan, build_plan, model_buses
from .postprocess import model_hash
from .schema import PV, REF, PowerFlowOptions
from .typical import COST_TYPICAL, GRID_TYPES, TypicalLog, Typicals, gen_cost

# Kode temuan OPF: kode -> (tingkat, arti singkat).
RULES = {
    "OPF01": ("alarm", "OPF tidak layak"),
    "OPF02": ("caution", "Pulau dilewati"),
    "OPF03": ("caution", "Biaya tipikal dipakai"),
    "OPF04": ("info", "Batas tipikal atau cabang tanpa rating"),
    "OPF05": ("info", "BESS diabaikan"),
    "OPF06": ("info", "Beban ZIP dihitung sebagai daya konstan"),
    "OPF07": ("caution", "Verifikasi aliran daya gagal"),
    "OPF08": ("alarm", "OPF tidak konvergen"),
    "OPF09": ("alarm", "Biaya tidak cembung"),
}

MODES = ("ac", "dc")
CONDS = ("level", "profile")
INITS = ("pf", "flat", "dc")  # urutan inisialisasi pemecah AC (§12.5)
AT_TOL = 1e-4  # MW, Mvar, atau pu: nilai sejauh ini dari batasnya dianggap di batas
THERMAL_TOL = 0.01  # poin persen
LIST_MAX = 10  # id yang disebut paling banyak pada rincian temuan
NO_COST_TYPES = ("solar", "wind")  # pmin tidak berlaku: dapat dikurangi sampai 0 (§2.6)
MODE_TEXT = {"ac": "AC-OPF", "dc": "DC-OPF"}
LEVEL_LABEL = "Level tetap"
AUX_X_OHM = 1e-3  # reaktansi saluran bantu pulau tanpa cabang (ohm)


@dataclass
class OpfOptions:
    """Opsi studi OPF. `mode`: "ac" atau "dc". `cond`: "level" (beban x level `pf.level`, ketersediaan seperti aliran
    daya) atau "profile" (jam `hour` dari profil; Task 4). Batas None = `pf.limits` (tegangan 0,95/1,05 pu, termal
    `load_alarm` 100 %). `pf` selalu dipakai dengan kendali tap/shunt mati (§12.4)."""

    mode: str = "ac"
    cond: str = "level"
    hour: Optional[int] = None
    v_min: Optional[float] = None
    v_max: Optional[float] = None
    thermal: Optional[float] = None
    pf: PowerFlowOptions = field(default_factory=PowerFlowOptions)


@dataclass
class OpfGen:
    """Pembangkit hasil OPF. `cost`: biaya/jam pada P; `mc`: biaya marginal c1 + 2 c2 P (per MWh); `at`: batas yang
    ditempel ("pmin", "pmax", "qmin", "qmax"); `typical`: ada field biaya yang diisi nilai tipikal."""

    id: str
    bus: str
    tp: str
    p: float
    q: float
    cost: float
    mc: float
    at: tuple
    typical: bool


@dataclass
class OpfBus:
    id: str
    vm: float
    va: float
    lmp: float  # biaya/MWh


@dataclass
class OpfBranch:
    kind: str  # line | trafo
    id: str
    loading: Optional[float]  # persen rating (daya semu; DC: daya aktif); None = tanpa rating


@dataclass
class OpfBinding:
    """Kendala yang mengikat. `kind`: "bus", "line", "trafo", atau "gen". `mu`: pengali (biaya bayangan) dari pemecah:
    per pu tegangan, per MVA pembebanan, atau per MW/Mvar."""

    kind: str
    id: str
    what: str  # vmax | vmin | thermal | pmin | pmax | qmin | qmax
    mu: float


@dataclass
class OpfResult:
    """Hasil studi OPF. `status`: "optimal", "check" (verifikasi melanggar; Task 4), "infeasible" (Task 4), atau
    "failed". `bindings` urut |mu| menurun. `options`: asdict(OpfOptions)."""

    status: str
    mode: str
    year: int
    hour_label: str
    cost: Optional[float] = None
    gen_mw: float = 0.0
    loss_mw: float = 0.0
    model_cost: Optional[float] = None
    gens: list = field(default_factory=list)
    buses: list = field(default_factory=list)
    branches: list = field(default_factory=list)
    bindings: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    assumptions: list = field(default_factory=list)
    model_hash: str = ""
    options: dict = field(default_factory=dict)
    currency: str = "USD"
    elapsed_s: float = 0.0


class _Cancelled(Exception):
    pass


@dataclass
class _Elem:
    """Satu elemen pandapower berkendali untuk satu `GenSlot`: jenis tabel ("ext_grid", "gen", "sgen"), indeks, batas
    P dan Q, dan apakah Q dioptimalkan."""

    slot: object
    et: str
    idx: int
    lo: float
    hi: float
    qlo: float
    qhi: float
    q_free: bool


# ------------------------------------------------------------------ bantu
def _issue(rule: str, msg: str, det: str, kind: str = "bus", ident: str = "") -> Issue:
    return Issue(RULES[rule][0], rule, msg, det, kind, ident)


def _listed(ids: list) -> str:
    shown = ", ".join(str(i) for i in ids[:LIST_MAX])
    return shown + (f", dan {fm(len(ids) - LIST_MAX)} lainnya" if len(ids) > LIST_MAX else "")


def _limits(opt: OpfOptions) -> tuple:
    """(v_min, v_max, batas termal %) yang dipakai."""
    lims = opt.pf.limits
    return (lims.v_caution_low if opt.v_min is None else float(opt.v_min),
            lims.v_caution_high if opt.v_max is None else float(opt.v_max),
            lims.load_alarm if opt.thermal is None else float(opt.thermal))


def _pf_options(opt: OpfOptions) -> PowerFlowOptions:
    return dataclasses.replace(opt.pf, tap_control=False, shunt_control=False, distributed_slack=False)


def opf_is_current(res: Optional[OpfResult], net: Network, year: int, opt: OpfOptions) -> bool:
    """Hasil masih berlaku untuk model, tahun varian, dan opsi itu (termasuk opsi aliran daya `opt.pf`)."""
    if res is None:
        return False
    return res.year == year and res.options == asdict(opt) and res.model_hash == model_hash(net)


def _ref_bus(isl: IslandPlan) -> str:
    return isl.case.bus_ids[int((isl.case.kind == REF).argmax())]


def _island_names(isl: IslandPlan, plan: Plan) -> str:
    """Bus model pulau untuk teks temuan (paling banyak `LIST_MAX`)."""
    return _listed([code(i) for i in model_buses(isl.bus_ids, plan.topo)])


# ------------------------------------------------------------------ pemetaan
def _q_limits(s, g, kind: int, typ: Typicals, log: TypicalLog) -> tuple:
    """Batas Q (Mvar) pembangkit pengatur. Bus PV: dari rencana (data atau tipikal). Bus slack: rencana tidak memakai
    batas Q, jadi diisi dengan aturan yang sama (data, lalu tipikal dari daya pengenal)."""
    if kind == PV:
        return s.qmin, s.qmax
    lo = float(g.qmin) if g.qmin is not None else None
    hi = float(g.qmax) if g.qmax is not None else None
    if lo is None or hi is None:
        t_lo, t_hi = typ.q_limits(g, log)
        lo = min(t_lo, hi) if lo is None and hi is not None else (t_lo if lo is None else lo)
        hi = max(t_hi, lo) if hi is None else hi
    return lo, hi


def _p_limits(s, g) -> tuple:
    if s.tp == "bess":
        return 0.0, 0.0
    hi = max(0.0, float(s.avail))
    lo = 0.0 if s.tp in NO_COST_TYPES or g.pmin is None else min(max(0.0, float(g.pmin)), hi)
    return lo, hi


def _island_net(isl: IslandPlan, net: Network, plan: Plan, gm: dict, costs: dict, lims: tuple, typ: Typicals,
                qlog: TypicalLog) -> tuple:
    """(PPNet, [_Elem]) jaringan OPF satu pulau."""
    import pandapower as pp

    ppn = pp_pf._build(isl, net, plan)[0]
    pn = ppn.net
    # bus bantu beban ZIP tidak diperlukan (beban daya konstan): beban kembali ke bus asalnya
    if ppn.aux_of:
        back = {i: ppn.idx_of[b] for b, i in ppn.aux_of.items()}
        pn.load["bus"] = [back.get(int(b), int(b)) for b in pn.load.bus]
        pn.impedance.drop(pn.impedance.index, inplace=True)
        pn.bus.drop(list(back), inplace=True)
        ppn.aux_of = {}
    for col in ("const_z_p_percent", "const_i_p_percent", "const_z_q_percent", "const_i_q_percent"):
        if col in pn.load:
            pn.load[col] = 0.0
    for tab in ("ext_grid", "gen", "sgen"):
        pn[tab].drop(pn[tab].index, inplace=True)

    case = isl.case
    kind = {b: int(case.kind[i]) for i, b in enumerate(case.bus_ids)}
    vm = {b: float(case.vm_set[i]) for i, b in enumerate(case.bus_ids)}
    ref = [b for b, k in kind.items() if k == REF][0]
    at_ref = [s for s in isl.gens if s.bus == ref]
    big = max(at_ref, key=lambda s: s.cap) if at_ref else None  # seri: urutan model
    elems: list = []
    for s in isl.gens:
        g = gm[s.id]
        lo, hi = _p_limits(s, g)
        k = kind[s.bus]
        b = ppn.idx_of[s.bus]
        if k in (REF, PV):
            qlo, qhi = _q_limits(s, g, k, typ, qlog)
            q = dict(min_q_mvar=qlo, max_q_mvar=qhi)
            if s is big:
                i = pp.create_ext_grid(pn, b, vm_pu=vm[s.bus], va_degree=0.0, controllable=True, min_p_mw=lo,
                                       max_p_mw=hi, name=s.id, **q)
                et = "ext_grid"
            else:
                i = pp.create_gen(pn, b, p_mw=min(max(s.p, lo), hi), vm_pu=vm[s.bus], controllable=True,
                                  min_p_mw=lo, max_p_mw=hi, name=s.id, **q)
                et = "gen"
            elems.append(_Elem(s, et, int(i), lo, hi, qlo, qhi, True))
        else:
            qs = float(s.q)
            i = pp.create_sgen(pn, b, p_mw=min(max(s.p, lo), hi), q_mvar=qs, controllable=True, min_p_mw=lo,
                               max_p_mw=hi, min_q_mvar=qs, max_q_mvar=qs, name=s.id)
            elems.append(_Elem(s, "sgen", int(i), lo, hi, qs, qs, False))
        c0, c1, c2 = costs[s.id][0]
        pp.create_poly_cost(pn, int(i), elems[-1].et, cp1_eur_per_mw=c1, cp0_eur=c0, cp2_eur_per_mw2=c2)
    if not isl.branches:
        # pandapower OPF tidak dapat menyusun masalah tanpa cabang: bus bantu tanpa injeksi lewat saluran tanpa batas
        # (aliran dan rugi nol). Bus dan salurannya tidak masuk peta id, jadi tidak muncul di hasil.
        kv = float(pn.bus.vn_kv.iloc[0])
        aux = pp.create_bus(pn, kv, name="~opf")
        pp.create_line_from_parameters(pn, int(pn.bus.index[0]), aux, 1.0, 0.0, AUX_X_OHM, 0.0, 99.0, name="~opf")
    v_min, v_max, thermal = lims
    pn.bus["min_vm_pu"] = v_min
    pn.bus["max_vm_pu"] = v_max
    if len(pn.line):
        rated = {l.id: bool(num(l.rate) > 0) for kind_, l in isl.branches if kind_ == "line"}
        pn.line["max_loading_percent"] = [
            thermal if rated.get(ppn.line_of.get(int(i)), False) else 0.0 for i in pn.line.index
        ]
    if len(pn.trafo):
        pn.trafo["max_loading_percent"] = thermal
    return ppn, elems


# ------------------------------------------------------------------ pemecah
def _d2Sbr_dV2(Cbr, Ybr, V, lam):
    """Salinan `pandapower.pypower.d2Sbr_dV2.d2Sbr_dV2` dengan `Ybr.conj().T` sebagai ganti `Ybr.H`, yang tidak ada lagi
    pada matriks jarang scipy 1.18. Dipakai pemecah AC untuk batas aliran daya semu (OPF_FLOW_LIM = 0)."""
    from numpy import conj, ones
    from scipy.sparse import csr_matrix

    nb, nl = len(V), len(lam)
    ib, il = range(nb), range(nl)
    diaglam = csr_matrix((lam, (il, il)))
    diagV = csr_matrix((V, (ib, ib)))
    A = Ybr.conj().T * diaglam * Cbr
    B = conj(diagV) * A * diagV
    D = csr_matrix(((A * V) * conj(V), (ib, ib)))
    E = csr_matrix(((A.T * conj(V) * V), (ib, ib)))
    F = B + B.T
    G = csr_matrix((ones(nb) / abs(V), (ib, ib)))
    Haa = F - D - E
    Hva = 1j * G * (B - B.T - D + E)
    Hav = Hva.T
    Hvv = G * F * G
    return Haa, Hav, Hva, Hvv


@contextmanager
def _sbr_hessian():
    """Pasang `_d2Sbr_dV2` pada modul pemakainya selama pemecah berjalan, bila scipy tidak lagi punya `.H`."""
    from scipy.sparse import csr_matrix

    from pandapower.pypower import d2ASbr_dV2 as mod

    if hasattr(csr_matrix, "H"):
        yield
        return
    old = mod.d2Sbr_dV2
    mod.d2Sbr_dV2 = _d2Sbr_dV2
    try:
        yield
    finally:
        mod.d2Sbr_dV2 = old


def _solve(pn, mode: str, cancel: Optional[Callable[[], bool]]) -> tuple:
    """(inisialisasi yang berhasil atau None, [pesan kegagalan]). AC: "pf", "flat", lalu "dc" (§12.5)."""
    import pandapower as pp

    if mode == "dc":
        try:
            pp.rundcopp(pn)
            return "dc", []
        except Exception as exc:  # OPFNotConverged atau galat penyusunan
            return None, [f"rundcopp: {type(exc).__name__}: {exc}"]
    errors: list = []
    # batas aliran berupa daya semu (sama dengan pembebanan NUSAGRID). pandapower gagal menyusun jalur itu bila tidak
    # ada cabang yang dibatasi, jadi tanpa batas dipakai bawaan pandapower (arus; tidak ada batas yang dinilai).
    limited = any(
        len(pn[tab]) and bool(((pn[tab].max_loading_percent > 0) & np.isfinite(pn[tab].max_loading_percent)).any())
        for tab in ("line", "trafo")
    )
    kw = {"numba": False, "OPF_FLOW_LIM": 0 if limited else 2}
    with _sbr_hessian():
        return _solve_ac(pn, cancel, errors, kw)


def _solve_ac(pn, cancel: Optional[Callable[[], bool]], errors: list, kw: dict) -> tuple:
    import pandapower as pp

    for init in INITS:
        if cancel is not None and cancel():
            raise _Cancelled
        try:
            if init == "dc":
                pp.rundcopp(pn)  # sudut awal dari DC-OPF, besar tegangan 1 pu
                pp.runopp(pn, init="results", **kw)
            else:
                pp.runopp(pn, init=init, **kw)
            return init, errors
        except Exception as exc:
            errors.append(f"runopp init {init}: {type(exc).__name__}: {exc}")
    return None, errors


# ------------------------------------------------------------------ pembacaan hasil
def _read(isl: IslandPlan, ppn, elems: list, costs: dict, mode: str, lims: tuple) -> tuple:
    """([OpfGen], [OpfBus], [OpfBranch], [OpfBinding], rugi MW) dari jaringan yang sudah dioptimalkan."""
    from pandapower.pypower.idx_brch import MU_SF, MU_ST
    from pandapower.pypower.idx_bus import MU_VMAX, MU_VMIN
    from pandapower.pypower.idx_gen import MU_PMAX, MU_PMIN, MU_QMAX, MU_QMIN

    pn = ppn.net
    ppc = pn._ppc
    look = pn._pd2ppc_lookups
    order = pn._gen_order
    ac = mode == "ac"
    v_min, v_max, thermal = lims
    bindings: list = []

    gens: list = []
    seen: dict = {}
    for e in elems:
        key = "sgen_controllable" if e.et == "sgen" else e.et
        n = seen.get(key, 0)
        seen[key] = n + 1
        row = ppc["gen"][order[key][0] + n]
        res = pn[f"res_{e.et}"]
        p = float(res.at[e.idx, "p_mw"])
        q = float(res.at[e.idx, "q_mvar"]) if ac else 0.0
        (c0, c1, c2), typical = costs[e.slot.id]
        at: list = []
        if e.hi - e.lo > AT_TOL:
            if p <= e.lo + AT_TOL:
                at.append("pmin")
                bindings.append(OpfBinding("gen", e.slot.id, "pmin", float(row[MU_PMIN])))
            elif p >= e.hi - AT_TOL:
                at.append("pmax")
                bindings.append(OpfBinding("gen", e.slot.id, "pmax", float(row[MU_PMAX])))
        if ac and e.q_free and e.qhi - e.qlo > AT_TOL:
            if math.isfinite(e.qlo) and q <= e.qlo + AT_TOL:
                at.append("qmin")
                bindings.append(OpfBinding("gen", e.slot.id, "qmin", float(row[MU_QMIN])))
            elif math.isfinite(e.qhi) and q >= e.qhi - AT_TOL:
                at.append("qmax")
                bindings.append(OpfBinding("gen", e.slot.id, "qmax", float(row[MU_QMAX])))
        gens.append(OpfGen(e.slot.id, e.slot.bus, e.slot.tp, p, q, c0 + c1 * p + c2 * p * p, c1 + 2.0 * c2 * p,
                           tuple(at), typical))

    buses: list = []
    rb = pn.res_bus
    for b in isl.case.bus_ids:
        i = ppn.idx_of[b]
        vm = float(rb.at[i, "vm_pu"]) if ac else 1.0
        buses.append(OpfBus(b, vm, float(rb.at[i, "va_degree"]), float(rb.at[i, "lam_p"])))
        if ac:
            row = ppc["bus"][look["bus"][i]]
            if vm >= v_max - AT_TOL:
                bindings.append(OpfBinding("bus", b, "vmax", float(row[MU_VMAX])))
            elif vm <= v_min + AT_TOL:
                bindings.append(OpfBinding("bus", b, "vmin", float(row[MU_VMIN])))

    branches: list = []
    loss = 0.0
    k_of = {(kind, e.id): k for k, (kind, e) in enumerate(isl.branches)}
    for kind, tab, names in (("line", "line", ppn.line_of), ("trafo", "trafo", ppn.trafo_of)):
        if not len(pn[tab]):
            continue
        res = pn[f"res_{tab}"]
        start = look["branch"][tab][0]
        cols = ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar") if tab == "line" else (
            "p_hv_mw", "q_hv_mvar", "p_lv_mw", "q_lv_mvar")
        for n, i in enumerate(pn[tab].index):
            ident = names.get(int(i))
            if ident is None:  # saluran bantu pulau tanpa cabang
                continue
            rating = isl.ratings[k_of[(kind, ident)]]
            if ac:
                s = max(math.hypot(res.at[i, cols[0]], res.at[i, cols[1]]),
                        math.hypot(res.at[i, cols[2]], res.at[i, cols[3]]))
                loss += float(res.at[i, "pl_mw"])
            else:
                s = abs(float(res.at[i, cols[0]]))
            loading = s / rating * 100.0 if rating else None
            branches.append(OpfBranch(kind, ident, loading))
            if loading is not None and loading >= thermal - THERMAL_TOL:
                row = ppc["branch"][start + n]
                bindings.append(OpfBinding(kind, ident, "thermal", float(max(row[MU_SF], row[MU_ST]))))
    return gens, buses, branches, bindings, loss


# ------------------------------------------------------------------ temuan dan asumsi
def _assumptions(opt: OpfOptions, lims: tuple, typical_used: bool) -> list:
    v_min, v_max, thermal = lims
    th = "tanpa batas" if not math.isfinite(thermal) else f"{fm(thermal, 0)} % rating"
    out = [
        f"{MODE_TEXT[opt.mode]} satu keadaan: {LEVEL_LABEL}, beban × level {fm(opt.pf.level, 2)}; batas atas P "
        "pembangkit = MW × ketersediaan, sama dengan aliran daya.",
        f"Batas tegangan semua bus {fm(v_min, 3)}–{fm(v_max, 3)} pu; batas pembebanan cabang {th} (daya semu); "
        "cabang tanpa rating tidak dibatasi.",
        "Tap OLTC dan langkah shunt ditahan pada nilai tersimpan model; kendali otomatis tidak dijalankan. Beban ZIP "
        "dihitung sebagai daya konstan.",
        "P semua pembangkit beroperasi dioptimalkan dalam [pmin, tersedia]; PLTS/PLTB dapat dikurangi sampai 0. "
        "Q dan V dioptimalkan hanya pada pembangkit di bus slack dan PV; pembangkit di bus PQ memakai Q yang sama "
        "dengan aliran daya (mode Q pf/qv ditahan pada keadaan model).",
        "BESS tidak ikut dioptimalkan (P = 0).",
    ]
    if opt.mode == "dc":
        out.append("DC-OPF: tanpa tegangan, daya reaktif, dan rugi-rugi; pembebanan dihitung dari daya aktif.")
    if typical_used:
        parts = ", ".join(f"{tp} {fm(c[1], 0)}" for tp, c in COST_TYPICAL.items())
        out.append(f"Biaya tipikal c1 per jenis (per MWh; c0 = c2 = 0): {parts}. Nilai ilustratif, bukan data pasar; "
                   "isi biaya pembangkit sendiri untuk hasil yang dapat dipakai.")
    return out


def _sorted_issues(issues: list) -> list:
    out: list = []
    seen = set()
    for iss in issues:
        key = (iss.sev, iss.rule, iss.msg, iss.det, iss.k, iss.id)
        if key not in seen:
            seen.add(key)
            out.append(iss)
    out.sort(key=lambda x: -SEVERITY_RANK[x.sev])
    return out


# ------------------------------------------------------------------ studi
def run_opf(net: Network, year: int, opt: Optional[OpfOptions] = None,
            cancel: Optional[Callable[[], bool]] = None) -> Optional[OpfResult]:
    """OPF satu keadaan pada tahun varian `year`. Model tidak diubah. cancel() diperiksa sebelum setiap pulau dan setiap
    percobaan inisialisasi; bila True fungsi mengembalikan None."""
    t0 = time.perf_counter()
    opt = opt or OpfOptions()
    if opt.mode not in MODES:
        raise ValueError(f"mode OPF tidak dikenal: {opt.mode!r}")
    if opt.cond not in CONDS:
        raise ValueError(f"kondisi OPF tidak dikenal: {opt.cond!r}")
    if opt.cond == "profile":
        raise ValueError("kondisi profil di Task 4")
    if cancel is not None and cancel():
        return None
    lims = _limits(opt)
    plan = build_plan(net, year, _pf_options(opt), run_controls=False)
    res = OpfResult("failed", opt.mode, year, f"{LEVEL_LABEL} {fm(opt.pf.level * 100, 0)} %",
                    model_hash=model_hash(net), options=asdict(opt), currency=net.currency or "USD")
    issues: list = []
    gm = {g.id: g for g in net.gens}

    ready: list = []
    for isl in plan.islands:
        if isl.status == "empty":
            continue
        why = {"no_slack": "tanpa bus slack", "no_generation": "tanpa pembangkit"}.get(isl.status)
        if why is None and isl.status == "ready":
            ref = _ref_bus(isl)
            if not any(s.bus == ref for s in isl.gens):
                why = f"bus slack {code(ref)} tanpa pembangkit"
        if why is None and isl.status == "ready":
            ready.append(isl)
            continue
        if why is None:
            why = "tidak siap hitung"
        issues.append(_issue("OPF02", f"{RULES['OPF02'][1]}: pulau {code(isl.bus_ids[0])}",
                             f"Pulau {_island_names(isl, plan)} {why}, sehingga tidak dioptimalkan; pulau lain tetap "
                             "dioptimalkan.", "bus", isl.bus_ids[0]))

    costs = {s.id: gen_cost(gm[s.id]) for isl in ready for s in isl.gens}
    res.assumptions = _assumptions(opt, lims, any(t for _, t in costs.values()))
    if plan.blocked:
        res.issues = _sorted_issues(issues + plan.issues)
        res.elapsed_s = time.perf_counter() - t0
        return res
    concave = [gid for gid, ((_, _, c2), _) in costs.items() if c2 < 0]
    if concave:
        issues.append(_issue(
            "OPF09", RULES["OPF09"][1],
            f"c2 negatif pada {fm(len(concave))} pembangkit: {_listed(concave)}. Biaya tidak cembung tidak dapat "
            "dioptimalkan dengan andal; perbaiki c2 (≥ 0) lalu jalankan ulang.", "gen", concave[0]))
        res.issues = _sorted_issues(issues + plan.issues)
        res.elapsed_s = time.perf_counter() - t0
        return res

    typ = plan.typicals if plan.typicals is not None else Typicals()
    qlog = TypicalLog()
    failed = False
    solved = 0
    try:
        for isl in ready:
            if cancel is not None and cancel():
                return None
            with pp_net.quiet():
                ppn, elems = _island_net(isl, net, plan, gm, costs, lims, typ, qlog)
                init, errors = _solve(ppn.net, opt.mode, cancel)
                if init is None:
                    failed = True
                    ref = _ref_bus(isl)
                    tried = "inisialisasi pf, flat, dan dc" if opt.mode == "ac" else "DC-OPF"
                    issues.append(_issue(
                        "OPF08", f"{RULES['OPF08'][1]}: pulau {code(ref)}",
                        f"Pemecah pandapower tidak konvergen pada pulau {_island_names(isl, plan)} ({tried}). "
                        f"Pesan asli pandapower: {'; '.join(errors)}.", "bus", ref))
                    continue
                gens, buses, branches, bindings, loss = _read(isl, ppn, elems, costs, opt.mode, lims)
            solved += 1
            res.gens += gens
            res.buses += buses
            res.branches += branches
            res.bindings += bindings
            res.loss_mw += loss
    except _Cancelled:
        return None

    _model_issues(ready, gm, costs, opt, issues)
    res.bindings.sort(key=lambda b: -abs(b.mu))
    if solved:
        res.cost = sum(g.cost for g in res.gens)
        res.gen_mw = sum(g.p for g in res.gens)
    res.status = "optimal" if solved and not failed else "failed"
    res.issues = _sorted_issues(issues + plan.issues)
    res.elapsed_s = time.perf_counter() - t0
    return res


def _model_issues(isl_list: list, gm: dict, costs: dict, opt: OpfOptions, issues: list) -> None:
    """OPF03 (biaya tipikal), OPF04 (batas Q tipikal, cabang tanpa rating), OPF05 (BESS), OPF06 (beban ZIP)."""
    typical = [gid for gid, (_, t) in costs.items() if t]
    if typical:
        issues.append(_issue(
            "OPF03", f"{RULES['OPF03'][1]} ({fm(len(typical))} pembangkit)",
            f"{fm(len(typical))} pembangkit memakai biaya tipikal per jenis untuk field yang kosong: "
            f"{_listed(typical)}. "
            "Nilai tipikal ilustratif, bukan data pasar.", "gen", typical[0]))
    unrated = [e.id for isl in isl_list for kind, e in isl.branches if kind == "line" and not num(e.rate) > 0]
    q_typ = [] if opt.mode == "dc" else sorted(
        {s.id for isl in isl_list for s in isl.gens
         if isl.kinds.get(s.bus) in (REF, PV) and gm[s.id].tp not in GRID_TYPES
         and (gm[s.id].qmin is None or gm[s.id].qmax is None)})
    parts = []
    if q_typ:
        parts.append(f"batas Q tipikal (dari daya pengenal) pada {fm(len(q_typ))} pembangkit: {_listed(q_typ)}")
    if unrated:
        parts.append(f"{fm(len(unrated))} saluran tanpa rating tidak dibatasi termal: {_listed(unrated)}")
    if parts:
        first = ("gen", q_typ[0]) if q_typ else ("line", unrated[0])
        text = "; ".join(parts)
        issues.append(_issue("OPF04", RULES["OPF04"][1], text[0].upper() + text[1:] + ".", *first))
    bess = [s.id for isl in isl_list for s in isl.gens if s.tp == "bess"]
    if bess:
        issues.append(_issue(
            "OPF05", RULES["OPF05"][1],
            f"{fm(len(bess))} BESS ditahan 0 MW dan tidak ikut dioptimalkan: {_listed(bess)}.", "gen", bess[0]))
    zips = [d.id for isl in isl_list for d, _, _ in isl.loads if any(load_zip(d))]
    if zips:
        issues.append(_issue(
            "OPF06", RULES["OPF06"][1],
            f"{fm(len(zips))} beban ZIP dihitung sebagai daya konstan: {_listed(zips)}.", "load", zips[0]))

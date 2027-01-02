"""Aliran daya optimal (OPF) ekonomi satu jam: dispatch pembangkit termurah yang memenuhi batas tegangan, termal, P,
dan Q.

Kondisi jam (§2.5) dibangun dengan kendali tap/shunt mati: tap OLTC dan langkah shunt ditahan pada nilai tersimpan
model (spec §12.4).

* "Jam dari profil" (bawaan): `timeseries.prepare_period` satu jam lalu `timeseries._hour_island` per pulau, sehingga
  beban dan P PLTS/PLTB berprofil identik dengan deret waktu jam itu. Batas atas P pembangkit berprofil = MW x
  profil(t); pembangkit lain MW x ketersediaan. Jam kosong = `peak_hour` (beban total tertinggi tahun itu).
* "Level tetap": seperti aliran daya (`convert.build_plan`, level dan ketersediaan dari `OpfOptions.pf`).

Setiap pulau siap hitung dibangun sebagai jaringan pandapower per elemen (`pp_pf._build`). Pembangkit buatannya (ext_grid per bus slack,
gen gabungan per bus PV, sgen) diganti satu elemen berkendali per `GenSlot` (§12.1):

* bus slack: pembangkit dengan kapasitas terbesar menjadi ext_grid, pembangkit lain di bus itu menjadi gen dengan
  setpoint yang sama; P, Q, dan V dioptimalkan;
* bus PV: gen dengan batas Q `GenSlot.qmin/qmax`; P, Q, dan V dioptimalkan;
* bus PQ: sgen dengan Q tetap (`GenSlot.q`, sama dengan aliran daya); hanya P yang dioptimalkan. PLTS/PLTB bermode
  Q "pf" mengikuti P hasil: Q = P x tan(acos pf) diperbarui dan OPF diulang sampai tetap (`PF_Q_ROUNDS`), sehingga
  aliran daya sesudah "Terapkan dispatch" memakai Q yang sama. Mode "qv" ditahan pada keadaan model.

Batas P = [pmin, `GenSlot.avail`] (§12.2); BESS ditahan 0 MW (OPF05). Biaya polinomial `gen_cost` (nilai kosong =
tipikal per jenis, OPF03). Beban ZIP dihitung sebagai daya konstan (OPF06). Cabang tanpa rating tidak dibatasi (OPF04).

Pemecah: `pandapower.runopp` (AC, batas aliran berupa daya semu seperti pembebanan NUSAGRID) dengan inisialisasi
berurutan "pf", "flat", lalu "dc" (§12.5; "dc" = sudut dari DC-OPF), atau `pandapower.rundcopp` (DC). LMP dibaca
dari `res_bus.lam_p`; pengali kendala dari matriks ppc hasil pemecah.

Verifikasi (§4, §7.3): dispatch hasil (P semua pembangkit, V bus slack/PV) dihitung ulang dengan Newton native pada
kasus pulau yang sama (beban daya konstan, tap/shunt tersimpan). Pelanggaran tegangan > `V_TOL`, pembebanan >
`LOADING_TOL`, atau P/Q pembangkit pengatur di luar batas > `PQ_TOL` memberi OPF07 dan status "check". DC-OPF hanya
diverifikasi untuk pembebanan daya aktif dengan aliran daya DC.

Tidak layak (OPF01, status "infeasible"): petunjuk hanya dicari bila pemecah gagal atau hasil melanggar, berurutan:
beban pulau > jumlah batas atas P (diperiksa sebelum pemecah karena pasti tidak layak), v_min >= v_max, cabang jembatan
yang pada dispatch mana pun harus menyalurkan lebih dari batasnya. Tanpa penyebab yang cocok, pemecah yang gagal tetap
OPF08 (status "failed") dengan petunjuk umum OPF01.

Biaya dispatch model (§12.3): aliran daya native dispatch model saat ini (pro rata/kolom P, P slack dibagi seperti
aliran daya) pada kondisi yang sama, lalu jumlah biaya polinomialnya (`OpfResult.model_cost`).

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
from ..core.additions import pf_q
from ..core.model import Network, load_zip, num
from ..core.profiles import HOURS, assigned, hour_label, hourly, lookup
from ..core.topology import Winding
from ..core.validate import Issue
from ..fmt import code, fm
from . import pp_net, pp_pf
from .admittance import branch_flows, build_admittance, bus_injection
from .convert import IslandPlan, Plan, build_plan, model_buses, slack_shares
from .native import solve_newton
from .postprocess import branch_loading, model_hash
from .schema import PQ, PV, REF, PowerFlowOptions
from .timeseries import TimeSeriesOptions, _hour_island, prepare_period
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
    # OPF periode (tahap 3, engine/opf_period.py)
    "OPF10": ("caution", "Laju tipikal dipakai"),
    "OPF11": ("caution", "Batas laju dilepas"),
    "OPF12": ("alarm", "Jam tidak layak"),
    "OPF13": ("caution", "Pemeriksaan ulang periode gagal"),
    "OPF14": ("alarm", "Jam AC gagal"),
}

MODES = ("ac", "dc")
CONDS = ("level", "profile", "period")
INITS = ("pf", "flat", "dc")  # urutan inisialisasi pemecah AC (§12.5)
AT_TOL = 1e-4  # MW, Mvar, atau pu: nilai sejauh ini dari batasnya dianggap di batas
THERMAL_TOL = 0.01  # poin persen
LIST_MAX = 10  # id yang disebut paling banyak pada rincian temuan
NO_COST_TYPES = ("solar", "wind")  # pmin tidak berlaku: dapat dikurangi sampai 0 (§2.6)
MODE_TEXT = {"ac": "AC-OPF", "dc": "DC-OPF"}
LEVEL_LABEL = "Level tetap"
AUX_X_OHM = 1e-3  # reaktansi saluran bantu pulau tanpa cabang (ohm)
PROFILE_LABEL = "Jam dari profil"
# toleransi verifikasi (§4): tegangan (pu), pembebanan (poin persen), P/Q pembangkit pengatur (pu basis daya)
V_TOL = 1e-3
LOADING_TOL = 0.5
PQ_TOL = 1e-3
P_EPS = 1e-6  # MW: selisih beban dan kapasitas di bawah ini bukan petunjuk tidak layak
PF_Q_ROUNDS = 5  # ulangan OPF paling banyak supaya Q mode "pf" mengikuti P hasil
PF_Q_TOL = 1e-4  # Mvar
FALLBACK_HINT = "batas terlalu ketat untuk dispatch mana pun; longgarkan batas tegangan atau termal"


@dataclass
class OpfOptions:
    """Opsi studi OPF. `mode`: "ac" atau "dc". `cond`: "profile" (bawaan; jam ke-`hour` dalam tahun dari profil, None =
    `peak_hour`) atau "level" (beban x level `pf.level`, ketersediaan seperti aliran daya). Batas None = `pf.limits`
    (tegangan 0,95/1,05 pu, termal `load_alarm` 100 %). `pf` selalu dipakai dengan kendali tap/shunt mati (§12.4).
    `cond` "period": OPF periode (engine/opf_period.py) mulai jam ke-`start` sepanjang `hours` jam; `start` dan `hours`
    hanya dipakai kondisi itu, juga `compare` ("Bandingkan tanpa BESS"; False: pembanding dan nilai BESS dilewati)."""

    mode: str = "ac"
    cond: str = "profile"
    hour: Optional[int] = None
    start: int = 0
    hours: int = 24
    compare: bool = True
    v_min: Optional[float] = None
    v_max: Optional[float] = None
    thermal: Optional[float] = None
    pf: PowerFlowOptions = field(default_factory=PowerFlowOptions)


@dataclass
class OpfGen:
    """Pembangkit hasil OPF. `cost`: biaya/jam pada P; `mc`: biaya marginal c1 + 2 c2 P (per MWh); `at`: batas yang
    ditempel ("pmin", "pmax", "qmin", "qmax"); `typical`: ada field biaya yang diisi nilai tipikal. `regulating`: V dan Q
    pembangkit ini dioptimalkan (bus REF/PV rencana hitung); `p_lo`/`p_hi`: batas P yang dipakai OPF (MW)."""

    id: str
    bus: str
    tp: str
    p: float
    q: float
    cost: float
    mc: float
    at: tuple
    typical: bool
    regulating: bool = False
    p_lo: Optional[float] = None
    p_hi: Optional[float] = None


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
    """Hasil studi OPF. `status`: "optimal", "check" (verifikasi aliran daya melanggar, OPF07), "infeasible" (OPF01
    dengan penyebab), atau "failed" (tidak konvergen, biaya tidak cembung, atau rencana terblokir). `cost` hanya untuk
    "optimal" dan "check"; `gen_mw`, `loss_mw`, `load_mw` (beban daya konstan) menjumlah pulau yang teroptimalkan.
    `model_cost`: biaya dispatch model pada kondisi yang sama (§12.3), untuk "optimal" dan "check". `bindings` urut |mu|
    menurun. `options`: asdict(OpfOptions)."""

    status: str
    mode: str
    year: int
    hour_label: str
    cost: Optional[float] = None
    gen_mw: float = 0.0
    loss_mw: float = 0.0
    load_mw: float = 0.0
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
                qlog: TypicalLog, p_over: Optional[dict] = None) -> tuple:
    """(PPNet, [_Elem]) jaringan OPF satu pulau. `p_over`: id pembangkit -> (batas P bawah, atas) MW pengganti
    `_p_limits` (OPF periode mode AC: batas laju dan P BESS tetap); None = `_p_limits` untuk semua."""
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
        lo, hi = p_over[s.id] if p_over and s.id in p_over else _p_limits(s, g)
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
def _res_p(pn, e: _Elem) -> float:
    """P hasil pemecah (MW) satu elemen berkendali."""
    return float(pn[f"res_{e.et}"].at[e.idx, "p_mw"])


def _pf_q_update(pn, elems: list) -> bool:
    """Q PLTS/PLTB bermode Q "pf" di bus PQ disetel dari P hasil (Q tetap pada sgen). True bila ada yang berubah."""
    moved = False
    for e in elems:
        if e.et != "sgen" or e.slot.qmode != "pf":
            continue
        q = float(pf_q(_res_p(pn, e), e.slot.pf_g))
        if abs(q - e.qlo) > PF_Q_TOL:
            pn.sgen.loc[e.idx, ["q_mvar", "min_q_mvar", "max_q_mvar"]] = q
            e.qlo = e.qhi = q
            moved = True
    return moved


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
        p = _res_p(pn, e)
        q = float(pn[f"res_{e.et}"].at[e.idx, "q_mvar"]) if ac else 0.0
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
                           tuple(at), typical, e.q_free, e.lo, e.hi))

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


# ------------------------------------------------------------------ kondisi jam
def peak_hour(net: Network, year: int) -> int:
    """Jam ke- (0 sampai 8759) dengan beban total tertinggi pada profil tahun `year`: P beban pulau siap hitung (level
    1, pertumbuhan tahun) x profil bebannya, dengan profil berpuncak di atas 1 dinormalkan seperti deret waktu. Tanpa
    beban: jam 0."""
    plan = build_plan(net, year, PowerFlowOptions(tap_control=False, shunt_control=False), run_controls=False)
    mw: dict = {}
    for isl in plan.islands:
        if isl.status != "ready":
            continue
        for d, p, _q in isl.loads:
            pid = assigned(net, "load", d)[0]
            mw[pid] = mw.get(pid, 0.0) + float(p)
    if not mw:
        return 0
    total = np.zeros(HOURS)
    for pid, p in mw.items():
        vals = hourly(lookup(net, pid), year)
        peak = float(vals.max())
        total += p * (vals / peak if peak > 1.0 else vals)
    return int(np.argmax(total))


def _hour_plan(pr, f: np.ndarray) -> tuple:
    """(pulau pada jam dengan nilai profil `f`, id pembangkit di bus slack yang P-nya sudah dikurangkan dari beban bus
    slack). Batas atas P pembangkit berprofil = P jam itu, yaitu MW x profil(t) (§12.2)."""
    isl = _hour_island(pr, f)
    gens = [dataclasses.replace(s, avail=float(s.p)) if pr.gcol[j] >= 0 else s for j, s in enumerate(isl.gens)]
    netted = {s.id for j, s in enumerate(isl.gens) if s.at_slack and pr.g_pq[j]}
    return dataclasses.replace(isl, gens=gens), netted


# ------------------------------------------------------------------ petunjuk tidak layak (OPF01)
def _branch_label(kind: str, e) -> str:
    if isinstance(e, Winding):
        return f"trafo3 {e.trafo3} ({e.side})"
    return f"{kind} {e.id}"


def _limited(isl: IslandPlan, k: int) -> bool:
    """Cabang ke-k dibatasi termal pada OPF: saluran berrating, trafo berrating."""
    kind, e = isl.branches[k]
    if kind == "line" and not num(e.rate) > 0:
        return False
    return bool(isl.ratings[k])


def _bridge_overloads(isl: IslandPlan, p_lims: list, thermal: float) -> list:
    """[(label cabang, MW minimum, batas MVA)] cabang jembatan (tanpa jalur lain) yang pada dispatch mana pun harus
    menyalurkan daya aktif di atas batas termalnya: beban sisi itu dikurangi kapasitas tersedianya (atau P minimum
    dikurangi beban) melampaui batas. Rugi diabaikan, jadi aliran sebenarnya tidak lebih kecil."""
    if not math.isfinite(thermal):
        return []
    case = isl.case
    n = case.n
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    load, lo, hi = np.zeros(n), np.zeros(n), np.zeros(n)
    for d, p, _q in isl.loads:
        load[idx[d.bus]] += float(p)
    for s, a, b in p_lims:
        lo[idx[s.bus]] += a
        hi[idx[s.bus]] += b
    adj: list = [[] for _ in range(n)]
    for k in range(case.nbr):
        f, t = int(case.f[k]), int(case.t[k])
        adj[f].append((t, k))
        adj[t].append((f, k))
    # DFS iteratif (Tarjan): cabang paralel bukan jembatan karena hanya cabang induk sendiri yang dilewati
    disc, low = [-1] * n, [0] * n
    parent, pedge = [-1] * n, [-1] * n
    order: list = []
    timer = 0
    for root in range(n):
        if disc[root] >= 0:
            continue
        disc[root] = low[root] = timer
        timer += 1
        stack = [(root, iter(adj[root]))]
        while stack:
            u, it = stack[-1]
            for v, k in it:
                if k == pedge[u]:
                    continue
                if disc[v] < 0:
                    parent[v], pedge[v] = u, k
                    disc[v] = low[v] = timer
                    timer += 1
                    stack.append((v, iter(adj[v])))
                    break
                low[u] = min(low[u], disc[v])
            else:
                stack.pop()
                order.append(u)
                if parent[u] >= 0:
                    low[parent[u]] = min(low[parent[u]], low[u])
    out: list = []
    for u in order:  # pasca-urut: subpohon u sudah terjumlah
        p = parent[u]
        if p < 0:
            continue
        k = pedge[u]
        if low[u] > disc[p] and _limited(isl, k):
            need = max(load[u] - hi[u], lo[u] - load[u], 0.0)
            lim = float(isl.ratings[k]) * thermal / 100.0
            if need > lim + P_EPS:
                out.append((_branch_label(*isl.branches[k]), need, lim))
        load[p] += load[u]
        lo[p] += lo[u]
        hi[p] += hi[u]
    return out


def _hint(isl: IslandPlan, p_lims: list, lims: tuple, mode: str) -> Optional[str]:
    """Penyebab tidak layak satu pulau (urutan spesifikasi), atau None bila tidak ada yang cocok."""
    v_min, v_max, thermal = lims
    load = sum(float(p) for _, p, _ in isl.loads)
    cap = sum(b for _, _, b in p_lims)
    if load > cap + P_EPS:
        return (f"beban melebihi kapasitas tersedia (beban {fm(load, 1)} MW, kapasitas tersedia {fm(cap, 1)} MW). "
                "Tambah pembangkit, turunkan beban, atau periksa ketersediaan dan tahun operasi pembangkit.")
    if mode == "ac" and v_min >= v_max:
        return (f"batas tegangan terlalu sempit (v min {fm(v_min, 3)} pu tidak di bawah v maks {fm(v_max, 3)} pu); "
                "longgarkan batas tegangan.")
    over = _bridge_overloads(isl, p_lims, thermal)
    if over:
        items = [f"{lab} sedikitnya {fm(need, 1)} MW, batas {fm(lim, 1)} MVA" for lab, need, lim in over]
        return (f"cabang tanpa jalur lain membebani lebih dari {fm(thermal, 0)} % rating pada dispatch mana pun, "
                f"karena beban di sisinya sudah melampaui rating: {_listed(items)}. Tambah kapasitas cabang atau "
                "pembangkit di sisi itu, atau longgarkan batas termal.")
    return None


# ------------------------------------------------------------------ verifikasi (§4, §7.3)
def _dispatch_case(isl: IslandPlan, elems: list, p_of: dict) -> tuple:
    """(pd, qd, pg) kasus pulau dengan dispatch hasil: beban daya konstan, P bus PV, injeksi sgen di bus PQ."""
    case = isl.case
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    pd, qd, pg = np.zeros(case.n), np.zeros(case.n), np.zeros(case.n)
    for d, p, q in isl.loads:
        pd[idx[d.bus]] += float(p)
        qd[idx[d.bus]] += float(q)
    for e in elems:
        i = idx[e.slot.bus]
        k = int(case.kind[i])
        if k == PQ:
            pd[i] -= p_of[e.slot.id]
            qd[i] -= e.qlo
        elif k == PV:
            pg[i] += p_of[e.slot.id]
    return pd, qd, pg


def _dc_flows(case, pinj: np.ndarray) -> np.ndarray:
    """Aliran daya aktif DC (MW, ujung f) untuk injeksi bersih per bus `pinj` (MW); bus slack menyeimbangkan."""
    from scipy import sparse
    from scipy.sparse.linalg import spsolve

    n, m = case.n, case.nbr
    if m == 0:
        return np.zeros(0)
    tap = np.where(case.tap == 0, 1.0, case.tap)
    b = 1.0 / (case.x * tap)
    rows = np.arange(m)
    cft = sparse.csr_matrix((np.r_[np.ones(m), -np.ones(m)], (np.r_[rows, rows], np.r_[case.f, case.t])), (m, n))
    bf = sparse.diags(b) @ cft
    bbus = (cft.T @ bf).tocsr()
    pfinj = -b * np.radians(case.shift)
    p = (pinj - case.gs) / case.base_mva - cft.T @ pfinj
    ref = int(np.flatnonzero(case.kind == REF)[0])
    keep = np.flatnonzero(np.arange(n) != ref)
    va = np.zeros(n)
    if len(keep):
        va[keep] = spsolve(bbus[keep][:, keep].tocsc(), p[keep])
    return (bf @ va + pfinj) * case.base_mva


def _verify(isl: IslandPlan, elems: list, gens: list, buses: list, mode: str, lims: tuple,
            pf: PowerFlowOptions) -> list:
    """Pelanggaran batas aliran daya native pada dispatch hasil OPF (teks), kosong bila lolos (§4)."""
    v_min, v_max, thermal = lims
    case = isl.case
    p_of = {g.id: g.p for g in gens}
    pd, qd, pg = _dispatch_case(isl, elems, p_of)
    out: list = []

    def loading_issues(pct: np.ndarray) -> None:
        if not math.isfinite(thermal):
            return
        for k in range(case.nbr):
            if _limited(isl, k) and pct[k] > thermal + LOADING_TOL:
                out.append(f"pembebanan {_branch_label(*isl.branches[k])} {fm(pct[k], 1)} % (batas {fm(thermal, 0)} %)")

    if mode == "dc":
        inj = pg - pd
        idx = {b: i for i, b in enumerate(case.bus_ids)}
        for e in elems:
            if int(case.kind[idx[e.slot.bus]]) == REF:
                inj[idx[e.slot.bus]] += p_of[e.slot.id]
        rating = np.array([r if r else np.nan for r in isl.ratings], dtype=float)
        loading_issues(np.abs(_dc_flows(case, inj)) / rating * 100.0)
        return out
    n = case.n
    vm_set = case.vm_set.copy()
    v0 = np.ones(n, dtype=complex)
    at = {b.id: b for b in buses}
    for i, b in enumerate(case.bus_ids):
        v0[i] = at[b].vm * np.exp(1j * math.radians(at[b].va))
        if int(case.kind[i]) != PQ:
            vm_set[i] = at[b].vm
    zero = np.zeros(n)
    vc = dataclasses.replace(case, pd=pd, qd=qd, pg=pg, vm_set=vm_set, pz=zero, qz=zero, pi=zero, qi=zero, qv=None)
    sol = solve_newton(vc, pf.tolerance, pf.max_iter, v0=v0)
    if not sol.converged:
        return ["aliran daya native pada dispatch hasil tidak konvergen"]
    V = sol.v
    vm = np.abs(V)
    for i in np.flatnonzero((vm < v_min - V_TOL) | (vm > v_max + V_TOL)):
        out.append(f"tegangan bus {code(case.bus_ids[i])} {fm(vm[i], 4)} pu (batas {fm(v_min, 3)}–{fm(v_max, 3)} pu)")
    adm = sol.admittance if sol.admittance is not None else build_admittance(vc)
    sf, st = branch_flows(vc, V, adm)
    loading_issues(branch_loading(isl, vc, sf, st))
    s = bus_injection(vc, V, adm)
    tol = PQ_TOL * case.base_mva
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    for i in np.flatnonzero(case.kind != PQ):
        regs = [e for e in elems if idx[e.slot.bus] == i]
        bus = code(case.bus_ids[i])
        q = float(s[i].imag + qd[i])
        qlo, qhi = sum(e.qlo for e in regs if e.q_free), sum(e.qhi for e in regs if e.q_free)
        if q < qlo - tol or q > qhi + tol:
            out.append(f"Q pembangkit bus {bus} {fm(q, 2)} Mvar (batas {fm(qlo, 2)} sampai {fm(qhi, 2)} Mvar)")
        if int(case.kind[i]) == REF:
            p = float(s[i].real + pd[i])
            plo, phi = sum(e.lo for e in regs), sum(e.hi for e in regs)
            if p < plo - tol or p > phi + tol:
                out.append(f"P bus slack {bus} {fm(p, 2)} MW (batas {fm(plo, 2)} sampai {fm(phi, 2)} MW)")
    return out


# ------------------------------------------------------------------ biaya dispatch model (§12.3)
def _model_cost(done: list, costs: dict, pf: PowerFlowOptions) -> Optional[float]:
    """Biaya/jam dispatch model saat ini pada kondisi OPF yang sama: aliran daya native kasus pulau (beban daya
    konstan, tap/shunt tersimpan), P slack dibagi seperti aliran daya (`slack_shares`). None bila ada pulau yang tidak
    konvergen. `done`: [(pulau, id pembangkit bus slack yang P-nya sudah dikurangkan dari beban)]."""
    total = 0.0
    for isl, netted in done:
        case = isl.case
        zero = np.zeros(case.n)
        c = dataclasses.replace(case, pd=case.pd + case.pz + case.pi, qd=case.qd + case.qz + case.qi, pz=zero,
                                qz=zero, pi=zero, qi=zero)
        sol = solve_newton(c, pf.tolerance, pf.max_iter, enforce_q=bool(pf.enforce_q_limits))
        if not sol.converged:
            return None
        ref = int(np.flatnonzero(c.kind == REF)[0])
        adm = sol.admittance if sol.admittance is not None else build_admittance(c)
        p_ref = float(bus_injection(c, sol.v, adm)[ref].real + c.pd[ref])
        shares = slack_shares(dataclasses.replace(
            isl, gens=[s for s in isl.gens if s.at_slack and s.id not in netted]))
        for s in isl.gens:
            p = p_ref * shares[s.id] if s.id in shares else float(s.p)
            c0, c1, c2 = costs[s.id][0]
            total += c0 + c1 * p + c2 * p * p
    return total


# ------------------------------------------------------------------ temuan dan asumsi
def _assumptions(opt: OpfOptions, lims: tuple, typical_used: bool, label: str) -> list:
    v_min, v_max, thermal = lims
    th = "tanpa batas" if not math.isfinite(thermal) else f"{fm(thermal, 0)} % rating"
    if opt.cond == "profile":
        cond = (f"{MODE_TEXT[opt.mode]} satu jam: {PROFILE_LABEL} {label}; beban = MW × pertumbuhan tahun × profil, "
                "sama dengan deret waktu jam itu; batas atas P PLTS/PLTB berprofil = MW × profil jam itu, pembangkit "
                "lain MW × ketersediaan.")
    else:
        cond = (f"{MODE_TEXT[opt.mode]} satu keadaan: {LEVEL_LABEL}, beban × level {fm(opt.pf.level, 2)}; batas atas P "
                "pembangkit = MW × ketersediaan, sama dengan aliran daya.")
    out = [
        cond,
        f"Batas tegangan semua bus {fm(v_min, 3)}–{fm(v_max, 3)} pu; batas pembebanan cabang {th} (daya semu); "
        "cabang tanpa rating tidak dibatasi.",
        "Tap OLTC dan langkah shunt ditahan pada nilai tersimpan model; kendali otomatis tidak dijalankan. Beban ZIP "
        "dihitung sebagai daya konstan.",
        "P semua pembangkit beroperasi dioptimalkan dalam [pmin, tersedia]; PLTS/PLTB dapat dikurangi sampai 0. "
        "Q dan V dioptimalkan hanya pada pembangkit di bus slack dan PV; pembangkit di bus PQ memakai Q yang sama "
        "dengan aliran daya (mode Q pf mengikuti P hasil, mode Q qv ditahan pada keadaan model).",
        "BESS tidak ikut dioptimalkan (P = 0).",
        f"Hasil diverifikasi dengan aliran daya native pada dispatch hasil (toleransi {fm(V_TOL, 3)} pu dan "
        f"{fm(LOADING_TOL, 1)} % pembebanan)"
        + ("; DC-OPF hanya diverifikasi untuk pembebanan daya aktif (pendekatan DC)." if opt.mode == "dc" else "."),
        "Biaya dispatch model dihitung dari aliran daya native dispatch model saat ini (pro rata atau kolom P, P slack "
        "dibagi seperti aliran daya) pada kondisi yang sama.",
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
def _ready_islands(plan: Plan) -> tuple:
    """([pulau yang dioptimalkan], [OPF02 untuk pulau lain yang tidak kosong]). Pulau dioptimalkan bila siap hitung
    dan bus slack-nya berpembangkit."""
    issues: list = []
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
    return ready, issues


def run_opf(net: Network, year: int, opt: Optional[OpfOptions] = None,
            cancel: Optional[Callable[[], bool]] = None,
            progress: Optional[Callable[[int, int], None]] = None):
    """OPF satu jam pada tahun varian `year` (`OpfResult`). Model tidak diubah. cancel() diperiksa sebelum setiap pulau
    dan setiap percobaan inisialisasi; bila True fungsi mengembalikan None. Jam profil di luar 0 sampai 8759:
    ValueError. `opt.cond` "period": `opf_period.run_opf_period` (`OpfPeriodResult`). `progress(selesai, jumlah)` hanya dipanggil
    pada periode."""
    t0 = time.perf_counter()
    opt = opt or OpfOptions()
    if opt.mode not in MODES:
        raise ValueError(f"mode OPF tidak dikenal: {opt.mode!r}")
    if opt.cond not in CONDS:
        raise ValueError(f"kondisi OPF tidak dikenal: {opt.cond!r}")
    if opt.cond == "period":
        from .opf_period import run_opf_period

        return run_opf_period(net, year, opt, cancel=cancel, progress=progress)
    if cancel is not None and cancel():
        return None
    lims = _limits(opt)
    pf = _pf_options(opt)
    hour_of: dict = {}  # indeks pulau -> (pulau jam itu, id pembangkit slack yang sudah dikurangkan dari beban)
    if opt.cond == "profile":
        h = peak_hour(net, year) if opt.hour is None else int(opt.hour)
        per = prepare_period(net, year, TimeSeriesOptions(start=h, hours=1, pf=pf, curtail=False))
        plan, plan_issues = per.plan, per.issues
        hour_of = {pr.isl.index: _hour_plan(pr, per.P[0]) for pr in per.preps}
        label = f"{hour_label(year, h)} (jam ke-{fm(h)}{', beban puncak' if opt.hour is None else ''})"
    else:
        plan = build_plan(net, year, pf, run_controls=False)
        plan_issues = plan.issues
        label = f"{LEVEL_LABEL} {fm(opt.pf.level * 100, 0)} %"
    res = OpfResult("failed", opt.mode, year, label, model_hash=model_hash(net), options=asdict(opt),
                    currency=net.currency or "USD")
    gm = {g.id: g for g in net.gens}
    ready, issues = _ready_islands(plan)

    costs = {s.id: gen_cost(gm[s.id]) for isl in ready for s in isl.gens}
    res.assumptions = _assumptions(opt, lims, any(t for _, t in costs.values()), label)
    if plan.blocked:
        res.issues = _sorted_issues(issues + plan_issues)
        res.elapsed_s = time.perf_counter() - t0
        return res
    concave = [gid for gid, ((_, _, c2), _) in costs.items() if c2 < 0]
    if concave:
        issues.append(_issue(
            "OPF09", RULES["OPF09"][1],
            f"c2 negatif pada {fm(len(concave))} pembangkit: {_listed(concave)}. Biaya tidak cembung tidak dapat "
            "dioptimalkan dengan andal; perbaiki c2 (≥ 0) lalu jalankan ulang.", "gen", concave[0]))
        res.issues = _sorted_issues(issues + plan_issues)
        res.elapsed_s = time.perf_counter() - t0
        return res

    typ = plan.typicals if plan.typicals is not None else Typicals()
    qlog = TypicalLog()
    failed = infeasible = checked = False
    done: list = []  # [(pulau kondisi jam, id slack terkurang)] yang teroptimalkan
    try:
        for base in ready:
            if cancel is not None and cancel():
                return None
            isl, netted = hour_of.get(base.index, (base, set()))
            ref = _ref_bus(isl)
            names = _island_names(isl, plan)

            def opf01(text: str) -> None:
                issues.append(_issue("OPF01", f"{RULES['OPF01'][1]}: pulau {code(ref)}", f"Pulau {names}: {text}",
                                     "bus", ref))

            p_lims = [(s, *_p_limits(s, gm[s.id])) for s in isl.gens]
            load = sum(float(p) for _, p, _ in isl.loads)
            if load > sum(b for _, _, b in p_lims) + P_EPS:  # pasti tidak layak: pemecah tidak dijalankan
                infeasible = True
                opf01(_hint(isl, p_lims, lims, opt.mode))
                continue
            with pp_net.quiet():
                ppn, elems = _island_net(isl, net, plan, gm, costs, lims, typ, qlog)
                init, errors = _solve(ppn.net, opt.mode, cancel)
                rounds = 0
                while init is not None and opt.mode == "ac" and rounds < PF_Q_ROUNDS and _pf_q_update(ppn.net, elems):
                    rounds += 1
                    init, errors = _solve(ppn.net, opt.mode, cancel)
                if init is None:
                    hint = _hint(isl, p_lims, lims, opt.mode)
                    if hint is not None:
                        infeasible = True
                        opf01(hint)
                        continue
                    failed = True
                    tried = "inisialisasi pf, flat, dan dc" if opt.mode == "ac" else "DC-OPF"
                    issues.append(_issue(
                        "OPF08", f"{RULES['OPF08'][1]}: pulau {code(ref)}",
                        f"Pemecah pandapower tidak konvergen pada pulau {names} ({tried}). "
                        f"Pesan asli pandapower: {'; '.join(errors)}.", "bus", ref))
                    opf01(f"tidak ada penyebab pasti yang terdeteksi (beban dan kapasitas, batas tegangan, cabang "
                          f"tanpa jalur lain); kemungkinan {FALLBACK_HINT}.")
                    continue
                gens, buses, branches, bindings, loss = _read(isl, ppn, elems, costs, opt.mode, lims)
            bad = _verify(isl, elems, gens, buses, opt.mode, lims, pf)
            if bad:
                checked = True
                issues.append(_issue(
                    "OPF07", f"{RULES['OPF07'][1]}: pulau {code(ref)}",
                    f"Aliran daya native pada dispatch hasil OPF di pulau {names} melanggar batas: {_listed(bad)}. "
                    "Hasil perlu diperiksa sebelum diterapkan.", "bus", ref))
                hint = _hint(isl, p_lims, lims, opt.mode)
                if hint is not None:
                    opf01(hint)
            done.append((isl, netted))
            res.gens += gens
            res.buses += buses
            res.branches += branches
            res.bindings += bindings
            res.loss_mw += loss
            res.load_mw += load
    except _Cancelled:
        return None

    _model_issues(ready, gm, costs, opt, issues)
    res.bindings.sort(key=lambda b: -abs(b.mu))
    res.gen_mw = sum(g.p for g in res.gens)
    if infeasible:
        res.status = "infeasible"
    elif failed or not done:
        res.status = "failed"
    else:
        res.status = "check" if checked else "optimal"
    if res.status in ("optimal", "check"):
        res.cost = sum(g.cost for g in res.gens)
        res.model_cost = _model_cost(done, costs, pf)
    res.issues = _sorted_issues(issues + plan_issues)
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

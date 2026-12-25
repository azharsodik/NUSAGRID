"""Aliran daya tiga fasa tak seimbang.

Rencana hitungnya sama dengan aliran daya seimbang (`convert.build_plan`): pulau, bus slack, tipe bus,
pembagian beban pembangkit, pertumbuhan beban, dan tingkat beban. Bedanya hanya pada beban, yang dibagi per
fasa menurut kolom Fasa A, B, dan C (%) pada lembar Beban; ketiganya kosong berarti seimbang. Karena itu,
pada beban seimbang hasil fasa A sama dengan hasil aliran daya seimbang mesin native (diuji).

Dua mesin:
  native      (bawaan) `unbalanced_native.solve_unbalanced`: Newton-Raphson ketiga jaringan urutan sekaligus.
  pandapower  `runpp_3ph`, dipertahankan sebagai pembanding; perilakunya yang perlu ditangani dicatat di bawah
              (AUX_Z_PU, X2_SHUNT) dan pada docs/Catatan-Desain.md bagian 4.9.

Kode temuan (selain PF01 sampai PF06 dan PF09 dari rencana hitung):
  UB01 alarm    pembagian fasa beban tidak valid (perhitungan diblokir)
  UB02 caution  pembagian fasa beban tidak berjumlah 100 % dan dinormalkan
  UB03 info     elemen memakai nilai tipikal
  UB04 alarm    perhitungan tidak konvergen atau gagal pada sebuah pulau
  UB05 caution  ketidakseimbangan tegangan di atas batas
  UB06 caution/alarm  tegangan fasa di luar batas
  UB07 caution/alarm  pembebanan fasa saluran atau trafo
  UB08 info     bagian jaringan urutan nol tanpa pentanahan (mesin native)
  UB09 alarm    pulau berisi trafo tiga belitan (tidak dihitung)

Topologi: rencana hitung memakai reduksi topologi aliran daya seimbang (`Plan.topo`), jadi saklar didukung; bus yang
digabung saklar mendapat salinan hasil bus wakilnya. Pulau berisi trafo tiga belitan tidak dihitung (UB09) sampai
model urutan negatif dan nol belitannya tersedia.
"""
from __future__ import annotations

import dataclasses
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import numpy as np

from ..core.model import Network, has_zip, pos
from ..core.validate import Issue
from ..fmt import code, fm
from .convert import build_plan, island_trafo3s, model_buses, trafo_vkr
from .native import solve_newton
from .postprocess import model_hash, status_loading, status_voltage, topology_issue_refs
from .pp_net import (
    PPNet, add_bus, add_line, add_trafo, empty, grid_sk, line_zero, machine_sn, machine_xdss, quiet, source_sk,
    trafo_zero,
)
from .pp_pf import trafo_args
from .schema import PV, PQ, ZIP_CONSTANT_NOTE, EngineError, PowerFlowOptions
from .shortcircuit import available
from .typical import GRID_TYPES, INVERTER_TYPES, TypicalLog, Typicals
from .unbalanced_native import C, UBCase, branch_currents, phase_voltages, solve_with_continuation

PHASES = ("a", "b", "c")
NATIVE_VERSION = "1.0"

RULES = {
    "UB01": ("alarm", "Pembagian fasa beban tidak valid"),
    "UB02": ("caution", "Pembagian fasa beban dinormalkan"),
    "UB03": ("info", "Elemen memakai nilai tipikal"),
    "UB04": ("alarm", "Aliran daya tak seimbang tidak konvergen"),
    "UB05": ("caution", "Ketidakseimbangan tegangan di atas batas"),
    "UB06": ("caution", "Tegangan fasa di luar batas"),
    "UB07": ("caution", "Pembebanan fasa saluran atau trafo"),
    "UB08": ("info", "Jaringan urutan nol tanpa pentanahan"),
    "UB09": ("alarm", "Trafo tiga belitan belum didukung pada aliran daya tak seimbang"),
}

VALIDATION = (
    "Diuji: pada beban seimbang tegangan fasa A sama dengan aliran daya seimbang mesin native; pada beban tak "
    "seimbang hasil mesin native sama dengan penyelesaian mandiri dalam koordinat fasa dan dengan pandapower "
    "runpp_3ph pada jaringan yang dimodelkan sama, dan neraca daya per fasa terpenuhi."
)


@dataclass
class UnbalancedOptions:
    pf: PowerFlowOptions = field(default_factory=PowerFlowOptions)
    vuf_limit_pct: float = 2.0  # batas ketidakseimbangan tegangan (urutan negatif / positif), lazim 2 %
    share_tolerance_pct: float = 0.5  # selisih jumlah pembagian fasa dari 100 % yang masih diterima tanpa temuan
    typicals: Typicals = field(default_factory=Typicals)


@dataclass
class UBBusResult:
    id: str
    name: str
    kv: float
    island: int
    vm_pu: tuple  # (a, b, c)
    va_deg: tuple
    vuf_pct: float  # ketidakseimbangan tegangan
    status: str


@dataclass
class UBBranchResult:
    kind: str  # line | trafo
    id: str
    a: str
    b: str
    i_ka: tuple  # arus fasa (a, b, c) di ujung pengirim (saluran) atau sisi tegangan tinggi (trafo)
    i_n_ka: Optional[float]  # arus netral (saluran)
    loading_pct: tuple  # pembebanan per fasa
    loss_mw: float  # rugi aktif ketiga fasa
    status: str
    rated: bool = True  # False: rating belum diisi, pembebanan tidak dinilai (loading_pct berisi nol)

    def loading_max(self) -> float:
        return max(self.loading_pct)


@dataclass
class UnbalancedResult:
    status: str  # ok | partial | blocked
    year: int
    level: float
    buses: dict = field(default_factory=dict)
    branches: dict = field(default_factory=dict)  # kunci 'jenis:id'
    issues: list = field(default_factory=list)
    typical: list = field(default_factory=list)
    unsolved_buses: list = field(default_factory=list)
    islands: list = field(default_factory=list)  # [{index, bus_ids, status, message}]
    load_mw: dict = field(default_factory=dict)  # jumlah beban per fasa yang dihitung
    meta: dict = field(default_factory=dict)

    def max_vuf(self) -> Optional[UBBusResult]:
        return max(self.buses.values(), key=lambda b: b.vuf_pct) if self.buses else None


def phase_shares(load, tol_pct: float) -> tuple:
    """(bagian a, b, c dengan jumlah 1, temuan atau None). Ketiganya kosong = seimbang."""
    vals = (load.pa, load.pb, load.pc)
    if all(v is None for v in vals):
        return (1 / 3, 1 / 3, 1 / 3), None
    label = f"Beban {code(load.id)}"
    if any(v is None for v in vals) or any(v < 0 for v in vals) or sum(vals) <= 0:
        return None, Issue(
            "alarm", "UB01", f"{label}: pembagian fasa tidak valid",
            "Isi ketiga kolom Fasa A, B, dan C (%) dengan angka tidak negatif yang berjumlah 100, atau kosongkan "
            "ketiganya untuk beban seimbang.",
            "load", load.id,
        )
    total = float(sum(vals))
    shares = tuple(float(v) / total for v in vals)
    if abs(total - 100.0) > tol_pct:
        return shares, Issue(
            "caution", "UB02", f"{label}: pembagian fasa berjumlah {fm(total, 1)} %",
            "Dinormalkan menjadi " + " / ".join(fm(s * 100, 1) for s in shares) + " %.",
            "load", load.id,
        )
    return shares, None


ENGINES = ("native", "pandapower")


def run_unbalanced(
    net: Network,
    year: int,
    options: Optional[UnbalancedOptions] = None,
    now: Optional[datetime] = None,
    engine: str = "native",
) -> UnbalancedResult:
    """Hitung aliran daya tak seimbang semua pulau pada varian `year`. Model tidak diubah.

    engine: "native" (bawaan, Newton-Raphson ketiga urutan sekaligus) atau "pandapower" (runpp_3ph, pembanding).
    """
    if engine not in ENGINES:
        raise ValueError(f"Mesin tak seimbang tidak dikenal: {engine}")
    if engine == "pandapower" and not available():
        raise EngineError("Mesin pandapower tidak terpasang. Pasang dengan: pip install pandapower")

    opt = options or UnbalancedOptions()
    pfo = opt.pf
    plan = build_plan(net, year, pfo, typicals=opt.typicals, run_controls=False)  # tanpa kontrol otomatis
    res = UnbalancedResult("ok", year, pfo.level)
    res.issues.extend(plan.issues)

    shares: dict = {}
    for d in net.loads:
        s, issue = phase_shares(d, opt.share_tolerance_pct)
        if issue is not None:
            res.issues.append(issue)
        shares[d.id] = s
    if plan.blocked or any(i.rule == "UB01" for i in res.issues):
        res.status = "blocked"
        res.unsolved_buses = sorted(b.id for b in net.buses if b.cod <= year)
        res.meta = _meta(net, year, opt, engine, now, len(plan.topo.opened))
        return res

    topo = plan.topo
    ctx = _Ctx(topo.net, opt, shares, f_hz=plan.f_hz)  # model hitung: elemen pulau merujuk bus di sini
    totals = {p: 0.0 for p in PHASES}
    for isl in plan.islands:
        entry = {"index": isl.index, "bus_ids": model_buses(isl.bus_ids, topo), "status": isl.status, "message": ""}
        res.islands.append(entry)
        if isl.status != "ready":
            if isl.status != "empty":
                res.unsolved_buses.extend(entry["bus_ids"])
            continue
        t3 = island_trafo3s(isl.bus_ids, topo)
        if t3:
            _unsupported(res, entry, t3)
            continue
        for d, p, _q in isl.loads:
            for ph, share in zip(PHASES, shares[d.id]):
                totals[ph] += p * share
        try:
            if engine == "native":
                _island_native(res, ctx, isl, entry)
            else:
                _island_pandapower(res, ctx, isl, entry)
        except Exception as exc:  # kegagalan numerik tidak boleh menjatuhkan aplikasi
            _fail(res, isl, entry, engine, str(exc))

    if topo.members:
        _expand_members(res, net, topo)
    if topo.members or topo.stars:
        res.issues = topology_issue_refs(res.issues, topo)
    res.load_mw = totals
    res.typical = ctx.log.items()
    for u in res.typical:
        res.issues.append(
            Issue("info", "UB03", f"{u.label} memakai nilai tipikal", "Data kosong diisi nilai tipikal: " + ", ".join(u.fields) + ".", u.kind, u.id)
        )
    if res.unsolved_buses:
        res.status = "partial"
    res.meta = _meta(net, year, opt, engine, now, len(topo.opened))
    return res


@dataclass
class _Ctx:
    """Data bersama selama satu perhitungan."""

    net: Network
    opt: UnbalancedOptions
    shares: dict
    log: TypicalLog = field(default_factory=TypicalLog)
    f_hz: float = 50.0  # frekuensi sistem dari rencana hitung (pengisian saluran)

    def __post_init__(self) -> None:
        self.bm = self.net.bus_map()
        self.kv_of = {b.id: float(b.kv) for b in self.net.buses}
        self.gen_of = {g.id: g for g in self.net.gens}


def _unsupported(res: UnbalancedResult, entry: dict, t3: list) -> None:
    """Pulau berisi trafo tiga belitan: tidak dihitung (UB09)."""
    ids = ", ".join(t3)
    entry["status"] = "unsupported"
    entry["message"] = f"Berisi trafo 3 belitan {ids}; belum didukung pada aliran daya tak seimbang."
    res.unsolved_buses.extend(entry["bus_ids"])
    names = ", ".join(code(b) for b in entry["bus_ids"])
    res.issues.append(
        Issue("alarm", "UB09", f"Pulau dengan trafo 3 belitan {ids} tidak dihitung: {names}",
              "Model urutan negatif dan nol trafo tiga belitan belum tersedia pada aliran daya tak seimbang; pulau ini "
              "tidak dihitung.", "trafo3", t3[0])
    )


def _expand_members(res: UnbalancedResult, net: Network, topo) -> None:
    """Bus anggota (digabung saklar) mendapat salinan hasil bus wakilnya dengan id, nama, dan kV sendiri, tepat
    sesudah wakilnya; cabang dilaporkan dengan ujung model asli."""
    bm = net.bus_map()
    out: dict = {}
    for bid, r in res.buses.items():
        out[bid] = r
        for m in topo.members.get(bid, ()):
            if m != bid:
                out[m] = dataclasses.replace(r, id=m, name=bm[m].nm, kv=float(bm[m].kv))
    res.buses = out
    own = {f"{kind}:{e.id}": (e.a, e.b) for kind, e in net.links()}
    for key, br in res.branches.items():
        if key in own and own[key] != (br.a, br.b):
            res.branches[key] = dataclasses.replace(br, a=own[key][0], b=own[key][1])


def _fail(res: UnbalancedResult, isl, entry: dict, engine: str, message: str) -> None:
    entry["status"] = "not_converged"
    entry["message"] = message
    res.unsolved_buses.extend(entry["bus_ids"])
    names = ", ".join(code(b) for b in entry["bus_ids"])
    hint = (
        "Kurangi ketidakseimbangan beban (pindahkan sebagian beban ke fasa lain), perkuat jaringan, atau periksa "
        "pelanggaran pada aliran daya seimbang."
        if engine == "native"
        else "Iterasi urutan negatif dan nol pandapower dapat divergen pada titik operasi yang tertekan; coba mesin native."
    )
    res.issues.append(
        Issue("alarm", "UB04", f"Aliran daya tak seimbang gagal pada pulau {names}",
              f"{'Mesin native' if engine == 'native' else 'pandapower'}: {message} {hint}", "bus", isl.bus_ids[0])
    )


# ------------------------------------------------------------------ mesin native
def build_ub_case(ctx: _Ctx, isl) -> UBCase:
    """Kasus tak seimbang satu pulau: urutan positif dari rencana aliran daya seimbang, ditambah beban per fasa,
    sumber urutan negatif dan nol, dan impedansi urutan nol cabang."""
    typ, log = ctx.opt.typicals, ctx.log
    case = isl.case
    base = case.base_mva
    n, m = case.n, case.nbr
    idx = {b: i for i, b in enumerate(case.bus_ids)}

    s_load = np.zeros((n, 3), dtype=complex)
    for d, p, q in isl.loads:
        s_load[idx[d.bus]] += np.asarray(ctx.shares[d.id]) * complex(p, q)
    s_gen = np.zeros(n, dtype=complex)
    y2 = np.zeros(n, dtype=complex)
    y0 = np.zeros(n, dtype=complex)
    for s in isl.gens:
        i = idx[s.bus]
        if isl.kinds[s.bus] == PQ and s.p:
            s_gen[i] += s.p
        g = ctx.gen_of[s.id]
        kv = ctx.kv_of[s.bus]
        if g.tp in GRID_TYPES:
            a2, a0 = _grid_admittance(grid_sk(g, kv, typ, log), base, typ)
        elif g.tp in INVERTER_TYPES:
            continue  # arus seimbang: tanpa jalur urutan negatif dan nol
        else:
            sn = machine_sn(g, typ, log)
            xdss = machine_xdss(g, typ, log)
            log.add("gen", g.id, g.nm, "trafo step-up")
            a2 = 1.0 / (1j * (xdss + typ.gsu_vk / 100.0) * base / sn)
            a0 = 1.0 / (complex(typ.gsu_vkr, typ.gsu_vk) / 100.0 * base / sn)
        y2[i] += a2
        y0[i] += a0
    if not np.any(y2):
        slack = isl.slack
        a2, a0 = _grid_admittance(typ.grid_sk(ctx.kv_of[slack]), base, typ)
        y2[idx[slack]] += a2
        y0[idx[slack]] += a0
        log.add("bus", slack, f"Bus {code(slack)} (slack)", 'Sk" sumber ekuivalen')

    z0 = np.full(m, np.nan, dtype=complex)
    y0f = np.zeros(m, dtype=complex)
    y0t = np.zeros(m, dtype=complex)
    for k, (kind, e) in enumerate(isl.branches):
        if kind == "line":
            r0, x0 = line_zero(e, typ, log)
            zb = ctx.kv_of[e.a] ** 2 / base
            z0[k] = complex(r0, x0) * e.len / e.ckt / zb
            continue
        vkr, typical = trafo_vkr(e, typ)  # sama dengan urutan positif pada rencana aliran daya seimbang
        if typical:
            log.add("trafo", e.id, f"Trafo {e.id}", "Vkr")
        vg, vk0, vkr0 = trafo_zero(e, vkr, typ, log)
        hv_is_f = isl.trafo_meta[k][0]  # ujung f trafo pada kasus adalah sisi tap
        hv, lv = winding_grounding(vg)
        if hv is None:
            log.add("trafo", e.id, f"Trafo {e.id}", "vector group")
            hv, lv = winding_grounding(typ.trafo_vector_group)
        # Model T urutan nol, sama dengan pandapower (dan hubung singkat): impedansi bocor Zk0 dibagi si0_hv_partial
        # ke sisi HV dan sisanya ke LV; impedansi magnetisasi urutan nol Zm0 = mag0 x |Zk0| (reaktif) ke tanah di
        # titik tengah.
        zsc = vk0 / 100.0 * base / float(e.mva)
        rsc = vkr0 / 100.0 * base / float(e.mva)
        zk = complex(rsc, math.sqrt(max(zsc * zsc - rsc * rsc, 0.0)))
        z_hv = typ.trafo_si0_hv_partial * zk
        z_lv = (1.0 - typ.trafo_si0_hv_partial) * zk
        z_m = 1j * zsc * typ.trafo_mag0_percent / 100.0
        y_hv_end, y_lv_end = (y0f, y0t) if hv_is_f else (y0t, y0f)
        if hv == "grounded" and lv == "grounded":
            # T ke pi: seri ZAB dan shunt di kedua ujung
            s = z_hv * z_lv + z_lv * z_m + z_hv * z_m
            z0[k] = s / z_m
            y_hv_end[k] = z_lv / s
            y_lv_end[k] = z_hv / s
        elif hv == "grounded" and lv == "delta":
            # belitan delta menghubungsingkatkan kaki LV: dari HV terlihat Z_hv + (Z_lv // Zm0)
            y_hv_end[k] = 1.0 / (z_hv + z_lv * z_m / (z_lv + z_m))
        elif hv == "delta" and lv == "grounded":
            y_lv_end[k] = 1.0 / (z_lv + z_hv * z_m / (z_hv + z_m))
        # selain itu terbuka pada urutan nol
    return UBCase(case, s_load, s_gen, y2, y0, z0, y0f, y0t)


def _grid_admittance(sk: float, base: float, typ: Typicals) -> tuple:
    """Admitansi urutan negatif dan nol jaringan luar: |Z1| = c x basis / Sk" (c = 1,1, IEC 60909)."""
    z1 = GRID_C * base / sk
    x1 = z1 / math.sqrt(1 + typ.grid_rx**2)
    r1 = typ.grid_rx * x1
    x0 = typ.grid_x0x * x1
    r0 = typ.grid_r0x0 * x0
    return 1.0 / complex(r1, x1), 1.0 / complex(r0, x0)


GRID_C = 1.1


def winding_grounding(vg: str) -> tuple:
    """('grounded' | 'delta' | 'open', sama untuk sisi tegangan rendah) dari vector group seperti YNd atau Dyn.
    Bintang tanpa N dan zigzag tanpa N dianggap terbuka pada urutan nol. (None, None) bila tidak dikenali."""
    mt = re.fullmatch(r"(YN|Y|D|ZN|Z)(yn|y|d|zn|z)", str(vg).strip())
    if not mt:
        return None, None

    def side(s: str) -> str:
        s = s.lower()
        return "grounded" if s.endswith("n") else "delta" if s == "d" else "open"

    return side(mt.group(1)), side(mt.group(2))


def _island_native(res: UnbalancedResult, ctx: _Ctx, isl, entry: dict) -> None:
    pfo = ctx.opt.pf
    ucase = build_ub_case(ctx, isl)
    bal = solve_newton(isl.case, pfo.tolerance, pfo.max_iter)
    v1 = bal.v if bal.converged else None
    raw = solve_with_continuation(ucase, pfo.tolerance, pfo.max_iter, v1_init=v1)
    if not raw.converged:
        entry["lam"] = raw.lam
        msg = raw.message
        if 0 < raw.lam < 1:
            vm = np.abs(phase_voltages(raw.v012))
            p, i = np.unravel_index(int(np.argmin(vm)), vm.shape)
            msg += (f" Pada batas itu tegangan terendah fasa {PHASES[p].upper()} bus {code(isl.case.bus_ids[i])} "
                    f"{fm(float(vm[p, i]), 2)} pu.")
        _fail(res, isl, entry, "native", msg)
        return
    entry["status"] = "solved"
    entry["iterations"] = raw.iterations
    entry["residual"] = raw.residual
    if raw.continuation:
        entry["message"] = raw.message
    case = isl.case
    v012 = raw.v012
    v_abc = phase_voltages(v012)
    with np.errstate(divide="ignore", invalid="ignore"):
        vuf = np.where(np.abs(v012[1]) > 0, np.abs(v012[2]) / np.abs(v012[1]) * 100.0, 0.0)
    for i, bid in enumerate(case.bus_ids):
        vm = tuple(float(abs(v_abc[p, i])) for p in range(3))
        va = tuple(float(np.degrees(np.angle(v_abc[p, i]))) for p in range(3))
        _add_bus(res, ctx, isl, bid, vm, va, float(vuf[i]))
    if np.any(raw.floating0):
        floating = [case.bus_ids[i] for i in np.flatnonzero(raw.floating0)]
        res.issues.append(
            Issue("info", "UB08", "Jaringan urutan nol tanpa pentanahan: " + ", ".join(code(b) for b in floating),
                  "Bagian jaringan ini tidak punya jalur arus urutan nol ke tanah (mis. di belakang belitan delta). "
                  "Beban di sana dihitung sebagai bintang tak ditanahkan: daya total tetap, tegangan fasa diukur "
                  "terhadap titik netral jaringan.", "bus", floating[0])
        )
    if case.nbr == 0:
        return
    i_f, i_t = branch_currents(ucase, v012)
    base = case.base_mva
    for k, (kind, e) in enumerate(isl.branches):
        f, t = case.f[k], case.t[k]
        ia_f = C.T @ i_f[:, k]
        ia_t = C.T @ i_t[:, k]
        # arus dilaporkan pada ujung pengirim saluran dan sisi tegangan tinggi trafo
        end_f = kind == "line" or isl.trafo_meta[k][0]
        ia, kv = (ia_f, case.base_kv[f]) if end_f else (ia_t, case.base_kv[t])
        ibase = base / (math.sqrt(3) * kv)
        i_ka = tuple(float(abs(x) * ibase) for x in ia)
        i_n = float(abs(3 * (i_f[0, k] if end_f else i_t[0, k])) * ibase) if kind == "line" else None
        rating = isl.ratings[k]
        if rating:
            load = tuple(float(max(abs(ia_f[p]), abs(ia_t[p])) * base / rating * 100.0) for p in range(3))
        else:
            load = (0.0, 0.0, 0.0)
        loss = float(sum((v012[s, f] * np.conj(i_f[s, k]) + v012[s, t] * np.conj(i_t[s, k])).real for s in range(3)) * base)
        _branch(res, kind, e, i_ka, i_n, load, loss, pfo.limits, rated=bool(rating))


# ------------------------------------------------------------------ mesin pandapower (pembanding)
def _island_pandapower(res: UnbalancedResult, ctx: _Ctx, isl, entry: dict) -> None:
    import pandapower as pp

    pfo, typ, log = ctx.opt.pf, ctx.opt.typicals, ctx.log
    bm, kv_of, gen_of, shares = ctx.bm, ctx.kv_of, ctx.gen_of, ctx.shares
    if True:
        ppn = PPNet(empty(pfo.base_mva, ctx.f_hz))
        for b in isl.bus_ids:
            add_bus(ppn, bm[b])
        for kind, e in isl.branches:
            if kind == "line":
                add_line(ppn, e, typ, log, zero_seq=True)
                continue
            # data trafo lengkap sama dengan aliran daya seimbang (pp_pf) dan kasus native: sisi tinggi menurut
            # rating, rating belitan, tap, magnetisasi, dan geser fasa
            a = trafo_args(e, bm, typ)
            add_trafo(
                ppn, e, kv_of, typ, log,
                vkr_typical=True,
                zero_seq=True,
                hv=a["hv"],
                vn_kv=(a["vn_hv_kv"], a["vn_lv_kv"]),
                tap=a["tap"],
                pfe_kw=a["pfe_kw"],
                i0_percent=a["i0_percent"],
                shift_degree=a["shift_degree"],
            )
        # bus slack: jaringan luar dengan impedansi sumber ekuivalen dari pembangkit pada bus itu
        slack = isl.slack
        vset_of = dict(zip(isl.case.bus_ids, (float(v) for v in isl.case.vm_set)))  # setpoint dari rencana seimbang
        sk = sum(source_sk(gen_of[s.id], kv_of[slack], typ, log) for s in isl.gens if s.bus == slack)
        if sk <= 0:
            sk = typ.grid_sk(kv_of[slack])
            log.add("bus", slack, f"Bus {code(slack)} (slack)", 'Sk" sumber ekuivalen')
        pp.create_ext_grid(
            ppn.net, ppn.idx_of[slack], vm_pu=vset_of[slack], va_degree=0.0, name=slack,
            s_sc_max_mva=sk, s_sc_min_mva=sk * typ.grid_sk_min_ratio,
            rx_max=typ.grid_rx, rx_min=typ.grid_rx, x0x_max=typ.grid_x0x, x0x_min=typ.grid_x0x,
            r0x0_max=typ.grid_r0x0, r0x0_min=typ.grid_r0x0,
        )
        # pembangkit: bus PV memegang tegangan (satu gen per bus), bus PQ menginjeksi daya aktif pada faktor daya 1
        pv_p: dict = {}
        for s in isl.gens:
            if s.at_slack:
                continue
            kind = isl.kinds[s.bus]
            if kind == PV:
                pv_p[s.bus] = pv_p.get(s.bus, 0.0) + s.p
            elif kind == PQ and s.p:
                # asymmetric_sgen, bukan sgen: runpp_3ph pandapower 3.5.6 mengabaikan sgen biasa (diuji)
                third = s.p / 3.0
                pp.create_asymmetric_sgen(
                    ppn.net, ppn.idx_of[s.bus], p_a_mw=third, p_b_mw=third, p_c_mw=third,
                    q_a_mvar=0.0, q_b_mvar=0.0, q_c_mvar=0.0, name=s.id,
                )
        for b, p in pv_p.items():
            pp.create_gen(ppn.net, ppn.idx_of[b], p_mw=p, vm_pu=vset_of[b], name=b)
            # jalur urutan negatif mesin sinkron (lihat X2_SHUNT)
            sk_b = sum(
                source_sk(gen_of[s.id], kv_of[b], typ, log)
                for s in isl.gens
                if s.bus == b and not s.at_slack and gen_of[s.id].tp not in INVERTER_TYPES
            )
            if sk_b > 0:
                pp.create_shunt(ppn.net, ppn.idx_of[b], q_mvar=sk_b, p_mw=0.0, name=f"{b}:X2")
        voltage_held = {slack} | set(pv_p)
        aux: dict = {}

        def load_bus(bid: str) -> int:
            """Bus tempat beban dan shunt dipasang. Pada bus slack dan PV dipakai bus bantu (lihat AUX_Z_PU)."""
            if bid not in voltage_held:
                return ppn.idx_of[bid]
            if bid not in aux:
                aux[bid] = _aux_bus(pp, ppn, bid, kv_of[bid], pfo.base_mva)
            return aux[bid]

        # beban per fasa
        for d, p, q in isl.loads:
            sa, sb, sc_ = shares[d.id]
            pp.create_asymmetric_load(
                ppn.net, load_bus(d.bus),
                p_a_mw=p * sa, p_b_mw=p * sb, p_c_mw=p * sc_,
                q_a_mvar=q * sa, q_b_mvar=q * sb, q_c_mvar=q * sc_, name=d.id,
            )
        # kapasitor: shunt reaktif tetap (Mvar pada 1 pu), sama dengan aliran daya seimbang
        case = isl.case
        for i, bid in enumerate(case.bus_ids):
            if case.bs[i]:
                pp.create_shunt(ppn.net, load_bus(bid), q_mvar=-float(case.bs[i]), p_mw=0.0)

        if len(ppn.net.line) + len(ppn.net.trafo) == 0:
            # pulau satu bus tanpa beban: tidak ada yang dihitung, tegangan sama dengan setpoint
            entry["status"] = "solved"
            v = vset_of[slack]
            for bid in isl.bus_ids:
                _add_bus(res, ctx, isl, bid, (v, v, v), (0.0, -120.0, 120.0), 0.0)
            return
        try:
            with quiet():
                pp.runpp_3ph(ppn.net, max_iteration=max(pfo.max_iter, 30))
        except Exception as exc:  # pesan asli pandapower hanya ke log pulau, tidak ke temuan
            entry["log"] = [f"Pesan asli pandapower: {type(exc).__name__}: {exc}".strip()]
            _fail(res, isl, entry, "pandapower", "perhitungan tidak konvergen.")
            return
        # pandapower 3.5.6 dapat menandai konvergen padahal seluruh hasilnya NaN, atau konvergen ke titik tak fisik
        # (mis. satu bus ~0 pu pada vset 1,035 di model contoh, sementara mesin native konvergen ke ~0,90 pu); diuji
        bad = _implausible(ppn)
        if not ppn.net.converged or bad:
            _fail(res, isl, entry, "pandapower", bad or "perhitungan tidak konvergen.")
            return
        entry["status"] = "solved"
        _collect(res, ctx, ppn, isl)


# Impedansi penghubung bus bantu (per-unit basis studi). pandapower 3.5.6 `runpp_3ph` salah menghitung beban
# yang terpasang langsung pada bus jaringan luar (slack) atau bus generator (PV): beban asimetris diabaikan dan
# beban simetris terhitung berlipat; sgen biasa juga diabaikan di mana pun (diuji pada
# tests/test_engine_unbalanced.py, kelompok tes "batasan pandapower"). Beban dan shunt pada bus itu
# karena itu dipasang pada bus bantu yang terhubung lewat impedansi sangat kecil; galat tegangannya pada
# beban ratusan MW berorde 1e-5 pu.
AUX_Z_PU = 1e-5

# X2_SHUNT: runpp_3ph pandapower 3.5.6 hanya memberi impedansi urutan negatif pada jaringan luar (slack);
# generator pada bus PV tidak punya jalur urutan negatif, sehingga seluruh arus tak seimbang dipaksa kembali
# ke slack dan ketidakseimbangan tegangan di dekat pembangkit terlalu besar (dan iterasinya mudah divergen).
# Mesin sinkron pada bus PV karena itu diberi reaktor shunt sebesar Sk" mesin (Sn / (X"d + Vk trafo step-up),
# sama dengan model hubung singkat) di busnya. Pada urutan positif daya reaktif reaktor dipasok generator yang
# memegang tegangan bus, jadi tegangan urutan positif tidak berubah; pada urutan negatif reaktor itu menjadi
# impedansi X2 mesin. Inverter tidak diberi jalur karena menginjeksi arus seimbang.


# Rentang tegangan fasa yang dianggap wajar untuk hasil pandapower. Di luar rentang ini runpp_3ph hampir pasti
# konvergen ke titik tak fisik; titik operasi nyata yang serendah itu sudah melewati runtuh tegangan.
PLAUSIBLE_VM_PU = (0.5, 1.5)


def _implausible(ppn: PPNet) -> str:
    """Kalimat Indonesia bila tegangan fasa hasil pandapower tidak terdefinisi atau di luar `PLAUSIBLE_VM_PU`
    pada salah satu bus model; kosong bila wajar."""
    lo, hi = PLAUSIBLE_VM_PU
    rows = ppn.net.res_bus_3ph
    for bid, i in ppn.idx_of.items():
        for p in PHASES:
            v = float(rows.at[i, f"vm_{p}_pu"])
            if not math.isfinite(v):
                return "tegangan hasil tidak terdefinisi."
            if not lo <= v <= hi:
                return (f"hasil tidak wajar: tegangan fasa {p.upper()} bus {code(bid)} {fm(v, 3)} pu "
                        f"(di luar {fm(lo, 1)} sampai {fm(hi, 1)} pu).")
    return ""


def _aux_bus(pp, ppn: PPNet, bid: str, kv: float, base_mva: float) -> int:
    i = pp.create_bus(ppn.net, vn_kv=kv, name=f"{bid}:beban")
    z_ohm = AUX_Z_PU * kv**2 / base_mva
    pp.create_line_from_parameters(
        ppn.net, ppn.idx_of[bid], i, length_km=1.0,
        r_ohm_per_km=z_ohm / 10.0, x_ohm_per_km=z_ohm, c_nf_per_km=0.0, max_i_ka=99.0,
        r0_ohm_per_km=z_ohm / 10.0, x0_ohm_per_km=z_ohm, c0_nf_per_km=0.0, name=f"{bid}:beban",
    )
    return i


def _add_bus(res: UnbalancedResult, ctx: _Ctx, isl, bid: str, vm: tuple, va: tuple, vuf: float) -> None:
    opt = ctx.opt
    lim = opt.pf.limits
    worst_v = max(vm, key=lambda v: abs(v - 1.0))
    st_v = status_voltage(worst_v, lim)
    st = "caution" if vuf > opt.vuf_limit_pct and st_v == "ok" else st_v
    b = ctx.bm[bid]
    res.buses[bid] = UBBusResult(bid, b.nm, float(b.kv), isl.index, vm, va, vuf, st)
    if vuf > opt.vuf_limit_pct:
        res.issues.append(
            Issue("caution", "UB05", f"Bus {code(bid)}: ketidakseimbangan tegangan {fm(vuf, 2)} %",
                  f"Batas {fm(opt.vuf_limit_pct, 1)} %. Tegangan fasa " + " / ".join(fm(v, 3) for v in vm) + " pu.",
                  "bus", bid)
        )
    if st_v != "ok":
        ph = PHASES[vm.index(worst_v)].upper()
        res.issues.append(
            Issue(st_v, "UB06", f"Bus {code(bid)}: tegangan fasa {ph} {fm(worst_v, 3)} pu",
                  f"Batas waspada {fm(lim.v_caution_low, 2)} sampai {fm(lim.v_caution_high, 2)} pu.", "bus", bid)
        )


def _collect(res: UnbalancedResult, ctx: _Ctx, ppn: PPNet, isl) -> None:
    lim = ctx.opt.pf.limits
    rb = ppn.net.res_bus_3ph
    for pi, bid in ppn.bus_of.items():
        vm = tuple(float(rb.at[pi, f"vm_{p}_pu"]) for p in PHASES)
        va = tuple(float(rb.at[pi, f"va_{p}_degree"]) for p in PHASES)
        vuf = float(rb.at[pi, "unbalance_percent"])
        _add_bus(res, ctx, isl, bid, vm, va, vuf if math.isfinite(vuf) else 0.0)
    rl = ppn.net.res_line_3ph
    for pi, lid in ppn.line_of.items():
        e = next(x for k, x in isl.branches if k == "line" and x.id == lid)
        i = tuple(float(rl.at[pi, f"i_{p}_from_ka"]) for p in PHASES)
        load = tuple(float(rl.at[pi, f"loading_{p}_percent"]) if pos(e.rate) else 0.0 for p in PHASES)
        loss = sum(float(rl.at[pi, f"pl_{p}_mw"]) for p in PHASES)
        _branch(res, "line", e, i, float(rl.at[pi, "i_n_from_ka"]), load, loss, lim, rated=pos(e.rate))
    rt = ppn.net.res_trafo_3ph
    for pi, tid in ppn.trafo_of.items():
        e = next(x for k, x in isl.branches if k == "trafo" and x.id == tid)
        i = tuple(float(rt.at[pi, f"i_{p}_hv_ka"]) for p in PHASES)
        load = tuple(float(rt.at[pi, f"loading_{p}_percent"]) for p in PHASES)
        loss = sum(float(rt.at[pi, f"pl_{p}_mw"]) for p in PHASES)
        _branch(res, "trafo", e, i, None, load, loss, lim, rated=True)


def _branch(res, kind, e, i, i_n, load, loss, lim, rated: bool) -> None:
    st = status_loading(max(load), lim) if rated else "ok"
    res.branches[f"{kind}:{e.id}"] = UBBranchResult(kind, e.id, e.a, e.b, i, i_n, load, loss, st, rated)
    if st != "ok":
        ph = PHASES[load.index(max(load))].upper()
        res.issues.append(
            Issue(st, "UB07", f"{'Saluran' if kind == 'line' else 'Trafo'} {e.id}: pembebanan fasa {ph} {fm(max(load), 0)} %",
                  f"Batas waspada {fm(lim.load_caution, 0)} % rating.", kind, e.id)
        )


def _meta(
    net: Network, year: int, opt: UnbalancedOptions, engine: str, now: Optional[datetime], opened: int = 0
) -> dict:
    t = now or datetime.now()
    pfo = opt.pf
    common = [
        "Rencana hitung (pulau, slack, tipe bus, pembagian beban pembangkit, pertumbuhan dan tingkat beban) sama "
        "dengan aliran daya seimbang.",
        "Beban dibagi per fasa menurut kolom Fasa A, B, C (%); kosong = seimbang. Q per fasa mengikuti P per fasa "
        "(faktor daya sama). Beban terhubung bintang ditanahkan, daya konstan.",
        f"Bus slack dan PV memegang tegangan urutan positif sesuai setpoint aliran daya seimbang (kosong: {fm(pfo.vm_setpoint, 3)} pu).",
        "Saluran dan trafo memakai data urutan nol model atau nilai tipikal; R trafo (Vkr, kosong = tipikal) dan "
        "kapasitansi saluran sama dengan aliran daya seimbang. Pergeseran fasa trafo (angka jam) tidak dimodelkan.",
        f"Ketidakseimbangan tegangan = |V2| / |V1| x 100 %, batas {fm(opt.vuf_limit_pct, 1)} %.",
    ]
    if opened:
        common.append(
            f"Saklar terbuka: {opened} cabang dikeluarkan dari hitungan seluruhnya; pengisian saluran yang tetap "
            "bertegangan dari ujung lain diabaikan."
        )
    if engine == "native":
        name = f"NUSAGRID native {NATIVE_VERSION}"
        method = ("Newton-Raphson pada jaringan urutan positif, negatif, dan nol sekaligus (koordinat kartesius, "
                  "Jacobian analitik), mulai dari penyelesaian aliran daya seimbang; kontinuasi pada "
                  "ketidakseimbangan beban bila Newton langsung gagal")
        specific = [
            "Pembangkit menginjeksi arus urutan positif saja; pembangkit bus PQ berdaya konstan pada faktor daya 1.",
            "Jalur urutan negatif dan nol sumber: mesin sinkron X2 = X\"d + Vk trafo step-up dan Z0 = trafo step-up "
            "YNd; jaringan luar |Z| = 1,1 x Un^2 / Sk\"; inverter tanpa jalur. Kapasitor bintang tak ditanahkan.",
            "Trafo pada urutan nol menurut vector group: YNyn seri, YNd dan Dyn ke tanah di sisi bintang, lainnya terbuka.",
        ]
    else:
        import pandapower

        name = f"pandapower {pandapower.__version__}"
        method = "Aliran daya tiga fasa komponen simetris (pandapower runpp_3ph, iterasi antarurutan)"
        specific = [
            "Bus slack menjadi jaringan luar; impedansi urutan negatif dan nolnya dari Sk\" pembangkit pada bus itu.",
            "Mesin sinkron pada bus PV diberi jalur urutan negatif berupa reaktor sebesar Sk\" mesin di busnya "
            "(X2 = X\"d + Vk trafo step-up); inverter menginjeksi arus seimbang tanpa jalur urutan negatif.",
        ]
    return {
        "engine": name,
        "method": method,
        "year": year,
        "level": pfo.level,
        "vuf_limit_pct": opt.vuf_limit_pct,
        "model_hash": model_hash(net),
        "time": t.isoformat(timespec="seconds"),
        "assumptions": common + ([ZIP_CONSTANT_NOTE] if has_zip(net) else []) + specific + opt.typicals.lines(trafo3=bool(net.trafo3s)),
        "validation": VALIDATION,
    }

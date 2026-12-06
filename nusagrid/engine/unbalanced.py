"""Aliran daya tiga fasa tak seimbang lewat pandapower `runpp_3ph`.

Rencana hitungnya sama dengan aliran daya seimbang (`convert.build_plan`): pulau, bus slack, tipe bus,
pembagian beban pembangkit, pertumbuhan beban, dan tingkat beban. Bedanya hanya pada beban, yang dibagi per
fasa menurut kolom Fasa A, B, dan C (%) pada lembar Beban; ketiganya kosong berarti seimbang. Karena itu,
pada beban seimbang hasil fasa A sama dengan hasil aliran daya seimbang mesin native (diuji).

Bus slack menjadi jaringan luar pandapower dengan setpoint tegangan studi. Impedansi urutan negatif dan nol
sumbernya diturunkan dari pembangkit pada bus slack (Sk" mesin lewat trafo step-up tipikal, inverter, atau
jaringan luar); impedansi itu tidak memengaruhi hasil pada beban seimbang.

Kode temuan (selain PF01 sampai PF06 dan PF09 dari rencana hitung):
  UB01 alarm    pembagian fasa beban tidak valid (perhitungan diblokir)
  UB02 caution  pembagian fasa beban tidak berjumlah 100 % dan dinormalkan
  UB03 info     elemen memakai nilai tipikal
  UB04 alarm    perhitungan tidak konvergen atau gagal pada sebuah pulau
  UB05 caution  ketidakseimbangan tegangan di atas batas
  UB06 caution/alarm  tegangan fasa di luar batas
  UB07 caution/alarm  pembebanan fasa saluran atau trafo
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import numpy as np

from ..core.model import Network, pos
from ..core.validate import Issue
from ..fmt import code, fm
from .convert import build_plan
from .postprocess import model_hash, status_loading, status_voltage
from .pp_net import PPNet, add_bus, add_line, add_trafo, empty, quiet, source_sk
from .schema import PV, PQ, EngineError, PowerFlowOptions
from .shortcircuit import available
from .typical import INVERTER_TYPES, TypicalLog, Typicals

PHASES = ("a", "b", "c")

RULES = {
    "UB01": ("alarm", "Pembagian fasa beban tidak valid"),
    "UB02": ("caution", "Pembagian fasa beban dinormalkan"),
    "UB03": ("info", "Elemen memakai nilai tipikal"),
    "UB04": ("alarm", "Aliran daya tak seimbang tidak konvergen"),
    "UB05": ("caution", "Ketidakseimbangan tegangan di atas batas"),
    "UB06": ("caution", "Tegangan fasa di luar batas"),
    "UB07": ("caution", "Pembebanan fasa saluran atau trafo"),
}

VALIDATION = (
    "Diuji: pada beban seimbang tegangan fasa A sama dengan aliran daya seimbang mesin native; pada beban tak "
    "seimbang jumlah daya per fasa sama dengan beban total dan ketidakseimbangan tegangan naik."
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


def run_unbalanced(
    net: Network, year: int, options: Optional[UnbalancedOptions] = None, now: Optional[datetime] = None
) -> UnbalancedResult:
    """Hitung aliran daya tak seimbang semua pulau pada varian `year`. Model tidak diubah."""
    if not available():
        raise EngineError("Aliran daya tak seimbang memerlukan pandapower. Pasang dengan: pip install pandapower")
    import pandapower
    import pandapower as pp

    opt = options or UnbalancedOptions()
    pfo = opt.pf
    typ = opt.typicals
    plan = build_plan(net, year, pfo)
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
        res.meta = _meta(net, year, opt, pandapower.__version__, now)
        return res

    log = TypicalLog()
    bm = net.bus_map()
    kv_of = {b.id: float(b.kv) for b in net.buses}
    gen_of = {g.id: g for g in net.gens}
    totals = {p: 0.0 for p in PHASES}
    for isl in plan.islands:
        entry = {"index": isl.index, "bus_ids": list(isl.bus_ids), "status": isl.status, "message": ""}
        res.islands.append(entry)
        if isl.status != "ready":
            if isl.status != "empty":
                res.unsolved_buses.extend(isl.bus_ids)
            continue
        ppn = PPNet(empty(pfo.base_mva))
        for b in isl.bus_ids:
            add_bus(ppn, bm[b])
        for kind, e in isl.branches:
            if kind == "line":
                add_line(ppn, e, typ, log, zero_seq=True)
            else:
                add_trafo(ppn, e, kv_of, typ, log, vkr_typical=False, zero_seq=True)
        # bus slack: jaringan luar dengan impedansi sumber ekuivalen dari pembangkit pada bus itu
        slack = isl.slack
        sk = sum(source_sk(gen_of[s.id], kv_of[slack], typ, log) for s in isl.gens if s.bus == slack)
        if sk <= 0:
            sk = typ.grid_sk(kv_of[slack])
            log.add("bus", slack, f"Bus {code(slack)} (slack)", 'Sk" sumber ekuivalen')
        pp.create_ext_grid(
            ppn.net, ppn.idx_of[slack], vm_pu=pfo.vm_setpoint, va_degree=0.0, name=slack,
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
            pp.create_gen(ppn.net, ppn.idx_of[b], p_mw=p, vm_pu=pfo.vm_setpoint, name=b)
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
            for ph, share in zip(PHASES, (sa, sb, sc_)):
                totals[ph] += p * share
        # kapasitor: shunt reaktif tetap (Mvar pada 1 pu), sama dengan aliran daya seimbang
        case = isl.case
        for i, bid in enumerate(case.bus_ids):
            if case.bs[i]:
                pp.create_shunt(ppn.net, load_bus(bid), q_mvar=-float(case.bs[i]), p_mw=0.0)

        names = ", ".join(code(b) for b in isl.bus_ids)
        if len(ppn.net.line) + len(ppn.net.trafo) == 0:
            # pulau satu bus tanpa beban: tidak ada yang dihitung, tegangan sama dengan setpoint
            entry["status"] = "solved"
            for bid in isl.bus_ids:
                b = bm[bid]
                v = pfo.vm_setpoint
                res.buses[bid] = UBBusResult(bid, b.nm, float(b.kv), isl.index, (v, v, v), (0.0, -120.0, 120.0), 0.0, "ok")
            continue
        try:
            with quiet():
                pp.runpp_3ph(ppn.net, max_iteration=max(pfo.max_iter, 30))
            # pandapower 3.5.6 dapat menandai konvergen padahal seluruh hasilnya NaN (diuji)
            vm = ppn.net.res_bus_3ph[[f"vm_{p}_pu" for p in PHASES]].to_numpy(dtype=float)
            if not ppn.net.converged or not np.isfinite(vm).all():
                raise RuntimeError("hasil tidak konvergen (tegangan tidak terdefinisi).")
        except Exception as exc:
            entry["status"] = "not_converged"
            entry["message"] = str(exc)
            res.unsolved_buses.extend(isl.bus_ids)
            res.issues.append(
                Issue("alarm", "UB04", f"Aliran daya tak seimbang gagal pada pulau {names}",
                      f"pandapower: {exc} Iterasi urutan negatif dan nol pandapower dapat divergen pada titik operasi "
                      "yang tertekan (tegangan rendah, pembebanan tinggi). Perbaiki dulu pelanggaran pada aliran daya "
                      "seimbang, atau coba tingkat beban lebih rendah.",
                      "bus", isl.bus_ids[0])
            )
            continue
        entry["status"] = "solved"
        _collect(res, ppn, isl, bm, opt)

    res.load_mw = totals
    res.typical = log.items()
    for u in res.typical:
        res.issues.append(
            Issue("info", "UB03", f"{u.label} memakai nilai tipikal", "Data kosong diisi nilai tipikal: " + ", ".join(u.fields) + ".", u.kind, u.id)
        )
    if res.unsolved_buses:
        res.status = "partial"
    res.meta = _meta(net, year, opt, pandapower.__version__, now)
    return res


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


def _aux_bus(pp, ppn: PPNet, bid: str, kv: float, base_mva: float) -> int:
    i = pp.create_bus(ppn.net, vn_kv=kv, name=f"{bid}:beban")
    z_ohm = AUX_Z_PU * kv**2 / base_mva
    pp.create_line_from_parameters(
        ppn.net, ppn.idx_of[bid], i, length_km=1.0,
        r_ohm_per_km=z_ohm / 10.0, x_ohm_per_km=z_ohm, c_nf_per_km=0.0, max_i_ka=99.0,
        r0_ohm_per_km=z_ohm / 10.0, x0_ohm_per_km=z_ohm, c0_nf_per_km=0.0, name=f"{bid}:beban",
    )
    return i


def _collect(res: UnbalancedResult, ppn: PPNet, isl, bm: dict, opt: UnbalancedOptions) -> None:
    lim = opt.pf.limits
    rb = ppn.net.res_bus_3ph
    for pi, bid in ppn.bus_of.items():
        vm = tuple(float(rb.at[pi, f"vm_{p}_pu"]) for p in PHASES)
        va = tuple(float(rb.at[pi, f"va_{p}_degree"]) for p in PHASES)
        vuf = float(rb.at[pi, "unbalance_percent"])
        vuf = vuf if math.isfinite(vuf) else 0.0
        worst_v = max(vm, key=lambda v: abs(v - 1.0))
        st_v = status_voltage(worst_v, lim)
        st = "caution" if vuf > opt.vuf_limit_pct and st_v == "ok" else st_v
        b = bm[bid]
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
    res.branches[f"{kind}:{e.id}"] = UBBranchResult(kind, e.id, e.a, e.b, i, i_n, load, loss, st)
    if st != "ok":
        ph = PHASES[load.index(max(load))].upper()
        res.issues.append(
            Issue(st, "UB07", f"{'Saluran' if kind == 'line' else 'Trafo'} {e.id}: pembebanan fasa {ph} {fm(max(load), 0)} %",
                  f"Batas waspada {fm(lim.load_caution, 0)} % rating.", kind, e.id)
        )


def _meta(net: Network, year: int, opt: UnbalancedOptions, version: str, now: Optional[datetime]) -> dict:
    t = now or datetime.now()
    pfo = opt.pf
    return {
        "engine": f"pandapower {version}",
        "method": "Aliran daya tiga fasa komponen simetris (pandapower runpp_3ph, Newton-Raphson)",
        "year": year,
        "level": pfo.level,
        "vuf_limit_pct": opt.vuf_limit_pct,
        "model_hash": model_hash(net),
        "time": t.isoformat(timespec="seconds"),
        "assumptions": [
            "Rencana hitung (pulau, slack, tipe bus, pembagian beban pembangkit, pertumbuhan dan tingkat beban) sama "
            "dengan aliran daya seimbang.",
            "Beban dibagi per fasa menurut kolom Fasa A, B, C (%); kosong = seimbang. Q per fasa mengikuti P per fasa "
            "(faktor daya sama). Beban terhubung bintang, daya konstan.",
            "Pembangkit menginjeksi daya seimbang; bus PV memegang tegangan urutan positif "
            f"{fm(pfo.vm_setpoint, 3)} pu.",
            "Bus slack menjadi jaringan luar; impedansi urutan negatif dan nolnya dari Sk\" pembangkit pada bus itu.",
            "Mesin sinkron pada bus PV diberi jalur urutan negatif berupa reaktor sebesar Sk\" mesin di busnya "
            "(X2 = X\"d + Vk trafo step-up); inverter menginjeksi arus seimbang tanpa jalur urutan negatif.",
            "Saluran dan trafo memakai data urutan nol model atau nilai tipikal; R trafo kosong dianggap nol dan "
            "kapasitansi saluran kosong dianggap nol, sama dengan aliran daya seimbang.",
            f"Ketidakseimbangan tegangan = |V2| / |V1| x 100 %, batas {fm(opt.vuf_limit_pct, 1)} %.",
        ] + opt.typicals.lines(),
        "validation": VALIDATION,
    }

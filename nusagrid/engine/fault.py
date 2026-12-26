"""Studi gangguan satu titik pada model: gangguan 3 fasa, 2 fasa, 2 fasa ke tanah, atau 1 fasa ke tanah di sebuah bus
atau di sebuah saluran pada posisi p % (satu sirkuit), dengan impedansi gangguan Rf + jXf.

Jalur: Network + tahun varian -> pemeriksaan data (sama dengan hitungan semua bus) -> reduksi topologi
(`core.topology.reduce`) -> pulau titik gangguan -> jaringan urutan (`fault_case.build_fault_case`) -> penyelesai
(`fault_native.solve_fault`) -> hasil per cabang, sumber, dan bus model, temuan, dan metadata. Modul ini hanya
memetakan model ke penyelesai dan kembali; rumus ada di `fault_native`, matriks di `fault_case`.

Cek silang: gangguan di bus tanpa Zf, jenis 3 fasa, 2 fasa, atau 1 fasa ke tanah dibandingkan dengan pandapower
`calc_sc(bus=...)` pada pulau yang sama (jaringan disusun `pp_net` seperti hitungan semua bus: trafo3w dan impedansi
netral). Kasus yang tidak dapat dinyatakan sama di pandapower (`pp_net.sc_unsupported`) dilewati dan alasannya dicatat
di asumsi.

Kode temuan (daftar pada `shortcircuit.RULES`): SC01 nilai tipikal, SC07 selisih cek silang, SC08 titik tidak dapat
dihitung, SC09 arus gangguan sangat kecil, SC10 geser fasa trafo dalam loop tidak konsisten, SC11 iterasi inverter
grid code tidak konvergen. Model tidak diubah.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import numpy as np

from ..core.model import Network, in_service, pos
from ..core.topology import Reduced, reduce
from ..core.validate import Issue, components
from ..fmt import code, fm
from . import fault_native
from .convert import _check_data, model_buses
from .fault_case import FaultCase, FaultPoint, build_fault_case, inverter_data
from .fault_native import KINDS, FaultSolution, solve_fault
from .postprocess import model_hash
from .pp_net import sc_unsupported
from .shortcircuit import FAULT_TEXT, available, island_trafo3
from .typical import INVERTER_TYPES, Typicals, data_source
from .unbalanced_native import C

__all__ = [
    "FaultBranchResult", "FaultBusResult", "FaultEnd", "FaultOptions", "FaultPoint", "FaultResult", "FaultSourceResult",
    "run_fault",
]

SQ3 = math.sqrt(3.0)
SMALL_KA = 0.1  # SC09: arus gangguan di bawah ini
CHECK_TOL = 0.01  # SC07: selisih relatif native dan pandapower
CHECK_FLOOR_KA = 1e-6  # selisih di bawah ini bukan selisih (mis. 0 native vs 1e-45 pandapower tanpa jalur urutan nol)
GRIDCODE_NOTE = (
    "Inverter mode grid code: Iq = min(k_q·ΔV, k)·In dari titik awal tanpa beban (tegangan prafault c·Un sumber "
    "tegangan ekuivalen, tanpa hasil aliran daya; hanya arus reaktif), diselesaikan iteratif."
)
GRIDCODE_NOTES = (
    GRIDCODE_NOTE,
    "Inverter mode grid code: ΔV = penurunan tegangan urutan positif di terminal terhadap tegangan prafault jaringan "
    "(c·Un, tanpa beban); arus reaktif tertinggal 90° dari sudut tegangan prafault terminal; arus urutan negatif "
    "I2 = k2·V2 "
    "(k2 kosong = 0, tanpa urutan negatif); arus total dibatasi k·In dengan urutan positif diutamakan; iterasi titik "
    "tetap dengan redaman adaptif, terpisah untuk arus urutan positif dan negatif (α mulai 1, dibagi dua bila sisa "
    "membesar atau langkah berbalik arah, paling kecil 0,125, selain itu dikali 1,6 lagi sampai 1) dan langkah tiap "
    "inverter diskalakan dengan kepekaan tegangan terminalnya sendiri (Newton diagonal); toleransi "
    "1e-6·max(1, k·In) pu; paling banyak 50 iterasi.",
    "Ik\" dengan inverter grid code: sumbangan inverter grid code dan sumber tegangan dihitung dari solusi fasor "
    "(arus gangguan hasil superposisi dengan arus iterasi); inverter mode IEC tetap dijumlahkan sebagai besaran "
    "seperti pandapower.",
)
# aturan iterasi tanpa bagian khusus IEC (hasil ANSI saja, mis. kasus minimum IEC tanpa inverter)
GRIDCODE_ITERATION_NOTE = (
    "Inverter mode grid code: Iq = min(k_q·ΔV, k)·In, arus reaktif tertinggal 90° dari sudut tegangan prafault "
    "terminal, arus total dibatasi k·In; diselesaikan iteratif titik tetap dengan redaman adaptif dan langkah tiap "
    "inverter diskalakan dengan kepekaan tegangan terminalnya sendiri; toleransi 1e-6·max(1, k·In) pu; paling banyak "
    "50 iterasi."
)
CHECK_MAX_BUSES = 300  # pulau lebih besar: cek silang dilewati (penyusunan jaringan pandapower per elemen lambat)
NO_CURRENT_PU = 1e-6  # arus urutan cabang di bawah ini: arah tidak ditentukan dari urutan itu

VALIDATION = (
    "Mesin native diuji terhadap rumus Fortescue tangan (empat jenis gangguan, Zf, jaringan tanpa jalur urutan nol, "
    "sumber arus, geser fasa) dan terhadap pandapower calc_sc pada model contoh; setiap gangguan di bus tanpa Zf "
    "dibandingkan langsung dengan pandapower (cek silang)."
)


@dataclass
class FaultOptions:
    kind: str = "3ph"  # "3ph" | "2ph" | "2ph_g" | "1ph"
    case: str = "max"
    rf_ohm: float = 0.0
    xf_ohm: float = 0.0
    base_mva: float = 100.0
    cross_check: bool = True
    typicals: Typicals = field(default_factory=Typicals)


@dataclass
class FaultEnd:
    bus: str  # id bus model di ujung ini ("" untuk ujung bintang trafo tiga belitan)
    i_abc_ka: tuple  # 3 kompleks, arus yang masuk cabang di ujung ini
    i0x3_ka: complex  # 3 I0 yang masuk cabang di ujung ini


@dataclass
class FaultBranchResult:
    kind: str
    id: str
    name: str
    circuit: int  # 0 = sirkuit digabung; k = sirkuit k saluran terganggu (belahan a dan b satu baris)
    winding: str  # "" atau "hv" / "mv" / "lv"
    ends: tuple  # (FaultEnd ujung a / bus belitan, FaultEnd ujung b / bintang)
    # True: arus gangguan mengalir dari ujung a ke ujung b; None: tanpa arus, atau saluran terganggu yang dipasok dari
    # kedua ujung ke titik gangguan (satu arah untuk baris gabungan a+b akan menyesatkan)
    forward: Optional[bool]
    i_max_ka: float  # besaran fasa terbesar di kedua ujung
    i0x3_max_ka: float


@dataclass
class FaultSourceResult:
    gen: str
    name: str
    i_abc_ka: tuple
    i_max_ka: float
    i_seq_ka: tuple = ()  # 3 kompleks urutan 0, 1, 2


@dataclass
class FaultBusResult:
    id: str
    name: str
    kv: float
    v_abc_pu: tuple
    v_min_pu: float


@dataclass
class FaultResult:
    status: str  # "ok" | "blocked" | "failed"
    year: int
    point: FaultPoint
    options: FaultOptions
    i_abc_ka: tuple = ()  # 3 kompleks
    i_seq_ka: tuple = ()
    ikss_ka: Optional[float] = None  # Ik" IEC (angka utama)
    ie_ka: Optional[float] = None  # arus tanah |3 I0| untuk 2ph_g dan 1ph
    branches: list = field(default_factory=list)  # [FaultBranchResult], urut i_max_ka menurun
    sources: list = field(default_factory=list)  # [FaultSourceResult]
    buses: dict = field(default_factory=dict)  # id bus model -> FaultBusResult
    issues: list = field(default_factory=list)
    typical: list = field(default_factory=list)
    check: Optional[tuple] = None  # (native kA, pandapower kA) bila cek silang berjalan
    meta: dict = field(default_factory=dict)


def run_fault(
    net: Network, year: int, point: FaultPoint, options: Optional[FaultOptions] = None, now: Optional[datetime] = None
) -> FaultResult:
    """Hitung satu gangguan pada varian `year`. Titik yang tidak dapat dihitung memberi status "blocked" dan SC08;
    galat penyelesai memberi "failed". Model tidak diubah."""
    opt = options or FaultOptions()
    if opt.kind not in KINDS:
        raise ValueError("Jenis gangguan harus salah satu dari: " + ", ".join(KINDS))
    if opt.case not in ("max", "min"):
        raise ValueError("case harus 'max' atau 'min'.")
    res = FaultResult("ok", year, point, opt)
    notes: list = []  # asumsi tambahan hasil ini
    bm = net.bus_map()
    in_bus = {b.id for b in net.buses if b.cod <= year}
    topo = reduce(net, year)

    def blocked(issue: Optional[Issue] = None, status: str = "blocked") -> FaultResult:
        if issue is not None:
            res.issues.append(issue)
        _sc01(res)
        res.status = status
        res.meta = _meta(net, year, opt, point, topo, notes, now)
        return res

    if not in_bus:
        return blocked(Issue("alarm", "PF01", "Tidak ada bus yang beroperasi",
                             f"Model belum memiliki bus yang beroperasi pada varian {year}.", "bus", ""))
    issues, *_ = _check_data(net, year, bm, in_bus)
    res.issues.extend(issues)
    if any(i.sev == "alarm" for i in issues):
        return blocked()
    problem = _point_problem(net, topo, year, point)
    if problem is not None:
        return blocked(_sc08(point, *problem))

    at = point.id if point.kind == "bus" else net.get("line", point.id).a
    rep = topo.alias.get(at, at)
    island = next(ids for ids in components(topo.net, year) if rep in ids)
    try:
        fc = build_fault_case(net, year, island, point, opt.case, opt.typicals, opt.base_mva)
    except ValueError as exc:  # pengaman: _point_problem sudah memeriksa hal yang sama
        return blocked(_sc08(point, str(exc), "Pilih titik gangguan lain."))
    res.typical = fc.log.items()
    names = ", ".join(code(b) for b in model_buses(island, topo))
    if not fc.vsources:
        idx = set(island)
        inverters = any(g.tp in INVERTER_TYPES and in_service(g, year) and g.bus in idx for g in topo.net.gens)
        why = "pulau hanya berisi sumber arus (inverter)" if inverters else "pulau tanpa sumber tegangan"
        return blocked(_sc08(point, f"Titik gangguan berada di {why}",
                             f"Pulau: {names}. Hubung singkat IEC 60909 memerlukan jaringan luar atau mesin sinkron."))
    try:
        sol = solve_fault(fc, opt.kind, complex(opt.rf_ohm, opt.xf_ohm))
    except Exception as exc:  # galat mesin: laporkan, jangan jatuhkan aplikasi
        return blocked(_sc08(point, "Perhitungan gangguan gagal", f"Mesin native: {exc}"), "failed")

    _fill(res, net, topo, fc, sol, island)
    gridcode = any(s.mode == "gridcode" for s in fc.isources)
    if gridcode:
        notes.extend(GRIDCODE_NOTES)
    if not sol.converged:
        res.issues.append(Issue("caution", "SC11", "Iterasi inverter grid code tidak konvergen",
                                f"Pulau: {names}. Iterasi arus inverter grid code berhenti setelah {sol.iterations} "
                                f"iterasi dengan sisa {sol.residual:.2e} pu; hasil iterasi terakhir dipakai.",
                                point.kind, point.id))
    if sol.shift_inconsistent:
        res.issues.append(Issue("caution", "SC10", "Geser fasa trafo dalam loop tidak konsisten",
                                f"Pulau: {names}. Geser fasa trafo pada suatu loop tidak saling meniadakan, sehingga "
                                "ada arus sirkulasi sebelum gangguan. Periksa vector group dan geser fasa trafo.",
                                point.kind, point.id))
    if res.ikss_ka < SMALL_KA:
        res.issues.append(Issue("info", "SC09", f"Arus gangguan sangat kecil: Ik\" {fm(res.ikss_ka, 3)} kA",
                                "Arus gangguan di bawah 0,1 kA, biasanya karena pentanahan terbuka atau Zf besar; "
                                "periksa vector group dan pentanahan.", point.kind, point.id))
    _cross_check(res, net, topo, year, island, sol, notes, gridcode)
    if point.kind == "line" and _parallel(topo.net, net.get("line", point.id), year):
        notes.append("Kopling bersama urutan nol antarsirkuit paralel diabaikan.")
    _sc01(res)
    inv_ids = {src.gen for src in fc.isources}
    k_src = data_source(any("k arus hubung singkat" in u.fields for u in res.typical),
                        any(g.id in inv_ids and pos(g.k_sc) for g in topo.net.gens))
    res.meta = _meta(net, year, opt, point, topo, notes, now, k_src)
    res.meta["inverters"] = inverter_data(fc)
    res.meta["inverter_iterations"] = sol.iterations
    return res


# ------------------------------------------------------------------ titik gangguan
def _point_problem(net: Network, topo: Reduced, year: int, point: FaultPoint) -> Optional[tuple]:
    """(pesan, rincian) bila titik tidak beroperasi pada varian, selain itu None."""
    bm = net.bus_map()
    if point.kind == "bus":
        b = bm.get(point.id)
        if b is None:
            return f"Bus {code(point.id)} tidak ditemukan pada model", "Elemen sudah dihapus; pilih titik gangguan lain."
        if b.cod > year:
            return f"Bus {code(point.id)} belum beroperasi pada varian {year}", f"Bus ini mulai beroperasi pada {b.cod}."
        return None
    if point.kind != "line":
        return f"Jenis titik gangguan tidak dikenal: {point.kind}", "Pilih bus atau saluran."
    label = f"Saluran {code(point.id)}"
    l = net.get("line", point.id)
    if l is None:
        return f"{label} tidak ditemukan pada model", "Elemen sudah dihapus; pilih titik gangguan lain."
    if l.cod > year:
        return f"{label} belum beroperasi pada varian {year}", f"Saluran ini mulai beroperasi pada {l.cod}."
    late = [e for e in (l.a, l.b) if e not in bm or bm[e].cod > year]
    if late:
        return f"{label} tidak ikut dihitung pada varian {year}", f"Bus {code(late[0])} belum beroperasi."
    excluded = topo.excluded.get(f"line:{l.id}")
    if excluded:
        return f"{label} tidak ikut dihitung", f"{label} {excluded}."
    ckt = int(l.ckt or 1)
    if not 1 <= int(point.circuit) <= ckt:
        return f"{label} hanya memiliki {ckt} sirkuit", f"Sirkuit {point.circuit} tidak ada; pilih sirkuit 1 sampai {ckt}."
    if not 0.0 <= float(point.pos) <= 100.0:
        return f"Posisi gangguan pada {label} di luar 0 sampai 100 %", "Isi posisi 0 sampai 100 % dari ujung a."
    return None


def _point_text(net: Network, point: FaultPoint) -> str:
    if point.kind == "bus":
        return f"Bus {code(point.id)}"
    l = net.get("line", point.id)
    end = f" dari {code(l.a)}" if l is not None else ""
    return f"Saluran {code(point.id)} sirkuit {point.circuit}, {fm(point.pos, 1)} %{end}"


def _sc08(point: FaultPoint, msg: str, det: str) -> Issue:
    return Issue("alarm", "SC08", msg, det, point.kind, point.id)


def _sc01(res: FaultResult) -> None:
    for u in res.typical:
        res.issues.append(Issue("info", "SC01", f"{u.label} memakai nilai tipikal",
                                "Data kosong diisi nilai tipikal: " + ", ".join(u.fields) + ".", u.kind, u.id))


def _parallel(cnet: Network, l, year: int) -> bool:
    """Saluran terganggu memiliki sirkuit lain: ckt > 1 atau saluran beroperasi lain di antara kedua ujung yang sama."""
    if int(l.ckt or 1) > 1:
        return True
    mine = next((x for x in cnet.lines if x.id == l.id), l)
    ends = {mine.a, mine.b}
    return any(x.id != l.id and x.cod <= year and {x.a, x.b} == ends for x in cnet.lines)


# ------------------------------------------------------------------ hasil
def _fill(res: FaultResult, net: Network, topo: Reduced, fc: FaultCase, sol: FaultSolution, island: list) -> None:
    kind = res.options.kind
    ib = fc.base_mva / (SQ3 * fc.kv)  # (n,) arus basis kA per bus hitung
    k = fc.fault_bus
    res.i_abc_ka = tuple(complex(x) for x in sol.i_abc * ib[k])
    res.i_seq_ka = tuple(complex(x) for x in sol.i_seq * ib[k])
    res.ikss_ka = float(sol.ikss_iec_pu * ib[k])
    if kind in ("2ph_g", "1ph"):
        res.ie_ka = float(abs(3.0 * sol.i_seq[0]) * ib[k])

    # cabang: arus fasa di kedua ujung; belahan a dan b sirkuit terganggu menjadi satu baris
    ia_f, ia_t = C.T @ sol.i_f, C.T @ sol.i_t  # (3, m) pu
    u = fault_native.prefault_profile(fc)
    ends_of = {("line", l.id): (l.a, l.b, l.id) for l in net.lines}
    ends_of |= {("trafo", t.id): (t.a, t.b, t.nm) for t in net.trafos}
    t3 = {t.id: t for t in net.trafo3s}
    groups: dict = {}
    for i, br in enumerate(fc.branches):
        winding = br.part if br.kind == "trafo3" else ""
        groups.setdefault((br.kind, br.id, br.circuit, winding), {})[br.part] = i
    rows = []
    for (bkind, bid, circuit, winding), parts in groups.items():
        first = parts.get("a", parts.get("b", next(iter(parts.values()))))
        last = parts.get("b", parts.get("a", first))
        fa, tb = fc.branches[first].f, fc.branches[last].t
        if bkind == "trafo3":
            a_bus, b_bus, name = getattr(t3[bid], winding), "", t3[bid].nm
            ib_b = ib[fa]  # ujung bintang memakai basis kV bus luar belitan: arus seri sama di kedua ujung
        else:
            a_bus, b_bus, name = ends_of[(bkind, bid)]
            ib_b = ib[tb]
        ends = (
            FaultEnd(a_bus, tuple(complex(x) for x in ia_f[:, first] * ib[fa]), complex(3.0 * sol.i_f[0, first] * ib[fa])),
            FaultEnd(b_bus, tuple(complex(x) for x in ia_t[:, last] * ib_b), complex(3.0 * sol.i_t[0, last] * ib_b)),
        )
        split = "a" in parts and "b" in parts  # kedua belahan sirkuit terganggu
        forward = None if split else _forward(sol.i_f[:, first], sol.i_seq, u[fa] / u[k])
        rows.append(FaultBranchResult(
            bkind, bid, name, circuit, winding, ends, forward,
            float(max(max(abs(x) for x in e.i_abc_ka) for e in ends)), float(max(abs(e.i0x3_ka) for e in ends)),
        ))
    res.branches = sorted(rows, key=lambda r: r.i_max_ka, reverse=True)

    # sumber: kontribusi di bus model tempat sumber tersambung (mesin: sisi jaringan trafo step-up)
    gens = {g.id: g for g in net.gens}
    for j, src in enumerate(fc.vsources):
        res.sources.append(_source(gens[src.gen], sol.i_vsrc[:, j] * ib[src.at0]))
    if fc.isources:
        for i, src in enumerate(fc.isources):
            if src.mode == "gridcode":  # arus hasil iterasi (urutan positif dan negatif)
                seq = np.array([0.0, sol.i_inv[i], sol.i_inv2[i]])
            else:
                i1 = -1j * src.i_pu * u[src.at] / u[k]  # injeksi reaktif murni, tertinggal dari tegangan busnya
                seq = np.array([0.0, i1, 0.0])
            res.sources.append(_source(gens[src.gen], seq * ib[src.at]))

    # tegangan bus model; bus anggota mendapat tegangan bus wakilnya
    v_abc = C.T @ sol.v_seq
    index = {b: i for i, b in enumerate(fc.buses)}
    bm = net.bus_map()
    for bid in model_buses(island, topo):
        v = v_abc[:, index[topo.alias.get(bid, bid)]]
        res.buses[bid] = FaultBusResult(bid, bm[bid].nm, float(bm[bid].kv), tuple(complex(x) for x in v),
                                        float(np.min(np.abs(v))))


def _forward(i_end: np.ndarray, i_fault: np.ndarray, rot: complex) -> Optional[bool]:
    """Arah arus cabang dari arus urutan yang masuk cabang di ujung a (`i_end`, (3,) pu) dibandingkan dengan arus
    gangguan (`i_fault`): True bila searah (mengalir dari ujung a menuju gangguan). Urutan positif setelah geser fasa
    dibatalkan (`rot` = u[ujung a] / u[bus gangguan]); bila arus urutan positif cabang nol, urutan nol (tanpa geser
    fasa), mis. jalur netral trafo pada gangguan ke tanah. Tanpa arus keduanya: None."""
    for s, r in ((1, rot), (0, 1.0)):
        if abs(i_end[s]) >= NO_CURRENT_PU and abs(i_fault[s]) >= NO_CURRENT_PU:
            return bool(((i_end[s] / r) * np.conj(i_fault[s])).real > 0)
    return None


def _source(g, i_seq: np.ndarray) -> FaultSourceResult:
    """Kontribusi sumber dari arus urutannya (kA)."""
    i_abc = C.T @ i_seq
    return FaultSourceResult(g.id, g.nm, tuple(complex(x) for x in i_abc), float(np.max(np.abs(i_abc))),
                             tuple(complex(x) for x in i_seq))


# ------------------------------------------------------------------ cek silang pandapower
def _cross_check(res: FaultResult, net: Network, topo: Reduced, year: int, island: list, sol: FaultSolution,
                 notes: list, gridcode: bool = False) -> None:
    """Bandingkan Ik" dengan pandapower (res.check, SC07), atau catat di `notes` mengapa tidak dibandingkan."""
    opt, point = res.options, res.point
    idx = set(island)
    trafos = [t for t in topo.net.trafos if t.cod <= year and t.a in idx and t.b in idx and t.id not in topo.windings]
    t3s = island_trafo3(net, topo, island)
    why = sc_unsupported(trafos, t3s, opt.typicals)
    reason = None
    if not opt.cross_check:
        reason = "cek silang dimatikan pada pilihan perhitungan"
    elif point.kind != "bus":
        reason = "cek silang pandapower hanya untuk gangguan di bus; titik di saluran tidak dibandingkan"
    elif opt.rf_ohm or opt.xf_ohm:
        reason = "cek silang pandapower hanya untuk gangguan tanpa impedansi gangguan (Zf = 0)"
    elif opt.kind == "2ph_g":
        reason = "pandapower tidak menghitung gangguan 2 fasa ke tanah"
    elif gridcode:
        reason = "pulau memuat inverter mode grid code (pandapower tidak mempunyai mode ini)"
    elif not available():
        reason = "pandapower tidak terpasang"
    elif len(island) > CHECK_MAX_BUSES:
        notes.append(f"Cek silang pandapower dilewati: pulau lebih dari {CHECK_MAX_BUSES} bus (waktu hitung).")
        return
    elif sol.shift_inconsistent:
        reason = "geser fasa trafo dalam loop tidak konsisten (pandapower mengabaikan geser fasa trafo)"
    elif why:
        reason = f"pandapower tidak mendukung {', '.join(why)}"
    if reason is not None:
        notes.append(f"Ik\" tidak dibandingkan dengan pandapower: {reason}.")
        return
    try:
        pp_ka = _pandapower_ikss(topo, year, island, trafos, t3s, topo.alias.get(point.id, point.id), opt)
    except Exception as exc:  # pembanding gagal: hasil native tetap dilaporkan
        notes.append(f"Ik\" tidak dibandingkan dengan pandapower: pandapower gagal ({exc}).")
        return
    if not math.isfinite(pp_ka):
        notes.append("Ik\" tidak dibandingkan dengan pandapower: pandapower tidak memberi hasil di titik ini.")
        return
    res.check = (res.ikss_ka, pp_ka)
    if abs(res.ikss_ka - pp_ka) > max(CHECK_TOL * abs(pp_ka), CHECK_FLOOR_KA):
        pct = (res.ikss_ka - pp_ka) / pp_ka * 100.0 if pp_ka else math.inf
        res.issues.append(Issue("caution", "SC07", f"Ik\" native dan pandapower berselisih {fm(abs(pct), 1)} %",
                                f"Mesin native {fm(res.ikss_ka, 3)} kA, pandapower {fm(pp_ka, 3)} kA "
                                f"(gangguan {FAULT_TEXT[opt.kind]}, kasus {opt.case}).", point.kind, point.id))


def _pandapower_ikss(topo: Reduced, year: int, island: list, trafos: list, t3s: list, at: str,
                     opt: FaultOptions) -> float:
    """Ik" pandapower di bus `at` pada pulau `island`, jaringan disusun dengan penyusun yang sama dengan hitungan semua
    bus: trafo dengan impedansi netral sisi YN (rn_ohm/xn_ohm), trafo tiga belitan sebagai trafo3w (tanpa bus bintang)."""
    import pandapower.shortcircuit as sc

    from .pp_net import PPNet, add_bus, add_line, add_sc_source, add_trafo, add_trafo3_sc, empty, quiet
    from .shortcircuit import _mark_reference
    from .typical import TypicalLog

    typ, log = opt.typicals, TypicalLog()  # nilai tipikal sudah dilaporkan dari kasus native
    cnet = topo.net
    bm = cnet.bus_map()
    kv_of = {b: float(bm[b].kv) for b in island}
    idx = set(island)
    ppn = PPNet(empty(opt.base_mva, float(cnet.f_hz)))
    for b in island:
        if b not in topo.stars:
            add_bus(ppn, bm[b])
    for l in cnet.lines:
        if l.cod <= year and l.a in idx and l.b in idx:
            add_line(ppn, l, typ, log, zero_seq=True)
    for t in trafos:
        add_trafo(ppn, t, kv_of, typ, log, vkr_typical=True, zero_seq=True, neutral=True)
    for t3 in t3s:
        add_trafo3_sc(ppn, t3, kv_of, typ, log)
    for g in cnet.gens:
        if in_service(g, year) and g.bus in idx:
            add_sc_source(ppn, g, bm[g.bus], typ, log)
    _mark_reference(ppn)
    pi = ppn.idx_of[at]
    with quiet():
        sc.calc_sc(ppn.net, fault=opt.kind, case=opt.case, bus=pi, ip=False, ith=False)
    return float(ppn.net.res_bus_sc.at[pi, "ikss_ka"])


# ------------------------------------------------------------------ metadata
def _meta(net: Network, year: int, opt: FaultOptions, point: FaultPoint, topo: Reduced, notes: list,
          now: Optional[datetime], k_src: str = "typical") -> dict:
    t = now or datetime.now()
    opened = len(topo.opened)
    inverter = (
        "Sumber arus (inverter) diinjeksikan sebagai arus reaktif murni k x In pada urutan positif."
        if opt.case == "max" else "Kasus minimum: sumber arus (inverter) tidak ikut dihitung (IEC 60909-0)."
    )
    return {
        "engine": "mesin native NUSAGRID (jaringan urutan)",
        "method": "IEC 60909-0, metode sumber tegangan ekuivalen c Un/akar 3 di titik gangguan; jaringan urutan "
                  "0, 1, 2 dan superposisi kolom Zbus",
        "case": opt.case,
        "faults": [FAULT_TEXT[opt.kind]],
        "c_factor": "c maks 1,10; c min 1,00 untuk tegangan di atas 1 kV dan 0,90 di bawahnya",
        "year": year,
        "model_hash": model_hash(net),
        "time": t.isoformat(timespec="seconds"),
        "assumptions": [
            "Beban, kapasitor, dan kapasitansi urutan positif saluran diabaikan sesuai IEC 60909; kapasitansi urutan "
            "nol saluran (C0) ikut dihitung.",
            "Elemen yang belum beroperasi, sudah pensiun, atau busnya belum beroperasi pada varian ini tidak ikut dihitung.",
            inverter,
        ]
        + ([f"Saklar terbuka: {opened} cabang dikeluarkan dari hitungan seluruhnya."] if opened else [])
        + notes
        + opt.typicals.lines(trafo3=bool(net.trafo3s), inverter_k=k_src),
        "validation": VALIDATION,
        "point": _point_text(net, point),
        "kind": opt.kind,
        "zf_ohm": complex(opt.rf_ohm, opt.xf_ohm),
    }

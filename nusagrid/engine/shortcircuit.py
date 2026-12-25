"""Hubung singkat IEC 60909 lewat pandapower: gangguan 3 fasa, 2 fasa, dan 1 fasa ke tanah per bus.

Jalur: Network + tahun varian -> pemeriksaan data (sama dengan aliran daya) -> reduksi topologi yang sama dengan
aliran daya (`core.topology.reduce`: bus yang digabung saklar menjadi satu bus hitung, cabang yang saklarnya terbuka
dikeluarkan) -> satu jaringan pandapower per pulau yang memiliki sumber -> `calc_sc` per jenis gangguan -> hasil
per bus, temuan, dan metadata. Bus yang digabung saklar mendapat arus bus wakilnya. Trafo tiga belitan menjadi
`trafo3w` pandapower (belitan hasil reduksi dan bus bintangnya tidak disusun); impedansi pentanahan netral trafo
menjadi rn_ohm/xn_ohm. Pulau yang berisi elemen yang tidak dapat dinyatakan sama di pandapower (`pp_net.sc_unsupported`:
netral trafo YNyn, netral atau vector group trafo tiga belitan yang tidak didukung) dihitung per bus oleh mesin native
gangguan satu titik (`fault_case`, `fault_native`): Ik" saja, ip dan Ith tidak dihitung, dicatat di asumsi.

Metode IEC 60909 tidak memerlukan aliran daya: tegangan sumber ekuivalen c x Un / akar 3 di titik gangguan,
beban dan kapasitansi diabaikan. Faktor tegangan c dan faktor koreksi impedansi mesin (KG, KS) diterapkan oleh
pandapower. Data yang kosong diisi nilai tipikal dan setiap pemakaiannya dilaporkan sebagai temuan SC01.

Kode temuan:
  SC01 info     elemen memakai nilai tipikal
  SC02 caution  bus pada pulau tanpa sumber arus hubung singkat (tidak dihitung)
  SC03 alarm    arus hubung singkat melebihi kapasitas pemutus bus
  SC04 caution  arus hubung singkat di atas ambang waspada kapasitas pemutus
  SC05 alarm    perhitungan gagal pada sebuah pulau
  SC06 alarm    data trafo tiga belitan tidak lengkap (pulau tidak dihitung; pengaman, PF01 sudah memblokir)
Gangguan satu titik (engine/fault.py):
  SC07 caution  Ik" mesin native dan pandapower berselisih lebih dari 1 %
  SC08 alarm    titik gangguan tidak dapat dihitung
  SC09 info     arus gangguan sangat kecil (< 0,1 kA)
  SC10 caution  geser fasa trafo dalam loop tidak konsisten
Temuan data (PF01, PF02, PF09) berasal dari pemeriksaan yang sama dengan aliran daya.
"""
from __future__ import annotations

import importlib.util
import math
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Optional

from ..core.model import Network, has_zip, pos
from ..core.topology import Reduced, complete, reduce
from ..core.validate import Issue, components, trafo3_connects
from ..fmt import code, fm
from .convert import _check_data, island_trafo3s, model_buses
from .pp_net import PPNet, add_bus, add_line, add_sc_source, add_trafo, add_trafo3_sc, empty, quiet, sc_unsupported
from .postprocess import model_hash
from .schema import ZIP_CONSTANT_NOTE, EngineError
from .typical import TypicalLog, Typicals

FAULTS = ("3ph", "2ph", "1ph")
FAULT_TEXT = {"3ph": "3 fasa", "2ph": "2 fasa", "2ph_g": "2 fasa ke tanah", "1ph": "1 fasa ke tanah"}

RULES = {
    "SC01": ("info", "Elemen memakai nilai tipikal"),
    "SC02": ("caution", "Bus tanpa sumber arus hubung singkat"),
    "SC03": ("alarm", "Arus hubung singkat melebihi kapasitas pemutus"),
    "SC04": ("caution", "Arus hubung singkat mendekati kapasitas pemutus"),
    "SC05": ("alarm", "Perhitungan hubung singkat gagal"),
    "SC06": ("alarm", "Data trafo tiga belitan tidak lengkap"),
    "SC07": ("caution", "Ik\" mesin native dan pandapower berselisih lebih dari 1 %"),
    "SC08": ("alarm", "Titik gangguan tidak dapat dihitung"),
    "SC09": ("info", "Arus gangguan sangat kecil"),
    "SC10": ("caution", "Geser fasa trafo dalam loop tidak konsisten"),
}

VALIDATION = (
    "Diuji terhadap rumus analitik IEC 60909 (sumber jaringan luar dan saluran; gangguan 1 fasa dengan Z0 = Z1) "
    "dan pada model contoh untuk ketiga jenis gangguan."
)


@dataclass
class ShortCircuitOptions:
    case: str = "max"  # max (rating peralatan) atau min (setelan proteksi)
    faults: tuple = FAULTS
    ip: bool = True  # arus puncak, gangguan 3 fasa
    ith: bool = True  # arus termal ekuivalen, gangguan 3 fasa
    tk_s: float = 1.0  # lama gangguan untuk Ith (detik)
    caution_ratio: float = 0.9  # Ik" >= 90 % kapasitas pemutus -> waspada
    base_mva: float = 100.0
    typicals: Typicals = field(default_factory=Typicals)


@dataclass
class SCBusResult:
    id: str
    name: str
    kv: float
    island: int
    ikss_ka: dict  # jenis gangguan -> Ik" (kA)
    skss_mva: Optional[float]  # daya hubung singkat 3 fasa: akar 3 x Un x Ik"
    ip_ka: Optional[float]
    ith_ka: Optional[float]
    ib_ka: Optional[float]  # kapasitas pemutus dari model
    duty_pct: Optional[float]  # Ik" terbesar / kapasitas pemutus x 100
    status: str  # ok | caution | alarm

    def ik_max(self) -> Optional[float]:
        vals = [v for v in self.ikss_ka.values() if v is not None and math.isfinite(v)]
        return max(vals) if vals else None


@dataclass
class ShortCircuitResult:
    status: str  # ok | partial | blocked
    year: int
    case: str
    faults: tuple
    buses: dict = field(default_factory=dict)
    issues: list = field(default_factory=list)
    typical: list = field(default_factory=list)  # [TypicalUse]
    unsolved_buses: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def max_bus(self, fault: str = "3ph") -> Optional[SCBusResult]:
        rows = [b for b in self.buses.values() if b.ikss_ka.get(fault) is not None]
        return max(rows, key=lambda b: b.ikss_ka[fault]) if rows else None


def available() -> bool:
    return importlib.util.find_spec("pandapower") is not None


def _bus_status(ik: Optional[float], ib: Optional[float], ratio: float) -> tuple:
    if ik is None or not pos(ib):
        return "ok", None
    duty = ik / ib * 100.0
    if ik > ib:
        return "alarm", duty
    if ik >= ratio * ib:
        return "caution", duty
    return "ok", duty


def run_short_circuit(
    net: Network, year: int, options: Optional[ShortCircuitOptions] = None, now: Optional[datetime] = None
) -> ShortCircuitResult:
    """Hitung arus hubung singkat semua bus beroperasi pada varian `year`. Model tidak diubah."""
    if not available():
        raise EngineError("Hubung singkat memerlukan pandapower. Pasang dengan: pip install pandapower")
    import pandapower

    opt = options or ShortCircuitOptions()
    if opt.case not in ("max", "min"):
        raise ValueError("case harus 'max' atau 'min'.")
    faults = tuple(f for f in FAULTS if f in opt.faults)
    if not faults:
        raise ValueError("Pilih sedikitnya satu jenis gangguan: " + ", ".join(FAULTS))
    typ = opt.typicals
    res = ShortCircuitResult("ok", year, opt.case, faults)
    bm = net.bus_map()
    in_bus = {b.id for b in net.buses if b.cod <= year}
    if not in_bus:
        res.status = "blocked"
        res.issues.append(Issue("alarm", "PF01", "Tidak ada bus yang beroperasi", f"Model belum memiliki bus yang beroperasi pada varian {year}.", "bus", ""))
        res.meta = _meta(net, year, opt, faults, pandapower.__version__, now)
        return res
    # pemeriksaan data pada model asli; pulau dan jaringan pada model hitung hasil reduksi topologi (saklar)
    issues, lines, trafos, gens, _loads, _caps = _check_data(net, year, bm, in_bus)
    res.issues.extend(issues)
    topo = reduce(net, year)
    if any(i.sev == "alarm" for i in issues):
        res.status = "blocked"
        res.unsolved_buses = sorted(in_bus)
        res.meta = _meta(net, year, opt, faults, pandapower.__version__, now, len(topo.opened))
        return res

    log = TypicalLog()
    cnet = topo.net
    obm, bm = bm, cnet.bus_map()
    kv_of = {b.id: float(b.kv) for b in cnet.buses}
    line_ids = {l.id for l in lines}
    trafo_ids = {t.id for t in trafos}
    ok_gens = {id(g) for g in gens}
    gens = [c for g, c in zip(net.gens, cnet.gens) if id(g) in ok_gens]  # pembangkit anggota dipindah ke bus wakil
    notes: list = []  # asumsi tambahan: pulau yang dihitung mesin native
    sc06: set = set()  # trafo tiga belitan berdata tidak lengkap yang sudah dilaporkan
    for k, ids in enumerate(components(cnet, year)):
        idx = set(ids)
        names = ", ".join(code(i) for i in model_buses(ids, topo))
        incomplete = _incomplete_trafo3s(net, topo, year, idx, in_bus)
        if incomplete:  # pengaman: data tidak lengkap sudah PF01 (memblokir), trafo tidak dipecah reduce
            res.unsolved_buses.extend(model_buses(ids, topo))
            for t3 in incomplete:  # satu temuan per trafo, walau belitannya menyentuh beberapa pulau
                if t3 not in sc06:
                    sc06.add(t3)
                    res.issues.append(
                        Issue("alarm", "SC06", f"Data trafo tiga belitan tidak lengkap: {code(t3)}",
                              "Arus hubung singkat pulau pada belitannya tidak dihitung. Isi MVA ketiga belitan dan Vk "
                              "ketiga pasangan.", "trafo3", t3)
                    )
            continue
        isl_trafos = [t for t in cnet.trafos if t.id in trafo_ids and t.a in idx and t.b in idx]
        isl_gens = [g for g in gens if g.bus in idx]
        t3s = island_trafo3(net, topo, ids)
        why = sc_unsupported(isl_trafos, t3s, typ)
        if not why:
            isl_lines = [l for l in cnet.lines if l.id in line_ids and l.a in idx and l.b in idx]
            ppn = island_ppnet(topo, ids, bm, kv_of, isl_lines, isl_trafos, t3s, isl_gens, typ, log, opt.base_mva)
        if not isl_gens:
            res.unsolved_buses.extend(model_buses(ids, topo))
            res.issues.append(
                Issue("caution", "SC02", f"Pulau tanpa sumber arus hubung singkat: {names}",
                      "Tidak ada pembangkit atau jaringan luar beroperasi pada pulau ini; arus hubung singkatnya tidak dihitung.",
                      "bus", ids[0])
            )
            continue
        extra: dict = {b: (None, None) for b in ids}
        try:
            if why:
                values = _native_island(net, year, topo, ids, faults, opt, log)
            else:
                values = _pandapower_island(ppn, faults, opt, extra)
        except Exception as exc:  # galat mesin: laporkan per pulau, jangan jatuhkan aplikasi
            res.unsolved_buses.extend(model_buses(ids, topo))
            engine = "mesin native" if why else "pandapower"
            res.issues.append(
                Issue("alarm", "SC05", f"Hubung singkat gagal pada pulau {names}", f"{engine}: {exc}", "bus", ids[0])
            )
            continue
        if why:
            members = model_buses(ids, topo)  # sebut bus pertama dan ukurannya, bukan semua bus
            notes.append(f"Pulau {obm[members[0]].nm} ({fm(len(members))} bus) dihitung mesin native "
                         f"(pandapower tidak mendukung {', '.join(why)}); "
                         "ip dan Ith tidak dihitung.")
        # bus anggota (digabung saklar) mendapat arus bus wakilnya; kapasitas pemutus dinilai per bus model
        for bid in model_buses(ids, topo):
            rep = topo.alias.get(bid, bid)
            b = obm[bid]
            ikss = {f: values[rep].get(f) for f in faults}
            ik3 = ikss.get("3ph")
            sk = math.sqrt(3) * float(b.kv) * ik3 if ik3 is not None else None
            row = SCBusResult(bid, b.nm, float(b.kv), k, ikss, sk, extra[rep][0], extra[rep][1], b.ib, None, "ok")
            row.status, row.duty_pct = _bus_status(row.ik_max(), b.ib, opt.caution_ratio)
            res.buses[bid] = row
            if row.status != "ok":
                fault = max((f for f in faults if ikss.get(f) is not None), key=lambda f: ikss[f])
                rule = "SC03" if row.status == "alarm" else "SC04"
                res.issues.append(
                    Issue(row.status, rule,
                          f"Bus {code(bid)}: Ik\" {fm(row.ik_max(), 2)} kA, {fm(row.duty_pct, 0)} % kapasitas pemutus",
                          f"Gangguan {FAULT_TEXT[fault]}, kasus {opt.case}; kapasitas pemutus {fm(b.ib, 1)} kA.",
                          "bus", bid)
                )

    res.typical = log.items()
    for u in res.typical:
        res.issues.append(
            Issue("info", "SC01", f"{u.label} memakai nilai tipikal", "Data kosong diisi nilai tipikal: " + ", ".join(u.fields) + ".", u.kind, u.id)
        )
    if res.unsolved_buses:
        res.status = "partial"
    res.meta = _meta(net, year, opt, faults, pandapower.__version__, now, len(topo.opened), notes)
    return res


def island_ppnet(topo: Reduced, ids: list, bm: dict, kv_of: dict, lines: list, trafos: list, trafo3s: list, gens: list,
                 typ: Typicals, log: TypicalLog, base_mva: float) -> PPNet:
    """Jaringan pandapower hubung singkat satu pulau model hitung `ids` (bus bintang trafo tiga belitan dilewati).
    `lines`, `trafos`, `gens`: elemen model hitung pulau yang sudah lolos pemeriksaan data; `trafo3s`: hasil
    `island_trafo3`; `bm`, `kv_of`: bus dan kV model hitung. Nilai tipikal dicatat ke `log`."""
    ppn = PPNet(empty(base_mva))
    for b in ids:
        if b not in topo.stars:
            add_bus(ppn, bm[b])
    for l in lines:
        add_line(ppn, l, typ, log, zero_seq=True)
    for t in trafos:
        add_trafo(ppn, t, kv_of, typ, log, vkr_typical=True, zero_seq=True, neutral=True)
    for t3 in trafo3s:
        add_trafo3_sc(ppn, t3, kv_of, typ, log)
    for g in gens:
        add_sc_source(ppn, g, bm[g.bus], typ, log)
    return ppn


def _pandapower_island(ppn: PPNet, faults: tuple, opt: ShortCircuitOptions, extra: dict) -> dict:
    """Ik" per bus pulau (id bus wakil -> jenis gangguan -> kA) lewat pandapower `calc_sc`; ip dan Ith gangguan
    3 fasa diisi ke `extra` (id bus -> (ip, Ith))."""
    import pandapower.shortcircuit as sc

    _mark_reference(ppn)
    values: dict = {b: {} for b in ppn.bus_of.values()}
    with quiet():
        for f in faults:
            want_ip = f == "3ph" and opt.ip
            want_ith = f == "3ph" and opt.ith
            sc.calc_sc(ppn.net, fault=f, case=opt.case, ip=want_ip, ith=want_ith, tk_s=opt.tk_s)
            rb = ppn.net.res_bus_sc
            for pi, bid in ppn.bus_of.items():
                v = float(rb.at[pi, "ikss_ka"])
                values[bid][f] = v if math.isfinite(v) else None
                if f == "3ph":
                    ip = float(rb.at[pi, "ip_ka"]) if want_ip and "ip_ka" in rb else None
                    ith = float(rb.at[pi, "ith_ka"]) if want_ith and "ith_ka" in rb else None
                    extra[bid] = (ip if ip is not None and math.isfinite(ip) else None,
                                  ith if ith is not None and math.isfinite(ith) else None)
    return values


def _native_island(net: Network, year: int, topo: Reduced, ids: list, faults: tuple, opt: ShortCircuitOptions,
                   log: TypicalLog) -> dict:
    """Ik" per bus pulau (id bus wakil -> jenis gangguan -> kA) dengan mesin native gangguan satu titik: satu kasus
    urutan per pulau (faktor LU dipakai ulang), gangguan tanpa Zf di setiap bus. Nilai tipikal kasus masuk `log`."""
    from .fault_case import FaultPoint, build_fault_case
    from .fault_native import solve_fault

    first = next(b for b in ids if b not in topo.stars)
    fc = build_fault_case(net, year, ids, FaultPoint("bus", first), opt.case, opt.typicals, opt.base_mva)
    for u in fc.log.items():
        for name in u.fields:
            log.add(u.kind, u.id, u.label, name)
    values: dict = {}
    for i, bid in enumerate(fc.model_bus):
        if bid:  # bus tersembunyi (terminal mesin) dan bintang trafo tiga belitan dilewati
            ib = fc.base_mva / (math.sqrt(3) * fc.kv[i])
            values[bid] = {f: float(solve_fault(fc, f, at=i).ikss_iec_pu * ib) for f in faults}
    return values


def island_trafo3(net: Network, topo: Reduced, ids) -> list:
    """Trafo tiga belitan yang dipecah `reduce` pada pulau model hitung `ids`, dengan ujung hv/mv/lv diganti bus
    wakilnya (penggabungan saklar). Dipakai hitungan semua bus dan cek silang gangguan satu titik (trafo3w)."""
    by_id = {t.id: t for t in net.trafo3s}

    def at(b: str) -> str:
        return topo.alias.get(b, b)

    return [replace(t, hv=at(t.hv), mv=at(t.mv), lv=at(t.lv)) for t in (by_id[i] for i in island_trafo3s(ids, topo))]


def _incomplete_trafo3s(net: Network, topo: Reduced, year: int, idx: set, in_bus: set) -> list:
    """Id trafo tiga belitan beroperasi berdata tidak lengkap (tidak dipecah `reduce`) yang menyentuh pulau `idx`."""
    return [
        t.id for t in net.trafo3s
        if trafo3_connects(t, year, in_bus) and not complete(t)
        and any(topo.alias.get(b, b) in idx for b in (t.hv, t.mv, t.lv))
    ]


def _mark_reference(ppn: PPNet) -> None:
    """pandapower memerlukan satu acuan per pulau; bila tidak ada jaringan luar, mesin terbesar dijadikan acuan.
    Untuk IEC 60909 penanda ini tidak mengubah arus hubung singkat."""
    net = ppn.net
    if len(net.ext_grid):
        return
    if len(net.gen):
        net.gen.loc[net.gen.sn_mva.idxmax(), "slack"] = True


def _meta(
    net: Network, year: int, opt: ShortCircuitOptions, faults: tuple, version: str, now: Optional[datetime], opened: int = 0,
    notes: Optional[list] = None,
) -> dict:
    t = now or datetime.now()
    return {
        "engine": f"pandapower {version}" + ("; mesin native untuk pulau tertentu" if notes else ""),
        "method": "IEC 60909-0, metode sumber tegangan ekuivalen di titik gangguan (pandapower calc_sc)",
        "case": opt.case,
        "faults": [FAULT_TEXT[f] for f in faults],
        "c_factor": "c maks 1,10 dan c min 1,00 untuk tegangan di atas 1 kV (diterapkan pandapower)",
        "tk_s": opt.tk_s,
        "year": year,
        "model_hash": model_hash(net),
        "time": t.isoformat(timespec="seconds"),
        "assumptions": [
            "Beban, kapasitor, dan kapasitansi saluran diabaikan sesuai IEC 60909.",
            "Arus puncak ip dan arus termal Ith dihitung pandapower dengan rumus gangguan jauh dari generator; "
            "pada bus yang dekat pembangkit nilainya pendekatan.",
            "Elemen yang belum beroperasi, sudah pensiun, atau busnya belum beroperasi pada varian ini tidak ikut dihitung.",
        ]
        + ([f"Saklar terbuka: {opened} cabang dikeluarkan dari hitungan seluruhnya."] if opened else [])
        + list(notes or [])
        + ([ZIP_CONSTANT_NOTE] if has_zip(net) else [])
        + opt.typicals.lines(trafo3=bool(net.trafo3s)),
        "validation": VALIDATION,
    }

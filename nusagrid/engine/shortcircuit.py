"""Hubung singkat IEC 60909 semua bus: gangguan 3 fasa, 2 fasa, dan 1 fasa ke tanah per bus (mesin native).

Jalur: Network + tahun varian -> pemeriksaan data (sama dengan aliran daya) -> reduksi topologi yang sama dengan
aliran daya (`core.topology.reduce`: bus yang digabung saklar menjadi satu bus hitung, cabang yang saklarnya terbuka
dikeluarkan) -> per pulau yang memiliki sumber tegangan satu jaringan urutan (`fault_case`, ditambah jaringan metode C
untuk ip dan Ith) -> `sc_native.all_bus` -> hasil per bus, temuan, dan metadata. Bus yang digabung saklar mendapat
arus bus wakilnya.

Gangguan 3 fasa juga diberi arus pemutusan Ib, komponen DC idc, dan Ib asimetris (`sc_native.breaking`) pada waktu
pisah minimum tmin per bus model: `Bus.t_open` bila > 0, selain itu `tmin_s` pilihan studi. Bus yang digabung saklar
memakai arus bus wakil dengan tmin-nya sendiri. idc memakai jaringan metode C per fc/f yang dibutuhkan (satu kasus
per rasio per pulau).

Pilihan standar ANSI (`standard="ansi"`) menambahkan hasil ANSI/IEEE C37 pendekatan per bus (`sc_ansi`, gangguan
3 fasa) dari jaringan X dan jaringan R terpisah; hasil IEC tetap dihitung dan tidak berubah. Siklus pisah kontak per
bus model = `Bus.t_open` x f bila > 0, selain itu `ansi_cycles`; rating pemutus = `Bus.ansi_rating` ("sym" bila
kosong). Bus yang digabung saklar memakai X dan R bus wakil dengan siklus dan rating sendiri. Galat ANSI hanya
mengosongkan kolom ANSI pulau itu (SC05 caution).

Tugas pemutus dinilai per bus model menurut standar terpilih (`SCBusResult.duties`, persen dari rating; rating kosong
tidak dinilai). IEC: "pemutusan" = Ik" terbesar / `ib`, "puncak" = ip / `ib_peak`. ANSI > 1 kV: "interrupting" =
i_int / `ib`, "first-cycle" = puncak / `ib_peak`; ANSI <= 1 kV: "first-cycle" = i_int / `ib`. `duty_pct` dan status
mengikuti tugas terburuk; pada ANSI nilai IEC hanya dilaporkan, dan bus tanpa hasil ANSI tidak dinilai (status
waspada bila ratingnya terisi). `SCBusResult.rated` = rating terisi menurut set rating standar (`rated_names`).

pandapower hanya pembanding (`calc_sc`, tidak wajib terpasang): pada pulau sampai `fault.CHECK_MAX_BUSES` bus yang
dapat dinyatakan sama di pandapower (`pp_net.sc_unsupported` kosong), Ik" tiap jenis gangguan dibandingkan (SC07).
ip dan Ith tidak dibandingkan: m memakai frekuensi sistem (pandapower selalu 50 Hz) dan metode C mengalikan semua
reaktansi sumber dengan fc/f (pandapower tidak, bila R/X = 0).

Metode IEC 60909 tidak memerlukan aliran daya: tegangan sumber ekuivalen c x Un / akar 3 di titik gangguan,
beban dan kapasitansi diabaikan. Data yang kosong diisi nilai tipikal dan setiap pemakaiannya dilaporkan sebagai
temuan SC01.

Kode temuan:
  SC01 info     elemen memakai nilai tipikal
  SC02 caution  bus pada pulau tanpa sumber arus hubung singkat atau hanya berisi inverter (tidak dihitung)
  SC03 alarm    tugas pemutus bus melampaui rating
  SC04 caution  tugas pemutus bus mendekati rating (di atas ambang waspada)
  SC05 alarm    perhitungan gagal pada sebuah pulau; caution bila sebagian tidak dapat dinilai (Ib/idc, ANSI, tugas puncak)
  SC06 alarm    data trafo tiga belitan tidak lengkap (pulau tidak dihitung; pengaman, PF01 sudah memblokir)
  SC07 caution  Ik" mesin native dan pandapower berselisih lebih dari 1 % (semua bus: satu temuan per pulau)
Gangguan satu titik (engine/fault.py, juga SC07):
  SC08 alarm    titik gangguan tidak dapat dihitung
  SC09 info     arus gangguan sangat kecil (< 0,1 kA)
  SC10 caution  geser fasa trafo dalam loop tidak konsisten (juga semua bus: satu temuan per pulau)
  SC11 caution  iterasi arus inverter mode grid code tidak konvergen (hasil iterasi terakhir dipakai; juga
               semua bus: satu temuan per pulau)
Temuan data (PF01, PF02, PF09) berasal dari pemeriksaan yang sama dengan aliran daya.
"""
from __future__ import annotations

import importlib.util
import math
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Optional

import numpy as np

from ..core.model import Network, has_zip, pos
from ..core.topology import Reduced, complete, reduce
from ..core.validate import Issue, components, trafo3_connects
from ..fmt import code, fm
from .convert import _check_data, island_trafo3s, model_buses
from .pp_net import PPNet, add_bus, add_line, add_sc_source, add_trafo, add_trafo3_sc, empty, quiet, sc_unsupported
from .postprocess import model_hash
from .schema import ZIP_CONSTANT_NOTE
from .typical import GRID_TYPES, INVERTER_TYPES, TypicalLog, Typicals, data_source

if TYPE_CHECKING:
    from .sc_ansi import AnsiBus

FAULTS = ("3ph", "2ph", "1ph")
FAULT_TEXT = {"3ph": "3 fasa", "2ph": "2 fasa", "2ph_g": "2 fasa ke tanah", "1ph": "1 fasa ke tanah"}

RULES = {
    "SC01": ("info", "Elemen memakai nilai tipikal"),
    "SC02": ("caution", "Bus tanpa sumber arus hubung singkat"),
    "SC03": ("alarm", "Tugas pemutus melampaui rating"),
    "SC04": ("caution", "Tugas pemutus mendekati rating"),
    # tingkat bawaan alarm (pulau gagal); temuan "sebagian tidak dapat dinilai" diberi tingkat waspada
    "SC05": ("alarm", "Perhitungan hubung singkat gagal (alarm) atau sebagian tidak dapat dinilai (waspada)"),
    "SC06": ("alarm", "Data trafo tiga belitan tidak lengkap"),
    "SC07": ("caution", "Ik\" mesin native dan pandapower berselisih lebih dari 1 %"),
    "SC08": ("alarm", "Titik gangguan tidak dapat dihitung"),
    "SC09": ("info", "Arus gangguan sangat kecil"),
    "SC10": ("caution", "Geser fasa trafo dalam loop tidak konsisten"),
    "SC11": ("caution", "Iterasi inverter grid code tidak konvergen"),
}

VALIDATION = (
    "Mesin native diuji terhadap rumus analitik IEC 60909 (sumber jaringan luar dan saluran; gangguan 1 fasa dengan "
    "Z0 = Z1) dan terhadap pandapower calc_sc pada model contoh serta IEEE 14/30."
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
    cross_check: bool = True  # bandingkan Ik" dengan pandapower (SC07)
    standard: str = "iec"  # "iec" | "ansi": ansi menambahkan hasil ANSI/IEEE C37 pendekatan (IEC tetap dihitung)
    tmin_s: float = 0.1  # waktu pisah minimum bawaan untuk Ib dan idc (detik), dipakai bila Bus.t_open kosong atau <= 0
    ansi_cycles: float = 3.0  # waktu pisah kontak ANSI bawaan (siklus), dipakai bila Bus.t_open kosong atau <= 0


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
    duty_pct: Optional[float]  # tugas pemutus terburuk (persen dari rating)
    status: str  # ok | caution | alarm
    ib_sym_ka: Optional[float] = None  # arus pemutusan simetris Ib IEC 60909, gangguan 3 fasa
    idc_ka: Optional[float] = None  # komponen DC pada tmin
    ib_asym_ka: Optional[float] = None  # akar(Ib^2 + idc^2)
    tmin_s: Optional[float] = None  # waktu pisah minimum yang dipakai (detik)
    ansi: Optional[AnsiBus] = None  # hasil ANSI/IEEE C37 pendekatan, hanya bila standard == "ansi"
    duties: dict = field(default_factory=dict)  # nama tugas pemutus -> persen dari rating
    rated: tuple = ()  # rating pemutus bus model yang terisi dan dipakai standar ini ("pemutusan", "puncak")
    inv_modes: tuple = ()  # mode inverter pulau pada hasil IEC ("iec", "gridcode")
    ansi_inv_modes: tuple = ()  # mode inverter pulau pada hasil ANSI (juga pada kasus minimum)
    gc_iter: int = 0  # iterasi inverter grid code untuk gangguan di bus ini (IEC, terbanyak antar jenis gangguan)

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


def rated_names(bus, standard: str) -> tuple:
    """Rating pemutus bus model `bus` yang terisi menurut set rating standar itu: IEC dan ANSI > 1 kV memakai
    `ib` ("pemutusan") dan `ib_peak` ("puncak"); ANSI <= 1 kV (C37.13) hanya `ib`."""
    from .sc_ansi import LV_KV

    names = [("pemutusan", bus.ib), ("puncak", bus.ib_peak)]
    if standard == "ansi" and float(bus.kv) <= LV_KV:
        names = names[:1]
    return tuple(n for n, v in names if pos(v))


def _duty_inputs(row: SCBusResult, bus, standard: str) -> list:
    """[(nama tugas, nama arus, arus kA, nama rating, rating kA)] bus model `bus`, hanya tugas yang datanya ada."""
    if standard == "iec":
        items = [("pemutusan", "Ik\"", row.ik_max(), "pemutusan", bus.ib),
                 ("puncak", "Arus puncak ip", row.ip_ka, "puncak", bus.ib_peak)]
    elif row.ansi is None:
        items = []
    elif row.ansi.lv:  # C37.13: rating pemutusan dibandingkan arus first-cycle x MF
        items = [("first-cycle", "Arus first-cycle simetris x MF", row.ansi.i_int_ka, "pemutusan", bus.ib)]
    else:
        items = [("interrupting", "Arus interrupting", row.ansi.i_int_ka, "pemutusan", bus.ib),
                 ("first-cycle", "Arus puncak first-cycle", row.ansi.i_peak_ka, "puncak", bus.ib_peak)]
    return [x for x in items if x[2] is not None and math.isfinite(x[2]) and pos(x[4])]


def _peak_unassessed(row: SCBusResult, bus, standard: str) -> bool:
    """True bila rating puncak diisi dan dipakai standar ini, tetapi arus puncaknya tidak ada."""
    if not pos(bus.ib_peak):
        return False
    if standard == "iec":
        peak = row.ip_ka
    elif row.ansi is None or row.ansi.lv:  # ANSI gagal sudah SC05; <= 1 kV tidak memakai rating puncak
        return False
    else:
        peak = row.ansi.i_peak_ka
    return peak is None or not math.isfinite(peak)


def _peak_issue(ids: list) -> Issue:
    shown = ", ".join(code(b) for b in ids[:10]) + (f" dan {fm(len(ids) - 10)} bus lain" if len(ids) > 10 else "")
    return Issue("caution", "SC05", f"Tugas puncak tidak dinilai di {fm(len(ids))} bus",
                 f"Rating puncak diisi tetapi arus puncak tidak dihitung pada bus {shown}. Pilih gangguan 3 fasa dan "
                 "hitungan arus puncak.", "bus", ids[0])


def _check_duties(row: SCBusResult, bus, opt: ShortCircuitOptions) -> Optional[Issue]:
    """Isi `rated`, `duties`, `duty_pct`, dan `status` baris; satu temuan SC03/SC04 untuk tugas terburuk bila
    melampaui ambang (tugas lain yang juga melampaui disebut di detail). Bus berating tanpa hasil ANSI (SC05) tidak
    dinilai dan berstatus waspada, bukan normal."""
    row.rated = rated_names(bus, opt.standard)
    checked = [(x, _bus_status(x[2], x[4], opt.caution_ratio)) for x in _duty_inputs(row, bus, opt.standard)]
    if not checked:
        if opt.standard == "ansi" and row.ansi is None and row.rated:
            row.status = "caution"
        return None
    row.duties = {x[0]: pct for x, (_status, pct) in checked}
    (name, label, ka, rating_name, rating), (row.status, row.duty_pct) = max(checked, key=lambda c: c[1][1])
    if row.status == "ok":
        return None
    if opt.standard == "iec":
        faults = [f for f in row.ikss_ka if row.ikss_ka[f] is not None]
        fault = max(faults, key=lambda f: row.ikss_ka[f]) if name == "pemutusan" else "3ph"
        std, case = "IEC 60909", opt.case
    else:  # ANSI: gangguan 3 fasa, selalu kasus maksimum
        fault, std, case = "3ph", "ANSI/IEEE C37 (pendekatan)", "max"
    det = (f"{label} {fm(ka, 2)} kA terhadap rating {rating_name} {fm(rating, 1)} kA. "
           f"Gangguan {FAULT_TEXT[fault]}, standar {std}, kasus {case}.")
    others = [f"{x[0]} {fm(pct, 0)} %" for x, (status, pct) in checked if x[0] != name and status != "ok"]
    if others:
        det += " Tugas lain yang juga melampaui ambang: " + ", ".join(others) + "."
    return Issue(row.status, "SC03" if row.status == "alarm" else "SC04",
                 f"Bus {code(row.id)}: tugas {name} {fm(row.duty_pct, 0)} % dari rating", det, "bus", row.id)


def run_short_circuit(
    net: Network, year: int, options: Optional[ShortCircuitOptions] = None, now: Optional[datetime] = None
) -> ShortCircuitResult:
    """Hitung arus hubung singkat semua bus beroperasi pada varian `year`. Model tidak diubah."""
    from . import fault as single  # fault mengimpor modul ini, jadi diimpor di sini
    from .fault_case import FaultPoint, build_fault_case, inverter_data
    from .sc_native import FC_F, all_bus

    opt = options or ShortCircuitOptions()
    if opt.case not in ("max", "min"):
        raise ValueError("case harus 'max' atau 'min'.")
    if opt.standard not in ("iec", "ansi"):
        raise ValueError("standard harus 'iec' atau 'ansi'.")
    if not opt.tmin_s > 0:
        raise ValueError("tmin_s harus lebih dari 0 detik.")
    if opt.standard == "ansi" and not opt.ansi_cycles > 0:
        raise ValueError("ansi_cycles harus lebih dari 0 siklus.")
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
        res.meta = _meta(net, year, opt, faults, now)
        return res
    # pemeriksaan data pada model asli; pulau dan jaringan pada model hitung hasil reduksi topologi (saklar)
    issues, lines, trafos, gens, _loads, _caps = _check_data(net, year, bm, in_bus)
    res.issues.extend(issues)
    topo = reduce(net, year)
    if any(i.sev == "alarm" for i in issues):
        res.status = "blocked"
        res.unsolved_buses = sorted(in_bus)
        res.meta = _meta(net, year, opt, faults, now, len(topo.opened))
        return res

    log = TypicalLog()
    cnet = topo.net
    obm, bm = bm, cnet.bus_map()
    kv_of = {b.id: float(b.kv) for b in cnet.buses}
    line_ids = {l.id for l in lines}
    trafo_ids = {t.id for t in trafos}
    ok_gens = {id(g) for g in gens}
    gens = [c for g, c in zip(net.gens, cnet.gens) if id(g) in ok_gens]  # pembangkit anggota dipindah ke bus wakil
    with_pp = opt.cross_check and available()
    want_c = "3ph" in faults and (opt.ip or opt.ith)  # jaringan metode C untuk kappa
    want_ib = "3ph" in faults
    f_hz = float(net.f_hz)
    gen_of = {g.id: g for g in cnet.gens}
    tmin_of = {bid: (float(obm[bid].t_open) if pos(obm[bid].t_open) else opt.tmin_s) for bid in in_bus}
    want_ansi = opt.standard == "ansi"
    cycles_of = {bid: (float(obm[bid].t_open) * f_hz if pos(obm[bid].t_open) else opt.ansi_cycles) for bid in in_bus}
    bad_t_open = sorted(bid for bid in in_bus if obm[bid].t_open is not None and not pos(obm[bid].t_open))
    skipped: list = []  # (nama bus pertama, jumlah bus, alasan) pulau yang tidak dibandingkan dengan pandapower
    compared = False
    sc06: set = set()  # trafo tiga belitan berdata tidak lengkap yang sudah dilaporkan
    no_peak: list = []  # bus model berating puncak tanpa arus puncak
    iec_gridcode = ansi_gridcode = False  # ada pulau dengan inverter grid code pada hasil IEC / ANSI (asumsi)
    ansi_iec_inv = False  # ada inverter mode IEC pada jaringan ANSI (asumsi)
    inverters: dict = {}  # id pembangkit -> data inverter yang dipakai (tampilan dan ekspor)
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
        isl_gens = [g for g in gens if g.bus in idx]
        if not isl_gens:
            res.unsolved_buses.extend(model_buses(ids, topo))
            res.issues.append(
                Issue("caution", "SC02", f"Pulau tanpa sumber arus hubung singkat: {names}",
                      "Tidak ada pembangkit atau jaringan luar beroperasi pada pulau ini; arus hubung singkatnya tidak dihitung.",
                      "bus", ids[0])
            )
            continue
        try:
            point = FaultPoint("bus", next(b for b in ids if b not in topo.stars))
            fc = build_fault_case(net, year, ids, point, opt.case, typ, opt.base_mva, topo=topo)
            if fc.vsources:
                fcc = None
                if want_c:
                    fcc = build_fault_case(net, year, ids, point, opt.case, typ, opt.base_mva, method_c=FC_F, topo=topo)
                ab = all_bus(fc, fcc, faults, opt.tk_s, f_hz)
                values, extra = _island_values(fc, ab, faults, opt)
        except Exception as exc:  # galat mesin: laporkan per pulau, jangan jatuhkan aplikasi
            res.unsolved_buses.extend(model_buses(ids, topo))
            res.issues.append(
                Issue("alarm", "SC05", f"Hubung singkat gagal pada pulau {names}", f"mesin native: {exc}", "bus", ids[0])
            )
            continue
        if not fc.vsources:  # sumber arus saja: tidak ada tegangan sumber untuk Ik"
            res.unsolved_buses.extend(model_buses(ids, topo))
            res.issues.append(
                Issue("caution", "SC02", f"Pulau hanya berisi sumber arus (inverter): {names}",
                      "Tidak ada jaringan luar atau mesin sinkron beroperasi pada pulau ini; arus hubung singkatnya "
                      "tidak dihitung.", "bus", ids[0])
            )
            continue
        logs = [fc.log]  # log nilai tipikal semua kasus pulau ini (jaringan idc dan ANSI ikut, SC01)
        brk: dict = {}  # id bus model -> (Ib, idc, Ib asimetris) kA
        if want_ib:  # gagal di sini tidak membuang Ik", ip, Ith pulau: hanya kolom Ib/idc kosong
            try:
                brk = _island_breaking(net, year, ids, point, opt, topo, fc, ab, gen_of, tmin_of, f_hz, logs)
            except Exception as exc:
                res.issues.append(
                    Issue("caution", "SC05", f"Arus pemutusan Ib/idc gagal pada pulau {names}",
                          f"mesin native: {exc}; Ik\", ip, Ith tetap dihitung.", "bus", ids[0])
                )
        ansi_of: dict = {}  # id bus model -> AnsiBus
        ansi_inv: dict = {}  # data inverter jaringan ANSI pulau ini
        if want_ansi:  # gagal di sini tidak membuang hasil IEC pulau: hanya kolom ANSI kosong
            try:
                ansi_of = _island_ansi(net, year, ids, point, opt, topo, fc, gen_of, cycles_of, obm, logs, ansi_inv)
            except Exception as exc:
                res.issues.append(
                    Issue("caution", "SC05", f"Hasil ANSI gagal pada pulau {names}",
                          f"mesin native: {exc}; hasil IEC tetap dihitung.", "bus", ids[0])
                )
        for lg in logs:
            for u in lg.items():
                for name in u.fields:
                    log.add(u.kind, u.id, u.label, name)
        members = model_buses(ids, topo)
        inverters.update(ansi_inv)
        inverters.update(inverter_data(fc))
        inv_modes = tuple(sorted({s.mode for s in fc.isources}))
        index = {bid: i for i, bid in enumerate(fc.model_bus) if bid}
        gridcode = ab.gridcode  # kasus IEC (kasus minimum tanpa inverter); ANSI selalu kasus maksimum
        gridcode_ansi = any(a.iterations > 0 for a in ansi_of.values())
        iec_gridcode = iec_gridcode or gridcode
        ansi_gridcode = ansi_gridcode or gridcode_ansi
        ansi_iec_inv = ansi_iec_inv or (want_ansi and any(g.tp in INVERTER_TYPES and g.sc_mode != "gridcode"
                                                          for g in isl_gens))
        sc11 = _sc11(fc, ab, ansi_of, obm, members) if gridcode or gridcode_ansi else None
        if sc11 is not None:
            res.issues.append(sc11)
        if ab.shift_inconsistent:  # pulau disebut lewat bus pertama dan ukurannya
            res.issues.append(
                Issue("caution", "SC10", "Geser fasa trafo dalam loop tidak konsisten",
                      f"Pulau: {obm[members[0]].nm} ({fm(len(members))} bus). Geser fasa trafo pada suatu loop tidak "
                      "saling meniadakan, sehingga ada arus sirkulasi sebelum gangguan. Periksa vector group dan geser "
                      "fasa trafo.", "bus", members[0])
            )
        if with_pp:
            isl_trafos = [t for t in cnet.trafos if t.id in trafo_ids and t.a in idx and t.b in idx]
            t3s = island_trafo3(net, topo, ids)
            why = sc_unsupported(isl_trafos, t3s, typ)
            reason = None
            if gridcode:  # Ketetapan 6: pandapower tidak punya mode ini; dicatat di asumsi, bukan SC07
                reason = "pulau memuat inverter mode grid code (pandapower tidak mempunyai mode ini)"
            elif len(ids) > single.CHECK_MAX_BUSES:
                reason = f"lebih dari {single.CHECK_MAX_BUSES} bus"
            elif ab.shift_inconsistent:
                reason = "geser fasa trafo dalam loop tidak konsisten (pandapower mengabaikan geser fasa trafo)"
            elif why:
                reason = f"pandapower tidak mendukung {', '.join(why)}"
            else:
                try:
                    isl_lines = [l for l in cnet.lines if l.id in line_ids and l.a in idx and l.b in idx]
                    # nilai tipikal sudah dicatat dari kasus native
                    ppn = island_ppnet(topo, ids, bm, kv_of, isl_lines, isl_trafos, t3s, isl_gens, typ, TypicalLog(),
                                       opt.base_mva)
                    ref = _pandapower_island(ppn, faults, replace(opt, ip=False, ith=False), {})
                except Exception as exc:  # pembanding gagal: hasil native tetap dilaporkan
                    reason = f"pandapower gagal ({exc})"
                else:
                    compared = True
                    res.issues.extend(_sc07(members, topo, faults, opt, values, ref))
            if reason is not None:  # pulau disebut lewat bus pertama dan ukurannya, bukan semua bus
                skipped.append((obm[members[0]].nm, len(members), reason))
        # bus anggota (digabung saklar) mendapat arus bus wakilnya; kapasitas pemutus dinilai per bus model
        for bid in model_buses(ids, topo):
            rep = topo.alias.get(bid, bid)
            b = obm[bid]
            ikss = {f: values[rep].get(f) for f in faults}
            ik3 = ikss.get("3ph")
            sk = math.sqrt(3) * float(b.kv) * ik3 if ik3 is not None else None
            row = SCBusResult(bid, b.nm, float(b.kv), k, ikss, sk, extra[rep][0], extra[rep][1], b.ib, None, "ok",
                              *brk.get(bid, (None, None, None)), tmin_of[bid], ansi_of.get(bid))
            row.inv_modes = inv_modes
            row.ansi_inv_modes = tuple(sorted({v["mode"] for v in ansi_inv.values()}))
            row.gc_iter = int(ab.iterations[index[rep]]) if ab.gridcode else 0
            res.buses[bid] = row
            issue = _check_duties(row, b, opt)
            if issue is not None:
                res.issues.append(issue)
            if _peak_unassessed(row, b, opt.standard):
                no_peak.append(bid)

    if no_peak:
        res.issues.append(_peak_issue(no_peak))

    res.typical = log.items()
    xr_src = data_source(any('X/R mesin (X"d/Ra)' in u.fields for u in res.typical),
                         any(g.tp not in GRID_TYPES and g.tp not in INVERTER_TYPES and pos(g.xr_g) for g in gens))
    k_src = data_source(any("k arus hubung singkat" in u.fields for u in res.typical),
                        any(g.id in inverters and pos(g.k_sc) for g in gens))  # inverter yang benar-benar dipakai
    for u in res.typical:
        res.issues.append(
            Issue("info", "SC01", f"{u.label} memakai nilai tipikal", "Data kosong diisi nilai tipikal: " + ", ".join(u.fields) + ".", u.kind, u.id)
        )
    if res.unsolved_buses:
        res.status = "partial"
    version = None
    if compared:
        import pandapower

        version = pandapower.__version__
    notes = ((_breaking_notes(opt, bad_t_open, xr_src) if want_ib else [])
             + (_ansi_notes(opt, xr_src, ansi_iec_inv, ansi_gridcode) if want_ansi else [])
             + _check_notes(opt, skipped))
    notes += _gridcode_notes(iec_gridcode, ansi_gridcode)
    if opt.standard == "iec" and any(pos(obm[bid].ib_peak) for bid in in_bus):
        notes.append("Tugas puncak dinilai dari ip hubung singkat 3 fasa.")
    res.meta = _meta(net, year, opt, faults, now, len(topo.opened), notes, version, k_src)
    res.meta["inverters"] = inverters
    return res


def _sc11(fc, ab, ansi_of: dict, obm: dict, members: list) -> Optional[Issue]:
    """Satu temuan SC11 per pulau bila iterasi inverter grid code tidak konvergen di suatu bus model (IEC, semua jenis
    gangguan, atau ANSI); bus tersembunyi (terminal mesin, bintang trafo tiga belitan) tidak dihitung."""
    rows = [i for i, bid in enumerate(fc.model_bus) if bid and not ab.converged[i]]
    bad_ansi = [a for a in ansi_of.values() if not a.converged]
    if not rows and not bad_ansi:
        return None
    its = [int(ab.iterations[i]) for i in rows] + [a.iterations for a in bad_ansi]
    resid = [float(ab.residual[i]) for i in rows] + [a.residual for a in bad_ansi]
    where = []
    if rows:
        where.append(f"{fm(len(rows))} bus gangguan IEC")
    if bad_ansi:
        where.append(f"{fm(len(bad_ansi))} bus ANSI")
    return Issue("caution", "SC11", "Iterasi inverter grid code tidak konvergen",
                 f"Pulau: {obm[members[0]].nm} ({fm(len(members))} bus). Iterasi arus inverter grid code berhenti "
                 f"setelah {max(its)} iterasi di {' dan '.join(where)} dengan sisa terbesar {max(resid):.2e} pu; "
                 "hasil iterasi terakhir dipakai.", "bus", members[0])


def _gridcode_notes(iec: bool, ansi: bool) -> list:
    """Baris asumsi inverter grid code pada hitungan semua bus: `iec` = hasil IEC memuat inverter grid code (kasus
    minimum tidak pernah), `ansi` = jaringan ANSI (selalu kasus maksimum) memuatnya."""
    from . import fault as single

    notes: list = []
    if iec:
        notes += list(single.GRIDCODE_NOTES) + [
            "Semua bus: arus inverter grid code diiterasi per bus gangguan dan per jenis gangguan (tanpa Zf). Arus "
            "puncak ip memakai bagian inverter sebagai besaran √2·|I inverter di bus| tanpa komponen DC; Ib = Ib "
            "sumber tegangan + |I inverter di bus| (μ = 1), dibatasi Ik\"; Ith dari Ik\" fasor; idc tanpa sumbangan "
            "inverter.",
        ]
    elif ansi:  # hanya ANSI (mis. kasus minimum IEC tanpa inverter): aturan iterasi tanpa baris khusus IEC
        notes.append(single.GRIDCODE_ITERATION_NOTE)
    if ansi:
        notes.append(
            "ANSI: inverter grid code memakai Iq hasil iterasi gangguan 3 fasa di bus itu pada jaringan X "
            "(E = 1,0 pu, ΔV terhadap 1,0 pu), dijumlah sebagai besaran dan dihitung sebagai sumber jauh pada NACD."
        )
    return notes


def _island_breaking(net: Network, year: int, ids: list, point, opt: ShortCircuitOptions, topo: Reduced, fc, ab,
                     gen_of: dict, tmin_of: dict, f_hz: float, logs: list) -> dict:
    """Ib, idc, Ib asimetris (kA) per bus model pulau: arus bus wakil, tmin bus model itu sendiri. Satu jaringan
    metode C komponen DC (mesin sinkron dengan R stator nyata) per fc/f yang dibutuhkan; log nilai tipikalnya
    ditambahkan ke `logs`."""
    from .fault_case import build_fault_case
    from .sc_native import breaking, idc_ratio, source_ratings

    index = {bid: i for i, bid in enumerate(fc.model_bus) if bid}
    members = model_buses(ids, topo)
    rows = np.array([index[topo.alias.get(bid, bid)] for bid in members], dtype=int)
    tmin = np.array([tmin_of[bid] for bid in members], dtype=float)
    by_ratio = {
        r: build_fault_case(net, year, ids, point, opt.case, opt.typicals, opt.base_mva, method_c=r, topo=topo, dc=True)
        for r in sorted(set(idc_ratio(f_hz, tmin).tolist()))
    }
    logs.extend(c.log for c in by_ratio.values())
    sn_pu, sync = source_ratings(fc, gen_of, opt.typicals, fc.log)
    ib, idc, asym = breaking(fc, by_ratio, ab, tmin, f_hz, sn_pu, sync, rows=rows)
    base = fc.base_mva / (math.sqrt(3) * fc.kv[rows])
    out: dict = {}
    for i, bid in enumerate(members):
        vals = tuple(float(a[i] * base[i]) for a in (ib, idc, asym))
        out[bid] = tuple(v if math.isfinite(v) else None for v in vals)
    return out


def _island_ansi(net: Network, year: int, ids: list, point, opt: ShortCircuitOptions, topo: Reduced, fc,
                 gen_of: dict, cycles_of: dict, obm: dict, logs: list, inverters: dict) -> dict:
    """AnsiBus per bus model pulau: X dan R bus wakil, siklus dan rating bus model itu sendiri. Kedua jaringan ANSI
    selalu kasus maksimum, juga pada studi kasus minimum; log nilai tipikalnya (mis. inverter, X/R mesin) ditambahkan
    ke `logs` dan data inverternya ke `inverters` (kasus minimum IEC tidak memuat inverter)."""
    from .fault_case import build_fault_case, inverter_data
    from .typical import GRID_TYPES
    from . import sc_ansi

    index = {bid: i for i, bid in enumerate(fc.model_bus) if bid}
    members = model_buses(ids, topo)
    rows = np.array([index[topo.alias.get(bid, bid)] for bid in members], dtype=int)
    cx = build_fault_case(net, year, ids, point, "max", opt.typicals, opt.base_mva, topo=topo, ansi="x")
    cr = build_fault_case(net, year, ids, point, "max", opt.typicals, opt.base_mva, topo=topo, ansi="r")
    logs.extend((cx.log, cr.log))
    inverters.update(inverter_data(cx))
    remote = np.array([gen_of[v.gen].tp in GRID_TYPES for v in cx.vsources], dtype=bool)
    rating = [obm[bid].ansi_rating if obm[bid].ansi_rating in sc_ansi.RATINGS else "sym" for bid in members]
    out = sc_ansi.ansi_all_bus(cx, cr, [float(obm[bid].kv) for bid in members],
                               [cycles_of[bid] for bid in members], rating, remote, rows=rows)
    return dict(zip(members, out))


def _xr_text(opt: ShortCircuitOptions, xr_src: str) -> str:
    """Asal X/R mesin sinkron untuk teks asumsi (`typical.data_source`)."""
    if xr_src == "data":
        return "X/R mesin dari data pembangkit"
    return (f"X/R mesin dari data pembangkit; yang kosong memakai X/R tipikal {fm(opt.typicals.gen_xr, 0)} "
            "(C37.010: 40 sampai 120; SC01)")


def _ansi_notes(opt: ShortCircuitOptions, xr_src: str = "typical", iec_inv: bool = True,
                gridcode: bool = False) -> list:
    """Baris asumsi hasil ANSI/IEEE C37 pendekatan (hanya pada pilihan standar ANSI). `iec_inv`: ada inverter mode
    IEC (baris k x In); `gridcode`: ada juga inverter grid code (baris k x In menyebut mode IEC)."""
    inv = []
    if iec_inv:
        inv = [("ANSI: arus inverter mode IEC k·In" if gridcode else "ANSI: arus inverter k·In")
               + " dijumlah sebagai besaran pada jaringan X (seperti Ik\" IEC), tanpa faktor asimetri dan MF."]
    return [
        "Hasil ANSI: pendekatan rumus tertutup, bukan tabel C37.010/C37.13 (spec §13.5). Hanya gangguan 3 fasa; "
        "pemeriksaan tugas ANSI gangguan 1 fasa ke tanah belum tersedia.",
        "ANSI selalu kasus maksimum (rating peralatan); kasus minimum tidak berlaku untuk ANSI.",
        "ANSI: E = 1,0 pu tanpa faktor c, KT, dan KS (impedansi jaringan luar tetap impedansi fisik "
        "|Zq| = 1,1·Un²/Sk\", IEC 60909-0 pers. (6)); X dan R di titik gangguan dari jaringan X (R = 0) dan "
        "jaringan R (X = 0) terpisah; Isym = E/X; R = 0 memberi X/R tak hingga (faktor pada batasnya); geser fasa "
        "trafo diabaikan.",
        "ANSI: model tanpa motor, jadi jaringan first-cycle dan interrupting sama; mesin sinkron memakai X\"d "
        "(C37.010, faktor 1,0 untuk generator turbin dan hidro beramortisseur).",
        (f"ANSI: R mesin sinkron pada jaringan R = R stator nyata X\"d/Ra dengan X/R mesin tipikal "
         f"{fm(opt.typicals.gen_xr, 0)} (C37.010: 40 sampai 120; model belum punya data X/R pembangkit, SC01), bukan "
         "R\"Gf fiktif IEC yang hanya untuk ip." if xr_src == "typical" else
         f"ANSI: R mesin sinkron pada jaringan R = R stator nyata X\"d/Ra dengan {_xr_text(opt, xr_src)}, bukan "
         "R\"Gf fiktif IEC yang hanya untuk ip."),
        "ANSI first-cycle: asimetris rms = Isym·√(1 + 2·e^(−4π·0,5/(X/R))) (τ = 0,5 siklus); puncak = "
        "√2·Isym·(1,02 + 0,98·e^(−3/(X/R))).",
        "ANSI interrupting > 1 kV: MF pemutus berbasis simetris (\"sym\") = max(1, √(1 + 2·e^(−4πt/(X/R))) / "
        "√(1 + 2·e^(−4πt/17))) dengan X/R uji 17 (C37.04/C37.010); pemutus berbasis total (\"total\") = "
        "√(1 + 2·e^(−4πt/(X/R))); t = siklus pisah kontak. Rating kosong dianggap \"sym\".",
        "ANSI ≤ 1 kV (C37.13, power circuit breaker tanpa sekring): MF = max(1, (1 + e^(−π/(X/R))) / "
        "(1 + e^(−π/6,6))) dengan X/R uji 6,6, pada arus first-cycle.",
        "ANSI: MF lokal = MF jauh (konservatif, tanpa kredit peluruhan AC). NACD = Σ|I sumber jauh| / Σ|I semua "
        "sumber| dilaporkan saja; jauh = jaringan luar dan inverter, lokal = mesin sinkron.",
    ] + inv + [
        f"ANSI: siklus pisah kontak per bus = waktu buka pemutus × f; kosong atau ≤ 0 memakai bawaan studi "
        f"{fm(opt.ansi_cycles, 1)} siklus.",
    ]


def _breaking_notes(opt: ShortCircuitOptions, bad_t_open: list, xr_src: str = "typical") -> list:
    """Baris asumsi rumus Ib, idc, dan Ib asimetris IEC 60909, beserta bawaan tmin."""
    notes = [
        "Arus pemutusan simetris Ib = |I\"k − Σ (ΔU\"G / (c·Un/√3))·(1 − μ)·I\"kG| (IEC 60909-0:2016 pers. (75)), "
        "ΔU\"G = I\"kG × X\"dK (reaktansi subtransien mesin termasuk KS, tanpa R\"G); q = 1 karena model tidak punya "
        "motor asinkron. Jaringan luar dan inverter μ = 1 (bagian inverter Ik\"2 ditambahkan tanpa reduksi).",
        "I\"kG adalah bagian sumber tegangan saja (superposisi, tanpa pengaruh injeksi inverter). Reduksi dihitung pada "
        "fasor bagian sumber tegangan lalu diskalakan ke Ik\"1; pendekatan bila geser fasa trafo dalam loop tidak "
        "konsisten (SC10). Ib dibatasi tidak melebihi Ik\".",
        "μ = 0,84 + 0,26·e^(−0,26x) (tmin 0,02 s); 0,71 + 0,51·e^(−0,30x) (0,05 s); 0,62 + 0,72·e^(−0,32x) (0,10 s); "
        "0,56 + 0,94·e^(−0,38x) (0,25 s); x = I\"kG/IrG dengan IrG dari daya pengenal mesin Sn (bisa nilai "
        "tipikal); μ = 1 bila x ≤ 2, μ ≤ 1, interpolasi linear di antara tmin, tmin di bawah 0,02 s memakai kurva "
        "0,02 s dan di atas 0,25 s memakai kurva 0,25 s.",
        "Komponen DC idc = √2·Ik\"1 (bagian sumber tegangan)·e^(−2π·f·tmin·R/X), R/X metode C pada fc/f menurut "
        "f·tmin: kurang dari 1 → 0,27; kurang dari 2,5 → 0,15; kurang dari 5 → 0,092; 5 ke atas (termasuk "
        "f·tmin ≥ 12,5) → 0,055 (IEC 60909-0:2016 §4.4); bagian inverter tanpa komponen DC. "
        "Ib asimetris = √(Ib² + idc²).",
        (f"idc: R mesin sinkron = R stator nyata X\"d/Ra dengan X/R mesin tipikal {fm(opt.typicals.gen_xr, 0)} "
         "(model belum punya data X/R pembangkit, SC01)" if xr_src == "typical" else
         f"idc: R mesin sinkron = R stator nyata X\"d/Ra dengan {_xr_text(opt, xr_src)}")
        + "; R\"Gf fiktif (0,05/0,07/0,15·X\"d) hanya untuk ip dan κ (IEC 60909-0 §6.6.1).",
        f"Waktu pisah minimum tmin per bus = waktu buka pemutus bus; kosong memakai bawaan studi {fm(opt.tmin_s, 2)} s.",
    ]
    if bad_t_open:
        shown = ", ".join(code(b) for b in bad_t_open[:10]) + (f" dan {fm(len(bad_t_open) - 10)} bus lain"
                                                              if len(bad_t_open) > 10 else "")
        notes.append(f"Waktu buka ≤ 0 diabaikan pada bus {shown}; memakai bawaan studi {fm(opt.tmin_s, 2)} s.")
    return notes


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


def _island_values(fc, ab, faults: tuple, opt: ShortCircuitOptions) -> tuple:
    """Hasil `sc_native.all_bus` dalam kA per bus model hitung: (id -> jenis gangguan -> Ik", id -> (ip, Ith)).
    Bus tersembunyi (terminal mesin) dan bintang trafo tiga belitan dilewati."""

    def ka(arr, i: int, base: float) -> Optional[float]:
        if arr is None:
            return None
        v = float(arr[i]) * base
        return v if math.isfinite(v) else None

    values: dict = {}
    extra: dict = {}
    for i, bid in enumerate(fc.model_bus):
        if not bid:
            continue
        base = fc.base_mva / (math.sqrt(3) * fc.kv[i])
        values[bid] = {f: ka(ab.ikss_pu[f], i, base) for f in faults}
        extra[bid] = (ka(ab.ip_pu if opt.ip else None, i, base), ka(ab.ith_pu if opt.ith else None, i, base))
    return values, extra


def _sc07(members: list, topo: Reduced, faults: tuple, opt: ShortCircuitOptions, values: dict, ref: dict) -> list:
    """Satu temuan SC07 bila Ik" native dan pandapower (`ref`) pada pulau berselisih lebih dari `CHECK_TOL`."""
    from .fault import CHECK_FLOOR_KA, CHECK_TOL

    bad: dict = {}  # id bus model -> (selisih relatif, jenis, native, pandapower) terburuk
    for bid in members:
        rep = topo.alias.get(bid, bid)
        for f in faults:
            a, b = values[rep].get(f), ref.get(rep, {}).get(f)
            if a is None or b is None or abs(a - b) <= max(CHECK_TOL * abs(b), CHECK_FLOOR_KA):
                continue
            d = abs(a - b) / abs(b) if b else math.inf
            if bid not in bad or d > bad[bid][0]:
                bad[bid] = (d, f, a, b)
    if not bad:
        return []
    bid = max(bad, key=lambda k: bad[k][0])
    _d, f, a, b = bad[bid]
    return [Issue("caution", "SC07",
                  f"Ik\" mesin native dan pandapower berselisih lebih dari 1 % di {fm(len(bad))} bus",
                  f"Terburuk di bus {code(bid)}, gangguan {FAULT_TEXT[f]}, kasus {opt.case}: mesin native "
                  f"{fm(a, 3)} kA, pandapower {fm(b, 3)} kA.", "bus", bid)]


def _check_notes(opt: ShortCircuitOptions, skipped: list) -> list:
    """Baris asumsi tentang cek silang pandapower yang tidak dijalankan (kosong bila semua pulau dibandingkan)."""
    if not opt.cross_check:
        return ["Cek silang pandapower dimatikan pada pilihan perhitungan."]
    if not available():
        return ["Cek silang pandapower dilewati: pandapower tidak terpasang."]
    if not skipped:
        return []
    if len(skipped) == 1:
        name, n, reason = skipped[0]
        return [f"Cek silang pandapower dilewati pada pulau {name} ({fm(n)} bus): {reason}."]
    reasons = "; ".join(dict.fromkeys(r for _nm, _n, r in skipped))
    return [f"Cek silang pandapower dilewati pada {fm(len(skipped))} pulau "
            f"({fm(sum(n for _nm, n, _r in skipped))} bus): {reasons}."]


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
    net: Network, year: int, opt: ShortCircuitOptions, faults: tuple, now: Optional[datetime], opened: int = 0,
    notes: Optional[list] = None, pp_version: Optional[str] = None, k_src: str = "typical",
) -> dict:
    t = now or datetime.now()
    return {
        "engine": "Mesin native NUSAGRID (jaringan urutan 0/1/2)"
        + (f"; cek silang pandapower {pp_version}" if pp_version else ""),
        "method": "IEC 60909-0, metode sumber tegangan ekuivalen di titik gangguan; κ metode C (fc/f = 0,4)",
        "case": opt.case,
        "standard": opt.standard,  # standar tampilan dan tugas pemutus (hasil IEC selalu ada)
        "faults": [FAULT_TEXT[f] for f in faults],
        "c_factor": "c maks 1,10; c min 1,00 (0,90 untuk tegangan di bawah 1 kV)",
        "tk_s": opt.tk_s,
        "year": year,
        "model_hash": model_hash(net),
        "time": t.isoformat(timespec="seconds"),
        "assumptions": [
            "Beban, kapasitor, dan kapasitansi saluran diabaikan sesuai IEC 60909.",
            "Arus puncak ip memakai faktor κ metode C (frekuensi ekuivalen, fc/f = 0,4) per titik gangguan.",
            "Arus termal Ith = Ik\" x akar(m + n) dengan n = 1 (rumus gangguan jauh dari generator) dan m pada "
            "frekuensi sistem; pada bus yang dekat pembangkit nilainya pendekatan.",
            "Elemen yang belum beroperasi, sudah pensiun, atau busnya belum beroperasi pada varian ini tidak ikut dihitung.",
        ]
        + ([f"Saklar terbuka: {opened} cabang dikeluarkan dari hitungan seluruhnya."] if opened else [])
        + list(notes or [])
        + ([ZIP_CONSTANT_NOTE] if has_zip(net) else [])
        + opt.typicals.lines(trafo3=bool(net.trafo3s), inverter_k=k_src),
        "validation": VALIDATION,
    }

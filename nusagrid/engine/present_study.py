"""Model tampilan hasil hubung singkat dan aliran daya tak seimbang, tanpa Qt.

Sama dengan engine.present (aliran daya) dan engine.overlay: teks, angka, status, dan label kanvas disusun di sini
supaya dapat diuji tanpa layar. Antarmuka hanya menggambarnya.

Bentuk yang dipakai bersama:
  kartu   (label, nilai, satuan, status, kata status, petunjuk), sama dengan present.cards
  tabel   Table(kolom, baris); baris = Cell per kolom, status baris, dan elemen yang dipilih saat baris diklik
  label   overlay.Tag; kelas ScOverlay, FaultOverlay, UbOverlay, TsOverlay, TsHourOverlay, HcOverlay, OpfOverlay, dan
          VvoOverlay memiliki antarmuka yang sama dengan overlay.Overlay (bus, site, branch, bus_status,
          branch_status), sehingga kanvas dapat menggambar hasil studi mana pun
"""
from __future__ import annotations

import cmath
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

import numpy as np

from ..core.constants import BS_MODE_TEXT
from ..core.model import SC_MODE_TEXT
from ..core.profiles import hour_label
from ..core.topology import reduce
from ..fmt import code, fm, fm_fast, kv_text
from .overlay import RANK, SEVERITY_WORD, Tag, worst
from .hosting import CRIT_TEXT, KIND_TEXT, KINDS, SC, STEP, THERMAL, V_HIGH, V_LOW, element_text
from .opf_period import OpfPeriodResult
from .postprocess import STATUS_BY_CODE, model_hash, status_codes, status_loading, status_voltage
from .present import ISLAND_STATUS, STATUS_WORD, IslandRow, local_time, sci
from .schema import Limits
from .shortcircuit import FAULT_TEXT
from .timeseries import CC_MAX_BUS

PHASE = ("A", "B", "C")
SEV_ORDER = {"alarm": 0, "caution": 1, "info": 2}

# Pilihan studi pada tab Analisis: (kunci, nama)
STUDIES = (("pf", "Aliran daya"), ("sc", "Hubung singkat"), ("ub", "Tak seimbang"), ("ts", "Deret waktu"),
           ("opf", "OPF"), ("vvo", "VVO"), ("hc", "Kapasitas tampung"))
STUDY_NAME = dict(STUDIES)
SC_CASES = (("max", "Maksimum"), ("min", "Minimum"))
SC_CASE_NAME = dict(SC_CASES)
SC_MODES = (("all", "Semua bus"), ("point", "Satu titik"))  # mode halaman Hubung singkat
# jenis gangguan mode Satu titik (FaultOptions.kind); FAULT_SHORT dan FAULT_LONG di bawah milik mode semua bus
FAULT_KINDS = (("3ph", "3 fasa"), ("2ph", "2 fasa"), ("2ph_g", "2 fasa ke tanah"), ("1ph", "1 fasa ke tanah"))
FAULT_SHORT = {"3ph": "3F", "2ph": "2F", "1ph": "1F"}
FAULT_LONG = {"3ph": "3 fasa", "2ph": "2 fasa", "1ph": "1 fasa ke tanah"}
BS_MODE_SHORT = {"jadwal": "Jadwal", "pangkas": "Pangkas"}  # strategi BESS pada kolom tabel yang sempit

STALE_TEXT = {
    "pf": "Hasil aliran daya usang, label hasil disembunyikan.",
    "sc": "Hasil hubung singkat usang, label hasil disembunyikan.",
    "ub": "Hasil aliran daya tak seimbang usang, label hasil disembunyikan.",
    "ts": "Hasil deret waktu usang, label hasil disembunyikan.",
    "hc": "Hasil kapasitas tampung usang.",
    "opf": "Hasil OPF usang, label hasil disembunyikan.",
    "vvo": "Hasil VVO usang, label hasil disembunyikan.",
}


@dataclass(frozen=True)
class Column:
    title: str
    width: int  # 0 = mengisi sisa lebar
    align: str = "right"  # left | right
    unit: str = ""


@dataclass(frozen=True)
class Cell:
    text: str
    status: str = "ok"  # ok | caution | alarm; sel bertanda ▲ atau ✖ dan berwarna


@dataclass(frozen=True)
class TableRow:
    cells: tuple
    status: str  # status baris, untuk tanda pada kolom pertama
    kind: str  # jenis elemen yang dipilih saat baris diklik
    id: str
    tip: str = ""


@dataclass(frozen=True)
class Table:
    columns: tuple
    rows: tuple
    note: str = ""
    pad: int = 16  # tepi kiri dan kanan baris (px); tabel berkolom banyak memakai tepi dan sela lebih sempit
    gap: int = 6  # sela antarkolom (px)


def sort_issues(issues: list) -> list:
    """Temuan terparah lebih dulu; urutan asli dipertahankan di dalam tingkat yang sama."""
    return sorted(issues, key=lambda i: SEV_ORDER.get(i.sev, 3))


def bad_count(issues: list) -> tuple:
    """(jumlah galat dan peringatan, ada galat?) untuk lencana tab."""
    bad = [i for i in issues if i.sev in ("alarm", "caution")]
    return len(bad), any(i.sev == "alarm" for i in bad)


def _violation_card(issues: list, rules: tuple, hint: str) -> tuple:
    viol = [i for i in issues if i.rule in rules]
    n_alarm = sum(1 for i in viol if i.sev == "alarm")
    tone = "alarm" if n_alarm else ("caution" if viol else "ok")
    word = "Ada galat" if n_alarm else ("Perlu ditinjau" if viol else "Normal")
    return ("Pelanggaran", str(len(viol)), "item", tone, word, hint)


# ================================================================== hubung singkat
SC_STANDARDS = (("iec", "IEC"), ("ansi", "ANSI"))  # pilihan standar mode Semua bus
SC_STANDARD_TEXT = {
    "iec": "IEC 60909",
    "ansi": "ANSI/IEEE C37 (pendekatan, bukan tabel C37.010/C37.13); hasil IEC 60909 tetap dihitung",
}
# rating pemutus bus model yang dipakai tiap tugas (shortcircuit._duty_inputs)
_DUTY_RATING = {"pemutusan": "pemutusan", "puncak": "puncak", "interrupting": "pemutusan"}


def sc_standard(res) -> str:
    """Standar hasil semua bus: "iec" | "ansi" (hasil lama tanpa catatan standar: IEC)."""
    return res.meta.get("standard", "iec")


def sc_is_current(res, net, year: int, case: str, standard: str = "iec") -> bool:
    if res is None:
        return False
    return (res.year == year and res.case == case and sc_standard(res) == standard
            and res.meta.get("model_hash") == model_hash(net))


def _fault_of_max(b) -> Optional[str]:
    vals = [(f, v) for f, v in b.ikss_ka.items() if v is not None]
    return max(vals, key=lambda x: x[1])[0] if vals else None


def _duty_currents(b, standard: str) -> dict:
    """Nama tugas -> (nama arus, arus kA, kolom tabel) seperti penilaian tugas di mesin (`shortcircuit._duty_inputs`).
    Kolom: jenis gangguan Ik" terbesar, "ip", "int" (I interrupting), atau "peak" (puncak ANSI)."""
    if standard == "iec":
        return {"pemutusan": ('Ik" terbesar', b.ik_max(), _fault_of_max(b)), "puncak": ("ip", b.ip_ka, "ip")}
    a = b.ansi
    if a is None:
        return {}
    if a.lv:
        return {"first-cycle": ("I first-cycle simetris × MF", a.i_int_ka, "int")}
    return {"interrupting": ("I interrupting", a.i_int_ka, "int"), "first-cycle": ("I puncak first-cycle", a.i_peak_ka, "peak")}


def _duty_rating_name(b, name: str) -> str:
    if name == "first-cycle":
        return "pemutusan" if b.ansi is not None and b.ansi.lv else "puncak"
    return _DUTY_RATING.get(name, name)


def _duty_lines(b, standard: str) -> list:
    """(nama tugas, nama arus, arus kA, nama rating, rating kA, persen) per tugas yang dinilai; rating diturunkan dari
    arus dan persen (persen = arus / rating x 100)."""
    cur = _duty_currents(b, standard)
    out = []
    for name, pct in b.duties.items():
        label, ka, _col = cur.get(name, (name, None, None))
        rating = ka * 100.0 / pct if ka is not None and pct else None
        out.append((name, label, ka, _duty_rating_name(b, name), rating, pct))
    return out


def _worst_duty(b) -> Optional[str]:
    """Nama tugas penentu status (persen terbesar, urutan mesin bila sama)."""
    return max(b.duties, key=lambda k: b.duties[k]) if b.duties else None


def _duty_col(b, standard: str) -> Optional[str]:
    name = _worst_duty(b)
    return _duty_currents(b, standard).get(name, (None, None, None))[2] if name else None


NO_ANSI_DUTY = "Hasil ANSI gagal (SC05): tugas pemutus tidak dapat dinilai"


def no_duty_text(b, standard: str) -> str:
    """Sebab tugas pemutus bus tidak dinilai (panel dan ekspor memakai teks yang sama). Rating yang dihitung terisi
    mengikuti set rating standar itu (`SCBusResult.rated`: IEC dan ANSI > 1 kV pemutusan dan puncak, ANSI <= 1 kV
    hanya pemutusan)."""
    if standard == "ansi" and b.ansi is None:
        return NO_ANSI_DUTY if b.rated else "Hasil ANSI gagal (SC05); kapasitas pemutus belum diisi"
    if b.rated:
        return "Tugas pemutus tidak dapat dinilai: arus tugasnya tidak dihitung"
    return "Kapasitas pemutus belum diisi"


def _duty_card(res, standard: str, label: str) -> tuple:
    rated = [b for b in res.buses.values() if b.duty_pct is not None]
    if rated:
        b = max(rated, key=lambda x: x.duty_pct)
        name = _worst_duty(b)
        line = next((x for x in _duty_lines(b, standard) if x[0] == name), None)
        hint = code(b.id)
        if line is not None and line[2] is not None and line[4] is not None:
            hint += f", {name} {fm(line[2], 1)} / {fm(line[4], 1)} kA"
        return (label, fm(b.duty_pct, 0), "%", b.status, STATUS_WORD[b.status], hint)
    missing = [b for b in res.buses.values() if b.ansi is None] if standard == "ansi" else []
    any_rated = any(b.rated for b in res.buses.values())
    if missing and len(missing) == len(res.buses):
        return (label, "–", "%", "offline", "Belum dinilai", "Hasil ANSI gagal (SC05): tugas pemutus tidak dinilai")
    if missing:  # "belum diisi" hanya bila tidak satu bus pun berating
        hint = ("Tugas pemutus tidak dapat dinilai: sebagian bus tanpa hasil ANSI (SC05)" if any_rated
                else "Kapasitas pemutus belum diisi; sebagian bus tanpa hasil ANSI (SC05)")
        return (label, "–", "%", "offline", "Belum dinilai", hint)
    if any_rated:
        return (label, "–", "%", "offline", "Belum dinilai",
                "Tugas pemutus tidak dapat dinilai: arus tugasnya tidak dihitung")
    return (label, "–", "%", "offline", "Belum dinilai", "Kapasitas pemutus bus belum diisi")


def sc_cards(res) -> list:
    """IEC: Ik" 3 fasa dan 1 fasa terbesar, Sk" terbesar, dan beban pemutus. ANSI: Isym terbesar, X/R pada bus itu,
    dan tugas pemutus terburuk."""
    if not res.buses:
        return []
    std = sc_standard(res)
    if std == "ansi":
        out = []
        with_ansi = [b for b in res.buses.values() if b.ansi is not None]
        if with_ansi:
            b = max(with_ansi, key=lambda x: x.ansi.i_sym_ka)
            out.append(("Isym terbesar", fm(b.ansi.i_sym_ka, 2), "kA", "ok", "Informasi", f"3 fasa, {code(b.id)}"))
            out.append(("X/R pada bus itu", _xr_text(b.ansi.xr), "", "ok", "Informasi", code(b.id)))
        out.append(_duty_card(res, std, "Tugas terburuk"))
        return out
    out = []
    for f in ("3ph", "1ph"):
        if f not in res.faults:
            continue
        b = res.max_bus(f)
        if b is None:
            continue
        out.append((f'Ik" {FAULT_LONG[f].split(" ke ")[0]} maks.', fm(b.ikss_ka[f], 2), "kA", "ok", "Informasi", f"{b.name}, {code(b.id)}"))
    with_sk = [b for b in res.buses.values() if b.skss_mva is not None]
    if with_sk:
        b = max(with_sk, key=lambda x: x.skss_mva)
        out.append(('Sk" maks.', fm(b.skss_mva, 0), "MVA", "ok", "Informasi", f"3 fasa, {code(b.id)}"))
    out.append(_duty_card(res, std, "Beban pemutus maks."))
    return out


def _xr_text(xr: float) -> str:
    """X/R untuk tabel: tak hingga (R = 0) menjadi ∞, nilai besar tanpa desimal."""
    if not math.isfinite(xr):
        return "∞"
    return fm(xr, 1) if xr < 100 else fm(xr, 0)


def sc_table(res) -> Table:
    """Arus hubung singkat per bus, tegangan tertinggi lebih dulu lalu arus terbesar. Kolom mengikuti standar: IEC
    Ik" per jenis gangguan, ip, dan Ib; ANSI Isym, X/R, puncak first-cycle, dan I interrupting. Sel arus tugas
    pemutus terburuk ikut bertanda status bus. Sel bus berisi kode dan kV tanpa satuan ("PNK · 150"; satuan di judul
    kolom) agar muat pada 380 px juga pada baris bertanda glif status."""
    std = sc_standard(res)
    cols = [Column("Bus", 0, "left", unit="· kV")]
    if std == "ansi":
        cols += [Column("Isym", 50, unit="kA"), Column("X/R", 46), Column("Ipuncak", 56, unit="kA"),
                 Column("I int", 52, unit="kA")]
        keys = ["sym", "xr", "peak", "int"]
    else:
        cols += [Column(FAULT_SHORT[f], 44, unit="kA") for f in res.faults]
        cols += [Column("ip", 44, unit="kA"), Column("Ib", 44, unit="kA")]
        keys = list(res.faults) + ["ip", "ib"]

    def value(b, key: str) -> str:
        if std == "ansi":
            a = b.ansi
            if a is None:
                return "–"
            return {"sym": fm(a.i_sym_ka, 2), "xr": _xr_text(a.xr), "peak": fm(a.i_peak_ka, 2),
                    "int": fm(a.i_int_ka, 2)}[key]
        if key == "ip":
            return fm(b.ip_ka, 2)
        if key == "ib":
            return fm(b.ib_sym_ka, 2)
        return fm(b.ikss_ka.get(key), 2)

    rows = []
    for b in sorted(res.buses.values(), key=lambda x: (-x.kv, -(x.ik_max() or 0.0))):
        top = _duty_col(b, std)  # sel arus tugas penentu status ikut bertanda
        cells = [Cell(f"{code(b.id)} · {kv_text(b.kv)}")]
        cells += [Cell(value(b, k), b.status if k == top else "ok") for k in keys]
        rows.append(TableRow(tuple(cells), b.status, "bus", b.id, _sc_tip(res, b)))
    for bid in res.unsolved_buses:
        cells = [Cell(code(bid))] + [Cell("–") for _ in keys]
        rows.append(TableRow(tuple(cells), "caution", "bus", bid, f"{code(bid)}: tidak dihitung, pulau tanpa sumber"))
    if std == "ansi":
        note = ("ANSI/IEEE C37 pendekatan, bukan tabel C37.010/C37.13; gangguan 3 fasa, kasus maksimum (kA). "
                "I int = MF × E/X. Sel bertanda: arus tugas pemutus terburuk. Arahkan kursor ke baris untuk MF, siklus, "
                "NACD, nilai IEC, dan persen tugas.")
    else:
        note = ("Ik\" awal simetris per jenis gangguan, arus puncak ip, dan arus pemutusan Ib (kA). Sel bertanda: arus "
                "tugas pemutus terburuk (Ik\" terbesar terhadap rating pemutusan, ip terhadap rating puncak). Arahkan "
                "kursor ke baris untuk Ith, idc, Ib asimetris, tmin, dan persen tugas.")
    return Table(tuple(cols), tuple(rows), note)


def inverter_mode_text(mode: str, iterations: int) -> str:
    """Sumbangan inverter per mode untuk tooltip: "grid code, n iterasi" atau nama mode IEC."""
    return f"grid code, {iterations} iterasi" if mode == "gridcode" else SC_MODE_TEXT["iec"]


def _sc_tip(res, b) -> str:
    std = sc_standard(res)
    lines = [f"{b.name}, {code(b.id)}, {kv_text(b.kv)} kV, kasus {SC_CASE_NAME.get(res.case, res.case).lower()}"]
    if std == "ansi":
        lines[0] += " (IEC)"
    for f in res.faults:
        v = b.ikss_ka.get(f)
        lines.append(f'Ik" {FAULT_LONG[f]}: ' + ("tidak dihitung" if v is None else f"{fm(v, 2)} kA"))
    if b.skss_mva is not None:
        lines.append(f'Sk" 3 fasa {fm(b.skss_mva, 0)} MVA')
    if b.ip_ka is not None:
        lines.append(f"Arus puncak ip {fm(b.ip_ka, 2)} kA")
    if b.ith_ka is not None:
        lines.append(f"Arus termal Ith {fm(b.ith_ka, 2)} kA ({fm(res.meta.get('tk_s', 1.0), 1)} s)")
    if b.ib_sym_ka is not None:
        lines.append(f"Arus pemutusan Ib {fm(b.ib_sym_ka, 2)} kA, idc {fm(b.idc_ka, 2)} kA, "
                     f"Ib asimetris {fm(b.ib_asym_ka, 2)} kA (tmin {fm(b.tmin_s, 2)} s)")
    elif b.tmin_s is not None and "3ph" in res.faults:
        lines.append(f"Ib dan idc tidak dihitung (tmin {fm(b.tmin_s, 2)} s)")
    a = b.ansi
    if std == "ansi" and a is not None:
        lines.append(f"ANSI pendekatan, 3 fasa: Isym {fm(a.i_sym_ka, 2)} kA, X/R {_xr_text(a.xr)} "
                     f"(X {fm(a.x_ohm, 3)} Ω, R {fm(a.r_ohm, 3)} Ω)")
        lines.append(f"First-cycle asimetris {fm(a.i_fc_asym_ka, 2)} kA, puncak {fm(a.i_peak_ka, 2)} kA")
        if a.lv:
            lines.append(f"≤ 1 kV (C37.13): MF {fm(a.mf, 3)}, I first-cycle simetris × MF {fm(a.i_int_ka, 2)} kA, "
                         f"{fm(a.cycles, 1)} siklus")
        else:
            lines.append(f"I interrupting {fm(a.i_int_ka, 2)} kA: MF {fm(a.mf, 3)} (pemutus {a.rating}), "
                         f"{fm(a.cycles, 1)} siklus")
        lines.append(f"NACD {fm(a.nacd, 2)}")
        if a.iterations:
            lines.append(f"ANSI: inverter {inverter_mode_text('gridcode', a.iterations)}")
        if not b.inv_modes and "iec" in b.ansi_inv_modes:  # kasus minimum: hanya ANSI yang memakai inverter
            lines.append(f"ANSI: inverter {inverter_mode_text('iec', 0)}")
    if b.inv_modes:
        lines.append("Inverter: " + "; ".join(inverter_mode_text(m, b.gc_iter) for m in b.inv_modes))
    if b.duties:
        for name, label, ka, rname, rating, pct in _duty_lines(b, std):
            lines.append(f"Tugas {name}: {label} {fm(ka, 2)} kA terhadap rating {rname} {fm(rating, 1)} kA, "
                         f"{fm(pct, 0)} %")
    else:
        lines.append(no_duty_text(b, std))
    return "\n".join(lines)


def sc_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return ("caution", "Model, varian, kasus, atau standar berubah sejak hasil ini dihitung. Hitung ulang untuk memperbarui.")
    if res.status == "blocked":
        return ("alarm", "Perhitungan tidak dijalankan karena data belum lengkap. Perbaiki temuan di bawah, lalu hitung ulang.")
    if res.status == "partial":
        return ("caution", f"{len(res.unsolved_buses)} bus tidak terhitung (pulau tanpa sumber atau perhitungan gagal). "
                           "Lihat temuan di bawah.")
    return None


def sc_headline(res) -> str:
    if res.status == "blocked":
        return "Hubung singkat tidak dijalankan: data model belum lengkap. Lihat temuan pada tab Analisis."
    case = SC_CASE_NAME.get(res.case, res.case).lower()
    head = f"Hubung singkat {res.year}, kasus {case}"
    if sc_standard(res) == "ansi":
        with_ansi = [x for x in res.buses.values() if x.ansi is not None]
        head = f"Hubung singkat {res.year}, ANSI pendekatan"
        if with_ansi:
            b = max(with_ansi, key=lambda x: x.ansi.i_int_ka)
            head += f": I interrupting terbesar {fm(b.ansi.i_int_ka, 2)} kA di {code(b.id)}"
    else:
        b = res.max_bus("3ph") if "3ph" in res.faults else None
        if b is not None:
            head += f': Ik" 3 fasa terbesar {fm(b.ikss_ka["3ph"], 2)} kA di {code(b.id)}'
    n = sum(1 for i in res.issues if i.rule in ("SC03", "SC04"))
    tail = f"{n} bus melewati ambang kapasitas pemutus" if n else "tanpa pelanggaran kapasitas pemutus"
    if res.status == "partial":
        tail += f", {len(res.unsolved_buses)} bus tidak terhitung"
    return f"{head}, {tail}."


def sc_basis_rows(res) -> list:
    m = res.meta
    return [
        ("Mesin hitung", m.get("engine", ""), False),
        ("Standar", SC_STANDARD_TEXT[sc_standard(res)], False),
        ("Metode", m.get("method", ""), False),
        ("Kasus", SC_CASE_NAME.get(m.get("case"), m.get("case")), False),
        ("Faktor tegangan c", m.get("c_factor", ""), False),
        ("Jenis gangguan", ", ".join(m.get("faults", [])), False),
        ("Lama gangguan untuk Ith", f"{fm(m.get('tk_s', 1.0), 1)} s", False),
        ("Varian", str(m.get("year", res.year)), False),
        ("Dihitung", local_time(m.get("time", "")), False),
        ("Sidik model", str(m.get("model_hash", ""))[:12], True),
        ("Validasi mesin", m.get("validation", ""), False),
    ]


class ScOverlay:
    """Label hasil hubung singkat pada kanvas: di bus, Ik" terbesar (IEC) atau I interrupting (ANSI); cabang tanpa
    label."""

    def __init__(self, result):
        self.result = result
        self.levels: dict = {}
        self.notes: dict = defaultdict(list)
        for i in result.issues:
            if i.rule == "SC01":
                continue  # nilai tipikal: tercantum pada tab Analisis, terlalu ramai untuk tooltip
            self.notes[(i.k, i.id)].append(f"{SEVERITY_WORD.get(i.sev, i.sev)}: {i.msg}")
            if i.sev in ("alarm", "caution"):
                self.levels[(i.k, i.id)] = worst(self.levels.get((i.k, i.id), "ok"), i.sev)

    def bus_status(self, bus_id: str) -> Optional[str]:
        b = self.result.buses.get(bus_id)
        if b is None:
            return "caution" if bus_id in self.result.unsolved_buses else None
        return worst(b.status, self.levels.get(("bus", bus_id), "ok"))

    def branch_status(self, _kind: str, _ident: str) -> Optional[str]:
        return None

    def branch(self, _kind: str, _ident: str) -> Optional[Tag]:
        return None

    def bus(self, bus_id: str) -> Optional[Tag]:
        res = self.result
        b = res.buses.get(bus_id)
        notes = self.notes.get(("bus", bus_id), [])
        if b is None:
            if bus_id not in res.unsolved_buses:
                return None
            tip = "\n".join([f"{code(bus_id)}: tidak dihitung", *notes])
            return Tag("tanpa hasil", "tanpa hasil", "caution", tip)
        tip = "\n".join([_sc_tip(res, b), *notes])
        if sc_standard(res) == "ansi":
            if b.ansi is None:
                return Tag("tanpa hasil ANSI", "tanpa hasil", self.bus_status(bus_id), tip)
            v = fm(b.ansi.i_int_ka, 1)
            return Tag(f"{v} kA int", f"{v} kA", self.bus_status(bus_id), tip)
        f = _fault_of_max(b)
        if f is None:
            return Tag("tanpa hasil", "tanpa hasil", self.bus_status(bus_id), tip)
        v = fm(b.ikss_ka[f], 1)
        return Tag(f"{v} kA {FAULT_SHORT[f]}", f"{v} kA", self.bus_status(bus_id), tip)

    def site(self, bus_ids: list) -> Optional[Tag]:
        tags = [(bid, self.bus(bid)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None

        def severity(item) -> tuple:
            bid, t = item
            b = self.result.buses.get(bid)
            if b is None:
                return (RANK[t.status], 0.0)
            if sc_standard(self.result) == "ansi":
                return (RANK[t.status], b.ansi.i_int_ka if b.ansi is not None else 0.0)
            return (RANK[t.status], b.ik_max() or 0.0)

        bid, t = max(tags, key=severity)
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags))


# ================================================================== aliran daya tak seimbang
def ub_is_current(res, net, year: int, level: float) -> bool:
    if res is None:
        return False
    return res.year == year and abs(res.level - level) < 1e-9 and res.meta.get("model_hash") == model_hash(net)


def _vmin(res):
    """(bus, fasa, tegangan) dengan tegangan fasa terendah, atau None."""
    best = None
    for b in res.buses.values():
        for p, v in enumerate(b.vm_pu):
            if best is None or v < best[2]:
                best = (b, p, v)
    return best


def ub_cards(res) -> list:
    """Empat kartu: ketidakseimbangan tegangan terbesar, tegangan fasa terendah, pembebanan fasa terbesar, pelanggaran."""
    if not res.buses:
        return []
    limit = res.meta.get("vuf_limit_pct", 2.0)
    b = res.max_vuf()
    st = "caution" if b.vuf_pct > limit else "ok"
    out = [("VUF maks.", fm(b.vuf_pct, 2), "%", st, STATUS_WORD[st], f"{code(b.id)}, batas {fm(limit, 1)} %")]
    bus, p, v = _vmin(res)
    out.append(("Tegangan fasa min.", fm(v, 3), "pu", bus.status, STATUS_WORD[bus.status], f"Fasa {PHASE[p]}, {code(bus.id)}"))
    rated = [br for br in res.branches.values() if br.rated]
    if rated:
        br = max(rated, key=lambda x: x.loading_max())
        ph = PHASE[br.loading_pct.index(br.loading_max())]
        out.append(("Pembebanan maks.", fm(br.loading_max(), 0), "%", br.status, STATUS_WORD[br.status], f"Fasa {ph}, {br.id}"))
    else:
        out.append(("Pembebanan maks.", "–", "%", "offline", "Tanpa rating", "Tidak ada cabang berating"))
    out.append(_violation_card(res.issues, ("UB05", "UB06", "UB07"), "Ketidakseimbangan, tegangan, pembebanan"))
    return out


def ub_phase_rows(res) -> list:
    """Beban per fasa pada pulau yang dihitung: (label, nilai, satuan)."""
    if not res.load_mw:
        return []
    rows = [(f"Beban fasa {PHASE[i]}", fm(res.load_mw.get(p, 0.0), 1), "MW") for i, p in enumerate(("a", "b", "c"))]
    vals = [res.load_mw.get(p, 0.0) for p in ("a", "b", "c")]
    mean = sum(vals) / 3
    if mean > 0:
        rows.append(("Simpangan fasa terbesar", fm(max(abs(v - mean) for v in vals) / mean * 100, 1), "%"))
    return rows


def ub_bus_table(res) -> Table:
    cols = (Column("Bus", 0, "left"), Column("Va", 48, unit="pu"), Column("Vb", 48, unit="pu"), Column("Vc", 48, unit="pu"), Column("VUF", 48, unit="%"))
    limit = res.meta.get("vuf_limit_pct", 2.0)
    v_sev = {i.id: i.sev for i in res.issues if i.rule == "UB06"}  # status tegangan fasa terburuk per bus
    rows = []
    for b in sorted(res.buses.values(), key=lambda x: (-x.kv, x.id)):
        worst_p = max(range(3), key=lambda p: abs(b.vm_pu[p] - 1.0))
        cells = [Cell(f"{code(b.id)} · {kv_text(b.kv)} kV")]
        for p, v in enumerate(b.vm_pu):
            cells.append(Cell(fm(v, 3), v_sev.get(b.id, "ok") if p == worst_p else "ok"))
        cells.append(Cell(fm(b.vuf_pct, 2), "caution" if b.vuf_pct > limit else "ok"))
        tip = "\n".join([
            f"{b.name}, {code(b.id)}, {kv_text(b.kv)} kV",
            "Tegangan fasa " + " / ".join(f"{PHASE[i]} {fm(v, 3)} pu, {fm(b.va_deg[i], 1)}°" for i, v in enumerate(b.vm_pu)),
            f"Ketidakseimbangan tegangan {fm(b.vuf_pct, 2)} % (batas {fm(limit, 1)} %)",
        ])
        rows.append(TableRow(tuple(cells), b.status, "bus", b.id, tip))
    for bid in res.unsolved_buses:
        rows.append(TableRow((Cell(code(bid)), Cell("–"), Cell("–"), Cell("–"), Cell("–")), "alarm", "bus", bid, f"{code(bid)}: tidak terhitung"))
    return Table(cols, tuple(rows), "Tegangan fasa terhadap tegangan nominal fasa-netral; VUF = |V2| / |V1|.")


def ub_branch_table(res) -> Table:
    cols = (Column("Cabang", 0, "left"), Column("A", 42, unit="%"), Column("B", 42, unit="%"), Column("C", 42, unit="%"), Column("In", 52, unit="kA"))
    rows = []
    ordered = sorted(res.branches.values(), key=lambda x: (not x.rated, -x.loading_max(), x.kind, x.id))
    for br in ordered:
        cells = [Cell(br.id)]
        top = br.loading_max()
        for v in br.loading_pct:
            cells.append(Cell(fm(v, 0) if br.rated else "–", br.status if br.rated and v == top else "ok"))
        cells.append(Cell("–" if br.i_n_ka is None else fm(br.i_n_ka, 3)))
        rows.append(TableRow(tuple(cells), br.status, br.kind, br.id, _ub_branch_tip(br)))
    return Table(cols, tuple(rows), "Pembebanan per fasa (% rating), arus terbesar dari kedua ujung; In arus netral saluran.")


def _ub_branch_tip(br) -> str:
    kind = "Saluran" if br.kind == "line" else "Trafo"
    lines = [
        f"{kind} {br.id}, {code(br.a)}–{code(br.b)}",
        "Arus fasa " + " / ".join(f"{PHASE[i]} {fm(v, 3)}" for i, v in enumerate(br.i_ka)) + " kA",
    ]
    if br.i_n_ka is not None:
        lines.append(f"Arus netral {fm(br.i_n_ka, 3)} kA")
    if br.rated:
        lines.append("Pembebanan " + " / ".join(f"{PHASE[i]} {fm(v, 1)} %" for i, v in enumerate(br.loading_pct)))
    else:
        lines.append("Pembebanan tidak dinilai karena rating belum diisi")
    lines.append(f"Rugi ketiga fasa {fm(br.loss_mw, 2)} MW")
    return "\n".join(lines)


def ub_island_rows(res) -> list:
    out = []
    for n, isl in enumerate(res.islands, 1):
        st = isl["status"]
        ids = isl["bus_ids"]
        if st == "solved":
            tone, word = "ok", "Konvergen"
            if isl.get("message"):
                detail = isl["message"]
            elif isl.get("iterations"):
                detail = f"{isl['iterations']} iterasi Newton, sisa {sci(isl.get('residual', 0.0))} pu"
            elif "iterations" in isl:
                detail = "Langsung terpenuhi oleh titik awal aliran daya seimbang"
            else:
                detail = "Terhitung"
        elif st == "empty":
            tone, word, detail = "offline", "Kosong", "Tanpa beban dan pembangkit, tidak dihitung"
        else:
            tone, word = ISLAND_STATUS.get(st, ("alarm", st))
            detail = isl.get("message") or "Tidak dihitung"
        out.append(IslandRow(n, f"Pulau {n}, {len(ids)} bus", detail, tone, word, ids[0] if ids else None))
    return out


def ub_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return ("caution", "Model, varian, atau tingkat beban berubah sejak hasil ini dihitung. Hitung ulang untuk memperbarui.")
    if res.status == "blocked":
        return ("alarm", "Perhitungan tidak dijalankan karena data belum lengkap atau pembagian fasa beban tidak valid. "
                         "Perbaiki temuan di bawah, lalu hitung ulang.")
    if res.status == "partial":
        n_isl = sum(1 for i in res.islands if i["status"] not in ("solved", "empty"))
        return ("caution", f"{len(res.unsolved_buses)} bus pada {n_isl} pulau tidak terhitung. Angka di bawah hanya untuk pulau "
                           "yang terhitung.")
    return None


def ub_headline(res) -> str:
    if res.status == "blocked":
        return "Aliran daya tak seimbang tidak dijalankan: data model belum lengkap. Lihat temuan pada tab Analisis."
    head = f"Aliran daya tak seimbang {res.year}"
    if res.status == "partial":
        return f"{head}: sebagian pulau tidak terhitung ({len(res.unsolved_buses)} bus)."
    b = res.max_vuf()
    n = sum(1 for i in res.issues if i.rule in ("UB05", "UB06", "UB07"))
    tail = f"{n} pelanggaran" if n else "tanpa pelanggaran"
    v = f": ketidakseimbangan tegangan terbesar {fm(b.vuf_pct, 2)} % di {code(b.id)}" if b else ""
    return f"{head}{v}, {tail}."


def ub_basis_rows(res) -> list:
    m = res.meta
    return [
        ("Mesin hitung", m.get("engine", ""), False),
        ("Metode", m.get("method", ""), False),
        ("Varian dan beban", f"{m.get('year', res.year)}, beban {fm(m.get('level', res.level) * 100, 0)} %", False),
        ("Batas ketidakseimbangan", f"{fm(m.get('vuf_limit_pct', 2.0), 1)} %", False),
        ("Dihitung", local_time(m.get("time", "")), False),
        ("Sidik model", str(m.get("model_hash", ""))[:12], True),
        ("Validasi mesin", m.get("validation", ""), False),
    ]


class UbOverlay:
    """Label hasil tak seimbang pada kanvas: tegangan fasa terendah dan VUF di bus, pembebanan fasa terbesar di cabang."""

    def __init__(self, result):
        self.result = result
        self.levels: dict = {}
        self.notes: dict = defaultdict(list)
        for i in result.issues:
            if i.rule == "UB03":
                continue
            self.notes[(i.k, i.id)].append(f"{SEVERITY_WORD.get(i.sev, i.sev)}: {i.msg}")
            if i.sev in ("alarm", "caution"):
                self.levels[(i.k, i.id)] = worst(self.levels.get((i.k, i.id), "ok"), i.sev)

    def bus_status(self, bus_id: str) -> Optional[str]:
        b = self.result.buses.get(bus_id)
        if b is None:
            return "alarm" if bus_id in self.result.unsolved_buses else None
        return worst(b.status, self.levels.get(("bus", bus_id), "ok"))

    def branch_status(self, kind: str, ident: str) -> Optional[str]:
        br = self.result.branches.get(f"{kind}:{ident}")
        return None if br is None else worst(br.status, self.levels.get((kind, ident), "ok"))

    def bus(self, bus_id: str) -> Optional[Tag]:
        res = self.result
        b = res.buses.get(bus_id)
        notes = self.notes.get(("bus", bus_id), [])
        if b is None:
            if bus_id not in res.unsolved_buses:
                return None
            return Tag("tanpa hasil", "tanpa hasil", "alarm", "\n".join([f"{code(bus_id)}: pulau tidak terhitung", *notes]))
        v = min(b.vm_pu)
        ph = PHASE[b.vm_pu.index(v)]
        text = f"{ph} {fm(v, 3)} pu · {fm(b.vuf_pct, 1)} %"
        tip = [
            f"{b.name}, {code(b.id)}, {kv_text(b.kv)} kV",
            "Tegangan fasa " + " / ".join(f"{PHASE[i]} {fm(x, 3)}" for i, x in enumerate(b.vm_pu)) + " pu",
            f"Ketidakseimbangan tegangan {fm(b.vuf_pct, 2)} %",
        ]
        return Tag(text, f"{fm(b.vuf_pct, 1)} %", self.bus_status(bus_id), "\n".join(tip + notes))

    def site(self, bus_ids: list) -> Optional[Tag]:
        tags = [(bid, self.bus(bid)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None

        def severity(item) -> tuple:
            bid, t = item
            b = self.result.buses.get(bid)
            return (RANK[t.status], b.vuf_pct if b else 0.0)

        bid, t = max(tags, key=severity)
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags))

    def branch(self, kind: str, ident: str) -> Optional[Tag]:
        br = self.result.branches.get(f"{kind}:{ident}")
        if br is None:
            return None
        tip = "\n".join([_ub_branch_tip(br), *self.notes.get((kind, ident), [])])
        if not br.rated:
            amps = max(br.i_ka)
            return Tag(f"{fm(amps, 3)} kA", f"{fm(amps, 2)} kA", self.branch_status(kind, ident), tip)
        top = br.loading_max()
        ph = PHASE[br.loading_pct.index(top)]
        return Tag(f"{ph} {fm(top, 0)} %", f"{fm(top, 0)} %", self.branch_status(kind, ident), tip)


# ================================================================== gangguan satu titik
EARTH_KINDS = ("2ph_g", "1ph")
FAULT_V_ALARM = 0.5  # pu: tegangan fasa terendah di bawah ini galat
FAULT_V_CAUTION = 0.8
FAULT_LABEL_MIN = 0.01  # cabang berlabel bila arusnya paling sedikit 1 % dari Ik"
FAULT_ZERO_KA = 1e-6  # arus di bawah ini dianggap nol
_WINDING_ORDER = {"": 0, "hv": 0, "mv": 1, "lv": 2}
_BRANCH_WORD = {"line": "Saluran", "trafo": "Trafo", "trafo3": "Trafo 3 belitan"}


def fault_is_current(res, net, year: int, point, options) -> bool:
    if res is None or res.year != year:
        return False
    m = res.meta
    same_point = (res.point == point) if point.kind == "line" else (res.point.kind, res.point.id) == (point.kind, point.id)
    return (
        same_point
        and (m.get("kind"), m.get("case")) == (options.kind, options.case)
        and m.get("zf_ohm") == complex(options.rf_ohm, options.xf_ohm)
        and m.get("model_hash") == model_hash(net)
    )


def _v_status(v_pu: float) -> str:
    return "alarm" if v_pu < FAULT_V_ALARM else ("caution" if v_pu < FAULT_V_CAUTION else "ok")


def delta_circulating(row) -> bool:
    """Belitan delta trafo tiga belitan: 3 I0 beredar di ujung bintang tanpa keluar ke bus belitan."""
    if row.kind != "trafo3":
        return False
    outer, star = row.ends
    return abs(outer.i0x3_ka) <= FAULT_ZERO_KA < abs(star.i0x3_ka)


def _row_part(row, rows: list) -> str:
    """Pembeda baris satu elemen: sirkuit saluran atau belitan trafo ("" bila hanya satu baris tanpa sirkuit terpisah)."""
    if row.winding:
        return f"belitan {row.winding.upper()}"
    if row.circuit:
        return f"sirkuit {row.circuit}"
    return "sirkuit sehat" if any(r.circuit for r in rows) else ""


def _end_name(end) -> str:
    return code(end.bus) if end.bus else "bintang"


def fault_end_label(row, n: int) -> str:
    """Isi kolom Ujung untuk ujung ke-`n` baris; arus ujung bintang belitan delta ditandai karena bukan arus saluran."""
    name = _end_name(row.ends[n])
    return f"{name} (sirkulasi delta)" if n == 1 and delta_circulating(row) else name


def _fault_branch_tip(rows: list) -> str:
    """Ia/Ib/Ic dan 3I0 per ujung, per sirkuit atau belitan, untuk semua baris satu elemen."""
    first = rows[0]
    lines = [f"{_BRANCH_WORD.get(first.kind, first.kind)} {first.id if first.kind == 'line' else first.name}"]
    for row in sorted(rows, key=lambda r: (r.circuit, _WINDING_ORDER.get(r.winding, 0))):
        part = _row_part(row, rows)
        if part:
            head = part[0].upper() + part[1:]
            lines.append(head + (" (terganggu)" if row.circuit else ""))
        for n, end in enumerate(row.ends):
            note = ", arus sirkulasi belitan delta" if n == 1 and delta_circulating(row) else ""
            abc = " · ".join(f"I{p.lower()} {fm(abs(x), 2)}" for p, x in zip(PHASE, end.i_abc_ka))
            lines.append(f"Ujung {_end_name(end)}{note}: {abc} kA, 3I0 {fm(abs(end.i0x3_ka), 2)} kA")
    return "\n".join(lines)


def fault_cards(res) -> list:
    """Tiga kartu: arus gangguan Ik", arus tanah 3I0, dan tegangan fasa bus terendah."""
    if res.ikss_ka is None or not res.buses:
        return []
    out = [('Ik" gangguan', fm(res.ikss_ka, 2), "kA", "ok", "Informasi", res.meta.get("point", ""))]
    if res.ie_ka is None:
        out.append(("Arus tanah 3I0", "–", "kA", "offline", "Tanpa tanah", "Jenis gangguan tanpa hubungan ke tanah"))
    else:
        out.append(("Arus tanah 3I0", fm(res.ie_ka, 2), "kA", "ok", "Informasi", "Di titik gangguan"))
    b = min(res.buses.values(), key=lambda x: x.v_min_pu)
    status = _v_status(b.v_min_pu)
    out.append(("Tegangan bus min.", fm(b.v_min_pu, 2), "pu", status, STATUS_WORD[status], f"{b.name}, {code(b.id)}"))
    return out


def fault_point_rows(res) -> list:
    """(nama, besar kA, sudut derajat) arus di titik gangguan per fasa dan per urutan; sudut None bila besarnya nol."""
    names = ("Ia", "Ib", "Ic", "I0", "I1", "I2")
    return [(n, abs(x), None if abs(x) < 1e-6 else math.degrees(cmath.phase(x)))
            for n, x in zip(names, (*res.i_abc_ka, *res.i_seq_ka))]


def fault_point_table(res) -> Table:
    cols = (Column("Arus", 0, "left"), Column("Besar", 90, unit="kA"), Column("Sudut", 90, unit="°"))
    p = res.point
    rows = tuple(TableRow((Cell(n), Cell(fm(mag, 2)), Cell(fm(ang, 1))), "ok", p.kind, p.id)
                 for n, mag, ang in fault_point_rows(res))
    return Table(cols, rows, "Arus di titik gangguan per fasa (A, B, C) dan per urutan (0, 1, 2).")


def fault_branch_table(res) -> Table:
    """Satu baris per ujung cabang, arus fasa terbesar lebih dulu."""
    cols = (Column("Cabang", 0, "left"), Column("Ujung", 62, "left"), Column("I maks", 60, unit="kA"), Column("3I0", 56, unit="kA"))
    groups: dict = defaultdict(list)
    for r in res.branches:
        groups[(r.kind, r.id)].append(r)
    tips = {key: _fault_branch_tip(rows) for key, rows in groups.items()}
    items = []
    for r in res.branches:
        part = _row_part(r, groups[(r.kind, r.id)])
        label = f"{r.id} {part}".strip()
        for n, end in enumerate(r.ends):
            i_max = max(abs(x) for x in end.i_abc_ka)
            # panel 380 px: tanda sirkulasi delta disingkat menjadi *, penjelasannya di catatan tabel dan tooltip
            where = "bintang*" if n == 1 and delta_circulating(r) else _end_name(end)
            cells = (Cell(label), Cell(where), Cell(fm(i_max, 2)), Cell(fm(abs(end.i0x3_ka), 2)))
            items.append((i_max, TableRow(cells, "ok", r.kind, r.id, tips[(r.kind, r.id)])))
    items.sort(key=lambda x: x[0], reverse=True)  # stabil: urutan cabang dipertahankan untuk arus yang sama
    note = "Arus fasa terbesar dan 3I0 per ujung cabang. Arahkan kursor ke baris untuk Ia, Ib, dan Ic."
    if any(delta_circulating(r) for r in res.branches):
        note += " bintang*: arus sirkulasi belitan delta di ujung bintang, bukan arus saluran."
    return Table(cols, tuple(row for _i, row in items), note)


def fault_source_table(res) -> Table:
    cols = (Column("Sumber", 0, "left"), Column("I maks", 60, unit="kA")) + tuple(
        Column(f"I{n}", 46, unit="kA") for n in range(3))
    rows = []
    for s in sorted(res.sources, key=lambda x: x.i_max_ka, reverse=True):
        abc = " · ".join(f"I{p.lower()} {fm(abs(x), 2)}" for p, x in zip(PHASE, s.i_abc_ka))
        cells = (Cell(s.name), Cell(fm(s.i_max_ka, 2))) + tuple(Cell(fm(abs(x), 2)) for x in s.i_seq_ka)
        tip = f"{s.name}: {abc} kA"
        inv = _inverter_line(res, s.gen)
        if inv:
            tip += f"\nInverter: {inv}"
        rows.append(TableRow(cells, "ok", "gen", s.gen, tip))
    note = "Kontribusi tiap sumber pada bus sambungnya: arus fasa terbesar dan arus urutan I0, I1, I2."
    return Table(cols, tuple(rows), note)


def _inverter_line(res, gen: str) -> str:
    """Mode (dan iterasi) pembangkit inverter `gen` pada hasil gangguan satu titik; "" bila bukan inverter."""
    info = res.meta.get("inverters", {}).get(gen)
    return "" if info is None else inverter_mode_text(info["mode"], res.meta.get("inverter_iterations", 0))


def _fault_bus_tip(res, b) -> str:
    lines = [f"{b.name}, {code(b.id)}, {kv_text(b.kv)} kV"]
    if res.point.kind == "bus" and res.point.id == b.id:
        lines.append("Titik gangguan")
        for s in res.sources:
            inv = _inverter_line(res, s.gen)
            if inv:
                lines.append(f"Sumbangan inverter {s.name}: {fm(s.i_max_ka, 2)} kA ({inv})")
    lines.append("Tegangan fasa " + " / ".join(f"{p} {fm(abs(x), 2)}" for p, x in zip(PHASE, b.v_abc_pu)) + " pu")
    return "\n".join(lines)


def fault_bus_table(res) -> Table:
    """Tegangan fasa sisa per bus, tegangan terendah lebih dulu."""
    cols = (Column("Bus", 0, "left"), Column("Va", 56, unit="pu"), Column("Vb", 56, unit="pu"), Column("Vc", 56, unit="pu"))
    rows = []
    for b in sorted(res.buses.values(), key=lambda x: x.v_min_pu):
        cells = [Cell(f"{code(b.id)} · {kv_text(b.kv)} kV")]
        cells += [Cell(fm(abs(x), 2), _v_status(abs(x))) for x in b.v_abc_pu]
        rows.append(TableRow(tuple(cells), _v_status(b.v_min_pu), "bus", b.id, _fault_bus_tip(res, b)))
    return Table(cols, tuple(rows), "Tegangan fasa saat gangguan (pu terhadap tegangan fasa-netral nominal).")


def fault_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return ("caution", "Model, varian, titik, atau pilihan gangguan berubah sejak hasil ini dihitung. "
                           "Hitung ulang untuk memperbarui.")
    if res.status == "blocked":
        return ("alarm", "Gangguan tidak dihitung. Perbaiki temuan di bawah atau pilih titik lain, lalu hitung ulang.")
    if res.status == "failed":
        return ("alarm", "Perhitungan gangguan gagal. Lihat temuan di bawah.")
    return None


def fault_headline(res) -> str:
    if res.status != "ok":
        why = next((i.msg for i in res.issues if i.sev == "alarm"), "lihat temuan")
        return f"Gangguan satu titik tidak dihitung: {why}. Lihat temuan pada tab Analisis."
    bus = res.buses.get(res.point.id) if res.point.kind == "bus" else None
    point = res.meta.get("point", "")
    where = bus.name if bus is not None else point[:1].lower() + point[1:]
    return f'Gangguan {FAULT_TEXT[res.options.kind]} di {where}: Ik" {fm(res.ikss_ka, 2)} kA'


def _zf_text(z: complex) -> str:
    if not z:
        return "0 Ω"
    return f"{fm(z.real, 2)} {'−' if z.imag < 0 else '+'} j{fm(abs(z.imag), 2)} Ω"


def fault_basis_rows(res) -> list:
    m = res.meta
    rows = [
        ("Mesin hitung", m.get("engine", ""), False),
        ("Metode", m.get("method", ""), False),
        ("Kasus", SC_CASE_NAME.get(m.get("case"), m.get("case")), False),
        ("Faktor tegangan c", m.get("c_factor", ""), False),
        ("Jenis gangguan", ", ".join(m.get("faults", [])), False),
        ("Titik gangguan", m.get("point", ""), False),
        ("Impedansi gangguan", _zf_text(m.get("zf_ohm", 0j)), False),
        ("Varian", str(m.get("year", res.year)), False),
        ("Dihitung", local_time(m.get("time", "")), False),
        ("Sidik model", str(m.get("model_hash", ""))[:12], True),
        ("Validasi mesin", m.get("validation", ""), False),
    ]
    if res.check is not None:  # bila tidak dibandingkan, alasannya ada di asumsi
        native, pp = res.check
        rows.append(("Cek silang pandapower", f"native {fm(native, 3)} kA, pandapower {fm(pp, 3)} kA", False))
    return rows


class FaultOverlay:
    """Label hasil gangguan satu titik pada kanvas: tegangan fasa terendah di bus, arus gangguan (atau 3I0) di cabang."""

    def __init__(self, result):
        self.result = result
        p = result.point
        self.fault_marker = (p.kind, p.id, p.pos if p.kind == "line" else None)
        self.rows: dict = defaultdict(list)
        for r in result.branches:
            self.rows[(r.kind, r.id)].append(r)
        self.levels: dict = {}
        self.notes: dict = defaultdict(list)
        for i in result.issues:
            if i.rule == "SC01":
                continue
            self.notes[(i.k, i.id)].append(f"{SEVERITY_WORD.get(i.sev, i.sev)}: {i.msg}")
            if i.sev in ("alarm", "caution"):
                self.levels[(i.k, i.id)] = worst(self.levels.get((i.k, i.id), "ok"), i.sev)

    def bus_status(self, bus_id: str) -> Optional[str]:
        b = self.result.buses.get(bus_id)
        if b is None:
            return None
        if self.result.point.kind == "bus" and self.result.point.id == bus_id:
            return "alarm"
        return worst(_v_status(b.v_min_pu), self.levels.get(("bus", bus_id), "ok"))

    def branch_status(self, kind: str, ident: str) -> Optional[str]:
        if (kind, ident) not in self.rows:
            return None
        return self.levels.get((kind, ident), "ok")

    def bus(self, bus_id: str) -> Optional[Tag]:
        b = self.result.buses.get(bus_id)
        if b is None:
            return None
        text = f"V min {fm(b.v_min_pu, 2)} pu"
        tip = "\n".join([_fault_bus_tip(self.result, b), *self.notes.get(("bus", bus_id), [])])
        return Tag(text, text, self.bus_status(bus_id), tip)

    def site(self, bus_ids: list) -> Optional[Tag]:
        tags = [(bid, self.bus(bid)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None

        def severity(item) -> tuple:
            bid, t = item
            return (RANK[t.status], -self.result.buses[bid].v_min_pu)

        bid, t = max(tags, key=severity)
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags))

    def branch(self, kind: str, ident: str) -> Optional[Tag]:
        rows = self.rows.get((kind, ident))
        if not rows:
            return None

        def shown(r) -> tuple:
            """(arus fasa terbesar, 3I0) untuk label; trafo tiga belitan: hanya ujung bus luar, bukan sirkulasi bintang."""
            if r.kind != "trafo3":
                return r.i_max_ka, r.i0x3_max_ka
            return max(abs(x) for x in r.ends[0].i_abc_ka), abs(r.ends[0].i0x3_ka)

        # ambang tampil selalu dari arus fasa; baris label dan arahnya dari besaran yang ditulis. Gangguan tanah: 3I0,
        # karena kA terbesar condong ke belitan tegangan rendah, sedangkan belitan delta tidak mengalirkan 3I0 keluar.
        if max(shown(r)[0] for r in rows) < max(FAULT_LABEL_MIN * self.result.ikss_ka, FAULT_ZERO_KA):
            return None
        earth = self.result.options.kind in EARTH_KINDS
        top = max(rows, key=lambda r: shown(r)[1 if earth else 0])
        value = shown(top)[1 if earth else 0]
        text = f"3I0 {fm(value, 2)} kA" if earth else f"{fm(value, 2)} kA"
        tip = "\n".join([_fault_branch_tip(rows), *self.notes.get((kind, ident), [])])
        return Tag(text, text, self.branch_status(kind, ident), tip, top.forward)


# ================================================================== deret waktu
def _ts_when(year: int, h: int) -> str:
    return f"jam ke-{fm(h)} ({hour_label(year, h)})"


def ts_headline(res) -> str:
    e = res.energy
    head = f"Deret waktu {res.year}, {fm(res.hours)} jam mulai {hour_label(res.year, res.start)}"
    if e.peak_h is None:
        return f"{head}: tidak ada jam yang terhitung. Lihat temuan."
    lim = Limits(**res.meta["options"]["limits"])
    n_bus = sum(1 for b in res.bus_stats.values() if b.h_low or b.h_high)
    n_br = sum(1 for b in res.branch_stats.values() if b.h_over)
    text = f"{head}: energi beban {fm(e.load_mwh, 0)} MWh"
    if e.loss_pct is not None:
        text += f", rugi {fm(e.loss_pct, 2)} %"
    text += (
        f", puncak {fm(e.peak_mw, 1)} MW pada {hour_label(res.year, e.peak_h)}; {fm(n_bus)} bus di luar batas tegangan, "
        f"{fm(n_br)} cabang mencapai pembebanan {fm(lim.load_alarm, 0)} %"
    )
    if e.failed_hours:
        text += f"; {fm(e.failed_hours)} jam gagal dan tidak dihitung"
    return text + "."


TS_TOP = 10  # baris tabel kondisi terburuk


def ts_cards(res) -> list:
    """Energi beban, rugi, porsi terbarukan, beban puncak, dan jam gagal bila ada."""
    e = res.energy
    if e is None or e.peak_h is None:
        return []
    ok = STATUS_WORD["ok"]
    share = "–" if e.renewable_share is None else fm(e.renewable_share * 100, 1)
    loss_hint = "" if e.loss_pct is None else f"{fm(e.loss_pct, 2)} % dari beban"
    out = [
        ("Energi beban", fm(e.load_mwh, 1), "MWh", "ok", ok, f"{fm(res.hours - e.failed_hours)} jam terhitung"),
        ("Rugi", fm(e.loss_mwh, 1), "MWh", "ok", ok, loss_hint),
        ("Porsi terbarukan", share, "%", "ok", ok, "PLTS, PLTB, PLTA, PLTBm"),
        ("Beban puncak", fm(e.peak_mw, 1), "MW", "ok", ok, hour_label(res.year, e.peak_h)),
    ]
    if e.failed_hours:
        out.append(("Jam gagal", fm(e.failed_hours), "jam", "caution", STATUS_WORD["caution"], "Tidak dihitung"))
    return out


def ts_bus_table(res) -> Table:
    """Bus terburuk: jam di luar batas tegangan terbanyak, lalu Vmin terendah."""
    cols = (Column("Bus", 0, "left"), Column("Vmin", 52, unit="pu"), Column("Vmaks", 56, unit="pu"), Column("Luar", 48, unit="jam"))
    if not res.bus_stats:
        return Table(cols, ())
    lim = Limits(**res.meta["options"]["limits"])
    ordered = sorted(res.bus_stats.items(), key=lambda x: (-(x[1].h_low + x[1].h_high), x[1].vmin, x[0]))
    rows = []
    for bid, b in ordered[:TS_TOP]:
        low, high = status_voltage(b.vmin, lim), status_voltage(b.vmax, lim)
        status = worst(low, high)
        hours = b.h_low + b.h_high
        cells = (Cell(code(bid)), Cell(fm(b.vmin, 3), low), Cell(fm(b.vmax, 3), high), Cell(fm(hours), status if hours else "ok"))
        tip = "\n".join([
            code(bid),
            f"Tegangan terendah {fm(b.vmin, 3)} pu pada {_ts_when(res.year, b.vmin_h)}",
            f"Tegangan tertinggi {fm(b.vmax, 3)} pu pada {_ts_when(res.year, b.vmax_h)}",
        ])
        rows.append(TableRow(cells, status, "bus", bid, tip))
    note = f"Diurutkan menurut jam di luar {fm(lim.v_caution_low, 2)} sampai {fm(lim.v_caution_high, 2)} pu, lalu Vmin."
    return Table(cols, tuple(rows), note)


def ts_branch_table(res) -> Table:
    """Cabang terburuk: jam pada atau di atas batas pembebanan terbanyak, lalu pembebanan maksimum."""
    cols = (Column("Cabang", 0, "left"), Column("Maks.", 56, unit="%"), Column("Lebih", 56, unit="jam"))
    if not res.branch_stats:
        return Table(cols, ())
    lim = Limits(**res.meta["options"]["limits"])
    ordered = sorted(res.branch_stats.items(), key=lambda x: (-x[1].h_over, -x[1].max_pct, x[0]))
    rows = []
    for key, s in ordered[:TS_TOP]:
        kind, ident, *side = key.split(":")
        name = f"{ident} {side[0].upper()}" if side else ident
        status = status_loading(s.max_pct, lim)
        cells = (Cell(name), Cell(fm(s.max_pct, 1), status), Cell(fm(s.h_over), "alarm" if s.h_over else "ok"))
        tip = f"{name}: pembebanan maksimum {fm(s.max_pct, 1)} % pada {_ts_when(res.year, s.max_h)}"
        rows.append(TableRow(cells, status, kind, ident, tip))
    note = f"Diurutkan menurut jam pada atau di atas {fm(lim.load_alarm, 0)} %, lalu pembebanan maksimum."
    return Table(cols, tuple(rows), note)


def _pos_text(v: float) -> str:
    """Posisi tap atau tingkat shunt (bilangan bulat); kosong menjadi '–'."""
    return fm(v, 0)


def ts_ctrl_rows(res) -> list:
    """[(kunci, jenis, id, operasi, posisi min, posisi maks, posisi akhir, posisi tercatat)] per kendali, urutan
    `ctrl_keys`. Posisi akhir = posisi jam terakhir yang terhitung; None bila tidak ada jam yang terhitung."""
    out = []
    for j, key in enumerate(res.ctrl_keys):
        kind, ident = key.split(":", 1)
        col = res.ctrl_pos[:, j].astype(float)
        done = col[np.isfinite(col)]
        lo, hi, last = (float(done.min()), float(done.max()), float(done[-1])) if len(done) else (None, None, None)
        out.append((key, kind, ident, res.ctrl_ops.get(key, 0.0), lo, hi, last, res.ctrl_start.get(key)))
    return out


def ts_ctrl_table(res) -> Table:
    """Tabel "Operasi kendali": OLTC dan shunt terkendali, diurutkan menurut jumlah operasi terbanyak."""
    cols = (Column("Elemen", 0, "left"), Column("Operasi", 56), Column("Posisi", 64), Column("Akhir", 44))
    rows = []
    for key, kind, ident, ops, lo, hi, last, rec in sorted(ts_ctrl_rows(res), key=lambda x: (-x[3], x[0])):
        what = "Tap OLTC" if kind == "trafo" else "Tingkat shunt"
        span = "–" if lo is None else f"{_pos_text(lo)} – {_pos_text(hi)}"
        tip = (f"{ident}: {what.lower()} tercatat {_pos_text(rec)}; {fm(ops)} operasi selama periode; posisi "
               f"{span}, akhir {_pos_text(last)}")
        cells = (Cell(ident), Cell(fm(ops)), Cell(span), Cell(_pos_text(last)))
        rows.append(TableRow(cells, "ok", kind, ident, tip))
    note = "Operasi = jumlah perubahan posisi tap atau tingkat shunt antarjam, mulai dari posisi tercatat model."
    return Table(cols, tuple(rows), note if rows else "")


def _mwh(x: float) -> str:
    """Energi untuk kolom tabel yang sempit: satu desimal di bawah 1.000 MWh, bulat di atasnya."""
    return fm(x, 1) if abs(x) < 1000 else fm(x, 0)


def _gens_by_id(net) -> dict:
    return {g.id: g for g in net.gens} if net is not None else {}


def ts_bess_rows(res) -> list:
    """[(id, (E MWh, SOC min, SOC maks) atau None, SOC terendah, SOC tertinggi, MWh buang, MWh isi, jam target tak
    tercapai)] per BESS berstrategi, urutan `bess_ids`. SOC periode None bila tidak ada jam yang terhitung."""
    out = []
    bess = res.energy.bess_mwh if res.energy is not None else {}
    for j, b in enumerate(res.bess_ids):
        col = res.soc[:, j].astype(float)
        done = col[np.isfinite(col)]
        lo, hi = (float(done.min()), float(done.max())) if len(done) else (None, None)
        out_mwh, in_mwh = bess.get(b, (0.0, 0.0))
        out.append((b, res.bess_lim.get(b), lo, hi, out_mwh, in_mwh, res.bess_short.get(b, 0)))
    return out


def ts_bess_table(res, net) -> Table:
    """Tabel "BESS": BESS berstrategi dengan strategi, kapasitas energi yang dipakai, rentang SOC selama periode,
    energi buang/isi, dan jam target pangkas tidak tercapai (TS09). `net`: model hasil itu, untuk nama dan strategi."""
    # lebar kolom muat angka terpanjang yang wajar dengan huruf mono 12 (7,2 px per huruf): "Pangkas", E "10.000",
    # SOC "10–100", buang/isi "109.500", jam "8.760"; tepi 12 dan sela 4 supaya tetap muat panel 380 px
    cols = (Column("BESS", 0, "left"), Column("Strategi", 51, "left"), Column("E", 44, unit="MWh"),
            Column("SOC", 44, unit="%"), Column("Buang", 51), Column("Isi", 51), Column("Jam", 37))
    gens = _gens_by_id(net)
    rows = []
    for b, lim, lo, hi, out_mwh, in_mwh, short in ts_bess_rows(res):
        g = gens.get(b)
        mode = g.bs_mode if g is not None else None
        name = g.nm if g is not None else b
        soc = "–" if lo is None else f"{fm(lo * 100, 0)}–{fm(hi * 100, 0)}"
        status = "caution" if short else "ok"
        tip = [f"{name}, {b}: strategi {BS_MODE_TEXT.get(mode, '–').lower()}"]
        if lim is None:
            tip.append("Data BESS tidak sah atau tidak lengkap (TS10): diam 0 MW selama periode")
        else:
            e, smin, smax = lim
            tip.append(f"Energi {fm(e, 1)} MWh, SOC {fm(smin * 100, 0)}–{fm(smax * 100, 0)} %")
        if lo is not None:
            tip.append(f"SOC selama periode {soc} %")
        tip.append(f"Dibuang {fm(out_mwh, 1)} MWh, diisi {fm(in_mwh, 1)} MWh")
        if short:
            tip.append(f"Target pangkas tidak tercapai pada {fm(short)} jam (TS09)")
        cells = (
            Cell(b), Cell(BS_MODE_SHORT.get(mode, "–")), Cell("–" if lim is None else _mwh(lim[0])), Cell(soc),
            Cell(_mwh(out_mwh)), Cell(_mwh(in_mwh)), Cell(fm(short), status),
        )
        rows.append(TableRow(cells, status, "gen", b, "\n".join(tip)))
    note = ("SOC = rentang keadaan muatan selama periode. Buang dan isi dalam MWh. Jam = jam target pangkas tidak "
            "tercapai.")
    return Table(cols, tuple(rows), note if rows else "", pad=12, gap=4)


def ts_curt_rows(res) -> list:
    """[(id, MWh dibatasi, jam dibatasi, alasan)] PLTS/PLTB yang dibatasi, MWh terbesar dulu. Jam dan MWh hanya dari
    jam konvergen (`res.ok`)."""
    e = res.energy
    if e is None or not e.curt_mwh or not res.curt_mw.shape[1]:
        return []
    out = []
    for g, mwh in e.curt_mwh.items():
        col = res.curt_mw[res.ok, res.gen_ids.index(g)]
        hours = int(np.count_nonzero(np.nan_to_num(col) > 0))
        out.append((g, mwh, hours, tuple(res.curt_why.get(g, ()))))
    return sorted(out, key=lambda x: (-x[1], res.gen_ids.index(x[0])))


def ts_curt_table(res, net) -> Table:
    """Tabel "Pembatasan": PLTS/PLTB yang dibatasi dengan energi, jumlah jam, dan alasannya (surplus, tegangan)."""
    # "876.000" MWh, "8.760" jam, dan alasan terpanjang "surplus, tegangan" muat dengan huruf mono 12
    cols = (Column("Pembangkit", 0, "left"), Column("MWh", 52), Column("Jam", 38),
            Column("Alasan", 124, "left"))
    gens = _gens_by_id(net)
    rows = []
    for g, mwh, hours, why in ts_curt_rows(res):
        name = gens[g].nm if g in gens else g
        reason = ", ".join(why) or "–"
        tip = f"{name}, {g}: dibatasi {fm(mwh, 1)} MWh pada {fm(hours)} jam; alasan {reason}"
        rows.append(TableRow((Cell(g), Cell(_mwh(mwh)), Cell(fm(hours)), Cell(reason)), "ok", "gen", g, tip))
    note = "Daya PLTS/PLTB yang dibatasi karena surplus yang tidak dapat diserap slack atau tegangan tinggi."
    return Table(cols, tuple(rows), note if rows else "")


def ts_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return (
            "caution",
            "Model, varian, periode, opsi aliran daya, atau opsi pembatasan PLTS/PLTB berubah sejak hasil ini dihitung. "
            "Hitung ulang untuk memperbarui.",
        )
    e = res.energy
    if e is None or e.peak_h is None:
        return ("alarm", "Tidak ada jam yang terhitung. Perbaiki temuan di bawah, lalu hitung ulang.")
    if res.status == "error":
        return ("alarm", "Sebagian jaringan tidak dihitung. Angka di bawah hanya untuk pulau yang terhitung.")
    if e.failed_hours:
        return ("caution", f"{fm(e.failed_hours)} jam tidak konvergen dan tidak masuk statistik maupun energi.")
    return None


def ts_crosscheck_text(cc: Optional[dict]) -> str:
    """Hasil cek silang deret waktu (`meta["crosscheck"]`) sebagai satu frasa."""
    if not cc:
        return "Tidak dijalankan"
    if cc["ok"]:
        text = "Cocok dengan pandapower pada jam beban tertinggi dan terendah"
    elif cc.get("reason"):
        text = f"Tidak dapat dipastikan ({cc['reason']})"
    else:
        text = "Tidak cocok dengan pandapower (lihat temuan PF15)"
    if cc.get("skipped"):
        text += f"; {fm(cc['skipped'])} pulau lebih dari {fm(CC_MAX_BUS)} bus tidak dicek"
    return text


def ts_basis_rows(res) -> list:
    m = res.meta
    check = ts_crosscheck_text(m.get("crosscheck"))
    return [
        ("Mesin hitung", "Newton-Raphson native per jam", False),
        ("Periode", f"{fm(res.hours)} jam mulai {hour_label(res.year, res.start)}", False),
        ("Varian", str(res.year), False),
        ("Cek silang", check, False),
        ("Waktu hitung", f"{fm(m.get('elapsed_s', 0.0), 1)} s", False),
        ("Dihitung", local_time(m.get("timestamp", "")), False),
        ("Sidik model", str(m.get("model_hash", ""))[:12], True),
    ]


class _TsBase:
    """Bagian bersama overlay deret waktu: batas, catatan dan tingkat temuan, label lokasi, dan label cabang (trafo tiga
    belitan: belitan terberat). Turunan menyediakan `bus`, `bus_status`, serta kait `_site_v`, `_branch_value`,
    `_loading_pct`, `_branch_tip`, `_branch_text`, dan bila perlu `_level`."""

    def __init__(self, result):
        self.result = result
        self.lim = Limits(**result.meta["options"]["limits"])
        self.levels: dict = {}
        self.notes: dict = defaultdict(list)
        for i in result.issues:
            self.notes[(i.k, i.id)].append(f"{SEVERITY_WORD.get(i.sev, i.sev)}: {i.msg}")
            if i.sev in ("alarm", "caution"):
                self.levels[(i.k, i.id)] = worst(self.levels.get((i.k, i.id), "ok"), i.sev)

    def _excess(self, v: float) -> float:
        """Jarak v di luar batas waspada (negatif = di dalam batas)."""
        return max(self.lim.v_caution_low - v, v - self.lim.v_caution_high)

    def _level(self, kind: str, ident: str) -> str:
        """Tingkat temuan yang ikut mewarnai status elemen."""
        return self.levels.get((kind, ident), "ok")

    # tooltip label hasil dibentuk segera (tip=True) atau dibiarkan kosong untuk diminta nanti (tip=False); kanvas
    # yang memperbarui ribuan label per jam memakai tip=False bila LAZY_TIP
    LAZY_TIP = False

    def site(self, bus_ids: list, tip: bool = True) -> Optional[Tag]:
        tags = [(bid, self.bus(bid, tip)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None
        bid, t = max(tags, key=lambda x: (RANK[x[1].status], self._excess(self._site_v(x[0]))))
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags) if tip else "")

    def _branch_values(self, kind: str, ident: str) -> list:
        """[(belitan, kunci kolom, nilai)] cabang itu; belitan kosong untuk saluran dan trafo dua belitan."""
        if kind == "trafo3":
            keys = [(side.upper(), f"trafo3:{ident}:{side}") for side in ("hv", "mv", "lv")]
        else:
            keys = [("", f"{kind}:{ident}")]
        found = [(side, key, self._branch_value(key)) for side, key in keys]
        return [(side, key, x) for side, key, x in found if x is not None]

    def _side_status(self, key: str, x) -> str:
        return status_loading(self._loading_pct(x), self.lim)

    def _status_of(self, kind: str, ident: str, found: list) -> str:
        return worst(*(self._side_status(key, x) for _side, key, x in found), self._level(kind, ident))

    def branch_status(self, kind: str, ident: str) -> Optional[str]:
        found = self._branch_values(kind, ident)
        return self._status_of(kind, ident, found) if found else None

    def branch(self, kind: str, ident: str, tip: bool = True) -> Optional[Tag]:
        found = self._branch_values(kind, ident)
        if not found:
            return None
        side, _key, top = max(found, key=lambda x: self._loading_pct(x[2]))
        text = f"{side} {self._branch_text(top)}".strip()
        lines = ""
        if tip:
            parts = [ident] + [self._branch_tip(f"Belitan {name}: pembebanan" if name else "Pembebanan", x)
                               for name, _k, x in found]
            lines = "\n".join(parts + self.notes.get((kind, ident), []))
        return Tag(text, text, self._status_of(kind, ident, found), lines)


class TsOverlay(_TsBase):
    """Label kondisi terburuk selama periode deret waktu: tegangan bus yang terjauh dari batas beserta jumlah jam di
    luar batas, dan pembebanan maksimum cabang (trafo tiga belitan: belitan terberat)."""

    def _worst_v(self, b) -> float:
        return max((b.vmin, b.vmax), key=self._excess)

    def _site_v(self, bus_id: str) -> float:
        return self._worst_v(self.result.bus_stats[bus_id])

    def bus_status(self, bus_id: str) -> Optional[str]:
        b = self.result.bus_stats.get(bus_id)
        if b is None:
            return None
        return worst(status_voltage(b.vmin, self.lim), status_voltage(b.vmax, self.lim), self._level("bus", bus_id))

    def bus(self, bus_id: str, tip: bool = True) -> Optional[Tag]:
        b = self.result.bus_stats.get(bus_id)
        if b is None:
            return None
        year, v = self.result.year, self._worst_v(b)
        tip = [
            code(bus_id),
            f"Tegangan terendah {fm(b.vmin, 3)} pu pada {_ts_when(year, b.vmin_h)}",
            f"Tegangan tertinggi {fm(b.vmax, 3)} pu pada {_ts_when(year, b.vmax_h)}",
            f"Di bawah {fm(self.lim.v_caution_low, 2)} pu: {fm(b.h_low)} jam; "
            f"di atas {fm(self.lim.v_caution_high, 2)} pu: {fm(b.h_high)} jam",
        ]
        text = f"{fm(v, 3)} pu · {fm(b.h_low + b.h_high)} jam"
        return Tag(text, f"{fm(v, 3)} pu", self.bus_status(bus_id), "\n".join(tip + self.notes.get(("bus", bus_id), [])))

    def _branch_value(self, key: str):
        return self.result.branch_stats.get(key)

    def _loading_pct(self, s) -> float:
        return s.max_pct

    def _branch_tip(self, head: str, s) -> str:
        return (f"{head} maksimum {fm(s.max_pct, 1)} % pada {_ts_when(self.result.year, s.max_h)}; "
                f"{fm(s.h_over)} jam pada atau di atas {fm(self.lim.load_alarm, 0)} %")

    def _branch_text(self, s) -> str:
        return f"{fm(s.max_pct, 0)} %"


class TsHourOverlay(_TsBase):
    """Label satu jam deret waktu (baris `row` hasil): tegangan bus dan pembebanan cabang jam itu (trafo tiga belitan:
    belitan terberat jam itu), tanpa arah aliran. Elemen tanpa nilai pada jam itu tidak berlabel. Status hanya dari
    nilai jam itu; temuan periode hanya muncul di tooltip. Kanvas mengenali overlay yang sama lewat `result` dan
    `row`.

    `net` (model hasil itu, boleh None): tooltip bus menyebut SOC BESS berstrategi dan daya PLTS/PLTB yang dibatasi
    jam itu di bus tersebut. Teks dan status label tidak berubah."""

    LAZY_TIP = True

    def __init__(self, result, row: int, net=None):
        super().__init__(result)
        self.row = int(row)
        self.net = net
        self._at_bus: Optional[dict] = None  # bus -> [(id, nama)] pembangkit bernilai BESS/pembatasan; dibentuk saat diminta
        self.when = _ts_when(result.year, result.start + self.row)
        # nilai dan status baris ini dihitung sekali (status tervektor, sama dengan peta panas); yang kosong (NaN)
        # tidak dicatat
        vm, pct = result.vm[self.row], result.loading[self.row]
        names = STATUS_BY_CODE
        self._vm, self._vst = {}, {}
        for k, v, c in zip(result.bus_ids, vm.tolist(), status_codes(vm, "bus", self.lim).tolist()):
            if c:
                self._vm[k], self._vst[k] = v, names[c]
        self._pct, self._pst = {}, {}
        for k, v, c in zip(result.branch_keys, pct.tolist(), status_codes(pct, "branch", self.lim).tolist()):
            if c:
                self._pct[k], self._pst[k] = v, names[c]
        self._text: dict = {}  # teks nilai yang sudah dibentuk, dipakai label dan tooltip

    def _level(self, kind: str, ident: str) -> str:
        return "ok"

    def _site_v(self, bus_id: str) -> float:
        return self._vm[bus_id]

    def bus_status(self, bus_id: str) -> Optional[str]:
        return self._vst.get(bus_id)

    def bus(self, bus_id: str, tip: bool = True) -> Optional[Tag]:
        v = self._vm.get(bus_id)
        if v is None:
            return None
        text = f"{fm_fast(v, 3)} pu"
        lines = ""
        if tip:
            lines = "\n".join([code(bus_id), f"Tegangan {text} pada {self.when}", *self._gen_lines(bus_id)]
                              + self.notes.get(("bus", bus_id), []))
        return Tag(text, text, self._vst[bus_id], lines)

    def _gen_lines(self, bus_id: str) -> list:
        """Baris tooltip pembangkit di bus itu pada jam ini: SOC dan P BESS berstrategi, dan P PLTS/PLTB yang
        dibatasi."""
        res = self.result
        if self.net is None or not (res.bess_ids or res.curt_mw.shape[1]):
            return []
        if self._at_bus is None:
            want = set(res.bess_ids) | (set(res.curt_why) if res.curt_mw.shape[1] else set())
            self._at_bus = defaultdict(list)
            for g in self.net.gens:
                if g.id in want:
                    self._at_bus[g.bus].append((g.id, g.nm))
        out = []
        r = self.row
        for gid, name in self._at_bus.get(bus_id, ()):
            if gid in res.bess_ids:
                soc = float(res.soc[r, res.bess_ids.index(gid)])
                if math.isfinite(soc):
                    p = float(res.gen_p[r, res.gen_ids.index(gid)])
                    if not math.isfinite(p):  # jam gagal: SOC tetap dari jam sebelumnya, P tanpa nilai
                        act = "P tanpa nilai (jam tidak terhitung)"
                    else:
                        act = f"buang {fm(p, 1)} MW" if p > 1e-9 else f"isi {fm(-p, 1)} MW" if p < -1e-9 else "diam"
                    out.append(f"{name}: SOC {fm(soc * 100, 0)} % sesudah jam ini, {act}")
            else:
                cut = float(res.curt_mw[r, res.gen_ids.index(gid)])
                if math.isfinite(cut) and cut > 0:
                    out.append(f"{name}: dibatasi {fm(cut, 1)} MW")
        return out

    def _branch_value(self, key: str):
        return self._pct.get(key)

    def _side_status(self, key: str, x) -> str:
        return self._pst[key]

    def _loading_pct(self, v: float) -> float:
        return round(v, 4)

    def _pct_text(self, v: float) -> str:
        t = self._text.get(v)
        if t is None:
            t = self._text[v] = fm_fast(v, 1)
        return t

    def _branch_tip(self, head: str, v: float) -> str:
        return f"{head} {self._pct_text(v)} % pada {self.when}"

    # jalur cepat retag kanvas: (teks label, status) tanpa membentuk Tag dan tooltip; None bila tanpa nilai
    def bus_quick(self, bus_id: str) -> Optional[tuple]:
        v = self._vm.get(bus_id)
        return None if v is None else (f"{fm_fast(v, 3)} pu", self._vst[bus_id])

    def branch_quick(self, kind: str, ident: str) -> Optional[tuple]:
        if kind == "trafo3":
            tag = self.branch(kind, ident, False)
            return None if tag is None else (tag.text, tag.status)
        key = f"{kind}:{ident}"
        v = self._pct.get(key)
        return None if v is None else (f"{self._pct_text(v)} %", self._pst[key])

    def _branch_text(self, v: float) -> str:
        return f"{self._pct_text(v)} %"


# ================================================================== kapasitas tampung
HC_KINDS = (("pv", "PLTS"), ("load", "Beban"), ("both", "Keduanya"))  # chip jenis -> HostingOptions.kinds
HC_KIND_SET = {"pv": ("pv",), "load": ("load",), "both": ("pv", "load")}
HC_CONDITIONS = (("profile", "Profil"), ("level", "Level tetap"))
HC_BUS_MODES = (("all", "Semua"), ("picked", "Terpilih"), ("kv", "Per kV"))
HC_CRIT_SHORT = {V_HIGH: "V tinggi", V_LOW: "V rendah", THERMAL: "Termal", STEP: "Lepas", "diverge": "Divergen",
                 SC: "Ik\""}


def hc_kind_key(kinds) -> str:
    """Kunci chip jenis untuk `HostingOptions.kinds`."""
    ks = set(kinds)
    return "both" if ks == {"pv", "load"} else ("load" if ks == {"load"} else "pv")


def _hc_kinds(res) -> list:
    return [k for k in KINDS if k in res.options.kinds]


def _hc_hour(row: int, label: str) -> str:
    return f"jam ke-{fm(row)} ({label})" if row >= 0 else label


def _hc_value(crit: Optional[str], value) -> str:
    if value is None or crit is None:
        return ""
    if crit in (V_HIGH, V_LOW):
        return f"{fm(value, 3)} pu"
    if crit == THERMAL:
        return f"{fm(value, 1)} %"
    if crit == STEP:
        return f"{fm(value, 2)} %"
    if crit == SC:
        return f"{fm(value, 2)} kA"
    return ""


def _hc_element(kr) -> str:
    text = element_text(kr.element)
    return code(text) if kr.crit in (V_HIGH, V_LOW, STEP, SC) else text


def _hc_cells(b, kind: str) -> tuple:
    """(Cell MW, Cell pembatas, baris tooltip) satu jenis di satu bus."""
    name = KIND_TEXT[kind]
    head = name[0].upper() + name[1:]
    kr = getattr(b, kind)
    if b.skip:
        return Cell("–"), Cell("Dilewati"), None
    if kr is None:
        return Cell("–"), Cell("Gagal", "caution"), f"{head}: tidak dihitung, semua jam kandidat gagal (HC03)"
    if kr.status == "upper":
        return (Cell(f"≥ {fm(kr.mw, 1)}"), Cell("Batas atas"),
                f"{head}: paling sedikit {fm(kr.mw, 1)} MW (batas atas pencarian)")
    st = "caution" if kr.status == "zero" else "ok"
    why = CRIT_TEXT.get(kr.crit, "")
    val = _hc_value(kr.crit, kr.value)
    where = f" di {_hc_element(kr)}" if kr.element else ""
    hour = "" if kr.row < 0 and kr.hour_label in ("", "—") else f", {_hc_hour(kr.row, kr.hour_label)}"  # sc: tanpa jam
    tip = f"{head}: {fm(kr.mw, 1)} MW, dibatasi {why.lower()}{where}{f' ({val})' if val else ''}{hour}"
    return Cell(fm(kr.mw, 1), st), Cell(HC_CRIT_SHORT.get(kr.crit, ""), st), tip


def hc_table(res) -> Table:
    """Satu baris per bus, terurut kapasitas tampung terkecil (jenis mana pun) naik; bus tanpa angka (dilewati atau
    gagal) di akhir, urutan model. Kolom: Bus, lalu MW dan pembatas per jenis yang dihitung."""
    kinds = _hc_kinds(res)
    cols = [Column("Bus", 0, "left")]
    for kind in kinds:
        cols += [Column("PLTS" if kind == "pv" else "Beban", 66, unit="MW"), Column("Pembatas", 62, "left")]

    def low(b) -> float:
        vals = [getattr(b, k).mw for k in kinds if not b.skip and getattr(b, k) is not None]
        return min(vals) if vals else math.inf

    ordered = sorted(enumerate(res.buses), key=lambda x: (low(x[1]), x[0]))
    rows = []
    for _n, b in ordered:
        cells, tips = [Cell(code(b.id))], [f"{code(b.id)} {b.name}, {kv_text(b.kv)} kV"]
        for kind in kinds:
            mw, crit, tip = _hc_cells(b, kind)
            cells += [mw, crit]
            if tip:
                tips.append(tip)
        if b.skip:
            tips.append(f"Dilewati: {b.skip}")
        status = worst(*(c.status for c in cells))
        rows.append(TableRow(tuple(cells), status, "bus", b.id, "\n".join(tips)))
    note = ("Diurutkan menurut kapasitas tampung terkecil. Hasil per bus berlaku bila tambahan dipasang di bus itu "
            "saja; klik baris untuk memilih busnya.")
    return Table(tuple(cols), tuple(rows), note)


def hc_cards(res) -> list:
    """Jumlah bus dihitung, lalu kapasitas tampung terkecil per jenis (petunjuk: median dan terbesar)."""
    s = res.summary
    ok = STATUS_WORD["ok"]
    out = [("Bus dihitung", fm(s.get("computed", 0)), "bus", "ok", ok, f"{fm(s.get('skipped', 0))} dilewati")]
    for kind in _hc_kinds(res):
        stats = s.get(kind)
        if stats is None:
            continue
        name = "PLTS" if kind == "pv" else "Beban"
        out.append((f"{name} terkecil", fm(stats["min"], 1), "MW", "ok", ok,
                    f"median {fm(stats['median'], 1)}, terbesar {fm(stats['max'], 1)} MW"))
    return out


def hc_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return ("caution", "Model, varian, opsi aliran daya, atau pilihan studi berubah sejak hasil ini dihitung. "
                           "Hitung ulang untuk memperbarui.")
    if not res.summary.get("computed"):
        return ("alarm", "Tidak ada bus yang dihitung. Lihat temuan di bawah.")
    return None


def hc_headline(res) -> str:
    s = res.summary
    head = f"Kapasitas tampung {res.year}"
    if not s.get("computed"):
        return f"{head}: tidak ada bus yang dihitung. Lihat temuan."
    parts = [f"{fm(s['computed'])} bus dihitung, {fm(s.get('skipped', 0))} dilewati"]
    for kind in _hc_kinds(res):
        stats = s.get(kind)
        if stats is not None:
            parts.append(f"{KIND_TEXT[kind]} terkecil {fm(stats['min'], 1)} MW, median {fm(stats['median'], 1)} MW")
    return f"{head}: " + "; ".join(parts) + "."


def hc_scope_text(opt) -> str:
    """Pilihan bus dan kondisi sebuah `HostingOptions` sebagai frasa pendek."""
    if opt.buses is not None:
        buses = f"{fm(len(opt.buses))} bus terpilih"
    elif opt.kv is not None:
        buses = f"bus {kv_text(opt.kv)} kV"
    else:
        buses = "semua bus"
    cond = "level tetap" if opt.mode == "level" else f"profil, K = {fm(opt.k_hours)} jam kandidat"
    return f"{buses}, {cond}"


def hc_basis_rows(res) -> list:
    m = res.meta
    return [
        ("Mesin hitung", "Newton-Raphson native, pencarian per bus", False),
        ("Pilihan", hc_scope_text(res.options), False),
        ("Varian", str(res.year), False),
        ("Waktu hitung", f"{fm(m.get('elapsed_s', 0.0), 1)} s", False),
        ("Dihitung", local_time(m.get("timestamp", "")), False),
        ("Sidik model", str(m.get("model_hash", ""))[:12], True),
    ]


def _sig2(x: float) -> float:
    """`x` dibulatkan ke 2 angka bermakna."""
    return float(f"{float(x):.2g}")


def _sig2_text(x: float) -> str:
    """Teks batas kelas 2 angka bermakna dengan koma desimal, mis. 3,7; 120; 0,012."""
    if x <= 0 or not math.isfinite(x):
        return fm(x, 0)
    return fm(x, max(0, 1 - math.floor(math.log10(x))))


class HcOverlay:
    """Warna MW kapasitas tampung pada kanvas untuk satu jenis (`kind` "pv" atau "load"). Kelas dari hasil "ok" jenis
    itu: A dan B = kuantil 1/3 dan 2/3, dibulatkan ke 2 angka bermakna (`bins`); "kecil" < A (alarm), A <= "sedang" <
    B (caution), "besar" >= B (ok). "zero" = kecil, "upper" = besar. Bila semua hasil "ok" sama: satu kelas "besar";
    bila A == B (seri atau pembulatan) tetapi hasil berbeda: dua kelas, "< A" kecil dan ">= A" besar. Bus dilewati
    dan bus tanpa hasil tidak berlabel. Label bus "12,3 MW"; cabang tanpa label."""

    def __init__(self, result, kind: str):
        if kind not in KINDS:
            raise ValueError("Jenis harus 'pv' atau 'load'.")
        self.result, self.kind = result, kind
        self._by_id = {b.id: b for b in result.buses}
        ok = [getattr(b, kind).mw for b in result.buses
              if not b.skip and getattr(b, kind) is not None and getattr(b, kind).status == "ok"
              and getattr(b, kind).mw is not None]
        if ok:
            q = np.quantile(np.asarray(ok, dtype=float), (1.0 / 3.0, 2.0 / 3.0))
            self.bins = (_sig2(q[0]), _sig2(q[1]))
            if min(ok) == max(ok):
                self.mode = "one"  # semua hasil sama: satu kelas "besar"
            elif self.bins[0] == self.bins[1]:
                self.mode = "two"  # A == B karena seri atau pembulatan: "< A" kecil, ">= A" besar
            else:
                self.mode = "three"
        else:
            self.bins = (0.0, 0.0)
            self.mode = "none"  # tanpa hasil "ok": hanya zero (kecil) dan upper (besar)
        self._status: dict = {}
        for b in result.buses:
            kr = self._kr(b)
            if kr is not None:
                self._status[b.id] = self._class(kr)

    def _kr(self, b):
        kr = getattr(b, self.kind)
        return None if b.skip or kr is None or kr.mw is None else kr

    def _class(self, kr) -> str:
        if kr.status == "zero":
            return "alarm"
        if kr.status == "upper" or self.mode in ("one", "none"):
            return "ok"
        a, b = self.bins
        if self.mode == "two":
            return "alarm" if kr.mw < a else "ok"
        return "alarm" if kr.mw < a else ("caution" if kr.mw < b else "ok")

    def legend(self) -> list:
        """[(nada, teks)] kelas warna: "al" kecil, "ca" sedang, "ok" besar. Tiga kelas bila A < B; dua (< A, >= A)
        bila A == B tetapi hasil berbeda; satu ("besar") bila semua hasil "ok" sama. Tanpa hasil "ok": hanya kelas
        yang ada (zero, upper), atau kosong."""
        a, b = self.bins
        if self.mode == "three":
            return [("al", f"< {_sig2_text(a)} MW"), ("ca", f"{_sig2_text(a)}–{_sig2_text(b)} MW"),
                    ("ok", f"≥ {_sig2_text(b)} MW")]
        if self.mode == "two":
            return [("al", f"< {_sig2_text(a)} MW"), ("ok", f"≥ {_sig2_text(a)} MW")]
        seen = set(self._status.values())
        out = []
        if "alarm" in seen:
            out.append(("al", "0 MW" if self.mode == "none" or a <= 0 else f"< {_sig2_text(a)} MW"))
        if self.mode == "one":
            out.append(("ok", f"≥ {_sig2_text(a)} MW"))
        elif "ok" in seen:  # hanya "upper": paling sedikit batas atas terkecil
            low = min(self._kr(x).mw for x in self.result.buses
                      if self._status.get(x.id) == "ok" and self._kr(x) is not None)
            out.append(("ok", f"≥ {fm(low, 1)} MW"))
        return out

    def bus_status(self, bus_id: str) -> Optional[str]:
        return self._status.get(bus_id)

    def branch_status(self, _kind: str, _ident: str) -> Optional[str]:
        return None

    def branch(self, _kind: str, _ident: str) -> Optional[Tag]:
        return None

    def bus(self, bus_id: str) -> Optional[Tag]:
        b = self._by_id.get(bus_id)
        kr = None if b is None else self._kr(b)
        if kr is None:
            return None
        text = f"≥ {fm(kr.mw, 1)} MW" if kr.status == "upper" else f"{fm(kr.mw, 1)} MW"
        _mw, _crit, line = _hc_cells(b, self.kind)
        tip = "\n".join([f"{code(b.id)} {b.name}, {kv_text(b.kv)} kV", line or ""]).rstrip()
        return Tag(text, text, self._status[bus_id], tip)

    def site(self, bus_ids: list) -> Optional[Tag]:
        tags = [(bid, self.bus(bid)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None
        bid, t = max(tags, key=lambda x: (RANK[x[1].status], -getattr(self._by_id[x[0]], self.kind).mw))
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags))


# ================================================================== OPF
OPF_MODES = (("ac", "AC"), ("dc", "DC"))
OPF_CONDITIONS = (("profile", "Jam dari profil"), ("level", "Level tetap"), ("period", "Periode"))
OPF_STATUS_WORD = {"optimal": "Optimal", "check": "Perlu diperiksa", "infeasible": "Tidak layak",
                   "failed": "Gagal dipecahkan"}
OPF_SOLVED = ("optimal", "check")  # status yang punya dispatch, LMP, dan biaya untuk ditampilkan
# kendala OpfBinding.what -> (nama, satuan pengali tanpa mata uang)
OPF_BINDING_TEXT = {
    "vmax": ("Tegangan maks", "pu"), "vmin": ("Tegangan min", "pu"), "thermal": ("Termal", "MVA"),
    "pmin": ("P minimum", "MW"), "pmax": ("P maksimum", "MW"), "qmin": ("Q minimum", "Mvar"),
    "qmax": ("Q maksimum", "Mvar"),
}
OPF_AT_TEXT = {"pmin": "P min", "pmax": "P maks", "qmin": "Q min", "qmax": "Q maks"}
LMP_ONE_TOL = 0.05  # selisih LMP di bawah ini tidak tampak pada satu desimal: dianggap seragam


def opf_element(net, topo, kind: str, ident: str) -> tuple:
    """(jenis, id) elemen model untuk elemen hasil OPF: belitan trafo tiga belitan menjadi trafonya."""
    if kind == "trafo" and topo is not None and ident in topo.windings:
        return "trafo3", topo.windings[ident][0]
    return kind, ident


def opf_bus_rows(res, net) -> list:
    """[(id bus model, OpfBus)] menurut urutan hasil: bus gabungan (saklar tertutup) memberi satu baris per anggota,
    bus bintang trafo tiga belitan dilewati. Hanya untuk hasil "optimal"/"check"."""
    if res.status not in OPF_SOLVED:
        return []
    topo = reduce(net, res.year)
    known = {b.id for b in net.buses}
    return [(m, b) for b in res.buses if b.id not in topo.stars for m in topo.members.get(b.id, (b.id,))
            if m in known]


class OpfOverlay:
    """Label hasil OPF pada kanvas: LMP di bus dan pembebanan di cabang (status `Limits`). Kelas warna LMP mengikuti
    `HcOverlay` (A dan B = kuantil 1/3 dan 2/3, 2 angka bermakna), dengan LMP tinggi = galat: "< A" normal, A..B
    peringatan, ">= B" galat; A == B: dua kelas "< A" dan ">= A"; LMP seragam (pada satu desimal): satu kelas normal.
    LMP tertinggi selalu di kelas galat, juga bila pembulatan menaikkan batas melewatinya. Hasil yang tidak "optimal"
    atau "check" tidak berlabel. Hasil periode (`OpfPeriodResult`): LMP rata-rata per bus sepanjang periode, tanpa label
    cabang; periode lebih dari `opf_period.WINDOW` jam (tanpa LMP per bus) tidak berlabel."""

    def __init__(self, result, net):
        self.result = result
        topo = reduce(net, result.year)
        self.period = isinstance(result, OpfPeriodResult)
        self._buses = dict(opf_period_bus_rows(result, net) if self.period else opf_bus_rows(result, net))
        self._names = {b.id: b for b in net.buses}
        self._loading: dict = {}
        if result.status in OPF_SOLVED and not self.period:
            for br in result.branches:
                if br.loading is None:
                    continue
                key = opf_element(net, topo, br.kind, br.id)
                self._loading[key] = max(br.loading, self._loading.get(key, 0.0))
        lmps = [b.lmp for b in self._buses.values() if math.isfinite(b.lmp)]
        self.bins, self.mode, self._max = (0.0, 0.0), "one", max(lmps, default=0.0)
        if lmps and self._max - min(lmps) >= LMP_ONE_TOL:
            q = np.quantile(np.asarray(lmps, dtype=float), (1.0 / 3.0, 2.0 / 3.0))
            self.bins = (_sig2(q[0]), _sig2(q[1]))
            self.mode = "two" if self.bins[0] == self.bins[1] else "three"

    def _class(self, lmp: float) -> str:
        if self.mode == "one":
            return "ok"
        a, b = self.bins
        if lmp >= min(b, self._max):
            return "alarm"
        return "caution" if self.mode == "three" and lmp >= a else "ok"

    def legend(self) -> list:
        """[(nada, teks)] kelas LMP dalam mata uang/MWh; kosong tanpa hasil. Batas kelas tidak ditulis melebihi LMP
        tertinggi (pembulatan 2 angka bermakna dapat melampauinya)."""
        if not self._buses:
            return []
        a, b = self.bins
        if self.mode == "one":
            return [("ok", f"Seragam {fm(self._max, 1)}")]
        lo, hi = (fm(self._max, 1) if x > self._max else _sig2_text(x) for x in (a, b))
        if self.mode == "two":
            return [("ok", f"< {lo}"), ("al", f"≥ {lo}")]
        return [("ok", f"< {lo}"), ("ca", f"{lo}–{hi}"), ("al", f"≥ {hi}")]

    def bus_status(self, bus_id: str) -> Optional[str]:
        b = self._buses.get(bus_id)
        return None if b is None else self._class(b.lmp)

    def branch_status(self, kind: str, ident: str) -> Optional[str]:
        pct = self._loading.get((kind, ident))
        return None if pct is None else status_loading(round(pct, 2), Limits())  # 99,99999 % = tepat di batas

    def bus(self, bus_id: str) -> Optional[Tag]:
        b = self._buses.get(bus_id)
        if b is None:
            return None
        e = self._names[bus_id]
        unit = f"{self.result.currency}/MWh"
        if self.period:
            what, volt = "LMP rata-rata periode", ""
        else:
            what = "LMP"
            volt = f"\nTegangan {fm(b.vm, 3)} pu" if self.result.mode == "ac" else ""
        tip = f"{code(bus_id)} {e.nm}, {kv_text(e.kv)} kV\n{what} {fm(b.lmp, 2)} {unit}{volt}"
        return Tag(f"{fm(b.lmp, 1)} {unit}", fm(b.lmp, 1), self._class(b.lmp), tip)

    def branch(self, kind: str, ident: str) -> Optional[Tag]:
        pct = self._loading.get((kind, ident))
        if pct is None:
            return None
        text = f"{fm(pct, 0)} %"
        return Tag(text, text, self.branch_status(kind, ident), f"{ident}\nPembebanan hasil OPF {fm(pct, 1)} %")

    def site(self, bus_ids: list) -> Optional[Tag]:
        tags = [(bid, self.bus(bid)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None
        bid, t = max(tags, key=lambda x: self._buses[x[0]].lmp)
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags))


def opf_gen_table(res, net) -> Table:
    """Satu baris per pembangkit teroptimalkan: P, biaya marginal, dan batas P/Q yang ditempel."""
    cols = (Column("Pembangkit", 0, "left"), Column("P", 58, unit="MW"),
            Column("Marjinal", 96, unit=f"{res.currency}/MWh"), Column("Batas", 82, "left"))
    rows = []
    for g in res.gens if res.status in OPF_SOLVED else ():
        e = net.get("gen", g.id)
        at = ", ".join(OPF_AT_TEXT[a] for a in g.at) or "–"
        tip = [f"{g.id} {e.nm if e else ''}".strip(), f"P {fm(g.p, 2)} MW, Q {fm(g.q, 2)} Mvar",
               f"Biaya {fm(g.cost, 0)} {res.currency}/jam" + (" (biaya tipikal)" if g.typical else "")]
        cells = (Cell(g.id), Cell(fm(g.p, 1)), Cell(fm(g.mc, 1)), Cell(at))
        rows.append(TableRow(cells, "ok", "gen", g.id, "\n".join(tip)))
    return Table(cols, tuple(rows))


def opf_lmp_table(res, net) -> Table:
    """Satu baris per bus model teroptimalkan, LMP tertinggi lebih dulu."""
    cols = (Column("Bus", 0, "left"), Column("LMP", 96, unit=f"{res.currency}/MWh"), Column("V", 60, unit="pu"))
    names = {b.id: b for b in net.buses}
    rows = []
    for bus_id, b in sorted(opf_bus_rows(res, net), key=lambda x: -x[1].lmp):
        volt = fm(b.vm, 3) if res.mode == "ac" else "–"
        tip = f"{code(bus_id)} {names[bus_id].nm}, {kv_text(names[bus_id].kv)} kV"
        rows.append(TableRow((Cell(code(bus_id)), Cell(fm(b.lmp, 2)), Cell(volt)), "ok", "bus", bus_id, tip))
    return Table(cols, tuple(rows))


def opf_binding_table(res, net) -> Table:
    """Kendala yang mengikat, pengali terbesar lebih dulu (urutan hasil)."""
    cols = (Column("Elemen", 0, "left"), Column("Kendala", 106, "left"), Column("Pengali", 70))
    topo = reduce(net, res.year)
    rows = []
    for b in res.bindings if res.status in OPF_SOLVED else ():
        kind, ident = opf_element(net, topo, b.kind, b.id)
        name = code(ident) if kind == "bus" else ident
        what, unit = OPF_BINDING_TEXT[b.what]
        tip = f"{name}: {what}. Pengali {fm(b.mu, 2)} {res.currency}/jam per {unit}."
        rows.append(TableRow((Cell(name), Cell(what), Cell(fm(b.mu, 2))), "ok", kind, ident, tip))
    note = "Pengali (biaya bayangan) menunjukkan seberapa besar kendala itu menaikkan biaya."
    return Table(cols, tuple(rows), note)


def opf_status_card(res) -> tuple:
    tone = {"optimal": "ok", "check": "caution"}.get(res.status, "alarm")
    why = next((i.det for i in res.issues if i.rule == "OPF01"), None) \
        or next((i.det for i in res.issues if i.sev == "alarm"), "")
    hint = "Terverifikasi dengan aliran daya" if res.status == "optimal" else why
    return ("Status", OPF_STATUS_WORD.get(res.status, res.status), "", tone, STATUS_WORD[tone], hint)


def opf_cards(res) -> list:
    """Kartu ringkasan hasil "optimal"/"check": biaya, pembangkitan, rugi, selisih terhadap dispatch model."""
    ok = STATUS_WORD["ok"]
    cur = f"{res.currency}/jam"
    out = [
        ("Biaya", fm(res.cost, 0), cur, "ok", ok, "dispatch hasil OPF"),
        ("Pembangkitan", fm(res.gen_mw, 1), "MW", "ok", ok, f"beban {fm(res.load_mw, 1)} MW"),
        ("Rugi", "–" if res.mode == "dc" else fm(res.loss_mw, 2), "MW", "ok", ok,
         "tidak dimodelkan pada DC" if res.mode == "dc" else "saluran dan trafo"),
    ]
    if res.model_cost is None:
        out.append(("Selisih biaya", "–", cur, "ok", ok, "dispatch model tidak dapat dihitung"))
    else:
        d = res.cost - res.model_cost
        pct = f" ({fm(d / res.model_cost * 100, 1)} %)" if res.model_cost else ""
        sign = "+" if d > 0.5 else ""
        out.append(("Selisih biaya", sign + fm(d, 0), cur, "ok", ok,
                    f"terhadap dispatch model {fm(res.model_cost, 0)} {cur}{pct}"))
    return out + [opf_status_card(res)]


def opf_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return ("caution", "Model, varian, atau pilihan studi berubah sejak hasil ini dihitung. Hitung ulang untuk "
                           "memperbarui.")
    if res.status == "infeasible":
        return ("alarm", "OPF tidak layak: tidak ada dispatch yang memenuhi semua batas.")
    if res.status == "failed":
        return ("alarm", "OPF tidak dapat dipecahkan. Lihat temuan di bawah.")
    if res.status == "check":
        return ("caution", "Verifikasi aliran daya melanggar batas (OPF07). Hasil tidak dapat diterapkan.")
    return None


def opf_basis_rows(res) -> list:
    return [
        ("Mesin hitung", "pandapower (OPF), diverifikasi aliran daya native", False),
        ("Mode", dict(OPF_MODES)[res.mode], False),
        ("Kondisi", res.hour_label, False),
        ("Varian", str(res.year), False),
        ("Waktu hitung", f"{fm(res.elapsed_s, 1)} s", False),
        ("Sidik model", res.model_hash[:12], True),
    ]


# ------------------------------------------------------------------ OPF periode (tahap 3)
OPF_HOUR_STATUS_TEXT = {"ok": "Optimal", "relaxed": "Laju dilepas", "infeasible": "Tidak layak", "failed": "Gagal"}
OPF_HOUR_TONE = {"ok": "ok", "relaxed": "caution", "infeasible": "alarm", "failed": "alarm"}
OPF_NO_COMPARE_TEXT = "Tidak dihitung (pembanding tanpa BESS dimatikan)"


@dataclass(frozen=True)
class _AvgLmp:
    lmp: float  # LMP rata-rata periode bus itu


def duration_text(seconds: float) -> str:
    """Lama hitungan yang dibulatkan untuk dibaca: "kurang dari 1 detik", "42 detik", "3 menit", atau "2,5 jam"."""
    s = max(0.0, float(seconds))
    if s < 1.0:
        return "kurang dari 1 detik"
    if s < 90.0:
        return f"{fm(s, 0)} detik"
    if s < 5400.0:
        return f"{fm(s / 60.0, 0)} menit"
    return f"{fm(s / 3600.0, 1)} jam"


def opf_period_bus_rows(res, net) -> list:
    """[(id bus model, _AvgLmp)] LMP rata-rata periode, dengan aturan bus gabungan dan bus bintang sama dengan
    `opf_bus_rows`. Kosong bila hasil tidak "optimal"/"check" atau tanpa LMP per bus (periode lebih dari satu
    jendela)."""
    if res.status not in OPF_SOLVED or res.bus_lmp is None or not len(res.bus_ids):
        return []
    topo = reduce(net, res.year)
    known = {b.id for b in net.buses}
    m = np.asarray(res.bus_lmp, dtype=float)
    fin = np.isfinite(m)
    cnt = fin.sum(axis=0)
    avg = np.where(cnt > 0, np.where(fin, m, 0.0).sum(axis=0) / np.maximum(cnt, 1), np.nan)
    out = []
    for j, bid in enumerate(res.bus_ids):
        if bid in topo.stars or not math.isfinite(avg[j]):
            continue
        out += [(mid, _AvgLmp(float(avg[j]))) for mid in topo.members.get(bid, (bid,)) if mid in known]
    return out


def _has_bess(res) -> bool:
    return bool(res.bess_ids)


def _compare_on(res) -> bool:
    return bool((res.options or {}).get("compare", True))


def opf_period_value_text(res) -> str:
    """Teks nilai BESS: angka (dengan "(termasuk VOLL)" bila kelonggaran ikut), tidak dihitung, atau "–"."""
    if res.value is not None:
        return f"{fm(res.value, 0)} {res.currency}" + (" (termasuk VOLL)" if res.value_voll else "")
    return OPF_NO_COMPARE_TEXT if not _compare_on(res) else "–"


def opf_period_summary(res) -> list:
    """Ringkasan hasil OPF periode (spesifikasi §2.9) sebagai (butir, isi): tabel Ringkasan halaman dan lembar
    Ringkasan ekspor. Butir BESS hanya bila model punya BESS yang beroperasi."""
    cur = res.currency
    money = lambda v: "–" if v is None else f"{fm(v, 0)} {cur}"  # noqa: E731
    rows = [("Status", OPF_STATUS_WORD.get(res.status, res.status)), ("Biaya periode", money(res.cost))]
    if _has_bess(res):
        rows.append(("Keausan BESS", f"{money(res.wear_cost)} (termasuk dalam biaya periode)"))
        if not _compare_on(res):
            rows.append(("Biaya tanpa BESS", "Tidak dihitung"))
        else:
            rows.append(("Biaya tanpa BESS", money(res.cost_nobess)))
        rows.append(("Nilai BESS", opf_period_value_text(res)))
        if res.value_voll and res.unserved_avoided_mwh is not None:
            rows.append(("Energi tak terlayani yang dihindari BESS", f"{fm(res.unserved_avoided_mwh, 1)} MWh"))
    rows += [("Pembangkitan", f"{fm(res.gen_mwh, 1)} MWh"), ("Beban", f"{fm(res.load_mwh, 1)} MWh")]
    if res.mode == "ac":
        rows.append(("Rugi", f"{fm(res.loss_mwh, 1)} MWh"))
    if _has_bess(res):
        e = sum(b.e_mwh for b in res.bess)
        rows += [("BESS diisi", f"{fm(res.charge_mwh, 1)} MWh"), ("BESS dibuang", f"{fm(res.discharge_mwh, 1)} MWh"),
                 ("Siklus setara", fm(res.discharge_mwh / e, 2) if e > 0 else "–")]
    rows += [("Jam laju mengikat", f"{fm(res.ramp_hours)} jam"), ("Jam tidak layak", f"{fm(res.infeasible_hours)} jam")]
    if res.unserved_mwh > 1e-6:
        rows.append(("Beban tak terlayani", f"{fm(res.unserved_mwh, 1)} MWh"))
    if res.spill_mwh > 1e-6:
        rows.append(("Kelebihan dibuang", f"{fm(res.spill_mwh, 1)} MWh"))
    return rows


def opf_period_tables(res) -> dict:
    """Data tabel hasil periode untuk ekspor (semua jam): {"Jam", "Pembangkit", "BESS"} -> (kolom, baris); kolom =
    [(judul, desimal atau None untuk teks)], baris = tuple nilai (str, float, int, atau None). Seperti `opf_tables`,
    hasil tanpa dispatch (gagal atau terhenti sebelum LP, tanpa data per jam) memberi tabel tanpa baris."""
    cur = res.currency
    solved = res.status in OPF_SOLVED and len(res.hour_cost) >= res.hours
    r = lambda v, nd: None if v is None or not math.isfinite(float(v)) else round(float(v), nd) + 0.0  # noqa: E731
    hour_cols = [("Jam", None), (f"Biaya ({cur})", 2), (f"Biaya tanpa BESS ({cur})", 2), ("Pembangkitan (MW)", 3),
                 ("Beban (MW)", 3), ("P BESS (MW)", 3), (f"LMP min ({cur}/MWh)", 3),
                 (f"LMP rata-rata ({cur}/MWh)", 3), (f"LMP maks ({cur}/MWh)", 3), ("Status", None)]
    nob = res.hour_cost_nobess
    hours = []
    for t in range(res.hours if solved else 0):
        hours.append((hour_label(res.year, res.start + t), r(res.hour_cost[t], 2),
                      None if nob is None else r(nob[t], 2), r(res.hour_gen[t], 3), r(res.hour_load[t], 3),
                      r(res.hour_bess[t], 3), r(res.lmp_min[t], 3), r(res.lmp_avg[t], 3), r(res.lmp_max[t], 3),
                      OPF_HOUR_STATUS_TEXT.get(str(res.hour_status[t]), str(res.hour_status[t]))))
    gen_cols = [("Kode", None), ("Bus", None), ("Jenis", None), ("Energi (MWh)", 3), (f"Biaya ({cur})", 2),
                ("Faktor kapasitas (%)", 1), ("Jam di P min", 0), ("Jam di P maks", 0), ("Jam laju mengikat", 0),
                ("Laju tipikal", None)]
    gens = [(g.id, code(g.bus), g.tp, r(g.mwh, 3), r(g.cost, 2), r(g.cf * 100.0, 1), g.h_pmin, g.h_pmax, g.h_ramp,
             "Ya" if g.typical_ramp else "") for g in (res.gens if solved else ())]
    bess_cols = [("Kode", None), ("Bus", None), ("E (MWh)", 2), ("Diisi (MWh)", 3), ("Dibuang (MWh)", 3),
                 ("Siklus setara", 3), ("SOC min", 3), ("SOC maks", 3), (f"LMP rata-rata isi ({cur}/MWh)", 3),
                 (f"LMP rata-rata buang ({cur}/MWh)", 3), (f"Biaya keausan ({cur})", 2)]
    bess = [(b.id, code(b.bus), r(b.e_mwh, 2), r(b.charge_mwh, 3), r(b.discharge_mwh, 3), r(b.cycles, 3),
             r(b.soc_lo, 3), r(b.soc_hi, 3), r(b.lmp_charge, 3), r(b.lmp_discharge, 3), r(b.wear_cost, 2))
            for b in (res.bess if solved else ())]
    return {"Jam": (hour_cols, hours), "Pembangkit": (gen_cols, gens), "BESS": (bess_cols, bess)}


def opf_period_page_tables(res, hour_cap: int) -> dict:
    """Tabel halaman yang sempit (panel 380 px): "ringkasan", "jam" (paling banyak `hour_cap` jam pertama; catatan
    menyebut sisanya ada di ekspor), "pembangkit", dan "bess". Rincian lain ada di petunjuk baris."""
    cur = res.currency
    summary = Table((Column("Butir", 0, "left"), Column("Nilai", 170)),
                    tuple(TableRow((Cell(k), Cell(v)), "ok", "", "", f"{k}: {v}") for k, v in opf_period_summary(res)))
    n = min(res.hours, hour_cap, len(res.hour_cost)) if res.status in OPF_SOLVED else 0
    nob = res.hour_cost_nobess
    hrows = []
    for t in range(n):
        st = str(res.hour_status[t])
        tone = OPF_HOUR_TONE.get(st, "ok")
        when = hour_label(res.year, res.start + t)
        tip = [when, f"Biaya {fm(res.hour_cost[t], 0)} {cur}"
               + ("" if nob is None else f", tanpa BESS {fm(nob[t], 0)} {cur}"),
               f"Pembangkitan {fm(res.hour_gen[t], 1)} MW, beban {fm(res.hour_load[t], 1)} MW",
               f"LMP min {fm(res.lmp_min[t], 1)}, rata-rata {fm(res.lmp_avg[t], 1)}, maks {fm(res.lmp_max[t], 1)} "
               f"{cur}/MWh", f"Status {OPF_HOUR_STATUS_TEXT.get(st, st).lower()}"]
        cells = (Cell(when), Cell(fm(res.hour_cost[t], 0)), Cell(fm(res.hour_bess[t], 1)),
                 Cell(fm(res.lmp_avg[t], 1)))
        hrows.append(TableRow(cells, tone, "", "", "\n".join(tip)))
    note = (f"Menampilkan {fm(n)} jam pertama dari {fm(res.hours)} jam; semua jam ada di ekspor."
            if n and res.hours > n else "")
    hours = Table((Column("Jam", 0, "left"), Column("Biaya", 74, unit=cur), Column("P BESS", 58, unit="MW"),
                   Column("LMP rata", 66, unit=f"{cur}/MWh")), tuple(hrows), note, pad=12, gap=4)
    grows = []
    for g in res.gens:
        tip = [g.id, f"Energi {fm(g.mwh, 1)} MWh, biaya {fm(g.cost, 0)} {cur}",
               f"Faktor kapasitas {fm(g.cf * 100, 1)} %",
               f"Menempel P min {fm(g.h_pmin)} jam, P maks {fm(g.h_pmax)} jam",
               f"Laju mengikat {fm(g.h_ramp)} jam" + (" (laju tipikal)" if g.typical_ramp else "")]
        cells = (Cell(g.id), Cell(fm(g.mwh, 0)), Cell(fm(g.cf * 100, 0)), Cell(fm(g.h_ramp)))
        grows.append(TableRow(cells, "ok", "gen", g.id, "\n".join(tip)))
    gens = Table((Column("Pembangkit", 0, "left"), Column("Energi", 70, unit="MWh"), Column("FK", 40, unit="%"),
                  Column("Laju", 52, unit="jam")), tuple(grows),
                 "FK = faktor kapasitas. Laju = jam batas laju naik/turun mengikat.")
    brows = []
    for b in res.bess:
        tip = [b.id, f"E {fm(b.e_mwh, 1)} MWh", f"Diisi {fm(b.charge_mwh, 1)} MWh, dibuang {fm(b.discharge_mwh, 1)} MWh",
               f"SOC {fm(b.soc_lo, 2)}–{fm(b.soc_hi, 2)}",
               f"LMP rata-rata isi {fm(b.lmp_charge, 1)}, buang {fm(b.lmp_discharge, 1)} {cur}/MWh",
               f"Biaya keausan {fm(b.wear_cost, 0)} {cur}"]
        cells = (Cell(b.id), Cell(fm(b.charge_mwh, 0)), Cell(fm(b.discharge_mwh, 0)), Cell(fm(b.cycles, 2)))
        brows.append(TableRow(cells, "ok", "gen", b.id, "\n".join(tip)))
    bess = Table((Column("BESS", 0, "left"), Column("Diisi", 58, unit="MWh"), Column("Dibuang", 64, unit="MWh"),
                  Column("Siklus", 50)), tuple(brows))
    return {"ringkasan": summary, "jam": hours, "pembangkit": gens, "bess": bess}


def opf_period_cards(res) -> list:
    """Kartu hasil periode: biaya periode, nilai BESS (bila ada BESS), dan status."""
    ok = STATUS_WORD["ok"]
    out = [("Biaya periode", fm(res.cost, 0), res.currency, "ok", ok, f"{fm(res.hours)} jam, tanpa VOLL")]
    if _has_bess(res):
        if res.value is not None:
            hint = "termasuk VOLL" if res.value_voll else "biaya tanpa BESS − dengan BESS"
            out.append(("Nilai BESS", fm(res.value, 0), res.currency, "ok", ok, hint))
        else:
            out.append(("Nilai BESS", "–", "", "ok", ok,
                        "pembanding dimatikan" if not _compare_on(res) else "tidak dapat dihitung"))
    tone = {"optimal": "ok", "check": "caution"}.get(res.status, "alarm")
    hint = "semua jam optimal" if res.status == "optimal" else "lihat temuan"
    out.append(("Status", OPF_STATUS_WORD.get(res.status, res.status), "", tone, STATUS_WORD[tone], hint))
    return out


def opf_period_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return opf_banner(res, True)
    if res.status == "failed":
        return ("alarm", "OPF periode tidak dapat dipecahkan. Lihat temuan di bawah.")
    if res.status == "check":
        return ("caution", "Ada jam tidak layak atau pemeriksaan ulang yang gagal. Lihat temuan di bawah.")
    return None


def opf_period_basis_rows(res) -> list:
    return [
        ("Mesin hitung", "LP DC per pulau (HiGHS)" + (", lalu AC-OPF per jam" if res.mode == "ac" else ""), False),
        ("Mode", dict(OPF_MODES)[res.mode], False),
        ("Periode", res.label, False),
        ("Varian", str(res.year), False),
        ("Waktu hitung", f"{fm(res.elapsed_s, 1)} s", False),
        ("Sidik model", res.model_hash[:12], True),
    ]


# ================================================================== VVO
VVO_OBJECTIVES = (("loss", "Rugi minimum"), ("flat", "Tegangan rata"))
VVO_SCOPES = (("hour", "Satu jam"), ("period", "Periode"))
VVO_CONDITIONS = OPF_CONDITIONS[:2]  # VVO periode memakai chip Lingkup
VVO_STATUS_WORD = {"ok": "Selesai", "check": "Pelanggaran tersisa", "failed": "Tidak dapat dihitung"}
VVO_SOLVED = ("ok", "check")  # status yang punya keadaan "sesudah" untuk ditampilkan
# kelompok tuas (field VvoOptions) -> teks kotak centang
VVO_LEVER_GROUPS = (("taps", "Tap OLTC"), ("caps", "Kapasitor/reaktor"), ("gen_v", "Tegangan pembangkit"),
                    ("grid_v", "Tegangan jaringan luar"), ("inv_q", "Q PLTS/PLTB"))
VVO_KIND_TEXT = {"tap": "Tap OLTC", "cap": "Kapasitor", "vset": "Tegangan setelan", "q": "Q inverter"}
VVO_KIND_SHORT = {"tap": "Tap", "cap": "Tingkat", "vset": "V pu", "q": "Q Mvar"}  # kolom tabel yang sempit
VVO_KIND_UNIT = {"tap": "posisi", "cap": "tingkat", "vset": "pu", "q": "Mvar"}
VVO_KIND_ND = {"tap": 0, "cap": 0, "vset": 3, "q": 2}
VVO_ELEMENT = {"tap": "trafo", "cap": "cap", "vset": "bus", "q": "gen"}  # jenis elemen yang dipilih saat diklik
VVO_TOP = 5  # baris tabel tegangan: bus terendah dan tertinggi sesudah VVO
VVO_MARK = "\u25c6"  # tanda label bus yang tuasnya berubah


def vvo_limits(res) -> Limits:
    """Batas penilaian tegangan/pembebanan hasil VVO: `pf.limits` hasil, dengan batas waspada tegangan dan batas
    pembebanan studi (opsi halaman) bila diisi."""
    opt = res.options or {}
    lim = Limits(**(opt.get("pf") or {}).get("limits", {}))
    changes = {k: float(opt[o]) for k, o in (("v_caution_low", "v_min"), ("v_caution_high", "v_max"),
                                              ("load_alarm", "thermal")) if opt.get(o) is not None}
    return Limits(**{**lim.__dict__, **changes})


def vvo_lever_changed(lv) -> bool:
    """Posisi tuas berubah pada ketelitian tampilannya (tap/tingkat bulat, V 3 desimal, Q 2 desimal)."""
    return fm(lv.before, VVO_KIND_ND[lv.kind]) != fm(lv.after, VVO_KIND_ND[lv.kind])


def _vvo_move(lv) -> str:
    nd = VVO_KIND_ND[lv.kind]
    return f"{fm(lv.before, nd)} → {fm(lv.after, nd)}"


def vvo_lever_text(lv) -> str:
    """Perubahan satu tuas, mis. "tap 0 → 2", "tingkat 1 → 3", "V setelan 1,010 → 1,035 pu", "Q 0,00 → 0,42 Mvar"."""
    move = _vvo_move(lv)
    return {"tap": f"tap {move}", "cap": f"tingkat {move}", "vset": f"V setelan {move} pu",
            "q": f"Q {move} Mvar"}[lv.kind]


def _vvo_limits_text(res) -> tuple:
    lim = vvo_limits(res)
    th = lim.load_alarm
    return (f"{fm(lim.v_caution_low, 3)}–{fm(lim.v_caution_high, 3)} pu",
            f"{fm(th, 0)} %" if math.isfinite(th) else "tanpa batas")


def _vvo_groups_text(res) -> str:
    opt = res.options or {}
    on = [name for key, name in VVO_LEVER_GROUPS if opt.get(key)]
    return ", ".join(on) if on else "tidak ada"


def vvo_lever_table(res) -> Table:
    """Satu baris per tuas (sebelum → sesudah), tuas yang berubah lebih dulu."""
    cols = (Column("Tuas", 0, "left"), Column("Jenis", 60, "left"), Column("Sebelum", 62), Column("Sesudah", 62))
    rows = []
    for lv in sorted(res.levers, key=lambda x: not vvo_lever_changed(x)):
        nd, unit = VVO_KIND_ND[lv.kind], VVO_KIND_UNIT[lv.kind]
        tip = [f"{lv.name or lv.ident}", f"{VVO_KIND_TEXT[lv.kind]}: {_vvo_move(lv)} {unit}",
               f"Batas {fm(lv.lo, nd)}–{fm(lv.hi, nd)} {unit}"]
        if lv.kind == "q" and lv.p_mw is not None:
            tip.append(f"P jam itu {fm(lv.p_mw, 2)} MW")
        if lv.gens and lv.kind == "vset":
            tip.append("Pembangkit: " + ", ".join(lv.gens))
        cells = (Cell(lv.name or lv.ident), Cell(VVO_KIND_SHORT[lv.kind]), Cell(fm(lv.before, nd)),
                 Cell(fm(lv.after, nd)))
        rows.append(TableRow(cells, "ok", VVO_ELEMENT[lv.kind], lv.ident, "\n".join(tip)))
    note = "Tuas yang berubah lebih dulu. Tap dan tingkat kapasitor bulat; V setelan dalam pu; Q dalam Mvar."
    return Table(cols, tuple(rows), note)


def vvo_voltage_table(res) -> Table:
    """Bus dengan tegangan sesudah terendah dan tertinggi (paling banyak `VVO_TOP` masing-masing), urut naik."""
    cols = (Column("Bus", 0, "left"), Column("Sebelum", 72, unit="pu"), Column("Sesudah", 72, unit="pu"))
    lim = vvo_limits(res)
    order = sorted(res.buses, key=lambda b: b.v_after)
    picked = order if len(order) <= 2 * VVO_TOP else order[:VVO_TOP] + order[-VVO_TOP:]
    rows = []
    for b in picked:
        sb, sa = status_voltage(b.v_before, lim), status_voltage(b.v_after, lim)
        tip = f"{code(b.id)} {b.name}\nTegangan {fm(b.v_before, 3)} → {fm(b.v_after, 3)} pu"
        rows.append(TableRow((Cell(code(b.id)), Cell(fm(b.v_before, 3), sb), Cell(fm(b.v_after, 3), sa)), sa, "bus",
                             b.id, tip))
    note = f"{fm(VVO_TOP)} bus dengan tegangan sesudah terendah dan {fm(VVO_TOP)} tertinggi, urut naik."
    return Table(cols, tuple(rows), note if len(order) > 2 * VVO_TOP else "")


def vvo_period_table(res) -> Table:
    """Ringkasan periode: rugi MWh, jam melanggar, dan operasi tap/kapasitor tanpa dan dengan VVO (baris tanpa
    elemen)."""
    per = res.period
    cols = (Column("Besaran", 0, "left"), Column("Tanpa VVO", 84), Column("Dengan VVO", 84))
    viol = "caution" if per.viol_h_vvo else "ok"
    rows = (
        TableRow((Cell("Rugi (MWh)"), Cell(fm(res.loss_before, 2)), Cell(fm(res.loss_after, 2))), "ok", "", ""),
        TableRow((Cell("Jam melanggar"), Cell(fm(per.viol_h_base)), Cell(fm(per.viol_h_vvo), viol)), "ok", "", ""),
        TableRow((Cell("Operasi tap"), Cell(fm(per.tap_ops_base)), Cell(fm(per.tap_ops_vvo))), "ok", "", ""),
        TableRow((Cell("Operasi kapasitor"), Cell(fm(per.cap_ops_base)), Cell(fm(per.cap_ops_vvo))), "ok", "", ""),
    )
    return Table(cols, rows, "Rugi hanya jam yang konvergen. Operasi = jumlah |selisih posisi| antarjam.")


def vvo_ops_table(res) -> Table:
    """Satu baris per OLTC/kapasitor berkendali: operasi dengan VVO dan posisi yang paling sering dipakai."""
    cols = (Column("Perangkat", 0, "left"), Column("Operasi", 64), Column("Tersering", 76, unit="posisi"))
    rows = []
    items = sorted(res.period.lever_ops.items(), key=lambda kv: -kv[1][0])
    for key, (n, common) in items:
        kind, ident = key.split(":", 1)
        what = "Tap OLTC" if kind == "trafo" else "Kapasitor/reaktor"
        tip = f"{ident} ({what.lower()})\nOperasi dengan VVO {fm(n)}; posisi tersering {fm(common, 0)}"
        rows.append(TableRow((Cell(ident), Cell(fm(n)), Cell(fm(common, 0))), "ok", kind, ident, tip))
    return Table(cols, tuple(rows))


def vvo_tables(res) -> dict:
    """Tabel halaman: satu jam {"tuas", "tegangan"}; periode {"ringkasan_periode", "operasi"}. Hasil tanpa keadaan
    "sesudah" (gagal): tabel kosong."""
    if res.scope == "period":
        if res.period is None:
            return {"ringkasan_periode": Table((), ()), "operasi": Table((), ())}
        return {"ringkasan_periode": vvo_period_table(res), "operasi": vvo_ops_table(res)}
    return {"tuas": vvo_lever_table(res), "tegangan": vvo_voltage_table(res)}


def vvo_summary(res, title: str = "", variant_name: str = "") -> list:
    """Ringkasan hasil VVO sebagai (butir, isi): lembar Ringkasan ekspor Excel."""
    opt = res.options or {}
    obj = dict(VVO_OBJECTIVES).get(res.objective, res.objective)
    rows = [
        ("Proyek", title or "Model jaringan"),
        ("Varian", f"{variant_name} ({res.year})" if variant_name else str(res.year)),
        ("Tujuan", obj),
        ("Lingkup", dict(VVO_SCOPES).get(res.scope, res.scope)),
        ("Periode" if res.scope == "period" else "Kondisi", res.label),
        ("Status", VVO_STATUS_WORD.get(res.status, res.status)),
    ]
    solved = res.status in VVO_SOLVED
    d = res.loss_after - res.loss_before
    pct = f" ({fm(d / res.loss_before * 100, 2)} %)" if res.loss_before else ""
    if res.scope == "period" and res.period is not None:
        per = res.period
        rows += [
            ("Rugi tanpa VVO", f"{fm(res.loss_before, 3)} MWh"),
            ("Rugi dengan VVO", f"{fm(res.loss_after, 3)} MWh"),
            ("Selisih rugi", f"{fm(d, 3)} MWh{pct}"),
            ("Jam melanggar", f"{fm(per.viol_h_base)} → {fm(per.viol_h_vvo)} jam"),
            ("Operasi tap", f"{fm(per.tap_ops_base)} → {fm(per.tap_ops_vvo)}"),
            ("Operasi kapasitor", f"{fm(per.cap_ops_base)} → {fm(per.cap_ops_vvo)}"),
            ("Jam memakai keadaan biasa", f"{fm(per.fallback_hours)} jam"),
            ("Jam tidak konvergen", f"{fm(len(per.failed_hours))} jam"),
        ]
    elif solved:
        rows += [
            ("Rugi sebelum", f"{fm(res.loss_before, 3)} MW"),
            ("Rugi sesudah", f"{fm(res.loss_after, 3)} MW"),
            ("Selisih rugi", f"{fm(d, 3)} MW{pct}"),
        ]
        if res.objective == "flat":
            rows += [("Σ(V − 1)² sebelum", fm(res.obj_before, 5)), ("Σ(V − 1)² sesudah", fm(res.obj_after, 5))]
        rows += [
            ("Pelanggaran sebelum", f"{fm(res.viol_before, 4)} pu"),
            ("Pelanggaran sesudah", f"{fm(res.viol_after, 4)} pu"),
            ("Tuas", f"{fm(len(res.levers))} tuas, {fm(sum(map(vvo_lever_changed, res.levers)))} berubah"),
        ]
    volt, thermal = _vvo_limits_text(res)
    rows += [
        ("Kelompok tuas", _vvo_groups_text(res)),
        ("Faktor daya minimum inverter", fm(opt.get("pf_min", 0.9), 2)),
        ("Batas tegangan", volt),
        ("Batas pembebanan", thermal),
        ("Aliran daya", fm(res.n_pf)),
        ("Waktu hitung", f"{fm(res.elapsed_s, 1)} s"),
    ]
    return rows


def vvo_status_card(res) -> tuple:
    tone = {"ok": "ok", "check": "caution"}.get(res.status, "alarm")
    hint = next((i.det for i in res.issues if i.rule == "VVO03"), "") if res.status == "check" else \
        next((i.det for i in res.issues if i.sev == "alarm"), "")
    return ("Status", VVO_STATUS_WORD.get(res.status, res.status), "", tone, STATUS_WORD[tone],
            hint or ("Terverifikasi dengan aliran daya" if res.status == "ok" else ""))


def vvo_cards(res) -> list:
    """Kartu ringkasan: rugi, selisih, pelanggaran (pu pada satu jam, jam pada periode), dan status."""
    ok = STATUS_WORD["ok"]
    d = res.loss_after - res.loss_before
    pct = f" ({fm(d / res.loss_before * 100, 1)} %)" if res.loss_before else ""
    if res.scope == "period" and res.period is not None:
        per = res.period
        viol = "caution" if per.viol_h_vvo else "ok"
        return [
            ("Rugi", fm(res.loss_after, 2), "MWh", "ok", ok, f"tanpa VVO {fm(res.loss_before, 2)} MWh"),
            ("Selisih rugi", fm(d, 2), "MWh", "ok", ok, f"terhadap tanpa VVO{pct}"),
            ("Jam melanggar", fm(per.viol_h_vvo), "jam", viol, STATUS_WORD[viol], f"tanpa VVO {fm(per.viol_h_base)} jam"),
            ("Operasi tap", fm(per.tap_ops_vvo), "", "ok", ok,
             f"tanpa VVO {fm(per.tap_ops_base)}; kapasitor {fm(per.cap_ops_base)} → {fm(per.cap_ops_vvo)}"),
            vvo_status_card(res),
        ]
    viol = "caution" if res.viol_after > 0 else "ok"
    moved = sum(map(vvo_lever_changed, res.levers))
    return [
        ("Rugi", fm(res.loss_after, 3), "MW", "ok", ok, f"sebelum {fm(res.loss_before, 3)} MW"),
        ("Selisih rugi", fm(d, 3), "MW", "ok", ok, f"terhadap sebelum{pct}"),
        ("Pelanggaran", fm(res.viol_after, 3), "pu", viol, STATUS_WORD[viol], f"sebelum {fm(res.viol_before, 3)} pu"),
        ("Tuas berubah", fm(moved), "", "ok", ok, f"dari {fm(len(res.levers))} tuas"),
        vvo_status_card(res),
    ]


def vvo_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return ("caution", "Model, varian, atau pilihan studi berubah sejak hasil ini dihitung. Hitung ulang untuk "
                           "memperbarui.")
    if res.status == "failed":
        return ("alarm", "VVO tidak dapat dihitung. Lihat temuan di bawah.")
    if res.status == "check":
        return ("caution", "Pelanggaran tetap ada setelah VVO (VVO03); tuas yang ada tidak cukup untuk menghapusnya.")
    return None


def vvo_basis_rows(res) -> list:
    return [
        ("Mesin hitung", "Pencarian bertahap di atas aliran daya native", False),
        ("Tujuan", dict(VVO_OBJECTIVES).get(res.objective, res.objective), False),
        ("Periode" if res.scope == "period" else "Kondisi", res.label, False),
        ("Varian", str(res.year), False),
        ("Aliran daya", fm(res.n_pf), False),
        ("Waktu hitung", f"{fm(res.elapsed_s, 1)} s", False),
        ("Sidik model", res.model_hash[:12], True),
    ]


class VvoOverlay:
    """Label hasil VVO satu jam pada kanvas: tegangan bus sesudah VVO dengan kelas warna tegangan (`status_voltage`,
    batas `vvo_limits`). Bus yang punya tuas berubah (kapasitor, setelan tegangan, Q PLTS/PLTB) diberi tanda
    `VVO_MARK` dan perubahannya di tooltip; trafo yang tapnya berubah diberi label "tap a → b". Cabang lain tidak
    berlabel (VVO tidak menyimpan pembebanan per cabang). Hasil periode atau tanpa keadaan "sesudah" tidak berlabel."""

    def __init__(self, result, net):
        self.result = result
        self.lim = vvo_limits(result)
        hour = result.scope == "hour" and result.status in VVO_SOLVED
        self._buses = {b.id: b for b in result.buses} if hour else {}
        self._notes: dict = defaultdict(list)  # bus -> baris perubahan tuas
        self._branches: dict = {}  # (jenis, id) -> teks
        for lv in result.levers if hour else ():
            if not vvo_lever_changed(lv):
                continue
            text = vvo_lever_text(lv)
            if lv.kind == "tap":
                self._branches[("trafo", lv.ident)] = text
                continue
            if lv.kind == "vset":  # lv.ident = bus hitung; tanda di bus model pembangkitnya (kopel bus, M6)
                gens = [net.get("gen", g) for g in lv.gens]
                buses = list(dict.fromkeys(g.bus for g in gens if g is not None)) or [lv.ident]
            else:
                e = net.get("cap" if lv.kind == "cap" else "gen", lv.ident)
                if e is None:
                    continue
                buses = [e.bus]
            for bus in buses:
                self._notes[bus].append(f"{lv.name or lv.ident}: {text}")

    def legend(self) -> list:
        """[(nada, teks)] kelas warna tegangan sesudah VVO."""
        lim = self.lim
        return [("ok", f"{fm(lim.v_caution_low, 2)}–{fm(lim.v_caution_high, 2)} pu"),
                ("ca", "di luar batas waspada"), ("al", f"< {fm(lim.v_alarm_low, 2)} atau > {fm(lim.v_alarm_high, 2)} pu")]

    def bus_status(self, bus_id: str) -> Optional[str]:
        b = self._buses.get(bus_id)
        return None if b is None else status_voltage(b.v_after, self.lim)

    def branch_status(self, kind: str, ident: str) -> Optional[str]:
        return "ok" if (kind, ident) in self._branches else None

    def bus(self, bus_id: str) -> Optional[Tag]:
        b = self._buses.get(bus_id)
        if b is None:
            return None
        notes = self._notes.get(bus_id, [])
        text = f"{fm(b.v_after, 3)} pu"
        tip = [f"{code(bus_id)} {b.name}", f"Tegangan {fm(b.v_before, 3)} → {fm(b.v_after, 3)} pu"] + notes
        full = f"{text} {VVO_MARK}" if notes else text
        return Tag(full, full, self.bus_status(bus_id), "\n".join(tip))

    def branch(self, kind: str, ident: str) -> Optional[Tag]:
        text = self._branches.get((kind, ident))
        if text is None:
            return None
        return Tag(text, text, "ok", f"{ident}\nVVO: {text}")

    def site(self, bus_ids: list) -> Optional[Tag]:
        tags = [(bid, self.bus(bid)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None
        lim = self.lim

        def excess(bid: str) -> float:
            v = self._buses[bid].v_after
            return max(lim.v_caution_low - v, v - lim.v_caution_high)

        bid, t = max(tags, key=lambda x: (RANK[x[1].status], excess(x[0])))
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags))

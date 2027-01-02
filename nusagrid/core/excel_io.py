"""Impor dan ekspor model jaringan: Excel (.xlsx), CSV per tabel, dan GeoJSON.

Berkas Excel templat NUSAGRID memakai satu lembar per tabel (Bus, Saluran, Trafo, Pembangkit,
Beban, Shunt, serta Trafo 3 belitan dan Saklar bila model memilikinya) dan satu lembar Info.
Titik belok rute saluran ditulis pada lembar Rute (CSV: `<base>_Rute.csv`) hanya bila ada saluran berute.
Profil deret waktu milik model ditulis pada lembar Profil (profil harian: baris Hari = kerja, libur, dan opsional
bulan) dan Profil 8760 (satu kolom per profil jam-jaman; nama dan jenisnya dari baris Hari = 8760 pada lembar Profil);
CSV: `<base>_Profil.csv` dan `<base>_Profil8760.csv`. Keduanya, kolom Profil, dan baris "Profil beban bawaan" hanya
ditulis bila terisi.
Lembar data dibaca menurut judul kolom, bukan urutan, dan kolom yang tidak dikenal diabaikan
(mis. kolom Status yang hanya informasi).

CSV memakai pemisah titik koma dan angka format Indonesia (koma desimal, tanpa pemisah ribuan),
disimpan UTF-8 dengan BOM agar Excel di Windows membukanya dengan benar.

Pembacaan tidak pernah melempar galat untuk isi yang salah: setiap masalah dicatat sebagai
ImportIssue dengan lembar, baris, kolom, dan penjelasan, lalu baris yang tidak dapat dipakai dilewati.
"""
from __future__ import annotations

import csv
import datetime as _dt
import io
import json
import math
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .. import __version__
from ..fmt import code, fm, parse_num
from .constants import (
    BS_MODE_TEXT,
    BS_MODES,
    BUS_TYPES,
    CONDUCTORS,
    DISCLAIMER,
    GEN_ORDER,
    GEN_TYPES,
    KIND_NAME,
    KIND_ORDER,
    KVS,
    OPTIONAL_KINDS,
    Q_MODE_TEXT,
    Q_MODES,
    SITE,
    conductor,
)
from .geo import normalize_geo
from .layout import auto_layout
from .profiles import HOURS, PROFILE_KINDS, Profile
from .model import (
    ANSI_RATING_TEXT, ANSI_RATINGS, GEN_OPF_KEYS, GEN_SC_KEYS, GEN_T3_KEYS, NEUTRAL_KEYS, SC_MODE_TEXT, SC_MODES, Bus, Cap, Gen, Line, Load, Network, Switch, Trafo,
    Trafo3, cap_steps, gen_data_bad_keys, gen_data_error, num, pos, r_ok, zip_invalid,
)
from .route import line_points, site_coords
from .viewmodel import Ctx, STATUS_TEXT, status_of

FORMAT_ID = "NUSAGRID Network templat v1"


@dataclass(frozen=True)
class XCol:
    key: str
    header: str
    type: str  # str | int | float | bool ("ya" atau kosong; "tidak" hanya bila NO ada di enum)
    required: bool = False
    nd: int = 1  # desimal pada format sel Excel
    enum: Optional[tuple] = None  # pilihan untuk daftar isian Excel
    width: int = 14
    empty: Optional[bool] = None  # kolom bool: nilai untuk sel kosong


YES = "ya"  # isi sel kolom bool; kosong = tidak diisi
NO = "tidak"  # isi sel kolom bool yang kosongnya berarti ya (Tertutup pada Saklar)

# jenis saklar: teks pada lembar Saklar <-> kode model
SWITCH_ET = {"bb": "bus-bus", "bc": "bus-cabang"}

SHEET_NAME = {
    "bus": "Bus",
    "line": "Saluran",
    "trafo": "Trafo",
    "gen": "Pembangkit",
    "load": "Beban",
    "cap": "Shunt",
    "trafo3": "Trafo 3 belitan",
    "switch": "Saklar",
}

# nama lembar/berkas lama yang tetap dibaca (Kapasitor berganti nama menjadi Shunt)
SHEET_ALIASES = {"cap": ("Kapasitor",)}

_GEN_NAMES = tuple(GEN_TYPES[t]["n"] for t in GEN_ORDER)
_COND_NAMES = tuple(c.name for c in CONDUCTORS)

TABLE_COLS = {
    "bus": (
        XCol("id", "Kode", "str", True, width=10),
        XCol("nm", "Nama", "str", True, width=30),
        XCol("kv", "Tegangan (kV)", "float", True, 2, enum=tuple(str(v) for v in KVS), width=14),
        XCol("tp", "Tipe", "str", True, enum=BUS_TYPES, width=10),
        XCol("cod", "COD", "int", True, width=9),
        XCol("site", "GI (kunci peta)", "str", False, width=16),
        XCol("lat", "Lintang", "float", False, 4, width=11),
        XCol("lon", "Bujur", "float", False, 4, width=11),
        XCol("x", "Diagram X", "float", False, 0, width=11),
        XCol("y", "Diagram Y", "float", False, 0, width=11),
        XCol("w", "Diagram lebar", "float", False, 0, width=14),
        XCol("ib", "Kapasitas pemutus (kA)", "float", False, 1, width=14),
        XCol("ib_peak", "Rating puncak (kA)", "float", False, 1, width=14),
        XCol("t_open", "Waktu buka (s)", "float", False, 3, width=14),
        XCol("ansi_rating", "Rating ANSI", "str", False, enum=ANSI_RATINGS, width=13),
    ),
    "line": (
        XCol("id", "Kode", "str", True, width=10),
        XCol("a", "Dari", "str", True, width=10),
        XCol("b", "Ke", "str", True, width=10),
        XCol("kv", "Tegangan (kV)", "float", True, 2, enum=tuple(str(v) for v in KVS), width=14),
        XCol("len", "Panjang (km)", "float", False, 1, width=13),
        XCol("cond", "Konduktor", "str", False, enum=_COND_NAMES, width=16),
        XCol("r", "R (Ω/km)", "float", False, 3, width=11),
        XCol("x", "X (Ω/km)", "float", False, 3, width=11),
        XCol("rate", "Rating (MVA)", "float", False, 0, width=13),
        XCol("cod", "COD", "int", True, width=9),
        XCol("ckt", "Sirkuit", "int", False, width=9),
        XCol("ax", "Jangkar dari (x)", "float", False, 0, width=16),
        XCol("bx", "Jangkar ke (x)", "float", False, 0, width=15),
        XCol("c", "C (nF/km)", "float", False, 2, width=11),
        XCol("r0", "R0 (Ω/km)", "float", False, 3, width=11),
        XCol("x0", "X0 (Ω/km)", "float", False, 3, width=11),
        XCol("c0", "C0 (nF/km)", "float", False, 2, width=11),
        # "ya" = impedansi ekuivalen hasil impor (1 km berisi total ohm): R, X, panjang tidak dinilai per km
        XCol("eq", "Ekuivalen", "bool", False, enum=(YES,), width=11),
    ),
    "trafo": (
        XCol("id", "Kode", "str", True, width=10),
        XCol("nm", "Nama", "str", True, width=26),
        XCol("a", "Dari", "str", True, width=10),
        XCol("b", "Ke", "str", True, width=10),
        XCol("mva", "Kapasitas (MVA)", "float", False, 0, width=16),
        XCol("vk", "Vk (%)", "float", False, 1, width=9),
        XCol("cod", "COD", "int", True, width=9),
        XCol("ax", "Jangkar dari (x)", "float", False, 0, width=16),
        XCol("bx", "Jangkar ke (x)", "float", False, 0, width=15),
        XCol("vkr", "Vkr (%)", "float", False, 2, width=9),
        XCol("vg", "Vector group", "str", False, width=13),
        XCol("vk0", "Vk0 (%)", "float", False, 1, width=9),
        XCol("vkr0", "Vkr0 (%)", "float", False, 2, width=10),
        XCol("rn_hv", "Rn HV (ohm)", "float", False, 2, width=13),
        XCol("xn_hv", "Xn HV (ohm)", "float", False, 2, width=13),
        XCol("rn_lv", "Rn LV (ohm)", "float", False, 2, width=13),
        XCol("xn_lv", "Xn LV (ohm)", "float", False, 2, width=13),
        XCol("kv_hv", "Rating sisi tinggi (kV)", "float", False, 2, width=14),
        XCol("kv_lv", "Rating sisi rendah (kV)", "float", False, 2, width=14),
        XCol("pfe", "Pfe (kW)", "float", False, 1, width=10),
        XCol("i0", "i0 (%)", "float", False, 2, width=9),
        XCol("tap_side", "Sisi tap", "str", False, enum=("hv", "lv"), width=10),
        XCol("tap_pos", "Posisi tap", "float", False, 0, width=11),
        XCol("tap_neutral", "Tap netral", "float", False, 0, width=11),
        XCol("tap_min", "Tap min", "float", False, 0, width=9),
        XCol("tap_max", "Tap maks", "float", False, 0, width=9),
        XCol("tap_step", "Langkah tap (%)", "float", False, 2, width=14),
        XCol("shift", "Geser fasa (°)", "float", False, 1, width=13),
        XCol("oltc", "OLTC", "bool", False, enum=(YES,), width=8),
        XCol("ctrl_bus", "Bus kendali", "str", False, width=12),
        XCol("ctrl_vmin", "Pita bawah (pu)", "float", False, 3, width=14),
        XCol("ctrl_vmax", "Pita atas (pu)", "float", False, 3, width=14),
    ),
    "gen": (
        XCol("id", "Kode", "str", True, width=10),
        XCol("nm", "Nama", "str", True, width=26),
        XCol("tp", "Jenis", "str", True, enum=_GEN_NAMES, width=12),
        XCol("bus", "Bus", "str", True, width=10),
        XCol("mw", "Kapasitas (MW)", "float", False, 0, width=15),
        XCol("cod", "COD", "int", True, width=9),
        XCol("ret", "Pensiun", "int", False, width=10),
        XCol("sn", "Daya pengenal (MVA)", "float", False, 1, width=14),
        XCol("xdss", 'X"d (pu)', "float", False, 3, width=10),
        XCol("sk", 'Sk" jaringan luar (MVA)', "float", False, 0, width=16),
        XCol("p", "P terjadwal (MW)", "float", False, 1, width=15),
        XCol("vset", "Setpoint tegangan (pu)", "float", False, 3, width=16),
        XCol("qmin", "Q min (Mvar)", "float", False, 1, width=12),
        XCol("qmax", "Q maks (Mvar)", "float", False, 1, width=12),
        XCol("c0", "Biaya c0", "float", False, 2, width=11),
        XCol("c1", "Biaya c1", "float", False, 2, width=11),
        XCol("c2", "Biaya c2", "float", False, 4, width=11),
        XCol("pmin", "P min (MW)", "float", False, 1, width=12),
        XCol("ramp", "Laju naik/turun (%/menit)", "float", False, 2, width=22),
        XCol("slack_w", "Bobot slack", "float", False, 2, width=12),
        XCol("k_sc", "k arus hubung singkat", "float", False, 2, width=14),
        XCol("sc_mode", "Mode hubung singkat", "str", False, enum=SC_MODES, width=14),
        XCol("k_q", "k_q grid code", "float", False, 2, width=13),
        XCol("k2", "k2 urutan negatif", "float", False, 2, width=13),
        XCol("xr_g", "X/R mesin", "float", False, 1, width=11),
        XCol("prof", "Profil", "str", False, width=14),
        XCol("e_mwh", "Energi (MWh)", "float", False, 1, width=13),
        XCol("eff", "Efisiensi", "float", False, 2, width=11),
        XCol("soc_min", "SOC min", "float", False, 2, width=10),
        XCol("soc_max", "SOC maks", "float", False, 2, width=10),
        XCol("soc0", "SOC awal", "float", False, 2, width=10),
        XCol("bs_mode", "Strategi BESS", "str", False, enum=BS_MODES, width=14),
        XCol("ps_target", "Target puncak (MW)", "float", False, 1, width=17),
        XCol("ps_branch", "Cabang target", "str", False, width=14),
        XCol("vf_target", "Target lembah (MW)", "float", False, 1, width=17),
        XCol("q_mode", "Mode Q", "str", False, enum=Q_MODES, width=10),
        XCol("pf_g", "Faktor daya", "float", False, 2, width=12),
        XCol("qv_v1", "Q(V) V1", "float", False, 3, width=10),
        XCol("qv_v2", "Q(V) V2", "float", False, 3, width=10),
        XCol("qv_q", "Q(V) Qmaks", "float", False, 2, width=12),
    ),
    "load": (
        XCol("id", "Kode", "str", True, width=10),
        XCol("nm", "Nama", "str", True, width=26),
        XCol("bus", "Bus", "str", True, width=10),
        XCol("mw", "P basis 2026 (MW)", "float", False, 1, width=18),
        XCol("pf", "Faktor daya", "float", False, 2, width=13),
        XCol("pa", "Fasa A (%)", "float", False, 1, width=10),
        XCol("pb", "Fasa B (%)", "float", False, 1, width=10),
        XCol("pc", "Fasa C (%)", "float", False, 1, width=10),
        XCol("q", "Q (Mvar)", "float", False, 2, width=11),
        XCol("zp", "Impedansi konstan (%)", "float", False, 1, width=14),
        XCol("ip", "Arus konstan (%)", "float", False, 1, width=14),
        XCol("prof", "Profil", "str", False, width=14),
    ),
    "cap": (
        XCol("id", "Kode", "str", True, width=10),
        XCol("nm", "Nama", "str", True, width=26),
        XCol("bus", "Bus", "str", True, width=10),
        XCol("mvar", "Kapasitas (Mvar)", "float", False, 0, width=17),  # Mvar per tingkat
        XCol("cod", "COD", "int", True, width=9),
        XCol("steps", "Jumlah tingkat", "int", False, width=12),
        XCol("step", "Tingkat aktif", "int", False, width=12),
        XCol("ctrl", "Kendali", "bool", False, enum=(YES,), width=9),
        XCol("ctrl_vmin", "Pita bawah (pu)", "float", False, 3, width=14),
        XCol("ctrl_vmax", "Pita atas (pu)", "float", False, 3, width=14),
    ),
    # mengikuti gaya lembar Trafo: satu kolom per field Trafo3
    "trafo3": (
        XCol("id", "Kode", "str", True, width=10),
        XCol("nm", "Nama", "str", True, width=26),
        XCol("hv", "Bus HV", "str", True, width=10),
        XCol("mv", "Bus MV", "str", True, width=10),
        XCol("lv", "Bus LV", "str", True, width=10),
        XCol("mva_hv", "Kapasitas HV (MVA)", "float", False, 0, width=14),
        XCol("mva_mv", "Kapasitas MV (MVA)", "float", False, 0, width=14),
        XCol("mva_lv", "Kapasitas LV (MVA)", "float", False, 0, width=14),
        XCol("vk_hm", "Vk HV-MV (%)", "float", False, 1, width=11),
        XCol("vk_hl", "Vk HV-LV (%)", "float", False, 1, width=11),
        XCol("vk_ml", "Vk MV-LV (%)", "float", False, 1, width=11),
        XCol("cod", "COD", "int", True, width=9),
        XCol("vkr_hm", "Vkr HV-MV (%)", "float", False, 2, width=12),
        XCol("vkr_hl", "Vkr HV-LV (%)", "float", False, 2, width=12),
        XCol("vkr_ml", "Vkr MV-LV (%)", "float", False, 2, width=12),
        XCol("vg", "Vector group", "str", False, width=13),
        XCol("vk0_hm", "Vk0 HV-MV (%)", "float", False, 1, width=12),
        XCol("vk0_hl", "Vk0 HV-LV (%)", "float", False, 1, width=12),
        XCol("vk0_ml", "Vk0 MV-LV (%)", "float", False, 1, width=12),
        XCol("vkr0_hm", "Vkr0 HV-MV (%)", "float", False, 2, width=13),
        XCol("vkr0_hl", "Vkr0 HV-LV (%)", "float", False, 2, width=13),
        XCol("vkr0_ml", "Vkr0 MV-LV (%)", "float", False, 2, width=13),
        XCol("rn_hv", "Rn HV (ohm)", "float", False, 2, width=13),
        XCol("xn_hv", "Xn HV (ohm)", "float", False, 2, width=13),
        XCol("rn_mv", "Rn MV (ohm)", "float", False, 2, width=13),
        XCol("xn_mv", "Xn MV (ohm)", "float", False, 2, width=13),
        XCol("rn_lv", "Rn LV (ohm)", "float", False, 2, width=13),
        XCol("xn_lv", "Xn LV (ohm)", "float", False, 2, width=13),
        XCol("shift_mv", "Geser fasa MV (°)", "float", False, 1, width=13),
        XCol("shift_lv", "Geser fasa LV (°)", "float", False, 1, width=13),
        XCol("tap_pos", "Posisi tap", "float", False, 0, width=11),
        XCol("tap_neutral", "Tap netral", "float", False, 0, width=11),
        XCol("tap_min", "Tap min", "float", False, 0, width=9),
        XCol("tap_max", "Tap maks", "float", False, 0, width=9),
        XCol("tap_step", "Langkah tap (%)", "float", False, 2, width=14),
    ),
    # Ke: id bus (bus-bus) atau id saluran/trafo (bus-cabang). Tertutup kosong = tertutup.
    "switch": (
        XCol("id", "Kode", "str", True, width=10),
        XCol("nm", "Nama", "str", True, width=26),
        XCol("a", "Dari", "str", True, width=10),
        XCol("b", "Ke", "str", True, width=10),
        XCol("et", "Jenis", "str", True, enum=tuple(SWITCH_ET.values()), width=13),
        XCol("closed", "Tertutup", "bool", False, enum=(YES, NO), width=10, empty=True),
        XCol("cod", "COD", "int", True, width=9),
    ),
}

_KLASS = {"bus": Bus, "line": Line, "trafo": Trafo, "gen": Gen, "load": Load, "cap": Cap}
_NAVY = "12304A"


def _sheet_kinds(net: Optional[Network] = None) -> tuple:
    """Jenis tabel yang punya kolom templat, urut KIND_ORDER. Dengan `net`, jenis opsional (saklar, trafo tiga
    belitan) yang koleksinya kosong dilewati, supaya berkas model lama tetap sama."""
    return tuple(
        k for k in KIND_ORDER
        if k in TABLE_COLS and not (net is not None and k in OPTIONAL_KINDS and not net.collection(k))
    )


# ------------------------------------------------------------------ hasil impor
@dataclass
class ImportIssue:
    level: str  # error | warning | info
    table: str
    row: int
    col: str
    msg: str

    def text(self) -> str:
        # sumber non-Excel memberi nama tabel bertitik ("mpc.branch", "net.line"): bukan lembar
        word = "Tabel" if "." in self.table else "Lembar"
        where = f"{word} '{self.table}'" if self.table else "Berkas"
        if self.row:
            where += f" baris {self.row}"
        if self.col:
            where += f", kolom '{self.col}'"
        return f"{where}: {self.msg}"


@dataclass
class ImportResult:
    net: Network = field(default_factory=Network)
    issues: list = field(default_factory=list)
    found: list = field(default_factory=list)  # jenis tabel yang ditemukan
    missing: list = field(default_factory=list)
    title: str = ""
    placed: int = 0  # jumlah bus yang diberi tata letak otomatis

    @property
    def errors(self) -> list:
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list:
        return [i for i in self.issues if i.level == "warning"]

    @property
    def ok(self) -> bool:
        """Dapat dipakai: ada bus dan tidak ada tabel wajib yang hilang."""
        return bool(self.net.buses) and "bus" in self.found

    def summary(self) -> str:
        c = self.net.counts()
        text = (
            f"{c['bus']} bus, {c['line']} saluran, {c['trafo']} trafo, "
            f"{c['gen']} pembangkit, {c['load']} beban, {c['cap']} shunt"
        )
        for kind in OPTIONAL_KINDS:  # disebut hanya bila ada, supaya ringkasan model lama tetap sama
            n = len(self.net.collection(kind))
            if n:
                text += f", {n} {KIND_NAME[kind].lower()}"
        return text


def _norm(s) -> str:
    return " ".join(str(s).replace(" ", " ").split()).casefold()


# ------------------------------------------------------------------ penulisan nilai
def _cell_value(kind: str, col: XCol, e):
    v = getattr(e, col.key, None)
    if v is None:
        return None
    if col.key == "tp" and kind == "gen":
        return GEN_TYPES[v]["n"] if v in GEN_TYPES else v
    if col.key == "et" and kind == "switch":
        return SWITCH_ET.get(v, v)
    if col.type == "bool":
        return YES if v else (NO if col.enum and NO in col.enum else None)
    if col.key == "cond":
        c = conductor(v)
        return c.name if c else v
    if col.type == "int":
        return int(v)
    if col.type == "float":
        f = float(v)
        return int(f) if f.is_integer() and abs(f) < 1e15 else f
    return str(v)


def _plain(v: float):
    """Tegangan bulat disimpan sebagai int (150, bukan 150.0) agar sidik model sama dengan model lama."""
    return int(v) if float(v).is_integer() else float(v)


def _csv_num(v) -> str:
    if v is None:
        return ""
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return format(Decimal(repr(v)), "f").replace(".", ",")
    return str(v)


def _export_cols(net: Network, kind: str):
    """Kolom yang ditulis. Kolom hubung singkat pembangkit (kelimanya), kolom BESS dan mode Q (seluruhnya), kolom
    biaya, P min, dan laju (seluruhnya), dan kolom Profil hanya ditulis bila ada yang terisi, supaya berkas model
    tanpa data itu sama dengan versi sebelumnya."""
    cols = TABLE_COLS[kind]
    if kind == "gen" and all(getattr(g, k) is None for g in net.gens for k in GEN_SC_KEYS):
        cols = tuple(c for c in cols if c.key not in GEN_SC_KEYS)
    if kind == "gen" and all(getattr(g, k) is None for g in net.gens for k in GEN_T3_KEYS):
        cols = tuple(c for c in cols if c.key not in GEN_T3_KEYS)
    if kind == "gen" and all(getattr(g, k) is None for g in net.gens for k in GEN_OPF_KEYS):
        cols = tuple(c for c in cols if c.key not in GEN_OPF_KEYS)
    if kind in ("gen", "load") and all(e.prof is None for e in net.collection(kind)):
        cols = tuple(c for c in cols if c.key != "prof")
    return cols


# ------------------------------------------------------------------ baris profil
def _profile_rows(net: Network) -> list:
    """Baris lembar Profil (PROFILE_HEADER). Profil jam-jaman hanya berisi satu baris pengenal (Hari = 8760);
    nilainya pada lembar Profil 8760."""
    out = []
    for p in (net.profiles or {}).values():
        head = [p.id, p.nm, "BESS" if p.kind == "bess" else p.kind]
        if p.day is None:
            out.append(head + [HOURLY_DAY] + [None] * 24)
            continue
        out += [head + [hari, *values] for hari, values in zip(DAY_ROWS, p.day)]
        if p.month is not None:
            out.append(head + [MONTH_ROW, *p.month] + [None] * 12)
    return out


def _hourly_rows(net: Network) -> list:
    """Judul dan 8.760 baris lembar Profil 8760; kosong bila tidak ada profil jam-jaman."""
    hourly = [p for p in (net.profiles or {}).values() if p.hours is not None]
    if not hourly:
        return []
    return [[JAM, *(p.id for p in hourly)]] + [[h, *(p.hours[h] for p in hourly)] for h in range(HOURS)]


# ------------------------------------------------------------------ ekspor Excel
def export_workbook(net: Network, path: str, year: int, title: str = "Model jaringan", variant_name: str = "") -> None:
    wb = Workbook()
    info = wb.active
    info.title = "Info"
    _write_info(info, net, year, title, variant_name)
    ctx = Ctx(net, year)
    thin = Side(style="thin", color="D5DEE5")
    for kind in _sheet_kinds(net):
        ws = wb.create_sheet(SHEET_NAME[kind])
        cols = _export_cols(net, kind)
        headers = [c.header for c in cols] + [f"Status ({year})"]
        ws.append(headers)
        for i, h in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=i)
            computed = i == len(headers)
            cell.font = Font(bold=True, color="FFFFFF" if not computed else "243746")
            cell.fill = PatternFill("solid", fgColor=_NAVY if not computed else "E8EEF2")
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            width = cols[i - 1].width if not computed else 16
            ws.column_dimensions[get_column_letter(i)].width = width
        ws.row_dimensions[1].height = 30
        for e in net.collection(kind):
            row = [_cell_value(kind, c, e) for c in cols]
            row.append(STATUS_TEXT[status_of(kind, e, ctx)])
            ws.append(row)
        for r in range(2, ws.max_row + 1):
            for i, c in enumerate(cols, start=1):
                cell = ws.cell(row=r, column=i)
                if c.type == "float":
                    cell.number_format = "0" if c.nd == 0 else "0." + "0" * c.nd
                elif c.type == "int":
                    cell.number_format = "0"
                cell.border = Border(bottom=thin)
            last = ws.cell(row=r, column=len(headers))
            last.font = Font(color="566774")
            last.border = Border(bottom=thin)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(ws.max_row, 1)}"
        for i, c in enumerate(cols, start=1):
            if c.enum:
                dv = DataValidation(type="list", formula1='"' + ",".join(c.enum) + '"', allow_blank=not c.required)
                dv.error = f"Pilih salah satu: {', '.join(c.enum)}"
                dv.errorTitle = "Nilai tidak dikenal"
                ws.add_data_validation(dv)
                dv.add(f"{get_column_letter(i)}2:{get_column_letter(i)}1048576")
    route_rows = _route_rows(net)
    if route_rows:
        ws = wb.create_sheet(ROUTE_SHEET)
        ws.append(ROUTE_HEADER)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=_NAVY)
        for col, w in zip("ABCD", (16, 10, 14, 14)):
            ws.column_dimensions[col].width = w
        for row in route_rows:
            ws.append(row)
        ws.freeze_panes = "A2"
    if net.ignored:
        ws = wb.create_sheet("Pengecualian")
        ws.append(["Kunci"])
        ws["A1"].font = Font(bold=True, color="FFFFFF")
        ws["A1"].fill = PatternFill("solid", fgColor=_NAVY)
        ws.column_dimensions["A"].width = 60
        for k in net.ignored:
            ws.append([k])
    if net.growth is not None:
        ws = wb.create_sheet("Pertumbuhan")
        ws.append(["Tahun", "Faktor"])
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=_NAVY)
        ws.column_dimensions["A"].width = 10
        ws.column_dimensions["B"].width = 12
        for y, f in sorted(net.growth.items()):
            ws.append([int(y), float(f)])
    for name, rows in ((PROFILE_SHEET, _profile_rows(net)), (HOURLY_SHEET, _hourly_rows(net))):
        if not rows:
            continue
        ws = wb.create_sheet(name)
        if name == PROFILE_SHEET:
            rows = [PROFILE_HEADER, *rows]
        for row in rows:
            ws.append(row)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=_NAVY)
        ws.column_dimensions["A"].width = 14
        ws.column_dimensions["B"].width = 26 if name == PROFILE_SHEET else 14
        ws.freeze_panes = "A2"
    tmp = path + ".tmp"
    wb.save(tmp)
    os.replace(tmp, path)


def _route_rows(net: Network) -> list:
    """Baris lembar Rute: [ID saluran, urutan 1..n, lintang, bujur] per titik belok."""
    return [[l.id, i, p[0], p[1]] for l in net.lines if l.route for i, p in enumerate(l.route, start=1)]


def _write_info(ws, net: Network, year: int, title: str, variant_name: str) -> None:
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 92
    ws["A1"] = "NUSAGRID"
    ws["A1"].font = Font(bold=True, size=20, color=_NAVY)
    ws["A2"] = FORMAT_ID
    ws["A2"].font = Font(color="566774")
    rows = [
        ("Proyek", title),
        ("Varian aktif", f"{variant_name} ({year})" if variant_name else str(year)),
        ("Diekspor", _dt.datetime.now().strftime("%d-%m-%Y %H:%M")),
        ("Aplikasi", f"NUSAGRID {__version__} (fondasi)"),
        ("Isi", ", ".join(f"{SHEET_NAME[k]} {len(net.collection(k))}" for k in _sheet_kinds(net))),
        ("Frekuensi (Hz)", net.f_hz),
    ]
    if net.load_prof is not None:
        rows.append((LOAD_PROF_LABEL, net.load_prof))
    if net.currency != "USD":
        rows.append((CURRENCY_LABEL, net.currency))
    for i, (a, b) in enumerate(rows, start=4):
        ws.cell(row=i, column=1, value=a).font = Font(bold=True, color="243746")
        ws.cell(row=i, column=2, value=b)
    notes = [
        "Satu lembar per tabel. Judul kolom dipakai saat impor, jadi jangan diubah atau dihapus.",
        f"Kolom 'Status ({year})' hanya informasi dan diabaikan saat impor.",
        "Kolom Diagram X, Y, dan lebar menyimpan tata letak diagram satu garis; boleh dikosongkan, tata letak awal dibuat otomatis.",
        "Faktor daya dan beban pada lembar Beban adalah nilai basis 2026; varian tahun lain dikalikan faktor pertumbuhan.",
        DISCLAIMER,
    ]
    for i, t in enumerate(notes, start=4 + len(rows)):
        c = ws.cell(row=i, column=1, value=t)
        c.alignment = Alignment(wrap_text=False)
        c.font = Font(color="566774")


# ------------------------------------------------------------------ ekspor CSV
def csv_filename(base: str, kind: str) -> str:
    return f"{base}_{SHEET_NAME[kind]}.csv"


ROUTE_SHEET = "Rute"
ROUTE_HEADER = ["ID saluran", "Urutan", "Lintang", "Bujur"]
CSV_MODEL_SUFFIX = "Model"
CSV_MODEL_HEADER = ["Parameter", "Nilai"]
_GROWTH_LABEL = re.compile(r"^pertumbuhan\s+(\d{4})$")
LOAD_PROF_LABEL = "Profil beban bawaan"
CURRENCY_LABEL = "Mata uang"
PROFILE_SHEET = "Profil"
HOURLY_SHEET = "Profil 8760"
HOURLY_CSV_SUFFIX = "Profil8760"
PROFILE_HEADER = ["ID", "Nama", "Jenis", "Hari"] + [f"H{h:02d}" for h in range(24)]
DAY_ROWS = ("kerja", "libur")  # urutan sama dengan Profile.day
MONTH_ROW = "bulan"  # 12 faktor bulanan pada H00 sampai H11
HOURLY_DAY = "8760"
JAM = "Jam"
MAX_HOUR_ISSUES = 10  # peringatan per baris untuk jam tidak sah pada lembar Profil 8760


def export_csv(net: Network, folder: str, base: str = "NUSAGRID") -> list:
    """Tulis satu CSV per tabel ke folder, ditambah `<base>_Model.csv` (frekuensi dan tabel pertumbuhan beban)
    bila model memakai nilai selain bawaan. Mengembalikan daftar jalur berkas."""
    os.makedirs(folder, exist_ok=True)
    out = []
    for kind in _sheet_kinds(net):
        path = os.path.join(folder, csv_filename(base, kind))
        cols = _export_cols(net, kind)
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
            w.writerow([c.header for c in cols])
            for e in net.collection(kind):
                w.writerow([_csv_num(_cell_value(kind, c, e)) if c.type != "str" else (_cell_value(kind, c, e) or "") for c in cols])
        out.append(path)
    route_rows = _route_rows(net)
    if route_rows:
        path = os.path.join(folder, f"{base}_{ROUTE_SHEET}.csv")
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
            w.writerow(ROUTE_HEADER)
            w.writerows([[r[0], r[1], _csv_num(r[2]), _csv_num(r[3])] for r in route_rows])
        out.append(path)
    for suffix, table in ((PROFILE_SHEET, _profile_rows(net)), (HOURLY_CSV_SUFFIX, _hourly_rows(net))):
        if not table:
            continue
        if suffix == PROFILE_SHEET:
            table = [PROFILE_HEADER, *table]
        path = os.path.join(folder, f"{base}_{suffix}.csv")
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
            w.writerows([[_csv_num(v) for v in row] for row in table])
        out.append(path)
    rows = []
    if net.f_hz != 50.0:
        rows.append(["Frekuensi (Hz)", _csv_num(float(net.f_hz))])
    if net.growth is not None:
        rows += [[f"Pertumbuhan {int(y)}", _csv_num(float(f))] for y, f in sorted(net.growth.items())]
    if net.load_prof is not None:
        rows.append([LOAD_PROF_LABEL, net.load_prof])
    if net.currency != "USD":
        rows.append([CURRENCY_LABEL, net.currency])
    if rows:
        path = os.path.join(folder, f"{base}_{CSV_MODEL_SUFFIX}.csv")
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
            w.writerow(CSV_MODEL_HEADER)
            w.writerows(rows)
        out.append(path)
    return out


# ------------------------------------------------------------------ pembacaan
class _Reader:
    """Mengubah baris mentah (daftar nilai) menjadi elemen model sambil mencatat masalah."""

    def __init__(self, result: ImportResult):
        self.res = result

    def issue(self, level, table, row, col, msg):
        self.res.issues.append(ImportIssue(level, table, row, col, msg))

    def table(self, kind: str, rows: list) -> list:
        """rows: baris mentah; baris pertama adalah judul. Mengembalikan elemen yang lolos."""
        name = SHEET_NAME[kind]
        cols = TABLE_COLS[kind]
        if not rows:
            self.issue("error", name, 0, "", "lembar kosong.")
            return []
        head = {_norm(h): i for i, h in enumerate(rows[0]) if h is not None and str(h).strip() != ""}
        idx = {}
        missing = []
        for c in cols:
            i = head.get(_norm(c.header))
            if i is None:
                if c.required:
                    missing.append(c.header)
            else:
                idx[c.key] = i
        if missing:
            self.issue("error", name, 1, "", "kolom wajib tidak ditemukan: " + ", ".join(missing) + ". Lembar dilewati.")
            return []
        out = []
        for r, raw in enumerate(rows[1:], start=2):
            if all(v is None or (isinstance(v, str) and v.strip() == "") for v in raw):
                continue
            kw = {}
            bad = False
            for c in cols:
                i = idx.get(c.key)
                v = raw[i] if i is not None and i < len(raw) else None
                val, err = self._convert(v, c)
                if err:
                    if c.required:
                        self.issue("error", name, r, c.header, f"{err}. Baris dilewati.")
                        bad = True
                    else:
                        self.issue("warning", name, r, c.header, f"{err}. Dikosongkan.")
                        val = None
                elif val is None and c.required:
                    self.issue("error", name, r, c.header, "wajib diisi. Baris dilewati.")
                    bad = True
                kw[c.key] = val
            if bad:
                continue
            out.append((r, kw))
        return out

    @staticmethod
    def _convert(v, c: XCol):
        """(nilai, galat). Nilai None untuk sel kosong."""
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return None, None
        if isinstance(v, bool):
            return None, f"nilai '{v}' bukan {'teks' if c.type in ('str', 'bool') else 'angka'}"
        if c.type in ("str", "bool"):  # bool: teks mentah, dinilai di _build (unique)
            if isinstance(v, float) and v.is_integer():
                return str(int(v)), None
            return str(v).strip(), None
        if isinstance(v, (int, float)):
            n = float(v)
        else:
            try:
                n = parse_num(v)
            except ValueError:
                return None, f"nilai '{v}' bukan angka"
        if n is None:
            return None, None
        if c.type == "int":
            if not math.isfinite(n) or n != int(n):
                return None, f"nilai '{v}' harus bilangan bulat"
            return int(n), None
        return n, None


def _txt(v) -> str:
    """Angka untuk pesan impor: koma desimal, sampai 2 desimal tanpa nol di belakang."""
    s = fm(v, 2)
    return s.rstrip("0").rstrip(",") if "," in s else s


def _mode_code(text: Optional[str], texts: dict) -> Optional[str]:
    """Kode model untuk kode atau teks panel (huruf besar/kecil bebas); kosong -> None; nilai lain dikembalikan dalam
    huruf kecil untuk ditolak pemanggil."""
    v = (text or "").casefold() or None
    return {t.casefold(): k for k, t in texts.items()}.get(v, v)


def _check_gen_sc(rd: _Reader, r: int, kw: dict) -> None:
    """Data hubung singkat pembangkit yang tidak sah dikosongkan dengan peringatan (nilai tipikal dipakai)."""
    head = {c.key: c.header for c in TABLE_COLS["gen"]}

    def reject(key: str, why: str) -> None:
        rd.issue("warning", "Pembangkit", r, head[key], f"{why}. Dikosongkan.")
        kw[key] = None

    for key in ("k_sc", "xr_g"):
        v = kw.get(key)
        if v is not None and not pos(v):
            reject(key, f"nilai {_txt(v)} harus lebih besar dari nol")
    for key in ("k_q", "k2"):
        v = kw.get(key)
        if v is not None and not r_ok(v):
            reject(key, f"nilai {_txt(v)} negatif atau tidak sah")
    mode = _mode_code(kw.get("sc_mode"), SC_MODE_TEXT)
    if mode not in (None, *SC_MODES):
        reject("sc_mode", f"nilai '{kw['sc_mode']}' tidak dikenal (pilihan: {', '.join(SC_MODES)})")
    else:
        kw["sc_mode"] = mode


def _blank_gen_t3(rd: _Reader, r: int, g: Gen) -> None:
    """Data BESS atau mode Q yang tidak sah dikosongkan, satu peringatan per kolom; pembangkitnya tetap masuk."""
    head = {c.key: c.header for c in TABLE_COLS["gen"]}
    for _ in GEN_T3_KEYS:  # tiap putaran mengosongkan sedikitnya satu isian
        why = gen_data_error(g)
        if why is None:
            return
        for key in gen_data_bad_keys(g):
            rd.issue("warning", "Pembangkit", r, head[key], f"pembangkit {g.id}: {why} Dikosongkan.")
            setattr(g, key, None)


def _drop_negative(rd: _Reader, kind: str, r: int, kw: dict, keys: tuple) -> None:
    """Nilai negatif pada kolom `keys` (impedansi netral, data pemutus) ditolak: dikosongkan dengan peringatan."""
    for c in TABLE_COLS[kind]:
        v = kw.get(c.key)
        if c.key in keys and v is not None and not v >= 0:
            rd.issue("warning", SHEET_NAME[kind], r, c.header, f"nilai {_txt(v)} negatif atau tidak sah. Dikosongkan.")
            kw[c.key] = None


def _build(rd: _Reader, parsed: dict) -> None:
    """Susun Network dari baris yang sudah terbaca dan periksa rujukan antar tabel."""
    res = rd.res
    net = res.net

    def unique(kind, items):
        seen, out = set(), []
        for r, kw in items:
            for c in TABLE_COLS[kind]:
                # kolom bool: "ya" -> True, "tidak" -> False (bila NO ada di enum), kosong -> c.empty,
                # nilai lain -> peringatan dan dianggap kosong
                v = kw.get(c.key)
                if c.type != "bool":
                    continue
                no = bool(c.enum and NO in c.enum)
                if v is None:
                    kw[c.key] = c.empty
                elif _norm(v) == YES:
                    kw[c.key] = True
                elif no and _norm(v) == NO:
                    kw[c.key] = False
                else:
                    allowed = f"'{YES}', '{NO}', atau kosong" if no else f"'{YES}' atau kosong"
                    then = "Dikosongkan." if c.empty is None else f"Dianggap {c.header.lower()}."
                    rd.issue("warning", SHEET_NAME[kind], r, c.header, f"nilai '{v}' tidak dikenal (isi {allowed}). {then}")
                    kw[c.key] = c.empty
            ident = kw["id"]
            if ident in seen:
                rd.issue("error", SHEET_NAME[kind], r, "Kode", f"kode '{ident}' ganda. Baris dilewati.")
                continue
            seen.add(ident)
            out.append((r, kw))
        return out

    # bus
    no_coord = 0
    for r, kw in unique("bus", parsed.get("bus", [])):
        if not kw["kv"] > 0:
            rd.issue("error", "Bus", r, "Tegangan (kV)", f"{kw['kv']:g} kV tidak valid (harus lebih besar dari 0). Baris dilewati.")
            continue
        kw["kv"] = _plain(kw["kv"])
        tp = next((t for t in BUS_TYPES if t.casefold() == str(kw["tp"]).casefold()), None)
        if tp is None:
            rd.issue("warning", "Bus", r, "Tipe", f"nilai '{kw['tp']}' tidak dikenal, dipakai PQ.")
            tp = "PQ"
        kw["tp"] = tp
        # `ib` tidak disaring: model lama dengan nilai negatif tetap terbaca seperti sebelumnya (tidak dinilai)
        _drop_negative(rd, "bus", r, kw, ("ib_peak", "t_open"))
        # kode model ("sym", "total") atau teks panel ("Simetris", "Total"), huruf besar/kecil bebas
        rating = (kw.get("ansi_rating") or "").casefold() or None
        rating = {t.casefold(): k for k, t in ANSI_RATING_TEXT.items()}.get(rating, rating)
        if rating not in (None, *ANSI_RATINGS):
            rd.issue("warning", "Bus", r, "Rating ANSI", f"nilai '{kw['ansi_rating']}' tidak dikenal (pilihan: sym, total). Dikosongkan.")
            rating = None
        kw["ansi_rating"] = rating
        kw["site"] = kw.get("site") or kw["id"]
        if kw.get("lat") is None or kw.get("lon") is None:
            no_coord += 1
        for k in ("x", "y"):
            kw[k] = kw.get(k) or 0.0
        kw["w"] = kw.get("w") or 100.0
        net.buses.append(Bus(**kw))
    if no_coord:
        rd.issue("warning", "Bus", 0, "Lintang, Bujur", f"{no_coord} bus tanpa koordinat tidak tampil pada peta.")
    ids = {b.id for b in net.buses}

    def need_bus(kind, r, col, val) -> bool:
        if val not in ids:
            rd.issue("error", SHEET_NAME[kind], r, col, f"bus '{val}' tidak ada pada lembar Bus. Baris dilewati.")
            return False
        return True

    for r, kw in unique("line", parsed.get("line", [])):
        if not (need_bus("line", r, "Dari", kw["a"]) and need_bus("line", r, "Ke", kw["b"])):
            continue
        if not kw["kv"] > 0:
            rd.issue("error", "Saluran", r, "Tegangan (kV)", f"{kw['kv']:g} kV tidak valid (harus lebih besar dari 0). Baris dilewati.")
            continue
        kw["kv"] = _plain(kw["kv"])
        cname = kw.get("cond")
        if cname:
            c = next((c for c in CONDUCTORS if _norm(c.id) == _norm(cname) or _norm(c.name) == _norm(cname)), None)
            if c is None:
                rd.issue("warning", "Saluran", r, "Konduktor", f"konduktor '{cname}' tidak ada di pustaka. Dikosongkan.")
            kw["cond"] = c.id if c else None
        kw["ckt"] = kw.get("ckt") or 1
        net.lines.append(Line(**kw))
    for r, kw in unique("trafo", parsed.get("trafo", [])):
        if need_bus("trafo", r, "Dari", kw["a"]) and need_bus("trafo", r, "Ke", kw["b"]):
            side = (kw.get("tap_side") or "").casefold() or None
            if side not in (None, "hv", "lv"):
                rd.issue("warning", "Trafo", r, "Sisi tap", f"nilai '{kw['tap_side']}' tidak dikenal (pilihan: hv, lv). Dikosongkan.")
                side = None
            kw["tap_side"] = side
            _drop_negative(rd, "trafo", r, kw, NEUTRAL_KEYS)
            net.trafos.append(Trafo(**kw))
    for r, kw in unique("gen", parsed.get("gen", [])):
        if not need_bus("gen", r, "Bus", kw["bus"]):
            continue
        t = next(
            (k for k in GEN_ORDER if _norm(k) == _norm(kw["tp"]) or _norm(GEN_TYPES[k]["n"]) == _norm(kw["tp"])),
            None,
        )
        if t is None:
            rd.issue("error", "Pembangkit", r, "Jenis", f"jenis '{kw['tp']}' tidak dikenal (pilihan: {', '.join(_GEN_NAMES)}). Baris dilewati.")
            continue
        kw["tp"] = t
        _check_gen_sc(rd, r, kw)
        for key, texts in (("bs_mode", BS_MODE_TEXT), ("q_mode", Q_MODE_TEXT)):
            kw[key] = _mode_code(kw.get(key), texts)  # nilai tak dikenal dikosongkan di bawah
        g = Gen(**kw)
        _blank_gen_t3(rd, r, g)
        if g.slack_w is not None and g.slack_w < 0:
            rd.issue(
                "warning", "Pembangkit", r, "Bobot slack",
                f"bobot slack {_txt(g.slack_w)} negatif; pembangkit tidak ikut slack terdistribusi (bobot dianggap 0).",
            )
        net.gens.append(g)
    for r, kw in unique("load", parsed.get("load", [])):
        if need_bus("load", r, "Bus", kw["bus"]):
            d = Load(**kw)
            if zip_invalid(d):
                rd.issue(
                    "warning", "Beban", r, "Impedansi konstan (%), Arus konstan (%)",
                    f"persentase ZIP {_txt(num(d.zp))} % dan {_txt(num(d.ip))} % tidak berlaku (keduanya perlu tidak "
                    "negatif dengan jumlah paling besar 100 %); beban dihitung sebagai daya konstan.",
                )
            net.loads.append(d)
    for r, kw in unique("cap", parsed.get("cap", [])):
        if need_bus("cap", r, "Bus", kw["bus"]):
            c = Cap(**kw)
            n = cap_steps(c)[0]
            if c.steps is not None and c.steps < 0:
                rd.issue("warning", "Shunt", r, "Jumlah tingkat", f"jumlah tingkat {_txt(c.steps)} negatif; dihitung sebagai satu tingkat.")
            if c.step is not None and not (0 <= c.step <= n):
                rd.issue(
                    "warning", "Shunt", r, "Tingkat aktif",
                    f"tingkat aktif {_txt(c.step)} di luar rentang 0 sampai {n}; dihitung pada batas terdekat.",
                )
            net.caps.append(c)
    _build_topology(rd, [(k, unique(k, parsed.get(k, []))) for k in ("trafo3", "switch")], ids)
    res.placed = auto_layout(net)
    if res.placed:
        rd.issue("warning", "Bus", 0, "Diagram X, Y", f"{res.placed} bus belum punya posisi diagram; tata letak awal dibuat otomatis.")


def _build_topology(rd: _Reader, rows: list, ids: set) -> None:
    """Trafo tiga belitan dan saklar. Baris yang rujukannya (bus, atau cabang saklar bus-cabang) tidak ada dilewati
    dengan peringatan; elemen opsional ini tidak membuat sisa berkas gagal. Saklar bus-bus ke dirinya sendiri dan
    trafo yang mengulang bus tetap dibaca dengan peringatan. `rows`: [(jenis, [(baris, isian)])], kode sudah unik."""
    net = rd.res.net
    rows = dict(rows)

    def refs_ok(kind, r, refs) -> bool:
        ok = True
        for col, val in refs:
            if val not in ids:
                rd.issue("warning", SHEET_NAME[kind], r, col, f"bus '{val}' tidak ada pada lembar Bus. Baris dilewati.")
                ok = False
        return ok

    for r, kw in rows["trafo3"]:
        ends = {"Bus HV": kw["hv"], "Bus MV": kw["mv"], "Bus LV": kw["lv"]}
        if not refs_ok("trafo3", r, ends.items()):
            continue
        same = [h for h, v in ends.items() if list(ends.values()).count(v) > 1]
        if same:
            rd.issue(
                "warning", "Trafo 3 belitan", r, ", ".join(same),
                f"belitan memakai bus yang sama ({code(ends[same[0]])}); periksa sambungan trafo.",
            )
        _drop_negative(rd, "trafo3", r, kw, NEUTRAL_KEYS)
        net.trafo3s.append(Trafo3(**kw))

    branches = {e.id for _, e in net.links()}
    for r, kw in rows["switch"]:
        raw = kw["et"]
        et = next((k for k, t in SWITCH_ET.items() if _norm(raw) in (k, t)), None)
        if et is None:
            rd.issue(
                "error", "Saklar", r, "Jenis",
                f"jenis '{raw}' tidak dikenal (pilihan: {', '.join(SWITCH_ET.values())}). Baris dilewati.",
            )
            continue
        kw["et"] = et
        if et == "bb":
            if not refs_ok("switch", r, (("Dari", kw["a"]), ("Ke", kw["b"]))):
                continue
            if kw["a"] == kw["b"]:
                rd.issue("warning", "Saklar", r, "Dari, Ke", f"saklar menghubungkan bus {code(kw['a'])} dengan dirinya sendiri.")
        else:
            ok = refs_ok("switch", r, (("Dari", kw["a"]),))
            if kw["b"] not in branches:
                rd.issue(
                    "warning", "Saklar", r, "Ke",
                    f"saluran atau trafo '{kw['b']}' tidak ada pada lembar Saluran atau Trafo. Baris dilewati.",
                )
                ok = False
            if not ok:
                continue
        net.switches.append(Switch(**kw))


def _read_route(rd: _Reader, rows: list, table: str = ROUTE_SHEET) -> None:
    """Titik belok dari lembar Rute (baris pertama = judul) ke `Line.route`. Baris tak sah dilewati dengan peringatan;
    sisanya diurutkan menurut Urutan (urutan ganda mempertahankan urutan baris)."""
    net = rd.res.net
    if not net.lines:
        rd.issue("warning", table, 0, "", "tidak ada tabel Saluran; rute dilewati.")
        return
    head = {_norm(h): i for i, h in enumerate(rows[0]) if h is not None and str(h).strip() != ""} if rows else {}
    idx = [head.get(_norm(h)) for h in ROUTE_HEADER]
    if None in idx:
        gone = [h for h, i in zip(ROUTE_HEADER, idx) if i is None]
        rd.issue("warning", table, 1, "", "kolom tidak ditemukan: " + ", ".join(gone) + ". Rute dilewati.")
        return
    lines = {l.id: l for l in net.lines}
    cols = (XCol("id", ROUTE_HEADER[0], "str"), XCol("n", ROUTE_HEADER[1], "int"),
            XCol("lat", ROUTE_HEADER[2], "float"), XCol("lon", ROUTE_HEADER[3], "float"))
    limits = {"lat": 90.0, "lon": 180.0}
    got: dict = {}
    for r, raw in enumerate(rows[1:], start=2):
        if all(v is None or (isinstance(v, str) and v.strip() == "") for v in raw):
            continue
        vals, why = {}, None
        for c, i in zip(cols, idx):
            v, err = rd._convert(raw[i] if i < len(raw) else None, c)
            if err is None and v is None:
                err = "wajib diisi"
            if err is None and c.type == "float" and not (math.isfinite(v) and abs(v) <= limits[c.key]):
                err = f"nilai '{raw[i]}' di luar rentang ±{limits[c.key]:g}"
            if err:
                why = (c.header, err)
                break
            vals[c.key] = v
        if why is None and vals["id"] not in lines:
            why = (ROUTE_HEADER[0], f"saluran '{vals['id']}' tidak ada pada lembar Saluran")
        if why:
            rd.issue("warning", table, r, why[0], f"{why[1]}. Baris dilewati.")
            continue
        pt = normalize_geo(vals["lat"], vals["lon"])  # seperti titik yang disunting di peta: 6 desimal, lintang dipotong
        got.setdefault(vals["id"], []).append((vals["n"], len(got.get(vals["id"], ())), pt))
    for ident, pts in got.items():
        lines[ident].route = tuple(p for _, _, p in sorted(pts, key=lambda t: (t[0], t[1])))


def _blank(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip() == "")


def _profile_value(v, signed: bool = False) -> tuple:
    """(angka, galat) satu nilai profil: wajib diisi, berhingga, dan tidak negatif kecuali `signed` (profil BESS).
    Di luar rentang pakai (di atas 1, atau di bawah -1 untuk BESS) dibiarkan apa adanya."""
    n, err = _Reader._convert(v, XCol("v", "", "float"))
    if err:
        return None, err
    if n is None:
        return None, "nilai kosong"
    if not (math.isfinite(n) and (signed or n >= 0)):
        return None, f"nilai '{v}' {'tidak berhingga' if signed else 'negatif atau tidak berhingga'}"
    return n, None


def _cell(raw: list, i: int):
    return raw[i] if i < len(raw) else None


def _declared_hourly(rows: list) -> set:
    """Id yang dinyatakan Hari = 8760 pada lembar Profil (sah atau tidak), untuk mengenali berkas CSV Profil 8760."""
    if not rows:
        return set()
    head = {_norm(h): i for i, h in enumerate(rows[0]) if not _blank(h)}
    i, d = head.get(_norm("ID")), head.get(_norm("Hari"))
    if i is None or d is None:
        return set()
    return {str(_cell(r, i)).strip() for r in rows[1:]
            if not _blank(_cell(r, i)) and str(_cell(r, d)).strip() == HOURLY_DAY}


def _read_profile_table(rd: _Reader, rows: list) -> tuple:
    """Lembar Profil: ({id: isian}, id yang ditolak). Isian: nm, kind, row, day {kerja/libur: 24 nilai}, month,
    hourly (ada baris Hari = 8760)."""
    found, bad = {}, set()
    if not rows:
        return found, bad
    head = {_norm(h): i for i, h in enumerate(rows[0]) if not _blank(h)}
    idx = [head.get(_norm(h)) for h in PROFILE_HEADER]
    if None in idx:
        gone = [h for h, i in zip(PROFILE_HEADER, idx) if i is None]
        rd.issue("warning", PROFILE_SHEET, 1, "", "kolom tidak ditemukan: " + ", ".join(gone) + ". Profil dilewati.")
        return found, bad
    for r, raw in enumerate(rows[1:], start=2):
        if all(_blank(v) for v in raw):
            continue
        cells = [_cell(raw, i) for i in idx]
        text = [_Reader._convert(v, XCol("t", "", "str"))[0] for v in cells[:4]]
        pid, nm, kind, hari = text
        kind, hari = (kind or "").casefold(), (hari or "").casefold()

        def reject(col: str, why: str) -> None:
            rd.issue("warning", PROFILE_SHEET, r, col, f"{why}. Profil ditolak.")
            bad.add(pid)

        if not pid:
            rd.issue("warning", PROFILE_SHEET, r, "ID", "wajib diisi. Baris dilewati.")
            continue
        if pid.casefold().startswith("tip-"):
            reject("ID", f"id '{pid}' berawalan 'tip-' (khusus profil bawaan)")
            continue
        if kind not in PROFILE_KINDS:
            reject("Jenis", f"jenis '{text[2] or ''}' tidak dikenal (pilihan: {', '.join(PROFILE_KINDS)})")
            continue
        if hari not in (*DAY_ROWS, MONTH_ROW, HOURLY_DAY):
            reject("Hari", f"nilai '{text[3] or ''}' tidak dikenal (pilihan: kerja, libur, bulan, 8760)")
            continue
        p = found.setdefault(pid, {"nm": nm or pid, "kind": kind, "row": r, "day": {}, "month": None, "hourly": False})
        if p["kind"] != kind:
            reject("Jenis", f"jenis '{kind}' berbeda dengan baris {p['row']}")
            continue
        if (hari in p["day"]) or (hari == MONTH_ROW and p["month"] is not None) or (hari == HOURLY_DAY and p["hourly"]):
            rd.issue("warning", PROFILE_SHEET, r, "ID", f"id '{pid}' ganda untuk Hari '{hari}'. Baris dilewati.")
            continue
        if hari == HOURLY_DAY:
            p["hourly"] = True
            continue
        n = 12 if hari == MONTH_ROW else 24
        values = []
        for h, v in zip(PROFILE_HEADER[4:], cells[4:4 + n]):
            val, err = _profile_value(v, kind == "bess")
            if err:
                reject(h, err)
                break
            values.append(val)
        if len(values) < n:
            continue
        if not all(_blank(v) for v in cells[4 + n:]):
            reject(PROFILE_HEADER[4 + n], "baris bulan hanya memakai H00 sampai H11")
            continue
        if hari == MONTH_ROW:
            p["month"] = values
        else:
            p["day"][hari] = values
    return found, bad


def _read_hourly_table(rd: _Reader, rows: list, wanted: dict) -> dict:
    """Lembar Profil 8760: {id: 8.760 nilai} untuk id di `wanted`. Satu peringatan per profil yang ditolak."""
    if not rows:
        return {}
    head = [str(h).strip() if not _blank(h) else "" for h in rows[0]]
    jam = next((i for i, h in enumerate(head) if _norm(h) == _norm(JAM)), None)
    if jam is None:
        rd.issue("warning", HOURLY_SHEET, 1, JAM, "kolom tidak ditemukan. Lembar dilewati.")
        return {}
    cols = {}
    for i, pid in enumerate(head):
        if i == jam or not pid:
            continue
        if pid not in wanted:
            why = f"tidak ada baris Hari = 8760 untuk id '{pid}' pada lembar Profil"
        elif pid in cols:
            why = f"kolom '{pid}' ganda"
        else:
            cols[pid] = i
            continue
        rd.issue("warning", HOURLY_SHEET, 1, pid, f"{why}. Kolom dilewati.")
    if not cols:  # tidak ada profil yang dapat diisi: baris tidak dibaca
        return {}
    values = {pid: [None] * HOURS for pid in cols}
    failed, seen = set(), set()
    bad_hours = 0
    for r, raw in enumerate(rows[1:], start=2):
        if all(_blank(v) for v in raw):
            continue
        h, err = _Reader._convert(_cell(raw, jam), XCol("jam", JAM, "int"))
        if err or h is None or not 0 <= h < HOURS or h in seen:
            bad_hours += 1
            if bad_hours <= MAX_HOUR_ISSUES:
                rd.issue("warning", HOURLY_SHEET, r, JAM, f"jam '{_cell(raw, jam)}' tidak sah atau ganda (0 sampai "
                                                         f"{HOURS - 1}). Baris dilewati.")
            continue
        seen.add(h)
        for pid, i in cols.items():
            if pid in failed:
                continue
            val, err = _profile_value(_cell(raw, i), wanted[pid]["kind"] == "bess")
            if err:
                rd.issue("warning", HOURLY_SHEET, r, pid, f"{err}. Profil ditolak.")
                failed.add(pid)
            values[pid][h] = val
    if bad_hours > MAX_HOUR_ISSUES:
        rd.issue("warning", HOURLY_SHEET, 0, JAM,
                 f"{bad_hours - MAX_HOUR_ISSUES} baris lain dengan jam tidak sah atau ganda juga dilewati.")
    if len(seen) < HOURS:
        for pid in cols:
            if pid not in failed:
                rd.issue("warning", HOURLY_SHEET, 0, pid,
                         f"hanya {len(seen)} dari {HOURS} jam terisi. Profil ditolak.")
                failed.add(pid)
    return {pid: v for pid, v in values.items() if pid not in failed}


def _read_profiles(rd: _Reader, rows: list, hourly_rows: list) -> None:
    """Lembar Profil dan Profil 8760 (baris pertama = judul) ke `Network.profiles`. Profil yang datanya tidak lengkap
    atau tidak sah ditolak utuh dengan peringatan; bila tidak ada yang sah, `profiles` tetap None."""
    found, bad = _read_profile_table(rd, rows)
    hourly = _read_hourly_table(rd, hourly_rows, {pid: p for pid, p in found.items() if p["hourly"]})
    out = {}
    for pid, p in found.items():
        if pid in bad:
            continue
        why = None
        if p["hourly"]:
            if p["day"] or p["month"] is not None:
                why = "punya baris 8760 sekaligus baris harian"
            elif pid not in hourly:
                # kolom yang ada tetapi nilainya ditolak sudah diperingatkan pada lembar Profil 8760
                if not any(i.table == HOURLY_SHEET and i.col == pid for i in rd.res.issues):
                    why = "tidak ada kolom yang dapat dibaca pada lembar Profil 8760"
                else:
                    continue
        else:
            missing = [d for d in DAY_ROWS if d not in p["day"]]
            if missing:
                why = "baris " + " dan ".join(missing) + " tidak ada"
        if why:
            rd.issue("warning", PROFILE_SHEET, p["row"], "", f"profil '{pid}' {why}. Profil ditolak.")
        elif p["hourly"]:
            out[pid] = Profile(pid, p["nm"], p["kind"], hours=hourly[pid])
        else:
            out[pid] = Profile(pid, p["nm"], p["kind"], day=[p["day"][d] for d in DAY_ROWS], month=p["month"])
    rd.res.net.profiles = out or None


def import_workbook(path: str) -> ImportResult:
    res = ImportResult()
    rd = _Reader(res)
    try:
        wb = load_workbook(path, data_only=True)
    except Exception as exc:  # berkas rusak, bukan xlsx, atau terkunci
        rd.issue("error", "", 0, "", f"berkas tidak dapat dibuka sebagai Excel ({exc.__class__.__name__}).")
        return res
    by_name = {_norm(n): n for n in wb.sheetnames}
    parsed = {}
    for kind in _sheet_kinds():
        n = by_name.get(_norm(SHEET_NAME[kind]))
        for alias in SHEET_ALIASES.get(kind, ()):
            if n is None:
                n = by_name.get(_norm(alias))
        if n is None:
            if kind not in OPTIONAL_KINDS:  # lembar opsional yang tidak ada bukan kekurangan
                res.missing.append(kind)
            continue
        rows = [list(r) for r in wb[n].iter_rows(values_only=True)]
        parsed[kind] = rd.table(kind, rows)
        res.found.append(kind)
    if "bus" not in res.found:
        rd.issue("error", "", 0, "", "lembar 'Bus' tidak ditemukan; berkas ini bukan templat NUSAGRID.")
        return res
    for kind in res.missing:
        if kind in ("line", "trafo"):
            rd.issue("warning", SHEET_NAME[kind], 0, "", "lembar tidak ditemukan; dianggap kosong.")
    info = by_name.get("info")
    if info:
        ws = wb[info]
        for row in ws.iter_rows(min_row=1, max_row=12, values_only=True):
            if row and row[0] == LOAD_PROF_LABEL and len(row) > 1 and not _blank(row[1]):
                res.net.load_prof = str(row[1]).strip()
            if row and row[0] == CURRENCY_LABEL and len(row) > 1 and not _blank(row[1]):
                res.net.currency = str(row[1]).strip()
            if row and row[0] == "Proyek" and len(row) > 1 and row[1]:
                res.title = str(row[1])
            if row and row[0] == "Frekuensi (Hz)" and len(row) > 1 and row[1] not in (None, ""):
                try:
                    f = float(row[1])
                except (TypeError, ValueError):
                    f = 0.0
                if f > 0:
                    res.net.f_hz = f
                else:
                    rd.issue("warning", "Info", 0, "Frekuensi (Hz)", f"nilai '{row[1]}' tidak valid, dipakai 50 Hz.")
    _build(rd, parsed)
    profile_rows, hourly_rows = ([list(r) for r in wb[by_name[_norm(n)]].iter_rows(values_only=True)]
                                 if _norm(n) in by_name else [] for n in (PROFILE_SHEET, HOURLY_SHEET))
    _read_profiles(rd, profile_rows, hourly_rows)
    rute = by_name.get(_norm(ROUTE_SHEET))
    if rute:
        _read_route(rd, [list(r) for r in wb[rute].iter_rows(values_only=True)])
    pk = by_name.get("pengecualian")
    if pk:
        keys = []
        for row in list(wb[pk].iter_rows(values_only=True))[1:]:
            if row and row[0] not in (None, "") and str(row[0]).strip() not in keys:
                keys.append(str(row[0]).strip())
        res.net.ignored = tuple(keys)
    gw = by_name.get("pertumbuhan")
    if gw:
        table = {}
        for i, row in enumerate(list(wb[gw].iter_rows(values_only=True))[1:], start=2):
            if not row or all(v in (None, "") for v in row[:2]):
                continue
            try:
                year, factor = int(float(row[0])), float(row[1])
            except (TypeError, ValueError, IndexError):
                rd.issue("warning", "Pertumbuhan", i, "", "baris dilewati: tahun atau faktor bukan angka.")
                continue
            if not (factor > 0 and math.isfinite(factor)):
                rd.issue("warning", "Pertumbuhan", i, "Faktor", f"baris dilewati: faktor {row[1]} harus lebih besar dari nol.")
                continue
            table[year] = factor
        res.net.growth = table or None
    return res


def _sniff_delimiter(text: str) -> str:
    head = text.splitlines()[0] if text else ""
    return max((";", ",", "\t"), key=lambda d: head.count(d))


def identify_csv(header: list) -> Optional[str]:
    """Jenis tabel menurut judul kolom, atau None bila tidak cocok dengan templat mana pun."""
    names = {_norm(h) for h in header if h}
    best, best_score = None, 0
    for kind in _sheet_kinds():
        req = {_norm(c.header) for c in TABLE_COLS[kind] if c.required}
        if req <= names:
            score = len(req) + len({_norm(c.header) for c in TABLE_COLS[kind]} & names)
            if score > best_score:
                best, best_score = kind, score
    return best


def import_csv(paths: list) -> ImportResult:
    res = ImportResult()
    rd = _Reader(res)
    parsed = {}
    model_rows = model_base = None
    route_rows = None
    route_base = ""
    profile_tables: dict = {}  # PROFILE_SHEET / HOURLY_SHEET -> baris
    jam_files: list = []  # (nama berkas, baris) calon Profil 8760, diputuskan setelah semua berkas dibaca
    unmatched = "judul kolom tidak cocok dengan tabel templat NUSAGRID mana pun."
    for p in paths:
        base = os.path.basename(p)
        try:
            with open(p, "rb") as f:
                raw = f.read()
            text = raw.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            try:
                text = raw.decode("cp1252")
            except Exception:
                rd.issue("error", "", 0, "", f"{base}: berkas tidak dapat dibaca ({exc.__class__.__name__}).")
                continue
        delim = _sniff_delimiter(text)
        rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim)]
        if not rows:
            rd.issue("error", "", 0, "", f"{base}: berkas kosong.")
            continue
        if [_norm(h) for h in rows[0] if h] == [_norm(h) for h in CSV_MODEL_HEADER]:
            model_rows = rows[1:]
            model_base = base
            continue
        if [_norm(h) for h in rows[0] if h] == [_norm(h) for h in ROUTE_HEADER]:
            if route_rows is not None:
                rd.issue("error", ROUTE_SHEET, 0, "", f"{base}: tabel Rute sudah dibaca dari berkas lain. Berkas ini dilewati.")
            else:
                route_rows = [[(c if c != "" else None) for c in r] for r in rows]
                route_base = base
            continue
        kind = identify_csv(rows[0])
        names = {_norm(h) for h in rows[0] if h}
        if kind is None and {_norm(h) for h in PROFILE_HEADER[:4]} <= names:
            if PROFILE_SHEET in profile_tables:
                rd.issue("error", PROFILE_SHEET, 0, "",
                         f"{base}: tabel {PROFILE_SHEET} sudah dibaca dari berkas lain. Berkas ini dilewati.")
            else:
                profile_tables[PROFILE_SHEET] = [[(c if c != "" else None) for c in r] for r in rows]
            continue
        if kind is None and _norm(JAM) in names:
            jam_files.append((base, [[(c if c != "" else None) for c in r] for r in rows]))
            continue
        if kind is None:
            rd.issue("error", "", 0, "", f"{base}: {unmatched}")
            continue
        if kind in parsed:
            rd.issue("error", SHEET_NAME[kind], 0, "", f"{base}: tabel {KIND_NAME[kind]} sudah dibaca dari berkas lain. Berkas ini dilewati.")
            continue
        parsed[kind] = rd.table(kind, [[(c if c != "" else None) for c in r] for r in rows])
        res.found.append(kind)
    declared = _declared_hourly(profile_tables.get(PROFILE_SHEET, []))
    for base, rows in jam_files:
        # berkas berkolom Jam hanya dianggap Profil 8760 bila memuat id yang dinyatakan pada tabel Profil
        if not any(str(h).strip() in declared for h in rows[0] if h is not None and _norm(h) != _norm(JAM)):
            rd.issue("error", "", 0, "", f"{base}: {unmatched}")
        elif HOURLY_SHEET in profile_tables:
            rd.issue("error", HOURLY_SHEET, 0, "",
                     f"{base}: tabel {HOURLY_SHEET} sudah dibaca dari berkas lain. Berkas ini dilewati.")
        else:
            profile_tables[HOURLY_SHEET] = rows
    res.missing = [k for k in _sheet_kinds() if k not in res.found and k not in OPTIONAL_KINDS]
    if "bus" not in res.found:
        rd.issue("error", "", 0, "", "tabel Bus tidak ada di antara berkas yang dipilih.")
        return res
    _build(rd, parsed)
    _read_profiles(rd, profile_tables.get(PROFILE_SHEET, []), profile_tables.get(HOURLY_SHEET, []))
    if route_rows is not None:
        _read_route(rd, route_rows, route_base)
    if model_rows is not None:
        _read_csv_model(rd, res.net, model_rows, model_base)
    return res


def _read_csv_model(rd: "_Reader", net: Network, rows: list, base: str) -> None:
    """Frekuensi, tabel pertumbuhan, mata uang, dan profil beban bawaan dari `<base>_Model.csv`; baris tak sah
    dilewati dengan peringatan."""
    growth = {}
    for i, row in enumerate(rows, start=2):
        if not row or all(c in (None, "") for c in row):
            continue
        label = _norm(row[0])
        try:
            val = parse_num(row[1]) if len(row) > 1 else None
        except ValueError:
            val = None
        m = _GROWTH_LABEL.match(label)
        if label == _norm(LOAD_PROF_LABEL):
            net.load_prof = (row[1].strip() if len(row) > 1 else "") or None
        elif label == _norm(CURRENCY_LABEL):
            net.currency = (row[1].strip() if len(row) > 1 else "") or "USD"
        elif label == _norm("Frekuensi (Hz)"):
            if val is not None and val > 0 and math.isfinite(val):
                net.f_hz = val
            else:
                rd.issue("warning", base, i, "Nilai", "frekuensi tidak valid, dipakai 50 Hz.")
        elif m:
            if val is not None and val > 0 and math.isfinite(val):
                growth[int(m.group(1))] = val
            else:
                rd.issue("warning", base, i, "Nilai", f"faktor pertumbuhan '{row[1] if len(row) > 1 else ''}' tidak valid, baris dilewati.")
        else:
            rd.issue("warning", base, i, "Parameter", f"parameter '{row[0]}' tidak dikenal, dilewati.")
    net.growth = growth or None


# ------------------------------------------------------------------ GeoJSON
def _result_props(props: dict, tag) -> dict:
    """Tambahkan label hasil studi (`hasil`, `status_hasil`) bila ada."""
    if tag is not None:
        props["hasil"] = tag.text
        props["status_hasil"] = tag.status
    return props


def to_geojson(net: Network, year: int, view=None) -> dict:
    """Titik gardu induk (per kunci peta) dan garis saluran antar gardu. Koordinat [bujur, lintang].

    view: hasil studi yang sah (`UiState.canvas_view()`, diakses dengan duck typing: `site(bus_ids)` dan
    `branch(kind, id)`) atau None. Bila ada, GI dan saluran mendapat label yang sama dengan di peta sebagai
    `hasil` dan `status_hasil`. GI dan saluran rencana (belum beroperasi pada tahun ini) tidak diberi label.
    """
    ctx = Ctx(net, year)
    sites: dict = {}
    all_buses: dict = {}
    for b in net.buses:
        all_buses.setdefault(b.site, []).append(b)
        if b.lat is not None and b.lon is not None:
            sites.setdefault(b.site, []).append(b)
    feats = []
    for key, buses in sites.items():
        b0 = buses[0]
        name = SITE.get(key, {}).get("n") or b0.nm
        at_site = all_buses[key]
        tag = (view.site([b.id for b in at_site])
               if view is not None and any(b.cod <= year for b in at_site) else None)
        feats.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [b0.lon, b0.lat]},
                "properties": _result_props({
                    "jenis": "gardu",
                    "kode": code(key),
                    "nama": name,
                    "tegangan_kv": sorted({b.kv for b in buses}, reverse=True),
                    "bus": [code(b.id) for b in buses],
                    "status": STATUS_TEXT["ok" if any(b.cod <= year for b in buses) else "plan"],
                }, tag),
            }
        )
    bm = net.bus_map()
    coords = site_coords(net) if any(l.route for l in net.lines) else {}
    for l in net.lines:
        A, B = bm.get(l.a), bm.get(l.b)
        if not A or not B or A.site == B.site or None in (A.lat, A.lon, B.lat, B.lon):
            continue
        pts = line_points(l, bm, coords) if l.route else None
        line = [[p[1], p[0]] for p in pts] if pts else [[A.lon, A.lat], [B.lon, B.lat]]
        tag = view.branch("line", l.id) if view is not None and l.cod <= year else None
        feats.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": line},
                "properties": _result_props({
                    "jenis": "saluran",
                    "kode": l.id,
                    "dari": code(l.a),
                    "ke": code(l.b),
                    "tegangan_kv": l.kv,
                    "panjang_km": l.len,
                    "rating_mva": l.rate,
                    "cod": l.cod,
                    "status": STATUS_TEXT[status_of("line", l, ctx)],
                }, tag),
            }
        )
    return {"type": "FeatureCollection", "name": f"NUSAGRID jaringan {year}", "features": feats}


def export_geojson(net: Network, path: str, year: int, view=None) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(to_geojson(net, year, view), f, ensure_ascii=False, indent=1)

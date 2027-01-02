"""Model tampilan tanpa Qt: kolom tabel, isi panel properti, pohon model, dan kartu ringkasan.

Dipindahkan dari renderVals() prototipe supaya aturan tampilan dapat diuji tanpa antarmuka.
Antarmuka Qt hanya menggambar hasilnya.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from typing import Callable, Optional

from ..fmt import code, fm, fm_i, kv_text, same_kv
from .constants import (
    BESS_DEFAULTS,
    BESS_HOURS_TYPICAL,
    BS_MODE_TEXT,
    BS_MODES,
    BUS_TYPES,
    CONDUCTORS,
    GEN_ORDER,
    GEN_TYPES,
    KIND_NAME,
    KIND_ORDER,
    KVS,
    OPTIONAL_KINDS,
    PF_G_DEFAULT,
    Q_MODE_TEXT,
    Q_MODES,
    QV_DEFAULTS,
)
from .profiles import TYPICAL, assigned, lookup
from .route import line_route_km, site_coords
from .model import (  # noqa: F401 (growth dan q_mvar tetap dapat diimpor dari sini)
    ANSI_RATING_TEXT, BREAKER_KEYS, GEN_OPF_KEYS, NEUTRAL_KEYS, SC_MODE_TEXT, SC_MODES, SC_NONNEGATIVE_KEYS, SC_POSITIVE_KEYS,
    VECTOR_GROUPS, VECTOR_GROUPS3, Gen, Network, cap_steps, growth, in_service, load_q, num, pos, q_mvar, r_ok,
)
from .validate import switch_targets

STATUS_TEXT = {"ok": "Operasi", "plan": "Rencana", "ret": "Pensiun", "caution": "Waspada", "alarm": "Galat"}
# gaya lencana: ok, offline, caution, alarm (selalu dipasangkan dengan kata, bukan warna saja)
STATUS_BADGE = {"ok": "ok", "plan": "offline", "ret": "offline", "caution": "caution", "alarm": "alarm"}
STATUS_SORT = {"alarm": 0, "caution": 1, "plan": 2, "ret": 3, "ok": 4}


@dataclass
class Ctx:
    """Konteks tampilan: model, tahun varian, tingkat temuan terparah per elemen, dan hasil aliran daya bila sah.

    `res` diisi hanya bila ada hasil yang masih sesuai dengan model, varian, dan tingkat beban sekarang. Core tidak
    mengenal bentuknya; kolom hasil (engine.overlay) yang membacanya.
    """

    net: Network
    year: int
    sev: dict = field(default_factory=dict)
    res: Optional[object] = None

    @property
    def gf(self) -> float:
        return self.net.growth_factor(self.year)

    @property
    def bm(self) -> dict:
        return self.net.bus_map()


def status_of(kind: str, e, ctx: Ctx) -> str:
    """Status elemen: alarm, caution, plan, ret, atau ok (padanan statOf prototipe)."""
    s = ctx.sev.get(f"{kind}:{e.id}")
    if s:
        return s
    cod = getattr(e, "cod", None)
    ret = getattr(e, "ret", None)
    if kind in ("bus", "load"):
        return "plan" if cod is not None and cod > ctx.year else "ok"
    if cod is not None and cod > ctx.year:
        return "plan"
    return "ret" if ret is not None and ret <= ctx.year else "ok"


# ---------------------------------------------------------------- tabel data
@dataclass(frozen=True)
class Col:
    key: str
    header: str
    width: Optional[int]  # piksel; None = melebar
    t: str  # tx teks, in isian teks, inn isian angka, n angka baca-saja, st status
    d: int = 0  # jumlah desimal tampilan
    text: Optional[Callable] = None  # (e, ctx) -> str
    sort: Optional[Callable] = None  # (e, ctx) -> nilai pengurut
    weight: float = 1.0
    tone: Optional[Callable] = None  # (e, ctx) -> ok | caution | alarm; mewarnai teks sel hasil


def _links(e, ctx):
    return ctx.net.connections_of(e.id)


SWITCH_ET_TEXT = {"bb": "Bus-bus", "bc": "Bus-cabang"}
SWITCH_STATE_TEXT = {True: "Tertutup", False: "Terbuka"}


def _t3_kv(e, ctx) -> str:
    bm = ctx.bm
    if not all(b in bm for b in (e.hv, e.mv, e.lv)):
        return "–"
    return "/".join(kv_text(bm[b].kv) for b in (e.hv, e.mv, e.lv))


def _switch_to(e) -> str:
    """Ujung kedua saklar: kode bus (bus-bus) atau id saluran/trafo (bus-cabang)."""
    return code(e.b) if e.et == "bb" else e.b


# Lebar kolom (px) mengikuti rancangan, kecuali dua kelompok yang tidak muat dengan huruf asli:
#  - kepala kolom (Plus Jakarta Sans, kapital, ditambah penanda urutan): Kode, Hubung, kV, R, X, Bus, Pensiun,
#    P 2026, P varian;
#  - isi kotak isian (mono 12,5 px, lebar kotak = kolom - 16, teks = kotak - 16): km, MVA, dan COD pada Saluran,
#    Vk dan COD pada Trafo, COD pada Pembangkit. Sebelumnya tampil terpotong ("13...", "20...").
# tests/test_ui.py::test_table_columns_fit_sample_content menjaga kedua syarat ini pada data contoh.
COLS = {
    "bus": (
        Col("id", "Kode", 66, "tx", text=lambda e, c: code(e.id)),
        Col("nm", "Nama", None, "in", weight=1.5),
        Col("kv", "kV", 52, "n", text=lambda e, c: kv_text(e.kv)),
        Col("tp", "Tipe", 62, "tx", text=lambda e, c: e.tp),
        Col("cod", "COD", 66, "inn", 0),
        Col("cn", "Hubung", 84, "n", text=lambda e, c: fm(_links(e, c), 0), sort=_links),
        Col("st", "Status", 92, "st"),
    ),
    "line": (
        Col("id", "Kode", 66, "tx", text=lambda e, c: e.id),
        Col("ab", "Dari–Ke", None, "tx", text=lambda e, c: f"{code(e.a)}–{code(e.b)}", sort=lambda e, c: e.a + e.b),
        Col("kv", "kV", 48, "n", text=lambda e, c: kv_text(e.kv)),
        Col("len", "km", 72, "inn", 1),
        Col("r", "R Ω/km", 76, "inn", 3),
        Col("x", "X Ω/km", 76, "inn", 3),
        Col("rate", "MVA", 64, "inn", 0),
        Col("cod", "COD", 66, "inn", 0),
        Col("st", "Status", 88, "st"),
    ),
    "trafo": (
        Col("id", "Kode", 66, "tx", text=lambda e, c: e.id),
        Col("nm", "Nama", None, "in", weight=1.4),
        Col("ab", "Dari–Ke", 96, "tx", text=lambda e, c: f"{code(e.a)}/{code(e.b)}", sort=lambda e, c: e.a + e.b),
        Col(
            "kvv",
            "kV",
            80,
            "tx",
            text=lambda e, c: f"{kv_text(c.bm[e.a].kv)}/{kv_text(c.bm[e.b].kv)}" if e.a in c.bm and e.b in c.bm else "–",
            sort=lambda e, c: c.bm[e.a].kv if e.a in c.bm else 0,
        ),
        Col("mva", "MVA", 64, "inn", 0),
        Col("vk", "Vk %", 72, "inn", 1),
        Col("cod", "COD", 66, "inn", 0),
        Col("st", "Status", 88, "st"),
    ),
    "gen": (
        Col("nm", "Nama", None, "in", weight=1.5),
        Col("tp", "Jenis", 80, "tx", text=lambda e, c: GEN_TYPES[e.tp]["n"] if e.tp in GEN_TYPES else e.tp),
        Col("bus", "Bus", 56, "tx", text=lambda e, c: code(e.bus)),
        Col("mw", "MW", 64, "inn", 0),
        Col("cod", "COD", 66, "inn", 0),
        Col("ret", "Pensiun", 84, "inn", 0),
        Col("st", "Status", 88, "st"),
    ),
    "load": (
        Col("nm", "Nama", None, "in", weight=1.5),
        Col("bus", "Bus", 56, "tx", text=lambda e, c: code(e.bus)),
        Col("mw", "P 2026 MW", 96, "inn", 1),
        Col("pv", "P varian MW", 112, "n", text=lambda e, c: fm(num(e.mw) * c.gf, 1), sort=lambda e, c: num(e.mw)),
        Col("pf", "cos φ", 70, "inn", 2),
        Col(
            "q",
            "Q Mvar",
            80,
            "n",
            text=lambda e, c: fm(load_q(e, c.gf), 1),
            sort=lambda e, c: load_q(e),
        ),
        Col("st", "Status", 88, "st"),
    ),
    "cap": (
        Col("nm", "Nama", None, "in", weight=1.5),
        Col("bus", "Bus", 56, "tx", text=lambda e, c: code(e.bus)),
        Col("mvar", "Mvar", 80, "inn", 0),
        Col("cod", "COD", 66, "inn", 0),
        Col("st", "Status", 96, "st"),
    ),
    "trafo3": (
        Col("id", "Kode", 66, "tx", text=lambda e, c: e.id),
        Col("nm", "Nama", None, "in", weight=1.4),
        Col(
            "hml",
            "HV/MV/LV",
            None,
            "tx",
            text=lambda e, c: "/".join(code(b) for b in (e.hv, e.mv, e.lv)),
            sort=lambda e, c: e.hv + e.mv + e.lv,
        ),
        Col("kvv", "kV", 104, "tx", text=_t3_kv, sort=lambda e, c: c.bm[e.hv].kv if e.hv in c.bm else 0),
        Col("mva_hv", "MVA HV", 84, "inn", 0),
        Col("vk_hl", "Vk HV-LV %", 104, "inn", 1),
        Col("cod", "COD", 66, "inn", 0),
        Col("st", "Status", 88, "st"),
    ),
    "switch": (
        Col("id", "Kode", 66, "tx", text=lambda e, c: e.id),
        Col("nm", "Nama", None, "in", weight=1.4),
        Col("ab", "Dari–Ke", None, "tx", text=lambda e, c: f"{code(e.a)}–{_switch_to(e)}", sort=lambda e, c: e.a + e.b),
        Col("et", "Jenis", 100, "tx", text=lambda e, c: SWITCH_ET_TEXT.get(e.et, e.et)),
        Col("closed", "Kondisi", 92, "tx", text=lambda e, c: SWITCH_STATE_TEXT[bool(e.closed)], sort=lambda e, c: int(bool(e.closed))),
        Col("cod", "COD", 66, "inn", 0),
        Col("st", "Status", 88, "st"),
    ),
}

# kolom isian angka yang wajib positif; selain itu sel ditandai "bad"
POSITIVE_KEYS = ("x", "rate", "len", "mw", "mva", "mva_hv", "mva_mv", "mva_lv", "vk_hm", "vk_hl", "vk_ml")
# resistansi saluran: R = 0 sah (X > 0), hanya kosong atau negatif yang ditandai
NONNEGATIVE_KEYS = ("r",)


# kolom kontrol opsional: kosong sah, bila terisi harus berada di rentang (batas bawah, batas atas; None = tanpa batas)
RANGE_KEYS = {
    "zp": (0.0, 100.0), "ip": (0.0, 100.0),
    "steps": (1.0, None), "step": (0.0, None),
    "ctrl_vmin": (0.8, 1.2), "ctrl_vmax": (0.8, 1.2),
    "slack_w": (0.0, None),
    **{k: (0.0, None) for k in NEUTRAL_KEYS + BREAKER_KEYS + SC_NONNEGATIVE_KEYS},
}


def value_bad(key: str, val, e=None) -> bool:
    """Isian angka dianggap bermasalah: kunci positif harus > 0, kunci nonnegatif harus >= 0, kolom kontrol opsional
    harus di rentangnya bila terisi. `e` (elemen) memungkinkan pemeriksaan antar-kolom: zp + ip <= 100 dan
    tingkat aktif <= jumlah tingkat."""
    if key in POSITIVE_KEYS:
        return not pos(val)
    if key in SC_POSITIVE_KEYS:
        return val is not None and not pos(val)
    if isinstance(e, Gen) and key in GEN_OPF_KEYS:  # Gen.c0 adalah biaya, bukan C0 saluran: boleh negatif
        if val is None:
            return False
        if not isinstance(val, (int, float)) or not math.isfinite(val):
            return True
        if key == "ramp":
            return val < 0
        return key == "pmin" and (val < 0 or (pos(e.mw) and val > e.mw))
    if key in RANGE_KEYS:
        if val is None:
            return False
        if not isinstance(val, (int, float)) or not math.isfinite(val):
            return True
        lo, hi = RANGE_KEYS[key]
        if key == "step" and e is not None:
            hi = cap_steps(e)[0]
        if val < lo or (hi is not None and val > hi):
            return True
        if key.startswith("vkr0") and e is not None:  # mesin mensyaratkan Vkr0 < Vk0 (kosong: Vk)
            suffix = key[4:]
            vk0 = getattr(e, "vk0" + suffix, None)
            vk0 = vk0 if pos(vk0) else getattr(e, "vk" + suffix, None)
            return pos(vk0) and val >= vk0
        if key in ("zp", "ip") and e is not None:
            return num(getattr(e, "zp", None)) + num(getattr(e, "ip", None)) > 100.0
        return False
    return key in NONNEGATIVE_KEYS and not r_ok(val)


def cell_text(kind: str, col: Col, e, ctx: Ctx) -> str:
    """Teks sel untuk tampilan (bukan untuk disunting)."""
    if col.t == "st":
        return STATUS_TEXT[status_of(kind, e, ctx)]
    if col.text:
        return col.text(e, ctx)
    v = getattr(e, col.key, None)
    if col.t == "inn":
        return fm_i(v, col.d, col.key in ("cod", "ret"))
    return "" if v is None else str(v)


def cell_tone(col: Col, e, ctx: Ctx) -> str:
    """Status yang mewarnai teks sel: 'ok' untuk sel biasa."""
    return col.tone(e, ctx) if col.tone else "ok"


def cell_edit_text(col: Col, e) -> str:
    """Teks awal editor sel: angka tanpa pemisah ribuan agar mudah disunting."""
    v = getattr(e, col.key, None)
    if col.t == "in":
        return "" if v is None else str(v)
    return fm_i(v, col.d, col.key in ("cod", "ret"))


def cell_bad(col: Col, e) -> bool:
    return col.t == "inn" and value_bad(col.key, getattr(e, col.key, None))


def cell_sort_key(kind: str, col: Col, e, ctx: Ctx):
    if col.sort:
        v = col.sort(e, ctx)
    elif col.key == "st":
        v = STATUS_SORT[status_of(kind, e, ctx)]
    else:
        v = getattr(e, col.key, None)
    if isinstance(v, str):
        return (1, v)
    return (0, 0 if v is None else v)  # kosong dibaca nol, seperti JavaScript


def default_sort_key(kind: str) -> str:
    return "id" if kind in ("bus", "line", "trafo", "trafo3", "switch") else "nm"


# ---------------------------------------------------------------- panel properti
@dataclass
class FieldRow:
    label: str
    unit: str
    value: str
    key: str = ""  # kosong = baca-saja
    # ro | txt | num | head (judul kelompok, tanpa nilai) | chips (tempat ChipGroup `key`) | pick (daftar pilihan)
    kind: str = "ro"
    d: int = 0
    bad: bool = False
    wide: bool = False
    year_field: bool = False
    hint: str = ""  # placeholder nilai tipikal untuk isian yang kosong
    options: tuple = ()  # pick: ((nilai, teks), ...); nilai None = bawaan (value "")


@dataclass
class ChipGroup:
    label: str
    key: str
    options: list  # [(nilai, teks, terpilih)]
    bad: bool = False  # nilai model di luar pilihan yang sah


@dataclass
class Related:
    kind: str
    id: str
    text: str
    sub: str


@dataclass
class Description:
    kind: str
    id: str
    title: str
    sub: str
    badge: str
    status_text: str
    chips: list
    fields: list
    related: list
    delete_label: str


SPEC = {
    "bus": (
        ("nm", "Nama", "txt", 0, ""),
        ("kv", "Tegangan", "chips", 0, ""),
        ("tp", "Tipe bus", "chips", 0, ""),
        ("cod", "COD", "num", 0, "tahun"),
        # hubung singkat; kapasitas kosong = tidak dinilai
        ("—", "Pemutus", "head", 0, ""),
        ("ib", "Kapasitas pemutus", "num", 1, "kA"),
        ("ib_peak", "Rating puncak", "num", 1, "kA"),
        ("t_open", "Waktu buka", "num", 3, "s"),
        # "group" = chip yang digambar di tempatnya dalam kelompok, bukan di atas panel
        ("ansi_rating", "Rating ANSI", "group", 0, ""),
    ),
    "line": (
        ("kv", "Tegangan", "chips", 0, ""),
        ("cond", "Konduktor", "chips", 0, ""),
        ("len", "Panjang", "num", 1, "km"),
        ("r", "R", "num", 3, "Ω/km"),
        ("x", "X", "num", 3, "Ω/km"),
        ("rate", "Rating", "num", 0, "MVA"),
        ("c", "C", "num", 1, "nF/km"),  # kapasitansi; kosong = tanpa pengisian saluran
        ("cod", "COD", "num", 0, "tahun"),
        # hubung singkat: isian kosong memakai nilai tipikal yang ditampilkan sebagai placeholder
        ("—", "Hubung singkat", "head", 0, ""),
        ("r0", "R0", "num", 3, "Ω/km"),
        ("x0", "X0", "num", 3, "Ω/km"),
        ("c0", "C0", "num", 1, "nF/km"),
    ),
    "trafo": (
        ("nm", "Nama", "txt", 0, ""),
        ("mva", "Kapasitas", "num", 0, "MVA"),
        ("vk", "Vk", "num", 1, "%"),
        ("cod", "COD", "num", 0, "tahun"),
        ("kv_hv", "Rating sisi tinggi", "num", 1, "kV"),
        ("kv_lv", "Rating sisi rendah", "num", 1, "kV"),
        ("vkr", "Vkr", "num", 2, "%"),
        ("pfe", "Rugi besi", "num", 1, "kW"),
        ("i0", "Arus magnetisasi", "num", 2, "%"),
        ("shift", "Geser fasa", "num", 1, "°"),
        ("tap_side", "Sisi tap", "chips", 0, ""),  # kosong = sisi tinggi
        # baris "head" menjadi judul kelompok (overline) pada panel; tidak punya nilai
        ("—", "Tap", "head", 0, ""),
        ("tap_pos", "Posisi tap", "num", 0, ""),
        ("tap_min", "Tap minimum", "num", 0, ""),
        ("tap_max", "Tap maksimum", "num", 0, ""),
        ("tap_neutral", "Tap netral", "num", 0, ""),
        ("tap_step", "Langkah tap", "num", 2, "%"),
        ("oltc", "OLTC (tap otomatis)", "chips", 0, ""),
        ("ctrl_bus", "Bus kendali OLTC, kosong = sisi rendah", "chips", 0, ""),
        ("ctrl_vmin", "Pita bawah", "num", 3, "pu"),
        ("ctrl_vmax", "Pita atas", "num", 3, "pu"),
        ("—", "Hubung singkat", "head", 0, ""),
        ("vg", "Vector group", "group", 0, ""),
        ("vk0", "Vk0", "num", 1, "%"),
        ("vkr0", "Vkr0", "num", 2, "%"),
        # kosong = netral belitan YN ditanahkan langsung
        ("—", "Pentanahan netral", "head", 0, ""),
        ("rn_hv", "Rn HV", "num", 2, "Ω"),
        ("xn_hv", "Xn HV", "num", 2, "Ω"),
        ("rn_lv", "Rn LV", "num", 2, "Ω"),
        ("xn_lv", "Xn LV", "num", 2, "Ω"),
    ),
    "trafo3": (
        # rating tegangan belitan sama dengan kV bus di ujungnya; tap tetap di sisi HV
        ("—", "Umum", "head", 0, ""),
        ("nm", "Nama", "txt", 0, ""),
        ("mva_hv", "Kapasitas HV", "num", 0, "MVA"),
        ("mva_mv", "Kapasitas MV", "num", 0, "MVA"),
        ("mva_lv", "Kapasitas LV", "num", 0, "MVA"),
        ("cod", "COD", "num", 0, "tahun"),
        ("shift_mv", "Geser fasa MV", "num", 1, "°"),
        ("shift_lv", "Geser fasa LV", "num", 1, "°"),
        ("—", "Impedansi", "head", 0, ""),
        ("vk_hm", "Vk HV-MV", "num", 1, "%"),
        ("vk_hl", "Vk HV-LV", "num", 1, "%"),
        ("vk_ml", "Vk MV-LV", "num", 1, "%"),
        ("vkr_hm", "Vkr HV-MV", "num", 2, "%"),
        ("vkr_hl", "Vkr HV-LV", "num", 2, "%"),
        ("vkr_ml", "Vkr MV-LV", "num", 2, "%"),
        ("—", "Tap", "head", 0, ""),
        ("tap_pos", "Posisi tap", "num", 0, ""),
        ("tap_min", "Tap minimum", "num", 0, ""),
        ("tap_max", "Tap maksimum", "num", 0, ""),
        ("tap_neutral", "Tap netral", "num", 0, ""),
        ("tap_step", "Langkah tap", "num", 2, "%"),
        ("—", "Hubung singkat", "head", 0, ""),
        ("vg", "Vector group", "group", 0, ""),
        ("vk0_hm", "Vk0 HV-MV", "num", 1, "%"),
        ("vk0_hl", "Vk0 HV-LV", "num", 1, "%"),
        ("vk0_ml", "Vk0 MV-LV", "num", 1, "%"),
        ("vkr0_hm", "Vkr0 HV-MV", "num", 2, "%"),
        ("vkr0_hl", "Vkr0 HV-LV", "num", 2, "%"),
        ("vkr0_ml", "Vkr0 MV-LV", "num", 2, "%"),
        ("—", "Pentanahan netral", "head", 0, ""),
        ("rn_hv", "Rn HV", "num", 2, "Ω"),
        ("xn_hv", "Xn HV", "num", 2, "Ω"),
        ("rn_mv", "Rn MV", "num", 2, "Ω"),
        ("xn_mv", "Xn MV", "num", 2, "Ω"),
        ("rn_lv", "Rn LV", "num", 2, "Ω"),
        ("xn_lv", "Xn LV", "num", 2, "Ω"),
    ),
    "switch": (
        ("nm", "Nama", "txt", 0, ""),
        ("et", "Jenis", "chips", 0, ""),
        ("b", "Ujung kedua", "chips", 0, ""),  # bus (bus-bus) atau saluran/trafo pada bus a (bus-cabang)
        ("closed", "Status", "chips", 0, ""),
        ("cod", "COD", "num", 0, "tahun"),
    ),
    "gen": (
        ("nm", "Nama", "txt", 0, ""),
        ("tp", "Jenis", "chips", 0, ""),
        ("mw", "Kapasitas", "num", 0, "MW"),
        ("cod", "COD", "num", 0, "tahun"),
        ("ret", "Pensiun", "num", 0, "tahun"),
        ("—", "Operasi", "head", 0, ""),
        ("p", "Daya aktif (P)", "num", 1, "MW"),
        ("vset", "Setelan tegangan", "num", 3, "pu"),
        ("qmin", "Q minimum", "num", 1, "Mvar"),
        ("qmax", "Q maksimum", "num", 1, "Mvar"),
        ("slack_w", "Bobot slack terdistribusi", "num", 2, ""),
        ("prof", "Profil", "pick", 0, ""),
        # baris yang tidak berlaku untuk jenisnya disembunyikan (`_shown`); judul berkunci ikut disembunyikan
        ("h_bess", "BESS", "head", 0, ""),
        ("bs_mode", "Strategi BESS", "group", 0, ""),
        ("e_mwh", "Kapasitas energi", "num", 1, "MWh"),
        ("eff", "Efisiensi bolak-balik", "num", 2, ""),
        ("soc_min", "SOC minimum", "num", 2, ""),
        ("soc_max", "SOC maksimum", "num", 2, ""),
        ("soc0", "SOC awal", "num", 2, ""),
        ("ps_target", "Target pangkas puncak", "num", 1, "MW"),
        ("vf_target", "Target isi lembah", "num", 1, "MW"),
        ("ps_branch", "Cabang target", "pick", 0, ""),
        ("h_q", "Daya reaktif", "head", 0, ""),
        ("q_mode", "Mode Q", "group", 0, ""),
        ("pf_g", "Faktor daya (+ memberi Q)", "num", 2, ""),
        ("qv_v1", "Q(V) V1", "num", 3, "pu"),
        ("qv_v2", "Q(V) V2", "num", 3, "pu"),
        ("qv_q", "Q(V) Q maks (× kapasitas)", "num", 2, ""),
        # "¤" pada satuan diganti mata uang model
        ("h_cost", "Biaya", "head", 0, ""),
        ("c0", "Biaya c0", "num", 2, "¤/jam"),
        ("c1", "Biaya c1", "num", 2, "¤/MWh"),
        ("c2", "Biaya c2", "num", 4, "¤/MW²h"),
        ("pmin", "P minimum", "num", 1, "MW"),
        ("ramp", "Laju naik/turun (%/menit)", "num", 2, ""),
        ("—", "Hubung singkat", "head", 0, ""),
        ("sn", "Daya pengenal (Sn)", "num", 1, "MVA"),
        ("xdss", 'Reaktansi subtransien X"d', "num", 2, "pu"),
        ("xr_g", 'X/R mesin (X"d/Ra)', "num", 1, ""),
        ("sk", 'Daya hubung singkat Sk"', "num", 0, "MVA"),
        ("k_sc", "Arus hubung singkat (k × In)", "num", 2, ""),
        ("sc_mode", "Mode hubung singkat inverter", "group", 0, ""),
        ("k_q", "Faktor arus reaktif k_q", "num", 2, ""),
        ("k2", "Faktor urutan negatif k2", "num", 2, ""),
    ),
    "load": (
        ("nm", "Nama", "txt", 0, ""),
        ("mw", "P (2026)", "num", 1, "MW"),
        ("pf", "Faktor daya", "num", 2, ""),
        ("q", "Q tetap (Mvar), kosong = dari faktor daya", "num", 2, ""),
        # aliran daya tak seimbang; ketiganya kosong = beban seimbang
        ("pa", "Fasa A", "num", 1, "%"),
        ("pb", "Fasa B", "num", 1, "%"),
        ("pc", "Fasa C", "num", 1, "%"),
        ("prof", "Profil", "pick", 0, ""),
        ("—", "Model beban", "head", 0, ""),
        ("zp", "Impedansi konstan", "num", 1, "%"),
        ("ip", "Arus konstan", "num", 1, "%"),
    ),
    "cap": (
        ("nm", "Nama", "txt", 0, ""),
        ("mvar", "Kapasitas", "num", 0, "Mvar"),
        ("cod", "COD", "num", 0, "tahun"),
        ("—", "Kendali", "head", 0, ""),
        ("steps", "Jumlah tingkat", "num", 0, ""),
        ("step", "Tingkat aktif", "num", 0, ""),
        ("ctrl", "Kendali tegangan otomatis", "chips", 0, ""),
        ("ctrl_vmin", "Pita bawah", "num", 3, "pu"),
        ("ctrl_vmax", "Pita atas", "num", 3, "pu"),
    ),
}


# isian yang dapat memiliki placeholder (panel memberinya kotak lebih lebar)
_GEN_DEFAULT_HINTS = {**BESS_DEFAULTS, **QV_DEFAULTS, "pf_g": PF_G_DEFAULT}
HINT_KEYS = frozenset(
    SC_POSITIVE_KEYS + SC_NONNEGATIVE_KEYS + ("e_mwh", "vf_target", *GEN_OPF_KEYS, *_GEN_DEFAULT_HINTS)
)


def _shown(kind: str, key: str, e) -> bool:
    """Isian pembangkit hanya tampil pada jenis yang datanya dipakai mesin."""
    if kind != "gen":
        return True
    if key == "prof":
        return e.tp != "bess" or e.bs_mode == "jadwal"
    if key in ("h_bess", "bs_mode", "e_mwh", "eff", "soc_min", "soc_max", "soc0"):
        return e.tp == "bess"
    if key in ("ps_target", "vf_target", "ps_branch"):
        return e.tp == "bess" and e.bs_mode == "pangkas"
    if key in ("h_cost", *GEN_OPF_KEYS):
        return e.tp != "bess"  # BESS tidak ikut OPF
    if key in ("h_q", "q_mode"):
        return e.tp in ("solar", "wind")
    if key == "pf_g":
        return e.tp in ("solar", "wind") and e.q_mode == "pf"
    if key in ("qv_v1", "qv_v2", "qv_q"):
        return e.tp in ("solar", "wind") and e.q_mode == "qv"
    from ..engine.typical import GRID_TYPES, INVERTER_TYPES

    inverter, grid = e.tp in INVERTER_TYPES, e.tp in GRID_TYPES
    if key in ("xdss", "xr_g"):
        return not (inverter or grid)
    if key == "sn":
        return not grid
    if key == "sk":
        return grid
    if key in ("k_sc", "sc_mode"):
        return inverter
    if key in ("k_q", "k2"):
        return inverter and e.sc_mode == "gridcode"
    return True


def _hint(kind: str, key: str, e, bm: dict) -> str:
    """Placeholder isian kosong: nilai yang akan dipakai mesin, dihitung dengan fungsi mesin itu sendiri (log pemakaian
    tipikalnya dibuang). Kosong bila datanya belum cukup untuk menghitungnya."""
    if key not in HINT_KEYS:
        return ""
    if key in _GEN_DEFAULT_HINTS:
        return f"bawaan {fm(_GEN_DEFAULT_HINTS[key], 2)}"
    if key == "e_mwh":
        return f"tipikal {fm(BESS_HOURS_TYPICAL * e.mw, 1)}" if pos(e.mw) else ""
    if key == "vf_target":
        return "bawaan = puncak"
    if kind == "gen" and key in GEN_OPF_KEYS:
        from ..engine.typical import gen_cost

        if key == "pmin":
            return "bawaan 0"
        if key == "ramp":
            from ..engine.typical import RAMP_FREE, RAMP_OTHER, RAMP_TYPICAL

            return "tanpa batas" if e.tp in RAMP_FREE else f"tipikal {fm(RAMP_TYPICAL.get(e.tp, RAMP_OTHER), 0)}"
        i = ("c0", "c1", "c2").index(key)
        return f"tipikal {fm(gen_cost(e)[0][i], 0)}"
    if key in ("c0", "k2"):
        return "bawaan 0"  # pilihan bawaan, bukan data peralatan tipikal
    from ..engine.convert import trafo_vkr
    from ..engine.pp_net import (
        grid_sk, inverter_k, line_zero, machine_sn, machine_xdss, trafo3_vkr, trafo3_zero, trafo_zero,
    )
    from ..engine.typical import K_Q_DEFAULT, TypicalLog, Typicals

    typ, log = Typicals(), TypicalLog()

    def tip(v, d: int) -> str:
        return f"tipikal {fm(v, d)}"

    if key == "r0":
        # line_zero menghitung R0 dan X0 sekaligus: besaran pasangannya yang belum ada diisi nol
        return tip(line_zero(replace(e, x=e.x if pos(e.x) else 0.0), typ, log)[0], 3) if r_ok(e.r) else ""
    if key == "x0":
        return tip(line_zero(replace(e, r=e.r if r_ok(e.r) else 0.0), typ, log)[1], 3) if pos(e.x) else ""
    if key.startswith("vk"):  # vk0*, vkr0*
        which, _, pair = key.partition("_")
        if kind == "trafo":
            if not pos(e.vk):
                return ""
            _vg, vk0, vkr0 = trafo_zero(e, trafo_vkr(e, typ)[0], typ, log)
        else:
            if not all(pos(getattr(e, f"vk_{p}")) for p in ("hm", "ml", "hl")):
                return ""
            v0, r0 = trafo3_zero(e, trafo3_vkr(e, typ, log), log)
            vk0, vkr0 = v0[pair], r0[pair]
        return tip(vk0, 1) if which == "vk0" else tip(vkr0, 2)
    if key == "sn":
        return tip(machine_sn(e, typ, log), 1) if pos(e.mw) else ""
    if key == "xdss":
        return tip(machine_xdss(e, typ, log), 2)
    if key == "xr_g":
        return tip(typ.gen_xr, 0)
    if key == "sk":
        b = bm.get(e.bus)
        return tip(grid_sk(e, b.kv, typ, log), 0) if b is not None and pos(b.kv) else ""
    if key == "k_sc":
        return tip(inverter_k(e, typ, log), 1)
    return tip(K_Q_DEFAULT, 0) if key == "k_q" else ""


def _group(kind: str, key: str, label: str, e, net: Network) -> ChipGroup:
    """Satu kelompok chip. Nilai model yang tidak ada di antara pilihan (mis. "YNd11" dengan angka jam, atau nilai
    tidak sah dari berkas) menjadi chip tambahan yang terpilih, supaya tetap terlihat."""
    val = getattr(e, key, None)
    if key == "vg" and val == "":
        val = None
    options = chip_options(kind, key, val, e, net)
    bad = False
    modes = {"sc_mode": SC_MODES, "bs_mode": BS_MODES, "q_mode": Q_MODES}
    if key in ("vg", *modes) and val is not None and all(val != v for v, _t in options):
        text = str(val)
        if key in modes:
            bad = val not in modes[key]
            text = f"{val} (tidak sah)" if bad else text
        else:
            bare = re.sub(r"\d+$", "", text.strip()).lower()
            bad = not (
                bare in (g.lower() for g in VECTOR_GROUPS) if kind == "trafo"
                else re.fullmatch(r"(?:(?:yn|y|d)\d*){3}", text.strip(), re.IGNORECASE)
            )
            text = f"{text} (tidak didukung)" if bad else text
        options = [*options, (val, text)]
    return ChipGroup(
        label, key, [(v, t, val is not None and same_kv(v, val) if key == "kv" else v == val) for v, t in options], bad
    )


def chip_options(kind: str, key: str, current=None, e=None, net: Optional[Network] = None) -> list:
    """Pilihan chip. `e` (elemen) dan `net` (model) hanya dibutuhkan pilihan yang bergantung pada elemen (bus kendali
    OLTC, ujung kedua saklar)."""
    if key == "kv":
        opts = [(v, f"{kv_text(v)} kV") for v in KVS]
        if current is not None and not any(same_kv(v, current) for v in KVS):
            opts.append((current, f"{kv_text(current)} kV"))  # tegangan di luar saran tetap tampil dan terpilih
        return opts
    if key == "tp" and kind == "bus":
        return [(v, v) for v in BUS_TYPES]
    if key == "cond":
        return [(c.id, c.name) for c in CONDUCTORS]
    if key == "ansi_rating":
        return [*ANSI_RATING_TEXT.items(), (None, "Kosong")]
    if key == "sc_mode":
        return [*SC_MODE_TEXT.items(), (None, "Kosong")]
    if key == "bs_mode":
        return [(None, "Tanpa"), *BS_MODE_TEXT.items()]
    if key == "q_mode":
        return [(None, "Tanpa"), *Q_MODE_TEXT.items()]
    if key == "vg":
        from ..engine.typical import Typicals

        t3 = kind == "trafo3"
        typical = Typicals().trafo3_vector_group if t3 else Typicals().trafo_vector_group
        return [(g, g) for g in (VECTOR_GROUPS3 if t3 else VECTOR_GROUPS)] + [(None, f"Kosong (tipikal {typical})")]
    if key == "tap_side":
        return [("hv", "Sisi tinggi"), ("lv", "Sisi rendah")]
    if key in ("oltc", "ctrl"):
        return [(True, "Ya"), (False, "Tidak")]
    if key == "ctrl_bus":
        return [(b, code(b)) for b in (e.a, e.b)] if e is not None else []
    if key == "tp" and kind == "gen":
        return [(t, GEN_TYPES[t]["n"]) for t in GEN_ORDER]
    if key == "et" and kind == "switch":
        return list(SWITCH_ET_TEXT.items())
    if key == "b" and kind == "switch":
        if e is None or net is None:
            return []
        return [(t, code(t) if e.et == "bb" else t) for t in switch_targets(net, e.a, e.et)]
    if key == "closed" and kind == "switch":
        return list(SWITCH_STATE_TEXT.items())
    return []


def profile_kind(kind: str, e) -> str:
    """Jenis profil yang sah untuk beban atau pembangkit itu."""
    if kind == "load":
        return "beban"
    return "bess" if e.tp == "bess" else "pembangkit"


def branch_targets(net: Network) -> dict:
    """{kunci: teks} cabang yang dapat dijadikan target pangkas puncak BESS."""
    return {**{f"line:{l.id}": f"Saluran {l.id}" for l in net.lines},
            **{f"trafo:{t.id}": f"Trafo {t.id}" for t in net.trafos}}


def _branch_pick(net: Network, key: str, label: str, e) -> FieldRow:
    options = [(None, "Beban pulau"), *branch_targets(net).items()]
    val = getattr(e, key)
    bad = val is not None and all(val != v for v, _t in options)
    if bad:
        options.append((val, f"{val} (tidak dikenal)"))
    return FieldRow(label, "", val or "", key, "pick", bad=bad, options=tuple(options))


def _profile_pick(net: Network, kind: str, key: str, label: str, e) -> FieldRow:
    """Daftar pilihan profil: bawaan elemen, profil model, lalu profil tipikal, hanya yang jenisnya cocok. Id yang
    tidak dikenal atau jenisnya tidak cocok tetap tampil sebagai pilihan terpilih dan ditandai."""
    want = profile_kind(kind, e)
    # bawaan = penugasan elemen ini bila isiannya kosong
    default = assigned(net, kind, replace(e, **{key: None}))[0]
    p = lookup(net, default) if default else None
    if p is None:
        name = "tanpa profil"
    else:
        name = f"{p.nm} tipikal" if default in TYPICAL else p.nm
    options = [(None, f"Bawaan ({name})")]
    options += [(pid, q.nm) for source in (net.profiles or {}, TYPICAL) for pid, q in source.items() if q.kind == want]
    val = getattr(e, key)
    bad = val is not None and all(val != v for v, _t in options)
    if bad:
        options.append((val, f"{val} (tidak dikenal)"))
    return FieldRow(label, "", val or "", key, "pick", bad=bad, options=tuple(options))


def describe(net: Network, kind: str, e, ctx: Ctx) -> Description:
    bm = ctx.bm
    year, gf = ctx.year, ctx.gf
    st = status_of(kind, e, ctx)
    if kind == "bus":
        title = f"Bus {code(e.id)}"
        sub = f"{e.nm} · {kv_text(e.kv)} kV"
    else:
        nm = getattr(e, "nm", None)
        title = f"{KIND_NAME[kind]} " + (nm if nm and kind != "line" else e.id)
        sub = f"{code(e.a)}–{code(e.b)} · {kv_text(e.kv)} kV · {e.id}" if kind == "line" else e.id

    chips, fields = [], []
    for key, label, fk, d, unit in SPEC[kind]:
        if fk == "head":
            if key == "—" or _shown(kind, key, e):
                fields.append(FieldRow(label, "", "", "", "head"))
            continue
        if not _shown(kind, key, e):
            continue
        val = getattr(e, key, None)
        if fk in ("chips", "group"):
            g = _group(kind, key, label, e, net)
            chips.append(g)
            if fk == "group":
                fields.append(FieldRow(label, "", "", key, "chips", bad=g.bad))
            continue
        if fk == "pick":
            fields.append(_branch_pick(net, key, label, e) if key == "ps_branch" else
                          _profile_pick(net, kind, key, label, e))
            continue
        bad = fk == "num" and value_bad(key, val, e)
        unit = unit.replace("¤", net.currency)
        if fk == "txt":
            fields.append(FieldRow(label, unit, "" if val is None else str(val), key, "txt", wide=True, bad=bad))
        else:
            yr = key in ("cod", "ret")
            try:
                hint = _hint(kind, key, e, bm) if val is None else ""
            except (TypeError, ValueError):  # isian pendamping bukan angka (berkas rusak): tanpa placeholder
                hint = ""
            fields.append(FieldRow(label, unit, fm_i(val, d, yr), key, "num", d, bad, year_field=yr, hint=hint))

    related = []
    n_spec = len(fields)

    def rl(k, i, text, sub_):
        related.append(Related(k, i, text, sub_))

    def ro(label, value, unit=""):
        fields.append(FieldRow(label, unit, value))

    if kind == "bus":
        ro("Lokasi", f"{fm(e.lat, 2)}; {fm(e.lon, 2)}")
        ro("Bus pada GI ini", str(sum(1 for b in net.buses if b.site == e.site)))
        for l in net.lines:
            if e.id in (l.a, l.b):
                rl("line", l.id, f"Saluran {l.id} ke {code(l.b if l.a == e.id else l.a)}", f"{kv_text(l.kv)} kV · {fm(l.len, 0)} km")
        for t in net.trafos:
            if e.id in (t.a, t.b):
                rl("trafo", t.id, f"Trafo {t.id} ke {code(t.b if t.a == e.id else t.a)}", f"{fm(t.mva, 0)} MVA")
        for t in net.trafo3s:
            if e.id in (t.hv, t.mv, t.lv):
                rl("trafo3", t.id, f"Trafo 3 belitan {t.id}", "/".join(code(b) for b in (t.hv, t.mv, t.lv)))
        for s in net.switches:
            if s.a == e.id or (s.et == "bb" and s.b == e.id):
                other = (s.a if s.b == e.id else s.b) if s.et == "bb" else s.b
                rl("switch", s.id, f"Saklar {s.id} ke {code(other) if s.et == 'bb' else other}", SWITCH_STATE_TEXT[bool(s.closed)])
        for g in [g for g in net.gens if g.bus == e.id][:8]:
            rl("gen", g.id, g.nm, f"{GEN_TYPES[g.tp]['n']} · {fm(g.mw, 0)} MW · COD {g.cod}")
        for d in net.loads:
            if d.bus == e.id:
                rl("load", d.id, d.nm, f"{fm(num(d.mw) * gf, 0)} MW")
        for c in net.caps:
            if c.bus == e.id:
                rl("cap", c.id, c.nm, f"{fm(c.mvar, 0)} Mvar")
    elif kind == "line":
        A, B = bm.get(e.a), bm.get(e.b)
        r, x, ln = e.r or 0, e.x or 0, e.len or 0
        z = ln * math.sqrt(r**2 + x**2)
        xpu = x * ln * 100 / (e.kv * e.kv)
        ro("Impedansi total", fm(z, 2) if r_ok(e.r) and pos(e.x) else "belum lengkap", "Ω")
        ro("X (basis 100 MVA)", fm(xpu, 4) if pos(e.x) else "belum lengkap", "pu")
        ro("Sirkuit", str(e.ckt))
        km = line_route_km(e, bm, site_coords(net, {A.site, B.site})) if A and B else None
        ro("Panjang rute" if e.route else "Jarak lurus GI", fm(km, 1) if km is not None else "–", "km")
        if A:
            rl("bus", A.id, f"Bus asal {code(A.id)}", f"{A.nm} · {kv_text(A.kv)} kV")
        if B:
            rl("bus", B.id, f"Bus tujuan {code(B.id)}", f"{B.nm} · {kv_text(B.kv)} kV")
    elif kind == "trafo":
        A, B = bm.get(e.a), bm.get(e.b)
        ro("Rasio tegangan", f"{kv_text(A.kv)}/{kv_text(B.kv)}" if A and B else "–", "kV")
        ro("X (basis 100 MVA)", fm(e.vk / 100 * 100 / e.mva, 4) if pos(e.mva) and e.vk is not None else "–", "pu")
        if A:
            rl("bus", A.id, f"Sisi tinggi {code(A.id)}", f"{A.nm} · {kv_text(A.kv)} kV")
        if B:
            rl("bus", B.id, f"Sisi rendah {code(B.id)}", f"{B.nm} · {kv_text(B.kv)} kV")
    elif kind == "trafo3":
        ro("Rasio tegangan", _t3_kv(e, ctx), "kV")
        for side, b in (("HV", e.hv), ("MV", e.mv), ("LV", e.lv)):
            B = bm.get(b)
            if B:
                rl("bus", B.id, f"Sisi {side} {code(B.id)}", f"{B.nm} · {kv_text(B.kv)} kV")
    elif kind == "switch":
        A = bm.get(e.a)
        if A:
            rl("bus", A.id, f"Bus {code(A.id)}", f"{A.nm} · {kv_text(A.kv)} kV")
        if e.et == "bb":
            B = bm.get(e.b)
            if B:
                rl("bus", B.id, f"Bus {code(B.id)}", f"{B.nm} · {kv_text(B.kv)} kV")
        else:
            for k, br in net.links():
                if br.id == e.b:
                    rl(k, br.id, f"{KIND_NAME[k]} {br.id}", f"{code(br.a)}–{code(br.b)}")
                    break
    else:
        B = bm.get(e.bus)
        if kind == "load":
            ro(f"P pada varian {year}", fm(num(e.mw) * gf, 1), "MW")
            ro(f"Q pada varian {year}", fm(load_q(e, gf), 1), "Mvar")
        if kind == "gen":
            ro(f"Status pada {year}", STATUS_TEXT[st])
        if B:
            rl("bus", B.id, f"Terpasang pada {code(B.id)}", f"{B.nm} · {kv_text(B.kv)} kV")

    # baris baca-saja tidak boleh terbaca sebagai bagian kelompok isian terakhir (mis. "Hubung singkat")
    if len(fields) > n_spec and any(f.kind == "head" for f in fields[:n_spec]):
        fields.insert(n_spec, FieldRow("Ringkasan", "", "", "", "head"))

    return Description(
        kind, e.id, title, sub, STATUS_BADGE[st], STATUS_TEXT[st], chips, fields, related, f"Hapus {KIND_NAME[kind].lower()}"
    )


# ---------------------------------------------------------------- pohon model dan ringkasan
@dataclass
class TreeLeaf:
    kind: str
    id: str
    text: str
    tag: str
    status: str
    planned: bool


def _tree_text(kind: str, e) -> str:
    if kind == "bus":
        return e.nm
    if kind == "line":
        return f"{code(e.a)}–{code(e.b)} {kv_text(e.kv)} kV"
    return e.nm


def _tree_tag(kind: str, e, ctx: Ctx) -> str:
    if kind == "bus":
        return code(e.id)
    if kind in ("line", "trafo", "trafo3", "switch"):
        return e.id
    if kind == "gen":
        return f"{fm(e.mw, 0)} MW"
    if kind == "load":
        return f"{fm(num(e.mw) * ctx.gf, 0)} MW"
    return f"{fm(e.mvar, 0)} Mvar"


def tree_groups(net: Network, ctx: Ctx, query: str = "") -> list:
    """[(jenis, nama, [TreeLeaf])] untuk pohon model; pencarian menyaring teks, kode, dan tag."""
    q = query.strip().lower()
    out = []
    for kind in KIND_ORDER:
        if kind in OPTIONAL_KINDS and not net.collection(kind):
            continue  # grup saklar dan trafo tiga belitan hanya tampil bila modelnya punya
        leaves = []
        for e in net.collection(kind):
            text, tag = _tree_text(kind, e), _tree_tag(kind, e, ctx)
            if q and q not in f"{text} {e.id} {tag}".lower():
                continue
            st = status_of(kind, e, ctx)
            leaves.append(TreeLeaf(kind, e.id, text, tag, st, st in ("plan", "ret")))
        out.append((kind, KIND_NAME[kind], leaves))
    return out


def summary_cards(net: Network, ctx: Ctx, n_alarm: int, n_caution: int) -> list:
    """Empat kartu RINGKASAN MODEL: (label, nilai, satuan, status, penanda, petunjuk)."""
    year, gf = ctx.year, ctx.gf
    gen_mw = sum(num(g.mw) for g in net.gens if in_service(g, year))
    load_mw = sum(num(d.mw) * gf for d in net.loads)
    km = sum(num(l.len) for l in net.lines)
    bad = n_alarm + n_caution
    return [
        ("Bus", str(len(net.buses)), "", "ok", "Model", f"{sum(1 for b in net.buses if b.cod <= year)} beroperasi"),
        ("Saluran", fm(km, 0), "km", "ok", "Model", f"{len(net.lines)} ruas, {len(net.trafos)} trafo"),
        ("Pembangkit", fm(gen_mw, 0), "MW", "ok", "Beroperasi", f"Beban puncak {fm(load_mw, 0)} MW"),
        (
            "Validasi",
            str(bad),
            "temuan",
            "alarm" if n_alarm else ("caution" if n_caution else "ok"),
            "Galat" if n_alarm else ("Waspada" if n_caution else "Valid"),
            f"{n_alarm} galat, {n_caution} peringatan",
        ),
    ]

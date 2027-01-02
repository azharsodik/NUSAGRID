"""Ekspor hasil hubung singkat, gangguan satu titik, aliran daya tak seimbang, deret waktu, kapasitas tampung, OPF, dan
VVO ke Excel dan CSV, tanpa Qt.

Aturannya sama dengan engine.export (aliran daya): tabel disusun dulu sebagai data supaya dapat diuji, setiap bus
atau cabang model mendapat satu baris (yang tanpa hasil diberi keterangan), angka disimpan sebagai bilangan, dan hasil
yang tidak lagi sesuai model ditolak dengan StaleResultError.
"""
from __future__ import annotations

import cmath
import contextlib
import csv
import datetime as _dt
import math
import os

from .. import __version__
from ..core.constants import BS_MODE_TEXT, DISCLAIMER, GEN_ORDER, GEN_TYPES
from ..core.model import SC_MODE_TEXT
from ..core.profiles import hour_label, lookup
from ..core.topology import reduce
from ..fmt import code, fm, kv_text
from .export import (
    ISSUE_COLS, KV, RESULT_STATUS_TEXT, SEVERITY_TEXT, RCol, RTable, StaleResultError, _issue_rows, _r, csv_num,
    result_csv_name, write_workbook,
)
from .hosting import CRIT_TEXT, KIND_TEXT, KINDS, SC, STEP, V_HIGH, V_LOW, element_text
from .postprocess import model_hash, status_loading, status_voltage
from .present import STATUS_WORD
from .present_study import (
    FAULT_LONG,
    OPF_AT_TEXT,
    OPF_BINDING_TEXT,
    OPF_SOLVED,
    OPF_STATUS_WORD,
    VVO_KIND_ND,
    VVO_KIND_TEXT,
    VVO_KIND_UNIT,
    delta_circulating,
    fault_basis_rows,
    fault_cards,
    fault_end_label,
    fault_headline,
    fault_point_rows,
    no_duty_text,
    opf_bus_rows,
    opf_element,
    opf_period_summary,
    opf_period_tables,
    sc_basis_rows,
    sc_cards,
    sc_headline,
    sc_standard,
    ts_bess_rows,
    ts_crosscheck_text,
    ts_ctrl_rows,
    ts_curt_rows,
    ts_headline,
    ub_basis_rows,
    ub_cards,
    ub_headline,
    ub_island_rows,
    ub_phase_rows,
    vvo_summary,
)
from .schema import Limits

PHASE = ("A", "B", "C")


def check_current(res, net) -> None:
    if res is None:
        raise StaleResultError("Belum ada hasil.")
    if res.meta.get("model_hash") != model_hash(net):
        raise StaleResultError("Model berubah sejak hasil ini dihitung. Hitung ulang sebelum mengekspor.")


def _findings(res, kind: str, ident: str) -> str:
    return ", ".join(sorted({i.rule for i in res.issues if i.k == kind and i.id == ident}))


def _card_rows(cards: list) -> list:
    out = []
    for label, value, unit, _s, word, hint in cards:
        if value == "–":
            head = word
        elif word == "Informasi":
            head = f"{value} {unit}"
        else:
            head = f"{value} {unit}, {word.lower()}"
        out.append((label, f"{head} ({hint})" if hint else head))
    return out


def _tail(res, basis: list) -> list:
    rows = [("", "")] + [(label, value) for label, value, _mono in basis]
    rows += [("", "")] + [("Asumsi" if n == 0 else "", a) for n, a in enumerate(res.meta.get("assumptions", []))]
    rows += [
        ("", ""),
        ("Diekspor", _dt.datetime.now().strftime("%d-%m-%Y %H:%M")),
        ("Aplikasi", f"NUSAGRID {__version__} (fondasi)"),
        ("Catatan", DISCLAIMER),
    ]
    return rows


def _head(res, title: str, variant_name: str) -> list:
    return [
        ("Proyek", title or "Model jaringan"),
        ("Varian", f"{variant_name} ({res.year})" if variant_name else str(res.year)),
    ]


# ------------------------------------------------------------------ inverter
INVERTER_COLS = (
    RCol("Mode hubung singkat", None, 30), RCol("k (× In)", 2, 9), RCol("k_q grid code", 2, 10),
    RCol("k2 urutan negatif", 2, 11), RCol("Nilai tipikal", None, 34),
)


def _inverter_values(res, gen: str) -> tuple:
    """Isi `INVERTER_COLS` pembangkit `gen`: nilai inverter yang dipakai mesin (kosong bila bukan inverter) dan semua
    data pembangkit itu yang memakai nilai tipikal (sama dengan SC01, juga mesin sinkron dan jaringan luar)."""
    typical = ", ".join(f for u in res.typical if u.kind == "gen" and u.id == gen for f in u.fields)
    info = res.meta.get("inverters", {}).get(gen)
    if info is None:
        return ("", None, None, None, typical)
    return (SC_MODE_TEXT[info["mode"]], _r(info["k"], 2), _r(info["k_q"], 2), _r(info["k2"], 2), typical)


def _inverter_table(res, net) -> list:
    """Lembar "Sumber" hasil semua bus: inverter yang dihitung beserta data yang dipakai; kosong tanpa inverter."""
    used = res.meta.get("inverters", {})
    # kasus minimum IEC tidak memuat inverter, jadi yang tercatat hanya dipakai jaringan ANSI (selalu kasus maksimum)
    note = "Hanya dipakai hasil ANSI; kasus minimum IEC tanpa inverter" if res.case == "min" else ""
    rows = tuple((g.id, g.nm, code(g.bus)) + _inverter_values(res, g.id) + (note,) for g in net.gens if g.id in used)
    cols = ((RCol("Kode", None, 10), RCol("Nama", None, 30), RCol("Bus", None, 8)) + INVERTER_COLS
            + (RCol("Keterangan", None, 50),))
    return [RTable("Sumber", cols, rows)] if rows else []


# ------------------------------------------------------------------ hubung singkat
def _sc_note(b, std: str) -> str:
    """Keterangan tugas pemutus bus `b`: kosong bila dinilai, selain itu sebabnya (teks sama dengan panel)."""
    return "" if b.duties else no_duty_text(b, std)


def _worst(b) -> str:
    return max(b.duties, key=lambda k: b.duties[k]) if b.duties else ""


def sc_tables(res, net) -> list:
    check_current(res, net)
    std = sc_standard(res)
    cols = [RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", KV, 10), RCol("Pulau", 0, 7)]
    for f in res.faults:
        cols.append(RCol(f'Ik" {FAULT_LONG[f]} (kA)', 3, 12))
    cols += [
        RCol('Sk" 3 fasa (MVA)', 1, 11), RCol("ip (kA)", 3, 10), RCol("Ith (kA)", 3, 10),
        RCol("Ib (kA)", 3, 10), RCol("idc (kA)", 3, 10), RCol("Ib asimetris (kA)", 3, 12), RCol("tmin (s)", 3, 9),
        RCol("Kapasitas pemutus (kA)", 1, 12), RCol("Rating puncak (kA)", 1, 11),
        RCol("Tugas penentu", None, 13), RCol("Beban pemutus (%)", 1, 11), RCol("Status", None, 10),
        RCol("Temuan", None, 10), RCol("Keterangan", None, 40),
    ]
    rows = []
    unsolved = set(res.unsolved_buses)
    for e in net.buses:
        b = res.buses.get(e.id)
        f = _findings(res, "bus", e.id)
        if b is None:
            why = "Pulau tanpa sumber atau perhitungan gagal" if e.id in unsolved else "Tidak beroperasi pada varian ini"
            rows.append((code(e.id), e.nm, e.kv, None) + (None,) * len(res.faults) + (None,) * 7
                        + (_r(e.ib, 1), _r(e.ib_peak, 1), "", None, "", f, why))
            continue
        rows.append(
            (code(e.id), e.nm, e.kv, b.island + 1)
            + tuple(_r(b.ikss_ka.get(x), 3) for x in res.faults)
            + (_r(b.skss_mva, 1), _r(b.ip_ka, 3), _r(b.ith_ka, 3),
               _r(b.ib_sym_ka, 3), _r(b.idc_ka, 3), _r(b.ib_asym_ka, 3), _r(b.tmin_s, 3),
               _r(b.ib_ka, 1), _r(e.ib_peak, 1), _worst(b), _r(b.duty_pct, 1), STATUS_WORD[b.status], f,
               _sc_note(b, std))
        )
    tables = [RTable("Bus", tuple(cols), tuple(rows))]
    if std == "ansi":
        tables.append(_ansi_table(res, net))
    tables += _inverter_table(res, net)
    return tables + [RTable("Temuan", ISSUE_COLS, _issue_rows(res))]


def _ansi_table(res, net) -> RTable:
    """Lembar ANSI: semua field AnsiBus, rating, dan tugas pemutus ANSI per bus model."""
    cols = (
        RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", KV, 10), RCol("Pulau", 0, 7),
        RCol("X (ohm)", 4, 10), RCol("R (ohm)", 4, 10), RCol("X/R", 2, 8), RCol("Isym (kA)", 3, 10),
        RCol("First-cycle asimetris (kA)", 3, 13), RCol("Puncak first-cycle (kA)", 3, 12),
        RCol("Siklus pisah kontak", 2, 10), RCol("Rating", None, 14), RCol("MF", 4, 8),
        RCol("I interrupting (kA)", 3, 12), RCol("NACD", 3, 8),
        RCol("Kapasitas pemutus (kA)", 1, 12), RCol("Rating puncak (kA)", 1, 11),
        RCol("Tugas interrupting (%)", 1, 12), RCol("Tugas first-cycle (%)", 1, 12), RCol("Tugas penentu", None, 13),
        RCol("Status", None, 10), RCol("Temuan", None, 10), RCol("Keterangan", None, 40),
    )
    unsolved = set(res.unsolved_buses)
    rows = []
    for e in net.buses:
        b = res.buses.get(e.id)
        f = _findings(res, "bus", e.id)
        a = None if b is None else b.ansi
        if a is None:
            if b is None:
                why = ("Pulau tanpa sumber atau perhitungan gagal" if e.id in unsolved
                       else "Tidak beroperasi pada varian ini")
            else:
                why = no_duty_text(b, "ansi")
            status = "" if b is None else STATUS_WORD[b.status]
            rows.append((code(e.id), e.nm, e.kv, None if b is None else b.island + 1) + (None,) * 7 + ("",)
                        + (None,) * 3 + (_r(e.ib, 1), _r(e.ib_peak, 1), None, None, "", status, f, why))
            continue
        notes = []
        if not math.isfinite(a.xr):
            notes.append("X/R tak hingga (R = 0), faktor pada batasnya")
        if a.lv:
            notes.append("≤ 1 kV: MF C37.13 pada arus first-cycle")
        note = _sc_note(b, "ansi")
        if note:
            notes.append(note)
        rows.append(
            (code(e.id), e.nm, e.kv, b.island + 1, _r(a.x_ohm, 4), _r(a.r_ohm, 4),
             _r(a.xr, 2) if math.isfinite(a.xr) else None, _r(a.i_sym_ka, 3), _r(a.i_fc_asym_ka, 3),
             _r(a.i_peak_ka, 3), _r(a.cycles, 2), "C37.13 ≤ 1 kV" if a.lv else a.rating, _r(a.mf, 4),
             _r(a.i_int_ka, 3), _r(a.nacd, 3), _r(e.ib, 1), _r(e.ib_peak, 1),
             _r(b.duties.get("interrupting"), 1), _r(b.duties.get("first-cycle"), 1), _worst(b),
             STATUS_WORD[b.status], f, "; ".join(notes))
        )
    return RTable("ANSI", cols, tuple(rows))


def sc_summary(res, title: str = "", variant_name: str = "") -> list:
    rows = _head(res, title, variant_name) + [
        ("Status hasil", RESULT_STATUS_TEXT.get(res.status, res.status)),
        ("Ringkasan", sc_headline(res)),
        ("", ""),
    ]
    rows += _card_rows(sc_cards(res))
    return rows + _tail(res, sc_basis_rows(res))


def export_sc_workbook(res, net, path: str, title: str = "", variant_name: str = "") -> None:
    tables = sc_tables(res, net)
    head = "NUSAGRID: hasil hubung singkat IEC 60909"
    if sc_standard(res) == "ansi":
        head += " dan ANSI/IEEE C37 (pendekatan)"
    write_workbook(path, head, sc_summary(res, title, variant_name), tables)


# ------------------------------------------------------------------ gangguan satu titik
def _polar(x, nd: int = 4) -> tuple:
    """(besar, sudut derajat); sudut kosong bila besarnya nol (sudut derau tidak bermakna)."""
    mag = abs(x)
    return _r(mag, nd), (None if mag < 1e-6 else _r(math.degrees(cmath.phase(x)), 2))


def _phasor_cols(names: tuple, unit: str) -> tuple:
    out = []
    for n in names:
        out += [RCol(f"{n} ({unit})", 4, 10), RCol(f"Sudut {n} (°)", 2, 11)]
    return tuple(out)


def fault_tables(res, net) -> list:
    check_current(res, net)
    br_cols = (
        (RCol("ID", None, 8), RCol("Jenis", None, 15), RCol("Nama", None, 22), RCol("Sirkuit", None, 10),
         RCol("Belitan", None, 9), RCol("Ujung", None, 24))
        + _phasor_cols(("Ia", "Ib", "Ic", "3I0"), "kA")
        + (RCol("Temuan", None, 10), RCol("Keterangan", None, 40))
    )
    names = {"line": "Saluran", "trafo": "Trafo", "trafo3": "Trafo 3 belitan"}
    faulted = {(r.kind, r.id) for r in res.branches if r.circuit}
    br_rows = []
    for r in res.branches:
        circuit = str(r.circuit) if r.circuit else ("sehat" if (r.kind, r.id) in faulted else "")
        for n, end in enumerate(r.ends):
            values = tuple(v for x in (*end.i_abc_ka, end.i0x3_ka) for v in _polar(x))
            note = "Arus sirkulasi belitan delta" if n == 1 and delta_circulating(r) else ""
            br_rows.append((r.id, names[r.kind], r.name, circuit, r.winding.upper(), fault_end_label(r, n))
                           + values + (_findings(res, r.kind, r.id), note))
    solved = {(r.kind, r.id) for r in res.branches}
    for kind in names:
        for e in net.collection(kind):
            if (kind, e.id) not in solved:
                nm = e.id if kind == "line" else e.nm
                br_rows.append((e.id, names[kind], nm, "", "", "") + (None,) * 8
                               + (_findings(res, kind, e.id), "Tidak dihitung pada gangguan ini"))

    point_cols = (RCol("Arus", None, 10), RCol("Besar (kA)", 4, 12), RCol("Sudut (°)", 2, 12))
    point_rows = tuple((n, _r(mag, 4), None if ang is None else _r(ang, 2)) for n, mag, ang in fault_point_rows(res))

    src_cols = (
        (RCol("Kode", None, 10), RCol("Nama", None, 30)) + INVERTER_COLS + _phasor_cols(("Ia", "Ib", "Ic"), "kA")
        + tuple(RCol(f"I{n} (kA)", 4, 10) for n in range(3)) + (RCol("I maks (kA)", 4, 11),)
    )
    src_rows = tuple(
        (s.gen, s.name) + _inverter_values(res, s.gen) + tuple(v for x in s.i_abc_ka for v in _polar(x))
        + tuple(_r(abs(x), 4) for x in s.i_seq_ka) + (_r(s.i_max_ka, 4),)
        for s in res.sources
    )

    v_cols = (
        (RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", KV, 10))
        + _phasor_cols(("Va", "Vb", "Vc"), "pu")
        + tuple(RCol(f"V{p.lower()} (kV)", 3, 10) for p in PHASE)  # fasa ke tanah: pu x Un / akar 3
        + (RCol("V min (pu)", 4, 10), RCol("Temuan", None, 10), RCol("Keterangan", None, 40))
    )
    v_rows = []
    for e in net.buses:
        b = res.buses.get(e.id)
        f = _findings(res, "bus", e.id)
        if b is None:
            v_rows.append((code(e.id), e.nm, e.kv) + (None,) * 10 + (f, "Di luar pulau titik gangguan atau tidak beroperasi"))
            continue
        kv = tuple(_r(abs(x) * float(e.kv) / math.sqrt(3), 3) for x in b.v_abc_pu)
        v_rows.append((code(e.id), e.nm, e.kv) + tuple(v for x in b.v_abc_pu for v in _polar(x)) + kv
                      + (_r(b.v_min_pu, 4), f, ""))
    basis = [(label, value) for label, value, _mono in fault_basis_rows(res)]
    basis += [("Asumsi", a) for a in res.meta.get("assumptions", [])]
    return [
        RTable("Arus gangguan", point_cols, point_rows),
        RTable("Cabang", br_cols, tuple(br_rows)),
        RTable("Sumber", src_cols, src_rows),
        RTable("Tegangan", v_cols, tuple(v_rows)),
        RTable("Temuan", ISSUE_COLS, _issue_rows(res)),
        RTable("Dasar perhitungan", (RCol("Butir", None, 26), RCol("Keterangan", None, 110)), tuple(basis)),
    ]


FAULT_STATUS_TEXT = {"ok": "Lengkap", "blocked": "Tidak dihitung", "failed": "Perhitungan gagal"}


def fault_summary(res, title: str = "", variant_name: str = "") -> list:
    rows = _head(res, title, variant_name) + [
        ("Status hasil", FAULT_STATUS_TEXT.get(res.status, res.status)),
        ("Ringkasan", fault_headline(res)),
        ("", ""),
    ]
    rows += _card_rows(fault_cards(res))
    return rows + _tail(res, fault_basis_rows(res))


def export_fault_workbook(res, net, path: str, title: str = "", variant_name: str = "") -> None:
    tables = fault_tables(res, net)
    write_workbook(path, "NUSAGRID: hasil gangguan satu titik IEC 60909", fault_summary(res, title, variant_name), tables)


# ------------------------------------------------------------------ tak seimbang
def ub_tables(res, net) -> list:
    check_current(res, net)
    bus_cols = (
        RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", KV, 10),
        RCol("Va (pu)", 4, 9), RCol("Vb (pu)", 4, 9), RCol("Vc (pu)", 4, 9),
        RCol("Sudut a (°)", 2, 9), RCol("Sudut b (°)", 2, 9), RCol("Sudut c (°)", 2, 9),
        RCol("VUF (%)", 3, 9), RCol("Status", None, 10), RCol("Temuan", None, 10), RCol("Keterangan", None, 40),
    )
    unsolved = set(res.unsolved_buses)
    bus_rows = []
    for e in net.buses:
        b = res.buses.get(e.id)
        f = _findings(res, "bus", e.id)
        if b is None:
            why = "Pulau tidak terhitung" if e.id in unsolved else "Tidak dihitung pada varian ini"
            bus_rows.append((code(e.id), e.nm, e.kv) + (None,) * 7 + ("", f, why))
            continue
        bus_rows.append(
            (code(e.id), e.nm, e.kv) + tuple(_r(v, 4) for v in b.vm_pu) + tuple(_r(v, 2) for v in b.va_deg)
            + (_r(b.vuf_pct, 3), STATUS_WORD[b.status], f, "")
        )
    br_cols = (
        RCol("ID", None, 8), RCol("Jenis", None, 9), RCol("Ujung a", None, 8), RCol("Ujung b", None, 8),
        RCol("Ia (kA)", 4, 9), RCol("Ib (kA)", 4, 9), RCol("Ic (kA)", 4, 9), RCol("In (kA)", 4, 9),
        RCol("Beban A (%)", 1, 10), RCol("Beban B (%)", 1, 10), RCol("Beban C (%)", 1, 10),
        RCol("Rugi (MW)", 3, 10), RCol("Status", None, 10), RCol("Temuan", None, 10), RCol("Keterangan", None, 40),
    )
    br_rows = []
    for kind in ("line", "trafo"):
        for e in net.collection(kind):
            br = res.branches.get(f"{kind}:{e.id}")
            f = _findings(res, kind, e.id)
            name = "Saluran" if kind == "line" else "Trafo"
            if br is None:
                br_rows.append((e.id, name, code(e.a), code(e.b)) + (None,) * 8 + ("", f, "Tidak dihitung pada varian ini"))
                continue
            load = tuple(_r(v, 1) for v in br.loading_pct) if br.rated else (None, None, None)
            br_rows.append(
                (e.id, name, code(br.a), code(br.b)) + tuple(_r(v, 4) for v in br.i_ka) + (_r(br.i_n_ka, 4),) + load
                + (_r(br.loss_mw, 3), STATUS_WORD[br.status] if br.rated else "Tanpa rating", f, "")
            )
    isl_cols = (RCol("Pulau", 0, 7), RCol("Jumlah bus", 0, 9), RCol("Bus", None, 30), RCol("Status", None, 16), RCol("Keterangan", None, 60))
    isl_rows = tuple(
        (r.number, len(isl["bus_ids"]), ", ".join(code(b) for b in isl["bus_ids"]), r.tone_label, r.detail)
        for r, isl in zip(ub_island_rows(res), res.islands)
    )
    return [
        RTable("Bus", bus_cols, tuple(bus_rows)),
        RTable("Cabang", br_cols, tuple(br_rows)),
        RTable("Pulau", isl_cols, isl_rows),
        RTable("Temuan", ISSUE_COLS, _issue_rows(res)),
    ]


def ub_summary(res, title: str = "", variant_name: str = "") -> list:
    rows = _head(res, title, variant_name) + [
        ("Tingkat beban", f"{fm(res.level * 100, 0)} % dari beban puncak varian"),
        ("Status hasil", RESULT_STATUS_TEXT.get(res.status, res.status)),
        ("Ringkasan", ub_headline(res)),
        ("", ""),
    ]
    rows += _card_rows(ub_cards(res))
    rows += [("", "")] + [(label, f"{value} {unit}") for label, value, unit in ub_phase_rows(res)]
    return rows + _tail(res, ub_basis_rows(res))


def export_ub_workbook(res, net, path: str, title: str = "", variant_name: str = "") -> None:
    tables = ub_tables(res, net)
    write_workbook(path, "NUSAGRID: hasil aliran daya tak seimbang", ub_summary(res, title, variant_name), tables)


# ------------------------------------------------------------------ deret waktu
_SOURCE_TEXT = {
    "elemen": "Isian elemen", "model": "Profil beban model", "tipikal": "Tipikal bawaan",
    "tidak-dikenal": "Pengganti (id tidak dikenal atau jenis tidak cocok)",
}


_TS_STATUS_TEXT = {"ok": "Lengkap", "warning": "Selesai dengan peringatan", "error": "Tidak lengkap, lihat temuan"}


# Surplus (energi negatif) di bawah ini dianggap galat pembulatan.
SURPLUS_TOL_MWH = 1e-6


def _ts_hour(res, h: int) -> tuple:
    return (h, hour_label(res.year, h))


def ts_tables(res, net) -> list:
    check_current(res, net)
    lim = Limits(**res.meta["options"]["limits"])
    bus_cols = (
        RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", KV, 10),
        RCol("Vmin (pu)", 4, 10), RCol("Jam ke- Vmin", 0, 10), RCol("Waktu Vmin", None, 18),
        RCol("Vmaks (pu)", 4, 10), RCol("Jam ke- Vmaks", 0, 10), RCol("Waktu Vmaks", None, 18),
        RCol("Jam di bawah batas", 0, 11), RCol("Jam di atas batas", 0, 11),
        RCol("Status", None, 10), RCol("Temuan", None, 10), RCol("Keterangan", None, 30),
    )
    bus_rows = []
    for e in net.buses:
        b = res.bus_stats.get(e.id)
        f = _findings(res, "bus", e.id)
        if b is None:
            bus_rows.append((code(e.id), e.nm, e.kv) + (None,) * 8 + ("", f, "Tanpa hasil"))
            continue
        status = max((status_voltage(b.vmin, lim), status_voltage(b.vmax, lim)), key=("ok", "caution", "alarm").index)
        bus_rows.append(
            (code(e.id), e.nm, e.kv, _r(b.vmin, 4), *_ts_hour(res, b.vmin_h), _r(b.vmax, 4), *_ts_hour(res, b.vmax_h),
             b.h_low, b.h_high, STATUS_WORD[status], f, "")
        )
    br_cols = (
        RCol("ID", None, 12), RCol("Jenis", None, 16), RCol("Ujung a", None, 8), RCol("Ujung b", None, 8),
        RCol("Pembebanan maks. (%)", 1, 12), RCol("Jam ke-", 0, 9), RCol("Waktu", None, 18),
        RCol("Jam di atas batas", 0, 11), RCol("Status", None, 10), RCol("Temuan", None, 10), RCol("Keterangan", None, 40),
    )
    branches = [
        (f"{kind}:{e.id}", e.id, "Saluran" if kind == "line" else "Trafo", code(e.a), code(e.b), kind, e.id)
        for kind in ("line", "trafo") for e in net.collection(kind)
    ]
    branches += [
        (f"trafo3:{t.id}:{side}", f"{t.id} ({side.upper()})", "Trafo 3 belitan", code(bus), t.id, "trafo3", t.id)
        for t in net.trafo3s for side, bus in (("hv", t.hv), ("mv", t.mv), ("lv", t.lv))
    ]
    br_rows = []
    for key, ident, name, a, b, kind, owner in branches:
        s = res.branch_stats.get(key)
        f = _findings(res, kind, owner)
        if s is None:
            br_rows.append((ident, name, a, b) + (None,) * 4 + ("", f, "Tanpa hasil atau tanpa rating"))
            continue
        br_rows.append(
            (ident, name, a, b, _r(s.max_pct, 1), *_ts_hour(res, s.max_h), s.h_over,
             STATUS_WORD[status_loading(s.max_pct, lim)], f, "")
        )
    e = res.energy
    produced = sum(e.gen_pos_mwh.values()) + e.rest_pos_mwh  # pembagi porsi: energi positif saja

    def energy_rows(ident, name, surplus_name, tp, bus, net_mwh, pos_mwh) -> list:
        """Baris pembangkitan (energi positif, berporsi) dan, bila ada, baris surplus (negatif, tanpa porsi)."""
        surplus = net_mwh - pos_mwh
        out = []
        if pos_mwh > 0 or surplus > -SURPLUS_TOL_MWH:
            share = _r(pos_mwh / produced * 100, 2) if produced > 0 else None
            out.append((ident, name, tp, bus, _r(pos_mwh, 3), share))
        if surplus <= -SURPLUS_TOL_MWH:
            out.append((ident, surplus_name, tp, bus, _r(surplus, 3), None))
        return out

    gen_cols = (
        RCol("ID", None, 10), RCol("Nama", None, 30), RCol("Jenis", None, 12), RCol("Bus", None, 8),
        RCol("Energi (MWh)", 3, 14), RCol("Porsi (%)", 2, 10),
    )
    gen_rows = []
    for g in net.gens:
        if g.id in e.gen_mwh:
            gen_rows += energy_rows(
                g.id, g.nm, f"{g.nm} (surplus diserap slack)", GEN_TYPES[g.tp]["n"] if g.tp in GEN_TYPES else g.tp,
                code(g.bus), e.gen_mwh[g.id], e.gen_pos_mwh[g.id],
            )
    gen_rows += energy_rows(
        "Slack/selisih", "P slack yang tidak dimiliki pembangkit", "Surplus diserap slack", "", "",
        e.rest_mwh, e.rest_pos_mwh,
    )
    gen_rows.append(("Total", "Neto", "", "", _r(sum(e.gen_mwh.values()) + e.rest_mwh, 3), None))
    prof_cols = (
        RCol("Jenis elemen", None, 12), RCol("ID", None, 10), RCol("Nama", None, 30), RCol("Profil", None, 18),
        RCol("Nama profil", None, 30), RCol("Sumber", None, 46),
    )
    names = {"load": {d.id: d.nm for d in net.loads}, "gen": {g.id: g.nm for g in net.gens}}
    prof_rows = []
    for key, (pid, source) in res.profiles.items():
        kind, ident = key.split(":", 1)
        p = lookup(net, pid)
        prof_rows.append((
            "Beban" if kind == "load" else "Pembangkit", ident, names[kind].get(ident, ""), pid,
            p.nm if p else "", _SOURCE_TEXT.get(source, source),
        ))
    tables = [
        RTable("Bus", bus_cols, tuple(bus_rows)),
        RTable("Cabang", br_cols, tuple(br_rows)),
        RTable("Energi pembangkit", gen_cols, tuple(gen_rows)),
        RTable("Profil dipakai", prof_cols, tuple(prof_rows)),
    ]
    if res.ctrl_keys:  # lembar Kendali hanya bila ada OLTC atau shunt terkendali yang dijalankan
        ctrl_cols = (
            RCol("Jenis", None, 14), RCol("ID", None, 10), RCol("Nama", None, 30), RCol("Posisi tercatat", 0, 11),
            RCol("Operasi", 0, 10), RCol("Posisi min.", 0, 10), RCol("Posisi maks.", 0, 10), RCol("Posisi akhir", 0, 10),
        )
        names = {"trafo": {t.id: t.nm for t in net.trafos}, "cap": {c.id: c.nm for c in net.caps}}
        ctrl_rows = tuple(
            ("Trafo OLTC" if kind == "trafo" else "Shunt terkendali", ident, names[kind].get(ident, ""), rec, ops, lo, hi,
             last)
            for _key, kind, ident, ops, lo, hi, last, rec in ts_ctrl_rows(res)
        )
        tables.append(RTable("Kendali", ctrl_cols, ctrl_rows))
    tables += _ts_stage3_tables(res, net)
    return tables + [
        RTable("Temuan", ISSUE_COLS, _issue_rows(res)),
        RTable("Asumsi", (RCol("No", 0, 6), RCol("Asumsi", None, 120)), tuple(enumerate(res.assumptions, 1))),
    ]


def _ts_stage3_tables(res, net) -> list:
    """Lembar "BESS" (BESS berstrategi) dan "Pembatasan" (PLTS/PLTB yang dibatasi), masing-masing hanya bila ada
    isinya."""
    gens = {g.id: g for g in net.gens}
    out = []
    rows = ts_bess_rows(res)
    if rows:
        cols = (
            RCol("ID", None, 10), RCol("Nama", None, 30), RCol("Bus", None, 8), RCol("Strategi", None, 16),
            RCol("Energi (MWh)", 3, 12), RCol("SOC min. dipakai", 2, 10), RCol("SOC maks. dipakai", 2, 10),
            RCol("SOC min. periode", 4, 11), RCol("SOC maks. periode", 4, 11), RCol("Energi dibuang (MWh)", 3, 14),
            RCol("Energi diisi (MWh)", 3, 14), RCol("Jam target tak tercapai", 0, 13), RCol("Keterangan", None, 40),
        )
        body = []
        for b, lim, lo, hi, out_mwh, in_mwh, short in rows:
            g = gens.get(b)
            e, smin, smax = lim if lim else (None, None, None)
            note = "" if lim else "Data BESS tidak sah atau tidak lengkap (TS10): diam 0 MW"
            body.append((
                b, g.nm if g else "", code(g.bus) if g else "", BS_MODE_TEXT.get(g.bs_mode, "") if g else "",
                _r(e, 3), smin, smax, _r(lo, 4), _r(hi, 4), _r(out_mwh, 3), _r(in_mwh, 3), short, note,
            ))
        out.append(RTable("BESS", cols, tuple(body)))
    rows = ts_curt_rows(res)
    if rows:
        cols = (
            RCol("ID", None, 10), RCol("Nama", None, 30), RCol("Jenis", None, 10), RCol("Bus", None, 8),
            RCol("Energi dibatasi (MWh)", 3, 14), RCol("Jam dibatasi", 0, 11), RCol("Alasan", None, 20),
        )
        body = []
        for gid, mwh, hours, why in rows:
            g = gens.get(gid)
            tp = (GEN_TYPES[g.tp]["n"] if g.tp in GEN_TYPES else g.tp) if g else ""
            body.append((gid, g.nm if g else "", tp, code(g.bus) if g else "", _r(mwh, 3), hours, ", ".join(why)))
        out.append(RTable("Pembatasan", cols, tuple(body)))
    return out


def ts_summary(res, title: str = "", variant_name: str = "") -> list:
    e = res.energy
    check = ts_crosscheck_text(res.meta.get("crosscheck"))
    check = check[0].lower() + check[1:]
    peak = "–" if e.peak_h is None else f"{fm(e.peak_mw, 1)} MW pada {hour_label(res.year, e.peak_h)} (jam ke-{fm(e.peak_h)})"
    loss = f"{fm(e.loss_mwh, 1)} MWh" + ("" if e.loss_pct is None else f" ({fm(e.loss_pct, 2)} % dari beban)")
    rows = _head(res, title, variant_name) + [
        ("Periode", f"{fm(res.hours)} jam mulai {hour_label(res.year, res.start)} (jam ke-{fm(res.start)})"),
        ("Status hasil", _TS_STATUS_TEXT.get(res.status, res.status)),
        ("Ringkasan", ts_headline(res)),
        ("", ""),
        ("Energi beban", f"{fm(e.load_mwh, 1)} MWh"),
        ("Rugi", loss),
        ("Porsi terbarukan", "–" if e.renewable_share is None else f"{fm(e.renewable_share * 100, 1)} %"),
        ("Beban puncak", peak),
        ("Jam gagal", fm(e.failed_hours)),
        ("", ""),
    ]
    order = sorted(e.type_mwh, key=lambda t: GEN_ORDER.index(t) if t in GEN_ORDER else len(GEN_ORDER))
    rows += [(f"Energi {GEN_TYPES[t]['n'] if t in GEN_TYPES else t} (neto)", f"{fm(e.type_mwh[t], 1)} MWh") for t in order]
    rows += [
        ("Energi slack/selisih (positif)", f"{fm(e.rest_pos_mwh, 1)} MWh"),
    ]
    if e.rest_mwh - e.rest_pos_mwh <= -SURPLUS_TOL_MWH:
        rows.append(("Surplus diserap slack", f"{fm(e.rest_pos_mwh - e.rest_mwh, 1)} MWh"))
    rows += [
        ("", ""),
        ("Cek silang", check),
        ("Diekspor", _dt.datetime.now().strftime("%d-%m-%Y %H:%M")),
        ("Aplikasi", f"NUSAGRID {__version__} (fondasi)"),
        ("Catatan", DISCLAIMER),
    ]
    return rows


def export_ts_workbook(res, net, path: str, title: str = "", variant_name: str = "") -> None:
    tables = ts_tables(res, net)
    write_workbook(path, "NUSAGRID: hasil deret waktu", ts_summary(res, title, variant_name), tables)


# ------------------------------------------------------------------ CSV deret penuh
def export_ts_csv(res, net, folder: str, base: str = "NUSAGRID", title: str = "", variant_name: str = "") -> list:
    """Deret per jam sebagai CSV, satu baris per jam: DeretJam, DeretTegangan, DeretPembebanan, DeretPembangkit, lalu
    bila ada isinya DeretKendali (posisi kendali), DeretSOC (SOC BESS berstrategi, 4 desimal), dan DeretPembatasan (MW
    dibatasi PLTS/PLTB yang pernah dibatasi, 3 desimal). Format sama dengan CSV hasil lain (titik koma, UTF-8 dengan BOM, koma
    desimal); nilai kosong (NaN) ditulis sebagai sel kosong. Berkas hanya memuat deret, sehingga `title` dan
    `variant_name` (bentuk sama dengan ekspor lain) tidak dipakai. Setiap berkas ditulis sebagai `.part` lalu diberi
    nama akhir sesudah lengkap, sehingga berkas bernama akhir tidak pernah terpotong. Mengembalikan daftar jalur."""
    check_current(res, net)  # menolak hasil usang sebelum folder atau berkas apa pun dibuat
    stamps = [(str(h), hour_label(res.year, h)) for h in range(res.start, res.start + res.hours)]

    def cells(values: list, nd: int) -> list:
        return [csv_num(v, nd) if math.isfinite(v) else "" for v in values]

    def matrix_rows(m, nd: int):
        return (cells(m[r].tolist(), nd) for r in range(res.hours))  # float Python, satu baris setiap kali

    totals = zip(*(a.tolist() for a in (res.load_mw, res.loss_mw, res.rest_mw)))
    tables = [
        ("DeretJam", ["Konvergen", "Beban (MW)", "Rugi (MW)", "Slack/selisih (MW)"],
         ([("ya" if ok else "tidak")] + cells(list(v), 3) for ok, v in zip(res.ok.tolist(), totals))),
        ("DeretTegangan", [code(b) for b in res.bus_ids], matrix_rows(res.vm, 4)),
        ("DeretPembebanan", list(res.branch_keys), matrix_rows(res.loading, 2)),
        ("DeretPembangkit", list(res.gen_ids), matrix_rows(res.gen_p, 3)),
    ]
    if res.ctrl_keys:
        tables.append(("DeretKendali", list(res.ctrl_keys), matrix_rows(res.ctrl_pos, 0)))
    if res.bess_ids:
        tables.append(("DeretSOC", list(res.bess_ids), matrix_rows(res.soc, 4)))
    cut = [g for g in res.gen_ids if g in res.curt_why] if res.curt_mw.shape[1] else []
    if cut:
        cols = [res.gen_ids.index(g) for g in cut]
        tables.append(("DeretPembatasan", cut, matrix_rows(res.curt_mw[:, cols], 3)))
    os.makedirs(folder, exist_ok=True)
    out = []
    for key, headers, rows in tables:
        path = os.path.join(folder, result_csv_name(base, res.year, key))
        _write_csv(path, ["Jam", "Waktu"] + headers, ([*stamp, *row] for stamp, row in zip(stamps, rows)))
        out.append(path)
    return out


def _write_csv(path: str, headers: list, rows) -> None:
    """CSV titik koma, UTF-8 dengan BOM, ditulis sebagai `.part` lalu diberi nama akhir sesudah lengkap."""
    part = path + ".part"
    try:
        with open(part, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
            w.writerow(headers)
            w.writerows(rows)
        os.replace(part, path)
    except BaseException:
        with contextlib.suppress(OSError):  # galat asal tidak boleh tertutup galat pembersihan
            os.remove(part)
        raise


# ------------------------------------------------------------------ kapasitas tampung
def _hc_kinds(res) -> list:
    return [k for k in KINDS if k in res.options.kinds]


def _hc_hour(row: int, label: str) -> str:
    return f"jam ke-{fm(row)} ({label})" if row >= 0 else label  # row < 0: mode level tetap


def _hc_cells(kr) -> tuple:
    """(MW, pembatas, elemen, nilai, jam) satu jenis di satu bus. Nilai = nilai pada pelanggaran pertama: tegangan pu,
    pembebanan atau perubahan tegangan %, arus hubung singkat kA. Batas atas ("upper") tidak punya pembatas, nilai,
    maupun jam."""
    if kr is None:
        return (None, "", "", None, "")
    if kr.status == "upper":
        return (f"≥ {fm(kr.mw, 2)}", "", "", None, "")
    element = element_text(kr.element)
    if kr.crit in (V_HIGH, V_LOW, STEP, SC):  # elemennya bus: ditulis seperti kolom Bus
        element = code(element)
    value = None if kr.value is None or not math.isfinite(kr.value) else _r(kr.value, 3)
    return (_r(kr.mw, 2), CRIT_TEXT.get(kr.crit, ""), element, value, _hc_hour(kr.row, kr.hour_label))


def hc_tables(res, net) -> list:
    """Tabel "Per bus": satu baris per bus yang dipilih pada studi; kolom hanya untuk jenis yang dihitung."""
    check_current(res, net)
    kinds = _hc_kinds(res)
    cols = [RCol("Bus", None, 8), RCol("Nama", None, 26), RCol("kV", KV, 8), RCol("Pulau", 0, 8)]
    for kind in kinds:
        name = KIND_TEXT[kind]
        unit = "pu/%/kA" if kind == "pv" and res.options.sc else "pu/%"  # kA: kriteria hubung singkat
        cols += [
            RCol(f"{name[0].upper()}{name[1:]} (MW)", 2, 12), RCol(f"Pembatas {name}", None, 28),
            RCol(f"Elemen {name}", None, 14), RCol(f"Nilai {name} ({unit})", 3, 14), RCol(f"Jam {name}", None, 32),
        ]
    cols.append(RCol("Keterangan", None, 50))
    rows = []
    for b in res.buses:
        row = [code(b.id), b.name, b.kv, b.island + 1 if b.island >= 0 else None]
        missing = []
        for kind in kinds:
            kr = getattr(b, kind)
            row += _hc_cells(kr)
            if kr is None:
                missing.append(KIND_TEXT[kind])
        if b.skip:
            note = f"Dilewati: {b.skip}"
        elif missing:
            note = f"Kapasitas {' dan '.join(missing)} tidak dihitung: semua jam kandidat gagal (HC03)"
        else:
            note = ""
        rows.append((*row, note))
    return [RTable("Per bus", tuple(cols), tuple(rows))]


def hc_summary(res, title: str = "", variant_name: str = "") -> list:
    opt = res.options
    kinds = _hc_kinds(res)
    mode = "Level tetap" if opt.mode == "level" else f"Profil, K = {fm(opt.k_hours)} jam kandidat"
    rows = _head(res, title, variant_name) + [
        ("Mode", mode),
        ("Jenis dihitung", " dan ".join(KIND_TEXT[k] for k in kinds)),
        ("Bus dihitung", fm(res.summary.get("computed", 0))),
        ("Bus dilewati", fm(res.summary.get("skipped", 0))),
    ]
    for kind in kinds:
        stats = res.summary.get(kind)
        text = "–" if stats is None else (
            f"median {fm(stats['median'], 2)} MW, terkecil {fm(stats['min'], 2)} MW, "
            f"terbesar {fm(stats['max'], 2)} MW ({fm(stats['count'])} bus)"
        )
        if any(getattr(b, kind) is not None and getattr(b, kind).status == "upper" for b in res.buses):
            text += "; bus yang mencapai batas atas dihitung sebesar batas itu"
        rows.append((f"Kapasitas tampung {KIND_TEXT[kind]}", text))
    rows.append(("", ""))
    rows += [
        ("Temuan" if n == 0 else "",
         f"{i.rule} ({SEVERITY_TEXT.get(i.sev, i.sev)}): {i.msg}" + (f". {i.det}" if i.det else ""))
        for n, i in enumerate(res.issues)
    ] or [("Temuan", "Tidak ada")]
    rows += [
        ("", ""),
        ("Diekspor", _dt.datetime.now().strftime("%d-%m-%Y %H:%M")),
        ("Aplikasi", f"NUSAGRID {__version__} (fondasi)"),
        ("Catatan", DISCLAIMER),
    ]
    return rows


def _hc_assumptions(res) -> list:
    """Asumsi hasil, lalu pilihan studi yang tidak tercakup di sana, jam kandidat per pulau dan jenis, dan catatan
    profil tipikal (HC01)."""
    opt = res.options
    if opt.buses is not None:
        chosen = f"bus terpilih ({fm(len(opt.buses))})"
    else:
        chosen = "semua bus" if opt.kv is None else f"bus {kv_text(opt.kv)} kV"
    out = list(res.assumptions)
    out.append(f"Pilihan bus: {chosen}; penyaringan linear {'aktif' if opt.screen else 'tidak dipakai'}.")
    candidates = res.meta.get("candidates", {})
    keys = sorted((int(key.split(":")[0]), KINDS.index(key.split(":")[1])) for key in candidates)
    for island, n in keys:
        kind = KINDS[n]
        hours = [_hc_hour(r, hour_label(res.year, r) if r >= 0 else "level tetap")
                 for r in candidates[f"{island}:{kind}"]]
        out.append(f"Jam kandidat {KIND_TEXT[kind]}, pulau {island + 1}: {', '.join(hours) or 'tidak ada'}.")
    out += [f"HC01: {i.det}" for i in res.issues if i.rule == "HC01"]
    return out


def export_hc_workbook(res, net, path: str, title: str = "", variant_name: str = "") -> None:
    tables = hc_tables(res, net)
    tables.append(
        RTable("Asumsi", (RCol("No", 0, 6), RCol("Asumsi", None, 120)), tuple(enumerate(_hc_assumptions(res), 1)))
    )
    write_workbook(path, "NUSAGRID: hasil kapasitas tampung", hc_summary(res, title, variant_name), tables)


def export_hc_csv(res, net, folder: str, base: str = "NUSAGRID", title: str = "", variant_name: str = "") -> list:
    """Tabel per bus sebagai CSV, format dan cara tulis sama dengan `export_ts_csv`. Seperti di sana, `title` dan
    `variant_name` tidak dipakai. Mengembalikan daftar jalur."""
    tables = hc_tables(res, net)  # menolak hasil usang sebelum folder atau berkas apa pun dibuat
    os.makedirs(folder, exist_ok=True)
    out = []
    for t in tables:
        path = os.path.join(folder, result_csv_name(base, res.year, t.key))
        rows = ([v if isinstance(v, str) else csv_num(v, c.nd) for v, c in zip(row, t.cols)] for row in t.rows)
        _write_csv(path, [c.header for c in t.cols], rows)
        out.append(path)
    return out


# ------------------------------------------------------------------ OPF
def _opf_check(res, net) -> None:
    if res is None:
        raise StaleResultError("Belum ada hasil.")
    if res.model_hash != model_hash(net):
        raise StaleResultError("Model berubah sejak hasil ini dihitung. Hitung ulang sebelum mengekspor.")


def opf_tables(res, net) -> list:
    """Tabel "Pembangkit" (pembangkit teroptimalkan), "Bus" (semua bus model), dan "Kendala" (mengikat). Hasil yang tidak
    "optimal" atau "check": Pembangkit dan Kendala kosong, bus tanpa angka."""
    _opf_check(res, net)
    solved = res.status in OPF_SOLVED
    cur = res.currency
    gen_cols = (
        RCol("Kode", None, 10), RCol("Nama", None, 30), RCol("Bus", None, 8), RCol("Jenis", None, 14),
        RCol("P (MW)", 2, 11), RCol("Q (Mvar)", 2, 11), RCol(f"Biaya ({cur}/jam)", 2, 18),
        RCol(f"Biaya marginal ({cur}/MWh)", 2, 26), RCol("Batas aktif", None, 16), RCol("Biaya tipikal", None, 14),
    )
    gens = []
    for g in res.gens if solved else ():
        e = net.get("gen", g.id)
        gens.append((g.id, e.nm, code(e.bus), GEN_TYPES.get(e.tp, {}).get("n", e.tp), _r(g.p, 3),
                     None if res.mode == "dc" else _r(g.q, 3), _r(g.cost, 2), _r(g.mc, 3),
                     ", ".join(OPF_AT_TEXT[a] for a in g.at), "Ya" if g.typical else ""))

    bus_cols = (
        RCol("Bus", None, 8), RCol("Nama", None, 26), RCol("kV", KV, 8), RCol(f"LMP ({cur}/MWh)", 2, 18),
        RCol("V (pu)", 4, 10), RCol("Sudut (°)", 2, 10), RCol("Keterangan", None, 30),
    )
    found = dict(opf_bus_rows(res, net))
    buses = []
    for b in net.buses:
        r = found.get(b.id)
        if r is None:
            buses.append((code(b.id), b.nm, b.kv, None, None, None, "Tidak dioptimalkan"))
        else:
            buses.append((code(b.id), b.nm, b.kv, _r(r.lmp, 3), None if res.mode == "dc" else _r(r.vm, 5),
                          _r(r.va, 3), ""))

    bind_cols = (
        RCol("Elemen", None, 16), RCol("Jenis", None, 14), RCol("Kendala", None, 20), RCol("Pengali", 3, 12),
        RCol("Satuan pengali", None, 22),
    )
    kinds = {"bus": "Bus", "line": "Saluran", "trafo": "Trafo", "trafo3": "Trafo 3 belitan", "gen": "Pembangkit"}
    topo = reduce(net, res.year)
    binds = []
    for b in res.bindings if solved else ():
        kind, ident = opf_element(net, topo, b.kind, b.id)
        what, unit = OPF_BINDING_TEXT[b.what]
        binds.append((code(ident) if kind == "bus" else ident, kinds.get(kind, kind), what, _r(b.mu, 4),
                      f"{cur}/jam per {unit}"))
    return [RTable("Pembangkit", gen_cols, tuple(gens)), RTable("Bus", bus_cols, tuple(buses)),
            RTable("Kendala", bind_cols, tuple(binds))]


def opf_summary(res, title: str = "", variant_name: str = "") -> list:
    opt = res.options
    cur = f"{res.currency}/jam"

    def money(v) -> str:
        return "–" if v is None else f"{fm(v, 0)} {cur}"

    solved = res.status in OPF_SOLVED
    rows = _head(res, title, variant_name) + [
        ("Mode", "AC-OPF" if res.mode == "ac" else "DC-OPF"),
        ("Kondisi", res.hour_label),
        ("Status", OPF_STATUS_WORD.get(res.status, res.status)),
        ("Biaya per jam", money(res.cost)),
        ("Biaya dispatch model", money(res.model_cost)),
        ("Selisih biaya", money(None if res.cost is None or res.model_cost is None else res.cost - res.model_cost)),
        ("Pembangkitan", f"{fm(res.gen_mw, 2)} MW" if solved else "–"),
        ("Beban", f"{fm(res.load_mw, 2)} MW" if solved else "–"),
        ("Rugi", f"{fm(res.loss_mw, 2)} MW" if solved and res.mode == "ac" else "–"),
    ]
    lims = opt.get("pf", {}).get("limits", {})
    v_min = opt.get("v_min") or lims.get("v_caution_low")
    v_max = opt.get("v_max") or lims.get("v_caution_high")
    thermal = opt.get("thermal") or lims.get("load_alarm")
    if v_min and v_max:
        rows.append(("Batas tegangan", f"{fm(v_min, 3)}–{fm(v_max, 3)} pu"))
    if thermal:
        rows.append(("Batas pembebanan", f"{fm(thermal, 0)} %"))
    rows.append(("", ""))
    rows += [
        ("Temuan" if n == 0 else "",
         f"{i.rule} ({SEVERITY_TEXT.get(i.sev, i.sev)}): {i.msg}" + (f". {i.det}" if i.det else ""))
        for n, i in enumerate(res.issues)
    ] or [("Temuan", "Tidak ada")]
    rows += [
        ("", ""),
        ("Diekspor", _dt.datetime.now().strftime("%d-%m-%Y %H:%M")),
        ("Aplikasi", f"NUSAGRID {__version__} (fondasi)"),
        ("Catatan", DISCLAIMER),
    ]
    return rows


def export_opf_workbook(res, net, path: str, title: str = "", variant_name: str = "") -> None:
    tables = opf_tables(res, net)
    tables.append(
        RTable("Asumsi", (RCol("No", 0, 6), RCol("Asumsi", None, 120)), tuple(enumerate(res.assumptions, 1)))
    )
    write_workbook(path, "NUSAGRID: hasil OPF", opf_summary(res, title, variant_name), tables)


def export_opf_csv(res, net, folder: str, base: str = "NUSAGRID", title: str = "", variant_name: str = "") -> list:
    """Satu CSV per tabel `opf_tables` (nama berawalan "<base>-opf", supaya tidak menimpa CSV aliran daya). Seperti
    `export_hc_csv`, `title` dan `variant_name` tidak dipakai. Mengembalikan daftar jalur."""
    tables = opf_tables(res, net)  # menolak hasil usang sebelum folder atau berkas apa pun dibuat
    os.makedirs(folder, exist_ok=True)
    out = []
    for t in tables:
        path = os.path.join(folder, result_csv_name(f"{base}-opf", res.year, t.key))
        rows = ([v if isinstance(v, str) else csv_num(v, c.nd) for v, c in zip(row, t.cols)] for row in t.rows)
        _write_csv(path, [c.header for c in t.cols], rows)
        out.append(path)
    return out


# ------------------------------------------------------------------ OPF periode (tahap 3)
PERIOD_WIDTH = {"Jam": 20, "Kode": 10, "Bus": 8, "Jenis": 10, "Status": 14, "Laju tipikal": 12}


def opf_period_rtables(res, net) -> list:
    """Tabel "Jam" (semua jam), "Pembangkit", dan "BESS" dari `opf_period_tables`, setelah hasil diperiksa masih sesuai
    model."""
    _opf_check(res, net)
    out = []
    for key, (cols, rows) in opf_period_tables(res).items():
        rcols = tuple(RCol(h, nd, PERIOD_WIDTH.get(h, max(12, min(30, len(h) + 2)))) for h, nd in cols)
        out.append(RTable(key, rcols, tuple(rows)))
    return out


def opf_period_export_summary(res, title: str = "", variant_name: str = "") -> list:
    """Lembar Ringkasan OPF periode: proyek, mode, periode, ringkasan §2.9, batas, temuan, dan catatan ekspor."""
    opt = res.options or {}
    rows = _head(res, title, variant_name) + [
        ("Mode", "AC-OPF periode" if res.mode == "ac" else "DC-OPF periode"),
        ("Periode", res.label),
    ] + opf_period_summary(res)
    lims = opt.get("pf", {}).get("limits", {})
    v_min = opt.get("v_min") or lims.get("v_caution_low")
    v_max = opt.get("v_max") or lims.get("v_caution_high")
    thermal = opt.get("thermal") or lims.get("load_alarm")
    if res.mode == "ac" and v_min and v_max:
        rows.append(("Batas tegangan", f"{fm(v_min, 3)}–{fm(v_max, 3)} pu"))
    if thermal:
        rows.append(("Batas pembebanan", f"{fm(thermal, 0)} %"))
    rows.append(("Waktu hitung", f"{fm(res.elapsed_s, 1)} s"))
    rows.append(("", ""))
    rows += [
        ("Temuan" if n == 0 else "",
         f"{i.rule} ({SEVERITY_TEXT.get(i.sev, i.sev)}): {i.msg}" + (f". {i.det}" if i.det else ""))
        for n, i in enumerate(res.issues)
    ] or [("Temuan", "Tidak ada")]
    rows += [
        ("", ""),
        ("Diekspor", _dt.datetime.now().strftime("%d-%m-%Y %H:%M")),
        ("Aplikasi", f"NUSAGRID {__version__} (fondasi)"),
        ("Catatan", DISCLAIMER),
    ]
    return rows


def export_opf_period_workbook(res, net, path: str, title: str = "", variant_name: str = "") -> None:
    """Buku hasil OPF periode: Ringkasan, Jam, Pembangkit, BESS, dan Asumsi (spesifikasi §2.11)."""
    tables = opf_period_rtables(res, net)  # menolak hasil usang sebelum berkas dibuat
    tables.append(
        RTable("Asumsi", (RCol("No", 0, 6), RCol("Asumsi", None, 120)), tuple(enumerate(res.assumptions, 1)))
    )
    write_workbook(path, "NUSAGRID: hasil OPF periode", opf_period_export_summary(res, title, variant_name), tables)


def export_opf_period_csv(res, net, folder: str, base: str = "NUSAGRID", title: str = "", variant_name: str = "") -> list:
    """Satu CSV per tabel (Jam, Pembangkit, BESS), nama berawalan "<base>-opf-periode". Seperti `export_opf_csv`,
    `title` dan `variant_name` tidak dipakai. Mengembalikan daftar jalur."""
    tables = opf_period_rtables(res, net)  # menolak hasil usang sebelum folder atau berkas apa pun dibuat
    os.makedirs(folder, exist_ok=True)
    out = []
    for t in tables:
        path = os.path.join(folder, result_csv_name(f"{base}-opf-periode", res.year, t.key))
        rows = ([v if isinstance(v, str) else csv_num(v, c.nd) for v, c in zip(row, t.cols)] for row in t.rows)
        _write_csv(path, [c.header for c in t.cols], rows)
        out.append(path)
    return out


# ------------------------------------------------------------------ VVO
def _vvo_tables(res, net) -> list:
    """Tabel ekspor VVO. Satu jam: "Tuas" (semua tuas, sebelum/sesudah dengan satuannya) dan "Tegangan" (semua bus
    yang dihitung; kV dari `net` bila diberikan). Periode: "RingkasanPeriode" (baris tanpa dan dengan VVO: rugi MWh, jam
    melanggar, operasi tap dan kapasitor), "RugiPerJam" (MW per jam), dan "Operasi" (per OLTC/kapasitor berkendali). `net` diberikan: hasil yang tidak
    lagi sesuai model ditolak (StaleResultError) sebelum apa pun ditulis."""
    if res is None:
        raise StaleResultError("Belum ada hasil.")
    if net is not None and res.model_hash != model_hash(net):
        raise StaleResultError("Model berubah sejak hasil ini dihitung. Hitung ulang sebelum mengekspor.")
    if res.scope == "period":
        per = res.period
        if per is None:
            return []
        summary = (
            ("Tanpa VVO", _r(res.loss_before, 4), per.viol_h_base, per.tap_ops_base, per.cap_ops_base),
            ("Dengan VVO", _r(res.loss_after, 4), per.viol_h_vvo, per.tap_ops_vvo, per.cap_ops_vvo),
        )
        hours = tuple(
            (per.start + r, hour_label(res.year, per.start + r),
             _r(b, 4) if math.isfinite(b) else None, _r(v, 4) if math.isfinite(v) else None)
            for r, (b, v) in enumerate(zip(per.loss_base.tolist(), per.loss_vvo.tolist())))
        ops = tuple(
            (key.split(":", 1)[1], "Tap OLTC" if key.startswith("trafo:") else "Kapasitor/reaktor", n,
             None if not math.isfinite(common) else _r(common, 3))
            for key, (n, common) in per.lever_ops.items())
        return [
            RTable("RingkasanPeriode", (RCol("Kasus", None, 14), RCol("Rugi (MWh)", 4, 14), RCol("Jam melanggar", 0, 14),
                                        RCol("Operasi tap", 0, 12), RCol("Operasi kapasitor", 0, 16)), summary),
            RTable("RugiPerJam", (RCol("Jam", 0, 8), RCol("Waktu", None, 20), RCol("Rugi tanpa VVO (MW)", 4, 20),
                                  RCol("Rugi dengan VVO (MW)", 4, 20)), hours),
            RTable("Operasi", (RCol("Perangkat", None, 16), RCol("Jenis", None, 18), RCol("Operasi VVO", 0, 12),
                               RCol("Posisi tersering", 3, 16)), ops),
        ]
    levers = []
    for lv in res.levers:
        nd = VVO_KIND_ND[lv.kind] + 3  # ekspor lebih teliti dari tampilan
        levers.append((lv.ident, lv.name, VVO_KIND_TEXT[lv.kind], _r(lv.before, nd), _r(lv.after, nd),
                       VVO_KIND_UNIT[lv.kind], _r(lv.lo, nd), _r(lv.hi, nd),
                       _r(lv.p_mw, 4) if lv.p_mw is not None else None, ", ".join(lv.gens)))
    kv = {b.id: b.kv for b in net.buses} if net is not None else {}
    buses = tuple((code(b.id), b.name, kv.get(b.id), _r(b.v_before, 5), _r(b.v_after, 5)) for b in res.buses)
    return [
        RTable("Tuas", (RCol("Perangkat", None, 14), RCol("Nama", None, 26), RCol("Jenis", None, 18),
                        RCol("Sebelum", 6, 12), RCol("Sesudah", 6, 12), RCol("Satuan", None, 10),
                        RCol("Batas bawah", 6, 12), RCol("Batas atas", 6, 12), RCol("P jam (MW)", 4, 12),
                        RCol("Pembangkit", None, 20)), tuple(levers)),
        RTable("Tegangan", (RCol("Bus", None, 8), RCol("Nama", None, 26), RCol("kV", KV, 8),
                            RCol("V sebelum (pu)", 5, 14), RCol("V sesudah (pu)", 5, 14)), buses),
    ]


def export_vvo_workbook(res, path: str, net=None, title: str = "", variant_name: str = "") -> None:
    """Buku kerja hasil VVO: Ringkasan (`vvo_summary` ditambah temuan), tabel `_vvo_tables`, dan Asumsi."""
    tables = _vvo_tables(res, net)  # menolak hasil usang sebelum berkas dibuat
    tables.append(
        RTable("Asumsi", (RCol("No", 0, 6), RCol("Asumsi", None, 120)), tuple(enumerate(res.assumptions, 1)))
    )
    rows = vvo_summary(res, title, variant_name) + [("", "")]
    rows += [
        ("Temuan" if n == 0 else "",
         f"{i.rule} ({SEVERITY_TEXT.get(i.sev, i.sev)}): {i.msg}" + (f". {i.det}" if i.det else ""))
        for n, i in enumerate(res.issues)
    ] or [("Temuan", "Tidak ada")]
    rows += [
        ("", ""),
        ("Diekspor", _dt.datetime.now().strftime("%d-%m-%Y %H:%M")),
        ("Aplikasi", f"NUSAGRID {__version__} (fondasi)"),
        ("Catatan", DISCLAIMER),
    ]
    write_workbook(path, "NUSAGRID: hasil VVO", rows, tables)


def export_vvo_csv(res, folder: str, net=None, base: str = "NUSAGRID", title: str = "", variant_name: str = "") -> list:
    """Satu CSV per tabel `_vvo_tables` (nama berawalan "<base>-vvo"), format sama dengan `export_opf_csv`. `title` dan
    `variant_name` tidak dipakai. Mengembalikan daftar jalur."""
    tables = _vvo_tables(res, net)  # menolak hasil usang sebelum folder atau berkas apa pun dibuat
    os.makedirs(folder, exist_ok=True)
    out = []
    for t in tables:
        path = os.path.join(folder, result_csv_name(f"{base}-vvo", res.year, t.key))
        rows = ([v if isinstance(v, str) else csv_num(v, c.nd) for v, c in zip(row, t.cols)] for row in t.rows)
        _write_csv(path, [c.header for c in t.cols], rows)
        out.append(path)
    return out

"""Ekspor hasil hubung singkat, gangguan satu titik, dan aliran daya tak seimbang ke Excel, tanpa Qt.

Aturannya sama dengan engine.export (aliran daya): tabel disusun dulu sebagai data supaya dapat diuji, setiap bus
atau cabang model mendapat satu baris (yang tanpa hasil diberi keterangan), angka disimpan sebagai bilangan, dan hasil
yang tidak lagi sesuai model ditolak dengan StaleResultError.
"""
from __future__ import annotations

import cmath
import datetime as _dt
import math

from .. import __version__
from ..core.constants import DISCLAIMER
from ..core.model import SC_MODE_TEXT
from ..fmt import code, fm
from .export import ISSUE_COLS, RESULT_STATUS_TEXT, RCol, RTable, StaleResultError, _issue_rows, _r, write_workbook
from .postprocess import model_hash
from .present import STATUS_WORD
from .present_study import (
    FAULT_LONG,
    delta_circulating,
    fault_basis_rows,
    fault_cards,
    fault_end_label,
    fault_headline,
    fault_point_rows,
    no_duty_text,
    sc_basis_rows,
    sc_cards,
    sc_headline,
    sc_standard,
    ub_basis_rows,
    ub_cards,
    ub_headline,
    ub_island_rows,
    ub_phase_rows,
)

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
    cols = [RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", 0, 10), RCol("Pulau", 0, 7)]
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
        RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", 0, 10), RCol("Pulau", 0, 7),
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
        (RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", 0, 10))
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
        RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", 0, 10),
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

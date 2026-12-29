"""Ekspor hasil aliran daya per elemen ke Excel (.xlsx) dan CSV, tanpa Qt.

Tabel disusun dulu sebagai data (`result_tables`), baru ditulis oleh `export_result_workbook` atau
`export_result_csv`. Dengan begitu isi, urutan, dan pembulatan dapat diuji tanpa membuka berkas, dan kedua
format pasti memuat angka yang sama.

Aturan isi:
  - Setiap elemen bus, saluran, trafo, pembangkit, dan shunt pada model mendapat satu baris, termasuk yang tidak memiliki
    hasil (rencana, pensiun, pulau tidak terhitung). Baris itu tanpa angka hasil dan kolom Keterangan menyebut
    sebabnya, dengan kalimat yang sama seperti panel properti.
  - Trafo tiga belitan mendapat lembar sendiri (hanya bila model memilikinya) dengan satu baris per belitan, mis.
    "T3-01 (HV)": ujung a = bus belitan itu, ujung b = trafo itu sendiri. Bus bintang internal tidak pernah ditulis.
  - Bus yang digabung saklar bus-bus tertutup: tegangan dan sudut ditulis pada setiap bus, tetapi P dan Q pembangkitan
    dan beban simpul hanya pada bus wakil (kosong pada anggota), sehingga jumlah kolom bus sama dengan total model.
  - Angka disimpan sebagai bilangan, dibulatkan sesuai kolom, sehingga Excel dapat menjumlah dan menyaring. CSV
    memakai format Indonesia (koma desimal, titik koma pemisah) seperti ekspor CSV model.
  - Kolom Status menilai angka elemen itu sendiri terhadap batas (sama dengan sel tabel data); temuan PFxx elemen
    itu ditulis pada kolom Temuan dan dirinci pada lembar Temuan.
  - Hasil yang tidak lagi sesuai dengan model (sidik model berbeda) ditolak dengan `StaleResultError`: berkas hasil
    harus selalu dapat ditelusuri ke model yang menghasilkannya.
"""
from __future__ import annotations

import csv
import datetime as _dt
import math
import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from .. import __version__
from ..core.constants import DISCLAIMER, GEN_TYPES
from ..core.model import cap_steps
from ..fmt import code, fm, kv_text
from .overlay import Overlay, _q_flow
from .postprocess import model_hash
from .present import ISLAND_STATUS, STATUS_WORD, WINDINGS, assumptions, balance_rows, basis_rows, cards, end_text, headline, sci
from .schema import PowerFlowResult

RESULT_STATUS_TEXT = {"ok": "Lengkap", "partial": "Sebagian pulau tidak terhitung", "blocked": "Tidak dijalankan, data belum lengkap"}
SEVERITY_TEXT = {"alarm": "Galat", "caution": "Peringatan", "info": "Info"}
CONVENTION_NOTE = (
    "Kolom P dan Q ujung a dan ujung b mengikuti konvensi daya masuk ke cabang pada ujung itu (seperti MATPOWER). "
    "Ujung kirim adalah ujung dengan P terbesar; arah daya reaktif ditulis tersendiri karena dapat berlawanan dengan "
    "arah daya aktif."
)


SCI = -1  # kolom bilangan dengan notasi ilmiah (galat iterasi)
KV = -2  # kolom tegangan nominal: desimal seperlunya (kv_text); bulat tanpa desimal


class StaleResultError(ValueError):
    """Hasil dihitung dari model yang sudah berubah."""


@dataclass(frozen=True)
class RCol:
    header: str
    nd: Optional[int] = None  # None: teks; bilangan: jumlah desimal; SCI: notasi ilmiah; KV: tegangan
    width: int = 12


@dataclass(frozen=True)
class RTable:
    key: str  # nama lembar dan akhiran nama berkas CSV
    cols: tuple
    rows: tuple  # tiap baris: tuple nilai (float, int, str, atau None)


def _r(v, nd: int):
    return None if v is None else round(float(v), nd) + 0.0  # + 0.0 menghapus -0.0


def _findings(res: PowerFlowResult, kind: str, ident: str) -> str:
    return ", ".join(i.rule for i in res.issues if i.k == kind and i.id == ident)


def _missing_note(ov: Overlay, kind: str, e) -> str:
    d = ov.detail(kind, e)
    return d.banner[1] if d is not None and d.banner else ""


# ------------------------------------------------------------------ tabel
BUS_COLS = (
    RCol("Kode", None, 8), RCol("Nama", None, 26), RCol("kV nominal", KV, 10), RCol("Tipe dihitung", None, 12),
    RCol("Pulau", 0, 7), RCol("V (pu)", 4, 9), RCol("V (kV)", 2, 9), RCol("Sudut (°)", 2, 9),
    RCol("P bangkit (MW)", 2, 11), RCol("Q bangkit (Mvar)", 2, 11), RCol("P beban (MW)", 2, 11), RCol("Q beban (Mvar)", 2, 11),
    RCol("Status", None, 10), RCol("Temuan", None, 10), RCol("Keterangan", None, 48),
)
BRANCH_COLS = (
    RCol("ID", None, 8), RCol("Nama", None, 22), RCol("Ujung a", None, 8), RCol("Ujung b", None, 8),
    RCol("P ujung a (MW)", 2, 11), RCol("Q ujung a (Mvar)", 2, 11), RCol("P ujung b (MW)", 2, 11), RCol("Q ujung b (Mvar)", 2, 11),
    RCol("Arah aktif", None, 12), RCol("P kirim (MW)", 2, 11), RCol("P terima (MW)", 2, 11),
    RCol("Arah reaktif", None, 12), RCol("Q (Mvar)", 2, 10), RCol("Rugi (MW)", 3, 10), RCol("Rugi (Mvar)", 3, 10),
    RCol("S puncak (MVA)", 2, 11), RCol("Rating (MVA)", 1, 10), RCol("Pembebanan (%)", 1, 11),
    RCol("Posisi tap", 2, 10), RCol("Status", None, 10), RCol("Temuan", None, 10), RCol("Keterangan", None, 48),
)
GEN_COLS = (
    RCol("ID", None, 8), RCol("Nama", None, 26), RCol("Jenis", None, 10), RCol("Bus", None, 8),
    RCol("Kapasitas (MW)", 1, 11), RCol("Tersedia (MW)", 1, 11), RCol("P (MW)", 2, 10), RCol("Q (Mvar)", 2, 10),
    RCol("Q min (Mvar)", 2, 11), RCol("Q maks (Mvar)", 2, 11), RCol("Batas", None, 9),
    RCol("Faktor muat (%)", 1, 11), RCol("Pada bus slack", None, 11), RCol("Temuan", None, 10), RCol("Keterangan", None, 48),
)
SHUNT_COLS = (
    RCol("ID", None, 8), RCol("Nama", None, 26), RCol("Bus", None, 8), RCol("Mvar per tingkat", 2, 11),
    RCol("Jumlah tingkat", 0, 9), RCol("Tingkat aktif", 0, 9), RCol("Q (Mvar)", 2, 10), RCol("Kendali otomatis", None, 10),
    RCol("Temuan", None, 10), RCol("Keterangan", None, 48),
)
ISLAND_COLS = (
    RCol("Pulau", 0, 7), RCol("Jumlah bus", 0, 9), RCol("Bus", None, 30), RCol("Slack", None, 8), RCol("Status", None, 16),
    RCol("Iterasi", 0, 8), RCol("Galat akhir (pu)", SCI, 14), RCol("Beban (MW)", 2, 11), RCol("Beban (Mvar)", 2, 11),
    RCol("Bangkit (MW)", 2, 11), RCol("Bangkit (Mvar)", 2, 11), RCol("Rugi (MW)", 3, 10), RCol("Rugi (Mvar)", 3, 10),
    RCol("Selisih neraca (MW)", 6, 12),
)
ISSUE_COLS = (
    RCol("Tingkat", None, 10), RCol("Kode", None, 7), RCol("Jenis elemen", None, 11), RCol("ID", None, 8),
    RCol("Pesan", None, 50), RCol("Rincian", None, 90),
)


def _bus_rows(res: PowerFlowResult, net, ov: Overlay) -> tuple:
    island_no = {isl.index: n for n, isl in enumerate(res.islands, 1)}
    rows = []
    for e in net.buses:
        b = res.buses.get(e.id)
        f = _findings(res, "bus", e.id)
        if b is None:
            rows.append((code(e.id), e.nm, e.kv, None, None, None, None, None, None, None, None, None, "", f, _missing_note(ov, "bus", e)))
            continue
        rep = res.merged.get(e.id)
        if rep is not None:  # anggota simpul gabungan: P dan Q simpul hanya pada wakil, agar jumlah kolom tidak ganda
            power = (None, None, None, None)
            note = f"Tergabung ke {code(rep)} oleh saklar tertutup; pembangkitan dan beban simpul dicatat pada {code(rep)}."
        else:
            power = (_r(b.p_gen_mw, 2), _r(b.q_gen_mvar, 2), _r(b.p_load_mw, 2), _r(b.q_load_mvar, 2))
            joined = ", ".join(code(m.id) for m in net.buses if res.merged.get(m.id) == e.id)
            note = f"Simpul gabungan dengan {joined} oleh saklar tertutup; pembangkitan dan beban untuk seluruh simpul." if joined else ""
        rows.append((
            code(e.id), e.nm, e.kv, b.kind, island_no.get(b.island), _r(b.vm_pu, 4), _r(b.vm_kv, 2), _r(b.va_deg, 2),
            *power, STATUS_WORD[b.status], f, note,
        ))
    return tuple(rows)


def _branch_rows(res: PowerFlowResult, net, ov: Overlay, kind: str) -> tuple:
    rows = []
    for e in net.collection(kind):
        name = f"{code(e.a)}–{code(e.b)} {kv_text(e.kv)} kV" if kind == "line" else e.nm
        br = res.branches.get(f"{kind}:{e.id}")
        f = _findings(res, kind, e.id)
        if br is None:
            rows.append(_no_result_row(e.id, name, code(e.a), code(e.b), _rating(e), f, _missing_note(ov, kind, e)))
            continue
        rows.append(_result_row(br, e.id, name, f))
    return tuple(rows)


def _trafo3_rows(res: PowerFlowResult, net, ov: Overlay) -> tuple:
    """Satu baris per belitan trafo tiga belitan, mis. "T3-01 (HV)"; ujung b ditulis sebagai id trafo (bus bintang
    internal tidak ada pada model). Belitan tanpa hasil memakai MVA belitan dan kalimat sebabnya."""
    rows = []
    for t in net.trafo3s:
        f = _findings(res, "trafo3", t.id)
        for side, bus, mva in zip(WINDINGS, (t.hv, t.mv, t.lv), (t.mva_hv, t.mva_mv, t.mva_lv)):
            label = f"{t.id} ({side.upper()})"
            br = res.branches.get(f"trafo3:{t.id}:{side}")
            if br is None:
                rows.append(_no_result_row(label, t.nm, code(bus), t.id, mva, f, _missing_note(ov, "trafo3", t)))
                continue
            rows.append(_result_row(br, label, t.nm, f))
    return tuple(rows)


def _no_result_row(ident: str, name: str, a: str, b: str, rating, f: str, note: str) -> tuple:
    return ((ident, name, a, b) + (None,) * 4 + ("", None, None, "", None, None, None, None)
            + (_r(rating, 1), None, None, "", f, note))


def _result_row(br, ident: str, name: str, f: str) -> tuple:
    fwd = br.p_from_mw >= br.p_to_mw
    a, b = (br.a, br.b) if fwd else (br.b, br.a)
    send, recv = max(br.p_from_mw, br.p_to_mw), min(br.p_from_mw, br.p_to_mw)
    q, qa, qb = _q_flow(br)
    status = STATUS_WORD[br.status] if br.loading_pct is not None else "Tanpa rating"
    return (
        ident, name, end_text(br, br.a), end_text(br, br.b),
        _r(br.p_from_mw, 2), _r(br.q_from_mvar, 2), _r(br.p_to_mw, 2), _r(br.q_to_mvar, 2),
        f"{end_text(br, a)} ke {end_text(br, b)}", _r(abs(send), 2), _r(abs(recv), 2),
        f"{end_text(br, qa)} ke {end_text(br, qb)}", _r(q, 2), _r(br.loss_mw, 3), _r(br.loss_mvar, 3), _r(br.s_max_mva, 2),
        _r(br.rating_mva, 1), _r(br.loading_pct, 1), _r(br.tap_pos, 2), status, f, "",
    )


def _rating(e) -> Optional[float]:
    """Rating elemen dari model (MVA) untuk baris tanpa hasil: saluran dikali jumlah sirkuit, trafo kapasitasnya."""
    if hasattr(e, "rate"):
        return None if e.rate is None else e.rate * (e.ckt or 1)
    return getattr(e, "mva", None)


def _gen_rows(res: PowerFlowResult, net, ov: Overlay) -> tuple:
    rows = []
    for e in net.gens:
        g = res.gens.get(e.id)
        tp = GEN_TYPES[e.tp]["n"] if e.tp in GEN_TYPES else e.tp
        f = _findings(res, "gen", e.id)
        if g is None:
            rows.append((e.id, e.nm, tp, code(e.bus), _r(e.mw, 1), None, None, None, None, None, None, None, "", f, _missing_note(ov, "gen", e)))
            continue
        load = _r(g.p_mw / g.cap_mw * 100, 1) if g.cap_mw > 0 else None
        rows.append((
            e.id, e.nm, tp, code(g.bus), _r(g.cap_mw, 1), _r(g.avail_mw, 1), _r(g.p_mw, 2), _r(g.q_mvar, 2),
            _finite(g.q_min), _finite(g.q_max), {"max": "Q maks", "min": "Q min"}.get(g.at_q_limit, ""),
            load, "Ya" if g.slack else "Tidak", f, "",
        ))
    return tuple(rows)


def _shunt_rows(res: PowerFlowResult, net, ov: Overlay) -> tuple:
    """Satu baris per shunt model: Q pada tegangan hasil (positif = kapasitor) dan tingkat aktif akhir (hasil kontrol
    bila dijalankan). Shunt tanpa hasil memakai data model dan kalimat sebabnya."""
    rows = []
    for e in net.caps:
        sh = res.shunts.get(e.id)
        f = _findings(res, "cap", e.id)
        ctrl = "Ya" if e.ctrl else "Tidak"
        mvar = _r(e.mvar, 2)
        if sh is None:
            rows.append((e.id, e.nm, code(e.bus), mvar, cap_steps(e)[0], None, None, ctrl, f, ov.missing("cap", e)[1]))
            continue
        rows.append((e.id, e.nm, code(sh.bus), mvar, int(sh.steps), int(sh.step), _r(sh.q_mvar, 2), ctrl, f, ""))
    return tuple(rows)


def _finite(v) -> Optional[float]:
    """Batas Q tanpa batas (tak hingga) ditulis kosong."""
    return None if v is None or not math.isfinite(v) else _r(v, 2)


def _island_rows(res: PowerFlowResult) -> tuple:
    rows = []
    for n, isl in enumerate(res.islands, 1):
        word = ISLAND_STATUS.get(isl.status, ("alarm", isl.status))[1]
        solved = isl.status == "solved"
        rows.append((
            n, len(isl.bus_ids), ", ".join(code(b) for b in isl.bus_ids), code(isl.slack) if isl.slack else "", word,
            isl.iterations if solved else None, float(f"{isl.residual_pu:.2e}") if solved else None,
            _r(isl.load_mw, 2), _r(isl.load_mvar, 2),
            _r(isl.gen_mw, 2) if solved else None, _r(isl.gen_mvar, 2) if solved else None,
            _r(isl.loss_mw, 3) if solved else None, _r(isl.loss_mvar, 3) if solved else None,
            _r(isl.balance_error_mw, 6) if solved else None,
        ))
    return tuple(rows)


def _issue_rows(res: PowerFlowResult) -> tuple:
    from ..core.constants import KIND_NAME

    return tuple(
        (SEVERITY_TEXT.get(i.sev, i.sev), i.rule, KIND_NAME.get(i.k, "Model") if i.k else "Model",
         (code(i.id) if i.k == "bus" else i.id) if i.id else "", i.msg, i.det or "")
        for i in res.issues
    )


def result_tables(res: PowerFlowResult, net) -> list:
    """Tabel hasil: Bus, Saluran, Trafo, Trafo 3 belitan (hanya bila model memilikinya), Pembangkit, Shunt, Pulau,
    Temuan. Menolak hasil yang tidak sesuai model."""
    check_current(res, net)
    ov = Overlay(res)
    trafo3 = [RTable("Trafo 3 belitan", BRANCH_COLS, _trafo3_rows(res, net, ov))] if net.trafo3s else []
    return [
        RTable("Bus", BUS_COLS, _bus_rows(res, net, ov)),
        RTable("Saluran", BRANCH_COLS, _branch_rows(res, net, ov, "line")),
        RTable("Trafo", BRANCH_COLS, _branch_rows(res, net, ov, "trafo")),
        *trafo3,
        RTable("Pembangkit", GEN_COLS, _gen_rows(res, net, ov)),
        RTable("Shunt", SHUNT_COLS, _shunt_rows(res, net, ov)),
        RTable("Pulau", ISLAND_COLS, _island_rows(res)),
        RTable("Temuan", ISSUE_COLS, _issue_rows(res)),
    ]


def check_current(res: PowerFlowResult, net) -> None:
    if res is None:
        raise StaleResultError("Belum ada hasil aliran daya.")
    if res.meta.get("model_hash") != model_hash(net):
        raise StaleResultError("Model berubah sejak hasil ini dihitung. Hitung ulang sebelum mengekspor.")


def _card_text(value: str, unit: str, word: str, hint: str) -> str:
    """Kartu tab Aliran daya sebagai satu kalimat, mis. '0,904 pu, waspada (GI Sintang, batas 0,950 pu)'."""
    head = f"{value} {unit}" if word == "Informasi" else f"{value} {unit}, {word.lower()}"
    return f"{head} ({hint})" if hint else head


def summary_rows(res: PowerFlowResult, title: str = "", variant_name: str = "") -> list:
    """Ringkasan dan dasar perhitungan: (judul, isi). Judul kosong menandai baris pemisah."""
    year = res.year
    rows = [
        ("Proyek", title or "Model jaringan"),
        ("Varian", f"{variant_name} ({year})" if variant_name else str(year)),
        ("Tingkat beban", f"{fm(res.level * 100, 0)} % dari beban puncak varian"),
        ("Status hasil", RESULT_STATUS_TEXT.get(res.status, res.status)),
        ("Ringkasan", headline(res)),
        ("", ""),
    ]
    rows += [(label, _card_text(value, unit, word, hint)) for label, value, unit, _s, word, hint in cards(res)]
    rows += [("", "")] + [(f"Neraca: {label}", f"{value} {unit}") for label, value, unit in balance_rows(res)]
    rows += [("", "")] + [(label, value) for label, value, _mono in basis_rows(res)]
    rows += [("", "")] + [("Asumsi" if n == 0 else "", a) for n, a in enumerate(assumptions(res))]
    rows += [
        ("", ""),
        ("Konvensi", CONVENTION_NOTE),
        ("Diekspor", _dt.datetime.now().strftime("%d-%m-%Y %H:%M")),
        ("Aplikasi", f"NUSAGRID {__version__} (fondasi)"),
        ("Catatan", DISCLAIMER),
    ]
    return rows


# ------------------------------------------------------------------ Excel
_NAVY = "12304A"
_TONE_FILL = {"Waspada": "FFF1D6", "Galat": "FBE0E0"}


def export_result_workbook(res: PowerFlowResult, net, path: str, title: str = "", variant_name: str = "") -> None:
    """Satu buku: Ringkasan, lalu satu lembar per tabel. Ditulis ke berkas sementara lalu diganti, agar berkas lama
    tidak rusak bila penulisan gagal."""
    tables = result_tables(res, net)  # menolak hasil usang sebelum berkas apa pun dibuat
    write_workbook(path, "NUSAGRID: hasil aliran daya", summary_rows(res, title, variant_name), tables)


def write_workbook(path: str, heading: str, summary: list, tables: list) -> None:
    """Tulis buku hasil: lembar Ringkasan (judul, isi) lalu satu lembar per RTable. Dipakai juga oleh studi lain
    (engine.export_study), sehingga semua berkas hasil berbentuk sama."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Ringkasan"
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 110
    ws["A1"] = heading
    ws["A1"].font = Font(bold=True, size=16, color=_NAVY)
    for r, (label, value) in enumerate(summary, start=3):
        ws.cell(row=r, column=1, value=label or None).font = Font(bold=True, color="243746")
        c = ws.cell(row=r, column=2, value=value or None)
        c.alignment = Alignment(wrap_text=True, vertical="top")
    thin = Side(style="thin", color="D5DEE5")
    for t in tables:
        sh = wb.create_sheet(t.key)
        sh.append([c.header for c in t.cols])
        for i, col in enumerate(t.cols, start=1):
            cell = sh.cell(row=1, column=i)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor=_NAVY)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            sh.column_dimensions[get_column_letter(i)].width = col.width
        sh.row_dimensions[1].height = 30
        status_ix = next((i for i, c in enumerate(t.cols, start=1) if c.header == "Status"), None)
        for row in t.rows:
            sh.append(list(row))
            r = sh.max_row
            for i, col in enumerate(t.cols, start=1):
                cell = sh.cell(row=r, column=i)
                if col.nd is None and col.width <= 12:  # teks pendek (kode, arah, status) di tengah, tidak menempel angka
                    cell.alignment = Alignment(horizontal="center")
                if col.nd == SCI:
                    cell.number_format = "0.0E+00"
                elif col.nd == KV:
                    cell.number_format = "General"
                elif col.nd is not None:
                    cell.number_format = "0" if col.nd == 0 else "0." + "0" * col.nd
                cell.border = Border(bottom=thin)
            if status_ix is not None and t.key != "Pulau":
                fill = _TONE_FILL.get(row[status_ix - 1])
                if fill:
                    sh.cell(row=r, column=status_ix).fill = PatternFill("solid", fgColor=fill)
        sh.freeze_panes = "B2"
        _print_setup(sh, landscape=True)
        sh.auto_filter.ref = f"A1:{get_column_letter(len(t.cols))}{max(sh.max_row, 1)}"
    _print_setup(ws, landscape=False)
    tmp = path + ".tmp"
    wb.save(tmp)
    os.replace(tmp, path)


def _print_setup(ws, landscape: bool) -> None:
    """Cetak selebar satu halaman (tinggi bebas), kertas A4, judul kolom diulang pada tiap halaman."""
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    if landscape:
        ws.print_title_rows = "1:1"


# ------------------------------------------------------------------ CSV
def csv_num(v, nd: Optional[int]) -> str:
    """Bilangan format Indonesia untuk CSV, dengan jumlah desimal kolom; sel kosong untuk None."""
    if v is None:
        return ""
    if nd is None:
        return str(v)
    if nd == SCI:
        return sci(float(v))
    if nd == KV:
        return kv_text(v).replace(".", "")  # tanpa pemisah ribuan
    if nd == 0:
        return str(int(round(v)))
    text = format(Decimal(repr(float(v))).quantize(Decimal(1).scaleb(-nd)), "f").replace(".", ",")
    return text[1:] if text.startswith("-") and not text.strip("-0,") else text  # tanpa "-0,00"


def result_csv_name(base: str, year: int, key: str) -> str:
    return f"{base}_hasil-{year}_{key}.csv"


def export_result_csv(res: PowerFlowResult, net, folder: str, base: str = "NUSAGRID", title: str = "", variant_name: str = "") -> list:
    """Satu CSV per tabel ditambah Ringkasan. Pemisah titik koma, UTF-8 dengan BOM. Mengembalikan daftar jalur."""
    tables = result_tables(res, net)
    os.makedirs(folder, exist_ok=True)
    out = []
    path = os.path.join(folder, result_csv_name(base, res.year, "Ringkasan"))
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        w.writerow(["Butir", "Isi"])
        for label, value in summary_rows(res, title, variant_name):
            if label or value:
                w.writerow([label, value])
    out.append(path)
    for t in tables:
        path = os.path.join(folder, result_csv_name(base, res.year, t.key))
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
            w.writerow([c.header for c in t.cols])
            for row in t.rows:
                w.writerow([csv_num(v, c.nd) for v, c in zip(row, t.cols)])
        out.append(path)
    return out

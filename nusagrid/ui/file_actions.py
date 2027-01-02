"""Tindakan berkas: simpan, impor, dan ekspor.

Setiap tindakan punya dua lapis: metode `*_to` / `import_paths` yang bekerja pada jalur berkas tanpa
dialog (dapat diuji), dan metode berdialog yang meminta jalur lalu memanggil lapis pertama.
"""
from __future__ import annotations

import hashlib
import html
import logging
import math
import os
import re
import threading
from datetime import datetime
from typing import Optional

from PySide6.QtCore import QMarginsF, QObject, QRectF, QSettings, QSize, Signal, Slot
from PySide6.QtGui import QColor, QPageLayout, QPageSize, QPainter, QPdfWriter, QTextDocument
from PySide6.QtSvg import QSvgGenerator
from PySide6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMessageBox, QWidget

from ..core.constants import SEVERITY_LABEL
from ..core.document import Document
from ..core.excel_io import (
    ImportResult,
    export_csv,
    export_geojson,
    export_workbook,
    import_csv,
    import_workbook,
)
from ..core.geo_files import GeoFileError, export_kml, read_geo_file
from ..core.geo_match import GeoImportPlan, build_import_plan
from ..core.import_mpc import import_matpower, needs_base_kv
from ..engine.export import StaleResultError, export_result_csv, export_result_workbook
from ..engine.import_pp import import_pandapower
from ..engine.opf_period import OpfPeriodResult
from ..fmt import code
from .geo_import_dialog import GeoImportDialog
from .resources import SANS, sans
from .state import UiState
from .theme import theme

log = logging.getLogger(__name__)
TS_CSV_SHUTDOWN_S = 5.0  # jendela ditutup: tunggu ekspor CSV deret paling lama selama ini

# Baris popover: (judul, keterangan, tersedia pada versi ini)
IMPORT_ROWS = (
    ("Excel atau CSV, templat NUSAGRID", ".xlsx, .csv: tabel bus, saluran, trafo, pembangkit, beban", True),
    ("Kasus MATPOWER", ".m versi 2, mis. case14 sampai case118", True),
    ("Jaringan pandapower", ".json dari pandapower.to_json", True),
    ("PSS/E RAW", ".raw versi 33 dan 34", False),
    ("DIgSILENT PowerFactory", ".dgs, ekspor data jaringan", False),
    ("ETAP", ".xlsx, ekspor data editor", False),
    ("CIM / CGMES", ".xml, profil EQ dan TP", False),
    ("Lokasi dan rute (KML/GeoJSON)", ".kml, .kmz, .geojson: lokasi GI dan rute saluran ke model ini", True),
)
GEO_EXPORT_TEXT = "Titik GI dan rute saluran, dengan hasil studi bila sah"
EXPORT_ROWS = (
    ("Excel (.xlsx)", "Satu lembar per tabel, tahun varian aktif", True),
    ("CSV per tabel", "Pisah titik koma, angka format Indonesia", True),
    ("PSS/E RAW", "Versi 33, varian aktif", False),
    ("GeoJSON (GIS)", GEO_EXPORT_TEXT, True),
    ("Gambar diagram (.svg)", "Diagram satu garis pada zoom saat ini", True),
    ("Laporan validasi (.pdf)", "Daftar galat, peringatan, dan info", True),
    ("Hasil aliran daya (.xlsx)", "Ringkasan, bus, saluran, trafo, pembangkit, pulau, temuan", True),
    ("Hasil aliran daya, CSV per tabel", "Tabel yang sama, pisah titik koma", True),
    ("Hasil studi lain (.xlsx)", "Hubung singkat, tak seimbang, deret waktu, atau kapasitas tampung pada tab Analisis",
     True),
    # baris baru selalu ditambahkan di akhir supaya indeks baris lama tidak bergeser
    ("KML (Google Earth)", GEO_EXPORT_TEXT, True),
    ("Deret waktu, CSV per jam", "Tegangan, pembebanan, pembangkit, dan kendali setiap jam; pisah titik koma", True),
)
IMPORT_FILTERS = {
    0: "Excel atau CSV (*.xlsx *.csv);;Semua berkas (*)",
    1: "Kasus MATPOWER (*.m);;Semua berkas (*)",
    2: "Jaringan pandapower (*.json);;Semua berkas (*)",
    7: "Lokasi dan rute (*.kml *.kmz *.geojson *.json);;Semua berkas (*)",
}
GEO_IMPORT_ROW = 7  # impor ke model yang sedang terbuka, tidak mengganti model
UNAVAILABLE_NOTE = "belum tersedia pada versi ini"
RESULT_EXPORT_ROWS = (6, 7)  # baris yang hanya dapat dipakai bila ada hasil aliran daya yang sah
STUDY_EXPORT_ROW = 8  # hasil studi terpilih (hubung singkat atau tak seimbang): hanya bila hasilnya sah
KML_EXPORT_ROW = 9
TS_CSV_EXPORT_ROW = 10  # deret penuh hasil deret waktu: hanya bila studi Deret waktu terpilih dan hasilnya sah
TS_CSV_LABEL = "deret waktu (CSV)"
RESULT_NEEDED = {
    "none": "Hitung aliran daya dulu (F5)",
    "stale": "Hasil usang, hitung ulang dulu (F5)",
}
STUDY_NEEDED = {
    "pf": {"none": "Pilih Hubung singkat, Tak seimbang, Deret waktu, OPF, VVO, atau Kapasitas tampung pada tab "
                   "Analisis"},
    "opf": {"none": "Hitung OPF dulu (F5)", "stale": "Hasil OPF usang, hitung ulang dulu (F5)",
            "running": "OPF masih dihitung"},
    "vvo": {"none": "Hitung VVO dulu (F5)", "stale": "Hasil VVO usang, hitung ulang dulu (F5)",
            "running": "VVO masih dihitung"},
    "sc": {"none": "Hitung hubung singkat dulu (F5)", "stale": "Hasil hubung singkat usang, hitung ulang dulu (F5)"},
    "ub": {"none": "Hitung aliran daya tak seimbang dulu (F5)", "stale": "Hasil tak seimbang usang, hitung ulang dulu (F5)"},
    "ts": {"none": "Hitung deret waktu dulu (F5)", "stale": "Hasil deret waktu usang, hitung ulang dulu (F5)"},
    "hc": {"none": "Hitung kapasitas tampung dulu (F5)",
           "stale": "Hasil kapasitas tampung usang, hitung ulang dulu (F5)"},
}
STUDY_EXPORT_TEXT = {"sc": "Hubung singkat: ringkasan, arus gangguan per bus, temuan",
                     "ub": "Tak seimbang: ringkasan, tegangan dan pembebanan fasa, pulau, temuan",
                     "ts": "Deret waktu: ringkasan, bus, cabang, energi, profil, temuan",
                     "hc": "Kapasitas tampung: ringkasan, per bus, temuan, asumsi",
                     "opf": "OPF: ringkasan, pembangkit, bus (LMP) dan kendala (satu jam) atau jam dan BESS (periode), "
                            "asumsi",
                     "vvo": "VVO: ringkasan, tuas dan tegangan (satu jam) atau rugi per jam dan operasi (periode), "
                            "asumsi"}
FAULT_EXPORT_TEXT = "Gangguan satu titik: ringkasan, arus gangguan, cabang, sumber, tegangan bus, temuan"


def export_rows(pf_status: str, study: str = "pf", study_status: str = "none", sc_mode: str = "all") -> list:
    """Baris popover Ekspor: (judul, keterangan, dapat dipakai). Baris hasil mengikuti keabsahan hasil studinya.

    study, study_status: studi terpilih pada tab Analisis dan keabsahan hasilnya, untuk baris Hasil studi lain.
    sc_mode: mode halaman Hubung singkat ("all" | "point"), menentukan buku kerja yang diekspor.
    """
    rows = []
    for i, (t, s, ok) in enumerate(EXPORT_ROWS):
        if not ok:
            rows.append((t, f"{s} ({UNAVAILABLE_NOTE})", False))
        elif i in RESULT_EXPORT_ROWS and pf_status != "fresh":
            rows.append((t, RESULT_NEEDED.get(pf_status, RESULT_NEEDED["none"]), False))
        elif i == TS_CSV_EXPORT_ROW and (study != "ts" or study_status != "fresh"):
            need = STUDY_NEEDED["ts"] if study == "ts" else {"none": "Pilih Deret waktu pada tab Analisis, lalu hitung"}
            rows.append((t, need.get(study_status, need["none"]), False))
        elif i == STUDY_EXPORT_ROW:
            if study == "pf" or study_status != "fresh":
                need = STUDY_NEEDED[study]
                rows.append((t, need.get(study_status, need["none"]), False))
            else:
                text = FAULT_EXPORT_TEXT if study == "sc" and sc_mode == "point" else STUDY_EXPORT_TEXT[study]
                rows.append((t, text, True))
        else:
            rows.append((t, s, True))
    return rows


def safe_name(text: str, default: str = "NUSAGRID") -> str:
    """Nama berkas aman: huruf, angka, spasi, titik, garis bawah, dan tanda hubung."""
    s = re.sub(r"[^\w .\-]", "", text or "", flags=re.UNICODE).strip(" .")
    return s or default


def report_html(doc: Document, issues: list) -> str:
    """Isi laporan validasi dalam HTML sederhana yang dikenali QTextDocument."""
    n = {k: sum(1 for i in issues if i.sev == k) for k in ("alarm", "caution", "info")}
    now = datetime.now().strftime("%d-%m-%Y %H:%M")
    rows = []
    for i in issues:
        target = (code(i.id) if i.k == "bus" else i.id) if i.id else "Model"
        rows.append(
            "<tr>"
            f"<td>{html.escape(SEVERITY_LABEL[i.sev])}</td><td>{html.escape(i.rule)}</td><td>{html.escape(str(target))}</td>"
            f"<td><b>{html.escape(i.msg)}</b><br/>{html.escape(i.det)}</td></tr>"
        )
    body = "".join(rows) or '<tr><td colspan="4">Tidak ada temuan.</td></tr>'
    return (
        f"<h2>Laporan validasi model jaringan</h2>"
        f"<p>Model: {html.escape(doc.title)}<br/>Varian: {html.escape(doc.variant_name())}<br/>Dibuat: {now}</p>"
        f"<p>Ringkasan: {n['alarm']} galat, {n['caution']} peringatan, {n['info']} info.</p>"
        '<table border="1" cellspacing="0" cellpadding="5" width="100%">'
        '<tr bgcolor="#E3EBF1"><th align="left">Tingkat</th><th align="left">Aturan</th>'
        '<th align="left">Sasaran</th><th align="left">Temuan</th></tr>'
        f"{body}</table>"
        "<p><i>Data sintetis, bukan data resmi. Hasil wajib direview engineer berwenang sebelum dipakai "
        "untuk keputusan.</i></p>"
    )


def user_settings() -> QSettings:
    """Pengaturan pengguna NUSAGRID (folder terakhir, tampilan peta per berkas). Format mengikuti
    QSettings.defaultFormat(): pada aplikasi format bawaan sistem (di Windows registri), pada uji berkas INI di folder
    sementara (conftest), supaya uji tidak pernah menulis pengaturan pengguna yang sebenarnya."""
    return QSettings(QSettings.defaultFormat(), QSettings.Scope.UserScope, "NUSAGRID", "App")


class _Relay(QObject):
    """Penerima di utas antarmuka untuk hasil kerja utas latar: sinyal dari utas lain diantrekan ke sini."""

    done = Signal(object)

    def __init__(self, fn):
        super().__init__()
        self._fn = fn
        self.done.connect(self._deliver)

    @Slot(object)
    def _deliver(self, payload) -> None:
        self._fn(payload)


class FileActions:
    def __init__(self, parent: QWidget, doc: Document, state: UiState, diagram_view=None):
        self.parent, self.doc, self.state = parent, doc, state
        self.diagram_view = diagram_view
        self.settings = user_settings()
        self._csv_thread: Optional[threading.Thread] = None  # ekspor CSV deret penuh yang sedang berjalan
        self._csv_relay = _Relay(self._ts_csv_done)
        # Berkas tempat model sekarang terakhir disimpan atau dibuka (impor satu berkas); kunci tampilan peta.
        # None: model contoh atau gabungan beberapa CSV, yang tampilannya tidak disimpan.
        self.model_path: Optional[str] = None

    # ---------------------------------------------------------------- tampilan peta per berkas
    @staticmethod
    def map_view_key(path: str) -> str:
        digest = hashlib.sha1(os.path.normcase(os.path.abspath(path)).encode("utf-8")).hexdigest()[:12]
        return f"mapView/{digest}"

    def save_map_view(self) -> None:
        """Simpan pusat dan zoom peta model sekarang ke pengaturan pengguna (bukan ke berkas model).

        Tidak disimpan bila model tidak punya berkas, atau peta belum pernah tampil untuk model ini.
        """
        if not self.model_path or self.state.map_fit_pending:
            return
        lat, lon, zoom = self.state.map_view
        self.settings.setValue(self.map_view_key(self.model_path), f"{lat!r},{lon!r},{zoom!r}")

    def restore_map_view(self) -> bool:
        """Pulihkan tampilan peta tersimpan untuk berkas model sekarang; True bila ada. Bila tidak ada, peta
        disesuaikan ke semua GI (segera bila peta sedang tampil, selain itu saat peta berikutnya tampil)."""
        st = self.state
        view = None
        if self.model_path:
            raw = self.settings.value(self.map_view_key(self.model_path), "", type=str)
            try:
                view = tuple(float(v) for v in raw.split(","))
            except ValueError:
                view = None
            if view is not None and (len(view) != 3 or not all(math.isfinite(v) for v in view)):
                view = None
        if view is not None:
            st.map_fit_pending = False
            st.set_map_view(*view)
            return True
        st.map_fit_pending = True
        if st.view == "geo":
            st.map_fit()
        return False

    # ---------------------------------------------------------------- dialog (dapat diganti saat uji)
    def warn(self, title: str, text: str, details: str = "") -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.Ok, self.parent)
        if details:
            box.setDetailedText(details)
        box.exec()

    def confirm_import(self, res: ImportResult, name: str) -> bool:
        issues = res.issues
        n_e, n_w = len(res.errors), len(res.warnings)
        text = f"{name}: {res.summary()}.\n\nBerkas memuat {n_e} galat dan {n_w} peringatan. Baris bermasalah dilewati. Lanjutkan impor?"
        box = QMessageBox(QMessageBox.Icon.Question, "Impor dengan catatan", text, parent=self.parent)
        box.setDetailedText("\n".join(i.text() for i in issues))
        b_ok = box.addButton("Impor", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Batal", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is b_ok

    def confirm_geo_import(self, plan: GeoImportPlan) -> bool:
        """Dialog ringkasan impor lokasi dan rute; True bila pengguna memilih Terapkan (dapat diganti saat uji)."""
        return GeoImportDialog(plan, self.parent).exec() == QDialog.DialogCode.Accepted

    def show_geo_info(self, text: str, details: str) -> None:
        """Kotak informasi impor lokasi dan rute yang tidak mengubah apa pun (dapat diganti saat uji)."""
        box = QMessageBox(QMessageBox.Icon.Information, "Impor lokasi dan rute", text,
                          QMessageBox.StandardButton.Ok, self.parent)
        box.setDetailedText(details)
        box.exec()

    def ask_path_open(self, title: str, filt: str, multiple: bool = False):
        d = self._dir()
        if multiple:
            paths, _ = QFileDialog.getOpenFileNames(self.parent, title, d, filt)
            return paths
        path, _ = QFileDialog.getOpenFileName(self.parent, title, d, filt)
        return path

    def ask_path_save(self, title: str, name: str, filt: str) -> str:
        path, _ = QFileDialog.getSaveFileName(self.parent, title, os.path.join(self._dir(), name), filt)
        return path

    def ask_folder(self, title: str) -> str:
        return QFileDialog.getExistingDirectory(self.parent, title, self._dir())

    def _dir(self) -> str:
        d = self.settings.value("lastDir", "", type=str)
        return d if d and os.path.isdir(d) else os.path.expanduser("~")

    def _remember(self, path: str) -> None:
        d = path if os.path.isdir(path) else os.path.dirname(path)
        if d:
            self.settings.setValue("lastDir", d)

    # ---------------------------------------------------------------- simpan
    def save(self) -> bool:
        if not self.doc.path:
            return self.save_as()
        return self.save_to(self.doc.path)

    def save_as(self) -> bool:
        path = self.ask_path_save("Simpan model", safe_name(self.doc.title) + ".xlsx", "Excel templat NUSAGRID (*.xlsx)")
        if not path:
            return False
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        return self.save_to(path)

    def save_to(self, path: str) -> bool:
        d = self.doc
        try:
            export_workbook(d.net, path, d.year, d.title, d.variant_name())
        except OSError as exc:
            self.warn("Simpan gagal", f"Berkas tidak dapat ditulis: {exc.strerror or exc}", path)
            d.set_message(f"Simpan gagal: {os.path.basename(path)}")
            return False
        self._remember(path)
        self.model_path = path  # simpan sebagai: tampilan peta ikut berkas baru
        d.mark_saved(path)
        d.set_message(f"Model disimpan: {os.path.basename(path)}")
        return True

    # ---------------------------------------------------------------- impor
    def do_import(self, index: int) -> None:
        title, _sub, ok = IMPORT_ROWS[index]
        if not ok:
            self.doc.set_message(f"Impor {title}: {UNAVAILABLE_NOTE}. Gunakan templat Excel atau CSV NUSAGRID.")
            return
        if index == GEO_IMPORT_ROW:
            path = self.ask_path_open("Impor lokasi dan rute", IMPORT_FILTERS[index])
            if path:
                self.import_geo_to(path)
            return
        multiple = index == 0
        paths = self.ask_path_open("Impor jaringan", IMPORT_FILTERS[index], multiple=multiple)
        if paths:
            self.import_paths(list(paths) if multiple else [paths])

    def import_geo_to(self, path: str) -> bool:
        """Impor lokasi GI dan rute saluran dari KML, KMZ, atau GeoJSON ke model yang sedang terbuka, setelah
        ringkasannya disetujui. True bila model berubah (satu langkah riwayat)."""
        d = self.doc
        name = os.path.basename(path)
        try:
            feats, warnings = read_geo_file(path)
        except GeoFileError as e:
            self.warn("Impor lokasi dan rute gagal", str(e))
            d.set_message(f"Impor lokasi dan rute gagal: {name}")
            return False
        self._remember(path)
        plan = build_import_plan(d.net, feats, warnings)
        if plan.is_empty():
            if plan.site_matches or plan.line_matches:
                text = status = "Tidak ada perubahan: lokasi dan rute di berkas sudah sama dengan model."
            else:
                text = "Tidak ada GI atau saluran yang cocok."
                status = "Impor lokasi dan rute: tidak ada GI atau saluran yang cocok."
            self.show_geo_info(text, "\n".join(plan.summary_lines() + plan.warnings))
            d.set_message(status)
            return False
        if not self.confirm_geo_import(plan):
            d.set_message("Impor dibatalkan.")
            return False
        d.apply_geo_import(plan, name)
        d.set_message(f"Impor lokasi dan rute selesai: {len(plan.sites)} GI, {len(plan.routes)} saluran.")
        return True

    def ask_base_kv(self):
        """Tegangan dasar (kV) untuk berkas MATPOWER yang BASE_KV-nya 0; None bila dibatalkan (dapat diganti saat uji)."""
        value, ok = QInputDialog.getDouble(
            self.parent, "Tegangan dasar", "Berkas ini tidak memuat tegangan dasar bus. Tegangan dasar (kV):",
            138.0, 0.1, 10000.0, 2)
        return float(value) if ok else None

    def import_paths(self, paths: list) -> bool:
        exts = {os.path.splitext(p)[1].lower() for p in paths}
        if exts == {".xlsx"} and len(paths) == 1:
            res = import_workbook(paths[0])
        elif exts == {".csv"}:
            res = import_csv(paths)
        elif exts == {".m"} and len(paths) == 1:
            base_kv = 138.0
            if needs_base_kv(paths[0]):
                base_kv = self.ask_base_kv()
                if base_kv is None:
                    self.doc.set_message("Impor dibatalkan.")
                    return False
            res = import_matpower(paths[0], float(base_kv))
        elif exts == {".json"} and len(paths) == 1:
            res = import_pandapower(paths[0])
        else:
            self.warn("Impor gagal", "Pilih satu berkas .xlsx, .m, atau .json, atau satu atau beberapa berkas .csv templat NUSAGRID.")
            self.doc.set_message("Impor dibatalkan: jenis berkas tidak sesuai.")
            return False
        name = os.path.basename(paths[0]) + (f" dan {len(paths) - 1} berkas lain" if len(paths) > 1 else "")
        if not res.ok:
            lines = "\n".join(i.text() for i in res.issues[:30])
            if exts == {".m"}:
                text = f"{name} bukan kasus MATPOWER yang dapat dibaca."
            elif exts == {".json"}:
                errs = res.errors
                text = f"{name}: {errs[0].msg}" if errs else f"{name} bukan jaringan pandapower yang dapat dibaca."
            else:
                text = f"{name} bukan templat NUSAGRID yang dapat dipakai."
            self.warn("Impor gagal", text, lines)
            self.doc.set_message(f"Impor gagal: {name}")
            return False
        if res.issues and not self.confirm_import(res, name):
            self.doc.set_message("Impor dibatalkan.")
            return False
        stem = os.path.splitext(os.path.basename(paths[0]))[0]
        self._remember(paths[0])
        self.save_map_view()  # model lama ditutup
        self.doc.replace_model(res.net, f"Impor {name}: {res.summary()}", title=res.title or stem)
        self.model_path = paths[0] if len(paths) == 1 else None
        self.restore_map_view()
        self.doc.set_message(f"Impor selesai: {res.summary()}.")
        self._import_summary()
        return True

    def _import_summary(self) -> None:
        """Bila pemeriksa model menemukan sesuatu pada model yang baru diimpor, sebutkan jumlahnya per keyakinan.
        Temuan yang sudah diabaikan (lembar Pengecualian) tidak dihitung; jumlahnya disebut terpisah."""
        found = [i for i in self.state.issues if i.confidence]
        if not found:
            return
        n = {c: sum(1 for i in found if i.confidence == c) for c in ("tinggi", "sedang", "rendah")}
        n_ign = sum(1 for i in self.state.ignored_issues if i.confidence)
        text = (
            f"Pemeriksa model menemukan {len(found)} temuan dugaan kesalahan input: "
            f"{n['tinggi']} berkeyakinan tinggi, {n['sedang']} berkeyakinan sedang, {n['rendah']} berkeyakinan rendah"
            + (f" ({n_ign} diabaikan)." if n_ign else ".")
        )
        if self.show_import_summary(text):
            self.state.show_validation()

    def show_import_summary(self, text: str) -> bool:
        """Dialog ringkasan hasil impor; True bila pengguna memilih membuka panel Temuan (dapat diganti saat uji)."""
        box = QMessageBox(QMessageBox.Icon.Information, "Hasil impor", text, parent=self.parent)
        b_open = box.addButton("Buka Temuan", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Tutup", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is b_open

    # ---------------------------------------------------------------- ekspor
    def do_export(self, index: int) -> None:
        title, _sub, ok = EXPORT_ROWS[index]
        if not ok:
            self.doc.set_message(f"Ekspor {title}: {UNAVAILABLE_NOTE}.")
            return
        base = safe_name(self.doc.title)
        if index == 0:
            path = self.ask_path_save("Ekspor Excel", base + ".xlsx", "Excel (*.xlsx)")
            if path:
                self.export_xlsx_to(path if path.lower().endswith(".xlsx") else path + ".xlsx")
        elif index == 1:
            folder = self.ask_folder("Pilih folder untuk berkas CSV")
            if folder:
                self.export_csv_to(folder)
        elif index == 3:
            path = self.ask_path_save("Ekspor GeoJSON", base + ".geojson", "GeoJSON (*.geojson)")
            if path:
                self.export_geojson_to(path if path.lower().endswith((".geojson", ".json")) else path + ".geojson")
        elif index == 4:
            path = self.ask_path_save("Ekspor gambar diagram", base + ".svg", "Gambar SVG (*.svg)")
            if path:
                self.export_svg_to(path if path.lower().endswith(".svg") else path + ".svg")
        elif index == 5:
            path = self.ask_path_save("Ekspor laporan validasi", base + "-validasi.pdf", "PDF (*.pdf)")
            if path:
                self.export_pdf_to(path if path.lower().endswith(".pdf") else path + ".pdf")
        elif index == KML_EXPORT_ROW:
            path = self.ask_path_save("Ekspor KML", base + ".kml", "KML Google Earth (*.kml)")
            if path:
                self.export_kml_to(path if path.lower().endswith(".kml") else path + ".kml")
        elif index == STUDY_EXPORT_ROW:
            self._export_study(self.state.study, base)
        elif index == TS_CSV_EXPORT_ROW:
            st = self.state
            if st.study != "ts":  # pesan saja; dialog folder tidak dibuka
                self.doc.set_message("Pilih studi Deret waktu dulu.")
                return
            status = st.study_status("ts")
            if status != "fresh":
                need = STUDY_NEEDED["ts"].get(status, STUDY_NEEDED["ts"]["none"])
                self.doc.set_message(f"Ekspor {TS_CSV_LABEL}: {need.lower()}.")
                return
            folder = self.ask_folder("Pilih folder untuk CSV deret waktu")
            if folder:
                self.export_ts_csv_to(folder)
        elif index in RESULT_EXPORT_ROWS:
            status = self.state.pf_status()
            if status != "fresh":  # pesan saja; dialog berkas tidak dibuka
                self.doc.set_message(f"Ekspor hasil aliran daya: {RESULT_NEEDED.get(status, RESULT_NEEDED['none']).lower()}.")
                return
            res = self.state.pf_result
            if index == 6:
                name = f"{base}-hasil-aliran-daya-{res.year}-beban-{round(res.level * 100)}.xlsx"
                path = self.ask_path_save("Ekspor hasil aliran daya", name, "Excel (*.xlsx)")
                if path:
                    self.export_result_xlsx_to(path if path.lower().endswith(".xlsx") else path + ".xlsx")
            else:
                folder = self.ask_folder("Pilih folder untuk CSV hasil aliran daya")
                if folder:
                    self.export_result_csv_to(folder)

    def _export_study(self, study: str, base: str) -> None:
        st = self.state
        status = st.study_status(study) if study != "pf" else "none"
        if study == "pf" or status != "fresh":  # pesan saja; dialog berkas tidak dibuka
            self.doc.set_message(f"Ekspor hasil: {STUDY_NEEDED[study].get(status, STUDY_NEEDED[study]['none']).lower()}.")
            return
        res = st.study_result(study)
        if study == "sc" and st.sc_mode == "point":
            label = "gangguan satu titik"
            name = f"{base}-hasil-gangguan-satu-titik-{res.year}-{res.options.case}.xlsx"
        elif study == "sc":
            label = "hubung singkat"
            name = f"{base}-hasil-hubung-singkat-{res.year}-{res.case}.xlsx"
        elif study == "ts":
            label = "deret waktu"
            name = f"{base}-hasil-deret-waktu-{res.year}-jam-{res.start}-sampai-{res.start + res.hours - 1}.xlsx"
        elif study == "opf" and isinstance(res, OpfPeriodResult):
            label = "OPF periode"
            name = f"{base}-hasil-opf-periode-{res.year}-jam-{res.start}-sampai-{res.start + res.hours - 1}.xlsx"
        elif study == "opf":
            label = "OPF"
            name = f"{base}-hasil-opf-{res.year}.xlsx"
        elif study == "vvo":
            label = "VVO"
            name = f"{base}-hasil-vvo-{res.year}{'-periode' if res.scope == 'period' else ''}.xlsx"
        elif study == "hc":
            label = "kapasitas tampung"
            name = f"{base}-hasil-kapasitas-tampung-{res.year}.xlsx"
        else:
            label = "tak seimbang"
            name = f"{base}-hasil-tak-seimbang-{res.year}-beban-{round(res.level * 100)}.xlsx"
        path = self.ask_path_save(f"Ekspor hasil {label}", name, "Excel (*.xlsx)")
        if path:
            self.export_study_xlsx_to(study, path if path.lower().endswith(".xlsx") else path + ".xlsx")

    def export_opf(self, fmt: str) -> None:
        """Tombol Ekspor halaman OPF: "xlsx" (buku kerja) atau "csv" (satu berkas per tabel). Hanya hasil yang sah;
        selain itu pesan saja tanpa dialog."""
        status = self.state.study_status("opf")
        if status != "fresh":
            need = STUDY_NEEDED["opf"]
            self.doc.set_message(f"Ekspor hasil: {need.get(status, need['none'])}.")
            return
        if fmt == "xlsx":
            self._export_study("opf", safe_name(self.doc.title))
            return
        folder = self.ask_folder("Pilih folder untuk CSV OPF")
        if folder:
            self.export_opf_csv_to(folder)

    def export_opf_csv_to(self, folder: str) -> bool:
        """CSV hasil OPF: satu jam (`export_opf_csv`) atau periode (`export_opf_period_csv`)."""
        from ..engine.export_study import export_opf_csv, export_opf_period_csv

        d, res = self.doc, self.state.opf_result
        period = isinstance(res, OpfPeriodResult)
        fn = export_opf_period_csv if period else export_opf_csv
        return self._result_guard(
            "hasil OPF periode (CSV)" if period else "hasil OPF (CSV)", folder,
            lambda: fn(res, d.net, folder, safe_name(d.title), d.title, d.variant_name()),
        )

    def export_vvo(self, fmt: str) -> None:
        """Tombol Ekspor halaman VVO: "xlsx" (buku kerja) atau "csv" (satu berkas per tabel). Hanya hasil yang sah;
        selain itu pesan saja tanpa dialog."""
        status = self.state.study_status("vvo")
        if status != "fresh":
            need = STUDY_NEEDED["vvo"]
            self.doc.set_message(f"Ekspor hasil: {need.get(status, need['none'])}.")
            return
        if fmt == "xlsx":
            self._export_study("vvo", safe_name(self.doc.title))
            return
        folder = self.ask_folder("Pilih folder untuk CSV VVO")
        if folder:
            self.export_vvo_csv_to(folder)

    def export_vvo_csv_to(self, folder: str) -> bool:
        from ..engine.export_study import export_vvo_csv

        d, res = self.doc, self.state.vvo_result
        return self._result_guard(
            "hasil VVO (CSV)", folder,
            lambda: export_vvo_csv(res, folder, net=d.net, base=safe_name(d.title)),
        )

    def export_hc(self, fmt: str) -> None:
        """Tombol Ekspor halaman Kapasitas tampung: "xlsx" (buku kerja) atau "csv" (tabel per bus). Hanya hasil yang
        sah; selain itu pesan saja tanpa dialog."""
        st = self.state
        status = st.study_status("hc")
        if status != "fresh":
            self.doc.set_message(f"Ekspor hasil: {STUDY_NEEDED['hc'].get(status, STUDY_NEEDED['hc']['none']).lower()}.")
            return
        base = safe_name(self.doc.title)
        if fmt == "xlsx":
            self._export_study("hc", base)
            return
        folder = self.ask_folder("Pilih folder untuk CSV kapasitas tampung")
        if folder:
            self.export_hc_csv_to(folder)

    def export_hc_csv_to(self, folder: str) -> bool:
        from ..engine.export_study import export_hc_csv

        d, res = self.doc, self.state.hc_result
        return self._result_guard(
            "hasil kapasitas tampung (CSV)", folder,
            lambda: export_hc_csv(res, d.net, folder, safe_name(d.title), d.title, d.variant_name()),
        )

    def export_study_xlsx_to(self, study: str, path: str) -> bool:
        from ..engine.export_study import (
            export_fault_workbook,
            export_hc_workbook,
            export_opf_workbook,
            export_sc_workbook,
            export_ts_workbook,
            export_ub_workbook,
        )

        d = self.doc
        res = self.state.study_result(study)
        if study == "sc" and self.state.sc_mode == "point":
            fn, label = export_fault_workbook, "hasil gangguan satu titik"
        elif study == "sc":
            fn, label = export_sc_workbook, "hasil hubung singkat"
        elif study == "ts":
            fn, label = export_ts_workbook, "hasil deret waktu"
        elif study == "hc":
            fn, label = export_hc_workbook, "hasil kapasitas tampung"
        elif study == "opf" and isinstance(res, OpfPeriodResult):
            from ..engine.export_study import export_opf_period_workbook

            fn, label = export_opf_period_workbook, "hasil OPF periode"
        elif study == "opf":
            fn, label = export_opf_workbook, "hasil OPF"
        elif study == "vvo":
            from ..engine.export_study import export_vvo_workbook

            return self._result_guard("hasil VVO", path, lambda: export_vvo_workbook(
                res, path, net=d.net, title=d.title, variant_name=d.variant_name()))
        else:
            fn, label = export_ub_workbook, "hasil tak seimbang"
        return self._result_guard(label, path, lambda: fn(res, d.net, path, d.title, d.variant_name()))

    def _guard(self, label: str, path: str, fn) -> bool:
        try:
            fn()
        except OSError as exc:
            self.warn(f"Ekspor {label} gagal", f"Berkas tidak dapat ditulis: {exc.strerror or exc}", path)
            self.doc.set_message(f"Ekspor {label} gagal.")
            return False
        self._remember(path)
        self.doc.set_message(f"Ekspor {label}: {path}")
        return True

    def export_xlsx_to(self, path: str) -> bool:
        d = self.doc
        return self._guard("Excel", path, lambda: export_workbook(d.net, path, d.year, d.title, d.variant_name()))

    def export_csv_to(self, folder: str) -> bool:
        d = self.doc
        return self._guard("CSV", folder, lambda: export_csv(d.net, folder, safe_name(d.title)))

    def export_geojson_to(self, path: str) -> bool:
        """GeoJSON jaringan; hasil studi terpilih ikut ditulis bila sah (`canvas_view`)."""
        d, view = self.doc, self.state.canvas_view()
        return self._guard("GeoJSON", path, lambda: export_geojson(d.net, path, d.year, view))

    def export_kml_to(self, path: str) -> bool:
        """KML jaringan untuk Google Earth; hasil studi terpilih ikut ditulis bila sah (`canvas_view`)."""
        d, view = self.doc, self.state.canvas_view()
        return self._guard("KML", path, lambda: export_kml(d.net, path, d.year, view))

    def _result_guard(self, label: str, path: str, fn) -> bool:
        """Seperti _guard, ditambah penolakan hasil yang tidak lagi sesuai model (diperiksa ulang saat menulis)."""
        try:
            return self._guard(label, path, fn)
        except StaleResultError as exc:
            self.doc.set_message(f"Ekspor {label} dibatalkan: {exc}")
            return False

    def export_result_xlsx_to(self, path: str) -> bool:
        d, res = self.doc, self.state.pf_result
        return self._result_guard(
            "hasil aliran daya", path, lambda: export_result_workbook(res, d.net, path, d.title, d.variant_name())
        )

    def export_result_csv_to(self, folder: str) -> bool:
        d, res = self.doc, self.state.pf_result
        return self._result_guard(
            "hasil aliran daya (CSV)",
            folder,
            lambda: export_result_csv(res, d.net, folder, safe_name(d.title), d.title, d.variant_name()),
        )

    # ---------------------------------------------------------------- CSV deret penuh (utas latar)
    @property
    def ts_csv_running(self) -> bool:
        return self._csv_thread is not None

    def export_ts_csv_to(self, folder: str) -> bool:
        """Tulis deret penuh hasil deret waktu (export_ts_csv) ke `folder` di utas latar: setahun pada 2.000 bus
        memakan waktu hampir satu menit dan ratusan MB. Hasil usang ditolak sebelum utas dimulai; hanya satu ekspor
        berjalan. True bila ekspor dimulai; pesan status menyusul saat selesai atau gagal."""
        from ..engine import export_study

        d, res = self.doc, self.state.ts_result
        if self._csv_thread is not None:
            d.set_message(f"Ekspor {TS_CSV_LABEL} masih berjalan. Tunggu sampai selesai.")
            return False
        net = d.net  # model tidak diubah di tempat (salin-saat-tulis), jadi aman dibaca utas latar
        try:
            export_study.check_current(res, net)
        except StaleResultError as exc:
            d.set_message(f"Ekspor {TS_CSV_LABEL} dibatalkan: {exc}")
            return False
        base, title, variant = safe_name(d.title), d.title, d.variant_name()
        relay = self._csv_relay

        def work() -> None:
            try:
                payload = (folder, export_study.export_ts_csv(res, net, folder, base, title, variant), None)
            except Exception as exc:  # galat di utas latar dilaporkan di utas antarmuka
                payload = (folder, None, exc)
            try:
                relay.done.emit(payload)
            except RuntimeError:  # objek Qt relay sudah dihapus: aplikasi sedang keluar
                log.warning("Ekspor %s selesai sesudah jendela dihapus; hasilnya tidak ditampilkan.", TS_CSV_LABEL)

        self._csv_thread = threading.Thread(target=work, name="ekspor-csv-deret", daemon=True)
        self._csv_thread.start()
        d.set_message(f"Ekspor {TS_CSV_LABEL}: menulis berkas di latar ke {folder}…")
        return True

    def shutdown_ts_csv(self) -> None:
        """Jendela ditutup: tunggu utas ekspor CSV paling lama TS_CSV_SHUTDOWN_S. Bila belum selesai, dicatat ke log dan
        penutupan berlanjut; berkas yang belum lengkap tetap bernama `.part`."""
        thread = self._csv_thread
        if thread is None:
            return
        thread.join(TS_CSV_SHUTDOWN_S)
        if thread.is_alive():
            log.warning("Ekspor %s belum selesai sesudah %g s; penutupan dilanjutkan.", TS_CSV_LABEL, TS_CSV_SHUTDOWN_S)

    def _ts_csv_done(self, payload) -> None:
        folder, paths, exc = payload
        thread, self._csv_thread = self._csv_thread, None
        if thread is not None:
            thread.join(1.0)
        d = self.doc
        if exc is None:
            self._remember(folder)
            d.set_message(f"Ekspor {TS_CSV_LABEL}: {len(paths)} berkas di {folder}")
        elif isinstance(exc, StaleResultError):
            d.set_message(f"Ekspor {TS_CSV_LABEL} dibatalkan: {exc}")
        else:
            text = f"Berkas tidak dapat ditulis: {exc.strerror or exc}" if isinstance(exc, OSError) else str(exc)
            self.warn(f"Ekspor {TS_CSV_LABEL} gagal", text, folder)
            d.set_message(f"Ekspor {TS_CSV_LABEL} gagal.")

    def export_svg_to(self, path: str) -> bool:
        view = self.diagram_view
        if view is None or view.scene() is None:
            self.doc.set_message("Ekspor gambar gagal: diagram belum tersedia.")
            return False
        zoom = self.state.zoom

        def write():
            scene = view.scene()
            rect = scene.sceneRect()
            if rect.isEmpty():
                rect = scene.itemsBoundingRect()
            gen = QSvgGenerator()
            gen.setFileName(path)
            gen.setSize(QSize(int(rect.width() * zoom), int(rect.height() * zoom)))
            gen.setViewBox(QRectF(0, 0, rect.width(), rect.height()))
            gen.setTitle(f"NUSAGRID: diagram satu garis, {self.doc.variant_name()}")
            gen.setDescription("Data ilustrasi, bukan data resmi.")
            p = QPainter(gen)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillRect(QRectF(0, 0, rect.width(), rect.height()), QColor(theme.p["surface"]))
            scene.render(p, QRectF(0, 0, rect.width(), rect.height()), rect)
            p.end()

        return self._guard("diagram", path, write)

    def export_pdf_to(self, path: str) -> bool:
        issues = list(self.state.issues)
        doc = self.doc

        def write():
            w = QPdfWriter(path)
            w.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
            w.setPageMargins(QMarginsF(16, 16, 16, 16), QPageLayout.Unit.Millimeter)
            w.setTitle(f"Laporan validasi {doc.title}")
            td = QTextDocument()
            f = sans(10)
            f.setFamily(SANS)
            td.setDefaultFont(f)
            td.setHtml(report_html(doc, issues))
            td.print_(w)

        return self._guard("laporan validasi", path, write)


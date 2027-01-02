"""Keadaan antarmuka (alat aktif, tampilan, zoom, lapisan, urutan tabel, filter) dan aksinya.

Dipisahkan dari Document: Document hanya memegang isi model dan riwayatnya, sedangkan keadaan di sini
hilang tanpa memengaruhi model. Perilaku diporting dari prototipe (comp.js): pemilihan bus per alat,
klik kanvas, aturan alat per tampilan, dan pesan status.
"""
from __future__ import annotations

import copy
import logging
import math
import threading
import time
from dataclasses import dataclass, replace
from typing import Optional

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication

from ..core.constants import DIAGRAM_H, DIAGRAM_W, KIND_NAME
from ..core.diagnose import diagnose
from ..core.document import EV_MODEL, EV_YEAR, Document
from ..core.geo import MAX_LAT, fit_view, normalize_geo
from ..core.model import in_service
from ..core.validate import validate, worst_by_element
from ..core.viewmodel import Ctx, default_sort_key
from ..engine import opf as _opf
from ..engine import opf_period as _opf_period
from ..engine import vvo as _vvo
from ..fmt import code, fm


@dataclass(frozen=True)
class Tool:
    key: str
    name: str
    shortcut: str
    hint: str
    icon: str


TOOLS = (
    Tool("select", "Pilih", "V", "Klik elemen pada diagram, tabel, atau pohon model untuk memilih dan mengubah propertinya.", "select"),
    Tool("bus", "Bus", "B", "Klik pada kanvas untuk menempatkan bus baru.", "el_bus"),
    Tool("line", "Saluran", "L", "Klik bus asal, lalu bus tujuan.", "el_line"),
    Tool("trafo", "Trafo", "T", "Klik bus asal, lalu bus tujuan.", "el_transformer"),
    Tool("trafo3", "Trafo 3 belitan", "R", "Klik bus HV, lalu MV, lalu LV.", "el_transformer3"),
    Tool("gen", "Pembangkit", "G", "Klik sebuah bus untuk memasang pembangkit.", "el_generator"),
    Tool("load", "Beban", "D", "Klik sebuah bus untuk memasang beban.", "el_load"),
    Tool("bess", "BESS", "E", "Klik sebuah bus untuk memasang BESS.", "el_battery"),
    Tool("cap", "Shunt", "K", "Klik sebuah bus untuk memasang shunt (kapasitor atau reaktor).", "el_capacitor"),
    Tool("switch", "Saklar", "S", "Klik dua bus yang dihubungkan saklar.", "el_switch"),
)
LINK_TOOLS = ("line", "trafo", "switch")  # alat dua klik: bus asal lalu bus tujuan
TOOL = {t.key: t for t in TOOLS}

VIEWS = (("skema", "Skematik", "view_schematic"), ("geo", "Geografik", "view_map"), ("tabel", "Tabel data", "view_table"))
TABLE_KINDS = ("bus", "line", "trafo", "trafo3", "gen", "load", "cap", "switch")  # urut KIND_ORDER

ZOOM_MIN, ZOOM_MAX, ZOOM_STEP = 0.5, 2.0, 0.25  # zoom diagram satu garis (faktor skala)
MAP_ZOOM_MIN, MAP_ZOOM_MAX = 1.0, 19.0  # zoom peta (tingkat Web Mercator; pecahan boleh), terpisah dari zoom diagram

# Tingkat beban yang dapat dipilih pada tab Aliran daya (terhadap beban puncak varian)
PF_LEVELS = ((1.0, "100 %"), (0.8, "80 %"), (0.6, "60 %"))

MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)  # 29 Februari dilewati profil 8.760 jam

log = logging.getLogger(__name__)

TS_PLAY_MS = 250  # tombol putar deret waktu: 4 jam per detik
TS_SHUTDOWN_MS = 5000  # jendela ditutup: tunggu utas deret waktu (dan kapasitas tampung) paling lama selama ini
_ORPHANS: list = []  # utas latar yang belum berhenti saat jendela ditutup; dirujuk supaya tidak dihapus Qt

MAP_BUS_GAP = 160  # bus baru dari peta: diletakkan di tepi kanan diagram, sejauh ini dari bus paling kanan

# OPF berjalan di proses `spawn` (engine.opf_job, tanpa Qt) supaya Batal langsung berlaku (terminate). Fungsi yang
# dijalankan proses itu dibaca dari atribut ini saat Hitung ditekan; harus fungsi tingkat modul (di-pickle ke proses
# anak). Uji menggantinya dengan fungsi di folder tests: monkeypatch `engine.opf.run_opf` tidak sampai ke proses anak.
_opf_target = _opf.run_opf
# VVO memakai pola yang sama (OpfJob dengan kemajuan): fungsi tingkat modul yang dijalankan proses anak.
_vvo_target = _vvo.run_vvo
OPF_PROGRESS_S = 0.1  # kemajuan OPF periode: sama seperti VVO di bawah
VVO_PROGRESS_S = 0.1  # kemajuan VVO diteruskan ke antarmuka paling sering sekali per selang ini (dan jam terakhir)


class _TsWorker(QObject):
    """Hitungan deret waktu di utas latar (QThread). `net` adalah salinan model milik pekerja."""

    progressed = Signal(int, int)  # jam selesai, jumlah jam
    finished = Signal(object)  # (pekerja, hasil atau None bila dibatalkan, galat atau None)

    def __init__(self, net, year: int, start: int, hours: int, options: dict, curtail: bool = True):
        super().__init__()
        self.args = (net, year, start, hours, options)  # options: UiState.pf_options() saat Hitung ditekan
        self.curtail = curtail  # UiState.ts_curtail saat Hitung ditekan
        self.cancel = threading.Event()

    @Slot()
    def run(self) -> None:
        last = [0, time.monotonic()]

        def progress(done: int, total: int) -> None:
            now = time.monotonic()
            if done == total or (done - last[0]) * 100 >= total or now - last[1] >= 0.2:
                last[:] = done, now
                self.progressed.emit(done, total)

        try:
            from ..engine import PowerFlowOptions, timeseries

            net, year, start, hours, options = self.args
            opt = timeseries.TimeSeriesOptions(start=start, hours=hours, pf=PowerFlowOptions(**options),
                                               curtail=self.curtail)
            res = timeseries.run_time_series(net, year, opt, progress=progress, cancel=self.cancel.is_set)
            self.finished.emit((self, res, None))
        except Exception as exc:  # galat di utas latar tidak boleh hilang tanpa jejak
            self.finished.emit((self, None, exc))
        finally:
            QThread.currentThread().quit()


class _HcWorker(QObject):
    """Hitungan kapasitas tampung di utas latar (QThread). `net` adalah salinan model milik pekerja. Studi besar
    dibagi mesin ke proses ganda; `cancel` juga menghentikan proses itu."""

    progressed = Signal(int, int)  # bus selesai, jumlah bus dihitung
    finished = Signal(object)  # (pekerja, hasil atau None bila dibatalkan, galat atau None)

    def __init__(self, net, year: int, options):
        super().__init__()
        self.args = (net, year, options)  # options: UiState.hc_run_options() saat Hitung ditekan
        self.cancel = threading.Event()

    @Slot()
    def run(self) -> None:
        last = [0.0]

        def progress(done: int, total: int) -> None:
            now = time.monotonic()
            if done == total or now - last[0] >= 0.1:
                last[0] = now
                self.progressed.emit(done, total)

        try:
            from ..engine import hosting

            net, year, options = self.args
            res = hosting.run_hosting_capacity(net, year, options, progress=progress, cancel=self.cancel.is_set)
            self.finished.emit((self, res, None))
        except Exception as exc:  # galat di utas latar tidak boleh hilang tanpa jejak
            self.finished.emit((self, None, exc))
        finally:
            QThread.currentThread().quit()


class _HcYearWorker(QObject):
    """Periksa setahun kapasitas tampung di utas latar (QThread). `net` adalah salinan model milik pekerja; `base`
    hasil deret waktu setahun yang hanya dibaca."""

    progressed = Signal(int, int)  # jam selesai, jumlah jam
    finished = Signal(object)  # (pekerja, YearCheck atau None bila dibatalkan, galat atau None)

    def __init__(self, net, year: int, bus_id: str, kind: str, mw: float, options, base=None):
        super().__init__()
        self.args = (net, year, bus_id, kind, mw, options)  # options: UiState.hc_run_options() saat Periksa ditekan
        self.base = base
        self.cancel = threading.Event()

    @Slot()
    def run(self) -> None:
        last = [0.0]

        def progress(done: int, total: int) -> None:
            now = time.monotonic()
            if done == total or now - last[0] >= 0.1:
                last[0] = now
                self.progressed.emit(done, total)

        try:
            from ..engine import hosting_year

            res = hosting_year.check_year(*self.args, base=self.base, progress=progress, cancel=self.cancel.is_set)
            self.finished.emit((self, res, None))
        except Exception as exc:  # galat di utas latar tidak boleh hilang tanpa jejak
            self.finished.emit((self, None, exc))
        finally:
            QThread.currentThread().quit()


class UiState(QObject):
    """Satu sumber kebenaran untuk keadaan tampilan. Memberi sinyal `changed(bagian)`."""

    changed = Signal(str)
    before_run = Signal()  # sebelum run_study: halaman menyimpan isian yang belum disimpan
    ts_progressed = Signal(int, int)  # kemajuan deret waktu; sinyal sendiri supaya halaman tidak dibangun ulang
    hc_progressed = Signal(int, int)  # kemajuan kapasitas tampung (bus selesai, jumlah bus)
    yc_progressed = Signal(int, int)  # kemajuan periksa setahun (jam selesai, jumlah jam)
    hc_export = Signal(str)  # tombol Ekspor halaman Kapasitas tampung: "xlsx" | "csv" (MainWindow -> FileActions)
    _diag_done = Signal(object)  # (generasi, penyebab, tak sempat, galat) dari utas latar; antre ke utas Qt
    _opf_done = Signal(object)  # (OpfJob, pesan) dari utas penunggu OPF; antre ke utas Qt
    opf_export = Signal(str)  # tombol Ekspor halaman OPF: "xlsx" | "csv" (MainWindow -> FileActions)
    _opf_prog = Signal(object)  # (OpfJob, selesai, jumlah) dari utas penunggu OPF
    opf_progressed = Signal(int, int)  # kemajuan OPF periode; sinyal sendiri supaya halaman tidak dibangun ulang
    _vvo_done = Signal(object)  # (OpfJob, pesan) dari utas penunggu VVO; antre ke utas Qt
    _vvo_prog = Signal(object)  # (OpfJob, selesai, jumlah) dari utas penunggu VVO
    vvo_progressed = Signal(int, int)  # kemajuan VVO; sinyal sendiri supaya halaman tidak dibangun ulang
    vvo_export = Signal(str)  # tombol Ekspor halaman VVO: "xlsx" | "csv" (MainWindow -> FileActions)

    def __init__(self, doc: Document):
        super().__init__()
        self.doc = doc
        self.view = "skema"
        self.tool = "select"
        # bus yang sudah diklik alat sambungan: id bus asal (saluran, trafo, saklar), atau tuple (HV,) lalu (HV, MV)
        # untuk trafo tiga belitan
        self.pend = None
        self.zoom = 1.0
        # Tampilan peta: (lintang pusat, bujur pusat, zoom). Ukuran viewport terakhir dilaporkan GeoView untuk
        # "Sesuaikan". Selama map_fit_pending, peta disesuaikan ke semua GI saat berikutnya tampil (awal aplikasi, atau
        # berkas dibuka tanpa tampilan tersimpan; lihat FileActions.restore_map_view).
        self.map_view: tuple = (0.0, 0.0, 1.5)
        self.map_size: tuple = (800.0, 600.0)
        self.map_fit_pending = True
        self.ly_label = True
        self.ly_plan = True
        self.ly_result = True  # lapisan Hasil: label tegangan dan pembebanan hasil aliran daya pada kanvas
        self.tbl = "bus"
        self.sort_key = "id"
        self.sort_dir = 1
        self.open = {
            "bus": True, "line": True, "trafo": False, "trafo3": False,
            "gen": False, "load": False, "cap": False, "switch": False,
        }
        self.query = ""
        self.vfilter = "all"
        self.rtab = "prop"
        self.popup: Optional[str] = None
        self.issues: list = []
        self.sev: dict = {}
        self.ignored_issues: list = []  # temuan pemeriksa model yang diabaikan pengguna (kuncinya ada di net.ignored)
        self.pf_result = None  # hasil aliran daya terakhir (engine.PowerFlowResult); dihitung bila diminta, tidak otomatis
        self.pf_level = 1.0
        self.pf_q_limits = True  # berlakukan batas Q pembangkit pada aliran daya
        self.pf_tap_control = True  # jalankan kontrol tap OLTC
        self.pf_shunt_control = True  # jalankan kendali tingkat shunt
        self.pf_dist_slack = False  # slack terdistribusi menurut bobot pembangkit
        self.diag_causes: Optional[list] = None  # penyebab DG11 (engine.diagnose_pf.Cause); None bila belum atau sudah usang
        self.diag_skipped: list = []  # langkah diagnosis yang tidak sempat diperiksa
        self.diag_pending = False
        self.diag_cancelling = False
        self._diag_gen = 0  # naik tiap hasil aliran daya atau model berganti; hasil latar dari generasi lain dibuang
        self._diag_cancel = threading.Event()
        self._diag_done.connect(self._on_diag_done)
        self._pf_overlay = None  # indeks hasil untuk digambar; dibangun ulang saat pf_result diganti
        # Tab Analisis memuat empat studi; `study` memilih halaman yang tampil dan hasil yang digambar pada kanvas
        self.study = "pf"
        self.sc_result = None  # engine.shortcircuit.ShortCircuitResult
        self.sc_case = "max"
        self.sc_standard = "iec"  # "iec" | "ansi": standar hasil semua bus dan tugas pemutus
        # Halaman Hubung singkat punya dua mode: semua bus (sc_result) atau satu titik gangguan (fault_result)
        self.sc_mode = "all"  # "all" | "point"
        self.fault_point = None  # engine.fault_case.FaultPoint; None = belum dipilih
        self._fault_memo: list = []  # (model, titik sebelum dipangkas saat model itu ditinggalkan), untuk undo/redo
        self._net = doc.net  # model saat peristiwa model terakhir
        self.fault_kind = "3ph"
        self.fault_rf = 0.0  # ohm
        self.fault_xf = 0.0  # ohm
        self.fault_result = None  # engine.fault.FaultResult
        self.ub_result = None  # engine.unbalanced.UnbalancedResult
        self.ub_level = 1.0
        self.ts_result = None  # engine.timeseries.TimeSeriesResult
        self.ts_period = "day"  # "day" | "week" | "year"
        self.ts_date = (1, 15)  # (bulan, tanggal) mulai; tidak dipakai periode "year"
        self.ts_hour: Optional[int] = None  # baris hasil yang ditampilkan kanvas; None = kondisi terburuk
        self.ts_curtail = True  # chip "Batasi PLTS/PLTB": TimeSeriesOptions.curtail hitungan berikutnya
        self.ts_running = False
        self.ts_cancelling = False
        self.ts_progress = (0, 0)
        self.ts_playing = False  # tombol putar: ts_hour maju satu jam tiap tik
        self._ts_play_restart = False  # tik berikutnya mulai dari jam pertama
        self._ts_timer = QTimer(self)
        self._ts_timer.setInterval(TS_PLAY_MS)
        self._ts_timer.timeout.connect(self._ts_tick)
        self._ts_thread: Optional[QThread] = None
        self._ts_worker: Optional[_TsWorker] = None
        self._ts_memo = None  # (kunci, status): sidik model mahal pada model berprofil 8.760 jam
        # Kapasitas tampung: opsi studi disimpan di keadaan antarmuka, bukan di model. Opsi aliran daya (`pf`) diisi
        # dari pilihan aliran daya saat dihitung (hc_run_options).
        from ..engine.hosting import HostingOptions

        self.hc_options = HostingOptions()
        self.hc_picked: tuple = ()  # daftar bus pilihan "Terpilih", diingat saat berpindah ke Semua atau per kV
        self.hc_kv: Optional[float] = None  # tegangan pilihan "per kV" terakhir
        self.hc_result = None  # engine.hosting.HostingResult
        self.hc_running = False
        self.hc_cancelling = False
        self.hc_progress = (0, 0)
        self._hc_thread: Optional[QThread] = None
        self._hc_worker: Optional[_HcWorker] = None
        self._hc_memo = None  # (hasil, model, kunci, status): sidik model mahal pada model besar
        self.hc_view = "pv"  # jenis yang diwarnai pada kanvas: "pv" atau "load"
        self._hc_drawn = None  # kunci overlay kapasitas tampung yang terakhir digambar (_hc_canvas_key)
        self.year_check = None  # engine.hosting_year.YearCheck
        self.yc_running = False
        self.yc_cancelling = False
        self.yc_progress = (0, 0)
        self._yc_thread: Optional[QThread] = None
        self._yc_worker: Optional[_HcYearWorker] = None
        self._yc_memo = None  # (hasil, model, kunci, status)
        # OPF: opsi studi di keadaan antarmuka, hitungan di proses terpisah yang dipantau utas penunggu (OpfJob)
        self.opf_options = _opf.OpfOptions()
        self.opf_result = None  # engine.opf.OpfResult
        self.opf_running = False
        self._opf_job = None  # engine.opf_job.OpfJob yang berjalan
        self._opf_stopping: list = []  # OpfJob yang dibatalkan tetapi utas penunggunya belum selesai
        self._opf_done.connect(self._on_opf_signal)
        self._opf_prog.connect(self._on_opf_progress)
        self._opf_progress = None  # (selesai, jumlah) hitungan periode yang berjalan
        self._opf_clock = (0.0, 0.0)  # (waktu mulai, waktu laporan kemajuan terakhir), time.monotonic
        self._opf_memo = None  # (hasil, model, kunci, status)
        self._opf_drawn = None  # kunci overlay OPF yang terakhir digambar (_opf_canvas_key)
        # VVO: pola OPF (opsi di keadaan antarmuka, hitungan di proses terpisah), dengan kemajuan per jam/pulau
        self.vvo_options = _vvo.VvoOptions()
        self.vvo_result = None  # engine.vvo.VvoResult
        self.vvo_running = False
        self._vvo_job = None
        self._vvo_stopping: list = []
        self._vvo_progress = None  # (selesai, jumlah) hitungan yang berjalan
        self._vvo_done.connect(self._on_vvo_signal)
        self._vvo_prog.connect(self._on_vvo_progress)
        self._vvo_memo = None  # (hasil, model, kunci, status)
        self._vvo_drawn = None  # kunci overlay VVO yang terakhir digambar (_vvo_canvas_key)
        self._rev = 0  # naik tiap model atau varian berubah
        self._study_overlay = None
        self.refresh_analysis()
        doc.subscribe(self._on_doc)

    # ------------------------------------------------------------ analisis (validasi)
    def refresh_analysis(self) -> None:
        net = self.doc.net
        found = diagnose(net, self.doc.year)  # satu kali per penyegaran
        skip = set(net.ignored)
        self.issues = validate(net, self.doc.year) + [i for i in found if i.ignore_key not in skip]
        self.ignored_issues = [i for i in found if i.ignore_key in skip]
        self.sev = worst_by_element(self.issues)

    def high_confidence(self) -> list:
        """Temuan pemeriksa model yang berkeyakinan tinggi dan punya patch (bahan "Perbaiki semua")."""
        return [i for i in self.issues if i.confidence == "tinggi" and i.patch is not None]

    def _on_doc(self, ev: str) -> None:
        if ev in (EV_MODEL, EV_YEAR):
            self._rev += 1
            self.refresh_analysis()
            self._diag_invalidate()
            self._ts_follow_model()
        if ev == EV_MODEL:
            self._follow_fault_point()

    def _follow_fault_point(self) -> None:
        """Titik gangguan ikut riwayat: bila model berganti memangkasnya, titik lama disimpan bersama model yang
        ditinggalkan; bila undo atau redo mengembalikan model itu (objek yang sama), titiknya dipulihkan."""
        left, self._net = self._net, self.doc.net
        history = [h.snap for h in self.doc.past + self.doc.future] + [self._net]
        self._fault_memo = [(n, p) for n, p in self._fault_memo if any(n is h for h in history)]
        before = self.fault_point
        restored = next((p for n, p in self._fault_memo if n is self._net), None)
        if restored is not None:
            self.fault_point = restored
        self._prune_fault_point()
        if before is not None and self.fault_point != before:
            self._fault_memo = [(n, p) for n, p in self._fault_memo if n is not left] + [(left, before)]

    def _prune_fault_point(self) -> None:
        """Titik gangguan mengikuti model: dikosongkan bila elemennya hilang, sirkuit kembali ke 1 bila tak ada lagi."""
        p = self.fault_point
        if p is None:
            return
        e = self.doc.net.get(p.kind, p.id)
        if e is None:
            self.fault_point = None
        elif p.kind == "line" and p.circuit > int(e.ckt or 1):
            self.fault_point = replace(p, circuit=1)

    def ctx(self) -> Ctx:
        return Ctx(self.doc.net, self.doc.year, self.sev, self.pf_view())

    def counts(self) -> tuple:
        n_e = sum(1 for i in self.issues if i.sev == "alarm")
        n_w = sum(1 for i in self.issues if i.sev == "caution")
        n_i = sum(1 for i in self.issues if i.sev == "info")
        return n_e, n_w, n_i

    # ------------------------------------------------------------ alat
    def tool_off(self, key: str) -> bool:
        return self.view != "skema" and key not in ("select", "bus")

    def set_tool(self, key: str) -> None:
        t = TOOL[key]
        self.tool = key
        self.pend = None
        self.doc.set_message(f"Alat {t.name}: {t.hint}")
        self.changed.emit("tool")

    def request_tool(self, key: str) -> None:
        if self.tool_off(key):
            self.doc.set_message(f"Alat {TOOL[key].name} tersedia di tampilan Skematik.")
            return
        self.set_tool(key)

    def cancel_tool(self) -> None:
        self.tool = "select"
        self.pend = None
        self.doc.set_message("Alat dibatalkan.")
        self.changed.emit("tool")

    def _finish_tool(self) -> None:
        self.tool = "select"
        self.pend = None
        self.rtab = "prop"
        self.changed.emit("tool")
        self.changed.emit("rtab")

    # ------------------------------------------------------------ tampilan dan varian
    def set_view(self, view: str) -> None:
        if view == self.view:
            return
        self.view = view
        self.pend = None
        if view == "geo" and self.tool not in ("select", "bus"):
            self.tool = "select"
        if view == "tabel":
            self.tool = "select"
        self.changed.emit("view")

    def set_year(self, year: int) -> None:
        self.pend = None
        self.doc.set_year(year)
        self.changed.emit("pend")

    # ------------------------------------------------------------ pemilihan
    def select_el(self, kind: str, ident: str) -> None:
        self.doc.select(kind, ident)
        self.pend = None
        if self.rtab != "prop":
            self.rtab = "prop"
            self.changed.emit("rtab")
        self.changed.emit("pend")

    def clear_selection(self) -> None:
        self.doc.select(None)

    def pend_buses(self) -> tuple:
        """Id bus yang sudah diklik alat sambungan yang sedang berjalan (urut klik)."""
        p = self.pend
        if not p:
            return ()
        return p if isinstance(p, tuple) else (p,)

    def pend_hint(self) -> str:
        """Panduan klik berikutnya bagi alat sambungan yang sudah punya bus terpilih; kosong bila belum ada."""
        p = self.pend_buses()
        if not p:
            return ""
        if self.tool == "trafo3":
            if len(p) == 1:
                return f"Bus HV {code(p[0])}. Klik bus MV."
            return f"Bus HV {code(p[0])}, MV {code(p[1])}. Klik bus LV."
        return f"Bus asal {code(p[0])}. Klik bus tujuan."

    def _pend_step(self, pend) -> None:
        self.pend = pend
        self.doc.set_message(self.pend_hint() if pend else "Pemilihan dibatalkan.")
        self.changed.emit("pend")

    def pick_bus(self, ident: str) -> None:
        t = self.tool
        if t in ("select", "bus"):
            self.select_el("bus", ident)
            if t == "bus":
                self.doc.set_message("Bus ada di titik ini. Klik area kosong untuk menempatkan bus baru.")
            return
        if t == "trafo3":
            picked = self.pend_buses()
            if ident in picked:  # bus yang sama diklik lagi: pemilihan batal
                self._pend_step(None)
                return
            picked += (ident,)
            if len(picked) < 3:
                self._pend_step(picked)
                return
            self.doc.create_trafo3(*picked)
            self._finish_tool()
            return
        if t in LINK_TOOLS:
            if not self.pend:
                self._pend_step(ident)
                return
            if self.pend == ident:
                self._pend_step(None)
                return
            if t == "switch":
                self.doc.create_switch(self.pend, ident)
            else:
                self.doc.create_link(t, self.pend, ident)
            self._finish_tool()
            return
        self.doc.attach(t, ident)
        self._finish_tool()

    def pick_site(self, bus_id: str) -> None:
        """Klik titik atau label GI di peta (`bus_id` = bus teratas GI itu). Alat Bus menambah bus ke GI itu; alat lain
        memperlakukannya seperti klik bus pada diagram."""
        if self.tool != "bus":
            self.pick_bus(bus_id)
        elif self.doc.add_bus_to_site(bus_id):
            self._finish_tool()

    def toggle_switch(self, ident: str) -> None:
        """Klik ganda pada simbol saklar: buka atau tutup sebagai satu langkah riwayat."""
        self.doc.toggle_switch(ident)

    # ------------------------------------------------------------ klik kanvas
    def canvas_click_diagram(self, x: float, y: float) -> None:
        """(x, y) dalam koordinat diagram (zoom 100 persen). Bus baru dari diagram belum berkoordinat."""
        if self.tool == "bus":
            self.doc.add_bus(x, y)
            self._finish_tool()
            return
        self._empty_click()

    def canvas_click_map(self, lat: float, lon: float) -> None:
        """(lat, lon) titik klik pada peta (GeoView.geo_at), di mana saja di dunia.

        Di diagram satu garis bus baru diletakkan di tepi kanan: x = x bus paling kanan + 160, y = y bus terakhir.
        """
        if self.tool == "bus":
            lat, lon = normalize_geo(lat, lon)  # klik di luar tepi dunia: bujur dinormalkan
            buses = self.doc.net.buses
            if buses:
                x = max(b.x for b in buses) + MAP_BUS_GAP
                self.doc.add_bus(x, buses[-1].y, lat, lon, from_click=False)
            else:
                self.doc.add_bus(DIAGRAM_W / 2, DIAGRAM_H / 2, lat, lon)
            self._finish_tool()
            return
        self._empty_click()

    def _empty_click(self) -> None:
        if self.tool != "select":
            self.pend = None
            self.doc.set_message(TOOL[self.tool].hint)
            self.changed.emit("pend")
            return
        if self.doc.selection:
            self.doc.select(None)

    # ------------------------------------------------------------ zoom dan lapisan
    def set_zoom(self, z: float) -> None:
        z = max(ZOOM_MIN, min(ZOOM_MAX, round(z * 100) / 100))
        if z != self.zoom:
            self.zoom = z
            self.changed.emit("zoom")

    def zoom_in(self) -> None:
        self.set_zoom(self.zoom + ZOOM_STEP)

    def zoom_out(self) -> None:
        self.set_zoom(self.zoom - ZOOM_STEP)

    def zoom_reset(self) -> None:
        self.set_zoom(1.0)

    # ------------------------------------------------------------ tampilan peta
    def set_map_view(self, lat: float, lon: float, zoom: float) -> None:
        """Pusat dan zoom peta. Zoom dipotong ke [1, 19], lintang ke batas proyeksi."""
        view = (max(-MAX_LAT, min(MAX_LAT, float(lat))), float(lon), max(MAP_ZOOM_MIN, min(MAP_ZOOM_MAX, float(zoom))))
        if view != self.map_view:
            self.map_view = view
            self.changed.emit("map")

    def map_zoom_in(self) -> None:
        lat, lon, z = self.map_view
        self.set_map_view(lat, lon, z + 1)

    def map_zoom_out(self) -> None:
        lat, lon, z = self.map_view
        self.set_map_view(lat, lon, z - 1)

    def map_fit(self) -> None:
        """Sesuaikan: semua GI berkoordinat masuk viewport peta (ukuran terakhir yang dilaporkan GeoView)."""
        pts = [(b.lat, b.lon) for b in self.doc.net.buses if b.lat is not None and b.lon is not None]
        self.map_fit_pending = False
        self.set_map_view(*fit_view(pts, *self.map_size))

    def toggle_label(self) -> None:
        self.ly_label = not self.ly_label
        self.changed.emit("layers")

    def toggle_plan(self) -> None:
        self.ly_plan = not self.ly_plan
        self.changed.emit("layers")

    def toggle_result(self) -> None:
        self.ly_result = not self.ly_result
        if not self.ly_result:
            self.stop_ts_play()  # tanpa label hasil, jam yang diputar tidak terlihat
        self.changed.emit("layers")

    # ------------------------------------------------------------ tabel dan pohon
    def set_table(self, kind: str) -> None:
        self.tbl = kind
        self.sort_key = default_sort_key(kind)
        self.sort_dir = 1
        self.changed.emit("table")

    def sort_by(self, key: str) -> None:
        if key == self.sort_key:
            self.sort_dir = -self.sort_dir
        else:
            self.sort_key, self.sort_dir = key, 1
        self.changed.emit("table")

    def toggle_group(self, kind: str) -> None:
        self.open[kind] = not self.open[kind]
        self.changed.emit("tree")

    def set_query(self, q: str) -> None:
        if q != self.query:
            self.query = q
            self.changed.emit("tree")

    # ------------------------------------------------------------ panel kanan
    def set_rtab(self, key: str) -> None:
        if key != self.rtab:
            self.rtab = key
            self.changed.emit("rtab")

    def set_vfilter(self, key: str) -> None:
        self.vfilter = key
        self.changed.emit("validation")

    def show_validation(self) -> None:
        n_e, n_w, n_i = self.counts()
        self.rtab = "val"
        self.changed.emit("rtab")
        self.doc.set_message(f"Validasi: {n_e} galat, {n_w} peringatan, {n_i} info pada varian {self.doc.year}")

    def run_validation(self) -> None:
        n_e, n_w, n_i = self.counts()
        self.refresh_analysis()
        self.doc.set_message(f"Validasi dijalankan: {n_e} galat, {n_w} peringatan, {n_i} info pada varian {self.doc.year}")
        self.changed.emit("validation")

    # ------------------------------------------------------------ aliran daya
    def pf_status(self) -> str:
        """none: belum pernah dihitung; fresh: sesuai model, varian, dan tingkat beban sekarang; stale: sudah berbeda."""
        if self.pf_result is None:
            return "none"
        from ..engine.present import is_current

        current = is_current(self.pf_result, self.doc.net, self.doc.year, self.pf_level, self.pf_options())
        return "fresh" if current else "stale"

    def pf_options(self) -> dict:
        """Opsi kontrol aliran daya yang dipilih pada antarmuka, dengan kunci PowerFlowOptions."""
        return {
            "enforce_q_limits": self.pf_q_limits,
            "tap_control": self.pf_tap_control,
            "shunt_control": self.pf_shunt_control,
            "distributed_slack": self.pf_dist_slack,
        }

    def pf_view(self):
        """Hasil untuk digambar pada kanvas dan tabel (engine.overlay.Overlay), atau None bila belum ada hasil yang sah.

        Hasil yang usang tidak digambar: angka dari model lain pada diagram yang sudah berubah menyesatkan. Tab
        Aliran daya tetap menampilkannya, bersama keterangan usang.
        """
        if self.pf_result is None or self.pf_status() != "fresh":
            return None
        if self._pf_overlay is None or self._pf_overlay.result is not self.pf_result:
            from ..engine.overlay import Overlay

            self._pf_overlay = Overlay(self.pf_result)
        return self._pf_overlay

    def set_pf_level(self, level: float) -> None:
        if abs(level - self.pf_level) > 1e-9:
            self.pf_level = level
            self._diag_invalidate()
            self.changed.emit("pf")

    def set_pf_q_limits(self, on: bool) -> None:
        self._set_pf_option("pf_q_limits", on)

    def set_pf_tap_control(self, on: bool) -> None:
        self._set_pf_option("pf_tap_control", on)

    def set_pf_shunt_control(self, on: bool) -> None:
        self._set_pf_option("pf_shunt_control", on)

    def set_pf_dist_slack(self, on: bool) -> None:
        self._set_pf_option("pf_dist_slack", on)

    def _set_pf_option(self, attr: str, on: bool) -> None:
        """Ubah satu opsi aliran daya. Hasil yang ada menjadi usang sampai dihitung ulang dengan opsi itu."""
        if bool(on) != getattr(self, attr):
            setattr(self, attr, bool(on))
            self._diag_invalidate()
            self.changed.emit("pf")

    def run_power_flow(self) -> None:
        """Hitung aliran daya AC untuk model, varian, dan tingkat beban sekarang, lalu buka tabnya."""
        from ..engine import PowerFlowOptions, run_power_flow
        from ..engine.present import headline

        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            res = run_power_flow(self.doc.net, self.doc.year, PowerFlowOptions(level=self.pf_level, **self.pf_options()))
        except Exception as exc:  # galat tak terduga tidak boleh menjatuhkan antarmuka
            self.doc.set_message(f"Aliran daya gagal dihitung: {exc}")
            return
        finally:
            QGuiApplication.restoreOverrideCursor()
        self.pf_result = res
        self._diag_invalidate()
        self.rtab = "pf"
        if self.study != "pf":
            self.study = "pf"
            self.changed.emit("study")
        self.doc.set_message(headline(res))
        self.changed.emit("rtab")
        self.changed.emit("pf")

    # ------------------------------------------------------------ diagnosis aliran daya tidak konvergen (di latar)
    def diag_possible(self) -> bool:
        """Hasil aliran daya sekarang sah (bukan usang) dan memuat PF07, sehingga diagnosis penyebab bisa dijalankan."""
        res = self.pf_result
        return res is not None and self.pf_status() == "fresh" and any(i.rule == "PF07" for i in res.issues)

    def _diag_invalidate(self) -> None:
        """Diagnosis milik hasil atau model yang sudah berganti: buang hasilnya dan abaikan yang masih berjalan."""
        self._diag_gen += 1
        had = self.diag_causes is not None or self.diag_pending
        self.diag_causes, self.diag_skipped = None, []
        if self.diag_pending:
            self._diag_cancel.set()  # hentikan pekerjaan yang hasilnya akan dibuang
        self.diag_pending = self.diag_cancelling = False
        if had:
            self.changed.emit("diag")

    def run_diagnosis(self) -> None:
        """Cari penyebab PF07 di utas latar. Hanya satu diagnosis berjalan; hasil kembali lewat sinyal antre."""
        if self.diag_pending or not self.diag_possible():
            return
        from ..engine import PowerFlowOptions
        from ..engine.diagnose_pf import diagnose_failure
        from ..engine.present import OPTION_DEFAULTS

        res = self.pf_result
        mo = res.meta.get("options", {})  # opsi diambil dari hasil yang didiagnosis, bukan dari keadaan antarmuka sekarang
        kw = {k: mo[k] for k in ("vm_setpoint", "availability", "dispatch") if mo.get(k) is not None}
        kw.update({k: bool(mo.get(k, v)) for k, v in OPTION_DEFAULTS.items()})  # batas Q dan kontrol otomatis
        opts = PowerFlowOptions(level=res.level, **kw)
        net, year = copy.deepcopy(self.doc.net), res.year  # salinan: pengguna boleh menyunting sementara
        gen, cancel = self._diag_gen, threading.Event()
        self._diag_cancel = cancel
        self.diag_causes, self.diag_skipped = None, []
        self.diag_pending, self.diag_cancelling = True, False

        def work() -> None:
            try:
                causes, skipped = diagnose_failure(net, year, opts, res, cancel=cancel)
                self._diag_done.emit((gen, causes, skipped, None))
            except Exception as exc:  # galat di utas latar tidak boleh hilang tanpa jejak
                self._diag_done.emit((gen, [], [], exc))

        threading.Thread(target=work, name="diagnosis-pf", daemon=True).start()
        self.changed.emit("diag")

    def cancel_diagnosis(self) -> None:
        if self.diag_pending and not self.diag_cancelling:
            self.diag_cancelling = True
            self._diag_cancel.set()
            self.changed.emit("diag")

    def _on_diag_done(self, payload) -> None:
        gen, causes, skipped, exc = payload
        if gen != self._diag_gen:
            return  # usang: model atau hasil aliran daya sudah berganti
        self.diag_pending = self.diag_cancelling = False
        if exc is not None:
            self.diag_causes, self.diag_skipped = None, []
            self.doc.set_message(f"Pencarian penyebab gagal: {exc}")
        else:
            self.diag_causes, self.diag_skipped = causes, skipped
        self.changed.emit("diag")

    # ------------------------------------------------------------ studi lain: hubung singkat dan tak seimbang
    def set_study(self, key: str) -> None:
        """Pilih studi pada tab Analisis dan buka tabnya. Label hasil pada kanvas ikut berganti."""
        if self.rtab != "pf":
            self.rtab = "pf"
            self.changed.emit("rtab")
        if key != self.study:
            self.study = key
            self.changed.emit("study")

    def sc_status(self) -> str:
        if self.sc_result is None:
            return "none"
        from ..engine.present_study import sc_is_current

        current = sc_is_current(self.sc_result, self.doc.net, self.doc.year, self.sc_case, self.sc_standard)
        return "fresh" if current else "stale"

    def ub_status(self) -> str:
        if self.ub_result is None:
            return "none"
        from ..engine.present_study import ub_is_current

        return "fresh" if ub_is_current(self.ub_result, self.doc.net, self.doc.year, self.ub_level) else "stale"

    def fault_options(self):
        from ..engine.fault import FaultOptions

        return FaultOptions(kind=self.fault_kind, case=self.sc_case, rf_ohm=self.fault_rf, xf_ohm=self.fault_xf)

    def fault_status(self) -> str:
        if self.fault_result is None:
            return "none"
        if self.fault_point is None:
            return "stale"
        from ..engine.present_study import fault_is_current

        current = fault_is_current(self.fault_result, self.doc.net, self.doc.year, self.fault_point, self.fault_options())
        return "fresh" if current else "stale"

    def study_status(self, key: Optional[str] = None) -> str:
        key = key or self.study
        sc = self.fault_status if self.sc_mode == "point" else self.sc_status
        return {"pf": self.pf_status, "sc": sc, "ub": self.ub_status, "ts": self.ts_status, "hc": self.hc_status,
                "opf": self.opf_status, "vvo": self.vvo_status}[key]()

    def study_result(self, key: str):
        """Hasil terakhir sebuah studi; untuk hubung singkat mengikuti modenya."""
        sc = self.fault_result if self.sc_mode == "point" else self.sc_result
        return {"pf": self.pf_result, "sc": sc, "ub": self.ub_result, "ts": self.ts_result, "hc": self.hc_result,
                "opf": self.opf_result, "vvo": self.vvo_result}[key]

    def canvas_view(self):
        """Hasil studi terpilih untuk digambar pada diagram dan peta, atau None bila belum ada hasil yang sah.

        Antarmukanya sama untuk semua studi (bus, site, branch, bus_status, branch_status). Tabel data dan panel
        properti tetap memakai hasil aliran daya (pf_view).
        """
        if self.study == "pf":
            return self.pf_view()
        if self.study == "hc":
            return self._hc_overlay()
        if self.study == "opf":
            return self._opf_overlay()
        if self.study == "vvo":
            return self._vvo_overlay()
        res = self.study_result(self.study)
        if res is None or self.study_status() != "fresh":
            return None
        from ..engine.present_study import FaultOverlay, ScOverlay, TsHourOverlay, TsOverlay, UbOverlay

        ov = self._study_overlay
        if self.study == "ts" and self.ts_hour is not None:
            # satu jam: overlay disimpan selama (hasil, baris) sama; penggeser jam memakainya untuk retag kanvas
            if not isinstance(ov, TsHourOverlay) or ov.result is not res or ov.row != self.ts_hour:
                self._study_overlay = TsHourOverlay(res, self.ts_hour, self.doc.net)  # hasil sah: model yang sama
            return self._study_overlay
        if ov is None or ov.result is not res or isinstance(ov, TsHourOverlay):
            if self.study in ("ub", "ts"):
                cls = UbOverlay if self.study == "ub" else TsOverlay
            else:
                cls = FaultOverlay if self.sc_mode == "point" else ScOverlay
            self._study_overlay = cls(res)
        return self._study_overlay

    def set_sc_case(self, case: str) -> None:
        if case != self.sc_case:
            self.sc_case = case
            self.changed.emit("study")

    def set_sc_standard(self, std: str) -> None:
        """Standar hubung singkat semua bus: "iec" atau "ansi". Hasil dengan standar lain menjadi usang."""
        if std not in ("iec", "ansi"):
            raise ValueError("Standar harus 'iec' atau 'ansi'.")
        if std != self.sc_standard:
            self.sc_standard = std
            self.changed.emit("study")

    def set_sc_mode(self, mode: str) -> None:
        if mode != self.sc_mode:
            self.sc_mode = mode
            self.changed.emit("study")

    def set_fault_point(self, point) -> None:
        self._fault_memo = []  # pilihan pengguna (juga memilih ulang titik yang sama) tidak ditimpa oleh undo/redo
        if point != self.fault_point:
            self.fault_point = point
            self.changed.emit("study")

    def set_fault_pos(self, pos: float) -> None:
        """Posisi gangguan pada saluran (% dari ujung a), dipotong ke 0..100."""
        p = self.fault_point
        if p is not None and p.kind == "line":
            self.set_fault_point(replace(p, pos=max(0.0, min(100.0, float(pos)))))

    def set_fault_kind(self, kind: str) -> None:
        if kind != self.fault_kind:
            self.fault_kind = kind
            self.changed.emit("study")

    def set_fault_zf(self, rf: float, xf: float) -> None:
        """Impedansi gangguan dalam ohm; tidak boleh negatif."""
        rf, xf = max(0.0, float(rf)), max(0.0, float(xf))
        if (rf, xf) != (self.fault_rf, self.fault_xf):
            self.fault_rf, self.fault_xf = rf, xf
            self.changed.emit("study")

    def set_ub_level(self, level: float) -> None:
        if abs(level - self.ub_level) > 1e-9:
            self.ub_level = level
            self.changed.emit("study")

    def _run(self, label: str, fn):
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return fn()
        except Exception as exc:  # galat tak terduga (atau pandapower tidak terpasang) tidak boleh menjatuhkan antarmuka
            self.doc.set_message(f"{label} gagal dihitung: {exc}")
            return None
        finally:
            QGuiApplication.restoreOverrideCursor()

    def _show(self, study: str, message: str) -> None:
        self.study = study
        self.rtab = "pf"
        self.doc.set_message(message)
        self.changed.emit("rtab")
        self.changed.emit("study")

    def run_short_circuit(self) -> None:
        """Hitung hubung singkat semua bus untuk model, varian, kasus, dan standar sekarang, lalu buka halamannya."""
        from ..engine.present_study import sc_headline
        from ..engine.shortcircuit import ShortCircuitOptions, run_short_circuit

        opt = ShortCircuitOptions(case=self.sc_case, standard=self.sc_standard)
        res = self._run("Hubung singkat", lambda: run_short_circuit(self.doc.net, self.doc.year, opt))
        if res is not None:
            self.sc_result = res
            self._show("sc", sc_headline(res))

    def run_fault(self) -> None:
        """Hitung gangguan di titik terpilih untuk model, varian, dan pilihan sekarang, lalu buka halamannya."""
        from ..engine.fault import run_fault
        from ..engine.present_study import fault_headline

        if self.fault_point is None:
            self.doc.set_message("Pilih titik gangguan dulu: satu bus atau saluran, lalu Jadikan titik gangguan.")
            return
        res = self._run("Gangguan satu titik",
                        lambda: run_fault(self.doc.net, self.doc.year, self.fault_point, self.fault_options()))
        if res is not None:
            self.fault_result = res
            self.sc_mode = "point"
            self._show("sc", fault_headline(res))

    def run_unbalanced(self) -> None:
        """Hitung aliran daya tak seimbang (mesin native) untuk model, varian, dan tingkat beban sekarang."""
        from ..engine import PowerFlowOptions
        from ..engine.present_study import ub_headline
        from ..engine.unbalanced import UnbalancedOptions, run_unbalanced

        opt = UnbalancedOptions(pf=PowerFlowOptions(level=self.ub_level))
        res = self._run("Aliran daya tak seimbang", lambda: run_unbalanced(self.doc.net, self.doc.year, opt))
        if res is not None:
            self.ub_result = res
            self._show("ub", ub_headline(res))

    # ------------------------------------------------------------ deret waktu (di utas latar)
    def ts_selection(self) -> tuple:
        """(jam mulai dalam tahun, jumlah jam) menurut periode dan tanggal terpilih."""
        from ..core.profiles import hour_index
        from ..engine.timeseries import PERIODS

        hours = {key: n for key, _name, n in PERIODS}[self.ts_period]
        if self.ts_period == "year":
            return 0, hours
        return hour_index(self.doc.year, *self.ts_date), hours

    def set_ts_period(self, period: str) -> None:
        if period != self.ts_period:
            self.ts_period = period
            self.changed.emit("study")

    def set_ts_date(self, month: int, day: int) -> None:
        """Tanggal mulai; tanggal di luar bulan dipotong ke akhir bulan (29 Februari tidak dapat dipilih)."""
        month = max(1, min(12, int(month)))
        date = (month, max(1, min(MONTH_DAYS[month - 1], int(day))))
        if date != self.ts_date:
            self.ts_date = date
            self.changed.emit("study")

    def set_ts_curtail(self, on: bool) -> None:
        """Chip "Batasi PLTS/PLTB": opsi pembatasan daya hitungan berikutnya; hasil yang dihitung dengan opsi lain
        menjadi usang."""
        on = bool(on)
        if on != self.ts_curtail:
            self.ts_curtail = on
            self._ts_follow_model()  # hasil kini usang: pemutaran berhenti, jam kembali ke Terburuk
            self.changed.emit("study")

    def ts_options(self) -> dict:
        """Opsi hasil deret waktu yang dibandingkan dengan `meta["options"]` (ts_is_current): opsi kontrol aliran
        daya dan pembatasan daya."""
        return {**self.pf_options(), "curtail": self.ts_curtail}

    def set_ts_hour(self, row: Optional[int]) -> None:
        """Jam yang ditampilkan kanvas: baris hasil deret waktu, atau None untuk kondisi terburuk. Berpindah antara
        terburuk dan per jam memancarkan "study" (kanvas dibangun ulang); berpindah antarjam memancarkan "ts_hour"
        (label diperbarui di tempat)."""
        if row is not None:
            if self.ts_result is None or self.ts_status() != "fresh":
                return  # hasil usang tidak digambar per jam
            row = max(0, min(self.ts_result.hours - 1, int(row)))
        if row == self.ts_hour:
            return
        was, self.ts_hour = self.ts_hour, row
        self.changed.emit("study" if (was is None) != (row is None) else "ts_hour")

    def pick_ts_hour(self, row: Optional[int]) -> None:
        """Jam dipilih pengguna (penggeser, grafik, peta panas, tombol Terburuk): pemutaran berhenti."""
        self.stop_ts_play()
        self.set_ts_hour(row)

    def ts_can_slide(self) -> bool:
        """Penggeser jam dan tombol putar dapat dipakai: hasil sah dan lapisan Hasil menyala."""
        return self.ts_result is not None and self.ly_result and self.ts_status() == "fresh"

    def toggle_ts_play(self) -> None:
        """Putar atau jeda: maju 4 jam per detik mulai dari jam terpilih; dari Terburuk atau jam terakhir mulai lagi dari
        jam pertama."""
        if self.ts_playing:
            self.stop_ts_play()
            return
        if not self.ts_can_slide():
            return
        res = self.ts_result
        self._ts_play_restart = self.ts_hour is None or self.ts_hour >= res.hours - 1
        self.ts_playing = True
        self._ts_timer.start()
        self.changed.emit("ts_play")

    def stop_ts_play(self) -> None:
        if self.ts_playing:
            self.ts_playing = False
            self._ts_timer.stop()
            self.changed.emit("ts_play")

    def _ts_tick(self) -> None:
        if not self.ts_playing:
            return
        if self.study != "ts" or not self.ts_can_slide():
            self.stop_ts_play()
            return
        nxt = 0 if self._ts_play_restart or self.ts_hour is None else self.ts_hour + 1
        self._ts_play_restart = False
        last = self.ts_result.hours - 1
        self.set_ts_hour(min(nxt, last))
        if nxt >= last:
            self.stop_ts_play()

    def _ts_follow_model(self) -> None:
        """Model atau varian berubah: pemutaran berhenti, dan jam terpilih kembali ke Terburuk bila hasilnya usang.
        Kanvas dibangun ulang oleh peristiwa model itu sendiri, jadi tidak ada retag pada adegan lama."""
        self.stop_ts_play()
        if self.ts_hour is not None and self.ts_status() != "fresh":
            self.ts_hour = None

    def ts_chart_key(self) -> Optional[str]:
        """Elemen grafik deret waktu: pilihan dokumen bila bus, saluran, trafo, atau trafo 3 belitan yang punya kolom
        hasil, BESS berstrategi yang dihitung ("soc:<id>", SOC; bukan BESS diam TS10), atau PLTS/PLTB ("gen:<id>", P dan
        P dibatasi); selain itu bus teratas tabel bus terburuk (atau bus pertama yang terhitung). None tanpa hasil."""
        res = self.ts_result
        if res is None:
            return None
        sel = self.doc.selection
        if sel:
            kind, ident = sel
            if kind == "bus" and ident in res.bus_ids:
                return f"bus:{ident}"
            if kind == "gen":
                if ident in res.bess_lim:  # BESS diam (TS10) tidak punya SOC: grafik bus terburuk
                    return f"soc:{ident}"
                g = self.doc.net.get("gen", ident) if ident in res.gen_ids else None
                if g is not None and g.tp in ("solar", "wind"):
                    return f"gen:{ident}"
            key = f"{kind}:{ident}"
            if kind in ("line", "trafo") and key in res.branch_keys:
                return key
            if kind == "trafo3" and any(k.startswith(key + ":") for k in res.branch_keys):
                return key
        from ..engine.present_study import ts_bus_table

        rows = ts_bus_table(res).rows
        if rows:
            return f"bus:{rows[0].id}"
        return f"bus:{res.bus_ids[0]}" if res.bus_ids else None

    def _set_ts_result(self, res) -> None:
        """Pasang hasil deret waktu baru; pemutaran berhenti dan jam terpilih kembali ke kondisi terburuk."""
        self.stop_ts_play()
        self.ts_result = res
        self.ts_hour = None

    def ts_status(self) -> str:
        if self.ts_result is None:
            return "none"
        res, net = self.ts_result, self.doc.net
        options = self.ts_options()
        rest = (self._rev, self.doc.year, *self.ts_selection(), *options.values())
        memo = self._ts_memo
        if memo is None or memo[0] is not res or memo[1] is not net or memo[2] != rest:
            from ..engine.timeseries import ts_is_current

            current = ts_is_current(res, net, self.doc.year, *self.ts_selection(), options)
            memo = self._ts_memo = (res, net, rest, "fresh" if current else "stale")
        return memo[3]

    def run_time_series(self) -> None:
        """Mulai hitungan deret waktu di utas latar atas salinan model sekarang. Hanya satu hitungan berjalan."""
        if self.ts_running:
            self.doc.set_message("Deret waktu masih dihitung. Tunggu atau batalkan dulu.")
            return
        start, hours = self.ts_selection()
        thread = QThread()
        worker = _TsWorker(self.doc.net.clone(), self.doc.year, start, hours, self.pf_options(), self.ts_curtail)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progressed.connect(self._on_ts_progress)
        worker.finished.connect(self._on_ts_done)
        self._ts_thread, self._ts_worker = thread, worker
        self.ts_running, self.ts_cancelling = True, False
        self.ts_progress = (0, min(hours, 8760 - start))
        thread.start()
        self._show("ts", "Deret waktu: menghitung…")

    def cancel_time_series(self) -> None:
        if self.ts_running and not self.ts_cancelling:
            self.ts_cancelling = True
            self._ts_worker.cancel.set()
            self.changed.emit("study")

    def shutdown_time_series(self) -> None:
        """Jendela ditutup: batalkan hitungan dan tunggu utasnya paling lama TS_SHUTDOWN_MS. Utas yang belum berhenti
        dicatat ke log dan dirujuk di _ORPHANS (Qt tidak boleh menghapus utas yang masih berjalan); penutupan berlanjut."""
        self.stop_ts_play()
        if self._ts_thread is None:
            return
        thread, worker = self._ts_thread, self._ts_worker
        worker.cancel.set()
        thread.quit()
        if not thread.wait(TS_SHUTDOWN_MS):
            log.warning("Utas hitungan deret waktu belum berhenti %d ms setelah dibatalkan; penutupan dilanjutkan.",
                        TS_SHUTDOWN_MS)
            _ORPHANS[:] = [o for o in _ORPHANS if not o[0].isFinished()] + [(thread, worker)]
        self._ts_thread = self._ts_worker = None
        self.ts_running = self.ts_cancelling = False

    def _on_ts_progress(self, done: int, total: int) -> None:
        if self.ts_running:
            self.ts_progress = (done, total)
            self.ts_progressed.emit(done, total)

    def _on_ts_done(self, payload) -> None:
        worker, res, exc = payload
        if worker is not self._ts_worker:
            return  # hitungan yang sudah ditutup
        cancelled = worker.cancel.is_set()
        self._ts_thread.quit()
        self._ts_thread.wait()
        self._ts_thread = self._ts_worker = None
        self.ts_running = self.ts_cancelling = False
        if exc is not None:
            message = f"Deret waktu gagal dihitung: {exc}"
        elif cancelled or res is None:  # hasil yang dibatalkan dibuang, juga bila sudah terlanjur selesai
            kept = " Hasil sebelumnya tetap dipakai." if self.ts_result is not None else ""
            message = "Deret waktu dibatalkan." + kept
        else:
            from ..engine.present_study import ts_headline

            self._set_ts_result(res)
            message = ts_headline(res)
            if self.ts_status() == "stale":
                message += " Model atau pilihan berubah selama hitungan; hasil ini usang."
        self.doc.set_message(message)
        self.changed.emit("study")

    # ------------------------------------------------------------ kapasitas tampung (di utas latar)
    def hc_bus_mode(self) -> str:
        """Pilihan bus kapasitas tampung: "all" (semua), "picked" (daftar bus terpilih), atau "kv" (per tegangan)."""
        o = self.hc_options
        return "picked" if o.buses is not None else ("kv" if o.kv is not None else "all")

    def hc_kv_values(self) -> list:
        """Tegangan bus model (kV), urut naik, untuk pilihan per kV."""
        return sorted({float(b.kv) for b in self.doc.net.buses})

    def hc_view_kind(self) -> str:
        """Jenis yang diwarnai pada kanvas: `hc_view` bila dihitung pada hasil terakhir, selain itu jenis yang ada."""
        res = self.hc_result
        if res is None or self.hc_view in res.options.kinds:
            return self.hc_view
        return next((k for k in ("pv", "load") if k in res.options.kinds), self.hc_view)

    def set_hc_view(self, kind: str) -> None:
        """Jenis yang diwarnai pada kanvas ("pv" atau "load"). Memancarkan "study": label kanvas ikut berganti."""
        if kind not in ("pv", "load"):
            raise ValueError("Tampilan harus 'pv' atau 'load'.")
        if kind != self.hc_view:
            self.hc_view = kind
            self.changed.emit("study")

    def _hc_canvas_key(self):
        """Kunci overlay kapasitas tampung yang akan digambar: (hasil, jenis), atau None bila kanvas tanpa warna."""
        if self.study != "hc" or self.hc_result is None or self.hc_status() != "fresh":
            return None
        return (id(self.hc_result), self.hc_view_kind())

    def _hc_overlay(self):
        """HcOverlay hasil kapasitas tampung yang masih berlaku untuk jenis `hc_view_kind()`, atau None."""
        key = self._hc_canvas_key()
        self._hc_drawn = key
        if key is None:
            return None
        from ..engine.present_study import HcOverlay

        ov, res, kind = self._study_overlay, self.hc_result, key[1]
        if not isinstance(ov, HcOverlay) or ov.result is not res or ov.kind != kind:
            self._study_overlay = HcOverlay(res, kind)
        return self._study_overlay

    # Perubahan opsi, kemajuan, dan hasil kapasitas tampung memancarkan "hc": panel kanan, bilah hasil usang, dan
    # popover ekspor. Kanvas dibangun ulang ("study") hanya bila overlay-nya berubah: hasil baru, jenis tampilan, atau
    # keterkinian (berlaku <-> usang). Dengan begitu mengetik opsi tidak membangun ulang kanvas (<= 200 ms).
    def _emit_hc(self) -> None:
        self.changed.emit("study" if self._hc_canvas_key() != self._hc_drawn else "hc")

    def _set_hc(self, **changes) -> None:
        new = replace(self.hc_options, **changes)
        if new != self.hc_options:
            self.hc_options = new
            self._emit_hc()

    def set_hc_kinds(self, kinds: tuple) -> None:
        self._set_hc(kinds=tuple(kinds))

    def set_hc_mode(self, mode: str) -> None:
        if mode not in ("profile", "level"):
            raise ValueError("Kondisi harus 'profile' atau 'level'.")
        self._set_hc(mode=mode)

    def set_hc_bus_mode(self, mode: str) -> None:
        if mode == "all":
            self._set_hc(buses=None, kv=None)
        elif mode == "picked":
            self._set_hc(buses=self.hc_picked, kv=None)
        elif mode == "kv":
            values = self.hc_kv_values()
            kv = self.hc_kv if self.hc_kv in values else (values[0] if values else None)
            self.hc_kv = kv
            self._set_hc(buses=None, kv=kv)
        else:
            raise ValueError("Pilihan bus harus 'all', 'picked', atau 'kv'.")

    def set_hc_kv(self, kv: float) -> None:
        self.hc_kv = float(kv)
        self._set_hc(buses=None, kv=self.hc_kv)

    def _set_hc_picked(self, picked: tuple) -> None:
        self.hc_picked = tuple(picked)
        if self.hc_bus_mode() == "picked":
            self._set_hc(buses=self.hc_picked)
        else:
            self._emit_hc()

    def hc_add_selected(self) -> bool:
        """Tambahkan bus yang sedang dipilih ke daftar bus terpilih. False bila pilihan bukan bus atau sudah ada."""
        sel = self.doc.selection
        if not sel or sel[0] != "bus" or sel[1] in self.hc_picked:
            return False
        self._set_hc_picked(self.hc_picked + (sel[1],))
        return True

    def hc_clear_picked(self) -> None:
        self._set_hc_picked(())

    def set_hc_option(self, **changes) -> None:
        """Opsi lanjutan (K jam, faktor daya, kriteria aktif, batas). Hasil dengan opsi lain menjadi usang."""
        self._set_hc(**changes)

    def hc_run_options(self):
        """Opsi hitungan berikutnya: opsi studi ditambah opsi kontrol aliran daya yang dipilih pada antarmuka."""
        from ..engine import PowerFlowOptions

        return replace(self.hc_options, pf=PowerFlowOptions(**self.pf_options()))

    def hc_status(self) -> str:
        if self.hc_result is None:
            return "none"
        res, net = self.hc_result, self.doc.net
        options = self.hc_run_options()
        key = (self._rev, self.doc.year, options)
        memo = self._hc_memo
        if memo is None or memo[0] is not res or memo[1] is not net or memo[2] != key:
            from ..engine.hosting import hc_is_current

            current = hc_is_current(res, net, self.doc.year, options)
            memo = self._hc_memo = (res, net, key, "fresh" if current else "stale")
        return memo[3]

    def run_hosting_capacity(self) -> None:
        """Mulai hitungan kapasitas tampung di utas latar atas salinan model sekarang. Hanya satu hitungan berjalan."""
        if self.hc_running:
            self.doc.set_message("Kapasitas tampung masih dihitung. Tunggu atau batalkan dulu.")
            return
        options = self.hc_run_options()
        if options.buses is not None and not options.buses:
            self._show_hc("Pilih bus dulu: klik bus pada diagram atau peta, lalu Tambah bus terpilih.")
            return
        self.cancel_year_check()  # studi dijalankan ulang: periksa setahun yang berjalan dihentikan
        thread = QThread()
        worker = _HcWorker(self.doc.net.clone(), self.doc.year, options)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progressed.connect(self._on_hc_progress)
        worker.finished.connect(self._on_hc_done)
        self._hc_thread, self._hc_worker = thread, worker
        self.hc_running, self.hc_cancelling = True, False
        self.hc_progress = (0, 0)
        thread.start()
        self._show_hc("Kapasitas tampung: menghitung…")

    def _show_hc(self, message: str) -> None:
        """Buka halaman Kapasitas tampung. Bila studinya sudah terpilih, hanya bagian "hc" (panel kanan) yang
        diperbarui: kanvas tidak menggambar hasil kapasitas tampung, jadi tidak dibangun ulang saat hitungan mulai."""
        if self.study != "hc":
            self._show("hc", message)
            return
        self.doc.set_message(message)
        if self.rtab != "pf":
            self.rtab = "pf"
            self.changed.emit("rtab")
        self.changed.emit("hc")

    def cancel_hosting_capacity(self) -> None:
        if self.hc_running and not self.hc_cancelling:
            self.hc_cancelling = True
            self._hc_worker.cancel.set()  # mesin berhenti di pemeriksaan berikutnya dan menghentikan proses pekerja
            self.changed.emit("hc")

    def shutdown_hosting_capacity(self) -> None:
        """Jendela ditutup: batalkan studi dan periksa setahun (proses pekerja ikut dihentikan) dan tunggu utasnya
        paling lama TS_SHUTDOWN_MS. Utas yang belum berhenti dicatat ke log dan dirujuk di _ORPHANS; penutupan
        berlanjut."""
        jobs = [j for j in ((self._hc_thread, self._hc_worker, "kapasitas tampung"),
                            (self._yc_thread, self._yc_worker, "periksa setahun")) if j[0] is not None]
        for _thread, worker, _name in jobs:
            worker.cancel.set()
        for thread, worker, name in jobs:
            thread.quit()
            if not thread.wait(TS_SHUTDOWN_MS):
                log.warning("Utas hitungan %s belum berhenti %d ms setelah dibatalkan; penutupan dilanjutkan.",
                            name, TS_SHUTDOWN_MS)
                _ORPHANS[:] = [o for o in _ORPHANS if not o[0].isFinished()] + [(thread, worker)]
        self._hc_thread = self._hc_worker = None
        self._yc_thread = self._yc_worker = None
        self.hc_running = self.hc_cancelling = False
        self.yc_running = self.yc_cancelling = False

    def _on_hc_progress(self, done: int, total: int) -> None:
        if self.hc_running:
            self.hc_progress = (done, total)
            self.hc_progressed.emit(done, total)

    def _on_hc_done(self, payload) -> None:
        worker, res, exc = payload
        if worker is not self._hc_worker:
            return  # hitungan yang sudah ditutup
        cancelled = worker.cancel.is_set()
        self._hc_thread.quit()
        self._hc_thread.wait()
        self._hc_thread = self._hc_worker = None
        self.hc_running = self.hc_cancelling = False
        if exc is not None:
            message = f"Kapasitas tampung gagal dihitung: {exc}"
        elif cancelled or res is None:  # hasil yang dibatalkan dibuang, juga bila sudah terlanjur selesai
            kept = " Hasil sebelumnya tetap dipakai." if self.hc_result is not None else ""
            message = "" if self.yc_running else "Kapasitas tampung dibatalkan." + kept
        else:
            from ..engine.present_study import hc_headline

            self.hc_result = res
            kinds = tuple(res.options.kinds)
            if len(kinds) == 1:  # satu jenis dihitung: kanvas mewarnai jenis itu
                self.hc_view = kinds[0]
            message = hc_headline(res)
            if self.hc_status() == "stale":
                message += " Model atau pilihan berubah selama hitungan; hasil ini usang."
        if message:
            self.doc.set_message(message)
        self._emit_hc()

    # ------------------------------------------------------------ periksa setahun (di utas latar)
    def year_check_status(self) -> str:
        """"running" selama dihitung; selain itu "none", "fresh", atau "stale" menurut hasil terakhir."""
        if self.yc_running:
            return "running"
        if self.year_check is None:
            return "none"
        return "fresh" if self.year_check_current() else "stale"

    def year_check_current(self) -> bool:
        """Hasil periksa terakhir masih berlaku, juga selama periksa berikutnya berjalan."""
        if self.year_check is None:
            return False
        chk, net = self.year_check, self.doc.net
        options = self.hc_run_options()
        key = (self._rev, self.doc.year, options)
        memo = self._yc_memo
        if memo is None or memo[0] is not chk or memo[1] is not net or memo[2] != key:
            from ..engine.hosting_year import year_check_is_current

            current = year_check_is_current(chk, net, self.doc.year, options)
            memo = self._yc_memo = (chk, net, key, current)
        return memo[3]

    def _year_base(self):
        """Hasil deret waktu setahun penuh yang masih berlaku (hitungan tanpa tambahan tidak diulang), atau None."""
        if self.ts_result is None:
            return None
        from ..engine.timeseries import ts_is_current

        options = {**self.pf_options(), "curtail": True}
        return self.ts_result if ts_is_current(self.ts_result, self.doc.net, self.doc.year, 0, 8760, options) else None

    def run_year_check(self, bus_id: str, kind: str, mw: float) -> None:
        """Mulai periksa setahun tambahan `kind` sebesar `mw` di bus `bus_id` atas salinan model sekarang. Hanya satu
        periksa berjalan; studi kapasitas tampung yang berjalan dibatalkan."""
        if self.yc_running:
            self._show_hc("Periksa setahun masih dihitung. Tunggu atau batalkan dulu.")
            return
        if not (math.isfinite(mw) and mw > 0.0):
            self._show_hc("MW periksa setahun harus angka lebih dari 0.")
            return
        self.cancel_hosting_capacity()
        thread = QThread()
        worker = _HcYearWorker(self.doc.net.clone(), self.doc.year, bus_id, kind, float(mw), self.hc_run_options(),
                               self._year_base())
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progressed.connect(self._on_yc_progress)
        worker.finished.connect(self._on_yc_done)
        self._yc_thread, self._yc_worker = thread, worker
        self.yc_running, self.yc_cancelling = True, False
        self.yc_progress = (0, 0)
        thread.start()
        self._show_hc("Periksa setahun: menghitung…")

    def cancel_year_check(self) -> None:
        if self.yc_running and not self.yc_cancelling:
            self.yc_cancelling = True
            self._yc_worker.cancel.set()  # mesin berhenti di jam berikutnya
            self.changed.emit("hc")

    def _on_yc_progress(self, done: int, total: int) -> None:
        if self.yc_running:
            self.yc_progress = (done, total)
            self.yc_progressed.emit(done, total)

    def _on_yc_done(self, payload) -> None:
        worker, res, exc = payload
        if worker is not self._yc_worker:
            return  # hitungan yang sudah ditutup
        cancelled = worker.cancel.is_set()
        self._yc_thread.quit()
        self._yc_thread.wait()
        self._yc_thread = self._yc_worker = None
        self.yc_running = self.yc_cancelling = False
        if exc is not None:
            message = f"Periksa setahun gagal dihitung: {exc}"
        elif cancelled or res is None:
            kept = " Hasil sebelumnya tetap dipakai." if self.year_check is not None else ""
            message = "" if self.hc_running else "Periksa setahun dibatalkan." + kept
        else:
            self.year_check = res
            message = f"Periksa setahun selesai: {fm(res.viol_new)} jam melanggar baru."
            if self.year_check_status() == "stale":
                message += " Model atau pilihan berubah selama hitungan; hasil ini usang."
        if message:
            self.doc.set_message(message)
        self.changed.emit("hc")

    # ------------------------------------------------------------ OPF (di proses terpisah)
    def set_opf_option(self, **changes) -> None:
        """Ubah opsi studi OPF (field `OpfOptions`; field tak dikenal: TypeError, mode/kondisi tak dikenal:
        ValueError). Hasil dengan opsi lain menjadi usang."""
        new = replace(self.opf_options, **changes)
        if new.mode not in _opf.MODES:
            raise ValueError("Mode OPF harus 'ac' atau 'dc'.")
        if new.cond not in _opf.CONDS:
            raise ValueError("Kondisi OPF harus 'profile', 'level', atau 'period'.")
        if new != self.opf_options:
            self.opf_options = new
            self._emit_opf()

    def opf_run_options(self):
        """Opsi hitungan OPF berikutnya: opsi studi ditambah batas Q pembangkit (dipakai verifikasi) dari pilihan aliran
        daya, dan pada "Level tetap" tingkat beban aliran daya. Kendali tap/shunt dan slack terdistribusi tidak diambil:
        mesin OPF selalu mematikannya, jadi mengubahnya tidak membuat hasil OPF usang. Field yang tidak dipakai kondisi
        sekarang dikembalikan ke bawaan (di luar periode `start`, `hours`, `compare`; pada periode `hour`), sehingga
        pilihan kondisi lain tidak mengusangkan hasil."""
        o = self.opf_options
        pf = replace(o.pf, enforce_q_limits=self.pf_q_limits)
        if o.cond == "level":
            pf = replace(pf, level=self.pf_level)
        if o.cond == "period":
            return replace(o, pf=pf, hour=None)
        base = _opf.OpfOptions()
        return replace(o, pf=pf, start=base.start, hours=base.hours, compare=base.compare)

    def opf_progress(self) -> Optional[tuple]:
        """(selesai, jumlah) OPF periode yang berjalan (jendela LP, ditambah jam pada mode AC); None bila tidak berjalan
        atau bukan periode."""
        return self._opf_progress if self.opf_running else None

    def opf_eta_s(self) -> Optional[float]:
        """Perkiraan sisa waktu (detik) dari laju sampai laporan kemajuan terakhir; None sebelum langkah pertama
        selesai."""
        p = self.opf_progress()
        if p is None or p[0] < 1:
            return None
        done, total = p
        start, last = self._opf_clock
        return max(0.0, (last - start) / done * (total - done) - (time.monotonic() - last))

    def opf_period_estimate(self) -> Optional[float]:
        """Perkiraan lama (detik) OPF periode dengan opsi sekarang, sebelum Hitung; None di luar kondisi periode."""
        o = self.opf_options
        if o.cond != "period":
            return None
        year = self.doc.year
        net = self.doc.net
        bess = any(g.tp == "bess" and in_service(g, year) for g in net.gens)
        buses = sum(1 for b in net.buses if in_service(b, year))
        return _opf_period.estimate_period_s(buses, _opf_period.period_hours(o.start, o.hours), o.compare and bess,
                                             o.mode)

    def opf_can_apply(self) -> bool:
        """"Terapkan dispatch" aktif: hasil satu jam yang masih berlaku dan optimal. Hasil periode tidak bisa
        diterapkan."""
        res = self.opf_result
        return (isinstance(res, _opf.OpfResult) and res.status == "optimal" and not self.opf_running
                and self.opf_result_state() == "fresh")

    def opf_status(self) -> str:
        """"running" selama dihitung; selain itu "none", "fresh", atau "stale" menurut hasil terakhir."""
        return "running" if self.opf_running else self.opf_result_state()

    def opf_result_state(self) -> str:
        """Keabsahan hasil terakhir: "none", "fresh", atau "stale"; juga selama hitungan berikutnya berjalan."""
        if self.opf_result is None:
            return "none"
        res, net = self.opf_result, self.doc.net
        options = self.opf_run_options()
        key = (self._rev, self.doc.year, options)
        memo = self._opf_memo
        if memo is None or memo[0] is not res or memo[1] is not net or memo[2] != key:
            current = _opf.opf_is_current(res, net, self.doc.year, options)
            memo = self._opf_memo = (res, net, key, "fresh" if current else "stale")
        return memo[3]

    def _opf_canvas_key(self):
        """Penanda overlay OPF yang seharusnya tampil di kanvas: hasil berdispatch yang masih berlaku; hasil periode hanya
        bila LMP per bus disimpan (periode <= `opf_period.WINDOW` jam). None = tanpa warna."""
        res = self.opf_result
        if self.study != "opf" or res is None or res.status not in ("optimal", "check"):
            return None
        if isinstance(res, _opf_period.OpfPeriodResult):
            if res.bus_lmp is None:
                return None
        elif not isinstance(res, _opf.OpfResult):
            return None
        return id(res) if self.opf_result_state() == "fresh" else None

    def _opf_overlay(self):
        key = self._opf_drawn = self._opf_canvas_key()
        if key is None:
            return None
        from ..engine.present_study import OpfOverlay

        ov = self._study_overlay
        if not isinstance(ov, OpfOverlay) or ov.result is not self.opf_result:
            self._study_overlay = OpfOverlay(self.opf_result, self.doc.net)  # hasil sah: model yang sama
        return self._study_overlay

    def _emit_opf(self) -> None:
        """Seperti `_emit_hc`: kanvas dibangun ulang ("study") hanya bila overlay-nya berubah."""
        self.changed.emit("study" if self._opf_canvas_key() != self._opf_drawn else "opf")

    def run_opf_study(self) -> None:
        """Mulai OPF di proses `spawn` atas model, varian, dan opsi sekarang. Model di-pickle saat mulai, jadi suntingan
        sesudahnya tidak ikut (hasilnya lalu usang). Proses dimulai dan dipantau utas penunggu, jadi antarmuka tidak
        menunggu. Hanya satu hitungan berjalan."""
        if self.opf_running:
            self.doc.set_message("OPF masih dihitung. Tunggu atau batalkan dulu.")
            return
        o = self.opf_run_options()
        if o.cond == "period" and o.mode == "ac" and _opf_period.ac_too_long(o.start, o.hours):
            self.doc.set_message(_opf_period.AC_MAX_TEXT)
            return
        from ..engine.opf_job import OpfJob

        job = None
        last = [0.0]

        def done(msg) -> None:  # utas penunggu -> antre ke utas Qt
            self._opf_done.emit((job, msg))

        def progress(a: int, b: int) -> None:  # utas penunggu: dijarangkan supaya antrean Qt tidak penuh
            now = time.monotonic()
            if a >= b or now - last[0] >= OPF_PROGRESS_S:
                last[0] = now
                self._opf_prog.emit((job, a, b))

        try:
            job = OpfJob(_opf_target, self.doc.net, self.doc.year, o, done, on_progress=progress)
        except Exception as exc:  # masukan tidak dapat di-pickle: antarmuka tetap siap
            self.doc.set_message(f"OPF gagal dimulai: {exc}")
            return
        self._opf_job = job
        self.opf_running = True
        # periode: 0 dari n langsung diketahui; laporan mesin baru datang sesudah langkah pertama
        self._opf_progress = ((0, _opf_period.period_steps(o.start, o.hours, o.mode)) if o.cond == "period" else None)
        self._opf_clock = (time.monotonic(),) * 2
        job.start()
        self.doc.set_message("OPF: menghitung…")
        if self.study == "opf" and self.rtab != "pf":  # F5 dari tab lain: buka halaman OPF
            self.rtab = "pf"
            self.changed.emit("rtab")
        self._emit_opf()

    def _stop_opf(self) -> None:
        """Batalkan hitungan tanpa menunggu: proses dihentikan (terminate) dan utas penunggu membereskannya sendiri.
        Keadaan langsung kembali siap."""
        job, self._opf_job = self._opf_job, None
        self.opf_running = False
        self._opf_progress = None
        self._opf_stopping = [j for j in self._opf_stopping if not j.isFinished()]
        if job is not None and not job.cancel(timeout=0):
            self._opf_stopping.append(job)

    def cancel_opf(self) -> None:
        """Batalkan OPF: prosesnya dihentikan seketika. Hasil sebelumnya (bila ada) tetap dipakai."""
        if not self.opf_running:
            return
        self._stop_opf()
        kept = " Hasil sebelumnya tetap dipakai." if self.opf_result is not None else ""
        self.doc.set_message("OPF dibatalkan." + kept)
        self._emit_opf()

    def shutdown_opf(self) -> None:
        """Jendela ditutup: proses OPF yang berjalan dihentikan, dan utas penunggunya (juga milik hitungan yang baru
        dibatalkan) ditunggu paling lama `opf_job.JOIN_S`. Yang belum selesai dicatat ke log dan dirujuk di _ORPHANS."""
        if self.opf_running:
            self._stop_opf()
        jobs, self._opf_stopping = self._opf_stopping, []
        for job in jobs:
            if not job.cancel():
                log.warning("Hitungan OPF belum berhenti saat ditutup; prosesnya dihentikan begitu selesai dimulai.")
                _ORPHANS[:] = [o for o in _ORPHANS if not o[0].isFinished()] + [(job, None)]

    def _on_opf_signal(self, payload) -> None:
        job, (kind, value) = payload
        if job is None or job is not self._opf_job:
            return  # hitungan yang sudah dibatalkan
        self._opf_job = None
        self.opf_running = False
        self._opf_progress = None
        self._on_opf_done(kind, value)

    def _on_opf_progress(self, payload) -> None:
        job, a, b = payload
        if job is None or job is not self._opf_job:
            return
        self._opf_progress = (a, b)
        self._opf_clock = (self._opf_clock[0], time.monotonic())
        self.opf_progressed.emit(a, b)

    def _on_opf_done(self, kind: str, payload) -> None:
        if kind == "error":
            message = f"OPF gagal dihitung: {payload}"
        elif payload is None:  # pekerjaan berhenti karena dibatalkan
            kept = " Hasil sebelumnya tetap dipakai." if self.opf_result is not None else ""
            message = "OPF dibatalkan." + kept
        else:
            self.opf_result = payload
            message = opf_headline(payload)
            if self.opf_status() == "stale":
                message += " Model atau pilihan berubah selama hitungan; hasil ini usang."
        self.doc.set_message(message)
        self._emit_opf()

    # ------------------------------------------------------------ VVO (di proses terpisah, pola OPF)
    def set_vvo_option(self, **changes) -> None:
        """Ubah opsi studi VVO (field `VvoOptions`; field tak dikenal: TypeError, tujuan/lingkup/kondisi tak dikenal:
        ValueError). Hasil dengan opsi lain menjadi usang."""
        new = replace(self.vvo_options, **changes)
        _vvo._check_options(new)
        if new != self.vvo_options:
            self.vvo_options = new
            self._emit_vvo()

    def vvo_run_options(self):
        """Opsi hitungan VVO berikutnya: opsi studi ditambah batas Q pembangkit dari pilihan aliran daya, dan pada
        "Level tetap" tingkat beban aliran daya (seperti `opf_run_options`). Kendali OLTC/shunt "sebelum" selalu
        menyala (spesifikasi §2.3), jadi pilihan kendali aliran daya tidak diambil."""
        o = self.vvo_options
        pf = replace(o.pf, enforce_q_limits=self.pf_q_limits)
        if o.cond == "level":
            pf = replace(pf, level=self.pf_level)
        return replace(o, pf=pf)

    def vvo_status(self) -> str:
        """"running" selama dihitung; selain itu "none", "fresh", atau "stale" menurut hasil terakhir."""
        return "running" if self.vvo_running else self.vvo_result_state()

    def vvo_result_state(self) -> str:
        """Keabsahan hasil terakhir: "none", "fresh", atau "stale"; juga selama hitungan berikutnya berjalan."""
        if self.vvo_result is None:
            return "none"
        res, net = self.vvo_result, self.doc.net
        options = self.vvo_run_options()
        key = (self._rev, self.doc.year, options)
        memo = self._vvo_memo
        if memo is None or memo[0] is not res or memo[1] is not net or memo[2] != key:
            current = _vvo.vvo_is_current(res, net, self.doc.year, options)
            memo = self._vvo_memo = (res, net, key, "fresh" if current else "stale")
        return memo[3]

    def vvo_progress(self) -> Optional[tuple]:
        """(selesai, jumlah) hitungan VVO yang berjalan (jam pada periode, pulau pada satu jam); None bila tidak
        berjalan atau belum ada laporan."""
        return self._vvo_progress if self.vvo_running else None

    def vvo_can_apply(self) -> bool:
        """"Terapkan VVO" aktif: hasil satu jam yang masih berlaku, berstatus ok/check, dan bukan VVO01."""
        res = self.vvo_result
        return (res is not None and not self.vvo_running and res.scope == "hour" and res.status in ("ok", "check")
                and not any(i.rule == "VVO01" for i in res.issues) and self.vvo_result_state() == "fresh")

    def _vvo_canvas_key(self):
        """Penanda overlay VVO yang seharusnya tampil di kanvas: hasil satu jam berstatus ok/check yang masih berlaku;
        None = tanpa warna (periode, gagal, usang, atau studi lain)."""
        res = self.vvo_result
        if self.study != "vvo" or res is None or res.scope != "hour" or res.status not in ("ok", "check"):
            return None
        return id(res) if self.vvo_result_state() == "fresh" else None

    def _vvo_overlay(self):
        key = self._vvo_drawn = self._vvo_canvas_key()
        if key is None:
            return None
        from ..engine.present_study import VvoOverlay

        ov = self._study_overlay
        if not isinstance(ov, VvoOverlay) or ov.result is not self.vvo_result:
            self._study_overlay = VvoOverlay(self.vvo_result, self.doc.net)  # hasil sah: model yang sama
        return self._study_overlay

    def _emit_vvo(self) -> None:
        """Seperti `_emit_opf`: kanvas dibangun ulang ("study") hanya bila overlay-nya berubah."""
        self.changed.emit("study" if self._vvo_canvas_key() != self._vvo_drawn else "vvo")

    def run_vvo_study(self) -> None:
        """Mulai VVO di proses `spawn` atas model, varian, dan opsi sekarang (pola `run_opf_study`). Antarmuka tidak
        menunggu; hanya satu hitungan berjalan."""
        if self.vvo_running:
            self.doc.set_message("VVO masih dihitung. Tunggu atau batalkan dulu.")
            return
        from ..engine.opf_job import OpfJob

        job = None
        last = [0.0]

        def done(msg) -> None:  # utas penunggu -> antre ke utas Qt
            self._vvo_done.emit((job, msg))

        def progress(a: int, b: int) -> None:  # utas penunggu: dijarangkan supaya antrean Qt tidak penuh
            now = time.monotonic()
            if a >= b or now - last[0] >= VVO_PROGRESS_S:
                last[0] = now
                self._vvo_prog.emit((job, a, b))

        try:
            job = OpfJob(_vvo_target, self.doc.net, self.doc.year, self.vvo_run_options(), done, on_progress=progress)
        except Exception as exc:  # masukan tidak dapat di-pickle: antarmuka tetap siap
            self.doc.set_message(f"VVO gagal dimulai: {exc}")
            return
        self._vvo_job = job
        self._vvo_progress = None
        self.vvo_running = True
        job.start()
        self.doc.set_message("VVO: menghitung…")
        self._emit_vvo()

    def _stop_vvo(self) -> None:
        """Batalkan hitungan tanpa menunggu (pola `_stop_opf`)."""
        job, self._vvo_job = self._vvo_job, None
        self.vvo_running = False
        self._vvo_progress = None
        self._vvo_stopping = [j for j in self._vvo_stopping if not j.isFinished()]
        if job is not None and not job.cancel(timeout=0):
            self._vvo_stopping.append(job)

    def cancel_vvo(self) -> None:
        """Batalkan VVO: prosesnya dihentikan seketika. Hasil sebelumnya (bila ada) tetap dipakai."""
        if not self.vvo_running:
            return
        self._stop_vvo()
        kept = " Hasil sebelumnya tetap dipakai." if self.vvo_result is not None else ""
        self.doc.set_message("VVO dibatalkan." + kept)
        self._emit_vvo()

    def shutdown_vvo(self) -> None:
        """Jendela ditutup: proses VVO yang berjalan dihentikan, dan utas penunggunya (juga milik hitungan yang baru
        dibatalkan) ditunggu paling lama `opf_job.JOIN_S`. Yang belum selesai dicatat ke log dan dirujuk di _ORPHANS."""
        if self.vvo_running:
            self._stop_vvo()
        jobs, self._vvo_stopping = self._vvo_stopping, []
        for job in jobs:
            if not job.cancel():
                log.warning("Hitungan VVO belum berhenti saat ditutup; prosesnya dihentikan begitu selesai dimulai.")
                _ORPHANS[:] = [o for o in _ORPHANS if not o[0].isFinished()] + [(job, None)]

    def _on_vvo_progress(self, payload) -> None:
        job, a, b = payload
        if job is None or job is not self._vvo_job:
            return
        self._vvo_progress = (int(a), int(b))
        self.vvo_progressed.emit(int(a), int(b))

    def _on_vvo_signal(self, payload) -> None:
        job, (kind, value) = payload
        if job is None or job is not self._vvo_job:
            return  # hitungan yang sudah dibatalkan
        self._vvo_job = None
        self.vvo_running = False
        self._vvo_progress = None
        if kind == "error":
            message = f"VVO gagal dihitung: {value}"
        elif value is None:  # pekerjaan berhenti karena dibatalkan
            kept = " Hasil sebelumnya tetap dipakai." if self.vvo_result is not None else ""
            message = "VVO dibatalkan." + kept
        else:
            self.vvo_result = value
            message = vvo_headline(value)
            if self.vvo_status() == "stale":
                message += " Model atau pilihan berubah selama hitungan; hasil ini usang."
        self.doc.set_message(message)
        self._emit_vvo()

    def run_study(self) -> None:
        """Hitung studi yang sedang dipilih (pintasan F5)."""
        if self.study in ("sc", "hc", "opf", "vvo"):
            self.before_run.emit()
        sc = self.run_fault if self.sc_mode == "point" else self.run_short_circuit
        {"pf": self.run_power_flow, "sc": sc, "ub": self.run_unbalanced, "ts": self.run_time_series,
         "hc": self.run_hosting_capacity, "opf": self.run_opf_study, "vvo": self.run_vvo_study}[self.study]()

    def set_popup(self, which: Optional[str]) -> None:
        self.popup = None if self.popup == which else which
        self.changed.emit("popup")

    def close_popup(self) -> None:
        if self.popup:
            self.popup = None
            self.changed.emit("popup")


def kind_label(kind: str) -> str:
    return KIND_NAME[kind]


OPF_STATUS_TEXT = {
    "optimal": "optimal",
    "check": "perlu diperiksa, verifikasi aliran daya melanggar batas",
    "infeasible": "tidak layak",
    "failed": "tidak dapat dipecahkan",
}


VVO_STATUS_TEXT = {"ok": "selesai", "check": "selesai, pelanggaran tersisa", "failed": "tidak dapat dihitung"}


def vvo_headline(res) -> str:
    """Pesan status sesudah VVO selesai, mis. "VVO Level tetap 100 %: selesai, rugi 12,3 → 11,8 MW."."""
    text = f"VVO {res.label}: {VVO_STATUS_TEXT.get(res.status, res.status)}"
    if res.status == "failed":
        return text + "; lihat temuan."
    if res.period is not None:  # MWh jam `ok`, sama dengan kartu (res.loss_before/res.loss_after)
        return text + f", rugi {fm(res.loss_before, 1)} → {fm(res.loss_after, 1)} MWh."
    return text + f", rugi {fm(res.loss_before, 2)} → {fm(res.loss_after, 2)} MW."


def opf_headline(res) -> str:
    """Pesan status sesudah OPF selesai, mis. "AC-OPF 15 Jan 19.00 (...): optimal, biaya 1.234 USD/jam."; periode:
    "Biaya periode 1.234 USD · nilai BESS 56."."""
    if isinstance(res, _opf_period.OpfPeriodResult):
        if res.cost is None:
            return f"OPF periode {res.label}: {OPF_STATUS_TEXT.get(res.status, res.status)}; lihat temuan."
        text = f"Biaya periode {fm(res.cost, 0)} {res.currency}"
        if res.value is not None:
            text += f" · nilai BESS {fm(res.value, 0)} {res.currency}" + (" (termasuk VOLL)" if res.value_voll else "")
        return text + ("." if res.status == "optimal" else "; perlu diperiksa; lihat temuan.")
    text = f"{_opf.MODE_TEXT.get(res.mode, 'OPF')} {res.hour_label}: {OPF_STATUS_TEXT.get(res.status, res.status)}"
    if res.cost is not None:
        text += f", biaya {fm(res.cost, 0)} {res.currency}/jam"
    return text + ("." if res.status in ("optimal", "check") else "; lihat temuan.")

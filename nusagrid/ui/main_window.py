"""Jendela utama NUSAGRID: modul Network (editor model jaringan)."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QMainWindow, QMessageBox, QStackedWidget, QVBoxLayout, QWidget

from ..core.document import EV_MESSAGE, EV_MODEL, EV_SAVED, EV_SELECTION, EV_YEAR, Document
from .chrome import ACTIVE_MODULE, SAMPLE_CONTEXT, HeaderBar, Popover, StatusBar, Toolbar
from .file_actions import IMPORT_ROWS, UNAVAILABLE_NOTE, FileActions, export_rows
from .left_panel import LeftPanel
from .panes import DiagramPane, MapPane, TablePane
from .resources import app_icon
from .right_panel import RightPanel
from .state import TOOLS, UiState
from .theme import theme
from .widgets import Card, Surface

LEFT_W, RIGHT_W = 248, 380
# Ukuran jendela minimum. Panduan UI: panel tengah tidak boleh di bawah 640 px; dengan panel samping 248 dan 380
# itu 1268 px. Header memerlukan sekitar 1216 px dan toolbar sekitar 1250 px (lencana validasi ringkas).
# Pada lebar lebih kecil, rel ikon dan laci dari Panduan UI diperlukan; itu belum dibuat.
MIN_W, MIN_H = 1280, 620
POPOVER_GAP = 12  # jarak bawah popover ke tepi kolom tengah
DEFAULT_W, DEFAULT_H = 1440, 900
PANES = {"skema": 0, "geo": 1, "tabel": 2}


class CenterColumn(Surface):
    """Kolom tengah: latar halaman dengan kartu kerja dan popover yang melayang di sudut kanan atas."""

    def __init__(self, parent=None):
        super().__init__("surface", "", parent)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(16, 16, 16, 16)
        self.lay.setSpacing(0)
        self.popover: Optional[Popover] = None

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.place_popover()

    def place_popover(self) -> None:
        if self.popover is not None:
            self.popover.set_max_height(self.height() - 26 - POPOVER_GAP)   # baris yang tidak muat digulir
            self.popover.move(self.width() - 28 - self.popover.width(), 26)
            self.popover.raise_()


class MainWindow(QMainWindow):
    def __init__(self, doc: Optional[Document] = None):
        super().__init__()
        self.doc = doc or Document()
        self.state = UiState(self.doc)
        self.setWindowIcon(app_icon())
        self.setMinimumSize(MIN_W, MIN_H)
        self.resize(DEFAULT_W, DEFAULT_H)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.setCentralWidget(central)

        self.header = HeaderBar()
        self.toolbar = Toolbar()
        self.status = StatusBar()

        self.left = LeftPanel(self.doc, self.state)
        self.left.setFixedWidth(LEFT_W)
        self.right = RightPanel(self.doc, self.state)
        self.right.setFixedWidth(RIGHT_W)

        self.diagram = DiagramPane(self.doc, self.state)
        self.map = MapPane(self.doc, self.state)
        self.table = TablePane(self.doc, self.state)
        self.stack = QStackedWidget()
        for w in (self.diagram, self.map, self.table):
            self.stack.addWidget(w)
        self.card = Card()
        self.card.layout_().addWidget(self.stack)
        self.center = CenterColumn()
        self.center.lay.addWidget(self.card)
        self.popover = Popover(self.center)
        self.center.popover = self.popover

        body = QWidget()
        bl = QHBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        bl.addWidget(self.left)
        bl.addWidget(self.center, 1)
        bl.addWidget(self.right)

        root.addWidget(self.header)
        root.addWidget(self.toolbar)
        root.addWidget(body, 1)
        root.addWidget(self.status)

        self.files = FileActions(self, self.doc, self.state, self.diagram.view)

        # sambungan: dokumen, keadaan tampilan, dan kontrol
        self._dirty: set = set()
        self._scheduled = False
        self.doc.subscribe(self._on_doc)
        self.state.changed.connect(self._on_state)
        # tombol Ekspor halaman Kapasitas tampung: lewat metode jendela (QObject), bukan metode FileActions, supaya
        # sambungan sinyal tidak menahan jendela tetap hidup
        self.state.hc_export.connect(self._export_hc)
        self.state.opf_export.connect(self._export_opf)
        self.state.vvo_export.connect(self._export_vvo)
        theme.changed.connect(self._on_theme)

        t = self.toolbar
        t.saveClicked.connect(self.files.save)
        t.viewChanged.connect(self.state.set_view)
        t.variantChanged.connect(self.state.set_year)
        t.undoClicked.connect(self.doc.undo)
        t.redoClicked.connect(self.doc.redo)
        t.validateClicked.connect(self.state.show_validation)
        t.importClicked.connect(lambda: self.state.set_popup("imp"))
        t.exportClicked.connect(lambda: self.state.set_popup("exp"))
        t.themeClicked.connect(theme.toggle)
        self.header.moduleClicked.connect(self._on_module)
        self.popover.closed.connect(self.state.close_popup)
        self.popover.picked.connect(self._on_popover_pick)

        self._install_shortcuts()
        self._mark("all")
        self._flush()

    # ------------------------------------------------------------------ pembaruan terpadu
    def _mark(self, *parts: str) -> None:
        self._dirty.update(parts)
        if not self._scheduled:
            self._scheduled = True
            QTimer.singleShot(0, self._flush)

    def _on_doc(self, ev: str) -> None:
        if ev == EV_MODEL:
            self._mark("tree", "canvas", "table", "table_model", "right", "toolbar", "status", "header", "popup")
        elif ev == EV_SELECTION:
            self._mark("tree_sel", "canvas", "table", "right")
        elif ev == EV_YEAR:
            self._mark("all")
        elif ev in (EV_MESSAGE, EV_SAVED):
            self._mark("status", "toolbar")

    def _on_state(self, part: str) -> None:
        m = {
            "tool": ("tools", "hints"),
            "pend": ("hints", "canvas"),
            "view": ("view",),
            "zoom": ("canvas",),
            "map": (),  # GeoView mengikuti tampilan peta sendiri: menggeser tidak membangun ulang kanvas
            "layers": ("canvas", "right_hour"),  # lapisan Hasil mati: penggeser jam deret waktu ikut mati
            "table": ("table", "table_model"),
            "tree": ("tree",),
            "validation": ("right", "toolbar"),
            "pf": ("right", "canvas", "table", "table_model", "popup"),  # popup: baris ekspor hasil
            "diag": ("right",),
            "study": ("right", "canvas", "popup"),  # studi terpilih atau hasilnya berganti: label kanvas ikut
            # opsi, kemajuan, atau hasil kapasitas tampung yang tidak mengubah warna kanvas: kanvas tidak dibangun
            # ulang (UiState._emit_hc memancarkan "study" bila overlay-nya berubah)
            "hc": ("right", "popup", "rbar"),
            # sama seperti "hc": warna kanvas OPF yang berubah dipancarkan sebagai "study" (UiState._emit_opf)
            "opf": ("right", "popup", "rbar"),
            "vvo": ("right", "popup", "rbar"),  # opsi, status, atau hasil VVO (kemajuan: sinyal vvo_progressed)
            # jam deret waktu lain dari hasil yang sama: label kanvas dan halaman Deret waktu diperbarui di tempat
            "ts_hour": ("retag", "right_hour"),
            "ts_play": ("right_hour",),  # tombol putar atau jeda
            "rtab": ("right",),
            "popup": ("popup",),
        }
        self._mark(*m.get(part, ("all",)))

    def _on_theme(self, _n=None) -> None:
        self._mark("canvas", "table_model", "tree")

    def _flush(self) -> None:
        self._scheduled = False
        d, self._dirty = self._dirty, set()
        everything = "all" in d
        st, doc = self.state, self.doc
        if everything or "view" in d:
            self.stack.setCurrentIndex(PANES[st.view])
            self.toolbar.set_view(st.view)
            d.update(("tools", "hints", "canvas", "table", "table_model"))
        if everything:
            d.update(("tree", "right", "toolbar", "status", "header", "popup"))
        if "tools" in d:
            self.left.refresh_tools()
        if "hints" in d:
            self.diagram.hint.refresh()
            self.map.hint.refresh()
        if "tree" in d:
            self.left.refresh_tree()
        if "tree_sel" in d:
            self.left.refresh_selection()
        if "canvas" in d:
            if st.view == "skema":
                self.diagram.refresh()
            elif st.view == "geo":
                self.map.refresh()
        elif "retag" in d and st.view in ("skema", "geo") and st.ly_result:
            # retag di tempat; bila adegan belum punya label hasil untuk hasil ini, bangun ulang seperti biasa
            pane = self.diagram if st.view == "skema" else self.map
            if not pane.view.retag(st.canvas_view()):
                pane.refresh()
        if "rbar" in d and "canvas" not in d:  # hanya bilah hasil usang di atas kanvas
            self.diagram.rbar.refresh()
            self.map.rbar.refresh()
        if "table" in d and st.view == "tabel":
            self.table.refresh(model_changed="table_model" in d)
        if "right" in d:
            self.right.refresh()
        elif "right_hour" in d:
            self.right.refresh_hour()
        if "toolbar" in d:
            n_e, n_w, _n_i = st.counts()
            self.toolbar.set_validation(n_e, n_w)
            self.toolbar.set_history(bool(doc.past), bool(doc.future))
            self.toolbar.set_year(doc.year)
        if "header" in d:
            self.header.set_context(SAMPLE_CONTEXT if doc.is_sample else doc.title, doc.is_sample)
            self.setWindowTitle(f"{doc.title}{' *' if doc.dirty else ''} - NUSAGRID")
        if "status" in d:
            if doc.saved_at is None:
                saved = "Belum disimpan"
            else:
                saved = f"Disimpan {doc.saved_at}" + (" (ada perubahan)" if doc.dirty else "")
            self.status.set_state(saved, doc.message)
            self.setWindowTitle(f"{doc.title}{' *' if doc.dirty else ''} - NUSAGRID")
        if "popup" in d:
            self._apply_popup()

    # ------------------------------------------------------------------ popover impor dan ekspor
    def _apply_popup(self) -> None:
        which = self.state.popup
        if which == "imp":
            rows = [(t, s if ok else f"{s} ({UNAVAILABLE_NOTE})", ok) for t, s, ok in IMPORT_ROWS]
            self.popover.show_rows("imp", "Impor jaringan", rows)
        elif which == "exp":
            st = self.state
            self.popover.show_rows("exp", "Ekspor jaringan", export_rows(st.pf_status(), st.study, st.study_status(), st.sc_mode))
        else:
            self.popover.hide()
        self.center.place_popover()

    def _on_popover_pick(self, mode: str, index: int) -> None:
        self.state.close_popup()
        self._flush_now()
        if mode == "imp":
            self.files.do_import(index)
        else:
            self.files.do_export(index)

    def _export_opf(self, fmt: str) -> None:
        self.files.export_opf(fmt)

    def _export_vvo(self, fmt: str) -> None:
        self.files.export_vvo(fmt)

    def _export_hc(self, fmt: str) -> None:
        self.files.export_hc(fmt)

    def _flush_now(self) -> None:
        if self._scheduled or self._dirty:
            self._flush()

    # ------------------------------------------------------------------ modul lain
    def _on_module(self, name: str) -> None:
        if name != ACTIVE_MODULE:
            self.doc.set_message(f"Modul {name} belum tersedia pada versi fondasi ini. Yang tersedia: modul {ACTIVE_MODULE}.")

    # ------------------------------------------------------------------ papan ketik
    def _install_shortcuts(self) -> None:
        def sc(seq, fn):
            s = QShortcut(QKeySequence(seq), self)
            s.setContext(Qt.ShortcutContext.WindowShortcut)
            s.activated.connect(fn)
            return s

        self._shortcuts = [sc(t.shortcut, lambda k=t.key: self.state.request_tool(k)) for t in TOOLS]
        self._shortcuts += [
            sc("Ctrl+Z", self.doc.undo),
            sc("Ctrl+Y", self.doc.redo),
            sc("Ctrl+Shift+Z", self.doc.redo),
            sc("Ctrl+S", self.files.save),
            sc("F5", self.state.run_study),
            sc("Delete", self.doc.delete_selected),
            sc("Backspace", self.doc.delete_selected),
            sc("Escape", self._escape),
        ]

    def _escape(self) -> None:
        st = self.state
        if self.map.view.editor.cancel():  # seretan di peta: hanya seretannya yang batal, alat dan pilihan tetap
            self.doc.set_message("Penyeretan dibatalkan.")
        elif st.popup:
            st.close_popup()
        elif st.tool != "select":
            st.cancel_tool()
        elif self.doc.selection:
            self.doc.select(None)

    # ------------------------------------------------------------------ penutupan
    def closeEvent(self, e):  # noqa: N802
        if self._may_close():
            self.files.save_map_view()  # keluar aplikasi: tampilan peta model ini disimpan
            self.state.shutdown_time_series()  # utas hitungan deret waktu selesai sebelum jendela dihapus
            self.state.shutdown_hosting_capacity()  # begitu pula kapasitas tampung (proses pekerjanya dihentikan)
            self.state.shutdown_opf()  # proses OPF yang berjalan dihentikan
            self.state.shutdown_vvo()  # begitu pula proses VVO
            self.files.shutdown_ts_csv()  # ekspor CSV deret yang berjalan ditunggu, berbatas waktu
            self.map.view.shutdown()  # pekerja ubin peta dasar berhenti sebelum jendela dihapus
            e.accept()
        else:
            e.ignore()

    def _may_close(self) -> bool:
        """True bila jendela boleh ditutup: tanpa perubahan, sudah disimpan, atau perubahan dibuang."""
        if not self.doc.dirty:
            return True
        box = QMessageBox(
            QMessageBox.Icon.Question,
            "Simpan perubahan?",
            f"Model '{self.doc.title}' memiliki perubahan yang belum disimpan.",
            parent=self,
        )
        b_save = box.addButton("Simpan", QMessageBox.ButtonRole.AcceptRole)
        b_drop = box.addButton("Buang perubahan", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Batal", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        c = box.clickedButton()
        return (c is b_save and self.files.save()) or c is b_drop

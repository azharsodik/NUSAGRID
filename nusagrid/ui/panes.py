"""Panel tengah: tiga tampilan (Skematik, Geografik, Tabel data) beserta bilah petunjuk dan legenda."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QDialog, QHBoxLayout, QMenu, QSizePolicy, QVBoxLayout, QWidget

from ..core.constants import KIND_NAME
from ..core.document import Document
from ..engine.overlay import STALE_TEXT, table_note
from ..engine.present_study import STALE_TEXT as STUDY_STALE_TEXT
from .datatable import TableView
from .geomap import GeoView
from .resources import mono, sans
from .schematic import SchematicView
from .state import TABLE_KINDS, TOOL, UiState
from .theme import theme
from .tile_settings import TileDialog, TileSettings, save_tile_settings
from .widgets import (
    Elided,
    IconButton,
    Label,
    LayerPill,
    Surface,
    TabStrip,
    TextButton,
    VSep,
    box,
    new_painter,
    text_at,
    tw,
)

AL = Qt.AlignmentFlag

LEGEND_GEN = (("coal", "U", "PLTU"), ("gas", "G", "Gas"), ("diesel", "D", "PLTD"), ("hydro", "A", "Air"), ("bio", "B", "Bio"), ("solar", "S", "PLTS"), ("wind", "W", "PLTB"), ("bess", "E", "BESS"), ("other", "L", "Lainnya"))


class Legend(QWidget):
    """Legenda di bawah kanvas (.legend): lencana tegangan, jenis pembangkit, beban, dan rencana.

    Jenis "Lainnya" hanya tampil bila model memilikinya (`set_other`), sehingga legenda model biasa tetap seperti
    rancangan. Pada 1440 px semua butir muat dalam satu baris (35 px) seperti rancangan. Prototipe memotong butir yang
    meluap (overflow: hidden), sehingga pada lebar sempit "Rencana" tinggal "R". Di sini butir yang tidak muat
    turun ke baris berikutnya dan tinggi legenda bertambah; tidak ada butir yang terpotong.
    """

    GAP = 8.0        # jarak antarbutir
    PAD = 16.0       # bantalan kiri dan kanan
    ROW_H = 22       # tinggi satu baris
    ROW_PAD = 6      # bantalan atas dan bawah: 1 + 6 + 22 + 6 = 35 px untuk satu baris

    def __init__(self, mode: str, parent=None):
        super().__init__(parent)
        self._mode = mode  # 'sld' atau 'geo'
        self._other = False  # tampilkan jenis pembangkit "Lainnya"
        self.setFixedHeight(self.height_for_rows(1))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def set_other(self, show: bool) -> None:
        """Tampilkan butir "Lainnya" hanya bila model memiliki pembangkit jenis itu."""
        if show == self._other:
            return
        self._other = show
        self.setFixedHeight(self.height_for_rows(len(self.flow(self.width()))))
        self.update()

    @classmethod
    def height_for_rows(cls, rows: int) -> int:
        return 1 + 2 * cls.ROW_PAD + rows * cls.ROW_H

    # ---- butir: (jenis, lebar, data); lebar tidak termasuk jarak antarbutir
    def _chips(self) -> list:
        f = sans(11, 400)
        chips = [("swatch", 15 + tw(f, "275 kV"), ("kv-275", "275 kV")), ("swatch", 15 + tw(f, "150 kV"), ("kv-150", "150 kV")), ("sep", 9.0, None)]
        for t, letter, name in LEGEND_GEN:
            if t == "other" and not self._other:
                continue
            if self._mode == "sld":
                chips.append(("mark", 20 + tw(f, name), ("gen-" + t, letter, name)))
            else:
                chips.append(("swatch", 15 + tw(f, name), ("gen-" + t, name)))
        if self._mode == "sld":
            chips.append(("mark", 20 + tw(f, "Impor"), ("kv-275", "I", "Impor")))
            chips.append(("load", 16 + tw(f, "Beban"), None))
        else:
            chips.append(("swatch", 15 + tw(f, "Impor"), ("kv-275", "Impor")))
            chips.append(("sep", 9.0, None))
        line_w = 18 if self._mode == "sld" else 20
        chips.append(("plan", line_w + 6 + tw(f, "Rencana"), line_w))
        return chips

    def flow(self, width: float) -> list:
        """Baris-baris legenda untuk lebar `width`: tiap baris adalah daftar (x, butir).

        Pemisah (garis tegak) tidak boleh berada di awal atau akhir baris, sehingga dibuang di sana.
        """
        rows: list = [[]]
        x = self.PAD
        for chip in self._chips():
            w = chip[1]
            if rows[-1] and x + w + self.PAD > width:
                rows.append([])
                x = self.PAD
            rows[-1].append((x, chip))
            x += w + self.GAP
        for r in rows:
            while r and r[0][1][0] == "sep":
                r.pop(0)
            while r and r[-1][1][0] == "sep":
                r.pop()
        if len(rows) > 1:
            # rata kiri: baris yang kehilangan pemisah awal digeser ke bantalan kiri
            for r in rows:
                if r and r[0][0] != self.PAD:
                    dx = r[0][0] - self.PAD
                    r[:] = [(x - dx, c) for x, c in r]
        return rows

    def resizeEvent(self, e):  # noqa: N802 (nama Qt)
        super().resizeEvent(e)
        h = self.height_for_rows(len(self.flow(self.width())))
        if h != self.height():
            self.setFixedHeight(h)

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        w, h = self.width(), self.height()
        p.fillRect(QRectF(0, 0, w, h), QColor(pal["surface-raised"]))
        p.fillRect(QRectF(0, 0, w, 1), QColor(pal["line"]))
        f = sans(11, 400)
        for ri, row in enumerate(self.flow(w)):
            cy = 1 + self.ROW_PAD + ri * self.ROW_H + self.ROW_H / 2
            for x, (kind, cw, data) in row:
                if kind == "swatch":
                    color, text = data
                    box(p, QRectF(x, cy - 5, 10, 10), 2, pal[color])
                    text_at(p, QRectF(x + 15, cy - 11.5, tw(f, text) + 2, 22), text, f, pal["ink"])
                elif kind == "mark":
                    color, letter, text = data
                    p.setPen(QPen(QColor(pal[color]), 2))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawEllipse(QRectF(x + 1, cy - 6.5, 13, 13))
                    text_at(p, QRectF(x, cy - 7.5, 15, 15), letter, mono(9, 700), pal["ink-strong"], AL.AlignCenter)
                    text_at(p, QRectF(x + 20, cy - 11.5, tw(f, text) + 2, 22), text, f, pal["ink"])
                elif kind == "sep":
                    p.fillRect(QRectF(x + 4, cy - 10, 1, 20), QColor(pal["line"]))
                elif kind == "load":
                    tri = [QPointF(x, cy - 4.5), QPointF(x + 10, cy - 4.5), QPointF(x + 5, cy + 4.5)]
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(pal["ink-strong"]))
                    p.drawPolygon(tri)
                    text_at(p, QRectF(x + 16, cy - 11.5, tw(f, "Beban") + 2, 22), "Beban", f, pal["ink"])
                elif kind == "plan":
                    pen = QPen(QColor(pal["ink-muted"]), 2)
                    pen.setDashPattern([3, 2])
                    p.setPen(pen)
                    p.drawLine(QPointF(x, cy), QPointF(x + data, cy))
                    text_at(p, QRectF(x + data + 6, cy - 11.5, tw(f, "Rencana") + 2, 22), "Rencana", f, pal["ink"])


NO_COORDS_HINT = "Belum ada GI berkoordinat. Pilih alat Bus lalu klik peta, atau isi Lintang dan Bujur di tabel."


def _has_coords(doc: Document) -> bool:
    return any(b.lat is not None and b.lon is not None for b in doc.net.buses)


class HintBar(Surface):
    """Bilah petunjuk alat aktif (.hintbar), tampil saat alat bukan 'Pilih'. Pada peta (`geo`) bilah ini juga
    tampil, berisi NO_COORDS_HINT, bila model belum punya GI berkoordinat."""

    def __init__(self, state: UiState, parent=None, geo: bool = False):
        super().__init__("selection", "b", parent)
        self.state, self.geo = state, geo
        self.setFixedHeight(35)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(12)
        self.name = Label("", "hint-blue")
        self.hint = Label("", "body")
        self.hint.setFont(sans(12.5, 400))
        self.pend = Label("", "strong")
        self.pend.setFont(sans(12.5, 700))
        self.cancel = TextButton("Batal", None, "secondary", small=True)
        self.cancel.clicked.connect(self.state.cancel_tool)
        for w in (self.name, self.hint, self.pend):
            lay.addWidget(w)
        lay.addStretch(1)
        lay.addWidget(self.cancel)
        self.refresh()

    def refresh(self) -> None:
        st = self.state
        on = st.tool != "select"
        note = not on and self.geo and not _has_coords(st.doc)
        self.setVisible(on or note)
        self.name.setVisible(on)
        self.cancel.setVisible(on)
        if on:
            t = TOOL[st.tool]
            self.name.setText(t.name)
            self.hint.setText(t.hint)
            self.pend.setText(st.pend_hint())
            self.pend.setVisible(bool(st.pend))
        elif note:
            self.hint.setText(NO_COORDS_HINT)
            self.pend.setVisible(False)


class ResultBar(Surface):
    """Bilah keadaan hasil di atas kanvas: tampil hanya bila lapisan Hasil menyala dan hasil studi terpilih sudah usang."""

    def __init__(self, state: UiState, parent=None):
        super().__init__("caution-bg", "b", parent)
        self.state = state
        self.setFixedHeight(35)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(12)
        self.text = Label(STALE_TEXT, "caution-text")
        self.run = TextButton("Hitung ulang", None, "secondary", small=True)
        self.run.setToolTip("Hitung ulang studi terpilih untuk model dan varian sekarang (F5)")
        self.run.clicked.connect(state.run_study)
        lay.addWidget(self.text)
        lay.addStretch(1)
        lay.addWidget(self.run)
        self.refresh()

    def refresh(self) -> None:
        st = self.state
        self.text.setText(STUDY_STALE_TEXT[st.study])
        self.setVisible(st.ly_result and st.study_status() == "stale")


def _title_strip(title: str, note: str, drop: bool = False) -> tuple:
    """Bilah judul kanvas: judul, keterangan yang mengalah bila sempit (elipsis, atau hilang bila `drop`), lalu kontrol di kanan."""
    bar = Surface("surface-raised", "b")
    bar.setFixedHeight(45)
    lay = QHBoxLayout(bar)
    lay.setContentsMargins(16, 0, 16, 0)
    lay.setSpacing(10)
    t = Label(title, "title")
    n = Elided(note, sans(12, 400), "ink-muted", height=17, drop=drop)
    lay.addWidget(t)
    lay.addWidget(n, 1)
    right = QWidget()
    right.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
    rl = QHBoxLayout(right)
    rl.setContentsMargins(0, 0, 0, 0)
    rl.setSpacing(6)
    lay.addWidget(right)
    return bar, rl, n


class DiagramPane(QWidget):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.bar, bl, self.note = _title_strip("Diagram satu garis", "", drop=True)
        self.pill_label = LayerPill("Label", True)
        self.pill_plan = LayerPill("Rencana", True)
        self.pill_result = LayerPill("Hasil", True)
        self.pill_result.setToolTip("Tegangan, aliran, dan pembebanan dari hasil aliran daya")
        self.pill_label.clicked.connect(state.toggle_label)
        self.pill_plan.clicked.connect(state.toggle_plan)
        self.pill_result.clicked.connect(state.toggle_result)
        self.zoom_out = IconButton("zoom_out", "Perkecil")
        self.zoom_in = IconButton("zoom_in", "Perbesar")
        self.zoom_fit = TextButton("100 %", None, "secondary", small=True, min_width=56)
        self.zoom_fit.setToolTip("Kembali ke 100 persen")
        self.zoom_out.clicked.connect(state.zoom_out)
        self.zoom_in.clicked.connect(state.zoom_in)
        self.zoom_fit.clicked.connect(state.zoom_reset)
        self.relayout_btn = IconButton("view_schematic", "Tata ulang diagram")
        self.relayout_menu = QMenu(self)
        self.act_relayout_new = self.relayout_menu.addAction("Hanya bus tanpa posisi")
        self.act_relayout_all = self.relayout_menu.addAction("Semua bus")
        self.act_relayout_new.triggered.connect(lambda: self.relayout(False))
        self.act_relayout_all.triggered.connect(lambda: self.relayout(True))
        self.relayout_btn.clicked.connect(
            lambda: self.relayout_menu.exec(self.relayout_btn.mapToGlobal(self.relayout_btn.rect().bottomLeft())))
        bl.addWidget(self.pill_label)
        bl.addWidget(self.pill_plan)
        bl.addWidget(self.pill_result)
        bl.addWidget(VSep())
        bl.addWidget(self.zoom_out)
        bl.addWidget(self.zoom_fit)
        bl.addWidget(self.zoom_in)
        bl.addWidget(self.relayout_btn)
        self.hint = HintBar(state)
        self.rbar = ResultBar(state)
        self.view = SchematicView(doc, state)
        self.legend = Legend("sld")
        lay.addWidget(self.bar)
        lay.addWidget(self.hint)
        lay.addWidget(self.rbar)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.legend)

    def relayout(self, all_buses: bool) -> int:
        """Tata ulang diagram (satu langkah undo) dan umumkan jumlah bus yang berpindah."""
        moved = self.doc.relayout(all_buses)
        self.doc.set_message(f"Diagram ditata ulang: {moved} bus dipindahkan." if moved
                             else "Tata ulang: tidak ada bus yang perlu dipindahkan.")
        return moved

    def refresh(self) -> None:
        st = self.state
        self.note.setText(f"Varian {self.doc.variant_name()}")
        self.pill_label.setChecked(st.ly_label)
        self.pill_plan.setChecked(st.ly_plan)
        self.pill_result.setChecked(st.ly_result)
        self.rbar.refresh()
        self.zoom_fit.set_text(f"{round(st.zoom * 100)} %")
        self.hint.refresh()
        self.legend.set_other(_has_other_gen(self.doc))
        self.view.request_rebuild()


def _has_other_gen(doc: Document) -> bool:
    return any(g.tp == "other" for g in doc.net.gens)


class MapPane(QWidget):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.bar, bl, self.note = _title_strip("Peta jaringan", "")
        self.pill_plan = LayerPill("Rencana", True)
        self.pill_result = LayerPill("Hasil", True)
        self.pill_result.setToolTip("Tegangan dan pembebanan dari hasil aliran daya")
        self.pill_plan.clicked.connect(state.toggle_plan)
        self.pill_result.clicked.connect(state.toggle_result)
        # zoom peta terpisah dari zoom diagram: satu tingkat Web Mercator per klik
        self.zoom_out = IconButton("zoom_out", "Perkecil peta")
        self.zoom_in = IconButton("zoom_in", "Perbesar peta")
        self.zoom_fit = TextButton("Sesuaikan", None, "secondary", small=True)
        self.zoom_fit.setToolTip("Perbesar atau perkecil agar semua GI terlihat")
        self.zoom_out.clicked.connect(state.map_zoom_out)
        self.zoom_in.clicked.connect(state.map_zoom_in)
        self.zoom_fit.clicked.connect(state.map_fit)
        self.tiles_btn = TextButton("Lapisan", None, "secondary", small=True)
        self.tiles_btn.setToolTip("Lapisan ubin di bawah jaringan: server XYZ atau berkas MBTiles")
        self.tiles_btn.clicked.connect(self._tiles_clicked)
        bl.addWidget(self.pill_plan)
        bl.addWidget(self.pill_result)
        bl.addWidget(self.tiles_btn)
        bl.addWidget(VSep())
        bl.addWidget(self.zoom_out)
        bl.addWidget(self.zoom_fit)
        bl.addWidget(self.zoom_in)
        self.hint = HintBar(state, geo=True)
        self.rbar = ResultBar(state)
        self.view = GeoView(doc, state)
        self.legend = Legend("geo")
        lay.addWidget(self.bar)
        lay.addWidget(self.hint)
        lay.addWidget(self.rbar)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.legend)

    def refresh(self) -> None:
        self.note.setText(f"Varian {self.doc.variant_name()}, lokasi GI ilustrasi, bar = bauran pembangkit")
        self.pill_plan.setChecked(self.state.ly_plan)
        self.pill_result.setChecked(self.state.ly_result)
        self.rbar.refresh()
        self.hint.refresh()
        self.legend.set_other(_has_other_gen(self.doc))
        self.view.request_rebuild()

    def _tiles_clicked(self) -> None:
        t = self.open_tile_dialog()
        if t is None:
            return
        from .file_actions import user_settings  # file_actions memuat modul antarmuka lain

        save_tile_settings(user_settings(), t)
        self.view.set_tile_settings(t)

    def open_tile_dialog(self) -> Optional[TileSettings]:
        """Dialog "Lapisan peta"; pengaturan baru, atau None bila dibatalkan (dapat diganti saat uji)."""
        dlg = TileDialog(self.view.tile_settings(), self.view.tile_cache(), self)
        try:
            return dlg.result_settings() if dlg.exec() == QDialog.DialogCode.Accepted else None
        finally:
            dlg.deleteLater()


class TablePane(QWidget):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.tabs = TabStrip([(k, KIND_NAME[k]) for k in TABLE_KINDS])
        self.tabs.currentChanged.connect(state.set_table)
        strip = Surface("surface-raised", "b")
        strip.setFixedHeight(35)
        sl = QHBoxLayout(strip)
        sl.setContentsMargins(16, 0, 16, 0)
        # Catatan membungkus ke dua baris pada lebar sempit (prototipe: strip 34 px, teks 12 px, baris 17 px)
        # dan tidak dipotong; pada jendela terkecil (1100 px) dua baris masih cukup.
        self.note = Label("", "note", wrap=True)
        self.note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        sl.addWidget(self.note, 1)
        self.strip = strip
        self.table = TableView(doc, state)
        lay.addWidget(self.tabs)
        lay.addWidget(strip)
        lay.addWidget(self.table, 1)

    def refresh(self, model_changed: bool = True) -> None:
        st, net = self.state, self.doc.net
        for k in TABLE_KINDS:
            # pada lebar sempit tab tanpa jumlah baris, supaya kedelapan tab tetap terbaca
            self.tabs.set_text(k, f"{KIND_NAME[k]} ({len(net.collection(k))})", KIND_NAME[k])
        self.tabs.set_current(st.tbl)
        if model_changed:
            self.table.reload()
        n = len(net.collection(st.tbl))
        note = f"{n} baris pada varian {self.doc.variant_name()}. Klik kepala kolom untuk mengurutkan, ubah nilai langsung pada sel bertepi garis."
        extra = table_note(st.pf_status(), st.pf_level, st.tbl)
        self.note.setText(note + (" " + extra if extra else ""))
        self.table.selection_changed()

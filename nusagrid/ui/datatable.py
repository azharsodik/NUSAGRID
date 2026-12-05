"""Tampilan Tabel data: model tabel, kepala kolom yang dapat diurutkan, dan sel yang dapat disunting.

Sel bertepi garis (isian) disunting langsung dengan klik; Enter atau pindah fokus menyimpan lewat
Document.edit_field, sehingga mendapat pemeriksaan, riwayat, dan undo yang sama dengan panel properti.
"""
from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, QRectF, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHeaderView,
    QStyledItemDelegate,
    QTableView,
    QToolTip,
    QWidget,
)

from ..core.document import Document
from ..core.viewmodel import COLS, cell_bad, cell_edit_text, cell_sort_key, cell_text, cell_tone, status_of, STATUS_BADGE, STATUS_TEXT
from ..engine.overlay import table_cols
from .resources import mono, sans
from .state import UiState
from .theme import theme
from .widgets import LineInput, badge_width, box, draw_badge, elide, text_at, tw

AL = Qt.AlignmentFlag
ROLE_BAD = Qt.ItemDataRole.UserRole + 1
ROLE_STATUS = Qt.ItemDataRole.UserRole + 2
ROLE_COL = Qt.ItemDataRole.UserRole + 3
ROLE_ID = Qt.ItemDataRole.UserRole + 4
ROLE_TONE = Qt.ItemDataRole.UserRole + 5

FLEX_MIN = 80  # lebar minimum kolom yang melebar (Nama, Dari–Ke); lebih sempit dari ini tabel menggulir
INPUT_PAD = 7  # jarak teks dari tepi kotak isian: padding 6 px + garis tepi 1 px (rancangan: .tc .ce)
CELL_PAD = 8  # padding sel (rancangan: .tc)


def head_font():
    """Huruf kepala kolom (rancangan: .th)."""
    return sans(10.5, 700, spacing_em=0.06)


def numeric_font(text: str, avail: float):
    """Huruf mono untuk angka, dikecilkan bertahap bila tidak muat.

    Angka yang dipotong ("133,8" tampil "13…") mudah terbaca sebagai nilai lain, jadi pemotongan baru terjadi
    bila 9,5 px pun tidak cukup.
    """
    f = mono(12.5, 500)
    for px in (12.5, 11.5, 10.5, 9.5):
        f = mono(px, 500)
        if tw(f, text) <= avail:
            break
    return f


class TableModel(QAbstractTableModel):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        self.kind = state.tbl
        self.rows: list = []
        self.ctx = state.ctx()
        self.cols = table_cols(self.kind, COLS[self.kind], self.ctx.res)
        self.reload()

    # ---- isi
    def reload(self) -> None:
        self.beginResetModel()
        st = self.state
        self.kind = st.tbl
        self.ctx = st.ctx()
        self.cols = table_cols(self.kind, COLS[self.kind], self.ctx.res)  # kolom hasil hanya bila hasil masih sah
        col = next((c for c in self.cols if c.key == st.sort_key), self.cols[0])
        items = list(self.doc.net.collection(self.kind))
        items.sort(key=lambda e: cell_sort_key(self.kind, col, e, self.ctx), reverse=st.sort_dir < 0)
        self.rows = items
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):  # noqa: N802
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):  # noqa: N802
        return 0 if parent.isValid() else len(self.cols)

    def flags(self, index):
        f = Qt.ItemFlag.ItemIsEnabled
        if index.isValid() and self.cols[index.column()].t in ("in", "inn"):
            f |= Qt.ItemFlag.ItemIsEditable
        return f

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        e, col = self.rows[index.row()], self.cols[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return cell_text(self.kind, col, e, self.ctx)
        if role == Qt.ItemDataRole.EditRole:
            return cell_edit_text(col, e)
        if role == ROLE_BAD:
            return cell_bad(col, e)
        if role == ROLE_STATUS:
            return status_of(self.kind, e, self.ctx)
        if role == ROLE_TONE:
            return cell_tone(col, e, self.ctx)
        if role == ROLE_COL:
            return col
        if role == ROLE_ID:
            return e.id
        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):  # noqa: N802
        if role != Qt.ItemDataRole.EditRole or not index.isValid():
            return False
        e, col = self.rows[index.row()], self.cols[index.column()]
        self.doc.edit_field(self.kind, e.id, col.key, col.header, str(value), col.t == "in", col.d)
        return True


class CellDelegate(QStyledItemDelegate):
    def __init__(self, view: "TableView"):
        super().__init__(view)
        self.view = view

    def sizeHint(self, option, index):  # noqa: N802
        return QSize(60, 32)

    def paint(self, painter, option, index):
        pal = theme.p
        m: TableModel = index.model()
        col = index.data(ROLE_COL)
        e_id = index.data(ROLE_ID)
        p = painter
        p.save()
        p.setRenderHint(p.RenderHint.Antialiasing, True)
        r = QRectF(option.rect)
        sel = self.view.doc.selection
        on = bool(sel) and sel[0] == m.kind and sel[1] == e_id
        hover = self.view.hover_row == index.row()
        if on:
            p.fillRect(r, QColor(pal["selection"]))
            if index.column() == 0:
                p.fillRect(QRectF(r.left(), r.top(), 2, r.height()), QColor(pal["grid-blue"]))
        elif hover:
            p.fillRect(r, QColor(pal["surface-sunken"]))
        p.fillRect(QRectF(r.left(), r.bottom() - 1, r.width(), 1), QColor(pal["line"]))
        txt = index.data(Qt.ItemDataRole.DisplayRole)
        inner = r.adjusted(CELL_PAD, 0, -CELL_PAD, -1)
        if col.t in ("in", "inn"):
            bad = index.data(ROLE_BAD)
            ib = QRectF(inner.left(), r.top() + 4, inner.width(), 24)
            box(p, ib, 4, pal["alarm-bg"] if bad else pal["surface-raised"], pal["alarm-fill"] if bad else pal["line-strong"], 1)
            f, avail = self.text_metrics(col, txt, r.width())
            al = (AL.AlignRight if col.t == "inn" else AL.AlignLeft) | AL.AlignVCenter
            text_at(p, ib.adjusted(INPUT_PAD, 0, -INPUT_PAD, 0), elide(f, txt, avail), f, pal["ink-strong"], al)
        elif col.t == "st":
            st = index.data(ROLE_STATUS)
            draw_badge(p, inner.left(), r.top() + 15.5, STATUS_BADGE[st], STATUS_TEXT[st], "sm")
        else:
            f, avail = self.text_metrics(col, txt, r.width())
            al = (AL.AlignRight if col.t == "n" else AL.AlignLeft) | AL.AlignVCenter
            tone = index.data(ROLE_TONE)  # sel hasil di luar batas: teks berwarna, dan bertanda ▲ atau ✖ pada isinya
            ink = pal["ink-strong"] if tone in (None, "ok") else pal[f"{tone}-ink"]
            text_at(p, QRectF(inner.left(), r.top(), inner.width(), r.height() - 1), elide(f, txt, avail), f, ink, al)
        p.restore()

    @staticmethod
    def text_metrics(col, txt: str, cell_w: float) -> tuple:
        """Huruf dan lebar tersedia untuk teks sel; dipakai menggambar dan menentukan perlu-tidaknya tooltip."""
        avail = cell_w - 2 * CELL_PAD - (2 * INPUT_PAD if col.t in ("in", "inn") else 0)
        f = numeric_font(txt, avail) if col.t in ("n", "inn") else sans(12.5, 500)
        return f, avail

    def helpEvent(self, event, view, option, index):  # noqa: N802
        """Tooltip berisi teks lengkap, hanya bila teks sel terpotong (misalnya nama panjang pada kolom sempit)."""
        if event.type() == QEvent.Type.ToolTip and index.isValid():
            col = index.data(ROLE_COL)
            txt = index.data(Qt.ItemDataRole.DisplayRole)
            if col is not None and col.t != "st" and txt:
                f, avail = self.text_metrics(col, txt, option.rect.width())
                if tw(f, txt) > avail:
                    QToolTip.showText(event.globalPos(), txt, view)
                    return True
            QToolTip.hideText()
            return True
        return super().helpEvent(event, view, option, index)

    def createEditor(self, parent, option, index):  # noqa: N802
        col = index.data(ROLE_COL)
        ed = LineInput("", "num" if col.t == "inn" else "tx", None, parent)
        ed.setFixedWidth(16777215)
        ed.setMinimumWidth(10)
        ed.setFixedHeight(24)
        return ed

    def setEditorData(self, editor, index):  # noqa: N802
        editor.setText(index.data(Qt.ItemDataRole.EditRole))
        editor.selectAll()

    def setModelData(self, editor, model, index):  # noqa: N802
        model.setData(index, editor.text(), Qt.ItemDataRole.EditRole)

    def updateEditorGeometry(self, editor, option, index):  # noqa: N802
        r = option.rect
        editor.setGeometry(r.left() + CELL_PAD, r.top() + 4, r.width() - 2 * CELL_PAD, 24)


class SortHeader(QHeaderView):
    def __init__(self, view: "TableView"):
        super().__init__(Qt.Orientation.Horizontal, view)
        self.view = view
        self.setSectionsClickable(True)
        self.setHighlightSections(False)
        self.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.setFixedHeight(31)  # .th: tinggi 30 + garis bawah 1 px
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStretchLastSection(False)

    def paintSection(self, painter, rect, logical):  # noqa: N802
        pal = theme.p
        p = painter
        p.save()
        p.setRenderHint(p.RenderHint.TextAntialiasing, True)
        r = QRectF(rect)
        p.fillRect(r, QColor(pal["surface-sunken"]))
        p.fillRect(QRectF(r.left(), r.bottom() - 1, r.width(), 1), QColor(pal["line"]))
        cols = self.view.model().cols
        if 0 <= logical < len(cols):
            col = cols[logical]
            st = self.view.state
            on = col.key == st.sort_key
            head = col.header + ((" ▲" if st.sort_dir > 0 else " ▼") if on else "")
            f = head_font()
            al = (AL.AlignRight if col.t in ("n", "inn") else AL.AlignLeft) | AL.AlignVCenter
            text_at(p, QRectF(r.left() + 8, r.top(), r.width() - 16, r.height() - 1), elide(f, head.upper(), r.width() - 16), f, pal["grid-blue"] if on else pal["ink-muted"], al)
        p.restore()


class TableView(QTableView):
    def __init__(self, doc: Document, state: UiState, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        self.hover_row = -1
        self._min_w: list = []  # lebar minimum tiap kolom tetap; diukur ulang pada reload()
        self._model = TableModel(doc, state, self)
        self.setModel(self._model)
        self.setHorizontalHeader(SortHeader(self))
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(32)
        self.setItemDelegate(CellDelegate(self))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setShowGrid(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.viewport().setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.horizontalHeader().sectionClicked.connect(self._on_header)
        self.clicked.connect(self._on_clicked)
        theme.changed.connect(self._on_theme)
        self._min_w = self._measure_min_widths()

    def _on_theme(self, _n=None):
        self.viewport().update()
        self.horizontalHeader().viewport().update()

    # ---- bawaan: lebar kolom
    def _measure_min_widths(self) -> list:
        """Lebar minimum kolom tetap: kepala dengan penanda urut, isi terlebar, atau lencana status terlebar.

        Diukur dengan huruf yang sebenarnya dipakai, bukan angka tetap, sehingga tetap benar bila metrik huruf
        berbeda antarplatform. Kolom yang melebar tidak diukur (0).
        """
        m = self._model
        head_f = head_font()
        badge = max(badge_width(STATUS_BADGE[s], STATUS_TEXT[s], "sm") for s in STATUS_TEXT)
        out = []
        for c in m.cols:
            if not c.width:
                out.append(0)
                continue
            need = tw(head_f, (c.header + " ▲").upper()) + 2 * CELL_PAD
            if c.t == "st":
                need = max(need, badge + CELL_PAD)
            else:
                f = sans(12.5, 500) if c.t in ("tx", "in") else mono(12.5, 500)
                pad = 2 * (CELL_PAD + INPUT_PAD) if c.t in ("in", "inn") else 2 * CELL_PAD
                for e in m.rows:
                    need = max(need, tw(f, cell_text(m.kind, c, e, m.ctx)) + pad)
            out.append(int(math.ceil(need)))
        return out

    def apply_widths(self) -> None:
        """Bagi lebar: kolom tetap memakai lebar rancangan, kolom melebar mengisi sisanya.

        Bila jendela terlalu sempit, kolom tetap menyusut satu piksel demi satu piksel (bergiliran) sampai batas
        minimumnya sebelum tabel mulai menggulir horizontal. Tanpa ini, selisih beberapa piksel saja sudah
        memunculkan bilah gulir.
        """
        cols = self._model.cols
        w = max(self.viewport().width(), 200)
        flex = [i for i, c in enumerate(cols) if not c.width]
        widths = [c.width or 0 for c in cols]
        floor = self._min_w if len(self._min_w) == len(cols) else widths
        deficit = sum(widths) + FLEX_MIN * len(flex) - w
        while deficit > 0:
            moved = False
            for i, c in enumerate(cols):
                if deficit > 0 and c.width and widths[i] > floor[i]:
                    widths[i] -= 1
                    deficit -= 1
                    moved = True
            if not moved:
                break
        total = sum(cols[i].weight for i in flex) or 1.0
        rest = max(float(FLEX_MIN * len(flex)), w - sum(widths))
        h = self.horizontalHeader()
        for i, c in enumerate(cols):
            h.resizeSection(i, int(widths[i] if c.width else rest * c.weight / total))

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self.apply_widths()

    def reload(self) -> None:
        self.closePersistentEditor(self.currentIndex()) if self.currentIndex().isValid() else None
        self._model.reload()
        self._min_w = self._measure_min_widths()
        self.apply_widths()
        self.horizontalHeader().viewport().update()

    # ---- interaksi
    def _on_header(self, logical: int) -> None:
        self.state.sort_by(self._model.cols[logical].key)

    def _on_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        e_id = index.data(ROLE_ID)
        self.state.select_el(self._model.kind, e_id)
        if self._model.cols[index.column()].t in ("in", "inn"):
            self.edit(index)

    def mouseMoveEvent(self, e):  # noqa: N802
        row = self.rowAt(int(e.position().y()))
        if row != self.hover_row:
            self.hover_row = row
            self.viewport().update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        if self.hover_row != -1:
            self.hover_row = -1
            self.viewport().update()
        super().leaveEvent(e)

    def selection_changed(self) -> None:
        self.viewport().update()

    def event(self, e):
        if e.type() == QEvent.Type.PaletteChange:
            self.viewport().update()
        return super().event(e)


"""Panel kiri: palet alat gambar dan pohon model jaringan dengan pencarian."""
from __future__ import annotations

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRectF, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QFrame, QGridLayout, QListView, QStyledItemDelegate, QVBoxLayout, QWidget

from ..core.document import Document
from ..core.viewmodel import tree_groups
from .resources import mono, sans
from .state import TOOL, TOOLS, UiState
from .theme import theme
from .widgets import HLine, Label, LineInput, Panel, ToolButton, elide, text_at, tw

AL = Qt.AlignmentFlag
ROLE_ROW = Qt.ItemDataRole.UserRole + 1


class TreeModel(QAbstractListModel):
    """Baris datar: kepala kelompok dan daun elemen, sesuai pohon model prototipe."""

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        self.rows: list = []
        self.reload()

    def reload(self) -> None:
        st = self.state
        q = st.query.strip()
        rows = []
        for kind, name, leaves in tree_groups(self.doc.net, st.ctx(), st.query):
            open_ = (len(leaves) > 0) if q else st.open[kind]
            rows.append(("group", kind, name, len(leaves), open_))
            if open_:
                for lf in leaves:
                    rows.append(("leaf", kind, lf))
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):  # noqa: N802
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role == ROLE_ROW:
            return self.rows[index.row()]
        return None


class TreeDelegate(QStyledItemDelegate):
    def __init__(self, view: "TreeView"):
        super().__init__(view)
        self.view = view

    def sizeHint(self, option, index):  # noqa: N802
        row = index.data(ROLE_ROW)
        return QSize(100, 30 if row[0] == "group" else 28)

    def paint(self, painter, option, index):
        row = index.data(ROLE_ROW)
        pal = theme.p
        p = painter
        p.save()
        p.setRenderHint(p.RenderHint.Antialiasing, True)
        r = QRectF(option.rect)
        if row[0] == "group":
            _t, _kind, name, n, open_ = row
            p.fillRect(r, QColor(pal["surface-sunken"]))
            p.fillRect(QRectF(r.left(), r.bottom() - 0.0, r.width(), 1), QColor(pal["line"]))
            text_at(p, QRectF(r.left() + 16, r.top(), 12, r.height()), "▾" if open_ else "▸", sans(10, 700), pal["ink-muted"])
            f = sans(11, 700, spacing_em=0.08)
            text_at(p, QRectF(r.left() + 16 + 18, r.top(), r.width() - 70, r.height()), name.upper(), f, pal["ink-muted"])
            text_at(p, QRectF(r.left(), r.top(), r.width() - 16, r.height()), str(n), mono(11, 600), pal["ink-muted"], AL.AlignRight | AL.AlignVCenter)
        else:
            _t, _kind, lf = row
            sel = self.view.doc.selection
            on = bool(sel) and sel[0] == lf.kind and sel[1] == lf.id
            hover = self.view.hover_row == index.row()
            if on:
                p.fillRect(r, QColor(pal["selection"]))
                p.fillRect(QRectF(r.left(), r.top(), 2, r.height()), QColor(pal["grid-blue"]))
            elif hover:
                p.fillRect(r, QColor(pal["surface-sunken"]))
            mark = "✖" if lf.status == "alarm" else ("▲" if lf.status == "caution" else "")
            if mark:
                col = pal["alarm-fill"] if lf.status == "alarm" else pal["caution-ink"]
                text_at(p, QRectF(r.left() + 14, r.top(), 12, r.height()), mark, sans(11, 400), col, AL.AlignCenter)
            f = sans(12.5, 700 if on else 400, italic=lf.planned)
            tagf = mono(11, 500)
            tag_w = tw(tagf, lf.tag)
            tx = r.left() + 14 + 12 + 6
            avail = r.right() - 16 - tag_w - 6 - tx
            ink = pal["ink-strong"] if on else (pal["ink-muted"] if lf.planned else pal["ink"])
            text_at(p, QRectF(tx, r.top(), avail, r.height()), elide(f, lf.text, avail), f, ink)
            text_at(p, QRectF(r.right() - 16 - tag_w, r.top(), tag_w + 2, r.height()), lf.tag, tagf, pal["ink-muted"])
        p.restore()


class TreeView(QListView):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        self.hover_row = -1
        self._model = TreeModel(doc, state, self)
        self.setModel(self._model)
        self.setItemDelegate(TreeDelegate(self))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.viewport().setAutoFillBackground(False)
        self.setUniformItemSizes(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self._on_click)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.viewport().update()

    def reload(self) -> None:
        self._model.reload()

    def _on_click(self, index) -> None:
        row = index.data(ROLE_ROW)
        if row is None:
            return
        if row[0] == "group":
            if not self.state.query.strip():
                self.state.toggle_group(row[1])
        else:
            self.state.select_el(row[1], row[2].id)

    def mouseMoveEvent(self, e):  # noqa: N802
        r = self.indexAt(e.position().toPoint()).row()
        if r != self.hover_row:
            self.hover_row = r
            self.viewport().update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        self.hover_row = -1
        self.viewport().update()
        super().leaveEvent(e)


class LeftPanel(Panel):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__("r", parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(16, 12, 16, 8)
        hl.addWidget(Label("Alat gambar", "overline", lh=19))
        lay.addWidget(head)

        grid_host = QWidget()
        gl = QGridLayout(grid_host)
        gl.setContentsMargins(16, 0, 16, 8)
        gl.setHorizontalSpacing(6)
        gl.setVerticalSpacing(6)
        self.tool_btns: dict = {}
        for i, t in enumerate(TOOLS):
            b = ToolButton(t.key, t.icon, t.name, f"{t.name} ({t.shortcut})")
            b.clicked.connect(lambda _c=False, k=t.key: state.request_tool(k))
            gl.addWidget(b, i // 2, i % 2)
            self.tool_btns[t.key] = b
        lay.addWidget(grid_host)

        hint_host = QWidget()
        hh = QVBoxLayout(hint_host)
        hh.setContentsMargins(16, 0, 16, 10)
        self.hint = Label("", "note", wrap=True)
        self.hint.setMinimumHeight(52)
        self.hint.setAlignment(AL.AlignLeft | AL.AlignTop)
        hh.addWidget(self.hint)
        lay.addWidget(hint_host)

        lay.addWidget(HLine())
        mh = QWidget()
        ml = QVBoxLayout(mh)
        ml.setContentsMargins(16, 10, 16, 6)
        ml.addWidget(Label("Model jaringan", "overline", lh=19))
        lay.addWidget(mh)
        sh = QWidget()
        sl = QVBoxLayout(sh)
        sl.setContentsMargins(16, 0, 16, 8)
        self.search = LineInput("", "tx")
        self.search.setPlaceholderText("Cari kode atau nama")
        self.search.setAccessibleName("Cari elemen model")
        self.search.setFixedWidth(16777215)
        self.search.textChanged.connect(state.set_query)
        sl.addWidget(self.search)
        lay.addWidget(sh)
        lay.addWidget(HLine())
        self.tree = TreeView(doc, state)
        lay.addWidget(self.tree, 1)
        self.refresh_tools()

    def refresh_tools(self) -> None:
        st = self.state
        for k, b in self.tool_btns.items():
            b.setChecked(st.tool == k)
            b.set_off(st.tool_off(k))
        t = TOOL[st.tool]
        self.hint.setText(f"{t.hint} Pintasan: {t.shortcut}.")

    def refresh_tree(self) -> None:
        self.tree.reload()

    def refresh_selection(self) -> None:
        self.tree.viewport().update()


"""Bingkai jendela: header modul, toolbar, bilah status, dan popover Impor/Ekspor."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QVBoxLayout, QWidget

from ..core.constants import VARIANTS
from .resources import logo_path, sans
from .state import VIEWS
from .theme import HEADER, theme
from .widgets import (
    IconButton,
    Label,
    Segmented,
    TextButton,
    VScroll,
    VSep,
    box,
    elide,
    new_painter,
    text_at,
    tw,
)

AL = Qt.AlignmentFlag

MODULES = ("Network", "Planning", "Hybrid", "Analysis", "Distribution", "Isolated", "Feasibility", "Monitoring")
ACTIVE_MODULE = "Network"
DISCLAIMER = "Data sintetis, bukan data resmi. Hasil wajib direview engineer berwenang sebelum dipakai untuk keputusan."
SAMPLE_CONTEXT = "Jaringan transmisi Kalimantan Barat, ilustrasi"


# ------------------------------------------------------------------ header
class HeaderBar(QWidget):
    """Kepala jendela 48 px: logo, daftar modul, konteks model, dan penanda data ilustrasi."""

    moduleClicked = Signal(str)

    LOGO_H = 20

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(48)
        self.context = SAMPLE_CONTEXT
        self.sample = True
        self._logo = QSvgRenderer(str(logo_path("horizontal-reversed")))
        self._rects: dict = {}
        self._hover: Optional[str] = None
        self.setMouseTracking(True)

    def set_context(self, text: str, sample: bool) -> None:
        if (text, sample) != (self.context, self.sample):
            self.context, self.sample = text, sample
            self.update()

    # ---- tata letak
    def _layout(self) -> None:
        self._rects = {}
        ds = self._logo.defaultSize()
        lw = self.LOGO_H * ds.width() / max(1, ds.height())
        x = 20 + lw + 32
        for m in MODULES:
            f = sans(13, 700 if m == ACTIVE_MODULE else 600)
            w = tw(f, m)
            self._rects[m] = QRectF(x, 0, w, 48)
            x += w + 24

    def sizeHint(self):
        return QSize(900, 48)

    # jarak antara daftar modul dan teks konteks, tepi kanan, dan jarak penanda ke konteks
    GAP_MODULES, PAD_RIGHT, GAP_MARK = 24, 20, 12

    def _mark_width(self) -> float:
        return tw(sans(10, 700, spacing_em=0.12), "DATA ILUSTRASI") + 12 + 2

    def required_width(self) -> float:
        """Lebar minimum agar daftar modul, teks konteks utuh, dan penanda muat berdampingan tanpa terpotong."""
        self._layout()
        end = max(r.right() for r in self._rects.values())
        mark = (self.GAP_MARK + self._mark_width()) if self.sample else 0.0
        return end + self.GAP_MODULES + tw(sans(12, 600), self.context) + 2 + mark + self.PAD_RIGHT

    def paintEvent(self, _e):
        self._layout()
        p = new_painter(self)
        p.fillRect(self.rect(), QColor(HEADER["bg"]))
        ds = self._logo.defaultSize()
        lw = self.LOGO_H * ds.width() / max(1, ds.height())
        self._logo.render(p, QRectF(20, (48 - self.LOGO_H) / 2, lw, self.LOGO_H))
        for m, r in self._rects.items():
            on = m == ACTIVE_MODULE
            f = sans(13, 700 if on else 600)
            col = "#FFFFFF" if (on or m == self._hover) else HEADER["muted"]
            text_at(p, QRectF(r.left(), 0, r.width() + 2, 47), m, f, col)
            if on:
                # Garis bawah 2 px pada rancangan menjorok 1 px ke baris di bawahnya dan tertutup bilah alat,
                # sehingga yang tampak hanya 1 px di baris terakhir kepala jendela.
                p.fillRect(QRectF(r.left(), 47, r.width(), 1), QColor(HEADER["accent"]))
        # sisi kanan: konteks dan penanda
        mf = sans(10, 700, spacing_em=0.12)
        mark = "DATA ILUSTRASI"
        mw = self._mark_width()
        x = self.width() - self.PAD_RIGHT
        if self.sample:
            r = QRectF(x - mw, (48 - 20) / 2, mw, 20)
            box(p, r, 4, None, HEADER["line"], 1)
            text_at(p, r, mark, mf, HEADER["ink"], AL.AlignCenter)
            x -= mw + self.GAP_MARK
        cf = sans(12, 600)
        # konteks memakai judul dokumen yang diimpor (data pengguna): dipotong agar tidak menimpa daftar modul
        avail = x - (max(r.right() for r in self._rects.values()) + self.GAP_MODULES)
        if avail >= 40:
            text = elide(cf, self.context, avail - 2)
            cw = tw(cf, text) + 2
            text_at(p, QRectF(x - cw, 0, cw, 48), text, cf, HEADER["ink"], AL.AlignRight | AL.AlignVCenter)

    def _at(self, pos) -> Optional[str]:
        for m, r in self._rects.items():
            if r.left() <= pos.x() <= r.right():
                return m
        return None

    def mouseMoveEvent(self, e):
        m = self._at(e.position())
        if m != self._hover:
            self._hover = m
            self.setCursor(Qt.CursorShape.PointingHandCursor if m else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, _e):
        self._hover = None
        self.update()

    def mouseReleaseEvent(self, e):
        m = self._at(e.position())
        if m and e.button() == Qt.MouseButton.LeftButton:
            self.moduleClicked.emit(m)


# ------------------------------------------------------------------ toolbar
class Toolbar(QWidget):
    """Toolbar 44 px: simpan, tampilan, varian, urungkan/ulangi, validasi, impor, ekspor, tema."""

    saveClicked = Signal()
    viewChanged = Signal(str)
    variantChanged = Signal(int)
    undoClicked = Signal()
    redoClicked = Signal()
    validateClicked = Signal()
    importClicked = Signal()
    exportClicked = Signal()
    themeClicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(44)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(4)
        self.save = IconButton("save", "Simpan (Ctrl+S)")
        self.save.clicked.connect(lambda: self.saveClicked.emit())
        self.views = Segmented([(k, t, i) for k, t, i in VIEWS], "skema")
        self.views.selected.connect(self.viewChanged)
        self.variants = Segmented([(str(y), n, None) for y, n in VARIANTS], str(VARIANTS[0][0]))
        self.variants.selected.connect(lambda k: self.variantChanged.emit(int(k)))
        self.undo = IconButton("undo", "Urungkan (Ctrl+Z)")
        self.redo = IconButton("redo", "Ulangi (Ctrl+Y)")
        self.undo.clicked.connect(lambda: self.undoClicked.emit())
        self.redo.clicked.connect(lambda: self.redoClicked.emit())
        self.validate = TextButton("Validasi", "validate", "secondary")
        self.validate.clicked.connect(lambda: self.validateClicked.emit())
        self.btn_import = TextButton("Impor", "import", "secondary")
        self.btn_export = TextButton("Ekspor", "export", "secondary")
        self.btn_import.clicked.connect(lambda: self.importClicked.emit())
        self.btn_export.clicked.connect(lambda: self.exportClicked.emit())
        self.theme_btn = IconButton("theme_dark", "Ganti tema")
        self.theme_btn.clicked.connect(lambda: self.themeClicked.emit())
        lay.addWidget(self.save)
        lay.addWidget(VSep())
        lay.addWidget(self.views)
        lay.addWidget(VSep())
        lay.addWidget(self.variants)
        lay.addWidget(VSep())
        lay.addWidget(self.undo)
        lay.addWidget(self.redo)
        lay.addStretch(1)
        lay.addSpacing(4)
        lay.addWidget(self.validate)
        lay.addSpacing(4)
        lay.addWidget(self.btn_import)
        lay.addSpacing(4)
        lay.addWidget(self.btn_export)
        lay.addWidget(VSep())
        lay.addWidget(self.theme_btn)
        self._val = ("Valid", "Valid", "ok")  # (teks lengkap, teks ringkas, nada) lencana validasi
        self._val_shown = None
        self._laid_out = False
        theme.changed.connect(self._on_theme)
        self._on_theme()

    def _on_theme(self, _n=None):
        # ikon menunjukkan tema tujuan, sesuai prototipe: gelap di tema terang dan sebaliknya
        self.theme_btn.set_icon("theme_light" if theme.dark else "theme_dark")
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        pal = theme.p
        p.fillRect(self.rect(), QColor(pal["surface-raised"]))
        p.fillRect(QRectF(0, self.height() - 1, self.width(), 1), QColor(pal["line"]))

    def set_view(self, key: str) -> None:
        self.views.set_current(key)

    def set_year(self, year: int) -> None:
        self.variants.set_current(str(year))

    def set_history(self, can_undo: bool, can_redo: bool) -> None:
        self.undo.setEnabled(can_undo)
        self.redo.setEnabled(can_redo)

    def set_validation(self, n_alarm: int, n_caution: int) -> None:
        if n_alarm:
            self._val = (f"{n_alarm} galat", str(n_alarm), "al")
        elif n_caution:
            self._val = (f"{n_caution} peringatan", str(n_caution), "ca")
        else:
            self._val = ("Valid", "Valid", "ok")
        self._apply_validation()

    def full_width_needed(self) -> int:
        """Lebar minimum toolbar bila lencana validasi memakai teks lengkap."""
        v = self.validate
        return self.layout().minimumSize().width() - v.width() + v.width_with_badge(self._val[0])

    def _apply_validation(self) -> None:
        """Teks lengkap ("3 peringatan") bila toolbar cukup lebar; hanya angkanya bila sempit.

        Semua isi toolbar berukuran tetap, sehingga di bawah lebar minimumnya Qt menyempitkan kelompok tombol
        dan ujungnya terpotong. Lencana adalah satu-satunya bagian yang dapat diringkas tanpa kehilangan arti:
        angka dan warnanya tetap ada, teks lengkap muncul sebagai tooltip.
        """
        full, short, tone = self._val
        compact = self._laid_out and self.width() < self.full_width_needed()
        shown = (short if compact else full, tone)
        if shown != self._val_shown:
            self._val_shown = shown
            self.validate.set_badge(*shown)
            self.validate.setToolTip(full if compact else "")

    def resizeEvent(self, e):  # noqa: N802 (nama Qt)
        super().resizeEvent(e)
        self._laid_out = True
        self._apply_validation()


# ------------------------------------------------------------------ bilah status
class StatusBar(QWidget):
    """Footer 28 px: waktu simpan, pesan terbaru, dan pernyataan data sintetis."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(28)
        self.saved = ""
        self.message = ""
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def set_state(self, saved: str, message: str) -> None:
        """`saved`: teks sisi kiri yang sudah jadi, misalnya 'Disimpan 14:02' atau 'Belum disimpan'."""
        if (saved, message) != (self.saved, self.message):
            self.saved, self.message = saved, message
            self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(pal["surface-sunken"]))
        p.fillRect(QRectF(0, 0, w, 1), QColor(pal["line"]))
        f, fb = sans(12, 400), sans(12, 600)
        x = 16.0
        left = self.saved
        text_at(p, QRectF(x, 0, tw(f, left) + 2, h), left, f, pal["ink-muted"])
        x += tw(f, left) + 16
        right_w = tw(f, DISCLAIMER) + 2
        avail_msg = max(40.0, w - 16 - right_w - 16 - x)
        msg = elide(fb, self.message, avail_msg)
        text_at(p, QRectF(x, 0, avail_msg, h), msg, fb, pal["ink-strong"])
        text_at(p, QRectF(w - 16 - right_w, 0, right_w, h), DISCLAIMER, f, pal["ink-muted"], AL.AlignRight | AL.AlignVCenter)


# ------------------------------------------------------------------ popover
class _PopRow(QAbstractButton):
    def __init__(self, title: str, sub: str, available: bool, parent=None):
        super().__init__(parent)
        self.title, self.sub, self.available = title, sub, available
        self._hover = False
        self.setFixedHeight(46)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        if self._hover:
            p.fillRect(r, QColor(pal["surface-sunken"]))
        p.fillRect(QRectF(0, r.height() - 1, r.width(), 1), QColor(pal["line"]))
        f1, f2 = sans(12.5, 600), sans(12, 400)
        w = r.width() - 28
        text_at(p, QRectF(14, 7, w, 18), elide(f1, self.title, w), f1, pal["ink-strong"] if self.available else pal["ink-muted"])
        text_at(p, QRectF(14, 25, w, 17), elide(f2, self.sub, w), f2, pal["ink-muted"])


class Popover(QWidget):
    """Kartu apung (.tip) untuk daftar format impor atau ekspor.

    Tingginya mengikuti jumlah baris, dibatasi `set_max_height` (ruang di kolom tengah); baris yang tidak muat
    dapat digulir, judul tetap di atas.
    """

    closed = Signal()
    picked = Signal(str, int)  # (impor|ekspor, indeks baris)

    WIDTH = 360

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.mode = ""
        self.setFixedWidth(self.WIDTH)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(1, 1, 1, 1)
        self.lay.setSpacing(0)
        self.head = QWidget()
        hl = QHBoxLayout(self.head)
        hl.setContentsMargins(14, 8, 8, 8)
        self.title = Label("", "strong")
        hl.addWidget(self.title)
        hl.addStretch(1)
        self.close_btn = IconButton("close", "Tutup", size=26, icon_px=14)
        self.close_btn.clicked.connect(lambda: self.closed.emit())
        hl.addWidget(self.close_btn)
        self.lay.addWidget(self.head)
        self.scroll = VScroll()
        self.lay.addWidget(self.scroll)
        self._rows: list = []
        self._natural = 0      # tinggi tanpa batas: judul dan semua baris
        self._max_h: Optional[int] = None
        self.hide()
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def show_rows(self, mode: str, title: str, rows: list) -> None:
        """rows = [(judul, keterangan, tersedia)]."""
        for r in self._rows:
            self.scroll.lay.removeWidget(r)
            r.setParent(None)
            r.deleteLater()
        self._rows = []
        self.mode = mode
        self.title.setText(title)
        for i, (t, s, ok) in enumerate(rows):
            r = _PopRow(t, s, ok)
            r.clicked.connect(lambda _c=False, ix=i: self.picked.emit(self.mode, ix))
            self.scroll.lay.addWidget(r)
            # Anak yang ditambahkan ke induk yang sedang terlihat baru ditampilkan pada putaran
            # event berikutnya, dan sampai saat itu tata letak menganggapnya kosong. Tanpa
            # show() eksplisit, tinggi yang diukur di bawah hanya judul (44 px) ketika popup
            # Impor langsung diganti popup Ekspor.
            r.show()
            self._rows.append(r)
        for lay in (self.scroll.lay, self.lay):
            lay.invalidate()
            lay.activate()
        m = self.lay.contentsMargins()
        self._natural = (m.top() + m.bottom() + self.head.sizeHint().height()
                         + self.scroll.lay.totalSizeHint().height())
        self._fit()
        self.scroll.verticalScrollBar().setValue(0)
        self.show()
        self.raise_()

    def set_max_height(self, h: Optional[int]) -> None:
        """Batas tinggi kartu (None: tanpa batas); baris yang tidak muat dapat digulir."""
        self._max_h = h
        self._fit()

    def _fit(self) -> None:
        if not self._natural:   # belum ada baris
            return
        h = self._natural if self._max_h is None else max(self.head.sizeHint().height() + 2, min(self._natural, self._max_h))
        self.setFixedHeight(h)

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        box(p, r, 8, pal["surface-raised"], pal["line-strong"], 1)
        p.fillRect(QRectF(1, self.head.height(), self.width() - 2, 1), QColor(pal["line"]))


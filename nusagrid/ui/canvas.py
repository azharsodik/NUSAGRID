"""Kanvas gambar bersama (diagram satu garis dan peta): tampilan, latar titik, dan butir gambar.

Butir gambar membaca warna dari tema saat dibuat; kanvas dibangun ulang saat tema, model, atau
pilihan berubah, jadi butir tidak perlu menyimpan referensi ke tema.
"""
from __future__ import annotations

import math
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QGraphicsView

from ..engine.overlay import MARK  # noqa: F401  tanda status pada label diagram dan peta (dipakai geomap)
from .polyline import clip_t
from .resources import _dpi, mono
from .theme import theme

AL = Qt.AlignmentFlag

KV_TOKEN = {500: "kv-500", 275: "kv-275", 150: "kv-150", 70: "kv-70", 20: "kv-20"}


def kv_color(kv: float) -> str:
    """Warna menurut kelas tegangan terdekat (jarak relatif |log(kv/k)|); kV di bawah 1 memakai warna tegangan rendah."""
    if not kv or kv < 1:
        return theme.p["kv-lv"]
    k = min(KV_TOKEN, key=lambda c: abs(math.log(kv / c)))
    return theme.p[KV_TOKEN[k]]


def dash_for(width: float) -> list:
    """Pola putus-putus setara border dashed Chrome (satuan = tebal pena)."""
    return [2.0, 1.0] if width >= 3 else [3.0, 2.0]


def make_pen(color, width: float, dashed: bool = False, flat: bool = True) -> QPen:
    pen = QPen(QColor(color), width)
    pen.setCapStyle(Qt.PenCapStyle.FlatCap if flat else Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    if dashed:
        pen.setDashPattern(dash_for(width))
    return pen


def clip_segment(p: tuple, r: tuple, rect: QRectF) -> Optional[tuple]:
    """Bagian ruas p-r di dalam `rect` (Liang-Barsky, polyline.clip_t), atau None bila ruas tidak menyentuhnya."""
    ts = clip_t(p, r, rect)
    if ts is None:
        return None
    dx, dy = r[0] - p[0], r[1] - p[1]
    t0, t1 = ts
    return (p[0] + dx * t0, p[1] + dy * t0), (p[0] + dx * t1, p[1] + dy * t1)


# ------------------------------------------------------------------ butir dasar
_CURSORS: dict = {}


def _cursor(shape: Qt.CursorShape) -> QCursor:
    """QCursor bersama per bentuk: kanvas besar membuat ribuan butir per bangun ulang, dan membuat QCursor dari
    bentuknya untuk tiap butir terukur sekitar tiga kali lebih lambat."""
    c = _CURSORS.get(shape)
    if c is None:
        c = _CURSORS[shape] = QCursor(shape)
    return c


def status_tone(status) -> str:
    """Nada label (ChipItem.tone) untuk status hasil: sama pada diagram dan peta."""
    return "al" if status == "alarm" else ("ca" if status == "caution" else "")


def result_line_color(status, base: str) -> str:
    """Warna garis saluran berhasil: warna status bila waspada atau galat, selain itu warna dasarnya (tegangan)."""
    pal = theme.p
    return pal["alarm-fill"] if status == "alarm" else (pal["caution-fill"] if status == "caution" else base)


_CHIP_FONTS: dict = {}  # dpi -> (QFont, QFontMetricsF, {teks: lebar})
_CHIP_WIDTHS_MAX = 50_000  # cache lebar dikosongkan bila model sangat besar atau sering berganti


def chip_font_metrics(text: str, dpi: Optional[float] = None):
    """Font label (.chp) dan lebar teksnya, dipakai bersama semua label: membuat QFont dan mengukur teks untuk tiap
    label adalah bagian terbesar biaya label pada bangun ulang peta 2.000 GI. Font tidak pernah diubah setelah dibuat,
    jadi aman dibagi; kuncinya DPI layar utama, sama dengan `qfont` (`dpi` boleh diberikan pemanggil yang mengukur
    ribuan label sekaligus)."""
    key = _dpi() if dpi is None else dpi
    entry = _CHIP_FONTS.get(key)
    if entry is None:
        font = mono(11, 600)
        entry = _CHIP_FONTS[key] = (font, QFontMetricsF(font), {})
    font, fm, widths = entry
    w = widths.get(text)
    if w is None:
        if len(widths) >= _CHIP_WIDTHS_MAX:
            widths.clear()
        w = widths[text] = fm.horizontalAdvance(text)
    return font, w


class PickItem(QGraphicsItem):
    """Butir yang dapat dipilih: menekan tombol kiri memanggil on_pick(jenis, id)."""

    def __init__(self, kind: str, ident: str, on_pick: Optional[Callable] = None):
        super().__init__()
        self.kind, self.ident, self.on_pick = kind, ident, on_pick
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setCursor(_cursor(Qt.CursorShape.PointingHandCursor))

    def mousePressEvent(self, e):  # noqa: N802
        e.accept()
        if self.on_pick is not None:
            self.on_pick(self.kind, self.ident)


class PolyItem(PickItem):
    """Garis lurus bersiku (saluran) dengan halo pilihan dan area klik selebar `pick_px` (bawaan 14 px) di sekitar
    `pick_pts` (bawaan garis itu sendiri)."""

    PICK_PX = 14.0

    def __init__(self, pts, width, color, dashed, selected, kind="line", ident="", on_pick=None, pickable=True,
                 pick_px=PICK_PX, pick_pts=None):
        super().__init__(kind, ident, on_pick)
        self.pts = tuple((float(a), float(b)) for a, b in pts)
        self.path = QPainterPath(QPointF(*pts[0]))
        for q in pts[1:]:
            self.path.lineTo(QPointF(*q))
        self.width, self.color, self.dashed, self.selected = width, color, dashed, selected
        if not pickable:
            self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self.setCursor(_cursor(Qt.CursorShape.ArrowCursor))
        # Area klik dibuat saat pertama dibutuhkan (uji klik, sorot): peta 2.000 GI membuat ribuan saluran per bangun
        # ulang, dan kebanyakan tidak pernah diuji. Kotak batas dihitung dari titik garis tengahnya: goresan selebar w
        # (ujung persegi, sambungan bevel) tidak keluar lebih dari w * sqrt(2) / 2 dari titik-titiknya.
        self._pick_w = max(pick_px, width)
        self._pick_pts = self.pts if pick_pts is None else tuple((float(a), float(b)) for a, b in pick_pts)
        self._shape = None
        m = self._pick_w * 0.75 + 6.0
        xs = [q[0] for q in self._pick_pts]
        ys = [q[1] for q in self._pick_pts]
        self._rect = QRectF(min(xs) - m, min(ys) - m, max(xs) - min(xs) + 2 * m, max(ys) - min(ys) + 2 * m)

    def boundingRect(self):  # noqa: N802
        return self._rect

    def shape(self):
        if self._shape is None:
            st = QPainterPathStroker()
            st.setWidth(self._pick_w)
            area = QPainterPath(QPointF(*self._pick_pts[0]))
            for q in self._pick_pts[1:]:
                area.lineTo(QPointF(*q))
            self._shape = st.createStroke(area)
        return self._shape

    def set_color(self, color: str) -> bool:
        """Ganti warna garis tanpa membuat butir baru (retag hasil); True bila warnanya berubah."""
        if color == self.color:
            return False
        self.color = color
        self.update()
        return True

    def paint(self, p, _o, _w=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self.selected:
            p.setPen(make_pen(theme.p["selection"], 9))
            p.drawPath(self.path)
        p.setPen(make_pen(self.color, self.width, self.dashed))
        p.drawPath(self.path)


class SegmentItem(QGraphicsItem):
    """Potongan garis tanpa interaksi (kaki simbol, sisi trafo). `halo` menandai sorot pilihan di bawah saluran:
    sementara, jadi tidak diperhitungkan penempat label (label tidak bergeser saat saluran dipilih)."""

    def __init__(self, pts, width, color, dashed=False, halo=False):
        super().__init__()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.pts = tuple((float(a), float(b)) for a, b in pts)
        self.path = QPainterPath(QPointF(*pts[0]))
        for q in pts[1:]:
            self.path.lineTo(QPointF(*q))
        self.width, self.color, self.dashed, self.halo = width, color, dashed, halo
        self._rect = self.path.boundingRect().adjusted(-width, -width, width, width)

    def boundingRect(self):  # noqa: N802
        return self._rect

    def paint(self, p, _o, _w=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(make_pen(self.color, self.width, self.dashed))
        p.drawPath(self.path)


class TextItem(QGraphicsItem):
    """Teks kecil (.sv): kotak 70 px, tengah atau rata kiri."""

    def __init__(self, x, y, text, color_key="ink-muted", italic=False, width=70, align="center", px=10, weight=500):
        super().__init__()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setPos(x, y)
        self.text, self.align, self.w = text, align, width
        self.font = mono(px, weight, italic=italic)
        self.color = theme.p[color_key]

    def boundingRect(self):  # noqa: N802
        return QRectF(0, 0, self.w, 16)

    def occupied_rect(self) -> QRectF:
        """Persegi yang benar-benar tertutup teks (kotaknya sendiri lebih lebar), dalam koordinat kanvas."""
        fm = QFontMetricsF(self.font)
        tw = fm.horizontalAdvance(self.text)
        dx = (self.w - tw) / 2 if self.align == "center" else 0.0
        return QRectF(self.x() + dx, self.y(), tw, fm.height())

    def paint(self, p, _o, _w=None):
        p.setFont(self.font)
        p.setPen(QColor(self.color))
        al = AL.AlignHCenter if self.align == "center" else AL.AlignLeft
        p.drawText(self.boundingRect(), int((al | AL.AlignTop).value), self.text)


class ChipItem(PickItem):
    """Label berbingkai (.chp) untuk saluran dan GI. anchor 'center' atau 'tl'."""

    H_DEFAULT = 20.0

    def __init__(self, x, y, text, tone="", planned=False, selected=False, anchor="center", kind="", ident="", on_pick=None, result=False):
        super().__init__(kind, ident, on_pick)
        self.text, self.tone, self.planned, self.selected = text, tone, planned, selected
        self.result = result  # label hasil aliran daya (bukan label model); pembeda untuk pengujian dan penempatan
        self._tip_fn = None  # tooltip yang baru dibentuk saat diminta (retag ribuan label per jam)
        self.font, tw = chip_font_metrics(text)
        self.w = tw + 14
        self.h = self.H_DEFAULT
        if anchor == "center":
            self.setPos(x - self.w / 2, y - self.h / 2)
        else:
            self.setPos(x, y)

    def set_tip_later(self, fn) -> None:
        """Tooltip dibentuk saat pertama diminta (toolTip, atau peristiwa tooltip pada CanvasView): `fn()` memberi
        teksnya, atau `fn` = (fungsi tag, argumen) yang memberi Tag (retag menyetel atribut ini langsung)."""
        self._tip_fn = fn

    def setToolTip(self, text: str) -> None:  # noqa: N802
        self._tip_fn = None
        super().setToolTip(text)

    def toolTip(self) -> str:  # noqa: N802
        src = self._tip_fn
        if src is not None:
            self._tip_fn = None
            super().setToolTip(src[0](*src[1]).tip if isinstance(src, tuple) else src())
        return super().toolTip()

    def show_if(self, visible: bool) -> None:
        """setVisible hanya bila keadaannya berubah."""
        if self.isVisible() != visible:
            self.setVisible(visible)

    def retext(self, text: str, tone: str, dpi: Optional[float] = None) -> None:
        """Ganti teks dan nada label di tempat (retag hasil): lebar dihitung ulang, posisi kiri atas tetap. `dpi`:
        DPI layar utama bila pemanggil sudah membacanya (retag ribuan label)."""
        if text == self.text and tone == self.tone:
            return
        if text != self.text:
            self.font, tw = chip_font_metrics(text, dpi)
            if tw + 14 != self.w:  # font mono: angka lain sepanjang sama tidak mengubah ukuran (indeks adegan tetap)
                self.prepareGeometryChange()
                self.w = tw + 14
        self.text, self.tone = text, tone
        self.update()

    def boundingRect(self):  # noqa: N802
        return QRectF(-3, -3, self.w + 6, self.h + 7)

    def occupied_rect(self) -> QRectF:
        return QRectF(self.x(), self.y(), self.w, self.h)

    def paint(self, p, _o, _w=None):
        pal = theme.p
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(0.5, 0.5, self.w - 1, self.h - 1)
        bg, bd, ink = pal["surface-raised"], pal["line-strong"], pal["ink-strong"]
        if self.tone == "al":
            bg, bd, ink = pal["alarm-bg"], pal["alarm-fill"], pal["alarm-ink"]
        elif self.tone == "ca":
            bg, bd, ink = pal["caution-bg"], pal["caution-fill"], pal["caution-ink"]
        elif self.planned:
            ink = pal["ink-muted"]
        # bayangan tipis (shadow-1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 22 if not theme.dark else 90))
        p.drawRoundedRect(r.translated(0, 1), 4, 4)
        p.setBrush(QColor(bg))
        pen = QPen(QColor(bd), 1)
        if self.planned and not self.tone:
            pen.setDashPattern(dash_for(1))
        p.setPen(pen)
        p.drawRoundedRect(r, 4, 4)
        if self.selected:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(pal["grid-blue"]), 2))
            p.drawRoundedRect(QRectF(-1, -1, self.w + 2, self.h + 2), 5, 5)
        p.setFont(self.font)
        p.setPen(QColor(ink))
        p.drawText(QRectF(0, 0, self.w, self.h), int(AL.AlignCenter.value), self.text)


class BusItem(PickItem):
    """Batang bus (.bb): warna menurut tegangan; rencana, waspada, dan galat berbeda tampilan."""

    H = 18.0

    def __init__(self, b, text, kvtext, state, selected, pending, on_pick):
        super().__init__("bus", b.id, on_pick)
        self.setPos(b.x, b.y)
        self.w, self.kv, self.text, self.kvtext = b.w, b.kv, text, kvtext
        self.state, self.selected, self.pending = state, selected, pending  # state: '', pl, al, ca
        self.font = mono(10, 700)

    def restate(self, text: str, state: str) -> None:
        """Ganti teks dan keadaan batang bus di tempat (retag hasil)."""
        if (text, state) != (self.text, self.state):
            self.text, self.state = text, state
            self.update()

    def boundingRect(self):  # noqa: N802
        return QRectF(-5, -5, self.w + 10, self.H + 10)

    def occupied_rect(self) -> QRectF:
        return QRectF(self.x(), self.y(), self.w, self.H)

    def paint(self, p, _o, _w=None):
        pal = theme.p
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(0, 0, self.w, self.H)
        fill, ink = kv_color(self.kv), "#FFFFFF"
        if self.state == "pl":
            fill, ink = pal["surface-raised"], pal["ink-strong"]
        elif self.state == "al":
            fill, ink = pal["alarm-fill"], "#FFFFFF"
        elif self.state == "ca":
            fill, ink = pal["caution-fill"], pal["caution-ink"]
        if self.selected or self.pending:
            ring = pal["energy-cyan"] if (self.pending and not self.selected) else pal["grid-blue"]
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ring))
            p.drawRoundedRect(r.adjusted(-4, -4, 4, 4), 6, 6)
            p.setBrush(QColor(pal["surface-raised"]))
            p.drawRoundedRect(r.adjusted(-2, -2, 2, 2), 5, 5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(fill))
        p.drawRoundedRect(r, 3, 3)
        if self.state == "pl":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(pal["ink-muted"]), 1.5))
            p.drawRoundedRect(r.adjusted(0.75, 0.75, -0.75, -0.75), 2.5, 2.5)
        p.setFont(self.font)
        p.setPen(QColor(ink))
        p.drawText(r.adjusted(8, 0, -8, 0), int((AL.AlignLeft | AL.AlignVCenter).value), self.text)
        p.drawText(r.adjusted(8, 0, -8, 0), int((AL.AlignRight | AL.AlignVCenter).value), self.kvtext)


class SymbolItem(PickItem):
    """Simbol pembangkit (lingkaran), BESS dan kapasitor (persegi), serta beban (segitiga)."""

    def __init__(self, x, y, shape, letter, color, planned, selected, kind, ident, on_pick):
        super().__init__(kind, ident, on_pick)
        self.setPos(x, y)
        self.shape_, self.letter, self.color = shape, letter, color
        self.planned, self.selected = planned, selected
        self.font = mono(11, 700)

    def boundingRect(self):  # noqa: N802
        return QRectF(-5, -5, 32, 32)

    def occupied_rect(self) -> QRectF:
        return QRectF(self.x(), self.y(), 22, 20 if self.shape_ == "tri" else 22)

    def paint(self, p, _o, _w=None):
        pal = theme.p
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self.planned:
            p.setOpacity(0.85)
        if self.shape_ == "tri":
            tri = QPainterPath()
            tri.moveTo(0, 0)
            tri.lineTo(22, 0)
            tri.lineTo(11, 20)
            tri.closeSubpath()
            if self.selected:
                p.setPen(QPen(QColor(pal["grid-blue"]), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(tri)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal["ink-strong"]))
            p.drawPath(tri)
            p.setOpacity(1.0)
            return
        r = QRectF(0, 0, 22, 22)
        if self.selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal["grid-blue"]))
            if self.shape_ == "circle":
                p.drawEllipse(r.adjusted(-3, -3, 3, 3))
            else:
                p.drawRect(r.adjusted(-3, -3, 3, 3))
        p.setBrush(QColor(pal["surface-raised"]))
        pen = QPen(QColor(self.color), 2)
        if self.planned:
            pen.setDashPattern(dash_for(2))
        p.setPen(pen)
        rin = r.adjusted(1, 1, -1, -1)
        if self.shape_ == "circle":
            p.drawEllipse(rin)
        else:
            p.drawRect(rin)
        p.setFont(self.font)
        p.setPen(QColor(pal["ink-strong"] if self.shape_ == "circle" else self.color))
        p.drawText(r, int(AL.AlignCenter.value), self.letter)
        p.setOpacity(1.0)


class TrafoItem(PickItem):
    """Trafo dua kumparan: dua lingkaran bertepi warna sisi tegangan masing-masing."""

    def __init__(self, cx, cy, vertical, c1, c2, planned, selected, ident, on_pick):
        super().__init__("trafo", ident, on_pick)
        self.vertical, self.c1, self.c2, self.planned, self.selected = vertical, c1, c2, planned, selected
        self.w, self.h = (20.0, 32.0) if vertical else (32.0, 20.0)
        self.setPos(cx - self.w / 2, cy - self.h / 2)

    def boundingRect(self):  # noqa: N802
        return QRectF(-4, -4, self.w + 8, self.h + 8)

    def occupied_rect(self) -> QRectF:
        return QRectF(self.x(), self.y(), self.w, self.h)

    def paint(self, p, _o, _w=None):
        pal = theme.p
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        d = 20.0
        a = QRectF(0, 0, d, d)
        b = QRectF(0, 12, d, d) if self.vertical else QRectF(12, 0, d, d)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for r, col in ((a, self.c1), (b, self.c2)):
            if self.selected:
                p.setPen(QPen(QColor(pal["grid-blue"]), 2))
                p.drawEllipse(r.adjusted(-1, -1, 1, 1))
            pen = QPen(QColor(col), 2)
            if self.planned:
                pen.setDashPattern(dash_for(2))
            p.setPen(pen)
            p.drawEllipse(r.adjusted(1, 1, -1, -1))


class Trafo3Item(PickItem):
    """Trafo tiga belitan: tiga lingkaran bertumpuk (HV di atas, MV kiri bawah, LV kanan bawah) bertepi warna sisi
    tegangan masing-masing. `colors`: (HV, MV, LV). Pusat simbol di (cx, cy)."""

    W, H, D = 32.0, 30.0, 20.0

    def __init__(self, cx, cy, colors: tuple, planned, selected, ident, on_pick):
        super().__init__("trafo3", ident, on_pick)
        self.colors, self.planned, self.selected = tuple(colors), planned, selected
        self.setPos(cx - self.W / 2, cy - self.H / 2)

    def boundingRect(self):  # noqa: N802
        return QRectF(-4, -4, self.W + 8, self.H + 8)

    def occupied_rect(self) -> QRectF:
        return QRectF(self.x(), self.y(), self.W, self.H)

    def paint(self, p, _o, _w=None):
        pal = theme.p
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        d = self.D
        rects = (QRectF((self.W - d) / 2, 0, d, d), QRectF(0, self.H - d, d, d), QRectF(self.W - d, self.H - d, d, d))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for r, col in zip(rects, self.colors):
            if self.selected:
                p.setPen(QPen(QColor(pal["grid-blue"]), 2))
                p.drawEllipse(r.adjusted(-1, -1, 1, 1))
            pen = QPen(QColor(col), 2)
            if self.planned:
                pen.setDashPattern(dash_for(2))
            p.setPen(pen)
            p.drawEllipse(r.adjusted(1, 1, -1, -1))


class SwitchItem(PickItem):
    """Saklar/PMT: kotak terisi bila tertutup, kosong bila terbuka. Klik memilih; klik ganda memanggil on_toggle(id)."""

    S = 14.0

    def __init__(self, cx, cy, closed, planned, selected, ident, on_pick, on_toggle: Optional[Callable] = None):
        super().__init__("switch", ident, on_pick)
        self.closed, self.planned, self.selected, self.on_toggle = closed, planned, selected, on_toggle
        self.setPos(cx - self.S / 2, cy - self.S / 2)
        self.setToolTip("Klik ganda untuk " + ("membuka" if closed else "menutup") + " saklar")

    def boundingRect(self):  # noqa: N802
        return QRectF(-5, -5, self.S + 10, self.S + 10)

    def occupied_rect(self) -> QRectF:
        return QRectF(self.x(), self.y(), self.S, self.S)

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        e.accept()
        if self.on_toggle is not None:
            self.on_toggle(self.ident)

    def paint(self, p, _o, _w=None):
        pal = theme.p
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(0, 0, self.S, self.S)
        if self.selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pal["grid-blue"]))
            p.drawRect(r.adjusted(-3, -3, 3, 3))
        ink = pal["ink-muted"] if self.planned else pal["ink-strong"]
        pen = QPen(QColor(ink), 2)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        if self.planned:
            pen.setDashPattern(dash_for(2))
        p.setPen(pen)
        p.setBrush(QColor(ink if self.closed else pal["surface-raised"]))
        p.drawRect(r.adjusted(1, 1, -1, -1))


class RectItem(QGraphicsItem):
    """Persegi berwarna tanpa interaksi (batang bauran pembangkit)."""

    def __init__(self, x, y, w, h, color):
        super().__init__()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setPos(x, y)
        self.w, self.h, self.color = w, h, color

    def boundingRect(self):  # noqa: N802
        return QRectF(0, 0, self.w, self.h)

    def occupied_rect(self) -> QRectF:
        return QRectF(self.x(), self.y(), self.w, self.h)

    def paint(self, p, _o, _w=None):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.color))
        p.drawRect(self.boundingRect())


# di atas label cabang (3), di bawah pegangan pilihan (titik belok peta, geomap.HANDLE_Z)
FAULT_MARKER_Z = 3.25


class FaultMarkerItem(QGraphicsItem):
    """Penanda titik gangguan: petir warna galat bertepi terang, berpusat di titik (x, y). Tidak menerima klik, jadi
    bus atau saluran di bawahnya tetap dapat dipilih; label hasil menghindarinya (`occupied_rect`)."""

    POINTS = ((2, -13), (-8, 2), (-1, 2), (-4, 13), (8, -3), (1, -3), (6, -13))

    def __init__(self, x, y):
        super().__init__()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setPos(x, y)
        self.color = theme.p["alarm-fill"]
        self.path = QPainterPath(QPointF(*self.POINTS[0]))
        for q in self.POINTS[1:]:
            self.path.lineTo(QPointF(*q))
        self.path.closeSubpath()

    def paint_color(self) -> str:
        return self.color

    def boundingRect(self):  # noqa: N802
        return QRectF(-11, -16, 22, 32)

    def occupied_rect(self) -> QRectF:
        return self.path.boundingRect().translated(self.pos())

    def paint(self, p, _o, _w=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # tepi terang digambar lebih dulu supaya petir terbaca juga di atas bus atau saluran berwarna galat
        p.setPen(make_pen(theme.p["surface-raised"], 4, flat=False))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self.path)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.color))
        p.drawPath(self.path)


# ------------------------------------------------------------------ penempatan label
class Occupancy:
    """Ruang yang sudah dipakai butir lain, untuk menempatkan label hasil tanpa menimpa simbol, teks, atau label lain.

    Dibangun dari isi kanvas setelah semua butir dasar digambar. Butir yang punya `occupied_rect()` dicatat sebagai
    persegi, saluran dan kaki simbol sebagai goresan bertepi. Setiap label yang ditempatkan ikut dicatat, sehingga
    label berikutnya menghindarinya. Indeks kisi menjaga pencarian tetap cepat pada model besar.

    Kanvas dibangun ulang pada setiap pilihan, tema, atau lapisan, padahal letak butir dasarnya tidak berubah. Hasil
    `search` karena itu diingat menurut jejak keadaan (isi semua butir dan label yang sudah dicatat) dan permintaannya:
    bila keduanya sama, hasilnya pasti sama, jadi tidak dihitung ulang.
    """

    MARGIN = 2.0  # jarak aman antarlabel (px)
    WIRE_PAD = 3.0  # jarak aman dari garis (px)
    WIRE_COST = 200.0  # denda melintasi satu garis, setara tumpang tindih sekitar 14 x 14 px
    CELL = 64.0
    BOX_PAD = 1e-3  # gembung kotak goresan (px) untuk pra-pemeriksaan
    MEMO_MAX = 20000  # jumlah hasil yang diingat; 0 mematikan ingatan
    _memo: dict = {}  # sidik permintaan -> (x, y, tumpang tindih); dipakai bersama oleh semua kanvas

    def __init__(self, scene):
        self._items: list = []  # (persegi, goresan atau None)
        self._grid: dict = {}
        sig = 0  # jumlah sidik butir: tidak bergantung urutan butir, tetapi peka pada jumlahnya
        for it in scene.items():
            f = getattr(it, "occupied_rect", None)
            if f is not None:
                r = f()
                self._add(r, None)
                sig += hash((r.x(), r.y(), r.width(), r.height()))
            elif isinstance(it, (PolyItem, SegmentItem)) and not getattr(it, "halo", False):
                st = QPainterPathStroker()
                st.setWidth(it.width + 2 * self.WIRE_PAD)
                path = st.createStroke(it.path)
                # Digembungkan sedikit: Qt menganggap goresan yang hanya menyentuh tepi `rect` sebagai bersinggungan,
                # sedangkan `QRectF.intersects` tidak, dan pra-pemeriksaan kotak tidak boleh mengubah hasilnya.
                box = path.boundingRect().adjusted(-self.BOX_PAD, -self.BOX_PAD, self.BOX_PAD, self.BOX_PAD)
                self._add(box, path)
                sig += hash((it.width, it.pts))
        consts = (self.MARGIN, self.WIRE_PAD, self.WIRE_COST, self.CELL, self.BOX_PAD)
        self._state = hash((consts, len(self._items), sig))

    def _cells(self, r: QRectF):
        c = self.CELL
        for i in range(int(r.left() // c), int(r.right() // c) + 1):
            for j in range(int(r.top() // c), int(r.bottom() // c) + 1):
                yield (i, j)

    def _add(self, rect: QRectF, path) -> None:
        idx = len(self._items)
        self._items.append((rect, path))
        for cell in self._cells(rect):
            self._grid.setdefault(cell, []).append(idx)

    def claim(self, rect: QRectF) -> None:
        """Catat ruang yang dipakai label yang baru ditempatkan."""
        self._add(rect, None)
        self._state = hash((self._state, rect.x(), rect.y(), rect.width(), rect.height()))

    def hits(self, rect: QRectF, wires: bool = True) -> int:
        """Jumlah butir yang bertabrakan dengan `rect`; garis dihitung hanya bila `wires`."""
        r = rect.adjusted(-self.MARGIN, -self.MARGIN, self.MARGIN, self.MARGIN)
        seen: set = set()
        n = 0
        for cell in self._cells(r):
            for idx in self._grid.get(cell, ()):
                if idx in seen:
                    continue
                seen.add(idx)
                box_, path = self._items[idx]
                if path is None:
                    n += box_.intersects(r)
                elif wires and box_.intersects(r) and path.intersects(r):
                    n += 1
        return n

    def penalty(self, rect: QRectF, wires: bool = True, limit: float = float("inf")) -> float:
        """Ukuran tabrakan `rect`: luas tumpang tindih dengan tiap persegi (px persegi, ditambah jarak aman) dan denda
        tetap tiap garis yang dilintasi. Nol berarti bebas dan berjarak aman. Menimpa sebagian kecil sebuah simbol
        lebih ringan daripada menutup seluruh teks, yang tidak terlihat bila hanya dihitung jumlah butirnya.

        Penjumlahan berhenti begitu mencapai `limit`, dan hasilnya (sebagian) tetap tidak kurang dari `limit`; dipakai
        `search` yang hanya butuh tahu apakah sebuah calon mengalahkan yang terbaik sejauh ini."""
        r = rect.adjusted(-self.MARGIN, -self.MARGIN, self.MARGIN, self.MARGIN)
        seen: set = set()
        total = 0.0
        for cell in self._cells(r):
            for idx in self._grid.get(cell, ()):
                if idx in seen:
                    continue
                seen.add(idx)
                box_, path = self._items[idx]
                if not box_.intersects(r):
                    continue  # pemeriksaan murah dulu; perpotongan goresan jauh lebih mahal
                if path is None:
                    i = box_.intersected(r)
                    total += max(i.width() * i.height(), 1.0)
                elif wires and path.intersects(r):
                    total += self.WIRE_COST
                else:
                    continue
                if total >= limit:
                    return total
        return total

    def search(self, cands, w: float, h: float, bounds: Optional[QRectF] = None) -> tuple:
        """(x, y, tumpang tindih) calon terbaik tanpa mencatat ruangnya: calon pertama yang bebas tabrakan, bila tidak
        ada, yang tumpang tindihnya paling kecil (urutan calon memutus seri, jadi calon yang diutamakan ditulis lebih
        dulu). Calon yang keluar dari `bounds` digeser masuk, karena label di luar kanvas tidak terlihat.
        `cands` berisi (x, y, hindari_garis)."""
        cands = tuple(cands)
        key = None
        if self.MEMO_MAX > 0:
            box = None if bounds is None else (bounds.left(), bounds.top(), bounds.right(), bounds.bottom())
            key = hash((self._state, cands, w, h, box))
            known = self._memo.get(key)
            if known is not None:
                return known
        best, best_p = None, 0.0
        for x, y, wires in cands:
            if bounds is not None:
                x = max(bounds.left(), min(x, bounds.right() - w))
                y = max(bounds.top(), min(y, bounds.bottom() - h))
            pen = self.penalty(QRectF(x, y, w, h), wires, best_p if best is not None else float("inf"))
            if best is None or pen < best_p:
                best, best_p = (x, y), pen
            if pen == 0.0:
                break
        found = (best[0], best[1], best_p)
        if key is not None:
            if len(self._memo) >= self.MEMO_MAX:
                self._memo.clear()
            self._memo[key] = found
        return found

    def place(self, cands, w: float, h: float, bounds: Optional[QRectF] = None) -> tuple:
        """Posisi kiri-atas terbaik menurut `search`; ruangnya langsung dicatat."""
        x, y, _ = self.search(cands, w, h, bounds)
        self.claim(QRectF(x, y, w, h))
        return x, y


# ------------------------------------------------------------------ tampilan
class CanvasView(QGraphicsView):
    """Tampilan kanvas dengan latar titik (diagram) atau latar air (peta), zoom, dan klik kosong."""

    emptyClicked = Signal(float, float)
    wheelZoom = Signal(int)

    def __init__(self, dots: bool = True, overflow_tolerance: int = 0, parent=None):
        super().__init__(parent)
        self._dots = dots
        self._tolerance = overflow_tolerance  # selisih ukuran (px) yang dipotong tanpa bilah gulir
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setAlignment(AL.AlignLeft | AL.AlignTop)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.viewport().setAutoFillBackground(False)
        self._press: Optional[QPointF] = None
        self._press_empty = False
        self._tile: Optional[QPixmap] = None
        self._tile_key = None
        self._pan: Optional[QPointF] = None
        self._zoom = 1.0
        theme.changed.connect(self._on_theme)

    def viewportEvent(self, e):  # noqa: N802
        if e.type() == QEvent.Type.ToolTip:  # tooltip label hasil yang belum dibentuk: bentuk sebelum adegan membacanya
            for it in self.items(e.pos()):
                if isinstance(it, ChipItem):
                    it.toolTip()
        return super().viewportEvent(e)

    # ---- tema
    def _on_theme(self, _n=None):
        self._tile = None
        self.viewport().update()

    def _dot_tile(self) -> QPixmap:
        key = (theme.name, round(self.devicePixelRatioF(), 2))
        if self._tile is None or self._tile_key != key:
            dpr = self.devicePixelRatioF()
            n = int(round(16 * dpr))
            pm = QPixmap(n, n)
            pm.fill(Qt.GlobalColor.transparent)
            q = QPainter(pm)
            q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            q.setPen(Qt.PenStyle.NoPen)
            q.setBrush(QColor(theme.p["line-strong"]))
            q.drawEllipse(QPointF(n / 2, n / 2), 0.8 * dpr, 0.8 * dpr)
            q.end()
            pm.setDevicePixelRatio(dpr)
            self._tile, self._tile_key = pm, key
        return self._tile

    def drawBackground(self, p, _rect):  # noqa: N802
        p.save()
        p.resetTransform()
        vp = self.viewport().rect()
        base = theme.p["surface-sunken"] if self._dots else theme.p["ok-bg"]
        p.fillRect(vp, QColor(base))
        if self._dots:
            p.fillRect(vp, QBrush(self._dot_tile()))
        p.restore()

    # ---- bilah gulir: muncul hanya bila isi melebihi tampilan lebih dari toleransi
    def update_scrollbars(self) -> None:
        sr = self._scene.sceneRect()
        mv = self.maximumViewportSize()  # ukuran tampilan tanpa bilah gulir, sehingga tidak berayun
        z = self._zoom
        as_needed, off = Qt.ScrollBarPolicy.ScrollBarAsNeeded, Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.setHorizontalScrollBarPolicy(off if sr.width() * z - mv.width() <= self._tolerance else as_needed)
        self.setVerticalScrollBarPolicy(off if sr.height() * z - mv.height() <= self._tolerance else as_needed)

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self.update_scrollbars()

    # ---- zoom
    def set_zoom(self, z: float) -> None:
        self._zoom = z
        self.setTransform(QTransform.fromScale(z, z))
        self.update_scrollbars()

    def zoom(self) -> float:
        return self._zoom

    def wheelEvent(self, e):  # noqa: N802
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.wheelZoom.emit(1 if e.angleDelta().y() > 0 else -1)
            e.accept()
            return
        super().wheelEvent(e)

    # ---- klik pada area kosong dan geser dengan tombol tengah
    def _has_pick(self, pos) -> bool:
        return any(isinstance(it, PickItem) for it in self.items(pos))

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.MiddleButton:
            self._pan = e.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = e.position()
            self._press_empty = not self._has_pick(e.position().toPoint())
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._pan is not None:
            d = e.position() - self._pan
            self._pan = e.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(d.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(d.y()))
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.MiddleButton and self._pan is not None:
            self._pan = None
            self.unsetCursor()
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton and self._press is not None:
            moved = (e.position() - self._press).manhattanLength()
            if self._press_empty and moved < 5:
                self.empty_click_at(e.position())
            self._press = None
        super().mouseReleaseEvent(e)

    def empty_click_at(self, pos: QPointF) -> None:
        """Klik pada area kosong di titik viewport `pos`: bawaannya memancarkan koordinat kanvas (emptyClicked)."""
        sp = self.mapToScene(pos.toPoint())
        self.emptyClicked.emit(sp.x(), sp.y())

    def clear_scene(self) -> None:
        self._scene.clear()

    def add(self, item: QGraphicsItem, z: float = 0.0):
        item.setZValue(z)
        self._scene.addItem(item)
        return item

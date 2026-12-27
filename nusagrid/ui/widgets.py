"""Komponen antarmuka dasar NUSAGRID, digambar langsung agar sama persis dengan rancangan.

Tiap komponen membaca warna dari `theme.p` saat digambar, sehingga berganti tema tanpa dibangun ulang.
Ukuran, jarak, jari-jari sudut, dan huruf mengikuti ng.css dan bundle.css pada paket rancangan.
"""
from __future__ import annotations

from typing import Iterable, Optional

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .resources import mono, pixmap, sans
from .theme import theme

AL = Qt.AlignmentFlag
R_SM, R_MD = 4.0, 8.0


# ------------------------------------------------------------------ pembantu gambar
def new_painter(w) -> QPainter:
    p = QPainter(w)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    return p


def box(p: QPainter, rect: QRectF, radius: float, fill=None, stroke=None, width: float = 1.0) -> None:
    """Persegi bersudut; garis tepi digambar di dalam `rect` agar tajam."""
    r = QRectF(rect)
    if fill is not None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(fill))
        p.drawRoundedRect(r, radius, radius)
    if stroke is not None:
        h = width / 2.0
        p.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(QColor(stroke), width)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        p.setPen(pen)
        p.drawRoundedRect(r.adjusted(h, h, -h, -h), max(0.0, radius - h), max(0.0, radius - h))


def text_at(p: QPainter, rect: QRectF, text: str, font, color, align=AL.AlignLeft | AL.AlignVCenter) -> None:
    p.setFont(font)
    p.setPen(QColor(color))
    p.drawText(rect, int(align.value if hasattr(align, "value") else align) | int(Qt.TextFlag.TextSingleLine.value), text)


def tw(font, text: str) -> float:
    return QFontMetricsF(font).horizontalAdvance(text)


def elide(font, text: str, width: float) -> str:
    return QFontMetricsF(font).elidedText(text, Qt.TextElideMode.ElideRight, max(0.0, width))


def shape_ring(p: QPainter, rect: QRectF, radius: float, color, width: float = 2.0, gap: float = 0.0) -> None:
    """Cincin di luar `rect` (padanan box-shadow 0 0 0 Npx)."""
    g = QRectF(rect).adjusted(-gap - width / 2, -gap - width / 2, gap + width / 2, gap + width / 2)
    pen = QPen(QColor(color), width)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(g, radius + gap + width / 2, radius + gap + width / 2)


# ------------------------------------------------------------------ tag dan lencana
_TAG_TONES = {
    "": ("surface-raised", "line-strong", "ink-muted"),
    "ok": ("ok-bg", "ok-fill", "ok-ink"),
    "ca": ("caution-bg", "caution-fill", "caution-ink"),
    "al": ("alarm-bg", "alarm-fill", "alarm-ink"),
}


def tag_width(text: str) -> float:
    return tw(mono(10.5, 600), text) + 12 + 2


def draw_tag(p: QPainter, x: float, cy: float, text: str, tone: str = "") -> float:
    """Gambar tag `.tag` (tinggi 18) dengan tepi kiri x dan tengah vertikal cy. Mengembalikan lebar."""
    bg, bd, ink = _TAG_TONES.get(tone, _TAG_TONES[""])
    f = mono(10.5, 600)
    w = tag_width(text)
    rect = QRectF(x, cy - 9, w, 18)
    fill = theme.p[bg] if tone else None
    box(p, rect, 4, fill, theme.p[bd], 1)
    text_at(p, rect, text, f, theme.p[ink], AL.AlignCenter)
    return w


class Tag(QWidget):
    def __init__(self, text: str = "", tone: str = "", parent=None):
        super().__init__(parent)
        self._text, self._tone = text, tone
        self.setFixedHeight(18)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self._on_theme)
        self._fit()

    def _on_theme(self, _n=None):
        self.update()

    def set(self, text: str, tone: str = "") -> None:
        self._text, self._tone = text, tone
        self._fit()
        self.update()

    def _fit(self):
        self.setFixedWidth(int(tag_width(self._text) + 0.999))

    def sizeHint(self):
        return QSize(self.width(), 18)

    def paintEvent(self, _e):
        p = new_painter(self)
        draw_tag(p, 0, 9, self._text, self._tone)


_GLYPH_PATHS = {
    "check": "M4.1 7.2l2 2 3.8-4.1",
    "tri": "M7 .9l6.4 11.4H.6z",
    "tri_mark": "M7 5.1v3.3",
    "oct": "M4.4.6h5.2l3.8 3.8v5.2l-3.8 3.8H4.4L.6 9.6V4.4z",
    "cross": "M5 5l4 4M9 5L5 9",
    "dash": "M4.2 7h5.6",
}


def _svg_path(d: str) -> QPainterPath:
    """Penguraian sederhana jalur SVG (M, L, H, V, l, h, v, z) untuk glif lencana."""
    import re

    path = QPainterPath()
    toks = re.findall(r"[MmLlHhVvZz]|-?\d*\.?\d+", d)
    i, cmd = 0, ""
    cur = QPointF(0, 0)
    start = QPointF(0, 0)

    def num() -> float:
        nonlocal i
        v = float(toks[i])
        i += 1
        return v

    while i < len(toks):
        t = toks[i]
        if t.isalpha():
            cmd = t
            i += 1
            if cmd in "Zz":
                path.closeSubpath()
                cur = QPointF(start)
                continue
        if cmd == "M":
            cur = QPointF(num(), num())
            start = QPointF(cur)
            path.moveTo(cur)
            cmd = "L"
        elif cmd == "m":
            cur = QPointF(cur.x() + num(), cur.y() + num())
            start = QPointF(cur)
            path.moveTo(cur)
            cmd = "l"
        elif cmd == "L":
            cur = QPointF(num(), num())
            path.lineTo(cur)
        elif cmd == "l":
            cur = QPointF(cur.x() + num(), cur.y() + num())
            path.lineTo(cur)
        elif cmd == "H":
            cur = QPointF(num(), cur.y())
            path.lineTo(cur)
        elif cmd == "h":
            cur = QPointF(cur.x() + num(), cur.y())
            path.lineTo(cur)
        elif cmd == "V":
            cur = QPointF(cur.x(), num())
            path.lineTo(cur)
        elif cmd == "v":
            cur = QPointF(cur.x(), cur.y() + num())
            path.lineTo(cur)
        else:
            i += 1
    return path


_PATHS: dict = {}


def glyph_path(key: str) -> QPainterPath:
    if key not in _PATHS:
        _PATHS[key] = _svg_path(_GLYPH_PATHS[key])
    return _PATHS[key]


_BADGE = {
    "ok": ("ok-bg", "ok-ink", "ok-fill"),
    "caution": ("caution-bg", "caution-ink", "caution-fill"),
    "alarm": ("alarm-bg", "alarm-ink", "alarm-fill"),
    "offline": ("offline-bg", "offline-ink", "offline-fill"),
}
BADGE_LABEL = {"ok": "Normal", "caution": "Perhatian", "alarm": "Alarm", "offline": "Tidak tersedia"}


def draw_glyph(p: QPainter, status: str, x: float, y: float, size: float) -> None:
    """Glif status 14x14 (lingkaran, segitiga, segi delapan, strip) berbentuk berbeda per status."""
    pal = theme.p
    _bg, _ink, fill = _BADGE.get(status, _BADGE["ok"])
    p.save()
    p.translate(x, y)
    s = size / 14.0
    p.scale(s, s)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(pal[fill]))
    mark_pen = QPen(QColor(pal["surface-raised"]), 1.6)
    mark_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    mark_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    if status == "ok":
        p.drawEllipse(QPointF(7, 7), 6.5, 6.5)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(mark_pen)
        p.drawPath(glyph_path("check"))
    elif status == "caution":
        pen = QPen(QColor(pal[fill]), 1.0)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPath(glyph_path("tri"))
        mp = QPen(QColor(pal["on-caution"]), 1.6)
        mp.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(mp)
        p.drawPath(glyph_path("tri_mark"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(pal["on-caution"]))
        p.drawEllipse(QPointF(7, 10.3), 0.95, 0.95)
    elif status == "alarm":
        p.drawPath(glyph_path("oct"))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(mark_pen)
        p.drawPath(glyph_path("cross"))
    else:
        p.drawEllipse(QPointF(7, 7), 6.5, 6.5)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(mark_pen)
        p.drawPath(glyph_path("dash"))
    p.restore()


def badge_metrics(size: str) -> tuple:
    return (4, 6, 5, 12) if size == "sm" else (6, 8, 6, 14)  # pad kiri, pad kanan, jarak, glif


def badge_font(size: str):
    return sans(11 if size == "sm" else 12, 600)


def badge_width(status: str, text: Optional[str], size: str = "sm") -> float:
    pl, pr, gap, g = badge_metrics(size)
    label = text if text is not None else BADGE_LABEL.get(status, "")
    return pl + g + gap + tw(badge_font(size), label) + pr


def draw_badge(p: QPainter, x: float, cy: float, status: str, text: Optional[str] = None, size: str = "sm") -> float:
    """Gambar lencana status dengan tepi kiri x dan tengah vertikal cy. Mengembalikan lebarnya."""
    bg, ink, _fill = _BADGE.get(status, _BADGE["ok"])
    pl, pr, gap, g = badge_metrics(size)
    label = text if text is not None else BADGE_LABEL.get(status, "")
    w = badge_width(status, text, size)
    h = 20.0 if size == "sm" else 24.0
    r = QRectF(x, cy - h / 2, w, h)
    box(p, r, 4, theme.p[bg])
    draw_glyph(p, status, x + pl, cy - g / 2, g)
    text_at(p, QRectF(x + pl + g + gap, r.top(), w, h), label, badge_font(size), theme.p[ink])
    return w


class StatusBadge(QWidget):
    """Lencana status: bentuk, warna, dan kata. Ukuran 'sm' (20 px) atau 'md' (24 px)."""

    def __init__(self, status: str = "ok", text: Optional[str] = None, size: str = "sm", parent=None):
        super().__init__(parent)
        self._status, self._text, self._size = status, text, size
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self._on_theme)
        self._fit()

    def _on_theme(self, _n=None):
        self.update()

    def _fit(self):
        self.setFixedSize(int(badge_width(self._status, self._text, self._size) + 0.999), 20 if self._size == "sm" else 24)

    def set(self, status: str, text: Optional[str] = None) -> None:
        self._status, self._text = status, text
        self._fit()
        self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        draw_badge(p, 0, self.height() / 2, self._status, self._text, self._size)


# ------------------------------------------------------------------ teks
_LABEL_ROLES = {
    # peran: (keluarga, px, bobot, warna token, spasi huruf em, huruf besar, tinggi baris px atau None)
    "overline": ("sans", 11, 700, "ink-muted", 0.12, True, 18),
    "note": ("sans", 12, 400, "ink-muted", 0.0, False, 17),
    "body": ("sans", 13, 400, "ink", 0.0, False, 18),
    "strong": ("sans", 13, 600, "ink-strong", 0.0, False, 18),
    "title": ("sans", 14, 700, "ink-strong", 0.0, False, 18),
    "mono-note": ("mono", 11, 500, "ink-muted", 0.0, False, None),
    "overline-bad": ("sans", 11, 700, "alarm-ink", 0.12, True, 18),
    "hint-blue": ("sans", 11, 700, "grid-blue", 0.12, True, 18),
    "field": ("sans", 12.5, 400, "ink", 0.0, False, 18),
    "field-value": ("mono", 12.5, 500, "ink-strong", 0.0, False, None),
    "unit": ("mono", 11, 400, "ink-muted", 0.0, False, None),
    "issue-msg": ("sans", 12.5, 700, "ink-strong", 0.0, False, None),
    "hist-text": ("sans", 12.5, 400, "ink-strong", 0.0, False, 18),
    "hist-muted": ("sans", 12.5, 400, "ink-muted", 0.0, False, 18),
    "caution-text": ("sans", 12.5, 600, "caution-ink", 0.0, False, 18),
}


class Label(QLabel):
    """Label berperan: font dan warna mengikuti token dan tema."""

    def __init__(self, text: str = "", role: str = "body", wrap: bool = False, lh: Optional[int] = None, parent=None):
        super().__init__(parent)
        self._role = role
        self._lh = lh
        self._raw = text
        self.setWordWrap(wrap)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        theme.changed.connect(self._on_theme)
        self._apply()

    def _on_theme(self, _n=None):
        self._apply()

    def set_role(self, role: str) -> None:
        self._role = role
        self._apply()

    def setText(self, text: str) -> None:  # noqa: N802 (nama Qt)
        self._raw = text
        self._apply_text()

    def _apply_text(self):
        up = _LABEL_ROLES[self._role][5]
        super().setText(self._raw.upper() if up else self._raw)

    def set_strike(self, on: bool) -> None:
        self._strike = on
        self._apply()

    def _apply(self):
        fam, px, wt, col, ls, _up, lh = _LABEL_ROLES[self._role]
        lh = self._lh or lh
        if lh:
            # tinggi kotak baris seperti CSS (line-height): teks satu baris diratakan vertikal di dalamnya
            if self.wordWrap():
                self.setMinimumHeight(lh)
            else:
                self.setFixedHeight(lh)
        f = sans(px, wt, spacing_em=ls) if fam == "sans" else mono(px, wt)
        if getattr(self, "_strike", False):
            f.setStrikeOut(True)
        self.setFont(f)
        pal = self.palette()
        pal.setColor(self.foregroundRole(), QColor(theme.p[col]))
        self.setPalette(pal)
        self._apply_text()

    def set_color(self, key: str) -> None:
        pal = self.palette()
        pal.setColor(self.foregroundRole(), QColor(theme.p[key]))
        self.setPalette(pal)


class Elided(QWidget):
    """Teks satu baris yang dipotong dengan elipsis bila tidak muat.

    `drop=True`: teks yang tidak muat utuh tidak digambar sama sekali, untuk keterangan yang boleh hilang
    (tidak ada potongan kata yang menyesatkan). Teks yang terpotong atau hilang tampil utuh sebagai tooltip.
    """

    def __init__(self, text: str = "", font=None, color_key: str = "ink-strong", height: Optional[int] = None, drop: bool = False, parent=None):
        super().__init__(parent)
        self._text, self._font, self._color = text, font or sans(13, 400), color_key
        self._height = height  # tinggi baris CSS bila ingin dipaksa (line-height), selain tinggi metrik huruf
        self._drop = drop
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:  # noqa: N802 (nama Qt, sepadan QLabel)
        self.set(text)

    def set(self, text: str, font=None, color_key: Optional[str] = None) -> None:
        self._text = text
        if font is not None:
            self._font = font
        if color_key:
            self._color = color_key
        self.updateGeometry()
        self.update()

    def is_cut(self) -> bool:
        """True bila teks tidak tampil utuh pada lebar sekarang."""
        return QFontMetricsF(self._font).horizontalAdvance(self._text) > self.width() + 0.5

    def sizeHint(self):
        fm = QFontMetricsF(self._font)
        h = self._height if self._height else int(fm.height() + 0.999)
        return QSize(int(fm.horizontalAdvance(self._text)) + 1, h)

    def minimumSizeHint(self):
        return QSize(10, self.sizeHint().height())

    def event(self, e):
        if e.type() == QEvent.Type.ToolTip and not self.toolTip():
            if self._text and self.is_cut():
                QToolTip.showText(e.globalPos(), self._text, self)
            else:
                QToolTip.hideText()
                e.ignore()
            return True
        return super().event(e)

    def paintEvent(self, _e):
        if self._drop and self.is_cut():
            return
        p = new_painter(self)
        r = QRectF(self.rect())
        text_at(p, r, elide(self._font, self._text, r.width()), self._font, theme.p[self._color])


# ------------------------------------------------------------------ tombol
class _Btn(QAbstractButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._hover = False
        self._kb = False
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

    def focusInEvent(self, e):
        self._kb = e.reason() in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        self.update()
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self._kb = False
        self.update()
        super().focusOutEvent(e)

    def _ring(self, p: QPainter, rect: QRectF, radius: float) -> None:
        if self._kb and self.hasFocus():
            shape_ring(p, rect, radius, theme.p["focus-ring"], 2.0, 1.0)


class IconButton(_Btn):
    """Tombol ikon 32x32 (.ib): latar pilihan saat disorot, bingkai biru saat aktif."""

    def __init__(self, name: str, tip: str = "", size: int = 32, icon_px: int = 16, checkable: bool = False, parent=None):
        super().__init__(parent)
        self._name, self._size, self._ipx = name, size, icon_px
        self.setCheckable(checkable)
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setFixedSize(size, size)

    def set_icon(self, name: str) -> None:
        self._name = name
        self.update()

    def sizeHint(self):
        return QSize(self._size, self._size)

    def paintEvent(self, _e):
        p = new_painter(self)
        r = QRectF(self.rect())
        on = self.isChecked()
        if (on or self._hover) and self.isEnabled():
            box(p, r, R_MD, theme.p["selection"])
        if on:
            box(p, r, R_MD, None, theme.p["grid-blue"], 1)
        p.setOpacity(1.0 if self.isEnabled() else 0.4)
        pm = pixmap(self._name, self._ipx, theme.p["ink-strong"])
        p.drawPixmap(QPointF((r.width() - self._ipx) / 2, (r.height() - self._ipx) / 2), pm)
        p.setOpacity(1.0)
        self._ring(p, r, R_MD)


class TextButton(_Btn):
    """Tombol teks (.btn): 'primary' berlatar aksi, 'secondary' berbingkai. small = tinggi 24."""

    def __init__(
        self, text: str, icon: Optional[str] = None, kind: str = "secondary", small: bool = False, min_width: int = 0, parent=None
    ):
        super().__init__(parent)
        self._text, self._icon, self._kind, self._small = text, icon, kind, small
        self._min_w = min_width
        self._badge: Optional[tuple] = None
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text)
        self._fit()

    def _font(self):
        return sans(12 if self._small else 13, 600)

    def set_text(self, text: str) -> None:
        if self.accessibleName() == self._text:  # nama aksesibilitas bawaan mengikuti teks; nama khusus dibiarkan
            self.setAccessibleName(text)
        self._text = text
        self._fit()
        self.update()

    def set_badge(self, text: str, tone: str = "") -> None:
        self._badge = (text, tone) if text else None
        self._fit()
        self.update()

    def width_with_badge(self, badge: str = "") -> int:
        """Lebar tombol bila lencananya `badge` (kosong = tanpa lencana), tanpa mengubah tombol."""
        pad = 10 if self._small else 14
        ipx = 14 if self._small else 16
        w = 2 * pad + tw(self._font(), self._text)
        if self._icon:
            w += ipx + 8
        if badge:
            w += 8 + tag_width(badge)
        return int(max(w, self._min_w) + 0.999)

    def _fit(self):
        self.setFixedSize(self.width_with_badge(self._badge[0] if self._badge else ""), 24 if self._small else 30)

    def sizeHint(self):
        return self.size()

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        en = self.isEnabled()
        if not en:
            fill, bd, ink = pal["offline-bg"], pal["line-strong"], pal["offline-ink"]
        elif self._kind == "primary":
            fill = pal["action-hover"] if self._hover else pal["action"]
            bd, ink = fill, pal["on-action"]
        else:
            fill = pal["selection"] if self._hover else pal["surface-raised"]
            bd, ink = pal["line-strong"], pal["ink-strong"]
        box(p, r, R_MD, fill, bd, 1)
        pad = 10 if self._small else 14
        ipx = 14 if self._small else 16
        f = self._font()
        content = tw(f, self._text) + ((ipx + 8) if self._icon else 0) + ((8 + tag_width(self._badge[0])) if self._badge else 0)
        x = max(float(pad), (r.width() - content) / 2)
        if self._icon:
            p.drawPixmap(QPointF(x, (r.height() - ipx) / 2), pixmap(self._icon, ipx, ink))
            x += ipx + 8
        text_at(p, QRectF(x, 0, tw(f, self._text) + 2, r.height()), self._text, f, ink)
        if self._badge:
            draw_tag(p, x + tw(f, self._text) + 8, r.height() / 2, self._badge[0], self._badge[1])
        self._ring(p, r, R_MD)


class _SegBtn(_Btn):
    def __init__(self, text: str, icon: Optional[str], parent=None):
        super().__init__(parent)
        self._text, self._icon = text, icon
        self.setCheckable(True)
        self.setAutoExclusive(False)
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text)
        self.first = self.last = False
        self._fit()

    def _fit(self) -> None:
        f = sans(13, 600)
        w = 28 + 2 * (1 if self.first else 0.5) + tw(f, self._text) + (16 + 6 if self._icon else 0)
        self.setFixedWidth(int(w + 0.999))

    def set_position(self, first: bool, last: bool) -> None:
        self.first, self.last = first, last
        self._fit()

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        on = self.isChecked()
        fill = pal["navy"] if on else (pal["selection"] if self._hover else pal["surface-raised"])
        bd = pal["navy"] if on else pal["line-strong"]
        ink = "#FFFFFF" if on else pal["ink-muted"]
        if self._hover and not on:
            ink = pal["ink-strong"]
        # .seg: sudut membulat hanya di ujung kelompok; tombol non-pertama tanpa tepi kiri (border-left: 0)
        rad = R_MD
        l = 0.5 if self.first else 0.0
        t, rt, b = 0.5, r.width() - 0.5, r.height() - 0.5
        tl = bl = rad if self.first else 0.0
        tr = br = rad if self.last else 0.0

        def outline(closed: bool) -> QPainterPath:
            path = QPainterPath()
            path.moveTo(l + tl, t)
            path.lineTo(rt - tr, t)
            if tr:
                path.arcTo(rt - 2 * tr, t, 2 * tr, 2 * tr, 90, -90)
            path.lineTo(rt, b - br)
            if br:
                path.arcTo(rt - 2 * br, b - 2 * br, 2 * br, 2 * br, 0, -90)
            path.lineTo(l + bl, b)
            if closed:
                if bl:
                    path.arcTo(l, b - 2 * bl, 2 * bl, 2 * bl, 270, -90)
                path.lineTo(l, t + tl)
                if tl:
                    path.arcTo(l, t, 2 * tl, 2 * tl, 180, -90)
                path.closeSubpath()
            return path

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(fill))
        p.drawPath(outline(True))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(bd), 1))
        p.drawPath(outline(self.first))
        x = 14.0 + (0.5 if not self.first else 0.5)
        if self._icon:
            p.drawPixmap(QPointF(x, (r.height() - 16) / 2), pixmap(self._icon, 16, ink))
            x += 16 + 6
        f = sans(13, 600)
        text_at(p, QRectF(x, 0, tw(f, self._text) + 2, r.height()), self._text, f, ink)
        self._ring(p, r, R_MD)


class Segmented(QWidget):
    """Kelompok tombol sambung (.seg). items = [(kunci, teks, ikon atau None)]."""

    selected = Signal(str)

    def __init__(self, items: Iterable, current: str, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._btns: dict = {}
        items = list(items)
        for i, (key, text, icon) in enumerate(items):
            b = _SegBtn(text, icon)
            b.set_position(i == 0, i == len(items) - 1)
            b.clicked.connect(lambda _c=False, k=key: self._pick(k))
            lay.addWidget(b)
            self._btns[key] = b
        self.set_current(current)
        self.setFixedHeight(30)

    def _pick(self, key: str) -> None:
        self.set_current(key)
        self.selected.emit(key)

    def set_current(self, key: str) -> None:
        for k, b in self._btns.items():
            b.setChecked(k == key)
            if k == key:
                b.raise_()
            b.update()


class ToolButton(_Btn):
    """Tombol palet alat (.tl): ikon dan nama; aktif = latar navy."""

    def __init__(self, key: str, icon: str, text: str, tip: str = "", parent=None):
        super().__init__(parent)
        self.key, self._icon, self._text = key, icon, text
        self.setCheckable(True)
        self.setFixedHeight(34)
        self.setToolTip(tip)
        self.setAccessibleName("Alat " + text)
        self.off = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_off(self, off: bool) -> None:
        self.off = off
        self.update()

    def sizeHint(self):
        return QSize(100, 34)

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        on = self.isChecked()
        p.setOpacity(0.45 if self.off else 1.0)
        fill = pal["navy"] if on else (pal["selection"] if self._hover else pal["surface-raised"])
        bd = pal["navy"] if on else pal["line-strong"]
        ink = "#FFFFFF" if on else pal["ink-strong"]
        box(p, r, R_MD, fill, bd, 1)
        p.drawPixmap(QPointF(8, (r.height() - 16) / 2), pixmap(self._icon, 16, ink))
        f = sans(12, 600)
        tr = QRectF(8 + 16 + 6, 0, r.width() - 36, r.height())
        if tw(f, self._text) <= tr.width():
            text_at(p, tr, self._text, f, ink)
        else:  # nama panjang (Trafo 3 belitan): dua baris berhuruf lebih kecil, bukan terpotong
            p.setFont(sans(11, 600))
            p.setPen(QColor(ink))
            p.drawText(tr, int((AL.AlignLeft | AL.AlignVCenter).value) | int(Qt.TextFlag.TextWordWrap.value), self._text)
        p.setOpacity(1.0)
        self._ring(p, r, R_MD)


class LayerPill(_Btn):
    """Penyaring lapisan (.lyr): kapsul, dengan kotak centang kecil bila `square`."""

    def __init__(self, text: str, checked: bool = True, square: bool = True, parent=None):
        super().__init__(parent)
        self._text = text
        self._square = square
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text)
        self._fit()

    def _fit(self) -> None:
        lead = 26 if self._square else 10
        self.setFixedWidth(int(lead + 10 + tw(sans(12, 600), self._text) + 0.999))

    def set_text(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self.setAccessibleName(text)
            self._fit()
            self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        on = self.isChecked()
        box(p, r, r.height() / 2, pal["selection"] if on else pal["surface-raised"], pal["grid-blue"] if on else pal["line-strong"], 1)
        if self._square:
            sq = QRectF(10, (r.height() - 10) / 2, 10, 10)
            if on:
                box(p, sq, 2, pal["grid-blue"], pal["grid-blue"], 1.5)
            else:
                box(p, sq, 2, None, pal["line-strong"], 1.5)
        f = sans(12, 600)
        x0 = 26 if self._square else 10
        text_at(p, QRectF(x0, 0, tw(f, self._text) + 2, r.height()), self._text, f, pal["ink-strong"] if on else pal["ink-muted"])
        self._ring(p, r, r.height() / 2)


class Chip(_Btn):
    """Pilihan berbentuk kapsul (.chp2) untuk properti bertipe pilihan."""

    def __init__(self, text: str, on: bool = False, parent=None):
        super().__init__(parent)
        self._text = text
        self.setCheckable(True)
        self.setChecked(on)
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text)
        self.setFixedWidth(int(20 + tw(sans(12, 600), text) + 0.999))

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        on = self.isChecked()
        fill = pal["navy"] if on else (pal["selection"] if self._hover else pal["surface-raised"])
        bd = pal["navy"] if on else pal["line-strong"]
        ink = "#FFFFFF" if on else pal["ink-muted"]
        box(p, r, r.height() / 2, fill, bd, 1)
        text_at(p, r, self._text, sans(12, 600), ink, AL.AlignCenter)
        self._ring(p, r, r.height() / 2)


class FlowLayoutHost(QWidget):
    """Wadah yang menata widget anak menyamping lalu turun baris (untuk deretan chip)."""

    def __init__(self, hgap: int = 6, vgap: int = 6, parent=None):
        super().__init__(parent)
        self._items: list = []
        self._hgap, self._vgap = hgap, vgap
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def add(self, w: QWidget) -> None:
        w.setParent(self)
        self._items.append(w)
        w.show()
        self._relayout()

    def clear(self) -> None:
        for w in self._items:
            w.setParent(None)
            w.deleteLater()
        self._items = []
        self._relayout()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._relayout(resize_only=True)

    def _flow(self, width: int):
        x = y = rowh = 0
        pos = []
        for w in self._items:
            sz = w.sizeHint() if not w.width() else w.size()
            if x and x + sz.width() > width:
                x, y, rowh = 0, y + rowh + self._vgap, 0
            pos.append((x, y))
            x += sz.width() + self._hgap
            rowh = max(rowh, sz.height())
        return pos, y + rowh

    def _relayout(self, resize_only: bool = False):
        width = max(self.width(), 40)
        pos, h = self._flow(width)
        for w, (x, y) in zip(self._items, pos):
            w.move(x, y)
        if self.height() != h:
            self.setFixedHeight(h)
            self.updateGeometry()

    def hasHeightForWidth(self):  # noqa: N802
        return False


# ------------------------------------------------------------------ tab
class TabStrip(QWidget):
    """Deretan tab (.tabs): garis bawah biru pada tab aktif, lencana angka opsional.

    Tiap tab boleh punya teks ringkas (set_text): bila deretan teks lengkap tidak muat pada lebar widget, semua tab
    memakai teks ringkasnya, mis. tanpa jumlah baris, supaya tab terakhir tidak terpotong.
    """

    currentChanged = Signal(str)

    def __init__(self, tabs: Iterable, pad: int = 16, gap: int = 20, parent=None):
        super().__init__(parent)
        self._tabs = [[k, t] for k, t in tabs]
        self._compact: dict = {}  # teks ringkas per tab
        self._shown: dict = {}  # teks yang sedang digambar per tab
        self._cur = self._tabs[0][0] if self._tabs else ""
        self._badge: dict = {}
        self._pad, self._gap = pad, gap
        self._hover: Optional[str] = None
        self._rects: dict = {}
        self.setFixedHeight(37)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def current(self) -> str:
        return self._cur

    def set_current(self, key: str) -> None:
        if key != self._cur:
            self._cur = key
            self.update()

    def set_text(self, key: str, text: str, compact: str = "") -> None:
        """Ubah teks tab. `compact`: teks pengganti bila deretan teks lengkap tidak muat; kosong = tanpa pengganti."""
        for t in self._tabs:
            if t[0] == key:
                t[1] = text
        if compact:
            self._compact[key] = compact
        else:
            self._compact.pop(key, None)
        self.update()

    def set_badge(self, key: str, text: str, tone: str = "") -> None:
        if text:
            self._badge[key] = (text, tone)
        else:
            self._badge.pop(key, None)
        self.update()

    def _layout(self, fit: bool = True):
        """Susun kotak tab. Dengan `fit`, teks ringkas dipakai bila teks lengkap melebihi lebar widget."""
        f = sans(13, 600)

        def place(texts: dict) -> float:
            x = float(self._pad)
            self._rects, self._shown = {}, texts
            for k, _t in self._tabs:
                w = tw(f, texts[k])
                if k in self._badge:
                    w += 6 + self._badge_w(self._badge[k][0])
                self._rects[k] = QRectF(x, 0, w, 37)
                x += w + self._gap
            return x - self._gap + self._pad

        full = {k: t for k, t in self._tabs}
        if place(full) > self.width() and fit and self._compact:
            place({k: self._compact.get(k, t) for k, t in self._tabs})

    @staticmethod
    def _badge_w(text: str) -> float:
        return max(18.0, tw(mono(10.5, 700), text) + 10)

    def sizeHint(self):
        self._layout(fit=False)
        last = list(self._rects.values())[-1] if self._rects else QRectF()
        return QSize(int(last.right() + self._pad), 37)

    def paintEvent(self, _e):
        self._layout()
        p = new_painter(self)
        pal = theme.p
        w = self.width()
        p.fillRect(QRectF(0, 36, w, 1), QColor(pal["line"]))
        f = sans(13, 600)
        for k, _t in self._tabs:
            r, t = self._rects[k], self._shown[k]
            on = k == self._cur
            ink = pal["ink-strong"] if (on or k == self._hover) else pal["ink-muted"]
            tr = QRectF(r.left(), 0, tw(f, t) + 2, 33)
            text_at(p, tr, t, f, ink)
            if k in self._badge:
                txt, tone = self._badge[k]
                bw = self._badge_w(txt)
                br = QRectF(r.left() + tw(f, t) + 6, 7.5, bw, 18)
                if tone == "al":
                    box(p, br, 9, pal["alarm-fill"], pal["alarm-fill"], 1)
                    col = "#FFFFFF"
                else:
                    box(p, br, 9, pal["surface-sunken"], pal["line-strong"], 1)
                    col = pal["ink-muted"]
                text_at(p, br, txt, mono(10.5, 700), col, AL.AlignCenter)
            if on:
                p.fillRect(QRectF(r.left(), 34, r.width(), 2), QColor(pal["grid-blue"]))

    def _at(self, x: float) -> Optional[str]:
        self._layout()
        for k, r in self._rects.items():
            if r.left() - self._gap / 2 <= x <= r.right() + self._gap / 2:
                return k
        return None

    def mouseMoveEvent(self, e):
        k = self._at(e.position().x())
        if k != self._hover:
            self._hover = k
            self.update()

    def leaveEvent(self, _e):
        self._hover = None
        self.update()

    def mouseReleaseEvent(self, e):
        k = self._at(e.position().x())
        if k and k != self._cur and e.button() == Qt.MouseButton.LeftButton:
            self._cur = k
            self.update()
            self.currentChanged.emit(k)


# ------------------------------------------------------------------ isian
class LineInput(QLineEdit):
    """Isian bergaya .inp. mode 'num' = rata kanan, mono; 'tx' = rata kiri, sans."""

    def __init__(self, text: str = "", mode: str = "num", width: Optional[int] = None, parent=None):
        super().__init__(text, parent)
        self._mode = mode
        self.setFixedHeight(26)
        if width:
            self.setFixedWidth(width)
        elif mode == "num":
            self.setFixedWidth(96)
        if mode == "num":
            self.setFont(mono(12.5, 500))
            self.setAlignment(AL.AlignRight | AL.AlignVCenter)
        else:
            self.setFont(sans(12.5, 500))
            self.setAlignment(AL.AlignLeft | AL.AlignVCenter)

    def set_bad(self, bad: bool) -> None:
        if bool(self.property("bad")) != bad:
            self.setProperty("bad", bad)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()


class PickBox(QComboBox):
    """Daftar pilihan selebar tempatnya. Teks pilihan yang panjang tidak melebarkan panel, dan roda tetikus tidak
    mengubah pilihan (diteruskan ke area gulir)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(26)
        self.setFont(sans(12.5, 500))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(8)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def set_bad(self, bad: bool) -> None:
        if bool(self.property("bad")) != bad:
            self.setProperty("bad", bad)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def wheelEvent(self, event):
        event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = new_painter(self)  # penanda daftar pilihan; panah bawaan tidak tampil pada kotak bergaya
        p.setPen(QPen(QColor(theme.p["ink-muted"]), 1.5))
        x, y = self.width() - 13, self.height() / 2
        p.drawPolyline([QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)])


# ------------------------------------------------------------------ pembagi dan kartu
class VSep(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(9, 20)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(QRectF(4, 0, 1, 20), QColor(theme.p["line"]))


class HLine(QWidget):
    def __init__(self, key: str = "line", parent=None):
        super().__init__(parent)
        self._key = key
        self.setFixedHeight(1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def paintEvent(self, _e):
        QPainter(self).fillRect(self.rect(), QColor(theme.p[self._key]))


class Surface(QWidget):
    """Wadah berlatar token (mis. 'surface-raised') dengan garis tepi opsional pada sisi tertentu."""

    def __init__(self, bg: str = "surface-raised", borders: str = "", parent=None):
        super().__init__(parent)
        self._bg, self._borders = bg, borders  # borders: gabungan t, r, b, l
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def set_bg(self, bg: str) -> None:
        self._bg = bg
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        pal = theme.p
        r = self.rect()
        if self._bg:
            p.fillRect(r, QColor(pal[self._bg]))
        ln = QColor(pal["line"])
        w, h = r.width(), r.height()
        if "t" in self._borders:
            p.fillRect(QRectF(0, 0, w, 1), ln)
        if "b" in self._borders:
            p.fillRect(QRectF(0, h - 1, w, 1), ln)
        if "l" in self._borders:
            p.fillRect(QRectF(0, 0, 1, h), ln)
        if "r" in self._borders:
            p.fillRect(QRectF(w - 1, 0, 1, h), ln)


class CardOverlay(QWidget):
    """Lapisan transparan di atas kartu: menutup sudut luar dan menggambar tepi 1 px bersudut 8 px."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        outer = QPainterPath()
        outer.addRect(r)
        inner = QPainterPath()
        inner.addRoundedRect(r, R_MD, R_MD)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(pal["surface"]))
        p.drawPath(outer.subtracted(inner))
        box(p, r, R_MD, None, pal["line"], 1)


class Card(QWidget):
    """Kartu (.card): latar surface-raised, tepi 1 px, sudut 8 px, isi terpotong pada sudutnya."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(1, 1, 1, 1)  # isi berada di dalam tepi 1 px, seperti CSS content-box
        self._lay.setSpacing(0)
        self._overlay = CardOverlay(self)
        self._overlay.raise_()
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def layout_(self) -> QVBoxLayout:
        return self._lay

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._overlay.setGeometry(self.rect())
        self._overlay.raise_()

    def paintEvent(self, _e):
        p = new_painter(self)
        box(p, QRectF(self.rect()), R_MD, theme.p["surface-raised"])


class Panel(QWidget):
    """Panel samping (aside): latar surface-raised dengan garis pada satu sisi."""

    def __init__(self, side: str, parent=None):
        super().__init__(parent)
        self._side = side  # 'r' atau 'l'
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        r = self.rect()
        p.fillRect(r, QColor(theme.p["surface-raised"]))
        ln = QColor(theme.p["line"])
        if self._side == "r":
            p.fillRect(QRectF(r.width() - 1, 0, 1, r.height()), ln)
        else:
            p.fillRect(QRectF(0, 0, 1, r.height()), ln)


def clear_layout(lay) -> None:
    """Kosongkan tata letak: widget anaknya dilepas dan dihapus."""
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()


class VScroll(QScrollArea):
    """Area gulir vertikal dengan isi tersusun dari atas ke bawah."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        self.body = QWidget()
        self.body.setAutoFillBackground(False)
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(0)
        self.setWidget(self.body)
        self.body.setAutoFillBackground(False)  # setWidget() menyalakannya kembali

    def clear(self) -> None:
        clear_layout(self.lay)


def hbox(margins=(0, 0, 0, 0), spacing: int = 0) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return lay


def vbox(margins=(0, 0, 0, 0), spacing: int = 0) -> QVBoxLayout:
    lay = QVBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return lay


__all__ = [n for n in dir() if not n.startswith("_")]

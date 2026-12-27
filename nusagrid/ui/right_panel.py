"""Panel kanan: Properti, Validasi, Analisis (aliran daya, hubung singkat, tak seimbang), dan Riwayat."""
from __future__ import annotations

import math
from dataclasses import replace
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetricsF
from PySide6.QtWidgets import (
    QAbstractButton,
    QGridLayout,
    QDialog,
    QHBoxLayout,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.constants import SEVERITY_LABEL
from ..core.document import Document, name_of
from ..core.patch import describe_op
from ..core.viewmodel import HINT_KEYS, describe, summary_cards
from ..engine import overlay as ov
from ..engine import present as pr
from ..engine import present_study as ps
from ..engine.fault_case import FaultPoint
from ..engine.timeseries import PERIODS
from ..core.profiles import hour_label
from ..fmt import code, fm, parse_num
from .profile_view import ProfileView
from .resources import mono, sans
from .state import MONTH_DAYS, PF_LEVELS, UiState
from .theme import theme
from .ts_charts import TsChart, TsHeatmap
from .widgets import (
    R_MD,
    Chip,
    Elided,
    FlowLayoutHost,
    HLine,
    Label,
    LayerPill,
    LineInput,
    Panel,
    PickBox,
    StatusBadge,
    TabStrip,
    Tag,
    TextButton,
    VScroll,
    badge_width,
    box,
    clear_layout,
    draw_badge,
    draw_glyph,
    elide,
    new_painter,
    text_at,
)

AL = Qt.AlignmentFlag
MONTH_NAMES = ("Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
               "November", "Desember")
TRANSPARENT = Qt.WidgetAttribute.WA_TransparentForMouseEvents


# ------------------------------------------------------------------ kartu bacaan
def wrap_lines(font, text: str, width: float) -> list:
    """Pembungkus kata sederhana (serakah) berdasarkan lebar font; satu kata terlalu panjang tetap satu baris."""
    fm = QFontMetricsF(font)
    lines, cur = [], ""
    for word in text.split():
        trial = word if not cur else cur + " " + word
        if cur and fm.horizontalAdvance(trial) > width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur or not lines:
        lines.append(cur)
    return lines


class Readout(QWidget):
    """Satu nilai teknik dengan satuan, status, dan petunjuk (Readout ukuran md).

    Bagian kaki (lencana + petunjuk) membungkus seperti flex-wrap: petunjuk turun ke baris
    berikutnya bila tidak muat di samping lencana.
    """

    PAD, GAP, LINE = 16, 8, 16

    def __init__(self, label: str, value: str, unit: str, status: str, status_label: str, hint: str, parent=None):
        super().__init__(parent)
        self.label, self.value, self.unit = label, value, unit
        self.status, self.status_label, self.hint = status, status_label, hint
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.setMinimumWidth(100)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def set_values(self, label: str, value: str, unit: str, status: str, status_label: str, hint: str) -> None:
        self.label, self.value, self.unit = label, value, unit
        self.status, self.status_label, self.hint = status, status_label, hint
        self.updateGeometry()
        self.update()

    # ---- tata letak kaki
    def _foot(self, inner: float) -> tuple:
        """(tinggi baris pertama, [baris petunjuk], petunjuk di baris kedua?)."""
        f = sans(12, 400)
        bw = badge_width(self.status, self.status_label, "sm") if self.status else 0.0
        if not self.hint:
            return (20 if self.status else 0), [], False
        hw = QFontMetricsF(f).horizontalAdvance(self.hint)
        if self.status and bw + self.GAP + hw <= inner:
            return 20, [self.hint], False
        if not self.status:
            lines = wrap_lines(f, self.hint, inner)
            return self.LINE * len(lines), lines, False
        return 20, wrap_lines(f, self.hint, inner), True

    def heightForWidth(self, w: int) -> int:  # noqa: N802
        inner = max(40.0, w - 2 * self.PAD)
        row1, lines, second = self._foot(inner)
        h = self.PAD + 16 + self.GAP + 24
        if row1:
            h += self.GAP + row1
        if second:
            h += self.GAP + self.LINE * len(lines)
        return int(h + self.PAD)

    def sizeHint(self):
        return QSize(168, self.heightForWidth(168))

    def minimumSizeHint(self):
        return QSize(100, self.heightForWidth(168))

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        box(p, r, R_MD, pal["surface-raised"], pal["line"], 1)
        inner = r.width() - 2 * self.PAD
        text_at(p, QRectF(self.PAD, 16, inner, 16), self.label, sans(12, 600), pal["ink-muted"])
        nf = sans(20, 600, spacing_em=-0.01)
        fm = QFontMetricsF(nf)
        base = 40 + (24 - (fm.ascent() + fm.descent())) / 2 + fm.ascent()
        p.setFont(nf)
        p.setPen(QColor(pal["ink-strong"]))
        p.drawText(QPointF(self.PAD, base), self.value)
        if self.unit:
            p.setFont(sans(14, 500))
            p.setPen(QColor(pal["ink-muted"]))
            p.drawText(QPointF(self.PAD + fm.horizontalAdvance(self.value) + 6, base), self.unit)
        row1, lines, second = self._foot(inner)
        y = 40 + 24 + self.GAP
        f = sans(12, 400)
        x = float(self.PAD)
        if self.status:
            x += draw_badge(p, x, y + 10, self.status, self.status_label, "sm") + self.GAP
        muted = pal["ink-muted"]
        if lines and not second:
            w = r.width() - self.PAD - x
            top = y + (row1 - self.LINE) / 2 if len(lines) == 1 else y
            for i, ln in enumerate(lines):
                text_at(p, QRectF(x, top + i * self.LINE, w, self.LINE), ln, f, muted)
        elif second:
            y2 = y + row1 + self.GAP
            for i, ln in enumerate(lines):
                text_at(p, QRectF(self.PAD, y2 + i * self.LINE, inner, self.LINE), ln, f, muted)


# ------------------------------------------------------------------ baris
class FieldRowW(QWidget):
    """Baris properti (.fr): label, isian atau nilai baca-saja, satuan."""

    def __init__(self, label: str, unit: str, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(31)  # .fr: min-height 30 + garis bawah 1 px (content-box)
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(16, 0, 16, 1)
        self.lay.setSpacing(8)
        self.lbl = Label(label, "field", wrap=True)
        self.lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.lay.addWidget(self.lbl, 1)
        self.unit = Label(unit, "unit")
        self.unit.setFixedWidth(46)
        self.value_w: Optional[QWidget] = None
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def set_value_widget(self, w: QWidget) -> None:
        self.value_w = w
        self.lay.addWidget(w, 0, AL.AlignVCenter)
        self.lay.addWidget(self.unit, 0, AL.AlignVCenter)

    def paintEvent(self, _e):
        p = new_painter(self)
        p.fillRect(QRectF(0, self.height() - 1, self.width(), 1), QColor(theme.p["line"]))


class _Row(QAbstractButton):
    """Dasar baris yang dapat diklik dengan sorotan saat melayang."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hover = False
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


class RelatedRow(_Row):
    """Baris 'Terhubung ke' (.vrow): dua baris teks, klik untuk memilih elemen."""

    def __init__(self, text: str, sub: str, parent=None):
        super().__init__(parent)
        self.text, self.sub = text, sub
        self.setFixedHeight(44)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Pilih " + text)

    def sizeHint(self):
        return QSize(100, 44)

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        if self._hover:
            p.fillRect(r, QColor(pal["surface-sunken"]))
        p.fillRect(QRectF(0, r.height() - 1, r.width(), 1), QColor(pal["line"]))
        f1, f2 = sans(12.5, 600), sans(12, 400)
        w = r.width() - 32
        text_at(p, QRectF(16, 5, w, 16), elide(f1, self.text, w), f1, pal["ink-strong"])
        text_at(p, QRectF(16, 21, w, 17), elide(f2, self.sub, w), f2, pal["ink-muted"])


class HistRow(QWidget):
    """Satu baris riwayat (.hrow): waktu, teks, dan label status."""

    def __init__(self, t: str, text: str, tag: str, kind: str, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 8, 16, 8)
        lay.setSpacing(8)
        self.t = Label(t, "mono-note")
        self.t.setFixedWidth(44)
        self.txt = Label(text, "hist-text" if kind == "past" else "hist-muted", wrap=True)
        self.txt.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        if kind == "future":
            self.txt.set_strike(True)
        self.tag = Tag(tag)
        lay.addWidget(self.t, 0, AL.AlignTop)
        lay.addWidget(self.txt, 1, AL.AlignTop)
        lay.addWidget(self.tag, 0, AL.AlignTop)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        p.fillRect(QRectF(0, self.height() - 1, self.width(), 1), QColor(theme.p["line"]))


class IssueHead(_Row):
    """Badge, pesan, dan rincian temuan (.vm). Klik membuka elemen sasaran."""

    def __init__(self, issue, parent=None):
        super().__init__(parent)
        self.setAccessibleName("Buka " + issue.msg)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 10, 16, 2)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(8)
        tone = {"alarm": "alarm", "caution": "caution"}.get(issue.sev, "offline")
        badge = StatusBadge(tone, SEVERITY_LABEL[issue.sev], "sm")
        msg = Label(issue.msg, "issue-msg", wrap=True)
        msg.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        head.addWidget(badge, 0, AL.AlignVCenter)
        head.addWidget(msg, 1)
        lay.addLayout(head)
        det = Label(issue.det, "note", wrap=True)
        det.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        lay.addWidget(det)
        for w in (badge, msg, det):
            w.setAttribute(TRANSPARENT, True)

    def paintEvent(self, _e):
        if self._hover:
            new_painter(self).fillRect(QRectF(self.rect()), QColor(theme.p["surface-sunken"]))


_CONF_TONE = {"tinggi": "ok", "sedang": "ca", "rendah": ""}


class IssueRow(QWidget):
    """Satu temuan validasi: kepala, kode aturan, sasaran, dan tombol perbaikan.

    `link=False` untuk temuan yang ditampilkan pada elemen sasarannya sendiri (panel properti): barisnya tidak dapat
    diklik karena elemen itu sudah terpilih. Temuan pemeriksa model (`issue.confidence` terisi) menambah tag
    keyakinan, bukti yang dapat dilipat, daftar "Juga menjelaskan", dan tombol Abaikan serta perbaikan.
    `ignored=True` menampilkan temuan yang diabaikan, dengan tombol Pulihkan.
    """

    def __init__(self, issue, doc: Document, state: UiState, link: bool = True, ignored: bool = False, parent=None):
        super().__init__(parent)
        self.issue, self.doc, self.state = issue, doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 9)
        lay.setSpacing(0)
        head = IssueHead(issue)
        target = link and bool(issue.id) and doc.net.get(issue.k, issue.id) is not None
        if target:
            head.clicked.connect(lambda: state.select_el(issue.k, issue.id))
        else:
            head.setCursor(Qt.CursorShape.ArrowCursor)
        if not link:
            head.setAttribute(TRANSPARENT, True)  # tanpa sorotan saat melayang dan tanpa klik
            head.setAccessibleName(issue.msg)
        lay.addWidget(head)
        smart = bool(issue.confidence)
        self.conf_tag = None
        self.evidence_box = None
        self.ops_box = None
        if smart:
            self._build_smart(lay, issue, ignored)
        foot = QHBoxLayout()
        foot.setContentsMargins(16, 4, 16, 0)
        foot.setSpacing(6)
        shown = (code(issue.id) if issue.k == "bus" else issue.id) if issue.id else "Model"
        foot.addWidget(Tag(issue.rule))
        foot.addWidget(Tag(shown))
        foot.addStretch(1)
        if issue.fix is not None:
            btn = TextButton(issue.fix.label, None, "secondary", small=True)
            btn.setAccessibleName("Perbaiki: " + issue.fix.label)
            btn.clicked.connect(lambda: doc.apply_fix(issue))
            foot.addWidget(btn)
        lay.addLayout(foot)
        if smart:
            acts = QHBoxLayout()
            acts.setContentsMargins(16, 6, 16, 0)
            acts.setSpacing(6)
            acts.addStretch(1)
            if ignored:
                b = TextButton("Pulihkan", None, "secondary", small=True)
                b.clicked.connect(lambda: doc.restore_ignored(issue.ignore_key))
                acts.addWidget(b)
            else:
                b = TextButton("Abaikan", None, "secondary", small=True)
                b.clicked.connect(lambda: doc.ignore_issue(issue))
                acts.addWidget(b)
                if issue.patch is not None:
                    fb = TextButton(issue.patch.label, None, "primary", small=True)
                    fb.setAccessibleName(issue.patch.label)
                    if len(issue.patch.ops) > 1:  # label hanya menyebut kolom utama; tooltip memuat semua perubahan
                        fb.setToolTip("\n".join(describe_op(op) for op in issue.patch.ops))
                    fb.clicked.connect(self._apply_patch)
                    acts.addWidget(fb)
            lay.addLayout(acts)
        theme.changed.connect(self._on_theme)

    def _build_smart(self, lay: QVBoxLayout, issue, ignored: bool = False) -> None:
        row = QHBoxLayout()
        row.setContentsMargins(16, 2, 16, 0)
        row.setSpacing(6)
        self.conf_tag = Tag(f"Keyakinan {issue.confidence}", _CONF_TONE.get(issue.confidence, ""))
        row.addWidget(self.conf_tag)
        if issue.evidence:
            self.toggle = TextButton(f"▸ Bukti ({len(issue.evidence)})", None, "secondary", small=True)
            self.toggle.clicked.connect(self._toggle_evidence)
            row.addWidget(self.toggle)
        row.addStretch(1)
        lay.addLayout(row)
        if issue.evidence:
            self.evidence_box = QWidget()
            el = QVBoxLayout(self.evidence_box)
            el.setContentsMargins(24, 4, 16, 0)
            el.setSpacing(2)
            for sentence in issue.evidence:
                lb = Label("· " + sentence, "note", wrap=True)
                lb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
                el.addWidget(lb)
            self.evidence_box.setVisible(False)
            lay.addWidget(self.evidence_box)
        if issue.patch is not None and len(issue.patch.ops) > 1 and not ignored:
            # patch berisi beberapa perubahan (misalnya konduktor beserta R, X, C): semuanya ditampilkan sebelum diterapkan
            self.ops_box = QWidget()
            ol = QVBoxLayout(self.ops_box)
            ol.setContentsMargins(16, 4, 16, 0)
            ol.setSpacing(2)
            ol.addWidget(Label("Perbaikan ini mengubah:", "note"))
            for op in issue.patch.ops:
                lb = Label("· " + describe_op(op), "note", wrap=True)
                lb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
                ol.addWidget(lb)
            lay.addWidget(self.ops_box)
        if issue.explains:
            ids = ", ".join(code(i) if k == "bus" else i for k, i in issue.explains)
            lb = Label("Juga menjelaskan: " + ids, "note", wrap=True)
            lb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
            wrap = QWidget()
            wl = QVBoxLayout(wrap)
            wl.setContentsMargins(16, 4, 16, 0)
            wl.addWidget(lb)
            lay.addWidget(wrap)

    def _toggle_evidence(self) -> None:
        show = not self.evidence_box.isVisible()
        self.evidence_box.setVisible(show)
        self.toggle.set_text(f"{'▾' if show else '▸'} Bukti ({len(self.issue.evidence)})")

    def _apply_patch(self) -> None:
        patch = self.issue.patch
        if not self.doc.apply_patches([patch], patch.label):
            self.state.refresh_analysis()  # model berubah sejak temuan dihitung: hitung ulang dan tampilkan
            self.state.changed.emit("validation")

    def _on_theme(self, _n=None):
        self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        p.fillRect(QRectF(0, self.height() - 1, self.width(), 1), QColor(theme.p["line"]))


def _section(text: str, margins=(16, 12, 16, 6)) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(*margins)
    lay.addWidget(Label(text, "overline", lh=19))
    return w


# ------------------------------------------------------------------ halaman Properti
def selected_fault_point(sel) -> Optional[FaultPoint]:
    """Titik gangguan dari pilihan model: satu bus, atau tengah sirkuit 1 satu saluran; selain itu None."""
    if not sel or sel[0] not in ("bus", "line"):
        return None
    return FaultPoint(sel[0], sel[1], 50.0 if sel[0] == "line" else 0.0, 1)


class PropertiesPage(QWidget):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        self.scroll = VScroll()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.scroll)
        self._sig = None
        self._refs: dict = {}
        self._cards: list = []
        self._res_key = None  # isi bagian Hasil aliran daya yang sedang tergambar; None bila belum digambar

    def refresh(self) -> None:
        doc, st = self.doc, self.state
        e = doc.selected()
        if e is None:
            if self._sig != "summary":
                self._build_summary()
            else:
                self._update_summary()
            return
        kind = doc.selection[0]
        d = describe(doc.net, kind, e, st.ctx())
        sig = (
            kind,
            e.id,
            tuple((f.key, f.kind, f.label, f.options) for f in d.fields),
            tuple((g.key, g.bad, tuple(o[:2] for o in g.options)) for g in d.chips),
            tuple((r.kind, r.id) for r in d.related),
        )
        if sig == self._sig:
            self._update_in_place(d)
        else:
            self._build_selected(d, sig)
        self._sync_profile(kind, e)
        self._sync_result(kind, e)

    # ---- ringkasan model (tanpa pilihan)
    def _cards_data(self) -> list:
        n_e, n_w, _n_i = self.state.counts()
        return summary_cards(self.doc.net, self.state.ctx(), n_e, n_w)

    def _build_summary(self) -> None:
        self.scroll.clear()
        self._sig = "summary"
        self._refs = {}
        lay = self.scroll.lay
        lay.addWidget(_section("Ringkasan model", (16, 12, 16, 8)))
        host = QWidget()
        grid = QGridLayout(host)
        grid.setContentsMargins(16, 0, 16, 12)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self._cards = []
        for i, row in enumerate(self._cards_data()):
            card = Readout(*row)
            self._cards.append(card)
            grid.addWidget(card, i // 2, i % 2)
        lay.addWidget(host)
        lay.addWidget(_section("Frekuensi sistem", (16, 0, 16, 6)))
        fw = QWidget()
        fl = QHBoxLayout(fw)
        fl.setContentsMargins(16, 0, 16, 12)
        fl.setSpacing(6)
        self._refs["freq"] = {}
        for hz in (50.0, 60.0):
            c = Chip(f"{hz:.0f} Hz", self.doc.net.f_hz == hz)
            c.setAccessibleName(f"Frekuensi {hz:.0f} Hz")
            c.clicked.connect(lambda _c=False, v=hz: self._freq(v))
            fl.addWidget(c)
            self._refs["freq"][hz] = c
        fl.addStretch(1)
        lay.addWidget(fw)
        notes = QWidget()
        nl = QVBoxLayout(notes)
        nl.setContentsMargins(16, 4, 16, 16)
        nl.setSpacing(8)
        nl.addWidget(Label("Cara kerja", "overline"))
        for t in (
            "Pilih elemen pada diagram, peta, tabel, atau pohon model untuk melihat dan mengubah properti. "
            "Properti disusun menurut skema tiap jenis elemen.",
            "Alat Bus menempatkan bus pada kanvas. Alat Saluran dan Trafo menghubungkan dua bus. "
            "Saluran baru belum memiliki impedansi, sehingga muncul pada tab Validasi.",
            "Setiap perubahan tercatat pada tab Riwayat dan dapat diurungkan.",
        ):
            nl.addWidget(Label(t, "note", wrap=True))
        lay.addWidget(notes)
        lay.addStretch(1)

    def _freq(self, hz: float) -> None:
        self.doc.set_frequency(hz)
        self._sync_freq()  # klik pada nilai yang sama tidak boleh melepas centang

    def _sync_freq(self) -> None:
        for hz, c in self._refs.get("freq", {}).items():
            c.setChecked(self.doc.net.f_hz == hz)

    def _update_summary(self) -> None:
        self._sync_freq()
        for card, row in zip(self._cards, self._cards_data()):
            card.set_values(*row)

    # ---- elemen terpilih
    def _build_selected(self, d, sig) -> None:
        self.scroll.clear()
        self._sig = sig
        refs = self._refs = {"inputs": {}, "picks": {}, "ro": [], "chips": {}, "related": []}
        lay = self.scroll.lay
        head = QWidget()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 12, 16, 10)
        hl.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(0)
        refs["title"] = Elided(d.title, sans(14, 700), "ink-strong", height=18)
        refs["sub"] = Elided(d.sub, sans(12, 400), "ink-muted", height=17)
        col.addWidget(refs["title"])
        col.addWidget(refs["sub"])
        hl.addLayout(col, 1)
        refs["badge"] = StatusBadge(d.badge, d.status_text, "sm")
        hl.addWidget(refs["badge"], 0, AL.AlignTop)
        lay.addWidget(head)
        lay.addWidget(HLine())
        grouped = {f.key for f in d.fields if f.kind == "chips"}  # digambar di dalam kelompoknya
        for gi, g in enumerate(g for g in d.chips if g.key not in grouped):
            lay.addWidget(self._chip_box(g, (16, 10 if gi == 0 else 6, 16, 6 if gi == 0 else 8)))
        lay.addWidget(HLine())
        for f in d.fields:
            if f.kind == "head":
                lay.addWidget(_section(f.label, (16, 12, 16, 6)))
                lay.addWidget(HLine())
                continue
            if f.kind == "chips":
                lay.addWidget(self._chip_box(next(g for g in d.chips if g.key == f.key), (16, 6, 16, 8)))
                continue
            if f.kind == "pick":
                lay.addWidget(self._pick_box(f, d.title))
                if f.key == "prof":
                    view = refs["profile"] = ProfileView()
                    lay.addWidget(view)
                continue
            row = FieldRowW(f.label, f.unit)
            if f.kind == "ro":
                v = Label(f.value, "field-value")
                v.setAlignment(AL.AlignRight | AL.AlignVCenter)
                refs["ro"].append(v)
            else:
                v = LineInput(f.value, "tx" if f.kind == "txt" else "num", 190 if f.kind == "txt" else 96)
                if f.key in HINT_KEYS:
                    v.setFixedWidth(128)  # muat placeholder "tipikal ..."
                    v.setPlaceholderText(f.hint)
                v.set_bad(f.bad)
                v.setProperty("orig", f.value)
                v.setAccessibleName(f"{f.label} {d.title}")
                v.editingFinished.connect(lambda inp=v, fr=f: self._commit_field(inp, fr))
                refs["inputs"][f.key] = v
            row.set_value_widget(v)
            lay.addWidget(row)
        host = refs["result"] = QWidget()  # bagian Hasil aliran daya, diisi oleh _sync_result
        hl2 = QVBoxLayout(host)
        hl2.setContentsMargins(0, 0, 0, 0)
        hl2.setSpacing(0)
        lay.addWidget(host)
        self._res_key = None
        if d.related:
            lay.addWidget(_section("Terhubung ke", (16, 12, 16, 6)))
            lay.addWidget(HLine())
            for r in d.related:
                row = RelatedRow(r.text, r.sub)
                row.clicked.connect(lambda _c=False, k=r.kind, i=r.id: self.state.select_el(k, i))
                refs["related"].append(row)
                lay.addWidget(row)
        if sig[0] in ("bus", "line"):
            fp = QWidget()
            fl = QHBoxLayout(fp)
            fl.setContentsMargins(16, 12, 16, 0)
            point = TextButton("Jadikan titik gangguan", None, "secondary", small=True)
            point.setToolTip("Buka Hubung singkat mode Satu titik dengan elemen ini sebagai titik gangguan")
            point.clicked.connect(self._set_fault_point)
            fl.addWidget(point)
            fl.addStretch(1)
            lay.addWidget(fp)
        bw = QWidget()
        bl = QHBoxLayout(bw)
        bl.setContentsMargins(16, 12, 16, 16)
        refs["delete"] = TextButton(d.delete_label, "delete", "secondary")
        refs["delete"].clicked.connect(lambda: self.doc.delete_selected())
        bl.addWidget(refs["delete"])
        bl.addStretch(1)
        lay.addWidget(bw)
        lay.addStretch(1)

    def _chip_box(self, g, margins) -> QWidget:
        """Satu pilihan berlabel; chip-nya dicatat di `_refs["chips"]` untuk pembaruan di tempat."""
        w = QWidget()
        wl = QVBoxLayout(w)
        wl.setContentsMargins(*margins)
        wl.setSpacing(6)
        if g.bad:
            wl.addWidget(Label(f"{g.label}: nilai tidak sah", "overline-bad", wrap=True, lh=19))
        else:
            wl.addWidget(Label(g.label, "overline", lh=19))
        flow = FlowLayoutHost()
        chips = self._refs["chips"][g.key] = []
        for val, text, on in g.options:
            c = Chip(text, on)
            c.clicked.connect(lambda _c=False, v=val, k=g.key, lb=g.label: self._chip(k, v, lb))
            flow.add(c)
            chips.append(c)
        wl.addWidget(flow)
        return w

    def _pick_box(self, f, title: str) -> QWidget:
        """Label dan daftar pilihan selebar panel; dicatat di `_refs["picks"]`."""
        w = QWidget()
        wl = QVBoxLayout(w)
        wl.setContentsMargins(16, 6, 16, 8)
        wl.setSpacing(6)
        wl.addWidget(Label(f.label, "overline", lh=19))
        pick = self._refs["picks"][f.key] = PickBox()
        for val, text in f.options:
            pick.addItem(text, val)
        self._set_pick(pick, f)
        pick.setAccessibleName(f"{f.label} {title}")
        # activated hanya dari pengguna, bukan dari pembaruan di tempat
        pick.activated.connect(lambda i, p=pick, k=f.key, lb=f.label: self._chip(k, p.itemData(i), lb))
        wl.addWidget(pick)
        return w

    @staticmethod
    def _set_pick(pick: PickBox, f) -> None:
        pick.setCurrentIndex(next((i for i, (v, _t) in enumerate(f.options) if (v or "") == f.value), 0))
        pick.set_bad(f.bad)

    def _set_fault_point(self) -> None:
        point = selected_fault_point(self.doc.selection)  # pilihan saat diklik: panel dapat diperbarui di tempat
        if point is not None:
            self.state.set_fault_point(point)
            self.state.set_sc_mode("point")
            self.state.set_study("sc")

    def _update_in_place(self, d) -> None:
        refs = self._refs
        refs["title"].set(d.title)
        refs["sub"].set(d.sub)
        refs["badge"].set(d.badge, d.status_text)
        for g in d.chips:
            for c, (_v, _t, on) in zip(refs["chips"][g.key], g.options):
                c.setChecked(on)
        ro_fields = [f for f in d.fields if f.kind == "ro"]
        for w, f in zip(refs["ro"], ro_fields):
            if w.text() != f.value:
                w.setText(f.value)
        for f in d.fields:
            if f.kind in ("ro", "head", "chips"):
                continue
            if f.kind == "pick":
                self._set_pick(refs["picks"][f.key], f)
                continue
            inp = refs["inputs"][f.key]
            # Ketikan yang belum disimpan tidak ditimpa; selain itu isian mengikuti model (mis. setelah urungkan)
            if not (inp.hasFocus() and inp.text() != inp.property("orig")):
                self._set_input(inp, f.value)
            inp.set_bad(f.bad)
            inp.setPlaceholderText(f.hint)
        for row, r in zip(refs["related"], d.related):
            row.text, row.sub = r.text, r.sub
            row.update()
        refs["delete"].set_text(d.delete_label)

    def _sync_profile(self, kind: str, e) -> None:
        view = self._refs.get("profile")
        if view is not None:
            view.set_profile(self.doc.net, kind, e, self.doc.year)

    # ---- hasil aliran daya elemen terpilih
    def _sync_result(self, kind: str, e) -> None:
        """Bagian Hasil aliran daya: hasil sah ditampilkan, hasil usang diganti pesan, belum dihitung tidak tampil.

        Digambar ulang hanya bila isinya berubah. Bagian ini terpisah dari isian di atasnya, sehingga ketikan yang
        belum disimpan tidak terganggu saat hasil berganti.
        """
        st = self.state
        mode = st.pf_status() if kind in ov.DETAIL_KINDS else "none"
        detail = st.pf_view().detail(kind, e) if mode == "fresh" else None
        key = (mode, detail)
        if key == self._res_key:
            return
        self._res_key = key
        lay = self._refs["result"].layout()
        clear_layout(lay)
        if mode == "stale":
            lay.addWidget(_section("Hasil aliran daya", (16, 14, 16, 6)))
            lay.addWidget(_pad(Banner("caution", ov.DETAIL_STALE_TEXT), (16, 0, 16, 12)))
        elif detail is not None:
            self._fill_detail(lay, detail)

    def _fill_detail(self, lay, d) -> None:
        lay.addWidget(_section("Hasil aliran daya", (16, 14, 16, 2)))
        lay.addWidget(_pad(Label(d.note, "note"), (16, 0, 16, 8)))
        if d.banner:
            lay.addWidget(_pad(Banner(*d.banner), (16, 0, 16, 12)))
        if d.cards:
            host = QWidget()
            grid = QGridLayout(host)
            grid.setContentsMargins(16, 0, 16, 12)
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(12)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            for i, card in enumerate(d.cards):
                grid.addWidget(Readout(*card), 0, i)
            lay.addWidget(host)
        if d.rows:
            lay.addWidget(HLine())
            for label, value, unit in d.rows:
                row = FieldRowW(label, unit)
                v = Label(value, "field-value")
                v.setAlignment(AL.AlignRight | AL.AlignVCenter)
                row.set_value_widget(v)
                lay.addWidget(row)
        if d.findings:
            lay.addWidget(_section(f"Temuan perhitungan ({len(d.findings)})", (16, 14, 16, 6)))
            lay.addWidget(HLine())
            for issue in d.findings:
                lay.addWidget(IssueRow(issue, self.doc, self.state, link=False))

    @staticmethod
    def _set_input(inp: LineInput, text: str) -> None:
        inp.setProperty("orig", text)
        if inp.text() != text:
            inp.setText(text)

    def _commit_field(self, inp: LineInput, f) -> None:
        sel = self.doc.selection
        if not sel or inp.text() == inp.property("orig"):
            return
        self.doc.edit_field(sel[0], sel[1], f.key, f.label, inp.text(), f.kind == "txt", f.d)
        # tampilkan nilai terformat dari model (atau kembalikan bila ditolak)
        e = self.doc.selected()
        if e is not None:
            d = describe(self.doc.net, sel[0], e, self.state.ctx())
            for nf in d.fields:
                if nf.key == f.key and nf.kind != "ro":
                    self._set_input(inp, nf.value)
                    inp.set_bad(nf.bad)
                    inp.setPlaceholderText(nf.hint)

    def _chip(self, key: str, val, label: str) -> None:
        sel = self.doc.selection
        if sel:
            self.doc.set_chip(sel[0], sel[1], key, val, label)
        self.refresh()  # pulihkan status centang bila pilihan tidak berubah


# ------------------------------------------------------------------ halaman Validasi
class ValidationPage(QWidget):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        top = QWidget()
        tl = QHBoxLayout(top)
        tl.setContentsMargins(16, 10, 16, 0)
        self.fix_all = TextButton("Perbaiki semua yang berkeyakinan tinggi (0)", None, "primary", small=True)
        self.fix_all.clicked.connect(self._fix_all)
        tl.addWidget(self.fix_all)
        tl.addStretch(1)
        lay.addWidget(top)
        pills = QWidget()
        pills.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        pl = QVBoxLayout(pills)
        pl.setContentsMargins(16, 10, 16, 10)
        self.pill_host = FlowLayoutHost(6, 6)
        pl.addWidget(self.pill_host)
        self.pills: dict = {}
        for key, name in (("all", "Semua"), ("alarm", "Galat"), ("caution", "Peringatan"), ("info", "Info"), ("ign", "Diabaikan")):
            b = LayerPill(name, False, square=False)
            b.clicked.connect(lambda _c=False, k=key: state.set_vfilter(k))
            self.pill_host.add(b)
            self.pills[key] = (b, name)
        lay.addWidget(pills)
        lay.addWidget(HLine())
        self.scroll = VScroll()
        lay.addWidget(self.scroll, 1)
        lay.addWidget(HLine())
        foot = QWidget()
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(16, 10, 16, 10)
        fl.setSpacing(10)
        self.run = TextButton("Jalankan validasi", "validate", "primary")
        self.run.clicked.connect(lambda: state.run_validation())
        fl.addWidget(self.run, 0, AL.AlignVCenter)
        auto = Label("Berjalan otomatis setelah setiap perubahan.", "note", wrap=True)
        auto.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        fl.addWidget(auto, 1, AL.AlignVCenter)
        lay.addWidget(foot)

    def refresh(self) -> None:
        st = self.state
        n_e, n_w, n_i = st.counts()
        counts = {"all": len(st.issues), "alarm": n_e, "caution": n_w, "info": n_i, "ign": len(st.ignored_issues)}
        n_high = len(st.high_confidence())
        self.fix_all.set_text(f"Perbaiki semua yang berkeyakinan tinggi ({n_high})")
        self.fix_all.setEnabled(n_high > 0)
        for key, (b, name) in self.pills.items():
            b.set_text(f"{name} {counts[key]}")
            b.setChecked(st.vfilter == key)
        self.pill_host._relayout()
        self.scroll.clear()
        ign = st.vfilter == "ign"
        items = st.ignored_issues if ign else [i for i in st.issues if st.vfilter == "all" or i.sev == st.vfilter]
        for i in items:
            self.scroll.lay.addWidget(IssueRow(i, self.doc, st, ignored=ign))
        if not items:
            w = QWidget()
            wl = QVBoxLayout(w)
            wl.setContentsMargins(16, 14, 16, 14)
            wl.addWidget(Label("Tidak ada temuan pada filter ini.", "note"))
            self.scroll.lay.addWidget(w)
        self.scroll.lay.addStretch(1)

    # ---------------------------------------------------------------- perbaiki semua
    def _fix_all(self) -> None:
        issues = self.state.high_confidence()
        if not issues:
            return
        lines = [describe_op(op) for i in issues for op in i.patch.ops]
        if not self.confirm_fix_all(lines):
            return
        text = f"Perbaiki semua yang berkeyakinan tinggi ({len(issues)} temuan)"
        if not self.doc.apply_patches([i.patch for i in issues], text):
            self.state.refresh_analysis()  # model berubah sejak temuan dihitung
            self.state.changed.emit("validation")

    def build_fix_all_dialog(self, lines: list) -> QDialog:
        dlg = QDialog(self)
        dlg.setWindowTitle("Perbaiki semua yang berkeyakinan tinggi")
        dlg.setMinimumWidth(380)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        head = Label(f"{len(lines)} perubahan akan diterapkan sebagai satu langkah yang dapat diurungkan:", "body", wrap=True)
        head.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        lay.addWidget(head)
        sc = VScroll()
        sc.setFixedHeight(min(300, 26 * len(lines) + 8))  # daftar panjang digulir
        for ln in lines:
            lb = Label(ln, "note", wrap=True)
            lb.setContentsMargins(8, 3, 8, 3)
            lb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
            sc.lay.addWidget(lb)
        sc.lay.addStretch(1)
        lay.addWidget(sc)
        row = QHBoxLayout()
        row.addStretch(1)
        no = TextButton("Batal", None, "secondary")
        ok = TextButton("Terapkan semua", None, "primary")
        no.clicked.connect(dlg.reject)
        ok.clicked.connect(dlg.accept)
        row.addWidget(no)
        row.addWidget(ok)
        lay.addLayout(row)
        return dlg

    def confirm_fix_all(self, lines: list) -> bool:
        """Dialog konfirmasi berisi seluruh perubahan (dapat diganti saat uji)."""
        return self.build_fix_all_dialog(lines).exec() == QDialog.DialogCode.Accepted


# ------------------------------------------------------------------ halaman Riwayat
class HistoryPage(QWidget):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QWidget()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 10, 16, 10)
        hl.setSpacing(8)
        self.undo = TextButton("Urungkan", "undo", "secondary", small=True)
        self.redo = TextButton("Ulangi", "redo", "secondary", small=True)
        self.undo.clicked.connect(lambda: doc.undo())
        self.redo.clicked.connect(lambda: doc.redo())
        self.count = Label("", "note")
        hl.addWidget(self.undo)
        hl.addWidget(self.redo)
        hl.addStretch(1)
        hl.addWidget(self.count)
        lay.addWidget(head)
        lay.addWidget(HLine())
        self.scroll = VScroll()
        lay.addWidget(self.scroll, 1)

    def refresh(self) -> None:
        doc = self.doc
        self.undo.setEnabled(bool(doc.past))
        self.redo.setEnabled(bool(doc.future))
        self.count.setText(f"{len(doc.past)} tindakan")
        self.scroll.clear()
        for t, txt, tag, kind in doc.history_rows():
            self.scroll.lay.addWidget(HistRow(t, txt, tag, kind))
        self.scroll.lay.addStretch(1)


# ------------------------------------------------------------------ halaman Aliran daya
def _pad(w: QWidget, margins) -> QWidget:
    """Bungkus widget dengan margin."""
    host = QWidget()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(*margins)
    lay.setSpacing(0)
    lay.addWidget(w)
    return host


class Banner(QWidget):
    """Pesan keadaan hasil (usang, sebagian, atau tidak dijalankan): latar dan glif mengikuti nada, teks membungkus."""

    PAD, GLYPH, GAP, LINE = 12, 14, 8, 17

    def __init__(self, tone: str, text: str, parent=None):
        super().__init__(parent)
        self.tone, self.text = tone, text
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.setAccessibleName(text)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def _lines(self, w: float) -> list:
        return wrap_lines(sans(12.5, 400), self.text, max(40.0, w - 2 * self.PAD - self.GLYPH - self.GAP))

    def heightForWidth(self, w: int) -> int:  # noqa: N802
        return int(2 * self.PAD + max(self.GLYPH, self.LINE * len(self._lines(w))))

    def sizeHint(self):
        return QSize(300, self.heightForWidth(300))

    def minimumSizeHint(self):
        return QSize(100, self.heightForWidth(300))

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        box(p, r, R_MD, pal[f"{self.tone}-bg"], pal[f"{self.tone}-fill"], 1)
        draw_glyph(p, self.tone, self.PAD, self.PAD + (self.LINE - self.GLYPH) / 2, self.GLYPH)
        x = self.PAD + self.GLYPH + self.GAP
        f = sans(12.5, 400)
        for i, ln in enumerate(self._lines(r.width())):
            text_at(p, QRectF(x, self.PAD + i * self.LINE, r.width() - x - self.PAD, self.LINE), ln, f, pal[f"{self.tone}-ink"])


class KeyValueBlock(QWidget):
    """Judul kecil dengan nilai di bawahnya, untuk catatan panjang seperti metode dan asumsi."""

    def __init__(self, caption: str, value: str, mono: bool = False, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 7, 16, 8)
        lay.setSpacing(1)
        lay.addWidget(Label(caption, "note"))
        v = Label(value, "field-value" if mono else "field", wrap=True)
        v.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        lay.addWidget(v)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        p.fillRect(QRectF(0, self.height() - 1, self.width(), 1), QColor(theme.p["line"]))


class IslandRowW(_Row):
    """Satu pulau jaringan: judul, neraca ringkas, dan lencana status. Klik memilih bus slack-nya."""

    def __init__(self, row, parent=None):
        super().__init__(parent)
        self.row = row
        self.setFixedHeight(48)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(("Pilih " if row.slack else "") + row.title)
        if not row.slack:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def sizeHint(self):
        return QSize(100, 48)

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        if self._hover and self.row.slack:
            p.fillRect(r, QColor(pal["surface-sunken"]))
        p.fillRect(QRectF(0, r.height() - 1, r.width(), 1), QColor(pal["line"]))
        bw = badge_width(self.row.tone, self.row.tone_label, "sm")
        draw_badge(p, r.width() - 16 - bw, 15, self.row.tone, self.row.tone_label, "sm")
        f1, f2 = sans(12.5, 600), sans(12, 400)
        w1 = r.width() - 32 - bw - 8
        text_at(p, QRectF(16, 5, w1, 20), elide(f1, self.row.title, w1), f1, pal["ink-strong"])
        w2 = r.width() - 32
        text_at(p, QRectF(16, 26, w2, 17), elide(f2, self.row.detail, w2), f2, pal["ink-muted"])


class PowerFlowPage(QWidget):
    """Aliran daya AC: pilih tingkat beban, hitung, lalu baca kartu hasil, neraca, pulau, temuan, dan dasar perhitungan.

    Hasil dihitung atas permintaan (tombol atau F5), tidak otomatis. Bila model, varian, atau tingkat beban
    berubah sesudahnya, hasil ditandai usang tetapi tetap terlihat sampai dihitung ulang.
    """

    ISSUE_CAP = 40  # batas baris temuan yang digambar; temuan terparah lebih dulu
    TABLE_CAP = 60  # batas baris tabel pembangkit dan shunt

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.studies = StudyBar(state)
        lay.addWidget(self.studies)
        lay.addWidget(HLine())
        top = QWidget()
        tl = QHBoxLayout(top)
        tl.setContentsMargins(16, 10, 16, 10)
        tl.setSpacing(6)
        tl.addWidget(Label("Tingkat beban", "overline"), 0, AL.AlignVCenter)
        tl.addSpacing(4)
        self.chips: dict = {}
        for val, text in PF_LEVELS:
            c = Chip(text, abs(state.pf_level - val) < 1e-9)
            c.clicked.connect(lambda _c=False, v=val: self._level(v))
            tl.addWidget(c, 0, AL.AlignVCenter)
            self.chips[val] = c
        tl.addStretch(1)
        lay.addWidget(top)
        # opsi kontrol: chip Batas Q dan kontrol otomatis sebaris (turun baris bila panel sempit)
        ctl = QWidget()
        cl = QHBoxLayout(ctl)
        cl.setContentsMargins(16, 0, 16, 10)
        cl.setSpacing(10)
        cl.addWidget(Label("Kontrol", "overline"), 0, AL.AlignTop)
        self.ctrl_chips = FlowLayoutHost()
        self.option_chips: dict = {}  # atribut UiState -> chip
        for attr, text, tip in (
            ("pf_q_limits", "Batas Q", "Berlakukan batas daya reaktif pembangkit"),
            ("pf_tap_control", "OLTC", "Jalankan kontrol tap OLTC pada trafo berdata OLTC (mesin pandapower)"),
            ("pf_shunt_control", "Shunt", "Jalankan kendali tingkat shunt terkendali (mesin pandapower)"),
            ("pf_dist_slack", "Slack terdistribusi", "Bagi selisih daya ke pembangkit menurut bobot slack (mesin pandapower)"),
        ):
            c = Chip(text, getattr(state, attr))
            c.setToolTip(tip)
            c.clicked.connect(lambda _c=False, a=attr: self._option(a))
            self.ctrl_chips.add(c)
            self.option_chips[attr] = c
        self.q_chip, self.tap_chip = self.option_chips["pf_q_limits"], self.option_chips["pf_tap_control"]
        self.shunt_chip, self.slack_chip = self.option_chips["pf_shunt_control"], self.option_chips["pf_dist_slack"]
        cl.addWidget(self.ctrl_chips, 1)
        lay.addWidget(ctl)
        lay.addWidget(HLine())
        self.scroll = VScroll()
        lay.addWidget(self.scroll, 1)
        lay.addWidget(HLine())
        foot = QWidget()
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(16, 10, 16, 10)
        fl.setSpacing(10)
        self.run = TextButton("Hitung aliran daya", "run", "primary")
        self.run.clicked.connect(lambda: state.run_power_flow())
        self.note = Label("", "note", wrap=True)
        self.note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        fl.addWidget(self.run, 0, AL.AlignVCenter)
        fl.addWidget(self.note, 1, AL.AlignVCenter)
        lay.addWidget(foot)

    def _level(self, val: float) -> None:
        self.state.set_pf_level(val)
        self._sync_chips()  # tombol yang diklik sudah berganti centang sendiri; samakan dengan keadaan

    def _option(self, attr: str) -> None:
        setter = {
            "pf_q_limits": self.state.set_pf_q_limits,
            "pf_tap_control": self.state.set_pf_tap_control,
            "pf_shunt_control": self.state.set_pf_shunt_control,
            "pf_dist_slack": self.state.set_pf_dist_slack,
        }[attr]
        setter(self.option_chips[attr].isChecked())
        self._sync_chips()

    def _sync_chips(self) -> None:
        for val, c in self.chips.items():
            c.setChecked(abs(self.state.pf_level - val) < 1e-9)
        for attr, c in self.option_chips.items():
            c.setChecked(getattr(self.state, attr))

    def refresh(self) -> None:
        st = self.state
        self.studies.sync()
        self._sync_chips()
        res, mode = st.pf_result, st.pf_status()
        self.scroll.clear()
        lay = self.scroll.lay
        if res is None:
            self._intro(lay)
        else:
            self._result(lay, res, mode == "stale")
        lay.addStretch(1)
        self.run.set_text("Hitung ulang" if res is not None else "Hitung aliran daya")
        self.note.setText(f"Varian {self.doc.year}, beban {fm(st.pf_level * 100, 0)} %. Pintasan F5.")

    # ---- belum ada hasil
    def _intro(self, lay) -> None:
        lay.addWidget(_section("Aliran daya AC", (16, 12, 16, 8)))
        notes = QWidget()
        nl = QVBoxLayout(notes)
        nl.setContentsMargins(16, 0, 16, 16)
        nl.setSpacing(8)
        for t in (
            "Hitung aliran daya dengan metode Newton-Raphson untuk varian dan tingkat beban yang dipilih. "
            "Hasilnya berupa tegangan bus, aliran dan pembebanan cabang, rugi, serta temuan pelanggaran.",
            "Beban mengikuti pertumbuhan varian, pembangkit dibagi menurut ketersediaannya, dan bus slack menyerap "
            "selisih daya. Asumsi lengkap tercatat pada Dasar perhitungan begitu hasil muncul.",
            "Data model harus lengkap: saluran memerlukan impedansi, beban memerlukan faktor daya, dan tegangan "
            "saluran harus sama dengan bus di kedua ujungnya.",
        ):
            nl.addWidget(Label(t, "note", wrap=True))
        lay.addWidget(notes)

    # ---- diagnosis tidak konvergen (berjalan di latar)
    def _diagnosis(self, lay) -> None:
        st = self.state
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 8, 16, 0)
        bl.setSpacing(8)
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(10)
        if st.diag_pending:
            self.diag_btn = TextButton("Batalkan", None, "secondary")
            self.diag_btn.clicked.connect(lambda: st.cancel_diagnosis())
            self.diag_btn.setEnabled(not st.diag_cancelling)
            msg = "Membatalkan…" if st.diag_cancelling else "Mencari penyebab…"
        else:
            self.diag_btn = TextButton("Cari penyebab", None, "primary")
            self.diag_btn.clicked.connect(lambda: st.run_diagnosis())
            if not st.diag_possible():
                self.diag_btn.setEnabled(False)
                self.diag_btn.setToolTip("Hitung ulang aliran daya dulu")
            msg = "Menjalankan beberapa uji ulang pada salinan model; model Anda tidak diubah." if st.diag_causes is None else ""
        rl.addWidget(self.diag_btn, 0, AL.AlignVCenter)
        if msg:
            self.diag_msg = Label(msg, "note", wrap=True)
            rl.addWidget(self.diag_msg, 1, AL.AlignVCenter)
        else:
            rl.addStretch(1)
        bl.addWidget(row)
        lay.addWidget(box)
        if st.diag_causes is not None and not st.diag_pending:
            from ..engine.diagnose_pf import causes_to_issues

            lay.addWidget(_section("Penyebab yang paling mungkin", (16, 14, 16, 6)))
            lay.addWidget(HLine())
            if st.diag_causes:
                for i in causes_to_issues(st.diag_causes):
                    lay.addWidget(IssueRow(i, self.doc, st))
            else:
                lay.addWidget(_pad(Label(("Belum ditemukan penyebab sebelum pemeriksaan dihentikan." if st.diag_skipped else "Tidak ditemukan penyebab yang jelas."), "note", wrap=True), (16, 10, 16, 6)))
            if st.diag_skipped:
                t = "Tidak sempat diperiksa: " + "; ".join(st.diag_skipped) + "."
                lay.addWidget(_pad(Label(t, "note", wrap=True), (16, 4, 16, 10)))

    # ---- hasil
    def _result(self, lay, res, stale: bool) -> None:
        st = self.state
        banner = pr.banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
        if st.diag_possible() or (res.status != "blocked" and any(i.rule == "PF07" for i in res.issues)):
            self._diagnosis(lay)
        if res.status != "blocked":  # tanpa angka, spanduk dan temuan sudah cukup
            head = QWidget()
            hl = QVBoxLayout(head)
            hl.setContentsMargins(16, 12, 16, 8)
            hl.setSpacing(2)
            hl.addWidget(Label("Hasil studi, aliran daya", "overline", lh=19))
            hl.addWidget(Label(f"Varian {res.year}, beban {fm(res.level * 100, 0)} %. Newton-Raphson AC.", "note"))
            lay.addWidget(head)

        cards = pr.cards(res)
        if cards:
            host = QWidget()
            grid = QGridLayout(host)
            grid.setContentsMargins(16, 0, 16, 12)
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(12)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            for i, row in enumerate(cards):
                grid.addWidget(Readout(*row), i // 2, i % 2)
            lay.addWidget(host)
            lay.addWidget(_section("Neraca daya", (16, 4, 16, 6)))
            lay.addWidget(HLine())
            for label, value, unit in pr.balance_rows(res):
                row = FieldRowW(label, unit)
                v = Label(value, "field-value")
                v.setAlignment(AL.AlignRight | AL.AlignVCenter)
                row.set_value_widget(v)
                lay.addWidget(row)

        gens = pr.gen_table(res)
        if gens.rows:
            lay.addWidget(_section("Pembangkit", (16, 14, 16, 6)))
            lay.addWidget(TableHead(gens.columns))
            for row in gens.rows[: self.TABLE_CAP]:
                w = TableRowW(gens.columns, row)
                w.clicked.connect(lambda _c=False, k=row.kind, i=row.id: st.select_el(k, i))
                lay.addWidget(w)
            if len(gens.rows) > self.TABLE_CAP:
                more = f"Menampilkan {self.TABLE_CAP} dari {len(gens.rows)} pembangkit."
                lay.addWidget(_pad(Label(more, "note", wrap=True), (16, 4, 16, 10)))

        branches = pr.branch_table(res)
        if branches.rows:
            lay.addWidget(_section("Cabang", (16, 14, 16, 6)))
            lay.addWidget(_pad(Label(branches.note, "note", wrap=True), (16, 0, 16, 8)))
            lay.addWidget(TableHead(branches.columns))
            for row in branches.rows[: self.TABLE_CAP]:
                w = TableRowW(branches.columns, row)
                w.clicked.connect(lambda _c=False, k=row.kind, i=row.id: st.select_el(k, i))
                lay.addWidget(w)
            if len(branches.rows) > self.TABLE_CAP:
                more = f"Menampilkan {self.TABLE_CAP} dari {len(branches.rows)} cabang, terberat lebih dulu."
                lay.addWidget(_pad(Label(more, "note", wrap=True), (16, 4, 16, 10)))

        shunts = pr.shunt_table(res)
        if shunts.rows:
            lay.addWidget(_section("Shunt", (16, 14, 16, 6)))
            lay.addWidget(TableHead(shunts.columns))
            for row in shunts.rows[: self.TABLE_CAP]:
                w = TableRowW(shunts.columns, row)
                w.clicked.connect(lambda _c=False, k=row.kind, i=row.id: st.select_el(k, i))
                lay.addWidget(w)
            if len(shunts.rows) > self.TABLE_CAP:
                more = f"Menampilkan {self.TABLE_CAP} dari {len(shunts.rows)} shunt."
                lay.addWidget(_pad(Label(more, "note", wrap=True), (16, 4, 16, 10)))

        rows = pr.island_rows(res)
        if len(rows) > 1 or any(r.tone != "ok" for r in rows):
            lay.addWidget(_section("Pulau jaringan", (16, 14, 16, 6)))
            lay.addWidget(HLine())
            for r in rows:
                w = IslandRowW(r)
                if r.slack:
                    w.clicked.connect(lambda _c=False, s=r.slack: st.select_el("bus", s))
                lay.addWidget(w)

        lay.addWidget(_section(f"Temuan perhitungan ({len(res.issues)})", (16, 14, 16, 6)))
        lay.addWidget(HLine())
        if res.issues:
            for i in res.issues[: self.ISSUE_CAP]:
                lay.addWidget(IssueRow(i, self.doc, st))
            if len(res.issues) > self.ISSUE_CAP:
                more = f"Menampilkan {self.ISSUE_CAP} dari {len(res.issues)} temuan, mulai dari yang terparah."
                lay.addWidget(_pad(Label(more, "note", wrap=True), (16, 4, 16, 10)))
        else:
            lay.addWidget(_pad(Label("Tidak ada temuan perhitungan.", "note"), (16, 10, 16, 12)))

        if res.status != "blocked":
            lay.addWidget(_section("Dasar perhitungan", (16, 14, 16, 6)))
            lay.addWidget(HLine())
            for caption, value, is_mono in pr.basis_rows(res):
                lay.addWidget(KeyValueBlock(caption, value, is_mono))
            asm = pr.assumptions(res)
            if asm:
                lay.addWidget(_section("Asumsi", (16, 14, 16, 6)))
                notes = QWidget()
                nl = QVBoxLayout(notes)
                nl.setContentsMargins(16, 0, 16, 16)
                nl.setSpacing(6)
                for a in asm:
                    nl.addWidget(Label("\u2022 " + a, "note", wrap=True))
                lay.addWidget(notes)


# ------------------------------------------------------------------ tab Analisis: pemilih studi dan bagian bersama
class StudyBar(QWidget):
    """Pemilih studi di puncak tab Analisis: aliran daya, hubung singkat, tak seimbang, atau deret waktu. Chip turun
    baris bila tidak muat di lebar panel."""

    def __init__(self, state: UiState, parent=None):
        super().__init__(parent)
        self.state = state
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 16, 10)
        flow = FlowLayoutHost()
        self.chips: dict = {}
        for key, name in ps.STUDIES:
            c = Chip(name, state.study == key)
            c.setAccessibleName("Studi " + name)
            c.clicked.connect(lambda _c=False, k=key: self._pick(k))
            flow.add(c)
            self.chips[key] = c
        lay.addWidget(flow)

    def _pick(self, key: str) -> None:
        self.state.set_study(key)
        self.sync()  # klik ulang pilihan yang sama tidak boleh melepas centang

    def sync(self) -> None:
        for k, c in self.chips.items():
            c.setChecked(k == self.state.study)


def _col_rects(width: float, columns, height: float, pad: float = 16, gap: float = 6) -> list:
    """Kotak tiap kolom tabel hasil: kolom berlebar 0 mengisi sisa lebar."""
    fixed = sum(c.width for c in columns if c.width) + gap * (len(columns) - 1)
    flex = max(40.0, width - 2 * pad - fixed)
    x, out = pad, []
    for c in columns:
        w = c.width or flex
        out.append(QRectF(x, 0, w, height))
        x += w + gap
    return out


class TableHead(QWidget):
    """Kepala tabel hasil: judul kolom dan satuannya."""

    H = 28

    def __init__(self, columns, parent=None):
        super().__init__(parent)
        self.columns = columns
        self.setFixedHeight(self.H)
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        p.fillRect(r, QColor(pal["surface-sunken"]))
        p.fillRect(QRectF(0, r.height() - 1, r.width(), 1), QColor(pal["line"]))
        f = sans(11, 600)
        for c, rc in zip(self.columns, _col_rects(r.width(), self.columns, r.height())):
            text = f"{c.title} {c.unit}".strip()
            align = (AL.AlignLeft if c.align == "left" else AL.AlignRight) | AL.AlignVCenter
            text_at(p, rc, elide(f, text, rc.width()), f, pal["ink-muted"], align)


class TableRowW(_Row):
    """Satu baris tabel hasil; klik memilih elemennya.

    Baris yang melewati batas diberi glif status (bentuknya berbeda per status) di depan nama elemen, dan sel nilai
    penyebabnya diberi latar dan warna status, sehingga status tidak bergantung pada warna saja.
    """

    H = 30

    def __init__(self, columns, row, parent=None):
        super().__init__(parent)
        self.columns, self.row = columns, row
        self.setFixedHeight(self.H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Pilih " + row.cells[0].text)
        if row.tip:
            self.setToolTip(row.tip)

    def sizeHint(self):
        return QSize(100, self.H)

    def paintEvent(self, _e):
        p = new_painter(self)
        pal = theme.p
        r = QRectF(self.rect())
        if self._hover:
            p.fillRect(r, QColor(pal["surface-sunken"]))
        p.fillRect(QRectF(0, r.height() - 1, r.width(), 1), QColor(pal["line"]))
        for i, (c, cell, rc) in enumerate(zip(self.columns, self.row.cells, _col_rects(r.width(), self.columns, r.height()))):
            status = self.row.status if i == 0 else cell.status
            flagged = status in ("alarm", "caution")
            align = (AL.AlignLeft if c.align == "left" else AL.AlignRight) | AL.AlignVCenter
            if i == 0:
                f = sans(12.5, 600)
                if flagged:
                    draw_glyph(p, status, rc.left(), (r.height() - 12) / 2, 12)
                    rc = rc.adjusted(17, 0, 0, 0)
                color = pal[f"{status}-ink"] if flagged else pal["ink-strong"]
            else:
                f = mono(12, 500)
                if flagged:
                    box(p, rc.adjusted(-4, 4, 3, -4), 4, pal[f"{status}-bg"], None)
                color = pal[f"{status}-ink"] if flagged else pal["ink"]
            text_at(p, rc, elide(f, cell.text, rc.width()), f, color, align)


def _cards_grid(lay, cards, margins=(16, 0, 16, 12)) -> None:
    host = QWidget()
    grid = QGridLayout(host)
    grid.setContentsMargins(*margins)
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(12)
    grid.setColumnStretch(0, 1)
    grid.setColumnStretch(1, 1)
    for i, row in enumerate(cards):
        grid.addWidget(Readout(*row), i // 2, i % 2)
    lay.addWidget(host)


def _value_rows(lay, rows) -> None:
    for label, value, unit in rows:
        row = FieldRowW(label, unit)
        v = Label(value, "field-value")
        v.setAlignment(AL.AlignRight | AL.AlignVCenter)
        row.set_value_widget(v)
        lay.addWidget(row)


def _issue_rows(lay, issues, doc, st, cap: int) -> None:
    lay.addWidget(_section(f"Temuan perhitungan ({len(issues)})", (16, 14, 16, 6)))
    lay.addWidget(HLine())
    if not issues:
        lay.addWidget(_pad(Label("Tidak ada temuan perhitungan.", "note"), (16, 10, 16, 12)))
        return
    for i in issues[:cap]:
        lay.addWidget(IssueRow(i, doc, st))
    if len(issues) > cap:
        more = f"Menampilkan {cap} dari {len(issues)} temuan, mulai dari yang terparah."
        lay.addWidget(_pad(Label(more, "note", wrap=True), (16, 4, 16, 10)))


def _basis(lay, rows, asm) -> None:
    lay.addWidget(_section("Dasar perhitungan", (16, 14, 16, 6)))
    lay.addWidget(HLine())
    for caption, value, is_mono in rows:
        lay.addWidget(KeyValueBlock(caption, value, is_mono))
    if asm:
        lay.addWidget(_section("Asumsi", (16, 14, 16, 6)))
        notes = QWidget()
        nl = QVBoxLayout(notes)
        nl.setContentsMargins(16, 0, 16, 16)
        nl.setSpacing(6)
        for a in asm:
            nl.addWidget(Label("\u2022 " + a, "note", wrap=True))
        lay.addWidget(notes)


class StudyPage(QWidget):
    """Kerangka halaman studi pada tab Analisis: pemilih studi, satu baris pilihan, isi bergulir, dan tombol hitung.

    Subkelas mengisi `_intro` (belum ada hasil) dan `_result`. Hasil dihitung atas permintaan (tombol atau F5);
    bila model, varian, atau pilihan berubah sesudahnya, hasil ditandai usang tetapi tetap terlihat.
    """

    ISSUE_CAP = 40
    TABLE_CAP = 80  # batas baris tabel yang digambar

    def __init__(self, doc: Document, state: UiState, option_label: str, options, run_text: str, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        self.run_text = run_text
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.studies = StudyBar(state)
        lay.addWidget(self.studies)
        lay.addWidget(HLine())
        top = QWidget()
        tl = QHBoxLayout(top)
        tl.setContentsMargins(16, 10, 16, 10)
        tl.setSpacing(6)
        tl.addWidget(Label(option_label, "overline"), 0, AL.AlignVCenter)
        tl.addSpacing(4)
        self.chips: dict = {}
        for val, text in options:
            c = Chip(text, False)
            c.clicked.connect(lambda _c=False, v=val: self._option(v))
            tl.addWidget(c, 0, AL.AlignVCenter)
            self.chips[val] = c
        tl.addStretch(1)
        lay.addWidget(top)
        lay.addWidget(HLine())
        self.scroll = VScroll()
        lay.addWidget(self.scroll, 1)
        lay.addWidget(HLine())
        foot = QWidget()
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(16, 10, 16, 10)
        fl.setSpacing(10)
        self.run = TextButton(run_text, "run", "primary")
        self.run.clicked.connect(self._run)
        self.note = Label("", "note", wrap=True)
        self.note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        fl.addWidget(self.run, 0, AL.AlignVCenter)
        fl.addWidget(self.note, 1, AL.AlignVCenter)
        lay.addWidget(foot)

    # ---- dikhususkan subkelas
    def _current_option(self):
        raise NotImplementedError

    def _set_option(self, val) -> None:
        raise NotImplementedError

    def _run(self) -> None:
        raise NotImplementedError

    def _result_of(self) -> tuple:
        """(hasil atau None, status none | fresh | stale)."""
        raise NotImplementedError

    def _note(self) -> str:
        raise NotImplementedError

    # ---- bersama
    def _content(self):
        """Layout kosong tempat isi halaman digambar ulang."""
        self.scroll.clear()
        return self.scroll.lay

    def _option(self, val) -> None:
        self._set_option(val)
        self._sync_chips()

    def _sync_chips(self) -> None:
        cur = self._current_option()
        for val, c in self.chips.items():
            c.setChecked(val == cur if isinstance(val, str) else abs(val - cur) < 1e-9)

    def refresh(self) -> None:
        self.studies.sync()
        self._sync_chips()
        res, mode = self._result_of()
        lay = self._content()
        if res is None:
            self._intro(lay)
        else:
            self._result(lay, res, mode == "stale")
        lay.addStretch(1)
        self.run.set_text("Hitung ulang" if res is not None else self.run_text)
        self.note.setText(self._note())

    def _intro_notes(self, lay, title: str, texts) -> None:
        lay.addWidget(_section(title, (16, 12, 16, 8)))
        notes = QWidget()
        nl = QVBoxLayout(notes)
        nl.setContentsMargins(16, 0, 16, 16)
        nl.setSpacing(8)
        for t in texts:
            nl.addWidget(Label(t, "note", wrap=True))
        lay.addWidget(notes)

    def _head(self, lay, title: str, sub: str) -> None:
        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(16, 12, 16, 8)
        hl.setSpacing(2)
        hl.addWidget(Label(title, "overline", lh=19))
        hl.addWidget(Label(sub, "note", wrap=True))
        lay.addWidget(head)

    def _table(self, lay, title: str, table) -> None:
        if not table.rows:
            return
        lay.addWidget(_section(title, (16, 14, 16, 6)))
        if table.note:
            lay.addWidget(_pad(Label(table.note, "note", wrap=True), (16, 0, 16, 8)))
        lay.addWidget(TableHead(table.columns))
        for row in table.rows[: self.TABLE_CAP]:
            w = TableRowW(table.columns, row)
            w.clicked.connect(lambda _c=False, k=row.kind, i=row.id: self.state.select_el(k, i))
            lay.addWidget(w)
        if len(table.rows) > self.TABLE_CAP:
            more = f"Menampilkan {self.TABLE_CAP} dari {len(table.rows)} baris."
            lay.addWidget(_pad(Label(more, "note", wrap=True), (16, 4, 16, 10)))


class FaultPointBox(QWidget):
    """Isian titik gangguan mode Satu titik halaman Hubung singkat: titik, jenis gangguan, posisi dan sirkuit
    (saluran), serta Rf dan Xf. Tidak dibangun ulang saat halaman disegarkan, sehingga ketikan yang belum disimpan
    tidak hilang."""

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        self._shown_point = None  # (jenis, id) titik yang posisinya sedang tampil
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(16, 10, 16, 10)
        hl.setSpacing(6)
        hl.addWidget(Label("Titik gangguan", "overline", lh=19))
        self.point_label = Elided("", sans(13, 600), "ink-strong", height=18)
        hl.addWidget(self.point_label)
        self.set_point = TextButton("Jadikan titik gangguan", None, "secondary", small=True)
        self.set_point.setToolTip("Pakai bus atau saluran yang sedang dipilih sebagai titik gangguan")
        self.set_point.clicked.connect(self._take_selection)
        hl.addWidget(self.set_point, 0, AL.AlignLeft)
        lay.addWidget(head)

        kinds, self.kind_flow = self._chip_group("Jenis gangguan")
        self.kind_chips: dict = {}
        for key, text in ps.FAULT_KINDS:
            c = Chip(text, False)
            c.clicked.connect(lambda _c=False, k=key: self._pick_kind(k))
            self.kind_flow.add(c)
            self.kind_chips[key] = c
        lay.addWidget(kinds)
        lay.addWidget(HLine())

        self.pos_row, self.pos_input = self._input_row("Posisi (%)", "%", "Posisi gangguan dalam persen dari ujung a")
        lay.addWidget(self.pos_row)
        self.ckt_box, self.ckt_flow = self._chip_group("Sirkuit")
        self.ckt_chips: dict = {}
        lay.addWidget(self.ckt_box)
        self.rf_row, self.rf_input = self._input_row("Rf (ohm)", "ohm", "Resistansi gangguan")
        lay.addWidget(self.rf_row)
        self.xf_row, self.xf_input = self._input_row("Xf (ohm)", "ohm", "Reaktansi gangguan")
        lay.addWidget(self.xf_row)

    @staticmethod
    def _chip_group(title: str) -> tuple:
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(16, 6, 16, 8)
        lay.setSpacing(6)
        lay.addWidget(Label(title, "overline", lh=19))
        flow = FlowLayoutHost()
        lay.addWidget(flow)
        return host, flow

    def _input_row(self, label: str, unit: str, name: str) -> tuple:
        row = FieldRowW(label, unit)
        inp = LineInput("", "num")
        inp.setAccessibleName(name)
        inp.editingFinished.connect(self.commit_inputs)
        row.set_value_widget(inp)
        return row, inp

    def _take_selection(self) -> None:
        p = selected_fault_point(self.doc.selection)
        if p is not None:
            self.state.set_fault_point(p)

    def _pick_kind(self, kind: str) -> None:
        self.state.set_fault_kind(kind)
        self.kind_chips[kind].setChecked(True)

    def _pick_circuit(self, k: int) -> None:
        p = self.state.fault_point
        if p is not None:
            self.state.set_fault_point(replace(p, circuit=k))
        self.ckt_chips[k].setChecked(True)

    def _input_values(self) -> list:
        """(isian, nilai model) untuk ketiga isian angka."""
        st = self.state
        p = st.fault_point
        return [(self.pos_input, p.pos if p is not None and p.kind == "line" else None),
                (self.rf_input, st.fault_rf), (self.xf_input, st.fault_xf)]

    def commit_inputs(self) -> None:
        """Simpan isian yang diubah. Isian bukan angka atau negatif ditolak dan dikembalikan."""
        for inp, _value in self._input_values():
            text = inp.text()
            if text == inp.property("orig"):
                continue
            try:
                x = parse_num(text)
            except ValueError:
                x = None
            if x is None or not math.isfinite(x) or (x < 0 and inp is not self.pos_input):
                inp.setText(inp.property("orig"))
                self.doc.set_message(f"{inp.accessibleName()} harus berupa angka yang tidak negatif.")
                continue
            if inp is self.pos_input:
                self.state.set_fault_pos(x)
            elif inp is self.rf_input:
                self.state.set_fault_zf(x, self.state.fault_xf)
            else:
                self.state.set_fault_zf(self.state.fault_rf, x)
            self._show_value(inp, dict(self._input_values())[inp])

    @staticmethod
    def _show_value(inp: LineInput, value) -> None:
        text = "" if value is None else fm(value, 4).rstrip("0").rstrip(",")
        inp.setProperty("orig", text)
        if inp.text() != text:
            inp.setText(text)

    def sync(self) -> None:
        st = self.state
        p = st.fault_point
        e = None if p is None else self.doc.net.get(p.kind, p.id)
        if e is None:
            self.point_label.set("Belum dipilih")
        elif p.kind == "bus":
            self.point_label.set(f"Bus {e.nm}, {code(e.id)}")
        else:
            self.point_label.set(f"Saluran {name_of('line', e)}")
        self.point_label.setToolTip(self.point_label.text())
        self.set_point.setEnabled(selected_fault_point(self.doc.selection) is not None)
        for k, c in self.kind_chips.items():
            c.setChecked(k == st.fault_kind)

        line = e is not None and p.kind == "line"
        self.pos_row.setVisible(line)
        self.ckt_box.setVisible(line)
        n = int(e.ckt or 1) if line else 0
        if len(self.ckt_chips) != n:
            self.ckt_flow.clear()
            self.ckt_chips = {}
            for k in range(1, n + 1):
                c = Chip(str(k), False)
                c.setAccessibleName(f"Sirkuit {k}")
                c.clicked.connect(lambda _c=False, v=k: self._pick_circuit(v))
                self.ckt_flow.add(c)
                self.ckt_chips[k] = c
        for k, c in self.ckt_chips.items():
            c.setChecked(k == p.circuit)
        key = None if p is None else (p.kind, p.id)
        moved, self._shown_point = key != self._shown_point, key
        for inp, value in self._input_values():
            # ketikan yang belum disimpan tidak ditimpa, kecuali posisi milik titik sebelumnya
            typed = inp.hasFocus() and inp.text() != inp.property("orig")
            if not typed or (moved and inp is self.pos_input):
                self._show_value(inp, value)


class ShortCircuitPage(StudyPage):
    """Hubung singkat IEC 60909, kasus maksimum atau minimum, dalam dua mode.

    Semua bus: arus 3 fasa, 2 fasa, dan 1 fasa ke tanah di setiap bus. Satu titik: satu gangguan di bus atau saluran,
    dengan arus cabang, kontribusi sumber, dan tegangan bus. Isian titik gangguan (`FaultPointBox`) berada di atas hasil
    pada area gulir dan tidak dibangun ulang saat halaman disegarkan.
    """

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(doc, state, "Kasus", ps.SC_CASES, "Hitung hubung singkat", parent)
        state.before_run.connect(self._commit_before_run)
        modes = QWidget()
        ml = QHBoxLayout(modes)
        ml.setContentsMargins(16, 10, 16, 10)
        ml.setSpacing(6)
        self.mode_chips: dict = {}
        for key, text in ps.SC_MODES:
            c = Chip(text, False)
            c.clicked.connect(lambda _c=False, k=key: self._pick_mode(k))
            ml.addWidget(c, 0, AL.AlignVCenter)
            self.mode_chips[key] = c
        ml.addStretch(1)
        root = self.layout()
        at = root.indexOf(self.studies) + 2  # sesudah pemilih studi dan garisnya
        root.insertWidget(at, modes)
        root.insertWidget(at + 1, HLine())
        # pilihan standar, hanya mode Semua bus (gangguan satu titik selalu IEC 60909)
        self.std_box = QWidget()
        sl = QVBoxLayout(self.std_box)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(0)
        stds = QWidget()
        tl = QHBoxLayout(stds)
        tl.setContentsMargins(16, 10, 16, 10)
        tl.setSpacing(6)
        tl.addWidget(Label("Standar", "overline"), 0, AL.AlignVCenter)
        tl.addSpacing(4)
        self.std_chips: dict = {}
        for key, text in ps.SC_STANDARDS:
            c = Chip(text, False)
            c.clicked.connect(lambda _c=False, k=key: self._pick_standard(k))
            tl.addWidget(c, 0, AL.AlignVCenter)
            self.std_chips[key] = c
        tl.addStretch(1)
        sl.addWidget(stds)
        sl.addWidget(HLine())
        root.insertWidget(at + 2, self.std_box)

        self.point_box = FaultPointBox(doc, state)
        self.results = QWidget()
        self.results_lay = QVBoxLayout(self.results)
        self.results_lay.setContentsMargins(0, 0, 0, 0)
        self.results_lay.setSpacing(0)
        self.scroll.lay.addWidget(self.point_box)
        self.scroll.lay.addWidget(self.results, 1)

    # isian titik gangguan tetap terjangkau lewat halaman (tes dan pintasan memakai nama lama)
    point_label = property(lambda self: self.point_box.point_label)
    set_point = property(lambda self: self.point_box.set_point)
    kind_chips = property(lambda self: self.point_box.kind_chips)
    pos_row = property(lambda self: self.point_box.pos_row)
    pos_input = property(lambda self: self.point_box.pos_input)
    ckt_box = property(lambda self: self.point_box.ckt_box)
    ckt_chips = property(lambda self: self.point_box.ckt_chips)
    rf_input = property(lambda self: self.point_box.rf_input)
    xf_input = property(lambda self: self.point_box.xf_input)

    def _commit_before_run(self) -> None:
        """F5 dan tombol Hitung ulang di kanvas: ketikan yang belum disimpan ikut dihitung."""
        if self._point_mode():
            self.point_box.commit_inputs()

    def _pick_mode(self, mode: str) -> None:
        self.state.set_sc_mode(mode)
        self.mode_chips[mode].setChecked(True)  # klik ulang tidak melepas centang

    def _pick_standard(self, std: str) -> None:
        self.state.set_sc_standard(std)
        self.std_chips[std].setChecked(True)  # klik ulang tidak melepas centang

    def _point_mode(self) -> bool:
        return self.state.sc_mode == "point"

    def _content(self):
        clear_layout(self.results_lay)
        return self.results_lay

    def _current_option(self):
        return self.state.sc_case

    def _set_option(self, val) -> None:
        self.state.set_sc_case(val)

    def _run(self) -> None:
        if self._point_mode():
            self.point_box.commit_inputs()  # klik tombol tidak memindahkan fokus, jadi ketikan terakhir disimpan dulu
            self.state.run_fault()
        else:
            self.state.run_short_circuit()

    def _result_of(self) -> tuple:
        return self.state.study_result("sc"), self.state.study_status("sc")

    def _note(self) -> str:
        std = "" if self._point_mode() else f", {dict(ps.SC_STANDARDS)[self.state.sc_standard]}"
        return f"Varian {self.doc.year}, kasus {ps.SC_CASE_NAME[self.state.sc_case].lower()}{std}. Pintasan F5."

    def refresh(self) -> None:
        point = self._point_mode()
        for k, c in self.mode_chips.items():
            c.setChecked(k == self.state.sc_mode)
        self.point_box.setVisible(point)
        self.std_box.setVisible(not point)
        for k, c in self.std_chips.items():
            c.setChecked(k == self.state.sc_standard)
        if point:
            self.point_box.sync()
        self.run_text = "Hitung gangguan" if point else "Hitung hubung singkat"
        super().refresh()
        # mesin native; pandapower hanya untuk cek silang, jadi tidak mematikan tombol
        self.run.setEnabled(not point or self.state.fault_point is not None)

    def _intro(self, lay) -> None:
        if self._point_mode():
            if self.state.fault_point is None:
                lay.addWidget(_pad(Label("Pilih titik gangguan", "field"), (16, 12, 16, 0)))
            self._intro_notes(lay, "Gangguan satu titik", (
                "Pilih satu bus atau saluran pada diagram, peta, atau tabel, lalu klik Jadikan titik gangguan. Pada "
                "saluran, posisi dihitung dari ujung a dan sirkuit yang terganggu dapat dipilih.",
                "Hasilnya berupa arus gangguan, arus fasa dan 3I0 di setiap ujung cabang, kontribusi tiap sumber, "
                "dan tegangan fasa sisa di setiap bus. Rf dan Xf adalah impedansi gangguan.",
            ))
            return
        self._intro_notes(lay, "Hubung singkat IEC 60909", (
            "Hitung arus hubung singkat awal simetris Ik\" di setiap bus untuk gangguan 3 fasa, 2 fasa, dan 1 fasa ke "
            "tanah, ditambah arus puncak ip dan arus termal Ith. Kasus maksimum (c = 1,1) untuk rating peralatan, "
            "kasus minimum (c = 1,0) untuk setelan proteksi.",
            "Sumber arus: jaringan luar dari Sk\", mesin sinkron dari X\"d ditambah trafo step-up, inverter dibatasi "
            "arus pengenalnya. Gangguan 1 fasa memakai impedansi urutan nol saluran dan vector group trafo.",
            "Data yang kosong diisi nilai tipikal dan dilaporkan sebagai temuan SC01. Isi Kapasitas pemutus, Rating "
            "puncak, Waktu buka, dan Rating ANSI pada properti bus untuk menilai tugas pemutus.",
            "Standar ANSI menambahkan hasil ANSI/IEEE C37 pendekatan untuk gangguan 3 fasa: Isym, X/R, puncak "
            "first-cycle, dan I interrupting = MF × E/X. Tugas pemutus dinilai menurut standar yang dipilih.",
        ))

    def _fault_result(self, lay, res, stale: bool) -> None:
        banner = ps.fault_banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
        if self.state.fault_point is None:
            lay.addWidget(_pad(Label("Pilih titik gangguan", "field"), (16, 12, 16, 0)))
        if res.status == "ok":
            self._head(lay, "Hasil studi, gangguan satu titik",
                       f"Varian {res.year}, kasus {ps.SC_CASE_NAME[res.options.case].lower()}. Gangguan "
                       f"{dict(ps.FAULT_KINDS)[res.options.kind]}. {res.meta.get('point', '')}.")
        cards = ps.fault_cards(res)
        if cards:
            _cards_grid(lay, cards)
        self._table(lay, "Arus gangguan", ps.fault_point_table(res))
        self._table(lay, "Cabang", ps.fault_branch_table(res))
        self._table(lay, "Sumber", ps.fault_source_table(res))
        self._table(lay, "Tegangan bus", ps.fault_bus_table(res))
        _issue_rows(lay, ps.sort_issues(res.issues), self.doc, self.state, self.ISSUE_CAP)
        if res.status != "blocked":
            _basis(lay, ps.fault_basis_rows(res), list(res.meta.get("assumptions", [])))

    def _result(self, lay, res, stale: bool) -> None:
        if self._point_mode():
            self._fault_result(lay, res, stale)
            return
        st = self.state
        banner = ps.sc_banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
        if res.status != "blocked":
            faults = ", ".join(ps.FAULT_LONG[f] for f in res.faults)
            case = ps.SC_CASE_NAME.get(res.case, res.case).lower()
            if ps.sc_standard(res) == "ansi":
                sub = (f"Varian {res.year}. ANSI/IEEE C37 pendekatan, gangguan 3 fasa, kasus maksimum; IEC 60909 kasus "
                       f"{case} tetap dihitung (gangguan {faults}).")
            else:
                sub = f"Varian {res.year}, kasus {case}. IEC 60909, gangguan {faults}."
            self._head(lay, "Hasil studi, hubung singkat", sub)
        cards = ps.sc_cards(res)
        if cards:
            _cards_grid(lay, cards)
        self._table(lay, "Arus hubung singkat per bus", ps.sc_table(res))
        _issue_rows(lay, ps.sort_issues(res.issues), self.doc, st, self.ISSUE_CAP)
        if res.status != "blocked":
            _basis(lay, ps.sc_basis_rows(res), list(res.meta.get("assumptions", [])))


class UnbalancedPage(StudyPage):
    """Aliran daya tiga fasa tak seimbang: tegangan per fasa, ketidakseimbangan, dan pembebanan per fasa."""

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(doc, state, "Tingkat beban", PF_LEVELS, "Hitung tak seimbang", parent)

    def _current_option(self):
        return self.state.ub_level

    def _set_option(self, val) -> None:
        self.state.set_ub_level(val)

    def _run(self) -> None:
        self.state.run_unbalanced()

    def _result_of(self) -> tuple:
        return self.state.ub_result, self.state.ub_status()

    def _note(self) -> str:
        return f"Varian {self.doc.year}, beban {fm(self.state.ub_level * 100, 0)} %. Pintasan F5."

    def _intro(self, lay) -> None:
        self._intro_notes(lay, "Aliran daya tak seimbang", (
            "Hitung aliran daya tiga fasa dengan beban yang tidak sama di tiap fasa. Hasilnya berupa tegangan fasa A, "
            "B, dan C setiap bus, ketidakseimbangan tegangan (VUF), arus dan pembebanan per fasa, serta arus netral.",
            "Isi Fasa A, B, dan C (%) pada properti beban; ketiganya kosong berarti beban seimbang. Rencana hitung "
            "lain (pulau, slack, pembagian pembangkit) sama dengan aliran daya seimbang.",
            "Mesin native menyelesaikan jaringan urutan positif, negatif, dan nol sekaligus. Bila titik operasi tidak "
            "punya penyelesaian, temuan UB04 menyebut seberapa besar ketidakseimbangan yang masih dapat dilayani.",
        ))

    def _result(self, lay, res, stale: bool) -> None:
        st = self.state
        banner = ps.ub_banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
        if res.status != "blocked":
            self._head(lay, "Hasil studi, tak seimbang", f"Varian {res.year}, beban {fm(res.level * 100, 0)} %. {res.meta.get('engine', '')}.")
        cards = ps.ub_cards(res)
        if cards:
            _cards_grid(lay, cards)
        rows = ps.ub_phase_rows(res)
        if rows and res.status != "blocked":
            lay.addWidget(_section("Beban per fasa", (16, 4, 16, 6)))
            lay.addWidget(HLine())
            _value_rows(lay, rows)
        isl = ps.ub_island_rows(res)
        if len(isl) > 1 or any(r.tone not in ("ok", "offline") for r in isl):
            lay.addWidget(_section("Pulau jaringan", (16, 14, 16, 6)))
            lay.addWidget(HLine())
            for r in isl:
                w = IslandRowW(r)
                if r.slack:
                    w.clicked.connect(lambda _c=False, s=r.slack: st.select_el("bus", s))
                lay.addWidget(w)
        self._table(lay, "Tegangan fasa per bus", ps.ub_bus_table(res))
        self._table(lay, "Pembebanan fasa per cabang", ps.ub_branch_table(res))
        _issue_rows(lay, ps.sort_issues(res.issues), self.doc, st, self.ISSUE_CAP)
        if res.status != "blocked":
            _basis(lay, ps.ub_basis_rows(res), list(res.meta.get("assumptions", [])))


class ProgressBar(QWidget):
    """Bilah kemajuan tipis mengikuti tema."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.done, self.total = 0, 0
        self.setFixedHeight(6)
        self.setAccessibleName("Kemajuan hitungan")
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None):
        self.update()

    def set_progress(self, done: int, total: int) -> None:
        self.done, self.total = done, total
        self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        r = QRectF(self.rect())
        box(p, r, 3, theme.p["surface-sunken"], None)
        if self.total and self.done:
            box(p, QRectF(0, 0, max(6.0, r.width() * self.done / self.total), r.height()), 3, theme.p["action"], None)


class TimeSeriesPage(StudyPage):
    """Deret waktu: periode dan tanggal mulai, hitungan di utas latar dengan kemajuan dan Batalkan, lalu ringkasan
    energi, penggeser jam dengan tombol putar, grafik elemen terpilih, peta panas setahun, operasi kendali, bus dan
    cabang terburuk, temuan, dan asumsi.

    Baris jam, grafik, dan peta panas tidak dibangun ulang: perubahan jam hanya memperbarui label, penggeser, dan
    kursor (`refresh_hour`), dan isi lain dibangun ulang hanya bila hasil, keabsahannya, atau model berganti."""

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(doc, state, "Periode", [(k, name) for k, name, _h in PERIODS], "Hitung deret waktu", parent)
        dates = QWidget()
        dl = QHBoxLayout(dates)
        dl.setContentsMargins(16, 10, 16, 10)
        dl.setSpacing(6)
        dl.addWidget(Label("Mulai", "overline"), 0, AL.AlignVCenter)
        dl.addSpacing(4)
        self.day_pick, self.month_pick = PickBox(), PickBox()
        self.day_pick.setAccessibleName("Tanggal mulai")
        self.month_pick.setAccessibleName("Bulan mulai")
        for n, name in enumerate(MONTH_NAMES, 1):
            self.month_pick.addItem(name, n)
        self.day_pick.activated.connect(lambda _i: self._pick_date())
        self.month_pick.activated.connect(lambda _i: self._pick_date())
        dl.addWidget(self.day_pick, 2)
        dl.addWidget(self.month_pick, 3)
        root = self.layout()
        at = root.indexOf(self.studies) + 4  # sesudah pemilih studi, baris periode, dan garisnya
        root.insertWidget(at, dates)
        root.insertWidget(at + 1, HLine())

        self.bar = ProgressBar()
        self.bar.hide()
        root.insertWidget(root.count() - 2, _pad(self.bar, (16, 6, 16, 0)))  # di atas garis dan kaki halaman
        self.cancel = TextButton("Batalkan", None, "secondary")
        self.cancel.clicked.connect(lambda: state.cancel_time_series())
        self.cancel.hide()
        foot = self.run.parentWidget().layout()
        foot.insertWidget(1, self.cancel, 0, AL.AlignVCenter)
        state.ts_progressed.connect(self._on_progress)

        # isi bergulir: bagian atas (banner, judul, kartu), baris jam dan grafik yang tetap, lalu bagian bawah
        self.top, self.top_lay = self._box()
        self.bottom, self.bottom_lay = self._box()
        self.hour_box = self._hour_box()
        lay = self.scroll.lay
        lay.addWidget(self.top)
        lay.addWidget(self.hour_box)
        lay.addWidget(self.bottom)
        lay.addStretch(1)
        self._built = None  # (hasil, status, model, varian) isi yang terakhir dibangun
        self._plotted = None  # (hasil, kunci, tahunan) grafik dan peta panas yang terakhir diisi

    @staticmethod
    def _box() -> tuple:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        return w, lay

    def _hour_box(self) -> QWidget:
        box_w, lay = self._box()
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(16, 4, 16, 2)
        rl.setSpacing(8)
        self.play = TextButton("\u25b6", None, "secondary", small=True, min_width=32)
        self.play.setAccessibleName("Putar")
        self.play.setToolTip("Putar atau jeda: maju 4 jam per detik")
        self.play.clicked.connect(self.state.toggle_ts_play)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("Jam deret waktu")
        self.slider.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.slider.setMinimumWidth(60)
        self.slider.valueChanged.connect(self._slid)
        self.slider.sliderPressed.connect(lambda: self._slid(self.slider.value()))
        self.hour_label = Label("Terburuk", "note")
        fmx = QFontMetricsF(self.hour_label.font())
        widest = max(fmx.horizontalAdvance(f"{d} 30 {m} 23:00") for d in ("Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min")
                     for m in ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"))
        self.hour_label.setFixedWidth(int(max(widest, fmx.horizontalAdvance("Terburuk"))) + 6)
        rl.addWidget(self.play, 0, AL.AlignVCenter)
        rl.addWidget(self.slider, 1, AL.AlignVCenter)
        rl.addWidget(self.hour_label, 0, AL.AlignVCenter)
        lay.addWidget(_section("Jam", (16, 12, 16, 2)))
        lay.addWidget(row)
        worst = QWidget()
        wl = QHBoxLayout(worst)
        wl.setContentsMargins(16, 2, 16, 4)
        self.worst_btn = TextButton("Terburuk", None, "secondary", small=True)
        self.worst_btn.setToolTip("Kembali ke kondisi terburuk sepanjang periode")
        self.worst_btn.clicked.connect(lambda: self.state.pick_ts_hour(None))
        wl.addWidget(self.worst_btn, 0, AL.AlignVCenter)
        wl.addStretch(1)
        lay.addWidget(worst)
        self.chart_title = Label("", "strong", wrap=True)
        lay.addWidget(_pad(self.chart_title, (16, 10, 16, 2)))
        self.chart = TsChart()
        self.chart.hourPicked.connect(self.state.pick_ts_hour)
        lay.addWidget(_pad(self.chart, (10, 0, 12, 0)))
        self.heatmap = TsHeatmap()
        self.heatmap.hourPicked.connect(self.state.pick_ts_hour)
        self.heat_box = _pad(self.heatmap, (16, 6, 16, 4))
        lay.addWidget(self.heat_box)
        self.heat_note = _pad(Label("Peta panas: kolom = hari, baris = jam 00 sampai 23.", "note", wrap=True),
                              (16, 0, 16, 4))
        lay.addWidget(self.heat_note)
        box_w.hide()
        return box_w

    def _slid(self, value: int) -> None:
        if self.state.ts_can_slide():
            self.state.pick_ts_hour(int(value))  # digeser tangan: pemutaran berhenti

    def _current_option(self):
        return self.state.ts_period

    def _set_option(self, val) -> None:
        self.state.set_ts_period(val)

    def _run(self) -> None:
        self.state.run_time_series()

    def _result_of(self) -> tuple:
        return self.state.ts_result, self.state.ts_status()

    def _pick_date(self) -> None:
        self.state.set_ts_date(self.month_pick.currentData(), self.day_pick.currentData())

    def _note(self) -> str:
        st = self.state
        if not st.ts_running:
            return f"Varian {self.doc.year}. Pintasan F5."
        if st.ts_cancelling:
            return "Membatalkan…"
        done, total = st.ts_progress
        if total and done >= total:  # jam terakhir selesai, statistik dan cek silang masih berjalan
            return "Menyusun hasil dan cek silang…"
        return f"Jam {fm(done)} dari {fm(total)}…"

    def _on_progress(self, done: int, total: int) -> None:
        self.bar.set_progress(done, total)
        self.note.setText(self._note())

    def _content(self):
        clear_layout(self.top_lay)
        clear_layout(self.bottom_lay)
        return self.top_lay

    def refresh(self) -> None:
        st = self.state
        month, day = st.ts_date
        self.month_pick.setCurrentIndex(month - 1)
        if self.day_pick.count() != MONTH_DAYS[month - 1]:
            self.day_pick.clear()
            for d in range(1, MONTH_DAYS[month - 1] + 1):
                self.day_pick.addItem(str(d), d)
        self.day_pick.setCurrentIndex(day - 1)
        for pick in (self.day_pick, self.month_pick):
            pick.setEnabled(st.ts_period != "year")
        res, mode = self._result_of()
        b = self._built
        if res is not None and b is not None and b[0] is res and b[1] == mode and b[2] is self.doc.net \
                and b[3] == self.doc.year:
            # isi sama (mis. jam terburuk <-> per jam, pilihan elemen): tanpa bangun ulang
            self.studies.sync()
            self._sync_chips()
            self.note.setText(self._note())
        else:
            super().refresh()
            self._built = (res, mode, self.doc.net, self.doc.year) if res is not None else None
        self.hour_box.setVisible(res is not None)
        if res is not None:
            self._plot(res)
        self.refresh_hour()
        self.run.setEnabled(not st.ts_running)
        self.cancel.setVisible(st.ts_running)
        self.cancel.setEnabled(not st.ts_cancelling)
        self.bar.set_progress(*st.ts_progress)
        self.bar.setVisible(st.ts_running)

    def _plot(self, res) -> None:
        """Grafik dan peta panas untuk elemen grafik sekarang; diisi ulang hanya bila hasil atau elemennya berganti."""
        st = self.state
        key = st.ts_chart_key()
        yearly = st.ts_period == "year" and res.hours >= 8760
        self.heat_box.setVisible(yearly and key is not None)
        self.heat_note.setVisible(yearly and key is not None)
        self.chart.setVisible(key is not None)
        if key is None:
            self.chart_title.setText("")
            return
        if self._plotted is None or self._plotted[0] is not res or self._plotted[1:] != (key, yearly):
            self.chart.set_series(res, key, st.ts_hour)
            if yearly:
                self.heatmap.set_data(res, key)
            self._plotted = (res, key, yearly)
        kind, _, ident = key.partition(":")
        sel = self.doc.selection
        picked = bool(sel) and f"{sel[0]}:{sel[1]}" == key
        if kind == "bus":
            text = f"Tegangan {code(ident)} (pu)" + ("" if picked else ", bus terburuk")
        else:
            ident, _, side = ident.partition(":")
            text = f"Pembebanan {ident}{' ' + side.upper() if side else ''} (%)"
            if kind == "trafo3" and not side:
                text = f"Pembebanan {ident} (%), belitan terberat"
        self.chart_title.setText(text)

    def refresh_hour(self) -> None:
        """Pembaruan ringan untuk perubahan jam atau pemutaran: label jam, posisi penggeser, tombol putar, dan kursor
        grafik. Isi halaman tidak dibangun ulang."""
        st, res = self.state, self.state.ts_result
        if res is None:
            return
        can = st.ts_can_slide()
        s = self.slider
        s.blockSignals(True)
        s.setRange(0, max(0, res.hours - 1))
        s.setValue(st.ts_hour if st.ts_hour is not None else 0)
        s.blockSignals(False)
        for w in (s, self.play, self.worst_btn):
            w.setEnabled(can)
        self.play.set_text("\u23f8" if st.ts_playing else "\u25b6")
        self.play.setAccessibleName("Jeda" if st.ts_playing else "Putar")
        hour = st.ts_hour if can else None
        self.hour_label.setText("Terburuk" if hour is None else hour_label(res.year, res.start + hour))
        self.chart.set_cursor(hour)

    def _intro(self, lay) -> None:
        self._intro_notes(lay, "Deret waktu", (
            "Hitung aliran daya setiap jam selama satu hari, satu minggu, atau satu tahun. Hasilnya berupa energi beban "
            "dan rugi, porsi terbarukan, beban puncak, serta bus dan cabang yang paling sering melewati batas.",
            "Setiap beban dan pembangkit PLTS/PLTB mengikuti profil. Profil dipilih pada properti elemen atau diimpor "
            "lewat lembar Profil pada Excel; elemen tanpa profil memakai profil tipikal bawaan (data ilustrasi, "
            "dilaporkan sebagai temuan TS01).",
            "Hitungan berjalan di latar: model tetap dapat disunting, dan hitungan dapat dibatalkan.",
        ))

    def _result(self, lay, res, stale: bool) -> None:
        banner = ps.ts_banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
        self._head(lay, "Hasil studi, deret waktu",
                   f"Varian {res.year}, {fm(res.hours)} jam mulai {hour_label(res.year, res.start)}.")
        cards = ps.ts_cards(res)
        if cards:
            _cards_grid(lay, cards)
        # baris jam, grafik, dan peta panas berada di antara bagian atas dan bawah (hour_box)
        low = self.bottom_lay
        self._table(low, "Operasi kendali", ps.ts_ctrl_table(res))
        self._table(low, "10 bus terburuk", ps.ts_bus_table(res))
        self._table(low, "10 cabang terburuk", ps.ts_branch_table(res))
        _issue_rows(low, ps.sort_issues(res.issues), self.doc, self.state, self.ISSUE_CAP)
        _basis(low, ps.ts_basis_rows(res), list(res.assumptions))


# ------------------------------------------------------------------ panel
class RightPanel(Panel):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__("l", parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 0, 0, 0)
        lay.setSpacing(0)
        self.tabs = TabStrip([("prop", "Properti"), ("val", "Validasi"), ("pf", "Analisis"), ("hist", "Riwayat")])
        self.tabs.currentChanged.connect(state.set_rtab)
        lay.addWidget(self.tabs)
        self.stack = QStackedWidget()
        self.prop = PropertiesPage(doc, state)
        self.val = ValidationPage(doc, state)
        self.pf = PowerFlowPage(doc, state)
        self.sc = ShortCircuitPage(doc, state)
        self.ub = UnbalancedPage(doc, state)
        self.ts = TimeSeriesPage(doc, state)
        self.hist = HistoryPage(doc, state)
        for w in (self.prop, self.val, self.pf, self.sc, self.ub, self.ts, self.hist):
            self.stack.addWidget(w)
        lay.addWidget(self.stack, 1)
        self._pages = {"prop": self.prop, "val": self.val, "pf": self.pf, "hist": self.hist}
        self._studies = {"pf": self.pf, "sc": self.sc, "ub": self.ub, "ts": self.ts}  # halaman tab Analisis menurut studi terpilih

    def refresh(self) -> None:
        st, doc = self.state, self.doc
        n_e, n_w, _n_i = st.counts()
        bad = n_e + n_w
        self.tabs.set_badge("val", str(bad) if bad else "", "al" if n_e else "")
        self.tabs.set_badge("hist", str(len(doc.past)) if doc.past else "")
        # lencana tab Analisis: galat dan peringatan dari hasil yang masih sah, semua studi dijumlahkan
        n_bad, alarm = 0, False
        for key in ("pf", "sc", "ub", "ts"):
            res = st.study_result(key)
            if res is not None and st.study_status(key) == "fresh":
                n, al = ps.bad_count(res.issues)
                n_bad, alarm = n_bad + n, alarm or al
        self.tabs.set_badge("pf", str(n_bad) if n_bad else "", "al" if alarm else "")
        self.tabs.set_current(st.rtab)
        page = self._studies[st.study] if st.rtab == "pf" else self._pages[st.rtab]
        self.stack.setCurrentWidget(page)
        page.refresh()

    def refresh_hour(self) -> None:
        """Jam atau pemutaran deret waktu berubah: hanya baris jam dan kursor grafik halaman Deret waktu."""
        if self.stack.currentWidget() is self.ts:
            self.ts.refresh_hour()

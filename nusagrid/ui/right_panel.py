"""Panel kanan: Properti, Validasi, Aliran daya, dan Riwayat."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetricsF
from PySide6.QtWidgets import (
    QAbstractButton,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.constants import SEVERITY_LABEL
from ..core.document import Document
from ..core.viewmodel import describe, summary_cards
from ..engine import overlay as ov
from ..engine import present as pr
from ..fmt import code, fm
from .resources import sans
from .state import PF_LEVELS, UiState
from .theme import theme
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


class IssueRow(QWidget):
    """Satu temuan validasi: kepala, kode aturan, sasaran, dan tombol perbaikan.

    `link=False` untuk temuan yang ditampilkan pada elemen sasarannya sendiri (panel properti): barisnya tidak dapat
    diklik karena elemen itu sudah terpilih.
    """

    def __init__(self, issue, doc: Document, state: UiState, link: bool = True, parent=None):
        super().__init__(parent)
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
        theme.changed.connect(self._on_theme)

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
            tuple((f.key, f.kind, f.label) for f in d.fields),
            tuple((g.key, tuple(o[0] for o in g.options)) for g in d.chips),
            tuple((r.kind, r.id) for r in d.related),
        )
        if sig == self._sig:
            self._update_in_place(d)
        else:
            self._build_selected(d, sig)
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

    def _update_summary(self) -> None:
        for card, row in zip(self._cards, self._cards_data()):
            card.set_values(*row)

    # ---- elemen terpilih
    def _build_selected(self, d, sig) -> None:
        self.scroll.clear()
        self._sig = sig
        refs = self._refs = {"inputs": {}, "ro": [], "chips": {}, "related": []}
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
        for gi, g in enumerate(d.chips):
            w = QWidget()
            wl = QVBoxLayout(w)
            wl.setContentsMargins(16, 10 if gi == 0 else 6, 16, 6 if gi == 0 else 8)
            wl.setSpacing(6)
            wl.addWidget(Label(g.label, "overline", lh=19))
            flow = FlowLayoutHost()
            refs["chips"][g.key] = []
            for val, text, on in g.options:
                c = Chip(text, on)
                c.clicked.connect(lambda _c=False, v=val, k=g.key, lb=g.label: self._chip(k, v, lb))
                flow.add(c)
                refs["chips"][g.key].append(c)
            wl.addWidget(flow)
            lay.addWidget(w)
        lay.addWidget(HLine())
        for f in d.fields:
            row = FieldRowW(f.label, f.unit)
            if f.kind == "ro":
                v = Label(f.value, "field-value")
                v.setAlignment(AL.AlignRight | AL.AlignVCenter)
                refs["ro"].append(v)
            else:
                v = LineInput(f.value, "tx" if f.kind == "txt" else "num", 190 if f.kind == "txt" else 96)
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
        bw = QWidget()
        bl = QHBoxLayout(bw)
        bl.setContentsMargins(16, 12, 16, 16)
        refs["delete"] = TextButton(d.delete_label, "delete", "secondary")
        refs["delete"].clicked.connect(lambda: self.doc.delete_selected())
        bl.addWidget(refs["delete"])
        bl.addStretch(1)
        lay.addWidget(bw)
        lay.addStretch(1)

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
            if f.kind == "ro":
                continue
            inp = refs["inputs"][f.key]
            # Ketikan yang belum disimpan tidak ditimpa; selain itu isian mengikuti model (mis. setelah urungkan)
            if not (inp.hasFocus() and inp.text() != inp.property("orig")):
                self._set_input(inp, f.value)
            inp.set_bad(f.bad)
        for row, r in zip(refs["related"], d.related):
            row.text, row.sub = r.text, r.sub
            row.update()
        refs["delete"].set_text(d.delete_label)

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
        pills = QWidget()
        pills.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        pl = QVBoxLayout(pills)
        pl.setContentsMargins(16, 10, 16, 10)
        self.pill_host = FlowLayoutHost(6, 6)
        pl.addWidget(self.pill_host)
        self.pills: dict = {}
        for key, name in (("all", "Semua"), ("alarm", "Galat"), ("caution", "Peringatan"), ("info", "Info")):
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
        counts = {"all": len(st.issues), "alarm": n_e, "caution": n_w, "info": n_i}
        for key, (b, name) in self.pills.items():
            b.set_text(f"{name} {counts[key]}")
            b.setChecked(st.vfilter == key)
        self.pill_host._relayout()
        self.scroll.clear()
        items = [i for i in st.issues if st.vfilter == "all" or i.sev == st.vfilter]
        for i in items:
            self.scroll.lay.addWidget(IssueRow(i, self.doc, st))
        if not items:
            w = QWidget()
            wl = QVBoxLayout(w)
            wl.setContentsMargins(16, 14, 16, 14)
            wl.addWidget(Label("Tidak ada temuan pada filter ini.", "note"))
            self.scroll.lay.addWidget(w)
        self.scroll.lay.addStretch(1)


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

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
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

    def _sync_chips(self) -> None:
        for val, c in self.chips.items():
            c.setChecked(abs(self.state.pf_level - val) < 1e-9)

    def refresh(self) -> None:
        st = self.state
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

    # ---- hasil
    def _result(self, lay, res, stale: bool) -> None:
        st = self.state
        banner = pr.banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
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
            for caption, value, mono in pr.basis_rows(res):
                lay.addWidget(KeyValueBlock(caption, value, mono))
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


# ------------------------------------------------------------------ panel
class RightPanel(Panel):
    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__("l", parent)
        self.doc, self.state = doc, state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 0, 0, 0)
        lay.setSpacing(0)
        self.tabs = TabStrip([("prop", "Properti"), ("val", "Validasi"), ("pf", "Aliran daya"), ("hist", "Riwayat")])
        self.tabs.currentChanged.connect(state.set_rtab)
        lay.addWidget(self.tabs)
        self.stack = QStackedWidget()
        self.prop = PropertiesPage(doc, state)
        self.val = ValidationPage(doc, state)
        self.pf = PowerFlowPage(doc, state)
        self.hist = HistoryPage(doc, state)
        for w in (self.prop, self.val, self.pf, self.hist):
            self.stack.addWidget(w)
        lay.addWidget(self.stack, 1)
        self._pages = {"prop": self.prop, "val": self.val, "pf": self.pf, "hist": self.hist}

    def refresh(self) -> None:
        st, doc = self.state, self.doc
        n_e, n_w, _n_i = st.counts()
        bad = n_e + n_w
        self.tabs.set_badge("val", str(bad) if bad else "", "al" if n_e else "")
        self.tabs.set_badge("hist", str(len(doc.past)) if doc.past else "")
        pf_bad = [i for i in st.pf_result.issues if i.sev in ("alarm", "caution")] if st.pf_status() == "fresh" else []
        self.tabs.set_badge("pf", str(len(pf_bad)) if pf_bad else "", "al" if any(i.sev == "alarm" for i in pf_bad) else "")
        self.tabs.set_current(st.rtab)
        page = self._pages[st.rtab]
        self.stack.setCurrentWidget(page)
        page.refresh()

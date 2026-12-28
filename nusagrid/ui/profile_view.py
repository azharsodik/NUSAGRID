"""Penampil profil di panel properti Beban dan Pembangkit: 24 jam hari kerja dan akhir pekan, dan satu baris sumber.

Widget lukis sendiri (bukan QtCharts) karena panel properti diperbarui pada setiap pemilihan. Nilainya sama dengan
yang dipakai studi deret waktu: profil beban dan pembangkit bermaksimum di atas 1 dibagi maksimumnya, sedangkan
profil BESS dipotong ke -1..1 (TS06). Profil harian ditampilkan dengan faktor bulan Januari; profil 8.760 jam
sebagai rata-rata per jam hari kerja dan akhir pekan tahun varian.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from ..core.profiles import TYPICAL, Profile, assigned, bess_clip, hourly, lookup, weekend_days
from .resources import sans
from .theme import theme
from .widgets import Label, new_painter, text_at, tw

# (teks legenda, warna tema, gaya garis)
_SERIES = (("Hari kerja", "action", Qt.PenStyle.SolidLine), ("Akhir pekan", "caution-fill", Qt.PenStyle.DashLine))


def day_curves(p: Profile, year: int) -> tuple:
    """(24 nilai hari kerja, 24 nilai akhir pekan, diubah) profil `p` untuk tahun `year`, seperti yang dipakai deret
    waktu. `diubah`: profil BESS yang nilainya dipotong ke -1..1 (profil harian: hanya kurva Januari yang
    ditampilkan; 8.760 jam: seluruh tahun), atau profil jenis lain yang dinormalkan karena maksimumnya di atas 1."""
    vals = hourly(p, year)
    bess = p.kind == "bess"
    if bess:
        vals, changed = bess_clip(vals)
        scale = 1.0
    else:
        peak = float(vals.max())
        changed = peak > 1.0
        scale = peak if changed else 1.0
    if p.hours is None:
        january = p.month[0] if p.month else 1.0
        curves = [[v * january / scale for v in row] for row in p.day]
        if bess:
            clipped = [bess_clip(c) for c in curves]
            curves = [c.tolist() for c, _ in clipped]
            changed = any(flag for _, flag in clipped)
    else:
        weekend = weekend_days(year)
        days = vals.reshape(365, 24) / scale
        curves = [days[~weekend].mean(axis=0).tolist(), days[weekend].mean(axis=0).tolist()]
    return curves[0], curves[1], changed


class _Plot(QWidget):
    H = 72
    TOP = 16  # tinggi baris legenda

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.H)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Grafik profil 24 jam")
        self.curves: tuple = ([], [])
        self.low = 0.0  # batas bawah sumbu tegak (pu): 0, atau -1 untuk profil BESS
        self.note = ""  # keterangan kanan baris legenda
        theme.changed.connect(self._on_theme)

    def _on_theme(self, _n=None) -> None:
        self.update()

    def paintEvent(self, _e):
        p = new_painter(self)
        w, font = float(self.width()), sans(10)
        x = 0.0
        for (text, color, style), _c in zip(_SERIES, self.curves):
            p.setPen(QPen(QColor(theme.p[color]), 1.6, style))
            p.drawLine(QPointF(x, self.TOP / 2), QPointF(x + 14, self.TOP / 2))
            width = tw(font, text)
            text_at(p, QRectF(x + 18, 0, width + 2, self.TOP), text, font, theme.p["ink-muted"])
            x += 18 + width + 14
        if self.note:
            text_at(p, QRectF(0, 0, w, self.TOP), self.note, font, theme.p["ink-muted"],
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top, bottom = self.TOP + 3.0, self.H - 1.0
        low = self.low
        zero = bottom + low / (1.0 - low) * (bottom - top)
        for y in {top, zero, bottom}:  # garis 1 pu, 0, dan batas bawah
            p.fillRect(QRectF(0, y - 0.5, w, 1), QColor(theme.p["line"]))
        for (_text, color, style), curve in zip(_SERIES, self.curves):
            path = QPainterPath()
            for h, v in enumerate(curve):
                at = QPointF(h * (w - 2) / 23 + 1, bottom - (v - low) / (1.0 - low) * (bottom - top))
                path.lineTo(at) if h else path.moveTo(at)
            p.setPen(QPen(QColor(theme.p[color]), 1.6, style))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        p.end()


class ProfileView(QWidget):
    """Profil yang dipakai satu beban atau pembangkit; tersembunyi bila elemen itu tanpa profil."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 0, 16, 8)
        lay.setSpacing(4)
        self.plot = _Plot()
        self.source = Label("", "note", wrap=True)
        self.source.setMinimumWidth(1)  # nama profil tanpa spasi tidak boleh melebarkan panel
        lay.addWidget(self.plot)
        lay.addWidget(self.source)
        self._key = None
        self._source = ""
        self.hide()

    def set_profile(self, net, kind: str, element, year: int) -> None:
        pid, origin = assigned(net, kind, element)
        profile = lookup(net, pid) if pid else None
        key = (profile, origin, year, element.prof, net.load_prof)
        if self._key is not None and key[0] is self._key[0] and key[1:] == self._key[1:]:
            return
        self._key = key
        if profile is None:
            self.plot.curves, self._source = ([], []), ""
            self.hide()
            return
        kerja, libur, changed = day_curves(profile, year)
        name = f"{profile.nm} tipikal (data ilustrasi)" if pid in TYPICAL else profile.nm
        text = f"{'Dipilih' if origin == 'elemen' else 'Bawaan'}: {name}"
        if origin == "tidak-dikenal":
            wanted = element.prof or net.load_prof
            text += f"; id '{wanted}' tidak dikenal atau jenisnya tidak cocok"
        if profile.hours is not None:
            text += f"; rata-rata per jam tahun {year}"
        if changed:
            text += "; dipotong ke −1..1" if profile.kind == "bess" else "; dinormalkan"
        self.plot.curves = (kerja, libur)
        self.plot.note = "faktor Januari" if profile.hours is None and profile.month else ""
        self.plot.low = -1.0 if profile.kind == "bess" else 0.0
        floor = "−1" if profile.kind == "bess" else "0"
        self.plot.setToolTip(f"Sumbu datar jam 00 sampai 23, sumbu tegak {floor} sampai 1 pu.")
        self.plot.update()
        self._source = text
        self.source.setText(text)
        self.show()

    # ---- untuk uji
    def curves(self) -> tuple:
        return list(self.plot.curves[0]), list(self.plot.curves[1])

    def source_text(self) -> str:
        return self._source

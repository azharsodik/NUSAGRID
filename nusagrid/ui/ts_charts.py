"""Grafik deret waktu halaman Analisis: garis satu elemen per jam (QtCharts) dan peta panas setahun (lukis sendiri).

Kunci elemen sama dengan kolom hasil deret waktu: "bus:<id>" untuk tegangan bus, kunci cabang ("line:<id>",
"trafo:<id>", "trafo3:<id>:<sisi>") untuk pembebanan, atau "trafo3:<id>" untuk belitan terberat tiap jam.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np
from PySide6.QtCharts import QCategoryAxis, QChart, QChartView, QLineSeries
from PySide6.QtCore import QMargins, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QFrame, QSizePolicy, QWidget

from ..core.profiles import hour_label
from ..engine.schema import Limits
from ..fmt import fm
from .resources import sans
from .theme import theme

DAYS, DAY_H = 365, 24
# kode status per jam untuk peta panas
NONE, OK, CAUTION, ALARM = 0, 1, 2, 3


def series_values(res, key: str) -> tuple:
    """(nilai per baris hasil sebagai float64 dengan NaN, "bus" | "branch") untuk kunci elemen; KeyError bila tidak
    ada kolomnya."""
    kind, _, ident = key.partition(":")
    if kind == "bus":
        return res.vm[:, list(res.bus_ids).index(ident)].astype(np.float64), "bus"
    keys = list(res.branch_keys)
    if key in keys:
        return res.loading[:, keys.index(key)].astype(np.float64), "branch"
    cols = [j for j, k in enumerate(keys) if k.startswith(key + ":")]  # trafo tiga belitan: belitan terberat
    if not cols:
        raise KeyError(key)
    m = res.loading[:, cols].astype(np.float64)
    top = np.where(np.isnan(m), -np.inf, m).max(axis=1)
    return np.where(np.isfinite(top), top, np.nan), "branch"


def limits_of(res) -> Limits:
    return Limits(**res.meta.get("options", {}).get("limits", {}))


def status_codes(vals: np.ndarray, kind: str, lim: Limits) -> np.ndarray:
    """Kode status per nilai (NONE untuk NaN), aturan sama dengan status_voltage dan status_loading."""
    out = np.full(vals.shape, NONE, dtype=np.uint8)
    fin = np.isfinite(vals)
    v = np.where(fin, vals, 0.0)
    if kind == "bus":
        alarm = (v < lim.v_alarm_low) | (v > lim.v_alarm_high)
        caution = (v < lim.v_caution_low) | (v > lim.v_caution_high)
    else:
        alarm, caution = v >= lim.load_alarm, v >= lim.load_caution
    out[fin] = OK
    out[fin & caution] = CAUTION
    out[fin & alarm] = ALARM
    return out


def reduce_minmax(vals: np.ndarray, groups: int) -> tuple:
    """(baris, nilai) titik yang digambar. Bila jumlah baris lebih dari 2 x `groups`, baris dibagi menjadi paling banyak
    `groups` kelompok berurutan dan setiap kelompok diwakili nilai minimum dan maksimumnya (dua titik, urut waktu);
    baris NaN dilewati."""
    n = len(vals)
    if n <= 2 * groups:
        rows = np.flatnonzero(np.isfinite(vals))
        return rows, vals[rows]
    size = math.ceil(n / groups)
    g = math.ceil(n / size)
    pad = np.full(g * size, np.nan)
    pad[:n] = vals
    m = pad.reshape(g, size)
    fin = np.isfinite(m)
    lo = np.where(fin, m, np.inf).argmin(axis=1)
    hi = np.where(fin, m, -np.inf).argmax(axis=1)
    base = np.arange(g) * size
    a, b = base + lo, base + hi
    rows = np.stack([np.minimum(a, b), np.maximum(a, b)], axis=1)[fin.any(axis=1)].ravel()
    return rows, pad[rows]


def x_ticks(res) -> list:
    """[(label, baris)] sumbu waktu: jam 00/06/12/18 untuk satu hari, nama hari untuk satu minggu, nama bulan untuk
    periode yang lebih panjang."""
    out = []
    if res.hours <= DAY_H:
        for r in range(res.hours):
            h = (res.start + r) % DAY_H
            if h % 6 == 0:
                out.append((f"{h:02d}", r))
    elif res.hours <= 7 * DAY_H:
        for r in range(0, res.hours, DAY_H):
            out.append((hour_label(res.year, res.start + r).split()[0], r))
    else:
        last = None
        for r in range(0, res.hours, DAY_H):
            month = hour_label(res.year, res.start + r).split()[2]
            if month != last:
                out.append((month, r))
                last = month
    return out


def _fill_axis(axis: QCategoryAxis, ticks: list, lo: float, hi: float) -> None:
    for label in axis.categoriesLabels():
        axis.remove(label)
    eps = max(hi - lo, 1.0) * 1e-6
    axis.setStartValue(lo - eps)
    prev = lo - eps
    for label, value in ticks:
        if value > prev:
            axis.append(label, value)
            prev = value
    axis.setRange(lo, hi)


class TsChart(QChartView):
    """Grafik satu elemen sepanjang periode: |V| pu atau pembebanan %, garis batas putus-putus, dan kursor jam
    terpilih. Klik memilih jam terdekat (`hourPicked`)."""

    hourPicked = Signal(int)
    H = 200

    def __init__(self, parent=None):
        chart = QChart()
        chart.legend().hide()
        chart.setMargins(QMargins(2, 6, 8, 0))
        chart.setBackgroundRoundness(0)
        chart.setBackgroundVisible(False)
        super().__init__(chart, parent)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setFixedHeight(self.H)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setBackgroundBrush(QBrush(Qt.BrushStyle.NoBrush))
        self.setStyleSheet("background: transparent;")
        self.setAccessibleName("Grafik deret waktu")
        self.setToolTip("Klik grafik untuk memilih jam itu.")
        self._ax, self._ay = QCategoryAxis(), QCategoryAxis()
        for axis in (self._ax, self._ay):
            axis.setLabelsPosition(QCategoryAxis.AxisLabelsPosition.AxisLabelsPositionOnValue)
            axis.setLabelsFont(sans(10))
        chart.addAxis(self._ax, Qt.AlignmentFlag.AlignBottom)
        chart.addAxis(self._ay, Qt.AlignmentFlag.AlignLeft)
        self._line = QLineSeries()
        self._lims = [QLineSeries(), QLineSeries()]
        self._cursor = QLineSeries()
        for s in (self._line, *self._lims, self._cursor):
            chart.addSeries(s)
            s.attachAxis(self._ax)
            s.attachAxis(self._ay)
        self.key: Optional[str] = None
        self._res = None
        self._kind = "bus"
        self._row: Optional[int] = None
        self._limits: list = []
        self._pts: list = []
        self._yrange = (0.0, 1.0)
        self._groups = 0
        theme.changed.connect(self._apply_theme)
        self._apply_theme()

    # ---- data
    def _groups_now(self) -> int:
        return max(1, self.width())

    def set_series(self, res, key: str, row: Optional[int]) -> None:
        """Tampilkan elemen `key` dari hasil `res` dengan kursor pada baris `row` (None = tanpa kursor)."""
        self._res, self.key = res, key
        vals, self._kind = series_values(res, key)
        lim = limits_of(res)
        self._limits = [lim.v_caution_low, lim.v_caution_high] if self._kind == "bus" else [lim.load_alarm]
        self._groups = self._groups_now()
        rows, ys = reduce_minmax(vals, self._groups)
        self._pts = list(zip(rows.tolist(), ys.tolist()))
        self._line.replace([QPointF(x, y) for x, y in self._pts])
        finite = ys[np.isfinite(ys)]
        lo, hi = (float(finite.min()), float(finite.max())) if len(finite) else (min(self._limits), max(self._limits))
        lo, hi = min(lo, *self._limits), max(hi, *self._limits)
        span = hi - lo
        if span <= 1e-9:
            span = max(abs(hi), 1.0) * 0.02
        lo, hi = lo - 0.06 * span, hi + 0.06 * span
        self._yrange = (lo, hi)
        x_hi = max(1.0, float(res.hours - 1))
        for s, v in zip(self._lims, self._limits + [None]):
            s.replace([] if v is None else [QPointF(0.0, v), QPointF(x_hi, v)])
            s.setVisible(v is not None)
        _fill_axis(self._ax, x_ticks(res), 0.0, x_hi)
        nd = 3 if self._kind == "bus" else 1
        while True:
            labels = [fm(lo + (hi - lo) * i / 4, nd) for i in range(5)]
            if len(set(labels)) == 5 or nd >= 6:
                break
            nd += 1
        _fill_axis(self._ay, [(t, lo + (hi - lo) * i / 4) for i, t in enumerate(labels)], lo, hi)
        self._apply_theme()
        self.set_cursor(row)

    def set_cursor(self, row: Optional[int]) -> None:
        self._row = row
        if row is None or self._res is None:
            self._cursor.replace([])
            self._cursor.setVisible(False)
            return
        lo, hi = self._yrange
        self._cursor.replace([QPointF(float(row), lo), QPointF(float(row), hi)])
        self._cursor.setVisible(True)

    # ---- untuk uji
    def points(self) -> int:
        """Jumlah titik garis yang digambar."""
        return self._line.count()

    def series_points(self) -> list:
        return [(p.x(), p.y()) for p in self._line.points()]

    def limits(self) -> list:
        return list(self._limits)

    def cursor_row(self) -> Optional[int]:
        return self._row

    def axis_labels(self) -> tuple:
        return list(self._ax.categoriesLabels()), list(self._ay.categoriesLabels())

    # ---- tampilan
    def _apply_theme(self, _n=None) -> None:
        pal = theme.p
        pen = QPen(QColor(pal["action"]), 1.6)
        self._line.setPen(pen)
        limit_color = pal["caution-fill"] if self._kind == "bus" else pal["alarm-fill"]
        for s in self._lims:
            p = QPen(QColor(limit_color), 1.2)
            p.setStyle(Qt.PenStyle.DashLine)
            s.setPen(p)
        self._cursor.setPen(QPen(QColor(pal["ink-strong"]), 1.2))
        for axis in (self._ax, self._ay):
            axis.setLabelsColor(QColor(pal["ink-muted"]))
            axis.setGridLineColor(QColor(pal["line"]))
            axis.setLinePenColor(QColor(pal["line-strong"]))
        self.chart().setPlotAreaBackgroundVisible(False)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        res = self._res
        if res is not None and self.key and res.hours > 2 * min(self._groups, self._groups_now()) \
                and self._groups != self._groups_now():
            self.set_series(res, self.key, self._row)  # lebar berubah: ringkasan min/maks disusun ulang

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self._res is None:
            return
        chart = self.chart()
        at = chart.mapFromScene(self.mapToScene(e.position().toPoint()))
        x = chart.mapToValue(at, self._line).x()
        if math.isfinite(x):
            self.hourPicked.emit(max(0, min(self._res.hours - 1, int(round(x)))))

    def mouseMoveEvent(self, e):  # tanpa seret atau pita pilih
        pass

    def mouseReleaseEvent(self, e):
        pass


class TsHeatmap(QWidget):
    """Peta panas setahun: 365 kolom hari x 24 baris jam, warna status tiap sel (ok, peringatan, galat); sel tanpa
    nilai berwarna permukaan cekung. Klik memilih jam itu (`hourPicked`, baris hasil)."""

    hourPicked = Signal(int)
    H = 72

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.H)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Peta panas setahun")
        self.setToolTip("Kolom = hari, baris = jam 00 sampai 23. Klik sel untuk memilih jam itu.")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.key: Optional[str] = None
        self._res = None
        self._codes: Optional[np.ndarray] = None  # (24, 365)
        self._img: Optional[QImage] = None
        theme.changed.connect(self._on_theme)

    def set_data(self, res, key: str) -> None:
        self._res, self.key = res, key
        vals, kind = series_values(res, key)
        codes = np.full(DAYS * DAY_H, NONE, dtype=np.uint8)
        end = min(DAYS * DAY_H, res.start + res.hours)
        codes[res.start:end] = status_codes(vals[: end - res.start], kind, limits_of(res))
        self._codes = np.ascontiguousarray(codes.reshape(DAYS, DAY_H).T)
        self._paint_image()

    def _paint_image(self) -> None:
        if self._codes is None:
            self._img = None
            return
        pal = theme.p
        lut = np.array([QColor(pal[k]).rgba() for k in ("surface-sunken", "ok-fill", "caution-fill", "alarm-fill")],
                       dtype=np.uint32)
        buf = np.ascontiguousarray(lut[self._codes])
        img = QImage(buf.data, DAYS, DAY_H, DAYS * 4, QImage.Format.Format_ARGB32)
        self._img = img.copy()  # salinan memiliki datanya sendiri
        self.update()

    def _on_theme(self, _n=None) -> None:
        self._paint_image()

    def cell_at(self, x: float, y: float) -> tuple:
        """(hari 0..364, jam 0..23) pada titik widget."""
        w, h = max(1, self.width()), max(1, self.height())
        return (max(0, min(DAYS - 1, int(x * DAYS / w))), max(0, min(DAY_H - 1, int(y * DAY_H / h))))

    def paintEvent(self, _e):
        p = QPainter(self)
        r = QRectF(self.rect())
        if self._img is None:
            p.fillRect(r, QColor(theme.p["surface-sunken"]))
        else:
            p.drawImage(r, self._img)
        p.end()

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self._res is None:
            return
        pos = e.position()
        day, hour = self.cell_at(pos.x(), pos.y())
        row = day * DAY_H + hour - self._res.start
        if 0 <= row < self._res.hours:
            self.hourPicked.emit(row)

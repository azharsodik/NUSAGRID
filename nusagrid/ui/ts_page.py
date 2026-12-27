"""Halaman Deret waktu pada tab Analisis panel kanan."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QSlider, QVBoxLayout, QWidget

from ..core.document import Document
from ..core.profiles import hour_label
from ..engine import present_study as ps
from ..engine.timeseries import PERIODS
from ..fmt import code, fm
from .right_panel import Banner, StudyPage, _basis, _cards_grid, _issue_rows, _pad, _section
from .state import MONTH_DAYS, UiState
from .theme import theme
from .ts_charts import HEAT_KINDS, TsChart, TsHeatmap
from .widgets import Chip, HLine, Label, PickBox, TextButton, box, clear_layout, new_painter

AL = Qt.AlignmentFlag
MONTH_NAMES = ("Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
               "November", "Desember")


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
    energi, penggeser jam dengan tombol putar, grafik elemen terpilih (bus, cabang, SOC BESS, atau P PLTS/PLTB dan P
    dibatasi), peta panas setahun, operasi kendali, BESS, pembatasan PLTS/PLTB, bus dan cabang terburuk, temuan, dan
    asumsi. Chip "Batasi PLTS/PLTB" memilih opsi pembatasan daya hitungan berikutnya.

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
        opts = QWidget()
        ol = QHBoxLayout(opts)
        ol.setContentsMargins(16, 8, 16, 8)
        ol.setSpacing(6)
        ol.addWidget(Label("Opsi", "overline"), 0, AL.AlignVCenter)
        ol.addSpacing(4)
        self.curtail = Chip("Batasi PLTS/PLTB", state.ts_curtail)
        self.curtail.setToolTip("Batasi daya PLTS/PLTB berprofil saat surplus tidak dapat diserap slack atau tegangan "
                                "bus melewati batas atas. Berlaku pada hitungan berikutnya.")
        self.curtail.clicked.connect(lambda _c=False: self._toggle_curtail())
        ol.addWidget(self.curtail, 0, AL.AlignVCenter)
        ol.addStretch(1)
        root.insertWidget(at + 2, opts)
        root.insertWidget(at + 3, HLine())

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

    def _toggle_curtail(self) -> None:
        self.state.set_ts_curtail(not self.state.ts_curtail)
        self.curtail.setChecked(self.state.ts_curtail)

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
        self.curtail.setChecked(st.ts_curtail)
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
        kind, _, ident = (key or "").partition(":")
        # peta panas menurut hasil (setahun), bukan pilihan periode sekarang; hanya bus dan cabang berstatus per jam
        heat = res.hours >= 8760 and kind in HEAT_KINDS
        self.heat_box.setVisible(heat)
        self.heat_note.setVisible(heat)
        self.chart.setVisible(key is not None)
        if key is None:
            self.chart_title.setText("")
            return
        if self._plotted is None or self._plotted[0] is not res or self._plotted[1:] != (key, heat):
            self.chart.set_series(res, key, st.ts_hour)
            if heat:
                self.heatmap.set_data(res, key)
            self._plotted = (res, key, heat)
        sel = self.doc.selection
        picked = bool(sel) and f"{sel[0]}:{sel[1]}" == key
        if kind == "bus":
            text = f"Tegangan {code(ident)} (pu)" + ("" if picked else ", bus terburuk")
        elif kind == "soc":
            text = f"SOC {ident} (0–1), batas SOC min dan maks"
        elif kind == "gen":
            text = f"Daya {ident} (MW): P (biru) dan P dibatasi (jingga)"
        else:
            ident, _, side = ident.partition(":")
            text = f"Pembebanan {code(ident)}{' ' + side.upper() if side else ''} (%)"
            if kind == "trafo3" and not side:
                text = f"Pembebanan {code(ident)} (%), belitan terberat"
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
        self._table(low, "BESS", ps.ts_bess_table(res, self.doc.net))
        self._table(low, "Pembatasan", ps.ts_curt_table(res, self.doc.net))
        self._table(low, "10 bus terburuk", ps.ts_bus_table(res))
        self._table(low, "10 cabang terburuk", ps.ts_branch_table(res))
        _issue_rows(low, ps.sort_issues(res.issues), self.doc, self.state, self.ISSUE_CAP)
        _basis(low, ps.ts_basis_rows(res), list(res.assumptions))

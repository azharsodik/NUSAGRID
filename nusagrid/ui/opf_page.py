"""Halaman OPF (aliran daya optimal) pada tab Analisis panel kanan."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QVBoxLayout, QWidget

from ..core.document import Document
from ..core.profiles import hour_index
from ..engine import present_study as ps
from ..engine.opf_period import AC_MAX_TEXT, OpfPeriodResult, ac_too_long
from ..engine.schema import Limits
from ..fmt import code, fm, parse_num
from .right_panel import (Banner, FieldRowW, Readout, StudyPage, TableRowW, _basis, _cards_grid, _issue_rows, _pad,
                          _section)
from .state import MONTH_DAYS, UiState
from .ts_charts import TsChart
from .ts_page import MONTH_NAMES, ProgressBar
from .widgets import Chip, FlowLayoutHost, HLine, Label, LineInput, PickBox, Tag, TextButton, clear_layout

AL = Qt.AlignmentFlag

# isian batas: kunci OpfOptions -> (label, satuan, desimal, bawaan dari Limits)
LIMIT_FIELDS = (
    ("v_min", "Tegangan minimum", "pu", 3, "v_caution_low"),
    ("v_max", "Tegangan maksimum", "pu", 3, "v_caution_high"),
    ("thermal", "Batas pembebanan", "%", 1, "load_alarm"),
)
SLACK_NOTE = "Pembagian P antar pembangkit di bus slack mengikuti aturan aliran daya (proporsional)."
DEFAULT_PICK = (1, 15, 19)  # (bulan, tanggal, jam) awal untuk daftar yang belum dipilih
# panjang OPF periode: (kunci, nama, jam); selain itu jumlah jam diketik pada isian Panjang
OPF_PERIODS = (("day", "Hari", 24), ("week", "Minggu", 168), ("month", "Bulan", 744), ("year", "Tahun", 8760))
PERIOD_HOURS = {key: n for key, _name, n in OPF_PERIODS}
HOURS_MIN, HOURS_MAX = 24, 8760
PERIOD_APPLY_NOTE = "Hasil periode tidak dapat diterapkan ke model."
COMPARE_TIP = ("Hitung juga periode yang sama dengan semua BESS ditahan 0 MW untuk nilai BESS. Matikan untuk memangkas "
               "waktu hitung sekitar separuh; nilai BESS lalu tidak dihitung.")


def _num_text(value, d: int) -> str:
    if value is None:
        return ""
    s = fm(value, d)
    return s.rstrip("0").rstrip(",") if "," in s else s


def _date_of(hour: int) -> tuple:
    """(bulan, tanggal, jam) jam ke-`hour` dalam tahun 8.760 jam."""
    day, h = divmod(hour, 24)
    for month, n in enumerate(MONTH_DAYS, 1):
        if day < n:
            return month, day + 1, h
        day -= n
    raise ValueError(f"Jam {hour} di luar 0 sampai 8759.")


class OpfPage(StudyPage):
    """OPF satu jam: dispatch pembangkit termurah yang memenuhi batas tegangan, termal, P, dan Q. Chip mode AC/DC;
    kondisi (jam dari profil, level tetap, atau periode) dan batas berada di atas hasil dan tidak dibangun ulang.
    Hitungan berjalan di proses terpisah dengan tombol Batal (periode: bilah kemajuan dan sisa waktu). Hasil satu jam:
    kartu, legenda LMP, tabel pembangkit, bus, dan kendala mengikat, "Terapkan dispatch ke model", temuan, asumsi, dan
    ekspor. Hasil periode: kartu, ringkasan, grafik biaya per jam, SOC BESS, dan LMP, tabel jam, pembangkit, dan BESS,
    keterangan bahwa hasil tidak dapat diterapkan, temuan, asumsi, dan ekspor."""

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(doc, state, "Mode", ps.OPF_MODES, "Hitung OPF", parent)
        state.before_run.connect(self._commit_before_run)
        self.cancel = TextButton("Batal", None, "secondary")
        self.cancel.setToolTip("Hentikan hitungan OPF")
        self.cancel.clicked.connect(lambda: state.cancel_opf())
        self.cancel.hide()
        self.run.parentWidget().layout().insertWidget(1, self.cancel, 0, AL.AlignVCenter)
        self.bar = ProgressBar()
        self.bar.hide()
        root = self.layout()
        root.insertWidget(root.count() - 2, _pad(self.bar, (16, 6, 16, 0)))  # di atas garis dan kaki halaman
        state.opf_progressed.connect(self._on_progress)

        self.legend_tags: list = []
        self.opts = self._options_box()
        self.results = QWidget()
        self.results_lay = QVBoxLayout(self.results)
        self.results_lay.setContentsMargins(0, 0, 0, 0)
        self.results_lay.setSpacing(0)
        self.chart_box = self._chart_box()
        self.lower = QWidget()  # tabel periode sesudah grafik
        self.lower_lay = QVBoxLayout(self.lower)
        self.lower_lay.setContentsMargins(0, 0, 0, 0)
        self.lower_lay.setSpacing(0)
        self.apply_box = self._apply_box()
        self.tail = QWidget()  # temuan dan asumsi
        self.tail_lay = QVBoxLayout(self.tail)
        self.tail_lay.setContentsMargins(0, 0, 0, 0)
        self.tail_lay.setSpacing(0)
        self.export_row = self._export_box()
        for w in (self.opts, self.results, self.chart_box, self.lower, self.apply_box, self.tail, self.export_row):
            self.scroll.lay.addWidget(w)
        self.scroll.lay.addStretch(1)
        self._plotted = None  # hasil yang sedang digambar grafik periode
        self._page_tables = None  # (hasil, tabel halaman periode)

    # ---- bagian tetap
    def _options_box(self) -> QWidget:
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(0)

        cond = QWidget()
        cl = QHBoxLayout(cond)
        cl.setContentsMargins(16, 8, 16, 8)
        cl.setSpacing(6)
        cl.addWidget(Label("Kondisi", "overline"), 0, AL.AlignVCenter)
        cl.addSpacing(4)
        self.cond_chips: dict = {}
        for key, text in ps.OPF_CONDITIONS:
            c = Chip(text, False)
            c.clicked.connect(lambda _c=False, k=key: self._pick_condition(k))
            cl.addWidget(c, 0, AL.AlignVCenter)
            self.cond_chips[key] = c
        cl.addStretch(1)
        lay.addWidget(cond)

        self.hour_box = QWidget()
        hl = QVBoxLayout(self.hour_box)
        hl.setContentsMargins(16, 0, 16, 8)
        hl.setSpacing(6)
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        self.day_pick, self.month_pick, self.hour_pick = PickBox(), PickBox(), PickBox()
        self.day_pick.setAccessibleName("Tanggal OPF")
        self.month_pick.setAccessibleName("Bulan OPF")
        self.hour_pick.setAccessibleName("Jam OPF")
        for pick, text in ((self.day_pick, "Tgl"), (self.month_pick, "Bulan"), (self.hour_pick, "Jam")):
            pick.setMinimumContentsLength(3)
            pick.setPlaceholderText(text)
            pick.activated.connect(lambda _i: self._pick_hour())
        for n, name in enumerate(MONTH_NAMES, 1):
            self.month_pick.addItem(name, n)
        for h in range(24):
            self.hour_pick.addItem(f"{h:02d}:00", h)
        rl.addWidget(self.day_pick, 2)
        rl.addWidget(self.month_pick, 3)
        rl.addWidget(self.hour_pick, 2)
        hl.addWidget(row)
        self.peak = Chip("Jam puncak", False)
        self.peak.setToolTip("Pakai jam dengan beban total tertinggi pada varian ini")
        self.peak.clicked.connect(lambda _c=False: self._pick_peak())
        hl.addWidget(self.peak, 0, AL.AlignLeft)
        lay.addWidget(self.hour_box)

        self.level_note = Label("", "note", wrap=True)
        self.level_box = _pad(self.level_note, (16, 0, 16, 8))
        lay.addWidget(self.level_box)
        lay.addWidget(self._period_box())

        self.inputs: dict = {}
        lim = Limits()
        for key, label, unit, d, default in LIMIT_FIELDS:
            fr = FieldRowW(label, unit)
            inp = LineInput("", "num")
            inp.setAccessibleName(label)
            inp.setPlaceholderText(_num_text(getattr(lim, default), d))
            inp.editingFinished.connect(self.commit_inputs)
            fr.set_value_widget(inp)
            lay.addWidget(fr)
            self.inputs[key] = inp
        lay.addWidget(HLine())
        return host

    def _period_box(self) -> QWidget:
        """Pemilih periode seperti VVO periode (panjang dan tanggal mulai), ditambah isian jumlah jam, pilihan
        pembanding tanpa BESS, dan perkiraan waktu hitung."""
        self.period_box = QWidget()
        pb = QVBoxLayout(self.period_box)
        pb.setContentsMargins(0, 0, 0, 0)
        pb.setSpacing(0)
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(16, 0, 16, 8)
        rl.setSpacing(6)
        rl.addWidget(Label("Periode", "overline"), 0, AL.AlignVCenter)
        rl.addSpacing(4)
        self.period_chips: dict = {}
        for key, text, n in OPF_PERIODS:
            c = Chip(text, False)
            c.setToolTip(f"{fm(n)} jam")
            c.clicked.connect(lambda _c=False, k=key: self._pick_period(k))
            rl.addWidget(c, 0, AL.AlignVCenter)
            self.period_chips[key] = c
        rl.addStretch(1)
        pb.addWidget(row)
        drow = QWidget()
        dl = QHBoxLayout(drow)
        dl.setContentsMargins(16, 0, 16, 8)
        dl.setSpacing(6)
        dl.addWidget(Label("Mulai", "overline"), 0, AL.AlignVCenter)
        dl.addSpacing(4)
        self.start_day, self.start_month = PickBox(), PickBox()
        self.start_day.setAccessibleName("Tanggal mulai OPF periode")
        self.start_month.setAccessibleName("Bulan mulai OPF periode")
        for n, name in enumerate(MONTH_NAMES, 1):
            self.start_month.addItem(name, n)
        self.start_day.activated.connect(lambda _i: self._pick_start())
        self.start_month.activated.connect(lambda _i: self._pick_start())
        dl.addWidget(self.start_day, 2)
        dl.addWidget(self.start_month, 3)
        pb.addWidget(drow)
        fr = FieldRowW("Panjang", "jam")
        self.hours_input = LineInput("", "num")
        self.hours_input.setAccessibleName("Panjang periode OPF")
        self.hours_input.setToolTip(f"Jumlah jam {fm(HOURS_MIN)} sampai {fm(HOURS_MAX)}; dipotong di akhir tahun.")
        self.hours_input.editingFinished.connect(self.commit_inputs)
        fr.set_value_widget(self.hours_input)
        pb.addWidget(fr)
        self.compare = QCheckBox("Bandingkan tanpa BESS")
        self.compare.setAccessibleName("Bandingkan tanpa BESS")
        self.compare.setToolTip(COMPARE_TIP)
        self.compare.clicked.connect(lambda on: self._toggle_compare(on))
        pb.addWidget(_pad(self.compare, (16, 6, 16, 2)))
        self.estimate = Label("", "note", wrap=True)
        self.estimate.setAccessibleName("Perkiraan waktu OPF periode")
        pb.addWidget(_pad(self.estimate, (16, 2, 16, 8)))
        return self.period_box

    def _chart_box(self) -> QWidget:
        """Tiga grafik hasil periode: biaya per jam, SOC BESS terpilih, dan LMP min/rata-rata/maks."""
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)

        def chart(title: str, note: str, name: str) -> TsChart:
            bl.addWidget(_section(title, (16, 14, 16, 2)))
            lab = Label(note, "note", wrap=True)
            bl.addWidget(_pad(lab, (16, 0, 16, 2)))
            c = TsChart()
            c.setAccessibleName(name)
            c.setToolTip(note)
            bl.addWidget(_pad(c, (10, 0, 12, 4)))
            return c

        self.cost_chart = chart("Biaya per jam", "Biaya pembangkitan dan keausan BESS tiap jam.",
                                "Grafik biaya per jam OPF periode")
        self.soc_head = _section("SOC BESS", (16, 14, 16, 2))
        bl.addWidget(self.soc_head)
        self.soc_pick = PickBox()
        self.soc_pick.setAccessibleName("BESS pada grafik SOC")
        self.soc_pick.activated.connect(lambda _i: self._plot_soc())
        self.soc_pick_box = _pad(self.soc_pick, (16, 2, 16, 2))
        bl.addWidget(self.soc_pick_box)
        self.soc_chart = TsChart()
        self.soc_chart.setAccessibleName("Grafik SOC BESS OPF periode")
        self.soc_chart.setToolTip("SOC (0 sampai 1) pada akhir tiap jam.")
        self.soc_chart_box = _pad(self.soc_chart, (10, 0, 12, 4))
        bl.addWidget(self.soc_chart_box)
        self.lmp_chart = chart("LMP per jam", "LMP minimum, rata-rata tertimbang beban, dan maksimum antarbus tiap jam.",
                               "Grafik LMP per jam OPF periode")
        box.hide()
        return box

    def _apply_box(self) -> QWidget:
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 12, 16, 8)
        bl.setSpacing(6)
        self.apply = TextButton("Terapkan dispatch ke model", None, "secondary", small=True)
        self.apply.setAccessibleName("Terapkan dispatch ke model")
        self.apply.setToolTip("Tulis P (dan tegangan setelan) hasil OPF ke pembangkit (dapat diurungkan). "
                              "P BESS diset 0 (BESS tidak dioptimalkan di tahap 1).")
        self.apply.clicked.connect(self._apply)
        bl.addWidget(self.apply, 0, AL.AlignLeft)
        self.slack_note = Label(SLACK_NOTE, "note", wrap=True)
        bl.addWidget(self.slack_note)
        self.apply_note = Label(PERIOD_APPLY_NOTE, "note", wrap=True)
        self.apply_note.hide()
        bl.addWidget(self.apply_note)
        box.hide()
        return box

    def _export_box(self) -> QWidget:
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(16, 4, 16, 16)
        rl.setSpacing(8)
        rl.addWidget(Label("Ekspor", "overline"), 0, AL.AlignVCenter)
        rl.addSpacing(4)
        self.export_xlsx = TextButton("Excel", None, "secondary", small=True)
        self.export_xlsx.setAccessibleName("Ekspor Excel")
        self.export_xlsx.clicked.connect(lambda: self.state.opf_export.emit("xlsx"))
        self.export_csv = TextButton("CSV", None, "secondary", small=True)
        self.export_csv.setAccessibleName("Ekspor CSV")
        self.export_csv.clicked.connect(lambda: self.state.opf_export.emit("csv"))
        rl.addWidget(self.export_xlsx, 0, AL.AlignVCenter)
        rl.addWidget(self.export_csv, 0, AL.AlignVCenter)
        rl.addStretch(1)
        row.hide()
        return row

    # ---- pilihan
    def _pick_condition(self, key: str) -> None:
        self.state.set_opf_option(cond=key)
        self.cond_chips[key].setChecked(True)  # klik ulang tidak melepas centang

    def _pick_hour(self) -> None:
        month, day, hour = (p.currentData() if p.currentIndex() >= 0 else d
                            for p, d in zip((self.month_pick, self.day_pick, self.hour_pick), DEFAULT_PICK))
        day = min(day, MONTH_DAYS[month - 1])
        self.state.set_opf_option(hour=hour_index(self.doc.year, month, day) + hour)
        self._sync_options()

    def _pick_peak(self) -> None:
        self.state.set_opf_option(hour=None)
        self._sync_options()

    def _pick_period(self, key: str) -> None:
        opt = self.state.opf_options
        start = 0 if key == "year" else (opt.start if opt.hours != PERIOD_HOURS["year"] else 0)
        self.state.set_opf_option(hours=PERIOD_HOURS[key], start=start)
        self._sync_options()

    def _pick_start(self) -> None:
        month = self.start_month.currentData() or 1
        day = min(self.start_day.currentData() or 1, MONTH_DAYS[month - 1])
        self.state.set_opf_option(start=hour_index(self.doc.year, month, day))
        self._sync_options()

    def _toggle_compare(self, on: bool) -> None:
        self.state.set_opf_option(compare=bool(on))
        self.compare.setChecked(bool(self.state.opf_options.compare))

    def _commit_before_run(self) -> None:
        """F5 dan tombol Hitung ulang di kanvas: ketikan batas yang belum disimpan ikut dihitung."""
        if self.state.study == "opf":
            self.commit_inputs()

    def commit_inputs(self) -> None:
        """Simpan isian batas yang diubah. Isian tidak sah ditolak dan dikembalikan; kosong berarti bawaan."""
        opt = self.state.opf_options
        changes = {}
        for key, label, _unit, _d, _default in LIMIT_FIELDS:
            inp = self.inputs[key]
            text = inp.text().strip()
            if inp.property("orig") is None or text == inp.property("orig"):
                continue
            if not text:
                changes[key] = None
                continue
            try:
                x = parse_num(text)
            except ValueError:
                x = None
            if x is None or not math.isfinite(x):
                why = "harus berupa angka"
            elif key == "thermal":
                why = "" if x > 0 else "harus lebih dari 0"
            else:
                why = "" if 0.5 <= x <= 1.5 else "harus antara 0,5 dan 1,5 pu"
            if why:
                inp.setText(inp.property("orig"))
                self.doc.set_message(f"{label} {why}.")
                continue
            changes[key] = float(x)
        lim = Limits()
        low = changes.get("v_min", opt.v_min)
        high = changes.get("v_max", opt.v_max)
        if (lim.v_caution_low if low is None else low) >= (lim.v_caution_high if high is None else high):
            for key in ("v_min", "v_max"):
                if key in changes:
                    del changes[key]
                    self._show_value(key, getattr(opt, key))
            self.doc.set_message("Tegangan minimum harus lebih kecil dari tegangan maksimum.")
        if changes:
            self.state.set_opf_option(**changes)
        for key in changes:
            self._show_value(key, getattr(self.state.opf_options, key))
        self._commit_hours()

    def _commit_hours(self) -> None:
        """Isian Panjang (jam): bilangan bulat 24 sampai 8.760; isian tidak sah ditolak dan dikembalikan."""
        inp = self.hours_input
        text = inp.text().strip()
        if inp.property("orig") is None or text == inp.property("orig"):
            return
        try:
            x = parse_num(text) if text else None
        except ValueError:
            x = None
        if x is None or not math.isfinite(x) or x != int(x) or not HOURS_MIN <= x <= HOURS_MAX:
            inp.setText(inp.property("orig"))
            self.doc.set_message(f"Panjang periode harus bilangan bulat {fm(HOURS_MIN)} sampai {fm(HOURS_MAX)} jam.")
            return
        self.state.set_opf_option(hours=int(x))
        self._sync_options()

    def _show_value(self, key: str, value) -> None:
        d = next(f[3] for f in LIMIT_FIELDS if f[0] == key)
        inp = self.inputs[key]
        text = _num_text(value, d)
        inp.setProperty("orig", text)
        if inp.text() != text:
            inp.setText(text)

    def _sync_options(self) -> None:
        opt = self.state.opf_options
        for k, c in self.cond_chips.items():
            c.setChecked(k == opt.cond)
        self.hour_box.setVisible(opt.cond == "profile")
        self.level_box.setVisible(opt.cond == "level")
        self.level_note.setText(f"Beban × level aliran daya {fm(self.state.pf_level * 100, 0)} % (diubah pada "
                                "halaman Aliran daya).")
        self.peak.setChecked(opt.hour is None)
        if opt.hour is None:
            month, day, hour = None, None, None
        else:
            month, day, hour = _date_of(opt.hour)
        days = MONTH_DAYS[(month or DEFAULT_PICK[0]) - 1]
        if self.day_pick.count() != days:
            self.day_pick.clear()
            for d in range(1, days + 1):
                self.day_pick.addItem(str(d), d)
        self.month_pick.setCurrentIndex(-1 if month is None else month - 1)
        self.day_pick.setCurrentIndex(-1 if day is None else day - 1)
        self.hour_pick.setCurrentIndex(-1 if hour is None else hour)
        for key, *_rest in LIMIT_FIELDS:
            inp = self.inputs[key]
            if not (inp.hasFocus() and inp.text() != inp.property("orig")):  # ketikan yang belum disimpan dibiarkan
                self._show_value(key, getattr(opt, key))
        self._sync_period(opt)

    def _sync_period(self, opt) -> None:
        self.period_box.setVisible(opt.cond == "period")
        key = next((k for k, n in PERIOD_HOURS.items() if n == opt.hours), None)
        for k, c in self.period_chips.items():
            c.setChecked(k == key)
        smonth, sday, _h = _date_of(max(0, min(int(opt.start), 8759)))
        days = MONTH_DAYS[smonth - 1]
        if self.start_day.count() != days:
            self.start_day.clear()
            for d in range(1, days + 1):
                self.start_day.addItem(str(d), d)
        self.start_month.setCurrentIndex(smonth - 1)
        self.start_day.setCurrentIndex(sday - 1)
        for pick in (self.start_day, self.start_month):
            pick.setEnabled(key != "year")
        inp = self.hours_input
        if not (inp.hasFocus() and inp.text() != inp.property("orig")):
            text = str(int(opt.hours))
            inp.setProperty("orig", text)
            if inp.text() != text:
                inp.setText(text)
        self.compare.setChecked(bool(opt.compare))
        if opt.cond != "period":
            self.estimate.setText("")
        elif opt.mode == "ac" and ac_too_long(opt.start, opt.hours):
            self.estimate.setText(AC_MAX_TEXT)
        else:
            est = self.state.opf_period_estimate()
            self.estimate.setText(f"Perkiraan waktu: sekitar {ps.duration_text(est)}." if est is not None else "")

    # ---- kerangka StudyPage
    def _current_option(self):
        return self.state.opf_options.mode

    def _set_option(self, val) -> None:
        self.state.set_opf_option(mode=val)

    def _run(self) -> None:
        self.commit_inputs()  # klik tombol tidak memindahkan fokus, jadi ketikan terakhir disimpan dulu
        self.state.run_opf_study()

    def _result_of(self) -> tuple:
        return self.state.opf_result, self.state.opf_result_state()

    def _note(self) -> str:
        st = self.state
        if st.opf_running:
            p = st.opf_progress()
            if p is None or p[0] < 1:
                return "Menghitung…"
            word = "Langkah" if st.opf_run_options().mode == "ac" else "Jendela"
            eta = st.opf_eta_s()
            left = "" if eta is None else f", sisa sekitar {ps.duration_text(eta)}"
            return f"{word} {fm(p[0])} dari {fm(p[1])}{left}…"
        return f"Varian {self.doc.year}. Pintasan F5."

    def _on_progress(self, done: int, total: int) -> None:
        """Kemajuan OPF periode: bilah dan catatan diperbarui tanpa membangun ulang halaman."""
        self.bar.set_progress(done, total)
        self.note.setText(self._note())

    def _content(self):
        clear_layout(self.results_lay)
        clear_layout(self.lower_lay)
        clear_layout(self.tail_lay)
        self.legend_tags = []
        return self.results_lay

    def refresh(self) -> None:
        st = self.state
        self._sync_options()
        super().refresh()
        self.results_lay.takeAt(self.results_lay.count() - 1)  # tanpa regangan: tombol tepat di bawah hasil
        self.run.setEnabled(not st.opf_running)
        self.cancel.setVisible(st.opf_running)
        p = st.opf_progress()
        self.bar.set_progress(*(p or (0, 0)))
        self.bar.setVisible(p is not None)
        res, mode = self._result_of()
        period = isinstance(res, OpfPeriodResult)  # tidak dapat diterapkan: tombol diganti keterangan
        self.apply_box.setVisible(res is not None and (period or res.status in ps.OPF_SOLVED))
        self.apply.setVisible(not period)
        self.slack_note.setVisible(not period)
        self.apply_note.setVisible(period)
        self.apply.setEnabled(st.opf_can_apply())
        self._plot(res if period else None)
        self.export_row.setVisible(res is not None)
        for b in (self.export_xlsx, self.export_csv):
            b.setEnabled(st.opf_status() == "fresh")

    # ---- grafik periode
    def _plot(self, res) -> None:
        show = res is not None and res.status in ps.OPF_SOLVED and res.hours > 0
        self.chart_box.setVisible(show)
        if not show:
            self._plotted = None
            return
        if self._plotted is res:
            return
        self._plotted = res
        self.cost_chart.set_series(res, "opf:cost", None)
        self.lmp_chart.set_series(res, "opf:lmp", None)
        self.soc_pick.clear()
        for bid in res.bess_ids:
            self.soc_pick.addItem(code(bid), bid)
        has = bool(res.bess_ids)
        for w in (self.soc_head, self.soc_pick_box, self.soc_chart_box):
            w.setVisible(has)
        self.soc_pick_box.setVisible(len(res.bess_ids) > 1)
        if has:
            self.soc_pick.setCurrentIndex(0)
            self._plot_soc()

    def _plot_soc(self) -> None:
        res, bid = self._plotted, self.soc_pick.currentData()
        if res is not None and bid is not None:
            self.soc_chart.set_series(res, f"opf:soc:{bid}", None)

    def _intro(self, lay) -> None:
        self._intro_notes(lay, "Aliran daya optimal (OPF)", (
            "Cari dispatch pembangkit termurah untuk satu jam yang memenuhi batas tegangan, pembebanan cabang, serta "
            "batas P dan Q pembangkit.",
            "Hasilnya: biaya per jam, LMP (biaya tambahan 1 MW) tiap bus, dan kendala yang mengikat. Dispatch dapat "
            "diterapkan ke model.",
            "Isi biaya pembangkit pada tab Properti; field kosong memakai biaya tipikal per jenis.",
        ))

    def _result(self, lay, res, stale: bool) -> None:
        if isinstance(res, OpfPeriodResult):
            self._period_result(lay, res, stale)
            return
        banner = ps.opf_banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
        self._head(lay, "Hasil studi, OPF", f"Varian {res.year}, {res.hour_label}.")
        if res.status in ps.OPF_SOLVED:
            _cards_grid(lay, ps.opf_cards(res))
            self._colors(lay)
            self._named_table(lay, "gen", "Pembangkit", ps.opf_gen_table(res, self.doc.net))
            self._named_table(lay, "bus", "Bus (LMP)", ps.opf_lmp_table(res, self.doc.net))
            binding = ps.opf_binding_table(res, self.doc.net)
            if binding.rows:
                self._named_table(lay, "binding", "Kendala mengikat", binding)
            else:
                lay.addWidget(_section("Kendala mengikat", (16, 14, 16, 6)))
                lay.addWidget(_pad(Label("Tidak ada kendala yang mengikat.", "note"), (16, 0, 16, 8)))
        else:  # tanpa dispatch: satu kartu selebar panel dengan petunjuknya
            lay.addWidget(_pad(Readout(*ps.opf_status_card(res)), (16, 12, 16, 12)))
        _issue_rows(self.tail_lay, ps.sort_issues(res.issues), self.doc, self.state, self.ISSUE_CAP)
        _basis(self.tail_lay, ps.opf_basis_rows(res), list(res.assumptions))

    def _period_result(self, lay, res, stale: bool) -> None:
        banner = ps.opf_period_banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
        self._head(lay, "Hasil studi, OPF periode", f"Varian {res.year}, {res.label}.")
        if res.status in ps.OPF_SOLVED:
            _cards_grid(lay, ps.opf_period_cards(res))
            self._colors(lay)
            if self._page_tables is None or self._page_tables[0] is not res:
                self._page_tables = (res, ps.opf_period_page_tables(res, self.TABLE_CAP))
            tables = self._page_tables[1]
            self._named_table(lay, "ringkasan", "Ringkasan periode", tables["ringkasan"])
            self._named_table(self.lower_lay, "jam", "Per jam", tables["jam"])
            self._named_table(self.lower_lay, "pembangkit", "Pembangkit", tables["pembangkit"])
            self._named_table(self.lower_lay, "bess", "BESS", tables["bess"])
        else:
            lay.addWidget(_pad(Readout(*ps.opf_status_card(res)), (16, 12, 16, 12)))
        _issue_rows(self.tail_lay, ps.sort_issues(res.issues), self.doc, self.state, self.ISSUE_CAP)
        _basis(self.tail_lay, ps.opf_period_basis_rows(res), list(res.assumptions))

    def _named_table(self, lay, name: str, title: str, table) -> None:
        """Tabel hasil; setiap barisnya diberi properti "table" = `name`."""
        start = lay.count()
        self._table(lay, title, table)
        for i in range(start, lay.count()):
            w = lay.itemAt(i).widget()
            if isinstance(w, TableRowW):
                w.setProperty("table", name)

    def _colors(self, lay) -> None:
        """Legenda kelas LMP pada kanvas; hanya bila kanvas sedang mewarnai hasil ini."""
        ov = self.state.canvas_view()
        if not isinstance(ov, ps.OpfOverlay):
            return
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 0, 16, 4)
        bl.setSpacing(6)
        what = "LMP rata-rata" if ov.period else "LMP"
        bl.addWidget(Label(f"Warna kanvas, {what} ({ov.result.currency}/MWh)", "overline", lh=19))
        flow = FlowLayoutHost()
        for tone, text in ov.legend():
            t = Tag(text, "" if tone == "ok" else tone)
            flow.add(t)
            self.legend_tags.append(t)
        bl.addWidget(flow)
        lay.addWidget(box)

    # ---- terapkan
    def _apply(self) -> None:
        if not self.state.opf_can_apply():
            return
        try:
            n = self.doc.apply_dispatch(self.state.opf_result)
        except ValueError as exc:
            self.doc.set_message(str(exc))
            return
        self.doc.set_message(f"Dispatch OPF diterapkan ke {fm(n)} pembangkit." if n
                             else "Dispatch model sudah sama dengan hasil OPF.")

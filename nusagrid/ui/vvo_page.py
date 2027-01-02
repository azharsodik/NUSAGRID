"""Halaman VVO (pengaturan tegangan dan daya reaktif) pada tab Analisis panel kanan. Pola halaman OPF."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QVBoxLayout, QWidget

from ..core.document import Document
from ..core.profiles import hour_index
from ..engine import present_study as ps
from ..engine.schema import Limits
from ..engine.timeseries import PERIODS
from ..fmt import fm, parse_num
from .opf_page import DEFAULT_PICK, LIMIT_FIELDS, _date_of, _num_text
from .right_panel import Banner, FieldRowW, StudyPage, TableRowW, _basis, _cards_grid, _issue_rows, _pad, _section
from .state import MONTH_DAYS, UiState
from .ts_charts import TsChart
from .ts_page import MONTH_NAMES, ProgressBar
from .widgets import Chip, FlowLayoutHost, HLine, Label, LineInput, PickBox, Tag, TextButton, clear_layout

AL = Qt.AlignmentFlag

PERIOD_HOURS = {key: n for key, _name, n in PERIODS}
# apa yang ditulis "Terapkan VVO" (ketetapan T4-b): tooltip tombol dan catatan di bawahnya
APPLY_TIP = ("Tulis hasil VVO satu jam ke model sebagai satu suntingan (dapat diurungkan): posisi tap OLTC, tingkat "
             "kapasitor/reaktor, tegangan setelan (vset) pembangkit, dan Q PLTS/PLTB sebagai mode faktor daya. "
             "Hasil \"Jam dari profil\": faktor daya itu mengulang Q hanya pada P jam itu; hasil \"Level tetap\": "
             "tepat sama. Hasil periode tidak dapat diterapkan.")
APPLY_NOTE = ("Ditulis: tap OLTC, tingkat kapasitor/reaktor, tegangan setelan pembangkit, dan Q PLTS/PLTB sebagai mode "
              "faktor daya. Pada hasil jam dari profil, faktor daya itu mengulang Q hanya pada P jam itu; pada Level "
              "tetap hasilnya tepat sama.")
PF_LABEL = "Faktor daya minimum inverter"


class VvoPage(StudyPage):
    """VVO: tap OLTC, tingkat kapasitor/reaktor, tegangan setelan pembangkit, dan Q PLTS/PLTB untuk rugi minimum atau
    tegangan rata. Chip tujuan; lingkup satu jam (kondisi jam dari profil atau level tetap) atau periode (hari, minggu,
    tahun, seperti deret waktu); lima kotak centang tuas; faktor daya minimum inverter; batas. Pilihan berada di atas
    hasil dan tidak dibangun ulang. Hitungan berjalan di proses terpisah dengan Batal dan bilah kemajuan. Hasil: kartu,
    tabel tuas dan tegangan (satu jam) atau ringkasan periode, grafik rugi per jam, dan operasi (periode), "Terapkan
    VVO", temuan, asumsi, dan ekspor."""

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(doc, state, "Tujuan", ps.VVO_OBJECTIVES, "Hitung VVO", parent)
        self.run.setAccessibleName("Hitung VVO")
        state.before_run.connect(self._commit_before_run)
        self.cancel = TextButton("Batal", None, "secondary")
        self.cancel.setToolTip("Hentikan hitungan VVO")
        self.cancel.clicked.connect(lambda: state.cancel_vvo())
        self.cancel.hide()
        self.run.parentWidget().layout().insertWidget(1, self.cancel, 0, AL.AlignVCenter)
        self.bar = ProgressBar()
        self.bar.hide()
        root = self.layout()
        root.insertWidget(root.count() - 2, _pad(self.bar, (16, 6, 16, 0)))  # di atas garis dan kaki halaman
        state.vvo_progressed.connect(self._on_progress)

        self.legend_tags: list = []
        self.opts = self._options_box()
        self.results = QWidget()
        self.results_lay = QVBoxLayout(self.results)
        self.results_lay.setContentsMargins(0, 0, 0, 0)
        self.results_lay.setSpacing(0)
        self.chart_box = self._chart_box()
        self.lower = QWidget()  # tabel sesudah grafik (operasi periode)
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
        self._plotted = None

    # ---- bagian tetap
    @staticmethod
    def _chip_row(title: str, items, on_pick) -> tuple:
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(16, 8, 16, 8)
        rl.setSpacing(6)
        rl.addWidget(Label(title, "overline"), 0, AL.AlignVCenter)
        rl.addSpacing(4)
        chips: dict = {}
        for key, text in items:
            c = Chip(text, False)
            c.clicked.connect(lambda _c=False, k=key: on_pick(k))
            rl.addWidget(c, 0, AL.AlignVCenter)
            chips[key] = c
        rl.addStretch(1)
        return row, chips

    def _options_box(self) -> QWidget:
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(0)
        row, self.scope_chips = self._chip_row("Lingkup", ps.VVO_SCOPES, self._pick_scope)
        lay.addWidget(row)

        # satu jam: kondisi, lalu jam (profil) atau catatan level
        self.hour_box = QWidget()
        hb = QVBoxLayout(self.hour_box)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(0)
        row, self.cond_chips = self._chip_row("Kondisi", ps.VVO_CONDITIONS, self._pick_condition)
        hb.addWidget(row)
        self.pick_box = QWidget()
        pl = QVBoxLayout(self.pick_box)
        pl.setContentsMargins(16, 0, 16, 8)
        pl.setSpacing(6)
        prow = QWidget()
        rl = QHBoxLayout(prow)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        self.day_pick, self.month_pick, self.hour_pick = PickBox(), PickBox(), PickBox()
        self.day_pick.setAccessibleName("Tanggal VVO")
        self.month_pick.setAccessibleName("Bulan VVO")
        self.hour_pick.setAccessibleName("Jam VVO")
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
        pl.addWidget(prow)
        self.peak = Chip("Jam puncak", False)
        self.peak.setToolTip("Pakai jam dengan beban total tertinggi pada varian ini")
        self.peak.clicked.connect(lambda _c=False: self._pick_peak())
        pl.addWidget(self.peak, 0, AL.AlignLeft)
        hb.addWidget(self.pick_box)
        self.level_note = Label("", "note", wrap=True)
        self.level_box = _pad(self.level_note, (16, 0, 16, 8))
        hb.addWidget(self.level_box)
        lay.addWidget(self.hour_box)

        # periode: seperti halaman deret waktu (periode dan tanggal mulai)
        self.period_box = QWidget()
        pb = QVBoxLayout(self.period_box)
        pb.setContentsMargins(0, 0, 0, 0)
        pb.setSpacing(0)
        row, self.period_chips = self._chip_row("Periode", [(k, name) for k, name, _h in PERIODS], self._pick_period)
        pb.addWidget(row)
        drow = QWidget()
        dl = QHBoxLayout(drow)
        dl.setContentsMargins(16, 0, 16, 8)
        dl.setSpacing(6)
        dl.addWidget(Label("Mulai", "overline"), 0, AL.AlignVCenter)
        dl.addSpacing(4)
        self.start_day, self.start_month = PickBox(), PickBox()
        self.start_day.setAccessibleName("Tanggal mulai VVO")
        self.start_month.setAccessibleName("Bulan mulai VVO")
        for n, name in enumerate(MONTH_NAMES, 1):
            self.start_month.addItem(name, n)
        self.start_day.activated.connect(lambda _i: self._pick_start())
        self.start_month.activated.connect(lambda _i: self._pick_start())
        dl.addWidget(self.start_day, 2)
        dl.addWidget(self.start_month, 3)
        pb.addWidget(drow)
        lay.addWidget(self.period_box)
        lay.addWidget(HLine())

        # tuas: lima kotak centang
        lay.addWidget(_section("Tuas", (16, 10, 16, 4)))
        self.levers: dict = {}
        tips = {
            "taps": "Posisi tap trafo yang OLTC-nya dikendalikan di aliran daya",
            "caps": "Tingkat kapasitor/reaktor yang berkendali di aliran daya",
            "gen_v": "Tegangan setelan pembangkit di bus slack/PV",
            "grid_v": "Tegangan setelan sumber jaringan luar (impor); biasanya tidak diatur perencana",
            "inv_q": "Q PLTS/PLTB bermode Q kosong atau faktor daya, dibatasi faktor daya minimum di bawah",
        }
        for key, text in ps.VVO_LEVER_GROUPS:
            c = QCheckBox(text)
            c.setAccessibleName("Tuas " + text)
            c.setToolTip(tips[key])
            c.clicked.connect(lambda on, k=key: self._toggle_lever(k, on))
            lay.addWidget(_pad(c, (16, 2, 16, 2)))
            self.levers[key] = c
        lay.addSpacing(6)

        fr = FieldRowW(PF_LABEL, "")
        self.pf_input = LineInput("", "num")
        self.pf_input.setAccessibleName(PF_LABEL)
        self.pf_input.setPlaceholderText("0,9")
        self.pf_input.editingFinished.connect(self.commit_inputs)
        fr.set_value_widget(self.pf_input)
        lay.addWidget(fr)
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

    def _chart_box(self) -> QWidget:
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        bl.addWidget(_section("Rugi per jam", (16, 14, 16, 2)))
        bl.addWidget(_pad(Label("Rugi jaringan (MW) tiap jam tanpa dan dengan VVO.", "note", wrap=True),
                          (16, 0, 16, 2)))
        self.chart = TsChart()
        self.chart.setAccessibleName("Grafik rugi per jam VVO")
        self.chart.setToolTip("Rugi per jam tanpa dan dengan VVO")
        bl.addWidget(_pad(self.chart, (10, 0, 12, 4)))
        box.hide()
        return box

    def _apply_box(self) -> QWidget:
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 12, 16, 8)
        bl.setSpacing(6)
        self.apply = TextButton("Terapkan VVO", None, "secondary", small=True)
        self.apply.setAccessibleName("Terapkan VVO")
        self.apply.setToolTip(APPLY_TIP)
        self.apply.clicked.connect(self._apply)
        bl.addWidget(self.apply, 0, AL.AlignLeft)
        bl.addWidget(Label(APPLY_NOTE, "note", wrap=True))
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
        self.export_xlsx.clicked.connect(lambda: self.state.vvo_export.emit("xlsx"))
        self.export_csv = TextButton("CSV", None, "secondary", small=True)
        self.export_csv.setAccessibleName("Ekspor CSV")
        self.export_csv.clicked.connect(lambda: self.state.vvo_export.emit("csv"))
        rl.addWidget(self.export_xlsx, 0, AL.AlignVCenter)
        rl.addWidget(self.export_csv, 0, AL.AlignVCenter)
        rl.addStretch(1)
        row.hide()
        return row

    # ---- pilihan
    def _pick_scope(self, key: str) -> None:
        self.state.set_vvo_option(scope=key)
        self._sync_options()

    def _pick_condition(self, key: str) -> None:
        self.state.set_vvo_option(cond=key)
        self._sync_options()

    def _pick_hour(self) -> None:
        month, day, hour = (p.currentData() if p.currentIndex() >= 0 else d
                            for p, d in zip((self.month_pick, self.day_pick, self.hour_pick), DEFAULT_PICK))
        day = min(day, MONTH_DAYS[month - 1])
        self.state.set_vvo_option(hour=hour_index(self.doc.year, month, day) + hour)
        self._sync_options()

    def _pick_peak(self) -> None:
        self.state.set_vvo_option(hour=None)
        self._sync_options()

    def _pick_period(self, key: str) -> None:
        opt = self.state.vvo_options
        start = 0 if key == "year" else (opt.start if opt.hours != PERIOD_HOURS["year"] else 0)
        self.state.set_vvo_option(hours=PERIOD_HOURS[key], start=start)
        self._sync_options()

    def _pick_start(self) -> None:
        month = self.start_month.currentData() or 1
        day = min(self.start_day.currentData() or 1, MONTH_DAYS[month - 1])
        self.state.set_vvo_option(start=hour_index(self.doc.year, month, day))
        self._sync_options()

    def _toggle_lever(self, key: str, on: bool) -> None:
        self.state.set_vvo_option(**{key: bool(on)})
        self.levers[key].setChecked(bool(getattr(self.state.vvo_options, key)))

    def _commit_before_run(self) -> None:
        """F5 dan tombol Hitung ulang di kanvas: ketikan yang belum disimpan ikut dihitung."""
        if self.state.study == "vvo":
            self.commit_inputs()

    def commit_inputs(self) -> None:
        """Simpan isian faktor daya dan batas yang diubah. Isian tidak sah ditolak dan dikembalikan; kosong berarti
        bawaan."""
        opt = self.state.vvo_options
        changes = {}
        text = self.pf_input.text().strip()
        orig = self.pf_input.property("orig")
        if orig is not None and text != orig:
            try:
                x = parse_num(text) if text else 0.9
            except ValueError:
                x = None
            if x is None or not math.isfinite(x) or not 0.0 < x <= 1.0:
                self.pf_input.setText(orig)
                self.doc.set_message(f"{PF_LABEL} harus lebih dari 0 dan paling besar 1.")
            else:
                changes["pf_min"] = float(x)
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
            self.state.set_vvo_option(**changes)
        self._sync_inputs(force=True)

    def _show_value(self, key: str, value) -> None:
        d = next(f[3] for f in LIMIT_FIELDS if f[0] == key)
        self._show(self.inputs[key], _num_text(value, d))

    @staticmethod
    def _show(inp, text: str) -> None:
        inp.setProperty("orig", text)
        if inp.text() != text:
            inp.setText(text)

    def _sync_inputs(self, force: bool = False) -> None:
        opt = self.state.vvo_options

        def typing(inp) -> bool:  # ketikan yang belum disimpan dibiarkan
            return not force and inp.hasFocus() and inp.text() != inp.property("orig")

        if not typing(self.pf_input):
            self._show(self.pf_input, "" if opt.pf_min == 0.9 else _num_text(opt.pf_min, 3))
        for key, *_rest in LIMIT_FIELDS:
            if not typing(self.inputs[key]):
                self._show_value(key, getattr(opt, key))

    def _sync_options(self) -> None:
        opt = self.state.vvo_options
        for k, c in self.scope_chips.items():
            c.setChecked(k == opt.scope)
        hour = opt.scope == "hour"
        self.hour_box.setVisible(hour)
        self.period_box.setVisible(not hour)
        for k, c in self.cond_chips.items():
            c.setChecked(k == opt.cond)
        self.pick_box.setVisible(opt.cond == "profile")
        self.level_box.setVisible(opt.cond == "level")
        self.level_note.setText(f"Beban × level aliran daya {fm(self.state.pf_level * 100, 0)} % (diubah pada "
                                "halaman Aliran daya).")
        self.peak.setChecked(opt.hour is None)
        month, day, h = (None, None, None) if opt.hour is None else _date_of(opt.hour)
        self._fill_days(self.day_pick, month or DEFAULT_PICK[0])
        self.month_pick.setCurrentIndex(-1 if month is None else month - 1)
        self.day_pick.setCurrentIndex(-1 if day is None else day - 1)
        self.hour_pick.setCurrentIndex(-1 if h is None else h)
        key = next((k for k, n in PERIOD_HOURS.items() if n == opt.hours), None)
        for k, c in self.period_chips.items():
            c.setChecked(k == key)
        smonth, sday, _h = _date_of(max(0, min(int(opt.start), 8759)))
        self._fill_days(self.start_day, smonth)
        self.start_month.setCurrentIndex(smonth - 1)
        self.start_day.setCurrentIndex(sday - 1)
        for pick in (self.start_day, self.start_month):
            pick.setEnabled(key != "year")
        for k, c in self.levers.items():
            c.setChecked(bool(getattr(opt, k)))
        self._sync_inputs()

    @staticmethod
    def _fill_days(pick, month: int) -> None:
        days = MONTH_DAYS[month - 1]
        if pick.count() != days:
            pick.clear()
            for d in range(1, days + 1):
                pick.addItem(str(d), d)

    # ---- kerangka StudyPage
    def _current_option(self):
        return self.state.vvo_options.objective

    def _set_option(self, val) -> None:
        self.state.set_vvo_option(objective=val)

    def _run(self) -> None:
        self.commit_inputs()  # klik tombol tidak memindahkan fokus, jadi ketikan terakhir disimpan dulu
        self.state.run_vvo_study()

    def _result_of(self) -> tuple:
        return self.state.vvo_result, self.state.vvo_result_state()

    def _note(self) -> str:
        st = self.state
        if st.vvo_running:
            p = st.vvo_progress()
            if p is None:
                return "Menghitung…"
            word = "Jam" if st.vvo_options.scope == "period" else "Pulau"
            return f"{word} {fm(p[0])} dari {fm(p[1])}…"
        return f"Varian {self.doc.year}. Pintasan F5."

    def _on_progress(self, done: int, total: int) -> None:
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
        self.results_lay.takeAt(self.results_lay.count() - 1)  # tanpa regangan: grafik tepat di bawah hasil
        self.run.setEnabled(not st.vvo_running)
        self.cancel.setVisible(st.vvo_running)
        p = st.vvo_progress()
        self.bar.set_progress(*(p or (0, 0)))
        self.bar.setVisible(st.vvo_running)
        res, mode = self._result_of()
        hour = res is not None and res.scope == "hour" and res.status in ps.VVO_SOLVED
        self.apply_box.setVisible(hour)
        self.apply.setEnabled(st.vvo_can_apply())
        self._plot(res)
        self.export_row.setVisible(res is not None)
        for b in (self.export_xlsx, self.export_csv):
            b.setEnabled(st.vvo_status() == "fresh")

    def _plot(self, res) -> None:
        show = res is not None and res.scope == "period" and res.period is not None and res.period.hours > 0
        self.chart_box.setVisible(show)
        if not show:
            return
        if self._plotted is not res:
            self.chart.set_series(res, "vvo:loss", None)
            self._plotted = res

    def _intro(self, lay) -> None:
        self._intro_notes(lay, "VVO (pengaturan tegangan dan daya reaktif)", (
            "Atur tap OLTC, tingkat kapasitor/reaktor, tegangan setelan pembangkit, dan Q PLTS/PLTB untuk rugi "
            "minimum atau tegangan rata, tanpa melanggar batas tegangan dan pembebanan.",
            "Satu jam: hasilnya dapat diterapkan ke model. Periode: VVO tiap jam dibandingkan dengan deret waktu "
            "biasa (rugi MWh, jam melanggar, operasi tap dan kapasitor).",
            "Hanya OLTC dan kapasitor yang berkendali di aliran daya yang diatur.",
        ))

    def _result(self, lay, res, stale: bool) -> None:
        banner = ps.vvo_banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
        scope = "periode" if res.scope == "period" else "satu jam"
        self._head(lay, f"Hasil studi, VVO {scope}", f"Varian {res.year}, {res.label}.")
        if res.status in ps.VVO_SOLVED:
            _cards_grid(lay, ps.vvo_cards(res))
            tables = ps.vvo_tables(res)
            if res.scope == "period":
                self._named_table(lay, "ringkasan_periode", "Tanpa dan dengan VVO", tables["ringkasan_periode"])
                self._named_table(self.lower_lay, "operasi", "Operasi per perangkat (dengan VVO)", tables["operasi"])
            else:
                self._colors(lay)
                self._named_table(lay, "tuas", "Tuas", tables["tuas"])
                self._named_table(lay, "tegangan", "Tegangan bus", tables["tegangan"])
        else:
            from .right_panel import Readout

            lay.addWidget(_pad(Readout(*ps.vvo_status_card(res)), (16, 12, 16, 12)))
        _issue_rows(self.tail_lay, ps.sort_issues(res.issues), self.doc, self.state, self.ISSUE_CAP)
        _basis(self.tail_lay, ps.vvo_basis_rows(res), list(res.assumptions))

    def _named_table(self, lay, name: str, title: str, table) -> None:
        """Tabel hasil; setiap barisnya diberi properti "table" = `name`."""
        start = lay.count()
        self._table(lay, title, table)
        for i in range(start, lay.count()):
            w = lay.itemAt(i).widget()
            if isinstance(w, TableRowW):
                w.setProperty("table", name)

    def _colors(self, lay) -> None:
        """Legenda kelas tegangan pada kanvas; hanya bila kanvas sedang mewarnai hasil ini."""
        ov = self.state.canvas_view()
        if not isinstance(ov, ps.VvoOverlay):
            return
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 0, 16, 4)
        bl.setSpacing(6)
        bl.addWidget(Label("Warna kanvas, tegangan sesudah VVO", "overline", lh=19))
        flow = FlowLayoutHost()
        for tone, text in ov.legend():
            t = Tag(text, "" if tone == "ok" else tone)
            flow.add(t)
            self.legend_tags.append(t)
        bl.addWidget(flow)
        bl.addWidget(Label(f"{ps.VVO_MARK} = bus dengan tuas yang berubah; trafo berlabel \"tap a → b\".", "note",
                           wrap=True))
        lay.addWidget(box)

    # ---- terapkan
    def _apply(self) -> None:
        """Terapkan hasil satu jam. Hasil yang tidak boleh diterapkan (periode, usang, gagal, VVO01) dibedakan dari
        hasil yang posisinya sudah sama dengan model lewat `vvo_can_apply` lebih dulu (`Document.apply_vvo`
        mengembalikan False untuk keduanya)."""
        st = self.state
        if not st.vvo_can_apply():
            self.doc.set_message("Hasil VVO ini tidak dapat diterapkan: hanya hasil satu jam yang masih berlaku dan "
                                 "punya tuas yang dapat diterapkan.")
            return
        if self.doc.apply_vvo(st.vvo_result):
            self.doc.set_message("Hasil VVO diterapkan ke model (dapat diurungkan).")
        else:
            self.doc.set_message("Posisi tuas model sudah sama dengan hasil VVO; tidak ada yang diubah.")

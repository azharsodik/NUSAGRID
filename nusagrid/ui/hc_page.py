"""Halaman Kapasitas tampung pada tab Analisis panel kanan."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QVBoxLayout, QWidget

from ..core.document import Document
from ..engine import present_study as ps
from ..engine.present import STATUS_WORD
from ..engine.hosting import CRIT_TEXT, element_text
from ..engine.schema import Limits
from ..fmt import code, fm, kv_text, parse_num
from .right_panel import (Banner, FieldRowW, StudyPage, TableRowW, _basis, _cards_grid, _issue_rows, _pad, _section,
                          _value_rows)
from .state import UiState
from .ts_page import ProgressBar
from .widgets import Chip, FlowLayoutHost, HLine, Label, LineInput, Tag, TextButton, clear_layout

AL = Qt.AlignmentFlag

# Isian Lanjutan: kunci HostingOptions -> (label, satuan, desimal tampilan, boleh kosong)
ADV_FIELDS = (
    ("k_hours", "Jam kandidat (K)", "jam", 0, False),
    ("level_pv", "Level beban (PLTS)", "", 2, False),
    ("level_load", "Level beban (beban)", "", 2, False),
    ("pf_pv", "Faktor daya PLTS", "", 2, False),
    ("pf_load", "Faktor daya beban", "", 2, False),
    ("v_min", "Tegangan minimum", "pu", 3, True),
    ("v_max", "Tegangan maksimum", "pu", 3, True),
    ("step_pct", "Perubahan tegangan saat lepas", "%", 1, False),
    ("p_max", "Batas atas pencarian", "MW", 1, True),
    ("sc_rise_pct", "Kenaikan Ik\" maks", "%", 1, False),  # di bawah kotak centang Hubung singkat
)
SC_LABEL = "Hubung singkat (hanya PLTS)"
VIEW_KINDS = (("pv", "PLTS"), ("load", "Beban"))  # chip jenis yang diwarnai pada kanvas
# kriteria periksa setahun (kunci YearCheck.by_crit); "fail" = jam tidak konvergen, tidak ada di CRIT_TEXT
YEAR_CRIT = (("v_high", CRIT_TEXT["v_high"]), ("v_low", CRIT_TEXT["v_low"]), ("thermal", CRIT_TEXT["thermal"]),
             ("fail", "Tidak konvergen"))
YEAR_STALE = ("Model, varian, opsi aliran daya, atau pilihan studi berubah sejak periksa setahun ini dihitung. "
              "Periksa lagi untuk memperbarui.")
LEVEL_KEYS = ("level_pv", "level_load")  # hanya tampil pada kondisi Level tetap
CRITERIA = (("use_v", "Tegangan"), ("use_thermal", "Pembebanan"), ("use_step", "Lepas PLTS"))


def _num_text(value, d: int) -> str:
    """Nilai isian: kosong bila None, selain itu tanpa nol di belakang koma."""
    if value is None:
        return ""
    s = fm(value, d)
    return s.rstrip("0").rstrip(",") if "," in s else s


def _check(key: str, x: float) -> str:
    """Pesan penolakan nilai isian Lanjutan, atau kosong bila sah."""
    if key == "k_hours":
        return "" if 1 <= x <= 100 and x == int(x) else "harus bilangan bulat 1 sampai 100"
    if key in ("pf_pv", "pf_load"):
        return "" if 0 < abs(x) <= 1 else "harus antara 0 dan 1 (negatif untuk arah sebaliknya)"
    if key == "level_pv":
        return "" if 0 <= x <= 2 else "harus antara 0 dan 2"
    if key == "level_load":
        return "" if 0 < x <= 2 else "harus lebih dari 0 dan paling besar 2"
    if key in ("v_min", "v_max"):
        return "" if 0.5 <= x <= 1.5 else "harus antara 0,5 dan 1,5 pu"
    return "" if x > 0 else "harus lebih dari 0"


class HostingPage(StudyPage):
    """Kapasitas tampung: MW PLTS atau beban terbesar yang dapat ditambahkan di setiap bus terpilih tanpa melanggar
    kriteria. Chip jenis di baris pilihan; kondisi, pilihan bus (Semua, Terpilih, per kV), dan bagian lipat Lanjutan
    berada di atas hasil pada area gulir dan tidak dibangun ulang saat halaman disegarkan. Hitungan berjalan di utas
    latar dengan kemajuan "Bus n dari N" dan tombol Batal. Hasil: ringkasan, warna kanvas (chip PLTS/Beban dan legenda
    kelas MW, bila hasil berlaku), tabel per bus (klik baris memilih bus), temuan, asumsi, dan tombol Ekspor."""

    def __init__(self, doc: Document, state: UiState, parent=None):
        super().__init__(doc, state, "Jenis", ps.HC_KINDS, "Hitung kapasitas tampung", parent)
        state.before_run.connect(self._commit_before_run)
        root = self.layout()
        self.bar = ProgressBar()
        self.bar.hide()
        root.insertWidget(root.count() - 2, _pad(self.bar, (16, 6, 16, 0)))  # di atas garis dan kaki halaman
        self.cancel = TextButton("Batal", None, "secondary")
        self.cancel.setToolTip("Hentikan hitungan kapasitas tampung")
        self.cancel.clicked.connect(lambda: state.cancel_hosting_capacity())
        self.cancel.hide()
        self.run.parentWidget().layout().insertWidget(1, self.cancel, 0, AL.AlignVCenter)
        state.hc_progressed.connect(self._on_progress)

        self.view_chips: dict = {}  # chip "Warna kanvas" per jenis (dibangun ulang bersama hasil)
        self.legend_tags: list = []  # legenda kelas MW
        self.opts = self._options_box()
        self.results = QWidget()
        self.results_lay = QVBoxLayout(self.results)
        self.results_lay.setContentsMargins(0, 0, 0, 0)
        self.results_lay.setSpacing(0)
        self.add_row = self._add_box()  # tambahan dan periksa setahun: keduanya memakai baris terpilih
        self.tail = QWidget()  # temuan dan dasar hitungan, di bawah tombol baris terpilih
        self.tail_lay = QVBoxLayout(self.tail)
        self.tail_lay.setContentsMargins(0, 0, 0, 0)
        self.tail_lay.setSpacing(0)
        state.yc_progressed.connect(self._on_year_progress)
        self.export_row = self._export_box()
        self.scroll.lay.addWidget(self.opts)
        self.scroll.lay.addWidget(self.results)
        self.scroll.lay.addWidget(self.add_row)
        self.scroll.lay.addWidget(self.tail)
        self.scroll.lay.addWidget(self.export_row)
        self.scroll.lay.addStretch(1)
        self._kv_shown: list = []

    def _table(self, lay, title: str, table) -> None:
        """Tabel per bus. Klik baris memilih bus tanpa pindah ke tab Properti, agar "Tambahkan ke model" tetap
        terjangkau."""
        super()._table(lay, title, table)
        for i in range(lay.count()):
            w = lay.itemAt(i).widget()
            if isinstance(w, TableRowW):
                w.clicked.disconnect()
                w.clicked.connect(lambda _c=False, k=w.row.kind, n=w.row.id: self._pick_row(k, n))

    def _pick_row(self, kind: str, ident: str) -> None:
        self.state.pend = None
        self.doc.select(kind, ident)
        self.state.changed.emit("pend")

    # ---- bagian tetap: pilihan dan ekspor
    @staticmethod
    def _chip_row(title: str, items, pick) -> tuple:
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(16, 8, 16, 8)
        rl.setSpacing(6)
        rl.addWidget(Label(title, "overline"), 0, AL.AlignVCenter)
        rl.addSpacing(4)
        chips: dict = {}
        for key, text in items:
            c = Chip(text, False)
            c.clicked.connect(lambda _c=False, k=key: pick(k))
            rl.addWidget(c, 0, AL.AlignVCenter)
            chips[key] = c
        rl.addStretch(1)
        return row, chips

    def _options_box(self) -> QWidget:
        st = self.state
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(0)
        row, self.cond_chips = self._chip_row("Kondisi", ps.HC_CONDITIONS, self._pick_condition)
        lay.addWidget(row)
        row, self.bus_chips = self._chip_row("Bus", ps.HC_BUS_MODES, self._pick_bus_mode)
        lay.addWidget(row)

        self.kv_box = QWidget()
        kl = QVBoxLayout(self.kv_box)
        kl.setContentsMargins(16, 0, 16, 8)
        self.kv_flow = FlowLayoutHost()
        kl.addWidget(self.kv_flow)
        self.kv_chips: dict = {}
        lay.addWidget(self.kv_box)

        self.picked_box = QWidget()
        pl = QVBoxLayout(self.picked_box)
        pl.setContentsMargins(16, 0, 16, 8)
        pl.setSpacing(6)
        self.picked_label = Label("", "note", wrap=True)
        pl.addWidget(self.picked_label)
        btns = QWidget()
        bl = QHBoxLayout(btns)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        self.add_bus = TextButton("Tambah bus terpilih", None, "secondary", small=True)
        self.add_bus.setToolTip("Tambahkan bus yang sedang dipilih pada diagram, peta, atau tabel ke daftar")
        self.add_bus.clicked.connect(self._add_selected)
        self.clear_buses = TextButton("Kosongkan", None, "secondary", small=True)
        self.clear_buses.setAccessibleName("Kosongkan bus terpilih")
        self.clear_buses.clicked.connect(st.hc_clear_picked)
        bl.addWidget(self.add_bus)
        bl.addWidget(self.clear_buses)
        bl.addStretch(1)
        pl.addWidget(btns)
        lay.addWidget(self.picked_box)

        tog = QWidget()
        tl = QHBoxLayout(tog)
        tl.setContentsMargins(16, 4, 16, 8)
        self.adv_toggle = TextButton("Lanjutan \u25b8", None, "secondary", small=True)
        self.adv_toggle.setAccessibleName("Lanjutan")
        self.adv_toggle.setToolTip("Tampilkan atau sembunyikan opsi lanjutan")
        self.adv_toggle.clicked.connect(self._toggle_advanced)
        tl.addWidget(self.adv_toggle)
        tl.addStretch(1)
        lay.addWidget(tog)

        self.adv_box = QWidget()
        al = QVBoxLayout(self.adv_box)
        al.setContentsMargins(0, 0, 0, 8)
        al.setSpacing(0)
        crit = QWidget()
        cl = QVBoxLayout(crit)
        cl.setContentsMargins(16, 0, 16, 8)
        cl.setSpacing(6)
        cl.addWidget(Label("Kriteria aktif", "overline", lh=19))
        flow = FlowLayoutHost()
        self.crit_chips: dict = {}
        for key, text in CRITERIA:
            c = Chip(text, False)
            c.setAccessibleName("Kriteria " + text)
            c.clicked.connect(lambda _c=False, k=key: self._toggle_criterion(k))
            flow.add(c)
            self.crit_chips[key] = c
        cl.addWidget(flow)
        al.addWidget(crit)
        self.inputs: dict = {}
        self.level_rows: list = []
        lim = Limits()
        holder = {"v_min": _num_text(lim.v_caution_low, 3), "v_max": _num_text(lim.v_caution_high, 3),
                  "p_max": "otomatis"}
        for key, label, unit, _d, _empty in ADV_FIELDS:
            if key == "sc_rise_pct":
                self.sc_check = QCheckBox(SC_LABEL)
                self.sc_check.setAccessibleName("Kriteria " + SC_LABEL)
                self.sc_check.setToolTip("Batasi PLTS agar Ik\" 3 fasa tiap bus pulau naik paling banyak sebesar "
                                         "kenaikan maksimum dan tidak melebihi kapasitas pemutus (IEC 60909)")
                self.sc_check.toggled.connect(self._toggle_sc)
                al.addWidget(_pad(self.sc_check, (16, 6, 16, 2)))
            fr = FieldRowW(label, unit)
            inp = LineInput("", "num")
            inp.setAccessibleName(label)
            if key in holder:
                inp.setPlaceholderText(holder[key])
            inp.editingFinished.connect(self.commit_inputs)
            fr.set_value_widget(inp)
            al.addWidget(fr)
            if key in LEVEL_KEYS:
                self.level_rows.append(fr)
            if key == "sc_rise_pct":
                self.sc_row = fr
            self.inputs[key] = inp
        self.adv_box.hide()
        lay.addWidget(self.adv_box)
        lay.addWidget(HLine())
        return host

    def _add_box(self) -> QWidget:
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 8, 16, 8)
        bl.setSpacing(6)
        self.add_label = Label("", "note", wrap=True)
        bl.addWidget(self.add_label)
        self.add_model = TextButton("Tambahkan ke model", None, "secondary", small=True)
        self.add_model.setAccessibleName("Tambahkan ke model")
        self.add_model.setToolTip("Pasang tambahan sebesar hasil pada bus baris terpilih (dapat diurungkan)")
        self.add_model.clicked.connect(self._add_to_model)
        bl.addWidget(self.add_model, 0, AL.AlignLeft)
        outer = QWidget()
        ol = QVBoxLayout(outer)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.setSpacing(0)
        ol.addWidget(box)
        ol.addWidget(self._year_box())
        outer.hide()
        return outer

    def _year_box(self) -> QWidget:
        """Bagian lipat "Periksa setahun". Tidak dibangun ulang (kecuali ringkasan), agar ketikan MW tidak hilang."""
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        tog = QWidget()
        tl = QHBoxLayout(tog)
        tl.setContentsMargins(16, 0, 16, 8)
        self.yc_toggle = TextButton("Periksa setahun \u25b8", None, "secondary", small=True)
        self.yc_toggle.setAccessibleName("Bagian periksa setahun")
        self.yc_toggle.setToolTip("Tampilkan atau sembunyikan periksa setahun")
        self.yc_toggle.clicked.connect(self._toggle_year)
        tl.addWidget(self.yc_toggle)
        tl.addStretch(1)
        lay.addWidget(tog)

        self.yc_box = QWidget()
        bl = QVBoxLayout(self.yc_box)
        bl.setContentsMargins(0, 0, 0, 8)
        bl.setSpacing(0)
        self.yc_target = Label("", "note", wrap=True)
        bl.addWidget(_pad(self.yc_target, (16, 0, 16, 4)))
        fr = FieldRowW("MW diperiksa", "MW")
        self.yc_input = LineInput("", "num")
        self.yc_input.setAccessibleName("MW diperiksa")
        fr.set_value_widget(self.yc_input)
        bl.addWidget(fr)
        self._yc_key = None  # (objek hasil studi, bus, jenis) yang isiannya sedang tampil
        self._yc_mw = None  # MW hasil persis untuk isian yang tidak diubah

        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(16, 8, 16, 0)
        rl.setSpacing(8)
        self.yc_run = TextButton("Periksa setahun", None, "secondary", small=True)
        self.yc_run.setAccessibleName("Periksa setahun")
        self.yc_run.setToolTip("Hitung 8.760 jam dengan dan tanpa tambahan sebesar MW di atas pada bus baris terpilih")
        self.yc_run.clicked.connect(self._run_year)
        self.yc_cancel = TextButton("Batal", None, "secondary", small=True)
        self.yc_cancel.setAccessibleName("Batalkan periksa setahun")
        self.yc_cancel.clicked.connect(lambda: self.state.cancel_year_check())
        rl.addWidget(self.yc_run)
        rl.addWidget(self.yc_cancel)
        rl.addStretch(1)
        bl.addWidget(row)
        self.yc_bar = ProgressBar()
        bl.addWidget(_pad(self.yc_bar, (16, 8, 16, 0)))
        self.yc_note = Label("", "note", wrap=True)
        bl.addWidget(_pad(self.yc_note, (16, 4, 16, 0)))
        self.yc_summary = QWidget()
        self.yc_summary_lay = QVBoxLayout(self.yc_summary)
        self.yc_summary_lay.setContentsMargins(0, 0, 0, 0)
        self.yc_summary_lay.setSpacing(0)
        bl.addWidget(self.yc_summary)
        self.yc_box.hide()
        lay.addWidget(self.yc_box)
        lay.addWidget(HLine())
        return host

    def _export_box(self) -> QWidget:
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(16, 4, 16, 16)
        rl.setSpacing(8)
        rl.addWidget(Label("Ekspor", "overline"), 0, AL.AlignVCenter)
        rl.addSpacing(4)
        self.export_xlsx = TextButton("Excel", None, "secondary", small=True)
        self.export_xlsx.setAccessibleName("Ekspor Excel")
        self.export_xlsx.clicked.connect(lambda: self.state.hc_export.emit("xlsx"))
        self.export_csv = TextButton("CSV", None, "secondary", small=True)
        self.export_csv.setAccessibleName("Ekspor CSV")
        self.export_csv.clicked.connect(lambda: self.state.hc_export.emit("csv"))
        rl.addWidget(self.export_xlsx, 0, AL.AlignVCenter)
        rl.addWidget(self.export_csv, 0, AL.AlignVCenter)
        rl.addStretch(1)
        row.hide()
        return row

    # ---- pilihan
    def _pick_condition(self, mode: str) -> None:
        self.state.set_hc_mode(mode)
        self.cond_chips[mode].setChecked(True)  # klik ulang tidak melepas centang

    def _pick_bus_mode(self, mode: str) -> None:
        self.state.set_hc_bus_mode(mode)
        self.bus_chips[mode].setChecked(True)

    def _pick_kv(self, kv: float) -> None:
        self.state.set_hc_kv(kv)
        self.kv_chips[kv].setChecked(True)

    def _add_selected(self) -> None:
        if not self.state.hc_add_selected():
            sel = self.doc.selection
            if sel and sel[0] == "bus":
                self.doc.set_message(f"Bus {code(sel[1])} sudah ada di daftar.")
            else:
                self.doc.set_message("Pilih satu bus pada diagram, peta, atau tabel dulu.")

    def _picked_row(self) -> tuple | None:
        """(bus, jenis, hasil jenis itu) untuk baris terpilih: satu bus di hasil yang masih berlaku, jenis "Warna
        kanvas"; selain itu None."""
        res, sel = self.state.hc_result, self.doc.selection
        if res is None or self.state.hc_status() != "fresh" or not sel or sel[0] != "bus":
            return None
        kind = self.state.hc_view_kind()
        row = next((b for b in res.buses if b.id == sel[1]), None)
        kr = getattr(row, kind, None)
        return None if kr is None else (row.id, kind, kr)

    def _addition(self) -> tuple | None:
        """(bus, jenis, MW, faktor daya) untuk "Tambahkan ke model": baris terpilih dengan MW > 0; selain itu None."""
        picked = self._picked_row()
        if picked is None or picked[2].mw is None or picked[2].mw <= 0:
            return None
        bus, kind, kr = picked
        opt = self.state.hc_result.options
        return bus, kind, kr.mw, opt.pf_pv if kind == "pv" else opt.pf_load

    def _sync_add(self) -> None:
        self.add_row.setVisible(self.state.hc_result is not None)
        item = self._addition()
        self.add_model.setEnabled(item is not None)
        if item is None:
            self.add_label.setText("Klik satu baris hasil yang berlaku dengan MW lebih dari 0 untuk memasangnya.")
        else:
            bus, kind, mw, _pf = item
            self.add_label.setText(f"{'PLTS' if kind == 'pv' else 'Beban'} {fm(mw, 1)} MW pada {code(bus)}")

    def _add_to_model(self) -> None:
        item = self._addition()
        if item is not None:
            self.doc.add_hosting(*item)

    # ---- periksa setahun
    def _toggle_year(self) -> None:
        show = not self.yc_box.isVisibleTo(self.add_row)
        self.yc_box.setVisible(show)
        self.yc_toggle.set_text("Periksa setahun \u25be" if show else "Periksa setahun \u25b8")

    def _run_year(self) -> None:
        picked = self._picked_row()
        if picked is None:
            return
        bus, kind, _kr = picked
        text = self.yc_input.text().strip()
        if self._yc_mw is not None and text == self.yc_input.property("orig"):
            mw = self._yc_mw
        else:
            try:
                mw = parse_num(text)
            except ValueError:
                mw = math.nan  # ditolak UiState dengan pesan
            mw = math.nan if mw is None else mw
        self.state.run_year_check(bus, kind, mw)

    def _year_note(self) -> str:
        st = self.state
        if st.yc_cancelling:
            return "Membatalkan…"
        done, total = st.yc_progress
        return f"Jam {fm(done)} dari {fm(total)}…" if total else "Menyiapkan…"

    def _on_year_progress(self, done: int, total: int) -> None:
        self.yc_bar.set_progress(done, total)
        self.yc_note.setText(self._year_note())

    def _sync_year(self) -> None:
        st = self.state
        picked = self._picked_row()
        if picked is None:
            self.yc_target.setText("Klik satu baris hasil yang berlaku untuk memeriksanya.")
        else:
            bus, kind, kr = picked
            self.yc_target.setText(f"{'PLTS' if kind == 'pv' else 'Beban'} pada {code(bus)}, varian {self.doc.year}")
            key, res = self._yc_key, st.hc_result
            # hasil studi dibandingkan dengan `is` (id() objek lama dapat terpakai ulang)
            if key is None or key[0] is not res or key[1:] != (bus, kind):
                # baris lain: isian kembali ke hasil; ketikan pada baris yang sama dibiarkan
                self._yc_key, self._yc_mw = (res, bus, kind), kr.mw
                text = _num_text(kr.mw, 2)
                self.yc_input.setProperty("orig", text)
                self.yc_input.setText(text)
        self.yc_input.setEnabled(picked is not None)
        self.yc_run.setEnabled(picked is not None and not st.yc_running)
        self.yc_cancel.setVisible(st.yc_running)
        self.yc_cancel.setEnabled(not st.yc_cancelling)
        self.yc_bar.set_progress(*st.yc_progress)
        self.yc_bar.parentWidget().setVisible(st.yc_running)
        self.yc_note.setText(self._year_note())
        self.yc_note.parentWidget().setVisible(st.yc_running)
        clear_layout(self.yc_summary_lay)
        chk = st.year_check
        self.yc_summary.setVisible(chk is not None)
        if chk is not None:
            self._year_summary(self.yc_summary_lay, chk, not st.year_check_current())

    def _year_summary(self, lay, chk, stale: bool) -> None:
        if stale:
            lay.addWidget(_pad(Banner("caution", YEAR_STALE), (16, 12, 16, 0)))
        name = "PLTS" if chk.kind == "pv" else "Beban"
        self._head(lay, "Ringkasan periksa setahun",
                   f"{name} {_num_text(chk.mw, 2)} MW pada {code(chk.bus)}, varian {chk.year}.")
        # PLTS yang dibatasi tidak terhitung sebagai jam melanggar, jadi pembatasan tidak boleh tampil "Normal"
        curtailed = chk.curt_mwh is not None and chk.curt_mwh > 0
        tone = "caution" if chk.viol_new or curtailed else "ok"
        pct = "" if chk.curt_pct is None else f" ({fm(chk.curt_pct, 1)} %)"
        hint = f"dari {fm(chk.hours)} jam"
        if curtailed:
            hint += f". PLTS dibatasi {fm(chk.curt_mwh, 1)} MWh{pct} agar tegangan tetap dalam batas"
        _cards_grid(lay, [("Jam melanggar baru", fm(chk.viol_new), "jam", tone, STATUS_WORD[tone], hint)])
        rows = [("Jam melanggar tanpa tambahan", fm(chk.viol_base), "jam"),
                ("Jam melanggar dengan tambahan", fm(chk.viol_with), "jam")]
        if chk.curt_mwh is not None:
            rows.append(("Energi PLTS dibatasi", f"{fm(chk.curt_mwh, 1)} MWh{pct}", ""))
        _value_rows(lay, rows)
        lay.addWidget(_section("Per kriteria (dengan tambahan)", (16, 10, 16, 4)))
        _value_rows(lay, [(text, fm(chk.by_crit.get(key, 0)), "jam") for key, text in YEAR_CRIT])
        worst = "Tidak ada elemen yang melanggar."
        if chk.worst is not None:
            worst = f"Elemen tersering melanggar: {code(element_text(chk.worst[0]))}, {fm(chk.worst[1])} jam."
        lay.addWidget(_pad(Label(worst, "note", wrap=True), (16, 8, 16, 4)))

    def _toggle_advanced(self) -> None:
        show = not self.adv_box.isVisibleTo(self)
        self.adv_box.setVisible(show)
        self.adv_toggle.set_text("Lanjutan \u25be" if show else "Lanjutan \u25b8")

    def _toggle_criterion(self, key: str) -> None:
        self.state.set_hc_option(**{key: not getattr(self.state.hc_options, key)})
        self.crit_chips[key].setChecked(getattr(self.state.hc_options, key))

    def _toggle_sc(self, on: bool) -> None:
        self.state.set_hc_option(sc=bool(on))

    def _pick_view(self, kind: str) -> None:
        self.state.set_hc_view(kind)
        if kind in self.view_chips:
            self.view_chips[kind].setChecked(self.state.hc_view_kind() == kind)

    def _commit_before_run(self) -> None:
        """F5 dan tombol Hitung ulang di kanvas: ketikan Lanjutan yang belum disimpan ikut dihitung."""
        if self.state.study == "hc":
            self.commit_inputs()

    def commit_inputs(self) -> None:
        """Simpan isian Lanjutan yang diubah. Isian tidak sah ditolak dan dikembalikan; kosong berarti bawaan bila
        boleh."""
        opt = self.state.hc_options
        changes = {}
        for key, label, _unit, d, empty in ADV_FIELDS:
            inp = self.inputs[key]
            text = inp.text().strip()
            if inp.property("orig") is None or text == inp.property("orig"):  # belum ditampilkan, atau tidak diubah
                continue
            if not text and empty:
                changes[key] = None
                continue
            try:
                x = parse_num(text)
            except ValueError:
                x = None
            why = "harus berupa angka" if x is None or not math.isfinite(x) else _check(key, x)
            if why:
                inp.setText(inp.property("orig") or "")
                self.doc.set_message(f"{label} {why}.")
                continue
            changes[key] = int(x) if key == "k_hours" else float(x)
        if changes:
            low = changes.get("v_min", opt.v_min)
            high = changes.get("v_max", opt.v_max)
            lim = Limits()  # batas kosong = bawaan yang dipakai mesin
            low = lim.v_caution_low if low is None else low
            high = lim.v_caution_high if high is None else high
            if low >= high:
                for key in ("v_min", "v_max"):
                    if key in changes:
                        del changes[key]
                        self._show_value(key, getattr(opt, key))
                self.doc.set_message("Tegangan minimum harus lebih kecil dari tegangan maksimum.")
            self.state.set_hc_option(**changes)
        for key, *_rest in ADV_FIELDS:
            if key in changes:
                self._show_value(key, getattr(self.state.hc_options, key))

    def _show_value(self, key: str, value) -> None:
        d = next(f[3] for f in ADV_FIELDS if f[0] == key)
        inp = self.inputs[key]
        text = _num_text(value, d)
        inp.setProperty("orig", text)
        if inp.text() != text:
            inp.setText(text)

    def _sync_options(self) -> None:
        st = self.state
        opt = st.hc_options
        mode = st.hc_bus_mode()
        for k, c in self.cond_chips.items():
            c.setChecked(k == opt.mode)
        for k, c in self.bus_chips.items():
            c.setChecked(k == mode)
        values = st.hc_kv_values()
        if values != self._kv_shown:
            self.kv_flow.clear()
            self.kv_chips = {}
            for kv in values:
                c = Chip(f"{kv_text(kv)} kV", False)
                c.clicked.connect(lambda _c=False, v=kv: self._pick_kv(v))
                self.kv_flow.add(c)
                self.kv_chips[kv] = c
            self._kv_shown = values
        for kv, c in self.kv_chips.items():
            c.setChecked(opt.kv is not None and abs(kv - opt.kv) < 1e-9)
        self.kv_box.setVisible(mode == "kv")
        self.picked_box.setVisible(mode == "picked")
        known = {b.id for b in self.doc.net.buses}
        picked = [code(b) for b in st.hc_picked if b in known]
        self.picked_label.setText("Bus terpilih: " + ", ".join(picked) if picked else
                                  "Belum ada bus. Klik bus pada diagram atau peta, lalu Tambah bus terpilih.")
        sel = self.doc.selection
        self.add_bus.setEnabled(bool(sel) and sel[0] == "bus" and sel[1] not in st.hc_picked)
        self.clear_buses.setEnabled(bool(st.hc_picked))
        for k, c in self.crit_chips.items():
            c.setChecked(bool(getattr(opt, k)))
        if self.sc_check.isChecked() != bool(opt.sc):
            self.sc_check.blockSignals(True)
            self.sc_check.setChecked(bool(opt.sc))
            self.sc_check.blockSignals(False)
        self.sc_row.setEnabled(bool(opt.sc))
        for fr in self.level_rows:
            fr.setVisible(opt.mode == "level")
        for key, *_rest in ADV_FIELDS:
            inp = self.inputs[key]
            if not (inp.hasFocus() and inp.text() != inp.property("orig")):  # ketikan yang belum disimpan dibiarkan
                self._show_value(key, getattr(opt, key))

    # ---- kerangka StudyPage
    def _current_option(self):
        return ps.hc_kind_key(self.state.hc_options.kinds)

    def _set_option(self, val) -> None:
        self.state.set_hc_kinds(ps.HC_KIND_SET[val])

    def _run(self) -> None:
        self.commit_inputs()  # klik tombol tidak memindahkan fokus, jadi ketikan terakhir disimpan dulu
        self.state.run_hosting_capacity()

    def _result_of(self) -> tuple:
        return self.state.hc_result, self.state.hc_status()

    def _note(self) -> str:
        st = self.state
        if not st.hc_running:
            return f"Varian {self.doc.year}, {ps.hc_scope_text(st.hc_options)}. Pintasan F5."
        if st.hc_cancelling:
            return "Membatalkan…"
        done, total = st.hc_progress
        if not total:
            return "Menyiapkan jam kandidat…"
        if done >= total:
            return "Menyusun hasil…"
        return f"Bus {fm(done)} dari {fm(total)}…"

    def _on_progress(self, done: int, total: int) -> None:
        self.bar.set_progress(done, total)
        self.note.setText(self._note())

    def _content(self):
        clear_layout(self.results_lay)
        self.view_chips: dict = {}
        self.legend_tags: list = []
        clear_layout(self.tail_lay)
        return self.results_lay

    def refresh(self) -> None:
        st = self.state
        self._sync_options()
        super().refresh()
        self.results_lay.takeAt(self.results_lay.count() - 1)  # tanpa regangan: tombol ekspor tepat di bawah hasil
        self.run.setEnabled(not st.hc_running)
        self.cancel.setVisible(st.hc_running)
        self.cancel.setEnabled(not st.hc_cancelling)
        self.bar.set_progress(*st.hc_progress)
        self.bar.setVisible(st.hc_running)
        res, mode = self._result_of()
        self.export_row.setVisible(res is not None)
        self._sync_add()
        self._sync_year()
        for b in (self.export_xlsx, self.export_csv):
            b.setEnabled(mode == "fresh")

    def _intro(self, lay) -> None:
        self._intro_notes(lay, "Kapasitas tampung", (
            "Hitung MW PLTS atau beban terbesar yang masih dapat ditambahkan di setiap bus tanpa melanggar batas "
            "tegangan, pembebanan cabang, atau perubahan tegangan saat PLTS lepas.",
            "Mode Profil memilih jam kandidat dari profil varian (siang cerah dengan beban rendah untuk PLTS, beban "
            "puncak untuk beban); mode Level tetap memakai satu keadaan beban.",
            "Hasil per bus berlaku bila tambahan dipasang di bus itu saja. Hitungan berjalan di latar; model besar "
            "dengan semua bus dapat memakan waktu puluhan menit, jadi pilih bus Terpilih atau per kV bila perlu.",
        ))

    def _result(self, lay, res, stale: bool) -> None:
        banner = ps.hc_banner(res, stale)
        if banner:
            lay.addWidget(_pad(Banner(*banner), (16, 12, 16, 0)))
        self._head(lay, "Hasil studi, kapasitas tampung",
                   f"Varian {res.year}, {ps.hc_scope_text(res.options)}.")
        cards = ps.hc_cards(res)
        if cards:
            _cards_grid(lay, cards)
        self._colors(lay, res)
        self._table(lay, "Per bus", ps.hc_table(res))
        _issue_rows(self.tail_lay, ps.sort_issues(res.issues), self.doc, self.state, self.ISSUE_CAP)
        _basis(self.tail_lay, ps.hc_basis_rows(res), list(res.assumptions))

    def _colors(self, lay, res) -> None:
        """Warna kanvas: chip jenis yang diwarnai (jenis yang dihitung) dan legenda kelas MW. Hanya bila hasil masih
        berlaku (kanvas hanya mewarnai hasil yang berlaku)."""
        ov = self.state.canvas_view()
        if not isinstance(ov, ps.HcOverlay):
            return
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 8, 16, 4)
        bl.setSpacing(6)
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        rl.addWidget(Label("Warna kanvas", "overline"), 0, AL.AlignVCenter)
        rl.addSpacing(4)
        for key, text in VIEW_KINDS:
            if key not in res.options.kinds:
                continue
            c = Chip(text, key == ov.kind)
            c.setAccessibleName("Warna kanvas " + text)
            c.clicked.connect(lambda _c=False, k=key: self._pick_view(k))
            rl.addWidget(c, 0, AL.AlignVCenter)
            self.view_chips[key] = c
        rl.addStretch(1)
        bl.addWidget(row)
        flow = FlowLayoutHost()
        for tone, text in ov.legend():
            t = Tag(text, "" if tone == "ok" else tone)  # nada ok digambar netral, sama dengan label kanvas
            t.setToolTip("Kapasitas tampung " + ("PLTS" if ov.kind == "pv" else "beban") + " " + text)
            flow.add(t)
            self.legend_tags.append(t)
        bl.addWidget(flow)
        lay.addWidget(box)

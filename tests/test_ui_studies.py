"""Tab Analisis: hubung singkat dan aliran daya tak seimbang, diuji tanpa layar.

Klik dan tombol nyata dikirim ke widget; yang dibaca adalah halaman yang tampil, kartu, baris tabel, label hasil
pada kanvas, dan keadaan antarmuka.
"""
import threading
import time

import pytest
from PySide6.QtCore import QCoreApplication, QPoint, Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QScrollBar, QWidget

from conftest import pump, wait_ts
from nusagrid.engine.fault_case import FaultPoint
from nusagrid.engine.present_study import FaultOverlay, TsOverlay
from nusagrid.engine.shortcircuit import available
from nusagrid.ui.canvas import ChipItem
from nusagrid.ui.file_actions import STUDY_EXPORT_ROW, export_rows
from nusagrid.ui.main_window import RIGHT_W
from nusagrid.fmt import fm
from nusagrid.ui.resources import mono, sans
from nusagrid.ui.right_panel import Banner, PowerFlowPage, Readout, ShortCircuitPage, TableRowW, UnbalancedPage, _col_rects
from nusagrid.ui.ts_page import TimeSeriesPage
from nusagrid.ui.theme import theme
from nusagrid.ui.widgets import Elided, Label, TextButton

LEFT = Qt.MouseButton.LeftButton
needs_pp = pytest.mark.skipif(not available(), reason="pandapower tidak terpasang")


def click(widget):
    QTest.mouseClick(widget, LEFT)
    pump()


def kids(page, cls):
    return page.scroll.body.findChildren(cls)


def open_study(win, key):
    win.state.set_study(key)
    pump()
    return win.right.stack.currentWidget()


def unbalance(win, pa=50.0, pb=30.0, pc=20.0):
    net = win.doc.net.clone()
    d = net.loads[0]
    d.pa, d.pb, d.pc = pa, pb, pc
    win.doc._commit("uji: beban tak seimbang", net)
    pump()


def result_chips(win):
    return {(c.kind, c.ident): c.text for c in win.diagram.view.scene().items() if isinstance(c, ChipItem) and c.result}


# ---------------------------------------------------------------- pemilih studi
def test_pemilih_studi_berganti_halaman_dan_tab_tetap_muat(win):
    assert win.right.tabs.sizeHint().width() <= RIGHT_W
    win.state.set_rtab("pf")
    pump()
    page = win.right.stack.currentWidget()
    assert isinstance(page, PowerFlowPage) and page.studies.chips["pf"].isChecked()
    click(page.studies.chips["sc"])
    assert win.state.study == "sc" and isinstance(win.right.stack.currentWidget(), ShortCircuitPage)
    sc = win.right.sc
    assert sc.studies.chips["sc"].isChecked() and not sc.studies.chips["pf"].isChecked()
    click(sc.studies.chips["sc"])  # klik ulang tidak melepas centang
    assert sc.studies.chips["sc"].isChecked()
    click(sc.studies.chips["ub"])
    assert isinstance(win.right.stack.currentWidget(), UnbalancedPage)
    assert win.right.ub.run.accessibleName() == "Hitung tak seimbang"


def test_memilih_studi_dari_tab_lain_membuka_tab_analisis(win):
    assert win.state.rtab == "prop"
    open_study(win, "ub")
    assert win.state.rtab == "pf" and win.right.tabs._cur == "pf"


# ---------------------------------------------------------------- hubung singkat
@needs_pp
def test_hubung_singkat_menampilkan_kartu_tabel_dan_label_kanvas(win):
    page = open_study(win, "sc")
    assert kids(page, Readout) == [] and page.run.isEnabled()
    click(page.run)
    res = win.state.sc_result
    assert res is not None and win.state.sc_status() == "fresh" and win.state.study == "sc"
    assert [c.label for c in kids(page, Readout)][:2] == ['Ik" 3 fasa maks.', 'Ik" 1 fasa maks.']
    rows = kids(page, TableRowW)
    assert len(rows) == len(res.buses) and rows[0].row.id == "ses"
    assert win.doc.message.startswith("Hubung singkat 2026, kasus maksimum")
    assert page.run.accessibleName() == "Hitung ulang"
    labels = result_chips(win)
    assert labels[("bus", "ses")] == "12,9 kA 1F"
    assert not any(k == "line" for k, _i in labels)  # hubung singkat tanpa label cabang


@needs_pp
def test_kasus_berubah_menandai_usang_dan_menyembunyikan_label(win):
    page = open_study(win, "sc")
    click(page.run)
    click(page.chips["min"])
    assert win.state.sc_case == "min" and win.state.sc_status() == "stale"
    assert page.chips["min"].isChecked() and not page.chips["max"].isChecked()
    banners = kids(page, Banner)
    assert len(banners) == 1 and banners[0].tone == "caution"
    assert result_chips(win) == {}  # hasil usang tidak digambar
    assert win.diagram.rbar.isVisible() and "hubung singkat" in win.diagram.rbar.text.text()
    click(win.diagram.rbar.run)  # Hitung ulang pada bilah kanvas menghitung studi terpilih
    assert win.state.sc_result.case == "min" and win.state.sc_status() == "fresh"
    assert not win.diagram.rbar.isVisible()


@needs_pp
def test_kapasitas_pemutus_dari_panel_properti_menghasilkan_temuan(win):
    win.state.select_el("bus", "pnk")
    pump()
    inp = win.right.prop._refs["inputs"]["ib"]
    inp.setFocus()
    inp.setText("10")
    QTest.keyClick(inp, Qt.Key.Key_Return)
    pump()
    assert win.doc.net.bus("pnk").ib == 10.0
    win.state.run_short_circuit()
    pump()
    assert any(i.rule == "SC03" and i.id == "pnk" for i in win.state.sc_result.issues)
    text, tone = win.right.tabs._badge["pf"]
    assert text == "1" and tone == "al"


@needs_pp
def test_klik_baris_tabel_memilih_bus(win):
    page = open_study(win, "sc")
    click(page.run)
    row = next(r for r in kids(page, TableRowW) if r.row.id == "pnk")
    assert "Ith" in row.toolTip()
    click(row)
    assert win.doc.selection == ("bus", "pnk") and win.state.rtab == "prop"


def test_tanpa_pandapower_hubung_singkat_tetap_bisa_dihitung(win, monkeypatch):
    import nusagrid.engine.shortcircuit as sc_mod

    monkeypatch.setattr(sc_mod, "available", lambda: False)
    page = open_study(win, "sc")
    win.right.refresh()
    pump()
    assert page.run.isEnabled()
    assert not any("pandapower" in b.text for b in kids(page, Banner))
    click(page.run)
    assert win.state.sc_result.status == "ok"


# ---------------------------------------------------------------- tak seimbang
def test_tak_seimbang_menampilkan_hasil_dan_label_fasa(win):
    unbalance(win)
    page = open_study(win, "ub")
    click(page.run)
    res = win.state.ub_result
    assert res.status == "ok" and win.state.ub_status() == "fresh"
    assert [c.label for c in kids(page, Readout)] == ["VUF maks.", "Tegangan fasa min.", "Pembebanan maks.", "Pelanggaran"]
    ids = [r.row.id for r in kids(page, TableRowW)]
    assert "stg" in ids and "L-08" in ids  # tabel bus dan tabel cabang
    labels = result_chips(win)
    assert labels[("bus", "stg")] == "✖ A 0,869 pu · 4,0 %"  # galat: tanda ✖ menyertai warna; batas Q, kompensasi reaktif contoh (spec §18.2), magnetisasi urutan nol trafo
    assert labels[("line", "L-08")].endswith(" %") and not any(a in labels[("line", "L-08")] for a in "→←↑↓")  # tanpa panah
    text, tone = win.right.tabs._badge["pf"]
    assert text == "6" and tone == "al"  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)


def test_fasa_beban_diisi_dari_panel_properti(win):
    win.state.select_el("load", win.doc.net.loads[0].id)
    pump()
    inputs = win.right.prop._refs["inputs"]
    for key, val in (("pa", "50"), ("pb", "30"), ("pc", "20")):
        inp = inputs[key]
        inp.setFocus()
        inp.setText(val)
        QTest.keyClick(inp, Qt.Key.Key_Return)
        pump()
        inputs = win.right.prop._refs["inputs"]
    d = win.doc.net.loads[0]
    assert (d.pa, d.pb, d.pc) == (50.0, 30.0, 20.0)
    win.state.set_study("ub")
    win.state.run_study()  # F5 menghitung studi terpilih
    pump()
    assert win.state.ub_result.load_mw["a"] > win.state.ub_result.load_mw["c"]


def test_f5_menghitung_studi_terpilih(win):
    open_study(win, "ub")
    QTest.keyClick(win, Qt.Key.Key_F5)
    pump()
    assert win.state.ub_result is not None and win.state.pf_result is None


def test_tingkat_beban_tak_seimbang_terpisah_dari_aliran_daya(win):
    page = open_study(win, "ub")
    click(page.run)
    click(page.chips[0.6])
    assert win.state.ub_level == 0.6 and win.state.pf_level == 1.0 and win.state.ub_status() == "stale"
    assert "beban 60 %" in page.note.text()


def test_studi_aliran_daya_kembali_menampilkan_label_aliran_daya(win):
    open_study(win, "ub")
    win.state.run_unbalanced()
    pump()
    win.state.run_power_flow()  # menghitung aliran daya memilih studinya kembali
    pump()
    assert win.state.study == "pf" and isinstance(win.right.stack.currentWidget(), PowerFlowPage)
    labels = result_chips(win)
    assert any(t.startswith(("→", "←", "↑", "↓")) for (k, _i), t in labels.items() if k == "line")


def test_pembagian_fasa_tidak_valid_memblokir(win):
    unbalance(win, 60.0, None, None)
    page = open_study(win, "ub")
    click(page.run)
    assert win.state.ub_result.status == "blocked" and kids(page, Readout) == []
    assert kids(page, Banner)[0].tone == "alarm"
    assert win.doc.message.startswith("Aliran daya tak seimbang tidak dijalankan")


# ---------------------------------------------------------------- ekspor
def test_baris_ekspor_mengikuti_studi_terpilih(win, tmp_path):
    from nusagrid.ui.file_actions import export_rows

    assert export_rows("none")[STUDY_EXPORT_ROW][2] is False
    assert "Pilih Hubung singkat" in export_rows("none", "pf", "none")[STUDY_EXPORT_ROW][1]
    assert export_rows("none", "ub", "none")[STUDY_EXPORT_ROW][2] is False
    assert export_rows("none", "ub", "fresh")[STUDY_EXPORT_ROW][1].startswith("Tak seimbang")
    unbalance(win)
    open_study(win, "ub")
    win.state.run_unbalanced()
    pump()
    path = tmp_path / "ub.xlsx"
    assert win.files.export_study_xlsx_to("ub", str(path)) and path.exists()
    assert win.doc.message.startswith("Ekspor hasil tak seimbang")
    win.doc.add_bus(300, 300, 0.1, 109.0)  # hasil usang: ekspor ditolak tanpa membuka dialog
    pump()
    win.files._export_study("ub", "uji")
    assert "usang" in win.doc.message


# ---------------------------------------------------------------- tema
@pytest.mark.parametrize("mode", ["light", "dark"])
def test_halaman_tergambar_pada_kedua_tema(win, mode):
    theme.set(mode)
    unbalance(win)
    page = open_study(win, "ub")
    click(page.run)
    img = win.right.grab().toImage()
    assert not img.isNull() and img.width() == RIGHT_W
    theme.toggle()
    pump()
    assert not win.grab().toImage().isNull()


# ---------------------------------------------------------------- gangguan satu titik
def type_in(inp, text):
    inp.setFocus()
    inp.setText(text)
    QTest.keyClick(inp, Qt.Key.Key_Return)
    pump()


def point_page(win, kind, ident):
    """Pilih elemen, buka halaman Hubung singkat mode Satu titik, lalu jadikan pilihan itu titik gangguan."""
    win.state.select_el(kind, ident)
    pump()
    page = open_study(win, "sc")
    click(page.mode_chips["point"])
    click(page.set_point)
    return page


def page_texts(page):
    return [w.text() for w in page.findChildren(Label) + page.findChildren(Elided) if w.isVisibleTo(page)]


def test_mode_satu_titik_alur_lengkap(win):
    page = open_study(win, "sc")
    assert page.mode_chips["all"].isChecked() and not page.point_box.isVisibleTo(page)
    click(page.mode_chips["point"])
    assert win.state.sc_mode == "point" and page.point_box.isVisibleTo(page)
    assert not page.set_point.isEnabled() and not page.run.isEnabled()  # belum ada pilihan maupun titik
    assert "Belum dipilih" in page_texts(page) and "Pilih titik gangguan" in page_texts(page)
    win.state.select_el("bus", "pnk")
    pump()
    page = open_study(win, "sc")
    assert page.set_point.isEnabled()
    click(page.set_point)
    assert win.state.fault_point == FaultPoint("bus", "pnk")
    assert not page.pos_row.isVisibleTo(page) and not page.ckt_box.isVisibleTo(page)  # hanya untuk saluran
    assert [c.accessibleName() for c in page.kind_chips.values()] == ["3 fasa", "2 fasa", "2 fasa ke tanah", "1 fasa ke tanah"]
    click(page.kind_chips["1ph"])
    assert page.run.accessibleName() == "Hitung gangguan" and page.run.isEnabled()
    click(page.run)
    res = win.state.fault_result
    assert res.status == "ok" and res.options.kind == "1ph" and res.point.id == "pnk"
    assert win.state.fault_status() == "fresh" and win.state.study_status() == "fresh"
    assert win.state.sc_result is None  # hasil semua bus tidak tersentuh
    view = win.state.canvas_view()
    assert isinstance(view, FaultOverlay) and view.result is res
    assert "V min " in result_chips(win)[("bus", "pnk")]
    assert [c.label for c in kids(page, Readout)][0] == 'Ik" gangguan'
    ids = [r.row.id for r in kids(page, TableRowW)]
    assert "pnk" in ids and len(ids) > len(res.buses)  # tabel cabang, sumber, dan tegangan bus
    texts = page_texts(page)
    assert {"CABANG", "SUMBER", "TEGANGAN BUS"} <= set(texts)
    assert win.doc.message.startswith("Gangguan ")


def test_f5_dan_ganti_mode_mengikuti_mode(win):
    point_page(win, "bus", "pnk")
    QTest.keyClick(win, Qt.Key.Key_F5)
    pump()
    assert win.state.fault_result is not None and win.state.sc_result is None
    page = win.right.sc
    click(page.mode_chips["all"])
    assert win.state.study_status() == "none" and win.state.canvas_view() is None
    assert kids(page, Readout) == [] and page.run.accessibleName() == "Hitung hubung singkat"


def test_titik_dihapus_dikosongkan(win):
    page = point_page(win, "bus", "pnk")
    click(page.run)
    win.state.select_el("bus", "pnk")
    win.doc.delete_selected()
    pump()
    page = open_study(win, "sc")
    assert win.state.fault_point is None and win.state.fault_status() == "stale"
    assert "Pilih titik gangguan" in page_texts(page) and "Belum dipilih" in page_texts(page)
    assert not page.run.isEnabled() and result_chips(win) == {}
    win.state.run_study()  # F5 tanpa titik hanya memberi pesan
    assert win.doc.message.startswith("Pilih titik gangguan")


def set_ckt(win, ident, ckt):
    net = win.doc.net.clone()
    next(l for l in net.lines if l.id == ident).ckt = ckt
    win.doc._commit("uji: sirkuit", net)
    pump()


def test_saluran_posisi_sirkuit_dan_dijepit_saat_sirkuit_berkurang(win):
    set_ckt(win, "L-08", 2)
    page = point_page(win, "line", "L-08")
    assert win.state.fault_point == FaultPoint("line", "L-08", 50.0, 1)
    assert page.pos_input.text() == "50" and list(page.ckt_chips) == [1, 2]
    type_in(page.pos_input, "12,5")
    click(page.ckt_chips[2])
    assert win.state.fault_point == FaultPoint("line", "L-08", 12.5, 2)
    type_in(page.pos_input, "150")
    assert win.state.fault_point.pos == 100.0 and page.pos_input.text() == "100"
    click(page.run)
    assert win.state.fault_result.status == "ok" and win.state.fault_status() == "fresh"
    set_ckt(win, "L-08", 1)
    assert win.state.fault_point == FaultPoint("line", "L-08", 100.0, 1)
    assert list(page.ckt_chips) == [1] and win.state.fault_status() == "stale"


def test_undo_hapus_saluran_memulihkan_titik_gangguan(win):
    set_ckt(win, "L-08", 2)
    page = point_page(win, "line", "L-08")
    type_in(page.pos_input, "12,5")
    click(page.ckt_chips[2])
    point = FaultPoint("line", "L-08", 12.5, 2)
    win.state.select_el("line", "L-08")
    win.doc.delete_selected()
    pump()
    assert win.state.fault_point is None
    win.doc.undo()
    pump()
    assert win.state.fault_point == point
    win.doc.redo()
    pump()
    assert win.state.fault_point is None
    win.doc.undo()
    pump()
    assert win.state.fault_point == point


def test_undo_redo_sirkuit_dan_elemen_baru_memulihkan_titik(win):
    set_ckt(win, "L-08", 2)
    point_page(win, "line", "L-08")
    win.state.set_fault_point(FaultPoint("line", "L-08", 50.0, 2))
    set_ckt(win, "L-08", 1)
    win.state.select_el("line", "L-08")
    win.doc.delete_selected()
    pump()
    win.doc.undo()
    assert win.state.fault_point == FaultPoint("line", "L-08", 50.0, 1)
    win.doc.undo()
    assert win.state.fault_point == FaultPoint("line", "L-08", 50.0, 2)
    ident = win.doc.add_bus(100, 100)
    win.state.set_fault_point(FaultPoint("bus", ident))
    win.doc.undo()
    assert win.state.fault_point is None
    win.doc.redo()  # redo mengembalikan elemen: titik ikut kembali
    assert win.state.fault_point == FaultPoint("bus", ident)


def test_undo_tidak_menimpa_titik_yang_dipilih_sesudahnya(win):
    point_page(win, "line", "L-08")
    win.state.select_el("line", "L-08")
    win.doc.delete_selected()
    win.state.set_fault_point(FaultPoint("bus", "pnk"))
    win.doc.undo()
    assert win.state.fault_point == FaultPoint("bus", "pnk")


def test_posisi_ketik_tidak_terbawa(win):
    page = point_page(win, "line", "L-08")
    page.pos_input.setFocus()
    page.pos_input.setText("30")  # tanpa Enter
    assert page.pos_input.hasFocus()
    win.state.set_fault_point(FaultPoint("line", "L-01", 50.0, 1))  # titik berganti, fokus tetap di isian
    pump()
    assert win.state.fault_point == FaultPoint("line", "L-01", 50.0, 1)
    assert page.pos_input.text() == "50"
    page.point_box.commit_inputs()
    assert win.state.fault_point.pos == 50.0


def test_ubah_rf_membuat_usang(win):
    page = point_page(win, "bus", "pnk")
    click(page.run)
    type_in(page.rf_input, "0,5")
    assert win.state.fault_rf == 0.5 and win.state.fault_status() == "stale"
    assert kids(page, Banner)[0].tone == "caution" and result_chips(win) == {}
    type_in(page.xf_input, "-2")  # negatif ditolak, isian dikembalikan
    assert win.state.fault_xf == 0.0 and page.xf_input.text() == "0" and "negatif" in win.doc.message
    type_in(page.rf_input, "abc")
    assert win.state.fault_rf == 0.5 and page.rf_input.text() == "0,5"


def test_ketikan_belum_disimpan_ikut_dihitung(win):
    page = point_page(win, "bus", "pnk")
    page.rf_input.setFocus()
    page.rf_input.setText("2")  # tanpa Enter; klik tombol tidak memindahkan fokus
    click(page.run)
    assert win.state.fault_result.meta["zf_ohm"] == 2 + 0j and win.state.fault_status() == "fresh"


@pytest.mark.parametrize("trigger", ["f5", "kanvas"])
def test_f5_dan_hitung_ulang_kanvas_menyimpan_ketikan(win, trigger):
    page = point_page(win, "bus", "pnk")
    click(page.run)
    type_in(page.xf_input, "1")  # hasil menjadi usang sehingga tombol kanvas tampil
    page.rf_input.setFocus()
    page.rf_input.setText("2")  # tanpa Enter
    if trigger == "f5":
        QTest.keyClick(win, Qt.Key.Key_F5)
    else:
        button = next(b for b in win.findChildren(TextButton) if b.toolTip().startswith("Hitung ulang studi terpilih"))
        button.clicked.emit()
    pump()
    assert win.state.fault_result.meta["zf_ohm"] == 2 + 1j and win.state.fault_status() == "fresh"


@pytest.mark.parametrize("ckt", [1, 4])
def test_halaman_muat_380(win, ckt):
    win.resize(1280, 620)
    set_ckt(win, "L-08", ckt)
    page = point_page(win, "line", "L-08")
    click(page.run)
    assert win.right.width() == RIGHT_W and win.state.fault_status() == "fresh"
    assert page.scroll.body.minimumSizeHint().width() <= page.scroll.viewport().width()
    names = [r.row.cells[0].text for r in kids(page, TableRowW)]
    assert names[:6] == ["Ia", "Ib", "Ic", "I0", "I1", "I2"]  # arus gangguan tepat di bawah kartu
    for r in kids(page, TableRowW):
        for c, cell, rc in zip(r.row.cells and r.columns, r.row.cells, _col_rects(r.width(), r.columns, r.height())):
            if c.align == "right":
                assert QFontMetricsF(mono(12, 500)).horizontalAdvance(cell.text) <= rc.width(), (c.title, cell.text)
    for w in page.findChildren(QWidget):
        if w.isVisibleTo(page) and not isinstance(w, QScrollBar):
            x = w.mapTo(page, QPoint(0, 0)).x()
            assert x >= 0 and x + w.width() <= page.width(), (type(w).__name__, w.accessibleName(), x, w.width())
    assert page.scroll.height() >= 200  # isian tetap dapat digulir pada jendela terkecil


def test_ujung_bintang_sirkulasi_delta_terbaca_pada_380(win):
    from test_engine_present_study import trafo3_net

    net = trafo3_net()
    net.trafo3s[0].vg = "Yyn0d5"
    win.doc._commit("uji: trafo 3 belitan", net)
    pump()
    page = point_page(win, "bus", net.trafo3s[0].mv)
    click(page.kind_chips["1ph"])
    click(page.run)
    rows = [r for r in kids(page, TableRowW) if r.row.cells[1].text == "bintang*"]
    assert rows and "sirkulasi belitan delta" in rows[0].toolTip()
    rc = _col_rects(rows[0].width(), rows[0].columns, rows[0].height())[1]
    assert QFontMetricsF(mono(12, 500)).horizontalAdvance("bintang*") <= rc.width()


def test_ekspor_mengikuti_mode(win, tmp_path, monkeypatch):
    from openpyxl import load_workbook

    page = point_page(win, "bus", "pnk")
    assert "Hitung hubung singkat dulu" in export_rows("none", "sc", win.state.study_status())[STUDY_EXPORT_ROW][1]
    click(page.run)
    assert "satu titik" in export_rows("none", "sc", "fresh", "point")[STUDY_EXPORT_ROW][1]
    path = tmp_path / "gangguan.xlsx"
    monkeypatch.setattr(win.files, "ask_path_save", lambda *a: str(path))
    win.files.do_export(STUDY_EXPORT_ROW)
    assert len(load_workbook(path).sheetnames) == 7
    assert win.doc.message.startswith("Ekspor hasil gangguan satu titik")
    if available():
        click(page.mode_chips["all"])
        click(page.run)
        other = tmp_path / "semua.xlsx"
        monkeypatch.setattr(win.files, "ask_path_save", lambda *a: str(other))
        win.files.do_export(STUDY_EXPORT_ROW)
        assert len(load_workbook(other).sheetnames) != 7


@pytest.mark.parametrize("kind,ident,pos", [("line", "L-08", 50.0), ("bus", "pnk", 0.0)])
def test_tombol_panel_properti(win, kind, ident, pos):
    win.state.select_el(kind, ident)
    pump()
    button = next(b for b in win.right.prop.findChildren(TextButton) if b.accessibleName() == "Jadikan titik gangguan")
    assert button.isVisibleTo(win.right.prop)
    click(button)
    assert win.state.study == "sc" and win.state.sc_mode == "point" and win.state.rtab == "pf"
    assert win.state.fault_point == FaultPoint(kind, ident, pos, 1)
    assert win.right.stack.currentWidget() is win.right.sc and win.right.sc.point_box.isVisibleTo(win.right.sc)


def test_tombol_panel_properti_mengikuti_pilihan_dan_hanya_bus_dan_saluran(win):
    def buttons():
        return [b for b in win.right.prop.findChildren(TextButton)
                if b.accessibleName() == "Jadikan titik gangguan" and b.isVisibleTo(win.right.prop)]

    win.state.select_el("line", "L-08")
    pump()
    win.state.select_el("line", "L-01")  # panel diperbarui di tempat: tombol memakai pilihan sekarang
    pump()
    (button,) = buttons()
    click(button)
    assert win.state.fault_point.id == "L-01"
    win.state.select_el("trafo", win.doc.net.trafos[0].id)
    win.state.set_rtab("prop")
    pump()
    assert buttons() == []


def test_panel_pemutus_menolak_negatif(win):
    win.state.select_el("bus", "pnk")
    pump()
    prop = win.right.prop
    inp = prop._refs["inputs"]["t_open"]
    assert inp.accessibleName() == "Waktu buka Bus PNK"
    before = win.doc.net.to_dict()
    inp.setFocus()
    inp.setText("-1")
    QTest.keyClick(inp, Qt.Key.Key_Return)
    pump()
    assert win.doc.net.to_dict() == before and inp.text() == ""

    chips = prop._refs["chips"]["ansi_rating"]
    assert [c.accessibleName() for c in chips] == ["Simetris", "Total", "Kosong"]
    click(chips[1])
    assert win.doc.net.bus("pnk").ansi_rating == "total"
    assert [c.isChecked() for c in prop._refs["chips"]["ansi_rating"]] == [False, True, False]


def test_panel_rating_ansi_chip_di_dalam_kelompok_pemutus(win):
    win.state.select_el("bus", "pnk")
    pump()
    prop = win.right.prop
    assert "ansi_rating" not in prop._refs["inputs"]  # bukan kotak isian angka
    lay = prop.scroll.lay
    tops = [lay.itemAt(i).widget() for i in range(lay.count())]

    def at(w):
        """Urutan baris panel (anak langsung tata letak) yang memuat widget `w`."""
        return next(i for i, t in enumerate(tops) if t is not None and (t is w or t.isAncestorOf(w)))

    head = next(x for x in prop.scroll.body.findChildren(Label) if x.text().lower() == "pemutus")
    chips = prop._refs["chips"]["ansi_rating"]
    assert at(head) < at(prop._refs["inputs"]["t_open"]) < at(chips[0])
    click(chips[0])
    assert win.doc.net.bus("pnk").ansi_rating == "sym"  # panel diperbarui di tempat tanpa galat
    assert [c.isChecked() for c in prop._refs["chips"]["ansi_rating"]] == [True, False, False]


# ---------------------------------------------------------------- pilihan standar IEC | ANSI
def test_chip_standar_ansi_alur(win):
    page = open_study(win, "sc")
    assert list(page.std_chips) == ["iec", "ansi"] and page.std_chips["iec"].isChecked()
    click(page.std_chips["ansi"])
    assert win.state.sc_standard == "ansi" and page.std_chips["ansi"].isChecked()
    click(page.run)
    assert win.state.sc_status() == "fresh" and win.state.sc_result.buses["pnk"].ansi is not None
    rows = kids(page, TableRowW)
    assert "X/R" in [c.title for c in rows[0].columns]
    assert "kA int" in result_chips(win)[("bus", "pnk")]
    assert [c.label for c in kids(page, Readout)] == ["Isym terbesar", "X/R pada bus itu", "Tugas terburuk"]
    click(page.std_chips["iec"])
    assert win.state.sc_standard == "iec" and win.state.sc_status() == "stale" and result_chips(win) == {}
    click(page.mode_chips["point"])  # pilihan standar hanya untuk mode Semua bus
    assert not page.std_box.isVisibleTo(page)


@pytest.mark.parametrize("std", ["iec", "ansi"])
def test_tabel_ansi_muat_380(win, std):
    win.resize(1280, 620)
    net = win.doc.net.clone()
    for b in net.buses:  # rating kecil: semua baris bertanda glif status (sel bus paling sempit)
        b.ib = 0.01
    win.doc._commit("uji: rating pemutus kecil", net)
    pump()
    page = open_study(win, "sc")
    click(page.std_chips[std])
    click(page.run)
    assert win.right.width() == RIGHT_W and win.state.sc_status() == "fresh"
    assert page.scroll.body.minimumSizeHint().width() <= page.scroll.viewport().width()
    rows = kids(page, TableRowW)
    assert rows
    for r in rows:
        for c, cell, rc in zip(r.columns, r.row.cells, _col_rects(r.width(), r.columns, r.height())):
            if c.align == "right":
                assert QFontMetricsF(mono(12, 500)).horizontalAdvance(cell.text) <= rc.width(), (c.title, cell.text)
        # sel bus (kiri) tidak terpotong, juga pada baris bertanda (glif status 17 px di depan nama)
        rc = _col_rects(r.width(), r.columns, r.height())[0]
        assert r.row.status == "alarm", r.row.id
        room = rc.width() - 17
        assert QFontMetricsF(sans(12.5, 600)).horizontalAdvance(r.row.cells[0].text) <= room, r.row.cells[0].text
    for w in page.findChildren(QWidget):
        if w.isVisibleTo(page) and not isinstance(w, QScrollBar):
            x = w.mapTo(page, QPoint(0, 0)).x()
            assert x >= 0 and x + w.width() <= page.width(), (type(w).__name__, w.accessibleName(), x, w.width())


# ---------------------------------------------------------------- isian hubung singkat (tahap 3)
def _pilih(win, kind, ident):
    win.state.select_el(kind, ident)
    win.state.set_rtab("prop")
    pump()
    return win.right.prop


def typed(inp, text):
    inp.setFocus()
    pump()
    inp.selectAll()
    QTest.keyClicks(inp, text)
    QTest.keyClick(inp, Qt.Key.Key_Return)


def test_panel_isi_dan_kosongkan(win):
    prop = _pilih(win, "gen", "G-01")
    g = lambda: win.doc.net.get("gen", "G-01")
    assert g().xdss is None
    inp = prop._refs["inputs"]["xdss"]
    hint = inp.placeholderText()
    assert hint.startswith("tipikal 0,")
    typed(inp, "0,18")
    pump()
    assert g().xdss == 0.18 and inp.text() == "0,18" and inp.placeholderText() == ""
    win.doc.undo()
    pump()
    assert g().xdss is None and inp.text() == "" and inp.placeholderText() == hint
    typed(inp, "0,18")
    pump()
    inp.setFocus()
    inp.selectAll()
    QTest.keyClick(inp, Qt.Key.Key_Delete)
    QTest.keyClick(inp, Qt.Key.Key_Return)
    pump()
    assert g().xdss is None and inp.placeholderText() == hint


def test_panel_tolak_nilai_tidak_sah(win):
    win.doc.set_chip("gen", "G-01", "tp", "solar", "Jenis")
    prop = _pilih(win, "gen", "G-01")
    inp = prop._refs["inputs"]["k_sc"]
    before = win.doc.net.to_dict()
    typed(inp, "-1")
    pump()
    assert win.doc.net.to_dict() == before and inp.text() == ""
    # nilai dari berkas (tidak lewat panel) tampil merah
    win.doc.net.get("gen", "G-01").k_sc = -1.0
    win.doc.net.get("gen", "G-01").sc_mode = "abc"
    prop.refresh()
    pump()
    assert prop._refs["inputs"]["k_sc"].property("bad") is True
    assert any("nilai tidak sah" in x.text().lower() for x in prop.scroll.body.findChildren(Label))


def test_panel_chip_mode_dan_vector_group(win):
    win.doc.set_chip("gen", "G-01", "tp", "solar", "Jenis")
    prop = _pilih(win, "gen", "G-01")
    assert "sc_mode" not in prop._refs["inputs"] and "k_q" not in prop._refs["inputs"]
    click(prop._refs["chips"]["sc_mode"][1])
    pump()
    assert win.doc.net.get("gen", "G-01").sc_mode == "gridcode"
    assert win.doc.message.endswith("kosong → Arus reaktif sesuai grid code")
    assert "k_q" in prop._refs["inputs"] and "k2" in prop._refs["inputs"]
    t = win.doc.net.trafos[0].id
    prop = _pilih(win, "trafo", t)
    chips = prop._refs["chips"]["vg"]
    click(next(c for c in chips if c.accessibleName() == "Dyn"))
    pump()
    assert win.doc.net.get("trafo", t).vg == "Dyn"


@pytest.mark.parametrize("kind", ["line", "trafo", "trafo3", "solar", "coal", "import"])
def test_panel_muat_380(win, kind):
    win.resize(1280, 620)
    if kind == "trafo3":
        ident = win.doc.create_trafo3("sg2", "sgk", "smb")
    elif kind in ("line", "trafo"):
        ident = win.doc.net.collection(kind)[0].id
    else:
        win.doc.set_chip("gen", "G-01", "tp", kind, "Jenis")
        if kind == "solar":
            win.doc.set_chip("gen", "G-01", "sc_mode", "gridcode", "Mode")
        kind, ident = "gen", "G-01"
    prop = _pilih(win, kind, ident)
    assert win.right.width() == RIGHT_W
    assert prop.scroll.body.minimumSizeHint().width() <= prop.scroll.viewport().width()
    for inp in prop._refs["inputs"].values():  # placeholder tidak terpotong
        hint = inp.placeholderText()
        if hint:
            assert inp.fontMetrics().horizontalAdvance(hint) <= inp.width() - 24, hint


def test_pilih_ulang_titik_sama_tidak_ditimpa_undo(win):
    """Memilih ulang titik yang sama secara eksplisit membuang memo: undo tidak memulihkan sirkuit lama."""
    set_ckt(win, "L-08", 2)
    point_page(win, "line", "L-08")
    win.state.set_fault_point(FaultPoint("line", "L-08", 50.0, 2))
    set_ckt(win, "L-08", 1)  # titik dipangkas ke sirkuit 1
    win.state.set_fault_point(FaultPoint("line", "L-08", 50.0, 1))
    win.doc.undo()
    pump()
    assert win.state.fault_point == FaultPoint("line", "L-08", 50.0, 1)


# ---------------------------------------------------------------- deret waktu
def test_halaman_deret_waktu_hitung(win):
    page = open_study(win, "pf")
    click(page.studies.chips["ts"])
    ts = win.right.stack.currentWidget()
    assert isinstance(ts, TimeSeriesPage) and win.state.study == "ts" and ts.run.accessibleName() == "Hitung deret waktu"
    assert win.state.ts_status() == "none" and win.state.canvas_view() is None
    click(ts.chips["day"])
    QTest.mouseClick(ts.run, LEFT)  # tanpa pump: hitungan 24 jam bisa selesai di dalam putaran peristiwa
    win._flush_now()
    assert win.state.ts_running and not ts.run.isEnabled() and ts.cancel.isVisible() and ts.bar.isVisible()
    wait_ts(win)
    res = win.state.ts_result
    assert res is not None and res.hours == 24 and res.start == 14 * 24 and win.state.ts_status() == "fresh"
    assert ts.run.isEnabled() and not ts.cancel.isVisible() and not ts.bar.isVisible()
    energy = next(r for r in kids(ts, Readout) if r.label == "Energi beban")
    assert energy.value == fm(res.energy.load_mwh, 1) and "," in energy.value
    assert isinstance(win.state.canvas_view(), TsOverlay) and result_chips(win)
    assert win.doc.message.startswith("Deret waktu 2026")
    assert kids(ts, TableRowW)


def test_tanggal_dan_periode_deret_waktu(win):
    ts = open_study(win, "ts")
    assert (win.state.ts_period, win.state.ts_date) == ("day", (1, 15))
    win.state.set_ts_date(2, 31)  # 29 Februari ke atas tidak dapat dipilih
    pump()
    assert win.state.ts_date == (2, 28) and ts.day_pick.count() == 28
    assert ts.day_pick.isEnabled() and ts.month_pick.isEnabled()
    click(ts.chips["year"])
    assert win.state.ts_selection() == (0, 8760) and not ts.day_pick.isEnabled() and not ts.month_pick.isEnabled()


def test_deret_waktu_tidak_memblok(win):
    ts = open_study(win, "ts")
    click(ts.chips["week"])
    click(ts.run)
    worst = wait_ts(win, 30.0)
    assert win.state.ts_result.hours == 168
    assert worst <= 0.2, f"selang terbesar {worst * 1000:.0f} ms"


def test_batal_dan_edit_saat_hitung(win, monkeypatch):
    from nusagrid.engine import timeseries

    ts = open_study(win, "ts")
    calls, real = [], timeseries.run_time_series

    def counted(*a, **k):
        calls.append(threading.get_ident())
        return real(*a, **k)

    monkeypatch.setattr(timeseries, "run_time_series", counted)
    click(ts.run)
    wait_ts(win)
    old = win.state.ts_result

    # batal: hasil lama tetap
    win.state.set_ts_period("year")
    win.state.run_time_series()
    thread = win.state._ts_thread
    win.state.run_time_series()  # Hitung dua kali: tidak ada utas kedua
    win.state.run_study()  # F5 juga
    assert win.state._ts_thread is thread
    pump()
    click(ts.cancel)
    wait_ts(win)
    assert win.state.ts_result is old and "dibatalkan" in win.doc.message
    assert len(calls) == 2 and threading.get_ident() not in calls

    # edit saat berjalan: hasil yang datang usang
    win.state.set_ts_period("day")
    assert win.state.ts_status() == "fresh"
    win.state.run_time_series()
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", "310", False)
    wait_ts(win)
    assert win.state.ts_result is not old and win.state.ts_status() == "stale"
    assert win.state.canvas_view() is None and "usang" in win.doc.message


def test_galat_di_utas_latar_dilaporkan(win, monkeypatch):
    from nusagrid.engine import timeseries

    def boom(*_a, **_k):
        raise RuntimeError("uji galat")

    monkeypatch.setattr(timeseries, "run_time_series", boom)
    open_study(win, "ts")
    win.state.run_time_series()
    wait_ts(win)
    assert win.state.ts_result is None and win.doc.message == "Deret waktu gagal dihitung: uji galat"


def test_tutup_jendela_saat_hitung(win):
    open_study(win, "ts")
    win.state.set_ts_period("year")
    win.state.run_time_series()
    thread = win.state._ts_thread
    win.doc.dirty = False
    win.close()
    assert thread.isFinished() and not win.state.ts_running


def test_opsi_aliran_daya_dipakai_deret_waktu(win):
    open_study(win, "ts")
    win.state.set_pf_q_limits(False)
    win.state.set_pf_tap_control(False)
    win.state.run_time_series()
    wait_ts(win)
    opts = win.state.ts_result.meta["options"]
    assert opts["enforce_q_limits"] is False and opts["tap_control"] is False
    assert win.state.ts_status() == "fresh"
    for setter, value in (
        (win.state.set_pf_q_limits, False), (win.state.set_pf_tap_control, False),
        (win.state.set_pf_shunt_control, True), (win.state.set_pf_dist_slack, False),
    ):
        setter(not value)
        assert win.state.ts_status() == "stale", setter.__name__
        setter(value)
        assert win.state.ts_status() == "fresh", setter.__name__


def test_bar_studi_muat_380(win):
    for key in ("pf", "sc", "ub", "ts", "opf", "vvo", "hc"):
        page = open_study(win, key)
        bar = page.studies
        assert page.width() <= RIGHT_W and bar.width() <= page.width()
        assert list(bar.chips) == ["pf", "sc", "ub", "ts", "opf", "vvo", "hc"]
        rects = []
        for chip in bar.chips.values():
            r = chip.rect().translated(chip.mapTo(bar, QPoint(0, 0)))
            assert chip.visibleRegion().boundingRect() == chip.rect(), "chip terpotong"
            assert bar.rect().contains(r) and not any(r.intersects(o) for o in rects)
            rects.append(r)
        assert page.scroll.horizontalScrollBar().maximum() == 0


# ---------------------------------------------------------------- deret waktu: jam, putar, grafik, peta panas
def ts_page(win, period="day"):
    """Halaman Deret waktu dengan hasil periode `period` model sekarang (dihitung di utas latar)."""
    ts = open_study(win, "ts")
    click(ts.chips[period])
    win.state.run_time_series()
    wait_ts(win, 30.0)
    assert win.state.ts_status() == "fresh"
    return ts


def year_result(res):
    """Hasil setahun buatan (tanpa hitung) dari hasil satu hari: deret harian diulang 365 kali, tegangan bus pertama
    diberi riak, satu lonjakan, satu lembah, dan satu jam kosong. Sidik model dan opsinya tetap, jadi hasil ini sah
    untuk periode Tahun pada model yang sama."""
    import dataclasses

    import numpy as np

    rng = np.random.default_rng(7)
    tile = lambda a: np.tile(a, (365,) + (1,) * (a.ndim - 1))  # noqa: E731
    vm = tile(res.vm).astype(np.float32)
    vm[:, 0] += rng.normal(0.0, 0.004, 8760).astype(np.float32)
    vm[5000, 0], vm[100, 0], vm[3000, 0] = 1.2, 0.8, np.nan
    return dataclasses.replace(
        res, start=0, hours=8760, vm=vm, loading=tile(res.loading), gen_p=tile(res.gen_p), load_mw=tile(res.load_mw),
        loss_mw=tile(res.loss_mw), rest_mw=tile(res.rest_mw), ok=tile(res.ok), rest_pos_mw=tile(res.rest_pos_mw),
        ctrl_pos=tile(res.ctrl_pos), soc=tile(res.soc), curt_mw=tile(res.curt_mw), meta=dict(res.meta))


def put_year(win, res):
    st = win.state
    st.set_ts_period("year")
    st._set_ts_result(res)
    st.changed.emit("study")
    pump()
    assert st.ts_status() == "fresh"


def test_penggeser_mengubah_jam(win):
    from nusagrid.core.profiles import hour_label

    ts = ts_page(win)
    st, res = win.state, win.state.ts_result
    assert ts.slider.isEnabled() and ts.slider.maximum() == res.hours - 1 and ts.hour_label.text() == "Terburuk"
    cards = kids(ts, Readout)
    assert cards
    ts.slider.setValue(7)
    pump()
    assert st.ts_hour == 7 and ts.hour_label.text() == hour_label(res.year, res.start + 7)
    assert all(a is b for a, b in zip(kids(ts, Readout), cards)) and len(kids(ts, Readout)) == len(cards)
    ts.slider.setValue(8)
    pump()
    assert st.ts_hour == 8 and ts.chart.cursor_row() == 8
    assert all(a is b for a, b in zip(kids(ts, Readout), cards))
    click(ts.worst_btn)
    assert st.ts_hour is None and ts.hour_label.text() == "Terburuk" and ts.chart.cursor_row() is None


def test_putar_maju_dan_berhenti(win):
    ts = ts_page(win)
    st, res = win.state, win.state.ts_result
    click(ts.play)
    assert st.ts_playing and st._ts_timer.isActive() and st._ts_timer.interval() == 250
    assert ts.play.accessibleName() == "Jeda"
    seen = []
    for _ in range(res.hours + 3):
        if not st.ts_playing:
            break
        st._ts_tick()
        seen.append(st.ts_hour)
    pump()
    assert seen == list(range(res.hours)) and st.ts_hour == res.hours - 1
    assert not st.ts_playing and not st._ts_timer.isActive() and ts.play.accessibleName() == "Putar"
    assert ts.slider.value() == res.hours - 1
    st.toggle_ts_play()  # di jam terakhir: mulai lagi dari jam pertama
    st._ts_tick()
    assert st.ts_playing and st.ts_hour == 0
    ts.slider.setValue(5)  # digeser tangan: berhenti
    pump()
    assert not st.ts_playing and st.ts_hour == 5
    st.toggle_ts_play()
    end = time.monotonic() + 3.0
    while st.ts_hour < 7:  # pewaktu sungguhan: 4 jam per detik
        assert time.monotonic() < end
        QCoreApplication.processEvents()
        time.sleep(0.01)
    st.toggle_ts_play()
    assert not st.ts_playing


def test_putar_berhenti_saat_edit(win):
    ts = ts_page(win)
    st = win.state
    st.set_ts_hour(3)
    st.toggle_ts_play()
    st._ts_tick()
    pump()
    assert st.ts_playing and st.ts_hour == 4
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", "310", False)
    assert not st.ts_playing and st.ts_hour is None and not st._ts_timer.isActive()
    st._ts_tick()  # tik yang sudah antre tidak berbuat apa-apa
    pump()
    assert st.ts_hour is None and st.ts_status() == "stale"
    assert not ts.slider.isEnabled() and not ts.play.isEnabled() and not ts.worst_btn.isEnabled()
    st.set_ts_hour(5)  # hasil usang: jam tidak dapat dipilih
    assert st.ts_hour is None
    # hasil baru saat bermain: berhenti dan kembali ke terburuk
    win.doc.undo()
    pump()
    assert st.ts_status() == "fresh" and ts.slider.isEnabled()
    st.toggle_ts_play()
    st._ts_tick()
    st.run_time_series()
    wait_ts(win)
    assert not st.ts_playing and st.ts_hour is None
    # lapisan hasil dimatikan: penggeser dan putar mati
    st.toggle_ts_play()
    st._ts_tick()
    st.toggle_result()
    pump()
    assert not st.ts_playing and not ts.slider.isEnabled() and not ts.play.isEnabled()
    st.toggle_result()
    pump()
    assert ts.slider.isEnabled() and ts.play.isEnabled()


def test_grafik_elemen_terpilih(win):
    from PySide6.QtCore import QPointF

    from nusagrid.engine import present_study as ps
    from nusagrid.engine.schema import Limits

    ts = ts_page(win)
    st, res = win.state, win.state.ts_result
    worst_bus = ps.ts_bus_table(res).rows[0].id
    assert st.ts_chart_key() == f"bus:{worst_bus}" and ts.chart.key == f"bus:{worst_bus}"
    lim = Limits(**res.meta["options"]["limits"])
    assert ts.chart.limits() == [lim.v_caution_low, lim.v_caution_high]
    win.doc.select("line", "L-01")
    pump()
    st.set_rtab("pf")
    pump()
    assert st.ts_chart_key() == "line:L-01" and ts.chart.key == "line:L-01" and "L-01" in ts.chart_title.text()
    assert ts.chart.limits() == [lim.load_alarm]
    x_labels, y_labels = ts.chart.axis_labels()
    assert x_labels == ["00", "06", "12", "18"]
    assert len(y_labels) == 5 and all("," in t for t in y_labels), y_labels
    assert ts.chart.points() == res.hours
    win.doc.select("load", "D-01")  # bukan bus atau cabang: kembali ke bus terburuk
    pump()
    assert st.ts_chart_key() == f"bus:{worst_bus}"
    st.set_rtab("pf")
    pump()
    ts.scroll.ensureWidgetVisible(ts.chart)
    pump()
    got = []
    ts.chart.hourPicked.connect(got.append)
    c = ts.chart.viewport().rect().center()
    want = round(ts.chart.chart().mapToValue(QPointF(c)).x())
    QTest.mouseClick(ts.chart.viewport(), LEFT, pos=c)
    pump()
    assert 6 <= want <= 18 and got == [want] and st.ts_hour == want


def test_grafik_setahun_diringkas(win):
    import numpy as np

    from nusagrid.ui.ts_charts import TsChart

    open_study(win, "ts")
    win.state.run_time_series()
    wait_ts(win)
    day = win.state.ts_result
    res = year_result(day)
    chart = TsChart()
    chart.resize(348, 200)
    chart.show()
    pump()
    chart.set_series(res, f"bus:{res.bus_ids[0]}", None)
    pts = chart.series_points()
    assert 0 < chart.points() == len(pts) <= 2 * chart.width()
    ys, xs = [p[1] for p in pts], [p[0] for p in pts]
    col = res.vm[:, 0].astype(float)
    assert min(ys) == pytest.approx(float(np.nanmin(col))) and max(ys) == pytest.approx(float(np.nanmax(col)))
    assert xs == sorted(xs) and 100 in xs and 5000 in xs
    assert chart.axis_labels()[0][:3] == ["Jan", "Feb", "Mar"]
    chart.set_series(day, f"bus:{day.bus_ids[0]}", 3)  # 24 jam: tidak diringkas
    assert chart.points() == 24 and chart.cursor_row() == 3
    chart.close()


def test_peta_panas_tahun_saja(win):
    import math as _m

    ts = ts_page(win)
    assert not ts.heatmap.isVisibleTo(ts) and ts.chart.isVisibleTo(ts)
    st = win.state
    put_year(win, year_result(st.ts_result))
    res = st.ts_result
    assert ts.heatmap.isVisibleTo(ts) and ts.heatmap.key == st.ts_chart_key()
    ts.scroll.ensureWidgetVisible(ts.heatmap)
    pump()
    hm = ts.heatmap
    w, h = hm.width(), hm.height()
    assert w <= ts.scroll.viewport().width()
    x, y = _m.ceil(31 * w / 365), int(10.5 * h / 24)
    assert hm.cell_at(x, y) == (31, 10)
    QTest.mouseClick(hm, LEFT, pos=QPoint(x, y))
    pump()
    assert st.ts_hour == 31 * 24 + 10 - res.start


def test_tabel_operasi_kendali(win):
    from test_timeseries import oltc_ts

    win.doc.replace_model(oltc_ts(), "uji OLTC deret waktu")
    pump()
    ts = ts_page(win)
    res = win.state.ts_result
    assert res.ctrl_keys == ["trafo:T-1"]
    rows = kids(ts, TableRowW)
    ctrl = [r for r in rows if r.row.kind == "trafo" and r.row.id == "T-1"]
    assert ctrl and ctrl[0].row.cells[1].text == fm(res.ctrl_ops["trafo:T-1"])
    bus_rows = [r for r in rows if r.row.kind == "bus"]
    y = lambda wdg: wdg.mapTo(ts.scroll.body, QPoint(0, 0)).y()  # noqa: E731
    assert y(ts.chart) < y(ctrl[0]) < min(y(r) for r in bus_rows)
    texts = [w.text() for w in kids(ts, Label)]
    assert "OPERASI KENDALI" in texts  # judul bagian berhuruf besar


@pytest.mark.parametrize("period", ["day", "year"])
def test_deret_waktu_halaman_muat_380(win, period):
    win.resize(1280, 620)
    ts = ts_page(win)
    if period == "year":
        put_year(win, year_result(win.state.ts_result))
    win.state.set_ts_hour(5)
    pump()
    page = ts
    assert win.right.width() == RIGHT_W
    assert page.scroll.body.minimumSizeHint().width() <= page.scroll.viewport().width()
    assert page.scroll.horizontalScrollBar().maximum() == 0
    for w in (ts.play, ts.slider, ts.hour_label, ts.worst_btn, ts.chart, ts.chart_title, ts.heatmap):
        if w.isVisibleTo(page):
            x = w.mapTo(page, QPoint(0, 0)).x()
            assert x >= 0 and x + w.width() <= page.scroll.viewport().width(), (type(w).__name__, x, w.width())
    assert ts.chart.height() == 200
    text = ts.hour_label.text()
    assert QFontMetricsF(ts.hour_label.font()).horizontalAdvance(text) <= ts.hour_label.width() + 1


def test_shutdown_berbatas_waktu(win, monkeypatch, caplog):
    import logging

    from nusagrid.engine import timeseries

    release = threading.Event()

    def stuck(*_a, **_k):  # pekerja yang tidak memeriksa pembatalan
        release.wait(30.0)
        raise RuntimeError("dilepas")

    monkeypatch.setattr(timeseries, "run_time_series", stuck)
    st = win.state
    open_study(win, "ts")
    st.run_time_series()
    thread = st._ts_thread
    t = time.perf_counter()
    with caplog.at_level(logging.WARNING):
        st.shutdown_time_series()
    dt = time.perf_counter() - t
    assert dt <= 6.0 and not st.ts_running and st._ts_thread is None
    assert any("deret waktu" in r.getMessage() for r in caplog.records)
    release.set()
    assert thread.wait(10000)
    pump()


def test_peta_panas_dan_kanvas_sama_di_batas(win):
    """Nilai float32 tepat di batas (0,95 pu tersimpan 0,94999999; 80 % tersimpan 79,99999) memberi status yang sama
    di peta panas dan label satu jam: dibulatkan dulu, jadi tidak melewati batas."""
    import numpy as np

    from nusagrid.engine.postprocess import STATUS_BY_CODE
    from nusagrid.engine.present_study import TsHourOverlay
    from nusagrid.ui.ts_charts import TsHeatmap

    open_study(win, "ts")
    win.state.run_time_series()
    wait_ts(win)
    res = year_result(win.state.ts_result)
    row, b, k = 4000, res.bus_ids[1], res.branch_keys[0]
    lim = res.meta["options"]["limits"]
    res.vm[row, 1] = np.float32(lim["v_caution_low"])
    res.loading[row, 0] = np.float32(lim["load_caution"] - 1e-5)
    res.vm[row + 1, 1] = np.float32(lim["v_caution_low"] - 1e-4)  # sungguh di bawah batas
    assert float(res.vm[row, 1]) < lim["v_caution_low"]
    hm = TsHeatmap()
    day, hour = divmod(res.start + row, 24)
    for r, key in ((row, f"bus:{b}"), (row + 1, f"bus:{b}"), (row, k)):
        hm.set_data(res, key)
        d, h = divmod(res.start + r, 24)
        cell = STATUS_BY_CODE[int(hm._codes[h, d])]
        ov = TsHourOverlay(res, r)
        canvas = ov.bus_status(b) if key.startswith("bus:") else ov.branch_status(*k.split(":"))
        assert cell == canvas, (key, r, cell, canvas)
    hm.set_data(res, f"bus:{b}")
    assert STATUS_BY_CODE[int(hm._codes[hour, day])] == "ok"
    assert STATUS_BY_CODE[int(hm._codes[(hour + 1) % 24, day + (hour + 1) // 24])] == "caution"


# ---------------------------------------------------------------- deret waktu tahap 3: BESS, pembatasan, minor tahap 2
def bess_page(win, net=None):
    """Halaman Deret waktu dengan hasil satu hari model BESS dan pembatasan (test_ts_curtail.bess_curt_net)."""
    from test_ts_curtail import bess_curt_net

    win.doc.replace_model(net or bess_curt_net(), "uji BESS deret waktu")
    pump()
    return ts_page(win)


def fits(w, row) -> None:
    """Semua sel nilai dan judul kolom baris tabel `w` muat tanpa dipotong pada lebarnya sekarang."""
    head = QFontMetricsF(sans(11, 600))
    for i, (c, cell, rc) in enumerate(zip(w.columns, row.cells, w.rects())):
        assert rc.left() >= 0 and rc.right() <= w.width(), (c.title, rc)
        if i:
            assert QFontMetricsF(mono(12, 500)).horizontalAdvance(cell.text) <= rc.width(), (c.title, cell.text)
            assert head.horizontalAdvance(f"{c.title} {c.unit}".strip()) <= rc.width(), c.title


def worst_case_fit(res, net, width: int) -> None:
    """Angka terpanjang yang wajar setahun: E 1.000 dan 10.000 MWh, SOC 10–100 %, buang/isi 109.500 MWh,
    8.760 jam, pembatasan 876.000 MWh dengan kedua alasan."""
    import dataclasses

    import numpy as np

    from nusagrid.engine import present_study as ps

    soc = res.soc.copy()
    soc[:, 0] = np.linspace(0.1, 1.0, len(soc))
    for e in (1000.0, 10000.0):
        energy = dataclasses.replace(res.energy, bess_mwh={"B1": (109500.0, 121700.0)},
                                     curt_mwh={"PV1": 876000.0, "PV2": 999.95})
        big = dataclasses.replace(res, soc=soc, bess_lim={"B1": (e, 0.1, 1.0)}, bess_short={"B1": 8760},
                                  energy=energy, curt_why={"PV1": ("surplus", "tegangan"), "PV2": ("tegangan",)},
                                  curt_mw=np.full_like(res.curt_mw, 5.0))
        for table in (ps.ts_bess_table(big, net), ps.ts_curt_table(big, net)):
            for row in table.rows:
                w = TableRowW(table.columns, row, pad=table.pad, gap=table.gap)
                w.resize(width, w.H)
                fits(w, row)
                w.deleteLater()
        cells = [c.text for c in ps.ts_bess_table(big, net).rows[0].cells]
        assert "10–100" in cells and "8.760" in cells and fm(e, 0) in cells


def test_tabel_bess_dan_pembatasan(win):
    import numpy as np

    ts = bess_page(win)
    res = win.state.ts_result
    rows = {(r.row.kind, r.row.id): r for r in kids(ts, TableRowW)}
    texts = [w.text() for w in kids(ts, Label)]
    assert "BESS" in texts and "PEMBATASAN" in texts
    b = rows[("gen", "B1")].row
    soc = res.soc[:, 0].astype(float)
    out, into = res.energy.bess_mwh["B1"]
    assert [c.text for c in b.cells] == [
        "B1", "Pangkas", fm(40.0, 1), f"{fm(soc.min() * 100, 0)}–{fm(soc.max() * 100, 0)}",
        fm(out, 1), fm(into, 1), fm(res.bess_short["B1"]),
    ]
    j = res.gen_ids.index("PV1")
    pv = rows[("gen", "PV1")].row
    assert [c.text for c in pv.cells] == [
        "PV1", fm(res.energy.curt_mwh["PV1"], 1), fm(int(np.count_nonzero(res.curt_mw[:, j] > 0))), "surplus",
    ]
    # di bawah tabel Operasi kendali (tidak ada di model ini) dan di atas bus terburuk; muat 380 px
    y = lambda wdg: wdg.mapTo(ts.scroll.body, QPoint(0, 0)).y()  # noqa: E731
    bus_rows = [r for k, r in rows.items() if k[0] == "bus"]
    assert y(ts.chart) < y(rows[("gen", "B1")]) < y(rows[("gen", "PV1")]) < min(y(r) for r in bus_rows)
    assert ts.scroll.horizontalScrollBar().maximum() == 0
    for key in (("gen", "B1"), ("gen", "PV1")):  # angka tidak terpotong pada lebar panel
        fits(rows[key], rows[key].row)
    worst_case_fit(res, win.doc.net, rows[("gen", "B1")].width())

    win.doc.replace_model(__import__("nusagrid.core.sample", fromlist=["x"]).init_model(), "biasa")
    pump()
    ts = ts_page(win)
    texts = [w.text() for w in kids(ts, Label)]
    assert "BESS" not in texts and "PEMBATASAN" not in texts


def test_grafik_soc_bess_terpilih(win):
    from nusagrid.core.model import Gen
    from test_ts_curtail import bess_curt_net

    net = bess_curt_net()  # B2: pangkas tanpa target, diam (TS10) tanpa SOC
    net.gens.append(Gen("B2", "BESS diam", "bess", 5.0, 2000, None, "b", bs_mode="pangkas"))
    ts = bess_page(win, net)
    st, res = win.state, win.state.ts_result
    win.doc.select("gen", "B1")
    pump()
    st.set_rtab("pf")
    pump()
    assert st.ts_chart_key() == "soc:B1" and ts.chart.key == "soc:B1"
    assert ts.chart.limits() == [0.1, 0.9]  # batas efektif (kosong = BESS_DEFAULTS)
    pts = ts.chart.series_points()
    assert len(pts) == res.hours and all(0.0 <= y <= 1.0 for _x, y in pts)
    assert [y for _x, y in pts] == pytest.approx(res.soc[:, 0].astype(float).tolist())
    assert ts.chart.series_count() == 1
    assert "SOC" in ts.chart_title.text() and "B1" in ts.chart_title.text()
    _x, y_labels = ts.chart.axis_labels()
    assert y_labels[0] == fm(0.0, 2) and y_labels[-1] == fm(1.0, 2)
    assert not ts.heatmap.isVisibleTo(ts) and ts.chart.legend_labels() == []
    assert "B2" in res.bess_ids and "B2" not in res.bess_lim
    win.doc.select("gen", "B2")
    pump()
    assert st.ts_chart_key().startswith("bus:")


def test_grafik_pembatasan_pltS(win):
    ts = bess_page(win)
    st, res = win.state, win.state.ts_result
    win.doc.select("gen", "PV1")
    pump()
    st.set_rtab("pf")
    pump()
    j = res.gen_ids.index("PV1")
    assert st.ts_chart_key() == "gen:PV1" and ts.chart.series_count() == 2
    assert [y for _x, y in ts.chart.series_points()] == pytest.approx(res.gen_p[:, j].tolist())
    assert [y for _x, y in ts.chart.series_points(1)] == pytest.approx(res.curt_mw[:, j].astype(float).tolist())
    assert ts.chart.limits() == [] and "PV1" in ts.chart_title.text() and "dibatasi" in ts.chart_title.text()
    assert ts.chart.legend_labels() == ["P", "P dibatasi"]
    win.doc.select("gen", "G1")  # PLTU: bukan BESS atau PLTS/PLTB, kembali ke bus terburuk
    pump()
    assert st.ts_chart_key().startswith("bus:")


def test_tooltip_jam_bess(win):
    from nusagrid.engine.present_study import TsHourOverlay

    bess_page(win)
    st, res = win.state, win.state.ts_result
    st.set_ts_hour(19)
    pump()
    ov = st.canvas_view()
    assert isinstance(ov, TsHourOverlay)
    soc = float(res.soc[19, 0])
    assert f"SOC {fm(soc * 100, 0)} %" in ov.bus("b").tip


def test_chip_batasi_membuat_usang(win):
    ts = ts_page(win)
    st = win.state
    assert st.ts_curtail is True and ts.curtail.isChecked() and st.ts_result.meta["options"]["curtail"] is True
    click(ts.curtail)
    assert st.ts_curtail is False and not ts.curtail.isChecked() and st.ts_status() == "stale"
    click(ts.run)
    wait_ts(win, 30.0)
    assert st.ts_result.meta["options"]["curtail"] is False and st.ts_status() == "fresh"
    click(ts.curtail)
    assert st.ts_curtail is True and st.ts_status() == "stale"
    x = ts.curtail.mapTo(ts, QPoint(0, 0)).x()
    assert x >= 0 and x + ts.curtail.width() <= ts.width()


def test_peta_panas_dari_hasil(win):
    ts = ts_page(win)
    st = win.state
    put_year(win, year_result(st.ts_result))
    assert ts.heatmap.isVisibleTo(ts)
    st.set_ts_period("day")  # pilihan periode berganti: hasil setahun (usang) tetap berpeta panas
    pump()
    assert st.ts_status() == "stale" and ts.heatmap.isVisibleTo(ts) and ts.heat_note.isVisibleTo(ts)


def test_judul_grafik_cabang_code(win):
    from test_ts_curtail import bess_curt_net

    net = bess_curt_net()
    net.lines[0].id = "l1"
    ts = bess_page(win, net)
    win.doc.select("line", "l1")
    pump()
    win.state.set_rtab("pf")
    pump()
    assert win.state.ts_chart_key() == "line:l1"
    assert ts.chart_title.text() == "Pembebanan L1 (%)"

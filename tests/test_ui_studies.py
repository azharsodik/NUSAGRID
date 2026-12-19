"""Tab Analisis: hubung singkat dan aliran daya tak seimbang, diuji tanpa layar.

Klik dan tombol nyata dikirim ke widget; yang dibaca adalah halaman yang tampil, kartu, baris tabel, label hasil
pada kanvas, dan keadaan antarmuka.
"""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from conftest import pump
from nusagrid.engine.shortcircuit import available
from nusagrid.ui.canvas import ChipItem
from nusagrid.ui.file_actions import STUDY_EXPORT_ROW
from nusagrid.ui.main_window import RIGHT_W
from nusagrid.ui.right_panel import Banner, PowerFlowPage, Readout, ShortCircuitPage, TableRowW, UnbalancedPage
from nusagrid.ui.theme import theme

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


def test_tanpa_pandapower_tombol_mati_dan_halaman_menjelaskan(win, monkeypatch):
    import nusagrid.engine.shortcircuit as sc_mod

    monkeypatch.setattr(sc_mod, "available", lambda: False)
    page = open_study(win, "sc")
    win.right.refresh()
    pump()
    assert not page.run.isEnabled()
    assert any("pandapower" in b.text for b in kids(page, Banner))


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

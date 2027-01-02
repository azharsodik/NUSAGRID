"""Halaman VVO: lebar panel, kotak centang tuas bawaan, tombol "Terapkan VVO" (nonaktif untuk periode, usang, dan
VVO01), chip studi "vvo", overlay kanvas, grafik rugi periode, dan ekspor. Hasil VVO dihitung mesin di proses uji lalu
disuntik ke state (proses `spawn` sudah diuji test_ui_vvo_state.py)."""
import dataclasses

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtTest import QTest

from conftest import pump
from nusagrid.core.validate import Issue
from nusagrid.engine.present_study import STUDIES, VvoOverlay
from nusagrid.engine.vvo import run_vvo
from nusagrid.ui.file_actions import STUDY_EXPORT_ROW, export_rows
from nusagrid.ui.main_window import RIGHT_W
from nusagrid.ui.right_panel import TableRowW
from nusagrid.ui.vvo_page import VvoPage
from vvo_ref import contoh_vvo


@pytest.fixture
def win(win):
    yield win
    win.state.shutdown_vvo()


def click(w) -> None:
    QTest.mouseClick(w, Qt.MouseButton.LeftButton)
    pump()


def alive(w, cls) -> list:
    QCoreApplication.sendPostedEvents(None, 52)  # DeferredDelete
    return list(w.findChildren(cls))


def vvo_page(win) -> VvoPage:
    win.doc.replace_model(contoh_vvo(), "Model contoh VVO")
    win.state.set_study("vvo")
    pump()
    page = win.right.stack.currentWidget()
    assert isinstance(page, VvoPage)
    return page


def inject(win, res=None):
    """Pasang hasil VVO (bawaan: dihitung sekarang) ke state seperti sesudah proses selesai."""
    st = win.state
    res = res or run_vvo(win.doc.net, win.doc.year, st.vvo_run_options())
    job = object()
    st._vvo_job = job
    st._on_vvo_signal((job, ("ok", res)))
    pump()
    return res


def no_hscroll(page) -> bool:
    return page.scroll.horizontalScrollBar().maximum() == 0


def test_chip_vvo(win, monkeypatch):
    assert ("vvo", "VVO") in STUDIES
    win.state.set_rtab("pf")
    pump()
    click(win.right.stack.currentWidget().studies.chips["vvo"])
    page = win.right.stack.currentWidget()
    assert win.state.study == "vvo" and isinstance(page, VvoPage)
    assert page.studies.chips["vvo"].isChecked() and page.run.accessibleName() == "Hitung VVO"
    assert win.state.study_status() == "none" and win.state.study_result("vvo") is None
    assert not page.cancel.isVisible() and page.export_row.isHidden()
    called = []
    monkeypatch.setattr(win.state, "run_vvo_study", lambda: called.append(1))
    win.state.run_study()  # F5
    assert called == [1]
    assert not export_rows("none", "vvo", "none")[STUDY_EXPORT_ROW][2]
    assert export_rows("none", "vvo", "fresh")[STUDY_EXPORT_ROW][1].startswith("VVO")


def test_halaman_380(win):
    page = vvo_page(win)
    st = win.state
    assert page.width() <= RIGHT_W and no_hscroll(page)
    st.set_vvo_option(cond="level")
    res = inject(win)
    assert res.scope == "hour" and res.status in ("ok", "check")
    assert page.width() <= RIGHT_W and no_hscroll(page)
    assert {w.property("table") for w in alive(page.results, TableRowW)} == {"tuas", "tegangan"}
    assert isinstance(st.canvas_view(), VvoOverlay)
    assert not page.export_row.isHidden() and page.export_xlsx.isEnabled()
    assert page.chart_box.isHidden()
    click(page.scope_chips["period"])
    assert st.vvo_options.scope == "period" and not page.period_box.isHidden() and page.hour_box.isHidden()
    click(page.period_chips["week"])
    assert st.vvo_options.hours == 168
    click(page.period_chips["day"])
    pres = inject(win)
    assert pres.scope == "period"
    assert page.width() <= RIGHT_W and no_hscroll(page)
    assert {w.property("table") for w in alive(page, TableRowW)} == {"ringkasan_periode", "operasi"}
    assert not page.chart_box.isHidden() and page.chart.series_count() == 2
    assert page.chart.legend_labels() == ["Tanpa VVO", "Dengan VVO"]
    assert st.canvas_view() is None  # periode: tanpa overlay


def test_centang_bawaan(win):
    page = vvo_page(win)
    st = win.state
    assert set(page.levers) == {"taps", "caps", "gen_v", "grid_v", "inv_q"}
    assert {k for k, c in page.levers.items() if c.isChecked()} == {"taps", "caps", "gen_v", "inv_q"}
    assert page.levers["grid_v"].text() == "Tegangan jaringan luar"
    page.levers["grid_v"].click()
    pump()
    assert st.vvo_options.grid_v is True
    page.levers["taps"].click()
    pump()
    assert st.vvo_options.taps is False and not page.levers["taps"].isChecked()
    page.pf_input.setText("0,95")
    page.commit_inputs()
    assert st.vvo_options.pf_min == 0.95
    page.pf_input.setText("1,5")
    page.commit_inputs()
    assert st.vvo_options.pf_min == 0.95 and "faktor daya" in win.doc.message.lower()
    page.inputs["v_min"].setText("0,94")
    page.commit_inputs()
    assert st.vvo_options.v_min == 0.94
    click(page.chips["flat"])
    assert st.vvo_options.objective == "flat"


def test_terapkan_nonaktif_periode_dan_usang(win, monkeypatch):
    page = vvo_page(win)
    st = win.state
    tip = page.apply.toolTip()
    for word in ("tap", "kapasitor", "tegangan setelan", "faktor daya", "PLTS/PLTB"):
        assert word in tip
    assert "P jam itu" in tip and "Level tetap" in tip
    assert page.apply.isHidden() or not page.apply.isEnabled()
    st.set_vvo_option(cond="level")
    res = inject(win)
    assert page.apply.isEnabled() and st.vvo_can_apply()
    st.set_vvo_option(objective="flat")  # usang
    pump()
    assert not page.apply.isEnabled()
    st.set_vvo_option(objective="loss")
    pump()
    assert page.apply.isEnabled()
    # VVO01: tanpa tuas
    inject(win, dataclasses.replace(res, issues=[Issue("info", "VVO01", "Tidak ada tuas", "", "bus", "")]))
    assert not page.apply.isEnabled()
    # periode
    st.set_vvo_option(scope="period")
    inject(win)
    assert not page.apply.isEnabled()
    st.set_vvo_option(scope="hour")
    inject(win, res)
    assert page.apply.isEnabled()
    # tanpa perubahan vs ditolak
    monkeypatch.setattr(win.doc, "apply_vvo", lambda r: False)
    click(page.apply)
    assert "sudah sama" in win.doc.message
    monkeypatch.setattr(win.doc, "apply_vvo", lambda r: True)
    click(page.apply)
    assert "diterapkan" in win.doc.message
    monkeypatch.setattr(st, "vvo_can_apply", lambda: False)
    page._apply()
    assert "tidak dapat diterapkan" in win.doc.message


def test_terapkan_sungguhan_dan_undo(win):
    page = vvo_page(win)
    st = win.state
    st.set_vvo_option(cond="level")
    inject(win)
    n = len(win.doc.past)
    click(page.apply)
    assert len(win.doc.past) == n + 1 and "diterapkan" in win.doc.message
    assert st.vvo_status() == "stale" and not page.apply.isEnabled()

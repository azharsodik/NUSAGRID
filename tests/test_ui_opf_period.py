"""Halaman OPF periode (tahap 3), Task 6: kondisi "Periode" dengan pemilih periode, pilihan pembanding, perkiraan
waktu, ringkasan, tiga grafik, tabel Jam/Pembangkit/BESS, Terapkan tersembunyi, usang, overlay, dan ekspor."""
import os
import time

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtTest import QTest
from openpyxl import load_workbook

from conftest import pump
from nusagrid.engine import pp_net
from nusagrid.engine.opf import OpfOptions
from nusagrid.engine.opf_period import OpfPeriodResult, run_opf_period
from nusagrid.engine.present_study import OpfOverlay, duration_text
from nusagrid.fmt import fm
from nusagrid.ui.file_actions import safe_name
from nusagrid.ui.main_window import RIGHT_W
from nusagrid.ui.opf_page import PERIOD_APPLY_NOTE, OpfPage
from nusagrid.ui.right_panel import Banner, TableRowW
from opf_period_ref import contoh_bess

pytestmark = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")


@pytest.fixture
def win(win):
    yield win
    win.state.shutdown_opf()


def click(w) -> None:
    QTest.mouseClick(w, Qt.MouseButton.LeftButton)
    pump()


def alive(w, cls) -> list:
    QCoreApplication.sendPostedEvents(None, 52)  # DeferredDelete
    return list(w.findChildren(cls))


def tables(page) -> set:
    return {w.property("table") for w in alive(page, TableRowW)}


def rows(page, name: str) -> list:
    return [w.row for w in alive(page, TableRowW) if w.property("table") == name]


def no_hscroll(page) -> bool:
    return page.scroll.horizontalScrollBar().maximum() == 0


def opf_page(win, net=None) -> OpfPage:
    if net is None:
        net, _year = contoh_bess()
    win.doc.replace_model(net, "Model contoh OPF BESS")
    win.state.set_study("opf")
    pump()
    page = win.right.stack.currentWidget()
    assert isinstance(page, OpfPage)
    return page


def inject(win, res=None):
    st = win.state
    res = res or run_opf_period(win.doc.net, win.doc.year, st.opf_run_options())
    st._on_opf_done("ok", res)
    pump()
    return res


def wait_opf(win, limit: float = 120.0) -> None:
    start = time.perf_counter()
    while win.state.opf_running:
        QCoreApplication.processEvents()
        assert time.perf_counter() - start < limit, "hitungan OPF tidak selesai"
        time.sleep(0.002)
    pump()


def visible(w) -> bool:
    return not w.isHidden()


def test_halaman_periode_tampil(win):
    page = opf_page(win)
    st = win.state
    click(page.chips["dc"])
    assert page.period_box.isHidden()
    click(page.cond_chips["period"])
    assert st.opf_options.cond == "period" and visible(page.period_box)
    assert page.hour_box.isHidden() and page.level_box.isHidden()
    click(page.period_chips["day"])
    assert st.opf_options.hours == 24
    click(page.period_chips["week"])
    assert st.opf_options.hours == 168
    page.hours_input.setText("48")
    page.commit_inputs()
    assert st.opf_options.hours == 48 and not any(c.isChecked() for c in page.period_chips.values())
    # pilihan pembanding dan perkiraan waktu sebelum Hitung
    assert page.compare.isChecked() and page.compare.text() == "Bandingkan tanpa BESS"
    assert page.estimate.text() == f"Perkiraan waktu: sekitar {duration_text(st.opf_period_estimate())}."
    page.compare.click()
    pump()
    assert st.opf_options.compare is False and not page.compare.isChecked()
    page.compare.click()
    pump()
    assert st.opf_options.compare is True

    click(page.run)
    assert st.opf_running and visible(page.bar) and page.note.text().startswith("Menghitung")
    wait_opf(win)
    res = st.opf_result
    assert isinstance(res, OpfPeriodResult) and res.hours == 48 and st.opf_status() == "fresh"
    assert not page.bar.isVisible()
    # grafik
    assert visible(page.chart_box)
    assert page.cost_chart.series_count() == 2 and page.cost_chart.legend_labels() == ["Dengan BESS", "Tanpa BESS"]
    assert page.lmp_chart.series_count() == 3
    assert page.soc_chart.points() > 0 and page.soc_pick.count() == len(res.bess_ids)
    page.soc_pick.setCurrentIndex(1)
    page.soc_pick.activated.emit(1)
    pump()
    assert page.soc_chart.key == f"opf:soc:{res.bess_ids[1]}"
    # ringkasan dan tabel
    assert {"ringkasan", "jam", "pembangkit", "bess"} <= tables(page)
    summ = {r.cells[0].text: r.cells[1].text for r in rows(page, "ringkasan")}
    assert summ["Nilai BESS"] == f"{fm(res.value, 0)} {res.currency}"
    assert len(rows(page, "jam")) == min(res.hours, page.TABLE_CAP)
    assert len(rows(page, "pembangkit")) == len(res.gens) and len(rows(page, "bess")) == len(res.bess)
    # Terapkan tersembunyi dengan keterangan; ekspor tampil
    assert page.apply.isHidden() and visible(page.apply_box)
    assert page.apply_note.text() == PERIOD_APPLY_NOTE == "Hasil periode tidak dapat diterapkan ke model."
    assert visible(page.export_row) and page.export_xlsx.isEnabled()
    # overlay LMP rata-rata (<= 168 jam)
    assert isinstance(st.canvas_view(), OpfOverlay) and st.canvas_view().result is res
    assert not any(isinstance(b, Banner) for b in alive(page.results, Banner))


def test_periode_usang_dan_tanpa_pembanding(win):
    page = opf_page(win)
    st = win.state
    st.set_opf_option(mode="dc", cond="period", start=0, hours=48, compare=False)
    pump()
    res = inject(win)
    assert res.value is None
    summ = {r.cells[0].text: r.cells[1].text for r in rows(page, "ringkasan")}
    assert summ["Nilai BESS"] == "Tidak dihitung (pembanding tanpa BESS dimatikan)"
    assert page.cost_chart.series_count() == 1 and page.cost_chart.legend_labels() == []
    assert not [b for b in alive(page.results, Banner)]
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", "310", False)
    pump()
    assert st.opf_result_state() == "stale"
    banners = alive(page.results, Banner)
    assert [b.text for b in banners] == ["Model, varian, atau pilihan studi berubah sejak hasil ini dihitung. Hitung "
                                         "ulang untuk memperbarui."]
    assert page.apply.isHidden() and page.apply_note.text() == PERIOD_APPLY_NOTE
    assert st.canvas_view() is None and not page.export_xlsx.isEnabled()


def test_periode_panjang_tanpa_overlay(win):
    opf_page(win)
    st = win.state
    st.set_opf_option(mode="dc", cond="period", start=0, hours=200)
    res = inject(win)
    assert res.bus_lmp is None and st.opf_status() == "fresh"
    assert st.canvas_view() is None


def test_berjalan_menampilkan_sisa_waktu(win):
    page = opf_page(win)
    st = win.state
    st.set_opf_option(mode="dc", cond="period", start=0, hours=48)
    st.opf_running = True  # keadaan berjalan buatan: tanpa proses
    st._opf_progress = (2, 6)
    now = time.monotonic()
    st._opf_clock = (now - 20.0, now)
    st.opf_progressed.emit(2, 6)
    pump()
    text = page.note.text()
    assert text.startswith("Jendela 2 dari 6") and "sisa sekitar" in text, text
    st.opf_running, st._opf_progress = False, None


def test_ekspor_dari_halaman(win, tmp_path):
    opf_page(win)
    st = win.state
    st.set_opf_option(mode="dc", cond="period", start=0, hours=24)
    res = inject(win)
    fa = win.files
    path = str(tmp_path / "p.xlsx")
    assert fa.export_study_xlsx_to("opf", path)
    assert load_workbook(path).sheetnames == ["Ringkasan", "Jam", "Pembangkit", "BESS", "Asumsi"]
    folder = str(tmp_path / "csv")
    assert fa.export_opf_csv_to(folder)
    names = sorted(os.listdir(folder))
    base = safe_name(win.doc.title)
    assert names == sorted(f"{base}-opf-periode_hasil-{res.year}_{k}.csv"
                           for k in ("Jam", "Pembangkit", "BESS"))


def test_halaman_satu_jam_tetap(win):
    from opf_ref import contoh_opf

    page = opf_page(win, contoh_opf())
    st = win.state
    st.set_opf_option(mode="dc", cond="profile")
    pump()
    assert page.period_box.isHidden() and visible(page.hour_box)
    from nusagrid.engine.opf import run_opf

    res = run_opf(win.doc.net, win.doc.year, st.opf_run_options())
    st._on_opf_done("ok", res)
    pump()
    assert tables(page) >= {"gen", "bus"} and not tables(page) & {"jam", "ringkasan", "bess"}
    assert page.chart_box.isHidden()
    assert visible(page.apply) and page.apply.isEnabled() and page.apply_note.isHidden()
    assert isinstance(st.canvas_view(), OpfOverlay)


def test_lebar_380(win):
    page = opf_page(win)
    st = win.state
    assert page.width() <= RIGHT_W and no_hscroll(page)
    st.set_opf_option(mode="dc", cond="period", start=0, hours=48)
    pump()
    assert page.width() <= RIGHT_W and no_hscroll(page)
    inject(win)
    assert page.width() <= RIGHT_W and no_hscroll(page)
    t = time.perf_counter()
    page.refresh()
    took = time.perf_counter() - t
    assert took < 0.2, f"refresh {took:.3f} s"
    st.set_opf_option(hours=8760)
    res = inject(win, run_opf_period(win.doc.net, win.doc.year,
                                     OpfOptions(mode="dc", cond="period", start=0, hours=8760, compare=False)))
    assert res.hours == 8760
    t = time.perf_counter()
    page.refresh()
    took = time.perf_counter() - t
    assert took < 0.2, f"refresh 8.760 jam {took:.3f} s"
    assert page.width() <= RIGHT_W and no_hscroll(page)


def test_halaman_hasil_gagal(win, tmp_path):
    from nusagrid.engine.opf_period import OpfPeriodResult
    from nusagrid.engine.postprocess import model_hash
    from nusagrid.ui.right_panel import Readout

    page = opf_page(win)
    st = win.state
    st.set_opf_option(mode="dc", cond="period", start=0, hours=48)
    o = st.opf_run_options()
    res = OpfPeriodResult("failed", "dc", win.doc.year, 0, 48, "x", model_hash=model_hash(win.doc.net),
                          options=__import__("dataclasses").asdict(o))
    inject(win, res)
    assert st.opf_status() == "fresh"
    assert page.chart_box.isHidden() and not tables(page) & {"jam", "pembangkit", "bess"}
    assert any(r.value == "Gagal dipecahkan" for r in alive(page.results, Readout))
    assert [b.tone for b in alive(page.results, Banner)] == ["alarm"]
    assert page.apply.isHidden() and not page.apply_note.isHidden()
    assert page.export_xlsx.isEnabled()
    assert win.files.export_study_xlsx_to("opf", str(tmp_path / "g.xlsx"))
    assert win.files.export_opf_csv_to(str(tmp_path / "csv"))


def test_perkiraan_diperbarui(win):
    page = opf_page(win)
    st = win.state
    st.set_opf_option(mode="dc", cond="period", start=0, hours=8760)
    pump()
    full = page.estimate.text()
    assert full == f"Perkiraan waktu: sekitar {duration_text(st.opf_period_estimate())}."
    page.compare.click()
    pump()
    half = page.estimate.text()
    assert half != full and half == f"Perkiraan waktu: sekitar {duration_text(st.opf_period_estimate())}."
    click(page.period_chips["week"])
    assert page.estimate.text() not in (full, half)
    st.set_opf_option(mode="ac", hours=745)
    pump()
    from nusagrid.engine.opf_period import AC_MAX_TEXT

    assert page.estimate.text() == AC_MAX_TEXT
    st.set_opf_option(hours=168, start=24)
    pump()
    assert page.estimate.text() == f"Perkiraan waktu: sekitar {duration_text(st.opf_period_estimate())}."


def test_satu_jam_tanpa_kemajuan(win):
    from opf_ref import contoh_opf

    page = opf_page(win, contoh_opf())
    st = win.state
    st.set_opf_option(mode="dc", cond="profile")
    pump()
    click(page.run)
    assert st.opf_running and st.opf_progress() is None
    assert page.bar.isHidden() and page.note.text() == "Menghitung…" and page.estimate.text() == ""
    wait_opf(win)
    assert page.bar.isHidden() and st.opf_status() == "fresh"

"""Halaman OPF, overlay LMP, dan tombol "Terapkan dispatch ke model". Hasil OPF dihitung mesin di proses uji lalu
disuntik ke state (proses `spawn` sudah diuji test_ui_opf_state.py)."""
import dataclasses

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from openpyxl import load_workbook
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from conftest import pump
from nusagrid.engine.export_study import export_opf_csv, export_opf_workbook, opf_summary, opf_tables
from nusagrid.engine.opf import OpfBinding, run_opf
from nusagrid.engine.present_study import STUDIES, OpfOverlay, opf_gen_table, opf_lmp_table
from nusagrid.fmt import fm
from nusagrid.ui.file_actions import STUDY_EXPORT_ROW, export_rows
from nusagrid.ui.opf_page import OpfPage
from nusagrid.ui.right_panel import IssueRow, Readout, TableRowW
from opf_ref import contoh_opf


@pytest.fixture
def win(win):
    yield win
    win.state.shutdown_opf()


def click(w) -> None:
    QTest.mouseClick(w, Qt.MouseButton.LeftButton)
    pump()


def alive(w, cls) -> list:
    """Anak bertipe `cls` yang masih dipakai (widget lama yang menunggu dihapus dilewati)."""
    QCoreApplication.sendPostedEvents(None, 52)  # DeferredDelete
    return [x for x in w.findChildren(cls)]


def opf_page(win, net=None) -> OpfPage:
    win.doc.replace_model(net or contoh_opf(), "Model contoh OPF")
    win.state.set_study("opf")
    pump()
    page = win.right.stack.currentWidget()
    assert isinstance(page, OpfPage)
    return page


def inject(win, res=None):
    """Pasang hasil OPF (bawaan: dihitung sekarang) ke state seperti sesudah proses selesai."""
    st = win.state
    res = res or run_opf(win.doc.net, win.doc.year, st.opf_run_options())
    st._on_opf_done("ok", res)
    pump()
    return res


def rows(page, kind_of_table: str) -> list:
    return [w.row for w in alive(page.results, TableRowW) if w.property("table") == kind_of_table]


def test_halaman_opf_tampil(win):
    assert ("opf", "OPF") in STUDIES
    win.state.set_rtab("pf")
    pump()
    click(win.right.stack.currentWidget().studies.chips["opf"])
    page = win.right.stack.currentWidget()
    assert win.state.study == "opf" and isinstance(page, OpfPage)
    assert page.studies.chips["opf"].isChecked() and page.run.accessibleName() == "Hitung OPF"
    assert win.state.canvas_view() is None and page.export_row.isHidden() and not page.cancel.isVisible()


def test_pilihan_mode_kondisi_dan_batas(win):
    page = opf_page(win)
    st = win.state
    click(page.chips["dc"])
    assert st.opf_options.mode == "dc"
    click(page.cond_chips["level"])
    assert st.opf_options.cond == "level" and page.hour_box.isHidden()
    click(page.cond_chips["profile"])
    assert st.opf_options.hour is None and page.peak.isChecked()
    page.month_pick.setCurrentIndex(2)
    page.month_pick.activated.emit(2)
    pump()
    assert st.opf_options.hour is not None and not page.peak.isChecked()
    assert page.month_pick.currentData() == 3
    click(page.peak)
    assert st.opf_options.hour is None and page.peak.isChecked()
    page.inputs["v_min"].setText("0,94")
    page.inputs["thermal"].setText("90")
    page.commit_inputs()
    assert st.opf_options.v_min == 0.94 and st.opf_options.thermal == 90.0
    page.inputs["v_max"].setText("0,9")
    page.commit_inputs()
    assert st.opf_options.v_max is None and "lebih kecil" in win.doc.message


def test_hitung_dan_tabel(win):
    page = opf_page(win)
    res = inject(win)
    assert res.status == "optimal", res.issues
    assert {r.id for r in rows(page, "gen")} == {g.id for g in res.gens}
    lmps = [float(r.cells[1].text.replace(".", "").replace(",", ".")) for r in rows(page, "bus")]
    assert len(lmps) == len(res.buses) and lmps == sorted(lmps, reverse=True)
    assert len(rows(page, "binding")) == len(res.bindings)
    cards = {c.label: c for c in alive(page.results, Readout)}
    assert cards["Biaya"].value == fm(res.cost, 0) and cards["Biaya"].unit == f"{win.doc.net.currency}/jam"
    assert cards["Status"].value == "Optimal"
    assert {w.issue.rule for w in alive(page.tail, IssueRow)} == {i.rule for i in res.issues}
    assert not page.export_row.isHidden() and page.export_xlsx.isEnabled()
    assert export_rows("none", "opf", win.state.study_status())[STUDY_EXPORT_ROW][2]


def test_hitung_dari_tombol(win):
    page = opf_page(win)
    QTest.mouseClick(page.run, Qt.MouseButton.LeftButton)
    win._flush_now()
    assert win.state.opf_running and not page.run.isEnabled() and page.cancel.isVisible()
    for _ in range(45000):
        if not win.state.opf_running:
            break
        QTest.qWait(2)
    pump()
    assert win.state.opf_status() == "fresh" and page.run.isEnabled() and not page.cancel.isVisible()
    assert rows(page, "gen")


def test_overlay_lmp(win):
    opf_page(win)
    res = run_opf(win.doc.net, win.doc.year, win.state.opf_run_options())
    for n, b in enumerate(res.buses):
        b.lmp = 40.0 + n
    res.branches[0].loading = 101.0
    inject(win, res)
    ov = win.state.canvas_view()
    assert isinstance(ov, OpfOverlay)
    low, high = res.buses[0], res.buses[-1]
    tag = ov.bus(high.id)
    assert tag.text == f"{fm(high.lmp, 1)} {res.currency}/MWh" and tag.status == "alarm"
    assert ov.bus_status(low.id) == "ok" and {s for s, _ in ov.legend()} == {"ok", "ca", "al"}
    br = res.branches[0]
    assert ov.branch(br.kind, br.id).text == "101 %" and ov.branch_status(br.kind, br.id) == "alarm"
    assert ov.site([low.id, high.id]).status == "alarm"
    assert ov.bus("tidak-ada") is None and ov.branch("line", "tidak-ada") is None


def test_overlay_lmp_seragam_dan_seri(win):
    opf_page(win)
    res = run_opf(win.doc.net, win.doc.year, win.state.opf_run_options())
    for b in res.buses:
        b.lmp = 40.0
    ov = OpfOverlay(res, win.doc.net)
    assert {ov.bus_status(b.id) for b in res.buses} == {"ok"} and len(ov.legend()) == 1
    for b in res.buses:  # dua nilai yang membulat ke batas yang sama: dua kelas, tertinggi tetap alarm
        b.lmp = 39.9
    res.buses[-1].lmp = 39.99
    ov = OpfOverlay(res, win.doc.net)
    assert ov.bus_status(res.buses[-1].id) == "alarm"


def test_overlay_kanvas_dan_usang(win):
    opf_page(win)
    inject(win)
    assert win.diagram.view.scene() is not None and isinstance(win.state.canvas_view(), OpfOverlay)
    win.state.set_opf_option(mode="dc")
    pump()
    assert win.state.canvas_view() is None and win.diagram.rbar.isVisible()


def test_tombol_terapkan(win, monkeypatch):
    page = opf_page(win)
    assert not page.apply.isEnabled()
    res = inject(win)
    assert page.apply.isEnabled()
    inject(win, dataclasses.replace(res, status="check"))
    assert not page.apply.isEnabled()
    inject(win, res)
    win.state.set_opf_option(mode="dc")  # usang
    pump()
    assert not page.apply.isEnabled()
    win.state.set_opf_option(mode="ac")
    pump()
    assert page.apply.isEnabled()
    called = []
    monkeypatch.setattr(win.doc, "apply_dispatch", lambda r: called.append(r) or 2)
    click(page.apply)
    assert called == [res] and "2 pembangkit" in win.doc.message


def test_status_tidak_layak_tampil(win):
    from nusagrid.core.sample import init_model

    page = opf_page(win, init_model())
    res = inject(win)
    assert res.status == "infeasible"
    hint = next(i.det for i in res.issues if i.rule == "OPF01")
    cards = alive(page.results, Readout)
    assert [c.label for c in cards] == ["Status"] and cards[0].value == "Tidak layak" and cards[0].hint == hint
    assert not alive(page.results, TableRowW) and not page.apply.isEnabled()
    assert win.state.canvas_view() is None


def test_kendala_mengikat_memilih_elemen(win):
    page = opf_page(win)
    res = run_opf(win.doc.net, win.doc.year, win.state.opf_run_options())
    line = next(b for b in res.branches if b.kind == "line")
    res.bindings = [OpfBinding("line", line.id, "thermal", 3.5)]
    inject(win, res)
    row = next(w for w in alive(page.results, TableRowW) if w.property("table") == "binding")
    row.click()
    assert win.doc.selection == ("line", line.id)


def test_mata_uang_bukan_usd(win, tmp_path):
    """Mata uang model tampil di tabel halaman, overlay, ringkasan, dan kepala kolom ekspor Excel/CSV."""
    net = contoh_opf()
    net.currency = "IDR"
    page = opf_page(win, net)
    res = inject(win)
    assert res.status == "optimal" and res.currency == "IDR"
    units = {c.title: c.unit for t in (opf_gen_table(res, win.doc.net), opf_lmp_table(res, win.doc.net))
             for c in t.columns}
    assert units["Marjinal"] == units["LMP"] == "IDR/MWh"
    labels = [x.text().upper() for x in alive(page, QLabel)]
    assert any("LMP (IDR/MWH)" in s for s in labels) and not any("USD" in s for s in labels)
    assert win.state.canvas_view().bus(res.buses[0].id).text.endswith("IDR/MWh")

    heads = [c.header for t in opf_tables(res, win.doc.net) for c in t.cols]
    assert {"Biaya (IDR/jam)", "Biaya marginal (IDR/MWh)", "LMP (IDR/MWh)"} <= set(heads)
    assert "IDR/jam" in dict(r[:2] for r in opf_summary(res))["Biaya per jam"]
    path = str(tmp_path / "opf.xlsx")
    export_opf_workbook(res, win.doc.net, path)
    wb = load_workbook(path)
    head = [c.value for name in ("Pembangkit", "Bus") for c in wb[name][1]]
    assert {"Biaya marginal (IDR/MWh)", "LMP (IDR/MWh)"} <= set(head)
    files = export_opf_csv(res, win.doc.net, str(tmp_path / "csv"), "uji")
    text = "".join(open(f, encoding="utf-8-sig").readline() for f in files)
    assert "Biaya marginal (IDR/MWh)" in text and "LMP (IDR/MWh)" in text and "USD" not in text


def test_legenda_tidak_melebihi_lmp_tertinggi(win):
    opf_page(win)
    res = run_opf(win.doc.net, win.doc.year, win.state.opf_run_options())
    for b in res.buses:
        b.lmp = 100.0
    res.buses[-1].lmp = res.buses[-2].lmp = res.buses[-3].lmp = 129.7
    for b in res.buses[: len(res.buses) // 2]:
        b.lmp = 129.7
    ov = OpfOverlay(res, win.doc.net)
    assert ov.bins[1] > 129.7  # pembulatan 2 angka bermakna melampaui maksimum
    texts = [t for _s, t in ov.legend()]
    assert texts[-1] == "≥ 129,7" and not any("130" in t for t in texts)

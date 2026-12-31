"""Tab Analisis: halaman Kapasitas tampung dan pekerja latarnya, diuji tanpa layar pada model contoh.

Klik dan tombol nyata dikirim ke widget; yang dibaca adalah halaman yang tampil, baris tabel, temuan, catatan kaki, dan
keadaan antarmuka. Hitungan berjalan di QThread seperti di aplikasi.
"""
import threading
import time

from PySide6.QtCore import QCoreApplication, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QScrollBar, QWidget

from conftest import pump
from nusagrid.engine.hosting import HostingOptions, hc_is_current
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.present_study import STUDIES, STUDY_NAME
from nusagrid.ui.file_actions import STUDY_EXPORT_ROW, export_rows
from nusagrid.ui.hc_page import HostingPage
from nusagrid.ui.main_window import RIGHT_W
from nusagrid.ui.right_panel import Banner, IssueRow, Readout, TableRowW

LEFT = Qt.MouseButton.LeftButton


def click(widget):
    QTest.mouseClick(widget, LEFT)
    pump()


def kids(page, cls):
    return page.scroll.body.findChildren(cls)


def wait_hc(win, limit: float = 30.0) -> float:
    """Putar peristiwa sampai hitungan kapasitas tampung selesai; kembalikan selang terbesar antar putaran (detik)."""
    worst, start = 0.0, time.perf_counter()
    last = start
    while win.state.hc_running:
        QCoreApplication.processEvents()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        assert now - start < limit, "hitungan kapasitas tampung tidak selesai"
        time.sleep(0.002)
    pump()
    return worst


def hc_page(win) -> HostingPage:
    win.state.set_study("hc")
    pump()
    page = win.right.stack.currentWidget()
    assert isinstance(page, HostingPage)
    return page


def pick_buses(win, page, ids):
    """Pilih bus satu per satu (seperti klik di kanvas) dan tambahkan ke daftar bus terpilih halaman."""
    click(page.bus_chips["picked"])
    for b in ids:
        win.doc.select("bus", b)
        pump()
        click(page.add_bus)
    assert win.state.hc_options.buses == tuple(ids)


# ---------------------------------------------------------------- pemilih studi
def test_studies_hc():
    assert STUDY_NAME["hc"] == "Kapasitas tampung"
    assert STUDIES[-1] == ("hc", "Kapasitas tampung")


def test_hc_tercatat_di_pemilih_studi(win):
    win.state.set_rtab("pf")
    pump()
    page = win.right.stack.currentWidget()
    click(page.studies.chips["hc"])
    hc = win.right.stack.currentWidget()
    assert win.state.study == "hc" and isinstance(hc, HostingPage)
    assert hc.studies.chips["hc"].isChecked() and hc.run.accessibleName() == "Hitung kapasitas tampung"
    assert win.state.hc_status() == "none" and win.state.canvas_view() is None
    assert isinstance(win.state.hc_options, HostingOptions)


# ---------------------------------------------------------------- hitung
def test_hc_jalan_dan_hasil(win):
    page = hc_page(win)
    before = model_hash(win.doc.net)
    QTest.mouseClick(page.run, LEFT)  # tanpa pump: hitungan bisa selesai di dalam putaran peristiwa
    win._flush_now()
    st = win.state
    assert st.hc_running and not page.run.isEnabled() and page.cancel.isVisible() and page.bar.isVisible()
    wait_hc(win)
    res = st.hc_result
    assert res is not None and st.hc_status() == "fresh" and st.study_status("hc") == "fresh"
    assert hc_is_current(res, win.doc.net, win.doc.year, st.hc_run_options())
    assert model_hash(win.doc.net) == before and not win.doc.dirty  # studi tidak mengubah model
    assert page.run.isEnabled() and not page.cancel.isVisible() and not page.bar.isVisible()
    assert win.doc.message.startswith("Kapasitas tampung")

    rows = kids(page, TableRowW)
    assert {r.row.id for r in rows} == {b.id for b in res.buses}
    computed = [r for r in rows if r.row.cells[1].text not in ("", "–")]
    mw = [next(b.pv.mw for b in res.buses if b.id == r.row.id) for r in computed]
    assert len(computed) == res.summary["computed"] and mw == sorted(mw)  # terurut MW naik
    assert all("," in r.row.cells[1].text for r in computed)  # koma desimal
    rules = {w.issue.rule for w in kids(page, IssueRow)}
    assert {"HC01", "HC05"} <= rules
    assert not kids(page, Banner)


def test_hc_tidak_memblok(win):
    """Pola test_deret_waktu_tidak_memblok: antarmuka menanggapi <= 200 ms selama hitungan (kedua jenis, semua bus)."""
    page = hc_page(win)
    click(page.chips["both"])
    click(page.run)
    worst = wait_hc(win)
    assert win.state.hc_result is not None and win.state.hc_result.summary["computed"] == 7
    assert worst <= 0.2, f"selang terbesar {worst * 1000:.0f} ms"


def test_hc_usang_setelah_edit(win):
    page = hc_page(win)
    pick_buses(win, page, ["smb"])
    win.state.run_hosting_capacity()
    wait_hc(win)
    assert win.state.hc_status() == "fresh"
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", "310", False)
    pump()
    assert win.state.hc_status() == "stale" and win.state.hc_result is not None
    assert [r.row.id for r in kids(page, TableRowW)] == ["smb"]  # hasil tetap terlihat
    assert kids(page, Banner)
    win.doc.undo()
    pump()
    assert win.state.hc_status() == "fresh"
    click(page.chips["load"])  # pilihan berubah: usang juga
    assert win.state.hc_status() == "stale"


def test_batal_hc_dari_halaman(win, monkeypatch):
    from nusagrid.engine import hosting

    real = hosting.search

    def slow(*a, **k):  # bus lambat: pembatalan harus datang sebelum semua bus selesai
        time.sleep(0.4)
        return real(*a, **k)

    monkeypatch.setattr(hosting, "search", slow)
    page = hc_page(win)
    click(page.chips["both"])
    st = win.state
    st.run_hosting_capacity()
    thread = st._hc_thread
    st.run_hosting_capacity()  # Hitung dua kali: tidak ada utas kedua
    st.run_study()  # F5 juga
    assert st._hc_thread is thread
    t0 = time.perf_counter()
    while st.hc_progress[0] < 1:  # tunggu bus pertama: pembatalan di tengah studi, bukan sebelum mulai
        QCoreApplication.processEvents()
        time.sleep(0.002)
        assert time.perf_counter() - t0 < 30.0
    click(page.cancel)
    assert st.hc_cancelling and not page.cancel.isEnabled() and "Membatalkan" in page.note.text()
    t1 = time.perf_counter()
    worst = wait_hc(win)
    assert time.perf_counter() - t1 < 3.0  # tidak menunggu sisa bus
    assert worst <= 0.2
    assert st.hc_result is None and not st.hc_running and thread.isFinished()
    assert "dibatalkan" in win.doc.message
    assert page.run.isEnabled() and not page.cancel.isVisible() and not page.bar.isVisible()


def test_hc_bus_terpilih(win):
    page = hc_page(win)
    pick_buses(win, page, ["smb", "sgk"])
    click(page.run)
    wait_hc(win)
    res = win.state.hc_result
    assert res.options.buses == ("smb", "sgk") and res.summary["computed"] == 2
    assert sorted(r.row.id for r in kids(page, TableRowW)) == ["sgk", "smb"]
    click(page.clear_buses)
    assert win.state.hc_options.buses == () and win.state.hc_status() == "stale"
    win.state.run_hosting_capacity()  # tanpa bus terpilih: tidak dihitung
    assert not win.state.hc_running and "Pilih bus" in win.doc.message


def test_hc_per_kv(win):
    page = hc_page(win)
    click(page.bus_chips["kv"])
    assert set(page.kv_chips) == {150.0, 275.0}
    click(page.kv_chips[275.0])
    assert win.state.hc_options.kv == 275.0 and win.state.hc_options.buses is None
    win.state.run_hosting_capacity()
    wait_hc(win)
    res = win.state.hc_result
    assert {b.id for b in res.buses} == {b.id for b in win.doc.net.buses if b.kv == 275}
    click(page.bus_chips["all"])
    assert win.state.hc_options.kv is None and win.state.hc_options.buses is None


def test_hc_klik_baris_memilih_bus(win):
    page = hc_page(win)
    pick_buses(win, page, ["smb", "sgk"])
    win.doc.select(None)
    win.state.run_hosting_capacity()
    wait_hc(win)
    row = next(r for r in kids(page, TableRowW) if r.row.id == "sgk")
    assert row.toolTip()
    click(row)
    assert win.doc.selection == ("bus", "sgk")


def test_hc_lanjutan_mengubah_opsi(win):
    page = hc_page(win)
    before = model_hash(win.doc.net)
    assert not page.adv_box.isVisibleTo(page)
    click(page.adv_toggle)
    assert page.adv_box.isVisibleTo(page)
    page.inputs["k_hours"].setText("4")
    page.inputs["v_max"].setText("1,06")
    page.inputs["p_max"].setText("200")
    page.commit_inputs()
    opt = win.state.hc_options
    assert (opt.k_hours, opt.v_max, opt.p_max) == (4, 1.06, 200.0)
    page.inputs["k_hours"].setText("nol")  # ditolak dan dikembalikan
    page.commit_inputs()
    assert win.state.hc_options.k_hours == 4 and page.inputs["k_hours"].text() == "4"
    page.inputs["p_max"].setText("")  # kosong = bawaan
    page.commit_inputs()
    assert win.state.hc_options.p_max is None
    click(page.crit_chips["use_step"])
    assert win.state.hc_options.use_step is False
    click(page.cond_chips["level"])
    assert win.state.hc_options.mode == "level"
    assert model_hash(win.doc.net) == before and not win.doc.dirty  # opsi bukan isi model


def test_hc_level_tetap_dapat_diisi(win):
    page = hc_page(win)
    click(page.adv_toggle)
    assert not page.inputs["level_pv"].isVisibleTo(page)  # kondisi Profil: isian level tidak tampil
    click(page.cond_chips["level"])
    assert page.inputs["level_pv"].isVisibleTo(page) and page.inputs["level_load"].isVisibleTo(page)
    assert (page.inputs["level_pv"].text(), page.inputs["level_load"].text()) == ("0,3", "1")
    page.inputs["level_pv"].setText("0")
    page.inputs["level_load"].setText("0,8")
    page.commit_inputs()
    opt = win.state.hc_options
    assert (opt.level_pv, opt.level_load) == (0.0, 0.8)
    for key, bad, kept in (("level_load", "0", "0,8"), ("level_load", "2,5", "0,8"), ("level_pv", "-0,1", "0")):
        page.inputs[key].setText(bad)
        page.commit_inputs()
        assert win.state.hc_options == opt and page.inputs[key].text() == kept
    pick_buses(win, page, ["smb"])
    win.state.run_hosting_capacity()
    wait_hc(win)
    assert "beban tambahan juga dikali 0,8" in win.state.hc_result.assumptions[0]


def test_hc_batas_tegangan_satu_kosong(win):
    """Batas kosong = bawaan (0,95 / 1,05): batas lain tidak boleh melewatinya."""
    page = hc_page(win)
    for key, bad in (("v_min", "1,06"), ("v_max", "0,94")):
        page.inputs[key].setText(bad)
        page.commit_inputs()
        opt = win.state.hc_options
        assert (opt.v_min, opt.v_max) == (None, None) and page.inputs[key].text() == ""
        assert "lebih kecil" in win.doc.message
    page.inputs["v_min"].setText("1,04")
    page.commit_inputs()
    assert win.state.hc_options.v_min == 1.04


def test_hc_lebar_380(win):
    win.resize(1280, 620)
    page = hc_page(win)
    click(page.adv_toggle)
    pick_buses(win, page, ["smb", "sgk"])
    click(page.chips["both"])
    click(page.run)
    wait_hc(win)
    assert page.sizeHint().width() <= RIGHT_W
    assert win.right.width() == RIGHT_W
    assert page.scroll.body.minimumSizeHint().width() <= page.scroll.viewport().width()
    assert page.scroll.horizontalScrollBar().maximum() == 0
    for w in page.findChildren(QWidget):
        if w.isVisibleTo(page) and not isinstance(w, QScrollBar):
            x = w.mapTo(page, QPoint(0, 0)).x()
            assert x >= 0 and x + w.width() <= page.width(), (type(w).__name__, w.accessibleName(), x, w.width())


# ---------------------------------------------------------------- ekspor dan penutupan
def test_hc_ekspor(win, tmp_path, monkeypatch):
    page = hc_page(win)
    assert not export_rows("none", "hc", "none")[STUDY_EXPORT_ROW][2]
    assert not page.export_xlsx.isVisibleTo(page)
    pick_buses(win, page, ["smb"])
    win.state.run_hosting_capacity()
    wait_hc(win)
    assert export_rows("none", "hc", "fresh")[STUDY_EXPORT_ROW][2]
    files = win.files
    xlsx = tmp_path / "hc.xlsx"
    monkeypatch.setattr(files, "ask_path_save", lambda *_a: str(xlsx))
    monkeypatch.setattr(files, "ask_folder", lambda *_a: str(tmp_path / "csv"))
    click(page.export_xlsx)
    assert xlsx.exists() and "kapasitas tampung" in win.doc.message
    click(page.export_csv)
    assert list((tmp_path / "csv").glob("*.csv"))
    xlsx.unlink()
    files.do_export(STUDY_EXPORT_ROW)  # baris popover Hasil studi lain
    assert xlsx.exists()


def test_hc_tutup_jendela_saat_hitung(win):
    page = hc_page(win)
    click(page.chips["both"])
    win.state.run_hosting_capacity()
    thread, worker = win.state._hc_thread, win.state._hc_worker
    win.doc.dirty = False
    win.close()
    assert worker.cancel.is_set() and thread.isFinished() and not win.state.hc_running


def test_hc_galat_di_utas_latar_dilaporkan(win, monkeypatch):
    from nusagrid.engine import hosting

    def boom(*_a, **_k):
        raise RuntimeError("uji galat")

    monkeypatch.setattr(hosting, "run_hosting_capacity", boom)
    hc_page(win)
    win.state.run_hosting_capacity()
    wait_hc(win)
    assert win.state.hc_result is None and win.doc.message == "Kapasitas tampung gagal dihitung: uji galat"


def test_hc_shutdown_berbatas_waktu(win, monkeypatch, caplog):
    import logging

    from nusagrid.engine import hosting

    release = threading.Event()

    def stuck(*_a, **_k):  # pekerja yang tidak memeriksa pembatalan
        release.wait(30.0)
        raise RuntimeError("dilepas")

    monkeypatch.setattr(hosting, "run_hosting_capacity", stuck)
    st = win.state
    hc_page(win)
    st.run_hosting_capacity()
    thread = st._hc_thread
    t = time.perf_counter()
    with caplog.at_level(logging.WARNING):
        st.shutdown_hosting_capacity()
    assert time.perf_counter() - t <= 6.0 and not st.hc_running and st._hc_thread is None
    assert any("kapasitas tampung" in r.getMessage() for r in caplog.records)
    release.set()
    assert thread.wait(10000)
    pump()


# ---------------------------------------------------------------- warna MW di kanvas (tahap 2)
def legend_texts(page):
    return [(t._tone, t._text) for t in page.legend_tags]


def mw_chips(view) -> list:
    from nusagrid.ui.canvas import ChipItem

    return [it.text for it in view.scene().items() if isinstance(it, ChipItem) and str(it.text).endswith(" MW")]


def test_hc_kanvas_berwarna(win):
    from nusagrid.engine.present_study import HcOverlay

    page = hc_page(win)
    st = win.state
    assert st.view == "skema"
    calls = []
    real = win.diagram.refresh
    win.diagram.refresh = lambda *a, **k: (calls.append(1), real(*a, **k))[1]
    try:
        pick_buses(win, page, ["smb", "sgk"])
        n = len(calls)
        st.run_hosting_capacity()
        wait_hc(win)
        assert len(calls) > n, "hasil baru: kanvas digambar ulang"
        ov = st.canvas_view()
        assert isinstance(ov, HcOverlay) and ov.kind == "pv" and ov.result is st.hc_result
        assert ov.bus("smb") is not None and ov.bus("smb").text.endswith(" MW")
        assert ov.branch("line", win.doc.net.lines[0].id) is None
        assert page.legend_tags and all(t._text.endswith("MW") for t in page.legend_tags)
        assert mw_chips(win.diagram.view), "label MW di skema"
        st.set_view("geo")
        pump()
        assert mw_chips(win.map.view), "label MW di peta"
        st.set_view("skema")
        pump()
        n = len(calls)
        click(page.bus_chips["all"])  # pilihan bus berubah: hasil usang, warna hilang, kanvas digambar ulang
        assert st.hc_status() == "stale" and st.canvas_view() is None and len(calls) > n
        win.doc.select("bus", "stg")
        pump()
        n = len(calls)
        click(page.add_bus)  # mode Semua: hanya daftar terpilih berubah, overlay tetap -> kanvas tidak dibangun ulang
        assert len(calls) == n and st.hc_picked == ("smb", "sgk", "stg")
        click(page.adv_toggle)
        page.inputs["k_hours"].setText("4")
        page.commit_inputs()  # tetap usang: overlay tetap None, kanvas tidak dibangun ulang
        assert len(calls) == n
    finally:
        win.diagram.refresh = real
    page.inputs["k_hours"].setText("6")
    page.commit_inputs()
    click(page.clear_buses)
    pick_buses(win, page, ["smb", "sgk"])
    st.run_hosting_capacity()
    wait_hc(win)
    assert isinstance(st.canvas_view(), HcOverlay)
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", "310", False)  # suntingan model: usang
    pump()
    assert st.canvas_view() is None and not page.legend_tags


def test_hc_pilihan_tampilan(win):
    from nusagrid.engine.present_study import HcOverlay

    page = hc_page(win)
    st = win.state
    click(page.chips["both"])
    pick_buses(win, page, ["smb", "sgk", "stg"])
    st.run_hosting_capacity()
    wait_hc(win)
    assert st.hc_view == "pv" and st.canvas_view().kind == "pv"
    assert set(page.view_chips) == {"pv", "load"} and page.view_chips["pv"].isChecked()
    before = legend_texts(page)
    pv_ov = st.canvas_view()
    seen = []
    st.changed.connect(seen.append)
    click(page.view_chips["load"])
    st.changed.disconnect(seen.append)
    assert st.hc_view == "load" and "study" in seen
    ov = st.canvas_view()
    assert isinstance(ov, HcOverlay) and ov.kind == "load" and ov is not pv_ov
    assert page.view_chips["load"].isChecked() and not page.view_chips["pv"].isChecked()
    assert legend_texts(page) == [(t if t != "ok" else "", x) for t, x in ov.legend()]
    assert legend_texts(page) != before
    try:
        st.set_hc_view("x")
        raise AssertionError("jenis tidak sah diterima")
    except ValueError:
        pass
    # hanya beban yang dihitung: tampilan otomatis beban
    click(page.chips["load"])
    st.set_hc_view("pv")
    st.run_hosting_capacity()
    wait_hc(win)
    assert st.hc_view == "load" and st.canvas_view().kind == "load"
    assert set(page.view_chips) == {"load"}


def test_hc_kriteria_hubung_singkat_ui(win):
    page = hc_page(win)
    st = win.state
    click(page.adv_toggle)
    assert not page.sc_check.isChecked() and st.hc_options.sc is False
    assert page.sc_check.text() == "Hubung singkat (hanya PLTS)"
    assert page.inputs["sc_rise_pct"].text() == "10"
    page.sc_check.click()
    pump()
    assert st.hc_options.sc is True and page.sc_check.isChecked()
    for bad in ("0", "-3", "abc"):
        page.inputs["sc_rise_pct"].setText(bad)
        page.commit_inputs()
        assert st.hc_options.sc_rise_pct == 10.0 and page.inputs["sc_rise_pct"].text() == "10"
    page.inputs["sc_rise_pct"].setText("7,5")
    page.commit_inputs()
    assert st.hc_options.sc_rise_pct == 7.5
    pick_buses(win, page, ["smb"])
    st.run_hosting_capacity()
    wait_hc(win)
    res = st.hc_result
    assert res.options.sc and res.options.sc_rise_pct == 7.5
    assert any("Kriteria hubung singkat" in a for a in res.assumptions)
    page.sc_check.click()
    pump()
    assert st.hc_options.sc is False and st.hc_status() == "stale"


# ---------------------------------------------------------------- tambahkan ke model
def test_tambah_lalu_undo(win):
    from nusagrid.engine.present_study import HcOverlay

    page = hc_page(win)
    st = win.state
    pick_buses(win, page, ["smb"])
    st.run_hosting_capacity()
    wait_hc(win)
    mw = st.hc_result.buses[0].pv.mw
    assert mw > 0 and isinstance(st.canvas_view(), HcOverlay)
    before = model_hash(win.doc.net)
    kind, ident = win.doc.add_hosting("smb", "pv", mw, st.hc_result.options.pf_pv)
    pump()
    assert win.doc.net.get(kind, ident).mw == mw
    assert st.hc_status() == "stale" and st.canvas_view() is None and not mw_chips(win.diagram.view)
    assert not page.add_model.isEnabled()
    assert win.doc.undo()
    pump()
    assert model_hash(win.doc.net) == before and st.hc_status() == "fresh"
    assert isinstance(st.canvas_view(), HcOverlay) and mw_chips(win.diagram.view)


def test_tombol_tambah(win):
    page = hc_page(win)
    st = win.state
    assert not page.add_row.isVisibleTo(page)
    click(page.chips["both"])
    pick_buses(win, page, ["smb", "sgk"])
    st.run_hosting_capacity()
    wait_hc(win)
    win.doc.select(None)
    pump()
    assert page.add_row.isVisibleTo(page) and not page.add_model.isEnabled()
    win.doc.select("bus", "stg")  # bus di luar hasil
    pump()
    assert not page.add_model.isEnabled()
    row = next(r for r in kids(page, TableRowW) if r.row.id == "smb")
    click(row)
    assert win.doc.selection == ("bus", "smb") and page.add_model.isEnabled()
    click(page.view_chips["load"])  # jenis mengikuti "Warna kanvas"
    res = next(b for b in st.hc_result.buses if b.id == "smb")
    assert res.load.mw > 0 and "Beban" in page.add_label.text() and page.add_model.isEnabled()
    n = len(win.doc.net.loads)
    click(page.add_model)
    assert len(win.doc.net.loads) == n + 1 and win.doc.net.loads[-1].mw == res.load.mw
    assert win.doc.selection == ("load", win.doc.net.loads[-1].id) and not page.add_model.isEnabled()
    win.doc.undo()
    win.doc.select("bus", "smb")
    pump()
    assert page.add_model.isEnabled()
    res.load.mw = 0.0  # tanpa kapasitas: tombol mati
    page.refresh()
    assert not page.add_model.isEnabled()
    assert page.width() <= RIGHT_W


# ---------------------------------------------------------------- periksa setahun (mesin distub: 8.760 jam terlalu lama)
def click_year(page, widget):
    """Gulir sampai widget tampak (klik di luar area gulir tidak sampai), lalu klik."""
    pump()
    page.scroll.ensureWidgetVisible(widget)
    pump()
    assert not widget.visibleRegion().isEmpty()
    click(widget)


def stub_year(monkeypatch, slow: float = 0.0, steps: int = 3, **fields):
    """Ganti `check_year` dengan tiruan yang melaporkan kemajuan, menghormati pembatalan, dan mengembalikan YearCheck
    yang sidik dan opsinya cocok dengan argumennya. Mengembalikan daftar argumen panggilan."""
    from dataclasses import asdict

    from nusagrid.engine import hosting_year

    calls = []

    def fake(net, year, bus_id, kind, mw, opt, base=None, progress=None, cancel=None):
        calls.append({"bus": bus_id, "kind": kind, "mw": mw, "base": base, "opt": opt})
        for i in range(steps):
            if cancel():
                return None
            time.sleep(slow)
            progress((i + 1) * 17520 // steps, 17520)
        pv = kind == "pv"
        data = dict(bus=bus_id, kind=kind, mw=mw, year=year, hours=8760, viol_base=7728, viol_with=7740, viol_new=12,
                    by_crit={"v_high": 12, "v_low": 7000, "thermal": 728, "fail": 3}, worst=("line:L1", 640),
                    avail_mwh=1000.0 if pv else None, curt_mwh=12.5 if pv else None, curt_pct=1.25 if pv else None,
                    model_hash=model_hash(net), options=asdict(opt))
        return hosting_year.YearCheck(**{**data, **fields})

    monkeypatch.setattr(hosting_year, "check_year", fake)
    return calls


def year_ready(win, bus: str = "smb"):
    """Halaman dengan hasil studi satu bus, baris bus itu terpilih, dan bagian "Periksa setahun" terbuka."""
    page = hc_page(win)
    pick_buses(win, page, [bus])
    win.state.run_hosting_capacity()
    wait_hc(win)
    win.doc.select("bus", bus)
    pump()
    click_year(page, page.yc_toggle)
    return page


def wait_year(win, limit: float = 30.0) -> float:
    worst, start = 0.0, time.perf_counter()
    last = start
    while win.state.yc_running:
        QCoreApplication.processEvents()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        assert now - start < limit, "periksa setahun tidak selesai"
        time.sleep(0.002)
    pump()
    return worst


def year_texts(page) -> str:
    """Seluruh teks ringkasan periksa setahun yang tampil (label, baris, kartu, dan spanduk), urut."""
    out = []
    for w in page.yc_summary.findChildren(QWidget):
        if isinstance(w, Readout):
            out += [w.label, w.value]
        elif isinstance(w, QLabel):
            out.append(w.text())
        elif getattr(w, "_text", None):
            out.append(w._text)
    return " | ".join(out)


def test_periksa_setahun_jalan(win, monkeypatch):
    calls = stub_year(monkeypatch, slow=0.05)
    page = year_ready(win)
    st = win.state
    mw = st.hc_result.buses[0].pv.mw
    before = model_hash(win.doc.net)
    assert st.year_check_status() == "none" and page.yc_run.isEnabled() and not page.yc_summary.isVisibleTo(page)
    assert "SMB" in page.yc_target.text() and page.yc_input.text() != ""
    QTest.mouseClick(page.yc_run, LEFT)
    win._flush_now()
    assert st.yc_running and st.year_check_status() == "running"
    assert not page.yc_run.isEnabled() and page.yc_cancel.isVisible() and page.yc_bar.isVisible()
    t0 = time.perf_counter()
    while st.yc_progress[0] == 0:
        QCoreApplication.processEvents()
        assert time.perf_counter() - t0 < 10
    assert page.yc_note.text().startswith("Jam ") and "dari 17.520" in page.yc_note.text()
    wait_year(win)
    assert st.year_check_status() == "fresh" and st.year_check.mw == mw  # isian tak diubah: MW hasil persis
    assert calls[0]["bus"] == "smb" and calls[0]["kind"] == "pv" and calls[0]["base"] is None
    assert calls[0]["opt"] == st.hc_run_options()
    assert model_hash(win.doc.net) == before and not win.doc.dirty
    assert page.yc_summary.isVisibleTo(page) and not page.yc_cancel.isVisible() and not page.yc_bar.isVisible()
    text = year_texts(page)
    for part in ("Jam melanggar baru", "12", "7.728", "7.740", "Tidak konvergen", "L1", "640", "12,5 MWh (1,3 %)"):
        assert part in text, (part, text)
    assert not kids(page, Banner)
    assert "12 jam melanggar baru" in win.doc.message
    assert page.scroll.body.minimumSizeHint().width() <= page.scroll.viewport().width()
    assert page.width() <= RIGHT_W


def year_card(page) -> Readout:
    return next(r for r in page.yc_summary.findChildren(Readout) if r.label == "Jam melanggar baru")


def test_periksa_setahun_dibatasi_bukan_baik(win, monkeypatch):
    stub_year(monkeypatch, viol_new=0, curt_mwh=12.5, curt_pct=1.25)
    page = year_ready(win)
    click_year(page, page.yc_run)
    wait_year(win)
    card = year_card(page)
    assert card.value == "0" and card.status == "caution"
    assert "PLTS dibatasi 12,5 MWh (1,3 %) agar tegangan tetap dalam batas" in card.hint
    stub_year(monkeypatch, viol_new=0, curt_mwh=0.0, curt_pct=0.0)
    click_year(page, page.yc_run)
    wait_year(win)
    card = year_card(page)
    assert card.status == "ok" and "dibatasi" not in card.hint


def test_periksa_isian_mw_ikut_hasil_studi_baru(win, monkeypatch):
    from dataclasses import replace

    from nusagrid.ui import hc_page as module

    calls = stub_year(monkeypatch)
    # id() yang terpakai ulang: semua objek ber-id sama
    monkeypatch.setattr(module, "id", lambda _obj: 0, raising=False)
    page = year_ready(win)
    st = win.state
    res = st.hc_result
    row = res.buses[0]
    new_mw = row.pv.mw + 1.25
    st.hc_result = replace(res, buses=[replace(row, pv=replace(row.pv, mw=new_mw))])
    page.refresh()
    click_year(page, page.yc_run)
    wait_year(win)
    assert calls[0]["mw"] == new_mw


def test_periksa_setahun_beban_tanpa_energi(win, monkeypatch):
    stub_year(monkeypatch)
    page = hc_page(win)
    click(page.chips["both"])
    pick_buses(win, page, ["smb"])
    win.state.run_hosting_capacity()
    wait_hc(win)
    win.doc.select("bus", "smb")
    pump()
    click_year(page, page.yc_toggle)
    click(page.view_chips["load"])
    click_year(page, page.yc_run)
    wait_year(win)
    assert win.state.year_check.kind == "load"
    assert "Jam melanggar baru" in year_texts(page) and "dibatasi" not in year_texts(page)


def test_periksa_setahun_memakai_ulang_deret_waktu(win, monkeypatch):
    from types import SimpleNamespace

    calls = stub_year(monkeypatch)
    page = year_ready(win)
    st = win.state
    meta = {"options": {**st.pf_options(), "curtail": True}, "model_hash": model_hash(win.doc.net)}
    full = SimpleNamespace(year=win.doc.year, start=0, hours=8760, meta=meta)
    st.ts_result = full
    click_year(page, page.yc_run)
    wait_year(win)
    st.ts_result = SimpleNamespace(year=win.doc.year, start=0, hours=168, meta=meta)  # bukan setahun penuh
    click_year(page, page.yc_run)
    wait_year(win)
    st.ts_result = SimpleNamespace(year=win.doc.year, start=0, hours=8760, meta={**meta, "model_hash": "lain"})
    click_year(page, page.yc_run)
    wait_year(win)
    st.ts_result = None
    assert [c["base"] for c in calls] == [full, None, None]


def test_periksa_setahun_batal(win, monkeypatch):
    stub_year(monkeypatch, slow=0.05, steps=100)
    page = year_ready(win)
    st = win.state
    click_year(page, page.yc_run)
    thread = st._yc_thread
    st.run_year_check("smb", "pv", 1.0)  # kedua kalinya: tidak ada utas kedua
    assert st._yc_thread is thread
    win._flush_now()
    page.scroll.ensureWidgetVisible(page.yc_cancel)
    QTest.mouseClick(page.yc_cancel, LEFT)  # tanpa pump: pembatalan bisa selesai di dalam putaran peristiwa
    assert st.yc_cancelling
    win._flush_now()
    assert not page.yc_cancel.isEnabled() and "Membatalkan" in page.yc_note.text()
    wait_year(win, 3.0)
    assert thread.isFinished() and st.year_check is None and st.year_check_status() == "none"
    assert "dibatalkan" in win.doc.message
    assert page.yc_run.isEnabled() and not page.yc_cancel.isVisible() and not page.yc_bar.isVisible()


def test_periksa_setahun_usang(win, monkeypatch):
    stub_year(monkeypatch)
    page = year_ready(win)
    st = win.state
    click_year(page, page.yc_run)
    wait_year(win)
    assert st.year_check_status() == "fresh" and not kids(page, Banner)
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", "310", False)
    pump()
    assert st.year_check_status() == "stale" and st.year_check is not None
    assert page.yc_summary.isVisibleTo(page) and any("periksa setahun" in b.text for b in kids(page, Banner))
    assert not page.yc_run.isEnabled()  # hasil studi usang: tidak ada baris yang berlaku
    win.doc.undo()
    pump()
    assert st.year_check_status() == "fresh"
    click(page.chips["both"])  # opsi studi berubah
    assert st.year_check_status() == "stale"
    click(page.chips["pv"])
    assert st.year_check_status() == "fresh"
    stub_year(monkeypatch, slow=0.05, steps=100)
    click_year(page, page.yc_run)  # selama periksa berikutnya berjalan, ringkasan lama yang usang tetap ditandai
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", "310", False)
    pump()
    assert st.year_check_status() == "running" and any("periksa setahun" in b.text for b in kids(page, Banner))
    st.cancel_year_check()
    wait_year(win, 3.0)
    assert st.year_check_status() == "stale" and "Hasil sebelumnya tetap dipakai" in win.doc.message


def test_periksa_tidak_memblok(win, monkeypatch):
    stub_year(monkeypatch, slow=0.1, steps=10)
    page = year_ready(win)
    click_year(page, page.yc_run)
    worst = wait_year(win)
    assert win.state.year_check is not None
    assert worst <= 0.2, f"selang terbesar {worst * 1000:.0f} ms"


def test_periksa_isian_mw(win, monkeypatch):
    calls = stub_year(monkeypatch)
    page = year_ready(win)
    st = win.state
    for bad in ("0", "-5", "abc", ""):
        page.yc_input.setText(bad)
        click_year(page, page.yc_run)
        assert not st.yc_running and not calls, bad
        assert "lebih dari 0" in win.doc.message
        win.doc.set_message("")
    page.yc_input.setText("12,5")
    page.refresh()  # penyegaran tidak menimpa ketikan
    assert page.yc_input.text() == "12,5"
    click_year(page, page.yc_run)
    wait_year(win)
    assert calls[0]["mw"] == 12.5 and st.year_check.mw == 12.5


def test_periksa_dan_studi_saling_membatalkan(win, monkeypatch):
    stub_year(monkeypatch, slow=0.05, steps=100)
    page = year_ready(win)
    st = win.state
    click_year(page, page.yc_run)
    st.run_hosting_capacity()
    assert st.yc_cancelling and st.hc_running
    wait_year(win, 3.0)
    assert st.year_check is None and "dibatalkan" not in win.doc.message  # pesan studi tidak ditimpa
    wait_hc(win)
    from nusagrid.engine import hosting

    real = hosting.search
    monkeypatch.setattr(hosting, "search", lambda *a, **k: (time.sleep(0.4), real(*a, **k))[1])
    click(page.chips["both"])
    st.run_hosting_capacity()
    st.run_year_check("smb", "pv", 1.0)
    assert st.hc_cancelling and st.yc_running
    wait_hc(win)
    st.cancel_year_check()
    wait_year(win, 3.0)


def test_periksa_galat_dan_tutup_jendela(win, monkeypatch):
    from nusagrid.engine import hosting_year

    def boom(*_a, **_k):
        raise RuntimeError("uji galat")

    page = year_ready(win)
    monkeypatch.setattr(hosting_year, "check_year", boom)
    click_year(page, page.yc_run)
    wait_year(win)
    assert win.state.year_check is None and win.doc.message == "Periksa setahun gagal dihitung: uji galat"
    stub_year(monkeypatch, slow=0.05, steps=100)
    click_year(page, page.yc_run)
    thread, worker = win.state._yc_thread, win.state._yc_worker
    win.doc.dirty = False
    win.close()
    assert worker.cancel.is_set() and thread.isFinished() and not win.state.yc_running

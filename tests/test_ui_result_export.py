"""Ekspor hasil aliran daya dari menu Ekspor: baris popover mengikuti keabsahan hasil, dialog hanya dibuka bila
hasil sah, nama berkas bawaan, berkas yang ditulis, dan penolakan hasil usang. Tanpa layar.
"""
import os

from openpyxl import load_workbook

from conftest import pump
from nusagrid.ui.file_actions import EXPORT_ROWS, RESULT_EXPORT_ROWS, export_rows

XLSX, CSV = RESULT_EXPORT_ROWS


def compute(win):
    win.state.run_power_flow()
    pump()


def edit_load(win, mw="310"):
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", mw, False)
    pump()


def popover_rows(win):
    return [(r.title, r.sub, r.available) for r in win.popover._rows]


def no_dialog(monkeypatch, win):
    def fail(*_a, **_k):
        raise AssertionError("dialog berkas tidak boleh dibuka")

    monkeypatch.setattr(win.files, "ask_path_save", fail)
    monkeypatch.setattr(win.files, "ask_folder", fail)


def test_dua_baris_hasil_berada_di_akhir_daftar_ekspor():
    assert [EXPORT_ROWS[i][0] for i in RESULT_EXPORT_ROWS] == ["Hasil aliran daya (.xlsx)", "Hasil aliran daya, CSV per tabel"]
    assert RESULT_EXPORT_ROWS == (6, 7)  # indeks baris lama tidak bergeser; baris studi lain ditambahkan sesudahnya


def test_baris_hasil_mengikuti_keabsahan_hasil_dan_baris_lain_tidak():
    for status, hint, ok in (("none", "Hitung aliran daya dulu (F5)", False), ("stale", "Hasil usang, hitung ulang dulu (F5)", False)):
        rows = export_rows(status)
        assert [rows[i][1:] for i in RESULT_EXPORT_ROWS] == [(hint, ok), (hint, ok)]
    fresh = export_rows("fresh")
    assert [fresh[i] for i in RESULT_EXPORT_ROWS] == [EXPORT_ROWS[i] for i in RESULT_EXPORT_ROWS]
    for status in ("none", "stale", "fresh"):
        rows = export_rows(status)
        assert rows[0] == EXPORT_ROWS[0] and rows[2][2] is False and rows[2][1].endswith("(belum tersedia pada versi ini)")


def test_popover_terbuka_ikut_berubah_saat_hasil_dihitung_dan_menjadi_usang(win):
    win.toolbar.btn_export.click()
    pump()
    assert len(win.popover._rows) == len(EXPORT_ROWS) == 11 and popover_rows(win)[XLSX][2] is False
    compute(win)  # tab Aliran daya terbuka, popover tetap
    assert win.state.popup == "exp" and popover_rows(win)[XLSX] == (*EXPORT_ROWS[XLSX][:2], True)
    edit_load(win)
    assert popover_rows(win)[CSV][1:] == ("Hasil usang, hitung ulang dulu (F5)", False)


def test_popover_sebelas_baris_muat_pada_ukuran_jendela_minimum(win):
    """Sebelas baris lebih tinggi dari kolom tengah pada ukuran minimum: kartu dibatasi, baris akhir dapat digulir."""
    from PySide6.QtCore import QPoint

    from nusagrid.ui.main_window import MIN_H, MIN_W

    win.resize(MIN_W, MIN_H)
    pump()
    compute(win)
    win.toolbar.btn_export.click()
    pump()
    pop = win.popover
    assert len(pop._rows) == 11
    assert pop.geometry().bottom() < win.center.height()
    last = pop._rows[-1]
    pop.scroll.ensureWidgetVisible(last, 0, 0)
    pump()
    assert last.mapTo(pop, QPoint(0, last.height())).y() <= pop.height()
    assert last.mapTo(pop, QPoint(0, 0)).y() >= pop.head.height()
    win.resize(1440, 900)   # cukup ruang: semua baris tampil tanpa gulir
    pump()
    assert pop.height() == pop.head.height() + 2 + 11 * 46 and pop.scroll.verticalScrollBar().maximum() == 0


def test_tanpa_hasil_atau_hasil_usang_hanya_pesan_tanpa_dialog(win, monkeypatch):
    no_dialog(monkeypatch, win)
    compute(win)
    edit_load(win)  # hasil usang lebih dulu: hasilnya ada, jadi yang menghalangi dialog hanya pemeriksaan keabsahan
    for index in (XLSX, CSV):
        win.files.do_export(index)
        assert win.doc.message == "Ekspor hasil aliran daya: hasil usang, hitung ulang dulu (f5)."
    win.state.pf_result = None
    win.files.do_export(XLSX)
    assert win.doc.message == "Ekspor hasil aliran daya: hitung aliran daya dulu (f5)."


def test_ekspor_excel_dari_menu_dengan_nama_bawaan_dan_akhiran_ditambahkan(win, tmp_path, monkeypatch):
    win.state.set_pf_level(0.8)
    compute(win)
    asked = []

    def ask(title, name, filt):
        asked.append((title, name, filt))
        return str(tmp_path / "laporan")  # tanpa .xlsx

    monkeypatch.setattr(win.files, "ask_path_save", ask)
    win.files.do_export(XLSX)
    target = tmp_path / "laporan.xlsx"
    from nusagrid.ui.file_actions import safe_name

    assert asked == [("Ekspor hasil aliran daya", f"{safe_name(win.doc.title)}-hasil-aliran-daya-2026-beban-80.xlsx", "Excel (*.xlsx)")]
    assert target.is_file() and win.doc.message == f"Ekspor hasil aliran daya: {target}"
    wb = load_workbook(target)
    ring = {r[0].value: r[1].value for r in wb["Ringkasan"].iter_rows(min_row=3) if r[0].value}
    assert ring["Tingkat beban"].startswith("80 %") and ring["Proyek"] == win.doc.title
    assert ring["Varian"] == f"{win.doc.variant_name()} (2026)"


def test_ekspor_csv_dari_menu_menulis_delapan_berkas(win, tmp_path, monkeypatch):
    compute(win)
    monkeypatch.setattr(win.files, "ask_folder", lambda *_a: str(tmp_path))
    win.files.do_export(CSV)
    names = sorted(os.listdir(tmp_path))
    assert len(names) == 8 and all("_hasil-2026_" in n and n.endswith(".csv") for n in names)
    assert "hasil aliran daya (CSV)" in win.doc.message


def test_dialog_batal_tidak_menulis_apa_pun(win, tmp_path, monkeypatch):
    compute(win)
    monkeypatch.setattr(win.files, "ask_path_save", lambda *_a: "")
    monkeypatch.setattr(win.files, "ask_folder", lambda *_a: "")
    before = win.doc.message
    win.files.do_export(XLSX)
    win.files.do_export(CSV)
    assert win.doc.message == before and os.listdir(tmp_path) == []


def test_hasil_usang_ditolak_saat_menulis_walau_dipanggil_langsung(win, tmp_path):
    compute(win)
    edit_load(win)
    path = tmp_path / "x.xlsx"
    assert not win.files.export_result_xlsx_to(str(path))
    assert not path.exists() and win.doc.message.startswith("Ekspor hasil aliran daya dibatalkan: Model berubah")
    assert not win.files.export_result_csv_to(str(tmp_path / "csv"))
    assert not (tmp_path / "csv").exists()


def test_jalur_tidak_dapat_ditulis_memberi_peringatan(win, tmp_path, monkeypatch):
    compute(win)
    warned = []
    monkeypatch.setattr(win.files, "warn", lambda *a, **k: warned.append(a))
    assert not win.files.export_result_xlsx_to(str(tmp_path / "tidak-ada" / "x.xlsx"))
    assert warned and warned[0][0] == "Ekspor hasil aliran daya gagal" and win.doc.message == "Ekspor hasil aliran daya gagal."


def test_geser_bus_tidak_menghalangi_ekspor(win, tmp_path):
    compute(win)
    bus = win.doc.net.buses[0]
    bus.x += 30  # tata letak saja: hasil tetap sah
    pump()
    assert win.state.pf_status() == "fresh" and win.files.export_result_xlsx_to(str(tmp_path / "y.xlsx"))


def test_ekspor_hasil_deret_waktu(win, tmp_path, monkeypatch):
    import time

    from nusagrid.ui.file_actions import STUDY_EXPORT_ROW

    win.state.set_study("ts")
    no_dialog(monkeypatch, win)
    win.files.do_export(STUDY_EXPORT_ROW)  # belum ada hasil: hanya pesan
    assert win.doc.message == "Ekspor hasil: hitung deret waktu dulu (f5)."
    win.state.run_time_series()
    end = time.monotonic() + 10
    while win.state.ts_running:
        assert time.monotonic() < end
        pump()
        time.sleep(0.002)
    assert export_rows("none", "ts", win.state.study_status())[STUDY_EXPORT_ROW][1].startswith("Deret waktu")
    asked = []

    def ask(title, name, filt):
        asked.append((title, name, filt))
        return str(tmp_path / "deret")

    monkeypatch.setattr(win.files, "ask_path_save", ask)
    win.files.do_export(STUDY_EXPORT_ROW)
    target = tmp_path / "deret.xlsx"
    assert asked[0][0] == "Ekspor hasil deret waktu" and "-hasil-deret-waktu-2026-" in asked[0][1]
    assert target.is_file() and "Energi pembangkit" in load_workbook(target).sheetnames
    edit_load(win)
    target.unlink()
    assert not win.files.export_study_xlsx_to("ts", str(target)) and not target.exists()
    assert win.doc.message.startswith("Ekspor hasil deret waktu dibatalkan")


def wait_csv(win, limit: float = 30.0):
    import time

    end = time.monotonic() + limit
    while win.files.ts_csv_running:
        assert time.monotonic() < end, "ekspor CSV deret tidak selesai"
        pump()
        time.sleep(0.005)
    pump()


def test_ekspor_csv_deret_dari_ui(win, tmp_path, monkeypatch):
    import threading
    import time

    from nusagrid.engine import export_study
    from nusagrid.ui.file_actions import TS_CSV_EXPORT_ROW

    assert EXPORT_ROWS[TS_CSV_EXPORT_ROW][0] == "Deret waktu, CSV per jam"
    win.state.set_study("ts")
    no_dialog(monkeypatch, win)
    win.files.do_export(TS_CSV_EXPORT_ROW)  # belum ada hasil: hanya pesan
    assert win.doc.message == "Ekspor deret waktu (CSV): hitung deret waktu dulu (f5)."
    assert export_rows("none", "ts", "none")[TS_CSV_EXPORT_ROW][2] is False
    assert export_rows("fresh", "pf", "none")[TS_CSV_EXPORT_ROW][2] is False
    win.state.run_time_series()
    end = time.monotonic() + 10
    while win.state.ts_running:
        assert time.monotonic() < end
        pump()
        time.sleep(0.002)
    assert export_rows("none", "ts", win.state.study_status())[TS_CSV_EXPORT_ROW][2] is True
    win.toolbar.btn_export.click()
    pump()
    assert popover_rows(win)[TS_CSV_EXPORT_ROW][2] is True
    win.state.close_popup()
    pump()

    gate, calls, real = threading.Event(), [], export_study.export_ts_csv

    def slow(*a, **k):
        calls.append(threading.get_ident())
        gate.wait(10.0)
        return real(*a, **k)

    monkeypatch.setattr(export_study, "export_ts_csv", slow)
    folder = tmp_path / "deret"
    monkeypatch.setattr(win.files, "ask_folder", lambda *_a: str(folder))
    win.files.do_export(TS_CSV_EXPORT_ROW)
    assert win.files.ts_csv_running and "menulis" in win.doc.message
    assert not win.files.export_ts_csv_to(str(tmp_path / "kedua"))  # tidak ada ekspor kedua selama berjalan
    assert "masih berjalan" in win.doc.message and not (tmp_path / "kedua").exists()
    pump()  # antarmuka tetap berjalan selama berkas ditulis
    gate.set()
    wait_csv(win)
    assert calls and calls[0] != threading.get_ident()  # ditulis di utas latar
    names = sorted(os.listdir(folder))
    assert len(names) == 4 and all(n.endswith(".csv") for n in names)
    assert any("DeretJam" in n for n in names) and any("DeretTegangan" in n for n in names)
    assert win.doc.message == f"Ekspor deret waktu (CSV): 4 berkas di {folder}"

    edit_load(win)  # hasil usang: ditolak sebelum utas dimulai
    calls.clear()
    assert not win.files.export_ts_csv_to(str(tmp_path / "usang"))
    assert not win.files.ts_csv_running and calls == [] and not (tmp_path / "usang").exists()
    assert win.doc.message.startswith("Ekspor deret waktu (CSV) dibatalkan")
    win.files.do_export(TS_CSV_EXPORT_ROW)  # dari popup: hanya pesan, tanpa dialog
    assert win.doc.message == "Ekspor deret waktu (CSV): hasil deret waktu usang, hitung ulang dulu (f5)."


def test_ekspor_csv_deret_gagal_dilaporkan(win, tmp_path, monkeypatch):
    import time

    from nusagrid.engine import export_study

    win.state.set_study("ts")
    win.state.run_time_series()
    end = time.monotonic() + 10
    while win.state.ts_running:
        assert time.monotonic() < end
        pump()
        time.sleep(0.002)

    def boom(*_a, **_k):
        raise OSError(28, "Disk penuh")

    warned = []
    monkeypatch.setattr(export_study, "export_ts_csv", boom)
    monkeypatch.setattr(win.files, "warn", lambda *a, **k: warned.append(a))
    assert win.files.export_ts_csv_to(str(tmp_path / "x"))
    wait_csv(win)
    assert warned and warned[0][0] == "Ekspor deret waktu (CSV) gagal"
    assert win.doc.message == "Ekspor deret waktu (CSV) gagal."


def start_stuck_csv(win, tmp_path, monkeypatch):
    """Mulai ekspor CSV deret yang pekerjanya tertahan sampai `gate` dibuka. Mengembalikan (gate, utas)."""
    import threading
    import time

    from nusagrid.engine import export_study

    win.state.set_study("ts")
    win.state.run_time_series()
    end = time.monotonic() + 10
    while win.state.ts_running:
        assert time.monotonic() < end
        pump()
        time.sleep(0.002)
    gate = threading.Event()

    def stuck(*_a, **_k):
        gate.wait(30.0)
        return []

    monkeypatch.setattr(export_study, "export_ts_csv", stuck)
    assert win.files.export_ts_csv_to(str(tmp_path / "macet"))
    return gate, win.files._csv_thread


def test_tutup_jendela_menunggu_ekspor_csv_berbatas_waktu(win, tmp_path, monkeypatch, caplog):
    import logging
    import time

    from nusagrid.ui import file_actions

    assert file_actions.TS_CSV_SHUTDOWN_S == 5.0
    monkeypatch.setattr(file_actions, "TS_CSV_SHUTDOWN_S", 0.3)
    gate, thread = start_stuck_csv(win, tmp_path, monkeypatch)
    monkeypatch.setattr(win, "_may_close", lambda: True)
    t = time.perf_counter()
    with caplog.at_level(logging.WARNING):
        assert win.close()
    assert 0.3 <= time.perf_counter() - t <= 6.0 and thread.is_alive()
    assert any("belum selesai" in r.getMessage() for r in caplog.records)
    gate.set()
    thread.join(10.0)
    assert not thread.is_alive()
    pump()


def test_ekspor_csv_selesai_sesudah_relay_dihapus_tanpa_galat_utas(win, tmp_path, monkeypatch):
    import threading

    import shiboken6

    gate, thread = start_stuck_csv(win, tmp_path, monkeypatch)
    errors = []
    monkeypatch.setattr(threading, "excepthook", errors.append)
    shiboken6.delete(win.files._csv_relay)
    gate.set()
    thread.join(10.0)
    assert not thread.is_alive() and errors == []


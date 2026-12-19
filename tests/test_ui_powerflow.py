"""Tab Aliran daya pada panel kanan, diuji tanpa layar: klik dan tombol nyata dikirim ke widget, hasil dibaca dari
keadaan antarmuka dan model.
"""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from conftest import pump
from nusagrid.engine import run_power_flow
from nusagrid.ui.main_window import RIGHT_W
from nusagrid.ui.right_panel import Banner, IslandRowW, IssueRow, KeyValueBlock, PowerFlowPage, Readout, TableHead, TableRowW
from nusagrid.ui.theme import theme
from nusagrid.ui.widgets import TextButton

LEFT = Qt.MouseButton.LeftButton


def click(widget):
    QTest.mouseClick(widget, LEFT)
    pump()


def open_tab(win):
    win.state.set_rtab("pf")
    pump()
    return win.right.pf


def kids(page, cls):
    return page.scroll.body.findChildren(cls)


def run(win):
    click(win.right.pf.run)  # tombol pada kaki halaman
    pump()


# ---------------------------------------------------------------- tab dan keadaan awal
def test_tab_ada_di_antara_validasi_dan_riwayat_dan_muat_pada_lebar_panel(win):
    keys = [k for k, _t in win.right.tabs._tabs]
    assert keys == ["prop", "val", "pf", "hist"]
    assert [t for k, t in win.right.tabs._tabs if k == "pf"] == ["Analisis"]
    assert win.right.tabs.sizeHint().width() <= RIGHT_W


def test_sebelum_dihitung_halaman_menjelaskan_dan_tombol_menawarkan_hitung(win):
    page = open_tab(win)
    assert win.right.stack.currentWidget() is page and isinstance(page, PowerFlowPage)
    assert win.state.pf_status() == "none" and win.state.pf_result is None
    assert kids(page, Readout) == [] and kids(page, Banner) == []
    assert page.run.accessibleName() == "Hitung aliran daya"
    assert "Varian 2026, beban 100 %" in page.note.text()
    assert not win.right.tabs._badge.get("pf")


# ---------------------------------------------------------------- hitung
def test_tombol_hitung_menampilkan_kartu_neraca_temuan_dan_dasar_perhitungan(win):
    page = open_tab(win)
    run(win)
    res = win.state.pf_result
    assert res is not None and res.status == "ok" and win.state.pf_status() == "fresh"
    assert [c.label for c in kids(page, Readout)] == ["Rugi sistem", "Tegangan minimum", "Pembebanan maks.", "Pelanggaran"]
    values = {c.label: (c.value, c.unit, c.status) for c in kids(page, Readout)}
    assert values["Rugi sistem"] == ("22,0", "MW", "ok") and values["Tegangan minimum"] == ("0,904", "pu", "caution")  # R trafo tipikal 0,3 % (spec §18.2)
    # tiga temuan galat/peringatan ditambah butir info PF18 (nilai tipikal: model contoh tanpa Vkr trafo dan batas Q)
    assert len(kids(page, IssueRow)) == len(res.issues)
    assert len([i for i in res.issues if i.sev != "info" and i.rule != "PF16"]) == 3  # PF16 hanya muncul tanpa pandapower
    assert {i.rule for i in res.issues if i.sev == "info"} == {"PF18"}
    assert len(kids(page, KeyValueBlock)) == 9  # dasar perhitungan, termasuk cek silang
    assert kids(page, Banner) == []
    assert win.doc.message.startswith("Aliran daya 2026: rugi 22,0 MW") and "1 pelanggaran" in win.doc.message  # R trafo tipikal 0,3 % (spec §18.2)
    assert page.run.accessibleName() == "Hitung ulang"


def test_lencana_tab_menghitung_temuan_galat_dan_peringatan_dan_hilang_saat_usang(win):
    open_tab(win)
    run(win)
    text, tone = win.right.tabs._badge["pf"]
    bad = [i for i in win.state.pf_result.issues if i.sev in ("alarm", "caution") and i.rule != "PF16"]  # PF16 hanya tanpa pandapower
    assert text == str(len(bad) + sum(i.rule == "PF16" for i in win.state.pf_result.issues)) and len(bad) == 3 and tone == "al"  # dua PF08 galat dan satu PF10 peringatan
    win.state.set_year(2030)
    pump()
    assert not win.right.tabs._badge.get("pf")


def test_lencana_tab_tidak_menghitung_temuan_info(win):
    win.state.set_year(2030)
    open_tab(win)
    run(win)
    issues = win.state.pf_result.issues
    bad = [i for i in issues if i.sev in ("alarm", "caution")]
    assert any(i.sev == "info" for i in issues) and len(bad) < len(issues)
    assert win.right.tabs._badge["pf"][0] == str(len(bad))


def test_tingkat_beban_yang_diubah_dari_kode_menyegarkan_halaman(win):
    page = open_tab(win)
    win.state.set_pf_level(0.6)
    pump()
    assert page.chips[0.6].isChecked() and not page.chips[1.0].isChecked()
    assert "beban 60 %" in page.note.text()


def test_pintasan_f5_menghitung_dan_membuka_tab(win):
    assert win.state.rtab == "prop"
    QTest.keyClick(win, Qt.Key.Key_F5)
    pump()
    assert win.state.pf_result is not None and win.state.rtab == "pf"
    assert win.right.stack.currentWidget() is win.right.pf


# ---------------------------------------------------------------- hasil usang
def test_ganti_varian_menandai_usang_dan_kembali_segar_di_varian_semula(win):
    page = open_tab(win)
    run(win)
    win.state.set_year(2030)
    pump()
    assert win.state.pf_status() == "stale"
    banners = kids(page, Banner)
    assert len(banners) == 1 and banners[0].tone == "caution"
    assert len(kids(page, Readout)) == 4  # angka lama tetap terlihat sampai dihitung ulang
    assert "Varian 2030" in page.note.text()
    win.state.set_year(2026)
    pump()
    assert win.state.pf_status() == "fresh" and kids(page, Banner) == []


def test_perubahan_model_menandai_usang_dan_urungkan_memulihkan(win):
    page = open_tab(win)
    run(win)
    win.doc.add_bus(300, 300, 0.1, 109.0)
    pump()
    assert win.state.pf_status() == "stale" and len(kids(page, Banner)) == 1
    win.doc.undo()
    pump()
    assert win.state.pf_status() == "fresh" and kids(page, Banner) == []


def test_tingkat_beban_mengubah_hasil_dan_menandai_usang(win):
    page = open_tab(win)
    run(win)
    full = win.state.pf_result
    click(page.chips[0.8])
    assert win.state.pf_level == 0.8 and win.state.pf_status() == "stale"
    assert page.chips[0.8].isChecked() and not page.chips[1.0].isChecked()
    click(page.chips[0.8])  # klik ulang pilihan yang sama tidak boleh melepas centang
    assert page.chips[0.8].isChecked()
    run(win)
    light = win.state.pf_result
    assert light.level == 0.8 and win.state.pf_status() == "fresh"
    assert light.total("load_mw") == pytest.approx(0.8 * full.total("load_mw"), rel=1e-9)
    assert win.doc.message.startswith("Aliran daya 2026")


# ---------------------------------------------------------------- data tidak lengkap dan perbaikan
def blank_resistance(win):
    net = win.doc.net.clone()
    net.lines[0].r = None
    win.doc._commit("uji: impedansi dikosongkan", net)
    pump()


def test_data_tidak_lengkap_memblokir_dan_perbaikan_satu_klik_memulihkan(win):
    page = open_tab(win)
    blank_resistance(win)
    run(win)
    res = win.state.pf_result
    assert res.status == "blocked" and kids(page, Readout) == []
    banners = kids(page, Banner)
    assert len(banners) == 1 and banners[0].tone == "alarm"
    assert win.doc.message.startswith("Aliran daya tidak dijalankan")
    assert kids(page, KeyValueBlock) == []  # tanpa perhitungan tidak ada dasar perhitungan untuk ditampilkan
    fix = next(b for b in page.scroll.body.findChildren(TextButton) if b.accessibleName().startswith("Perbaiki:"))
    assert fix.accessibleName() == "Perbaiki: Isi dari konduktor"
    n_hist = len(win.doc.past)
    click(fix)
    assert len(win.doc.past) == n_hist + 1 and win.doc.past[-1].txt.startswith("Perbaiki: impedansi")
    assert win.state.pf_status() == "stale"
    run(win)
    assert win.state.pf_result.status == "ok" and kids(page, Banner) == []
    win.doc.undo()  # perbaikan dapat diurungkan dan hasil lama kembali sah
    pump()


# ---------------------------------------------------------------- pulau, temuan, pilihan elemen
def test_klik_baris_pulau_memilih_bus_slack_dan_berpindah_ke_properti(win):
    page = open_tab(win)
    run(win)
    rows = kids(page, IslandRowW)
    assert [r.row.slack for r in rows] == ["pnk", "ktp", "ptb"]
    click(rows[1])
    assert win.doc.selection == ("bus", "ktp") and win.state.rtab == "prop"


def test_satu_pulau_tanpa_masalah_tidak_menampilkan_daftar_pulau(win):
    win.state.set_year(2035)  # semua bus terhubung: satu pulau
    page = open_tab(win)
    run(win)
    assert win.state.pf_result.status == "ok" and len(win.state.pf_result.islands) == 1
    assert kids(page, IslandRowW) == []


def test_baris_temuan_dibatasi_dan_diberi_catatan(win, monkeypatch):
    monkeypatch.setattr(PowerFlowPage, "ISSUE_CAP", 1)
    page = open_tab(win)
    run(win)
    assert len(kids(page, IssueRow)) == 1  # total temuan kini termasuk butir info PF18
    from PySide6.QtWidgets import QLabel

    assert any(lb.text() == f"Menampilkan 1 dari {len(win.state.pf_result.issues)} temuan, mulai dari yang terparah." for lb in page.scroll.body.findChildren(QLabel))


def test_klik_temuan_membuka_elemen_sasaran(win):
    page = open_tab(win)
    run(win)
    issue = win.state.pf_result.issues[0]
    head = kids(page, IssueRow)[0].layout().itemAt(0).widget()
    click(head)
    assert win.doc.selection == (issue.k, issue.id) and win.state.rtab == "prop"


# ---------------------------------------------------------------- tema
@pytest.mark.parametrize("mode", ["light", "dark"])
def test_halaman_tergambar_pada_kedua_tema_tanpa_galat(win, mode):
    theme.set(mode)
    open_tab(win)
    run(win)
    pump()
    img = win.right.grab().toImage()
    assert not img.isNull() and img.width() == RIGHT_W
    theme.toggle()
    pump()
    assert not win.right.grab().toImage().isNull()


def test_hasil_tidak_berubah_oleh_memuat_ulang_halaman(win):
    open_tab(win)
    run(win)
    first = win.state.pf_result
    win.right.refresh()
    win.state.set_rtab("hist")
    pump()
    win.state.set_rtab("pf")
    pump()
    assert win.state.pf_result is first  # tidak dihitung ulang tanpa diminta
    assert run_power_flow(win.doc.net, 2026).meta["model_hash"] == first.meta["model_hash"]


# ---------------------------------------------------------------- opsi batas Q dan tabel pembangkit
def test_ui_chip_batas_q_menandai_usang(win):
    page = open_tab(win)
    run(win)
    assert win.state.pf_status() == "fresh" and win.state.pf_q_limits and page.q_chip.isChecked()
    click(page.q_chip)
    assert not win.state.pf_q_limits and win.state.pf_status() == "stale"
    assert kids(page, Banner)
    click(page.q_chip)
    assert win.state.pf_q_limits and win.state.pf_status() == "fresh"
    click(page.q_chip)
    run(win)
    assert win.state.pf_status() == "fresh" and win.state.pf_result.meta["options"]["enforce_q_limits"] is False


def test_ui_tabel_pembangkit_tampil(win):
    page = open_tab(win)
    run(win)
    res = win.state.pf_result
    rows = [w for w in kids(page, TableRowW) if w.row.kind == "gen"]  # tabel shunt menyusul di bawahnya
    assert {w.row.id for w in rows} == set(res.gens)
    heads = kids(page, TableHead)
    assert len(heads) == 3 and heads[0].sizeHint().width() <= RIGHT_W  # pembangkit, cabang, shunt
    click(rows[0])
    assert win.doc.selection == ("gen", rows[0].row.id)
    # kolom tetap + sisa lebar harus muat pada panel
    cols = heads[0].columns
    assert sum(c.width for c in cols) + 6 * (len(cols) - 1) + 32 + 60 <= RIGHT_W


# ---------------------------------------------------------------- diagnosis tidak konvergen di latar
def _wait_diag(win, secs=30.0):
    import time

    end = time.monotonic() + secs
    iters = 0
    while win.state.diag_pending and time.monotonic() < end:
        pump()  # kembali tiap putaran: antarmuka tidak macet
        iters += 1
        time.sleep(0.05)
    assert not win.state.diag_pending, "diagnosis melewati batas 30 detik"
    assert iters > 1, "antarmuka harus sempat memproses peristiwa selama diagnosis berjalan"
    return iters


def _fail_pf(win):
    page = open_tab(win)
    win.state.pf_level = 4.0
    run(win)
    assert any(i.rule == "PF07" for i in win.state.pf_result.issues)
    return page


def _btn(page, name):
    return [b for b in page.findChildren(TextButton) if b.accessibleName() == name]


def test_cari_penyebab_di_latar_dan_tampil(win, monkeypatch):
    import threading

    from nusagrid.engine import diagnose_pf as dp

    page = _fail_pf(win)
    assert not _btn(page, "Batalkan")
    gate = threading.Event()
    real = dp.run_power_flow

    def gated(*a, **k):
        gate.wait(10)  # pekerja pasti masih berjalan sampai gerbang dibuka
        return real(*a, **k)

    monkeypatch.setattr(dp, "run_power_flow", gated)
    (b,) = _btn(page, "Cari penyebab")
    click(b)
    assert win.state.diag_pending
    assert _btn(page, "Batalkan")  # tombol berganti selama berjalan
    assert "Mencari penyebab" in page.diag_msg.text()
    gate.set()
    _wait_diag_after(win)
    pump()
    assert win.state.diag_causes
    rows = kids(page, IssueRow)
    assert any(r.issue.rule == "DG11" for r in rows)
    assert _btn(page, "Cari penyebab") and not _btn(page, "Batalkan")


def _wait_diag_after(win, secs=30.0):
    import time

    end = time.monotonic() + secs
    while win.state.diag_pending and time.monotonic() < end:
        pump()
        time.sleep(0.05)
    assert not win.state.diag_pending, "diagnosis melewati batas 30 detik"


def test_cari_penyebab_nonaktif_dan_diagnosis_dibuang_saat_level_berubah(win):
    page = _fail_pf(win)
    click(_btn(page, "Cari penyebab")[0])
    _wait_diag_after(win)
    pump()
    assert win.state.diag_causes
    win.state.set_pf_level(1.0)
    pump()
    assert win.state.diag_causes is None
    (b,) = _btn(page, "Cari penyebab")
    assert not b.isEnabled() and b.toolTip() == "Hitung ulang aliran daya dulu"
    assert not [r for r in kids(page, IssueRow) if r.issue.rule == "DG11"]
    win.state.run_diagnosis()  # diabaikan: hasil usang
    assert not win.state.diag_pending


def test_batalkan_diagnosis(win, monkeypatch):
    import threading

    from nusagrid.engine import diagnose_pf as dp

    page = _fail_pf(win)
    release = threading.Event()  # diagnosis latar tertahan sampai pembatalan diperiksa; tidak bergantung pada kecepatan mesin

    def slow(*a, **k):
        release.wait(10)
        return type("R", (), {"islands": [type("I", (), {"status": "not_converged", "bus_ids": ["x"]})()], "buses": {}, "issues": []})()

    monkeypatch.setattr(dp, "run_power_flow", slow)
    click(_btn(page, "Cari penyebab")[0])
    assert win.state.diag_pending
    click(_btn(page, "Batalkan")[0])
    assert win.state.diag_cancelling
    assert "Membatalkan" in page.diag_msg.text()
    threading.Timer(0.3, release.set).start()  # dilepas setelah penantian dimulai: antarmuka tetap memproses peristiwa
    _wait_diag(win)
    pump()
    assert win.state.diag_skipped
    texts = [l.text() for l in page.scroll.body.findChildren(QLabel)]
    assert any("Tidak sempat diperiksa" in t for t in texts)


def test_hasil_diagnosis_usang_dibuang(win, monkeypatch):
    import time

    from nusagrid.engine import diagnose_pf as dp

    page = _fail_pf(win)
    monkeypatch.setattr(dp, "run_power_flow", lambda *a, **k: time.sleep(0.3) or type("R", (), {"islands": [], "buses": {}, "issues": []})())
    win.state.run_diagnosis()
    win.state.run_diagnosis()  # kedua: diabaikan, hanya satu berjalan
    gen = win.state._diag_gen
    win.state.run_power_flow()  # hasil baru: diagnosis lama usang
    assert win.state._diag_gen != gen and not win.state.diag_pending
    end = time.monotonic() + 3
    while time.monotonic() < end:
        pump()
        time.sleep(0.05)
    assert win.state.diag_causes is None and not win.state.diag_pending


# ---------------------------------------------------------------- tahap 3: opsi kontrol dan tabel shunt
def test_chip_kontrol_memicu_hitung_ulang(win):
    """Chip OLTC, Shunt, dan Slack terdistribusi bekerja seperti chip Batas Q: mengubah opsi, menandai hasil usang
    sehingga perlu dihitung ulang, dan hitungan berikutnya memakai opsi itu."""
    page = open_tab(win)
    st = win.state
    assert (st.pf_tap_control, st.pf_shunt_control, st.pf_dist_slack) == (True, True, False)
    chips = {"tap_control": page.tap_chip, "shunt_control": page.shunt_chip, "distributed_slack": page.slack_chip}
    assert [c.accessibleName() for c in chips.values()] == ["OLTC", "Shunt", "Slack terdistribusi"]
    assert page.tap_chip.isChecked() and page.shunt_chip.isChecked() and not page.slack_chip.isChecked()
    assert page.q_chip.parent() is page.tap_chip.parent()  # sebaris dengan chip Batas Q
    run(win)
    for key, chip in chips.items():
        before = win.state.pf_result.meta["options"][key]
        assert st.pf_status() == "fresh"
        click(chip)
        assert chip.isChecked() is (not before) and st.pf_status() == "stale" and kids(page, Banner)
        run(win)
        assert st.pf_status() == "fresh" and st.pf_result.meta["options"][key] is (not before)
    assert (st.pf_tap_control, st.pf_shunt_control, st.pf_dist_slack) == (False, False, True)
    st.set_pf_dist_slack(False)  # perubahan dari kode menyegarkan chip
    pump()
    assert not page.slack_chip.isChecked() and st.pf_status() == "stale"


def test_diagnosis_memakai_opsi_kontrol_hasil(win, monkeypatch):
    """Opsi diagnosis diambil dari res.meta["options"], bukan dari chip yang sudah diubah sesudahnya."""
    from nusagrid.engine import diagnose_pf as dp

    seen = []

    def fake(net, year, options, result, budget_s=10.0, cancel=None):
        seen.append(options)
        return [], []

    monkeypatch.setattr(dp, "diagnose_failure", fake)
    st = win.state
    st.set_pf_tap_control(False)
    st.set_pf_dist_slack(True)
    _fail_pf(win)
    res = st.pf_result
    st.run_diagnosis()
    _wait_diag_after(win)
    (opt,) = seen
    mo = res.meta["options"]
    for k in ("enforce_q_limits", "tap_control", "shunt_control", "distributed_slack"):
        assert getattr(opt, k) == mo[k], k
    assert (opt.tap_control, opt.distributed_slack) == (False, True)


def test_ui_tabel_shunt_tampil(win):
    page = open_tab(win)
    run(win)
    res = win.state.pf_result
    rows = [w for w in kids(page, TableRowW) if w.row.kind == "cap"]
    assert {w.row.id for w in rows} == set(res.shunts) and rows
    assert all(h.sizeHint().width() <= RIGHT_W for h in kids(page, TableHead))
    click(rows[0])
    assert win.doc.selection == ("cap", rows[0].row.id)


# ---------------------------------------------------------------- topologi tahap 4
def test_ui_tabel_cabang_dan_label_trafo3_per_belitan(win):
    """Tab Aliran daya memuat tabel cabang dengan satu baris per belitan trafo tiga belitan; skematik menampilkan
    pembebanan belitan terberat pada trafo itu; bus anggota simpul gabungan ditandai pada tooltipnya."""
    from nusagrid.ui.canvas import ChipItem

    doc = win.doc
    t3 = doc.create_trafo3("sg2", "sgk", "smb")
    doc.create_switch("ktp", "ptb")
    pump()
    page = open_tab(win)
    run(win)
    res = win.state.pf_result
    assert res.status != "blocked" and res.merged == {"ptb": "ktp"}
    rows = {w.row.cells[0].text: w for w in kids(page, TableRowW) if w.row.kind in ("line", "trafo", "trafo3")}
    assert {f"{t3} (HV)", f"{t3} (MV)", f"{t3} (LV)"} <= set(rows)
    assert len(rows) == len(res.branches)
    assert not any("*" in c.text for w in rows.values() for c in w.row.cells)
    assert all(h.sizeHint().width() <= RIGHT_W for h in kids(page, TableHead))
    click(rows[f"{t3} (MV)"])
    assert doc.selection == ("trafo3", t3)

    win.state.set_view("skema")
    pump()
    view = win.diagram.view
    chips = {(c.kind, c.ident): c for c in view.scene().items() if isinstance(c, ChipItem) and c.result}
    tag = win.state.pf_view().branch("trafo3", t3)
    chip = chips[("trafo3", t3)]
    assert chip.text.endswith(tag.text) and chip.toolTip() == tag.tip and "*" not in chip.toolTip()
    assert "Tergabung dengan KTP" in chips[("bus", "ptb")].toolTip()
    assert "Simpul gabungan dengan PTB" in chips[("bus", "ktp")].toolTip()

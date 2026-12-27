"""Hasil aliran daya per elemen pada skematik, peta, dan tabel data, diuji tanpa layar.

Klik dan tombol nyata dikirim ke widget; yang dibaca adalah butir pada kanvas (label hasil bertanda `result`), sel
tabel, dan keadaan antarmuka. Penempatan label diuji pada ketiga varian model contoh karena varian 2030 dan 2035
lebih padat daripada 2026.
"""
import math
import random

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGraphicsRectItem, QGraphicsScene, QLabel, QVBoxLayout, QWidget

from conftest import pump
from crowd_cases import KALBAR_VIEW, crowded_geo, crowded_schematic
from nusagrid.core.validate import Issue
from nusagrid.engine.fault_case import FaultPoint
from nusagrid.engine.shortcircuit import available
from nusagrid.engine.overlay import DETAIL_STALE_TEXT, STALE_TEXT, Overlay
from nusagrid.ui.canvas import ChipItem, FaultMarkerItem, Occupancy, PolyItem, SegmentItem
from nusagrid.ui.datatable import ROLE_TONE
from nusagrid.ui.geomap import HANDLE_Z
from nusagrid.ui.polyline import point_at
from nusagrid.ui.main_window import MIN_H, MIN_W
from nusagrid.ui.resources import sans
from nusagrid.ui.right_panel import Banner, FieldRowW, IssueHead, IssueRow, Readout
from nusagrid.ui.theme import theme
from nusagrid.ui.widgets import Elided, IconButton, Label, LayerPill, TextButton, clear_layout

LEFT = Qt.MouseButton.LeftButton
NOMOD = Qt.KeyboardModifier.NoModifier


# ---------------------------------------------------------------- pembantu
def click(widget, pos=None):
    QTest.mouseClick(widget, LEFT, NOMOD, pos if pos is not None else QPoint())
    pump()


def compute(win):
    win.state.run_power_flow()
    pump()


def show(win, view):
    win.state.set_view(view)
    pump()
    return {"skema": lambda: win.diagram.view, "geo": lambda: win.map.view, "tabel": lambda: win.table.table}[view]()


def show_kalbar(win, view_name):
    """Seperti `show`, tetapi peta ditampilkan setara peta Kalbar lama (136 px per derajat), tempat jarak antarlokasi
    di layar pada tes tata letak ditetapkan."""
    view = show(win, view_name)
    if view_name == "geo":
        win.state.set_map_view(*KALBAR_VIEW)
        pump()
    return view


def canvas_area(view):
    """Bagian kanvas yang terlihat (koordinat adegan): seluruh diagram, atau viewport peta."""
    from nusagrid.ui.geomap import GeoView

    if isinstance(view, GeoView):
        return QRectF(view.mapToScene(view.viewport().rect()).boundingRect())
    return view.scene().sceneRect()


def result_chips(view):
    return [it for it in view.scene().items() if isinstance(it, ChipItem) and it.result]


def chips(view):
    return {(c.kind, c.ident): c for c in result_chips(view)}


def click_chip(view, key):
    """Klik tengah label `key`; label dicari ulang karena kanvas dibangun ulang setelah setiap pilihan."""
    chip = chips(view)[key]
    click(view.viewport(), view.mapFromScene(chip.sceneBoundingRect().center()))


def edit_load(win, mw="310"):
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", mw, False)
    pump()


def cols(win):
    """Kunci kolom tabel yang sedang tampil. Panel tabel hanya disegarkan saat tampilan Tabel dibuka, jadi dibuka dulu."""
    show(win, "tabel")
    return [c.key for c in win.table.table._model.cols]


def open_table(win, kind):
    """Membuka tampilan Tabel pada jenis `kind`; isinya baru disegarkan setelah tampilan itu dibuka."""
    win.state.set_table(kind)
    show(win, "tabel")
    pump()


def stale_bar(win, view_name):
    """Apakah bilah hasil usang tampil pada kanvas `view_name`; kanvas dibuka dulu karena hanya yang tampil disegarkan."""
    show(win, view_name)
    pane = win.diagram if view_name == "skema" else win.map
    return pane.rbar.isVisibleTo(pane)


# ---------------------------------------------------------------- lapisan Hasil
def test_lapisan_hasil_ada_pada_skematik_dan_peta_dan_menyala_secara_bawaan(win):
    for pane in (win.diagram, win.map):
        assert isinstance(pane.pill_result, LayerPill) and pane.pill_result.isChecked()
    assert win.state.ly_result is True


def test_sebelum_dihitung_kanvas_tidak_memuat_label_hasil(win):
    for v in ("skema", "geo"):
        view = show(win, v)
        assert any(isinstance(it, ChipItem) for it in view.scene().items())  # label model (km, kode) tetap ada
        assert result_chips(view) == []
    assert not win.diagram.rbar.isVisibleTo(win.diagram) and not win.map.rbar.isVisibleTo(win.map)


def test_klik_kapsul_hasil_pada_salah_satu_kanvas_mematikan_dan_menyalakan_label_di_keduanya(win):
    compute(win)
    skema = show(win, "skema")
    assert chips(skema)
    click(win.diagram.pill_result)
    assert win.state.ly_result is False and chips(skema) == {}
    peta = show(win, "geo")
    assert chips(peta) == {} and win.map.pill_result.isChecked() is False  # status kapsul sama pada kedua kanvas
    click(win.map.pill_result)
    assert win.state.ly_result is True and chips(peta)
    assert chips(show(win, "skema")) and win.diagram.pill_result.isChecked()


def test_lapisan_hasil_hanya_mengatur_kanvas_dan_kolom_tabel_tetap_ada(win):
    compute(win)
    win.state.set_table("bus")
    view = show(win, "skema")
    click(win.diagram.pill_result)
    assert win.state.ly_result is False and chips(view) == {}
    assert "r_vm" in cols(win)  # kolom tabel mengikuti kesegaran hasil, bukan lapisan kanvas


# ---------------------------------------------------------------- label pada skematik
def test_skematik_menggambar_label_bus_saluran_dan_trafo_yang_beroperasi(win):
    compute(win)
    got = chips(show(win, "skema"))
    assert set(got) == {("bus", b) for b in ("pnk", "sgk", "sg2", "smb", "ses", "se1", "sgg", "stg", "ktp", "ptb")} | {
        ("line", x) for x in ("L-01", "L-02", "L-03", "L-04", "L-07", "L-08")
    } | {("trafo", "T-01"), ("trafo", "T-02")}  # L-05 dan L-06 masih rencana pada 2026


def test_teks_nada_dan_arah_label_skematik_sesuai_hasil(win):
    compute(win)
    got = chips(show(win, "skema"))
    assert {k: (c.text, c.tone) for k, c in got.items() if k[0] == "bus"} == {
        ("bus", "pnk"): ("1,010 pu", ""), ("bus", "sgk"): ("1,010 pu", ""), ("bus", "sg2"): ("1,009 pu", ""),
        ("bus", "smb"): ("0,952 pu", ""), ("bus", "ses"): ("1,010 pu", ""), ("bus", "se1"): ("1,014 pu", ""),  # R trafo tipikal 0,3 % (spec §18.2)
        ("bus", "sgg"): ("1,010 pu", ""), ("bus", "stg"): ("▲ 0,904 pu", "ca"),
        ("bus", "ktp"): ("✖ 1,010 pu", "al"), ("bus", "ptb"): ("✖ 1,010 pu", "al"),
    }
    # panah mengikuti arah daya terhadap arah gambar: tegak ↓ ↑, mendatar → ←
    assert got[("line", "L-01")].text == "↓ 80 MW · 32 %" and got[("line", "L-02")].text == "↑ 47 MW · 33 %"
    assert got[("line", "L-03")].text == "→ 37 MW · 14 %" and got[("line", "L-08")].text == "← 116 MW · 53 %"  # R trafo tipikal 0,3 % (spec §18.2)
    assert got[("trafo", "T-02")].text == "↓ 116 MW · 47 %" and got[("trafo", "T-01")].text.startswith("← 53 MW")


def test_tooltip_label_sama_dengan_tooltip_model_hasil(win):
    compute(win)
    ov = win.state.pf_view()
    assert isinstance(ov, Overlay)
    got = chips(show(win, "skema"))
    assert got[("line", "L-08")].toolTip() == ov.branch("line", "L-08").tip
    assert got[("trafo", "T-02")].toolTip() == ov.branch("trafo", "T-02").tip
    assert got[("bus", "stg")].toolTip() == ov.bus("stg").tip and "Waspada" in got[("bus", "stg")].toolTip()


def test_status_label_bus_menggabungkan_batas_tegangan_dan_temuan_perhitungan(win):
    """KTP dan PTB bertegangan 1,010 pu tetapi galat (pulau terpisah tanpa cadangan): tanda galat tetap muncul."""
    compute(win)
    got = chips(show(win, "skema"))
    for b in ("ktp", "ptb"):
        assert got[("bus", b)].tone == "al" and got[("bus", b)].text.startswith("✖ ")
    assert got[("bus", "pnk")].tone == ""


# ---------------------------------------------------------------- label pada peta
def test_peta_menggambar_label_saluran_dan_label_tegangan_per_lokasi(win):
    compute(win)
    got = chips(show(win, "geo"))
    lines = {k[1] for k in got if k[0] == "line"}
    assert lines == {"L-01", "L-02", "L-03", "L-04", "L-07", "L-08"}  # trafo tidak digambar pada peta
    sites = {k[1] for k in got if k[0] == "bus"}
    assert sites == {"pnk", "sg2", "smb", "ses", "sgg", "stg", "ktp", "ptb"}  # satu per lokasi, bus teratasnya
    assert got[("line", "L-08")].text == "L-08 · 53 %" and got[("line", "L-02")].text == "L-02 · 33 %"
    assert got[("bus", "stg")].text == "▲ 0,904 pu" and got[("bus", "stg")].tone == "ca"
    assert got[("bus", "sg2")].text == "SGK 1,010 pu" and got[("bus", "ses")].text == "SE1 1,014 pu"  # lokasi dua bus: kode dicantumkan; R trafo tipikal 0,3 % (spec §18.2)
    assert got[("bus", "ktp")].tone == "al" and got[("bus", "pnk")].tone == ""


def test_pada_garis_yang_terlalu_pendek_label_peta_memendek_menjadi_persentase(win):
    compute(win)
    show_kalbar(win, "geo")
    lat, lon, z = KALBAR_VIEW
    win.state.set_map_view(lat, lon, z - 0.5)  # 96 px per derajat
    pump()
    got = chips(win.map.view)
    assert got[("line", "L-04")].text == "44 %"  # SGG-STG hanya sekitar 85 px, label penuh tidak muat tanpa menimpa titik
    assert got[("line", "L-04")].toolTip().startswith("L-04, SGG–STG")  # kodenya tetap ada pada tooltip


def test_label_hasil_peta_dalam_batas_peta(win):
    compute(win)
    view = show(win, "geo")
    area = canvas_area(view)
    assert all(area.contains(c.occupied_rect()) for c in result_chips(view))


def test_label_hasil_peta_digeser_masuk_untuk_lokasi_di_sudut_peta(win):
    """Lokasi di sudut peta: calon posisi pertama sebenarnya bebas tabrakan tetapi keluar peta, jadi harus digeser masuk."""
    net = win.doc.net.clone()
    for ident, lat, lon in (("ptb", 2.05, 113.7), ("ktp", -2.75, 108.4)):  # kanan atas dan kiri bawah
        b = net.get("bus", ident)
        b.lat, b.lon = lat, lon
    win.doc.replace_model(net, "uji sudut peta")
    pump()
    compute(win)
    view = show_kalbar(win, "geo")  # kedua lokasi di sudut kanan atas dan kiri bawah viewport
    got = chips(view)
    assert ("bus", "ptb") in got and ("bus", "ktp") in got
    area = canvas_area(view)
    outside = [c.text for c in result_chips(view) if not area.contains(c.occupied_rect())]
    assert outside == []


def test_label_hasil_sirkuit_sejajar_berute_tidak_saling_menimpa(win):
    """Tiga sirkuit PNK-SGG pada rute bersiku yang sama (satu berarah SGG-PNK): tiap sirkuit berlabel hasil, label
    tidak saling menimpa, di dalam peta, dan dekat garisnya sendiri."""
    import dataclasses
    import math

    net = win.doc.net.clone()
    l03 = net.get("line", "L-03")
    l03.route = ((-0.9, 110.1),)
    net.lines.append(dataclasses.replace(l03, id="L-03B", a=l03.b, b=l03.a, route=((-0.9, 110.1),)))
    net.lines.append(dataclasses.replace(l03, id="L-03C"))
    win.doc.replace_model(net, "uji sirkuit sejajar")
    pump()
    compute(win)
    view = show_kalbar(win, "geo")
    got = {c.ident: c for c in result_chips(view) if c.kind == "line" and c.ident.startswith("L-03")}
    assert set(got) == {"L-03", "L-03B", "L-03C"}
    rects = [c.occupied_rect() for c in got.values()]
    assert not any(a.intersects(b) for i, a in enumerate(rects) for b in rects[i + 1:])
    area = canvas_area(view)
    for ident, c in got.items():
        assert area.contains(c.occupied_rect())
        path = view.line_path(ident)
        cx, cy = c.occupied_rect().center().toTuple()
        near = min(math.hypot(cx - (a[0] + (b[0] - a[0]) * t / 20), cy - (a[1] + (b[1] - a[1]) * t / 20))
                   for a, b in zip(path, path[1:]) for t in range(21))
        assert near <= 40.0, ident


# ---------------------------------------------------------------- penempatan: tanpa tabrakan pada tiap varian
@pytest.mark.parametrize("year", [2026, 2030, 2035])
@pytest.mark.parametrize("view_name", ["skema", "geo"])
def test_label_hasil_tidak_menimpa_label_simbol_teks_atau_titik_dan_berada_di_dalam_kanvas(win, year, view_name):
    win.state.set_year(year)
    pump()
    compute(win)
    view = show(win, view_name)
    scene = view.scene()
    found = result_chips(view)
    assert len(found) >= 10
    for c in found:
        r = c.occupied_rect()
        assert canvas_area(view).contains(r), f"{c.text} keluar kanvas"
        for o in scene.items():
            f = getattr(o, "occupied_rect", None)
            if o is c or f is None:
                continue
            inter = r.intersected(f()) if r.intersects(f()) else QRectF()
            area = inter.width() * inter.height()
            limit = 0.0 if isinstance(o, ChipItem) else 12.0  # antarlabel nol, selain itu paling banyak goresan rambut
            assert area <= limit, f"{c.text} menimpa {type(o).__name__} {getattr(o, 'text', '') or getattr(o, 'ident', '')} seluas {area:.1f} px"


def tabrakan_label(view):
    """Jumlah pasangan label hasil yang saling menimpa, ditambah label yang keluar dari kanvas."""
    area = canvas_area(view)
    found = result_chips(view)
    n = 0
    for i, c in enumerate(found):
        r = c.occupied_rect()
        n += 0 if area.contains(r) else 1
        n += sum(1 for o in found[i + 1 :] if r.intersects(o.occupied_rect()))
    return n


def jumlah_tabrakan(win, view_name, make, seeds):
    base = win.doc.net.clone()
    per_seed = {}
    for seed in seeds:
        win.doc.replace_model(make(base, seed), "uji padat")
        pump()
        compute(win)
        per_seed[seed] = tabrakan_label(show_kalbar(win, view_name))
    return per_seed


# Pada tata letak sepadat ini sebagian tabrakan tidak terhindarkan, jadi yang dijaga adalah anggarannya. Angka terukur
# 19 (skematik) dengan kode ini; sisanya menampung selisih metrik huruf antarplatform. Tanpa lingkar kedua lokasi atau
# calon di samping garis, skematik melonjak ke 110.
#
# Pada peta, gugus 14 sampai 33 px kini dirapikan oleh aturan label menurut zoom (keputusan rencana 6): saluran di
# bawah 60 px tanpa label, dan GI yang kurang dari 24 px dari GI berlabel atau labelnya menimpa label GI lain tanpa
# label. Tiap benih tinggal satu label hasil (KTP, beralarm), jadi anggarannya nol (sebelumnya 73, terukur 63).
def test_peta_padat_menjaga_anggaran_tabrakan_label(win):
    per_seed = jumlah_tabrakan(win, "geo", crowded_geo, (0, 1, 4, 5, 6, 10))
    assert sum(per_seed.values()) == 0, per_seed


def test_skematik_padat_menjaga_anggaran_tabrakan_label(win):
    per_seed = jumlah_tabrakan(win, "skema", crowded_schematic, (0, 2, 5, 9, 10, 15))
    assert sum(per_seed.values()) <= 29, per_seed


@pytest.mark.parametrize("year", [2030, 2035])
def test_varian_lebih_padat_menambah_label_untuk_saluran_yang_beroperasi(win, year):
    win.state.set_year(year)
    pump()
    compute(win)
    got = chips(show(win, "skema"))
    assert ("line", "L-06") in got  # COD 2030
    assert (("line", "L-05") in got) == (year >= 2035)  # COD 2032


# ---------------------------------------------------------------- klik label
def test_klik_label_pada_skematik_memilih_elemennya(win):
    compute(win)
    view = show(win, "skema")
    for key in (("line", "L-08"), ("trafo", "T-02"), ("bus", "stg")):
        click_chip(view, key)
        assert win.doc.selection == key


def test_klik_label_pada_peta_memilih_elemennya(win):
    compute(win)
    view = show(win, "geo")
    for key in (("line", "L-08"), ("bus", "stg"), ("bus", "sg2")):  # label lokasi dua bus memilih bus teratasnya
        click_chip(view, key)
        assert win.doc.selection == key


def test_label_terpilih_ikut_ditandai(win):
    compute(win)
    win.doc.select("line", "L-08")
    pump()
    got = chips(show(win, "skema"))
    assert got[("line", "L-08")].selected and not got[("line", "L-01")].selected


# ---------------------------------------------------------------- hasil usang
def test_ubah_model_menyembunyikan_label_dan_kolom_serta_menampilkan_bilah(win):
    compute(win)
    win.state.set_table("bus")
    assert chips(show(win, "skema")) and not stale_bar(win, "skema")
    assert "r_vm" in cols(win)
    edit_load(win)
    assert win.state.pf_status() == "stale"
    assert "r_vm" not in cols(win) and "disembunyikan" in win.table.note.text()
    assert chips(show(win, "skema")) == {} and stale_bar(win, "skema") and win.diagram.rbar.text.text() == STALE_TEXT
    assert chips(show(win, "geo")) == {} and stale_bar(win, "geo") and win.map.rbar.text.text() == STALE_TEXT


def test_tombol_hitung_ulang_pada_bilah_memulihkan_label_kolom_dan_menyembunyikan_bilah(win):
    compute(win)
    edit_load(win)
    view = show(win, "skema")
    assert chips(view) == {} and stale_bar(win, "skema")
    click(win.diagram.rbar.run)
    assert win.state.pf_status() == "fresh"
    assert chips(view) and not stale_bar(win, "skema")
    assert not stale_bar(win, "geo") and chips(show(win, "geo"))
    win.state.set_table("bus")
    assert "r_vm" in cols(win)


def test_label_baru_mengikuti_model_yang_disunting(win):
    compute(win)
    before = chips(show(win, "skema"))[("line", "L-08")].text
    edit_load(win, "100")  # beban D-01 turun dari 303 MW: aliran dan pembebanan berubah, tetapi hanya setelah dihitung ulang
    compute(win)
    after = chips(show(win, "skema"))[("line", "L-08")].text
    assert after != before


def test_undo_memulihkan_hasil_yang_usang(win):
    compute(win)
    edit_load(win)
    view = show(win, "skema")
    assert chips(view) == {}
    assert win.doc.undo()
    pump()
    assert win.state.pf_status() == "fresh" and chips(view) and not win.diagram.rbar.isVisibleTo(win.diagram)


def test_menggeser_bus_tidak_membuat_hasil_usang_dan_label_ikut_pindah(win):
    compute(win)
    view = show(win, "skema")
    y0 = chips(view)[("bus", "ktp")].pos().y()
    assert win.doc.move_bus("ktp", win.doc.net.get("bus", "ktp").x, win.doc.net.get("bus", "ktp").y + 60)
    pump()
    assert win.state.pf_status() == "fresh" and not win.diagram.rbar.isVisibleTo(win.diagram)
    got = chips(view)
    assert ("bus", "ktp") in got and got[("bus", "ktp")].pos().y() > y0 + 30  # label mengikuti bar yang digeser


def test_mengganti_nama_bus_membuat_hasil_usang_karena_nama_tampil_pada_label(win):
    compute(win)
    assert win.doc.edit_field("bus", "stg", "nm", "Nama", "GI Sintang Baru", True)
    pump()
    assert win.state.pf_status() == "stale"


def test_ganti_varian_atau_tingkat_beban_membuat_hasil_usang_dan_hitung_ulang_memulihkan(win):
    compute(win)
    view = show(win, "skema")
    win.state.set_pf_level(0.8)
    pump()
    assert win.state.pf_status() == "stale" and chips(view) == {}
    compute(win)
    low = chips(view)[("line", "L-08")].text
    win.state.set_pf_level(1.0)
    compute(win)
    assert chips(view)[("line", "L-08")].text != low  # beban 80 % dan 100 % memberi aliran berbeda
    win.state.set_year(2030)
    pump()
    assert win.state.pf_status() == "stale" and chips(view) == {}
    assert win.diagram.rbar.isVisibleTo(win.diagram)


def test_bilah_usang_tidak_tampil_bila_lapisan_hasil_dimatikan(win):
    compute(win)
    edit_load(win)
    assert win.diagram.rbar.isVisibleTo(win.diagram)
    click(win.diagram.pill_result)
    assert not win.diagram.rbar.isVisibleTo(win.diagram) and not win.map.rbar.isVisibleTo(win.map)
    click(win.diagram.pill_result)
    assert win.diagram.rbar.isVisibleTo(win.diagram)


# ---------------------------------------------------------------- tabel data
def table_cell(win, ident, key):
    m = win.table.table._model
    row = next(i for i, e in enumerate(m.rows) if e.id == ident)
    col = next(i for i, c in enumerate(m.cols) if c.key == key)
    return m.index(row, col), m


def test_tabel_bus_memuat_kolom_tegangan_dan_sudut_sebelum_status(win):
    open_table(win, "bus")
    assert "r_vm" not in cols(win)  # sebelum dihitung tabel apa adanya
    compute(win)
    keys = cols(win)
    assert keys[-3:] == ["r_vm", "r_va", "st"]
    idx, m = table_cell(win, "stg", "r_vm")
    assert idx.data() == "▲ 0,904" and idx.data(ROLE_TONE) == "caution"
    assert table_cell(win, "stg", "r_va")[0].data() == "−14,8" and table_cell(win, "pnk", "r_vm")[0].data() == "1,010"  # R trafo tipikal 0,3 % (spec §18.2)
    assert [c.header for c in m.cols if c.key in ("r_vm", "r_va")] == ["V pu", "Sudut °"]  # judul kolom digambar sendiri oleh tajuk tabel


def test_tabel_saluran_trafo_dan_pembangkit_memuat_kolom_hasilnya(win):
    compute(win)
    expect = {  # R trafo tipikal 0,3 % (spec §18.2)
        "line": (("L-08", "r_p", "→ 115,9"), ("L-08", "r_ld", "53,1"), ("L-05", "r_p", "–"), ("L-01", "r_p", "← 80,5")),
        "trafo": (("T-02", "r_p", "→ 116,1"), ("T-02", "r_ld", "46,7")),
        "gen": (("G-09", "r_p", "169,5"), ("G-09", "r_q", "−11,4"), ("G-10", "r_p", "–")),
    }
    for kind, cells in expect.items():
        open_table(win, kind)
        for ident, key, text in cells:
            assert table_cell(win, ident, key)[0].data() == text, (kind, ident, key)


def test_kolom_hasil_tidak_dapat_disunting(win):
    compute(win)
    for kind, key in (("bus", "r_vm"), ("line", "r_ld"), ("gen", "r_q")):
        open_table(win, kind)
        idx, m = table_cell(win, m_first(win), key)
        assert not (m.flags(idx) & Qt.ItemFlag.ItemIsEditable)


def m_first(win):
    return win.table.table._model.rows[0].id


def test_urut_menurut_kolom_hasil_memakai_angka_dan_turun_naik(win):
    compute(win)
    open_table(win, "bus")
    win.state.sort_by("r_vm")
    pump()
    rows = [e.id for e in win.table.table._model.rows]
    assert rows[0] == "stg" and rows[1] == "smb"  # 0,904 lalu 0,952 terendah
    win.state.sort_by("r_vm")
    pump()
    assert win.table.table._model.rows[-1].id == "stg"  # klik kedua membalik urutan
    open_table(win, "line")
    win.state.sort_by("r_ld")
    pump()
    rows = [e.id for e in win.table.table._model.rows]
    assert rows[:2] == ["L-05", "L-06"]  # saluran yang belum beroperasi tanpa hasil dibaca nol, jadi mendahului pada urutan naik
    ordered = rows[2:]
    assert ordered == ["L-07", "L-03", "L-01", "L-02", "L-04", "L-08"]  # menurut persentase pembebanan naik: 11, 14, 32, 33, 44, 53
    loads = [float(table_cell(win, i, "r_ld")[0].data().replace(",", ".")) for i in ordered]
    assert loads == sorted(loads)  # urutan memakai angka, bukan teks


def test_urut_menurut_kolom_hasil_yang_hilang_kembali_ke_kolom_pertama_tanpa_galat(win):
    compute(win)
    open_table(win, "bus")
    win.state.sort_by("r_vm")
    pump()
    edit_load(win)  # hasil usang: kolom hilang
    assert "r_vm" not in cols(win)
    assert [e.id for e in win.table.table._model.rows][:3] == sorted(e.id for e in win.table.table._model.rows)[:3]


def test_catatan_tabel_menjelaskan_asal_kolom_hasil(win):
    open_table(win, "bus")
    assert "Kolom V dan Sudut" not in win.table.note.text()
    compute(win)
    assert "Kolom V dan Sudut berasal dari hasil aliran daya beban 100 % dan tidak dapat disunting." in win.table.note.text()
    open_table(win, "load")
    assert "hasil aliran daya" not in win.table.note.text()  # tabel beban tidak punya kolom hasil


# ---------------------------------------------------------------- tema gelap dan gambar
def test_semua_tampilan_tergambar_dengan_hasil_pada_tema_gelap_dan_terang(win):
    compute(win)
    for name in ("dark", "light"):
        theme.set(name)
        pump()
        for v in ("skema", "geo", "tabel"):
            win.state.set_view(v)
            pump()
            img = win.grab().toImage()
            assert not img.isNull() and img.width() >= MIN_W
    theme.set("light")


def test_label_hasil_mengubah_gambar_kanvas(win):
    show(win, "skema")
    before = win.diagram.view.viewport().grab().toImage()
    compute(win)
    after = win.diagram.view.viewport().grab().toImage()
    assert before != after
    click(win.diagram.pill_result)
    assert win.diagram.view.viewport().grab().toImage() == before  # mematikan lapisan mengembalikan gambar semula


# ---------------------------------------------------------------- bilah judul kanvas
def test_kontrol_bilah_judul_tidak_saling_menimpa_pada_lebar_minimum(win):
    win.resize(MIN_W, MIN_H)
    pump()
    for pane, view_name, pill_texts in ((win.diagram, "skema", {"Label", "Rencana", "Hasil"}), (win.map, "geo", {"Rencana", "Hasil"})):
        show(win, view_name)
        bar = pane.bar
        ctrls = [w for w in bar.findChildren(QWidget) if isinstance(w, (LayerPill, IconButton, TextButton))]
        assert pill_texts <= {p.accessibleName() for p in ctrls if isinstance(p, LayerPill)}
        rects = [QRect(w.mapTo(bar, QPoint(0, 0)), w.size()) for w in ctrls]
        for i, a in enumerate(rects):
            assert bar.rect().contains(a), f"kontrol ke-{i} keluar dari bilah"
            assert all(not a.intersects(b) for b in rects[i + 1 :]), f"kontrol ke-{i} menimpa kontrol lain"
        assert pane.note.is_cut()  # keterangan yang mengalah, bukan kontrol


def test_keterangan_varian_pada_skematik_hilang_bila_sempit_dan_tampil_utuh_bila_lega(win):
    win.resize(MIN_W, MIN_H)
    pump()
    show(win, "skema")
    assert win.diagram.note.is_cut() and win.diagram.note.text() == "Varian 2026 Eksisting"
    win.resize(1440, 900)
    pump()
    assert not win.diagram.note.is_cut()


class FakeToolTip:
    """Pengganti QToolTip yang mencatat panggilan: tooltip asli menutup dengan tunda sehingga isVisible() tidak andal."""

    shown: list = []
    hidden = 0

    @classmethod
    def showText(cls, pos, text, widget=None):  # noqa: N802 (nama Qt)
        cls.shown.append((text, widget))

    @classmethod
    def hideText(cls):  # noqa: N802
        cls.hidden += 1


def test_elided_memotong_atau_menyembunyikan_keterangan_dan_menyediakan_tooltip(qapp_session, monkeypatch):
    import nusagrid.ui.widgets as widgets

    FakeToolTip.shown, FakeToolTip.hidden = [], 0
    monkeypatch.setattr(widgets, "QToolTip", FakeToolTip)
    txt = "Varian 2026 Eksisting, lokasi GI ilustrasi, bar = bauran pembangkit"
    blank = Elided("", sans(12, 400), "ink-muted")
    blank.resize(80, 17)
    cut, drop = Elided(txt, sans(12, 400), "ink-muted"), Elided(txt, sans(12, 400), "ink-muted", drop=True)
    for w in (cut, drop):
        w.resize(80, 17)
        assert w.is_cut() and w.text() == txt
    assert cut.grab().toImage() != blank.grab().toImage()  # dipotong: sebagian teks tetap tergambar
    assert drop.grab().toImage() == blank.grab().toImage()  # drop: tidak ada yang tergambar
    for w in (cut, drop):
        w.resize(600, 17)
        assert not w.is_cut() and w.grab().toImage() != blank.grab().toImage()
    cut.resize(80, 17)
    cut.show()
    QApplication.sendEvent(cut, QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 5), cut.mapToGlobal(QPoint(5, 5))))
    assert FakeToolTip.shown == [(txt, cut)]  # teks yang terpotong tampil utuh pada tooltip
    cut.resize(600, 17)
    QApplication.sendEvent(cut, QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 5), cut.mapToGlobal(QPoint(5, 5))))
    assert FakeToolTip.shown == [(txt, cut)] and FakeToolTip.hidden >= 1  # utuh: tidak ada tooltip baru, yang lama disembunyikan
    cut.setToolTip("Penjelasan sendiri")
    cut.resize(80, 17)
    before = len(FakeToolTip.shown)
    QApplication.sendEvent(cut, QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 5), cut.mapToGlobal(QPoint(5, 5))))
    assert len(FakeToolTip.shown) == before  # tooltip yang ditetapkan sendiri tidak ditimpa teks keterangan
    cut.close()


# ---------------------------------------------------------------- penempat label
class Stub(QGraphicsRectItem):
    """Butir persegi yang melapor ruang pakainya, seperti teks atau simbol pada kanvas."""

    def __init__(self, x, y, w, h):
        super().__init__(0, 0, w, h)
        self.setPos(x, y)

    def occupied_rect(self):
        return QRectF(self.pos().x(), self.pos().y(), self.rect().width(), self.rect().height())


@pytest.fixture
def scene(qapp_session):
    return QGraphicsScene()


def test_denda_nol_bila_bebas_dengan_jarak_aman_dan_membesar_menurut_luas_tumpang_tindih(scene):
    scene.addItem(Stub(100, 100, 50, 20))
    occ = Occupancy(scene)
    assert occ.penalty(QRectF(0, 0, 40, 20)) == 0.0
    assert occ.penalty(QRectF(152.5, 100, 40, 20)) == 0.0  # 2,5 px dari tepi: di luar jarak aman 2 px
    assert occ.penalty(QRectF(151.5, 100, 40, 20)) > 0.0  # menyentuh jarak aman
    assert occ.penalty(QRectF(110, 100, 40, 20)) > occ.penalty(QRectF(140, 100, 40, 20)) > 0.0
    assert occ.hits(QRectF(110, 100, 40, 20)) == 1 and occ.hits(QRectF(0, 0, 40, 20)) == 0


def test_tumpang_tindih_sekecil_apa_pun_dihitung_paling_sedikit_satu_piksel_persegi(scene):
    scene.addItem(Stub(100, 100, 50, 20))
    occ = Occupancy(scene)
    sudut = QRectF(151.95, 121.95, 40, 20)  # hanya sudut jarak aman yang tersentuh, seluas 0,0025 px persegi
    assert occ.penalty(sudut) == 1.0 and occ.hits(sudut) == 1


def test_garis_dihitung_bila_diminta_dan_dendanya_tetap(scene):
    scene.addItem(SegmentItem([(0, 110), (300, 110)], 2.0, "#000000"))
    occ = Occupancy(scene)
    r = QRectF(100, 100, 40, 20)
    assert occ.penalty(r, wires=False) == 0.0
    assert occ.penalty(r, wires=True) == Occupancy.WIRE_COST
    assert occ.penalty(QRectF(100, 200, 40, 20), wires=True) == 0.0  # jauh dari garis


def test_search_memilih_calon_bebas_pertama_dan_tidak_mencatat_ruang(scene):
    scene.addItem(Stub(95, 95, 60, 30))
    occ = Occupancy(scene)
    cands = [(100, 100, True), (200, 100, True), (300, 100, True)]
    assert occ.search(cands, 40, 20) == (200, 100, 0.0)
    assert occ.search(cands, 40, 20) == (200, 100, 0.0)  # tidak mencatat, hasilnya sama


def test_place_mencatat_ruang_sehingga_label_berikutnya_menghindarinya(scene):
    occ = Occupancy(scene)
    cands = [(100, 100, True), (200, 100, True)]
    assert occ.place(cands, 40, 20) == (100, 100)
    assert occ.place(cands, 40, 20) == (200, 100)  # tempat pertama sudah dipakai
    x, y = occ.place(cands, 40, 20)  # keduanya terpakai: tetap kembali dengan salah satu calon, tidak gagal
    assert (x, y) in ((100, 100), (200, 100))


def test_bila_semua_calon_penuh_dipilih_yang_tumpang_tindihnya_paling_kecil(scene):
    scene.addItem(Stub(95, 95, 50, 30))  # menutup calon pertama hampir seluruhnya
    scene.addItem(Stub(235, 95, 10, 30))  # menyentuh calon kedua sedikit
    occ = Occupancy(scene)
    x, y, pen = occ.search([(100, 100, True), (210, 100, True)], 30, 20)
    assert (x, y) == (210, 100) and pen > 0.0


def test_seri_dimenangkan_calon_yang_ditulis_lebih_dulu(scene):
    scene.addItem(Stub(0, 0, 400, 300))  # semua calon sama-sama menimpa seluas label
    occ = Occupancy(scene)
    x, y, _pen = occ.search([(50, 50, True), (150, 50, True), (250, 50, True)], 40, 20)
    assert (x, y) == (50, 50)


def test_calon_di_luar_batas_digeser_masuk(scene):
    occ = Occupancy(scene)
    bounds = QRectF(0, 0, 100, 50)
    assert occ.search([(-30, -10, True)], 40, 20, bounds)[:2] == (0, 0)
    assert occ.search([(90, 45, True)], 40, 20, bounds)[:2] == (60, 30)


def test_garis_dihindari_hanya_oleh_calon_yang_memintanya(scene):
    scene.addItem(SegmentItem([(0, 110), (300, 110)], 2.0, "#000000"))
    occ = Occupancy(scene)
    on_wire, beside = (100, 100, False), (100, 130, True)
    assert occ.search([on_wire], 40, 20)[2] == 0.0  # label sengaja diletakkan pada garis
    assert occ.search([(100, 100, True), beside], 40, 20)[:2] == (100, 130)  # calon yang menghindari garis dilewati


def test_butir_tanpa_ruang_terlapor_diabaikan(scene):
    scene.addItem(QGraphicsRectItem(100, 100, 50, 20))  # tidak punya occupied_rect dan bukan garis
    occ = Occupancy(scene)
    assert occ.penalty(QRectF(100, 100, 40, 20)) == 0.0


# ---------------------------------------------------------------- ingatan penempatan dan pemotongan awal
@pytest.fixture
def ingatan_kosong(monkeypatch):
    """Ingatan penempatan dikosongkan dulu supaya hitungan pemanggilan tidak terpengaruh tes lain."""
    monkeypatch.setattr(Occupancy, "_memo", {})


def hitung_penalty(monkeypatch):
    """Pasang penghitung pada `Occupancy.penalty`; hasilnya kamus dengan kunci "n" (jumlah pemanggilan)."""
    asli = Occupancy.penalty
    jumlah = {"n": 0}

    def penalty(self, *a, **k):
        jumlah["n"] += 1
        return asli(self, *a, **k)

    monkeypatch.setattr(Occupancy, "penalty", penalty)
    return jumlah


def penalty_bruto(occ, rect, wires=True):
    """Denda yang sama dihitung langsung dari semua butir: tanpa indeks kisi, pra-pemeriksaan kotak, atau pemotongan."""
    r = rect.adjusted(-occ.MARGIN, -occ.MARGIN, occ.MARGIN, occ.MARGIN)
    total = 0.0
    for box_, path in occ._items:
        if path is None:
            if box_.intersects(r):
                i = box_.intersected(r)
                total += max(i.width() * i.height(), 1.0)
        elif wires and path.intersects(r):
            total += occ.WIRE_COST
    return total


def search_bruto(occ, cands, w, h, bounds=None):
    """Aturan pencarian yang sama tanpa pemotongan dan tanpa ingatan, dengan denda bruto."""
    best = None
    for x, y, wires in cands:
        if bounds is not None:
            x = max(bounds.left(), min(x, bounds.right() - w))
            y = max(bounds.top(), min(y, bounds.bottom() - h))
        pen = penalty_bruto(occ, QRectF(x, y, w, h), wires)
        if best is None or pen < best[2]:
            best = (x, y, pen)
        if pen == 0.0:
            break
    return best


def adegan_acak(scene, seed):
    """Persegi dan garis tegak atau mendatar pada koordinat bulat: luas dan jumlahnya tepat, sentuhan tepi sering terjadi."""
    r = random.Random(seed).random
    for _ in range(16):
        scene.addItem(Stub(int(r() * 90), int(r() * 60), 6 + int(r() * 40), 6 + int(r() * 18)))
    for _ in range(7):
        a, b, n = int(r() * 90), int(r() * 60), 10 + int(r() * 60)
        pts = [(a, b), (a + n, b)] if r() < 0.5 else [(a, b), (a, b + n)]
        scene.addItem(SegmentItem(pts, 2.0, "#000000"))


def calon_acak(seed, jumlah=24):
    r = random.Random(seed).random
    return [(int(r() * 110), int(r() * 80), r() < 0.7) for _ in range(jumlah)]


@pytest.mark.parametrize("seed", range(6))
def test_penalty_sama_dengan_hitungan_bruto_termasuk_sentuhan_tepat_pada_tepi_garis(scene, seed):
    adegan_acak(scene, seed)
    occ = Occupancy(scene)
    w, h = 24, 12
    rects = [QRectF(x, y, w, h) for x, y, _ in calon_acak(seed + 100, 60)]
    for _box, path in occ._items:  # persegi yang tepat menyentuh jarak aman tiap tepi kotak goresan
        if path is None:
            continue
        box_, m = path.boundingRect(), occ.MARGIN
        rects += [
            QRectF(box_.left() + 3, box_.top() - m - h, w, h),
            QRectF(box_.left() + 3, box_.bottom() + m, w, h),
            QRectF(box_.left() - m - w, box_.top() + 1, w, h),
            QRectF(box_.right() + m, box_.top() + 1, w, h),
        ]
    for rect in rects:
        for wires in (True, False):
            assert occ.penalty(rect, wires) == pytest.approx(penalty_bruto(occ, rect, wires), abs=1e-6), (rect, wires)
            assert occ.hits(rect, wires) == sum(
                1 for b, p in occ._items if (b.intersects(rect.adjusted(-2, -2, 2, 2)) if p is None else wires and p.intersects(rect.adjusted(-2, -2, 2, 2)))
            )


def test_penalty_dengan_batas_berhenti_lebih_awal_tetapi_tetap_tidak_di_bawah_batas(scene):
    scene.addItem(Stub(100, 100, 50, 20))
    scene.addItem(Stub(120, 100, 50, 20))
    occ = Occupancy(scene)
    r = QRectF(110, 100, 40, 20)
    penuh = occ.penalty(r)
    assert penuh > 0.0
    assert occ.penalty(r, limit=penuh + 1.0) == penuh  # batas tidak tercapai: hasil lengkap
    potong = occ.penalty(r, limit=1.0)
    assert 1.0 <= potong <= penuh  # batas tercapai: berhenti, tidak kurang dari batas


@pytest.mark.parametrize("seed", range(8))
def test_search_sama_dengan_pencarian_bruto_dengan_dan_tanpa_ingatan(scene, ingatan_kosong, monkeypatch, seed):
    adegan_acak(scene, seed)
    occ = Occupancy(scene)
    bounds = QRectF(0, 0, 120, 90)
    for k in range(6):
        cands = calon_acak(seed * 10 + k)
        w, h = 20 + 4 * k, 10 + 2 * (k % 3)
        for pakai_batas in (None, bounds):
            monkeypatch.setattr(Occupancy, "MEMO_MAX", 0)
            tanpa = occ.search(cands, w, h, pakai_batas)
            monkeypatch.setattr(Occupancy, "MEMO_MAX", 20000)
            dengan, ulang = occ.search(cands, w, h, pakai_batas), occ.search(cands, w, h, pakai_batas)
            assert tanpa == dengan == ulang == search_bruto(occ, cands, w, h, pakai_batas), (seed, k)


def test_search_meneruskan_denda_terbaik_sejauh_ini_sebagai_batas_ke_penalty(scene, monkeypatch):
    scene.addItem(Stub(0, 0, 400, 300))  # semua calon tumpang tindih; makin ke kanan makin sedikit
    occ = Occupancy(scene)
    batas = []
    asli = Occupancy.penalty

    def penalty(self, rect, wires=True, limit=float("inf")):
        batas.append(limit)
        return asli(self, rect, wires, limit)

    monkeypatch.setattr(Occupancy, "penalty", penalty)
    monkeypatch.setattr(Occupancy, "MEMO_MAX", 0)
    x, y, pen = occ.search([(50, 50, True), (350, 50, True), (380, 50, True), (390, 50, True)], 40, 20)
    assert (x, y, pen) == (390, 50, 12 * 24)
    assert batas == [float("inf"), 44 * 24, 44 * 24, 22 * 24]  # calon pertama tanpa batas, lalu terbaik sejauh ini


def test_ingatan_memakai_hasil_lama_untuk_isi_dan_permintaan_yang_sama(scene, ingatan_kosong, monkeypatch):
    scene.addItem(Stub(95, 95, 60, 30))
    cands = [(100, 100, True), (200, 100, True)]
    pertama = Occupancy(scene).search(cands, 40, 20)
    jumlah = hitung_penalty(monkeypatch)
    lain = QGraphicsScene()  # butir yang sama pada kanvas lain: diingat menurut isinya, bukan menurut objeknya
    lain.addItem(Stub(95, 95, 60, 30))
    assert Occupancy(lain).search(cands, 40, 20) == pertama == (200, 100, 0.0)
    assert jumlah["n"] == 0


def test_ingatan_tidak_dipakai_bila_letak_butir_berubah_walau_jumlahnya_sama(scene, ingatan_kosong):
    cands = [(100, 100, True), (200, 100, True)]
    scene.addItem(Stub(95, 95, 60, 30))  # menutup calon pertama
    menutup = Occupancy(scene).search(cands, 40, 20)
    lain = QGraphicsScene()
    lain.addItem(Stub(500, 500, 60, 30))  # jauh dari kedua calon
    assert menutup[:2] == (200, 100) and Occupancy(lain).search(cands, 40, 20)[:2] == (100, 100)


def test_ingatan_membedakan_garis_yang_kotak_pembatasnya_sama_tetapi_arahnya_lain(scene, ingatan_kosong):
    cands = [(140, 20, True), (300, 300, True)]  # calon pertama dilewati garis menurun-ke-kiri, bukan garis menurun-ke-kanan
    scene.addItem(SegmentItem([(0, 0), (200, 200)], 2.0, "#000000"))
    lain = QGraphicsScene()
    lain.addItem(SegmentItem([(0, 200), (200, 0)], 2.0, "#000000"))
    assert Occupancy(scene).search(cands, 40, 20) == (140, 20, 0.0)
    assert Occupancy(lain).search(cands, 40, 20)[:2] == (300, 300)


def test_ingatan_membedakan_calon_ukuran_dan_batas_pada_isi_yang_sama(scene, ingatan_kosong):
    scene.addItem(Stub(95, 95, 60, 30))  # menutup calon pada x = 100
    scene.addItem(Stub(250, 95, 20, 30))  # menutup label selebar 60 pada x = 200, bukan yang selebar 40
    occ = Occupancy(scene)
    cands = [(100, 100, True), (200, 100, True)]
    assert occ.search(cands, 40, 20) == (200, 100, 0.0)
    assert occ.search([(100, 100, True), (300, 100, True)], 40, 20)[:2] == (300, 100)  # calon lain
    assert occ.search(cands, 60, 20)[2] > 0.0  # ukuran lain
    luar = [(-30, -10, True)]
    assert occ.search(luar, 40, 20) == (-30, -10, 0.0)
    assert occ.search(luar, 40, 20, QRectF(0, 0, 100, 50)) == (0, 0, 0.0)  # batas lain


def test_ingatan_berubah_setelah_label_dicatat_sehingga_permintaan_sama_dijawab_lain(scene, ingatan_kosong):
    occ = Occupancy(scene)
    cands = [(100, 100, True), (200, 100, True)]
    sebelum = occ.search(cands, 40, 20)
    occ.claim(QRectF(100, 100, 40, 20))
    assert sebelum[:2] == (100, 100) and occ.search(cands, 40, 20)[:2] == (200, 100)


def test_ingatan_dibatasi_jumlahnya_dan_dapat_dimatikan(scene, ingatan_kosong, monkeypatch):
    occ = Occupancy(scene)
    monkeypatch.setattr(Occupancy, "MEMO_MAX", 3)
    for k in range(10):
        occ.search([(10 * k, 10, True)], 40, 20)
        assert len(Occupancy._memo) <= 3
    assert Occupancy._memo
    monkeypatch.setattr(Occupancy, "MEMO_MAX", 0)
    Occupancy._memo.clear()
    jumlah = hitung_penalty(monkeypatch)
    occ.search([(5, 10, True)], 40, 20)
    occ.search([(5, 10, True)], 40, 20)
    assert Occupancy._memo == {} and jumlah["n"] == 2  # dimatikan: tidak menyimpan dan menghitung setiap kali


def test_sorot_pilihan_tidak_diperhitungkan_penempat_label(scene):
    r = QRectF(100, 100, 40, 20)
    scene.addItem(SegmentItem([(0, 110), (300, 110)], 9.0, "#000000", halo=True))
    assert Occupancy(scene).penalty(r) == 0.0
    lain = QGraphicsScene()
    lain.addItem(SegmentItem([(0, 110), (300, 110)], 9.0, "#000000"))
    assert Occupancy(lain).penalty(r) == Occupancy.WIRE_COST


def posisi_label(view):
    return {k: (round(c.occupied_rect().x(), 3), round(c.occupied_rect().y(), 3)) for k, c in chips(view).items()}


def test_memilih_elemen_tidak_menggeser_label_dan_tidak_menghitung_ulang_penempatan(win, monkeypatch):
    compute(win)
    jumlah = hitung_penalty(monkeypatch)
    for nama in ("skema", "geo"):
        view = show(win, nama)
        sebelum = posisi_label(view)
        assert sebelum
        jumlah["n"] = 0
        for kind, ident in (("line", "L-04"), ("trafo", "T-02"), ("bus", "stg"), ("line", "L-08")):
            win.state.select_el(kind, ident)
            pump()
            assert win.doc.selection == (kind, ident)
            assert posisi_label(view) == sebelum, (nama, kind, ident)
        assert jumlah["n"] == 0, nama


def test_ingatan_tidak_mengubah_posisi_label_pada_tata_letak_padat(win, monkeypatch):
    base = win.doc.net.clone()
    kasus = (("geo", crowded_geo, (0, 4)), ("skema", crowded_schematic, (2, 9)))
    hasil = {}
    for aktif in (True, False):
        monkeypatch.setattr(Occupancy, "MEMO_MAX", 20000 if aktif else 0)
        monkeypatch.setattr(Occupancy, "_memo", {})
        for nama, make, seeds in kasus:
            for seed in seeds:
                win.doc.replace_model(make(base, seed), "uji padat")
                pump()
                compute(win)
                hasil[(aktif, nama, seed)] = posisi_label(show_kalbar(win, nama))
    for nama, _make, seeds in kasus:
        for seed in seeds:
            assert hasil[(True, nama, seed)] == hasil[(False, nama, seed)] and hasil[(True, nama, seed)]


# ---------------------------------------------------------------- bagian Hasil aliran daya pada panel properti
def hasil_host(win):
    return win.right.prop._refs["result"]


def pilih(win, kind, ident):
    win.state.select_el(kind, ident)
    pump()
    assert win.doc.selection == (kind, ident) and win.state.rtab == "prop"
    return hasil_host(win)


def kartu(host):
    return [(r.label, r.value, r.unit, r.status, r.status_label, r.hint) for r in host.findChildren(Readout)]


def baris(host):
    return [(r.lbl.text(), r.value_w.text(), r.unit.text()) for r in host.findChildren(FieldRowW)]


def judul(host):
    return [x.text() for x in host.findChildren(Label) if x._role == "overline"]


def spanduk(host):
    return [(b.tone, b.text) for b in host.findChildren(Banner)]


def ov_detail(win, kind, ident):
    return Overlay(win.state.pf_result).detail(kind, win.doc.net.get(kind, ident))


def hitung_diam(win):
    """Hitung ulang tanpa berpindah ke tab Aliran daya, seperti ketika hasil berganti saat tab Properti tetap terbuka."""
    from nusagrid.engine import PowerFlowOptions, run_power_flow

    win.state.pf_result = run_power_flow(win.doc.net, win.doc.year, PowerFlowOptions(level=win.state.pf_level))
    win.state.changed.emit("pf")
    pump()


def test_sebelum_dihitung_panel_properti_tidak_memuat_bagian_hasil(win):
    for kind, ident in (("bus", "stg"), ("line", "L-08"), ("gen", "G-01")):
        host = pilih(win, kind, ident)
        assert host.layout().count() == 0 and judul(host) == [] and host.findChildren(Readout) == []


def test_setelah_dihitung_panel_properti_menampilkan_kartu_baris_dan_temuan_elemen_terpilih(win):
    compute(win)
    host = pilih(win, "bus", "stg")
    d = ov_detail(win, "bus", "stg")
    assert judul(host) == ["HASIL ALIRAN DAYA", "TEMUAN PERHITUNGAN (1)"]
    assert kartu(host) == [tuple(c) for c in d.cards] and baris(host) == [tuple(r) for r in d.rows]
    assert kartu(host)[0] == ("Tegangan", "0,904", "pu", "caution", "Waspada", "135,6 kV")
    (row,) = host.findChildren(IssueRow)
    assert row.findChildren(IssueHead)[0].accessibleName() == d.findings[0].msg  # bukan 'Buka ...': baris tidak menuju elemen lain


def test_bagian_hasil_mengikuti_jenis_elemen_yang_dipilih(win):
    compute(win)
    line = pilih(win, "line", "L-08")
    assert [k[0] for k in kartu(line)] == ["Aliran daya aktif", "Pembebanan"] and baris(line)[0][0] == "Daya reaktif, SGG ke SE1"
    gen = pilih(win, "gen", "G-01")
    assert [k[0] for k in kartu(gen)] == ["Daya aktif", "Daya reaktif"] and baris(gen)[0] == ("Faktor muat", "72", "%")
    bus = pilih(win, "bus", "pnk")
    assert [k[0] for k in kartu(bus)] == ["Tegangan", "Sudut"] and judul(bus) == ["HASIL ALIRAN DAYA"]  # tanpa temuan


def test_beban_dan_kapasitor_tidak_memiliki_bagian_hasil_baik_sah_maupun_usang(win):
    compute(win)
    for kind, ident in (("load", "D-01"), ("cap", "K-01")):
        assert pilih(win, kind, ident).layout().count() == 0
    edit_load(win)
    for kind, ident in (("load", "D-01"), ("cap", "K-01")):
        assert pilih(win, kind, ident).layout().count() == 0  # tidak ada pesan usang untuk jenis tanpa hasil


def test_elemen_tanpa_hasil_menampilkan_spanduk_dan_tanpa_kartu(win):
    compute(win)
    host = pilih(win, "gen", "G-10")  # BESS yang baru beroperasi 2027
    assert spanduk(host) == [("offline", "Pembangkit ini baru beroperasi pada 2027, jadi belum dihitung pada varian 2026.")]
    assert kartu(host) == [] and baris(host) == []


def test_hasil_usang_mengganti_bagian_hasil_dengan_pesan_dan_kembali_setelah_dihitung_ulang(win):
    compute(win)
    host = pilih(win, "bus", "stg")
    assert kartu(host)
    edit_load(win)
    assert win.state.pf_status() == "stale"
    host = hasil_host(win)
    assert spanduk(host) == [("caution", DETAIL_STALE_TEXT)] and kartu(host) == [] and judul(host) == ["HASIL ALIRAN DAYA"]
    compute(win)
    host = pilih(win, "bus", "stg")
    assert spanduk(host) == [] and kartu(host)


def test_varian_dan_tingkat_beban_yang_berubah_juga_membuat_bagian_hasil_usang(win):
    compute(win)
    host = pilih(win, "line", "L-08")
    assert kartu(host)
    win.state.set_pf_level(0.8)
    pump()
    assert spanduk(hasil_host(win)) == [("caution", DETAIL_STALE_TEXT)]
    win.state.set_pf_level(1.0)  # kembali ke tingkat semula: hasil lama sah lagi
    pump()
    assert kartu(hasil_host(win)) and spanduk(hasil_host(win)) == []
    win.state.set_year(2030)
    pump()
    assert spanduk(hasil_host(win)) == [("caution", DETAIL_STALE_TEXT)]


def test_bagian_hasil_mengikuti_kesegaran_bukan_kapsul_hasil_pada_kanvas(win):
    compute(win)
    win.state.toggle_result()  # kapsul Hasil hanya mengatur label pada kanvas
    host = pilih(win, "bus", "stg")
    assert kartu(host) and spanduk(host) == []


def test_ganti_pilihan_membangun_bagian_hasil_elemen_baru_dan_pilihan_kosong_tidak_menyisakan_apa_pun(win):
    compute(win)
    a = [k[1] for k in kartu(pilih(win, "bus", "stg"))]
    b = [k[1] for k in kartu(pilih(win, "bus", "pnk"))]
    assert a != b and a[0] == "0,904" and b[0] == "1,010"
    win.state.clear_selection()
    pump()
    assert win.right.prop._sig == "summary"  # ringkasan model, tanpa bagian hasil


def test_bagian_hasil_tidak_digambar_ulang_bila_isinya_sama(win):
    compute(win)
    host = pilih(win, "line", "L-08")
    sebelum = [host.layout().itemAt(i).widget() for i in range(host.layout().count())]
    for _ in range(3):
        win.right.prop.refresh()
        pump()
    sesudah = [host.layout().itemAt(i).widget() for i in range(host.layout().count())]
    assert sebelum and sesudah == sebelum and hasil_host(win) is host


def test_hasil_baru_mengganti_isi_tanpa_membangun_ulang_isian_properti(win):
    """Isian di atas bagian hasil tetap objek yang sama, sehingga ketikan yang belum disimpan tidak hilang."""
    compute(win)
    pilih(win, "bus", "stg")
    prop = win.right.prop
    nm = prop._refs["inputs"]["nm"]
    nm.setFocus()
    nm.setText("GI Sintang (sedang diketik)")
    edit_load(win)  # hasil menjadi usang saat isian masih berisi ketikan
    assert prop._refs["inputs"]["nm"] is nm and nm.text() == "GI Sintang (sedang diketik)"
    assert spanduk(hasil_host(win)) == [("caution", DETAIL_STALE_TEXT)]
    hitung_diam(win)
    assert prop._refs["inputs"]["nm"] is nm and nm.text() == "GI Sintang (sedang diketik)"
    assert kartu(hasil_host(win)) and spanduk(hasil_host(win)) == []


def test_temuan_pada_panel_properti_tidak_mengalihkan_pilihan_sedangkan_pada_tab_hasil_tetap(win):
    compute(win)
    win.doc.select("bus", "pnk")
    pump()
    issue = Issue("alarm", "PF08", "Defisit di KTP", "rincian", "bus", "ktp")
    mati = IssueRow(issue, win.doc, win.state, link=False)
    mati.findChildren(IssueHead)[0].click()
    pump()
    assert win.doc.selection == ("bus", "pnk")  # tidak menuju KTP
    hidup = IssueRow(issue, win.doc, win.state)
    tembus = Qt.WidgetAttribute.WA_TransparentForMouseEvents  # tanpa sorotan saat melayang dan tanpa klik
    assert mati.findChildren(IssueHead)[0].testAttribute(tembus) and not hidup.findChildren(IssueHead)[0].testAttribute(tembus)
    hidup.findChildren(IssueHead)[0].click()
    pump()
    assert win.doc.selection == ("bus", "ktp")
    for w in (mati, hidup):
        w.deleteLater()


def test_tema_gelap_tidak_membangun_ulang_bagian_hasil_dan_semua_widgetnya_menggambar_ulang(win):
    compute(win)
    host = pilih(win, "bus", "ktp")
    isi = [host.layout().itemAt(i).widget() for i in range(host.layout().count())]
    theme.toggle()
    pump()
    try:
        assert [host.layout().itemAt(i).widget() for i in range(host.layout().count())] == isi
        for w in host.findChildren(Readout) + host.findChildren(IssueRow):
            assert w.grab().toImage().width() > 0  # menggambar tanpa galat di tema gelap
    finally:
        theme.set("light")


def test_hasil_baru_tanpa_melewati_keadaan_usang_tetap_mengganti_isi_bagian_hasil(win):
    """Tingkat beban diganti lalu dihitung dalam satu putaran, sehingga panel tidak pernah melihat keadaan usang."""
    compute(win)
    host = pilih(win, "bus", "stg")
    lama = kartu(host)
    win.state.set_pf_level(0.8)
    hitung_diam(win)  # pump() baru berjalan sesudah kedua perubahan
    assert win.state.pf_status() == "fresh" and hasil_host(win) is host
    baru = ov_detail(win, "bus", "stg")
    assert kartu(host) == [tuple(c) for c in baru.cards] and kartu(host) != lama
    assert "80 %" in baru.note and baru.note in [x.text() for x in host.findChildren(Label)]  # catatan varian ikut diganti


def test_hasil_yang_dibuang_mengosongkan_bagian_hasil_dari_keadaan_sah_maupun_usang(win):
    compute(win)
    host = pilih(win, "bus", "stg")
    assert kartu(host)
    win.state.pf_result = None  # hasil dibuang, misalnya oleh perintah yang kelak ditambahkan
    win.state.changed.emit("pf")
    pump()
    assert win.state.pf_status() == "none" and host.layout().count() == 0
    compute(win)
    pilih(win, "bus", "stg")
    edit_load(win)
    assert spanduk(hasil_host(win)) == [("caution", DETAIL_STALE_TEXT)]  # usang: pesan tampil
    win.state.pf_result = None
    win.state.changed.emit("pf")
    pump()
    assert win.state.pf_status() == "none" and hasil_host(win).layout().count() == 0  # pesan usang ikut hilang


def test_memilih_kembali_elemen_yang_sama_setelah_pilihan_dikosongkan_menggambar_bagian_hasil_lagi(win):
    compute(win)
    pilih(win, "bus", "stg")
    win.state.clear_selection()
    pump()
    assert win.right.prop._sig == "summary"
    host = pilih(win, "bus", "stg")  # halaman dibangun ulang dengan isi hasil yang persis sama
    assert kartu(host) and judul(host) == ["HASIL ALIRAN DAYA", "TEMUAN PERHITUNGAN (1)"]


def test_clear_layout_melepas_widget_seketika_tanpa_menunggu_penghapusan_tertunda(win):
    host = QWidget()
    lay = QVBoxLayout(host)
    anak = [QLabel("a"), QLabel("b")]
    for w in anak:
        lay.addWidget(w)
    clear_layout(lay)  # tanpa pump: tidak boleh ada yang tersisa sebagai anak sampai penghapusan tertunda berjalan
    assert lay.count() == 0 and [w.parent() for w in anak] == [None, None] and host.findChildren(QLabel) == []
    pump()
    host.deleteLater()


def test_dua_kartu_bacaan_berdampingan_pada_baris_yang_sama(win):
    compute(win)
    host = pilih(win, "line", "L-08")
    kartu_w = host.findChildren(Readout)
    grid = kartu_w[0].parentWidget().layout()
    assert [grid.getItemPosition(grid.indexOf(w))[:2] for w in kartu_w] == [(0, 0), (0, 1)]


# ---------------------------------------------------------------- penanda titik gangguan
def fault_run(win, point):
    win.state.set_sc_mode("point")
    win.state.set_fault_point(point)
    win.state.run_fault()
    pump()


def markers(view):
    return [it for it in view.scene().items() if isinstance(it, FaultMarkerItem)]


def line_item(view, ident):
    return next(it for it in view.scene().items() if isinstance(it, PolyItem) and it.kind == "line" and it.ident == ident)


def distance(item, xy) -> float:
    return math.hypot(item.scenePos().x() - xy[0], item.scenePos().y() - xy[1])


def test_penanda_gangguan_skematik(win):
    fault_run(win, FaultPoint("line", "L-08", 50.0, 1))
    view = show(win, "skema")
    (mark,) = markers(view)
    pts = line_item(view, "L-08").pts
    assert distance(mark, point_at(pts, 0.5)[0]) < 2
    assert 3 < mark.zValue() < HANDLE_Z  # di atas label cabang, di bawah pegangan pilihan
    assert mark.paint_color() == theme.p["alarm-fill"]
    # posisi dihitung dari ujung a
    win.state.set_fault_pos(20.0)
    win.state.run_fault()
    pump()
    (mark,) = markers(view)
    assert distance(mark, point_at(line_item(view, "L-08").pts, 0.2)[0]) < 2
    # titik di bus: pada batang bus; klik pada penanda diteruskan ke bus di bawahnya
    fault_run(win, FaultPoint("bus", "pnk"))
    (mark,) = markers(view)
    b = win.doc.net.bus("pnk")
    assert distance(mark, (b.x + b.w / 2, b.y + 9)) < 2
    assert mark.acceptedMouseButtons() == Qt.MouseButton.NoButton
    win.state.set_fault_kind("1ph")  # hasil usang: penanda ikut hilang bersama label
    pump()
    assert markers(view) == []


def test_tanpa_penanda_di_mode_semua_bus(win):
    fault_run(win, FaultPoint("bus", "pnk"))
    view = show(win, "skema")
    assert len(markers(view)) == 1
    win.state.set_sc_mode("all")
    pump()
    assert markers(view) == []
    if available():
        win.state.run_short_circuit()
        pump()
        assert win.state.canvas_view() is not None and markers(view) == []
    assert markers(show(win, "geo")) == []
    win.state.set_sc_mode("point")
    win.state.set_study("pf")
    compute(win)
    assert markers(win.map.view) == []


# ---------------------------------------------------------------- jam terpilih deret waktu (retag di tempat)
def ts_run(win, view_name):
    """Hitung deret waktu satu hari model contoh di utas latar, tunggu selesai, lalu buka kanvas `view_name`."""
    import time as _time

    from PySide6.QtCore import QCoreApplication

    win.state.set_study("ts")
    pump()
    win.state.run_time_series()
    start = _time.perf_counter()
    while win.state.ts_running:
        QCoreApplication.processEvents()
        assert _time.perf_counter() - start < 30.0, "hitungan deret waktu tidak selesai"
        _time.sleep(0.002)
    pump()
    assert win.state.ts_result is not None and win.state.ts_status() == "fresh"
    return show(win, view_name)


def set_hour(win, row):
    win.state.set_ts_hour(row)
    pump()


def snap_labels(view):
    """Isi semua label hasil yang terlihat, warna saluran, dan keadaan batang bus atau titik GI: pembanding retag dengan
    bangun ulang penuh."""
    from nusagrid.ui.canvas import BusItem
    from nusagrid.ui.geomap import SiteNode

    out = {}
    for it in view.scene().items():
        if isinstance(it, ChipItem) and it.result:
            if it.isVisible():
                out[("chip", it.kind, it.ident)] = (it.text, it.tone, it.toolTip(), round(it.w, 3))
        elif isinstance(it, PolyItem) and it.kind == "line":
            out[("line", it.ident)] = it.color
        elif isinstance(it, BusItem):
            out[("bus", it.ident)] = (it.text, it.state)
        elif isinstance(it, SiteNode):
            out[("site", it.ident)] = it.sev
    return out


def site_labels(view):
    """Label kode GI (bukan hasil) pada peta: teksnya memuat tanda status."""
    return {(c.kind, c.ident): c.text for c in view.scene().items() if isinstance(c, ChipItem) and not c.result and c.kind == "bus"}


@pytest.mark.parametrize("view_name", ["skema", "geo"])
def test_retag_sama_dengan_bangun_ulang(win, view_name, monkeypatch):
    from nusagrid.engine.present_study import TsHourOverlay

    view = ts_run(win, view_name)
    set_hour(win, 5)  # terburuk -> per jam: bangun ulang sekali
    ov = win.state.canvas_view()
    assert isinstance(ov, TsHourOverlay) and ov.row == 5 and win.state.canvas_view() is ov  # disimpan selama jam sama
    before = chips(view)
    assert before and all("pu" in c.text or "%" in c.text for c in before.values())
    hour5 = snap_labels(view)
    calls = []
    monkeypatch.setattr(type(view), "rebuild", lambda self: calls.append(1))
    set_hour(win, 17)  # antarjam: retag di tempat, tanpa bangun ulang
    assert calls == []
    assert win.state.canvas_view().row == 17
    after = chips(view)
    assert set(after) == set(before) and all(after[k] is before[k] for k in after)  # butir yang sama
    retagged = snap_labels(view)
    assert retagged != hour5  # nilai jam 17 berbeda dari jam 5
    if view_name == "geo":
        retagged_sites = site_labels(view)
    monkeypatch.undo()
    view.rebuild()
    pump()
    assert snap_labels(view) == retagged
    if view_name == "geo":
        assert site_labels(view) == retagged_sites
    for c in chips(view).values():
        assert "jam" not in c.text and "→" not in c.text and "←" not in c.text  # satu jam: tanpa jumlah jam dan arah


def fail_buses(res, row, bus_ids, net):
    """Tandai jam `row` gagal untuk pulau berisi `bus_ids`: tegangan bus itu dan pembebanan cabang yang menyentuhnya
    kosong (NaN), seperti mesin deret waktu pada pulau yang tidak konvergen."""
    ids, hit = set(bus_ids), set()
    for i, b in enumerate(res.bus_ids):
        if b in ids:
            res.vm[row, i] = math.nan
    for j, key in enumerate(res.branch_keys):
        kind, ident = key.split(":")[:2]
        e = net.get(kind, ident)
        ends = {getattr(e, a, None) for a in ("a", "b", "hv", "mv", "lv")}
        if ends & ids:
            res.loading[row, j] = math.nan
            hit.add((kind, ident))
    res.ok[row] = False
    return hit


@pytest.mark.parametrize("view_name", ["skema", "geo"])
def test_retag_jam_gagal_sembunyikan(win, view_name):
    view = ts_run(win, view_name)
    res, net = win.state.ts_result, win.doc.net
    gone_bus = "pnk"
    b = net.bus(gone_bus)
    island = {x.id for x in net.buses if x.site == b.site} if view_name == "geo" else {gone_bus}
    gone = fail_buses(res, 9, island, net)
    set_hour(win, 8)
    all_chips = chips(view)
    key = ("bus", gone_bus) if view_name == "skema" else next(k for k in all_chips if k[0] == "bus" and net.bus(k[1]).site == b.site)
    assert all_chips[key].isVisible()
    set_hour(win, 9)  # retag ke jam gagal: label pulau itu disembunyikan, yang lain tetap
    now = chips(view)
    assert now[key] is all_chips[key] and not now[key].isVisible()
    assert all(not c.isVisible() for k, c in now.items() if k in gone)
    others = [c for k, c in now.items() if k != key and k not in gone]
    assert others and all(c.isVisible() for c in others)
    set_hour(win, 10)  # kembali ke jam normal: terlihat lagi
    assert chips(view)[key] is all_chips[key] and all_chips[key].isVisible()
    assert all(c.isVisible() for c in chips(view).values())


@pytest.mark.parametrize("view_name", ["skema", "geo"])
def test_retag_setelah_bangun_ulang_di_jam_gagal(win, view_name):
    """Bangun ulang di jam gagal tidak punya label untuk pulau itu: jam normal berikutnya membangun ulang lagi."""
    view = ts_run(win, view_name)
    res, net = win.state.ts_result, win.doc.net
    fail_buses(res, 3, {x.id for x in net.buses if x.site == net.bus("pnk").site}, net)
    set_hour(win, 3)
    n_fail = len([c for c in chips(view).values() if c.isVisible()])
    set_hour(win, 4)
    assert len([c for c in chips(view).values() if c.isVisible()]) > n_fail


def test_kembali_ke_terburuk_bangun_ulang(win):
    from nusagrid.engine.present_study import TsHourOverlay, TsOverlay

    view = ts_run(win, "skema")
    worst = {k: c.text for k, c in chips(view).items()}
    seen = []
    win.state.changed.connect(seen.append)
    win.state.set_ts_hour(5)
    win.state.set_ts_hour(6)
    win.state.set_ts_hour(6)  # sama: tanpa sinyal
    win.state.set_ts_hour(None)
    assert seen == ["study", "ts_hour", "study"]
    pump()
    assert win.state.ts_hour is None and isinstance(win.state.canvas_view(), TsOverlay)
    assert not isinstance(win.state.canvas_view(), TsHourOverlay)
    assert {k: c.text for k, c in chips(view).items()} == worst


def test_ts_hour_reset_hasil_baru(win):
    ts_run(win, "skema")
    set_hour(win, 7)
    assert win.state.ts_hour == 7
    old = win.state.ts_result
    ts_run(win, "skema")
    assert win.state.ts_result is not old and win.state.ts_hour is None


@pytest.mark.parametrize("view_name", ["skema", "geo"])
def test_retag_tooltip_dibentuk_saat_diminta(win, view_name):
    """Retag ke jam lain tidak membentuk ribuan tooltip: label menyimpan pembentuknya, dan peristiwa tooltip pada
    viewport membentuk tooltip label di bawah kursor sebelum adegan membacanya."""
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QApplication

    view = ts_run(win, view_name)
    set_hour(win, 5)
    set_hour(win, 11)
    visible = [c for c in chips(view).values() if c.isVisible()]
    assert visible and all(c._tip_fn is not None for c in visible)
    chip = visible[0]
    pos = view.mapFromScene(chip.sceneBoundingRect().center())
    QApplication.sendEvent(view.viewport(), QHelpEvent(QEvent.Type.ToolTip, pos, view.viewport().mapToGlobal(pos)))
    assert chip._tip_fn is None and "11:00" in super(type(chip), chip).toolTip()
    other = visible[-1]
    assert other is chip or other._tip_fn is not None
    assert "11:00" in other.toolTip() and other._tip_fn is None

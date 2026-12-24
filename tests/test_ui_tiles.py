"""Lapisan ubin di peta: di atas peta dasar, ubin induk sambil menunggu, opasitas, atribusi, dan pesan status.

Tanpa internet dan tanpa registri: MBTiles kecil dibuat di tes, server ubin lokal dari test_tile_fetch, cache ubin di
tmp_path (fixture ``tile_cache_env``), pengaturan pengguna berkas INI sementara (conftest).
"""
import math
import os

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QFontMetricsF
from PySide6.QtWidgets import QLineEdit

from conftest import pump
from nusagrid.core import basemap, excel_io
from nusagrid.core.tile_store import TileCache
from nusagrid.core.tiles import OSM_REJECT, tile_rect
from nusagrid.ui.file_actions import user_settings
from nusagrid.ui.resources import sans
from nusagrid.ui.tile_layer import TILE_Z, TileLayerItem
from nusagrid.ui.tile_settings import TileDialog, TileSettings, cache_path, load_tile_settings, save_tile_settings
from test_tile_fetch import make_mbtiles, red_mbtiles, tile_cache_env, tile_server, wait_until  # noqa: F401
from test_ui_geomap import IMG_H, IMG_W, render_ready, show_map


@pytest.fixture(autouse=True)
def no_tile_settings(qapp_session):
    """GeoView memuat pengaturan lapisan saat dibuat: tiap tes mulai tanpa grup "tiles" di pengaturan pengguna."""
    s = user_settings()
    s.remove("tiles")
    s.sync()
    yield
    s = user_settings()
    s.remove("tiles")
    s.sync()


def tile_items(view):
    return [i for i in view.scene().items() if isinstance(i, TileLayerItem)]


def is_red(c: QColor) -> bool:
    return c.red() > 200 and c.green() < 60 and c.blue() < 60


def image_point_scene(view, ix: int, iy: int) -> QPointF:
    """Titik adegan di bawah piksel (ix, iy) gambar render IMG_W x IMG_H."""
    vp = view.viewport()
    pos = QPointF(ix * vp.width() / IMG_W, iy * vp.height() / IMG_H)
    inv, _ok = view.viewportTransform().inverted()
    return inv.map(pos)


def test_lapisan_mbtiles_tergambar_di_atas_peta_dasar(win, red_mbtiles):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles, opacity=100))
    pump()
    render_ready(view)
    items = tile_items(view)
    assert len(items) == 1 and items[0].zValue() == TILE_Z
    img = render_ready(view)  # gambar viewport (helper di test_ui_geomap)
    c = QColor(img.pixel(img.width() // 2, img.height() // 3))  # titik tanpa butir jaringan
    assert c.red() > 200 and c.green() < 60
    assert items[0].last_zoom == 3 and round(view.scene_zoom()) > 3  # di atas maxzoom: ubin z=3 diperbesar


def test_ubin_xyz_tergambar_saat_tiba(win, tile_server):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="xyz", url=tile_server.url + "/ok/{z}/{x}/{y}.png", attribution="© Srv"))
    pump()
    render_ready(view)  # paint meminta ubin; ubin tiba lewat sinyal ready
    wait_until(lambda: len(tile_server.paths) > 0 and not view.tile_fetcher._running, timeout=10)
    img = render_ready(view)
    c = QColor(img.pixel(img.width() // 2, img.height() // 3))
    assert (c.red(), c.green(), c.blue()) == (40, 120, 200)  # png_bytes() dari server lokal
    assert view.overlay_text("attribution") == "© Srv · " + basemap.ATTRIBUTION
    assert view.overlay_text("status") == ""


def test_opasitas_meredupkan(win, red_mbtiles):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles, opacity=30))
    pump()
    item = next(i for i in view.scene().items() if isinstance(i, TileLayerItem))
    assert item.opacity() == pytest.approx(0.3)


def test_tanpa_lapisan_tidak_ada_butir_dan_atribusi_bawaan(win):
    view = show_map(win)
    view.set_tile_settings(TileSettings())
    pump()
    assert not any(isinstance(i, TileLayerItem) for i in view.scene().items())
    assert view.tile_fetcher is None
    assert view.overlay_text("attribution") == basemap.ATTRIBUTION


def test_atribusi_lapisan_di_depan_natural_earth(win, red_mbtiles):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles))
    pump()
    assert view.overlay_text("attribution") == "© Uji · " + basemap.ATTRIBUTION
    assert view.overlay_rects()["attribution"].width() > QFontMetricsF(sans(10)).horizontalAdvance(basemap.ATTRIBUTION)


def test_ubin_induk_dipakai_sambil_menunggu(win, tmp_path):
    # MBTiles hanya berisi z=2 merah; maxzoom metadata 3, jadi ubin z=3 diminta dan tidak pernah ada.
    path = make_mbtiles(tmp_path / "p.mbtiles", zooms=(2,), maxzoom=3, color="red")
    view = show_map(win)
    win.state.set_map_view(0.0, 110.0, 3.0)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=path))
    pump()
    item = next(i for i in view.scene().items() if isinstance(i, TileLayerItem))
    render_ready(view)
    assert view.scene_zoom() == pytest.approx(3.0)
    ix, iy = IMG_W // 2, IMG_H // 3
    s = image_point_scene(view, ix, iy)
    side = tile_rect(3, 0, 0, view.scene_zoom())[2]
    x3, y3 = math.floor(s.x() / side), math.floor(s.y() / side)
    assert 0 <= x3 < 8 and 0 <= y3 < 8  # titik sampel di dalam dunia
    fetcher = view.tile_fetcher
    assert fetcher.request(3, x3, y3) is None  # ubin z=3 di titik sampel tidak ada
    img = render_ready(view)
    assert not is_red(QColor(img.pixel(ix, iy)))  # induk belum di memori: peta dasar yang terlihat
    assert fetcher.request(2, x3 // 2, y3 // 2) is not None  # induk masuk memori (MBTiles: langsung)
    item.update()
    img = render_ready(view)
    c = QColor(img.pixel(ix, iy))
    assert c.red() > 200 and c.green() < 60  # induk diperbesar menutup area ubin z=3 yang kosong


def test_status_galat_tampil_dan_peta_dasar_tetap(win, tile_server):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="xyz", url=tile_server.url + "/rusak/{z}/{x}/{y}.png"))
    wait_until(lambda: view.overlay_text("status") != "", timeout=10)
    assert "Peta dasar bawaan tetap tampil." in view.overlay_text("status")
    assert view._basemap is not None


def test_galat_pengaturan_tampil_sebagai_status(win, tmp_path):
    bad = tmp_path / "bukan.mbtiles"
    bad.write_bytes(b"bukan sqlite")
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=str(bad)))
    pump()
    assert view.overlay_text("status") == view.tile_fetcher.error != ""
    assert not tile_items(view)
    assert view.overlay_text("attribution") == basemap.ATTRIBUTION


def test_pengaturan_lapisan_tidak_mengubah_model(win, red_mbtiles):
    n, dirty = len(win.doc.past), win.doc.dirty
    show_map(win).set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles))
    pump()
    assert len(win.doc.past) == n and win.doc.dirty == dirty


def test_mengganti_lapisan_melepas_berkas_mbtiles(win, red_mbtiles, tmp_path):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles))
    pump()
    render_ready(view)  # ubin dibaca dari berkas
    other = make_mbtiles(tmp_path / "b.mbtiles", zooms=(0, 1), color="blue")
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=other))
    pump()
    os.remove(red_mbtiles)  # Windows: gagal bila pembaca lama masih membuka berkas
    view.set_tile_settings(TileSettings())
    pump()
    os.replace(other, str(tmp_path / "c.mbtiles"))
    assert len(tile_items(view)) == 0


def test_pengaturan_dimuat_saat_dibuat(qapp_session, red_mbtiles):
    from nusagrid.ui.main_window import MainWindow

    s = user_settings()
    save_tile_settings(s, TileSettings(mode="mbtiles", mbtiles=red_mbtiles, opacity=50))
    s.sync()
    w = MainWindow()
    try:
        w.show()
        pump()
        view = show_map(w)
        assert view.tile_fetcher is not None and view.tile_fetcher.attribution() == "© Uji"
        assert tile_items(view) and tile_items(view)[0].opacity() == pytest.approx(0.5)
    finally:
        w.doc.dirty = False
        w.close()
        w.deleteLater()
        pump()


def count_requests(fetcher) -> list:
    calls: list = []
    orig = fetcher.request

    def counted(z, x, y):
        calls.append((z, x, y))
        return orig(z, x, y)

    fetcher.request = counted
    return calls


def test_jauh_di_bawah_minzoom_tidak_meminta_ubin(win, tmp_path):
    path = make_mbtiles(tmp_path / "m6.mbtiles", zooms=(6,), color="red")
    view = show_map(win)
    win.state.set_map_view(0.0, 110.0, 3.0)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=path))
    pump()
    render_ready(view)
    assert view.scene_zoom() == pytest.approx(3.0) and tile_items(view)
    calls = count_requests(view.tile_fetcher)
    img = render_ready(view)
    assert calls == []  # peta dasar saja; tanpa ribuan permintaan ubin z=6
    assert not is_red(QColor(img.pixel(IMG_W // 2, IMG_H // 3)))


def test_satu_tingkat_di_bawah_minzoom_tetap_tergambar(win, tmp_path):
    path = make_mbtiles(tmp_path / "m6.mbtiles", zooms=(6,), color="red")
    view = show_map(win)
    win.state.set_map_view(0.0, 110.0, 5.0)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=path))
    pump()
    render_ready(view)
    assert view.scene_zoom() == pytest.approx(5.0)
    calls = count_requests(view.tile_fetcher)
    img = render_ready(view)
    vp = view.viewport()
    bound = (math.ceil(vp.width() / 128) + 1) * (math.ceil(vp.height() / 128) + 1)  # ubin z=6 = 128 px pada z=5
    assert 0 < len(set(calls)) <= bound and all(z == 6 for z, _x, _y in calls)
    assert is_red(QColor(img.pixel(IMG_W // 2, IMG_H // 3)))


# ---------------------------------------------------------------- dialog "Lapisan peta" dan tombol "Lapisan"
def test_dialog_menolak_osm_dan_templat_salah(qapp_session):
    d = TileDialog(TileSettings(), None)
    d.mode_xyz.setChecked(True)
    d.url.setText("https://tile.openstreetmap.org/{z}/{x}/{y}.png")
    assert not d.apply_btn.isEnabled() and d.error.text() == OSM_REJECT
    d.url.setText("https://t.example.com/{z}/{x}/{y}.png?k={key}")
    d.key.setText("abc")
    assert d.apply_btn.isEnabled() and d.key.echoMode() == QLineEdit.EchoMode.Password
    t = d.result_settings()
    assert (t.mode, t.url, t.key) == ("xyz", "https://t.example.com/{z}/{x}/{y}.png?k={key}", "abc")


def test_dialog_kosongkan_cache(qapp_session, tmp_path):
    c = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    c.put("s", 1, 0, 0, bytes(2_000_000))
    d = TileDialog(TileSettings(mode="xyz", url="https://t.example.com/{z}/{x}/{y}.png"), c)
    assert "1,9" in d.cache_label.text() or "2,0" in d.cache_label.text()
    d.clear_btn.click()
    assert c.total_bytes() == 0 and d.cache_label.text() == "Terpakai 0,0 MB"
    c.close()


def test_dialog_mbtiles_salah_menonaktifkan_terapkan(qapp_session, tmp_path, red_mbtiles):
    bad = tmp_path / "bukan.mbtiles"
    bad.write_bytes(b"bukan sqlite")
    d = TileDialog(TileSettings(mode="mbtiles", mbtiles=str(bad)), None)
    assert d.mode_mbtiles.isChecked() and not d.apply_btn.isEnabled()
    assert d.error.text() == "Berkas ini bukan MBTiles yang sah."
    d.set_mbtiles_path(red_mbtiles)
    assert d.apply_btn.isEnabled() and d.error.text() == "" and d.path_label.text() == red_mbtiles
    d.opacity.setValue(55)
    t = d.result_settings()
    assert (t.mode, t.mbtiles, t.opacity) == ("mbtiles", red_mbtiles, 55) and d.opacity_label.text() == "55 %"
    d.mode_none.setChecked(True)
    assert d.apply_btn.isEnabled() and d.result_settings().mode == "none"
    d.reject()
    os.remove(red_mbtiles)  # Windows: dialog tidak membiarkan berkas MBTiles terbuka


def test_dialog_batas_cache_diterapkan_ke_cache(qapp_session, tmp_path):
    c = TileCache(str(tmp_path / "tiles.sqlite"), 10**9)
    for i in range(4):
        c.put("s", 3, i, 0, bytes(30 * 1024 * 1024))
    d = TileDialog(TileSettings(mode="xyz", url="https://t.example.com/{z}/{x}/{y}.png"), c)
    d.cache_mb.setValue(50)
    d.accept()
    assert d.result_settings().cache_mb == 50
    assert c.total_bytes() <= 45 * 1024 * 1024  # LRU: dipangkas sampai <= 90 % batas baru
    assert c.ok  # cache milik pengunduh tetap terbuka
    c.close()


def test_dialog_tanpa_cache_hidup_menutup_cachenya(qapp_session):
    c = TileCache(cache_path(), 10**8)  # cache_path() di tmp_path (tile_cache_env)
    c.put("s", 1, 0, 0, bytes(1_000_000))
    c.close()
    d = TileDialog(TileSettings(), None)
    assert d.cache_label.text() in ("Terpakai 1,0 MB", "Terpakai 0,9 MB")
    d.clear_btn.click()
    assert d.cache_label.text() == "Terpakai 0,0 MB"
    d.reject()
    os.replace(cache_path(), cache_path() + ".lain")  # Windows: gagal bila dialog masih membuka berkas cache


def test_tombol_lapisan_menerapkan_dan_menyimpan(win, red_mbtiles, monkeypatch):
    pane = win.map  # MapPane dari jendela utama (main_window.py: self.map)
    assert pane.tiles_btn.toolTip() == "Lapisan ubin di bawah jaringan: server XYZ atau berkas MBTiles"
    t = TileSettings(mode="mbtiles", mbtiles=red_mbtiles, opacity=70)
    monkeypatch.setattr(pane, "open_tile_dialog", lambda: t)
    pane.tiles_btn.click()
    pump()
    assert load_tile_settings(user_settings()) == t
    assert pane.view.tile_fetcher is not None


def test_tombol_lapisan_dibatalkan_tidak_mengubah_apa_pun(win, monkeypatch):
    pane = win.map
    monkeypatch.setattr(pane, "open_tile_dialog", lambda: None)
    pane.tiles_btn.click()
    pump()
    assert load_tile_settings(user_settings()) == TileSettings() and pane.view.tile_fetcher is None


def test_kunci_api_tidak_masuk_berkas_model(win, tmp_path):
    # offline=True: t.example.com tidak pernah dihubungi (tes tanpa internet)
    t = TileSettings(mode="xyz", url="https://t.example.com/{z}/{x}/{y}.png?k={key}", key="KUNCI-RAHASIA-123",
                     offline=True)
    save_tile_settings(user_settings(), t)
    view = win.map.view
    view.set_tile_settings(t)
    show_map(win)
    render_ready(view)
    xlsx, gj = tmp_path / "m.xlsx", tmp_path / "m.geojson"
    excel_io.export_workbook(win.doc.net, str(xlsx), win.doc.year)
    excel_io.export_geojson(win.doc.net, str(gj), win.doc.year)
    for f in (xlsx, gj):
        assert b"KUNCI-RAHASIA-123" not in f.read_bytes()
    assert "KUNCI-RAHASIA-123" not in view.overlay_text("status") + view.overlay_text("attribution")
    assert "KUNCI-RAHASIA-123" not in repr(view.tile_settings())
    view.set_tile_settings(TileSettings())  # cache ditutup sebelum dibaca
    if os.path.exists(cache_path()):
        with open(cache_path(), "rb") as fh:
            assert b"KUNCI-RAHASIA-123" not in fh.read()


def _bad_text_mbtiles(path) -> str:
    """MBTiles cacat tanpa metadata format dan dengan tile_data TEXT (dulu membuat open_mbtiles melempar TypeError)."""
    import sqlite3
    path = str(path)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    db.execute("CREATE TABLE tiles (zoom_level INT, tile_column INT, tile_row INT, tile_data TEXT)")
    db.execute("INSERT INTO tiles VALUES (3, 4, 2, 'bukan gambar')")
    db.commit()
    db.close()
    return path


def test_mbtiles_cacat_tersimpan_tidak_menghalangi_jendela(qapp_session, tmp_path):
    from nusagrid.ui.main_window import MainWindow

    s = user_settings()
    save_tile_settings(s, TileSettings(mode="mbtiles", mbtiles=_bad_text_mbtiles(tmp_path / "teks.mbtiles")))
    s.sync()
    w = MainWindow()
    try:
        w.show()
        pump()
        view = show_map(w)
        assert not tile_items(view)
        assert view.overlay_text("status") == "Berkas ini bukan MBTiles yang sah."
    finally:
        w.doc.dirty = False
        w.close()
        w.deleteLater()
        pump()


def test_galat_tak_terduga_saat_memasang_lapisan_tidak_merusak_jendela(qapp_session, red_mbtiles, monkeypatch):
    from nusagrid.ui import geomap
    from nusagrid.ui.main_window import MainWindow

    def boom(*_a, **_k):
        raise RuntimeError("rusak")

    monkeypatch.setattr(geomap, "TileFetcher", boom)
    s = user_settings()
    save_tile_settings(s, TileSettings(mode="mbtiles", mbtiles=red_mbtiles))
    s.sync()
    w = MainWindow()  # saat dibuat: pengaturan tersimpan memicu galat
    try:
        w.show()
        pump()
        view = show_map(w)
        assert view.tile_fetcher is None and view.tile_settings() == TileSettings() and not tile_items(view)
        assert view.overlay_text("status") == geomap.TILES_FAILED
        view.set_tile_settings(TileSettings())  # mode tanpa lapisan menghapus pesannya
        assert view.overlay_text("status") == ""
        w.map.open_tile_dialog = lambda: TileSettings(mode="mbtiles", mbtiles=red_mbtiles)
        w.map.tiles_btn.click()  # dari tombol: galat yang sama tidak keluar dari slot
        pump()
        assert view.tile_fetcher is None and view.tile_settings() == TileSettings()
        assert view.overlay_text("status") == geomap.TILES_FAILED
    finally:
        w.doc.dirty = False
        w.close()
        w.deleteLater()
        pump()


def test_dialog_pilih_mbtiles_cacat_menonaktifkan_terapkan(qapp_session, tmp_path, red_mbtiles):
    d = TileDialog(TileSettings(mode="mbtiles", mbtiles=red_mbtiles), None)
    assert d.apply_btn.isEnabled()
    bad = _bad_text_mbtiles(tmp_path / "teks.mbtiles")
    d.choose_mbtiles = lambda: bad  # pola penggantian dialog berkas
    d.pick_btn.click()
    assert not d.apply_btn.isEnabled() and d.error.text() == "Berkas ini bukan MBTiles yang sah."
    d.reject()
    os.remove(bad)  # Windows: koneksi ke berkas cacat sudah ditutup


def test_anggaran_dekode_menunda_ubin_tanpa_melewatinya(win, red_mbtiles, monkeypatch):
    from nusagrid.ui import tile_layer
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles, opacity=100))
    pump()
    render_ready(view)
    f = view.tile_fetcher
    f._mem.clear()  # semua ubin dingin, seperti sesudah zoom ubin berganti
    monkeypatch.setattr(tile_layer, "DECODE_BUDGET_MS", 0.0)  # tanpa anggaran: semua ditunda
    calls = count_requests(f)
    from test_ui_geomap import render
    img = render(view)
    assert calls == [] and not is_red(QColor(img.pixel(IMG_W // 2, IMG_H // 3)))  # peta dasar dulu
    wait_until(lambda: len(f._mem) > 0)  # dibaca di putaran peristiwa berikut, lalu ready
    img = render(view)
    assert is_red(QColor(img.pixel(IMG_W // 2, IMG_H // 3)))


def test_atribusi_sempit_memotong_ujung_kanan(win, tmp_path):
    provider = "© Penyedia Ubin Berbayar Dengan Nama Yang Panjang Sekali"
    path = make_mbtiles(tmp_path / "p.mbtiles", zooms=(0, 1), attribution=provider)
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=path))
    pump()
    full = view.overlay_text("attribution")
    width = QFontMetricsF(sans(10)).horizontalAdvance(provider) + 20  # muat penyedia, tidak muat Natural Earth
    shown = view.attribution_shown(width)
    assert shown != full and shown.startswith(provider) and shown.endswith("…")
    view.set_tile_settings(TileSettings())
    pump()

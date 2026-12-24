"""Lapisan ubin di peta: di atas peta dasar, ubin induk sambil menunggu, opasitas, atribusi, dan pesan status.

Tanpa internet dan tanpa registri: MBTiles kecil dibuat di tes, server ubin lokal dari test_tile_fetch, cache ubin di
tmp_path (fixture ``tile_cache_env``), pengaturan pengguna berkas INI sementara (conftest).
"""
import math
import os

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QFontMetricsF

from conftest import pump
from nusagrid.core import basemap
from nusagrid.core.tiles import tile_rect
from nusagrid.ui.file_actions import user_settings
from nusagrid.ui.resources import sans
from nusagrid.ui.tile_layer import TILE_Z, TileLayerItem
from nusagrid.ui.tile_settings import TileSettings, save_tile_settings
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

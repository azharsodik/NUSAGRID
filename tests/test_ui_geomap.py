"""Peta jaringan di atas Web Mercator: letak GI, geser, perbesar ke kursor, dan "Sesuaikan", diuji tanpa layar.

Posisi dibaca dalam koordinat viewport (piksel layar) memakai transform tampilan, tanpa pembulatan ke piksel bulat,
supaya `geo_at` dapat dibandingkan dengan lat/lon bus secara teliti.
"""
import time

import pytest
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from conftest import pump
from nusagrid.core.geo import project
from nusagrid.ui.geomap import SiteNode

LEFT = Qt.MouseButton.LeftButton
NOMOD = Qt.KeyboardModifier.NoModifier


# ---------------------------------------------------------------- pembantu
def show_map(win):
    win.state.set_view("geo")
    pump()
    return win.map.view


def site_nodes(view):
    return [it for it in view.scene().items() if isinstance(it, SiteNode)]


def vp_of(view, scene_pt: QPointF) -> QPointF:
    """Titik adegan -> titik viewport (pecahan, tanpa pembulatan)."""
    return view.viewportTransform().map(scene_pt)


def vp_of_geo(view, lat, lon) -> QPointF:
    """Letak (lat, lon) di viewport menurut zoom adegan yang sedang dibangun."""
    x, y = project(lat, lon, view.scene_zoom())
    return vp_of(view, QPointF(x, y))


def viewport_rect(view) -> QRectF:
    return QRectF(view.viewport().rect())


def all_sites_visible(view) -> bool:
    nodes = site_nodes(view)
    vr = viewport_rect(view)
    return bool(nodes) and all(vr.contains(vp_of(view, n.scenePos())) for n in nodes)


def shifted(net, dlat, dlon):
    out = net.clone()
    for b in out.buses:
        if b.lat is not None and b.lon is not None:
            b.lat, b.lon = b.lat + dlat, b.lon + dlon
    return out


def count_rebuilds(view, monkeypatch):
    calls = {"n": 0}
    orig = view.rebuild

    def counted():
        calls["n"] += 1
        orig()

    monkeypatch.setattr(view, "rebuild", counted)
    return calls


def empty_viewport_point(view) -> QPoint:
    """Titik viewport tanpa butir pilihan di bawahnya (mencari dari kiri atas)."""
    w, h = view.viewport().width(), view.viewport().height()
    for y in range(60, h - 60, 20):
        for x in range(60, w - 200, 20):
            p = QPoint(x, y)
            if not view._has_pick(p):
                return p
    raise AssertionError("tidak ada ruang kosong pada peta")


def wait_for(cond, ms: int) -> bool:
    """Proses peristiwa Qt sampai `cond()` benar atau `ms` milidetik lewat."""
    t_end = time.monotonic() + ms / 1000
    while not cond():
        if time.monotonic() > t_end:
            return False
        QTest.qWait(10)
    return True


def mouse(view, kind, pos: QPointF, button=LEFT, buttons=LEFT):
    ev = QMouseEvent(kind, QPointF(pos), view.viewport().mapToGlobal(QPointF(pos)), button, buttons, NOMOD)
    QApplication.sendEvent(view.viewport(), ev)


def wheel(view, pos: QPointF, dy=120):
    ev = QWheelEvent(QPointF(pos), view.viewport().mapToGlobal(QPointF(pos)), QPoint(0, 0), QPoint(0, dy),
                     Qt.MouseButton.NoButton, NOMOD, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(view.viewport(), ev)


# ---------------------------------------------------------------- letak GI
def test_peta_model_contoh_di_kalbar(win):
    view = show_map(win)
    win.state.map_fit()
    pump()
    assert len(site_nodes(view)) == 8
    assert all_sites_visible(view)
    pnk = win.doc.net.get("bus", "pnk")
    node = next(n for n in site_nodes(view) if n.ident == "pnk")
    lat, lon = view.geo_at(vp_of(view, node.scenePos()))
    assert lat == pytest.approx(pnk.lat, abs=1e-5) and lon == pytest.approx(pnk.lon, abs=1e-5)
    assert view.site_xy("pnk") == pytest.approx(project(pnk.lat, pnk.lon, view.scene_zoom()))


@pytest.mark.parametrize("dlat,dlon", [(50, -108), (-20, -170)])  # Eropa, Amerika Selatan
def test_peta_model_eropa_dan_amerika(win, dlat, dlon):
    view = show_map(win)
    win.doc.replace_model(shifted(win.doc.net, dlat, dlon), "uji belahan bumi lain")
    pump()
    win.state.map_fit()
    pump()
    assert all_sites_visible(view)
    for n in site_nodes(view):
        b = win.doc.net.get("bus", n.ident)
        lat, lon = view.geo_at(vp_of(view, n.scenePos()))
        assert lat == pytest.approx(b.lat, abs=1e-5) and lon == pytest.approx(b.lon, abs=1e-5)


# ---------------------------------------------------------------- navigasi
def test_geser_tanpa_bangun_ulang(win, monkeypatch):
    view = show_map(win)
    win.state.map_fit()
    pump()
    calls = count_rebuilds(view, monkeypatch)
    p = QPointF(empty_viewport_point(view))
    lat0, lon0 = view.geo_at(p)
    before = win.state.map_view
    d = QPointF(120, 80)
    mouse(view, QMouseEvent.Type.MouseButtonPress, p)
    for k in range(1, 5):
        mouse(view, QMouseEvent.Type.MouseMove, p + d * (k / 4), Qt.MouseButton.NoButton)
    mouse(view, QMouseEvent.Type.MouseButtonRelease, p + d, LEFT, Qt.MouseButton.NoButton)
    pump()
    assert calls["n"] == 0
    after = win.state.map_view
    assert after[2] == before[2] and (after[0], after[1]) != (before[0], before[1])
    got = vp_of_geo(view, lat0, lon0)
    assert abs(got.x() - (p + d).x()) <= 1.0 and abs(got.y() - (p + d).y()) <= 1.0
    assert win.doc.selection is None


def test_zoom_roda_ke_kursor_dan_debounce(win, monkeypatch):
    view = show_map(win)
    win.state.map_fit()
    pump()
    calls = count_rebuilds(view, monkeypatch)
    cursor = QPointF(310.0, 245.0)
    lat0, lon0 = view.geo_at(cursor)
    z0 = win.state.map_view[2]
    for _ in range(5):  # lima takik roda dalam jauh kurang dari 50 ms
        wheel(view, cursor)
    assert calls["n"] == 0  # umpan balik instan lewat transform, belum dibangun ulang
    z1 = win.state.map_view[2]
    assert z0 < z1 <= z0 + 5
    got = vp_of(view, QPointF(*project(lat0, lon0, view.scene_zoom())))
    assert abs(got.x() - cursor.x()) <= 2 and abs(got.y() - cursor.y()) <= 2
    # Satu bangun ulang setelah roda diam 150 ms. Ditunggu sampai terjadi (mesin sibuk dapat menunda pewaktu), lalu
    # ditunggu lagi lebih lama dari jeda itu untuk memastikan tidak ada bangun ulang kedua.
    assert wait_for(lambda: calls["n"] >= 1, 3000)
    QTest.qWait(300)
    assert calls["n"] == 1
    assert view.scene_zoom() == pytest.approx(z1) and view.transform().isIdentity()
    got = vp_of_geo(view, lat0, lon0)
    assert abs(got.x() - cursor.x()) <= 2 and abs(got.y() - cursor.y()) <= 2


def test_tombol_zoom_peta_terpisah_dari_diagram(win):
    show_map(win)
    win.state.map_fit()
    pump()
    zd = win.state.zoom
    lat, lon, z = win.state.map_view
    win.state.map_zoom_in()
    assert win.state.zoom == zd and win.state.map_view == pytest.approx((lat, lon, z + 1))
    mv = win.state.map_view
    win.state.zoom_in()
    assert win.state.zoom != zd and win.state.map_view == mv
    QTest.mouseClick(win.map.zoom_out, LEFT)
    pump()
    assert win.state.map_view[2] == pytest.approx(z) and win.map.view.scene_zoom() == pytest.approx(z)
    win.state.set_map_view(0, 0, 30)
    assert win.state.map_view[2] == 19
    win.state.set_map_view(0, 0, -3)
    assert win.state.map_view[2] == 1
    QTest.mouseClick(win.map.zoom_fit, LEFT)  # "Sesuaikan"
    pump()
    assert all_sites_visible(win.map.view)


def test_ukuran_titik_tetap_di_layar(win):
    view = show_map(win)
    pnk = win.doc.net.get("bus", "pnk")
    widths = []
    for z in (6, 12):
        win.state.set_map_view(pnk.lat, pnk.lon, z)
        pump()
        node = next(n for n in site_nodes(view) if n.ident == "pnk")
        widths.append(view.viewportTransform().mapRect(node.sceneBoundingRect()).width())
    assert widths[0] == pytest.approx(widths[1])


def test_klik_bus_di_peta_memakai_lintang_bujur_di_titik_klik(win):
    view = show_map(win)
    win.state.map_fit()
    pump()
    win.state.set_tool("bus")
    p = empty_viewport_point(view)
    lat, lon = view.geo_at(QPointF(p))
    n = len(win.doc.net.buses)
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, p)
    pump()
    assert len(win.doc.net.buses) == n + 1
    new = win.doc.net.buses[-1]
    assert new.lat == pytest.approx(round(lat, 3), abs=1e-9) and new.lon == pytest.approx(round(lon, 3), abs=1e-9)

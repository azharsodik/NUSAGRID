"""Peta jaringan di atas Web Mercator: letak GI, geser, perbesar ke kursor, dan "Sesuaikan", diuji tanpa layar.

Posisi dibaca dalam koordinat viewport (piksel layar) memakai transform tampilan, tanpa pembulatan ke piksel bulat,
supaya `geo_at` dapat dibandingkan dengan lat/lon bus secara teliti.
"""
import hashlib
import math
import os
import time

import pytest
from PySide6.QtCore import QPoint, QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGraphicsScene

from conftest import pump
from nusagrid.core import basemap
from nusagrid.core.basemap import ATTRIBUTION
from nusagrid.core.geo import fit_view, metres_per_px, project
from nusagrid.core.route import line_points, site_coords
from nusagrid.engine.fault_case import FaultPoint
from nusagrid.ui.canvas import ChipItem, FaultMarkerItem, PolyItem, clip_segment
from nusagrid.ui.file_actions import user_settings
from nusagrid.ui import basemap_item, geomap
from nusagrid.ui.basemap_item import BasemapItem
from nusagrid.ui.geomap import ANCHOR_MARGIN, HANDLE_Z, SiteNode, scale_bar
from nusagrid.ui.polyline import point_at
from nusagrid.ui.theme import theme

LEFT = Qt.MouseButton.LeftButton
NOMOD = Qt.KeyboardModifier.NoModifier


PAN_IDLE_MS = 250  # lebih lama dari jeda geser (200 ms)
LINES_2026 = {"L-01", "L-02", "L-03", "L-04", "L-07", "L-08"}  # saluran beroperasi pada 2026: berlabel hasil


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
        QTest.qWait(PAN_IDLE_MS)  # menahan tombol lebih lama dari jeda geser: tetap tidak dibangun ulang
        assert calls["n"] == 0
    mouse(view, QMouseEvent.Type.MouseButtonRelease, p + d, LEFT, Qt.MouseButton.NoButton)
    pump()
    assert calls["n"] == 0  # geseran sendiri hanya menggulir
    after = win.state.map_view
    assert after[2] == before[2] and (after[0], after[1]) != (before[0], before[1])
    got = vp_of_geo(view, lat0, lon0)
    assert abs(got.x() - (p + d).x()) <= 1.0 and abs(got.y() - (p + d).y()) <= 1.0
    assert win.doc.selection is None
    assert wait_for(lambda: calls["n"] >= 1, 3000)  # setelah geseran selesai: satu bangun ulang untuk label
    QTest.qWait(300)
    assert calls["n"] == 1 and win.state.map_view == after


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
    assert new.lat == pytest.approx(round(lat, 6), abs=1e-9) and new.lon == pytest.approx(round(lon, 6), abs=1e-9)


# ---------------------------------------------------------------- bus baru, tampilan tersimpan, model tanpa koordinat
NO_COORDS = "Belum ada GI berkoordinat. Pilih alat Bus lalu klik peta, atau isi Lintang dan Bujur di tabel."


def test_bus_dari_diagram_tanpa_koordinat(win):
    win.state.set_tool("bus")
    n = len(win.doc.net.buses)
    win.state.canvas_click_diagram(400, 300)
    pump()
    assert len(win.doc.net.buses) == n + 1
    new = win.doc.net.buses[-1]
    assert new.lat is None and new.lon is None


def test_bus_dari_peta_di_mana_saja(win):
    view = show_map(win)
    win.state.set_map_view(48.85, 2.35, 12)  # Paris: jauh dari Kalimantan
    pump()
    before = list(win.doc.net.buses)
    n_hist = len(win.doc.past)
    win.state.set_tool("bus")
    p = QPoint(view.viewport().width() // 2, view.viewport().height() // 2)
    lat, lon = view.geo_at(QPointF(p))
    assert lat == pytest.approx(48.85, abs=1e-3) and lon == pytest.approx(2.35, abs=1e-3)
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, p)
    pump()
    assert len(win.doc.net.buses) == len(before) + 1
    new = win.doc.net.buses[-1]
    assert (new.lat, new.lon) == (round(lat, 6), round(lon, 6))
    assert new.x == max(b.x for b in before) + 160 and new.y == before[-1].y
    assert len(win.doc.past) == n_hist + 1
    win.state.set_tool("bus")
    win.state.canvas_click_map(48.85, 2.35)  # titik geo persis
    assert (win.doc.net.buses[-1].lat, win.doc.net.buses[-1].lon) == (48.85, 2.35)


def no_coords(net):
    out = net.clone()
    for b in out.buses:
        b.lat = b.lon = None
    return out


def quiet_import(win, monkeypatch):
    monkeypatch.setattr(win.files, "confirm_import", lambda *a: True)
    monkeypatch.setattr(win.files, "show_import_summary", lambda *a: False)


def test_peta_model_tanpa_koordinat(win, tmp_path, monkeypatch):
    quiet_import(win, monkeypatch)
    win.doc.replace_model(no_coords(win.doc.net), "uji tanpa koordinat")
    path = str(tmp_path / "tanpa-koordinat.xlsx")
    assert win.files.export_xlsx_to(path)
    assert win.files.import_paths([path])
    view = show_map(win)
    pump()
    assert win.state.map_view == (0.0, 0.0, 1.5)
    assert view.scene_zoom() == 1.5
    bar = win.map.hint
    assert bar.isVisible() and bar.hint.text() == NO_COORDS
    win.state.set_tool("bus")  # alat aktif: petunjuk alat menggantikan pesan
    pump()
    assert bar.hint.text() == "Klik pada kanvas untuk menempatkan bus baru."
    win.state.canvas_click_map(-33.9, 18.4)  # bus pertama berkoordinat: pesan hilang
    pump()
    assert not bar.isVisible()


def test_tampilan_peta_tersimpan_per_berkas(win, tmp_path, monkeypatch):
    quiet_import(win, monkeypatch)
    a, b = str(tmp_path / "a.xlsx"), str(tmp_path / "b.xlsx")
    assert win.files.export_xlsx_to(b)
    assert win.files.save_to(a)
    with open(a, "rb") as f:
        a_bytes = f.read()
    view = show_map(win)
    win.state.map_fit()
    pump()
    n_hist = len(win.doc.past)
    p = QPointF(empty_viewport_point(view))  # geser dengan seret, lalu perbesar dengan roda
    mouse(view, QMouseEvent.Type.MouseButtonPress, p)
    mouse(view, QMouseEvent.Type.MouseMove, p + QPointF(90, 40), Qt.MouseButton.NoButton)
    mouse(view, QMouseEvent.Type.MouseButtonRelease, p + QPointF(90, 40), LEFT, Qt.MouseButton.NoButton)
    wheel(view, p, 120)
    view._wheel_timer.stop()
    view._wheel_settle()
    pump()
    saved = win.state.map_view
    assert not win.doc.dirty and len(win.doc.past) == n_hist  # menggeser bukan suntingan

    assert win.files.import_paths([b])  # model a ditutup, b dibuka: belum pernah dilihat, jadi "Sesuaikan"
    pump()
    pts = [(x.lat, x.lon) for x in win.doc.net.buses if x.lat is not None and x.lon is not None]
    assert win.state.map_view == pytest.approx(fit_view(pts, *win.state.map_size))
    win.state.set_map_view(10.0, 20.0, 5.0)

    assert win.files.import_paths([a])  # buka a lagi: tampilannya pulih
    pump()
    assert win.state.map_view == pytest.approx(saved, abs=1e-6)
    assert view.scene_zoom() == pytest.approx(saved[2], abs=1e-6)
    with open(a, "rb") as f:
        assert f.read() == a_bytes  # berkas model tidak disentuh

    win.state.set_map_view(-1.0, 111.0, 8.0)  # keluar aplikasi: tampilan a tersimpan
    win.doc.dirty = False
    win.close()
    key = "mapView/" + hashlib.sha1(os.path.normcase(os.path.abspath(a)).encode("utf-8")).hexdigest()[:12]
    assert user_settings().value(key, "", type=str) == "-1.0,111.0,8.0"


def map_view_keys(settings) -> set:
    return {k for k in settings.allKeys() if k.startswith("mapView/")}


def test_tampilan_tidak_disimpan_tanpa_path(win):
    assert win.doc.path is None
    before = map_view_keys(win.files.settings)
    win.state.set_map_view(5.0, 6.0, 7.0)
    win.files.save_map_view()
    assert win.files.restore_map_view() is False
    assert map_view_keys(win.files.settings) == before  # tidak ada kunci mapView/ baru


def test_pengaturan_uji_di_berkas_ini_bukan_registri(win):
    """Uji tidak pernah menulis pengaturan pengguna yang sebenarnya (di Windows: registri). Pengaturan FileActions
    (mapView/ dan lastDir) memakai format bawaan, yang conftest alihkan ke berkas INI di folder sementara."""
    s = win.files.settings
    assert s.format() == QSettings.Format.IniFormat
    cfg = os.path.normcase(os.path.abspath(os.environ["XDG_CONFIG_HOME"]))
    assert os.path.normcase(os.path.abspath(s.fileName())).startswith(cfg + os.sep)
    win.files._remember(str(os.path.dirname(os.path.abspath(__file__))))
    s.sync()
    assert s.status() == QSettings.Status.NoError and os.path.isfile(s.fileName())


# ---------------------------------------------------------------- label hasil hanya untuk yang terlihat
def result_keys(view):
    return {(c.kind, c.ident) for c in view.scene().items() if isinstance(c, ChipItem) and c.result}


def anchor_area(view) -> QRectF:
    m = ANCHOR_MARGIN
    return QRectF(view.mapToScene(view.viewport().rect()).boundingRect()).adjusted(-m, -m, m, m)


def zoom_on_pnk(win):
    win.state.run_power_flow()
    view = show_map(win)
    pnk = win.doc.net.get("bus", "pnk")
    win.state.set_map_view(pnk.lat, pnk.lon, 11)
    pump()
    return view


def test_label_hasil_hanya_untuk_lokasi_dan_saluran_yang_terlihat(win):
    view = zoom_on_pnk(win)
    area = anchor_area(view)
    got = result_keys(view)
    seen = {n.ident for n in site_nodes(view) if area.contains(n.scenePos())}
    hidden = {n.ident for n in site_nodes(view)} - seen
    assert "pnk" in seen and len(hidden) >= 3
    assert {k[1] for k in got if k[0] == "bus"} == seen  # lokasi di luar layar tanpa label hasil
    lines_seen = {it.ident for it in view.scene().items()
                  if isinstance(it, PolyItem) and it.kind == "line" and clip_segment(it.pts[0], it.pts[-1], area) is not None}
    assert {k[1] for k in got if k[0] == "line"} == lines_seen & LINES_2026
    assert lines_seen & LINES_2026 != LINES_2026  # ada saluran di luar layar, dan saluran itu tanpa label
    vis = QRectF(view.mapToScene(view.viewport().rect()).boundingRect())
    assert all(vis.contains(c.occupied_rect()) for c in view.scene().items() if isinstance(c, ChipItem) and c.result)


def test_geser_menampilkan_label_lokasi_yang_baru_terlihat(win, monkeypatch):
    view = zoom_on_pnk(win)
    area = anchor_area(view)
    c = QPointF(view.viewport().width() / 2, view.viewport().height() / 2)
    off = [n for n in site_nodes(view) if not area.contains(n.scenePos())]
    node = min(off, key=lambda n: (vp_of(view, n.scenePos()) - c).manhattanLength())
    assert ("bus", node.ident) not in result_keys(view)
    calls = count_rebuilds(view, monkeypatch)
    p = QPointF(empty_viewport_point(view))
    d = c - vp_of(view, node.scenePos())  # bawa lokasi itu ke tengah layar
    mouse(view, QMouseEvent.Type.MouseButtonPress, p)
    for k in range(1, 11):
        mouse(view, QMouseEvent.Type.MouseMove, p + d * (k / 10), Qt.MouseButton.NoButton)
    mouse(view, QMouseEvent.Type.MouseButtonRelease, p + d, LEFT, Qt.MouseButton.NoButton)
    pump()
    assert calls["n"] == 0
    assert wait_for(lambda: calls["n"] >= 1, 3000)
    QTest.qWait(300)
    assert calls["n"] == 1
    assert ("bus", node.ident) in result_keys(view)
    assert ("bus", "pnk") not in result_keys(view)  # PNK kini di luar layar


# ---------------------------------------------------------------- label menurut zoom
KALBAR_MID = (0.0, 110.5)


def site_labels(view):
    """Label nama GI yang tergambar (bukan label hasil)."""
    return [c for c in view.scene().items() if isinstance(c, ChipItem) and c.kind == "bus" and not c.result]


def test_label_saluran_hilang_saat_jauh(win):
    win.state.run_power_flow()
    view = show_map(win)
    seen = {}
    for z in (4, 9):
        win.state.set_map_view(*KALBAR_MID, z)
        pump()
        assert len(site_nodes(view)) == 8  # titik GI selalu tampil
        seen[z] = {i for k, i in view.visible_labels() if k == "line"}
        chips = {c.ident for c in view.scene().items() if isinstance(c, ChipItem) and c.kind == "line"}
        assert chips == seen[z]
    assert seen[4] == set()  # saluran Kalbar pada zoom 4 jauh lebih pendek dari 60 px di layar
    area = anchor_area(view)
    lines_seen = {it.ident for it in view.scene().items()
                  if isinstance(it, PolyItem) and it.kind == "line" and clip_segment(it.pts[0], it.pts[-1], area) is not None}
    assert seen[9] & LINES_2026 == lines_seen & LINES_2026 != set()  # label hasil: saluran yang terlihat
    assert seen[9] - LINES_2026 == {"L-05", "L-06"}  # saluran rencana: label kode


def overload_smb(win):
    """Beban SMB dinaikkan sampai tegangannya jatuh di bawah batas: GI beralarm di dekat SGK dan PNK."""
    assert win.doc.edit_field("load", "D-03", "mw", "Beban", "150", False)
    pump()
    win.state.run_power_flow()
    pump()


def test_label_gi_tidak_menimpa(win):
    overload_smb(win)
    view = show_map(win)
    for z in (4, 6, 8):
        win.state.set_map_view(*KALBAR_MID, z)
        pump()
        node = next(n for n in site_nodes(view) if n.ident == "smb")
        assert node.sev == "alarm"
        labels = site_labels(view)
        assert {("bus", c.ident) for c in labels} <= view.visible_labels()
        for i, a in enumerate(labels):
            for b in labels[i + 1:]:
                assert not a.occupied_rect().intersects(b.occupied_rect()), (z, a.text, b.text)
        shown = {c.ident for c in labels}
        assert "smb" in shown, z  # GI beralarm didahulukan
        if z == 4:
            assert "sg2" not in shown and len(shown) < 8  # SGK, 6 px dari SMB, disembunyikan
            assert ("bus", "smb") in result_keys(view) and ("bus", "sg2") not in result_keys(view)
    assert len(site_labels(view)) > 3  # pada zoom 8 sebagian besar GI berlabel


def test_label_gi_tanpa_alarm_tetap_satu_per_gugus(win):
    """Tanpa status, GI bertegangan tertinggi (SGK 275 kV) menang atas tetangganya; titik semua GI tetap tampil."""
    view = show_map(win)
    win.state.set_map_view(*KALBAR_MID, 4)
    pump()
    shown = {c.ident for c in site_labels(view)}
    assert "sg2" in shown and "smb" not in shown
    assert len(site_nodes(view)) == 8


def test_saluran_digambar_bersama_dan_tetap_dapat_diklik(win):
    """Saluran digambar oleh satu butir (LineBatch); butir tiap saluran tidak menggambar tetapi tetap menerima klik."""
    view = show_map(win)
    win.state.set_map_view(0.0, 110.0, 8)
    pump()
    line = next(it for it in view.scene().items() if isinstance(it, PolyItem) and it.ident == "L-03")  # PNK-SGG
    (x0, y0), (x1, y1) = line.pts
    vs = [vp_of(view, QPointF(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)) for t in (0.2, 0.3, 0.4, 0.6, 0.7, 0.8)]
    v = next(v for v in vs if viewport_rect(view).contains(v) and view.itemAt(v.toPoint()) is line)  # tanpa label di atasnya
    lat, lon = view.geo_at(v)
    only = [it for it in view.scene().items() if isinstance(it, (BasemapItem, ChipItem))]
    for it in only:
        it.setVisible(False)  # peta dasar dan label tidak menutup garis
    assert dominant(view, render(view), lat, lon, r=1) == QColor(theme.p["kv-150"]).name()
    for it in only:
        it.setVisible(True)
    QTest.mouseClick(view.viewport(), LEFT, NOMOD, v.toPoint())
    pump()
    assert win.doc.selection == ("line", "L-03")


def render_lines(batch, center, size=(400, 300)) -> QImage:
    """Adegan berisi `batch` saja, digambar 1:1 di sekitar titik adegan `center` ke gambar putih."""
    scene = QGraphicsScene()
    scene.addItem(batch)
    w, h = size
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ffffff"))
    p = QPainter(img)
    scene.render(p, QRectF(0, 0, w, h), QRectF(center[0] - w / 2, center[1] - h / 2, w, h))
    p.end()
    scene.removeItem(batch)
    return img


def test_saluran_putus_putus_panjang_tetap_putus_putus(qapp_session):
    """Pada zoom 18 sampai 19 saluran panjangnya jutaan px. Qt menggambar subpath putus-putus sepanjang itu sebagai
    garis penuh (saluran rencana tampak beroperasi). LineBatch hanya menggambar bagian saluran di sekitar layar, jadi
    garis tetap putus-putus, dan saluran yang jauh dari layar tidak digambar sama sekali."""
    batch = geomap.LineBatch()
    long_ = PolyItem([(0.0, 0.0), (4.0e6, 2.0e6)], 2.5, "#000000", True, False, "line", "L-rencana")
    far = PolyItem([(9.0e6, 9.0e6), (9.1e6, 9.0e6)], 2.5, "#000000", False, False, "line", "L-jauh")
    batch.take(long_)
    batch.take(far)
    img = render_lines(batch, (2.0e6, 1.0e6))
    ink = [img.pixelColor(x, round(150 + (x - 200) * 0.5)).lightness() < 128 for x in range(20, 380)]
    assert any(ink) and not all(ink)  # tinta dan celah bergantian: putus-putus
    gaps = sum(1 for a, b in zip(ink, ink[1:]) if a and not b)
    assert gaps >= 20  # pola 3:2 x 2,5 px: sekitar satu celah tiap 11 px
    assert batch.painted_lines() == 1  # saluran jauh dilewati


def test_saluran_tetap_tergambar_saat_layar_menjauh_dari_wilayah_potong(qapp_session):
    """Bagian saluran yang dipotong disimpan per wilayah di sekitar layar; layar yang keluar dari wilayah itu memotong
    ulang, jadi bagian saluran yang baru terlihat tetap tergambar."""
    batch = geomap.LineBatch()
    batch.take(PolyItem([(0.0, 0.0), (1.0e6, 0.0)], 2.5, "#000000", False, False, "line", "L-panjang"))
    for cx in (1000.0, 500000.0, 999000.0):
        img = render_lines(batch, (cx, 0.0))
        assert all(img.pixelColor(x, 150).lightness() < 128 for x in range(0, 400, 7)), cx


def test_pola_putus_menyambung_di_belokan(qapp_session):
    """Saluran rencana dengan banyak titik belok berjarak 3 px, jauh lebih panjang dari layar (zoom besar): pola
    putus-putus dihitung dari panjang kumulatif sejak awal saluran, jadi tidak dimulai ulang di tiap titik belok dan
    garis tetap punya celah."""
    batch = geomap.LineBatch()
    bends = [(float(x), 0.0 if (x // 3) % 2 == 0 else 0.4) for x in range(-600, 601, 3)]
    batch.take(PolyItem([(-1.0e6, 0.0), *bends, (1.0e6, 0.0)], 2.5, "#000000", True, False, "line", "L-rencana"))
    img = render_lines(batch, (0.0, 0.0))
    ink = [min(img.pixelColor(x, y).lightness() for y in (148, 149, 150, 151)) < 128 for x in range(20, 380)]
    assert any(ink) and not all(ink)
    gaps = sum(1 for a, b in zip(ink, ink[1:]) if a and not b)
    assert gaps >= 20  # pola 3:2 x 2,5 px: sekitar satu celah tiap 12,5 px


# ---------------------------------------------------------------- rute, saluran sejajar, dan label di sepanjang rute
PNK_SGG_BEND = (-0.9, 110.1)  # titik belok L-03 jauh di selatan garis lurus PNK-SGG


def routed_model(win, route=(PNK_SGG_BEND,), extra=(), sgg=None):
    """Model contoh dengan rute L-03 (PNK-SGG) dan sirkuit tambahan `extra` [(id, a, b)] sejiwa L-03; `sgg` = (lat,
    lon) baru GI SGG."""
    import dataclasses

    net = win.doc.net.clone()
    if sgg is not None:
        b = net.get("bus", "sgg")
        b.lat, b.lon = sgg
    l03 = net.get("line", "L-03")
    l03.route = route
    for ident, a, b in extra:
        rt = route if a == l03.a else (tuple(reversed(route)) if route else None)
        net.lines.append(dataclasses.replace(l03, id=ident, a=a, b=b, route=rt))
    win.doc.replace_model(net, "uji rute")
    pump()


def line_item(view, ident) -> PolyItem:
    return next(it for it in view.scene().items() if isinstance(it, PolyItem) and it.kind == "line" and it.ident == ident)


def seg_dist(p, a, b) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    n2 = dx * dx + dy * dy
    u = 0.0 if n2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n2))
    return math.hypot(p[0] - a[0] - dx * u, p[1] - a[1] - dy * u)


def path_dist(p, path) -> float:
    return min(seg_dist(p, a, b) for a, b in zip(path, path[1:]))


def click_on_path(win, view, ident, ts=(0.2, 0.3, 0.4, 0.6, 0.7, 0.8)):
    """Klik pada garis saluran tergambar `ident` di titik yang tidak tertutup label; pilihan sesudahnya."""
    item = line_item(view, ident)
    path = view.line_path(ident)
    for t in ts:
        v = vp_of(view, QPointF(*point_at(path, t)[0]))
        if viewport_rect(view).contains(v) and view.itemAt(v.toPoint()) is item:
            QTest.mouseClick(view.viewport(), LEFT, NOMOD, v.toPoint())
            pump()
            return win.doc.selection
    raise AssertionError(f"tidak ada titik bebas pada {ident}")


def test_rute_tergambar(win):
    routed_model(win)
    view = show_map(win)
    win.state.set_map_view(-0.4, 110.0, 8)
    pump()
    z = view.scene_zoom()
    path = view.line_path("L-03")
    pnk, sgg = win.doc.net.get("bus", "pnk"), win.doc.net.get("bus", "sgg")
    want = (project(pnk.lat, pnk.lon, z), project(*PNK_SGG_BEND, z), project(sgg.lat, sgg.lon, z))
    assert [v for q in path for v in q] == pytest.approx([v for q in want for v in q])
    assert line_item(view, "L-03").pts == path
    v = vp_of(view, QPointF(*point_at(path[:2], 0.5)[0]))  # tengah ruas pertama: jauh dari garis lurus PNK-SGG
    assert seg_dist((v.x(), v.y()), vp_of(view, QPointF(*path[0])).toTuple(), vp_of(view, QPointF(*path[2])).toTuple()) > 50
    assert click_on_path(win, view, "L-03", ts=(0.2, 0.25, 0.3)) == ("line", "L-03")  # bagian pertama rute
    assert view.line_path("tidak-ada") == ()


def test_saluran_sejajar(win):
    """Tiga sirkuit PNK-SGG, satu berarah SGG-PNK: berjarak 5 px berurutan menurut id, pada zoom berapa pun."""
    routed_model(win, route=None, extra=(("L-03B", "sgg", "pnk"), ("L-03C", "pnk", "sgg")))
    view = show_map(win)
    for z in (6, 10):
        win.state.set_map_view(0.05, 110.0, z)
        pump()
        paths = {i: view.line_path(i) for i in ("L-03", "L-03B", "L-03C")}
        mid = {i: point_at(p, 0.5)[0] for i, p in paths.items()}
        a, b = paths["L-03"]
        dist = lambda i: ((mid[i][0] - a[0]) * (b[1] - a[1]) - (mid[i][1] - a[1]) * (b[0] - a[0])) / math.hypot(b[0] - a[0], b[1] - a[1])  # noqa: E731
        assert dist("L-03B") == pytest.approx(5.0, abs=1e-6) or dist("L-03B") == pytest.approx(-5.0, abs=1e-6)
        assert dist("L-03C") == pytest.approx(2 * dist("L-03B"), abs=1e-6)
        assert paths["L-03B"][0] == pytest.approx(view.site_xy("sgg"), abs=5.01)  # tetap berarah dari GI a-nya
    for i in ("L-03", "L-03B", "L-03C"):
        assert click_on_path(win, view, i) == ("line", i)


def code_chips(view, ident):
    return [c for c in view.scene().items() if isinstance(c, ChipItem) and c.kind == "line" and c.ident == ident and not c.result]


def test_label_di_tengah_rute(win):
    routed_model(win, route=((-0.03, 110.6),))  # siku: PNK ke timur, lalu ke utara ke SGG
    view = show_map(win)
    win.state.set_map_view(0.05, 110.0, 8)
    pump()
    (chip,) = code_chips(view, "L-03")
    c = chip.occupied_rect().center()
    p = point_at(view.line_path("L-03"), 0.5)[0]
    assert math.hypot(c.x() - p[0], c.y() - p[1]) <= 1.0
    routed_model(win, route=((-0.03, 110.6),), extra=(("L-03B", "sgg", "pnk"), ("L-03C", "pnk", "sgg")))
    win.state.set_map_view(0.05, 110.0, 8)
    pump()
    chips = [c for i in ("L-03", "L-03B", "L-03C") for c in code_chips(view, i)]
    assert len(chips) == 3
    for i, a in enumerate(chips):
        for b in chips[i + 1:]:
            assert not a.occupied_rect().intersects(b.occupied_rect()), (a.text, b.text)


PARALLEL_EXTRA = {2: (("L-03B", "sgg", "pnk"),), 3: (("L-03B", "sgg", "pnk"), ("L-03C", "pnk", "sgg"))}


@pytest.mark.parametrize("n", [2, 3])
@pytest.mark.parametrize("dlat", [0.0, 0.707])  # mendatar, diagonal
def test_label_sirkuit_sejajar_pada_rute_pendek_tidak_saling_menimpa(win, n, dlat):
    """Rute sekitar 100 px: label kode sirkuit sejajar tidak saling menimpa, dan tiap label yang tampil terletak pada
    garis sirkuitnya sendiri. Bila tidak muat, sebagian label tidak ditampilkan; paling sedikit satu tetap tampil."""
    pnk = win.doc.net.get("bus", "pnk")
    dlon = 1.0 if dlat == 0.0 else 0.707
    routed_model(win, route=None, extra=PARALLEL_EXTRA[n], sgg=(pnk.lat + dlat, pnk.lon + dlon))
    view = show_map(win)
    win.state.set_map_view(pnk.lat + dlat / 2, pnk.lon + dlon / 2, 7.135)  # sekitar 100 px per derajat
    pump()
    ids = ["L-03", *(e[0] for e in PARALLEL_EXTRA[n])]
    assert 95 < geomap.polyline.length(view.line_path("L-03")) < 105
    chips = [c for i in ids for c in code_chips(view, i)]
    assert chips
    for i, a in enumerate(chips):
        for b in chips[i + 1:]:
            assert not a.occupied_rect().intersects(b.occupied_rect()), (a.text, b.text)
    for c in chips:
        assert path_dist(c.occupied_rect().center().toTuple(), view.line_path(c.ident)) <= 1.0, c.text
    assert {i for k, i in view.visible_labels() if k == "line" and i in ids} == {c.ident for c in chips}


def test_sirkuit_sejajar_terluar_dapat_diklik_dari_luar(win):
    """Klik 6 px di luar sirkuit terluar (di sisi luar pita) memilih sirkuit itu."""
    routed_model(win, route=None, extra=PARALLEL_EXTRA[3])
    view = show_map(win)
    win.state.set_map_view(0.05, 110.0, 9)
    pump()
    mid = view.line_path("L-03B")
    for outer in ("L-03", "L-03C"):
        path = view.line_path(outer)
        for t in (0.2, 0.3, 0.35, 0.65, 0.7, 0.8):
            (x, y), _n = point_at(path, t)
            (mx, my), _m = point_at(mid, 1.0 - t if mid[0] != path[0] else t)
            d = math.hypot(x - mx, y - my)
            q = QPointF(x + (x - mx) / d * 6, y + (y - my) / d * 6)  # 6 px ke luar pita
            v = vp_of(view, q).toPoint()
            top = next((it for it in view.items(v) if isinstance(it, (PolyItem, ChipItem, SiteNode))), None)
            if isinstance(top, PolyItem):
                break
        else:
            raise AssertionError(f"tidak ada titik bebas di luar {outer}")
        assert top.ident == outer
        QTest.mouseClick(view.viewport(), LEFT, NOMOD, v)
        pump()
        assert win.doc.selection == ("line", outer)


def test_label_hasil_pada_rute(win):
    routed_model(win)
    win.state.run_power_flow()
    view = show_map(win)
    win.state.set_map_view(-0.4, 110.0, 8)
    pump()
    (chip,) = [c for c in view.scene().items() if isinstance(c, ChipItem) and c.result and c.ident == "L-03"]
    c = chip.occupied_rect().center().toTuple()
    path = view.line_path("L-03")
    assert path_dist(c, path) <= 40.0
    assert seg_dist(c, path[0], path[-1]) > 40.0  # bukan di dekat garis lurus PNK-SGG


# ---------------------------------------------------------------- peta dasar gagal dimuat
BASEMAP_FAILED = "Peta dasar tidak dapat dimuat. Jaringan tetap tampil tanpa peta dasar."


def test_peta_dasar_gagal_dimuat_memberi_pesan(win, monkeypatch):
    def broken():
        raise OSError("aset hilang")

    monkeypatch.setattr(basemap, "_CACHE", None)
    monkeypatch.setattr(basemap, "load", broken)
    monkeypatch.setattr(basemap_item, "_LOADER", None)  # pemuat baru: galat pemuat bersama tidak menular ke tes lain
    view = geomap.GeoView(win.doc, win.state)
    try:
        view.resize(800, 600)
        view.show()
        win.state.set_map_view(-1.5, 109.6, 7.0)
        view.rebuild()
        assert view.overlay_text("status") == ""  # belum gagal: tanpa pesan
        assert wait_for(lambda: basemap_item.basemap_loader().error is not None, 5000)
        pump()
        assert basemap_items(view) == [] and len(site_nodes(view)) == 8
        assert view.overlay_text("status") == BASEMAP_FAILED
        r = view.overlay_rects()["status"]
        assert viewport_rect(view).contains(r) and r.width() > 100
        img = render(view)
        sx, sy = IMG_W / view.viewport().width(), IMG_H / view.viewport().height()
        bg = QColor(theme.p["surface"])
        inked = sum(abs(img.pixelColor(x, y).red() - bg.red()) + abs(img.pixelColor(x, y).blue() - bg.blue()) > 120
                    for x in range(int(r.left() * sx), int(r.right() * sx))
                    for y in range(int(r.top() * sy), int(r.bottom() * sy)))
        assert inked >= 40  # teks pesan tergambar
    finally:
        view.close()
        view.deleteLater()
        pump()


def test_pembekuan_gc_hanya_setelah_lapisan_baru(qapp_session, monkeypatch):
    """gc.collect lalu gc.freeze hanya bila pekerjaan pemuat menerjemahkan lapisan baru, bukan tiap pekerjaan selesai."""
    calls = []
    monkeypatch.setattr(basemap_item, "_freeze_basemap", lambda: calls.append(1))
    loader = basemap_item._BasemapLoader()
    loader._on_done((None, True))
    loader._on_done((None, False))
    loader._on_done((OSError("rusak"), False))
    assert calls == [1] and loader.error is not None
    monkeypatch.undo()  # pembekuan asli, dengan gc tiruan
    frozen = []
    monkeypatch.setattr(basemap_item.gc, "collect", lambda: frozen.append("collect"))
    monkeypatch.setattr(basemap_item.gc, "freeze", lambda: frozen.append("freeze"))
    basemap_item._freeze_basemap()
    assert frozen == ["collect", "freeze"]  # sampah dikumpulkan dulu, baru dibekukan


# ---------------------------------------------------------------- batas memori ubin
def tile_image(dpr: float) -> QImage:
    n = round(basemap_item.BasemapPaths.TILE_PX * dpr)
    img = QImage(n, n, QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    return img


def test_batas_ubin_tidak_membuang_cincin_prefetch():
    paths = basemap_item.BasemapPaths()
    paths.use(6.0, None, "light", 1.0, {})
    ring = [(i, j) for i in range(0, 17) for j in range(0, 10)]  # viewport 1920 x 1080: cincin 17 x 10 ubin
    paths.size_for(ring)
    img = tile_image(1.0)
    far = [(i, j) for i in range(40, 80) for j in range(40, 80)]
    for k in ring + far:
        paths.put((k[0], k[1]), img)
    paths.trim((8, 5), [(i, j) for i in range(4, 13) for j in range(2, 8)])
    assert set(ring) <= set(paths._imgs)  # semua ubin cincin tetap ada
    assert paths.memory() <= basemap_item.BasemapPaths.BYTES_MAX


def test_batas_memori_ubin_termasuk_zoom_sebelumnya():
    """Ubin zoom ini ditambah ubin zoom sebelumnya tidak melewati BYTES_MAX (dpr 2: 1 MB per ubin), juga saat zoom
    berganti. Ubin zoom sebelumnya yang menutupi bagian layar yang belum siap tetap disimpan (peta tidak kosong), dan
    dilepas begitu semua ubin layar pada zoom baru siap."""
    cap = basemap_item.BasemapPaths.BYTES_MAX
    paths = basemap_item.BasemapPaths()
    paths.use(6.0, None, "light", 2.0, {})
    img = tile_image(2.0)
    assert img.sizeInBytes() == 1 << 20
    ring = [(i, j) for i in range(100, 117) for j in range(100, 110)]
    screen = [(i, j) for i in range(104, 113) for j in range(102, 108)]
    paths.size_for(ring)
    for k in ring + [(i, j) for i in range(130, 160) for j in range(100, 110)]:
        paths.put(k, img)
        paths.trim((108, 105), screen)
        assert paths.memory() <= cap
    assert set(screen) <= set(paths._imgs)

    paths.use(6.5, None, "light", 2.0, {})  # zoom berganti: ubin zoom 6 mengisi sementara
    prev = paths.previous()
    assert prev is not None and prev[0] == 6.0
    f = 2.0 ** (6.0 - 6.5)
    screen2 = [(round(i / f), round(j / f)) for i, j in screen]
    screen2 = sorted({(i + di, j + dj) for i, j in screen2 for di in (0, 1) for dj in (0, 1)})
    ready = screen2[: len(screen2) // 2]
    for k in ready + [(i, j) for i in range(300, 330) for j in range(200, 210)]:
        paths.put(k, img)
        paths.trim((150, 147), screen2)
        assert paths.memory() <= cap, paths.memory()
    assert set(ready) <= set(paths._imgs)  # ubin layar zoom baru tidak dibuang
    need = paths.previous_cover([k for k in screen2 if k not in ready])
    assert need and need <= set(paths.previous()[1])  # bagian layar yang belum siap tetap tertutup zoom lama

    for k in screen2[len(screen2) // 2:]:
        paths.put(k, img)
    paths.trim((150, 147), screen2)
    assert paths.previous() is None  # layar zoom baru lengkap: ubin zoom lama dilepas
    assert paths.memory() <= cap


def test_ubin_zoom_lama_dilepas_setelah_layar_lengkap(win):
    view = kalbar_map(win)
    render_ready(view)
    win.state.set_map_view(-1.5, 109.6, 7.5)
    pump()
    item = wait_basemap(view)
    assert view._basemap_paths.previous() is not None  # zoom lama mengisi sementara
    render_ready(view)
    assert item.complete() and view._basemap_paths.previous() is None
    assert view._basemap_paths.memory() <= basemap_item.BasemapPaths.BYTES_MAX


# ---------------------------------------------------------------- peta dasar, skala, dan atribusi
LAND_PT = (-0.03, 109.33)  # Pontianak
SEA_PT = (-5.0, 110.0)  # Laut Jawa
IMG_W, IMG_H = 800, 600


def basemap_items(view):
    return [it for it in view.scene().items() if isinstance(it, BasemapItem)]


def wait_basemap(view) -> BasemapItem:
    """Tunggu peta dasar dari utas latar. Peristiwa diproses dengan processEvents dan tidur Python, bukan qWait:
    QTest.qWait menahan GIL selama menunggu sehingga utas latar hampir tidak berjalan (aplikasi memakai exec, yang
    melepas GIL)."""
    t_end = time.monotonic() + 30
    while len(basemap_items(view)) != 1:
        assert time.monotonic() < t_end, ("peta dasar tidak muncul", basemap_item.basemap_loader().error)
        QApplication.processEvents()
        time.sleep(0.01)
    return basemap_items(view)[0]


def render_ready(view) -> QImage:
    """Seperti render(), tetapi menunggu sampai semua ubin peta dasar yang terlihat sudah dibangun di latar."""
    item = wait_basemap(view)
    t_end = time.monotonic() + 30
    while True:
        img = render(view)
        if item.complete():
            return img
        assert time.monotonic() < t_end, "ubin peta dasar tidak selesai dibangun"
        QApplication.processEvents()
        time.sleep(0.01)


def render(view) -> QImage:
    """Viewport digambar ke QImage 800 x 600 tanpa layar."""
    img = QImage(IMG_W, IMG_H, QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    view.render(p, QRectF(0, 0, IMG_W, IMG_H), view.viewport().rect(), Qt.AspectRatioMode.IgnoreAspectRatio)
    p.end()
    return img


def dominant(view, img: QImage, lat, lon, r=4) -> str:
    """Warna terbanyak di sekitar (lat, lon) pada gambar render (garis tipis dan teks kecil tidak menang)."""
    v = vp_of_geo(view, lat, lon)
    cx = round(v.x() * IMG_W / view.viewport().width())
    cy = round(v.y() * IMG_H / view.viewport().height())
    counts: dict = {}
    for x in range(cx - r, cx + r + 1):
        for y in range(cy - r, cy + r + 1):
            c = img.pixelColor(x, y).name()
            counts[c] = counts.get(c, 0) + 1
    return max(counts, key=counts.get)


def only_basemap(view) -> None:
    """Sembunyikan jaringan: titik GI Pontianak menutup titik daratan uji."""
    for it in view.scene().items():
        if not isinstance(it, BasemapItem) and it.parentItem() is None:
            it.setVisible(False)


def kalbar_map(win, zoom=7.0):
    view = show_map(win)
    win.state.set_map_view(-1.5, 109.6, zoom)  # Pontianak dan Laut Jawa sama-sama di layar
    pump()
    return view


def test_peta_dasar_tergambar(win):
    view = kalbar_map(win)
    wait_basemap(view)
    assert len(basemap_items(view)) == 1
    only_basemap(view)
    img = render_ready(view)
    land, sea = dominant(view, img, *LAND_PT), dominant(view, img, *SEA_PT)
    assert land != sea
    assert land == QColor(theme.p["surface-raised"]).name()
    assert sea == QColor(theme.p["ok-bg"]).name()


def test_peta_dasar_ikut_tema(win):
    view = kalbar_map(win)
    wait_basemap(view)
    only_basemap(view)
    before = dominant(view, render_ready(view), *LAND_PT)
    theme.toggle()
    pump()
    wait_basemap(view)
    only_basemap(view)
    after = dominant(view, render_ready(view), *LAND_PT)
    assert before != after and after == QColor(theme.p["surface-raised"]).name()


def test_atribusi_dan_skala_selalu_tampil(win):
    view = kalbar_map(win)
    rects = view.overlay_rects()  # sebelum peta dasar siap pun atribusi dan skala sudah tampil
    vr = viewport_rect(view)
    att = rects["attribution"]
    assert view.overlay_text("attribution") == ATTRIBUTION
    assert vr.contains(att) and att.right() >= vr.right() - 16 and att.bottom() >= vr.bottom() - 16
    assert rects["scale"].left() <= 16 and rects["scale"].bottom() >= vr.bottom() - 16
    assert rects["north"].left() <= 40 and rects["north"].top() <= 60
    img = render(view)
    sx, sy = IMG_W / vr.width(), IMG_H / vr.height()
    bg = QColor(theme.p["surface"])
    inked = 0
    for x in range(int(att.left() * sx), int(att.right() * sx)):
        for y in range(int(att.top() * sy), int(att.bottom() * sy)):
            c = img.pixelColor(x, y)
            inked += abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 120
    assert inked >= 40  # teks atribusi tergambar di kotaknya

    px, label = scale_bar(0, 10, 120)
    assert label == "10 km" and px <= 120
    assert px == pytest.approx(10000 / metres_per_px(0, 10))
    for lat, z in ((0, 1), (-0.03, 7), (60, 12), (85, 19), (-45, 4.3)):
        px, label = scale_bar(lat, z, 120)
        num, unit = label.split(" ")
        metres = float(num.replace(".", "")) * (1000 if unit == "km" else 1)
        assert unit in ("m", "km") and str(int(num.replace(".", "")))[0] in "125"
        assert set(str(int(num.replace(".", "")))[1:]) <= {"0"}
        assert px == pytest.approx(metres / metres_per_px(lat, z)) and 120 / 2.5 <= px <= 120  # terbesar yang muat
    assert view.overlay_text("scale") == scale_bar(view.geo_at(QPointF(view.viewport().rect().center()))[0],
                                                   view.scene_zoom(), 120)[1]


def test_kota_mengikuti_zoom(win):
    """Di wilayah yang sama (layar pada zoom 8 di sekitar Jakarta), zoom 4 menamai lebih sedikit kota."""
    view = show_map(win)
    area = None
    counts = {}
    for z in (8, 4):
        win.state.set_map_view(-6.5, 107.0, z)
        pump()
        item = wait_basemap(view)
        if area is None:
            (lat1, lon0), (lat0, lon1) = view.geo_at(QPointF(0, 0)), view.geo_at(QPointF(viewport_rect(view).bottomRight()))
            area = (lat0, lon0, lat1, lon1)
        render_ready(view)
        counts[z] = item.city_count(area)
    assert 0 < counts[4] < counts[8], counts


def test_peta_terbuka_tanpa_menunggu_peta_dasar(win, monkeypatch):
    """Peta dasar dimuat di utas latar: jaringan langsung tergambar, peta dasar menyusul."""
    import threading

    gate = threading.Event()
    real_load = basemap.load

    def slow_load():
        gate.wait(10)
        return real_load()

    monkeypatch.setattr(basemap, "_CACHE", None)
    monkeypatch.setattr(basemap, "load", slow_load)
    t0 = time.perf_counter()
    view = kalbar_map(win)
    assert time.perf_counter() - t0 < 2.0
    assert len(site_nodes(view)) == 8 and basemap_items(view) == []
    win.state.set_map_view(-1.5, 109.6, 9)  # bangun ulang selagi memuat: tetap tidak menunggu
    pump()
    assert basemap_items(view) == []
    gate.set()
    item = wait_basemap(view)
    assert item.zoom == pytest.approx(view.scene_zoom())


def test_tutup_jendela_saat_ubin_dibangun(win):
    """Menutup jendela selagi pekerja ubin peta dasar bekerja: pekerja berhenti (di titik jeda berikutnya) sebelum
    jendela selesai ditutup, jadi tidak ada utas yang masih menggambar dengan QPainter atau memancarkan sinyal ke
    tampilan yang sudah dihapus."""
    import threading

    view = show_map(win)
    win.state.set_map_view(48.0, 10.0, 6.0)  # Eropa, lapisan 10m: ubin lambat dibangun
    pump()
    wait_basemap(view)
    vis = view.mapToScene(view.viewport().rect()).boundingRect()
    view._basemap.prefetch(vis.adjusted(-4 * vis.width(), -4 * vis.height(), 4 * vis.width(), 4 * vis.height()))
    workers = [t for t in threading.enumerate() if t.name == "peta-dasar-ubin" and t.is_alive()]
    assert view._basemap_paths.pending() > 0 and workers
    win.doc.dirty = False
    t0 = time.perf_counter()
    win.close()
    assert time.perf_counter() - t0 < 3.0
    assert not any(t.is_alive() for t in workers)
    view._basemap.prefetch(vis)  # setelah ditutup tidak ada pekerja baru
    assert not any(t.name == "peta-dasar-ubin" and t.is_alive() for t in threading.enumerate() if t not in workers)
    pump()


def test_pemuat_peta_dasar_berhenti_saat_keluar(qapp_session, monkeypatch):
    """Keluar aplikasi selagi pemuat peta dasar bekerja: shutdown menunggu sebentar, lalu pemuat tidak memancarkan
    sinyal lagi."""
    import threading

    gate = threading.Event()
    monkeypatch.setattr(basemap, "_CACHE", None)
    fake = type("Peta", (), {"ready": lambda self, z: False, "prepare": lambda self, z: None})()
    monkeypatch.setattr(basemap, "load", lambda: (gate.wait(10), fake)[1])
    loader = basemap_item._BasemapLoader()
    got = []
    loader.ready.connect(lambda: got.append(1))
    assert loader.request(6.0) is None
    th = loader._thread
    assert th.is_alive()
    threading.Timer(0.2, gate.set).start()
    t0 = time.perf_counter()
    loader.shutdown(2.0)
    assert time.perf_counter() - t0 < 2.5 and not th.is_alive()
    pump()
    assert got == []  # tidak ada sinyal setelah shutdown
    assert loader.request(6.0) is None and loader._thread is th  # tidak ada pekerjaan baru


# ---------------------------------------------------------------- kinerja peta dasar (NUSAGRID_PERF=1)
FRAME_MS = 50.0


def _frame(view, step=None) -> float:
    """Satu bingkai: (gulir) lalu gambar ulang sinkron; ms."""
    t = time.perf_counter()
    if step is not None:
        view._scroll_by(step)
    view.viewport().repaint()
    return (time.perf_counter() - t) * 1000.0


def _idle(ms: float = 16.0) -> None:
    """Jeda antarbingkai seperti putaran peristiwa (melepas GIL untuk utas latar)."""
    QApplication.processEvents()
    time.sleep(ms / 1000.0)


@pytest.mark.slow
def test_kinerja_geser_dan_zoom_peta_dasar(win):
    """Geser dan perbesar di atas wilayah padat (Eropa, zoom 6, lapisan 10m): tiap bingkai <= 50 ms, termasuk bingkai
    yang membuka ubin baru dan bingkai setelah zoom berganti."""
    view = show_map(win)
    win.state.set_map_view(48.0, 10.0, 6.0)
    pump()
    render_ready(view)
    for _ in range(10):  # biarkan cincin ubin di sekitar layar dibangun
        _idle(50)
    frames: dict = {"geser": [], "roda": [], "zoom": []}
    for k in range(60):  # 60 x (25, 10) px: jauh melewati satu layar, jadi ubin baru terbuka selama menggeser
        frames["geser"].append(_frame(view, QPointF(-25, -10) if k < 40 else QPointF(30, 0)))
        _idle()
    c = QPointF(view.viewport().width() / 2, view.viewport().height() / 2)
    for dys in ((120, 120, -120), (-120,)):  # perbesar ke zoom path baru 6,5, lalu perkecil lagi ke 6
        for dy in dys:
            t = time.perf_counter()
            wheel(view, c, dy)
            frames["roda"].append((time.perf_counter() - t) * 1000.0 + _frame(view))
            _idle()
        view._wheel_timer.stop()
        t = time.perf_counter()
        view._wheel_settle()  # bangun ulang pada zoom baru: ubin zoom itu belum ada (ubin zoom lama mengisi sementara)
        frames["zoom"].append((time.perf_counter() - t) * 1000.0 + _frame(view))
        for _ in range(40):  # ubin zoom baru tiba dari latar
            _idle()
            frames["zoom"].append(_frame(view))
    for name, ts in frames.items():
        s = sorted(ts)
        print(f"\npeta dasar {name}: {len(s)} bingkai, median {s[len(s) // 2]:.1f} ms, maks {s[-1]:.1f} ms")
    assert view._basemap is not None and view._basemap.complete()
    worst = {name: max(ts) for name, ts in frames.items()}
    assert all(v <= FRAME_MS for v in worst.values()), worst


def test_lebar_label_bersama_sama_dengan_ukur_langsung(qapp_session):
    """Font dan lebar label dipakai bersama antar-label (kinerja bangun ulang): hasilnya harus sama dengan mengukur
    teks dengan font label yang baru dibuat, juga untuk teks yang diukur kedua kalinya dari cache."""
    from PySide6.QtGui import QFontMetricsF

    from nusagrid.ui.resources import mono

    fm = QFontMetricsF(mono(11, 600))
    for text in ("L-01", "GI-0001 · 150/20 kV", "▲ L-17", "L-01"):
        chip = ChipItem(0, 0, text)
        assert chip.w == pytest.approx(fm.horizontalAdvance(text) + 14)
    assert ChipItem(0, 0, "a").font is ChipItem(0, 0, "b").font


@pytest.mark.parametrize("pts, pick_px, width, pick_pts", [
    (((0, 0), (100, 0)), 14.0, 2.5, None),
    (((0, 0), (40, 3), (0, 6)), 14.0, 3.5, None),  # sudut sangat tajam
    (((10, 10), (60, 90), (140, 20), (200, 200)), 21.0, 2.5, ((12, 8), (62, 88), (142, 18), (202, 198))),
    (((5, 5), (5, 5.0001)), 14.0, 2.5, None),  # hampir sepanjang nol
])
def test_kotak_batas_saluran_memuat_area_klik(qapp_session, pts, pick_px, width, pick_pts):
    """Area klik saluran dibuat belakangan; kotak batas yang dihitung dari titik-titiknya tetap memuat seluruh area
    klik dan halo pilihan (lebar 9), dan area klik sama dengan goresan garis tengahnya."""
    from PySide6.QtGui import QPainterPath, QPainterPathStroker

    item = PolyItem(list(pts), width, "#000000", False, False, pick_px=pick_px, pick_pts=pick_pts)
    rect = item.boundingRect()
    shape = item.shape()
    assert rect.contains(shape.boundingRect())
    assert rect.contains(item.path.boundingRect().adjusted(-4.5, -4.5, 4.5, 4.5))
    center = pick_pts or pts
    ref = QPainterPath(QPointF(*center[0]))
    for q in center[1:]:
        ref.lineTo(QPointF(*q))
    st = QPainterPathStroker()
    st.setWidth(max(pick_px, width))
    assert shape.boundingRect() == st.createStroke(ref).boundingRect()
    assert item.shape() is shape


# ---------------------------------------------------------------- penanda titik gangguan
def test_penanda_gangguan_peta(win):
    net = win.doc.net.clone()
    line = next(l for l in net.lines if l.id == "L-08")
    a, b = (net.bus(x) for x in (line.a, line.b))
    # dua titik belok dekat ujung a: setengah panjang rute jauh dari tengah garis lurus GI
    line.route = [(a.lat + 0.6, a.lon), (a.lat + 0.6, a.lon + 0.3)]
    win.doc._commit("uji: rute", net)
    win.state.set_sc_mode("point")
    win.state.set_fault_point(FaultPoint("line", "L-08", 50.0, 1))
    win.state.run_fault()
    view = show_map(win)
    win.state.map_fit()
    pump()

    def expected(t):
        line_ = win.doc.net.get("line", "L-08")
        pts = line_points(line_, win.doc.net.bus_map(), site_coords(win.doc.net))
        return point_at([project(la, lo, view.scene_zoom()) for la, lo in pts], t)[0]

    (mark,) = [it for it in view.scene().items() if isinstance(it, FaultMarkerItem)]
    x, y = expected(0.5)
    assert math.hypot(mark.scenePos().x() - x, mark.scenePos().y() - y) < 2
    pa, pb = (project(e.lat, e.lon, view.scene_zoom()) for e in (a, b))
    assert math.hypot(x - (pa[0] + pb[0]) / 2, y - (pa[1] + pb[1]) / 2) > 20  # memang mengikuti rute
    assert 3 < mark.zValue() < HANDLE_Z
    # titik di bus: pada titik GI-nya
    win.state.set_fault_point(FaultPoint("bus", "pnk"))
    win.state.run_fault()
    pump()
    (mark,) = [it for it in view.scene().items() if isinstance(it, FaultMarkerItem)]
    node = next(n for n in site_nodes(view) if n.ident == "pnk")
    assert mark.scenePos() == node.scenePos()
    assert view.pick_item_at(vp_of(view, mark.scenePos())) is node  # penanda tidak menghalangi klik


@pytest.mark.parametrize("case", ["satu GI", "ujung b tanpa koordinat", "ujung a tanpa koordinat"])
def test_penanda_saluran_tanpa_garis_di_peta(win, case):
    """Saluran tak tergambar: penanda di titik GI hanya bila kedua ujungnya satu GI; ujung tanpa koordinat tanpa
    penanda, supaya gangguan di tengah saluran tidak terlihat seperti gangguan bus."""
    net = win.doc.net.clone()
    line = next(l for l in net.lines if l.id == "L-08")
    a, b = (net.bus(x) for x in (line.a, line.b))
    if case == "satu GI":
        b.site = a.site
    else:
        end = b if case == "ujung b tanpa koordinat" else a
        for x in net.buses:
            if x.site == end.site:
                x.lat = x.lon = None
    win.doc._commit("uji: saluran tanpa garis", net)
    win.state.set_sc_mode("point")
    win.state.set_fault_point(FaultPoint("line", "L-08", 50.0, 1))
    win.state.run_fault()
    view = show_map(win)
    win.state.map_fit()
    pump()
    assert win.state.canvas_view().fault_marker == ("line", "L-08", 50.0) and view.line_path("L-08") in (None, ())
    found = [it for it in view.scene().items() if isinstance(it, FaultMarkerItem)]
    if case != "satu GI":
        assert found == []
        return
    (mark,) = found
    assert (mark.scenePos().x(), mark.scenePos().y()) == pytest.approx(view.site_xy(a.site))

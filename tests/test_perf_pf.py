"""Tes kinerja model 2.000 bus. Hanya berjalan dengan NUSAGRID_PERF=1."""
import time

import pytest

from nusagrid.core.document import Document
from nusagrid.engine import PowerFlowOptions, run_power_flow
from nusagrid.engine.shortcircuit import available
from test_diagnose import realistic_2000

needs_pp = pytest.mark.skipif(not available(), reason="pandapower tidak terpasang")


@needs_pp
@pytest.mark.slow
def test_pf_2000_bus_dalam_3_detik():
    """Aliran daya model realistis 2.000 bus dengan pandapower (tanpa numba), opsi bawaan."""
    import pandapower  # noqa: F401  impor sekali per proses, di luar yang diukur

    net = realistic_2000()
    t = time.perf_counter()
    res = run_power_flow(net, 2026, PowerFlowOptions())
    dt = time.perf_counter() - t
    print(f"\nPF 2.000 bus: {dt:.2f} s; status={res.status}; mesin={res.meta.get('engine')}")
    assert res.meta["engine"] == "pandapower"
    assert dt <= 3.0, f"{dt:.2f} s"


@pytest.mark.slow
def test_suntingan_dalam_200_ms(qapp_session):
    """Satu suntingan atribut beban lewat Document, termasuk refresh_analysis (dipicu pendengar UiState)."""
    from nusagrid.ui.state import UiState

    net = realistic_2000()
    doc = Document(net, sample=False)
    UiState(doc)
    load = doc.net.loads[0]
    ts = []
    for k in range(5):
        t = time.perf_counter()
        assert doc.edit_field("load", load.id, "mw", "MW", f"{load.mw + 1 + k}", False)
        ts.append(time.perf_counter() - t)
    worst = max(ts)
    print(f"\nsuntingan: {[round(x * 1000, 1) for x in ts]} ms")
    assert worst <= 0.2, f"{worst * 1000:.0f} ms"


@pytest.mark.slow
def test_kanvas_gambar_ulang_dalam_1_detik(qapp_session):
    """Menggambar ulang skematik model 2.000 bus di offscreen."""
    from nusagrid.ui.schematic import SchematicView
    from nusagrid.ui.state import UiState

    doc = Document(realistic_2000(), sample=False)
    view = SchematicView(doc, UiState(doc))
    view.resize(1200, 800)
    ts = []
    for _ in range(3):
        t = time.perf_counter()
        view.rebuild()
        ts.append(time.perf_counter() - t)
    print(f"\nkanvas: {[round(x * 1000) for x in ts]} ms")
    assert min(ts) <= 1.0, f"{min(ts):.2f} s"


def spread_2000():
    """Seperti realistic_2000, tetapi tiap bus satu GI dan GI tersebar di seluruh Indonesia (95-141 BT, 10 LS-6 LU):
    kisi 50 x 40 berjitter yang disusuri berkelok, jadi saluran rantai menghubungkan GI bertetangga."""
    import random

    from nusagrid.core.geo import haversine_km
    from nusagrid.core.model import Bus, Gen, Line, Load, Network

    rnd = random.Random(11)
    cols, rows = 50, 40
    buses, lines, loads = [], [], []
    for r in range(rows):
        for c in range(cols):
            cc = c if r % 2 == 0 else cols - 1 - c
            i = len(buses)
            lat = -10.0 + 16.0 * (r + rnd.uniform(0.1, 0.9)) / rows
            lon = 95.0 + 46.0 * (cc + rnd.uniform(0.1, 0.9)) / cols
            tp = "Slack" if i == 0 else ("PV" if i % 20 == 0 else "PQ")
            buses.append(Bus(f"b{i}", f"B{i}", 150, tp, 2000, x=cc * 160.0, y=r * 120.0, site=f"s{i:04d}",
                             lat=round(lat, 5), lon=round(lon, 5)))
    for i in range(1, len(buses)):
        a, b = buses[i - 1], buses[i]
        ln = round(haversine_km(a.lat, a.lon, b.lat, b.lon) * rnd.uniform(1.0, 1.15), 2)
        lines.append(Line(f"L{i}", a.id, b.id, 150, ln, None, round(0.119 * rnd.uniform(0.97, 1.03), 4),
                          round(0.397 * rnd.uniform(0.97, 1.03), 4), round(rnd.uniform(250, 300), 1), 2000, 1))
        loads.append(Load(f"D{i}", f"D{i}", b.id, round(rnd.uniform(20, 80), 1), round(rnd.uniform(0.88, 0.98), 3)))
    gens = [Gen(f"G{i}", f"G{i}", "coal", round(rnd.uniform(80, 200), 1), 2000, None, f"b{i}") for i in range(0, len(buses), 20)]
    return Network(buses, lines, [], gens, loads, [])


@pytest.mark.slow
def test_peta_geser_dan_zoom_cepat(win):
    """Peta model 2.000 GI yang tersebar di Indonesia, di atas peta dasar bawaan: 20 langkah gulir masing-masing
    <= 50 ms (gambar ulang sinkron), satu langkah roda <= 50 ms, dan bangun ulang <= 300 ms (minimum dari 3 kali),
    termasuk bangun ulang setelah geseran selesai. Diukur pada tampilan "Sesuaikan" (seluruh Indonesia, ribuan titik)
    dan di Jawa mulai zoom 8; langkah roda membawanya ke zoom 8,5, tempat bangun ulang diukur (ribuan label kode GI
    dan saluran untuk seluruh model, sekitar 4.000)."""
    from PySide6.QtCore import QPointF

    from conftest import pump
    from test_ui_geomap import _frame, _idle, render_ready, show_map, site_nodes, wheel

    win.doc.replace_model(spread_2000(), "uji kinerja peta")
    pump()
    view = show_map(win)
    worst: dict = {}
    for name, where in (("sesuaikan", None), ("jawa z8", (-7.0, 110.0, 8.0))):
        if where is None:
            win.state.map_fit()
        else:
            win.state.set_map_view(*where)
        pump()
        render_ready(view)
        for _ in range(10):  # cincin ubin di sekitar layar
            _idle(50)
        assert len(site_nodes(view)) == 2000
        steps = []
        for _ in range(20):
            steps.append(_frame(view, QPointF(-25, -10)))
            _idle()
        c = QPointF(view.viewport().width() / 2, view.viewport().height() / 2)
        t = time.perf_counter()
        wheel(view, c, 120)
        roda = (time.perf_counter() - t) * 1000.0 + _frame(view)
        view._wheel_timer.stop()
        view._wheel_settle()
        rebuilds = []
        for _ in range(3):
            t = time.perf_counter()
            view.rebuild()
            rebuilds.append((time.perf_counter() - t) * 1000.0 + _frame(view))  # termasuk bingkai pertama
            _idle()
        settles = []
        for _ in range(3):  # geser, lalu bangun ulang seperti setelah geseran selesai (PAN_SETTLE_MS)
            view._scroll_by(QPointF(60, 30))
            t = time.perf_counter()
            view._pan_settle()
            settles.append((time.perf_counter() - t) * 1000.0 + _frame(view))
            _idle()
        labels = len(view.visible_labels())
        print(f"\npeta 2.000 GI ({name}, zoom {view.scene_zoom():.2f}, {labels} label): gulir maks {max(steps):.1f} ms, "
              f"median {sorted(steps)[10]:.1f} ms; roda {roda:.1f} ms; bangun ulang {[round(x) for x in rebuilds]} ms; "
              f"setelah geser {[round(x) for x in settles]} ms")
        worst[name] = (max(steps), roda, min(rebuilds), min(settles))
    for name, (step, roda, rebuild, settle) in worst.items():
        assert step <= 50.0 and roda <= 50.0, (name, step, roda)
        assert rebuild <= 300.0 and settle <= 300.0, (name, rebuild, settle)


def routed_2000():
    """spread_2000 dengan 3 titik belok per saluran: pada 1/4, 1/2, dan 3/4 garis lurusnya, digeser menyamping
    sampai 30 persen panjangnya (berkelok seperti rute sungguhan)."""
    import random

    rnd = random.Random(7)
    net = spread_2000()
    buses = net.bus_map()
    for ln in net.lines:
        a, b = buses[ln.a], buses[ln.b]
        dlat, dlon = b.lat - a.lat, b.lon - a.lon
        ln.route = tuple((round(a.lat + dlat * t - dlon * s, 6), round(a.lon + dlon * t + dlat * s, 6))
                         for t, s in ((0.25, rnd.uniform(-0.3, 0.3)), (0.5, rnd.uniform(-0.3, 0.3)),
                                      (0.75, rnd.uniform(-0.3, 0.3))))
    return net


@pytest.mark.slow
def test_kinerja_rute(win):
    """Peta model 2.000 GI dengan 3 titik belok per saluran (8.000 ruas): 20 langkah gulir dan 20 langkah seret GI
    masing-masing <= 50 ms (gambar ulang sinkron), dan bangun ulang <= 300 ms (minimum dari 3), pada tampilan
    "Sesuaikan" dan di Jawa pada zoom 8."""
    from PySide6.QtCore import QEvent, QPointF, Qt

    from conftest import pump
    from test_ui_geomap import _frame, _idle, mouse, render_ready, show_map, site_nodes

    win.doc.replace_model(routed_2000(), "uji kinerja rute")
    pump()
    view = show_map(win)
    worst: dict = {}
    for name, where in (("sesuaikan", None), ("jawa z8", (-7.0, 110.0, 8.0))):
        if where is None:
            win.state.map_fit()
        else:
            win.state.set_map_view(*where)
        pump()
        render_ready(view)
        for _ in range(10):  # cincin ubin di sekitar layar
            _idle(50)
        steps = []
        for _ in range(20):
            steps.append(_frame(view, QPointF(-25, -10)))
            _idle()
        # seret GI terdekat ke tengah layar yang tidak tertutup label
        c = QPointF(view.viewport().width() / 2, view.viewport().height() / 2)
        vt = view.viewportTransform()
        nodes = sorted(site_nodes(view), key=lambda n: (vt.map(n.scenePos()) - c).manhattanLength())
        node = next(n for n in nodes if view.site_node_at(vt.map(n.scenePos())) == n.ident)
        p = vt.map(node.scenePos())
        mouse(view, QEvent.Type.MouseButtonPress, p)
        _idle()  # GI terpilih: adegan dibangun ulang (bangun ulang dan bingkai pertamanya diukur di bawah)
        _frame(view)
        drags = []
        for k in range(1, 21):
            t = time.perf_counter()
            mouse(view, QEvent.Type.MouseMove, p + QPointF(6 * k, 3 * k), Qt.MouseButton.NoButton,
                  Qt.MouseButton.LeftButton)
            view.viewport().repaint()
            drags.append((time.perf_counter() - t) * 1000.0)
            _idle()
        assert view.editor.active
        view.editor.cancel()
        _idle()
        rebuilds = []
        for _ in range(3):
            t = time.perf_counter()
            view.rebuild()
            rebuilds.append((time.perf_counter() - t) * 1000.0 + _frame(view))  # termasuk bingkai pertama
            _idle()
        print(f"\nrute 2.000 GI ({name}, zoom {view.scene_zoom():.2f}): gulir maks {max(steps):.1f} ms, "
              f"median {sorted(steps)[10]:.1f} ms; "
              f"seret maks {max(drags):.1f} ms, median {sorted(drags)[10]:.1f} ms; "
              f"bangun ulang {[round(x) for x in rebuilds]} ms")
        worst[name] = (max(steps), max(drags), min(rebuilds))
    for name, (step, drag, rebuild) in worst.items():
        assert step <= 50.0 and drag <= 50.0, (name, step, drag)
        assert rebuild <= 300.0, (name, rebuild)


def shared_mbtiles(path, top: int = 8) -> str:
    """MBTiles raster z=0..top seperti skema MBTiles berbagi gambar: tabel ``map`` menunjuk satu baris ``images``
    (PNG kecil bermotif) untuk semua koordinat, dan ``tiles`` berupa view atas keduanya. minzoom = 0."""
    import sqlite3

    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QColor, QImage, QPainter

    img = QImage(256, 256, QImage.Format.Format_ARGB32)
    img.fill(QColor(236, 232, 220))
    p = QPainter(img)
    p.setPen(QColor(180, 170, 150))
    for k in range(0, 256, 32):  # kisi tipis: ubin tidak polos seperti peta sungguhan
        p.drawLine(k, 0, k, 255)
        p.drawLine(0, k, 255, k)
    p.end()
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    path = str(path)
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
            db.executemany("INSERT INTO metadata VALUES (?, ?)", {
                "name": "kinerja", "format": "png", "minzoom": "0", "maxzoom": str(top), "attribution": "© Uji"}.items())
            db.execute("CREATE TABLE images (tile_id TEXT PRIMARY KEY, tile_data BLOB)")
            db.execute("INSERT INTO images VALUES ('a', ?)", (bytes(ba),))
            db.execute("CREATE TABLE map (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_id TEXT)")
            for z in range(top + 1):
                n = 2 ** z
                db.executemany("INSERT INTO map VALUES (?, ?, ?, 'a')",
                               ((z, x, y) for x in range(n) for y in range(n)))
            db.execute("CREATE UNIQUE INDEX map_index ON map (zoom_level, tile_column, tile_row)")
            db.execute("CREATE VIEW tiles AS SELECT map.zoom_level AS zoom_level, map.tile_column AS tile_column, "
                       "map.tile_row AS tile_row, images.tile_data AS tile_data FROM map JOIN images "
                       "ON images.tile_id = map.tile_id")
    finally:
        db.close()
    return path


@pytest.mark.slow
def test_kinerja_lapisan_ubin(win, tmp_path, monkeypatch):
    """Peta model 2.000 GI dengan lapisan MBTiles lokal z=0-8 di atas peta dasar bawaan, pada tampilan "Sesuaikan"
    dan di Jawa pada zoom 8:

    - menyalakan lapisan = bangun ulang + bingkai pertama <= 300 ms, seperti bangun ulang lain (bingkai pertama
      sesudah bangun ulang 2.000 GI sudah 70-100 ms tanpa lapisan, jadi diukur dengan batas bangun ulang); bagian
      lapisan di bingkai itu (semua ubin terlihat dibaca dari sqlite dan didekode dingin) <= 50 ms;
    - satu bingkai gulir dengan semua ubin terlihat didekode dingin (memori pengunduh dikosongkan) dan 20 langkah
      gulir, masing-masing <= 50 ms (gambar ulang sinkron);
    - bangun ulang <= 300 ms (minimum dari 3), termasuk bingkai pertama."""
    from PySide6.QtCore import QPointF

    from conftest import pump
    from nusagrid.ui.tile_layer import TileLayerItem
    from nusagrid.ui.tile_settings import TileSettings
    from test_ui_geomap import _frame, _idle, render_ready, show_map, site_nodes

    layer_ms: list = []
    paint = TileLayerItem.paint

    def timed_paint(self, *args):
        t = time.perf_counter()
        paint(self, *args)
        layer_ms.append((time.perf_counter() - t) * 1000.0)

    monkeypatch.setattr(TileLayerItem, "paint", timed_paint)
    path = shared_mbtiles(tmp_path / "kinerja.mbtiles")
    win.doc.replace_model(spread_2000(), "uji kinerja lapisan ubin")
    pump()
    view = show_map(win)
    worst: dict = {}
    try:
        for name, where in (("sesuaikan", None), ("jawa z8", (-7.0, 110.0, 8.0))):
            view.set_tile_settings(TileSettings())  # lapisan mati: ubin berikutnya didekode dingin
            pump()
            if where is None:
                win.state.map_fit()
            else:
                win.state.set_map_view(*where)
            pump()
            render_ready(view)
            for _ in range(10):  # cincin ubin peta dasar di sekitar layar
                _idle(50)
            assert len(site_nodes(view)) == 2000
            view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=path))
            layer_ms.clear()
            t = time.perf_counter()
            view.rebuild()
            switch = (time.perf_counter() - t) * 1000.0 + _frame(view)  # bingkai pertama dengan lapisan
            switch_layer = sum(layer_ms)
            items = [i for i in view.scene().items() if isinstance(i, TileLayerItem)]
            assert len(items) == 1 and items[0].last_zoom is not None, "lapisan ubin tidak tergambar"
            f = view.tile_fetcher
            n_tiles = len(f._mem)
            assert n_tiles > 0
            _idle()
            f._mem.clear()  # semua ubin terlihat didekode lagi pada bingkai berikut
            f._absent.clear()
            cold = _frame(view, QPointF(-25, -10))
            _idle()
            steps = []
            for _ in range(20):
                steps.append(_frame(view, QPointF(-25, -10)))
                _idle()
            rebuilds = []
            for _ in range(3):
                t = time.perf_counter()
                view.rebuild()
                rebuilds.append((time.perf_counter() - t) * 1000.0 + _frame(view))  # termasuk bingkai pertama
                _idle()
            print(f"\nlapisan ubin 2.000 GI ({name}, zoom {view.scene_zoom():.2f}, ubin z={items[0].last_zoom}, "
                  f"{n_tiles} ubin): menyalakan {switch:.0f} ms (lapisan {switch_layer:.1f} ms); "
                  f"bingkai dingin {cold:.1f} ms; gulir maks {max(steps):.1f} ms, median {sorted(steps)[10]:.1f} ms; "
                  f"bangun ulang {[round(x) for x in rebuilds]} ms")
            worst[name] = (switch_layer, max([cold] + steps), switch, min(rebuilds))
    finally:
        view.set_tile_settings(TileSettings())  # Windows: berkas MBTiles dilepas sebelum tmp_path dibersihkan
        pump()
    for name, (layer, step, switch, rebuild) in worst.items():
        assert layer <= 50.0 and step <= 50.0, (name, layer, step)
        assert switch <= 300.0 and rebuild <= 300.0, (name, switch, rebuild)

"""Tes kinerja model 2.000 bus. Hanya berjalan dengan NUSAGRID_PERF=1."""
import os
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


N_NOISE = 96  # gambar ubin berbeda; koordinat memilih salah satunya, jadi ubin bertetangga hampir selalu berbeda


def noise_pngs(n: int = N_NOISE, seed: int = 7) -> list[bytes]:
    """PNG 256×256 berisik seperti ubin peta sungguhan (masing-masing 10–20 KB, dekode sekitar 0,5 ms), dibuat sekali
    per tes: warna dasar acak per ubin dan bintik 2×2 px acak."""
    import numpy as np
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QImage

    rng = np.random.default_rng(seed)
    out = []
    for _ in range(n):
        base = rng.integers(90, 200, 3)
        spots = rng.integers(0, 2, (128, 128, 3)) * 60
        arr = np.ascontiguousarray(np.repeat(np.repeat(spots, 2, 0), 2, 1) + base, dtype=np.uint8)
        img = QImage(arr.data, 256, 256, 3 * 256, QImage.Format.Format_RGB888).copy()
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        buf.close()
        out.append(bytes(ba))
    return out


def _pick(x: int, y: int) -> int:
    return (x * 31 + y * 17) % N_NOISE


def shared_mbtiles(path, images: list[bytes], top: int = 8) -> str:
    """MBTiles raster z=0..top seperti skema MBTiles berbagi gambar: tabel ``map`` menunjuk salah satu baris
    ``images`` (ubin berisik berbeda) untuk tiap koordinat, dan ``tiles`` berupa view atas keduanya. minzoom = 0."""
    import sqlite3

    path = str(path)
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
            db.executemany("INSERT INTO metadata VALUES (?, ?)", {
                "name": "kinerja", "format": "png", "minzoom": "0", "maxzoom": str(top), "attribution": "© Uji"}.items())
            db.execute("CREATE TABLE images (tile_id TEXT PRIMARY KEY, tile_data BLOB)")
            db.executemany("INSERT INTO images VALUES (?, ?)", ((str(k), d) for k, d in enumerate(images)))
            db.execute("CREATE TABLE map (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_id TEXT)")
            for z in range(top + 1):
                n = 2 ** z
                db.executemany("INSERT INTO map VALUES (?, ?, ?, ?)",
                               ((z, x, y, str(_pick(x, y))) for x in range(n) for y in range(n)))
            db.execute("CREATE UNIQUE INDEX map_index ON map (zoom_level, tile_column, tile_row)")
            db.execute("CREATE VIEW tiles AS SELECT map.zoom_level AS zoom_level, map.tile_column AS tile_column, "
                       "map.tile_row AS tile_row, images.tile_data AS tile_data FROM map JOIN images "
                       "ON images.tile_id = map.tile_id")
    finally:
        db.close()
    return path


XYZ_OFFLINE = "https://ubin.invalid/{z}/{x}/{y}.png"  # offline=True: tidak pernah dihubungi


def filled_tile_cache(path, images: list[bytes], top: int = 8) -> None:
    """Cache disk XYZ berisi ubin berisik z=0..top di sekitar Indonesia (lintang 25 LS–25 LU, bujur 80–160 BT),
    seperti setelah wilayah itu pernah dilihat daring."""
    from nusagrid.core.geo import project, world_px
    from nusagrid.core.tile_store import TileCache
    from nusagrid.core.tiles import source_id

    c = TileCache(str(path), 2000 * 1024 * 1024)
    src = source_id(XYZ_OFFLINE)
    rows = []
    for z in range(top + 1):
        side = world_px(0.0)  # sisi dunia pada zoom 0
        x0, y0 = project(25.0, 80.0, 0.0)
        x1, y1 = project(-25.0, 160.0, 0.0)
        n = 2 ** z
        for x in range(max(0, int(x0 / side * n)), min(n, int(x1 / side * n) + 1)):
            for y in range(max(0, int(y0 / side * n)), min(n, int(y1 / side * n) + 1)):
                rows.append((src, z, x, y, images[_pick(x, y)]))
    with c._db:  # sekali jalan; put() per ubin memangkas dan menulis satu per satu
        c._db.executemany("INSERT OR REPLACE INTO tiles VALUES (?, ?, ?, ?, ?, ?, 0)",
                          [(s, z, x, y, d, len(d)) for s, z, x, y, d in rows])
    c.close()


def size_map_viewport(win, view, w: int = 1600, h: int = 900) -> None:
    """Jendela diubah ukurannya sampai viewport peta sekitar w × h px (peta dimaksimalkan pada layar 1080p)."""
    from conftest import pump

    for _ in range(4):
        vp = view.viewport()
        win.resize(win.width() + w - vp.width(), win.height() + h - vp.height())
        pump()
    vp = view.viewport()
    assert abs(vp.width() - w) <= 40 and abs(vp.height() - h) <= 40, (vp.width(), vp.height())


@pytest.mark.slow
def test_kinerja_lapisan_ubin(win, tmp_path, monkeypatch):
    """Peta model 2.000 GI dengan lapisan ubin di atas peta dasar bawaan, dari dua sumber: MBTiles lokal z=0-8 dan
    cache disk XYZ (offline, tanpa jaringan), keduanya berisi ubin berisik 10-20 KB yang berbeda-beda. Tiga tampilan:
    "Sesuaikan", Jawa zoom 8, dan Jawa zoom 7,6 (ubin z=8 diperkecil, paling banyak ubin di layar). Dua ukuran
    viewport peta: bawaan tes (sekitar 780 × 670) dan 1600 × 900 (peta dimaksimalkan pada layar 1080p).

    Untuk tiap ukuran, tampilan, dan sumber:

    - menyalakan lapisan = bangun ulang + bingkai pertama <= 300 ms, seperti bangun ulang lain (bingkai pertama
      sesudah bangun ulang 2.000 GI sudah 70-100 ms tanpa lapisan, jadi diukur dengan batas bangun ulang);
    - satu bingkai gulir dengan semua ubin terlihat dingin (memori pengunduh dikosongkan, seperti sesudah zoom ubin
      berganti) dan 20 langkah gulir (gambar ulang sinkron);
    - bangun ulang <= 300 ms (minimum dari 3), termasuk bingkai pertama;
    - bagian lapisan di setiap bingkai itu (termasuk bingkai menyalakan dan bingkai dingin) <= DECODE_BUDGET_MS + 10
      ms: baca disk dan dekode sinkron dibatasi anggaran, sisanya ditunda ke putaran peristiwa berikut.

    Setiap bingkai utuh <= 50 ms diperiksa pada ukuran bawaan. Pada 1600 × 900 bingkai utuh peta 2.000 GI tanpa
    lapisan pun sudah bisa melewati 50 ms (jaringan dan peta dasar, sebelum tahap 3; dicetak sebagai pembanding),
    jadi di sana yang diperiksa bagian lapisannya."""
    from PySide6.QtCore import QPointF

    from conftest import pump
    from nusagrid.ui.tile_layer import DECODE_BUDGET_MS, TileLayerItem
    from nusagrid.ui.tile_settings import TileSettings
    from test_ui_geomap import _frame, _idle, render_ready, show_map, site_nodes

    layer_ms: list = []
    paint = TileLayerItem.paint

    def timed_paint(self, *args):
        t = time.perf_counter()
        paint(self, *args)
        layer_ms.append((time.perf_counter() - t) * 1000.0)

    def frame(step=None) -> tuple[float, float]:
        """(bingkai utuh, bagian lapisan) dalam ms."""
        layer_ms.clear()
        total = _frame(view, step)
        return total, sum(layer_ms)

    monkeypatch.setattr(TileLayerItem, "paint", timed_paint)
    images = noise_pngs()
    assert all(10_000 <= len(d) <= 20_000 for d in images), sorted(len(d) for d in images)[::20]
    path = shared_mbtiles(tmp_path / "kinerja.mbtiles", images)
    monkeypatch.setenv("NUSAGRID_TILE_CACHE", str(tmp_path / "tiles.sqlite"))
    filled_tile_cache(tmp_path / "tiles.sqlite", images)
    sources = {"mbtiles": TileSettings(mode="mbtiles", mbtiles=path),
               "xyz cache": TileSettings(mode="xyz", url=XYZ_OFFLINE, offline=True)}
    win.doc.replace_model(spread_2000(), "uji kinerja lapisan ubin")
    pump()
    view = show_map(win)
    worst: dict = {}
    step = QPointF(-25, -10)
    try:
        for size in ("bawaan", "1600x900"):
            if size == "1600x900":
                size_map_viewport(win, view, 1600, 900)
            vp = view.viewport()
            for name, where in (("sesuaikan", None), ("jawa z8", (-7.0, 110.0, 8.0)),
                                ("jawa z7,6", (-7.0, 110.0, 7.6))):
                for src, settings in sources.items():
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
                    base = []  # pembanding: gulir yang sama tanpa lapisan
                    for _ in range(20):
                        base.append(frame(step)[0])
                        _idle()
                    view.set_tile_settings(settings)
                    layer_ms.clear()
                    t = time.perf_counter()
                    view.rebuild()
                    _first, switch_layer = frame()  # bingkai pertama dengan lapisan
                    switch = (time.perf_counter() - t) * 1000.0  # bangun ulang + bingkai pertama
                    items = [i for i in view.scene().items() if isinstance(i, TileLayerItem)]
                    assert len(items) == 1 and items[0].last_zoom is not None, "lapisan ubin tidak tergambar"
                    f = view.tile_fetcher
                    for _ in range(20):  # ubin yang ditunda anggaran dekode dimuat di putaran peristiwa
                        _idle()
                    n_tiles = len(f._mem)
                    assert n_tiles > 0 and not f._running and not f._queue  # tanpa jaringan
                    f._mem.clear()  # semua ubin terlihat didekode lagi pada bingkai berikut
                    f._absent.clear()
                    cold = frame(step)
                    _idle()
                    steps = []
                    for _ in range(20):
                        steps.append(frame(step))
                        _idle()
                    rebuilds = []
                    for _ in range(3):
                        t = time.perf_counter()
                        view.rebuild()
                        _frame(view)
                        rebuilds.append((time.perf_counter() - t) * 1000.0)  # termasuk bingkai pertama
                        _idle()
                    frames = [cold] + steps
                    print(f"\nlapisan ubin 2.000 GI ({vp.width()}x{vp.height()}, {name}, {src}, "
                          f"zoom {view.scene_zoom():.2f}, ubin z={items[0].last_zoom}, {n_tiles} ubin): "
                          f"menyalakan {switch:.0f} ms (lapisan {switch_layer:.1f} ms); "
                          f"bingkai dingin {cold[0]:.1f} ms (lapisan {cold[1]:.1f} ms); "
                          f"gulir maks {max(s[0] for s in steps):.1f} ms, median {sorted(s[0] for s in steps)[10]:.1f} ms; "
                          f"lapisan maks {max(s[1] for s in frames):.1f} ms; "
                          f"tanpa lapisan gulir maks {max(base):.1f} ms, median {sorted(base)[10]:.1f} ms; "
                          f"bangun ulang {[round(x) for x in rebuilds]} ms")
                    worst[(size, name, src)] = (max([switch_layer] + [s[1] for s in frames]),
                                                max(s[0] for s in frames), switch, min(rebuilds))
    finally:
        view.set_tile_settings(TileSettings())  # Windows: berkas MBTiles dan cache dilepas sebelum tmp_path dibersihkan
        pump()
    for key, (layer, frame_ms, switch, rebuild) in worst.items():
        assert layer <= DECODE_BUDGET_MS + 10.0, (key, layer)
        assert switch <= 300.0 and rebuild <= 300.0, (key, switch, rebuild)
        if key[0] == "bawaan":
            assert frame_ms <= 50.0, (key, frame_ms)


# Skala spread_2000 untuk deret waktu: rantai 2.000 bus 150 kV aslinya (beban ±99 GW, saluran ratusan km) tidak
# konvergen pada mesin native. Panjang saluran dan beban dikali 0,02 (beban ±2 GW): aliran daya native pada beban
# puncak (level 1,0) konvergen sampai skala 0,03, jadi 0,02 memberi ruang untuk setiap jam setahun profil tipikal.
TS_SCALE = 0.02


def spread_2000_ts():
    """spread_2000 dengan panjang saluran dan beban dikali TS_SCALE; tetap 2.000 bus dan 1.999 saluran."""
    net = spread_2000()
    for l in net.lines:
        l.len = round(l.len * TS_SCALE, 4)
    for d in net.loads:
        d.mw = round(d.mw * TS_SCALE, 4)
    return net


@pytest.mark.slow
def test_kinerja_deret_waktu():
    """Deret waktu native: spread_2000_ts (2.000 bus, skala TS_SCALE) 8.760 jam <= 180 s dengan semua jam konvergen,
    dan model contoh 24 jam <= 1 s (minimum dari 3 kali)."""
    from nusagrid.core.sample import init_model
    from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series

    net = init_model()
    ts = []
    for _ in range(3):
        t = time.perf_counter()
        res = run_time_series(net, 2026, TimeSeriesOptions(start=0, hours=24))
        ts.append(time.perf_counter() - t)
    print(f"\nmodel contoh 24 jam: {[round(x * 1000) for x in ts]} ms; status={res.status}")
    assert res.ok.all() and min(ts) <= 1.0

    net = spread_2000_ts()
    assert len(net.buses) == 2000
    t = time.perf_counter()
    res = run_time_series(net, 2026, TimeSeriesOptions(start=0, hours=8760))
    dt = time.perf_counter() - t
    print(f"spread_2000_ts 8.760 jam: {dt:.1f} s ({dt / 8760 * 1000:.1f} ms per jam); jam ok={int(res.ok.sum())}; "
          f"status={res.status}")
    assert res.ok.all()
    assert dt <= 180.0, f"{dt:.1f} s"


@pytest.mark.slow
def test_kinerja_deret_waktu_oltc():
    """Ukur saja (tanpa batas): spread_2000_ts dengan satu OLTC 150/20 kV (beban 40 MW di sisi 20 kV), 8.760 jam,
    kendali tap per jam aktif."""
    from nusagrid.core.model import Bus, Load, Trafo
    from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series

    net = spread_2000_ts()
    net.buses.append(Bus("x20", "GD X", 20, "PQ", 2000))
    net.trafos.append(Trafo(
        "T-X", "Trafo GD X", "b1000", "x20", 60.0, 12.0, 2000, vkr=0.4, kv_hv=150.0, kv_lv=20.0, tap_side="hv",
        tap_pos=0.0, tap_neutral=0.0, tap_min=-9.0, tap_max=9.0, tap_step=1.25, oltc=True, ctrl_vmin=0.985,
        ctrl_vmax=1.015,
    ))
    net.loads.append(Load("DX", "Beban GD X", "x20", 40.0, 0.9))
    t = time.perf_counter()
    res = run_time_series(net, 2026, TimeSeriesOptions(start=0, hours=8760))
    dt = time.perf_counter() - t
    pos = res.ctrl_pos[:, 0]
    print(f"\nspread_2000_ts + 1 OLTC 8.760 jam: {dt:.1f} s ({dt / 8760 * 1000:.1f} ms per jam); jam ok={int(res.ok.sum())}; "
          f"operasi tap={res.ctrl_ops.get('trafo:T-X')}; posisi {pos.min():.0f}..{pos.max():.0f}; "
          f"TS07={sum(1 for i in res.issues if i.rule == 'TS07')}; status={res.status}")
    assert res.ctrl_keys == ["trafo:T-X"] and res.ctrl_ops["trafo:T-X"] > 0


@pytest.mark.slow
def test_penggeser_jam_100_ms(win, monkeypatch):
    """Penggeser jam deret waktu pada spread_2000_ts (2.000 bus), hasil 24 jam: 10 perubahan jam berturutan
    (set_ts_hour sampai processEvents selesai: retag kanvas, gambar ulang, dan pembaruan jam halaman Deret waktu)
    di skematik dan peta, median <= 100 ms; maksimum dicetak."""
    import statistics

    from PySide6.QtWidgets import QApplication

    from conftest import pump
    from nusagrid.engine import timeseries
    from nusagrid.engine.timeseries import TimeSeriesOptions
    from nusagrid.ui.geomap import GeoView
    from nusagrid.ui.schematic import SchematicView

    win.doc.replace_model(spread_2000_ts(), "uji kinerja penggeser jam")
    pump()
    st = win.state
    st.set_study("ts")
    pump()
    start, hours = st.ts_selection()
    res = timeseries.run_time_series(win.doc.net, win.doc.year, TimeSeriesOptions(
        start=start, hours=hours, pf=PowerFlowOptions(**st.pf_options())))
    st._set_ts_result(res)
    pump()
    assert st.ts_status() == "fresh" and res.hours == 24
    spent: list = []
    for cls in (SchematicView, GeoView):
        def timed(self, ov, _real=cls.retag):
            t = time.perf_counter()
            try:
                return _real(self, ov)
            finally:
                spent.append((time.perf_counter() - t) * 1000.0)

        monkeypatch.setattr(cls, "retag", timed)

    def slide(name):
        st.set_view(name)
        pump()
        st.set_ts_hour(None)
        pump()
        st.set_ts_hour(0)  # terburuk -> per jam: bangun ulang sekali, tidak diukur
        pump()
        spent.clear()
        ts = []
        for row in range(1, 11):
            t = time.perf_counter()
            st.set_ts_hour(row)
            QApplication.processEvents()
            ts.append((time.perf_counter() - t) * 1000.0)
        assert len(spent) == 10, spent  # setiap perubahan jam lewat retag, tanpa bangun ulang
        return ts, list(spent)

    st.set_rtab("pf")  # halaman Deret waktu tampil: pembaruan jamnya ikut diukur
    pump()
    out = {}
    for name in ("skema", "geo"):
        ts, canvas = out[name] = slide(name)
        print(f"\npenggeser jam {name}: jalur lengkap median {statistics.median(ts):.1f} ms, maks {max(ts):.1f} ms "
              f"(retag median {statistics.median(canvas):.1f} ms, maks {max(canvas):.1f} ms)")
    for name, (ts, _canvas) in out.items():
        assert statistics.median(ts) <= 100.0, (name, ts)


def year_like(net):
    """Hasil setahun buatan dengan ukuran spread_2000_ts (8.760 jam x 2.000 bus dan 1.999 saluran, float32): biaya
    grafik dan peta panas hanya bergantung pada ukuran larik, jadi hitungan 3 menit tidak perlu diulang di sini."""
    from dataclasses import asdict

    import numpy as np

    from nusagrid.engine.postprocess import model_hash
    from nusagrid.engine.schema import Limits
    from nusagrid.engine.timeseries import TimeSeriesResult

    rng = np.random.default_rng(3)
    nb, nl, h = len(net.buses), len(net.lines), 8760
    zeros = np.zeros(h)
    return TimeSeriesResult(
        2026, 0, h, [b.id for b in net.buses], [f"line:{l.id}" for l in net.lines], [],
        (0.95 + 0.1 * rng.random((h, nb))).astype(np.float32), (100 * rng.random((h, nl))).astype(np.float32),
        np.zeros((h, 0), dtype=np.float32), zeros, zeros, zeros, np.ones(h, dtype=bool), zeros,
        meta={"model_hash": model_hash(net), "options": {"limits": asdict(Limits())}})


@pytest.mark.slow
def test_grafik_setahun_cepat(qapp_session):
    """Grafik setahun (TsChart.set_series) pada ukuran spread_2000_ts <= 100 ms, minimum dari 3, untuk bus dan saluran;
    peta panas (TsHeatmap.set_data) dicetak."""
    from conftest import pump
    from nusagrid.ui.ts_charts import TsChart, TsHeatmap

    net = spread_2000_ts()
    res = year_like(net)
    chart, heat = TsChart(), TsHeatmap()
    chart.resize(348, 200)
    heat.resize(348, 72)
    chart.show()
    heat.show()
    pump()
    out = {}
    for key in (f"bus:{res.bus_ids[1000]}", res.branch_keys[500]):
        ts, hs = [], []
        for _ in range(3):
            t = time.perf_counter()
            chart.set_series(res, key, 4000)
            pump(1)
            ts.append((time.perf_counter() - t) * 1000.0)
            t = time.perf_counter()
            heat.set_data(res, key)
            heat.repaint()
            hs.append((time.perf_counter() - t) * 1000.0)
        out[key] = min(ts)
        print(f"\ngrafik setahun {key}: {[round(x, 1) for x in ts]} ms, {chart.points()} titik; "
              f"peta panas {[round(x, 1) for x in hs]} ms")
    chart.close()
    heat.close()
    for key, ms in out.items():
        assert ms <= 100.0, (key, ms)


@pytest.mark.slow
def test_kinerja_kapasitas_tampung():
    """Kapasitas tampung native, mode profil (K = 6), target putusan R4-d: model contoh, semua bus, PLTS dan beban
    <= 5 s; satu bus spread_2000_ts (PLTS) <= 3 s; 200 bus spread_2000_ts tersebar merata (PLTS, jalur proses ganda)
    <= 1,2 s per bus, dengan ekstrapolasi ke semua bus. Semua waktu dicetak dulu, baru dinilai."""
    from nusagrid.core.sample import init_model
    from nusagrid.engine.hosting import MP_MIN_BUSES, HostingOptions, _workers, run_hosting_capacity

    net = init_model()
    t = time.perf_counter()
    res = run_hosting_capacity(net, 2026, HostingOptions(kinds=("pv", "load")))
    dt0 = time.perf_counter() - t
    n0 = res.summary["computed"]
    print(f"\nmodel contoh, {n0} bus, PLTS + beban: {dt0:.2f} s ({dt0 / max(n0, 1) * 1000:.0f} ms per bus)")

    net = spread_2000_ts()
    t = time.perf_counter()
    res = run_hosting_capacity(net, 2026, HostingOptions(kinds=("pv",), buses=("b1000",)))
    dt1 = time.perf_counter() - t
    print(f"spread_2000_ts satu bus PLTS: {dt1:.2f} s; hasil {res.buses[0].pv}")

    ids = [b.id for b in net.buses]
    subset = tuple(ids[:: len(ids) // 200][:200])  # 200 bus tersebar merata
    assert len(subset) == 200 >= MP_MIN_BUSES  # jalur proses ganda
    t = time.perf_counter()
    res = run_hosting_capacity(net, 2026, HostingOptions(kinds=("pv",), buses=subset))
    dt = time.perf_counter() - t
    n = res.summary["computed"]
    per_bus = dt / max(n, 1)
    print(f"spread_2000_ts {n} bus PLTS, {_workers(HostingOptions(), n)} proses: {dt:.1f} s "
          f"({per_bus * 1000:.0f} ms per bus); ekstrapolasi {len(ids) - 1} bus: {per_bus * (len(ids) - 1):.0f} s")
    assert n0 > 0 and dt0 <= 5.0, f"model contoh {dt0:.2f} s"
    assert dt1 <= 3.0, f"satu bus {dt1:.2f} s"
    assert n > 0 and per_bus <= 1.2, f"200 bus {per_bus * 1000:.0f} ms per bus"


@pytest.mark.slow
def test_kinerja_kapasitas_tampung_tahap2():
    """Kapasitas tampung tahap 2. Model contoh, semua bus, PLTS: dengan kriteria hubung singkat <= 1,2 x tanpa + 0,5 s
    (minimum dari 3, bergantian). `check_year` model contoh (dua hitungan 8.760 jam) <= 2,2 x satu `run_time_series`
    8.760 jam model yang sama, diukur beruntun. Overlay kanvas `spread_2000` semua bus (bangun dan `bus_status` semua
    bus, hasil buatan) <= 50 ms. Semua waktu dicetak dulu, baru dinilai."""
    from nusagrid.core.sample import init_model
    from nusagrid.engine.hosting import HostingBus, HostingOptions, HostingResult, KindResult, run_hosting_capacity
    from nusagrid.engine.hosting_year import check_year
    from nusagrid.engine.present_study import HcOverlay
    from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series

    net = init_model()
    plain, with_sc = [], []
    for _ in range(3):
        for sc, out in ((False, plain), (True, with_sc)):
            t = time.perf_counter()
            res = run_hosting_capacity(net, 2026, HostingOptions(kinds=("pv",), sc=sc))
            out.append(time.perf_counter() - t)
    n0, dt_plain, dt_sc = res.summary["computed"], min(plain), min(with_sc)
    print(f"\nmodel contoh, {n0} bus, PLTS: tanpa sc {dt_plain:.2f} s, dengan sc {dt_sc:.2f} s "
          f"(batas {1.2 * dt_plain + 0.5:.2f} s)")

    opt = HostingOptions()
    bus = "smb"
    mw = next(b for b in res.buses if b.id == bus).pv.mw
    t = time.perf_counter()
    ts = run_time_series(net, 2026, TimeSeriesOptions(start=0, hours=8760, pf=opt.pf, curtail=True))
    dt_ts = time.perf_counter() - t
    print(f"model contoh, satu deret waktu 8.760 jam: {dt_ts:.1f} s; jam ok={int(ts.ok.sum())}", flush=True)
    t = time.perf_counter()
    chk = check_year(net, 2026, bus, "pv", mw, opt)
    dt_chk = time.perf_counter() - t
    print(f"periksa setahun PLTS {mw:.2f} MW di {bus}: {dt_chk:.1f} s ({dt_chk / dt_ts:.2f} x satu deret waktu); jam "
          f"melanggar tanpa {chk.viol_base}, dengan {chk.viol_with}, baru {chk.viol_new}", flush=True)

    net = spread_2000()
    buses = [HostingBus(b.id, b.id, b.kv, 0, KindResult(float(i % 97), "ok", "v_high", b.id, 12, "1 Jan 12.00", 1.051))
             for i, b in enumerate(net.buses)]
    result = HostingResult(2026, HostingOptions(kinds=("pv",)), buses)
    ov_ms = []
    for _ in range(3):
        t = time.perf_counter()
        ov = HcOverlay(result, "pv")
        found = [ov.bus_status(b.id) for b in net.buses]
        ov_ms.append((time.perf_counter() - t) * 1000)
    print(f"overlay spread_2000 {len(found)} bus: {[round(x, 1) for x in ov_ms]} ms")

    assert n0 > 0 and dt_sc <= 1.2 * dt_plain + 0.5, f"sc {dt_sc:.2f} s, tanpa {dt_plain:.2f} s"
    assert mw > 0 and ts.ok.any() and dt_chk <= 2.2 * dt_ts, f"periksa {dt_chk:.1f} s, deret waktu {dt_ts:.1f} s"
    assert len(found) == len(net.buses) and all(found) and min(ov_ms) <= 50.0, f"overlay {min(ov_ms):.1f} ms"


@needs_pp
@pytest.mark.slow
def test_kinerja_opf():
    """OPF tahap 1 (spesifikasi §10): model contoh AC <= 2 s, IEEE 118 AC <= 5 s, 2.006 bus DC <= 10 s dan AC <= 120 s.

    Model contoh = `opf_ref.contoh_opf()` (model asli tidak layak OPF pada 2026) dengan opsi bawaan; 2.006 bus =
    `opf_ref.chain118(17)` (`spread_2000` tidak layak OPF: beban jauh di atas kapasitas). Yang diukur `run_opf` dalam
    satu proses, tanpa waktu memulai proses pekerja antarmuka."""
    import math

    import pandapower  # noqa: F401  impor sekali per proses, di luar yang diukur

    from nusagrid.core.import_mpc import import_matpower
    from nusagrid.engine.opf import OpfOptions, run_opf
    from nusagrid.engine.schema import AVAIL_DEFAULT
    from opf_ref import DATA, chain118, contoh_opf

    def ieee(mode):  # kondisi uji IEEE (§12.6): batas 0,94-1,06 pu, tanpa batas termal, ketersediaan 1
        pf = PowerFlowOptions(availability={tp: 1.0 for tp in AVAIL_DEFAULT})
        return OpfOptions(mode=mode, cond="level", v_min=0.94, v_max=1.06, thermal=math.inf, pf=pf)

    big = chain118(17)
    cases = (
        ("model contoh AC", contoh_opf(), OpfOptions(), 2.0),
        ("IEEE 118 AC", import_matpower(str(DATA / "case118.m")).net, ieee("ac"), 5.0),
        ("2.006 bus DC", big, ieee("dc"), 10.0),
        ("2.006 bus AC", big, ieee("ac"), 120.0),
    )
    slow = []
    for name, net, opt, limit in cases:
        t = time.perf_counter()
        res = run_opf(net, 2026, opt)
        dt = time.perf_counter() - t
        print(f"\nOPF {name}: {dt:.2f} s (batas {limit:.0f} s); status={res.status}; bus={len(res.buses)}; "
              f"pembangkit={len(res.gens)}")
        assert res.status == "optimal", (name, res.status, [i.det for i in res.issues if i.sev == "alarm"])
        if dt > limit:
            slow.append(f"{name}: {dt:.2f} s > {limit:.0f} s")
    assert not slow, slow


def spread_2000_ts_vvo():
    """spread_2000_ts ditambah 10 GD 150/20 kV yang tersebar di rantai (tiap 190 bus): trafo OLTC (-9..9, 1,25 %),
    beban 30 MW, dan kapasitor berkendali 4 x 4 Mvar di sisi 20 kV. Jaringan 2.010 bus; tuas VVO-nya 10 tap, 10
    kapasitor, dan setelan tegangan pembangkit bus slack/PV bawaan spread_2000."""
    from nusagrid.core.model import Bus, Cap, Load, Trafo

    net = spread_2000_ts()
    for j in range(10):
        net.buses.append(Bus(f"x{j}", f"GD {j}", 20, "PQ", 2000))
        net.trafos.append(Trafo(
            f"T-X{j}", f"Trafo GD {j}", f"b{100 + 190 * j}", f"x{j}", 60.0, 12.0, 2000, vkr=0.4, kv_hv=150.0,
            kv_lv=20.0, tap_side="hv", tap_pos=0.0, tap_neutral=0.0, tap_min=-9.0, tap_max=9.0, tap_step=1.25,
            oltc=True, ctrl_vmin=0.985, ctrl_vmax=1.015,
        ))
        net.loads.append(Load(f"DX{j}", f"Beban GD {j}", f"x{j}", 30.0, 0.85))
        net.caps.append(Cap(f"K-X{j}", f"Kapasitor GD {j}", f"x{j}", 4.0, 2000, steps=4, step=0, ctrl=True,
                            ctrl_vmin=0.985, ctrl_vmax=1.015))
    return net


@pytest.mark.slow
def test_kinerja_vvo():
    """VVO tahap 2 (spesifikasi §9): satu jam `contoh_vvo()` < 2 s; satu jam `chain_vvo(17)` (2.006 bus, tegangan
    0,94-1,06 pu, termal tak terbatas) < 20 s; 8.760 jam `contoh_vvo()` < 180 s; 8.760 jam 2.000 bus <= 5 x deret
    waktu biasa pada jaringan yang sama.

    Jaringan periode 2.000 bus = `spread_2000_ts_vvo()`, bukan `chain_vvo(17)`: deret waktu dengan profil pada
    `chain_vvo(17)` tidak konvergen pada satu jam pun (0 dari 24 jam yang dicoba), jadi tidak ada pembanding.
    Deret waktu biasa diukur sebelum dan sesudah VVO (petunjuk CPU melambat); rasio ditegaskan terhadap yang
    sebelum."""
    import math

    from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series
    from nusagrid.engine.vvo import VvoOptions, run_vvo
    from vvo_ref import chain_vvo, contoh_vvo

    slow = []

    def timed(name, fn):
        t = time.perf_counter()
        res = fn()
        dt = time.perf_counter() - t
        print(f"\n{name}: {dt:.2f} s", flush=True)
        return res, dt

    hours = (
        ("satu jam model contoh", contoh_vvo(), VvoOptions(), 2.0),
        ("satu jam chain_vvo(17)", chain_vvo(17), VvoOptions(v_min=0.94, v_max=1.06, thermal=math.inf), 20.0),
    )
    for name, net, opt, limit in hours:
        res, dt = timed(f"VVO {name}", lambda: run_vvo(net, 2026, opt))
        print(f"  batas {limit:.0f} s; status={res.status}; bus={len(res.buses)}; tuas={len(res.levers)}; "
              f"aliran daya={res.n_pf}; rugi {res.loss_before:.3f} -> {res.loss_after:.3f} MW")
        assert res.status == "ok" and res.levers, (name, res.status)
        if not dt < limit:
            slow.append(f"{name}: {dt:.2f} s >= {limit:.0f} s")

    year = VvoOptions(scope="period", start=0, hours=8760)

    res, dt = timed("VVO 8.760 jam model contoh", lambda: run_vvo(contoh_vvo(), 2026, year))
    per = res.period
    print(f"  batas 180 s; status={res.status}; aliran daya={res.n_pf}; rugi {res.loss_before:.0f} -> "
          f"{res.loss_after:.0f} MWh; operasi tap {per.tap_ops_base} -> {per.tap_ops_vvo}; jam gagal="
          f"{len(per.failed_hours)}")
    assert res.status != "failed" and res.n_pf > 0
    if not dt < 180.0:
        slow.append(f"8.760 jam model contoh: {dt:.1f} s >= 180 s")

    net = spread_2000_ts_vvo()
    topt = TimeSeriesOptions(start=0, hours=8760)
    ts, dt_ts = timed("deret waktu 8.760 jam 2.000 bus (sebelum VVO)", lambda: run_time_series(net, 2026, topt))
    assert ts.ok.all()
    res, dt = timed("VVO 8.760 jam 2.000 bus", lambda: run_vvo(net, 2026, year))
    per = res.period
    print(f"  status={res.status}; aliran daya={res.n_pf}; rugi {res.loss_before:.0f} -> {res.loss_after:.0f} MWh; "
          f"operasi tap {per.tap_ops_base} -> {per.tap_ops_vvo}; jam gagal={len(per.failed_hours)}")
    assert res.status != "failed" and res.n_pf > 0
    _, dt_after = timed("deret waktu 8.760 jam 2.000 bus (sesudah VVO)", lambda: run_time_series(net, 2026, topt))
    print(f"  rasio VVO / deret waktu: {dt / dt_ts:.2f} x (terhadap pengukuran sesudah: {dt / dt_after:.2f} x); "
          "sasaran <= 5 x")
    if not dt <= 5.0 * dt_ts:
        slow.append(f"8.760 jam 2.000 bus: {dt / dt_ts:.2f} x deret waktu > 5 x")
    assert not slow, slow


def spread_2000_ts_bess():
    """spread_2000_ts ditambah 10 BESS 20 MW / 40 MWh (efisiensi, SOC, dan keausan bawaan) di 10 GI tersebar sepanjang
    rantai (tiap 190 bus), beroperasi sejak 2000. Jaringan OPF periode 2.000 bus (spesifikasi §9)."""
    from nusagrid.core.model import Gen

    net = spread_2000_ts()
    for j in range(10):
        net.gens.append(Gen(f"BS{j}", f"BESS {j}", "bess", 20.0, 2000, None, f"b{100 + 190 * j}", e_mwh=40.0))
    return net


def _opf_periode(name: str, net, opt, limit: float) -> float:
    """Satu `run_opf_period` terukur: cetak waktu dan hasilnya, periksa selesai, lalu kembalikan lamanya (detik)."""
    from nusagrid.engine.opf_period import run_opf_period

    t = time.perf_counter()
    res = run_opf_period(net, 2026, opt)
    dt = time.perf_counter() - t
    rules = sorted({i.rule for i in res.issues})
    print(f"\nOPF periode {name}: {dt:.2f} s (batas {limit:.0f} s); status={res.status}; biaya={res.cost}; "
          f"nilai BESS={res.value}; jam tidak layak={res.infeasible_hours}; temuan={rules}", flush=True)
    assert res.status != "failed", (name, [i.det for i in res.issues if i.sev == "alarm"])
    return dt


@needs_pp
@pytest.mark.slow
def test_kinerja_opf_periode():
    """OPF periode (spesifikasi §9) pada model contoh: 24 jam DC < 2 s, 8.760 jam DC < 60 s, dan 24 jam AC < 60 s.

    Model contoh = `opf_ref.contoh_opf()` (tanpa BESS pada 2026, jadi tanpa pembanding). AC juga diukur pada
    `opf_period_ref.contoh_bess()` (2 BESS, dengan pembanding: dua hitungan AC per jam). Yang diukur
    `run_opf_period` dalam satu proses, tanpa waktu memulai proses pekerja antarmuka."""
    import pandapower  # noqa: F401  impor sekali per proses, di luar yang diukur
    import scipy.optimize  # noqa: F401

    from nusagrid.engine.opf import OpfOptions
    from opf_period_ref import contoh_bess
    from opf_ref import contoh_opf

    cases = (
        ("DC model contoh 24 jam", contoh_opf(), "dc", 24, 2.0),
        ("DC model contoh 8.760 jam", contoh_opf(), "dc", 8760, 60.0),
        ("AC model contoh 24 jam", contoh_opf(), "ac", 24, 60.0),
        ("AC model contoh + 2 BESS 24 jam", contoh_bess()[0], "ac", 24, 60.0),
    )
    slow = []
    for name, net, mode, hours, limit in cases:
        dt = _opf_periode(name, net, OpfOptions(mode=mode, cond="period", start=0, hours=hours), limit)
        if dt >= limit:
            slow.append(f"{name}: {dt:.1f} s >= {limit:.0f} s")
    assert not slow, slow


@pytest.mark.slow
@pytest.mark.skipif(os.environ.get("NUSAGRID_PERF_LONG") != "1",
                    reason="sekitar 2 jam: setel NUSAGRID_PERF_LONG=1 (bersama NUSAGRID_PERF=1) untuk menjalankannya")
def test_kinerja_opf_periode_2000():
    """OPF periode DC setahun pada `spread_2000_ts_bess()` (2.000 bus, 10 BESS) dengan pembanding < 2,5 jam
    (spesifikasi §9, keputusan pengguna 2027-01-02). Selama tes, Windows dicegah tidur karena diam (Modern Standby
    pernah menambah sekitar 2 jam pada satu pengukuran); tidak ada setelan daya atau registri yang diubah."""
    import ctypes

    from nusagrid.engine.opf import OpfOptions

    net = spread_2000_ts_bess()
    windll = getattr(ctypes, "windll", None)  # hanya ada di Windows
    es_continuous, es_system_required = 0x80000000, 0x00000001
    if windll is not None:
        windll.kernel32.SetThreadExecutionState(es_continuous | es_system_required)
    try:
        dt = _opf_periode("DC spread_2000_ts_bess 8.760 jam", net,
                          OpfOptions(mode="dc", cond="period", start=0, hours=8760), 9000.0)
    finally:
        if windll is not None:
            windll.kernel32.SetThreadExecutionState(es_continuous)
    assert dt < 9000.0, f"{dt / 3600.0:.2f} jam"

"""Pengunduh ubin latar dan pengaturan lapisan ubin.

Tanpa internet dan tanpa registri: server HTTP lokal di 127.0.0.1, QSettings berkas INI dan cache di tmp_path.
Helper di bagian atas (``tile_server``, ``wait_until``, ``pump_for``, ``make_mbtiles``, ``png_bytes``,
``red_mbtiles``, ``tile_cache_env``) dipakai juga oleh tes lapisan ubin: ``from test_tile_fetch import ...``.
"""
from __future__ import annotations

import http.server
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSettings
from PySide6.QtGui import QColor, QImage

from nusagrid import __version__
from nusagrid.core.tile_store import TileCache
from nusagrid.core.tiles import OSM_REJECT, source_id
from nusagrid.ui import tile_fetch
from nusagrid.ui.tile_fetch import TileFetcher
from nusagrid.ui.tile_settings import TileSettings, cache_path, load_tile_settings, save_tile_settings


# ---------------------------------------------------------------- helper bersama
_PNG: list[bytes] = []


def png_bytes() -> bytes:
    """PNG 256×256, dibuat sekali."""
    if not _PNG:
        img = QImage(256, 256, QImage.Format.Format_ARGB32)
        img.fill(QColor(40, 120, 200))
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        buf.close()
        _PNG.append(bytes(ba))
    return _PNG[0]


_JPG: list[bytes] = []


def jpg_bytes() -> bytes:
    """JPEG 256×256 bergradasi, dibuat sekali."""
    if not _JPG:
        img = QImage(256, 256, QImage.Format.Format_RGB32)
        for y in range(256):
            for x in range(256):
                img.setPixelColor(x, y, QColor(x, y, (x * y) % 256))
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "JPG", 90)
        buf.close()
        _JPG.append(bytes(ba))
    return _JPG[0]


def pump_for(seconds: float) -> None:
    """Memompa antrean peristiwa Qt selama ``seconds`` detik."""
    from PySide6.QtWidgets import QApplication

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)


def wait_until(cond, timeout: float = 5.0) -> None:
    """Memompa antrean peristiwa Qt sampai ``cond()`` benar; gagal bila lewat ``timeout`` detik."""
    from PySide6.QtWidgets import QApplication

    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError(f"kondisi tidak terpenuhi dalam {timeout} s")
        QApplication.processEvents()
        time.sleep(0.005)


_SOLID: dict[str, bytes] = {}


def solid_png(color: str) -> bytes:
    """PNG 256×256 berwarna polos ``color`` (nama warna Qt), dibuat sekali per warna."""
    if color not in _SOLID:
        img = QImage(256, 256, QImage.Format.Format_ARGB32)
        img.fill(QColor(color))
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        buf.close()
        _SOLID[color] = bytes(ba)
    return _SOLID[color]


def make_mbtiles(path, zooms, maxzoom=None, attribution: str = "© Uji", color: str = "red",
                 fmt: str = "png") -> str:
    """MBTiles raster kecil: semua ubin pada setiap zoom di ``zooms`` berisi PNG 256×256 berwarna polos ``color``.
    ``maxzoom`` menggantikan maxzoom metadata (bawaan: zoom terbesar di ``zooms``). Baris memakai TMS."""
    path = str(path)
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
            db.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
            db.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")
            top = max(zooms) if maxzoom is None else maxzoom
            meta = {"name": "uji", "format": fmt, "minzoom": str(min(zooms)), "maxzoom": str(top),
                    "attribution": attribution}
            db.executemany("INSERT INTO metadata VALUES (?, ?)", meta.items())
            data = solid_png(color)
            for z in zooms:
                n = 2 ** z
                db.executemany("INSERT INTO tiles VALUES (?, ?, ?, ?)",
                               [(z, x, n - 1 - y, data) for x in range(n) for y in range(n)])
    finally:
        db.close()
    return path


@pytest.fixture
def red_mbtiles(tmp_path) -> str:
    """MBTiles merah polos, zoom 0–3, atribusi "© Uji"."""
    return make_mbtiles(tmp_path / "r.mbtiles", zooms=(0, 1, 2, 3))


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):  # diam
        pass

    def do_GET(self):
        st = self.server.state
        with st.lock:
            st.paths.append(self.path)
            st.agents.add(self.headers.get("User-Agent", ""))
            st.active += 1
            st.max_parallel = max(st.max_parallel, st.active)
        try:
            if self.path.startswith("/lambat/"):
                time.sleep(0.3)
            if self.path.startswith(("/ok/", "/lambat/")):
                self._send(200, "image/png", png_bytes())
            elif self.path.startswith("/html/"):
                self._send(200, "text/html", b"<html><body>Kunci API tidak sah</body></html>")
            elif self.path.startswith("/potong/"):  # JPEG terpotong: Content-Length penuh, isi separuh, lalu tutup
                body = jpg_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[: len(body) // 2])
                self.wfile.flush()
                self.close_connection = True
            elif self.path.startswith("/campur/"):  # /campur/z/x/y.png: x >= 100 berhasil, selain itu 500
                ok = int(self.path.split("/")[3]) >= 100
                self._send(200, "image/png", png_bytes()) if ok else self._send(500, "text/plain", b"rusak")
            elif self.path.startswith("/rusak/"):
                self._send(500, "text/plain", b"rusak")
            else:
                self._send(404, "text/plain", b"tidak ada")
        finally:
            with st.lock:
                st.active -= 1

    def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _ServerView:
    """Pandangan tes atas server: ``url`` dan salinan hidup ``paths``, ``agents``, ``max_parallel``."""

    def __init__(self, url: str, state: "_State"):
        self.url = url
        self._state = state

    def _copy(self, name):
        with self._state.lock:
            v = getattr(self._state, name)
            return list(v) if isinstance(v, list) else set(v) if isinstance(v, set) else v

    paths = property(lambda self: self._copy("paths"))
    agents = property(lambda self: self._copy("agents"))
    max_parallel = property(lambda self: self._copy("max_parallel"))


class _State:
    def __init__(self):
        self.lock = threading.Lock()
        self.paths: list[str] = []
        self.agents: set[str] = set()
        self.active = 0
        self.max_parallel = 0


@pytest.fixture
def tile_server(qapp_session):
    """Server ubin lokal. ``url`` (http://127.0.0.1:port), ``paths``, ``agents``, ``max_parallel``."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    state = _State()
    server.state = state
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ns = _ServerView(f"http://127.0.0.1:{server.server_address[1]}", state)
    yield ns
    tile_fetch.abort_all()  # tidak ada QNetworkReply yang hidup melewati tes ini
    pump_for(0.05)
    server.shutdown()
    server.server_close()
    thread.join(5)


@pytest.fixture(autouse=True)
def tile_cache_env(monkeypatch, tmp_path):
    """Cache ubin aplikasi diarahkan ke tmp_path."""
    monkeypatch.setenv("NUSAGRID_TILE_CACHE", str(tmp_path / "tiles.sqlite"))
    yield
    tile_fetch.abort_all()


# ---------------------------------------------------------------- pengunduh XYZ
def test_unduh_dengan_user_agent_dan_simpan_ke_cache(qapp_session, tile_server, tmp_path):
    t = TileSettings(mode="xyz", url=tile_server.url + "/ok/{z}/{x}/{y}.png?k={key}", key="rahasia")
    cache = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    f = TileFetcher(t, cache)
    got = []
    f.ready.connect(lambda z, x, y, img: got.append((z, x, y, img.width())))
    assert f.request(3, 1, 2) is None
    wait_until(lambda: got)
    assert got == [(3, 1, 2, 256)]
    assert tile_server.agents == {f"NUSAGRID/{__version__}"}
    assert tile_server.paths == ["/ok/3/1/2.png?k=rahasia"]
    assert cache.get(source_id(t.url), 3, 1, 2) is not None
    cache.close()
    raw = (tmp_path / "tiles.sqlite").read_bytes()
    assert b"rahasia" not in raw
    # Setelah tiba, ubin diberikan langsung dari memori tanpa permintaan baru.
    assert f.request(3, 1, 2) is not None and len(tile_server.paths) == 1


def test_paling_banyak_enam_sekaligus(qapp_session, tile_server, tmp_path):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/lambat/{z}/{x}/{y}.png"), None)
    got = []
    f.ready.connect(lambda *a: got.append(a[:3]))
    for x in range(16):
        f.request(4, x, 0)
    wait_until(lambda: len(got) == 16, timeout=10)
    assert tile_server.max_parallel <= 6
    assert sorted(got) == [(4, x, 0) for x in range(16)]


def test_mode_offline_hanya_cache(qapp_session, tile_server, tmp_path):
    url = tile_server.url + "/ok/{z}/{x}/{y}.png"
    cache = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    online = TileFetcher(TileSettings(mode="xyz", url=url), cache)
    online.request(2, 1, 1)
    wait_until(lambda: cache.get(source_id(url), 2, 1, 1) is not None)
    n = len(tile_server.paths)
    off = TileFetcher(TileSettings(mode="xyz", url=url, offline=True), cache)
    assert off.request(2, 1, 1) is not None  # dari cache, langsung
    assert off.request(2, 0, 0) is None
    pump_for(0.5)
    assert len(tile_server.paths) == n  # tidak ada permintaan jaringan


def test_gagal_dicoba_paling_banyak_dua_kali_lagi(qapp_session, tile_server):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/rusak/{z}/{x}/{y}.png", key="rahasia"), None)
    for _ in range(10):
        f.request(1, 0, 0)
        pump_for(0.2)
    assert tile_server.paths.count("/rusak/1/0/0.png") == 3


def test_balasan_bukan_gambar_tidak_disimpan(qapp_session, tile_server, tmp_path):
    url = tile_server.url + "/html/{z}/{x}/{y}.png"
    cache = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    f = TileFetcher(TileSettings(mode="xyz", url=url), cache)
    got = []
    f.ready.connect(lambda *a: got.append(a))
    f.request(1, 0, 0)
    pump_for(0.5)
    assert got == [] and cache.get(source_id(url), 1, 0, 0) is None


def test_balasan_200_terpotong_tidak_disimpan(qapp_session, tile_server, tmp_path):
    body = jpg_bytes()
    assert QImage().loadFromData(body[: len(body) // 2])  # pembaca JPEG Qt menerima JPEG terpotong
    url = tile_server.url + "/potong/{z}/{x}/{y}.jpg"
    cache = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    f = TileFetcher(TileSettings(mode="xyz", url=url), cache)
    got = []
    f.ready.connect(lambda *a: got.append(a))
    for _ in range(5):
        f.request(2, 1, 1)
        pump_for(0.3)
    assert got == [] and cache.get(source_id(url), 2, 1, 1) is None
    assert f.request(2, 1, 1) is None
    assert tile_server.paths.count("/potong/2/1/1.jpg") == 3  # dihitung gagal: 1 + MAX_RETRIES percobaan
    assert f._fails[(2, 1, 1)] == 3


def test_status_setelah_enam_gagal_tanpa_kunci(qapp_session, tile_server):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/rusak/{z}/{x}/{y}.png?k={key}", key="rahasia"), None)
    seen = []
    f.status_changed.connect(seen.append)
    for x in range(6):
        f.request(3, x, 0)
    wait_until(lambda: f.status != "")
    assert f.status.startswith("Ubin tidak dapat dimuat (") and f.status.endswith("Peta dasar bawaan tetap tampil.")
    assert f.status == "Ubin tidak dapat dimuat (HTTP 500). Peta dasar bawaan tetap tampil."
    assert "rahasia" not in f.status
    assert seen == [f.status]


def test_status_bukan_gambar_dan_direset_oleh_keberhasilan(qapp_session, tile_server):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/html/{z}/{x}/{y}.png"), None)
    for x in range(6):
        f.request(3, x, 0)
    wait_until(lambda: f.status != "")
    assert f.status == "Ubin tidak dapat dimuat (bukan gambar). Peta dasar bawaan tetap tampil."
    # Lima kegagalan lalu satu keberhasilan: hitungan beruntun mulai dari nol lagi.
    g = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/campur/{z}/{x}/{y}.png"), None)
    got = []
    g.ready.connect(lambda *a: got.append(a))
    for x in range(5):
        g.request(3, x, 0)
    wait_until(lambda: len(tile_server.paths) == 6 + 5)
    pump_for(0.1)
    g.request(3, 100, 0)
    wait_until(lambda: got)
    for x in range(5, 10):
        g.request(3, x, 0)
    wait_until(lambda: len(tile_server.paths) == 6 + 11)
    pump_for(0.1)
    assert g.status == ""
    g.request(3, 10, 0)  # kegagalan keenam beruntun
    wait_until(lambda: g.status != "")
    assert "HTTP 500" in g.status


def test_tanpa_cache_disk_tetap_mengunduh(qapp_session, tile_server, tmp_path):
    bad = TileCache(str(tmp_path / "x" / "\0" / "tiles.sqlite"), 10**8)
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/ok/{z}/{x}/{y}.png"), bad)
    got = []
    f.ready.connect(lambda *a: got.append(a))
    f.request(1, 1, 1)
    wait_until(lambda: got)


def test_cancel_pending_mengosongkan_antrean(qapp_session, tile_server):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/lambat/{z}/{x}/{y}.png"), None)
    got = []
    f.ready.connect(lambda *a: got.append(a[:3]))
    for x in range(10):
        f.request(5, x, 0)
    f.cancel_pending()  # enam sudah berjalan dan dibiarkan selesai
    wait_until(lambda: len(got) == 6, timeout=5)
    pump_for(0.5)
    assert len(got) == 6 and len(tile_server.paths) == 6


def test_templat_osm_tidak_pernah_diminta(qapp_session):
    f = TileFetcher(TileSettings(mode="xyz", url="https://tile.openstreetmap.org/{z}/{x}/{y}.png"), None)
    assert f.error == OSM_REJECT and f.request(1, 0, 0) is None


def test_mbtiles_tanpa_jaringan(qapp_session, tmp_path):
    path = make_mbtiles(tmp_path / "u.mbtiles", zooms=(1,), attribution="© Uji")  # PNG 256x256 di semua ubin z=1
    f = TileFetcher(TileSettings(mode="mbtiles", mbtiles=path), None)
    assert f.request(1, 0, 0).width() == 256 and f.attribution() == "© Uji" and f.zoom_range() == (1, 1)
    assert f.request(2, 0, 0) is None


def test_mbtiles_vektor_ditolak(qapp_session, tmp_path):
    path = make_mbtiles(tmp_path / "v.mbtiles", zooms=(0,), attribution="", fmt="pbf")
    f = TileFetcher(TileSettings(mode="mbtiles", mbtiles=path), None)
    assert "vektor (pbf)" in f.error and f.request(0, 0, 0) is None


def test_atribusi_dan_rentang_zoom_xyz(qapp_session):
    f = TileFetcher(TileSettings(mode="xyz", url="https://t.example.com/{z}/{x}/{y}.png", attribution="© X",
                                 maxzoom=17), None)
    assert f.error is None and f.attribution() == "© X" and f.zoom_range() == (0, 17)


# ---------------------------------------------------------------- pengaturan
def test_pengaturan_bolak_balik_dan_nilai_salah(qapp_session, tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    t = TileSettings(mode="xyz", url="https://t.example.com/{z}/{x}/{y}.png", key="k", attribution="© X",
                     maxzoom=18, opacity=60, offline=True, cache_mb=800)
    save_tile_settings(s, t)
    assert load_tile_settings(s) == t
    s.setValue("tiles/opacity", 5)
    s.setValue("tiles/cacheMB", 10)
    s.setValue("tiles/mode", "aneh")
    got = load_tile_settings(s)
    assert (got.opacity, got.cache_mb, got.mode) == (100, 500, "none")


def test_pengaturan_dari_berkas_ini_dibaca_ulang(qapp_session, tmp_path):
    ini = str(tmp_path / "s.ini")
    s = QSettings(ini, QSettings.Format.IniFormat)
    t = TileSettings(mode="mbtiles", mbtiles=str(tmp_path / "a.mbtiles"), maxzoom=12, opacity=30, cache_mb=5000)
    save_tile_settings(s, t)
    s.sync()
    del s
    s2 = QSettings(ini, QSettings.Format.IniFormat)
    assert load_tile_settings(s2) == t  # nilai dari berkas berupa teks
    s2.setValue("tiles/maxzoom", 23)
    s2.setValue("tiles/opacity", "x")
    assert (load_tile_settings(s2).maxzoom, load_tile_settings(s2).opacity) == (19, 100)


def test_cache_path_dari_lingkungan(tmp_path):
    assert Path(cache_path()) == tmp_path / "tiles.sqlite"


# ---------------------------------------------------------------- melepas pengunduh
def test_close_melepas_berkas_mbtiles_dan_aman_dua_kali(qapp_session, tmp_path):
    import os

    path = make_mbtiles(tmp_path / "c.mbtiles", zooms=(0,))
    f = TileFetcher(TileSettings(mode="mbtiles", mbtiles=path), None)
    assert f.request(0, 0, 0) is not None
    f.close()
    f.close()
    assert f.request(0, 0, 0) is None
    os.remove(path)  # Windows: gagal bila pembaca sqlite masih terbuka
    assert not os.path.exists(path)


def test_abort_all_aman_setelah_objek_qt_dihapus(qapp_session, tile_server):
    import shiboken6
    from PySide6.QtCore import QObject

    owner = QObject()
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/lambat/{z}/{x}/{y}.png"), None, owner)
    f.request(1, 0, 0)
    shiboken6.delete(owner)  # sisi C++ pengunduh ikut terhapus, pembungkus Python masih ada
    assert not shiboken6.isValid(f)
    tile_fetch.abort_all()
    f.abort()
    f.close()


# ---------------------------------------------------------------- antrean: yang terbaru dulu, dengan batas
def _started(f) -> list:
    """Urutan ubin yang mulai diunduh (urutan tiba di server tidak tetap: sambungannya berjalan sejajar)."""
    keys: list = []
    orig = f._start

    def start(key):
        keys.append(key)
        orig(key)

    f._start = start
    return keys


def test_antrean_yang_terbaru_diunduh_lebih_dulu(qapp_session, tile_server):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/lambat/{z}/{x}/{y}.png"), None)
    started = _started(f)
    for x in range(6):  # enam sedang berjalan
        f.request(6, x, 0)
    for x in range(6, 16):  # ubin yang sudah dilewati geseran
        f.request(6, x, 0)
    f.request(6, 99, 0)  # ubin yang baru terlihat
    f.request(6, 7, 0)  # ubin yang sudah mengantre diminta lagi: maju ke depan
    wait_until(lambda: len(started) >= 8, timeout=10)
    assert started[6:8] == [(6, 7, 0), (6, 99, 0)]
    f.abort()


def test_batch_meminta_dari_tengah_lebih_dulu(qapp_session, tile_server):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/lambat/{z}/{x}/{y}.png"), None)
    started = _started(f)
    for x in range(6):
        f.request(6, x, 0)
    f.request(6, 50, 0)  # lama
    with f.batch():  # paint meminta dari tengah layar keluar
        for x in (20, 21, 22):
            assert f.request(6, x, 0) is None
    wait_until(lambda: len(started) >= 10, timeout=10)
    assert started[6:10] == [(6, 20, 0), (6, 21, 0), (6, 22, 0), (6, 50, 0)]
    f.abort()


def test_antrean_dibatasi_yang_tertua_dibuang(qapp_session, tile_server):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/lambat/{z}/{x}/{y}.png"), None)
    for x in range(6 + tile_fetch.MAX_QUEUE + 10):
        f.request(9, x, 0)
    assert len(f._running) == 6 and len(f._queue) == tile_fetch.MAX_QUEUE == 256
    assert (9, 6, 0) not in f._queue and (9, 15, 0) not in f._queue and (9, 16, 0) in f._queue
    f.abort()
    f.request(9, 6, 0)  # ubin yang dibuang tidak dilewati selamanya: diminta lagi saat terlihat lagi
    assert (9, 6, 0) in f._inflight
    f.abort()


# ---------------------------------------------------------------- baca disk yang ditunda (anggaran dekode paint)
def test_request_later_membaca_cache_di_putaran_berikut(qapp_session, tmp_path):
    url = "https://ubin.invalid/{z}/{x}/{y}.png"  # offline: tidak pernah dihubungi
    cache = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    cache.put(source_id(url), 4, 3, 2, png_bytes())
    f = TileFetcher(TileSettings(mode="xyz", url=url, offline=True), cache)
    got = []
    f.ready.connect(lambda z, x, y, img: got.append((z, x, y, img.width())))
    assert f.request_later(4, 3, 2) is None and f.request_later(4, 0, 0) is None
    assert f.cached(4, 3, 2) is None and not got  # belum dibaca: paint tidak menunggu disk
    wait_until(lambda: got)
    assert got == [(4, 3, 2, 256)] and f.cached(4, 3, 2) is not None
    assert f.request_later(4, 3, 2) is not None  # dari memori, langsung
    pump_for(0.05)
    assert got == [(4, 3, 2, 256)]  # ubin yang tidak ada tidak dikirim, dan tidak dicari lagi
    cache.close()


def test_request_later_mbtiles_dan_dibatalkan(qapp_session, tmp_path, red_mbtiles):
    f = TileFetcher(TileSettings(mode="mbtiles", mbtiles=red_mbtiles), None)
    got = []
    f.ready.connect(lambda z, x, y, img: got.append((z, x, y)))
    f.request_later(3, 1, 1)
    f.cancel_pending()  # zoom berganti: ubin yang ditunda tidak dibaca lagi
    pump_for(0.05)
    assert not got
    for x in range(8):
        f.request_later(3, x, 0)
    wait_until(lambda: len(got) == 8)
    assert sorted(got) == [(3, x, 0) for x in range(8)]
    f.request_later(3, 2, 2)
    f.close()  # tidak ada yang dibaca setelah ditutup
    pump_for(0.05)
    assert len(got) == 8


def test_request_later_dibagi_per_anggaran(qapp_session, tmp_path, red_mbtiles, monkeypatch):
    monkeypatch.setattr(tile_fetch, "DEFER_BUDGET_MS", 0.0)  # satu ubin per putaran, tapi tidak ada yang dilewati
    f = TileFetcher(TileSettings(mode="mbtiles", mbtiles=red_mbtiles), None)
    got = []
    f.ready.connect(lambda z, x, y, img: got.append((z, x, y)))
    for x in range(8):
        f.request_later(3, x, 1)
    wait_until(lambda: len(got) == 8)
    assert sorted(got) == [(3, x, 1) for x in range(8)]
    f.close()

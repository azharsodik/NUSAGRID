"""Peta dasar Natural Earth untuk tampilan Geografik: pemuat latar (_BasemapLoader), path dan ubin yang dibangun di
utas latar (BasemapPaths), dan butir adegan yang menempel ubin itu (BasemapItem). Dipisah dari geomap.py; modul ini
tidak mengimpor geomap."""
from __future__ import annotations

import gc
import math
import threading
import time
from contextlib import contextmanager
from typing import Callable, Optional

import numpy as np
from PySide6.QtCore import QCoreApplication, QObject, QRectF, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsItem, QStyleOptionGraphicsItem

from ..core import basemap
from ..core.geo import MAX_LAT, project, unproject, world_px
from .resources import sans
from .theme import theme

PATH_ZOOM_STEP = 0.25  # path peta dasar dibuat pada zoom yang dibulatkan ke kelipatan ini, lalu diskalakan


class _BasemapLoader(QObject):
    """Memuat aset peta dasar dan menerjemahkan lapisan zoom yang diminta di utas latar; satu untuk seluruh aplikasi.
    `ready` dipancarkan di utas Qt setiap kali sebuah pekerjaan selesai."""

    ready = Signal()
    _done = Signal(object)  # (galat atau None, lapisan baru diterjemahkan), dari utas latar; antre ke utas Qt

    def __init__(self) -> None:
        super().__init__()
        self._busy = False
        self._want: list[float] = []  # zoom yang menunggu diterjemahkan
        self.error: Optional[Exception] = None
        self._thread: Optional[threading.Thread] = None
        self._stopped = False  # aplikasi keluar: tidak ada pekerjaan atau sinyal baru
        self._emit_lock = threading.Lock()  # memeriksa _stopped lalu memancarkan, tanpa diselip shutdown
        self._done.connect(self._on_done)

    def shutdown(self, timeout: float = 1.0) -> None:
        """Hentikan pemuat saat aplikasi keluar: tidak ada sinyal atau pekerjaan baru, lalu tunggu pekerja yang sedang
        berjalan paling lama `timeout` detik (pekerja daemon; aset yang sedang dimuat tidak dapat disela)."""
        with self._emit_lock:
            self._stopped = True
        th = self._thread
        if th is not None and th is not threading.current_thread():
            th.join(timeout)

    def request(self, zoom: float) -> Optional["basemap.Basemap"]:
        """Peta dasar bila lapisan untuk `zoom` sudah siap; bila belum, jadwalkan di utas latar dan kembalikan None."""
        bm = basemap.loaded()
        if bm is not None and bm.ready(zoom):
            return bm
        if self.error is None and not self._stopped:
            if zoom not in self._want:
                self._want.append(zoom)
            if not self._busy:
                self._start()
        return None

    def _start(self) -> None:
        zooms, self._want = self._want, []
        self._busy = True

        def work() -> None:
            try:
                fresh = basemap.loaded() is None
                bm = basemap.load()
                fresh = fresh or not all(bm.ready(z) for z in zooms)
                for z in zooms:
                    if self._stopped:
                        return
                    bm.prepare(z)
                result = (None, fresh)
            except Exception as exc:  # aset rusak atau hilang: peta tetap jalan tanpa peta dasar
                result = (exc, False)
            with self._emit_lock:
                if not self._stopped:
                    self._done.emit(result)

        self._thread = threading.Thread(target=work, name="peta-dasar", daemon=True)
        self._thread.start()

    def _on_done(self, result) -> None:
        exc, fresh = result
        self._busy = False
        if fresh:
            _freeze_basemap()
        if exc is not None:
            self.error, self._want = exc, []
        elif self._want and not self._stopped:
            self._start()
        self.ready.emit()


def _freeze_basemap() -> None:
    """Bekukan objek peta dasar yang baru diterjemahkan supaya pengumpul sampah tidak menelusurinya lagi.

    Jutaan objek peta dasar hidup sepanjang aplikasi; tanpa dibekukan, tiap koleksi generasi 2 menelusurinya (sekitar
    250 ms setelah aset dimuat, 30 sampai 50 ms lagi setelah lapisan 10m diterjemahkan; terukur) dan peta tersendat di
    tengah geseran. Sampah dikumpulkan dulu supaya tidak ikut dibekukan selamanya. Dipanggil hanya bila pekerjaan itu
    menerjemahkan lapisan baru (paling banyak sekali per tingkat detail), bukan pada setiap pekerjaan selesai."""
    gc.collect()
    gc.freeze()


_LOADER: Optional[_BasemapLoader] = None


def basemap_loader() -> _BasemapLoader:
    global _LOADER
    if _LOADER is None:
        _LOADER = _BasemapLoader()
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(_LOADER.shutdown)
    return _LOADER


def _project_ring(coords, size: float) -> tuple[list, list]:
    """Cincin atau garis (lat, lon) -> (xs, ys) piksel dunia selebar `size`. Titik yang jatuh pada setengah piksel yang
    sama dengan titik sebelumnya dibuang. Bujur tidak dinormalkan: garis yang menyentuh 180° tetap di tepi kanan."""
    a = np.asarray(coords, dtype=float)
    lat = np.radians(np.clip(a[:, 0], -MAX_LAT, MAX_LAT))
    xs = (np.clip(a[:, 1], -180.0, 180.0) + 180.0) / 360.0 * size
    s = np.sin(lat)
    ys = (0.5 - np.log((1.0 + s) / (1.0 - s)) / (4.0 * math.pi)) * size
    if len(xs) > 2:
        q = np.round(xs * 2.0) + 1j * np.round(ys * 2.0)
        keep = np.empty(len(q), dtype=bool)
        keep[0] = keep[-1] = True
        keep[1:-1] = q[1:-1] != q[:-2]
        xs, ys = xs[keep], ys[keep]
    return xs.tolist(), ys.tolist()


def _polyline(xs: list, ys: list, close: bool = False, pause: Optional[Callable] = None) -> QPainterPath:
    path = QPainterPath()
    path.moveTo(xs[0], ys[0])
    line_to = path.lineTo
    step = 2048
    for k in range(1, len(xs), step):
        for x, y in zip(xs[k:k + step], ys[k:k + step]):
            line_to(x, y)
        if pause is not None:
            pause()
    if close:
        path.closeSubpath()
    return path


def path_zoom(zoom: float) -> float:
    """Zoom tempat path peta dasar dibuat (dan LOD-nya dipilih): zoom adegan dibulatkan ke kelipatan 0,25."""
    return round(zoom / PATH_ZOOM_STEP) * PATH_ZOOM_STEP


class _Shape:
    """Path satu fitur peta dasar pada zoom path: isian (poligon) dan garis tepi yang dipotong menjadi ruas pendek
    berkotak, supaya sel hanya mengambil ruas yang menyentuhnya. Isian poligon besar (benua) dipotong per sel, karena
    menggambar seluruh benua di tiap bingkai memproses puluhan ribu titik yang tidak terlihat."""

    CHUNK = 256  # titik per ruas garis tepi
    BIG = 2000  # poligon dengan elemen lebih dari ini diisi per sel

    def __init__(self, f, size: float, pause: Optional[Callable] = None):
        self.fill: Optional[QPainterPath] = None
        self.outline: list[tuple[QRectF, QPainterPath]] = []
        rings = f.coords if f.geom == "polygon" else [f.coords]
        fill = QPainterPath() if f.geom == "polygon" else None
        for ring in rings:
            if len(ring) < (3 if fill is not None else 2):
                continue
            xs, ys = _project_ring(ring, size)
            if fill is not None:
                if len(xs) < 3:
                    continue
                fill.addPath(_polyline(xs, ys, True, pause))
                xs, ys = xs + xs[:1], ys + ys[:1]  # garis tepi ditutup
            n = self.CHUNK
            for i in range(0, len(xs) - 1, n):
                cx, cy = xs[i:i + n + 1], ys[i:i + n + 1]
                if len(cx) >= 2:
                    box = QRectF(min(cx), min(cy), max(cx) - min(cx), max(cy) - min(cy))
                    self.outline.append((box.adjusted(-1, -1, 1, 1), _polyline(cx, cy)))  # ruas lurus: kotak tanpa luas
                if pause is not None:
                    pause()
        self.fill = fill
        self.fill_box = fill.boundingRect() if fill is not None else QRectF()
        self.big = fill is not None and fill.elementCount() > self.BIG


_EMPTY = QImage()  # ubin yang sudah dibuat tetapi kosong (tidak ada daratan atau garis)


class _Stopped(BaseException):
    """Pekerja ubin dihentikan (BasemapPaths.stop) di titik jeda; BaseException supaya tidak tertangkap penangan
    galat ubin."""
_LAYERS = (  # (jenis, isian, garis tepi, tebal, putus-putus)
    ("land", "surface-raised", "line-strong", 1.0, None),
    ("lake", "ok-bg", None, 1.0, None),
    ("river", None, "line", 1.0, None),
    ("province", None, "line", 1.0, [4, 3]),
    ("border", None, "line-strong", 1.2, None),
)


class BasemapPaths(QObject):
    """Cache peta dasar milik satu tampilan, seluruhnya dibangun di utas latar (QPainterPath dan QImage reentran);
    utas Qt hanya menempel ubin yang sudah jadi.

    - Path: tiap fitur diproyeksikan sekali per zoom path (zoom adegan dibulatkan ke 0,25), lalu digabung per sel
      CELL_PX x CELL_PX per jenis. Poligon besar (benua) dibelah sekali per zoom path dengan pohon empat: tiap simpul
      memotong potongan induknya, sehingga tidak ada sel yang memotong seluruh benua.
    - Ubin: gambar TILE_PX x TILE_PX piksel adegan pada zoom adegan dan tema yang berlaku, berisi semua lapisan peta
      dasar. Satu bingkai menggambar beberapa ubin saja (drawImage), berapa pun rumitnya peta.

    paint() memakai ubin yang sudah siap dan meminta sisanya lewat want(); `built` (antre ke utas Qt) meminta gambar
    ulang begitu ubin baru siap. Antrean diambil dari belakang, jadi ubin yang diminta terakhir (yang sedang terlihat)
    dikerjakan lebih dulu. Saat zoom berganti, ubin zoom sebelumnya disimpan untuk mengisi sementara ubin baru yang
    belum siap (diskalakan), sampai semua ubin layar pada zoom baru siap. Cache path dan ubin zoom lama dilepas sedikit
    demi sedikit oleh pekerja."""

    CELL_PX = 256
    TILE_PX = 256
    # Memori ubin (zoom ini ditambah zoom sebelumnya) paling banyak BYTES_MAX. Satu ubin berisi memakan 256 KB x rasio
    # piksel² (dpr 2: 1 MB); ubin kosong (laut) tidak memakan apa pun. Bila lewat, ubin zoom sebelumnya yang tidak
    # menutupi bagian layar yang belum siap dilepas lebih dulu, lalu ubin zoom ini yang terjauh dari layar sampai tinggal
    # satu cincin prefetch (layar ditambah setengah layar ke tiap sisi) atau setengah batas. Ubin layar dan ubin zoom
    # sebelumnya yang menutupi bagian layar yang belum siap tidak pernah dilepas: peta tidak pernah kosong.
    BYTES_MAX = 192 << 20
    built = Signal()
    EMIT_MS = 30  # ubin yang siap diberitahukan paling sering tiap selang ini, dan saat antrean habis

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        # path, per (zoom path, peta dasar)
        self._pgen = 0
        self._zr: Optional[float] = None
        self._bm = None
        self._cells: dict[tuple, tuple] = {}  # (jenis, i, j) -> (isian atau None, garis atau None)
        self._shapes: dict[int, tuple] = {}  # id(fitur) -> (fitur, _Shape); hanya diubah utas latar
        self._tiles: dict[tuple, Optional[QPainterPath]] = {}  # (id(fitur), tingkat, a, b) -> potongan isian
        # ubin, per (zoom adegan, tema, rasio piksel, peta dasar)
        self._igen = 0
        self._ikey: Optional[tuple] = None
        self._colors: dict = {}
        self._imgs: dict[tuple, QImage] = {}
        self._prev: Optional[tuple] = None  # (zoom adegan, ubin) zoom sebelumnya
        self._bytes = 0  # memori ubin zoom ini
        self._prev_bytes = 0  # memori ubin zoom sebelumnya
        self._todo: list[tuple] = []
        self._queued: set = set()
        self._running = False
        self._hold = 0  # > 0: utas Qt sedang menggambar atau membangun adegan; pekerja menunggu
        self._trash: list[dict] = []  # cache lama yang menunggu dilepas pekerja
        self._thread: Optional[threading.Thread] = None
        self._stopped = False  # tampilan ditutup: pekerja berhenti di titik jeda berikutnya, tanpa pekerja baru
        self._emit_lock = threading.Lock()  # memeriksa _stopped lalu memancarkan `built`, tanpa diselip stop()
        self._ring = 0  # ubin cincin prefetch; diatur size_for
        self._half = (1.0, 1.0)  # setengah lebar dan tinggi cincin (ubin): jarak ke pusat dinormalkan dengannya

    # ---- utas Qt
    def use(self, zoom: float, bm, theme_name: str = "", dpr: float = 1.0, colors: Optional[dict] = None) -> float:
        """Siapkan cache untuk zoom adegan, tema, dan rasio piksel; kembalikan zoom path."""
        zr = path_zoom(zoom)
        ikey = (zoom, theme_name, dpr, id(bm))
        if (zr, bm) == (self._zr, self._bm) and ikey == self._ikey:
            return zr
        with self._lock:
            old: list = []
            if (zr, bm) != (self._zr, self._bm):
                old += [self._shapes, self._tiles, self._cells]
                self._pgen += 1
                self._zr, self._bm = zr, bm
                self._cells, self._shapes, self._tiles = {}, {}, {}
            if ikey != self._ikey:
                same_look = self._ikey is not None and self._ikey[1:] == ikey[1:]
                if self._prev is not None:
                    old.append(self._prev[1])
                    self._prev, self._prev_bytes = None, 0
                if same_look and self._imgs:
                    self._prev, self._prev_bytes = (self._ikey[0], self._imgs), self._bytes
                else:
                    old.append(self._imgs)
                self._igen += 1
                self._ikey, self._colors, self._imgs, self._bytes = ikey, dict(colors or {}), {}, 0
                self._todo, self._queued = [], set()
            # Ribuan path dan ubin lama dilepas sedikit demi sedikit oleh pekerja, bukan sekaligus di sini: melepasnya
            # di utas Qt membuat bingkai setelah zoom berganti melewati 50 ms.
            self._trash.extend(d for d in old if d)
            self._kick()
        return zr

    def _kick(self) -> None:
        """Jalankan pekerja bila ada kerja dan belum berjalan (dipanggil dengan kunci dipegang)."""
        if (self._todo or self._trash) and not self._running and not self._stopped:
            self._running = True
            self._thread = threading.Thread(target=self._work, name="peta-dasar-ubin", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 1.0) -> None:
        """Hentikan pekerja untuk selamanya (tampilan ditutup): tanpa sinyal atau pekerja baru, hold() tetap terangkat,
        dan pekerja yang sedang menggambar berhenti di titik jeda berikutnya. Menunggu paling lama `timeout` detik."""
        with self._emit_lock:
            self._stopped = True
        with self._lock:
            self._todo, self._queued = [], set()
        self._hold += 1  # tidak pernah diturunkan: pekerja tidak melanjutkan gambar
        th = self._thread
        if th is not None and th is not threading.current_thread():
            th.join(timeout)

    def image(self, i: int, j: int) -> Optional[QImage]:
        """Ubin yang sudah siap (_EMPTY bila kosong), atau None."""
        return self._imgs.get((i, j))

    def previous(self) -> Optional[tuple]:
        return self._prev

    def want(self, keys) -> None:
        """Minta ubin (i, j) dibangun; yang diminta terakhir dikerjakan lebih dulu."""
        with self._lock:
            for key in keys:
                if key in self._imgs:
                    continue
                if key in self._queued:
                    self._todo.remove(key)
                self._queued.add(key)
                self._todo.append(key)
            self._kick()

    def size_for(self, ring) -> None:
        """Atur pemangkasan dari cincin prefetch `ring` (daftar (i, j)): cincin tidak dibuang selama muat di batas."""
        ring = list(ring)
        if ring:
            i0, i1 = min(k[0] for k in ring), max(k[0] for k in ring)
            j0, j1 = min(k[1] for k in ring), max(k[1] for k in ring)
            self._half = (max(1.0, (i1 - i0 + 1) / 2.0), max(1.0, (j1 - j0 + 1) / 2.0))
        self._ring = len(ring)

    def memory(self) -> int:
        """Byte ubin yang disimpan: zoom ini ditambah zoom sebelumnya."""
        return self._bytes + self._prev_bytes

    def put(self, key: tuple, img: QImage) -> None:
        """Simpan ubin (i, j) zoom ini (dipanggil dengan kunci dipegang, atau dari uji)."""
        old = self._imgs.get(key)
        if old is not None:
            self._bytes -= old.sizeInBytes()
        self._imgs[key] = img
        self._bytes += img.sizeInBytes()

    def previous_cover(self, keys) -> set:
        """Ubin zoom sebelumnya yang menutupi ubin (i, j) zoom ini `keys`; kosong bila zoom sebelumnya tidak dipakai
        mengisi sementara (lihat BasemapItem.paint)."""
        prev = self._prev
        if prev is None or self._ikey is None or not -2.0 <= prev[0] - self._ikey[0] <= 1.0:
            return set()
        f = 2.0 ** (prev[0] - self._ikey[0])
        t = self.TILE_PX
        out = set()
        for i, j in keys:
            x0, y0, x1, y1 = i * t * f, j * t * f, (i + 1) * t * f, (j + 1) * t * f
            for pi in range(int(x0 // t), int(math.ceil(x1 / t))):
                for pj in range(int(y0 // t), int(math.ceil(y1 / t))):
                    out.add((pi, pj))
        return out

    def trim(self, center: tuple, screen=()) -> None:
        """Jaga memori ubin di bawah BYTES_MAX. `screen`: ubin (i, j) zoom ini yang menutupi layar; `center`: ubin di
        tengahnya. Ubin zoom sebelumnya dilepas seluruhnya begitu semua ubin layar siap. Bila masih lewat batas, lepaskan
        ubin zoom sebelumnya yang tidak menutupi bagian layar yang belum siap, lalu ubin zoom ini yang terjauh dari
        `center` (jarak dinormalkan dengan ukuran cincin, karena cincin selebar viewport, tidak persegi). Ubin layar dan
        ubin zoom sebelumnya yang menutupinya tidak pernah dilepas."""
        missing = [k for k in screen if k not in self._imgs]
        if self._prev is not None and screen and not missing:
            with self._lock:
                self._trash.append(self._prev[1])
                self._prev, self._prev_bytes = None, 0
                self._kick()
        cap = self.BYTES_MAX
        if self.memory() <= cap:
            return
        with self._lock:
            junk: dict = {}
            if self._prev is not None:
                need = self.previous_cover(missing)
                prev = self._prev[1]
                for k in [k for k in prev if k not in need]:
                    if self.memory() <= cap:
                        break
                    img = junk[("prev",) + k] = prev.pop(k)
                    self._prev_bytes -= img.sizeInBytes()
            if self.memory() > cap:
                # Pangkas sampai tinggal satu cincin (bila muat) atau setengah batas, supaya tidak memangkas tiap bingkai.
                per = round(self.TILE_PX * self._ikey[2]) ** 2 * 4 if self._ikey is not None else 0
                keep = min(cap, max(self._ring * per, cap // 2)) - self._prev_bytes
                ci, cj = center
                hw, hh = self._half
                protect = set(screen)
                far = sorted((k for k in self._imgs if k not in protect),
                             key=lambda k: -max(abs(k[0] - ci) / hw, abs(k[1] - cj) / hh))
                for k in far:
                    if self._bytes <= keep:
                        break
                    img = junk[k] = self._imgs.pop(k)
                    self._bytes -= img.sizeInBytes()
            if junk:
                self._trash.append(junk)
                self._kick()

    def pending(self) -> int:
        return len(self._todo)

    @contextmanager
    def hold(self):
        """Selama blok ini pekerja berhenti di titik jeda berikutnya. Utas latar dan utas Qt berbagi GIL; tanpa ini
        bingkai yang sedang digambar bergantian GIL dengan pekerja dan melewati anggaran 50 ms."""
        self._hold += 1
        try:
            yield
        finally:
            self._hold -= 1

    def _pause(self) -> None:
        while self._hold and not self._stopped:
            time.sleep(0.002)
        if self._stopped:
            raise _Stopped

    def tiles(self, rect: QRectF):
        """(i, j, kotak ubin) untuk ubin yang beririsan dengan `rect` (koordinat adegan)."""
        t = self.TILE_PX
        n = max(1, math.ceil(world_px(self._ikey[0]) / t)) if self._ikey is not None else 1
        for i in range(max(0, int(rect.left() // t)), min(n - 1, int(rect.right() // t)) + 1):
            for j in range(max(0, int(rect.top() // t)), min(n - 1, int(rect.bottom() // t)) + 1):
                yield i, j, QRectF(i * t, j * t, t, t)

    # ---- utas latar
    def _work(self) -> None:
        try:
            self._work_loop()
        except _Stopped:  # QPainter ubin yang sedang digambar sudah diakhiri (finally di _render)
            with self._lock:
                self._running = False

    def _work_loop(self) -> None:
        last = time.monotonic()
        while True:
            self._pause()
            batch: list = []
            with self._lock:
                if self._trash:
                    junk = self._trash[-1]
                    batch = [junk.popitem() for _ in range(min(16, len(junk)))]
                    if not junk:
                        self._trash.pop()
            batch.clear()  # cache lama dilepas di sini: sedikit demi sedikit, di utas latar, di luar kunci
            with self._lock:
                if not self._todo:
                    if self._trash:
                        continue
                    self._running = False
                    break
                key = self._todo.pop()
                self._queued.discard(key)
                job = (self._pgen, self._bm, self._zr, self._shapes, self._tiles, self._cells,
                       self._igen, self._ikey, self._colors)
            try:
                img = self._render(key, *job)
            except Exception:  # ubin rusak tidak boleh menghentikan pekerja; ubin itu tetap kosong
                img = _EMPTY
            with self._lock:
                if job[6] == self._igen:
                    self.put(key, img)
            now = time.monotonic()
            if now - last >= self.EMIT_MS / 1000.0:
                last = now
                if not self._notify():
                    return
        self._notify()

    def _notify(self) -> bool:
        """Pancarkan `built`; False bila pekerja dihentikan atau tampilan pemiliknya sudah dihapus."""
        with self._emit_lock:
            if self._stopped:
                return False
            try:
                self.built.emit()
            except RuntimeError:
                return False
        return True

    def _render(self, key, pgen, bm, zr, shapes, tiles, cells, igen, ikey, colors) -> QImage:
        """Gambar ubin (i, j) pada zoom adegan: semua lapisan, tiap sel path diklip ke kotaknya."""
        i, j = key
        zoom, _theme, dpr, _bm = ikey
        t = self.TILE_PX
        k = 2.0 ** (zoom - zr)
        area = QRectF(i * t / k, j * t / k, t / k, t / k)  # ubin dalam koordinat zoom path
        c = self.CELL_PX
        span = [(ci, cj) for ci in range(int(area.left() // c), int(area.right() // c) + 1)
                for cj in range(int(area.top() // c), int(area.bottom() // c) + 1)]
        img: Optional[QImage] = None
        q: Optional[QPainter] = None
        try:
            for kind, brush, line, width, dash in _LAYERS:
                for ci, cj in span:
                    cell = cells.get((kind, ci, cj))
                    if cell is None:
                        cell = self._build((kind, ci, cj), bm, zr, shapes, tiles)
                        with self._lock:
                            if pgen == self._pgen:
                                cells[(kind, ci, cj)] = cell
                    fill, outline = cell
                    if (fill is None or brush is None) and (outline is None or line is None):
                        continue
                    if q is None:
                        img = QImage(round(t * dpr), round(t * dpr), QImage.Format.Format_ARGB32_Premultiplied)
                        img.setDevicePixelRatio(dpr)
                        img.fill(0)
                        q = QPainter(img)
                        q.translate(-i * t, -j * t)
                        q.scale(k, k)
                    self._pause()
                    q.save()
                    q.setClipRect(QRectF(ci * c, cj * c, c, c), Qt.ClipOperation.IntersectClip)
                    if brush is not None and fill is not None:
                        # Isian tanpa antialias: sel bersambung tanpa garis rambut; garis tepi antialias menutupnya.
                        q.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                        q.setPen(Qt.PenStyle.NoPen)
                        q.setBrush(QColor(colors[brush]))
                        q.drawPath(fill)
                    if line is not None and outline is not None:
                        pen = QPen(QColor(colors[line]), width)
                        pen.setCosmetic(True)
                        if dash:
                            pen.setDashPattern(dash)
                        q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                        q.setPen(pen)
                        q.setBrush(Qt.BrushStyle.NoBrush)
                        q.drawPath(outline)
                    q.restore()
        finally:
            if q is not None:
                q.end()
        return img if img is not None else _EMPTY

    def _shape(self, f, zr: float, shapes: dict) -> _Shape:
        hit = shapes.get(id(f))
        if hit is not None and hit[0] is f:
            return hit[1]
        shape = _Shape(f, world_px(zr), self._pause)
        shapes[id(f)] = (f, shape)
        return shape

    def _tile(self, f, s: _Shape, lvl: int, a: int, b: int, top: int, tiles: dict) -> Optional[QPainterPath]:
        """Potongan isian poligon besar di simpul (tingkat, a, b) pohon empat sel (tingkat 0 = satu sel). Simpul
        dipotong dari potongan induknya; potongan yang sudah kecil dipakai utuh oleh semua keturunannya."""
        if lvl >= top:
            return s.fill
        key = (id(f), lvl, a, b)
        if key in tiles:
            return tiles[key]
        parent = self._tile(f, s, lvl + 1, a // 2, b // 2, top, tiles)
        if parent is None or parent.elementCount() <= _Shape.BIG:
            piece = parent
        else:
            side = self.CELL_PX * 2 ** lvl
            node = QRectF(a * side, b * side, side, side).adjusted(-2, -2, 2, 2)
            if not parent.controlPointRect().intersects(node):
                piece = None
            else:
                clip = QPainterPath()
                clip.addRect(node)
                self._pause()
                piece = parent.intersected(clip)
                piece = None if piece.isEmpty() else piece
        tiles[key] = piece
        return piece

    def _build(self, key: tuple, bm, zr: float, shapes: dict, tiles: dict) -> tuple:
        kind, i, j = key
        c = self.CELL_PX
        box = QRectF(i * c, j * c, c, c)
        lat_top, lon_left = unproject(box.left(), box.top(), zr)
        lat_bot, lon_right = unproject(box.right(), box.bottom(), zr)
        top = max(0, math.ceil(math.log2(max(1.0, world_px(zr) / c))))
        fill, line = QPainterPath(), QPainterPath()
        for f in bm.query(kind, zr, (lat_bot, lon_left, lat_top, lon_right)):
            self._pause()
            s = self._shape(f, zr, shapes)
            if s.fill is not None and s.fill_box.intersects(box):
                piece = self._tile(f, s, 0, i, j, top, tiles) if s.big else s.fill
                if piece is not None:
                    fill.addPath(piece)
            for b, path in s.outline:
                if b.intersects(box):
                    line.addPath(path)
        return (None if fill.isEmpty() else fill, None if line.isEmpty() else line)


_NAME_W: dict = {}  # lebar nama kota per fon (fon.key() -> nama -> px)


class BasemapItem(QGraphicsItem):
    """Peta dasar Natural Earth pada zoom adegan `zoom`. paint() menempel ubin cache yang beririsan dengan
    option.exposedRect dan sudah siap (ubin yang belum siap diisi dari zoom sebelumnya bila ada, lalu muncul pada
    gambar ulang berikutnya), menggambar garis lintang-bujur di atasnya, lalu kota."""

    def __init__(self, zoom: float, bm=None, paths: Optional[BasemapPaths] = None, grid=None):
        super().__init__()
        self.zoom = zoom
        self._bm = bm if bm is not None else basemap.load()
        self._paths = paths if paths is not None else BasemapPaths()
        self._grid = grid  # fungsi(p): garis lintang-bujur di atas daratan
        self._cities: list = []  # kota yang namanya tergambar pada paint() terakhir
        self._complete = False
        self._screen: Optional[QRectF] = None  # bagian adegan di perangkat pada paint() terakhir
        self._city_lay: Optional[tuple] = None  # (wilayah adegan, letak kota) dari _city_layout
        self._dpr = 1.0
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)

    def boundingRect(self):  # noqa: N802
        w = world_px(self.zoom)
        return QRectF(0, 0, w, w)

    def city_count(self, bbox: Optional[tuple] = None) -> int:
        """Jumlah label kota yang tergambar pada paint() terakhir; bila `bbox` (lat_min, lon_min, lat_max, lon_max)
        diberikan, hanya kota di dalamnya."""
        if bbox is None:
            return len(self._cities)
        la0, lo0, la1, lo1 = bbox
        return sum(la0 <= f.coords[0][0] <= la1 and lo0 <= f.coords[0][1] <= lo1 for f in self._cities)

    def complete(self) -> bool:
        """Benar bila paint() terakhir menempel semua ubin yang terlihat (tidak ada yang masih dibangun)."""
        return self._complete

    def _use(self, dpr: Optional[float] = None) -> float:
        if dpr is not None:
            self._dpr = dpr
        return self._paths.use(self.zoom, self._bm, theme.name, self._dpr, theme.p)

    def prefetch(self, scene_rect: QRectF, dpr: float = 1.0) -> list:
        """Minta ubin di `scene_rect` (koordinat adegan) dibangun di latar; kembalikan ubin (i, j) itu."""
        self._use(dpr)
        keys = [(i, j) for i, j, _b in self._paths.tiles(scene_rect)]
        self._paths.want(keys)
        return keys

    def paint(self, p, option: QStyleOptionGraphicsItem, _w=None):
        rect = option.exposedRect.intersected(self.boundingRect())
        # QGraphicsView.render memberi seluruh butir sebagai exposedRect: batasi ke bagian yang jatuh di perangkat
        inv, ok = p.worldTransform().inverted()
        dev = p.device()
        self._screen = None
        if ok and dev is not None:
            self._screen = inv.mapRect(QRectF(0, 0, dev.width(), dev.height())).intersected(self.boundingRect())
            rect = rect.intersected(self._screen)
        if rect.isEmpty():
            return
        paths = self._paths
        zr = self._use()  # rasio piksel dari tampilan (prefetch); gambar ke perangkat lain menskalakan ubin
        tiles = list(paths.tiles(rect))
        prev = paths.previous()
        missing: list = []
        waiting: list = []
        for i, j, box in tiles:
            img = paths.image(i, j)
            if img is None:
                missing.append((i, j))
                waiting.append(box)
            elif not img.isNull():
                p.drawImage(box, img)
        if waiting and prev is not None and -2.0 <= prev[0] - self.zoom <= 1.0:
            # Ubin zoom sebelumnya yang menutupi ubin yang belum siap, diskalakan (pratinjau sementara). Selisih ke
            # atas dibatasi satu tingkat: ubin zoom yang lebih besar menutupi satu ubin ini dengan 4^selisih ubin.
            f = 2.0 ** (prev[0] - self.zoom)
            t = paths.TILE_PX
            for box in waiting:
                pb = QRectF(box.left() * f, box.top() * f, box.width() * f, box.height() * f)
                p.save()
                p.setClipRect(box, Qt.ClipOperation.IntersectClip)
                for pi in range(int(pb.left() // t), int(pb.right() // t) + 1):
                    for pj in range(int(pb.top() // t), int(pb.bottom() // t) + 1):
                        img = prev[1].get((pi, pj))
                        if img is not None and not img.isNull():
                            p.drawImage(QRectF(pi * t / f, pj * t / f, t / f, t / f), img)
                p.restore()
        if self._grid is not None:
            p.save()
            self._grid(p)
            p.restore()
        self._complete = not missing
        if missing:
            paths.want(missing)
        screen = [(i, j) for i, j, _b in paths.tiles(self._screen)] if self._screen is not None else []
        if screen:
            mid = screen[len(screen) // 2]
            paths.trim((mid[0], mid[1]), screen)
        self._paint_cities(p, rect, zr)

    def _city_layout(self, rect: QRectF, lod_zoom: float) -> list:
        """Letak titik dan nama kota untuk `rect` dan sekitarnya (setengah layar ke tiap sisi), dari yang terpenting;
        nama yang menimpa nama sebelumnya dilewati (indeks kisi). Disimpan dan dipakai ulang selama layar masih di
        dalam wilayah itu, jadi menggeser tidak menghitung ulang dan nama tidak berganti-ganti."""
        lay = self._city_lay
        if lay is not None and lay[0].contains(rect):
            return lay[1]
        z = self.zoom
        area = rect.adjusted(-rect.width() / 2, -rect.height() / 2, rect.width() / 2, rect.height() / 2)
        area = area.intersected(self.boundingRect())
        lat_top, lon_left = unproject(area.left(), area.top(), z)
        lat_bot, lon_right = unproject(area.right(), area.bottom(), z)
        font = sans(10)
        fmx = QFontMetricsF(font)
        h, asc = fmx.height(), fmx.ascent()
        widths = _NAME_W.setdefault(font.key(), {})
        cell = 64.0
        grid: dict = {}
        out = []
        for f in self._bm.query("city", lod_zoom, (lat_bot, lon_left, lat_top, lon_right)):
            x, y = project(f.coords[0][0], f.coords[0][1], z)
            if not area.contains(QPointF(x, y)):
                continue
            w = widths.get(f.name)
            if w is None:
                w = widths[f.name] = fmx.horizontalAdvance(f.name)
            box = QRectF(x + 4, y - h / 2, w, h)
            pad = box.adjusted(-3, -2, 3, 2)
            keys = [(i, j) for i in range(int(pad.left() // cell), int(pad.right() // cell) + 1)
                    for j in range(int(pad.top() // cell), int(pad.bottom() // cell) + 1)]
            if any(box.intersects(t) for key in keys for t in grid.get(key, ())):
                continue
            for key in keys:
                grid.setdefault(key, []).append(pad)
            out.append((QPointF(x, y), QPointF(x + 4, y - h / 2 + asc), f))
        self._city_lay = (area, out)
        return out

    def _paint_cities(self, p, rect: QRectF, lod_zoom: float) -> None:
        """Titik dan nama kota yang titiknya di dalam `rect`."""
        shown = [e for e in self._city_layout(rect, lod_zoom) if rect.contains(e[0])]
        ink = QColor(theme.p["ink-muted"])
        dots = QPainterPath()
        for pt, _lab, _f in shown:
            dots.addEllipse(pt, 2.0, 2.0)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawPath(dots)
        p.setFont(sans(10))
        p.setPen(ink)
        for _pt, lab, f in shown:
            p.drawText(lab, f.name)
        p.restore()
        self._cities = [e[2] for e in shown]

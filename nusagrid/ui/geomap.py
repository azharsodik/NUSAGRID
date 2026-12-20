"""Tampilan Geografik: jaringan di atas peta Web Mercator yang dapat digeser dan diperbesar di mana saja di dunia.

Adegan Qt memakai piksel dunia Web Mercator (core.geo) pada zoom adegan: dunia selebar 256 x 2^zoom piksel. Karena
adegan dibangun ulang pada setiap zoom, titik GI, label, dan chip berukuran tetap di layar, dan penempat label yang
sama dengan diagram tetap berlaku. Menggeser hanya menggulir tampilan. Roda tetikus menskalakan transform seketika ke
arah kursor, lalu adegan dibangun ulang sekali pada zoom baru setelah roda diam 150 ms.

Lapisan dari bawah: air dan garis lintang-bujur (latar), peta dasar Natural Earth bawaan (BasemapItem: ubin berisi
daratan, danau, sungai, dan batas; garis lintang-bujur lagi di atasnya; kota), jaringan, lalu lapisan depan yang tetap
di layar: label lintang-bujur, penunjuk utara, skala, dan atribusi. Peta dasar dimuat dan diterjemahkan di utas latar,
dan ubinnya digambar di utas latar (BasemapPaths); peta langsung tampil tanpanya, BasemapItem ditambahkan begitu
lapisan untuk zoom adegan siap, dan ubin muncul begitu jadi. Utas Qt tidak pernah menunggu peta dasar.

Label menurut zoom: saluran yang di layar lebih pendek dari 60 px tanpa label, dan GI yang berdesakan di layar hanya
satu per gugus yang berlabel (declutter_sites, alarm didahulukan). Titik dan warna status selalu tampil. Saluran
digambar sebagai satu butir (LineBatch) dan titik GI lewat pixmap cache, supaya ribuan GI pada zoom rendah tetap
digeser di bawah 50 ms per bingkai.
"""
from __future__ import annotations

import gc
import math
import threading
import time
from contextlib import contextmanager
from typing import Callable, Optional

import numpy as np
from PySide6.QtCore import QCoreApplication, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QGraphicsItem, QStyleOptionGraphicsItem, QWidget

from ..core import basemap
from ..core.constants import GEN_ORDER, GEN_TYPES
from ..core.document import Document
from ..core.geo import MAX_LAT, metres_per_px, project, unproject, world_px
from ..core.model import in_service
from ..core.validate import branch_opened, open_branch_ends
from ..engine.overlay import worst as worst_status
from ..fmt import code, fm, kv_text
from .canvas import (CanvasView, ChipItem, Occupancy, PickItem, PolyItem, RectItem, SegmentItem, TextItem, dash_for,
                     kv_color, make_pen)
from .resources import mono, sans
from .state import MAP_ZOOM_MAX, MAP_ZOOM_MIN, UiState
from .theme import theme

MARK = {"alarm": "✖ ", "caution": "▲ "}
SITE_LABEL = (12, -26)  # posisi label GI relatif terhadap titik
WHEEL_STEP = 0.5  # tingkat zoom per takik roda (120 satuan sudut)
WHEEL_SETTLE_MS = 150  # roda diam selama ini: adegan dibangun ulang pada zoom baru
GRID_MIN_PX = 80  # jarak terdekat antargaris lintang-bujur di layar
DRAG_START_PX = 5  # seret sejauh ini (Manhattan) baru dianggap menggeser, bukan klik
PAN_SETTLE_MS = 200  # geseran selesai (tombol dilepas, atau gulir diam selama ini): label ditempatkan ulang
ANCHOR_MARGIN = 4  # label hasil hanya untuk titik dan saluran yang terlihat, ditambah tepi sempit ini (px)
BASEMAP_Z = -10.0  # peta dasar di bawah semua butir jaringan
PATH_ZOOM_STEP = 0.25  # path peta dasar dibuat pada zoom yang dibulatkan ke kelipatan ini, lalu diskalakan
SCALE_MAX_PX = 120  # panjang maksimum batang skala di layar
OVERLAY_PAD = 12  # jarak lapisan depan dari tepi viewport
LINE_LABEL_MIN_PX = 60.0  # saluran yang lebih pendek dari ini di layar tanpa label (label kode dan label hasil)
SITE_LABEL_GAP_PX = 24.0  # GI sedekat ini di layar dengan GI yang sudah berlabel tanpa label
BASEMAP_FAILED = "Peta dasar tidak dapat dimuat. Jaringan tetap tampil tanpa peta dasar."


def mix_color(tp: str) -> str:
    return theme.p["kv-275"] if tp == "import" else theme.p[GEN_TYPES[tp]["tok"]]


def grid_step(px_per_deg: float) -> float:
    """Jarak garis lintang-bujur (derajat): 1, 2, atau 5 x 10^n terkecil yang berjarak >= GRID_MIN_PX di layar."""
    need = GRID_MIN_PX / max(px_per_deg, 1e-12)
    n = math.floor(math.log10(need))
    for k in (1, 2, 5, 10):
        step = k * 10.0 ** n
        if step >= need * (1 - 1e-9):
            return min(step, 90.0)
    return 90.0


def clip_segment(p: tuple, r: tuple, rect: QRectF) -> Optional[tuple]:
    """Bagian ruas p-r di dalam `rect` (Liang-Barsky), atau None bila ruas tidak menyentuhnya."""
    dx, dy = r[0] - p[0], r[1] - p[1]
    t0, t1 = 0.0, 1.0
    for q, d in ((p[0] - rect.left(), -dx), (rect.right() - p[0], dx), (p[1] - rect.top(), -dy), (rect.bottom() - p[1], dy)):
        if d == 0:
            if q < 0:
                return None
            continue
        t = q / d
        if d < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return None
    return (p[0] + dx * t0, p[1] + dy * t0), (p[0] + dx * t1, p[1] + dy * t1)


def declutter_sites(cands: list) -> list:
    """GI yang diberi label, dari calon (kunci urut, titik, ChipItem label, ...) dalam koordinat adegan (= px layar).

    Calon dikerjakan menurut kuncinya (alarm, lalu waspada, lalu tegangan tertinggi, lalu urutan model). Calon dilewati
    bila titiknya kurang dari SITE_LABEL_GAP_PX dari GI yang sudah berlabel, atau kotak labelnya menimpa label GI yang
    sudah ada. Pada zoom rendah GI yang berdesakan jadi tinggal satu label per gugus; titik semua GI tetap tergambar.
    Indeks kisi menjaga waktunya sebanding jumlah GI."""
    gap = SITE_LABEL_GAP_PX
    cell = 64.0
    grid: dict = {}
    out = []
    for cand in sorted(cands, key=lambda c: c[0]):
        (x, y), box = cand[1], cand[2].occupied_rect()
        area = box.united(QRectF(x - gap, y - gap, 2 * gap, 2 * gap))
        keys = [(i, j) for i in range(int(area.left() // cell), int(area.right() // cell) + 1)
                for j in range(int(area.top() // cell), int(area.bottom() // cell) + 1)]
        near = {id(o): o for k in keys for o in grid.get(k, ())}.values()
        if any(math.hypot(x - ox, y - oy) < gap or box.intersects(ob) for ox, oy, ob in near):
            continue
        entry = (x, y, box)
        for k in keys:
            grid.setdefault(k, []).append(entry)
        out.append(cand)
    return out


def _deg_text(v: float, step: float, pos: str, neg: str, zero: str) -> str:
    d = max(0, -math.floor(math.log10(step) + 1e-9))
    if abs(v) < step * 1e-6:
        return zero
    return f"{fm(abs(v), d)}° " + (pos if v > 0 else neg)


def scale_bar(lat: float, zoom: float, max_px: float = SCALE_MAX_PX) -> tuple[float, str]:
    """(panjang px, label) batang skala: jarak 1, 2, atau 5 x 10^n meter terbesar yang panjangnya <= max_px."""
    mpp = metres_per_px(max(-MAX_LAT, min(MAX_LAT, lat)), zoom)
    limit = max_px * mpp
    n = math.floor(math.log10(limit))
    metres = next(k * 10.0 ** n for k in (5, 2, 1) if k * 10.0 ** n <= limit * (1 + 1e-9))
    label = f"{fm(metres / 1000.0, 0)} km" if metres >= 1000 else f"{fm(metres, 0)} m"
    return metres / mpp, label


def to_viewport(view, p: QPainter) -> None:
    """Atur `p` supaya menggambar dalam koordinat viewport `view`, juga saat adegan dirender ke gambar lain
    (QGraphicsView.render menskalakan; resetTransform tidak memperhitungkannya)."""
    inv, _ok = view.viewportTransform().inverted()
    p.setTransform(inv * p.transform())


# ------------------------------------------------------------------ peta dasar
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


class LineBatch(QGraphicsItem):
    """Semua saluran peta digambar sebagai satu butir, satu path per gaya (warna, tebal, putus-putus).

    Butir saluran (PolyItem) tetap ada untuk klik, tooltip, dan penempat label, tetapi tidak menggambar sendiri
    (ItemHasNoContents). Pada zoom rendah ribuan saluran tampil sekaligus; menggambarnya satu per satu dari Python
    memakan sebagian besar bingkai geser (sekitar 20 ms untuk 2.000 saluran, terukur).

    Hanya bagian saluran di dalam wilayah sekitar layar (layar ditambah satu layar ke tiap sisi) yang digambar; saluran
    di luarnya dilewati. Path terpotong disimpan dan dipakai ulang selama layar masih di dalam wilayah itu. Pemotongan
    juga menjaga saluran putus-putus tetap putus-putus pada zoom besar: Qt menggambar subpath putus-putus yang panjangnya
    ratusan ribu px sebagai garis penuh. Awal potongan dimundurkan ke kelipatan satu periode pola, jadi pola tidak
    bergeser saat wilayah dipotong ulang."""

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)
        self._lines: dict[tuple, list] = {}  # gaya -> [(titik, kotak)]
        self._rect = QRectF()
        self._cut: Optional[tuple] = None  # (wilayah, {gaya: path}, jumlah saluran) dari potongan terakhir

    def take(self, item: PolyItem) -> None:
        """Ambil alih gambar saluran `item`; semua saluran diambil sebelum LineBatch ditambahkan ke adegan."""
        item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemHasNoContents, True)
        key = (item.color, item.width, item.dashed)
        self._lines.setdefault(key, []).append((item.pts, item.boundingRect()))  # kotak berluas, juga untuk garis lurus
        self._rect = self._rect.united(item.boundingRect())
        self._cut = None

    def boundingRect(self):  # noqa: N802
        return self._rect

    def shape(self):
        return QPainterPath()  # tidak pernah kena klik atau pencarian butir; butir tiap saluran yang menerimanya

    def painted_lines(self) -> int:
        """Jumlah saluran yang tergambar (seluruhnya atau sebagian) pada paint() terakhir."""
        return self._cut[2] if self._cut is not None else 0

    def _clip(self, area: QRectF) -> tuple:
        groups: dict = {}
        n = 0
        for key, lines in self._lines.items():
            _color, width, dashed = key
            period = sum(dash_for(width)) * width if dashed else 0.0
            path = QPainterPath()
            for pts, box in lines:
                if not box.intersects(area):
                    continue
                if area.contains(box):
                    path.moveTo(*pts[0])
                    for q in pts[1:]:
                        path.lineTo(*q)
                    n += 1
                    continue
                hit = False
                for a, b in zip(pts, pts[1:]):
                    seg = clip_segment(a, b, area)
                    if seg is None:
                        continue
                    (x0, y0), (x1, y1) = seg
                    if period > 0:  # awal potongan pada kelipatan periode pola dari awal ruas
                        length = math.hypot(b[0] - a[0], b[1] - a[1])
                        d = math.hypot(x0 - a[0], y0 - a[1])
                        d -= math.fmod(d, period)
                        if length > 0:
                            x0, y0 = a[0] + (b[0] - a[0]) * d / length, a[1] + (b[1] - a[1]) * d / length
                    path.moveTo(x0, y0)
                    path.lineTo(x1, y1)
                    hit = True
                n += hit
            if not path.isEmpty():
                groups[key] = path
        return area, groups, n

    def paint(self, p, option: QStyleOptionGraphicsItem, _w=None):
        rect = option.exposedRect
        inv, ok = p.worldTransform().inverted()
        dev = p.device()
        if ok and dev is not None:
            rect = rect.intersected(inv.mapRect(QRectF(0, 0, dev.width(), dev.height())))
        if rect.isEmpty():
            return
        if self._cut is None or not self._cut[0].contains(rect):
            w, h = rect.width(), rect.height()
            self._cut = self._clip(rect.adjusted(-w, -h, w, h))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for (color, width, dashed), path in self._cut[1].items():
            p.setPen(make_pen(color, width, dashed))
            p.drawPath(path)


class SiteNode(PickItem):
    """Titik GI (.nd): lingkaran biasa, belah ketupat untuk waspada, persegi untuk galat."""

    RECT = QRectF(-14, -14, 28, 28)

    def __init__(self, x, y, severity, planned, selected, ident, on_pick):
        super().__init__("bus", ident, on_pick)
        self.setPos(x, y)
        self.sev, self.planned, self.selected = severity, planned, selected
        # Ribuan titik tampil sekaligus pada zoom rendah: gambar sekali ke pixmap perangkat, lalu bingkai geser hanya
        # menempelnya (menggambar ulang 2.000 titik memakan sekitar 40 ms per bingkai, terukur).
        self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)

    def boundingRect(self):  # noqa: N802
        return self.RECT

    def occupied_rect(self) -> QRectF:
        """Ruang titik yang tidak boleh ditimpa label hasil (jari-jari 8 px, tepi 1 px, sedikit longgar)."""
        p = self.pos()
        return QRectF(p.x() - 10, p.y() - 10, 20, 20)

    def _shape(self, grow: float) -> QPainterPath:
        s = 8 + grow
        path = QPainterPath()
        if self.sev == "caution" and not self.planned:
            path.addRoundedRect(QRectF(-s, -s, 2 * s, 2 * s), 2 + grow, 2 + grow)
            return QTransform().rotate(45).map(path)
        if self.sev == "alarm" and not self.planned:
            path.addRect(QRectF(-s, -s, 2 * s, 2 * s))
        else:
            path.addEllipse(QPointF(0, 0), s, s)
        return path

    def paint(self, p, _o, _w=None):
        pal = theme.p
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        if self.selected:
            p.setBrush(QColor(pal["grid-blue"]))
            p.drawPath(self._shape(4))
        p.setBrush(QColor(pal["ink-muted"] if self.planned else pal["ink-strong"]))
        p.drawPath(self._shape(1))
        p.setBrush(QColor(pal["surface-raised"]))
        p.drawPath(self._shape(0))
        fill = pal["surface-raised"]
        if not self.planned:
            fill = pal["alarm-fill"] if self.sev == "alarm" else (pal["caution-fill"] if self.sev == "caution" else pal["navy"])
        p.setBrush(QColor(fill))
        p.drawPath(self._shape(-2))


class GeoView(CanvasView):
    """Peta jaringan. Tampilan (pusat dan zoom) dipegang `UiState.map_view`; tampilan ini mengikutinya dan melaporkan
    geseran dan roda pengguna kembali ke sana."""

    def __init__(self, doc: Document, state: UiState, parent: Optional[QWidget] = None):
        super().__init__(dots=False, parent=parent)
        self.doc, self.state = doc, state
        self._dirty = False
        self._zoom_scene = state.map_view[2]  # zoom tempat adegan dibangun; transform di atasnya hanya umpan balik roda
        self._busy = False  # tampilan sedang diatur sendiri: perubahan gulir bukan geseran pengguna
        self._syncing = False  # sedang melapor ke UiState: perubahan "map" berasal dari sini
        self._drag: Optional[QPointF] = None  # titik tekan seret-geser tombol kiri
        self._drag_last: Optional[QPointF] = None  # posisi terakhir saat sudah menggeser
        self._wheel_target: Optional[float] = None
        self._wheel_anchor: Optional[tuple] = None  # (x/dunia, y/dunia, titik viewport) titik di bawah kursor
        self._wheel_timer = QTimer(self)
        self._wheel_timer.setSingleShot(True)
        self._wheel_timer.setInterval(WHEEL_SETTLE_MS)
        self._wheel_timer.timeout.connect(self._wheel_settle)
        self._pan_timer = QTimer(self)  # satu bangun ulang setelah geseran selesai, tidak pernah selama menyeret
        self._pan_timer.setSingleShot(True)
        self._pan_timer.setInterval(PAN_SETTLE_MS)
        self._pan_timer.timeout.connect(self._pan_settle)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._set_scene_rect()
        self.horizontalScrollBar().valueChanged.connect(self._on_scrolled)
        self.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.state.changed.connect(self._on_state)
        theme.changed.connect(self._on_theme_rebuild)
        self._basemap_paths = BasemapPaths(self)
        self._basemap_paths.built.connect(self.viewport().update)
        self._basemap: Optional[BasemapItem] = None
        basemap_loader().ready.connect(self._on_basemap_ready)
        self._labels: set[tuple[str, str]] = set()

    def shutdown(self) -> None:
        """Jendela ditutup: hentikan pekerja ubin peta dasar (menunggu sebentar) sebelum tampilan dihapus."""
        self._wheel_timer.stop()
        self._pan_timer.stop()
        self._basemap_paths.stop()

    def visible_labels(self) -> set[tuple[str, str]]:
        """(jenis, id) label yang tergambar pada bangun ulang terakhir: ("line", id saluran) untuk label kode atau
        hasil saluran, ("bus", bus teratas GI) untuk label GI dan label hasilnya. Label kode (nama GI dan kode
        saluran) dibuat untuk seluruh model, juga yang di luar layar; label hasil hanya untuk GI dan saluran yang
        terlihat. Saluran pendek dan GI yang berdesakan di layar tanpa label (lihat declutter_sites)."""
        return set(self._labels)

    # ------------------------------------------------------------ koordinat
    def scene_zoom(self) -> float:
        """Zoom Web Mercator tempat adegan dibangun (koordinat adegan = piksel dunia pada zoom ini)."""
        return self._zoom_scene

    def _effective_zoom(self) -> float:
        return self._zoom_scene + math.log2(self.transform().m11())

    def geo_at(self, pos: QPointF) -> tuple[float, float]:
        """(lat, lon) di titik viewport `pos`, tanpa pembulatan ke piksel."""
        inv, _ok = self.viewportTransform().inverted()
        s = inv.map(QPointF(pos))
        return unproject(s.x(), s.y(), self._zoom_scene)

    def site_xy(self, site) -> Optional[tuple[float, float]]:
        """Posisi adegan GI `site` pada zoom adegan: bus pertama GI itu yang berkoordinat; None bila tidak ada."""
        for b in self.doc.net.buses:
            if b.site == site and b.lat is not None and b.lon is not None:
                return project(b.lat, b.lon, self._zoom_scene)
        return None

    def _viewport_center(self) -> QPointF:
        vp = self.viewport()
        return QPointF(vp.width() / 2.0, vp.height() / 2.0)

    def _set_scene_rect(self) -> None:
        """Dunia ditambah setengah viewport di tiap sisi: titik mana pun di dunia dapat dibawa ke tengah layar,
        tetapi pusat tampilan tidak pernah keluar dunia."""
        w = world_px(self._zoom_scene)
        vp = self.viewport()
        mx, my = vp.width() / 2.0 + 1, vp.height() / 2.0 + 1
        self.setSceneRect(QRectF(-mx, -my, w + 2 * mx, w + 2 * my))

    def _center_on(self, lat: float, lon: float) -> None:
        self._busy = True
        try:
            x, y = project(lat, lon, self._zoom_scene)
            self.centerOn(QPointF(x, y))
        finally:
            self._busy = False

    def update_scrollbars(self) -> None:
        """Peta tidak memakai bilah gulir: digeser dengan seret dan roda."""

    def resizeEvent(self, e):  # noqa: N802
        self._busy = True
        try:
            super().resizeEvent(e)
            self._set_scene_rect()
        finally:
            self._busy = False
        vp = self.viewport()
        if vp.width() > 0 and vp.height() > 0:
            self.state.map_size = (float(vp.width()), float(vp.height()))
        lat, lon, _z = self.state.map_view
        self._center_on(lat, lon)
        if self.isVisible():
            self._pan_timer.start()  # bagian yang terlihat berubah: label ditempatkan ulang

    # ------------------------------------------------------------ sinkron dengan UiState
    def _on_state(self, part: str) -> None:
        if part != "map" or self._syncing:
            return
        self._wheel_timer.stop()
        self._wheel_target = self._wheel_anchor = None
        lat, lon, z = self.state.map_view
        if z != self._zoom_scene or not self.transform().isIdentity():
            self.request_rebuild()
        else:
            self._center_on(lat, lon)
            self._pan_timer.start()

    def _report(self, lat: float, lon: float, zoom: float) -> None:
        self._syncing = True
        try:
            self.state.set_map_view(lat, lon, zoom)
        finally:
            self._syncing = False

    def _report_center(self) -> None:
        lat, lon = self.geo_at(self._viewport_center())
        self._report(lat, lon, self._effective_zoom())

    def _on_scrolled(self, _v=None) -> None:
        """Gulir oleh pengguna (seret, tombol tengah, papan ketik): laporkan, lalu tempatkan ulang label setelah
        geseran selesai."""
        if self._busy:
            return
        self._report_center()
        if self._drag_last is not None or self._pan is not None:
            self._pan_timer.stop()  # masih menyeret: dijadwalkan saat tombol dilepas
        else:
            self._pan_timer.start()

    def _pan_settle(self) -> None:
        self.rebuild()

    # ------------------------------------------------------------ geser
    def mousePressEvent(self, e):  # noqa: N802
        self._drag = self._drag_last = None
        if (e.button() == Qt.MouseButton.LeftButton and self.state.tool == "select"
                and not self._has_pick(e.position().toPoint())):
            self._drag = e.position()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag is not None and e.buttons() & Qt.MouseButton.LeftButton:
            pos = e.position()
            if self._drag_last is None and (pos - self._drag).manhattanLength() >= DRAG_START_PX:
                self._drag_last = self._drag
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._drag_last is not None:
                self._scroll_by(pos - self._drag_last)
                self._drag_last = pos
                e.accept()
                return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        panned = (e.button() == Qt.MouseButton.MiddleButton and self._pan is not None) or (
            e.button() == Qt.MouseButton.LeftButton and self._drag_last is not None)
        if e.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            if self._drag_last is not None:
                self.unsetCursor()
            self._drag = self._drag_last = None
        super().mouseReleaseEvent(e)
        if panned:
            self._pan_timer.start()

    def _scroll_by(self, d: QPointF) -> None:
        h, v = self.horizontalScrollBar(), self.verticalScrollBar()
        h.setValue(h.value() - round(d.x()))
        v.setValue(v.value() - round(d.y()))

    def empty_click_at(self, pos: QPointF) -> None:
        lat, lon = self.geo_at(pos)  # di tepi luar dunia: dipotong ke batas proyeksi
        self.state.canvas_click_map(max(-MAX_LAT, min(MAX_LAT, lat)), max(-180.0, min(180.0, lon)))

    # ------------------------------------------------------------ perbesar dengan roda
    def wheelEvent(self, e):  # noqa: N802
        e.accept()
        dy = e.angleDelta().y()
        if dy == 0:
            return
        cur = self._wheel_target if self._wheel_target is not None else self._effective_zoom()
        target = max(MAP_ZOOM_MIN, min(MAP_ZOOM_MAX, cur + dy / 120.0 * WHEEL_STEP))
        if target == cur:
            return
        pos = QPointF(e.position())
        inv, _ok = self.viewportTransform().inverted()
        anchor = inv.map(pos)  # titik adegan di bawah kursor
        w = world_px(self._zoom_scene)
        self._wheel_anchor = (anchor.x() / w, anchor.y() / w, pos)
        self._wheel_target = target
        k = 2.0 ** (target - self._zoom_scene)
        self._busy = True
        try:
            self.setTransform(QTransform.fromScale(k, k))
            self._scroll_by(pos - self.viewportTransform().map(anchor))  # titik itu kembali ke bawah kursor
        finally:
            self._busy = False
        self._report_center()
        self._pan_timer.stop()  # bangun ulang roda menempatkan label untuk tampilan baru
        self._wheel_timer.start()  # satu jadwal: roda berikutnya memulai ulang hitungan 150 ms

    def _wheel_settle(self) -> None:
        if self._wheel_anchor is None or self._wheel_target is None:
            return
        ax, ay, pos = self._wheel_anchor
        z = self._wheel_target
        self._wheel_target = self._wheel_anchor = None
        w = world_px(z)
        c = self._viewport_center()
        cx = min(max(ax * w + c.x() - pos.x(), 0.0), w)
        cy = min(max(ay * w + c.y() - pos.y(), 0.0), w)
        lat, lon = unproject(cx, cy, z)
        self._report(lat, lon, z)
        self.rebuild()

    # ------------------------------------------------------------ latar: air dan garis lintang-bujur
    def drawBackground(self, p, rect):  # noqa: N802
        p.save()
        to_viewport(self, p)
        p.fillRect(QRectF(self.viewport().rect()), QColor(theme.p["ok-bg"]))  # air
        p.restore()
        self._paint_graticule(p, lines=True)

    def _graticule(self):
        """Garis lintang-bujur yang terlihat: (jarak, [(bujur, x viewport)], [(lintang, y viewport)])."""
        vp = self.viewport()
        vw, vh = vp.width(), vp.height()
        vt = self.viewportTransform()
        zs = self._zoom_scene
        step = grid_step(world_px(self._effective_zoom()) / 360.0)
        lat_top, lon_left = self.geo_at(QPointF(0, 0))
        lat_bot, lon_right = self.geo_at(QPointF(vw, vh))
        lon0, lon1 = max(lon_left, -180.0), min(lon_right, 180.0)
        lat0, lat1 = max(lat_bot, -MAX_LAT), min(lat_top, MAX_LAT)
        meridians, parallels = [], []
        k = math.ceil(lon0 / step - 1e-9)
        while k * step <= lon1 + 1e-9:
            lon = k * step
            meridians.append((lon, vt.map(QPointF(project(0.0, lon, zs)[0], 0.0)).x()))
            k += 1
        k = math.ceil(lat0 / step - 1e-9)
        while k * step <= lat1 + 1e-9:
            lat = k * step
            parallels.append((lat, vt.map(QPointF(0.0, project(lat, 0.0, zs)[1])).y()))
            k += 1
        return step, meridians, parallels

    def _paint_graticule(self, p, lines: bool = False, labels: bool = False) -> None:
        """Garis (di latar dan lagi di atas daratan peta dasar) atau labelnya (di lapisan depan supaya tidak tertutup
        daratan)."""
        pal = theme.p
        vp = self.viewport()
        vw, vh = vp.width(), vp.height()
        step, meridians, parallels = self._graticule()
        p.save()
        to_viewport(self, p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        if lines:
            grid = QPen(QColor(pal["line"]), 1)
            grid.setDashPattern([2, 4])
            p.setPen(grid)
            for _lon, x in meridians:
                p.drawLine(QPointF(x, 0), QPointF(x, vh))
            for _lat, y in parallels:
                p.drawLine(QPointF(0, y), QPointF(vw, y))
        if labels:
            p.setFont(mono(10, 400))
            p.setPen(QColor(pal["ink-muted"]))
            for lon, x in meridians:
                p.drawText(QPointF(x + 4, vh - 8), _deg_text(lon, step, "BT", "BB", "0°"))
            north = self.overlay_rects()["north"].adjusted(0, -4, 0, 18)  # label di bawah penunjuk utara dilewati
            for lat, y in parallels:
                if not (north.top() <= y <= north.bottom()):
                    p.drawText(QPointF(4, y - 4), _deg_text(lat, step, "LU", "LS", "0° ekuator"))
        p.restore()

    # ------------------------------------------------------------ lapisan depan: penunjuk utara, skala, atribusi, pesan
    def overlay_text(self, name: str) -> str:
        if name == "attribution":
            return basemap.ATTRIBUTION
        if name == "scale":
            return self._scale()[1]
        if name == "status":
            return BASEMAP_FAILED if basemap_loader().error is not None else ""
        return "U" if name == "north" else ""

    def _scale(self) -> tuple[float, str]:
        lat, _lon = self.geo_at(QPointF(self.viewport().rect().center()))
        return scale_bar(lat, self._effective_zoom(), SCALE_MAX_PX)

    def overlay_rects(self) -> dict[str, QRectF]:
        """Kotak lapisan depan dalam koordinat viewport: penunjuk utara (kiri atas), skala (kiri bawah), atribusi
        (kanan bawah), dan pesan peta dasar gagal dimuat (tengah atas, hanya bila ada)."""
        vp = self.viewport()
        vw, vh = vp.width(), vp.height()
        pad = OVERLAY_PAD
        fa = QFontMetricsF(sans(10))
        aw, ah = fa.horizontalAdvance(basemap.ATTRIBUTION) + 12, fa.height() + 6
        px, _label = self._scale()
        fs = QFontMetricsF(mono(10, 400))
        sw = max(px, fs.horizontalAdvance(_label)) + 16
        out = {
            "north": QRectF(pad, pad + 12, 24, 40),
            "scale": QRectF(pad, vh - pad - 34, sw, 34),
            "attribution": QRectF(vw - aw, vh - ah, aw, ah),
        }
        status = self.overlay_text("status")
        if status:
            metrics = QFontMetricsF(sans(11))
            tw = min(metrics.horizontalAdvance(status) + 24, max(0.0, vw - 2 * pad - 48))
            out["status"] = QRectF((vw - tw) / 2, pad, tw, metrics.height() + 12)
        return out

    def drawForeground(self, p, rect):  # noqa: N802
        self._paint_graticule(p, labels=True)
        pal = theme.p
        r = self.overlay_rects()
        p.save()
        to_viewport(self, p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # penunjuk utara (gaya peta lama)
        n = r["north"]
        p.save()
        p.translate(n.center().x(), n.top() + 26)
        arrow = QPainterPath()
        arrow.moveTo(0, -14)
        arrow.lineTo(7, 10)
        arrow.lineTo(0, 5)
        arrow.lineTo(-7, 10)
        arrow.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(pal["ink-strong"]))
        p.drawPath(arrow)
        p.setFont(mono(10, 400))
        p.setPen(QColor(pal["ink-strong"]))
        p.drawText(QRectF(-20, -34, 40, 14), int(Qt.AlignmentFlag.AlignHCenter.value), "U")
        p.restore()
        # skala
        s = r["scale"]
        px, label = self._scale()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.rgba("surface", 0.8))
        p.drawRoundedRect(s, 3, 3)
        x0, y0 = s.left() + 8, s.bottom() - 9
        p.setPen(QPen(QColor(pal["ink-strong"]), 2))
        p.drawLine(QPointF(x0, y0), QPointF(x0 + px, y0))
        p.drawLine(QPointF(x0, y0 - 4), QPointF(x0, y0))
        p.drawLine(QPointF(x0 + px, y0 - 4), QPointF(x0 + px, y0))
        p.setFont(mono(10, 400))
        p.drawText(QRectF(x0, s.top() + 3, s.width() - 16, 14), int(Qt.AlignmentFlag.AlignLeft.value), label)
        # atribusi
        a = r["attribution"]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.rgba("surface", 0.8))
        p.drawRect(a)
        p.setFont(sans(10))
        p.setPen(QColor(pal["ink-muted"]))
        p.drawText(a, int(Qt.AlignmentFlag.AlignCenter.value), basemap.ATTRIBUTION)
        # peta dasar gagal dimuat: tanpa pesan ini peta tampak sebagai laut kosong tanpa penjelasan
        m = r.get("status")
        if m is not None:
            p.setPen(QPen(QColor(pal["caution-fill"]), 1))
            p.setBrush(QColor(pal["caution-bg"]))
            p.drawRoundedRect(m.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
            p.setFont(sans(11))
            p.setPen(QColor(pal["caution-ink"]))
            text = QFontMetricsF(sans(11)).elidedText(self.overlay_text("status"), Qt.TextElideMode.ElideRight, m.width() - 16)
            p.drawText(m, int(Qt.AlignmentFlag.AlignCenter.value), text)
        p.restore()

    # ------------------------------------------------------------ bangun adegan
    def _on_theme_rebuild(self, _n=None):
        self.request_rebuild()

    def _add_basemap(self) -> None:
        """Tambahkan peta dasar untuk zoom adegan bila lapisannya siap; bila belum, pemuat latar dijadwalkan dan peta
        dasar ditambahkan oleh _on_basemap_ready. Utas Qt tidak pernah menunggu aset."""
        bm = basemap_loader().request(path_zoom(self._zoom_scene))
        if bm is not None:
            item = BasemapItem(self._zoom_scene, bm, self._basemap_paths, lambda p: self._paint_graticule(p, lines=True))
            self._basemap = self.add(item, BASEMAP_Z)
            self._prefetch_basemap()

    def _prefetch_basemap(self) -> None:
        """Bangun di latar ubin peta dasar di sekitar layar (setengah layar ke tiap sisi), yang terlihat lebih dulu,
        supaya geseran berikutnya menemukan ubin yang sudah siap."""
        if self._basemap is None:
            return
        vis = self.mapToScene(self.viewport().rect()).boundingRect()
        dpr = self.devicePixelRatioF()
        w, h = vis.width() / 2, vis.height() / 2
        ring = self._basemap.prefetch(vis.adjusted(-w, -h, w, h), dpr)
        self._basemap_paths.size_for(ring)
        self._basemap.prefetch(vis, dpr)

    def _on_basemap_ready(self) -> None:
        if self._basemap is None:
            self._add_basemap()
        self.viewport().update()  # pesan gagal muat, bila pemuat berhenti dengan galat

    def request_rebuild(self) -> None:
        if not self._dirty:
            self._dirty = True
            QTimer.singleShot(0, self.rebuild)

    def paintEvent(self, e):  # noqa: N802
        with self._basemap_paths.hold():  # pekerja sel peta dasar menunggu: bingkai tidak berbagi GIL
            super().paintEvent(e)

    def rebuild(self) -> None:
        with self._basemap_paths.hold():
            self._rebuild()

    def _rebuild(self) -> None:
        self._dirty = False
        st, doc = self.state, self.doc
        vp = self.viewport()
        if st.map_fit_pending and self.isVisible() and vp.width() >= 50 and vp.height() >= 50:
            st.map_size = (float(vp.width()), float(vp.height()))
            self._syncing = True
            try:
                st.map_fit()  # pertama kali tampil, atau berkas dibuka tanpa tampilan tersimpan: semua GI terlihat
            finally:
                self._syncing = False
        self._wheel_timer.stop()
        self._pan_timer.stop()
        self._wheel_target = self._wheel_anchor = None
        lat, lon, z = st.map_view
        self._basemap = None
        self.clear_scene()
        self._busy = True
        try:
            self.resetTransform()
            self._zoom_scene = z
            self._set_scene_rect()
        finally:
            self._busy = False
        self._center_on(lat, lon)
        self._add_basemap()
        net, year, sev = doc.net, doc.year, st.sev
        pal = theme.p
        show_pl = st.ly_plan
        sel = doc.selection
        pick = lambda k, i: st.select_el(k, i)  # noqa: E731
        pick_bus = lambda _k, i: st.pick_bus(i)  # noqa: E731

        def is_sel(k, i):
            return bool(sel) and sel[0] == k and sel[1] == i

        ov = st.canvas_view() if st.ly_result else None  # hasil sah studi terpilih; None = tanpa label hasil
        pend_lines: list = []  # label hasil saluran dan lokasi; ditempatkan setelah semua butir dasar tergambar
        pend_sites: list = []
        labels = self._labels = set()  # (jenis, id) label yang tergambar; lihat visible_labels

        bm = net.bus_map()
        sites: dict = {}
        where: dict = {}  # GI -> posisi adegan (bus pertama yang berkoordinat)
        for b in net.buses:
            sites.setdefault(b.site, []).append(b)
            if b.site not in where and b.lat is not None and b.lon is not None:
                where[b.site] = project(b.lat, b.lon, z)
        site_pos = where.get

        opened = open_branch_ends(net, year)  # saluran yang dikeluarkan saklar bus-cabang terbuka: putus-putus
        line_batch = LineBatch()  # menggambar semua saluran; butir saluran hanya untuk klik dan label
        for l in net.lines:
            A, B = bm.get(l.a), bm.get(l.b)
            if A is None or B is None or A.site == B.site:
                continue
            pl = l.cod > year
            if pl and not show_pl:
                continue
            p, r = site_pos(A.site), site_pos(B.site)
            if p is None or r is None:
                continue
            on = is_sel("line", l.id)
            s = sev.get(f"line:{l.id}")
            tag = ov.branch("line", l.id) if ov is not None and not pl else None
            lc = kv_color(l.kv)
            if tag is not None:
                lc = pal["alarm-fill"] if tag.status == "alarm" else (pal["caution-fill"] if tag.status == "caution" else lc)
            if on:
                self.add(SegmentItem([p, r], 9, pal["selection"], halo=True), 0.5)
            dashed = pl or branch_opened(l, opened)
            line = self.add(PolyItem([p, r], 3.5 if l.kv >= 275 else 2.5, lc, dashed, False, "line", l.id, pick), 1)
            line_batch.take(line)
            if math.hypot(r[0] - p[0], r[1] - p[1]) < LINE_LABEL_MIN_PX:
                continue  # terlalu pendek di layar: garis dan warnanya saja
            if tag is not None:
                pend_lines.append((l, tag, s, on, p, r))
                continue
            tone = "al" if s == "alarm" else ("ca" if s == "caution" else "")
            self.add(ChipItem((p[0] + r[0]) / 2, (p[1] + r[1]) / 2, MARK.get(s, "") + l.id, tone, pl, on, "center", "line", l.id, pick), 3)
            labels.add(("line", l.id))
        self.add(line_batch, 1)

        # saklar bus-bus dan trafo tiga belitan antar-GI: sambungan antarlokasi (di dalam satu GI tidak tergambar)
        links = [("switch", sw, sw.a, (sw.b,), not sw.closed) for sw in net.switches if sw.et == "bb"]
        links += [("trafo3", t, t.hv, (t.mv, t.lv), False) for t in net.trafo3s]
        for kind, e, home, others, cut in links:
            pl = e.cod > year
            if (pl and not show_pl) or home not in bm:
                continue
            site = bm[home].site
            p = site_pos(site)
            if p is None:
                continue
            on = is_sel(kind, e.id)
            seen = {site}
            for ob in (bm.get(o) for o in others):
                if ob is None or ob.site in seen:
                    continue
                seen.add(ob.site)
                r = site_pos(ob.site)
                if r is not None:
                    self.add(PolyItem([p, r], 2.5, kv_color(ob.kv), pl or cut, on, kind, e.id, pick), 1)

        order = {"alarm": 2, "caution": 1}
        cands: list = []  # GI yang titiknya tergambar, calon label
        for sk, bl in sites.items():
            if all(b.cod > year for b in bl) and not show_pl:
                continue
            pt = site_pos(sk)
            if pt is None:
                continue
            top = sorted(bl, key=lambda b: -b.kv)[0]
            worst = None
            for b in bl:
                s = sev.get(f"bus:{b.id}")
                if s and (worst is None or order.get(s, 0) > order.get(worst, 0)):
                    worst = s
            on = any(is_sel("bus", b.id) for b in bl)
            pl = all(b.cod > year for b in bl)
            stag = None
            if ov is not None and not pl:
                stag = ov.site([b.id for b in bl])
                # status hasil ikut menentukan bentuk titik dan tanda pada label, yang terparah menang
                merged = worst_status(worst or "ok", *[ov.bus_status(b.id) or "ok" for b in bl])
                worst = merged if merged in order else worst
            self.add(SiteNode(pt[0], pt[1], worst, pl, on, top.id, pick_bus), 2)
            ga = SITE_LABEL
            label = MARK.get(worst, "") + code(sk) + " · " + "/".join(kv_text(b.kv) for b in bl)
            chip = ChipItem(pt[0] + ga[0], pt[1] + ga[1], label, "", pl, on, "tl", "bus", top.id, pick_bus)
            cands.append(((-order.get(worst, 0), -top.kv, len(cands)), pt, chip, stag, on, top, bl))

        gens_at: dict = {}  # bus -> pembangkit yang beroperasi
        for g in net.gens:
            if in_service(g, year):
                gens_at.setdefault(g.bus, []).append(g)
        for _key, pt, lab, stag, on, top, bl in declutter_sites(cands):
            ga = SITE_LABEL
            self.add(lab, 3)
            labels.add(("bus", top.id))
            if stag is not None:
                pend_sites.append((pt, ga, lab.w, stag, on, top.id))
            gl = [g for b in bl for g in gens_at.get(b.id, ())]
            tot = sum((g.mw or 0) for g in gl)
            if tot > 0:
                ax = 0.0
                bw = min(64.0, max(24.0, tot / 6))
                for t in GEN_ORDER:
                    v = sum((g.mw or 0) for g in gl if g.tp == t)
                    if v > 0:
                        w2 = v / tot * bw
                        self.add(RectItem(pt[0] + 10 + ax, pt[1] + 8, w2, 6, mix_color(t)), 1)
                        ax += w2
                self.add(TextItem(pt[0] + 10, pt[1] + 15, f"{fm(tot, 0)} MW", "ink-muted", False, 90, "left"), 1)

        if ov is not None:
            self._draw_results(pend_lines, pend_sites, pick, pick_bus)

    def _draw_results(self, pend_lines, pend_sites, pick, pick_bus) -> None:
        """Label hasil pada peta: tegangan di dekat label tiap lokasi GI, pembebanan saluran di tengah garis.

        Lokasi dikerjakan lebih dulu karena calon posisinya sedikit (dekat label dan titik), sedangkan saluran punya
        banyak calon di sepanjang dan di samping garisnya. Posisi dicari di antara calon supaya tidak menimpa label
        lokasi, batang bauran, atau label lain; bila semuanya penuh, dipilih yang tumpang tindihnya paling kecil.
        """
        occ = Occupancy(self._scene)
        # Hanya yang terlihat yang diberi label hasil; label itu didorong masuk ke viewport bila calonnya keluar.
        # Titik atau saluran di luar layar tanpa label, supaya label tidak menempel di tepi jauh dari elemennya.
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        bounds = visible.adjusted(2, 2, -2, -2)
        anchor_area = visible.adjusted(-ANCHOR_MARGIN, -ANCHOR_MARGIN, ANCHOR_MARGIN, ANCHOR_MARGIN)
        h = ChipItem.H_DEFAULT
        for pt, ga, lw, tag, on, top_id in pend_sites:
            if not anchor_area.contains(QPointF(*pt)):
                continue
            status = tag.status
            text = ("✖ " if status == "alarm" else ("▲ " if status == "caution" else "")) + tag.text
            chip = ChipItem(0, 0, text, "al" if status == "alarm" else ("ca" if status == "caution" else ""), False, on, "tl", "bus", top_id, pick_bus, result=True)
            w = chip.w
            lx, ly = pt[0] + ga[0], pt[1] + ga[1]
            row = h + 3
            cands = [
                (lx, ly + row, True),
                (lx, ly - row, True),
                (lx + lw + 4, ly, True),
                (lx - w - 4, ly, True),
                (pt[0] - w / 2, pt[1] + 18, True),
                (pt[0] - w / 2, pt[1] - 18 - h, True),
                (pt[0] + 16, pt[1] - h / 2, True),
                (pt[0] - 16 - w, pt[1] - h / 2, True),
                # lingkar kedua, bila lingkar pertama penuh
                (lx, ly + 2 * row, True),
                (lx, ly - 2 * row, True),
                (lx + lw + 4, ly + row, True),
                (lx + lw + 4, ly - row, True),
                (lx - w - 4, ly + row, True),
                (lx - w - 4, ly - row, True),
                (pt[0] - w / 2, pt[1] + 18 + row, True),
                (pt[0] - w / 2, pt[1] - 18 - h - row, True),
                (pt[0] + 16, pt[1] + 4, True),
                (pt[0] + 16, pt[1] - h - 4, True),
                (pt[0] - 16 - w, pt[1] + 4, True),
                (pt[0] - 16 - w, pt[1] - h - 4, True),
            ]
            x0, y0 = occ.place(cands, w, h, bounds)
            chip.setPos(x0, y0)
            chip.setToolTip(tag.tip)
            self.add(chip, 3)
            self._labels.add(("bus", top_id))

        for l, tag, s, on, p, r in pend_lines:
            seg = clip_segment(p, r, anchor_area)  # label di bagian saluran yang terlihat
            if seg is None:
                continue
            p, r = seg
            status = worst_status(tag.status, s if s in ("alarm", "caution") else "ok")
            mark = "✖ " if status == "alarm" else ("▲ " if status == "caution" else "")
            tone = "al" if status == "alarm" else ("ca" if status == "caution" else "")
            dx, dy = r[0] - p[0], r[1] - p[1]
            n = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / n, dx / n  # normal garis
            ts = (0.5, 0.38, 0.62, 0.26, 0.74, 0.44, 0.56, 0.32, 0.68, 0.2, 0.8, 0.14, 0.86)

            def cands_for(w: float):
                off = abs(nx) * w / 2 + abs(ny) * h / 2 + 5  # jarak pusat label dari garis supaya label tidak menutupnya

                def at(t: float, k: float):
                    cx, cy = p[0] + dx * t + nx * off * k, p[1] + dy * t + ny * off * k
                    return (cx - w / 2, cy - h / 2, abs(k) >= 1.0)  # garis dihindari hanya bila label sudah di sampingnya

                out = [at(t, 0.0) for t in ts]  # tepat pada garis
                for ks in ((1.0, -1.0), (0.45, -0.45, 0.8, -0.8), (1.7, -1.7)):  # di samping, menyentuh sedikit, lebih jauh
                    out += [at(t, k) for t in ts for k in ks]
                return out

            # Label penuh "L-04 · 40 %"; pada garis yang terlalu pendek untuk label penuh, hanya pembebanannya
            chip = ChipItem(0, 0, mark + f"{l.id} · {tag.short}", tone, False, on, "tl", "line", l.id, pick, result=True)
            x0, y0, pen = occ.search(cands_for(chip.w), chip.w, h, bounds)
            if pen > 0.0:
                small = ChipItem(0, 0, mark + tag.short, tone, False, on, "tl", "line", l.id, pick, result=True)
                x1, y1, pen1 = occ.search(cands_for(small.w), small.w, h, bounds)
                if pen1 < pen:
                    chip, x0, y0 = small, x1, y1
            occ.claim(QRectF(x0, y0, chip.w, h))
            chip.setPos(x0, y0)
            chip.setToolTip(tag.tip)
            self.add(chip, 3)
            self._labels.add(("line", l.id))


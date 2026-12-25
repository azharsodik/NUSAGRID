"""Pengunduh ubin latar: memori LRU, cache disk, lalu jaringan (XYZ) atau berkas MBTiles.

Unduhan berjalan lewat QNetworkAccessManager di utas antarmuka tanpa memblokirnya; paling banyak MAX_PARALLEL
permintaan sekaligus, sisanya mengantre. Antrean melayani permintaan terbaru lebih dulu (ubin yang baru terlihat
mendahului ubin yang sudah dilewati geseran) dan paling panjang MAX_QUEUE; yang tertua dibuang dan diminta lagi
bila terlihat lagi. Kunci API tidak pernah masuk cache, status, galat, atau log.
"""
from __future__ import annotations

import time
import weakref
from collections import OrderedDict
from contextlib import contextmanager
from typing import Optional

import shiboken6
from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QImage
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from nusagrid import __version__
from nusagrid.core.tile_store import TileCache, open_mbtiles
from nusagrid.core.tiles import check_template, source_id, tile_url

from .tile_settings import TileSettings

USER_AGENT = f"NUSAGRID/{__version__}"
MAX_PARALLEL = 6
MAX_RETRIES = 2
MEMORY_TILES = 512
TRANSFER_TIMEOUT_MS = 15000
FAILS_FOR_STATUS = 6
MAX_QUEUE = 256  # ubin yang menunggu unduhan; lebih dari ini yang tertua dibuang
DEFER_BUDGET_MS = 15.0  # baca disk yang ditunda paint(): paling lama sekian per putaran peristiwa
MAX_ABSENT = 4096  # ubin yang diketahui tidak ada (MBTiles, atau cache saat offline)

_STATUS = "Ubin tidak dapat dimuat ({}). Peta dasar bawaan tetap tampil."

Key = tuple[int, int, int]

_fetchers: "weakref.WeakSet[TileFetcher]" = weakref.WeakSet()


def abort_all() -> None:
    """Menghentikan semua unduhan yang sedang berjalan di semua pengunduh. Hanya dipakai tes (pembersihan antartes);
    saat aplikasi ditutup GeoView melepas pengunduhnya sendiri lewat ``_release_tiles``."""
    for f in list(_fetchers):
        try:
            f.abort()
        except RuntimeError:  # sisi C++ sudah dihapus bersama induknya
            pass


class TileFetcher(QObject):
    ready = Signal(int, int, int, QImage)
    status_changed = Signal(str)

    def __init__(self, settings: TileSettings, cache: Optional[TileCache], parent=None):
        super().__init__(parent)
        self._settings = settings
        self._cache = cache
        self._mem: OrderedDict[Key, QImage] = OrderedDict()
        self._queue: OrderedDict[Key, None] = OrderedDict()
        self._running: dict[QNetworkReply, tuple[Key, str]] = {}
        self._fails: dict[Key, int] = {}
        self._inflight: set[Key] = set()  # sedang diunduh
        self._absent: set[Key] = set()  # sudah dicari dan tidak ada; tidak dicari lagi di sqlite tiap bingkai
        self._closed = False
        self._batch: Optional[list[Key]] = None  # permintaan unduhan yang dikumpulkan selama batch()
        self._deferred: OrderedDict[Key, None] = OrderedDict()  # dari request_later: dibaca di putaran berikut
        self._defer_timer = QTimer(self)
        self._defer_timer.setSingleShot(True)
        self._defer_timer.setInterval(0)
        self._defer_timer.timeout.connect(self._load_deferred)
        self._streak = 0
        self.status = ""
        self.error: Optional[str] = None
        self._mb = None
        self._nam: Optional[QNetworkAccessManager] = None
        self._source = ""
        if settings.mode == "xyz":
            self.error = check_template(settings.url)
            self._source = source_id(settings.url)
        elif settings.mode == "mbtiles":
            self._mb, self.error = open_mbtiles(settings.mbtiles)
        self._info = self._mb.info() if self._mb is not None else None  # tetap terbaca setelah close()
        _fetchers.add(self)

    # ------------------------------------------------------------ antarmuka
    def request(self, z: int, x: int, y: int) -> Optional[QImage]:
        """Ubin yang sudah ada diberikan langsung; ubin lain diantrekan dan dikirim lewat ``ready`` saat tiba."""
        if self._closed or self.error is not None or self._settings.mode not in ("xyz", "mbtiles"):
            return None
        key = (z, x, y)
        img = self._mem.get(key)
        if img is not None:
            self._mem.move_to_end(key)
            return img
        # Dipanggil dari paint(): ubin yang sedang diunduh, sudah gagal, atau diketahui tidak ada tidak dicari
        # lagi di sqlite.
        if key in self._queue:
            self._enqueue(key)  # masih dibutuhkan: maju ke depan antrean
            return None
        if key in self._absent or key in self._inflight or self._fails.get(key, 0) >= 1 + MAX_RETRIES:
            return None
        if self._mb is not None:
            img = self._remember(key, self._decode(self._mb.get(z, x, y)))
            if img is None:
                self._mark_absent(key)
            return img
        if self._cache is not None:
            img = self._remember(key, self._decode(self._cache.get(self._source, z, x, y)))
            if img is not None:
                return img
        if self._settings.offline:
            self._mark_absent(key)  # offline tidak ada yang menulis cache, jadi ubin ini tetap tidak ada
            return None
        self._enqueue(key)
        return None

    @contextmanager
    def batch(self):
        """Permintaan unduhan di dalam blok ini masuk antrean saat blok selesai, dengan urutan pemanggilan dilayani
        lebih dulu. paint() meminta dari tengah layar keluar, jadi ubin tengah diunduh lebih dulu."""
        if self._batch is not None:  # bersarang: ikut batch luar
            yield
            return
        self._batch = []
        try:
            yield
        finally:
            keys, self._batch = self._batch, None
            for key in reversed(keys):
                self._push(key)
            self._pump()

    def request_later(self, z: int, x: int, y: int) -> Optional[QImage]:
        """Seperti ``request`` tanpa membaca disk sekarang (paint() yang sudah memakai anggaran dekodenya): ubin dari
        memori diberikan langsung; ubin lain dibaca dari MBTiles/cache pada putaran peristiwa berikut, lalu dikirim
        lewat ``ready`` atau diantrekan untuk diunduh seperti biasa. Tidak ada ubin yang dilewati."""
        if self._closed or self.error is not None or self._settings.mode not in ("xyz", "mbtiles"):
            return None
        key = (z, x, y)
        img = self._mem.get(key)
        if img is not None:
            self._mem.move_to_end(key)
            return img
        if key in self._queue:
            self._enqueue(key)
            return None
        if key in self._absent or key in self._inflight or self._fails.get(key, 0) >= 1 + MAX_RETRIES:
            return None
        self._deferred[key] = None
        if not self._defer_timer.isActive():
            self._defer_timer.start()
        return None

    def cached(self, z: int, x: int, y: int) -> Optional[QImage]:
        """Ubin dari memori saja, tanpa membaca disk dan tanpa mengunduh (pengganti sementara di paint)."""
        return self._mem.get((z, x, y))

    def cancel_pending(self) -> None:
        """Mengosongkan antrean dan baca disk yang ditunda; permintaan yang sedang berjalan dibiarkan selesai."""
        self._queue.clear()
        self._deferred.clear()

    def abort(self) -> None:
        """Mengosongkan antrean dan menghentikan permintaan yang sedang berjalan, tanpa menghitungnya gagal."""
        self._queue.clear()
        running, self._running = self._running, {}
        self._inflight.clear()
        for reply in running:
            if not shiboken6.isValid(reply):  # dihapus bersama manajer atau pengunduh ini
                continue
            reply.abort()  # finished -> _finished, yang mengabaikan balasan di luar _running
            reply.deleteLater()

    def close(self) -> None:
        """Melepas pengunduh: unduhan dihentikan dan berkas MBTiles ditutup (di Windows berkas yang masih terbuka
        tidak bisa diganti atau dihapus). Setelah ini ``request`` tidak memberi apa-apa. Aman dipanggil dua kali."""
        if self._closed:
            return
        self._closed = True
        self.abort()
        self._deferred.clear()
        if shiboken6.isValid(self._defer_timer):
            self._defer_timer.stop()
        self._mem.clear()
        self._absent.clear()
        mb, self._mb = self._mb, None
        if mb is not None:
            mb.close()

    def attribution(self) -> str:
        if self._settings.mode == "mbtiles":
            return self._info.attribution if self._info is not None else ""
        return self._settings.attribution if self._settings.mode == "xyz" else ""

    def zoom_range(self) -> tuple[int, int]:
        if self._info is not None:
            return self._info.minzoom, self._info.maxzoom
        return 0, self._settings.maxzoom

    # ------------------------------------------------------------ dalam
    @staticmethod
    def _decode(data) -> Optional[QImage]:
        if not data:
            return None
        img = QImage()
        return img if img.loadFromData(bytes(data)) else None

    def _load_deferred(self) -> None:
        """Baca ubin yang ditunda paint(), paling lama DEFER_BUDGET_MS per putaran; sisanya pada putaran berikut."""
        if self._closed:
            self._deferred.clear()
            return
        end = time.perf_counter() + DEFER_BUDGET_MS / 1000.0
        with self.batch():
            while self._deferred:
                key, _ = self._deferred.popitem(last=False)
                img = self.request(*key)
                if img is not None:
                    self.ready.emit(*key, img)
                if time.perf_counter() >= end:
                    break
        if self._deferred and not self._closed:
            self._defer_timer.start()

    def _mark_absent(self, key: Key) -> None:
        if len(self._absent) >= MAX_ABSENT:
            self._absent.clear()
        self._absent.add(key)

    def _remember(self, key: Key, img: Optional[QImage]) -> Optional[QImage]:
        if img is not None:
            self._mem[key] = img
            self._mem.move_to_end(key)
            while len(self._mem) > MEMORY_TILES:
                self._mem.popitem(last=False)
        return img

    def _enqueue(self, key: Key) -> None:
        if self._batch is not None:
            self._batch.append(key)
            return
        self._push(key)
        self._pump()

    def _push(self, key: Key) -> None:
        if self._closed:
            return
        self._queue[key] = None
        self._queue.move_to_end(key)
        while len(self._queue) > MAX_QUEUE:
            self._queue.popitem(last=False)  # tertua: sudah lama tidak diminta paint()

    def _pump(self) -> None:
        while self._queue and len(self._running) < MAX_PARALLEL:
            key, _ = self._queue.popitem(last=True)  # terbaru dulu
            self._start(key)

    def _start(self, key: Key) -> None:
        if self._nam is None:
            self._nam = QNetworkAccessManager(self)
            # Sinyal manajer, bukan lambda per balasan: lambda yang memegang balasan membuat PySide
            # crash bila balasan yang sudah deleteLater ikut dihapus bersama manajernya.
            self._nam.finished.connect(self._finished)
        url = tile_url(self._settings.url, *key, key=self._settings.key)
        req = QNetworkRequest(QUrl(url))
        req.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, USER_AGENT)
        req.setTransferTimeout(TRANSFER_TIMEOUT_MS)
        reply = self._nam.get(req)
        self._running[reply] = (key, url)
        self._inflight.add(key)

    def _finished(self, reply: QNetworkReply) -> None:
        entry = self._running.pop(reply, None)
        reply.deleteLater()
        if entry is None:
            return
        key, url = entry
        self._inflight.discard(key)
        code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        # Balasan 200 yang terputus di tengah (batas waktu, koneksi putus) membawa error() selain NoError.
        # Isinya tidak boleh dipakai: pembaca JPEG Qt menerima JPEG terpotong sebagai gambar yang sah.
        net_ok = reply.error() == QNetworkReply.NetworkError.NoError
        data = bytes(reply.readAll().data()) if code == 200 and net_ok else b""
        img = self._decode(data)
        if code == 200 and net_ok and img is not None:
            if self._cache is not None:
                self._cache.put(self._source, *key, data)
            self._fails.pop(key, None)
            self._remember(key, img)
            self._succeeded()
            self.ready.emit(*key, img)
        else:
            if code and code != 200:
                reason = f"HTTP {code}"
            elif not net_ok:
                reason = self._clean(reply.errorString(), url)
            else:
                reason = "bukan gambar"
            self._fails[key] = self._fails.get(key, 0) + 1
            self._failed(reason)
        self._pump()

    def _clean(self, text: str, url: str) -> str:
        """Alasan galat jaringan tanpa URL dan tanpa kunci API."""
        text = text.replace(url, "").replace(QUrl(url).toString(), "")
        key = self._settings.key
        if key:
            text = text.replace(key, "***").replace(tile_url("{key}", 0, 0, 0, key), "***")
        return " ".join(text.split()).strip(" -:") or "galat jaringan"

    def _succeeded(self) -> None:
        self._streak = 0
        self._set_status("")

    def _failed(self, reason: str) -> None:
        self._streak += 1
        if self._streak >= FAILS_FOR_STATUS:
            self._set_status(_STATUS.format(reason))

    def _set_status(self, text: str) -> None:
        if text != self.status:
            self.status = text
            self.status_changed.emit(text)

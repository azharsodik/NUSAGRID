"""Pengunduh ubin latar: memori LRU, cache disk, lalu jaringan (XYZ) atau berkas MBTiles.

Unduhan berjalan lewat QNetworkAccessManager di utas antarmuka tanpa memblokirnya; paling banyak MAX_PARALLEL
permintaan sekaligus, sisanya mengantre. Kunci API tidak pernah masuk cache, status, galat, atau log.
"""
from __future__ import annotations

import weakref
from collections import OrderedDict
from typing import Optional

from PySide6.QtCore import QObject, QUrl, Signal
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

_STATUS = "Ubin tidak dapat dimuat ({}). Peta dasar bawaan tetap tampil."

Key = tuple[int, int, int]

_fetchers: "weakref.WeakSet[TileFetcher]" = weakref.WeakSet()


def abort_all() -> None:
    """Menghentikan semua unduhan yang sedang berjalan (dipakai saat aplikasi ditutup dan di tes)."""
    for f in list(_fetchers):
        f.abort()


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
        _fetchers.add(self)

    # ------------------------------------------------------------ antarmuka
    def request(self, z: int, x: int, y: int) -> Optional[QImage]:
        """Ubin yang sudah ada diberikan langsung; ubin lain diantrekan dan dikirim lewat ``ready`` saat tiba."""
        if self.error is not None or self._settings.mode not in ("xyz", "mbtiles"):
            return None
        key = (z, x, y)
        img = self._mem.get(key)
        if img is not None:
            self._mem.move_to_end(key)
            return img
        if self._mb is not None:
            return self._remember(key, self._decode(self._mb.get(z, x, y)))
        if self._cache is not None:
            img = self._remember(key, self._decode(self._cache.get(self._source, z, x, y)))
            if img is not None:
                return img
        if (self._settings.offline or self._fails.get(key, 0) >= 1 + MAX_RETRIES
                or key in self._queue or any(k == key for k, _ in self._running.values())):
            return None
        self._queue[key] = None
        self._pump()
        return None

    def cancel_pending(self) -> None:
        """Mengosongkan antrean; permintaan yang sedang berjalan dibiarkan selesai."""
        self._queue.clear()

    def abort(self) -> None:
        """Mengosongkan antrean dan menghentikan permintaan yang sedang berjalan, tanpa menghitungnya gagal."""
        self._queue.clear()
        running, self._running = self._running, {}
        for reply in running:
            reply.abort()  # finished -> _finished, yang mengabaikan balasan di luar _running
            reply.deleteLater()

    def attribution(self) -> str:
        if self._mb is not None:
            return self._mb.info().attribution
        return self._settings.attribution if self._settings.mode == "xyz" else ""

    def zoom_range(self) -> tuple[int, int]:
        if self._mb is not None:
            info = self._mb.info()
            return info.minzoom, info.maxzoom
        return 0, self._settings.maxzoom

    # ------------------------------------------------------------ dalam
    @staticmethod
    def _decode(data) -> Optional[QImage]:
        if not data:
            return None
        img = QImage()
        return img if img.loadFromData(bytes(data)) else None

    def _remember(self, key: Key, img: Optional[QImage]) -> Optional[QImage]:
        if img is not None:
            self._mem[key] = img
            self._mem.move_to_end(key)
            while len(self._mem) > MEMORY_TILES:
                self._mem.popitem(last=False)
        return img

    def _pump(self) -> None:
        while self._queue and len(self._running) < MAX_PARALLEL:
            key, _ = self._queue.popitem(last=False)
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

    def _finished(self, reply: QNetworkReply) -> None:
        entry = self._running.pop(reply, None)
        reply.deleteLater()
        if entry is None:
            return
        key, url = entry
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

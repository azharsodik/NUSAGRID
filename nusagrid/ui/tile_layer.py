"""Lapisan ubin pengguna (XYZ atau MBTiles) di atas peta dasar bawaan dan di bawah semua butir jaringan.

paint() hanya menempel ubin yang sudah ada (memori, cache disk, atau MBTiles) dan tidak pernah menunggu jaringan:
ubin lain diminta dari pengunduh dan digambar ulang saat tiba. Baca disk dan dekode sinkron dibatasi
DECODE_BUDGET_MS per paint(); ubin sisanya dibaca pengunduh pada putaran peristiwa berikut (request_later) dan
tiba lewat ``ready`` seperti unduhan. Selama ubin belum ada, induknya (sampai 3 tingkat)
yang sudah di memori diperbesar sebagai pengganti; bila tidak ada, peta dasar di bawahnya yang terlihat.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QGraphicsItem, QStyleOptionGraphicsItem

from ..core.geo import world_px
from ..core.tiles import layer_zoom, tile_rect, visible_tiles
from .tile_fetch import TileFetcher

BASEMAP_Z = -10.0  # peta dasar di bawah semua butir jaringan (geomap mengimpor nilai ini dari sini)
TILE_Z = BASEMAP_Z + 1  # di atas peta dasar, di bawah semua butir jaringan
PARENT_LEVELS = 3  # ubin induk paling jauh yang dipakai sebagai pengganti sementara
DECODE_BUDGET_MS = 15.0  # baca disk/MBTiles dan dekode sinkron per paint(); ubin sisanya dibaca di putaran berikut


def _source(img: QImage, frac: QRectF) -> QRectF:
    """Bagian `frac` (pecahan 0..1 dari sisi ubin) dalam piksel gambar `img`."""
    w, h = img.width(), img.height()
    return QRectF(frac.left() * w, frac.top() * h, frac.width() * w, frac.height() * h)


class TileLayerItem(QGraphicsItem):
    def __init__(self, fetcher: TileFetcher, scene_zoom: float, view_zoom: Callable[[], float], opacity: float):
        super().__init__()
        self._fetcher = fetcher
        self.zoom = scene_zoom
        self._view_zoom = view_zoom
        self.last_zoom: Optional[int] = None  # zoom ubin paint() terakhir; dibawa ke butir baru saat bangun ulang
        self.setOpacity(opacity / 100)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)

    def boundingRect(self):  # noqa: N802
        w = world_px(self.zoom)
        return QRectF(0, 0, w, w)

    def tile_ready(self, z: int, x: int, y: int) -> None:
        """Ubin (z, x, y) tiba dari pengunduh: gambar ulang kotaknya bila zoom ubinnya sedang dipakai."""
        if z == self.last_zoom:
            left, top, side = tile_rect(z, x, y, self.zoom)
            self.update(QRectF(left, top, side, side))

    def paint(self, p, option: QStyleOptionGraphicsItem, _w=None):
        rect = option.exposedRect.intersected(self.boundingRect())
        # QGraphicsView.render memberi seluruh butir sebagai exposedRect: batasi ke bagian yang jatuh di perangkat
        inv, ok = p.worldTransform().inverted()
        dev = p.device()
        if ok and dev is not None:
            rect = rect.intersected(inv.mapRect(QRectF(0, 0, dev.width(), dev.height())))
        if rect.isEmpty():
            return
        f = self._fetcher
        lo, hi = f.zoom_range()
        vz = self._view_zoom()
        z = layer_zoom(vz, lo, hi)
        if z is None:  # jauh di bawah minzoom: tanpa ubin dan tanpa permintaan, peta dasar yang terlihat
            if self.last_zoom is not None:
                f.cancel_pending()
                self.last_zoom = None
            return
        if z != self.last_zoom:
            if self.last_zoom is not None:
                f.cancel_pending()  # ubin zoom lama yang belum diunduh tidak dibutuhkan lagi
            self.last_zoom = z
        overzoom = round(vz) > z  # di atas maxzoom: ubin maxzoom diperbesar, hanya bagian yang terlihat
        with f.batch():  # unduhan diantrekan dengan ubin tengah lebih dulu
            self._paint_tiles(p, f, rect, z, overzoom)

    def _paint_tiles(self, p, f: TileFetcher, rect: QRectF, z: int, overzoom: bool) -> None:
        budget, spent = DECODE_BUDGET_MS / 1000.0, 0.0
        for _z, x, y in visible_tiles(rect.left(), rect.top(), rect.right(), rect.bottom(), self.zoom, z):
            left, top, side = tile_rect(z, x, y, self.zoom)
            box = QRectF(left, top, side, side)
            if spent < budget:  # dari tengah keluar: ubin tengah dibaca lebih dulu
                t = time.perf_counter()
                img = f.request(z, x, y)
                spent += time.perf_counter() - t
            else:
                img = f.request_later(z, x, y)
            if img is not None:
                if overzoom:
                    part = box.intersected(rect)
                    frac = QRectF((part.left() - left) / side, (part.top() - top) / side,
                                  part.width() / side, part.height() / side)
                    p.drawImage(part, img, _source(img, frac))
                else:
                    p.drawImage(box, img)
                continue
            for d in range(1, PARENT_LEVELS + 1):
                if z - d < 0:
                    break
                parent = f.cached(z - d, x >> d, y >> d)
                if parent is not None:
                    n = 2 ** d
                    frac = QRectF((x % n) / n, (y % n) / n, 1 / n, 1 / n)
                    p.drawImage(box, parent, _source(parent, frac))
                    break

"""Tampilan Geografik: jaringan di atas peta Web Mercator yang dapat digeser dan diperbesar di mana saja di dunia.

Adegan Qt memakai piksel dunia Web Mercator (core.geo) pada zoom adegan: dunia selebar 256 x 2^zoom piksel. Karena
adegan dibangun ulang pada setiap zoom, titik GI, label, dan chip berukuran tetap di layar, dan penempat label yang
sama dengan diagram tetap berlaku. Menggeser hanya menggulir tampilan. Roda tetikus menskalakan transform seketika ke
arah kursor, lalu adegan dibangun ulang sekali pada zoom baru setelah roda diam 150 ms.

Lapisan dari bawah: air dan garis lintang-bujur (latar), peta dasar Natural Earth bawaan (BasemapItem: ubin berisi
daratan, danau, sungai, dan batas; garis lintang-bujur lagi di atasnya; kota), jaringan, lalu lapisan depan yang tetap
di layar: label lintang-bujur, pratinjau seretan (MapEditor), penunjuk utara, skala, dan atribusi. Peta dasar dimuat
dan diterjemahkan di utas latar, dan ubinnya digambar di utas latar (BasemapPaths); peta langsung tampil tanpanya,
BasemapItem ditambahkan begitu lapisan untuk zoom adegan siap, dan ubin muncul begitu jadi. Utas Qt tidak pernah menunggu peta dasar.

Label menurut zoom: saluran yang di layar lebih pendek dari 60 px tanpa label, dan GI yang berdesakan di layar hanya
satu per gugus yang berlabel (declutter_sites, alarm didahulukan). Titik dan warna status selalu tampil. Saluran
digambar sebagai satu butir (LineBatch) dan titik GI lewat pixmap cache, supaya ribuan GI pada zoom rendah tetap
digeser di bawah 50 ms per bingkai.
"""
from __future__ import annotations

import math
from typing import NamedTuple, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QGraphicsItem, QStyleOptionGraphicsItem, QWidget

from ..core import basemap
from ..core.tile_store import TileCache
from ..core.constants import GEN_ORDER, GEN_TYPES
from ..core.document import Document
from ..core.geo import MAX_LAT, metres_per_px, project, unproject, world_px
from ..core.model import in_service
from ..core.route import line_points, site_coords
from ..core.validate import branch_opened, open_branch_ends
from ..engine.overlay import worst as worst_status
from ..fmt import code, fm, kv_text
from . import polyline
from .basemap_item import BasemapItem, BasemapPaths, basemap_loader, path_zoom
from .canvas import (FAULT_MARKER_Z, MARK, CanvasView, ChipItem, FaultMarkerItem, Occupancy, PickItem, PolyItem,
                     RectItem, SegmentItem, TextItem, dash_for, kv_color, make_pen, result_line_color,
                     status_tone)
from .map_edit import DRAG_START_PX, BendHandle, MapEditor
from .resources import mono, sans
from .state import MAP_ZOOM_MAX, MAP_ZOOM_MIN, UiState
from .theme import theme
from .tile_fetch import TileFetcher
from .tile_layer import BASEMAP_Z, TILE_Z, TileLayerItem
from .tile_settings import TileSettings, cache_path, load_tile_settings

SITE_LABEL = (12, -26)  # posisi label GI relatif terhadap titik
WHEEL_STEP = 0.5  # tingkat zoom per takik roda (120 satuan sudut)
WHEEL_SETTLE_MS = 150  # roda diam selama ini: adegan dibangun ulang pada zoom baru
GRID_MIN_PX = 80  # jarak terdekat antargaris lintang-bujur di layar
PAN_SETTLE_MS = 200  # geseran selesai (tombol dilepas, atau gulir diam selama ini): label ditempatkan ulang
ANCHOR_MARGIN = 4  # label hasil hanya untuk titik dan saluran yang terlihat, ditambah tepi sempit ini (px)
HANDLE_Z = 3.5  # pegangan titik belok saluran terpilih: di atas label (3), titik baru di bawah label tetap terlihat
SCALE_MAX_PX = 120  # panjang maksimum batang skala di layar
OVERLAY_PAD = 12  # jarak lapisan depan dari tepi viewport
PARALLEL_PX = 5.0  # jarak antarsirkuit sejajar di layar
LINE_LABEL_MIN_PX = 60.0  # saluran yang lebih pendek dari ini di layar tanpa label (label kode dan label hasil)
SITE_LABEL_GAP_PX = 24.0  # GI sedekat ini di layar dengan GI yang sudah berlabel tanpa label
BASEMAP_FAILED = "Peta dasar tidak dapat dimuat. Jaringan tetap tampil tanpa peta dasar."
TILES_FAILED = "Lapisan ubin tidak dapat dipasang. Peta dasar bawaan tetap tampil."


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


_ORDER = {"alarm": 2, "caution": 1}


def _site_sev(sev, statuses: list):
    """Status titik GI: temuan validasi terparah lokasi digabung dengan status hasil busnya, yang terparah menang."""
    merged = worst_status(sev or "ok", *[x or "ok" for x in statuses])
    return merged if merged in _ORDER else sev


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


class DrawnLine(NamedTuple):
    """Garis saluran yang tergambar di peta, dalam titik adegan."""

    path: tuple  # GI a, titik belok, GI b (digeser bila sirkuit sejajar)
    label_t: float  # pecahan panjang `path` yang diutamakan untuk label kode
    group: tuple  # kunci kelompok sirkuit sejajar (GI, GI, titik belok)
    circuits: int  # jumlah sirkuit dalam kelompok
    pick: tuple  # garis tengah area klik
    pick_px: float  # lebar area klik


def line_paths(lines, bus_map: dict, coords: dict, where: dict, zoom: float) -> dict:
    """Garis tergambar tiap saluran: {id: DrawnLine}.

    Saluran di antara pasangan GI yang sama dengan titik belok yang sama (rute b-a = rute a-b dibalik) adalah sirkuit
    sejajar: digeser sejajar berjarak PARALLEL_PX di layar, berpusat pada rute bersama, berurutan menurut id supaya
    tidak bertukar tempat antarbangun ulang. Label kode saluran tunggal diutamakan di tengah garisnya; label sirkuit
    sejajar berselang di sepanjang rute (pecahan (k + 1) / (n + 1)). Area klik tiap sirkuit selebar jaraknya, dan
    sirkuit terluar mendapat setengah area klik saluran tunggal di sisi luarnya, jadi seluruh pita mudah dikena.
    Saluran tanpa titik (ujung tanpa koordinat, atau kedua ujung di GI yang sama) tidak ada di hasil. `where` =
    posisi adegan `coords`."""
    groups: dict = {}
    for l in lines:
        if line_points(l, bus_map, coords) is None:
            continue
        sa, sb, bends = bus_map[l.a].site, bus_map[l.b].site, tuple(l.route or ())
        flip = sa > sb
        key = (sb, sa, bends[::-1]) if flip else (sa, sb, bends)
        groups.setdefault(key, []).append((l.id, flip))
    out: dict = {}
    for (sa, sb, bends), members in groups.items():
        shared = [where[sa], *(project(la, lo, zoom) for la, lo in bends), where[sb]]
        members.sort()
        n = len(members)
        key = (sa, sb, bends)
        for k, (ident, flip) in enumerate(members):
            d = (k - (n - 1) / 2) * PARALLEL_PX
            pts = polyline.offset(shared, d) if n > 1 else shared
            pick, pick_px = pts, (PARALLEL_PX if n > 1 else PolyItem.PICK_PX)
            if n > 1 and k in (0, n - 1):  # sisi dalam setengah jarak, sisi luar setengah area klik saluran tunggal
                inner, outer = PARALLEL_PX / 2, PolyItem.PICK_PX / 2
                pick = polyline.offset(shared, d + math.copysign((outer - inner) / 2, d))
                pick_px = inner + outer
            label_t = (k + 1) / (n + 1)
            out[ident] = DrawnLine(tuple(pts[::-1] if flip else pts), 1.0 - label_t if flip else label_t, key, n,
                                   tuple(pick), pick_px)
    return out


def label_ts(first: float) -> list:
    """Calon pecahan panjang label kode sirkuit sejajar: `first`, lalu 0,1 sampai 0,9 urut menurut jaraknya."""
    grid = [round(0.1 + 0.05 * i, 2) for i in range(17)]
    return [first] + sorted((t for t in grid if t != first), key=lambda t: (abs(t - first), t))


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


class LineBatch(QGraphicsItem):
    """Semua saluran peta digambar sebagai satu butir, satu path per gaya (warna, tebal, putus-putus).

    Butir saluran (PolyItem) tetap ada untuk klik, tooltip, dan penempat label, tetapi tidak menggambar sendiri
    (ItemHasNoContents). Pada zoom rendah ribuan saluran tampil sekaligus; menggambarnya satu per satu dari Python
    memakan sebagian besar bingkai geser (sekitar 20 ms untuk 2.000 saluran, terukur).

    Hanya bagian saluran di dalam wilayah sekitar layar (layar ditambah satu layar ke tiap sisi) yang digambar; saluran
    di luarnya dilewati. Path terpotong disimpan dan dipakai ulang selama layar masih di dalam wilayah itu.

    Saluran bersiku digambar sebagai ruas lepas yang diperpanjang di titik beloknya (polyline.strokes): satu subpath
    bersiku saja membuat Qt menggambar seluruh path lewat jalur lambat. Pola putus-putus dibuat sendiri sebagai ruas
    lepas, dihitung dari panjang kumulatif sejak awal saluran: pola menyambung di titik belok, tidak bergeser saat
    wilayah dipotong ulang, dan tetap putus-putus pada zoom besar (Qt menggambar subpath putus-putus yang panjangnya
    ratusan ribu px sebagai garis penuh)."""

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)
        self._lines: dict[tuple, list] = {}  # gaya -> [(titik, kotak)]
        self._items: list = []  # butir saluran yang diambil alih, untuk restyle
        self._rect = QRectF()
        self._cut: Optional[tuple] = None  # (wilayah, {(warna, tebal): path}, jumlah saluran) dari potongan terakhir

    def take(self, item: PolyItem) -> None:
        """Ambil alih gambar saluran `item`; semua saluran diambil sebelum LineBatch ditambahkan ke adegan."""
        item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemHasNoContents, True)
        key = (item.color, item.width, item.dashed)
        self._lines.setdefault(key, []).append((item.pts, item.boundingRect()))  # kotak berluas, juga untuk garis lurus
        self._items.append(item)
        self._rect = self._rect.united(item.boundingRect())
        self._cut = None

    def restyle(self) -> None:
        """Kelompokkan ulang saluran menurut gaya butirnya setelah warnanya diganti (retag hasil), lalu gambar ulang."""
        lines: dict = {}
        for item in self._items:
            lines.setdefault((item.color, item.width, item.dashed), []).append((item.pts, item.boundingRect()))
        self._lines = lines
        self._cut = None
        self.update()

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
        for (color, width, dashed), lines in self._lines.items():
            on, off = dash_for(width)
            dash = (on * width, (on + off) * width) if dashed else None
            path = groups.setdefault((color, width), QPainterPath())  # garis putus-putus sudah dipecah: pena penuh
            for pts, box in lines:
                if not box.intersects(area):
                    continue
                if area.contains(box):
                    spans = [(0.0, pts)]
                else:
                    spans = polyline.clip_spans(pts, area)
                for s, piece in spans:
                    if dash is None and len(piece) == 2:
                        path.moveTo(*piece[0])
                        path.lineTo(*piece[1])
                        continue
                    for a, b in polyline.strokes(piece, width / 2, dash, s):
                        path.moveTo(*a)
                        path.lineTo(*b)
                n += bool(spans)
        return area, {k: v for k, v in groups.items() if not v.isEmpty()}, n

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
        for (color, width), path in self._cut[1].items():
            p.setPen(make_pen(color, width))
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

    def set_sev(self, severity) -> None:
        """Ganti status titik di tempat (retag hasil)."""
        if severity != self.sev:
            self.sev = severity
            self.update()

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
        self._rt: Optional[dict] = None  # catatan label hasil bangun ulang terakhir, untuk retag; None = tanpa hasil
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
        self._paths: dict = {}  # id saluran -> DrawnLine pada bangun ulang terakhir
        self.editor = MapEditor(self)
        # Lapisan ubin pengguna: pengaturan dari QSettings pengguna, tidak pernah dari model.
        self.tile_fetcher: Optional[TileFetcher] = None
        self._tile_cache: Optional[TileCache] = None
        self._tiles: Optional[TileLayerItem] = None
        self._tile_settings = TileSettings()
        self._tile_error = ""  # galat tak terduga saat memasang lapisan (lihat _install_tiles)
        from .file_actions import user_settings  # file_actions memuat modul antarmuka lain

        self._install_tiles(lambda: load_tile_settings(user_settings()))

    def shutdown(self) -> None:
        """Jendela ditutup: hentikan pekerja ubin peta dasar (menunggu sebentar) sebelum tampilan dihapus."""
        self._wheel_timer.stop()
        self._pan_timer.stop()
        self._basemap_paths.stop()
        self._release_tiles()

    # ------------------------------------------------------------ lapisan ubin
    def tile_settings(self) -> TileSettings:
        return self._tile_settings

    def tile_cache(self) -> Optional[TileCache]:
        """Cache disk milik pengunduh yang aktif (lapisan XYZ), atau None."""
        return self._tile_cache

    def set_tile_settings(self, t: TileSettings) -> None:
        """Ganti lapisan ubin: pengunduh dan cache dibuat ulang, lalu adegan dibangun ulang. Mode "none" berarti
        tanpa butir lapisan dan tanpa pengunduh. Model dan riwayatnya tidak disentuh."""
        self._install_tiles(lambda: t)
        self.request_rebuild()
        self.viewport().update()

    def _install_tiles(self, settings) -> None:
        """Pasang lapisan dari ``settings()``. Galat apa pun (pengaturan tersimpan yang aneh, berkas cacat) tidak
        boleh menggagalkan jendela, juga tidak pada setiap peluncuran berikutnya: lapisan dilepas, mode kembali
        tanpa lapisan, dan pesan status tampil. Teks galat tidak ditampilkan karena bisa memuat kunci API."""
        try:
            self._tile_error = ""
            self._apply_tile_settings(settings())
        except Exception:
            try:
                self._apply_tile_settings(TileSettings())
            except Exception:  # pelepasan pun gagal: buang rujukannya saja
                self._tiles = self.tile_fetcher = self._tile_cache = None
                self._tile_settings = TileSettings()
            self._tile_error = TILES_FAILED

    def _apply_tile_settings(self, t: TileSettings) -> None:
        if self._tiles is not None:  # butir lama memegang pengunduh lama; lapisan baru muncul saat bangun ulang
            self.scene().removeItem(self._tiles)
            self._tiles = None
        self._release_tiles()
        self._tile_settings = t
        if t.mode not in ("xyz", "mbtiles"):
            return
        if t.mode == "xyz":  # MBTiles sudah lokal: tanpa cache disk
            self._tile_cache = TileCache(cache_path(), int(t.cache_mb) * 1024 * 1024)
        f = TileFetcher(t, self._tile_cache, self)
        f.ready.connect(self._on_tile_ready)
        f.status_changed.connect(self._on_tile_status)
        self.tile_fetcher = f

    def _release_tiles(self) -> None:
        """Lepas pengunduh dan cache lama: unduhan dihentikan, berkas MBTiles dan cache ditutup."""
        f, self.tile_fetcher = self.tile_fetcher, None
        if f is not None:
            try:
                f.ready.disconnect(self._on_tile_ready)
                f.status_changed.disconnect(self._on_tile_status)
            except (RuntimeError, TypeError):
                pass
            f.close()
            f.deleteLater()
        cache, self._tile_cache = self._tile_cache, None
        if cache is not None:
            cache.close()

    def _on_tile_ready(self, z: int, x: int, y: int, _img=None) -> None:
        if self._tiles is not None:
            self._tiles.tile_ready(z, x, y)

    def _on_tile_status(self, _text: str = "") -> None:
        self.viewport().update()

    def _add_tiles(self, last_zoom: Optional[int] = None) -> None:
        f = self.tile_fetcher
        if f is None or f.error is not None:
            return
        item = TileLayerItem(f, self._zoom_scene, self._effective_zoom, self._tile_settings.opacity)
        item.last_zoom = last_zoom  # zoom ubin berganti antarbangun ulang: antrean zoom lama dibatalkan di paint
        self._tiles = self.add(item, TILE_Z)

    def visible_labels(self) -> set[tuple[str, str]]:
        """(jenis, id) label yang tergambar pada bangun ulang terakhir: ("line", id saluran) untuk label kode atau
        hasil saluran, ("bus", bus teratas GI) untuk label GI dan label hasilnya. Label kode (nama GI dan kode
        saluran) dibuat untuk seluruh model, juga yang di luar layar; label hasil hanya untuk GI dan saluran yang
        terlihat. Saluran pendek dan GI yang berdesakan di layar tanpa label (lihat declutter_sites)."""
        return set(self._labels)

    def line_path(self, line_id: str) -> tuple:
        """Titik adegan garis saluran `line_id` yang tergambar (GI a, titik belok, GI b, digeser bila sirkuit
        sejajar); () bila saluran tidak tergambar."""
        got = self._paths.get(line_id)
        return got.path if got is not None else ()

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
        if self.editor.press(e):
            e.accept()
            return
        if (e.button() == Qt.MouseButton.LeftButton and self.state.tool == "select"
                and not self._has_pick(e.position().toPoint())):
            self._drag = e.position()
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        # klik lalu langsung seret: tekanan kedua tiba sebagai klik ganda; pada garis saluran: tambah titik belok
        if self.editor.press(e) or self.editor.double_click(e):
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def contextMenuEvent(self, e):  # noqa: N802
        handle = self.bend_handle_at(QPointF(e.pos()))
        if handle is None or self.editor.active:
            super().contextMenuEvent(e)
            return
        e.accept()
        menu = self.editor.bend_menu(handle.line_id, handle.index)
        menu.exec(e.globalPos())
        menu.deleteLater()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self.editor.move(e):
            e.accept()
            return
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
        if self.editor.release(e):
            e.accept()
            return
        panned = (e.button() == Qt.MouseButton.MiddleButton and self._pan is not None) or (
            e.button() == Qt.MouseButton.LeftButton and self._drag_last is not None)
        if e.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            if self._drag_last is not None:
                self.unsetCursor()
            self._drag = self._drag_last = None
        super().mouseReleaseEvent(e)
        if panned:
            self._pan_timer.start()

    def focusOutEvent(self, e):  # noqa: N802
        self.editor.cancel()  # jendela lain atau dialog: pelepasan tombol mungkin tidak pernah sampai ke sini
        super().focusOutEvent(e)

    def hideEvent(self, e):  # noqa: N802
        self.editor.cancel()
        super().hideEvent(e)

    def pick_item_at(self, pos: QPointF) -> Optional[PickItem]:
        """Butir teratas yang dapat dipilih di titik viewport `pos`; None bila tidak ada."""
        return next((it for it in self.items(pos.toPoint()) if isinstance(it, PickItem)), None)

    def bend_handle_at(self, pos: QPointF) -> Optional[BendHandle]:
        """Pegangan titik belok teratas di titik viewport `pos`, juga bila butir lain menutupinya; None bila tidak ada."""
        return next((it for it in self.items(pos.toPoint()) if isinstance(it, BendHandle)), None)

    def site_node_at(self, pos: QPointF) -> Optional[str]:
        """Id bus titik GI di titik viewport `pos`; None bila butir teratas yang dapat dipilih di sana bukan titik GI."""
        top = self.pick_item_at(pos)
        return top.ident if isinstance(top, SiteNode) else None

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
            f = self.tile_fetcher
            layer = f.attribution().strip() if f is not None and f.error is None else ""
            return f"{layer} · {basemap.ATTRIBUTION}" if layer else basemap.ATTRIBUTION
        if name == "scale":
            return self._scale()[1]
        if name == "status":
            if basemap_loader().error is not None:
                return BASEMAP_FAILED
            f = self.tile_fetcher
            return (f.error or f.status) if f is not None else self._tile_error
        return "U" if name == "north" else ""

    def attribution_shown(self, width: float) -> str:
        """Atribusi yang digambar dalam lebar ``width``. Bila tidak muat, ujung kanan yang dipotong: atribusi
        penyedia (wajib menurut syarat penyedia) di depan tetap terbaca, Natural Earth (domain publik) yang hilang."""
        return QFontMetricsF(sans(10)).elidedText(self.overlay_text("attribution"), Qt.TextElideMode.ElideRight,
                                                  max(0.0, width))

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
        aw = min(fa.horizontalAdvance(self.overlay_text("attribution")) + 12, float(vw))
        ah = fa.height() + 6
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
        p.save()
        to_viewport(self, p)
        self.editor.paint(p)
        p.restore()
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
        p.drawText(a, int(Qt.AlignmentFlag.AlignCenter.value), self.attribution_shown(a.width() - 12))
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
        last_tile_zoom = self._tiles.last_zoom if self._tiles is not None else None
        self._tiles = None
        self._rt = None  # catatan lama menunjuk butir yang dihapus; tetap kosong bila bangun ulang gagal di tengah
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
        self._add_tiles(last_tile_zoom)
        net, year, sev = doc.net, doc.year, st.sev
        pal = theme.p
        show_pl = st.ly_plan
        sel = doc.selection
        pick = lambda k, i: st.select_el(k, i)  # noqa: E731
        pick_site = lambda _k, i: st.pick_site(i)  # noqa: E731

        def is_sel(k, i):
            return bool(sel) and sel[0] == k and sel[1] == i

        ov = st.canvas_view() if st.ly_result else None  # hasil sah studi terpilih; None = tanpa label hasil
        # catatan untuk retag: butir yang labelnya bergantung pada hasil, dan elemen terlihat tanpa nilai saat bangun ulang
        rt = self._rt = None if ov is None else dict(
            src=(type(ov), getattr(ov, "result", None)), lines=[], line_chips=[], sites={}, site_chips=[], missing=[],
            miss_lines=[], miss_sites=[], batch=None)
        pend_lines: list = []  # label hasil saluran dan lokasi; ditempatkan setelah semua butir dasar tergambar
        pend_sites: list = []
        labels = self._labels = set()  # (jenis, id) label yang tergambar; lihat visible_labels

        bm = net.bus_map()
        sites: dict = {}
        for b in net.buses:
            sites.setdefault(b.site, []).append(b)
        coords = site_coords(net)
        where = {sk: project(la, lo, z) for sk, (la, lo) in coords.items()}  # GI -> posisi adegan
        site_pos = where.get

        opened = open_branch_ends(net, year)  # saluran yang dikeluarkan saklar bus-cabang terbuka: putus-putus
        line_batch = LineBatch()  # menggambar semua saluran; butir saluran hanya untuk klik dan label
        shown = [l for l in net.lines if show_pl or l.cod <= year]
        group_chips: dict = {}  # kelompok sirkuit sejajar -> kotak label kode yang sudah ditempatkan
        self._paths = paths = line_paths(shown, bm, coords, where, z)
        for l in shown:
            if l.id not in paths:
                continue
            drawn = paths[l.id]
            path = drawn.path
            pl = l.cod > year
            on = is_sel("line", l.id)
            s = sev.get(f"line:{l.id}")
            tag = ov.branch("line", l.id) if ov is not None and not pl else None
            lc = kv_color(l.kv)
            if tag is not None:
                lc = pal["alarm-fill"] if tag.status == "alarm" else (pal["caution-fill"] if tag.status == "caution" else lc)
            if on:
                self.add(SegmentItem(path, 9, pal["selection"], halo=True), 0.5)
            dashed = pl or branch_opened(l, opened)
            line = self.add(PolyItem(path, 3.5 if l.kv >= 275 else 2.5, lc, dashed, False, "line", l.id, pick,
                                     pick_px=drawn.pick_px, pick_pts=drawn.pick), 1)
            line_batch.take(line)
            if rt is not None and not pl:
                rt["lines"].append((line, kv_color(l.kv), l.id))
            if on:  # pegangan titik belok pada rute yang disunting, juga untuk sirkuit sejajar yang digeser
                for i, (la, lo) in enumerate(l.route or ()):
                    self.add(BendHandle(*project(la, lo, z), l.id, i, pick), HANDLE_Z)
            if polyline.length(path) < LINE_LABEL_MIN_PX:
                continue  # terlalu pendek di layar: garis dan warnanya saja
            if tag is not None:
                pend_lines.append((l, tag, s, on, path))
                continue
            if rt is not None and not pl:
                rt["miss_lines"].append((l.id, path))
            tone = "al" if s == "alarm" else ("ca" if s == "caution" else "")
            chip = ChipItem(*polyline.point_at(path, drawn.label_t)[0], MARK.get(s, "") + l.id, tone, pl, on, "center",
                            "line", l.id, pick)
            if drawn.circuits > 1:
                # Label sirkuit sejajar tidak boleh saling menimpa: dicari di sepanjang garis sirkuitnya sendiri, dan
                # tidak ditampilkan bila rute terlalu pendek untuk semuanya.
                taken = group_chips.setdefault(drawn.group, [])
                spot = None
                for t in label_ts(drawn.label_t):
                    x, y = polyline.point_at(path, t)[0]
                    box = QRectF(x - chip.w / 2, y - chip.h / 2, chip.w, chip.h)
                    if not any(box.intersects(o) for o in taken):
                        spot = box
                        break
                if spot is None:
                    continue
                taken.append(spot)
                chip.setPos(spot.topLeft())
            self.add(chip, 3)
            labels.add(("line", l.id))
        self.add(line_batch, 1)
        if rt is not None:
            rt["batch"] = line_batch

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
            w0 = worst
            if ov is not None and not pl:
                stag = ov.site([b.id for b in bl])
                # status hasil ikut menentukan bentuk titik dan tanda pada label, yang terparah menang
                worst = _site_sev(w0, [ov.bus_status(b.id) for b in bl])
            node = self.add(SiteNode(pt[0], pt[1], worst, pl, on, top.id, pick_site), 2)
            ga = SITE_LABEL
            name = code(sk) + " · " + "/".join(kv_text(b.kv) for b in bl)
            chip = ChipItem(pt[0] + ga[0], pt[1] + ga[1], MARK.get(worst, "") + name, "", pl, on, "tl", "bus", top.id, pick_site)
            if rt is not None and not pl:
                rt["sites"][top.id] = [node, w0, [b.id for b in bl], None, name]
            cands.append(((-order.get(worst, 0), -top.kv, len(cands)), pt, chip, stag, on, top, bl))

        gens_at: dict = {}  # bus -> pembangkit yang beroperasi
        for g in net.gens:
            if in_service(g, year):
                gens_at.setdefault(g.bus, []).append(g)
        for _key, pt, lab, stag, on, top, bl in declutter_sites(cands):
            ga = SITE_LABEL
            self.add(lab, 3)
            labels.add(("bus", top.id))
            if rt is not None and top.id in rt["sites"]:
                rt["sites"][top.id][3] = lab
                if stag is None:
                    rt["miss_sites"].append((pt, [b.id for b in bl]))
            if stag is not None:
                pend_sites.append((pt, ga, lab.w, stag, on, top.id, [b.id for b in bl]))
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

        marker = getattr(ov, "fault_marker", None)
        if marker is not None:  # sebelum label hasil, supaya label menghindarinya
            self._draw_fault_marker(marker, bm, site_pos, sites, year, show_pl)

        if ov is not None:
            self._draw_results(pend_lines, pend_sites, pick, pick_site)

    def _draw_fault_marker(self, marker, bm, site_pos, sites, year, show_pl) -> None:
        """Petir pada titik GI bus, atau pada p % panjang rute saluran yang tergambar (dari ujung a). Saluran di dalam
        satu GI tidak tergambar: penandanya di titik GI itu. Tanpa penanda bila elemennya tidak tampil, juga bila saluran
        tidak tergambar karena salah satu ujungnya tanpa koordinat."""
        kind, ident, pos = marker
        drawn = self._paths.get(ident) if kind == "line" else None
        if drawn is not None:
            pt = polyline.point_at(drawn.path, pos / 100.0)[0]
        else:
            e = self.doc.net.get(kind, ident)
            b = None if e is None else bm.get(e.id if kind == "bus" else e.a)
            if b is None or (not show_pl and (e.cod > year or all(x.cod > year for x in sites[b.site]))):
                return
            if kind == "line" and (e.b not in bm or bm[e.b].site != b.site):
                return  # titik di tengah saluran antar-GI tidak boleh tampak sebagai gangguan di bus ujung a
            pt = site_pos(b.site)
            if pt is None:
                return
        self.add(FaultMarkerItem(*pt), FAULT_MARKER_Z)

    def _draw_results(self, pend_lines, pend_sites, pick, pick_site) -> None:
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
        rt = self._rt
        # elemen terlihat yang tanpa nilai saat bangun ulang: retag ke jam yang memberinya nilai perlu bangun ulang
        rt["missing"] += [("site", ids) for pt, ids in rt.pop("miss_sites") if anchor_area.contains(QPointF(*pt))]
        rt["missing"] += [("line", ident) for ident, path in rt.pop("miss_lines") if polyline.clip(path, anchor_area)]
        for pt, ga, lw, tag, on, top_id, ids in pend_sites:
            if not anchor_area.contains(QPointF(*pt)):
                continue
            chip = ChipItem(0, 0, MARK.get(tag.status, "") + tag.text, status_tone(tag.status), False, on, "tl", "bus", top_id, pick_site, result=True)
            rt["site_chips"].append((chip, ids))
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

        ts = (0.5, 0.38, 0.62, 0.26, 0.74, 0.44, 0.56, 0.32, 0.68, 0.2, 0.8, 0.14, 0.86)
        for l, tag, s, on, path in pend_lines:
            pieces = polyline.clip(path, anchor_area)  # label di bagian saluran terlihat yang terpanjang
            if not pieces:
                continue
            piece = max(pieces, key=polyline.length)
            status = worst_status(tag.status, s if s in ("alarm", "caution") else "ok")
            mark, tone = MARK.get(status, ""), status_tone(status)
            along = [polyline.point_at(piece, t) for t in ts]  # (titik, normal garis di titik itu)

            def cands_for(w: float):
                def at(i: int, k: float):
                    (px, py), (nx, ny) = along[i]
                    off = abs(nx) * w / 2 + abs(ny) * h / 2 + 5  # jarak pusat label dari garis supaya tidak menutupnya
                    cx, cy = px + nx * off * k, py + ny * off * k
                    return (cx - w / 2, cy - h / 2, abs(k) >= 1.0)  # garis dihindari hanya bila label sudah di sampingnya

                out = [at(i, 0.0) for i in range(len(ts))]  # tepat pada garis
                for ks in ((1.0, -1.0), (0.45, -0.45, 0.8, -0.8), (1.7, -1.7)):  # di samping, menyentuh sedikit, lebih jauh
                    out += [at(i, k) for i in range(len(ts)) for k in ks]
                return out

            # Label penuh "L-04 · 40 %"; pada garis yang terlalu pendek untuk label penuh, hanya pembebanannya
            chip = ChipItem(0, 0, mark + f"{l.id} · {tag.short}", tone, False, on, "tl", "line", l.id, pick, result=True)
            x0, y0, pen = occ.search(cands_for(chip.w), chip.w, h, bounds)
            full = True
            if pen > 0.0:
                small = ChipItem(0, 0, mark + tag.short, tone, False, on, "tl", "line", l.id, pick, result=True)
                x1, y1, pen1 = occ.search(cands_for(small.w), small.w, h, bounds)
                if pen1 < pen:
                    chip, x0, y0, full = small, x1, y1, False
            rt["line_chips"].append((chip, l.id, s, full))
            occ.claim(QRectF(x0, y0, chip.w, h))
            chip.setPos(x0, y0)
            chip.setToolTip(tag.tip)
            self.add(chip, 3)
            self._labels.add(("line", l.id))

    # ---------------------------------------------------------------- retag hasil di tempat
    def retag(self, ov) -> bool:
        """Perbarui label hasil yang tercatat saat bangun ulang terakhir dengan overlay `ov` (jam lain dari hasil yang
        sama) tanpa membangun adegan: teks, nada, tooltip, warna saluran, bentuk titik GI, dan tanda pada label GI.
        Posisi label tetap (label GI tetap pada calon terpilih bangun ulang terakhir); label tanpa nilai disembunyikan.
        False bila adegan belum punya label hasil untuk hasil ini, atau elemen terlihat yang tanpa nilai saat bangun
        ulang kini bernilai: pemanggil lalu membangun ulang."""
        rt = self._rt
        if ov is None or rt is None or self._dirty:
            return False
        cls, res = rt["src"]  # dibandingkan dengan identitas: hasil berisi larik numpy
        if res is None or cls is not type(ov) or res is not getattr(ov, "result", None):
            return False
        lazy = getattr(ov, "LAZY_TIP", False)  # tooltip dibentuk saat diminta (ChipItem.toolTip)
        for kind, ident in rt["missing"]:
            found = (ov.site(ident, False) if kind == "site" else ov.branch(kind, ident, False)) if lazy else \
                (ov.site(ident) if kind == "site" else ov.branch(kind, ident))
            if found is not None:
                return False
        with self._basemap_paths.hold():
            changed = False
            for line, base, ident in rt["lines"]:
                changed |= line.set_color(result_line_color(ov.branch_status("line", ident), base))
            if changed and rt["batch"] is not None:
                rt["batch"].restyle()
            for node, w0, ids, lab, name in rt["sites"].values():
                w = _site_sev(w0, [ov.bus_status(b) for b in ids])
                node.set_sev(w)
                if lab is not None:
                    lab.retext(MARK.get(w, "") + name, "")
            for chip, ids in rt["site_chips"]:
                tag = ov.site(ids, False) if lazy else ov.site(ids)
                if tag is not None:
                    chip.retext(MARK.get(tag.status, "") + tag.text, status_tone(tag.status))
                    if lazy:
                        chip.set_tip_later(lambda i=ids: ov.site(i).tip)
                    else:
                        chip.setToolTip(tag.tip)
                chip.show_if(tag is not None)
            for chip, ident, s, full in rt["line_chips"]:
                tag = ov.branch("line", ident, False) if lazy else ov.branch("line", ident)
                if tag is not None:
                    status = worst_status(tag.status, s if s in ("alarm", "caution") else "ok")
                    chip.retext(MARK.get(status, "") + (f"{ident} · {tag.short}" if full else tag.short), status_tone(status))
                    if lazy:
                        chip.set_tip_later(lambda i=ident: ov.branch("line", i).tip)
                    else:
                        chip.setToolTip(tag.tip)
                chip.show_if(tag is not None)
        return True

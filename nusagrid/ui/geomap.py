"""Tampilan Geografik: jaringan di atas peta Web Mercator yang dapat digeser dan diperbesar di mana saja di dunia.

Adegan Qt memakai piksel dunia Web Mercator (core.geo) pada zoom adegan: dunia selebar 256 x 2^zoom piksel. Karena
adegan dibangun ulang pada setiap zoom, titik GI, label, dan chip berukuran tetap di layar, dan penempat label yang
sama dengan diagram tetap berlaku. Menggeser hanya menggulir tampilan. Roda tetikus menskalakan transform seketika ke
arah kursor, lalu adegan dibangun ulang sekali pada zoom baru setelah roda diam 150 ms.

Lapisan dari bawah: air dan garis lintang-bujur (latar), peta dasar Natural Earth bawaan (BasemapItem: daratan, danau,
garis lintang-bujur lagi di atas daratan, sungai, batas, kota), jaringan, lalu lapisan depan yang tetap di layar: label
lintang-bujur, penunjuk utara, skala, dan atribusi. Peta dasar dimuat dan diterjemahkan di utas latar; peta langsung
tampil tanpanya, dan BasemapItem ditambahkan begitu lapisan untuk zoom adegan siap.
"""
from __future__ import annotations

import math
import threading
from typing import Optional

import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QGraphicsItem, QStyleOptionGraphicsItem, QWidget

from ..core import basemap
from ..core.constants import GEN_ORDER, GEN_TYPES
from ..core.document import Document
from ..core.geo import MAX_LAT, metres_per_px, project, unproject, world_px
from ..core.model import in_service
from ..core.validate import branch_opened, open_branch_ends
from ..engine.overlay import worst as worst_status
from ..fmt import code, fm, kv_text
from .canvas import CanvasView, ChipItem, Occupancy, PickItem, PolyItem, RectItem, SegmentItem, TextItem, kv_color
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
    _done = Signal(object)  # galat atau None, dari utas latar; antre ke utas Qt

    def __init__(self) -> None:
        super().__init__()
        self._busy = False
        self._want: list[float] = []  # zoom yang menunggu diterjemahkan
        self.error: Optional[Exception] = None
        self._done.connect(self._on_done)

    def request(self, zoom: float) -> Optional["basemap.Basemap"]:
        """Peta dasar bila lapisan untuk `zoom` sudah siap; bila belum, jadwalkan di utas latar dan kembalikan None."""
        bm = basemap.loaded()
        if bm is not None and bm.ready(zoom):
            return bm
        if self.error is None:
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
                bm = basemap.load()
                for z in zooms:
                    bm.prepare(z)
                self._done.emit(None)
            except Exception as exc:  # aset rusak atau hilang: peta tetap jalan tanpa peta dasar
                self._done.emit(exc)

        threading.Thread(target=work, name="peta-dasar", daemon=True).start()

    def _on_done(self, exc) -> None:
        self._busy = False
        if exc is not None:
            self.error, self._want = exc, []
        elif self._want:
            self._start()
        self.ready.emit()


_LOADER: Optional[_BasemapLoader] = None


def basemap_loader() -> _BasemapLoader:
    global _LOADER
    if _LOADER is None:
        _LOADER = _BasemapLoader()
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


def _polyline(xs: list, ys: list, close: bool = False) -> QPainterPath:
    path = QPainterPath()
    path.moveTo(xs[0], ys[0])
    line_to = path.lineTo
    for x, y in zip(xs[1:], ys[1:]):
        line_to(x, y)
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

    def __init__(self, f, size: float):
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
                fill.addPath(_polyline(xs, ys, True))
                xs, ys = xs + xs[:1], ys + ys[:1]  # garis tepi ditutup
            n = self.CHUNK
            for i in range(0, len(xs) - 1, n):
                cx, cy = xs[i:i + n + 1], ys[i:i + n + 1]
                if len(cx) >= 2:
                    box = QRectF(min(cx), min(cy), max(cx) - min(cx), max(cy) - min(cy))
                    self.outline.append((box.adjusted(-1, -1, 1, 1), _polyline(cx, cy)))  # ruas lurus: kotak tanpa luas
        self.fill = fill
        self.fill_box = fill.boundingRect() if fill is not None else QRectF()
        self.big = fill is not None and fill.elementCount() > self.BIG


class BasemapPaths:
    """Cache path peta dasar untuk satu (zoom dibulatkan ke 0,25, tema, peta dasar): path tiap fitur dan, per sel
    CELL_PX x CELL_PX, gabungan isian dan garis tiap jenis. Menggambar satu bingkai hanya mengambil sel yang terlihat:
    beberapa drawPath per jenis, berapa pun banyak fiturnya. Dikosongkan saat zoom atau tema berganti; path hanya
    dibuat untuk sel yang pernah tergambar."""

    CELL_PX = 256

    def __init__(self) -> None:
        self._key = None
        self._shapes: dict[int, tuple] = {}  # id(fitur) -> (fitur, _Shape); fitur disimpan supaya id tidak dipakai ulang
        self._cells: dict[tuple, tuple] = {}  # (jenis, i, j) -> (isian atau None, garis atau None)

    def use(self, zoom: float, theme_name: str, bm) -> float:
        """Siapkan cache untuk zoom adegan; kembalikan zoom path."""
        zr = path_zoom(zoom)
        key = (zr, theme_name, id(bm))
        if self._key != key:
            self._key, self._bm, self._shapes, self._cells = key, bm, {}, {}
        return zr

    def _shape(self, f) -> _Shape:
        hit = self._shapes.get(id(f))
        if hit is not None and hit[0] is f:
            return hit[1]
        shape = _Shape(f, world_px(self._key[0]))
        self._shapes[id(f)] = (f, shape)
        return shape

    def cells(self, rect: QRectF):
        """(i, j, kotak sel) untuk sel yang beririsan dengan `rect` (koordinat zoom path)."""
        c = self.CELL_PX
        for i in range(int(rect.left() // c), int(rect.right() // c) + 1):
            for j in range(int(rect.top() // c), int(rect.bottom() // c) + 1):
                yield i, j, QRectF(i * c, j * c, c, c)

    def cell(self, kind: str, i: int, j: int) -> tuple:
        """(isian, garis) gabungan jenis `kind` di sel (i, j); None bila kosong. Fitur yang melintasi beberapa sel ikut
        di tiap sel itu, jadi sel digambar dengan klip ke kotaknya."""
        key = (kind, i, j)
        hit = self._cells.get(key)
        if hit is not None:
            return hit
        zr, c = self._key[0], self.CELL_PX
        box = QRectF(i * c, j * c, c, c)
        lat_top, lon_left = unproject(box.left(), box.top(), zr)
        lat_bot, lon_right = unproject(box.right(), box.bottom(), zr)
        fill, line = QPainterPath(), QPainterPath()
        clip = None
        for f in self._bm.query(kind, zr, (lat_bot, lon_left, lat_top, lon_right)):
            s = self._shape(f)
            if s.fill is not None and s.fill_box.intersects(box):
                if s.big:
                    if clip is None:
                        clip = QPainterPath()
                        clip.addRect(box.adjusted(-2, -2, 2, 2))
                    fill.addPath(s.fill.intersected(clip))
                else:
                    fill.addPath(s.fill)
            for b, path in s.outline:
                if b.intersects(box):
                    line.addPath(path)
        hit = self._cells[key] = (None if fill.isEmpty() else fill, None if line.isEmpty() else line)
        return hit


class BasemapItem(QGraphicsItem):
    """Peta dasar Natural Earth pada zoom adegan `zoom`. paint() hanya menggambar sel cache path yang beririsan dengan
    option.exposedRect, dan kota di dalamnya."""

    def __init__(self, zoom: float, bm=None, paths: Optional[BasemapPaths] = None, grid=None):
        super().__init__()
        self.zoom = zoom
        self._bm = bm if bm is not None else basemap.load()
        self._paths = paths if paths is not None else BasemapPaths()
        self._grid = grid  # fungsi(p): garis lintang-bujur di atas daratan
        self._cities: list = []  # kota yang namanya tergambar pada paint() terakhir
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

    def paint(self, p, option: QStyleOptionGraphicsItem, _w=None):
        rect = option.exposedRect.intersected(self.boundingRect())
        # QGraphicsView.render memberi seluruh butir sebagai exposedRect: batasi ke bagian yang jatuh di perangkat
        inv, ok = p.worldTransform().inverted()
        if ok and p.device() is not None:
            rect = rect.intersected(inv.mapRect(QRectF(0, 0, p.device().width(), p.device().height())))
        if rect.isEmpty():
            return
        pal, paths = theme.p, self._paths
        zr = paths.use(self.zoom, theme.name, self._bm)
        k = 2.0 ** (self.zoom - zr)
        pr = QRectF(rect.left() / k, rect.top() / k, rect.width() / k, rect.height() / k)
        cells = list(paths.cells(pr))

        def pen(key: str, width: float = 1.0, dash=None) -> QPen:
            q = QPen(QColor(pal[key]), width)
            q.setCosmetic(True)  # tebal tetap di layar walau path diskalakan
            if dash:
                q.setDashPattern(dash)
            return q

        def layer(kind: str, brush: Optional[str], line: Optional[QPen]) -> None:
            for i, j, box in cells:
                fill, outline = paths.cell(kind, i, j)
                if fill is None and outline is None:
                    continue
                p.save()
                p.setClipRect(box, Qt.ClipOperation.IntersectClip)
                if brush is not None and fill is not None:
                    # Isian tanpa antialias: sel bersambung tanpa garis rambut; garis tepi antialias menutup tepinya.
                    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(pal[brush]))
                    p.drawPath(fill)
                if line is not None and outline is not None:
                    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    p.setPen(line)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawPath(outline)
                p.restore()

        p.save()
        p.scale(k, k)
        layer("land", "surface-raised", pen("line-strong"))
        layer("lake", "ok-bg", None)
        p.restore()
        if self._grid is not None:
            p.save()
            self._grid(p)
            p.restore()
        p.save()
        p.scale(k, k)
        layer("river", None, pen("line"))
        layer("province", None, pen("line", 1.0, [4, 3]))
        layer("border", None, pen("line-strong", 1.2))
        p.restore()
        lat_top, lon_left = unproject(rect.left(), rect.top(), self.zoom)
        lat_bot, lon_right = unproject(rect.right(), rect.bottom(), self.zoom)
        self._paint_cities(p, rect, (lat_bot, lon_left, lat_top, lon_right), zr)

    def _paint_cities(self, p, rect: QRectF, bbox, lod_zoom: float) -> None:
        """Titik dan nama kota, dari yang terpenting; nama yang menimpa nama sebelumnya dilewati."""
        pal, z = theme.p, self.zoom
        font = sans(10)
        fmx = QFontMetricsF(font)
        h = fmx.height()
        ink = QColor(pal["ink-muted"])
        p.save()
        p.setFont(font)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        taken: list[QRectF] = []
        drawn = []
        for f in self._bm.query("city", lod_zoom, bbox):
            x, y = project(f.coords[0][0], f.coords[0][1], z)
            box = QRectF(x + 4, y - h / 2, fmx.horizontalAdvance(f.name), h)
            if not rect.contains(QPointF(x, y)) or any(box.intersects(t) for t in taken):
                continue
            taken.append(box.adjusted(-3, -2, 3, 2))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink)
            p.drawEllipse(QPointF(x, y), 2.0, 2.0)
            p.setPen(ink)
            p.drawText(box, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), f.name)
            drawn.append(f)
        p.restore()
        self._cities = drawn


class SiteNode(PickItem):
    """Titik GI (.nd): lingkaran biasa, belah ketupat untuk waspada, persegi untuk galat."""

    def __init__(self, x, y, severity, planned, selected, ident, on_pick):
        super().__init__("bus", ident, on_pick)
        self.setPos(x, y)
        self.sev, self.planned, self.selected = severity, planned, selected

    def boundingRect(self):  # noqa: N802
        return QRectF(-14, -14, 28, 28)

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
        self._basemap_paths = BasemapPaths()
        self._basemap: Optional[BasemapItem] = None
        basemap_loader().ready.connect(self._on_basemap_ready)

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

    # ------------------------------------------------------------ lapisan depan: penunjuk utara, skala, atribusi
    def overlay_text(self, name: str) -> str:
        if name == "attribution":
            return basemap.ATTRIBUTION
        if name == "scale":
            return self._scale()[1]
        return "U"

    def _scale(self) -> tuple[float, str]:
        lat, _lon = self.geo_at(QPointF(self.viewport().rect().center()))
        return scale_bar(lat, self._effective_zoom(), SCALE_MAX_PX)

    def overlay_rects(self) -> dict[str, QRectF]:
        """Kotak lapisan depan dalam koordinat viewport: penunjuk utara (kiri atas), skala (kiri bawah), atribusi
        (kanan bawah)."""
        vp = self.viewport()
        vw, vh = vp.width(), vp.height()
        pad = OVERLAY_PAD
        fa = QFontMetricsF(sans(10))
        aw, ah = fa.horizontalAdvance(basemap.ATTRIBUTION) + 12, fa.height() + 6
        px, _label = self._scale()
        fs = QFontMetricsF(mono(10, 400))
        sw = max(px, fs.horizontalAdvance(_label)) + 16
        return {
            "north": QRectF(pad, pad + 12, 24, 40),
            "scale": QRectF(pad, vh - pad - 34, sw, 34),
            "attribution": QRectF(vw - aw, vh - ah, aw, ah),
        }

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

    def _on_basemap_ready(self) -> None:
        if self._basemap is None:
            self._add_basemap()

    def request_rebuild(self) -> None:
        if not self._dirty:
            self._dirty = True
            QTimer.singleShot(0, self.rebuild)

    def rebuild(self) -> None:
        self._dirty = False
        st, doc = self.state, self.doc
        vp = self.viewport()
        if st.map_fit_pending and self.isVisible() and vp.width() >= 50 and vp.height() >= 50:
            st.map_size = (float(vp.width()), float(vp.height()))
            self._syncing = True
            try:
                st.map_fit()  # pertama kali tampil: semua GI terlihat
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

        bm = net.bus_map()
        sites: dict = {}
        where: dict = {}  # GI -> posisi adegan (bus pertama yang berkoordinat)
        for b in net.buses:
            sites.setdefault(b.site, []).append(b)
            if b.site not in where and b.lat is not None and b.lon is not None:
                where[b.site] = project(b.lat, b.lon, z)
        site_pos = where.get

        opened = open_branch_ends(net, year)  # saluran yang dikeluarkan saklar bus-cabang terbuka: putus-putus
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
            self.add(PolyItem([p, r], 3.5 if l.kv >= 275 else 2.5, lc, dashed, False, "line", l.id, pick), 1)
            if tag is not None:
                pend_lines.append((l, tag, s, on, p, r))
                continue
            tone = "al" if s == "alarm" else ("ca" if s == "caution" else "")
            self.add(ChipItem((p[0] + r[0]) / 2, (p[1] + r[1]) / 2, MARK.get(s, "") + l.id, tone, pl, on, "center", "line", l.id, pick), 3)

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

        for sk, bl in sites.items():
            if all(b.cod > year for b in bl) and not show_pl:
                continue
            pt = site_pos(sk)
            if pt is None:
                continue
            top = sorted(bl, key=lambda b: -b.kv)[0]
            order = {"alarm": 2, "caution": 1}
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
            lab = self.add(ChipItem(pt[0] + ga[0], pt[1] + ga[1], label, "", pl, on, "tl", "bus", top.id, pick_bus), 3)
            if stag is not None:
                pend_sites.append((pt, ga, lab.w, stag, on, top.id))
            gl = [g for g in net.gens if any(b.id == g.bus for b in bl) and in_service(g, year)]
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


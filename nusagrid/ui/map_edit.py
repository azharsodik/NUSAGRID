"""Menyunting langsung di peta: menyeret GI dan titik belok saluran.

Saluran terpilih yang berute menampilkan pegangan (BendHandle) di tiap titik beloknya. Pegangan diseret seperti GI,
klik kanan padanya membuka menu "Hapus titik belok", dan klik ganda pada garis saluran (atau label kodenya) dengan alat
Pilih menyisipkan titik belok di posisi kursor, pada ruas rute terdekat.

MapEditor menerima peristiwa tetikus GeoView lebih dulu. Selama menyeret, model dan adegan tidak berubah: pratinjau
digambar di lapisan depan, dan melepas tombol menjalankan satu perintah Document. Keadaan seretan tidak menyimpan butir
adegan, karena adegan dapat dibangun ulang kapan saja (menekan GI memilihnya, dan pilihan memicu bangun ulang).

Elemen mengikuti kursor: posisi lepas adalah titik geografis di bawah kursor dikurangi selisih titik tekan dari pusat
elemen (piksel layar), jadi roda dan geseran peta di tengah seretan tidak menggeser hasilnya. Seretan dibatalkan tanpa
langkah riwayat oleh Esc, perubahan model atau varian (termasuk undo), pergantian alat atau tampilan, hilangnya fokus,
peta yang disembunyikan, gerakan tetikus tanpa tombol kiri (pelepasan yang tidak sampai ke aplikasi), dan pelepasan di
luar peta. Tombol tetikus lain diabaikan selama menyeret. Elemen yang dilepas di tempat asalnya (sama setelah dibulatkan
seperti saat disimpan) tidak mengubah model, juga bila koordinat tersimpannya belum dibulatkan.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QMenu

from ..core.document import EV_MODEL, EV_YEAR
from ..core.geo import MAX_LAT, normalize_geo, project, unproject
from ..core.route import line_points, site_coords
from . import polyline
from .canvas import ChipItem, PickItem, PolyItem, clip_segment, make_pen
from .theme import theme

LEFT = Qt.MouseButton.LeftButton
DRAG_START_PX = 5  # seret sejauh ini (Manhattan) baru dianggap menggeser, bukan klik
GHOST_R = 8.0  # jari-jari titik bayangan (sama dengan titik GI)
CLIP_PAD = 20.0  # garis pratinjau dipotong sejauh ini di luar layar
SAME_DEG = 1e-9  # selisih derajat yang dianggap derau hitungan (jauh di bawah satu piksel pada zoom 19)
HANDLE_PX = 8.0  # sisi persegi pegangan titik belok
HANDLE_PICK_PX = 14.0  # sisi area klik pegangan


def same_place(a: tuple, b: tuple) -> bool:
    """(lat, lon) `a` dan `b` sama setelah dibulatkan seperti saat disimpan, atau hanya berbeda karena derau hitungan
    (titik yang tepat di batas pembulatan dapat dibulatkan ke dua arah)."""
    if normalize_geo(*a) == normalize_geo(*b):
        return True
    dlat = max(-MAX_LAT, min(MAX_LAT, a[0])) - max(-MAX_LAT, min(MAX_LAT, b[0]))
    dlon = (a[1] - b[1] + 180.0) % 360.0 - 180.0
    return abs(dlat) <= SAME_DEG and abs(dlon) <= SAME_DEG


def on_segment(a: tuple, b: tuple, p: tuple) -> tuple:
    """Titik terdekat ke `p` pada ruas `a`-`b`."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    n2 = dx * dx + dy * dy
    u = 0.0 if n2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n2))
    return a[0] + dx * u, a[1] + dy * u


def site_neighbours(net, site: str, year: int, show_plan: bool, lines: bool = True) -> list:
    """(lat, lon) titik di ujung lain tiap sambungan GI `site` yang tergambar di peta, tanpa kembaran: titik belok
    terdekat atau GI lawan untuk saluran, dan GI lawan untuk saklar bus-bus dan trafo tiga belitan (sisi HV ke MV/LV).
    Tanpa saluran bila `lines` False."""
    coords, buses = site_coords(net), net.bus_map()

    def shown(e) -> bool:
        return show_plan or e.cod <= year

    out: list = []
    for ln in filter(shown, net.lines if lines else ()):
        a = buses.get(ln.a)
        pts = line_points(ln, buses, coords)
        if pts is None:
            continue
        if a.site == site:
            out.append(pts[1])
        elif buses[ln.b].site == site:
            out.append(pts[-2])
    pairs = [(s.a, s.b) for s in net.switches if s.et == "bb" and shown(s)]
    pairs += [(t.hv, o) for t in net.trafo3s if shown(t) for o in (t.mv, t.lv)]
    for pair in pairs:
        ends = [buses[i].site for i in pair if i in buses]
        if len(ends) == 2 and ends[0] != ends[1] and site in ends:
            other = coords.get(ends[1] if ends[0] == site else ends[0])
            if other is not None:
                out.append(other)
    return list(dict.fromkeys(out))


class BendHandle(PickItem):
    """Pegangan titik belok ke-`index` rute saluran `line_id`, di posisi adegan titik itu pada rute (bukan pada garis
    sirkuit sejajar yang digeser). Menekannya dengan alat lain memilih salurannya, seperti mengeklik garisnya."""

    def __init__(self, x: float, y: float, line_id: str, index: int, on_pick: Optional[Callable] = None):
        super().__init__("line", line_id, on_pick)
        self.index = index
        self.setPos(x, y)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setToolTip("Seret untuk memindahkan titik belok. Klik kanan untuk menghapusnya.")

    @property
    def line_id(self) -> str:
        return self.ident

    def boundingRect(self):  # noqa: N802
        r = HANDLE_PICK_PX / 2
        return QRectF(-r, -r, 2 * r, 2 * r)

    def shape(self):
        path = QPainterPath()
        path.addRect(self.boundingRect())
        return path

    def paint(self, p, _o, _w=None):
        r = HANDLE_PX / 2
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor(theme.p["grid-blue"]), 1.5))
        p.setBrush(QColor(theme.p["surface-raised"]))
        p.drawRect(QRectF(-r, -r, 2 * r, 2 * r))


@dataclass
class _Drag:
    """Satu gestur sejak tombol kiri ditekan pada elemen. Titik dalam piksel viewport."""

    press: QPointF
    offset: QPointF  # pusat elemen dikurangi titik tekan
    pos: QPointF  # posisi kursor terakhir
    links: list  # titik tetangga dalam piksel dunia zoom 0
    origin: tuple  # (lat, lon) tersimpan elemen saat tombol ditekan
    drop: Callable[[float, float], bool]  # perintah Document saat dilepas: (lat, lon) -> model berubah
    started: bool = False  # sudah melewati DRAG_START_PX
    square: bool = False  # bayangan pegangan titik belok, bukan titik GI


class MapEditor:
    """Gestur sunting pada GeoView. `press`, `move`, dan `release` mengembalikan True bila peristiwa sudah ditangani."""

    def __init__(self, view) -> None:
        self.view = view
        self._drag: Optional[_Drag] = None
        view.doc.subscribe(self._on_doc)
        view.state.changed.connect(self._on_state)

    @property
    def active(self) -> bool:
        """True selama elemen diseret; belum True saat tombol baru ditekan."""
        return self._drag is not None and self._drag.started

    # ------------------------------------------------------------ tetikus
    def press(self, e) -> bool:
        if e.button() != LEFT:
            return self._drag is not None  # tombol lain selama menyeret diabaikan
        self.cancel()  # pelepasan sebelumnya tidak pernah tiba
        view = self.view
        if view.state.tool != "select" or e.buttons() != LEFT:  # sedang menggeser dengan tombol tengah
            return False
        top = view.pick_item_at(e.position())
        if isinstance(top, BendHandle):
            self._begin_bend(top.line_id, top.index, e.position())
            return True
        bus_id = view.site_node_at(e.position())
        if bus_id is None:
            return False
        view.state.pick_site(bus_id)
        self._begin_site(bus_id, e.position())
        return True

    def double_click(self, e) -> bool:
        """Klik ganda tombol kiri dengan alat Pilih pada garis saluran atau labelnya (kode atau hasil): sisipkan titik
        belok pada ruas rute yang terdekat, dan saluran itu terpilih. Pada garis titiknya di posisi kursor; pada label,
        yang dapat terletak di samping garis, di proyeksi kursor ke ruas itu, jadi rute tidak melompat ke label.
        True bila titik disisipkan."""
        view = self.view
        if e.button() != LEFT or view.state.tool != "select":
            return False
        top = view.pick_item_at(e.position())
        if not isinstance(top, (PolyItem, ChipItem)) or top.kind != "line":
            return False
        doc, line_id = view.doc, top.ident
        ln = doc.net.get("line", line_id)
        pts = line_points(ln, doc.net.bus_map(), site_coords(doc.net)) if ln is not None else None
        if pts is None:
            return False
        z = view.scene_zoom()
        inv, _ok = view.viewportTransform().inverted()
        at = inv.map(QPointF(e.position()))
        xy = [project(la, lo, z) for la, lo in pts]
        index = polyline.nearest_segment(xy, (at.x(), at.y()))
        geo = view.geo_at(e.position())
        if isinstance(top, ChipItem):
            geo = unproject(*on_segment(xy[index], xy[index + 1], (at.x(), at.y())), z)
        if doc.selection != ("line", line_id):
            view.state.select_el("line", line_id)
        return doc.insert_bend(line_id, index, *geo)

    def bend_menu(self, line_id: str, index: int) -> QMenu:
        """Menu klik kanan pegangan titik belok ke-`index` saluran `line_id`."""
        menu = QMenu(self.view)
        doc = self.view.doc
        menu.addAction("Hapus titik belok", lambda: doc.delete_bend(line_id, index))
        return menu

    def move(self, e) -> bool:
        if self._drag is None:
            return False
        if not e.buttons() & LEFT:
            self.cancel()
            return False
        self._track(e.position())
        return True

    def release(self, e) -> bool:
        d = self._drag
        if d is None:
            return False
        if e.button() != LEFT:
            return True
        pos = e.position()
        if not QRectF(self.view.viewport().rect()).contains(pos):
            self.cancel()  # dilepas di atas panel lain atau di luar jendela
            return True
        self._track(pos)
        self._end()
        drop = self.view.geo_at(d.pos + d.offset)
        if not d.started or same_place(drop, d.origin):
            self.view.viewport().update()  # model tidak berubah, jadi tidak ada bangun ulang yang menghapus pratinjau
        elif not d.drop(*drop):
            self.view.viewport().update()
        return True

    def cancel(self) -> bool:
        """Batalkan gestur tanpa mengubah model. False bila tidak ada gestur."""
        if self._drag is None:
            return False
        self._end()
        self.view.viewport().update()
        return True

    def _begin_site(self, bus_id: str, pos: QPointF) -> None:
        view = self.view
        doc, bus = view.doc, view.doc.net.bus(bus_id)
        origin = site_coords(doc.net, {bus.site}).get(bus.site) if bus is not None else None
        if origin is None:
            return  # adegan belum menyusul model: GI sudah hilang atau tanpa koordinat
        site = bus.site
        xy = project(*origin, view.scene_zoom())
        self._drag = _Drag(QPointF(pos), view.viewportTransform().map(QPointF(*xy)) - pos, QPointF(pos),
                           self._site_links(site), origin, lambda la, lo: doc.move_site(site, la, lo))

    def _begin_bend(self, line_id: str, index: int, pos: QPointF) -> None:
        view = self.view
        doc = view.doc
        ln = doc.net.get("line", line_id)
        pts = line_points(ln, doc.net.bus_map(), site_coords(doc.net)) if ln is not None else None
        if pts is None or not 0 <= index < len(ln.route or ()):
            return  # adegan belum menyusul model
        origin = pts[index + 1]
        xy = project(*origin, view.scene_zoom())
        links = [project(la, lo, 0.0) for la, lo in (pts[index], pts[index + 2])]
        self._drag = _Drag(QPointF(pos), view.viewportTransform().map(QPointF(*xy)) - pos, QPointF(pos), links, origin,
                           lambda la, lo: doc.move_bend(line_id, index, la, lo), square=True)

    def _site_links(self, site: str) -> list:
        """Ujung garis pratinjau GI `site` dalam piksel dunia zoom 0, seperti garis di peta: titik tetangga pada garis
        saluran yang tergambar (rute dan geseran sirkuit sejajar ikut), lalu GI lawan saklar dan trafo tiga belitan."""
        view = self.view
        net = view.doc.net
        buses, k = net.bus_map(), 2.0 ** view.scene_zoom()
        out: list = []
        for ln in net.lines:
            path = view.line_path(ln.id)
            a, b = buses.get(ln.a), buses.get(ln.b)
            if not path or a is None or b is None:
                continue
            q = path[1] if a.site == site else (path[-2] if b.site == site else None)
            if q is not None:
                out.append((q[0] / k, q[1] / k))
        near = site_neighbours(net, site, view.doc.year, view.state.ly_plan, lines=False)
        out += [project(la, lo, 0.0) for la, lo in near]
        return list(dict.fromkeys(out))

    def _track(self, pos: QPointF) -> None:
        d = self._drag
        d.pos = QPointF(pos)
        if not d.started and (d.pos - d.press).manhattanLength() >= DRAG_START_PX:
            d.started = True
            # Kursor aplikasi, bukan kursor viewport: QGraphicsView mengganti kursor viewport menurut butir di bawahnya
            QGuiApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
        if d.started:
            self.view.viewport().update()

    def _end(self) -> None:
        if self._drag.started:
            QGuiApplication.restoreOverrideCursor()
        self._drag = None

    # ------------------------------------------------------------ perubahan di tengah gestur
    def _on_doc(self, ev: str) -> None:
        if ev in (EV_MODEL, EV_YEAR):
            self.cancel()

    def _on_state(self, part: str) -> None:
        if part in ("view", "tool"):
            self.cancel()

    # ------------------------------------------------------------ pratinjau
    def paint(self, p: QPainter) -> None:
        """Titik bayangan di kursor dan garis putus-putus ke tetangganya. `p` memakai koordinat viewport."""
        if not self.active:
            return
        d, view = self._drag, self.view
        at = d.pos + d.offset
        k = 2.0 ** view.scene_zoom()
        vt = view.viewportTransform()
        area = QRectF(view.viewport().rect()).adjusted(-CLIP_PAD, -CLIP_PAD, CLIP_PAD, CLIP_PAD)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(make_pen(theme.p["grid-blue"], 2, dashed=True))
        for x, y in d.links:
            end = vt.map(QPointF(x * k, y * k))
            seg = clip_segment((at.x(), at.y()), (end.x(), end.y()), area)  # garis panjang di luar layar lambat digambar
            if seg is not None:
                p.drawLine(QPointF(*seg[0]), QPointF(*seg[1]))
        p.setPen(QPen(QColor(theme.p["grid-blue"]), 2))
        p.setBrush(theme.rgba("surface-raised", 0.8))
        if d.square:
            r = HANDLE_PX / 2
            p.drawRect(QRectF(at.x() - r, at.y() - r, 2 * r, 2 * r))
        else:
            p.drawEllipse(at, GHOST_R, GHOST_R)

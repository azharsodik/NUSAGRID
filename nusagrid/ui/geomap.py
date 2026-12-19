"""Tampilan Geografik: peta dasar bergaya (garis pantai stilisasi) dan jaringan di atasnya.

Peta ini bukan peta ubin; garis pantai, garis lintang-bujur, dan label wilayah digambar dari data
prototipe sehingga berfungsi tanpa jaringan internet. Proyeksi: x = (bujur - 108,3) x 136 + 31,
y = (2,1 - lintang) x 136 + 8.
"""
from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QWidget

from ..core.constants import GEN_ORDER, GEN_TYPES
from ..core.document import Document
from ..core.model import in_service
from ..core.validate import branch_opened, open_branch_ends
from ..engine.overlay import worst as worst_status
from ..fmt import code, fm, kv_text
from .canvas import CanvasView, ChipItem, Occupancy, PickItem, PolyItem, RectItem, SegmentItem, TextItem, kv_color
from .resources import mono, sans
from .state import UiState
from .theme import theme

MAP_W, MAP_H = 778, 674
MARK = {"alarm": "✖ ", "caution": "▲ "}

# posisi label GI relatif terhadap titik (dari prototipe)
GL = {"pnk": (-104, -12), "sgk": (-106, -10), "sgg": (-20, -32), "stg": (-20, 14), "ptb": (-30, -28)}

COAST = [(2.08, 109.64), (1.8, 109.2), (1.4, 109.1), (1.0, 108.95), (0.6, 108.93), (0.3, 108.95), (0.0, 109.05), (-0.4, 109.05), (-0.9, 109.3), (-1.4, 109.55), (-1.8, 109.85), (-2.2, 110.0), (-2.6, 110.2)]
LAND = COAST + [(-2.6, 113.6), (2.1, 113.6), (2.1, 109.7)]


def px(lon: float) -> float:
    return (lon - 108.3) * 136 + 31


def py(lat: float) -> float:
    return (2.1 - lat) * 136 + 8


def mix_color(tp: str) -> str:
    return theme.p["kv-275"] if tp == "import" else theme.p[GEN_TYPES[tp]["tok"]]


class MapBackdrop(QGraphicsItem):
    """Peta dasar: daratan, garis lintang-bujur, label wilayah, penunjuk utara, dan skala."""

    def __init__(self):
        super().__init__()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def boundingRect(self):  # noqa: N802
        return QRectF(0, 0, MAP_W, MAP_H)

    def paint(self, p, _o, _w=None):
        pal = theme.p
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        poly = QPolygonF([QPointF(px(lo), py(la)) for la, lo in LAND])
        p.setBrush(QColor(pal["surface-raised"]))
        p.setPen(QPen(QColor(pal["line-strong"]), 1))
        p.drawPolygon(poly)
        grid = QPen(QColor(pal["line"]), 1)
        grid.setDashPattern([2, 4])
        f = mono(10, 400)
        for lon in range(109, 114):
            x = px(lon)
            p.setPen(grid)
            p.drawLine(QPointF(x, 0), QPointF(x, MAP_H))
            p.setFont(f)
            p.setPen(QColor(pal["ink-muted"]))
            p.drawText(QPointF(x + 4, 666), f"{lon}° BT")
        for lat in range(-2, 3):
            y = py(lat)
            p.setPen(grid)
            p.drawLine(QPointF(0, y), QPointF(MAP_W, y))
            lab = "0° ekuator" if lat == 0 else f"{abs(lat)}° " + ("LU" if lat > 0 else "LS")
            p.setFont(f)
            p.setPen(QColor(pal["ink-muted"]))
            p.drawText(QPointF(4, y - 4), lab)
        rf = sans(11, 400, italic=True, spacing_em=1.5 / 11)
        p.setFont(rf)
        p.setPen(QColor(pal["ink-muted"]))
        for t, lo, la in (("SARAWAK (MALAYSIA)", 110.7, 1.85), ("KALIMANTAN BARAT", 111.0, -0.75), ("KALIMANTAN TENGAH", 111.7, -1.8), ("SELAT KARIMATA", 108.45, -1.3)):
            p.drawText(QPointF(px(lo), py(la)), t)
        # penunjuk utara
        p.save()
        p.translate(24, 52)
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
        # skala 100 km
        p.save()
        p.translate(560, 640)
        p.setPen(QPen(QColor(pal["ink-strong"]), 2))
        p.drawLine(QPointF(0, 0), QPointF(122, 0))
        p.setFont(mono(10, 400))
        p.drawText(QRectF(0, -22, 122, 14), int(Qt.AlignmentFlag.AlignHCenter.value), "100 km")
        p.restore()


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
            from PySide6.QtGui import QTransform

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
    def __init__(self, doc: Document, state: UiState, parent: Optional[QWidget] = None):
        super().__init__(dots=False, overflow_tolerance=12, parent=parent)  # rancangan memotong peta tanpa bilah gulir
        self.doc, self.state = doc, state
        self._dirty = False
        self.setSceneRect(QRectF(0, 0, MAP_W, MAP_H))
        self.update_scrollbars()
        self.emptyClicked.connect(self.state.canvas_click_map)
        theme.changed.connect(self._on_theme_rebuild)

    def _on_theme_rebuild(self, _n=None):
        self.request_rebuild()

    def request_rebuild(self) -> None:
        if not self._dirty:
            self._dirty = True
            QTimer.singleShot(0, self.rebuild)

    def rebuild(self) -> None:
        self._dirty = False
        self.clear_scene()
        st, doc = self.state, self.doc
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

        self.add(MapBackdrop(), -1)
        bm = net.bus_map()
        sites: dict = {}
        for b in net.buses:
            sites.setdefault(b.site, []).append(b)

        def site_pos(site) -> Optional[tuple]:
            for b in sites.get(site, []):
                if b.lat is not None and b.lon is not None:
                    return px(b.lon), py(b.lat)
            return None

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
            ga = GL.get(sk, (12, -26))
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
        self.set_zoom(1.0)

    def _draw_results(self, pend_lines, pend_sites, pick, pick_bus) -> None:
        """Label hasil pada peta: tegangan di dekat label tiap lokasi GI, pembebanan saluran di tengah garis.

        Lokasi dikerjakan lebih dulu karena calon posisinya sedikit (dekat label dan titik), sedangkan saluran punya
        banyak calon di sepanjang dan di samping garisnya. Posisi dicari di antara calon supaya tidak menimpa label
        lokasi, batang bauran, atau label lain; bila semuanya penuh, dipilih yang tumpang tindihnya paling kecil.
        """
        occ = Occupancy(self._scene)
        bounds = QRectF(2, 2, MAP_W - 4, MAP_H - 4)
        h = ChipItem.H_DEFAULT
        for pt, ga, lw, tag, on, top_id in pend_sites:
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


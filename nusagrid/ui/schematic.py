"""Diagram satu garis (tampilan Skematik): tata letak, gambar, dan geser bus.

Penataan sambungan, penempatan simbol, dan teks label mengikuti prototipe (comp.js); hanya mesin
gambarnya yang berbeda (QGraphicsScene).
"""
from __future__ import annotations

import math
from dataclasses import replace
from typing import Optional

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtWidgets import QWidget

from ..core.constants import BAR_H, DIAGRAM_H, DIAGRAM_W, GEN_ORDER, GEN_TYPES
from ..core.document import Document, move_limits, snap10
from ..core.model import in_service, pos, r_ok
from ..core.validate import branch_opened, open_branch_ends
from ..engine.overlay import worst
from ..fmt import clamp, code, fm, js_round, kv_text
from . import polyline
from .canvas import (
    FAULT_MARKER_Z,
    MARK,
    BusItem,
    CanvasView,
    ChipItem,
    FaultMarkerItem,
    Occupancy,
    PolyItem,
    SegmentItem,
    SwitchItem,
    SymbolItem,
    TextItem,
    Trafo3Item,
    TrafoItem,
    kv_color,
    result_line_color,
    status_tone,
)
from .resources import _dpi
from .state import UiState
from .theme import theme



def gen_color(tp: str) -> str:
    return theme.p["kv-275"] if tp == "import" else theme.p[GEN_TYPES[tp]["tok"]]


def _branch_label(tag, sev, p0, p1) -> tuple:
    """(teks, nada) label hasil cabang: tanda status, arah aliran menurut arah gambar segmen p0 -> p1, lalu nilainya."""
    status = worst(tag.status, sev if sev in ("alarm", "caution") else "ok")
    # titik garis tersusun dari ujung a ke ujung b, jadi arah daya mengikuti atau melawan arah gambar
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    horizontal = abs(dx) >= abs(dy)
    along_positive = ((dx if horizontal else dy) >= 0) == tag.forward
    arrow = ("→ " if along_positive else "← ") if horizontal else ("↓ " if along_positive else "↑ ")
    if tag.forward is None:  # hasil tanpa arah (pembebanan fasa tak seimbang, satu jam deret waktu)
        arrow = ""
    return MARK.get(status, "") + arrow + tag.text, status_tone(status)


_RANK = {"ok": 0, "caution": 1, "alarm": 2}


def _hour_label(text: str, status: str, sev) -> tuple:
    """(teks, nada) label hasil satu jam deret waktu (tanpa arah): tanda status terparah dari hasil dan validasi."""
    if sev in ("alarm", "caution") and _RANK[sev] > _RANK.get(status, 0):
        status = sev
    return MARK.get(status, "") + text, status_tone(status)


def _bus_sev(sev, ov_status):
    """Status batang bus: galat atau peringatan validasi digabung dengan status hasil, yang terparah menang."""
    a = sev if sev in ("alarm", "caution") else "ok"
    b = ov_status if ov_status in ("alarm", "caution") else "ok"
    return a if _RANK[a] >= _RANK[b] else b


def _sum(items, f) -> float:
    return sum(f(x) for x in items)


def _trafo3_leg(b, cx, cy) -> list:
    """Kaki trafo tiga belitan dari bus `b` ke pusat simbol (cx, cy): keluar tegak dari tepi atas atau bawah bar,
    lalu mendatar ke pusat. Bila pusat sejajar bar, keluar mendatar dari ujung bar terdekat."""
    if b.y <= cy <= b.y + BAR_H:
        if b.x <= cx <= b.x + b.w:
            return [(cx, b.y + BAR_H / 2), (cx, cy)]
        x0 = b.x + b.w if cx > b.x + b.w else b.x
        return [(x0, cy), (cx, cy)]
    x0 = clamp(cx, b.x + 10, b.x + b.w - 10)
    y0 = b.y + BAR_H if cy > b.y + BAR_H else b.y
    pts = [(x0, y0), (x0, cy), (cx, cy)]
    return pts if x0 != cx else [(x0, y0), (cx, cy)]


class SchematicView(CanvasView):
    def __init__(self, doc: Document, state: UiState, parent: Optional[QWidget] = None):
        super().__init__(dots=True, parent=parent)
        self.doc, self.state = doc, state
        self._override: dict = {}
        self._cand: Optional[tuple] = None
        self._dragging = False
        self._dirty = False
        self._rt: Optional[dict] = None  # catatan label hasil bangun ulang terakhir, untuk retag; None = tanpa hasil
        self.emptyClicked.connect(self.state.canvas_click_diagram)
        self.wheelZoom.connect(lambda d: self.state.zoom_in() if d > 0 else self.state.zoom_out())
        theme.changed.connect(self._on_theme_rebuild)

    def _on_theme_rebuild(self, _n=None):
        self.request_rebuild()

    # ---------------------------------------------------------------- bangun ulang
    def request_rebuild(self) -> None:
        if not self._dirty:
            self._dirty = True
            QTimer.singleShot(0, self.rebuild)

    def rebuild(self) -> None:
        self._dirty = False
        self._rt = None  # catatan lama menunjuk butir yang dihapus; tetap kosong bila bangun ulang gagal di tengah
        self.clear_scene()
        st, doc = self.state, self.doc
        net, year, sev = doc.net, doc.year, st.sev
        pal = theme.p
        show_pl, show_lab = st.ly_plan, st.ly_label
        gf = net.growth_factor(year)
        ov = st.canvas_view() if st.ly_result else None  # hasil sah studi terpilih; None = tanpa label hasil
        # catatan untuk retag: butir yang labelnya bergantung pada hasil, dan elemen tanpa nilai saat bangun ulang
        rt = self._rt = None if ov is None else dict(
            src=(type(ov), getattr(ov, "result", None)), lines=[], branches=[], bars=[], buses=[], missing=[])
        pending: list = []  # label hasil saluran dan trafo; ditempatkan setelah semua simbol tergambar
        buses = [replace(b, x=self._override[b.id][0], y=self._override[b.id][1]) if b.id in self._override else b for b in net.buses]
        bm = {b.id: b for b in buses}
        sel = doc.selection

        def is_sel(k, i):
            return bool(sel) and sel[0] == k and sel[1] == i

        pick = lambda k, i: st.select_el(k, i)  # noqa: E731
        pick_bus = lambda _k, i: st.pick_bus(i)  # noqa: E731

        att: dict = {}
        tops = {b.id: [] for b in buses}
        bots = {b.id: [] for b in buses}

        def slot(b, side):
            key = b.id + side
            k = att.get(key, 0)
            att[key] = k + 1
            return clamp(b.x + 12 + 24 * k, b.x + 10, b.x + b.w - 10)

        toggle = st.toggle_switch
        opened = open_branch_ends(net, year)  # cabang yang dikeluarkan saklar bus-cabang terbuka: putus-putus
        drawn: dict = {}  # id cabang -> (cabang, titik sambungannya dari ujung a ke ujung b), untuk saklar bus-cabang
        links = [("line", x) for x in net.lines] + [("trafo", x) for x in net.trafos]
        links += [("switch", x) for x in net.switches if x.et == "bb" and x.a != x.b]
        for kind, e in links:
            A, B = bm.get(e.a), bm.get(e.b)
            if A is None or B is None:
                continue
            pl = e.cod > year
            if pl and not show_pl:
                continue
            ax, bx = getattr(e, "ax", None), getattr(e, "bx", None)
            if abs(A.y - B.y) <= 30:
                Lb = A if A.x <= B.x else B
                Rb = B if Lb is A else A
                x1, x2 = Lb.x + Lb.w, Rb.x
                y1, y2 = Lb.y + BAR_H / 2, Rb.y + BAR_H / 2
                xm = js_round((x1 + x2) / 2)
                pts = [(x1, y1), (x2, y2)] if y1 == y2 else [(x1, y1), (xm, y1), (xm, y2), (x2, y2)]
                if Lb is not A:
                    pts.reverse()
            else:
                up = A if A.y < B.y else B
                lo = B if up is A else A
                ux = ax if up is A else bx
                lx = ax if lo is A else bx
                xu = ux if ux is not None else slot(up, "b")
                xl = lx if lx is not None else slot(lo, "t")
                y1, y2 = up.y + BAR_H, lo.y
                ym = js_round((y1 + y2) / 2)
                pts = [(xu, y1), (xl, y2)] if xu == xl else [(xu, y1), (xu, ym), (xl, ym), (xl, y2)]
                tops[lo.id].append(xl)
                bots[up.id].append(xu)
                if up is not A:
                    pts.reverse()
            li, lm = 0, -1.0
            for i in range(len(pts) - 1):
                d = math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
                if d > lm:
                    lm, li = d, i
            p0, p1 = pts[li], pts[li + 1]
            cx, cy = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
            s = sev.get(f"{kind}:{e.id}")
            on = is_sel(kind, e.id)
            if kind == "switch":
                self._draw_switch_link(e, pts, li, cx, cy, kv_color(A.kv), pl, on, pick, toggle)
                continue
            drawn.setdefault(e.id, (e, pts))
            dash = pl or branch_opened(e, opened)
            tag = ov.branch(kind, e.id) if ov is not None and not pl else None
            cA = kv_color(e.kv if kind == "line" else A.kv)
            cB = kv_color(e.kv if kind == "line" else B.kv)
            w = 3 if (e.kv if kind == "line" else max(A.kv, B.kv)) >= 275 else 2
            if on:
                for i in range(len(pts) - 1):
                    self.add(SegmentItem([pts[i], pts[i + 1]], 9, pal["selection"], halo=True), 0.5)
            if tag is not None:
                pending.append(dict(kind=kind, e=e, tag=tag, sev=s, on=on, pts=pts, li=li, cx=cx, cy=cy, p0=p0, p1=p1))
            elif rt is not None and not pl:
                rt["missing"].append((kind, e.id))
            if kind == "line":
                lc = result_line_color(tag.status if tag is not None else None, cA)
                poly = self.add(PolyItem(pts, w, lc, dash, False, "line", e.id, pick), 1)
                if rt is not None and not pl:
                    rt["lines"].append((poly, cA, e.id))
                if tag is None and (show_lab or s):
                    bad = s == "alarm"
                    horiz = abs(p1[1] - p0[1]) < 1
                    chy = cy if horiz else min(p0[1], p1[1]) + abs(p1[1] - p0[1]) * 0.32
                    txt = MARK.get(s, "") + ("Z kosong" if bad and not (r_ok(e.r) and pos(e.x)) else f"{fm(e.len, 0)} km")
                    tone = "al" if bad else ("ca" if s == "caution" else "")
                    self.add(ChipItem(cx, chy, txt, tone, pl, on, "center", "line", e.id, pick), 3)
            else:
                for i in range(len(pts) - 1):
                    a, b = pts[i], pts[i + 1]
                    if i != li:
                        self.add(SegmentItem([a, b], w, cA if i < li else cB, dash), 1)
                    else:
                        dl = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
                        ux, uy = (b[0] - a[0]) / dl, (b[1] - a[1]) / dl
                        self.add(SegmentItem([a, (cx - ux * 16, cy - uy * 16)], w, cA, dash), 1)
                        self.add(SegmentItem([(cx + ux * 16, cy + uy * 16), b], w, cB, dash), 1)
                vert = abs(p1[0] - p0[0]) < 1
                self.add(TrafoItem(cx, cy, vert, kv_color(A.kv), kv_color(B.kv), dash, on, e.id, pick), 2)
                if tag is None and (show_lab or s):
                    tx = cx + (24 if vert else -35)
                    ty = cy + (-7 if vert else 16)
                    self.add(
                        TextItem(tx, ty, MARK.get(s, "") + f"{fm(e.mva, 0)} MVA", "ink-muted", pl, 80 if vert else 70, "left" if vert else "center"),
                        1,
                    )

        for t in net.trafo3s:
            ends = [bm.get(t.hv), bm.get(t.mv), bm.get(t.lv)]
            if any(b is None for b in ends):
                continue
            pl = t.cod > year
            if pl and not show_pl:
                continue
            s, on = sev.get(f"trafo3:{t.id}"), is_sel("trafo3", t.id)
            tag = ov.branch("trafo3", t.id) if ov is not None and not pl else None
            cx, cy = self._draw_trafo3(t, ends, pl, on, s, show_lab, pick, tag is not None)
            if tag is not None:  # label hasil: pembebanan belitan terberat, ditempatkan bersama label hasil lain
                pending.append(dict(kind="trafo3", e=t, tag=tag, sev=s, on=on, pts=None, li=0, cx=cx, cy=cy,
                                    p0=(cx - 1, cy), p1=(cx + 1, cy)))
            elif rt is not None and not pl:
                rt["missing"].append(("trafo3", t.id))

        for sw in net.switches:
            if sw.et != "bc" or sw.b not in drawn or (sw.cod > year and not show_pl):
                continue
            e, pts = drawn[sw.b]
            if sw.a == e.a:
                end, nxt = pts[0], pts[1]
            elif sw.a == e.b:
                end, nxt = pts[-1], pts[-2]
            else:
                continue  # bus a tidak menyentuh cabang (PF01)
            d = math.hypot(nxt[0] - end[0], nxt[1] - end[1]) or 1.0
            k = min(18.0, d / 2)  # dekat ujung cabang pada bus a
            x, y = end[0] + (nxt[0] - end[0]) / d * k, end[1] + (nxt[1] - end[1]) / d * k
            self.add(SwitchItem(x, y, sw.closed, sw.cod > year, is_sel("switch", sw.id), sw.id, pick, toggle), 2)

        pend = st.pend_buses()
        for b in buses:
            pl = b.cod > year
            if pl and not show_pl:
                continue
            s = s0 = sev.get(f"bus:{b.id}")
            if ov is not None and not pl:  # status hasil ikut mewarnai batang bus, yang terparah menang
                s = _bus_sev(s0, ov.bus_status(b.id))
            # galat/peringatan validasi atau hasil mengalahkan gaya "rencana" pada bus
            state = "al" if s == "alarm" else ("ca" if s == "caution" else ("pl" if pl else ""))
            bar = self.add(BusItem(b, MARK.get(s, "") + code(b.id), f"{kv_text(b.kv)} kV", state, is_sel("bus", b.id), b.id in pend, pick_bus), 2)
            if rt is not None and not pl:
                rt["bars"].append((bar, b.id, s0, code(b.id)))

            def place(n, from_right, xs):
                avail = b.w - 52
                step = clamp(avail / (n - 1), 28, 40) if n > 1 else 0
                out = []
                for i in range(n):
                    cx = b.x + 40 + i * step
                    if from_right:
                        cx = b.x + b.w - 18 - i * step
                    guard = 0
                    while any(abs(cx - v) < 20 for v in xs) and guard < 8:
                        cx += -22 if from_right else 22
                        guard += 1
                    out.append(cx)
                return out

            # pembangkit di atas bar
            groups: dict = {}
            for g in net.gens:
                if g.bus == b.id and g.tp != "bess":
                    groups.setdefault(g.tp, []).append(g)
            gr = []
            for t in GEN_ORDER:
                if t not in groups:
                    continue
                arr = groups[t]
                lv = [g for g in arr if in_service(g, year)]
                pp = [g for g in arr if g.cod > year]
                mwL = _sum(lv, lambda g: g.mw or 0)
                mwP = _sum(pp, lambda g: g.mw or 0)
                if mwL > 0 or (show_pl and mwP > 0):
                    gr.append((t, mwL, mwP, (lv or pp or arr)[0], [g.id for g in arr]))
            px = place(len(gr), False, tops[b.id])
            for i, (t, mwL, mwP, first, ids) in enumerate(gr):
                cx = px[i]
                pl2 = mwL <= 0
                on = bool(sel) and sel[0] == "gen" and sel[1] in ids
                self.add(SegmentItem([(cx, b.y - 12), (cx, b.y)], 1.5, pal["ink-strong"]), 1)
                self.add(SymbolItem(cx - 11, b.y - 34, "circle", GEN_TYPES[t]["l"], gen_color(t), pl2, on, "gen", first.id, pick), 2)
                self.add(TextItem(cx - 35, b.y - 48, fm(mwL if mwL > 0 else mwP, 0), "ink-muted", pl2), 1)

            # di bawah bar: beban, BESS, kapasitor
            below = []
            for d in net.loads:
                if d.bus == b.id:
                    below.append(dict(k="load", e=d, txt=fm((d.mw or 0) * gf, 0), on=is_sel("load", d.id), pl=False))
            bs = [g for g in net.gens if g.bus == b.id and g.tp == "bess"]
            bl = [g for g in bs if in_service(g, year)]
            bp = [g for g in bs if g.cod > year]
            if bl or (show_pl and bp):
                below.append(
                    dict(
                        k="gen",
                        e=(bl or bp)[0],
                        txt=fm(_sum(bl, lambda g: g.mw or 0) if bl else _sum(bp, lambda g: g.mw or 0), 0),
                        on=bool(sel) and sel[0] == "gen" and any(g.id == sel[1] for g in bs),
                        pl=not bl,
                        bess=True,
                    )
                )
            for c in net.caps:
                if c.bus == b.id and (c.cod <= year or show_pl):
                    below.append(dict(k="cap", e=c, txt=fm(c.mvar, 0), on=is_sel("cap", c.id), pl=c.cod > year))
            bx = place(len(below), True, bots[b.id])
            for i, it in enumerate(below):
                cx = bx[i]
                y0 = b.y + BAR_H
                self.add(SegmentItem([(cx, y0), (cx, y0 + 12)], 1.5, pal["ink-strong"]), 1)
                top = y0 + 12
                if it["k"] == "load":
                    self.add(SymbolItem(cx - 11, top, "tri", "", pal["ink-strong"], it["pl"], it["on"], "load", it["e"].id, pick), 2)
                elif it.get("bess"):
                    self.add(SymbolItem(cx - 11, top, "square", "E", pal["gen-bess"], it["pl"], it["on"], "gen", it["e"].id, pick), 2)
                elif it["k"] == "cap":
                    self.add(SymbolItem(cx - 11, top, "square", "C", pal["kv-70"], it["pl"], it["on"], "cap", it["e"].id, pick), 2)
                self.add(TextItem(cx - 35, top + (22 if it["k"] == "load" else 24), it["txt"] + (" Mvar" if it["k"] == "cap" else ""), "ink-muted", it["pl"]), 1)

        marker = getattr(ov, "fault_marker", None)
        if marker is not None:  # sebelum label hasil, supaya label menghindarinya
            self._draw_fault_marker(marker, drawn, bm, year, show_pl)

        # ukuran kanvas: minimal ukuran diagram, melebar bila bus digeser jauh
        wmax = max([DIAGRAM_W] + [b.x + b.w + 60 for b in buses])
        hmax = max([DIAGRAM_H] + [b.y + 130 for b in buses])
        if ov is not None:
            self._draw_results(ov, buses, pending, QRectF(2, 2, wmax - 4, hmax - 4), pick, pick_bus, is_sel, year)
        self.setSceneRect(QRectF(0, 0, wmax, hmax))
        self.update_scrollbars()
        self.set_zoom(st.zoom)

    # ---------------------------------------------------------------- penanda titik gangguan
    def _draw_fault_marker(self, marker, drawn, bm, year, show_pl) -> None:
        """Petir pada batang bus, atau pada p % panjang garis saluran dihitung dari ujung a. Tanpa penanda bila
        elemennya tidak tergambar."""
        kind, ident, pos = marker
        if kind == "bus":
            b = bm.get(ident)
            if b is None or (b.cod > year and not show_pl):
                return
            x, y = b.x + b.w / 2, b.y + BAR_H / 2
        else:
            e, pts = drawn.get(ident, (None, None))
            if e is None or e is not self.doc.net.get("line", ident):
                return
            x, y = polyline.point_at(pts, pos / 100.0)[0]
        self.add(FaultMarkerItem(x, y), FAULT_MARKER_Z)

    # ---------------------------------------------------------------- saklar dan trafo tiga belitan
    def _draw_switch_link(self, sw, pts, li, cx, cy, color, planned, on, pick, toggle) -> None:
        """Saklar bus-bus: sambungan kedua bus (putus-putus bila terbuka atau rencana) dengan kotak saklar di tengah
        segmen terpanjang."""
        pal = theme.p
        dashed = planned or not sw.closed
        gap = SwitchItem.S / 2
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            if on:
                self.add(SegmentItem([a, b], 9, pal["selection"], halo=True), 0.5)
            if i != li:
                self.add(SegmentItem([a, b], 2, color, dashed), 1)
                continue
            dl = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
            ux, uy = (b[0] - a[0]) / dl, (b[1] - a[1]) / dl
            self.add(SegmentItem([a, (cx - ux * gap, cy - uy * gap)], 2, color, dashed), 1)
            self.add(SegmentItem([(cx + ux * gap, cy + uy * gap), b], 2, color, dashed), 1)
        self.add(SwitchItem(cx, cy, sw.closed, planned, on, sw.id, pick, toggle), 2)

    def _draw_trafo3(self, t, ends, planned, on, s, show_lab, pick, result=False) -> tuple:
        """Trafo tiga belitan: simbol di titik berat pusat ketiga bus, satu kaki bersiku ke tiap bus (HV, MV, LV).
        Mengembalikan titik pusat simbol. `result`: label hasil menggantikan label MVA (digambar _draw_results)."""
        pal = theme.p
        cs = [(b.x + b.w / 2, b.y + BAR_H / 2) for b in ends]
        cx, cy = sum(c[0] for c in cs) / 3, sum(c[1] for c in cs) / 3
        used = set()  # arah datang kaki ke pusat simbol; label diletakkan di sisi yang bebas
        for b in ends:
            leg = _trafo3_leg(b, cx, cy)
            dx, dy = leg[-2][0] - cx, leg[-2][1] - cy
            used.add(("r" if dx > 0 else "l") if abs(dx) >= abs(dy) else ("b" if dy > 0 else "t"))
            if on:
                self.add(SegmentItem(leg, 9, pal["selection"], halo=True), 0.5)
            self.add(SegmentItem(leg, 3 if b.kv >= 275 else 2, kv_color(b.kv), planned), 1)
        self.add(Trafo3Item(cx, cy, tuple(kv_color(b.kv) for b in ends), planned, on, t.id, pick), 2)
        if not result and (show_lab or s):
            txt = MARK.get(s, "") + (f"{fm(t.mva_hv, 0)} MVA" if t.mva_hv else "MVA kosong")
            spots = {"r": (cx + 20, cy - 7, "left"), "b": (cx - 35, cy + 18, "center"), "t": (cx - 35, cy - 34, "center"),
                     "l": (cx - 92, cy - 7, "center")}
            x, y, al = spots[next((k for k in ("r", "b", "t", "l") if k not in used), "r")]
            self.add(TextItem(x, y, txt, "ink-muted", planned, 80 if al == "left" else 70, al), 1)
        return cx, cy

    # ---------------------------------------------------------------- label hasil aliran daya
    def _draw_results(self, ov, buses, pending, bounds, pick, pick_bus, is_sel, year) -> None:
        """Label hasil: aliran dan pembebanan pada saluran dan trafo, tegangan pada bus.

        Label lebih panjang daripada label biasa, sedangkan celah antarbus hanya 70 sampai 90 px, jadi posisinya dicari
        di antara beberapa calon dan dipilih yang tidak menimpa simbol, teks, atau label lain.
        """
        occ = Occupancy(self._scene)
        h = ChipItem.H_DEFAULT
        rt = self._rt
        for q in pending:
            tag, kind, e = q["tag"], q["kind"], q["e"]
            text, tone = _branch_label(tag, q["sev"], q["p0"], q["p1"])
            chip = ChipItem(0, 0, text, tone, False, q["on"], "tl", kind, e.id, pick, result=True)
            rt["branches"].append((chip, kind, e.id, q["sev"], q["p0"], q["p1"]))
            cx, cy, w = q["cx"], q["cy"], chip.w
            if kind == "line":
                if abs(q["p1"][1] - q["p0"][1]) < 1:  # segmen mendatar: di atas atau di bawah garis bila celah sempit
                    x = cx - w / 2
                    cands = [(x, cy - h / 2, False), (x, cy - h - 12, True), (x, cy + 12, True)]
                    for dx in (-24, 24, -48, 48, -12, 12, -36, 36, -60, 60):
                        cands += [(x + dx, cy - h - 12, True), (x + dx, cy + 12, True)]
                else:  # segmen tegak: pada garis di beberapa ketinggian, lalu di kiri atau kanannya
                    top, span = min(q["p0"][1], q["p1"][1]), abs(q["p1"][1] - q["p0"][1])
                    ys = [top + span * f - h / 2 for f in (0.32, 0.5, 0.68, 0.18, 0.82, 0.26, 0.38, 0.44, 0.56, 0.62, 0.74, 0.12, 0.88)]
                    cands = [(cx - w / 2, y, False) for y in ys] + [(cx + 10, y, True) for y in ys[:8]] + [(cx - 10 - w, y, True) for y in ys[:8]]
            else:
                if abs(q["p1"][0] - q["p0"][0]) < 1:  # trafo tegak: label di kanan atau kiri
                    cands = [(cx + 20, cy - h / 2, True), (cx - 20 - w, cy - h / 2, True), (cx + 20, cy - h / 2 + 24, True), (cx - 20 - w, cy - h / 2 + 24, True)]
                    for dy in (-24, 12, -12, 36, -36, 48, -48):
                        cands += [(cx + 20, cy - h / 2 + dy, True), (cx - 20 - w, cy - h / 2 + dy, True)]
                else:
                    cands = [(cx - w / 2, cy + 18, True), (cx - w / 2, cy - 18 - h, True), (cx - w / 2 + 30, cy + 18, True), (cx - w / 2 - 30, cy + 18, True)]
                    for dx in (30, -30, 15, -15, 45, -45, 60, -60, 75, -75):
                        cands += [(cx - w / 2 + dx, cy - 18 - h, True), (cx - w / 2 + dx, cy + 18, True)]
            x0, y0 = occ.place(cands, w, h, bounds)
            chip.setPos(x0, y0)
            chip.setToolTip(tag.tip)
            self.add(chip, 3)

        for b in buses:
            if b.cod > year:
                continue
            tag = ov.bus(b.id)
            if tag is None:
                rt["missing"].append(("bus", b.id))
                continue
            sv = self.state.sev.get(f"bus:{b.id}")
            status = worst(tag.status, sv if sv in ("alarm", "caution") else "ok")
            chip = ChipItem(0, 0, MARK.get(status, "") + tag.text, status_tone(status), False, is_sel("bus", b.id), "tl", "bus", b.id, pick_bus, result=True)
            rt["buses"].append((chip, b.id, sv))
            w = chip.w
            xs, last = [b.x], max(b.x, b.x + b.w - w)
            while xs[-1] + 6 <= last:
                xs.append(xs[-1] + 6)
            if xs[-1] < last:
                xs.append(last)
            above, below = b.y - h - 6, b.y + BAR_H + 6
            cands = [(x, above, True) for x in xs] + [(x, below, True) for x in xs]
            # bar yang penuh simbol: label boleh menjorok sedikit melewati ujung kanan bar
            ext = [last + d for d in range(6, 31, 6)]
            cands += [(x, above, True) for x in ext] + [(x, below, True) for x in ext]
            cands += [(b.x - w - 8, b.y - 1, True), (b.x + b.w + 8, b.y - 1, True)]
            cands += [(x, y, True) for y in (above - h - 6, below + h + 6) for x in (xs[0], xs[-1])]
            x0, y0 = occ.place(cands, w, h, bounds)
            chip.setPos(x0, y0)
            chip.setToolTip(tag.tip)
            self.add(chip, 3)

    # ---------------------------------------------------------------- retag hasil di tempat
    def retag(self, ov) -> bool:
        """Perbarui label hasil yang tercatat saat bangun ulang terakhir dengan overlay `ov` (jam lain dari hasil yang
        sama) tanpa membangun adegan: teks, nada, tooltip, warna saluran, dan status batang bus. Posisi label tetap;
        label tanpa nilai disembunyikan. False bila adegan belum punya label hasil untuk hasil ini, atau elemen yang
        tanpa nilai saat bangun ulang kini bernilai (tidak punya label): pemanggil lalu membangun ulang."""
        rt = self._rt
        if ov is None or rt is None or self._dirty:
            return False
        cls, res = rt["src"]  # dibandingkan dengan identitas: hasil berisi larik numpy
        if res is None or cls is not type(ov) or res is not getattr(ov, "result", None):
            return False
        # overlay LAZY_TIP: tooltip tidak dibentuk untuk ribuan label per jam, tetapi saat diminta (ChipItem.toolTip)
        lazy = getattr(ov, "LAZY_TIP", False)
        for kind, ident in rt["missing"]:
            found = (ov.bus(ident, False) if kind == "bus" else ov.branch(kind, ident, False)) if lazy else \
                (ov.bus(ident) if kind == "bus" else ov.branch(kind, ident))
            if found is not None:
                return False
        line_status: dict = {}  # status saluran berlabel, supaya tidak dihitung dua kali untuk warnanya
        bus_status: dict = {}  # status bus dari label bus, dipakai lagi untuk batang bus
        if lazy:  # satu jam deret waktu: (teks, status) tanpa Tag; tooltip dibentuk saat diminta (ChipItem.toolTip)
            dpi = _dpi()
            quick, tag_of = ov.branch_quick, ov.branch
            for chip, kind, ident, sev, _p0, _p1 in rt["branches"]:
                q = quick(kind, ident)
                if q is not None:
                    chip.retext(*_hour_label(q[0], q[1], sev), dpi)
                    chip._tip_fn = (tag_of, (kind, ident))
                if chip.isVisible() != (q is not None):
                    chip.setVisible(q is not None)
                if kind == "line":
                    line_status[ident] = None if q is None else q[1]
            quick, tag_of = ov.bus_quick, ov.bus
            for chip, ident, sv in rt["buses"]:
                q = quick(ident)
                if q is None:
                    bus_status[ident] = None
                    if chip.isVisible():
                        chip.setVisible(False)
                    continue
                bus_status[ident] = q[1]
                chip.retext(*_hour_label(q[0], q[1], sv), dpi)
                chip._tip_fn = (tag_of, (ident,))
                if not chip.isVisible():
                    chip.setVisible(True)
        else:
            for chip, kind, ident, sev, p0, p1 in rt["branches"]:
                tag = ov.branch(kind, ident)
                if tag is not None:
                    chip.retext(*_branch_label(tag, sev, p0, p1))
                    chip.setToolTip(tag.tip)
                chip.show_if(tag is not None)
                if kind == "line":
                    line_status[ident] = None if tag is None else tag.status
            for chip, ident, sv in rt["buses"]:
                tag = ov.bus(ident)
                if tag is not None:
                    status = worst(tag.status, sv if sv in ("alarm", "caution") else "ok")
                    chip.retext(MARK.get(status, "") + tag.text, status_tone(status))
                    chip.setToolTip(tag.tip)
                chip.show_if(tag is not None)
        for poly, base, ident in rt["lines"]:
            status = line_status[ident] if ident in line_status else ov.branch_status("line", ident)
            poly.set_color(result_line_color(status, base))
        for bar, ident, s0, name in rt["bars"]:
            s = _bus_sev(s0, bus_status[ident] if ident in bus_status else ov.bus_status(ident))
            bar.restate(MARK.get(s, "") + name, status_tone(s))
        return True

    # ---------------------------------------------------------------- geser bus
    def mousePressEvent(self, e):  # noqa: N802
        self._cand = None
        self._dragging = False
        if e.button() == Qt.MouseButton.LeftButton and self.state.tool == "select":
            for it in self.items(e.position().toPoint()):
                if isinstance(it, BusItem):
                    b = self.doc.net.bus(it.ident)
                    if b is not None:
                        self._cand = (b.id, self.mapToScene(e.position().toPoint()), b.x, b.y)
                    break
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._cand is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            bid, p0, ox, oy = self._cand
            cur = self.mapToScene(e.position().toPoint())
            dx, dy = cur.x() - p0.x(), cur.y() - p0.y()
            if self._dragging or math.hypot(dx, dy) * self.zoom() > 4:
                self._dragging = True
                xmax, ymax = move_limits(self.doc.net)
                self._override[bid] = (clamp(snap10(ox + dx), 0, xmax), clamp(snap10(oy + dy), 40, ymax))
                self.setCursor(Qt.CursorShape.SizeAllCursor)
                self.request_rebuild()
                e.accept()
                return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._dragging and self._cand is not None:
            bid = self._cand[0]
            x, y = self._override.get(bid, (None, None))
            self._cand, self._dragging = None, False
            self._override.clear()
            self.unsetCursor()
            if x is not None:
                self.doc.move_bus(bid, x, y)
            self.request_rebuild()
            e.accept()
            return
        self._cand = None
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):  # noqa: N802
        super().keyPressEvent(e)


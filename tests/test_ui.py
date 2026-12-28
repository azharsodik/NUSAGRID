"""Uji antarmuka Network tanpa layar: klik dan ketikan nyata dikirim ke widget, hasilnya dibaca dari model.

Dialog berkas dan kotak pesan diganti pada FileActions agar uji tidak menunggu pengguna.
"""
import json
import os

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QLabel
from PySide6.QtTest import QTest

from conftest import pump
from nusagrid.core.excel_io import import_workbook
from nusagrid.ui.canvas import PickItem
from nusagrid.ui.theme import theme

LEFT = Qt.MouseButton.LeftButton
NOMOD = Qt.KeyboardModifier.NoModifier


# ---------------------------------------------------------------- pembantu
def click(widget, pos=None):
    QTest.mouseClick(widget, LEFT, NOMOD, pos if pos is not None else QPoint())
    pump()


def key(widget, k, mod=NOMOD):
    QTest.keyClick(widget, k, mod)
    pump()


def scene_point(view, kind, ident):
    """Titik pada tampilan (koordinat viewport) di atas butir pilihan `kind`/`ident`."""
    pump()
    for it in view.scene().items():
        if isinstance(it, PickItem) and it.kind == kind and it.ident == ident:
            pt = it.path.pointAtPercent(0.5) if hasattr(it, "path") else it.sceneBoundingRect().center()
            pt = it.mapToScene(pt) if hasattr(it, "path") else pt
            return view.mapFromScene(pt)
    raise AssertionError(f"butir {kind}/{ident} tidak ada pada kanvas")


def click_item(view, kind, ident):
    click(view.viewport(), scene_point(view, kind, ident))


def empty_point(view, x, y):
    return view.mapFromScene(x, y)


def tree_index(win, kind, ident):
    tree = win.left.tree
    if not win.state.open[kind]:
        win.state.toggle_group(kind)
        pump()
    for r, row in enumerate(tree._model.rows):
        if row[0] != "group" and row[1] == kind and row[2].id == ident:
            idx = tree._model.index(r, 0)
            tree.scrollTo(idx)
            pump()
            return idx
    raise AssertionError(f"baris pohon {kind}/{ident} tidak ada")


def click_tree(win, kind, ident):
    idx = tree_index(win, kind, ident)
    click(win.left.tree.viewport(), win.left.tree.visualRect(idx).center())


def typed(inp, text):
    inp.setFocus()
    pump()
    inp.selectAll()
    QTest.keyClicks(inp, text)
    key(inp, Qt.Key.Key_Return)


def issue_counts(win):
    out = {}
    for i in win.state.issues:
        out[i.rule] = out.get(i.rule, 0) + 1
    return out


# ---------------------------------------------------------------- keadaan awal dan tampilan
def test_startup_state(win):
    st, doc = win.state, win.doc
    assert doc.is_sample and doc.selection is None and doc.year == 2026
    assert st.view == "skema" and st.tool == "select"
    assert win.stack.currentIndex() == 0
    assert win.status.saved == "Belum disimpan"
    assert issue_counts(win) == {"V08": 1, "V09": 2, "V12": 1}
    n_e, n_w, _ = st.counts()
    assert (n_e, n_w) == (0, 1)
    assert not win.toolbar.undo.isEnabled() and not win.toolbar.redo.isEnabled()


@pytest.mark.parametrize("view,index", [("geo", 1), ("tabel", 2), ("skema", 0)])
def test_view_buttons_switch_panes(win, view, index):
    click(win.toolbar.views._btns[view])
    assert win.state.view == view
    assert win.stack.currentIndex() == index
    assert not win.grab().isNull()


def test_tools_limited_outside_schematic(win):
    win.state.set_view("geo")
    pump()
    win.state.request_tool("line")
    assert win.state.tool == "select"
    assert "tampilan Skematik" in win.doc.message
    assert win.left.tool_btns["line"].off
    win.state.request_tool("bus")
    assert win.state.tool == "bus"


# ---------------------------------------------------------------- pemilihan dari tiga sumber
def test_select_from_tree(win):
    click_tree(win, "bus", "sgg")
    assert win.doc.selection == ("bus", "sgg")
    assert win.right.prop._refs["title"]._text == "Bus SGG"


def test_select_from_diagram_and_deselect_on_empty(win):
    click_item(win.diagram.view, "bus", "pnk")
    assert win.doc.selection == ("bus", "pnk")
    click(win.diagram.view.viewport(), empty_point(win.diagram.view, 560, 560))
    assert win.doc.selection is None


def test_select_line_from_diagram(win):
    click_item(win.diagram.view, "line", "L-03")
    assert win.doc.selection == ("line", "L-03")


def test_select_from_table_and_header_sort(win):
    click(win.toolbar.views._btns["tabel"])
    table = win.table.table
    first = table._model.rows[0].id
    click(table.viewport(), table.visualRect(table._model.index(0, 0)).center())
    assert win.doc.selection == ("bus", first)
    header = table.horizontalHeader()
    x = header.sectionViewportPosition(1) + 10
    click(header.viewport(), QPoint(x, 10))
    assert win.state.sort_key == "nm" and win.state.sort_dir == 1
    names = [e.nm for e in table._model.rows]
    assert names == sorted(names)
    click(header.viewport(), QPoint(x, 10))
    assert win.state.sort_dir == -1
    assert [e.nm for e in table._model.rows] == sorted(names, reverse=True)


def test_table_tabs_switch_kind(win):
    click(win.toolbar.views._btns["tabel"])
    win.state.set_table("trafo")
    pump()
    assert win.table.table._model.kind == "trafo"
    assert len(win.table.table._model.rows) == 2



def test_table_tabs_and_tree_show_switch_and_trafo3(win):
    """Tab tabel data Trafo 3 belitan dan Saklar selalu ada dan muat pada lebar terkecil; pohon model memuat
    grupnya bila model punya. Chip Status pada panel properti membuka saklar."""
    from nusagrid.ui.main_window import MIN_H, MIN_W

    click(win.toolbar.views._btns["tabel"])
    win.resize(MIN_W, MIN_H)
    pump()
    tabs = win.table.tabs
    assert [k for k, _ in tabs._tabs] == ["bus", "line", "trafo", "trafo3", "gen", "load", "cap", "switch"]
    tabs._layout()
    assert max(r.right() for r in tabs._rects.values()) <= tabs.width(), "tab tabel data terpotong pada lebar terkecil"
    assert tabs._shown["trafo3"] == "Trafo 3 belitan"  # tanpa jumlah baris bila tidak muat
    win.resize(1600, 900)
    pump()
    tabs._layout()
    assert tabs._shown["trafo3"] == "Trafo 3 belitan (0)"  # lebar cukup: jumlah baris tampil
    win.resize(MIN_W, MIN_H)
    pump()
    win.state.set_table("switch")
    pump()
    assert win.table.table._model.kind == "switch" and win.table.table._model.rows == []
    t3 = win.doc.create_trafo3("sg2", "sgk", "smb")
    s = win.doc.create_switch("pnk", "sgk")
    pump()
    assert [r.id for r in win.table.table._model.rows] == [s]
    win.state.set_table("trafo3")
    pump()
    assert [r.id for r in win.table.table._model.rows] == [t3]
    assert dict(tabs._tabs)["switch"] == "Saklar (1)"
    for kind in ("trafo3", "switch"):
        if not win.state.open[kind]:
            win.state.toggle_group(kind)
    pump()
    click_tree(win, "switch", s)
    assert win.doc.selection == ("switch", s)
    pump()
    chips = win.right.prop._refs["chips"]["closed"]
    assert [c.accessibleName() for c in chips] == ["Tertutup", "Terbuka"]
    click(chips[1])
    assert win.doc.net.get("switch", s).closed is False
    click_tree(win, "trafo3", t3)
    assert win.doc.selection == ("trafo3", t3)

# ---------------------------------------------------------------- penyuntingan
def test_edit_name_commits_once_and_undoes(win):
    click_tree(win, "bus", "sgg")
    n_hist = len(win.doc.past)
    inp = win.right.prop._refs["inputs"]["nm"]
    typed(inp, "GI Sanggau Baru")
    assert win.doc.net.get("bus", "sgg").nm == "GI Sanggau Baru"
    assert len(win.doc.past) == n_hist + 1
    assert inp.text() == "GI Sanggau Baru"
    assert any(r[2].text == "GI Sanggau Baru" for r in win.left.tree._model.rows if r[0] != "group")
    win.doc.undo()
    pump()
    assert win.doc.net.get("bus", "sgg").nm == "GI Sanggau"
    assert win.right.prop._refs["inputs"]["nm"].text() == "GI Sanggau"


def test_focus_out_without_change_adds_no_history(win):
    click_tree(win, "bus", "sgg")
    n_hist = len(win.doc.past)
    inp = win.right.prop._refs["inputs"]["nm"]
    inp.setFocus()
    pump()
    key(inp, Qt.Key.Key_Return)
    inp.clearFocus()
    pump()
    assert len(win.doc.past) == n_hist


def test_numeric_field_is_formatted_from_model(win):
    click_tree(win, "bus", "sgg")
    inp = win.right.prop._refs["inputs"]["cod"]
    typed(inp, "2013")
    assert win.doc.net.get("bus", "sgg").cod == 2013
    assert inp.text() == "2013"


def test_invalid_number_is_rejected(win):
    click_tree(win, "bus", "sgg")
    n_hist = len(win.doc.past)
    before = win.doc.net.get("bus", "sgg").cod
    inp = win.right.prop._refs["inputs"]["cod"]
    typed(inp, "abc")
    assert win.doc.net.get("bus", "sgg").cod == before
    assert len(win.doc.past) == n_hist
    assert inp.text() == str(before)


def test_chip_changes_voltage_and_undo(win):
    click_tree(win, "bus", "sgg")
    chips = win.right.prop._refs["chips"]
    group = next(k for k in chips if len(chips[k]) == 5)  # KVS kini memuat 500 kV sebagai saran
    click(chips[group][3])  # 70 kV
    assert win.doc.net.get("bus", "sgg").kv == 70
    win.doc.undo()
    pump()
    assert win.doc.net.get("bus", "sgg").kv == 150


def test_related_row_navigates(win):
    click_tree(win, "bus", "sgg")
    row = win.right.prop._refs["related"][0]
    click(row, QPoint(20, 10))
    assert win.doc.selection[0] in ("line", "trafo") and win.doc.selection[1] == "L-03"


def test_delete_button_and_undo(win):
    click_tree(win, "load", "D-01")
    n = len(win.doc.net.loads)
    click(win.right.prop._refs["delete"])
    assert len(win.doc.net.loads) == n - 1 and win.doc.selection is None
    click(win.toolbar.undo)
    assert len(win.doc.net.loads) == n


def test_delete_bus_removes_attached_elements(win):
    click_tree(win, "bus", "ktp")
    click(win.right.prop._refs["delete"])
    net = win.doc.net
    assert net.get("bus", "ktp") is None
    assert all("ktp" not in (ln.a, ln.b) for ln in net.lines)
    assert all(g.bus != "ktp" for g in net.gens)
    win.doc.undo()
    assert win.doc.net.get("bus", "ktp") is not None


# ---------------------------------------------------------------- alat gambar
def test_keyboard_shortcuts_and_escape(win):
    key(win, Qt.Key.Key_L)
    assert win.state.tool == "line"
    key(win, Qt.Key.Key_Escape)
    assert win.state.tool == "select"
    key(win, Qt.Key.Key_B)
    assert win.state.tool == "bus"
    click(win.left.tool_btns["select"])
    assert win.state.tool == "select"


def test_draw_line_between_two_buses(win):
    net = win.doc.net
    pairs = {(ln.a, ln.b) for ln in net.lines} | {(ln.b, ln.a) for ln in net.lines}
    a, b = next((x.id, y.id) for x in net.buses for y in net.buses if x.id != y.id and (x.id, y.id) not in pairs and x.kv == y.kv == 150)
    n = len(net.lines)
    click(win.left.tool_btns["line"])
    click_item(win.diagram.view, "bus", a)
    assert win.state.pend == a
    click_item(win.diagram.view, "bus", b)
    assert len(win.doc.net.lines) == n + 1
    assert win.state.tool == "select" and win.state.pend is None
    assert win.doc.past[-1].txt.startswith("Tambah saluran")


def test_line_tool_cancels_when_same_bus_clicked_twice(win):
    click(win.left.tool_btns["line"])
    click_item(win.diagram.view, "bus", "pnk")
    click_item(win.diagram.view, "bus", "pnk")
    assert win.state.pend is None and len(win.doc.net.lines) == 8


def test_draw_transformer(win):
    n = len(win.doc.net.trafos)
    click(win.left.tool_btns["trafo"])
    click_item(win.diagram.view, "bus", "sgg")
    click_item(win.diagram.view, "bus", "ses")
    assert len(win.doc.net.trafos) == n + 1


def _items(view, cls, kind=None, ident=None):
    pump()
    return [it for it in view.scene().items() if isinstance(it, cls) and (kind is None or it.kind == kind) and (ident is None or it.ident == ident)]


def _pending_buses(win):
    from nusagrid.ui.canvas import BusItem

    return {it.ident for it in _items(win.diagram.view, BusItem) if it.pending}


def test_alat_trafo3_tiga_klik(win):
    st, doc, view = win.state, win.doc, win.diagram.view
    n, n_hist = len(doc.net.trafo3s), len(doc.past)
    click(win.left.tool_btns["trafo3"])
    assert st.tool == "trafo3" and "Klik bus HV, lalu MV, lalu LV." in doc.message
    click_item(view, "bus", "sg2")
    assert st.pend == ("sg2",) and "Klik bus MV" in doc.message
    assert win.diagram.hint.pend.text() == doc.message and _pending_buses(win) == {"sg2"}
    click_item(view, "bus", "sgk")
    assert st.pend == ("sg2", "sgk") and "Klik bus LV" in doc.message
    assert win.diagram.hint.pend.text() == doc.message and _pending_buses(win) == {"sg2", "sgk"}
    assert len(doc.net.trafo3s) == n
    click_item(view, "bus", "smb")
    t = doc.net.trafo3s[-1]
    assert len(doc.net.trafo3s) == n + 1 and (t.hv, t.mv, t.lv) == ("sg2", "sgk", "smb")
    assert len(doc.past) == n_hist + 1
    assert st.tool == "select" and st.pend is None and doc.selection == ("trafo3", t.id)
    # bus yang sudah dipilih diklik lagi: pemilihan batal, tidak ada trafo baru
    key(win, Qt.Key.Key_R)
    assert st.tool == "trafo3"
    click_item(view, "bus", "sg2")
    click_item(view, "bus", "sgk")
    click_item(view, "bus", "sgk")
    assert st.pend is None and "dibatalkan" in doc.message and len(doc.net.trafo3s) == n + 1


def test_alat_saklar_dua_klik(win):
    st, doc, view = win.state, win.doc, win.diagram.view
    n_hist = len(doc.past)
    key(win, Qt.Key.Key_S)
    assert st.tool == "switch" and "Klik dua bus yang dihubungkan saklar." in doc.message
    click_item(view, "bus", "ktp")
    assert st.pend == "ktp" and _pending_buses(win) == {"ktp"} and "Klik bus tujuan" in win.diagram.hint.pend.text()
    click_item(view, "bus", "ptb")
    s = doc.net.switches[-1]
    assert (s.a, s.b, s.et, s.closed) == ("ktp", "ptb", "bb", True)
    assert len(doc.net.switches) == 1 and len(doc.past) == n_hist + 1
    assert st.tool == "select" and st.pend is None and doc.selection == ("switch", s.id)


def test_klik_ganda_saklar_mengubah_status(win):
    from nusagrid.ui.canvas import SwitchItem

    doc, view = win.doc, win.diagram.view
    s = doc.create_switch("ktp", "ptb")
    n_hist = len(doc.past)
    (item,) = _items(view, SwitchItem, "switch", s)
    assert item.closed
    QTest.mouseDClick(view.viewport(), LEFT, NOMOD, scene_point(view, "switch", s))
    pump()
    assert doc.net.get("switch", s).closed is False
    assert len(doc.past) == n_hist + 1 and "terbuka" in doc.past[-1].txt
    (item,) = _items(view, SwitchItem, "switch", s)
    assert not item.closed
    doc.undo()
    assert doc.net.get("switch", s).closed is True


def test_skematik_menggambar_trafo3_dan_saklar(win):
    import math

    from nusagrid.core.constants import BAR_H
    from nusagrid.core.model import Switch
    from nusagrid.ui.canvas import PolyItem, SegmentItem, SwitchItem, Trafo3Item

    doc, view = win.doc, win.diagram.view
    t3 = doc.create_trafo3("sg2", "sgk", "smb")
    sb = doc.create_switch("ktp", "ptb")
    net = doc.net.clone()
    net.switches.append(Switch("S-09", "PMT L-06 di KTP", "ktp", "L-06", "bc", False, 2010))
    doc.replace_model(net, "uji")
    pump()
    bm = doc.net.bus_map()

    # trafo 3 belitan: satu simbol di titik berat ketiga bus, satu kaki ke tiap bus
    (it,) = _items(view, Trafo3Item, "trafo3", t3)
    cs = [(bm[i].x + bm[i].w / 2, bm[i].y + BAR_H / 2) for i in ("sg2", "sgk", "smb")]
    gx, gy = sum(c[0] for c in cs) / 3, sum(c[1] for c in cs) / 3
    c = it.sceneBoundingRect().center()
    assert abs(c.x() - gx) < 1e-6 and abs(c.y() - gy) < 1e-6
    legs = [s for s in _items(view, SegmentItem) if math.hypot(s.pts[-1][0] - gx, s.pts[-1][1] - gy) < 1e-6]
    for i in ("sg2", "sgk", "smb"):
        b = bm[i]
        assert any(b.x - 0.5 <= s.pts[0][0] <= b.x + b.w + 0.5 and b.y - 0.5 <= s.pts[0][1] <= b.y + BAR_H + 0.5 for s in legs), i
    assert not it.selected

    # saklar bus-bus: di tengah sambungan kedua bus
    (sw,) = _items(view, SwitchItem, "switch", sb)
    c = sw.sceneBoundingRect().center()
    x1, x2 = bm["ktp"].x + bm["ktp"].w, bm["ptb"].x
    assert abs(c.x() - (x1 + x2) / 2) < 1e-6 and abs(c.y() - (bm["ktp"].y + BAR_H / 2)) < 1e-6
    assert sw.closed and not sw.selected

    # saklar bus-cabang terbuka: dekat ujung L-06 pada KTP, kosong, dan L-06 digambar putus-putus
    (bc,) = _items(view, SwitchItem, "switch", "S-09")
    (ln,) = _items(view, PolyItem, "line", "L-06")
    end = ln.pts[-1] if bm["pnk"].y < bm["ktp"].y else ln.pts[0]  # titik pada KTP
    other = ln.pts[0] if end is ln.pts[-1] else ln.pts[-1]
    c = bc.sceneBoundingRect().center()
    assert abs(end[1] - bm["ktp"].y) < 1e-6
    assert math.hypot(c.x() - end[0], c.y() - end[1]) <= 25
    assert math.hypot(c.x() - end[0], c.y() - end[1]) < math.hypot(c.x() - other[0], c.y() - other[1])
    assert not bc.closed and ln.dashed
    (l1,) = _items(view, PolyItem, "line", "L-01")
    assert not l1.dashed

    # item terpilih ditandai
    doc.select("trafo3", t3)
    (it,) = _items(view, Trafo3Item, "trafo3", t3)
    assert it.selected
    doc.select("switch", sb)
    (sw,) = _items(view, SwitchItem, "switch", sb)
    assert sw.selected
    click_item(view, "trafo3", t3)
    assert doc.selection == ("trafo3", t3)


def test_peta_menggambar_trafo3_dan_saklar(win):
    from nusagrid.core.model import Bus
    from nusagrid.ui.canvas import PolyItem

    doc, view = win.doc, win.map.view
    win.state.set_view("geo")
    t_far = doc.create_trafo3("sg2", "se1", "smb")  # tiga GI: dua sambungan dari GI sisi HV
    s_far = doc.create_switch("pnk", "sgk")  # dua GI: satu sambungan
    s_near = doc.create_switch("sg2", "sgk")  # satu GI: tanpa garis
    net = doc.net.clone()
    net.buses.append(Bus("sgx", "GI Singkawang 20 kV", 20, "PQ", 2018, 300, 280, 90, "sgk", 0.91, 108.99))
    doc.replace_model(net, "uji")
    t_near = doc.create_trafo3("sg2", "sgk", "sgx")
    pump()
    assert len(_items(view, PolyItem, "trafo3", t_far)) == 2
    assert len(_items(view, PolyItem, "switch", s_far)) == 1
    assert _items(view, PolyItem, "switch", s_near) == []
    assert _items(view, PolyItem, "trafo3", t_near) == []
    doc.select("trafo3", t_far)
    assert all(it.selected for it in _items(view, PolyItem, "trafo3", t_far))


@pytest.mark.parametrize("tool,attr", [("gen", "gens"), ("load", "loads"), ("bess", "gens"), ("cap", "caps")])
def test_attach_elements_to_bus(win, tool, attr):
    n = len(getattr(win.doc.net, attr))
    click(win.left.tool_btns[tool])
    click_item(win.diagram.view, "bus", "ptb")
    assert len(getattr(win.doc.net, attr)) == n + 1
    assert win.state.tool == "select"


def test_place_bus_on_diagram_canvas(win):
    n = len(win.doc.net.buses)
    click(win.left.tool_btns["bus"])
    click(win.diagram.view.viewport(), empty_point(win.diagram.view, 600, 590))
    assert len(win.doc.net.buses) == n + 1
    new = win.doc.net.buses[-1]
    assert new.x % 10 == 0 and new.y % 10 == 0, "posisi mengikuti kisi 10 px"
    assert 20 <= new.x <= 780 and 60 <= new.y
    assert win.doc.selection == ("bus", new.id)
    assert len(win.doc.past) == 1 and win.doc.past[0].txt.startswith("Tambah bus")


def test_place_bus_on_map(win):
    win.state.set_view("geo")
    pump()
    n = len(win.doc.net.buses)
    click(win.left.tool_btns["bus"])
    click(win.map.view.viewport(), QPoint(660, 380))
    assert len(win.doc.net.buses) == n + 1


# ---------------------------------------------------------------- varian, validasi, riwayat
def test_variant_buttons_change_year_and_validation(win):
    click(win.toolbar.variants._btns["2030"])
    assert win.doc.year == 2030
    assert issue_counts(win) == {"V08": 1, "V09": 1, "V12": 1}
    click(win.toolbar.variants._btns["2035"])
    assert issue_counts(win) == {"V08": 1}
    click(win.toolbar.variants._btns["2026"])
    assert issue_counts(win) == {"V08": 1, "V09": 2, "V12": 1}
    assert win.left.tree._model.rowCount() > 0


def test_validation_tab_filters(win):
    from nusagrid.ui.right_panel import IssueRow

    win.state.set_rtab("val")
    pump()
    page = win.right.val
    assert page.pills["all"][0].isChecked()
    assert page.pills["all"][0].accessibleName() == "Semua 4"
    assert len(page.scroll.body.findChildren(IssueRow)) == 4
    click(page.pills["caution"][0])
    assert win.state.vfilter == "caution"
    assert page.pills["caution"][0].isChecked() and not page.pills["all"][0].isChecked()
    assert len(page.scroll.body.findChildren(IssueRow)) == 1
    click(page.pills["alarm"][0])
    assert len(page.scroll.body.findChildren(IssueRow)) == 0
    click(page.pills["all"][0])
    assert len(page.scroll.body.findChildren(IssueRow)) == 4


def test_validation_issue_click_selects_target(win):
    from nusagrid.ui.right_panel import IssueHead

    win.state.set_rtab("val")
    pump()
    heads = win.right.val.scroll.body.findChildren(IssueHead)
    target = next(i for i in win.state.issues if i.id and win.doc.net.get(i.k, i.id) is not None)
    idx = [i for i in win.state.issues].index(target)
    click(heads[idx], QPoint(30, 10))
    assert win.doc.selection == (target.k, target.id)
    assert win.state.rtab == "prop", "memilih elemen membawa panel kembali ke Properti"


def test_validation_fix_button_repairs_new_line(win):
    from nusagrid.ui.widgets import TextButton

    click(win.left.tool_btns["line"])
    click_item(win.diagram.view, "bus", "ptb")
    click_item(win.diagram.view, "bus", "ktp")
    new_line = win.doc.net.lines[-1].id
    before = [i for i in win.state.issues if i.id == new_line and i.fix is not None]
    assert before, "saluran tanpa impedansi harus muncul pada validasi dengan tombol perbaikan"
    win.state.set_rtab("val")
    pump()
    buttons = [b for b in win.right.val.scroll.body.findChildren(TextButton) if b.accessibleName().startswith("Perbaiki:")]
    assert buttons
    n_hist = len(win.doc.past)
    click(buttons[0])
    assert len(win.doc.past) == n_hist + 1
    assert win.doc.past[-1].txt.startswith("Perbaiki:")
    line = win.doc.net.get("line", new_line)
    assert line.r is not None and line.x is not None


def test_run_validation_button_posts_message(win):
    win.state.set_rtab("val")
    pump()
    click(win.right.val.run)
    assert win.doc.message.startswith("Validasi dijalankan")


def test_history_tab_lists_actions_and_undo_redo(win):
    click_tree(win, "load", "D-01")
    click(win.right.prop._refs["delete"])
    win.state.set_rtab("hist")
    pump()
    hist = win.right.hist
    assert hist.count.text() == "1 tindakan"
    click(hist.undo)
    assert win.doc.future and not win.doc.past
    click(hist.redo)
    assert win.doc.past and not win.doc.future


def test_ctrl_z_and_ctrl_y(win):
    click_tree(win, "load", "D-01")
    click(win.right.prop._refs["delete"])
    key(win, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert win.doc.net.get("load", "D-01") is not None
    key(win, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert win.doc.net.get("load", "D-01") is None


# ---------------------------------------------------------------- papan ketik dan pencarian
def test_typing_in_search_box_does_not_trigger_shortcuts(win):
    click_tree(win, "load", "D-01")
    box = win.left.search
    box.setFocus()
    pump()
    QTest.keyClicks(box, "bgld")
    assert box.text() == "bgld"
    assert win.state.tool == "select"
    key(box, Qt.Key.Key_Backspace)
    assert box.text() == "bgl"
    assert win.doc.net.get("load", "D-01") is not None


def test_backspace_in_property_field_does_not_delete_element(win):
    click_tree(win, "bus", "sgg")
    inp = win.right.prop._refs["inputs"]["nm"]
    inp.setFocus()
    pump()
    key(inp, Qt.Key.Key_Backspace)
    assert win.doc.net.get("bus", "sgg") is not None


def test_tree_search_filters_rows(win):
    win.left.search.setText("sanggau")
    pump()
    leaves = [r for r in win.left.tree._model.rows if r[0] != "group"]
    assert leaves and all("sanggau" in (r[2].text + r[2].tag).lower() for r in leaves)
    win.left.search.setText("")
    pump()
    assert len([r for r in win.left.tree._model.rows if r[0] != "group"]) > len(leaves)


def test_tree_group_toggle(win):
    rows = win.left.tree._model.rows
    first_group = next(i for i, r in enumerate(rows) if r[0] == "group")
    n = len(rows)
    idx = win.left.tree._model.index(first_group, 0)
    click(win.left.tree.viewport(), win.left.tree.visualRect(idx).center())
    assert len(win.left.tree._model.rows) < n


# ---------------------------------------------------------------- tabel: sunting sel
def test_table_cell_edit_updates_model(win):
    click(win.toolbar.views._btns["tabel"])
    table = win.table.table
    col = next(i for i, c in enumerate(table._model.cols) if c.key == "cod")
    idx = table._model.index(0, col)
    ident = table._model.rows[0].id
    table.setCurrentIndex(idx)
    table.edit(idx)
    pump()
    editor = table.indexWidget(idx) or table.findChild(type(win.left.search))
    assert editor is not None
    editor.selectAll()
    QTest.keyClicks(editor, "2031")
    key(editor, Qt.Key.Key_Return)
    assert win.doc.net.get("bus", ident).cod == 2031


def test_table_columns_fit_sample_content(win):
    """Kepala kolom (dengan penanda urut) dan isi terlebar pada data contoh harus muat tanpa terpotong.

    Regresi: kolom km, MVA, dan COD pada Saluran, Vk dan COD pada Trafo, serta COD pada Pembangkit
    sempat tampil "13..." dan "20..." karena lebar rancangan dihitung dengan huruf pengganti.
    Teks isian berjarak 8 px (sel) + 7 px (padding 6 px dan garis tepi 1 px) dari tepi kolom.
    Ini menjaga lebar rancangan; penyusutan pada jendela sempit diuji terpisah.
    """
    from nusagrid.core.viewmodel import COLS, Ctx, cell_text
    from nusagrid.ui.datatable import CELL_PAD, INPUT_PAD, head_font
    from nusagrid.ui.resources import mono, sans
    from nusagrid.ui.widgets import tw

    num_font, txt_font = mono(12.5, 500), sans(12.5, 500)
    net = win.doc.net
    tight = []
    for kind, cols in COLS.items():
        for c in cols:
            if not c.width:
                continue
            need = tw(head_font(), (c.header + " ▲").upper()) + 2 * CELL_PAD
            if c.t != "st":
                pad = 2 * (CELL_PAD + INPUT_PAD) if c.t == "inn" else 2 * CELL_PAD
                font = num_font if c.t in ("inn", "n") else txt_font
                for year in (2026, 2030, 2035):
                    ctx = Ctx(net, year)
                    for e in net.collection(kind):
                        need = max(need, tw(font, cell_text(kind, c, e, ctx)) + pad)
            if need > c.width:
                tight.append(f"{kind}.{c.key}: lebar {c.width}, butuh {need:.1f}")
    assert not tight, "; ".join(tight)


def test_table_shrinks_columns_instead_of_scrolling_at_laptop_width(win):
    """Pada lebar jendela 1280 px (layar 1920 px dengan penskalaan Windows 150 persen) tabel tidak menggulir.

    Regresi: melebarkan kolom agar isi tidak terpotong sempat membuat tabel Saluran menggulir 18 px.
    Kolom tetap boleh menyusut sampai batas minimumnya; pada jendela lebar, lebar rancangan dipakai utuh.
    """
    from nusagrid.ui.state import TABLE_KINDS

    click(win.toolbar.views._btns["tabel"])
    table = win.table.table
    win.resize(1280, 800)
    pump()
    for kind in TABLE_KINDS:
        win.state.set_table(kind)
        pump()
        assert table.horizontalScrollBar().maximum() == 0, f"{kind}: menggulir pada 1280 px"
        for i, c in enumerate(table._model.cols):
            if c.width:
                assert table._min_w[i] <= table.columnWidth(i) <= c.width, f"{kind}.{c.key}"
    win.resize(1440, 900)
    pump()
    for kind in TABLE_KINDS:
        win.state.set_table(kind)
        pump()
        for i, c in enumerate(table._model.cols):
            if c.width:
                assert table.columnWidth(i) == c.width, f"{kind}.{c.key}: lebar rancangan harus utuh pada 1440 px"


def test_numeric_cells_shrink_font_instead_of_truncating(win):
    """Angka yang tidak muat dikecilkan hurufnya; memotongnya ("133,8" jadi "13...") menyesatkan."""
    from nusagrid.ui.datatable import numeric_font
    from nusagrid.ui.resources import mono
    from nusagrid.ui.widgets import tw

    ref = tw(mono(12.5, 500), "133,8")
    assert tw(numeric_font("133,8", ref + 1), "133,8") == pytest.approx(ref)  # muat: huruf normal
    assert tw(numeric_font("133,8", ref - 3), "133,8") <= ref - 3  # kurang sedikit: dikecilkan
    assert tw(numeric_font("133,8", 5), "133,8") < ref  # tidak ada ruang: huruf terkecil (lalu dipotong)


# ---------------------------------------------------------------- popover impor dan ekspor
def test_export_popover_opens_and_closes(win):
    click(win.toolbar.btn_export)
    assert win.state.popup == "exp" and win.popover.isVisible()
    key(win, Qt.Key.Key_Escape)
    assert win.state.popup is None and not win.popover.isVisible()


def test_popover_switch_import_to_export_keeps_full_height(win):
    """Mengganti popup Impor dengan Ekspor saat masih terbuka: semua baris harus tetap tertata.

    Regresi: anak yang ditambahkan ke induk yang terlihat dianggap kosong oleh tata letak sampai
    putaran event berikutnya, sehingga tinggi popup terkunci pada tinggi judul saja.
    """
    pop = win.popover
    click(win.toolbar.btn_import)
    assert win.state.popup == "imp" and pop.isVisible()
    full_height = pop.height()
    click(win.toolbar.btn_export)
    pump()
    assert win.state.popup == "exp" and pop.title.text() == "Ekspor jaringan"
    assert pop.height() == full_height + 3 * 46 and full_height > 200  # Ekspor tiga baris lebih banyak dari Impor
    tops = [r.geometry().top() for r in pop._rows]
    assert len(tops) == 11
    assert tops == sorted(tops) and len(set(tops)) == 11
    assert all(r.height() == 46 and r.isVisible() for r in pop._rows)
    assert pop._rows[-1].geometry().bottom() < pop.height()
    # Ganti lagi ke Impor, lalu tutup dengan Escape.
    click(win.toolbar.btn_import)
    assert win.state.popup == "imp" and pop.height() == full_height
    key(win, Qt.Key.Key_Escape)
    assert not pop.isVisible()


def test_unavailable_import_row_posts_message(win):
    win.files.do_import(3)
    assert "belum tersedia" in win.doc.message


def test_popover_pick_exports_xlsx(win, tmp_path, monkeypatch):
    target = str(tmp_path / "keluaran.xlsx")
    monkeypatch.setattr(win.files, "ask_path_save", lambda *a, **k: target)
    click(win.toolbar.btn_export)
    win.popover.picked.emit("exp", 0)
    pump()
    assert os.path.isfile(target) and os.path.getsize(target) > 1000
    assert win.state.popup is None


# ---------------------------------------------------------------- berkas
def test_save_marks_clean_and_status_shows_time(win, tmp_path):
    click_tree(win, "bus", "sgg")
    typed(win.right.prop._refs["inputs"]["nm"], "GI Sanggau 2")
    assert win.doc.dirty
    pump()
    assert "ada perubahan" not in win.status.saved
    path = str(tmp_path / "model.xlsx")
    assert win.files.save_to(path)
    pump()
    assert not win.doc.dirty and win.doc.path == path and win.doc.saved_at
    assert win.status.saved.startswith("Disimpan ")
    typed(win.right.prop._refs["inputs"]["nm"], "GI Sanggau 3")
    pump()
    assert win.status.saved.endswith("(ada perubahan)")


def test_save_import_round_trip(win, tmp_path):
    path = str(tmp_path / "bulat.xlsx")
    win.files.export_xlsx_to(path)
    ref = import_workbook(path)
    assert ref.ok
    click_tree(win, "bus", "sgg")
    typed(win.right.prop._refs["inputs"]["nm"], "Diubah")
    assert win.files.import_paths([path])
    pump()
    assert win.doc.net.get("bus", "sgg").nm == "GI Sanggau"
    assert not win.doc.is_sample
    win.doc.undo()
    assert win.doc.net.get("bus", "sgg").nm == "Diubah"


def test_import_rejects_wrong_extension(win, tmp_path, monkeypatch):
    warned = []
    monkeypatch.setattr(win.files, "warn", lambda *a, **k: warned.append(a))
    other = tmp_path / "x.txt"
    other.write_text("bukan templat")
    assert not win.files.import_paths([str(other)])
    assert warned and "dibatalkan" in win.doc.message


def test_import_garbage_workbook_fails_cleanly(win, tmp_path, monkeypatch):
    warned = []
    monkeypatch.setattr(win.files, "warn", lambda *a, **k: warned.append(a))
    bad = tmp_path / "rusak.xlsx"
    bad.write_bytes(b"ini bukan berkas zip")
    n = len(win.doc.net.buses)
    assert not win.files.import_paths([str(bad)])
    assert warned and len(win.doc.net.buses) == n


def test_export_csv_geojson_svg_pdf(win, tmp_path):
    folder = tmp_path / "csv"
    folder.mkdir()
    assert win.files.export_csv_to(str(folder))
    assert len(list(folder.glob("*.csv"))) >= 5

    gj = tmp_path / "jaringan.geojson"
    assert win.files.export_geojson_to(str(gj))
    data = json.loads(gj.read_text(encoding="utf-8"))
    assert data["type"] == "FeatureCollection" and len(data["features"]) >= 10

    svg = tmp_path / "diagram.svg"
    assert win.files.export_svg_to(str(svg))
    assert "<svg" in svg.read_text(encoding="utf-8")[:600]

    pdf = tmp_path / "validasi.pdf"
    assert win.files.export_pdf_to(str(pdf))
    assert pdf.read_bytes()[:5] == b"%PDF-"


def test_export_to_unwritable_path_reports_failure(win, tmp_path, monkeypatch):
    warned = []
    monkeypatch.setattr(win.files, "warn", lambda *a, **k: warned.append(a))
    assert not win.files.export_xlsx_to(str(tmp_path / "tidak-ada" / "x.xlsx"))
    assert warned


# ---------------------------------------------------------------- tema
def test_theme_toggle_repaints_everything(win):
    light = win.grab().toImage().pixelColor(700, 500).name()
    click(win.toolbar.theme_btn)
    assert theme.name == "dark"
    dark = win.grab().toImage().pixelColor(700, 500).name()
    assert light != dark
    click(win.toolbar.theme_btn)
    assert theme.name == "light"
    assert win.grab().toImage().pixelColor(700, 500).name() == light


def test_dark_theme_renders_every_view(win):
    theme.set("dark")
    for v in ("skema", "geo", "tabel"):
        win.state.set_view(v)
        pump()
        assert not win.grab().isNull()


# ---------------------------------------------------------------- zoom dan lapisan
def test_zoom_buttons_and_wheel_limits(win):
    click(win.diagram.zoom_in)
    assert win.state.zoom == 1.25
    click(win.diagram.zoom_out)
    click(win.diagram.zoom_out)
    assert win.state.zoom == 0.75
    for _ in range(10):
        click(win.diagram.zoom_out)
    assert win.state.zoom == 0.5
    click(win.diagram.zoom_fit)
    assert win.state.zoom == 1.0


def test_layer_pills_toggle(win):
    click(win.diagram.pill_label)
    assert win.state.ly_label is False
    click(win.diagram.pill_plan)
    assert win.state.ly_plan is False


def test_other_modules_post_message_only(win):
    win.header.moduleClicked.emit("Hybrid")
    assert "belum tersedia" in win.doc.message
    assert win.state.view == "skema"


# ---------------------------------------------------------------- geser bus dan roda tetikus
def _drag(view, start, end, steps=6):
    vp = view.viewport()
    QTest.mousePress(vp, LEFT, NOMOD, start)
    for i in range(1, steps + 1):
        pos = QPoint(start.x() + (end.x() - start.x()) * i // steps, start.y() + (end.y() - start.y()) * i // steps)
        QTest.mouseMove(vp, pos)
        pump(2)
    QTest.mouseRelease(vp, LEFT, NOMOD, end)
    pump()


def test_drag_bus_moves_it_with_single_history_entry(win):
    view = win.diagram.view
    bus = win.doc.net.get("bus", "ktp")
    x0, y0 = bus.x, bus.y
    start = scene_point(view, "bus", "ktp")
    _drag(view, start, QPoint(start.x() + 80, start.y() - 60))
    moved = win.doc.net.get("bus", "ktp")
    assert (moved.x, moved.y) != (x0, y0)
    assert moved.x % 10 == 0 and moved.y % 10 == 0
    assert [h.txt for h in win.doc.past].count("Pindah bus KTP") == 1
    win.doc.undo()
    pump()
    assert (win.doc.net.get("bus", "ktp").x, win.doc.net.get("bus", "ktp").y) == (x0, y0)


def test_click_without_movement_does_not_move_bus(win):
    view = win.diagram.view
    click_item(view, "bus", "ktp")
    assert not win.doc.past
    assert win.doc.selection == ("bus", "ktp")


def test_ctrl_wheel_zooms_diagram(win):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    vp = win.diagram.view.viewport()
    ev = QWheelEvent(QPointF(100, 100), QPointF(100, 100), QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
                     Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(vp, ev)
    pump()
    assert win.state.zoom == 1.25


# ---------------------------------------------------------------- ukuran jendela minimum
def _toolbar_children(win):
    t = win.toolbar
    return [t.save, t.views, t.variants, t.undo, t.redo, t.validate, t.btn_import, t.btn_export, t.theme_btn]


def test_chrome_is_intact_at_minimum_window_size(win):
    """Pada ukuran minimum, header dan toolbar tidak terpotong atau saling menimpa, dan panel tengah >= 640 px.

    Regresi: minimum lama 1100 px membuat toolbar (butuh 1310 px dengan lencana penuh) menyempit sehingga ujung
    kelompok tombol terpotong, dan konteks header menimpa daftar modul. Panduan UI: panel tengah >= 640 px.
    """
    from nusagrid.ui.main_window import LEFT_W, MIN_H, MIN_W, RIGHT_W

    assert MIN_W >= LEFT_W + 640 + RIGHT_W
    win.resize(MIN_W, MIN_H)
    pump()
    assert (win.width(), win.height()) == (MIN_W, MIN_H)
    assert win.center.width() >= 640
    assert win.header.required_width() <= win.header.width()
    t = win.toolbar
    for n_alarm, n_caution in ((0, 0), (0, 1), (0, 12), (12, 0), (99, 99)):
        t.set_validation(n_alarm, n_caution)
        pump()
        assert t.layout().minimumSize().width() <= t.width(), f"toolbar terlalu sempit untuk {n_alarm}/{n_caution}"
        kids = _toolbar_children(win)
        for w in kids:
            assert w.width() >= max(w.minimumWidth(), w.minimumSizeHint().width()), f"{type(w).__name__} tersempitkan"
        for a, b in zip(kids, kids[1:]):
            assert a.geometry().right() < b.geometry().left(), "tombol toolbar saling menimpa"
        assert kids[-1].geometry().right() < t.width()
    assert win.centralWidget().layout().minimumSize().width() <= MIN_W
    assert win.centralWidget().layout().minimumSize().height() <= MIN_H


def test_validation_badge_is_short_only_when_toolbar_is_too_narrow(win):
    from nusagrid.ui.main_window import MIN_H, MIN_W

    t = win.toolbar
    win.resize(1440, 900)
    pump()
    assert t.validate._badge == ("1 peringatan", "ca")
    assert t.validate.toolTip() == ""
    need = t.full_width_needed()
    assert MIN_W < need < 1440
    win.resize(need, 800)  # tepat cukup: teks lengkap
    pump()
    assert t.validate._badge[0] == "1 peringatan"
    win.resize(need - 1, 800)  # kurang satu piksel: hanya angka, teks lengkap menjadi tooltip
    pump()
    assert t.validate._badge == ("1", "ca")
    assert t.validate.toolTip() == "1 peringatan"
    # keputusan bergantung pada teks yang akan ditampilkan: "12 peringatan" lebih panjang dan tidak muat lagi,
    # sedangkan "3 galat" lebih pendek dan masih muat pada lebar yang sama
    t.set_validation(0, 12)
    pump()
    assert t.validate._badge == ("12", "ca") and t.validate.toolTip() == "12 peringatan"
    t.set_validation(3, 0)
    pump()
    assert t.validate._badge == ("3 galat", "al") and t.validate.toolTip() == ""
    win.resize(MIN_W, MIN_H)
    pump()
    t.set_validation(0, 0)
    pump()
    assert t.validate._badge == ("Valid", "ok"), "teks pendek tidak dipotong lagi"
    win.resize(1440, 900)
    pump()
    t.set_validation(0, 12)
    pump()
    assert t.validate._badge == ("12 peringatan", "ca"), "lebar kembali lega: teks lengkap pulih"


def test_long_header_context_is_elided_and_never_overlaps_modules(win):
    """Konteks header memakai judul dokumen yang diimpor (data pengguna), yang bisa panjang sekali."""
    from PySide6.QtCore import QRect

    from nusagrid.ui.main_window import MIN_H, MIN_W

    win.resize(MIN_W, MIN_H)
    pump()
    h = win.header
    h.set_context("Jaringan transmisi sangat panjang " * 12, True)
    pump()
    long_img = h.grab().toImage()
    h.set_context("", True)
    pump()
    none_img = h.grab().toImage()
    h._layout()
    modules = QRect(0, 0, int(max(r.right() for r in h._rects.values())) + h.GAP_MODULES - 1, h.height())
    assert long_img.copy(modules) == none_img.copy(modules), "konteks menjorok ke daftar modul"
    assert long_img != none_img, "konteks panjang harus tetap tergambar (dipotong), bukan hilang"


def test_legend_wraps_to_extra_row_instead_of_clipping(win):
    """Prototipe memotong legenda yang meluap ("Rencana" menjadi "R"); di sini butirnya turun ke baris berikutnya."""
    from nusagrid.ui.main_window import MIN_H, MIN_W
    from nusagrid.ui.panes import Legend

    for view, legend in (("skema", win.diagram.legend), ("geo", win.map.legend)):
        win.state.set_view(view)
        win.resize(1440, 900)
        pump()
        # model contoh tanpa pembangkit "Lainnya": satu baris pada 1440 px seperti rancangan
        assert len(legend.flow(legend.width())) == 1 and legend.height() == Legend.height_for_rows(1), f"{view}: satu baris pada 1440 px"
        win.resize(MIN_W, MIN_H)
        pump()
        rows = legend.flow(legend.width())
        assert len(rows) == 2, f"{view}: dua baris pada lebar minimum"
        assert legend.height() == Legend.height_for_rows(2)
        shown = []
        for row in rows:
            assert row[0][1][0] != "sep" and row[-1][1][0] != "sep", "pemisah di awal atau akhir baris"
            assert row[0][0] == Legend.PAD, "baris rata kiri"
            for x, (kind, w, _data) in row:
                assert x + w <= legend.width() - Legend.PAD + 0.01, f"{view}: butir {kind} terpotong"
            shown += [c for _x, c in row if c[0] != "sep"]
        assert shown == [c for c in legend._chips() if c[0] != "sep"], "tidak ada butir yang hilang"


def test_legend_shows_other_gen_type_only_when_model_has_it(win):
    """Butir "Lainnya" muncul setelah model memiliki pembangkit jenis itu, dan legenda tetap tidak memotong butir."""
    from nusagrid.core.model import Gen
    from nusagrid.ui.panes import Legend

    win.state.set_view("skema")
    win.resize(1440, 900)
    pump()
    legend = win.diagram.legend
    names = lambda: [c[2][2] for c in legend._chips() if c[0] == "mark"]  # noqa: E731
    assert "Lainnya" not in names()
    net = win.doc.net.clone()
    net.gens.append(Gen(id="G-L", nm="Lain", tp="other", bus=net.buses[0].id, mw=10.0, cod=2026, ret=None))
    win.doc.replace_model(net, "uji")
    pump()
    assert "Lainnya" in names()
    rows = legend.flow(legend.width())
    assert legend.height() == Legend.height_for_rows(len(rows))
    assert all(x + w <= legend.width() - Legend.PAD + 0.01 for row in rows for x, (_k, w, _d) in row)


def test_table_note_wraps_inside_strip_at_minimum_width(win):
    """Catatan di atas tabel membungkus ke dua baris dan tetap muat dalam strip 35 px; tidak dipotong."""
    from nusagrid.ui.main_window import MIN_H, MIN_W
    from nusagrid.ui.state import TABLE_KINDS

    click(win.toolbar.views._btns["tabel"])
    win.resize(MIN_W, MIN_H)
    pump()
    note, strip = win.table.note, win.table.strip
    assert note.wordWrap()
    for year in (2026, 2030, 2035):
        win.state.set_year(year)
        for kind in TABLE_KINDS:
            win.state.set_table(kind)
            pump()
            need = note.heightForWidth(note.width())
            assert need <= strip.height(), f"{year}/{kind}: catatan butuh {need} px, strip {strip.height()} px"


def test_elided_cells_show_full_text_in_tooltip(win):
    """Nama yang terpotong pada kolom sempit dapat dibaca lengkap lewat tooltip; sel yang muat tidak memunculkannya."""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QApplication, QToolTip

    from nusagrid.ui.datatable import ROLE_COL
    from nusagrid.ui.main_window import MIN_H, MIN_W
    from nusagrid.ui.widgets import tw

    click(win.toolbar.views._btns["tabel"])
    win.resize(MIN_W, MIN_H)
    win.state.set_table("load")
    pump()
    table = win.table.table
    model, delegate = table.model(), table.itemDelegate()
    elided, fitting = [], []
    for r in range(model.rowCount()):
        for c in range(model.columnCount()):
            ix = model.index(r, c)
            col, txt = ix.data(ROLE_COL), ix.data(Qt.ItemDataRole.DisplayRole)
            if col.t == "st" or not txt:
                continue
            f, avail = delegate.text_metrics(col, txt, table.columnWidth(c))
            (elided if tw(f, txt) > avail else fitting).append(ix)
    assert elided, "pada lebar minimum, minimal satu nama pada tabel Beban terpotong"
    assert fitting

    def hover(ix):
        QToolTip.hideText()
        QTest.qWait(400)  # Qt menyembunyikan tooltip dengan tunda 300 ms
        assert not QToolTip.isVisible()
        vp = table.viewport()
        pos = table.visualRect(ix).center()
        QApplication.sendEvent(vp, QHelpEvent(QEvent.Type.ToolTip, pos, vp.mapToGlobal(pos)))
        pump()

    for ix in {id(elided[0]): elided[0], id(elided[-1]): elided[-1]}.values():  # awal dan akhir cukup mewakili
        hover(ix)
        assert QToolTip.isVisible() and QToolTip.text() == ix.data(Qt.ItemDataRole.DisplayRole)
    hover(fitting[0])
    assert not QToolTip.isVisible(), "sel yang muat tidak boleh memunculkan tooltip"
    QToolTip.hideText()


def test_kv_color_kelas_terdekat():
    from nusagrid.ui.canvas import kv_color
    from nusagrid.ui.theme import theme

    assert kv_color(138) == theme.p["kv-150"]
    assert kv_color(150) == theme.p["kv-150"]
    assert kv_color(0.4) == theme.p["kv-lv"]
    assert kv_color(13.8) == theme.p["kv-20"]
    assert kv_color(34.5) == theme.p["kv-20"]  # log(34,5/20) < log(70/34,5)


def test_ui_ubah_qmax_pembangkit(win):
    click_tree(win, "gen", "G-01")
    inp = win.right.prop._refs["inputs"]["qmax"]
    typed(inp, "25")
    assert win.doc.net.get("gen", "G-01").qmax == 25.0
    inp.setFocus()
    inp.setText("")
    key(inp, Qt.Key.Key_Return)
    pump()
    assert win.doc.net.get("gen", "G-01").qmax is None


def test_frekuensi_dari_antarmuka_dan_undo(win):
    win.doc.select(None)
    pump()
    chips = win.right.prop._refs["freq"]
    assert chips[50.0].isChecked() and not chips[60.0].isChecked()
    click(chips[60.0])
    assert win.doc.net.f_hz == 60.0 and chips[60.0].isChecked()
    n = len(win.doc.past)
    assert win.doc.set_frequency(60.0) is False and len(win.doc.past) == n
    win.doc.undo()
    pump()
    assert win.doc.net.f_hz == 50.0 and chips[50.0].isChecked()


def test_chip_sisi_tap_trafo(win):
    click_tree(win, "trafo", "T-01")
    chips = win.right.prop._refs["chips"]["tap_side"]
    click(chips[1])
    assert win.doc.net.get("trafo", "T-01").tap_side == "lv"


# ---------------------------------------------------------------- pemeriksa model cerdas
def _salah_kv(win):
    """Bus 20 kV dengan dua saluran 20 kV dan tanpa trafo, kV-nya diganti 150 (lihat test_diagnose)."""
    from nusagrid.core.model import Bus, Line

    net = win.doc.net.clone()
    net.buses += [Bus("d1", "GH D1", 20, "PQ", 2020), Bus("d2", "GH D2", 20, "PQ", 2020), Bus("d3", "GH D3", 20, "PQ", 2020)]
    net.lines += [
        Line("L-21", "d1", "d2", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
        Line("L-22", "d2", "d3", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
        Line("L-23", "d1", "d3", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
    ]
    net.bus("d2").kv = 150
    win.doc._commit("Tambah jaringan 20 kV", net)
    pump()


def test_temuan_dg_tampil_di_panel_temuan(win):
    from nusagrid.ui.right_panel import IssueRow
    from nusagrid.ui.widgets import Tag

    _salah_kv(win)
    assert [i.id for i in win.state.issues if i.rule == "DG01"] == ["d2"]
    assert win.state.sev.get("bus:d2") == "caution"
    win.state.set_rtab("val")
    pump()
    rows = win.right.val.scroll.body.findChildren(IssueRow)
    assert len(rows) == len(win.state.issues)
    texts = [lb.text() for r in rows for lb in r.findChildren(QLabel)]
    assert any("Bus D2 tercatat 150 kV" in t for t in texts), texts
    assert any(t._text == "DG01" for r in rows for t in r.findChildren(Tag))


def test_abaikan_menyembunyikan_dan_bertahan(win):
    _salah_kv(win)
    (i,) = [x for x in win.state.issues if x.rule == "DG01"]
    n = len(win.state.issues)
    assert win.doc.ignore_issue(i)
    pump()
    assert not [x for x in win.state.issues if x.rule == "DG01"] and len(win.state.issues) == n - 1
    assert [x.ignore_key for x in win.state.ignored_issues] == [i.ignore_key]
    assert win.state.sev.get("bus:d2") is None
    # nilai bus berubah, kuncinya tidak cocok lagi: temuan muncul kembali
    assert win.doc.edit_field("bus", "d2", "kv", "kV", 70, False)
    pump()
    assert [x.id for x in win.state.issues if x.rule == "DG01"] == ["d2"]
    assert win.state.ignored_issues == []


# ---------------------------------------------------------------- panel Temuan pemeriksa model
def _feeder_net(net, p, hv="pnk"):
    from nusagrid.core.model import Bus, Line, Trafo

    net.buses += [Bus(f"{p}{n}", f"GH {p.upper()}{n}", 20, "PQ", 2020) for n in (1, 2, 3)]
    net.lines += [
        Line(f"L-{p}1", f"{p}1", f"{p}2", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
        Line(f"L-{p}2", f"{p}2", f"{p}3", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
        Line(f"L-{p}3", f"{p}1", f"{p}3", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
    ]
    net.trafos.append(Trafo(f"T-{p}", f"Trafo {p}", hv, f"{p}1", 60, 12.5, 2020, kv_hv=150, kv_lv=20))
    return net


def _load_errors(win, bad=("d2",), low=False):
    """Muat model contoh dengan bus feeder yang kV-nya salah (berkeyakinan tinggi)."""
    from nusagrid.core.model import Bus, Line

    net = _feeder_net(win.doc.net.clone(), "d")
    if len(bad) > 1:
        net = _feeder_net(net, "e")
    for b in bad:
        net.bus(b).kv = 150
    if low:
        net.buses.append(Bus("x", "GI X", 20, "PQ", 2020))
        net.lines.append(Line("L-X", "pnk", "x", 150, 5.0, None, 0.1, 0.4, 100.0, 2020))
    win.doc.replace_model(net, "Uji")
    win.state.set_rtab("val")
    pump()
    return win.right.val


def _btn(page, name):
    from nusagrid.ui.widgets import TextButton

    return next(b for b in page.scroll.body.findChildren(TextButton) if b.accessibleName() == name)


def test_baris_dg_bukti_dan_perbaiki(win):
    from nusagrid.ui.right_panel import IssueRow

    page = _load_errors(win)
    (iss,) = [i for i in win.state.issues if i.rule == "DG01"]
    (row,) = [r for r in page.scroll.body.findChildren(IssueRow) if r.issue.rule == "DG01"]
    assert not row.evidence_box.isVisibleTo(row)
    toggle = _btn(page, f"▸ Bukti ({len(iss.evidence)})")
    click(toggle)
    assert row.evidence_box.isVisibleTo(row)
    texts = [l.text() for l in row.evidence_box.findChildren(QLabel)]
    assert any(iss.evidence[0] in t for t in texts)
    assert row.conf_tag._text == "Keyakinan tinggi"
    before = len(win.doc.past)
    click(_btn(page, iss.patch.label))
    assert win.doc.net.bus("d2").kv == 20
    assert len(win.doc.past) == before + 1
    win.doc.undo()
    assert win.doc.net.bus("d2").kv == 150


def test_baris_dg_patch_banyak_kolom_menampilkan_semua_perubahan(win):
    from nusagrid.core.patch import describe_op
    from nusagrid.ui.right_panel import IssueRow

    page = _load_errors(win)
    (single,) = [r for r in page.scroll.body.findChildren(IssueRow) if r.issue.rule == "DG01"]
    assert single.ops_box is None  # satu perubahan: label tombol sudah cukup
    net = win.doc.net.clone()
    net.get("line", "L-03").cond = "xlpe-mv-240"  # DG04: konduktor diganti, C ikut diisi dari pustaka
    win.doc.replace_model(net, "Uji")
    pump()
    (row,) = [r for r in page.scroll.body.findChildren(IssueRow) if r.issue.rule == "DG04"]
    ops = row.issue.patch.ops
    assert len(ops) > 1 and {o.field for o in ops} >= {"cond", "c"}
    assert row.ops_box is not None and row.ops_box.isVisibleTo(row)  # tampil tanpa membuka Bukti
    texts = [l.text() for l in row.ops_box.findChildren(QLabel)]
    assert all(any(describe_op(o) in t for t in texts) for o in ops)
    btn = _btn(page, row.issue.patch.label)
    assert btn.toolTip().split("\n") == [describe_op(o) for o in ops]


def test_tombol_patch_gagal_bila_model_usang(win):
    page = _load_errors(win)
    (iss,) = [i for i in win.state.issues if i.rule == "DG01"]
    win.doc.net.bus("d2").kv = 66  # model berubah di luar jalur temuan
    n = len(win.doc.past)
    click(_btn(page, iss.patch.label))
    assert len(win.doc.past) == n and win.doc.net.bus("d2").kv == 66
    assert "Model berubah" in win.doc.message


def test_perbaiki_semua_dengan_konfirmasi(win, monkeypatch):
    page = _load_errors(win, bad=("d2", "e2"), low=True)
    high = win.state.high_confidence()
    assert len(high) == 2
    assert any(i.confidence == "rendah" for i in win.state.issues)
    btn = page.fix_all
    assert btn.isEnabled() and "(2)" in btn.accessibleName()
    shown = []
    monkeypatch.setattr(page, "confirm_fix_all", lambda lines: shown.append(lines) or True)
    n = len(win.doc.past)
    click(btn)
    assert len(shown[0]) == 2 and all("→" in s for s in shown[0])
    assert win.doc.net.bus("d2").kv == 20 and win.doc.net.bus("e2").kv == 20
    assert win.doc.net.bus("x").kv == 20  # temuan rendah tidak ikut
    assert len(win.doc.past) == n + 1
    assert win.doc.past[-1].txt == "Perbaiki semua yang berkeyakinan tinggi (2 temuan)"
    win.doc.undo()
    assert win.doc.net.bus("d2").kv == 150 and win.doc.net.bus("e2").kv == 150


def test_perbaiki_semua_dibatalkan_dan_nonaktif(win, monkeypatch):
    page = _load_errors(win)
    monkeypatch.setattr(page, "confirm_fix_all", lambda lines: False)
    n = len(win.doc.past)
    click(page.fix_all)
    assert len(win.doc.past) == n and win.doc.net.bus("d2").kv == 150
    win.doc.undo()
    pump()
    assert not page.fix_all.isEnabled() and page.fix_all.isVisibleTo(page)
    assert "(0)" in page.fix_all.accessibleName()


def test_dialog_perbaiki_semua_memuat_semua_baris(win):
    from PySide6.QtWidgets import QDialog

    page = _load_errors(win)
    lines = [f"Bus D{n}: Tegangan 150 → 20 kV" for n in range(40)]
    dlg = page.build_fix_all_dialog(lines)
    assert isinstance(dlg, QDialog)
    labels = [l.text() for l in dlg.findChildren(QLabel)]
    assert all(s in labels for s in lines)
    assert dlg.findChild(type(page.scroll)) is not None  # dapat digulir


def test_abaikan_dan_pulihkan_dari_filter(win):
    from nusagrid.ui.right_panel import IssueRow

    page = _load_errors(win)
    (iss,) = [i for i in win.state.issues if i.rule == "DG01"]
    assert page.pills["ign"][0].accessibleName() == "Diabaikan 0"
    click(_btn(page, "Abaikan"))
    assert iss.ignore_key in win.doc.net.ignored
    assert not [i for i in win.state.issues if i.rule == "DG01"]
    assert page.pills["ign"][0].accessibleName() == "Diabaikan 1"
    click(page.pills["ign"][0])
    (row,) = page.scroll.body.findChildren(IssueRow)
    assert row.issue.ignore_key == iss.ignore_key
    click(_btn(page, "Pulihkan"))
    assert iss.ignore_key not in win.doc.net.ignored
    assert [i for i in win.state.issues if i.rule == "DG01"]
    assert page.pills["ign"][0].accessibleName() == "Diabaikan 0"


def test_ringkasan_impor_menyebut_temuan_dg(win, tmp_path, monkeypatch):
    from nusagrid.core.document import Document

    net = _feeder_net(_feeder_net(win.doc.net.clone(), "d"), "e")
    net.bus("d2").kv = 150
    net.bus("e2").kv = 150
    net.ignored = ("DG01|bus|e2|kv=150",)  # ikut tersimpan di lembar Pengecualian
    path = str(tmp_path / "salah.xlsx")
    from nusagrid.core.excel_io import export_workbook

    export_workbook(net, path, 2026, "Uji", "2026")
    shown = []
    monkeypatch.setattr(win.files, "confirm_import", lambda res, name: True)
    monkeypatch.setattr(win.files, "show_import_summary", lambda text: shown.append(text) or True)
    assert win.files.import_paths([path])
    pump()
    assert shown and "menemukan 1 temuan" in shown[0] and "1 berkeyakinan tinggi" in shown[0]
    assert shown[0].endswith("(1 diabaikan).")  # temuan yang diabaikan tidak dihitung, hanya disebut
    assert win.state.rtab == "val"  # "Buka Temuan" dipilih


def test_saluran_r_nol_tidak_berlabel_z_kosong(win):
    from nusagrid.ui.canvas import ChipItem

    def chip_texts():
        pump()
        return [it.text for it in win.diagram.view.scene().items() if isinstance(it, ChipItem)]

    lines = win.doc.net.lines
    win.doc.edit_field("line", lines[0].id, "r", "R", "0", False)
    win.doc.edit_field("line", lines[1].id, "x", "X", "", False)
    pump()
    lines = win.doc.net.lines
    assert lines[0].r == 0 and lines[1].x is None
    texts = chip_texts()
    assert "Z kosong" in " ".join(texts)  # saluran tanpa X tetap ditandai
    assert " ".join(texts).count("Z kosong") == 1  # saluran R = 0 tidak


# ---------------------------------------------------------------- impor MATPOWER, pandapower, tata ulang
MPC_DIR = os.path.join(os.path.dirname(__file__), "data", "matpower")


def test_impor_matpower_bisa_diundo(win, monkeypatch):
    monkeypatch.setattr(win.files, "ask_base_kv", lambda: 138.0)
    monkeypatch.setattr(win.files, "confirm_import", lambda res, name: True)
    monkeypatch.setattr(win.files, "show_import_summary", lambda text: False)
    before = win.doc.net
    assert win.files.import_paths([os.path.join(MPC_DIR, "case14.m")])
    pump()
    assert len(win.doc.net.buses) == 14 and win.doc.title == "case14"
    assert all(b.x is not None and b.y is not None for b in win.doc.net.buses)
    win.doc.undo()
    assert win.doc.net is before


def test_impor_gagal_tampil_sebagai_peringatan(win, tmp_path, monkeypatch):
    bad = tmp_path / "rusak.m"
    bad.write_text("bukan kasus matpower", encoding="utf-8")
    calls = []
    monkeypatch.setattr(win.files, "ask_base_kv", lambda: 138.0)
    monkeypatch.setattr(win.files, "warn", lambda *a, **k: calls.append(a))
    before = win.doc.net
    assert not win.files.import_paths([str(bad)])
    assert len(calls) == 1 and "kasus MATPOWER" in calls[0][1]
    assert win.doc.net is before


def test_menu_impor_baris_baru_aktif(win, monkeypatch):
    from nusagrid.ui.file_actions import IMPORT_ROWS

    assert [r[0] for r in IMPORT_ROWS[1:3]] == ["Kasus MATPOWER", "Jaringan pandapower"]
    assert IMPORT_ROWS[1][2] and IMPORT_ROWS[2][2]
    seen = []
    monkeypatch.setattr(win.files, "ask_path_open", lambda title, filt, multiple=False: seen.append((filt, multiple)) or "")
    win.files.do_import(1)
    win.files.do_import(2)
    assert "*.m" in seen[0][0] and "*.json" in seen[1][0]
    win.files.do_import(3)  # PSS/E RAW tetap belum tersedia
    assert "belum tersedia" in win.doc.message


def test_tata_ulang_dari_antarmuka(win, monkeypatch):
    monkeypatch.setattr(win.files, "confirm_import", lambda res, name: True)
    monkeypatch.setattr(win.files, "show_import_summary", lambda text: False)
    monkeypatch.setattr(win.files, "ask_base_kv", lambda: 138.0)
    assert win.files.import_paths([os.path.join(MPC_DIR, "case14.m")])
    pump()
    n_past = len(win.doc.past)
    assert win.diagram.relayout(False) == 0  # semua bus sudah berposisi
    assert len(win.doc.past) == n_past and "tidak ada bus" in win.doc.message
    net = win.doc.net.clone()
    net.buses[0].x += 500  # geser satu bus dari tata letak otomatis
    win.doc.replace_model(net, "Geser")
    n_past = len(win.doc.past)
    assert win.diagram.relayout(False) == 0  # bus berposisi tidak disentuh
    moved = win.diagram.relayout(True)
    assert moved > 0 and len(win.doc.past) == n_past + 1
    assert str(moved) in win.doc.message
    assert win.diagram.act_relayout_new.text() == "Hanya bus tanpa posisi"
    assert win.diagram.act_relayout_all.text() == "Semua bus"


def test_impor_matpower_batal_tegangan_dasar_model_tidak_berubah(win, monkeypatch):
    """Berkas dengan BASE_KV 0 menanyakan tegangan dasar; membatalkan dialog membatalkan seluruh impor."""
    monkeypatch.setattr(win.files, "ask_base_kv", lambda: None)
    monkeypatch.setattr(win.files, "confirm_import", lambda res, name: pytest.fail("tidak boleh sampai konfirmasi"))
    before, n_past = win.doc.net, len(win.doc.past)
    assert not win.files.import_paths([os.path.join(MPC_DIR, "case14.m")])
    assert win.doc.net is before and len(win.doc.past) == n_past
    assert win.doc.message == "Impor dibatalkan."


def test_ui_pilih_profil_undo(win):
    from nusagrid.core.profiles import Profile

    def combo():
        return win.right.prop._refs["picks"]["prof"]

    click_tree(win, "load", "D-01")
    box_ = combo()
    assert box_.currentText() == "Bawaan (Campuran tipikal)"
    i = box_.findText("Rumah tangga")
    box_.setCurrentIndex(i)
    box_.activated.emit(i)  # seperti memilih dari daftar
    pump()
    assert win.doc.net.get("load", "D-01").prof == "tip-rumah"
    assert combo().currentText() == "Rumah tangga"
    win.doc.undo()
    pump()
    assert win.doc.net.get("load", "D-01").prof is None
    assert combo().currentIndex() == 0

    # nama profil model yang panjang tidak boleh melebarkan panel
    win.doc.net.profiles = {"P": Profile("P", "Profil beban kawasan " * 6, "beban", day=([0.5] * 24,) * 2)}
    win.right.prop.refresh()
    pump()
    prop, box_ = win.right.prop, combo()
    assert box_.count() == 6
    assert prop.scroll.widget().minimumSizeHint().width() <= prop.scroll.viewport().width() <= 380
    assert box_.width() >= prop.scroll.viewport().width() - 40  # selebar panel
    assert box_.mapTo(prop, QPoint(box_.width(), 0)).x() <= prop.width()


# ---------------------------------------------------------------- penampil profil
def profile_view(win):
    """Penampil profil yang tampil di panel properti, atau None."""
    prop = win.right.prop
    view = prop._refs.get("profile")
    return view if view is not None and view.isVisibleTo(prop) else None


def pick_profile(win, text):
    box_ = win.right.prop._refs["picks"]["prof"]
    i = box_.findText(text)
    box_.setCurrentIndex(i)
    box_.activated.emit(i)  # seperti memilih dari daftar
    pump()


def test_penampil_profil_beban(win):
    from nusagrid.core.profiles import TYPICAL

    assert win.doc.net.get("load", "D-01").prof is None
    click_tree(win, "load", "D-01")
    view = profile_view(win)
    p = TYPICAL["tip-campuran"]
    kerja, libur = view.curves()
    assert kerja == pytest.approx([v * p.month[0] for v in p.day[0]])
    assert libur == pytest.approx([v * p.month[0] for v in p.day[1]])
    assert view.source_text() == "Bawaan: Campuran tipikal (data ilustrasi)"
    prop = win.right.prop
    assert prop.scroll.widget().minimumSizeHint().width() <= prop.scroll.viewport().width() <= 380


def test_penampil_profil_8760_rata_rata(win):
    import datetime as dt

    from nusagrid.core.profiles import Profile

    hours = [50.0 + (h % 24) for h in range(8760)]
    hours[100] = 250.0
    win.doc.net.profiles = {"P": Profile("P", "Profil" + "panjang" * 20, "beban", hours=hours)}
    win.doc.net.get("load", "D-01").prof = "P"
    click_tree(win, "load", "D-01")
    view = profile_view(win)
    days = [dt.date(win.doc.year, 1, 1) + dt.timedelta(i) for i in range(366)]
    days = [d for d in days if d.year == win.doc.year and (d.month, d.day) != (2, 29)]
    for curve, weekend in zip(view.curves(), (False, True)):
        rows = [i for i, d in enumerate(days) if (d.weekday() >= 5) == weekend]
        want = [sum(hours[i * 24 + h] for i in rows) / len(rows) / 250.0 for h in range(24)]
        assert curve == pytest.approx(want) and max(curve) <= 1.0
    assert "rata-rata" in view.source_text() and "dinormalkan" in view.source_text()
    prop = win.right.prop
    assert prop.scroll.widget().minimumSizeHint().width() <= prop.scroll.viewport().width()


def test_penampil_tidak_ada_untuk_bess_dan_tanpa_profil(win):
    gen = win.doc.net.gens[0]
    gen.tp, gen.prof = "bess", None
    click_tree(win, "gen", gen.id)
    assert profile_view(win) is None
    gen.tp = "coal"
    win.right.prop.refresh()
    pump()
    assert profile_view(win) is None
    pick_profile(win, "PLTS")  # pembaruan di tempat: penampil muncul
    assert profile_view(win).source_text() == "Dipilih: PLTS tipikal (data ilustrasi)"
    pick_profile(win, "Bawaan (tanpa profil)")
    assert profile_view(win) is None


def test_pilih_ulang_bawaan(win):
    from nusagrid.core.profiles import TYPICAL

    click_tree(win, "load", "D-01")
    awal = profile_view(win).curves()
    pick_profile(win, "Rumah tangga")
    assert profile_view(win).curves() != awal
    assert profile_view(win).source_text() == "Dipilih: Rumah tangga tipikal (data ilustrasi)"
    pick_profile(win, "Bawaan (Campuran tipikal)")
    assert win.doc.net.get("load", "D-01").prof is None
    view = profile_view(win)
    assert view.curves() == awal and view.source_text() == "Bawaan: Campuran tipikal (data ilustrasi)"
    p = TYPICAL["tip-campuran"]
    assert view.curves()[0] == pytest.approx([v * p.month[0] for v in p.day[0]])


def test_ganti_tanggal_hasil_usang(win):
    from test_ui_studies import wait_ts

    win.state.run_time_series()
    wait_ts(win, 60.0)
    assert win.state.ts_status() == "fresh"
    win.state.set_ts_date(2, 1)
    pump()
    assert win.state.ts_status() == "stale"


# ---------------------------------------------------------------- properti BESS dan mode Q (deret waktu tahap 3)
def _bess_gen(win):
    from nusagrid.core.profiles import Profile

    win.doc.net.profiles = {"B": Profile("B", "Jadwal baterai", "bess", day=([-0.5] * 24, [0.8] * 24))}
    gen = win.doc.net.gens[0]
    gen.tp, gen.prof = "bess", None
    click_tree(win, "gen", gen.id)
    return gen.id


def test_properti_bess_chip_isian_dan_profil_undo(win):
    ident = _bess_gen(win)
    prop = win.right.prop
    assert "prof" not in prop._refs["picks"] and "ps_target" not in prop._refs["inputs"]
    click(prop._refs["chips"]["bs_mode"][1])  # Jadwal
    pump()
    assert win.doc.net.get("gen", ident).bs_mode == "jadwal"
    pick_profile(win, "Jadwal baterai")
    assert win.doc.net.get("gen", ident).prof == "B"
    assert profile_view(win).source_text() == "Dipilih: Jadwal baterai"
    assert profile_view(win).plot.low == -1.0
    click(prop._refs["chips"]["bs_mode"][2])  # Pangkas puncak
    pump()
    assert "prof" not in prop._refs["picks"] and "ps_target" in prop._refs["inputs"]
    box_ = prop._refs["picks"]["ps_branch"]
    box_.setCurrentIndex(1)
    box_.activated.emit(1)
    pump()
    assert win.doc.net.get("gen", ident).ps_branch == f"line:{win.doc.net.lines[0].id}"
    win.doc.undo()
    win.doc.undo()
    pump()
    g = win.doc.net.get("gen", ident)
    assert g.ps_branch is None and g.bs_mode == "jadwal"
    assert prop.scroll.widget().minimumSizeHint().width() <= prop.scroll.viewport().width() <= 380


def test_properti_bess_nilai_di_luar_rentang_ditolak(win):
    ident = _bess_gen(win)
    n_past = len(win.doc.past)
    for key, raw, kata in (("soc_min", "0,95", "SOC"), ("eff", "0", "Efisiensi"), ("e_mwh", "-1", "Energi")):
        assert not win.doc.edit_field("gen", ident, key, key, raw, False, 2)
        assert kata in win.doc.message
        assert getattr(win.doc.net.get("gen", ident), key) is None
    assert len(win.doc.past) == n_past
    assert win.doc.edit_field("gen", ident, "soc_min", "SOC min", "0,2", False, 2)
    assert win.doc.net.get("gen", ident).soc_min == 0.2 and len(win.doc.past) == n_past + 1
    assert not win.doc.set_chip("gen", ident, "bs_mode", "lain", "Strategi BESS")
    assert not win.doc.set_chip("gen", ident, "ps_branch", "line:tidak-ada", "Cabang target")
    assert not win.doc.set_chip("gen", ident, "prof", "tip-pv", "Profil")


def test_day_curves_bess_dipotong_bukan_dinormalkan(win):
    from nusagrid.core.profiles import Profile
    from nusagrid.ui.profile_view import day_curves

    harian = Profile("B", "Jadwal", "bess", day=([-1.2] * 24, [0.8] * 24))
    kerja, libur, clipped = day_curves(harian, 2026)
    assert kerja == [-1.0] * 24 and libur == pytest.approx([0.8] * 24) and clipped
    jaman = Profile("J", "Jadwal", "bess", hours=[-1.2, 0.8] * 4380)
    kerja, libur, clipped = day_curves(jaman, 2026)
    assert kerja == pytest.approx([-1.0, 0.8] * 12) and libur == pytest.approx([-1.0, 0.8] * 12) and clipped
    assert day_curves(Profile("C", "Jadwal", "bess", day=([-0.5] * 24, [0.8] * 24)), 2026)[2] is False
    # harian: hanya kurva Januari yang ditampilkan yang dinilai, bukan bulan lain
    nanti = Profile("D", "Jadwal", "bess", day=([-0.9] * 24, [0.8] * 24), month=(1.0, 1.5) + (1.0,) * 10)
    assert day_curves(nanti, 2026)[2] is False
    januari = Profile("E", "Jadwal", "bess", day=([-0.9] * 24, [0.8] * 24), month=(1.5,) + (1.0,) * 11)
    assert day_curves(januari, 2026)[2] is True

    ident = _bess_gen(win)
    win.doc.net.profiles = {"B": harian}
    win.doc.net.get("gen", ident).bs_mode = "jadwal"
    win.doc.net.get("gen", ident).prof = "B"
    win.right.prop.refresh()
    pump()
    assert profile_view(win).source_text() == "Dipilih: Jadwal; dipotong ke −1..1"


def test_riwayat_cabang_target_memakai_teks_panel(win):
    ident = _bess_gen(win)
    line = win.doc.net.lines[0].id
    assert win.doc.set_chip("gen", ident, "ps_branch", f"line:{line}", "Cabang target")
    assert f"beban pulau → Saluran {line}" in win.doc.message

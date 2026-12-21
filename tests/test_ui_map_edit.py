"""Menyunting GI langsung di peta: seret, batal, dan alat Bus pada GI yang ada, dengan peristiwa tetikus sungguhan."""
import pytest
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QFocusEvent, QGuiApplication, QImage, QPainter

from conftest import pump
from nusagrid.core.geo import normalize_geo, project
from nusagrid.core.model import Bus, Line, Switch, Trafo3
from nusagrid.ui.map_edit import site_neighbours
from test_ui import key
from test_ui_geomap import (LEFT, count_rebuilds, empty_viewport_point, mouse, show_map, shifted, site_nodes, vp_of,
                            vp_of_geo, wheel)

PRESS, MOVE, RELEASE = QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease
DBL = QEvent.Type.MouseButtonDblClick
RIGHT, MIDDLE, NONE = Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton, Qt.MouseButton.NoButton
GRAB = QPointF(4, 3)  # titik tekan tidak tepat di pusat titik GI
STEP = QPointF(80, 40)


# ---------------------------------------------------------------- pembantu
@pytest.fixture
def view(win):
    """Peta model contoh, semua GI terlihat."""
    v = show_map(win)
    win.state.map_fit()
    pump()
    yield v
    assert QGuiApplication.overrideCursor() is None  # tidak ada kursor seret yang tertinggal


def center_of(view, ident) -> QPointF:
    b = view.doc.net.bus(ident)
    return vp_of_geo(view, b.lat, b.lon)


def geo_state(doc) -> list:
    return [(b.id, b.lat, b.lon) for b in doc.net.buses]


def press_gi(view, ident="sgg") -> QPointF:
    """Tekan tombol kiri pada titik GI; mengembalikan titik tekan."""
    p = center_of(view, ident) + GRAB
    mouse(view, PRESS, p)
    return p


def move(view, p):
    mouse(view, MOVE, p, NONE, LEFT)


def release(view, p):
    mouse(view, RELEASE, p, LEFT, NONE)
    pump()


def start_drag(view, ident="sgg") -> QPointF:
    """Tekan GI dan seret sejauh STEP tanpa melepas; mengembalikan posisi kursor."""
    p = press_gi(view, ident)
    pump()
    move(view, p + STEP / 2)
    move(view, p + STEP)
    assert view.editor.active
    return p + STEP


def assert_at(view, ident, pos: QPointF, tol=1.0):
    """GI `ident` tergambar di titik viewport `pos`."""
    d = center_of(view, ident) - pos
    assert abs(d.x()) <= tol and abs(d.y()) <= tol, (d.x(), d.y())


def assert_untouched(win, view, before, steps, pos):
    """Gestur berakhir: melepas dan menggerakkan tetikus sesudahnya tidak mengubah apa pun."""
    assert not view.editor.active
    move(view, pos + QPointF(30, 0))
    assert not view.editor.active
    release(view, pos + QPointF(30, 0))
    assert geo_state(win.doc) == before and len(win.doc.past) == steps


# ---------------------------------------------------------------- menyeret
def test_seret_gi_satu_langkah(win, view):
    net = win.doc.net.clone()
    net.buses.append(Bus("sgg2", "GI kedua", 20, "PQ", 2000, 0, 0, site=net.bus("sgg").site))  # tanpa koordinat
    win.doc.replace_model(net, "uji")
    pump()
    site = net.bus("sgg").site
    before, n = geo_state(win.doc), len(win.doc.past)
    start = center_of(view, "sgg")
    cur = start_drag(view)
    assert geo_state(win.doc) == before  # belum berubah sebelum tombol dilepas
    want = normalize_geo(*view.geo_at(cur - GRAB))
    release(view, cur)
    got = {(b.lat, b.lon) for b in win.doc.net.buses if b.site == site}
    assert len(got) == 1 and next(iter(got)) == pytest.approx(want, abs=1e-5)
    assert_at(view, "sgg", start + STEP)
    others = [r for r in geo_state(win.doc) if win.doc.net.bus(r[0]).site != site]
    assert others == [r for r in before if win.doc.net.bus(r[0]).site != site]
    assert len(win.doc.past) == n + 1
    win.doc.undo()
    assert geo_state(win.doc) == before


def test_klik_gi_tidak_memindahkan(win, view):
    before, n = geo_state(win.doc), len(win.doc.past)
    p = press_gi(view)
    move(view, p + QPointF(2, 1))
    assert not view.editor.active
    release(view, p + QPointF(2, 1))
    assert win.doc.selection == ("bus", "sgg")
    assert geo_state(win.doc) == before and len(win.doc.past) == n


def test_seret_gi_bertahan_saat_bangun_ulang(win, view):
    start = center_of(view, "sgg")
    p = press_gi(view)
    move(view, p + STEP / 2)
    view.rebuild()
    move(view, p + STEP)
    view.rebuild()
    release(view, p + STEP)
    assert_at(view, "sgg", start + STEP)


def test_esc_membatalkan_seret(win, view):
    before, n = geo_state(win.doc), len(win.doc.past)
    cur = start_drag(view)
    key(win, Qt.Key.Key_Escape)
    assert win.state.tool == "select" and win.doc.selection == ("bus", "sgg")
    assert_untouched(win, view, before, n, cur)
    assert win.doc.selection == ("bus", "sgg")
    key(win, Qt.Key.Key_Escape)  # tanpa seretan: Esc kembali melepas pilihan
    assert win.doc.selection is None


def test_esc_sebelum_ambang_seret(win, view):
    """Tombol sudah ditekan pada GI tetapi belum bergeser: Esc membatalkan gesturnya, bukan pilihannya."""
    before, n = geo_state(win.doc), len(win.doc.past)
    p = press_gi(view)
    key(win, Qt.Key.Key_Escape)
    assert win.doc.selection == ("bus", "sgg")
    assert_untouched(win, view, before, n, p + STEP)


def test_seret_tidak_membangun_ulang(win, view, monkeypatch):
    press = press_gi(view)
    pump()
    calls = count_rebuilds(view, monkeypatch)
    for k in range(1, 11):
        move(view, press + STEP * (k / 10))
        pump()
    assert view.editor.active and calls["n"] == 0
    view.editor.cancel()


def test_seret_gi_hanya_alat_pilih(win, view):
    before, n = geo_state(win.doc), len(win.doc.past)
    win.state.set_tool("line")
    pump()
    p = press_gi(view)
    move(view, p + STEP)
    assert not view.editor.active
    release(view, p + STEP)
    assert win.state.pend == "sgg"  # alat Saluran tetap memilih bus asal
    assert geo_state(win.doc) == before and len(win.doc.past) == n


def test_klik_lalu_langsung_seret(win, view):
    """Tekanan kedua yang cepat tiba sebagai klik ganda; GI tetap dapat diseret."""
    start = center_of(view, "sgg")
    p = press_gi(view)
    release(view, p)
    mouse(view, DBL, p)
    move(view, p + STEP)
    release(view, p + STEP)
    assert_at(view, "sgg", start + STEP)


def site_at(win, lat, lon):
    """Model contoh dengan GI sgg di (lat, lon) persis (tanpa dibulatkan, seperti hasil impor), tersimpan, dan satu
    langkah redo tersedia."""
    net = win.doc.net.clone()
    for b in net.buses:
        if b.site == net.bus("sgg").site:
            b.lat, b.lon = lat, lon
    win.doc.replace_model(net, "uji")
    win.doc.move_site(net.bus("pnk").site, 0.0, 109.0)
    win.doc.undo()
    win.state.map_fit()
    pump()
    win.doc.mark_saved()


@pytest.mark.parametrize("lat,lon", [(-0.1, 110.6), (-0.123456789, 110.612345678), (0.1234565, 110.6543215),
                                     (0.1234575, 110.6543225), (85.06, 110.6)],
                         ids=["biasa", "lebih-6-desimal", "batas-pembulatan-1", "batas-pembulatan-2", "lintang-di-luar-peta"])
def test_seret_kembali_ke_tempat_semula(win, view, lat, lon):
    """Diseret melewati ambang lalu kembali: tidak ada yang berubah, juga bila koordinatnya belum dibulatkan."""
    site_at(win, lat, lon)
    before, n, future = geo_state(win.doc), len(win.doc.past), list(win.doc.future)
    assert len(future) == 1 and not win.doc.dirty
    cur = start_drag(view)
    move(view, cur - STEP)
    release(view, cur - STEP)
    assert not view.editor.active
    assert geo_state(win.doc) == before and len(win.doc.past) == n
    assert win.doc.future == future and not win.doc.dirty


def test_seret_kembali_setelah_zoom(win, view):
    """Kembali ke titik asal pada zoom lain juga bukan perpindahan."""
    site_at(win, 0.1234565, 110.6543215)
    before, n = geo_state(win.doc), len(win.doc.past)
    cur = start_drag(view)
    wheel(view, cur, 360)
    view._wheel_timer.stop()
    view._wheel_settle()
    release(view, center_of(view, "sgg") + GRAB)
    assert geo_state(win.doc) == before and len(win.doc.past) == n and not win.doc.dirty


@pytest.mark.parametrize("side", ["kiri", "kanan", "atas", "bawah"])
def test_lepas_di_luar_peta_membatalkan(win, view, side):
    before, n = geo_state(win.doc), len(win.doc.past)
    cur = start_drag(view)
    vp = view.viewport()
    out = {"kiri": QPointF(-20, cur.y()), "kanan": QPointF(vp.width() + 20, cur.y()),
           "atas": QPointF(cur.x(), -20), "bawah": QPointF(cur.x(), vp.height() + 20)}[side]
    move(view, out)
    assert view.editor.active  # masih dapat dibawa kembali ke peta
    release(view, out)
    assert not view.editor.active
    assert geo_state(win.doc) == before and len(win.doc.past) == n


def test_keluar_lalu_kembali_ke_peta(win, view):
    start = center_of(view, "sgg")
    cur = start_drag(view)
    move(view, QPointF(-50, cur.y()))
    release(view, cur)
    assert_at(view, "sgg", start + STEP)


# ---------------------------------------------------------------- tampilan berubah di tengah seretan
def test_roda_di_tengah_seret(win, view):
    """GI mengikuti kursor: setelah zoom berganti (sebelum dan sesudah bangun ulang roda) GI jatuh di kursor."""
    cur = start_drag(view)
    wheel(view, cur, 240)
    assert view.editor.active
    want = view.geo_at(cur - GRAB)
    view._wheel_timer.stop()
    view._wheel_settle()
    release(view, cur)
    assert_at(view, "sgg", cur - GRAB)
    b = win.doc.net.bus("sgg")
    assert (b.lat, b.lon) == pytest.approx(want, abs=1e-3)


def test_roda_lalu_lepas_sebelum_bangun_ulang(win, view):
    cur = start_drag(view)
    wheel(view, cur, 120)
    want = normalize_geo(*view.geo_at(cur - GRAB))
    release(view, cur)
    b = win.doc.net.bus("sgg")
    assert (b.lat, b.lon) == pytest.approx(want, abs=1e-5)


def test_peta_bergeser_di_tengah_seret(win, view):
    cur = start_drag(view)
    view._scroll_by(QPointF(-60, 25))
    assert view.editor.active
    release(view, cur)
    assert_at(view, "sgg", cur - GRAB)


# ---------------------------------------------------------------- gangguan di tengah seretan
@pytest.mark.parametrize("other", [RIGHT, MIDDLE])
def test_tombol_lain_diabaikan_saat_menyeret(win, view, other):
    start, n = center_of(view, "sgg"), len(win.doc.past)
    cur = start_drag(view)
    mv = win.state.map_view
    mouse(view, PRESS, cur, other, LEFT | other)
    mouse(view, MOVE, cur + QPointF(10, 0), NONE, LEFT | other)
    mouse(view, RELEASE, cur + QPointF(10, 0), other, LEFT)
    assert view.editor.active and len(win.doc.past) == n
    release(view, cur)
    assert_at(view, "sgg", start + STEP)
    assert len(win.doc.past) == n + 1 and win.state.map_view == mv and view._pan is None


def test_tekan_gi_saat_menggeser_tombol_tengah(win, view):
    before = geo_state(win.doc)
    c = QPointF(empty_viewport_point(view))
    mouse(view, PRESS, c, MIDDLE, MIDDLE)
    p = center_of(view, "sgg") + GRAB
    mouse(view, PRESS, p, LEFT, LEFT | MIDDLE)
    mouse(view, MOVE, p + STEP, NONE, LEFT | MIDDLE)
    assert not view.editor.active
    mouse(view, RELEASE, p + STEP, LEFT, MIDDLE)
    mouse(view, RELEASE, p + STEP, MIDDLE, NONE)
    assert geo_state(win.doc) == before and view._pan is None


def test_fokus_hilang_membatalkan_seret(win, view):
    before, n = geo_state(win.doc), len(win.doc.past)
    cur = start_drag(view)
    view.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.ActiveWindowFocusReason))
    assert_untouched(win, view, before, n, cur)


def test_pelepasan_hilang_membatalkan_seret(win, view):
    """Tombol dilepas di luar jangkauan aplikasi: gerakan berikutnya tanpa tombol tidak menyeret GI."""
    before, n = geo_state(win.doc), len(win.doc.past)
    cur = start_drag(view)
    mouse(view, MOVE, cur, NONE, NONE)
    assert_untouched(win, view, before, n, cur)


def test_undo_di_tengah_seret(win, view):
    win.doc.move_site("sgg", 0.5, 109.5)
    pump()
    cur = start_drag(view)
    key(win, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    before = geo_state(win.doc)  # langkah terakhir diurungkan, seretan batal
    assert win.doc.net.bus("sgg").lat != 0.5
    assert_untouched(win, view, before, 0, cur)
    assert len(win.doc.future) == 1  # redo tetap tersedia


def test_hapus_gi_di_tengah_seret(win, view):
    cur = start_drag(view)
    key(win, Qt.Key.Key_Delete)
    assert win.doc.net.bus("sgg") is None
    assert_untouched(win, view, geo_state(win.doc), len(win.doc.past), cur)


def test_model_diganti_di_tengah_seret(win, view):
    cur = start_drag(view)
    win.doc.replace_model(shifted(win.doc.net, 1.0, 1.0), "model lain")  # GI bernama sama di model baru
    assert_untouched(win, view, geo_state(win.doc), len(win.doc.past), cur)


@pytest.mark.parametrize("change", [lambda st: st.set_view("skema"), lambda st: st.request_tool("bus"),
                                    lambda st: st.set_year(2030)], ids=["tampilan", "alat", "varian"])
def test_ganti_tampilan_alat_varian_di_tengah_seret(win, view, change):
    before, n = geo_state(win.doc), len(win.doc.past)
    cur = start_drag(view)
    change(win.state)
    assert not view.editor.active
    pump()
    release(view, cur)
    assert geo_state(win.doc) == before and len(win.doc.past) == n


def test_peta_disembunyikan_membatalkan_seret(win, view):
    before, n = geo_state(win.doc), len(win.doc.past)
    cur = start_drag(view)
    view.hide()
    view.show()
    assert_untouched(win, view, before, n, cur)


# ---------------------------------------------------------------- pratinjau
def test_tetangga_gi(win):
    """GI lawan saklar bus-bus dan trafo tiga belitan; saluran tidak ikut (diambil dari garis tergambar)."""
    net = win.doc.net.clone()
    net.buses = [Bus(i, i, 150, "PQ", cod, 0, 0, site=s, lat=la, lon=lo) for i, s, la, lo, cod in (
        ("a", "A", 0.0, 100.0, 2000), ("a2", "A", 0.0, 100.0, 2000), ("b", "B", 1.0, 101.0, 2000),
        ("c", "C", 2.0, 102.0, 2000), ("d", "D", 3.0, 103.0, 2000), ("e", "E", None, None, 2000))]

    def line(i, a, b, cod=2000, route=None):
        return Line(i, a, b, 150, 10.0, None, 0.1, 0.4, 200.0, cod, 1, route=route)

    net.lines = [line("1", "a", "b"), line("2", "b", "a"),  # sejajar tanpa rute: satu titik
                 line("3", "a", "c", route=((0.1, 100.1), (0.2, 100.2))), line("4", "c", "a2", route=((0.3, 100.3), (0.4, 100.4))),
                 line("5", "a", "a2"), line("6", "b", "c"), line("7", "a", "e"), line("8", "a", "d", cod=2040)]
    net.trafos, net.trafo3s, net.switches = [], [], []
    assert site_neighbours(net, "A", 2026, False) == []  # saluran saja: tanpa tetangga
    net.lines = []
    net.trafo3s = [Trafo3("T", "T", "a", "b", "c", 100, 100, 100, 10, 10, 10, 2000)]
    assert site_neighbours(net, "A", 2026, False) == [(1.0, 101.0), (2.0, 102.0)]
    assert site_neighbours(net, "B", 2026, False) == [(0.0, 100.0)]  # seperti garis di peta: hanya ke sisi HV
    net.trafo3s = []
    net.switches = [Switch("S", "S", "a", "d", "bb", True, 2000)]
    assert site_neighbours(net, "D", 2026, False) == [(0.0, 100.0)]


def paint_editor(view) -> QImage:
    vp = view.viewport()
    img = QImage(vp.width(), vp.height(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    view.editor.paint(p)
    p.end()
    return img


def has_ink(img, pos: QPointF, r=4) -> bool:
    return any(img.pixelColor(int(pos.x()) + i, int(pos.y()) + j).alpha() > 0
               for i in range(-r, r + 1) for j in range(-r, r + 1))


def test_pratinjau_titik_dan_garis(win, view):
    """Titik bayangan di kursor dan garis ke GI lawan; tetap benar setelah zoom, hilang setelah batal."""
    net = win.doc.net
    ln = net.get("line", "L-03")
    ident, other = ("sgg", ln.b) if ln.a == "sgg" else ("sgg", ln.a)
    press_gi(view, ident)
    pump()
    blank = paint_editor(view)
    assert not any(has_ink(blank, center_of(view, i), 12) for i in (ident, other))  # klik biasa tanpa pratinjau
    view.editor.cancel()
    cur = start_drag(view, ident)
    for _ in range(2):
        img, ghost = paint_editor(view), cur - GRAB
        assert has_ink(img, ghost)
        end = center_of(view, other)
        for t in (0.3, 0.5, 0.7):
            q = ghost + (end - ghost) * t
            if QRectF(view.viewport().rect()).adjusted(8, 8, -8, -8).contains(q):
                assert has_ink(img, q, 5), t
        wheel(view, cur, -120)
        view._wheel_timer.stop()
        view._wheel_settle()
    view.editor.cancel()
    assert not has_ink(paint_editor(view), cur - GRAB)


def test_pratinjau_mengikuti_garis_tergambar(win, view):
    """Garis pratinjau menuju titik garis saluran yang tergambar: titik belok terdekat, atau ujung sirkuit sejajar
    yang digeser 5 px (bukan pusat GI lawan)."""
    import dataclasses

    net = win.doc.net.clone()
    net.lines.append(dataclasses.replace(net.get("line", "L-03"), id="L-03B"))  # PNK-SGG, sejajar L-03
    net.get("line", "L-04").route = ((0.5, 111.0),)  # SGG-STG
    win.doc.replace_model(net, "uji pratinjau")
    win.state.map_fit()
    pump()
    start_drag(view, "sgg")
    k = 2.0 ** view.scene_zoom()
    got = [(x * k, y * k) for x, y in view.editor._drag.links]
    view.editor.cancel()
    want = [view.line_path("L-03")[-2], view.line_path("L-03B")[-2], view.line_path("L-04")[1]]  # SGG = b, b, a
    assert len(set(want)) == 3
    for w in want:
        assert any(abs(g[0] - w[0]) < 1e-6 and abs(g[1] - w[1]) < 1e-6 for g in got), w


# ---------------------------------------------------------------- alat Bus
def test_alat_bus_pada_gi(win, view):
    n, steps, site = len(win.doc.net.buses), len(win.doc.past), win.doc.net.bus("sgg").site
    win.state.request_tool("bus")
    pump()
    p = press_gi(view)
    release(view, p)
    new = win.doc.net.buses[-1]
    old = win.doc.net.bus("sgg")
    assert len(win.doc.net.buses) == n + 1 and len(win.doc.past) == steps + 1
    assert new.site == site and (new.lat, new.lon) == (old.lat, old.lon)
    assert win.doc.selection == ("bus", new.id) and win.state.tool == "select"
    win.state.request_tool("bus")  # ruang kosong: GI baru
    pump()
    c = QPointF(empty_viewport_point(view))
    mouse(view, PRESS, c)
    release(view, c)
    last = win.doc.net.buses[-1]
    assert len(win.doc.net.buses) == n + 2 and last.site not in {b.site for b in win.doc.net.buses[:-1]}


def test_alat_bus_pada_label_gi(win, view):
    chip = next(it for it in view.scene().items() if it.__class__.__name__ == "ChipItem" and it.kind == "bus" and it.ident == "sgg")
    n = len(win.doc.net.buses)
    win.state.request_tool("bus")
    chip.on_pick("bus", "sgg")
    assert len(win.doc.net.buses) == n + 1 and win.doc.net.buses[-1].site == win.doc.net.bus("sgg").site


def test_alat_bus_di_skematik_tidak_menambah_bus_ke_gi(win):
    n = len(win.doc.net.buses)
    win.state.request_tool("bus")
    win.state.pick_bus("sgg")
    assert len(win.doc.net.buses) == n and win.doc.selection == ("bus", "sgg")


def test_pick_site_bus_tidak_ada(win, view):
    """Adegan lama dapat memuat GI yang sudah dihapus: alat Bus tetap aktif dan model tidak berubah."""
    n = len(win.doc.past)
    win.state.request_tool("bus")
    win.state.pick_site("tidak-ada")
    assert len(win.doc.past) == n and win.state.tool == "bus"


# ---------------------------------------------------------------- titik belok
BENDS = ((-0.6, 109.6), (-0.6, 110.4))  # L-03 (PNK-SGG) berbelok ke selatan: tiga ruas, ruas kedua mendatar


def bent_model(win, route=BENDS, extra=()):
    """Model contoh dengan rute L-03 dan sirkuit sejajar `extra` (id) yang serute, semua GI terlihat."""
    import dataclasses

    net = win.doc.net.clone()
    l03 = net.get("line", "L-03")
    l03.route = route
    net.lines += [dataclasses.replace(l03, id=i) for i in extra]
    win.doc.replace_model(net, "uji titik belok")
    win.state.map_fit()
    pump()


def handles(view) -> list:
    from nusagrid.ui.map_edit import BendHandle

    return sorted((it for it in view.scene().items() if isinstance(it, BendHandle)), key=lambda h: (h.line_id, h.index))


def select_line(win, ident="L-03"):
    win.state.select_el("line", ident)
    pump()


def route_of(win, ident="L-03"):
    return win.doc.net.get("line", ident).route


def double_click(view, p: QPointF):
    """Klik ganda seperti dari sistem: tekan, lepas, klik ganda, lepas."""
    mouse(view, PRESS, p)
    release(view, p)
    mouse(view, DBL, p)
    release(view, p)


def test_pegangan_hanya_saluran_terpilih(win, view):
    bent_model(win, extra=("L-03B",))
    assert handles(view) == []
    select_line(win)
    got = handles(view)
    assert [(h.line_id, h.index) for h in got] == [("L-03", 0), ("L-03", 1)]
    z = view.scene_zoom()
    for h, (la, lo) in zip(got, BENDS):  # pada rute yang disunting, bukan pada garis sirkuit yang digeser 5 px
        x, y = project(la, lo, z)
        assert (h.scenePos().x(), h.scenePos().y()) == pytest.approx((x, y), abs=1e-6)
    chips = [it for it in view.scene().items() if it.__class__.__name__ == "ChipItem"]
    nodes = site_nodes(view)
    assert all(max(chips[0].zValue(), nodes[0].zValue()) < h.zValue() for h in got)  # di atas label dan titik GI
    select_line(win, "L-04")  # tanpa titik belok
    assert handles(view) == []
    select_line(win)
    win.doc.select(None)
    pump()
    assert handles(view) == []


def test_klik_ganda_menambah_belok(win, view):
    from nusagrid.ui.canvas import ChipItem, PolyItem

    bent_model(win)
    n = len(win.doc.past)
    q = vp_of_geo(view, -0.6, 109.8)  # seperempat ruas kedua, jauh dari label
    top = next(it for it in view.items(q.toPoint()) if it.__class__.__name__ in ("PolyItem", "ChipItem", "SiteNode"))
    assert isinstance(top, PolyItem) and top.ident == "L-03"
    want = normalize_geo(*view.geo_at(q))
    double_click(view, q)
    assert route_of(win) == (BENDS[0], want, BENDS[1])
    assert len(win.doc.past) == n + 1 and win.doc.selection == ("line", "L-03")
    # label kode di ruas yang sama: klik ganda pada label sama dengan klik ganda pada garis di bawahnya
    chip = next(it for it in view.scene().items()
                if isinstance(it, ChipItem) and it.kind == "line" and it.ident == "L-03")
    c = vp_of(view, chip.sceneBoundingRect().center())
    at = normalize_geo(*view.geo_at(c))
    assert BENDS[0][1] < want[1] < at[1] < BENDS[1][1]  # label di ruas antara titik baru dan titik belok kedua
    double_click(view, c)
    got = route_of(win)
    assert len(got) == 4 and got[:2] == (BENDS[0], want) and got[3] == BENDS[1]
    assert got[2][0] == BENDS[0][0]  # di garis (ruas mendatar), walau pusat label sedikit di sampingnya
    assert got[2][1] == pytest.approx(at[1], abs=1e-3)
    assert len(win.doc.past) == n + 2 and win.doc.selection == ("line", "L-03")
    # GI dan ruang kosong: tidak ada yang berubah
    before = win.doc.net.clone()
    double_click(view, center_of(view, "sgg"))
    double_click(view, QPointF(empty_viewport_point(view)))
    assert route_of(win) == got and len(win.doc.past) == n + 2
    assert geo_state(win.doc) == [(b.id, b.lat, b.lon) for b in before.buses]


def test_klik_ganda_alat_lain_tidak_menambah_belok(win, view):
    bent_model(win)
    n = len(win.doc.past)
    win.state.set_tool("line")
    pump()
    mouse(view, DBL, vp_of_geo(view, -0.6, 109.8))
    release(view, vp_of_geo(view, -0.6, 109.8))
    assert route_of(win) == BENDS and len(win.doc.past) == n


def press_handle(view, index) -> QPointF:
    h = handles(view)[index]
    p = vp_of(view, h.scenePos()) + GRAB
    mouse(view, PRESS, p)
    pump()
    return p


def test_seret_pegangan(win, view):
    bent_model(win)
    select_line(win)
    n = len(win.doc.past)
    p = press_handle(view, 1)
    assert win.doc.selection == ("line", "L-03")
    move(view, p + STEP / 2)
    move(view, p + STEP)
    assert view.editor.active and route_of(win) == BENDS
    want = normalize_geo(*view.geo_at(p + STEP - GRAB))
    release(view, p + STEP)
    assert route_of(win) == (BENDS[0], want) and len(win.doc.past) == n + 1
    assert win.doc.selection == ("line", "L-03")
    assert [h.index for h in handles(view)] == [0, 1]
    win.doc.undo()
    pump()
    assert route_of(win) == BENDS
    # Esc membatalkan tanpa langkah riwayat
    p = press_handle(view, 0)
    move(view, p + STEP)
    assert view.editor.active
    key(win, Qt.Key.Key_Escape)
    assert not view.editor.active and win.doc.selection == ("line", "L-03")
    release(view, p + STEP)
    assert route_of(win) == BENDS and len(win.doc.past) == n


def test_pratinjau_pegangan(win, view):
    """Bayangan pegangan di kursor dengan garis ke titik sebelum dan sesudahnya pada rute."""
    bent_model(win)
    select_line(win)
    p = press_handle(view, 0)
    move(view, p + STEP)
    k = 2.0 ** view.scene_zoom()
    got = {(round(x * k, 6), round(y * k, 6)) for x, y in view.editor._drag.links}
    z = view.scene_zoom()
    pnk = win.doc.net.bus("pnk")
    want = {tuple(round(v, 6) for v in project(la, lo, z)) for la, lo in ((pnk.lat, pnk.lon), BENDS[1])}
    assert got == want
    assert has_ink(paint_editor(view), p + STEP - GRAB)
    view.editor.cancel()


def test_klik_kanan_hapus_belok(win, view, monkeypatch):
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtWidgets import QApplication, QMenu

    bent_model(win)
    select_line(win)
    n = len(win.doc.past)
    menu = view.editor.bend_menu("L-03", 0)
    assert [a.text() for a in menu.actions()] == ["Hapus titik belok"]
    menu.actions()[0].trigger()
    pump()
    assert route_of(win) == (BENDS[1],) and len(win.doc.past) == n + 1
    # klik kanan pada pegangan membuka menu yang sama
    shown = []

    made = view.editor.bend_menu

    def spy(line_id, index) -> QMenu:
        menu = made(line_id, index)

        def fake_exec(*_a):  # menu tidak benar-benar dibuka: aksi pertama langsung dipilih
            shown.append([a.text() for a in menu.actions()])
            menu.actions()[0].trigger()

        menu.exec = fake_exec
        return menu

    monkeypatch.setattr(view.editor, "bend_menu", spy)
    h = handles(view)
    assert [(x.line_id, x.index) for x in h] == [("L-03", 0)]
    pos = vp_of(view, h[0].scenePos()).toPoint()
    QApplication.sendEvent(view.viewport(), QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos,
                                                              view.viewport().mapToGlobal(pos)))
    pump()
    assert shown == [["Hapus titik belok"]]
    assert route_of(win) is None and len(win.doc.past) == n + 2
    assert win.doc.selection == ("line", "L-03") and handles(view) == []
    # klik kanan di luar pegangan: tanpa menu (langsung ke tampilan; diteruskan ke jendela, menu jendela akan tampil)
    view.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, view.viewport().mapToGlobal(pos)))
    assert len(shown) == 1


def test_belok_tetap_saat_gi_pindah(win, view):
    bent_model(win)
    select_line(win)
    start = center_of(view, "sgg")
    cur = start_drag(view)
    release(view, cur)
    assert_at(view, "sgg", start + STEP)
    assert route_of(win) == BENDS
    select_line(win)
    z = view.scene_zoom()
    path = view.line_path("L-03")
    for got, (la, lo) in zip(path[1:-1], BENDS):
        assert got == pytest.approx(project(la, lo, z), abs=1e-6)
    end = vp_of(view, QPointF(*path[-1]))
    assert abs(end.x() - (start + STEP).x()) <= 1.0 and abs(end.y() - (start + STEP).y()) <= 1.0
    assert len(handles(view)) == 2


def test_klik_ganda_label_hasil_menambah_belok_di_garis(win, view):
    """Label hasil aliran daya dapat terletak di samping garis: titik belok baru tetap di garis, bukan di label."""
    from test_ui_geomap import seg_dist

    from nusagrid.ui.canvas import ChipItem

    bent_model(win)
    win.state.run_power_flow()
    pump()
    chips = [c for c in view.scene().items() if isinstance(c, ChipItem) and c.result and c.ident == "L-03"]
    assert len(chips) == 1
    n = len(win.doc.past)
    z = view.scene_zoom()
    pnk, sgg = win.doc.net.bus("pnk"), win.doc.net.bus("sgg")
    route = [project(la, lo, z) for la, lo in ((pnk.lat, pnk.lon), *BENDS, (sgg.lat, sgg.lon))]
    box = chips[0].sceneBoundingRect()
    # titik label yang paling jauh dari garis (tetap di dalam label)
    far = max((QPointF(box.left() + box.width() * i / 8, box.top() + box.height() * j / 4)
               for i in range(1, 8) for j in range(1, 4)),
              key=lambda q: min(seg_dist((q.x(), q.y()), a, b) for a, b in zip(route, route[1:])))
    q = vp_of(view, far)
    assert view.pick_item_at(q) is chips[0]
    off = min(seg_dist((far.x(), far.y()), a, b) for a, b in zip(route, route[1:]))
    double_click(view, q)
    got = route_of(win)
    assert len(got) == 3 and len(win.doc.past) == n + 1 and win.doc.selection == ("line", "L-03")
    new = next(p for p in got if p not in BENDS)
    assert new == normalize_geo(*new)
    x, y = project(*new, z)
    assert min(seg_dist((x, y), a, b) for a, b in zip(route, route[1:])) < 0.5  # di garis
    assert off > 3.0  # label memang di samping garis: tanpa proyeksi titiknya melompat sejauh ini


def test_belok_baru_di_bawah_label_dapat_diseret_dan_dihapus(win, view, monkeypatch):
    """Klik ganda pada label kode saluran lurus menaruh titik belok di bawah label itu; pegangannya tetap dapat
    diseret dan diklik kanan (pegangan di atas label, dan menang atas butir lain di titik yang sama)."""
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtWidgets import QApplication

    from nusagrid.ui.canvas import ChipItem

    assert route_of(win, "L-04") is None
    n = len(win.doc.past)
    chip = next(it for it in view.scene().items()
                if isinstance(it, ChipItem) and it.kind == "line" and it.ident == "L-04" and not it.result)
    double_click(view, vp_of(view, chip.sceneBoundingRect().center()))
    assert len(route_of(win, "L-04")) == 1 and len(win.doc.past) == n + 1
    assert win.doc.selection == ("line", "L-04")
    (h,) = handles(view)
    chip = next(it for it in view.scene().items()
                if isinstance(it, ChipItem) and it.kind == "line" and it.ident == "L-04" and not it.result)
    hp = vp_of(view, h.scenePos())
    assert chip.sceneBoundingRect().contains(h.scenePos())  # label tergambar di atas titik baru
    # seret pegangan
    p = hp + GRAB
    mouse(view, PRESS, p)
    pump()
    move(view, p + STEP / 2)
    move(view, p + STEP)
    assert view.editor.active
    want = normalize_geo(*view.geo_at(p + STEP - GRAB))
    release(view, p + STEP)
    assert route_of(win, "L-04") == (want,) and len(win.doc.past) == n + 2
    # kembalikan ke bawah label, lalu klik kanan dan hapus
    win.doc.undo()
    pump()
    (h,) = handles(view)
    made = view.editor.bend_menu

    def spy(line_id, index):
        menu = made(line_id, index)

        def fake_exec(*_a):
            next(a for a in menu.actions() if a.text() == "Hapus titik belok").trigger()

        menu.exec = fake_exec
        return menu

    monkeypatch.setattr(view.editor, "bend_menu", spy)
    pos = vp_of(view, h.scenePos()).toPoint()
    QApplication.sendEvent(view.viewport(), QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos,
                                                              view.viewport().mapToGlobal(pos)))
    pump()
    assert route_of(win, "L-04") is None and handles(view) == []

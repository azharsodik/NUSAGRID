"""Penataan otomatis berlapis (core/layout.py)."""
from nusagrid.core.constants import BAR_H
from nusagrid.core.document import Document
from nusagrid.core.import_mpc import import_matpower
from nusagrid.core.layout import auto_layout, count_crossings, layered_layout
from nusagrid.core.model import Bus

# Jumlah silang tata letak lama (auto_layout sebelum Task 5, 4 bus per baris) pada case118:
# diukur di commit dasar dengan count_crossings yang sama (garis antarpusat batang bus)
# pada hasil import_matpower("tests/data/matpower/case118.m").
CROSSINGS_OLD_CASE118 = 750


def _case118():
    net = import_matpower("tests/data/matpower/case118.m").net
    layered_layout(net, only_unplaced=False)
    return net


def test_tata_118_tanpa_tumpuk():
    net = _case118()
    rects = [(b.x, b.y, b.x + b.w, b.y + BAR_H + 16) for b in net.buses]
    assert all(b.w >= max(100, 7 * len(b.nm)) for b in net.buses)
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            a, b = rects[i], rects[j]
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (net.buses[i].id, net.buses[j].id)


def test_tata_118_silang_lebih_sedikit():
    n = count_crossings(_case118())
    assert n < CROSSINGS_OLD_CASE118, n


def test_tata_hanya_bus_tanpa_posisi():
    d = Document()
    net = d.net.clone()
    net.buses.append(Bus("zz1", "Bus Baru 1", 150, "PQ", 2026))
    net.buses.append(Bus("zz2", "Bus Baru 2", 150, "PQ", 2026))
    before = {b.id: (b.x, b.y, b.w) for b in net.buses}
    assert layered_layout(net, True) == 2
    for b in net.buses:
        if b.id in ("zz1", "zz2"):
            assert (b.x, b.y) != (0, 0)
        else:
            assert (b.x, b.y, b.w) == before[b.id]
    assert auto_layout(net) == 0


def test_layout_memakai_saklar_dan_trafo3():
    """Bus yang hanya tersambung lewat saklar bus-bus atau trafo tiga belitan ikut lapisan komponennya."""
    from nusagrid.core.layout import LAYER_GAP, Y0
    from nusagrid.core.model import Line, Network, Switch, Trafo3

    net = Network(
        buses=[Bus("A", "GI A", 150, "Slack", 2026), Bus("B", "GI B", 150, "PQ", 2026),
               Bus("B2", "GI B2", 150, "PQ", 2026), Bus("M", "GI M", 70, "PQ", 2026),
               Bus("L", "GI L", 20, "PQ", 2026)],
        lines=[Line("L-01", "A", "B", 150, 10.0, None, 0.1, 0.4, 200.0, 2026)],
        switches=[Switch("S-01", "Kopel B-B2", "B", "B2", "bb", True, 2026)],
        trafo3s=[Trafo3("T3-01", "IBT", "A", "M", "L", 100, 100, 50, 12, 20, 8, 2026)],
    )
    assert layered_layout(net, only_unplaced=False) == 5
    y = {b.id: b.y for b in net.buses}
    assert y["A"] == Y0
    assert y["B"] == y["M"] == y["L"] == Y0 + LAYER_GAP  # tetangga A lewat saluran dan trafo tiga belitan
    assert y["B2"] == Y0 + 2 * LAYER_GAP  # di bawah B, tersambung lewat saklar


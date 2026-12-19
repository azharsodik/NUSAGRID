"""Tata letak diagram satu garis: penataan otomatis berlapis dan penghitung persilangan."""
from __future__ import annotations

from collections import deque

from .constants import BAR_H
from .model import Network

X0 = 40.0
Y0 = 84.0
LAYER_GAP = 125.0  # jarak antarlapisan (y)
BAR_GAP = 40.0  # jarak antarbatang dalam satu lapisan
BLOCK_GAP = 80.0  # jarak antarkomponen (blok horizontal)
MIN_W = 100.0
CHAR_W = 7.0  # lebar minimal per karakter nama bus
SWEEPS = 4


def unplaced(b) -> bool:
    return not b.x and not b.y


def _bar_w(b) -> float:
    return float(max(MIN_W, CHAR_W * len(b.nm or "")))


def _adjacency(net: Network) -> dict:
    """Tetangga gambar per bus: saluran, trafo, saklar bus-bus (terbuka atau tertutup), dan trafo tiga belitan
    (HV ke MV dan HV ke LV). Saklar bus-cabang tidak menambah sambungan: cabangnya sudah dihitung."""
    adj: dict = {b.id: [] for b in net.buses}
    pairs = [(e.a, e.b) for _, e in net.links()]
    pairs += [(s.a, s.b) for s in net.switches if s.et == "bb"]
    pairs += [p for t in net.trafo3s for p in ((t.hv, t.mv), (t.hv, t.lv))]
    for a, b in pairs:
        if a in adj and b in adj and a != b:
            adj[a].append(b)
            adj[b].append(a)
    return adj


def _components(todo: list, adj: dict, by_id: dict, order: dict) -> list:
    """Komponen terhubung dari bus `todo`; Slack dan bus bersambungan terbanyak didahulukan.
    Setiap komponen berupa daftar lapisan hasil BFS (lapisan = daftar id bus)."""
    ids = {b.id for b in todo}

    def prio(bid: str):
        return (0 if by_id[bid].tp == "Slack" else 1, -len(adj[bid]), order[bid])

    comps: list = []
    seen: set = set()
    for start in sorted(ids, key=prio):
        if start in seen:
            continue
        layers: list = []
        seen.add(start)
        q = deque([(start, 0)])
        while q:
            bid, depth = q.popleft()
            while len(layers) <= depth:
                layers.append([])
            layers[depth].append(bid)
            for nb in sorted(adj[bid], key=lambda i: (-by_id[i].kv, order[i])):
                if nb in ids and nb not in seen:
                    seen.add(nb)
                    q.append((nb, depth + 1))
        comps.append(layers)
    return comps


def _order_layers(layers: list, adj: dict, by_id: dict, order: dict) -> None:
    """Urutkan dalam lapisan: kelompok kV (tertinggi di kiri), lalu barycenter, 4 sapuan bolak-balik."""
    for layer in layers:
        layer.sort(key=lambda i: (-by_id[i].kv, order[i]))
    layer_of = {bid: d for d, layer in enumerate(layers) for bid in layer}

    def frac() -> dict:
        return {bid: (k + 0.5) / len(layer) for layer in layers for k, bid in enumerate(layer)}

    for s in range(SWEEPS):
        down = s % 2 == 0
        rng = range(1, len(layers)) if down else range(len(layers) - 2, -1, -1)
        for d in rng:
            ref = d - 1 if down else d + 1
            pos = frac()
            cur = pos

            def bary(bid: str):
                ps = [pos[n] for n in adj[bid] if layer_of.get(n) == ref]
                return sum(ps) / len(ps) if ps else cur[bid]

            layers[d].sort(key=lambda i: (-by_id[i].kv, bary(i), order[i]))


def layered_layout(net: Network, only_unplaced: bool = True) -> int:
    """Tata bus berlapis (BFS dari Slack). Mengembalikan jumlah bus yang ditempatkan.

    Dengan `only_unplaced` bus yang sudah punya posisi tidak disentuh; bus baru ditaruh di bawah
    bus yang sudah ada. Satu komponen terhubung menjadi satu blok horizontal.
    """
    todo = [b for b in net.buses if unplaced(b)] if only_unplaced else list(net.buses)
    if not todo:
        return 0
    adj = _adjacency(net)
    order = {b.id: i for i, b in enumerate(net.buses)}
    by_id = net.bus_map()
    todo_ids = {b.id for b in todo}
    fixed = [b for b in net.buses if b.id not in todo_ids]
    y0 = Y0
    if fixed:
        y0 = max(Y0, max(b.y for b in fixed) + LAYER_GAP)
    for b in todo:
        b.w = _bar_w(b)
    x_off = X0
    for layers in _components(todo, adj, by_id, order):
        _order_layers(layers, adj, by_id, order)
        widths = [sum(by_id[i].w for i in layer) + BAR_GAP * (len(layer) - 1) for layer in layers]
        block = max(widths)
        for d, layer in enumerate(layers):
            x = x_off + (block - widths[d]) / 2
            for bid in layer:
                b = by_id[bid]
                b.x = float(round(x))
                b.y = float(round(y0 + d * LAYER_GAP))
                x += b.w + BAR_GAP
        x_off += block + BLOCK_GAP
    return len(todo)


def auto_layout(net: Network) -> int:
    """Nama lama: tata bus yang belum punya posisi."""
    return layered_layout(net, True)


def _orient(p, q, r) -> int:
    v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return (v > 1e-9) - (v < -1e-9)


def count_crossings(net: Network) -> int:
    """Jumlah pasangan cabang (garis antarpusat batang bus) yang saling memotong.
    Pasangan yang berbagi bus tidak dihitung."""
    by_id = net.bus_map()
    segs = []
    for _, e in net.links():
        a, b = by_id.get(e.a), by_id.get(e.b)
        if a is None or b is None:
            continue
        segs.append((e.a, e.b, (a.x + a.w / 2, a.y + BAR_H / 2), (b.x + b.w / 2, b.y + BAR_H / 2)))
    n = 0
    for i in range(len(segs)):
        a1, b1, p, q = segs[i]
        for j in range(i + 1, len(segs)):
            a2, b2, r, s = segs[j]
            if a1 == a2 or a1 == b2 or b1 == a2 or b1 == b2:
                continue
            if _orient(p, q, r) * _orient(p, q, s) < 0 and _orient(r, s, p) * _orient(r, s, q) < 0:
                n += 1
    return n

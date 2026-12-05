"""Tata letak awal diagram satu garis untuk bus yang belum punya posisi (mis. hasil impor)."""
from __future__ import annotations

from collections import deque

from .model import Network


def unplaced(b) -> bool:
    return not b.x and not b.y


def auto_layout(net: Network, x0: float = 40, y0: float = 84, col_w: float = 190, row_h: float = 125, per_row: int = 4) -> int:
    """Isi posisi bus yang belum ditempatkan. Mengembalikan jumlah bus yang ditempatkan.

    Bus disusun per lapisan hasil penelusuran lebar dari bus dengan sambungan terbanyak
    (Slack didahulukan); tegangan tinggi lebih dahulu di setiap lapisan. Bus yang sudah punya
    posisi tidak diubah. Hasilnya hanya titik awal, pengguna dapat menggeser bus.
    """
    todo = [b for b in net.buses if unplaced(b)]
    if not todo:
        return 0
    adj: dict = {b.id: [] for b in net.buses}
    for _, e in net.links():
        if e.a in adj and e.b in adj:
            adj[e.a].append(e.b)
            adj[e.b].append(e.a)
    order = {b.id: i for i, b in enumerate(net.buses)}
    by_id = net.bus_map()

    def prio(bid: str):
        b = by_id[bid]
        return (0 if b.tp == "Slack" else 1, -len(adj[bid]), order[bid])

    layers: list = []
    seen: set = set()
    for start in sorted((b.id for b in todo), key=prio):
        if start in seen:
            continue
        q = deque([(start, 0)])
        seen.add(start)
        while q:
            bid, depth = q.popleft()
            while len(layers) <= depth:
                layers.append([])
            layers[depth].append(bid)
            for nb in sorted(adj[bid], key=lambda i: (-by_id[i].kv, order[i])):
                if nb not in seen and unplaced(by_id[nb]):
                    seen.add(nb)
                    q.append((nb, depth + 1))
    row = 0
    placed = 0
    for layer in layers:
        layer = sorted(layer, key=lambda i: (-by_id[i].kv, order[i]))
        for k in range(0, len(layer), per_row):
            for j, bid in enumerate(layer[k : k + per_row]):
                b = by_id[bid]
                b.x = x0 + j * col_w
                b.y = y0 + row * row_h
                b.w = b.w or 120
                placed += 1
            row += 1
    return placed

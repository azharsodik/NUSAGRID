"""Ukur waktu aliran daya dan penggambaran hasil pada model sintetis besar (alat pengembang).

Pemakaian, dari folder proyek:

    python tools/measure_large_model.py            kisi 15 x 15 bus (225 bus, 420 saluran)
    python tools/measure_large_model.py 10         kisi 10 x 10
    python tools/measure_large_model.py 20 --no-ui hanya mesin hitung dan model label, tanpa jendela

Model berupa kisi n x n bus 150 kV: saluran antartetangga 12 km, beban 15 MW pada tiap bus, bus pojok kiri atas sebagai
slack, dan pembangkit di setiap bus pada baris dan kolom kelipatan tiga. Koordinat skematik dan peta dibuat rapat
sehingga penempatan label berada pada keadaan terburuk (hampir tidak ada calon bebas tabrakan). Angka yang dicetak
adalah waktu dinding pada komputer ini, jadi pakai untuk membandingkan sebelum dan sesudah perubahan, bukan sebagai
janji. Perhitungan aliran daya di aplikasi berjalan di utas antarmuka, sehingga jumlah "UiState.run_power_flow" adalah
lama jendela tidak menanggapi.
"""
from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nusagrid.core.model import Bus, Gen, Line, Load, Network  # noqa: E402
from nusagrid.engine import run_power_flow  # noqa: E402
from nusagrid.engine.overlay import Overlay  # noqa: E402


def grid(n: int) -> Network:
    buses, lines, gens, loads = [], [], [], []
    for i in range(n):
        for j in range(n):
            bid = f"b{i:02d}{j:02d}"
            kind = "Slack" if (i, j) == (0, 0) else ("PV" if i % 3 == 0 and j % 3 == 0 else "PQ")
            buses.append(Bus(bid, f"GI {bid}", 150, kind, 2000, x=60 + j * 110, y=60 + i * 90, w=60, site=bid, lat=1.95 - i * 0.29, lon=108.5 + j * 0.3))
            loads.append(Load(f"D-{bid}", f"Beban {bid}", bid, 15.0, 0.95))
            if kind != "PQ":
                gens.append(Gen(f"G-{bid}", f"PLTU {bid}", "coal", 300.0, 2000, None, bid))
            if j + 1 < n:
                lines.append(Line(f"L-h{i:02d}{j:02d}", bid, f"b{i:02d}{j + 1:02d}", 150, 12.0, "hawk", 0.1, 0.4, 400.0, 2000, 1))
            if i + 1 < n:
                lines.append(Line(f"L-v{i:02d}{j:02d}", bid, f"b{i + 1:02d}{j:02d}", 150, 12.0, "hawk", 0.1, 0.4, 400.0, 2000, 1))
    return Network(buses=buses, lines=lines, gens=gens, loads=loads)


def timed(label: str, fn, rep: int = 1):
    t0 = time.perf_counter()
    out = None
    for _ in range(rep):
        out = fn()
    print(f"{label:<52s}{(time.perf_counter() - t0) / rep * 1000:9.0f} ms")
    return out


def main(argv: list) -> int:
    args = [a for a in argv if not a.startswith("--")]
    n = int(args[0]) if args else 15
    net = grid(n)
    print(f"model: {len(net.buses)} bus, {len(net.lines)} saluran, {len(net.gens)} pembangkit, {len(net.loads)} beban")
    res = timed("mesin: run_power_flow", lambda: run_power_flow(net, 2026))
    print(f"   status {res.status}, {len(res.islands)} pulau, {res.islands[0].iterations if res.islands else '-'} iterasi")
    ov = timed("Overlay(result)", lambda: Overlay(res), rep=5)
    timed("label semua bus dan saluran (Tag)", lambda: ([ov.bus(b.id) for b in net.buses], [ov.branch("line", x.id) for x in net.lines]), rep=3)
    if "--no-ui" in argv:
        return 0

    from PySide6.QtWidgets import QApplication

    from nusagrid.app import create_app

    create_app([])
    from nusagrid.ui.canvas import ChipItem, Occupancy
    from nusagrid.ui.main_window import MainWindow
    from nusagrid.ui.theme import theme

    def pump(k: int = 8) -> None:
        for _ in range(k):
            QApplication.processEvents()

    theme.set("light")
    win = MainWindow()
    win.resize(1440, 900)
    win.show()
    pump()
    timed("Document.replace_model", lambda: (win.doc.replace_model(net, "uji kinerja"), pump())[0])
    panes = {"skema": win.diagram, "geo": win.map}
    for view, pane in panes.items():
        win.state.set_view(view)
        pump()
        timed(f"{view}: bangun ulang tanpa hasil", lambda p=pane: (p.refresh(), pump())[0], rep=2)
    timed("UiState.run_power_flow (hitung dan gambar tampilan aktif)", lambda: (win.state.run_power_flow(), pump())[0])
    for view, pane in panes.items():
        win.state.set_view(view)
        pump()
        count = sum(1 for it in pane.view.scene().items() if isinstance(it, ChipItem) and it.result)
        Occupancy._memo.clear()
        timed(f"{view}: bangun ulang dengan hasil, pertama ({count} label)", lambda p=pane: (p.refresh(), pump())[0])
        timed(f"{view}: bangun ulang yang sama (ingatan penempatan terpakai)", lambda p=pane: (p.refresh(), pump())[0], rep=2)
        picks = [("bus", net.buses[1].id), ("bus", net.buses[2].id), ("line", net.lines[0].id)]
        t0 = time.perf_counter()
        for k, i in picks:
            win.state.select_el(k, i)
            pump()
        print(f"{view + ': ganti pilihan elemen (rata-rata per pilihan)':<52s}{(time.perf_counter() - t0) / len(picks) * 1000:9.0f} ms")
    win.state.set_view("tabel")
    pump()
    for kind in ("bus", "line"):
        timed(f"tabel {kind}: segarkan dengan kolom hasil", lambda k=kind: (win.state.set_table(k), pump())[0], rep=2)
    win.doc.dirty = False
    win.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

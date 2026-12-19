"""Periksa tabrakan label hasil aliran daya pada skematik dan peta, tanpa toleransi (alat pengembang).

Pemakaian, dari folder proyek:

    python tools/probe_label_overlap.py            ketiga varian (2026, 2030, 2035) pada dua ukuran jendela
    python tools/probe_label_overlap.py 2035       satu varian saja

Setiap label hasil dibandingkan dengan semua butir lain yang melaporkan ruang pakainya (label, teks, simbol, titik
lokasi). Tes `tests/test_ui_overlay.py` memberi toleransi 12 px persegi untuk butir selain label supaya tidak rapuh
terhadap selisih metrik huruf antarplatform; alat ini menunjukkan semua irisan, sekecil apa pun, sehingga cocok dipakai
setelah mengubah calon posisi pada `ui/schematic.py` atau `ui/geomap.py`. Keluaran: satu baris per tampilan dan
ukuran, lalu jumlah seluruh temuan. Kode keluar 1 bila ada temuan.
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from nusagrid.app import create_app  # noqa: E402

app = create_app([])

from nusagrid.ui.canvas import ChipItem  # noqa: E402
from nusagrid.ui.geomap import GeoView  # noqa: E402
from nusagrid.ui.main_window import MainWindow  # noqa: E402
from nusagrid.ui.theme import theme  # noqa: E402

SIZES = ((1440, 900), (1280, 620))


def pump(n: int = 8) -> None:
    for _ in range(n):
        QApplication.processEvents()


def probe(view) -> list:
    """Daftar temuan: label keluar kanvas, atau irisan label dengan butir lain (nama butir, lebar, tinggi irisan)."""
    scene = view.scene()
    # kanvas yang terlihat: seluruh diagram, atau viewport peta (adegan peta selebar dunia)
    area = view.mapToScene(view.viewport().rect()).boundingRect() if isinstance(view, GeoView) else scene.sceneRect()
    issues = []
    for chip in (it for it in scene.items() if isinstance(it, ChipItem) and it.result):
        r = chip.occupied_rect()
        if not area.contains(r):
            issues.append((chip.text, "di luar kanvas"))
        for other in scene.items():
            if other is chip or not hasattr(other, "occupied_rect"):
                continue
            ro = other.occupied_rect()
            if r.intersects(ro):
                cut = r.intersected(ro)
                name = getattr(other, "text", None) or getattr(other, "ident", None) or type(other).__name__
                issues.append((chip.text, f"{type(other).__name__} {name}", round(cut.width(), 1), round(cut.height(), 1)))
    return issues


def main(argv: list) -> int:
    years = [int(a) for a in argv] or [2026, 2030, 2035]
    total = 0
    for year in years:
        for w, h in SIZES:
            theme.set("light")
            win = MainWindow()
            win.resize(w, h)
            win.show()
            pump()
            win.state.set_year(year)
            pump()
            win.state.run_power_flow()
            pump()
            for name, view_name in (("skematik", "skema"), ("peta", "geo")):
                win.state.set_view(view_name)
                pump()
                view = win.diagram.view if view_name == "skema" else win.map.view
                found = probe(view)
                total += len(found)
                print(f"{name:<9s}{year}  {w}x{h}  label hasil {sum(1 for it in view.scene().items() if isinstance(it, ChipItem) and it.result):3d}  temuan {len(found)}  {found if found else ''}")
            win.doc.dirty = False
            win.close()
    print("JUMLAH TEMUAN", total)
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

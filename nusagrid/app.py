"""Titik masuk aplikasi NUSAGRID."""
from __future__ import annotations

import importlib.util
import sys
import threading
from typing import Optional

from PySide6.QtWidgets import QApplication

from .ui.resources import app_icon, register_fonts, sans
from .ui.theme import apply_to_app


def create_app(argv: Optional[list] = None) -> QApplication:
    """Buat QApplication dengan font, gaya, ikon, dan tema NUSAGRID."""
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("NUSAGRID")
    app.setOrganizationName("NUSAGRID")
    app.setStyle("Fusion")
    register_fonts()
    app.setFont(sans(13, 400))
    app.setWindowIcon(app_icon())
    apply_to_app()
    return app


def warm_engines() -> Optional[threading.Thread]:
    """Muat pandapower dan siapkan cetakan jaringan kosongnya di utas latar.

    Memuat pandapower butuh beberapa detik (sekitar 2 sampai 5 s). Tanpa pemanasan, biaya itu jatuh pada aliran daya
    pertama dan membekukan jendela. Utas ini daemon, sehingga tidak menahan aplikasi saat ditutup; bila pengguna
    menghitung sebelum utas selesai, impor di utas utama menunggu sisa waktunya saja. Tanpa pandapower terpasang
    tidak ada yang dimuat (None).
    """
    if importlib.util.find_spec("pandapower") is None:
        return None

    def _warm() -> None:
        try:
            from .engine import pp_net

            with pp_net.quiet():
                pp_net.empty()  # memuat pandapower dan membuat cetakan 50 Hz, 100 MVA
        except Exception:  # pemanasan hanya mempercepat; kegagalan muncul lagi (dengan pesan) saat menghitung
            pass

    th = threading.Thread(target=_warm, name="nusagrid-warm-engines", daemon=True)
    th.start()
    return th


def fit_to_screen(win) -> None:
    """Perkecil ukuran awal jendela agar muat di area layar yang tersedia (tidak di bawah ukuran minimum).

    Dipanggil hanya dari `main`, bukan dari konstruktor jendela, agar pengujian tetap memakai ukuran baku.
    """
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QGuiApplication

    screen = QGuiApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    # sisakan ruang untuk bingkai dan bilah judul sistem, yang tidak termasuk dalam ukuran isi jendela
    room = QSize(avail.width() - 16, avail.height() - 48)
    win.resize(win.size().boundedTo(room).expandedTo(win.minimumSize()))


def main(argv: Optional[list] = None) -> int:
    app = create_app(argv)
    from .ui.main_window import MainWindow

    win = MainWindow()
    fit_to_screen(win)
    win.show()
    warm_engines()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

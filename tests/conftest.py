import json
import os
import sys

# Uji antarmuka berjalan tanpa layar: harus ditetapkan sebelum Qt dimuat.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Setiap perintah Document memeriksa bahwa model aktif (dan riwayat undo yang berbagi elemen dengannya) tidak ikut
# berubah. Dimatikan pada uji waktu karena sidik model 2.000 bus ikut terukur.
os.environ.setdefault("NUSAGRID_HISTORY_CHECK", "0" if os.environ.get("NUSAGRID_PERF") == "1" else "1")

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden", "network_golden.json")


@pytest.fixture(scope="session")
def golden():
    with open(GOLDEN, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- fixture antarmuka
def pump(n: int = 6) -> None:
    from PySide6.QtWidgets import QApplication

    for _ in range(n):
        QApplication.processEvents()


def wait_ts(win, limit: float = 10.0) -> float:
    """Putar peristiwa sampai hitungan deret waktu di latar selesai; kembalikan selang terbesar antar putaran
    (detik)."""
    import time

    from PySide6.QtCore import QCoreApplication

    worst, start = 0.0, time.perf_counter()
    last = start
    while win.state.ts_running:
        QCoreApplication.processEvents()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        assert now - start < limit, "hitungan deret waktu tidak selesai"
        time.sleep(0.002)
    pump()
    return worst


@pytest.fixture(scope="session")
def qapp_session(tmp_path_factory):
    """QApplication tunggal untuk seluruh sesi uji. Pengaturan pengguna dialihkan ke berkas INI di folder sementara:
    di Windows format bawaan adalah registri, yang tidak dapat dialihkan setPath."""
    from PySide6.QtCore import QSettings

    cfg = tmp_path_factory.mktemp("config")
    os.environ["XDG_CONFIG_HOME"] = str(cfg)
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    for fmt in (QSettings.Format.NativeFormat, QSettings.Format.IniFormat):
        QSettings.setPath(fmt, QSettings.Scope.UserScope, str(cfg))
    from nusagrid.app import create_app

    return create_app([])


@pytest.fixture
def win(qapp_session):
    """Jendela utama baru berisi model contoh, tema terang, tampil dan sudah mengendap."""
    from nusagrid.ui.main_window import MainWindow
    from nusagrid.ui.theme import theme

    theme.set("light")
    w = MainWindow()
    w.show()
    pump()
    yield w
    w.doc.dirty = False  # hindari dialog simpan saat ditutup
    w.close()
    w.deleteLater()
    pump()
    theme.set("light")


# ---------------------------------------------------------------- uji waktu (lambat)
def pytest_configure(config):
    config.addinivalue_line(
        "markers", "slow: uji waktu yang lama; hanya berjalan bila variabel lingkungan NUSAGRID_PERF=1"
    )


def pytest_collection_modifyitems(config, items):
    if os.environ.get("NUSAGRID_PERF") == "1":
        return
    skip = pytest.mark.skip(reason="uji waktu: setel NUSAGRID_PERF=1 untuk menjalankannya")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip)

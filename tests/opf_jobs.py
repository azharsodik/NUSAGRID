"""Fungsi pengganti `nusagrid.ui.state._opf_target` untuk uji state OPF.

Pekerjaan OPF berjalan di proses `spawn`: monkeypatch `run_opf` tidak sampai ke proses anak, jadi uji mengganti fungsi
yang dijalankan dengan fungsi tingkat modul di sini (bisa di-pickle; proses anak mewarisi sys.path, termasuk folder
tests).
"""
from __future__ import annotations

import time


def opf_tidur(net, year, opt, cancel=None):
    """Pekerjaan yang tidak pernah selesai sendiri dan tidak memeriksa pembatalan: hanya terminate() yang
    menghentikannya."""
    time.sleep(30.0)
    raise RuntimeError("tidur selesai tanpa dibatalkan")


def opf_galat(net, year, opt, cancel=None):
    raise RuntimeError("galat uji di proses pekerja")

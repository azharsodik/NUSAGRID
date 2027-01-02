"""Fungsi pengganti `nusagrid.ui.state._opf_target` untuk uji state OPF.

Pekerjaan OPF berjalan di proses `spawn`: monkeypatch `run_opf` tidak sampai ke proses anak, jadi uji mengganti fungsi
yang dijalankan dengan fungsi tingkat modul di sini (bisa di-pickle; proses anak mewarisi sys.path, termasuk folder
tests).
"""
from __future__ import annotations

import os
import sys
import threading
import time


def opf_tidur(net, year, opt, cancel=None):
    """Pekerjaan yang tidak pernah selesai sendiri dan tidak memeriksa pembatalan: hanya terminate() yang
    menghentikannya."""
    time.sleep(30.0)
    raise RuntimeError("tidur selesai tanpa dibatalkan")


def opf_galat(net, year, opt, cancel=None):
    raise RuntimeError("galat uji di proses pekerja")


def opf_keluar(net, year, opt, cancel=None):
    """Proses anak mati tanpa mengirim apa pun (bukan pengecualian)."""
    os._exit(3)


def opf_modul(net, year, opt, cancel=None):
    """Modul Qt atau antarmuka yang termuat di proses anak (harus kosong)."""
    return sorted(m for m in sys.modules if m.startswith(("PySide6", "nusagrid.ui")))


def opf_lambat_keluar(net, year, opt, cancel=None):
    """Hasil langsung dikirim, tetapi proses anak baru selesai lama sesudahnya (utas bukan daemon)."""
    threading.Thread(target=time.sleep, args=(20.0,)).start()
    return "hasil"


THREAD_KEYS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")


def opf_utas(net, year, opt, cancel=None):
    """Variabel jumlah utas BLAS yang dilihat proses anak."""
    return {k: os.environ.get(k) for k in THREAD_KEYS}


def vvo_pelan(net, year, opt, cancel=None, progress=None):
    """Studi VVO sungguhan yang setiap laporan kemajuannya diperlambat 0,15 s (uji kemajuan di antarmuka)."""
    from nusagrid.engine import vvo

    def slow(done, total):
        time.sleep(0.15)
        if progress is not None:
            progress(done, total)

    return vvo.run_vvo(net, year, opt, cancel, slow)

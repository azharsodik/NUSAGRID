"""Satu utas BLAS/OpenMP untuk proses pekerja `spawn` (OpfJob, kapasitas tampung). Tanpa Qt dan tanpa numpy.

Proses anak mengimpor numpy (lewat paket `nusagrid.engine`) sebelum fungsi pekerjanya berjalan, jadi variabelnya
dipasang di induk selama proses dimulai dan diwarisi saat spawn."""
from __future__ import annotations

import os
import threading
from contextlib import contextmanager

THREAD_ENV = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")
_LOCK = threading.Lock()  # satu kunci untuk semua pemakai: dua yang bersamaan tidak saling memulihkan lingkungan


@contextmanager
def single_thread_env():
    """`THREAD_ENV` = "1" selama blok (mulai proses di dalamnya); sesudahnya nilai semula dipulihkan, juga "tidak
    ada"."""
    with _LOCK:
        saved = {k: os.environ.get(k) for k in THREAD_ENV}
        os.environ.update({k: "1" for k in THREAD_ENV})
        try:
            yield
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

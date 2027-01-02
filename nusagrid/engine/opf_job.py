"""Satu hitungan OPF di proses `spawn` terpisah, dipantau utas penunggu. Modul ini tanpa Qt.

Proses anak hanya mengimpor modul ini (dan modul fungsi yang dijalankan), bukan `nusagrid.ui`/PySide6. Masukan
(fungsi, model, tahun, opsi) di-pickle sekali menjadi bytes di proses induk, jadi proses anak membaca seluruh masukan
sebelum mengimpor mesin OPF. Dengan begitu `Process.start()` tidak menunggu impor proses anak.

Semua yang bisa menunggu (start, membaca pipa, membongkar hasil, menunggu proses selesai) berjalan di utas penunggu.
`on_done(pesan)` dipanggil dari utas itu dengan ("ok", hasil) atau ("error", teks) begitu pesan diterima, sebelum
proses anak ditunggu selesai, kecuali bila dibatalkan.

Kemajuan (opsional, dipakai VVO): bila fungsi yang dijalankan menerima parameter `progress`, proses anak mengirim
("progress", selesai, jumlah) lewat pipa yang sama, dan utas penunggu memanggil `on_progress(selesai, jumlah)` (bila
diberikan dan belum dibatalkan) lalu terus menunggu pesan akhir. Fungsi tanpa `progress` (OPF) dipanggil persis seperti
sebelumnya.

Proses anak berjalan dengan satu utas BLAS/OpenMP (`_THREAD_ENV`) supaya tidak berebut inti dengan antarmuka.
Variabelnya dipasang di induk selama `Process.start()` dan diwarisi saat spawn: proses anak sudah mengimpor numpy
(lewat paket `nusagrid.engine`) sebelum `opf_child` berjalan, jadi memasangnya di sana terlambat.
"""
from __future__ import annotations

import inspect
import multiprocessing
import os
import pickle
import threading
from typing import Callable, Optional

POLL_S = 0.05  # selang pemeriksaan pipa dan pembatalan di utas penunggu
JOIN_S = 1.0  # batas tunggu proses selesai sendiri sesudah mengirim hasil, atau berhenti sesudah terminate()
KILL_JOIN_S = 0.2  # batas tunggu sesudah kill() bila terminate() belum menghentikan proses
_THREAD_ENV = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")
_ENV_LOCK = threading.Lock()  # dua OpfJob yang mulai bersamaan tidak saling memulihkan lingkungan


def _start_single_thread(proc) -> None:
    """`proc.start()` dengan `_THREAD_ENV` = "1" (diwarisi proses anak); lingkungan induk dipulihkan sesudahnya."""
    with _ENV_LOCK:
        saved = {k: os.environ.get(k) for k in _THREAD_ENV}
        os.environ.update({k: "1" for k in _THREAD_ENV})
        try:
            proc.start()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def opf_child(conn, blob: bytes) -> None:
    """Isi proses OPF: bongkar (fungsi, model, tahun, opsi), jalankan fungsi, kirim ("ok", hasil) atau ("error", teks)
    lewat pipa. Galat dikirim sebagai teks: objek pengecualian belum tentu bisa di-pickle. Fungsi yang menerima
    `progress` mendapat pengirim ("progress", selesai, jumlah)."""
    try:
        try:
            target, net, year, opt = pickle.loads(blob)
            if _accepts_progress(target):
                def progress(done: int, total: int) -> None:
                    conn.send(("progress", int(done), int(total)))

                msg = ("ok", target(net, year, opt, progress=progress))
            else:
                msg = ("ok", target(net, year, opt))
        except BaseException as exc:  # galat di proses anak tidak boleh hilang tanpa jejak
            msg = ("error", f"{type(exc).__name__}: {exc}")
        try:
            conn.send(msg)
        except Exception as exc:  # hasil tidak bisa di-pickle (send mem-pickle penuh sebelum menulis)
            conn.send(("error", f"hasil tidak dapat dikirim: {type(exc).__name__}: {exc}"))
    finally:
        conn.close()


def _accepts_progress(target: Callable) -> bool:
    try:
        return "progress" in inspect.signature(target).parameters
    except (TypeError, ValueError):  # tanpa tanda tangan yang bisa dibaca
        return False


def _is_progress(msg) -> bool:
    return isinstance(msg, tuple) and len(msg) == 3 and msg[0] == "progress"


def _stop(proc) -> None:
    """Hentikan proses: terminate(), lalu kill() bila belum berhenti dalam JOIN_S."""
    if proc.is_alive():
        proc.terminate()
    proc.join(JOIN_S)
    if proc.is_alive():
        proc.kill()
        proc.join(KILL_JOIN_S)


class OpfJob:
    """Satu hitungan: `start()` memulai utas penunggu (yang memulai proses), `cancel()` menghentikannya. `target`
    harus fungsi tingkat modul (di-pickle ke proses anak). Model di-pickle saat objek dibuat, jadi suntingan sesudahnya
    tidak ikut. `on_progress(selesai, jumlah)` (opsional) dipanggil dari utas penunggu untuk setiap pesan kemajuan
    proses anak (hanya bila `target` menerima `progress`); `on_done` tetap dipanggil sekali."""

    def __init__(self, target: Callable, net, year: int, opt, on_done: Callable[[tuple], None],
                 on_progress: Optional[Callable[[int, int], None]] = None):
        self.blob = pickle.dumps((target, net, year, opt), protocol=pickle.HIGHEST_PROTOCOL)
        self._on_done = on_done
        self._on_progress = on_progress
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self.proc = None  # multiprocessing.Process sesudah dimulai
        self._thread = threading.Thread(target=self._run, name="nusagrid-opf-penunggu", daemon=True)

    def start(self) -> None:
        self._thread.start()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def isFinished(self) -> bool:  # nama seperti QThread: dipakai daftar utas tertinggal (ui.state._ORPHANS)
        """True bila utas penunggu sudah selesai (atau belum dimulai)."""
        return not self._thread.is_alive()

    def cancel(self, timeout: float = JOIN_S) -> bool:
        """Batalkan: proses dihentikan seketika (terminate) dan utas penunggu ditunggu paling lama `timeout`. Bila proses
        sedang dimulai, utas penunggu menghentikannya begitu start() kembali. `timeout=0`: tidak menunggu. True bila utas
        penunggu sudah selesai (proses sudah berhenti)."""
        self._cancel.set()
        with self._lock:
            proc = self.proc
        if proc is not None and proc.is_alive():
            proc.terminate()
        if self._thread.is_alive():
            self._thread.join(timeout)
        return not self._thread.is_alive()

    def _progress(self, msg: tuple) -> None:
        if self._on_progress is not None and not self._cancel.is_set():
            self._on_progress(msg[1], msg[2])

    def _run(self) -> None:
        ctx = multiprocessing.get_context("spawn")
        recv, send = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=opf_child, args=(send, self.blob), name="nusagrid-opf", daemon=True)
        if self._cancel.is_set():
            recv.close()
            send.close()
            return
        try:
            _start_single_thread(proc)
        except Exception as exc:  # proses tidak dapat dibuat
            recv.close()
            send.close()
            if not self._cancel.is_set():
                self._on_done(("error", f"proses hitungan gagal dimulai: {exc}"))
            return
        send.close()  # ujung tulis milik proses anak; tanpa ini pipa tidak pernah EOF bila anak mati
        with self._lock:
            self.proc = proc
        msg = None
        try:
            while not self._cancel.is_set():
                if recv.poll(POLL_S):
                    msg = recv.recv()
                    if _is_progress(msg):
                        self._progress(msg)
                        msg = None
                        continue
                    break
                if not proc.is_alive():
                    while recv.poll(0):  # hasil (dan kemajuan) terkirim tepat sebelum proses selesai
                        msg = recv.recv()
                        if not _is_progress(msg):
                            break
                        self._progress(msg)
                        msg = None
                    if msg is None:
                        msg = ("error", f"proses pekerja berhenti tanpa hasil (kode keluar {proc.exitcode})")
                    break
        except (EOFError, OSError) as exc:  # pipa putus: proses anak mati tanpa mengirim hasil
            proc.join(JOIN_S)
            why = f"kode keluar {proc.exitcode}" if proc.exitcode is not None else type(exc).__name__
            msg = ("error", f"proses pekerja berhenti tanpa hasil ({why})")
        except Exception as exc:  # hasil tidak dapat dibongkar
            msg = ("error", f"hasil hitungan tidak dapat dibaca: {type(exc).__name__}: {exc}")
        finally:
            recv.close()
        if msg is not None and not self._cancel.is_set():
            self._on_done(msg)  # hasil diserahkan dulu; menunggu proses selesai tidak menundanya
        if not self._cancel.is_set():
            proc.join(JOIN_S)  # sesudah mengirim hasil proses selesai sendiri
        if proc.is_alive():
            _stop(proc)
        else:
            proc.join()


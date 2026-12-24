"""Penyimpanan ubin: cache disk LRU dan pembaca MBTiles, keduanya sqlite. Tanpa Qt dan tanpa pandapower."""
from __future__ import annotations

import html
import os
import re
import sqlite3
import threading
import time
from typing import NamedTuple, Optional

DEFAULT_CACHE_MB = 500
CACHE_MB_RANGE = (50, 5000)

_NOT_MBTILES = "Berkas ini bukan MBTiles yang sah."
_VECTOR = ("Berkas MBTiles berisi ubin vektor (pbf) yang belum didukung. "
           "Pakai MBTiles raster (png atau jpg).")
_KEY = "source=? AND z=? AND x=? AND y=?"
TOUCH_FLUSH = 256  # waktu pakai yang tertunda ditulis sekaligus bila sebanyak ini ubin menunggu
_READ_BUSY_MS = 20  # baca di jalur paint: menunggu kunci proses lain sebentar saja, lalu dianggap tidak ada
_WRITE_BUSY_MS = 500
ZOOM_RANGE = (0, 22)  # zoom metadata MBTiles di luar rentang ini dibatasi (zoom negatif membuat 2 ** z pecahan)


class TileCache:
    """Cache ubin di disk. Cache boleh hilang kapan saja, jadi tidak ada galat yang diteruskan ke pemanggil.

    Bila berkas tidak bisa dibuka, ``ok`` bernilai False dan semua metode tidak berbuat apa-apa.

    get() dipanggil dari paint() dan tidak pernah menulis: waktu pakai ubin dikumpulkan di memori dan ditulis dalam
    satu transaksi pada put(), set_limit(), close(), atau bila TOUCH_FLUSH ubin menunggu. Sebelum memangkas, yang
    tertunda ditulis dulu, jadi urutan LRU tetap benar.
    """

    def __init__(self, path: str, limit_bytes: int):
        self._limit = limit_bytes
        self._lock = threading.Lock()
        self._db: Optional[sqlite3.Connection] = None
        self._touched: dict[tuple, float] = {}  # (source, z, x, y) -> waktu pakai yang belum ditulis
        self._touch_flush = TOUCH_FLUSH
        self._flush_at = 0  # setelah penulisan gagal: get() mencoba lagi baru bila sebanyak ini ubin menunggu
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            try:
                self._db = self._open(path)
            except sqlite3.OperationalError:
                raise  # terkunci, tanpa izin, galat I/O: berkasnya belum tentu rusak
            except sqlite3.DatabaseError:
                self._move_corrupt(path)
                self._db = self._open(path)
        except (sqlite3.Error, ValueError, OSError):
            pass
        self.ok = self._db is not None
        if self._db is not None:
            self._busy(_READ_BUSY_MS)

    @staticmethod
    def _move_corrupt(path: str) -> None:
        """Berkas rusak dipindah ke <path>.rusak. Jurnal sisa ikut dipindah: bila tertinggal, sqlite akan
        menerapkannya ke berkas baru yang bernama sama."""
        os.replace(path, path + ".rusak")
        for suffix in ("-journal", "-wal", "-shm"):
            if os.path.exists(path + suffix):
                os.replace(path + suffix, path + ".rusak" + suffix)

    def _busy(self, ms: int) -> None:
        self._db.execute(f"PRAGMA busy_timeout={int(ms)}")

    @staticmethod
    def _open(path: str) -> sqlite3.Connection:
        db = sqlite3.connect(path, timeout=0.5, check_same_thread=False)
        try:
            # Tanpa fsync: cache yang rusak cukup dibuat ulang.
            db.execute("PRAGMA synchronous=OFF")
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS tiles (source TEXT, z INT, x INT, y INT, data BLOB, "
                           "size INT, last_used REAL, PRIMARY KEY(source, z, x, y))")
                # Indeks penutup: total ukuran dan urutan LRU terbaca tanpa menyentuh data ubin.
                db.execute("CREATE INDEX IF NOT EXISTS tiles_lru ON tiles(last_used, size)")
            db.execute("SELECT source, z, x, y, data, size, last_used FROM tiles LIMIT 1").fetchall()
        except sqlite3.Error:
            db.close()  # Windows: berkas harus tertutup sebelum bisa dipindah
            raise
        return db

    def get(self, source: str, z: int, x: int, y: int) -> Optional[bytes]:
        with self._lock:
            if self._db is None:
                return None
            try:
                row = self._db.execute(f"SELECT data FROM tiles WHERE {_KEY}", (source, z, x, y)).fetchone()
            except sqlite3.Error:
                return None
            if row is None:
                return None
            self._touched[(source, z, x, y)] = time.time()
            if len(self._touched) >= max(self._flush_at, self._touch_flush):
                self._flush(0)  # jarang; di jalur paint kunci tulis tidak pernah ditunggu
            return row[0]

    def put(self, source: str, z: int, x: int, y: int, data: bytes) -> None:
        with self._lock:
            if self._db is None:
                return
            self._touched.pop((source, z, x, y), None)
            try:
                self._busy(_WRITE_BUSY_MS)
                with self._db:
                    self._write_touched()
                    self._db.execute("INSERT OR REPLACE INTO tiles VALUES (?, ?, ?, ?, ?, ?, ?)",
                                     (source, z, x, y, data, len(data), time.time()))
                    self._prune()
            except sqlite3.Error:
                pass
            finally:
                self._read_mode()

    def total_bytes(self) -> int:
        with self._lock:
            if self._db is None:
                return 0
            try:
                return self._total()
            except sqlite3.Error:
                return 0

    def clear(self) -> None:
        with self._lock:
            if self._db is None:
                return
            self._touched.clear()
            try:
                self._busy(_WRITE_BUSY_MS)
                with self._db:
                    self._db.execute("DELETE FROM tiles")
                self._db.execute("VACUUM")  # kembalikan ruang disk
            except sqlite3.Error:
                pass
            finally:
                self._read_mode()

    def set_limit(self, limit_bytes: int) -> None:
        with self._lock:
            self._limit = limit_bytes
            if self._db is None:
                return
            try:
                self._busy(_WRITE_BUSY_MS)
                with self._db:
                    self._write_touched()
                    self._prune()
            except sqlite3.Error:
                pass
            finally:
                self._read_mode()

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._flush(_WRITE_BUSY_MS)
                self._db.close()
                self._db = None
            self.ok = False

    def _read_mode(self) -> None:
        try:
            self._busy(_READ_BUSY_MS)
        except sqlite3.Error:
            pass

    def _write_touched(self) -> None:
        """Tulis waktu pakai yang tertunda (di dalam transaksi pemanggil)."""
        if self._touched:
            self._db.executemany(f"UPDATE tiles SET last_used=? WHERE {_KEY}",
                                 [(t, *k) for k, t in self._touched.items()])
            self._touched.clear()

    def _flush(self, busy_ms: int) -> None:
        """Tulis waktu pakai yang tertunda dalam transaksi sendiri. Bila gagal (terkunci, hanya baca) yang tertunda
        disimpan untuk percobaan berikut, dan dibuang bila sudah terlalu banyak: cache boleh salah urut LRU."""
        try:
            self._busy(busy_ms)
            with self._db:
                self._write_touched()
            self._flush_at = 0
        except sqlite3.Error:
            if len(self._touched) >= 16 * self._touch_flush:
                self._touched.clear()
            self._flush_at = len(self._touched) + self._touch_flush  # tidak dicoba lagi pada tiap get()
        finally:
            self._read_mode()

    def _total(self) -> int:
        return self._db.execute("SELECT COALESCE(SUM(size), 0) FROM tiles").fetchone()[0]

    def _prune(self) -> None:
        """Bila melebihi batas, buang ubin yang paling lama tidak dipakai sampai total <= 90 % batas."""
        total = self._total()
        if total <= self._limit:
            return
        target = self._limit * 9 // 10
        doomed = []
        for rowid, size in self._db.execute("SELECT rowid, size FROM tiles ORDER BY last_used"):
            if total <= target:
                break
            doomed.append((rowid,))
            total -= size
        self._db.executemany("DELETE FROM tiles WHERE rowid=?", doomed)


class MBTilesInfo(NamedTuple):
    minzoom: int
    maxzoom: int
    attribution: str
    fmt: str


class MBTiles:
    """Pembaca MBTiles (hanya baca). Konstruktor melempar galat bila berkas bukan MBTiles."""

    def __init__(self, path: str):
        if not os.path.isfile(path):  # sqlite3.connect akan membuat berkas kosong
            raise FileNotFoundError(path)
        self._db = sqlite3.connect(path, check_same_thread=False)
        try:
            self._db.execute("PRAGMA query_only=ON")
            self._info = self._read_info()
        except Exception as e:  # berkas cacat bisa memicu galat apa pun (mis. TypeError pada tile_data TEXT)
            self._db.close()  # Windows: berkas tidak boleh tetap terkunci
            raise ValueError(_NOT_MBTILES) from e

    def _read_info(self) -> MBTilesInfo:
        meta = {str(k): str(v) for k, v in self._db.execute("SELECT name, value FROM metadata")}
        first = self._db.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles LIMIT 1").fetchone()
        if first is not None and not isinstance(first[3], bytes):
            raise ValueError("tile_data bukan BLOB")
        fmt = meta.get("format", "").strip().lower()
        if not fmt:  # tanpa metadata format: ubin vektor dikenali dari kompresi gzip-nya
            gzipped = first is not None and first[3][:2] == b"\x1f\x8b"
            fmt = "pbf" if gzipped else "png"
        try:
            zooms = int(meta["minzoom"]), int(meta["maxzoom"])
        except (KeyError, ValueError):
            low, high = self._db.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
            if low is None:
                raise ValueError("MBTiles tanpa ubin")
            zooms = int(low), int(high)
        lo_z, hi_z = ZOOM_RANGE
        zooms = sorted(max(lo_z, min(hi_z, z)) for z in zooms)
        attribution = html.unescape(re.sub(r"<[^>]*>", "", meta.get("attribution", ""))).strip()
        return MBTilesInfo(zooms[0], zooms[1], attribution, fmt)

    def info(self) -> MBTilesInfo:
        return self._info

    def get(self, z: int, x: int, y: int) -> Optional[bytes]:
        """Data ubin XYZ; baris MBTiles memakai urutan TMS."""
        try:
            row = self._db.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                                   (z, x, 2 ** z - 1 - y)).fetchone()
        except sqlite3.Error:
            return None
        return None if row is None else row[0]

    def close(self) -> None:
        self._db.close()


def open_mbtiles(path: str) -> tuple[Optional[MBTiles], Optional[str]]:
    """(pembaca, None), atau (None, pesan galat)."""
    try:
        mb = MBTiles(path)
    except Exception:  # apa pun isinya, berkas yang tidak terbaca hanya memberi pesan, tidak pernah galat
        return None, _NOT_MBTILES
    if mb.info().fmt == "pbf":
        mb.close()
        return None, _VECTOR
    return mb, None

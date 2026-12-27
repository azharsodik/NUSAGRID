"""Profil beban dan pembangkit untuk studi deret waktu: pustaka tipikal, kalender 8.760 jam, penugasan per elemen.

Satuan: profil beban dalam pu beban puncak (maksimum setahun 1,0); profil PLTS/PLTB dalam pu kapasitas terpasang
(0 sampai 1); profil BESS dalam pu daya BESS (-1 sampai 1, positif = buang ke jaringan). Jam 0 = 1 Januari 00:00 tahun varian; satu tahun = 8.760 jam, 29 Februari dilewati. Hari kerja =
Senin sampai Jumat, akhir pekan = Sabtu dan Minggu (hari libur nasional tidak dibedakan).

Bentuk profil bawaan adalah data ilustrasi tropis, bukan pengukuran. Faktor beban (rata-rata/puncak) pada 2030:
tip-campuran 0,70; tip-rumah 0,60; tip-komersial 0,63; tip-industri 0,85. Faktor kapasitas: tip-pv 0,17;
tip-angin 0,31.

Modul ini tidak bergantung pada Qt dan tidak mengimpor model (model yang mengimpor modul ini).

Sidik profil: `canonical(p)` = JSON kanonik baris simpanan profil (`profile_row`), disimpan di objek profil itu
sendiri (atribut `_canon`, bukan field) pada pemanggilan pertama, sehingga `model_hash` tidak menyusun ulang profil
8.760 jam setiap kali. Profil tak berubah, jadi simpanan itu tidak pernah usang.
"""
from __future__ import annotations

import datetime as _dt
import json
import math
from dataclasses import dataclass
from typing import Optional

import numpy as np

HOURS = 8760
DEFAULT_LOAD = "tip-campuran"
GEN_DEFAULT = {"solar": "tip-pv", "wind": "tip-angin"}

_HARI = ("Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min")
_BULAN = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
# (bulan, tanggal) untuk 365 hari; 2001 bukan tahun kabisat
_DAYS = tuple((d.month, d.day) for d in (_dt.date(2001, 1, 1) + _dt.timedelta(i) for i in range(365)))


@dataclass(frozen=True)
class Profile:
    """Profil tak berubah: `day` (24 nilai hari kerja, 24 nilai akhir pekan) dengan faktor `month` opsional, atau
    `hours` (8.760 nilai). Tepat salah satu dari `day` atau `hours` terisi. Daftar apa pun (mis. hasil JSON)
    dijadikan tuple."""

    id: str
    nm: str
    kind: str  # "beban" | "pembangkit" | "bess"
    day: Optional[tuple] = None
    month: Optional[tuple] = None  # 12 faktor; kosong = 1
    hours: Optional[tuple] = None

    def __post_init__(self):
        def values(seq, n: int) -> tuple:
            out = tuple(float(v) for v in seq)
            if len(out) != n:
                raise ValueError(f"Profil {self.id}: {len(out)} nilai, seharusnya {n}.")
            return out

        if (self.day is None) == (self.hours is None):
            raise ValueError(f"Profil {self.id}: isi tepat salah satu dari profil harian atau 8.760 jam.")
        if self.day is not None:
            if len(self.day) != 2:
                raise ValueError(f"Profil {self.id}: profil harian terdiri atas baris hari kerja dan akhir pekan.")
            object.__setattr__(self, "day", tuple(values(row, 24) for row in self.day))
        if self.month is not None:
            object.__setattr__(self, "month", values(self.month, 12))
        if self.hours is not None:
            object.__setattr__(self, "hours", values(self.hours, HOURS))


PROFILE_KINDS = ("beban", "pembangkit", "bess")


def profile_row(p: Profile) -> dict:
    """Profil sebagai kamus siap JSON (urutan nilai menjadi daftar; id menjadi kunci di luar)."""
    row = {"nm": p.nm, "kind": p.kind}
    if p.day is not None:
        row["day"] = [list(v) for v in p.day]
    if p.hours is not None:
        row["hours"] = list(p.hours)
    if p.month is not None:
        row["month"] = list(p.month)
    return row


def _canonical(p: Profile) -> bytes:
    return json.dumps(profile_row(p), sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def canonical(p: Profile) -> bytes:
    """JSON kanonik (UTF-8) baris simpanan profil, sama dengan `json.dumps(..., sort_keys=True, ensure_ascii=False,
    separators=(",", ":"))`. Dihitung sekali per objek profil lalu disimpan di objek itu."""
    got = p.__dict__.get("_canon")
    if got is None:
        got = _canonical(p)
        object.__setattr__(p, "_canon", got)
    return got


def profile_from_row(pid: str, row: dict) -> Profile:
    """Profil dari baris simpanan (`profile_row`), diperiksa dengan aturan baca lembar Profil Excel: jenis dikenal,
    setiap nilai angka berhingga dan tidak negatif (kecuali profil BESS), dan jumlah nilainya tepat. Data rusak
    ditolak dengan ValueError berpesan bahasa Indonesia."""
    if not isinstance(row, dict):
        raise ValueError(f"Profil {pid}: baris profil bukan kamus.")
    kind = row.get("kind")
    if kind not in PROFILE_KINDS:
        raise ValueError(f"Profil {pid}: jenis '{kind}' tidak dikenal (pilihan: {', '.join(PROFILE_KINDS)}).")

    def values(seq, what: str):
        if seq is None:
            return None
        if not isinstance(seq, (list, tuple)):
            raise ValueError(f"Profil {pid}: {what} bukan daftar nilai.")
        for i, v in enumerate(seq, 1):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValueError(f"Profil {pid}: {what} nilai ke-{i} ('{v}') bukan angka.")
            if not math.isfinite(v):
                raise ValueError(f"Profil {pid}: {what} nilai ke-{i} ({v}) tidak berhingga.")
            if v < 0 and kind != "bess":
                raise ValueError(f"Profil {pid}: {what} nilai ke-{i} ({v}) negatif.")
        return seq

    day = row.get("day")
    if day is not None:
        if not isinstance(day, (list, tuple)):
            raise ValueError(f"Profil {pid}: profil harian bukan daftar baris.")
        day = [values(r, f"baris harian {('kerja', 'libur')[k] if k < 2 else k + 1}") for k, r in enumerate(day)]
    return Profile(pid, row.get("nm") or pid, kind, day=day, month=values(row.get("month"), "faktor bulan"),
                   hours=values(row.get("hours"), "profil 8.760 jam"))


def weekend_days(year: int) -> np.ndarray:
    """365 nilai boolean: hari ke-i (tanpa 29 Februari) tahun `year` jatuh pada Sabtu atau Minggu."""
    return np.array([_dt.date(year, m, d).weekday() >= 5 for m, d in _DAYS])


def hourly(p: Profile, year: int) -> np.ndarray:
    """Nilai profil untuk 8.760 jam tahun `year` (array baru)."""
    if p.hours is not None:
        return np.array(p.hours, dtype=np.float64)
    out = np.array(p.day, dtype=np.float64)[weekend_days(year).astype(int)]  # 365 x 24
    if p.month:
        out *= np.array([p.month[m - 1] for m, _ in _DAYS])[:, None]
    return out.reshape(HOURS)


def bess_clip(vals) -> tuple:
    """(nilai profil BESS dipotong ke -1..1, ada yang terpotong). Profil BESS tidak dinormalkan seperti jenis lain."""
    vals = np.asarray(vals, dtype=np.float64)
    out = np.clip(vals, -1.0, 1.0)
    return out, bool((out != vals).any())


def hour_index(year: int, month: int, day: int) -> int:
    """Indeks jam 00:00 pada tanggal itu; ValueError untuk tanggal tak sah, termasuk 29 Februari."""
    return _DAYS.index((_dt.date(2001, month, day).month, day)) * 24


def hour_label(year: int, h: int) -> str:
    """Label jam ke-h, mis. "Rab 1 Mar 00:00"."""
    if not 0 <= h < HOURS:
        raise ValueError(f"Jam {h} di luar 0 sampai {HOURS - 1}.")
    d, hour = divmod(h, 24)
    month, day = _DAYS[d]
    return f"{_HARI[_dt.date(year, month, day).weekday()]} {day} {_BULAN[month - 1]} {hour:02d}:00"


def lookup(net, pid: str) -> Optional[Profile]:
    """Profil dengan id itu: milik model dulu, lalu pustaka tipikal."""
    return (net.profiles or {}).get(pid) or TYPICAL.get(pid)


def assigned(net, kind: str, e) -> tuple:
    """(id profil atau None, sumber) untuk beban (kind "load") atau pembangkit ("gen"). Sumber: "elemen", "model"
    (load_prof), "tipikal", "tanpa", atau "tidak-dikenal" (id tak dikenal atau jenisnya tidak cocok; id yang
    dikembalikan adalah pengganti bawaannya). BESS hanya berprofil bila strateginya "jadwal", dengan profil jenis
    "bess"; tidak ada profil BESS tipikal."""
    if kind == "load":
        want, default = "beban", DEFAULT_LOAD
        pid, source = (e.prof, "elemen") if e.prof else (net.load_prof, "model")
    else:
        if e.tp == "bess":
            if e.bs_mode != "jadwal":
                return None, "tanpa"
            want, default = "bess", None
        else:
            want, default = "pembangkit", GEN_DEFAULT.get(e.tp)
        pid, source = e.prof, "elemen"
    if not pid:
        return default, "tipikal" if default else "tanpa"
    p = lookup(net, pid)
    if p is None or p.kind != want:
        return default, "tidak-dikenal"
    return pid, source


def _typical(pid: str, nm: str, kind: str, kerja: tuple, libur: tuple, month: tuple) -> Profile:
    return Profile(pid, nm, kind, day=(kerja, libur), month=month)


# Beban: musim ringan khas tropis; puncak bulanan Oktober (= 1,0) supaya maksimum setahun tepat 1,0.
_BULAN_BEBAN = (0.95, 0.95, 0.97, 0.98, 0.99, 0.96, 0.95, 0.96, 0.98, 1.00, 0.99, 0.97)
# PLTS: musim kemarau (Juni sampai Oktober) lebih cerah daripada musim hujan.
_BULAN_PV = (0.86, 0.87, 0.91, 0.93, 0.94, 0.93, 0.97, 1.00, 1.00, 0.98, 0.90, 0.86)
# PLTB: angin monsun kuat pada Desember-Februari dan Juni-September, lemah saat pancaroba.
_BULAN_ANGIN = (0.90, 0.85, 0.65, 0.45, 0.50, 0.70, 0.90, 1.00, 0.90, 0.60, 0.45, 0.75)

_PV = (0, 0, 0, 0, 0, 0, 0.02, 0.11, 0.25, 0.40, 0.52, 0.60,
       0.63, 0.60, 0.52, 0.40, 0.25, 0.11, 0.02, 0, 0, 0, 0, 0)
_ANGIN = (0.34, 0.33, 0.32, 0.32, 0.32, 0.32, 0.34, 0.36, 0.39, 0.42, 0.47, 0.51,
          0.56, 0.59, 0.61, 0.59, 0.56, 0.50, 0.45, 0.41, 0.39, 0.37, 0.36, 0.35)

TYPICAL = {p.id: p for p in (
    _typical(
        "tip-campuran", "Campuran", "beban",
        (0.62, 0.59, 0.57, 0.55, 0.55, 0.58, 0.63, 0.66, 0.72, 0.77, 0.79, 0.80,
         0.76, 0.79, 0.80, 0.79, 0.77, 0.80, 0.93, 1.00, 0.98, 0.90, 0.78, 0.69),
        (0.61, 0.58, 0.56, 0.54, 0.54, 0.56, 0.58, 0.60, 0.63, 0.66, 0.68, 0.69,
         0.68, 0.67, 0.66, 0.66, 0.67, 0.72, 0.86, 0.93, 0.92, 0.85, 0.74, 0.66),
        _BULAN_BEBAN),
    _typical(
        "tip-rumah", "Rumah tangga", "beban",
        (0.48, 0.44, 0.42, 0.41, 0.43, 0.55, 0.66, 0.60, 0.50, 0.48, 0.48, 0.50,
         0.52, 0.50, 0.48, 0.50, 0.58, 0.74, 0.92, 1.00, 0.98, 0.89, 0.72, 0.58),
        (0.52, 0.47, 0.44, 0.43, 0.44, 0.50, 0.60, 0.66, 0.68, 0.66, 0.66, 0.68,
         0.70, 0.66, 0.63, 0.62, 0.66, 0.76, 0.92, 0.99, 0.97, 0.89, 0.75, 0.62),
        _BULAN_BEBAN),
    _typical(
        "tip-komersial", "Komersial", "beban",
        (0.35, 0.34, 0.33, 0.33, 0.34, 0.36, 0.42, 0.55, 0.75, 0.90, 0.96, 0.98,
         0.95, 0.99, 1.00, 0.97, 0.92, 0.85, 0.82, 0.80, 0.72, 0.58, 0.45, 0.38),
        (0.34, 0.33, 0.32, 0.32, 0.32, 0.33, 0.36, 0.40, 0.48, 0.62, 0.74, 0.80,
         0.82, 0.83, 0.83, 0.82, 0.81, 0.82, 0.86, 0.86, 0.78, 0.62, 0.46, 0.37),
        _BULAN_BEBAN),
    _typical(
        "tip-industri", "Industri", "beban",
        (0.84, 0.83, 0.82, 0.82, 0.83, 0.85, 0.89, 0.94, 0.98, 1.00, 1.00, 0.99,
         0.92, 0.97, 0.99, 0.98, 0.96, 0.92, 0.91, 0.92, 0.91, 0.89, 0.87, 0.85),
        (0.74, 0.73, 0.72, 0.72, 0.72, 0.73, 0.76, 0.79, 0.82, 0.84, 0.85, 0.84,
         0.81, 0.83, 0.84, 0.83, 0.82, 0.80, 0.80, 0.81, 0.80, 0.78, 0.77, 0.75),
        _BULAN_BEBAN),
    _typical("tip-pv", "PLTS", "pembangkit", _PV, _PV, _BULAN_PV),
    _typical("tip-angin", "PLTB", "pembangkit", _ANGIN, _ANGIN, _BULAN_ANGIN),
)}

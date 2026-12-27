"""Pembatasan daya PLTS/PLTB berprofil di deret waktu (tahap 3, Ketetapan 6): satu jam satu pulau.

Urutan per jam (sesudah P BESS jam itu ditetapkan):
  1. Surplus: bila P slack sisa < -kapasitas slack (kondisi TS04), kekurangan serap D = -kapasitas - P sisa dibagi pro
     rata P jam itu (sisa sesudah pembatasan sebelumnya) ke PLTS/PLTB berprofil pulau, dibatasi P masing-masing. Jam
     dihitung ulang, paling banyak `CURT_SURPLUS_PASSES` kali, sampai syarat TS04 hilang. Mulai hitungan ulang kedua,
     D dibagi kenaikan P slack per MW dibatasi yang teramati pada hitungan sebelumnya (perubahan rugi ikut
     dihitung), bila dalam `GAIN_MIN`..`GAIN_MAX`.
  2. Tegangan: PLTS/PLTB di bus PQ dengan |V| > batas + `V_OVER_PU` dibatasi dengan metode sekan per pembangkit:
     hitungan 1 pada P penuh (P sesudah langkah surplus), hitungan 2 pada `CURT_V_FIRST` x P penuh, berikutnya
     interpolasi linear ke V = batas, dipotong 0..P penuh; paling banyak `CURT_V_PASSES` hitungan termasuk hitungan
     1, selesai bila V <= batas + `CURT_V_TOL_PU` di semua bus itu. Kemiringan nol atau terbalik (tegangan tidak turun
     bila P turun) dianggap kemiringan positif sangat kecil: P menuju 0 bila V masih di atas batas. Putaran juga
     berhenti bila P berikutnya sama dengan P sekarang.
Hitungan ulang yang tidak konvergen menghentikan pembatasan; hasil hitungan konvergen terakhir dipakai. Modul ini tanpa
Qt dan tanpa hitungan aliran daya: hitungan jam diberikan pemanggil (engine/timeseries.py).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

CURT_SURPLUS_PASSES = 3  # hitungan ulang surplus per jam
CURT_V_PASSES = 4  # hitungan per jam pada langkah tegangan, termasuk hitungan pada P penuh
CURT_V_TOL_PU = 1e-3  # selesai bila V <= batas + ini
V_OVER_PU = 1e-6  # pembatasan tegangan dimulai bila V > batas + ini
CURT_V_FIRST = 0.75  # hitungan kedua: pecahan P penuh
GAIN_MIN, GAIN_MAX = 0.5, 2.0  # rentang kenaikan P slack per MW dibatasi yang dipakai untuk hitungan berikutnya
SURPLUS, VOLTAGE = "surplus", "tegangan"  # alasan pembatasan (TimeSeriesResult.curt_why)


@dataclass
class Hour:
    """Satu hitungan jam: `out` (milik pemanggil), P slack sisa (MW), dan |V| bus PLTS/PLTB terbatas (pu, sejajar
    `avail`)."""

    out: object
    p_rest: float
    vm: np.ndarray


@dataclass
class Curtailed:
    """Hasil pembatasan satu jam: hitungan terpakai, MW dibatasi per pembangkit (sejajar `avail`), bagian karena
    surplus dan karena tegangan (bool), dan pembangkit yang tegangan busnya tetap di atas batas + toleransi."""

    hour: Hour
    cut: np.ndarray
    surplus: np.ndarray
    voltage: np.ndarray
    v_open: np.ndarray


def curtail_hour(
    first: Hour, solve: Callable[[np.ndarray], Optional[Hour]], avail: np.ndarray, slack_cap: float, over_tol: float,
    v_mask: np.ndarray, v_lim: float,
) -> Curtailed:
    """Batasi P PLTS/PLTB satu jam. `first`: hitungan tanpa pembatasan. `solve(cut)`: hitungan dengan MW dibatasi per
    pembangkit, None bila tidak konvergen. `avail`: P jam itu sebelum pembatasan (MW). `slack_cap`: kapasitas serap
    slack (MW); `over_tol`: ambang TS04. `v_mask`: pembangkit di bus PQ (pembatasan tegangan). `v_lim`: batas perhatian
    tegangan atas (pu)."""
    h, cut = first, np.zeros(len(avail))
    gain = 1.0  # kenaikan P slack sisa per MW dibatasi (1 dikurangi kepekaan rugi), dari hitungan sebelumnya
    for _ in range(CURT_SURPLUS_PASSES):
        need = -slack_cap - h.p_rest
        if not need > over_tol:
            break
        room = avail - cut
        total = float(room.sum())
        if total <= 0.0:
            break
        trial = cut + room * min(1.0, need / gain / total)
        nxt = solve(trial)
        if nxt is None:
            break
        step = float(trial.sum() - cut.sum())
        seen = (nxt.p_rest - h.p_rest) / step if step > 0 else 0.0
        if GAIN_MIN <= seen <= GAIN_MAX:
            gain = seen
        h, cut = nxt, trial
    s_cut = cut.copy()
    full = avail - s_cut  # P penuh langkah tegangan
    k = np.flatnonzero(v_mask & (h.vm > v_lim + V_OVER_PU) & (full > 0))
    if len(k):
        x_prev, v_prev = full[k], h.vm[k]
        x = CURT_V_FIRST * x_prev
        for _ in range(CURT_V_PASSES - 1):
            trial = cut.copy()
            trial[k] = avail[k] - x
            nxt = solve(trial)
            if nxt is None:
                break
            h, cut = nxt, trial
            v = h.vm[k]
            if np.all(v <= v_lim + CURT_V_TOL_PU):
                break
            nxt_x = _secant(x_prev, v_prev, x, v, v_lim, full[k])
            if np.array_equal(nxt_x, x):
                break
            x_prev, v_prev, x = x, v, nxt_x
    v_open = np.zeros(len(avail), dtype=bool)
    v_open[k] = (h.vm[k] > v_lim + CURT_V_TOL_PU) & (cut[k] > s_cut[k])
    return Curtailed(h, cut, s_cut > 0, cut > s_cut, v_open)


def _secant(x0: np.ndarray, v0: np.ndarray, x1: np.ndarray, v1: np.ndarray, v_lim: float, full: np.ndarray) -> np.ndarray:
    """P berikutnya per pembangkit: interpolasi linear (x0, v0)-(x1, v1) ke V = v_lim, dipotong 0..full. Tanpa
    perubahan P (dx = 0) P tetap; kemiringan nol atau negatif dianggap positif sangat kecil."""
    dx, dv = x1 - x0, v1 - v0
    nxt = x1.copy()
    good = (dx != 0) & (dv * dx > 0)
    nxt[good] = x1[good] + (v_lim - v1[good]) * dx[good] / dv[good]
    flat = (dx != 0) & ~good
    nxt[flat] = np.where(v1[flat] > v_lim, 0.0, full[flat])
    return np.clip(nxt, 0.0, full)

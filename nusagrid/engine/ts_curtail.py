"""Pembatasan daya PLTS/PLTB berprofil di deret waktu (tahap 3, Ketetapan 6): satu jam satu pulau.

Urutan per jam (sesudah P BESS jam itu ditetapkan):
  1. Surplus: bila P slack sisa < -kapasitas slack (kondisi TS04), kekurangan serap D = -kapasitas - P sisa dibagi pro
     rata P jam itu (sisa sesudah pembatasan sebelumnya) ke PLTS/PLTB berprofil pulau, dibatasi P masing-masing. Jam
     dihitung ulang, paling banyak `CURT_SURPLUS_PASSES` kali, sampai syarat TS04 hilang. Mulai hitungan ulang kedua,
     D dibagi kenaikan P slack per MW dibatasi yang teramati pada hitungan sebelumnya (perubahan rugi ikut
     dihitung), bila dalam `GAIN_MIN`..`GAIN_MAX`. Bila syarat TS04 tersisa, alasannya dicatat (`Curtailed.surplus_left`).
  2. Tegangan: PLTS/PLTB di bus PQ dengan |V| > batas + `CURT_V_TOL_PU` pada P penuh (P sesudah langkah surplus)
     dibatasi dengan metode sekan per pembangkit, paling banyak `CURT_V_PASSES` hitungan termasuk hitungan 1:
       * hitungan 1 pada P penuh, hitungan 2 pada `CURT_V_FIRST` x P penuh (semua pembangkit itu bersama-sama);
       * pembangkit yang tegangan busnya turun kurang dari `V_SENS_PU` antara hitungan 1 dan 2 tidak dibatasi
         (tegangan tidak turun dengan pembatasan; P dibiarkan penuh, `Curtailed.stuck`);
       * berikutnya interpolasi linear ke V = batas dari dua hitungan terakhir, dipotong 0..P penuh (dapat menaikkan P
         kembali). Pembangkit sebus bergerak dengan perbandingan yang sama (langkah per pembangkit = selisih tegangan x
         dP/dV pembangkit itu, dengan dV hasil gerak bersama), sehingga langkah gabungannya tepat satu kali selisih;
       * selesai bila |V - batas| <= `CURT_V_TOL_PU`, atau V <= batas + toleransi pada P penuh, di semua bus itu;
       * jam itu memakai hitungan dengan P total terbesar yang V-nya <= batas + toleransi di semua bus itu; bila tidak
         ada, hitungan terakhir. Kemiringan nol atau terbalik sesudah hitungan 2 dianggap positif sangat kecil.
Hitungan ulang yang tidak konvergen menghentikan langkah itu; hasil hitungan konvergen terakhir yang sah dipakai
(`surplus_left == "gagal"`, `v_failed`). Modul ini tanpa Qt dan tanpa hitungan aliran daya: hitungan jam diberikan
pemanggil (engine/timeseries.py).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

CURT_SURPLUS_PASSES = 3  # hitungan ulang surplus per jam
CURT_V_PASSES = 4  # hitungan per jam pada langkah tegangan, termasuk hitungan pada P penuh
CURT_V_TOL_PU = 1e-3  # pita selesai di sekitar batas tegangan
V_SENS_PU = 1e-4  # penurunan tegangan minimum antara P penuh dan CURT_V_FIRST x P penuh
CURT_V_FIRST = 0.75  # hitungan kedua: pecahan P penuh
GAIN_MIN, GAIN_MAX = 0.5, 2.0  # rentang kenaikan P slack per MW dibatasi yang dipakai untuk hitungan berikutnya
SURPLUS, VOLTAGE = "surplus", "tegangan"  # alasan pembatasan (TimeSeriesResult.curt_why)
# alasan syarat TS04 tersisa sesudah langkah surplus
NO_ROOM, PASSES, FAILED = "habis", "putaran", "gagal"


@dataclass
class Hour:
    """Satu hitungan jam: `out` (milik pemanggil), P slack sisa (MW), dan |V| bus PLTS/PLTB terbatas (pu, sejajar
    `avail`)."""

    out: object
    p_rest: float
    vm: np.ndarray


@dataclass
class Curtailed:
    """Hasil pembatasan satu jam (larik sejajar `avail`): hitungan terpakai, MW dibatasi, dibatasi karena surplus,
    karena tegangan, tegangan bus tetap di atas batas + toleransi meski dibatasi (`v_open`), dan tegangan tidak turun
    dengan pembatasan sehingga P dibiarkan penuh (`stuck`). `surplus_left`: None bila syarat TS04 tidak tersisa sesudah
    langkah surplus; selain itu NO_ROOM (tidak ada lagi P yang dapat dibatasi), PASSES (hitungan ulang habis), atau
    FAILED (hitungan ulang tidak konvergen). `v_failed`: hitungan ulang langkah tegangan tidak konvergen."""

    hour: Hour
    cut: np.ndarray
    surplus: np.ndarray
    voltage: np.ndarray
    v_open: np.ndarray
    stuck: np.ndarray
    surplus_left: Optional[str] = None
    v_failed: bool = False


def curtail_hour(
    first: Hour, solve: Callable[[np.ndarray], Optional[Hour]], avail: np.ndarray, slack_cap: float, over_tol: float,
    v_mask: np.ndarray, v_lim: float,
) -> Curtailed:
    """Batasi P PLTS/PLTB satu jam. `first`: hitungan tanpa pembatasan. `solve(cut)`: hitungan dengan MW dibatasi per
    pembangkit, None bila tidak konvergen. `avail`: P jam itu sebelum pembatasan (MW). `slack_cap`: kapasitas serap
    slack (MW); `over_tol`: ambang TS04. `v_mask`: pembangkit di bus PQ (pembatasan tegangan). `v_lim`: batas perhatian
    tegangan atas (pu)."""
    m = len(avail)
    h, cut = first, np.zeros(m)
    gain = 1.0  # kenaikan P slack sisa per MW dibatasi (1 dikurangi kepekaan rugi), dari hitungan sebelumnya
    failed = False
    for _ in range(CURT_SURPLUS_PASSES):
        need = -slack_cap - h.p_rest
        room = avail - cut
        total = float(room.sum())
        if not need > over_tol or total <= 0.0:
            break
        trial = cut + room * min(1.0, need / gain / total)
        nxt = solve(trial)
        if nxt is None:
            failed = True
            break
        step = float(trial.sum() - cut.sum())
        seen = (nxt.p_rest - h.p_rest) / step if step > 0 else 0.0
        if GAIN_MIN <= seen <= GAIN_MAX:
            gain = seen
        h, cut = nxt, trial
    left = None
    if -slack_cap - h.p_rest > over_tol:
        left = FAILED if failed else NO_ROOM if float((avail - cut).sum()) <= 0.0 else PASSES

    s_cut = cut.copy()
    full = avail - s_cut  # P penuh langkah tegangan
    stuck = np.zeros(m, dtype=bool)
    v_open = np.zeros(m, dtype=bool)
    v_failed = False
    k = np.flatnonzero(v_mask & (h.vm > v_lim + CURT_V_TOL_PU) & (full > 0))
    if len(k):
        h, cut, v_failed, flat = _voltage(h, s_cut, avail, full, k, solve, v_lim)
        stuck[k[flat]] = True
        v_open[k] = (h.vm[k] > v_lim + CURT_V_TOL_PU) & (cut[k] > s_cut[k])
    return Curtailed(h, cut, s_cut > 0, cut > s_cut, v_open, stuck, left, v_failed)


def _voltage(base: Hour, s_cut, avail, full, k, solve, v_lim) -> tuple:
    """Langkah tegangan untuk pembangkit `k`. Kembalian (hitungan, MW dibatasi, ada hitungan gagal, pembangkit tidak
    peka (bool sejajar k))."""
    fk = full[k]

    def trial_of(x):
        t = s_cut.copy()
        t[k] = avail[k] - x
        return t

    x0, v0 = fk.copy(), base.vm[k].copy()
    x = CURT_V_FIRST * fk
    trial = trial_of(x)
    h2 = solve(trial)
    if h2 is None:
        return base, s_cut, True, np.zeros(len(k), dtype=bool)
    v = h2.vm[k].copy()
    flat = (v0 - v) < V_SENS_PU
    act = ~flat
    if not act.any():
        return base, s_cut, False, flat
    tried = [] if flat.any() else [(h2, trial, x.copy(), v.copy())]
    x[flat] = fk[flat]
    pending = bool(flat.any())  # hitungan terakhir belum memakai P penuh pembangkit tidak peka
    xp, vp = x0, v0
    failed = False
    for _ in range(CURT_V_PASSES - 2):
        if not pending:
            xa, va = x[act], v[act]
            done = (np.abs(va - v_lim) <= CURT_V_TOL_PU) | ((xa >= fk[act]) & (va <= v_lim + CURT_V_TOL_PU))
            if done.all():
                break
            nx = _secant(xp[act], vp[act], xa, va, v_lim, fk[act])
            if np.array_equal(nx, xa):
                break
            xp, vp = xp.copy(), vp.copy()
            xp[act], vp[act] = xa, va
            x = x.copy()
            x[act] = nx
        trial = trial_of(x)
        got = solve(trial)
        if got is None:
            failed = True
            break
        v = got.vm[k].copy()
        pending = False
        tried.append((got, trial, x.copy(), v))
    if not tried:
        return base, s_cut, failed, flat
    ok = [t for t in tried if np.all(t[3][act] <= v_lim + CURT_V_TOL_PU)]
    best = max(ok, key=lambda t: float(t[2].sum())) if ok else tried[-1]
    return best[0], best[1], failed, flat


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

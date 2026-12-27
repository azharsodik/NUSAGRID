"""Pembatasan daya PLTS/PLTB berprofil di deret waktu (tahap 3, Ketetapan 6): satu jam satu pulau.

Urutan per jam (sesudah P BESS jam itu ditetapkan):
  1. Surplus: bila P slack sisa < -kapasitas slack (kondisi TS04), kekurangan serap D = -kapasitas - P sisa dibagi pro
     rata P jam itu (sisa sesudah pembatasan sebelumnya) ke PLTS/PLTB berprofil pulau, dibatasi P masing-masing. Jam
     dihitung ulang, paling banyak `CURT_SURPLUS_PASSES` kali, sampai syarat TS04 hilang. Mulai hitungan ulang kedua,
     D dibagi kenaikan P slack per MW dibatasi yang teramati pada hitungan sebelumnya (perubahan rugi ikut
     dihitung), bila dalam `GAIN_MIN`..`GAIN_MAX`. Bila syarat TS04 tersisa, alasannya dicatat (`Curtailed.surplus_left`).
  2. Tegangan: PLTS/PLTB di bus PQ dengan |V| > batas + `CURT_V_TOL_PU` pada P penuh (P sesudah langkah surplus)
     dibatasi dengan satu pecahan bersama x per pulau (P_i = x P penuh_i), paling banyak `CURT_V_PASSES` hitungan
     termasuk hitungan 1:
       * hitungan 1 pada x = 1, hitungan 2 pada x = `CURT_V_FIRST`;
       * pembangkit yang tegangan busnya turun kurang dari `V_SENS_PU` antara hitungan 1 dan 2 tidak dibatasi
         (tegangan tidak turun dengan pembatasan; P dibiarkan penuh, `Curtailed.stuck`) dan keluar dari x;
       * galat e(x) = maks(V bus - batas) atas bus pembangkit yang tersisa; berikutnya metode sekan pada x ke e = 0
         dari dua hitungan terakhir, dipotong 0..1 (dapat menaikkan P kembali). Satu pecahan bersama mencegah
         pembatasan berlebih pada bus yang berdekatan (gerak satu pembangkit mengubah tegangan bus tetangganya);
       * selesai bila |e| <= `CURT_V_TOL_PU`, atau e <= toleransi pada x = 1;
       * jam itu memakai hitungan dengan x terbesar yang e-nya <= toleransi; bila tidak ada, hitungan terakhir yang
         konvergen. Kemiringan nol atau terbalik sesudah hitungan 2 dianggap positif sangat kecil.
Hitungan ulang yang tidak konvergen menghentikan langkah itu (`surplus_left == "gagal"`, `v_failed`); langkah
surplus memakai hitungan konvergen terakhir, langkah tegangan memakai hitungan terbaik menurut aturan di atas. Modul ini tanpa Qt dan tanpa hitungan aliran daya: hitungan jam diberikan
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
    """Langkah tegangan untuk pembangkit `k` dengan satu pecahan bersama. Kembalian (hitungan, MW dibatasi, ada
    hitungan gagal, pembangkit tidak peka (bool sejajar k))."""
    fk = full[k]

    def trial_of(frac: np.ndarray) -> np.ndarray:
        t = s_cut.copy()
        # pecahan 1 = P penuh tepat (avail - 1,0 x (avail - s_cut) dapat berbeda satu ulp dari s_cut)
        t[k] = np.where(frac >= 1.0, s_cut[k], avail[k] - frac * fk)
        return t

    v0 = base.vm[k]
    trial = trial_of(np.full(len(k), CURT_V_FIRST))
    h2 = solve(trial)
    if h2 is None:
        return base, s_cut, True, np.zeros(len(k), dtype=bool)
    flat = (v0 - h2.vm[k]) < V_SENS_PU
    act = ~flat
    if not act.any():
        return base, s_cut, False, flat

    def err(h: Hour) -> float:
        return float((h.vm[k][act] - v_lim).max())

    def fracs(x: float) -> np.ndarray:
        return np.where(act, x, 1.0)

    xp, ep = 1.0, err(base)
    x, e = CURT_V_FIRST, err(h2)
    tried = [] if flat.any() else [(h2, trial, x, e)]
    pending = bool(flat.any())  # hitungan terakhir belum memakai P penuh pembangkit tidak peka
    failed = False
    for _ in range(CURT_V_PASSES - 2):
        if not pending:
            if abs(e) <= CURT_V_TOL_PU or (x >= 1.0 and e <= CURT_V_TOL_PU):
                break
            nx = _secant(xp, ep, x, e)
            if nx == x:
                break
            xp, ep, x = x, e, nx
        trial = trial_of(fracs(x))
        got = solve(trial)
        if got is None:
            failed = True
            break
        e = err(got)
        pending = False
        tried.append((got, trial, x, e))
    if not tried:
        return base, s_cut, failed, flat
    ok = [t for t in tried if t[3] <= CURT_V_TOL_PU]
    best = max(ok, key=lambda t: t[2]) if ok else tried[-1]
    return best[0], best[1], failed, flat


def _secant(x0: float, e0: float, x1: float, e1: float) -> float:
    """Pecahan berikutnya: interpolasi linear (x0, e0)-(x1, e1) ke e = 0, dipotong 0..1. Tanpa perubahan x, x tetap;
    kemiringan nol atau negatif dianggap positif sangat kecil."""
    dx, de = x1 - x0, e1 - e0
    if dx == 0:
        return x1
    if de * dx > 0:
        return float(min(max(x1 - e1 * dx / de, 0.0), 1.0))
    return 0.0 if e1 > 0 else 1.0

"""BESS ber-SOC di deret waktu (tahap 3, Ketetapan 5): data baterai per pulau, permintaan daya per strategi, batas
daya dan SOC, dan SOC sesudah jam.

SOC: P > 0 membuang ke jaringan. Efisiensi satu arah eta = akar efisiensi bolak-balik. Buang: SOC <- SOC - P/(eta E);
isi: SOC <- SOC + |P| eta / E. Daya diminta dipotong ke +-mw lalu ke ruang SOC: buang <= (SOC - soc_min) E eta,
isi <= (soc_max - SOC) E / eta.

Strategi:
  * "jadwal": P diminta = profil BESS(t) x mw (profil -1..1, + buang);
  * "pangkas" tanpa cabang: L = beban pulau jam itu (1 pu) - P PLTS/PLTB berprofil pulau; buang L - target bila L >
    target, isi vf - L bila L < vf. BESS "pangkas" dengan target dan vf yang sama pada satu pulau membentuk satu
    kelompok yang melayani sisa berurutan (urutan model);
  * "pangkas" dengan cabang: F = |P sisi asal cabang| pada hitungan dengan BESS cabang 0 MW; diminta F - target bila
    positif, -(vf - F) bila F < vf (kepekaan aliran terhadap P BESS dianggap 1). BESS dengan cabang, target, dan vf
    yang sama membentuk satu kelompok yang melayani sisa F berurutan (urutan model), seperti kelompok beban pulau.
Semuanya kausal, jam demi jam, tanpa melihat ke depan. Modul ini tanpa Qt dan tanpa hitungan aliran daya; urutan
hitungan per jam ada di engine/timeseries.py.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

from ..core.constants import BESS_DEFAULTS, BESS_HOURS_TYPICAL
from ..core.model import gen_data_error
from ..core.profiles import assigned
from ..core.topology import Winding
from ..fmt import fm

# Selisih daya (MW) yang dianggap target pangkas tidak tercapai (TS09).
SHORT_TOL_MW = 1e-6


@dataclass
class Battery:
    """Satu BESS berstrategi pada satu pulau. `col`: indeks di `isl.gens`. `prof_col`: kolom profil BESS (jadwal).
    `target`, `vf`: target pangkas dan isi lembah (MW). `branch_col`: indeks cabang di `isl.branches` (-1 = beban
    pulau). `out`: kolom di `TimeSeriesResult.soc`. `idle`: diam 0 MW (TS10); SOC NaN bila datanya tidak sah.
    `group`: kelompok pangkas (beban pulau per (target, vf), cabang per (cabang, target, vf); -1 = bukan). `short`: baris jam target pangkas tidak tercapai (TS09)."""

    id: str
    col: int
    mw: float
    e_mwh: float
    eta: float
    soc_min: float
    soc_max: float
    soc: float
    mode: str
    prof_col: int = -1
    target: Optional[float] = None
    vf: Optional[float] = None
    branch_col: int = -1
    out: int = -1
    idle: bool = False
    group: int = -1
    name: str = ""
    short: list = field(default_factory=list)


def request(b: Battery, f: np.ndarray, net_load: float, flow: Optional[float]) -> float:
    """MW diminta sebelum batas daya dan SOC (+ buang). `f`: nilai profil jam itu per kolom. `net_load`: beban neto
    pulau (atau sisanya sesudah BESS sebelumnya sekelompok). `flow`: |P sisi asal cabang target| (MW, atau sisanya
    sesudah BESS sebelumnya sekelompok) atau None."""
    if b.mode == "jadwal":
        return float(f[b.prof_col]) * b.mw
    x = flow if b.branch_col >= 0 else net_load
    if x is None:
        return 0.0
    if x > b.target:
        return float(x - b.target)
    if x < b.vf:
        return -float(b.vf - x)
    return 0.0


def limit(b: Battery, p: float) -> float:
    """P dipotong ke +-mw lalu ke ruang SOC."""
    p = min(max(float(p), -b.mw), b.mw)
    if p > 0:
        return min(p, max(0.0, (b.soc - b.soc_min) * b.e_mwh * b.eta))
    if p < 0:
        return max(p, -max(0.0, (b.soc_max - b.soc) * b.e_mwh / b.eta))
    return 0.0


def advance(b: Battery, p: float) -> None:
    """SOC sesudah satu jam pada P (dipotong ke batas SOC untuk galat pembulatan)."""
    if p > 0:
        soc = b.soc - p / (b.eta * b.e_mwh)
    else:
        soc = b.soc - p * b.eta / b.e_mwh
    b.soc = min(max(soc, b.soc_min), b.soc_max)


def dispatch(bats: list, f: np.ndarray, net_load: float, flows: Optional[dict] = None) -> tuple:
    """(P per baterai (MW, sejajar `bats`), indeks baterai yang target pangkasnya tidak tercapai jam itu). `flows`:
    indeks baterai -> |P sisi asal cabang target|; None = hitungan pertama (BESS cabang 0 MW)."""
    p = np.zeros(len(bats))
    rest: dict = {}  # kelompok -> beban neto sisa
    first: dict = {}  # kelompok -> indeks baterai pertama
    short: list = []
    for i, b in enumerate(bats):
        if b.idle:
            continue
        if b.mode == "jadwal":
            p[i] = limit(b, request(b, f, net_load, None))
        else:
            if b.branch_col >= 0:
                if flows is None:
                    continue
                x = rest.get(b.group, flows[i])
                p[i] = limit(b, request(b, f, 0.0, x))
            else:
                x = rest.get(b.group, net_load)
                p[i] = limit(b, request(b, f, x, None))
            first.setdefault(b.group, i)
            rest[b.group] = x - p[i]
    for g, x in rest.items():
        b = bats[first[g]]
        if x > b.target + SHORT_TOL_MW:
            short.append(first[g])
    return p, sorted(short)


def make_batteries(net, isl, gen_of: dict, cols: list, bess_col: Callable[[str], int], year: int) -> tuple:
    """Baterai pulau untuk BESS berstrategi pada indeks `cols` di `isl.gens`. Kembalian: (baterai, temuan sebagai
    (kode, pesan, rincian, jenis, id), catatan nilai tipikal per BESS untuk asumsi)."""
    bats, found, notes = [], [], []
    keys = {}
    for k, (kind, e) in enumerate(isl.branches):
        if not isinstance(e, Winding):
            keys.setdefault(f"{kind}:{e.id}", k)
    known = {f"{kind}:{e.id}" for kind, e in net.links()}
    groups: dict = {}
    for j in cols:
        s = isl.gens[j]
        g = gen_of[s.id]
        b = Battery(s.id, j, float(s.cap), 0.0, 1.0, 0.0, 1.0, math.nan, g.bs_mode, name=s.name)
        bats.append(b)

        def idle(why: str) -> None:
            b.idle = True
            found.append(("TS10", f"{s.name}: data BESS tidak sah atau tidak lengkap",
                          f"{why} BESS dihitung diam 0 MW pada semua jam.", "gen", s.id))

        err = gen_data_error(g)
        if err is not None:
            idle(err)
            continue
        used = []
        val = {}
        for key in ("eff", "soc_min", "soc_max"):
            v = getattr(g, key)
            if v is None:
                v = BESS_DEFAULTS[key]
                used.append(f"{_label(key)} {fm(v, 2)}")
            val[key] = float(v)
        b.eta, b.soc_min, b.soc_max = math.sqrt(val["eff"]), val["soc_min"], val["soc_max"]
        soc0 = BESS_DEFAULTS["soc0"] if g.soc0 is None else float(g.soc0)
        b.soc = min(max(soc0, b.soc_min), b.soc_max)
        if g.soc0 is None:
            used.append(f"SOC awal {fm(soc0, 2)}" + (f" dipotong ke {fm(b.soc, 2)}" if b.soc != soc0 else ""))
        if b.mw <= 0:
            idle("Daya (MW) BESS kosong atau nol.")
            continue
        if g.bs_mode == "jadwal":
            pid, src = assigned(net, "gen", g)
            if pid is None:
                idle(f"Strategi jadwal memerlukan profil BESS; profil {g.prof} tidak ada atau bukan profil BESS."
                     if src == "tidak-dikenal" else "Strategi jadwal memerlukan profil BESS (kolom Profil kosong).")
                continue
            b.prof_col = bess_col(pid)
        else:
            if g.ps_target is None:
                idle("Strategi pangkas puncak memerlukan Target puncak (MW).")
                continue
            b.target = float(g.ps_target)
            b.vf = b.target if g.vf_target is None else float(g.vf_target)
            if g.ps_branch:
                if g.ps_branch not in keys:
                    idle(f"Cabang target {g.ps_branch} tidak berada di pulau yang sama dengan BESS atau tidak "
                         f"beroperasi pada tahun {year}." if g.ps_branch in known
                         else f"Cabang target {g.ps_branch} tidak dikenal.")
                    continue
                b.branch_col = keys[g.ps_branch]
            b.group = groups.setdefault((b.branch_col, b.target, b.vf), len(groups))
        if g.e_mwh is None:
            b.e_mwh = BESS_HOURS_TYPICAL * b.mw
            found.append(("TS11", f"{s.name}: kapasitas energi tipikal dipakai",
                          f"Energi (MWh) kosong; dipakai {fm(BESS_HOURS_TYPICAL, 0)} jam x {_num(b.mw)} MW = "
                          f"{_num(b.e_mwh)} MWh.", "gen", s.id))
        else:
            b.e_mwh = float(g.e_mwh)
        if used:
            notes.append(f"{s.id}: {', '.join(used)}")
    return bats, found, notes


def _label(key: str) -> str:
    return {"eff": "efisiensi", "soc_min": "SOC min", "soc_max": "SOC maks"}[key]


def _num(x: float) -> str:
    s = fm(x, 3)
    return s.rstrip("0").rstrip(",") if "," in s else s

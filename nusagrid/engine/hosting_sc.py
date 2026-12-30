"""Kriteria hubung singkat kapasitas tampung PLTS (tahap 2): bentuk tertutup per bus.

Kasus dasar: `run_short_circuit` kasus maksimum, standar IEC 60909, gangguan 3 fasa, tanpa cek silang. Jaringan
urutan positif tiap pulau disusun lagi dengan `build_fault_case` yang sama, sehingga faktor LU, profil prafault u,
dan sumbangan inverter yang ada sama dengan `sc_native.all_bus`.

PLTS tambahan P MW di bus j adalah sumber arus k x In, In = P / (akar 3 x kV bus), k = `Typicals().inverter_k`,
yaitu i = k P / Sbase pu. Seperti `all_bus` (3 fasa) untuk bus gangguan k:

    Ik"3(k, P) = c_k / |Z[k, k]| + |a_k + b_k P| / (|u_k| |Z[k, k]|)

dengan a_k = jumlah inverter IEC yang ada Z[k, at] i a3 u[at] (a3 = e^(-j sudut Z[at, at])), dan
b_k = Z[k, j] (k / Sbase) e^(-j sudut Z[j, j]) u[j]. Batas per bus k: Ik"3(k, P) <= (1 + `sc_rise_pct`/100) x
Ik"3 dasar, dan <= `Bus.ib` bila terisi (bus yang di kasus dasar sudah melebihi `ib`: naik <= `SC_BASE_TOL` %).
|a + b P| <= R adalah pertidaksamaan kuadrat dalam P; P_sc = akar positif terkecil atas semua k.

Pulau yang hubung singkatnya tidak dapat dihitung (terhalang, tanpa hasil, galat) atau yang memuat inverter mode grid
code tidak dinilai (HC06). Modul ini tanpa Qt.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..core.model import Network, pos
from ..core.validate import Issue
from ..fmt import fm

SC_BASE_TOL = 1.0  # %: bus yang di kasus dasar sudah melebihi `ib` boleh naik paling banyak sebesar ini
LIST_MAX = 10
SC_EQ_REL = 1e-9  # |a|^2 - r^2 di bawah ini (relatif) dianggap |a| = r (galat pembulatan saat Ik" dasar = batas)


@dataclass
class ScBase:
    """Data hubung singkat dasar satu pulau. Indeks = bus kasus `FaultCase` (termasuk bus bintang). `index`: id bus
    model -> indeks bus kasus (bus yang digabung saklar memakai bus wakil). `ik_base`: Ik"3 dasar kA per indeks (NaN
    untuk bus tanpa bus model). `limit`: batas kA per indeks (inf = tanpa batas), `limit_bus`: id bus model yang
    menentukan batas itu. `i_base`: arus dasar kA per indeks. `e`, `z1`, `u`, `a`: faktor c, diagonal Z1, profil
    prafault, dan sumbangan inverter yang ada (sebelum dibagi |u|). `lu`: faktor LU Y1 (kolom Z1 bus tambahan).
    `k_inv`: k inverter tambahan; `base_mva`: Sbase."""

    index: dict
    ik_base: np.ndarray
    limit: np.ndarray
    limit_bus: list
    i_base: np.ndarray
    e: np.ndarray
    z1: np.ndarray
    u: np.ndarray
    a: np.ndarray
    lu: object = field(repr=False)
    k_inv: float = 1.2
    base_mva: float = 100.0

    def limit_of(self, bus_id: str) -> float:
        """Batas kA bus model `bus_id` (batas bus kasusnya)."""
        return float(self.limit[self.index[bus_id]])

    def ik_at(self, p: np.ndarray | float, j: int) -> np.ndarray:
        """Ik"3 kA semua indeks dengan PLTS tambahan `p` MW di indeks `j`."""
        b = self._b(j)
        az, au = np.abs(self.z1), np.abs(self.u)
        return (self.e / az + np.abs(self.a + b * p) / (au * az)) * self.i_base

    def _b(self, j: int) -> np.ndarray:
        n = self.z1.size
        rhs = np.zeros(n, dtype=complex)
        rhs[j] = 1.0
        col = self.lu.solve(rhs)  # Z1[:, j]
        return col * (self.k_inv / self.base_mva) * np.exp(-1j * np.angle(col[j])) * self.u[j]


def _issue(rule: str, sev: str, msg: str, det: str, ident: str) -> Issue:
    return Issue(sev, rule, msg, det, "bus", ident)


def _listed(ids: list) -> str:
    shown = ", ".join(str(i) for i in ids[:LIST_MAX])
    return shown + (f", dan {fm(len(ids) - LIST_MAX)} lainnya" if len(ids) > LIST_MAX else "")


def sc_base(net: Network, year: int, opt, only: Optional[set] = None) -> tuple:
    """({id bus model: ScBase}, [Issue]) untuk kriteria hubung singkat (`opt.sc_rise_pct`). Bus pulau yang tidak dinilai
    tidak dimuat dan disebut di HC06; bus yang di kasus dasar sudah melebihi `ib` disebut di HC02. `only`: hanya bus
    model ini yang disebut di HC06 (bus yang dihitung studi); None = semua bus beroperasi."""
    from ..core.topology import reduce
    from ..core.validate import components
    from .convert import model_buses
    from .fault_case import FaultPoint, build_fault_case
    from .fault_native import _factors
    from .sc_native import zbus_diag
    from .shortcircuit import ShortCircuitOptions, run_short_circuit

    sopt = ShortCircuitOptions(case="max", faults=("3ph",), ip=False, ith=False, cross_check=False, standard="iec")
    typ = sopt.typicals
    rise = 1.0 + float(opt.sc_rise_pct) / 100.0
    obm = net.bus_map()
    in_bus = [b.id for b in net.buses if b.cod <= year]
    skipped: dict = {}  # alasan -> [id bus model]

    def skip(why: str, ids: list) -> None:
        sel = [b for b in ids if only is None or b in only]
        if sel:
            skipped.setdefault(why, []).extend(sel)

    def ik3(m: str) -> float:
        """Ik"3 dasar kA bus model `m`; NaN bila tidak ada hasil."""
        b = res.buses.get(m)
        x = None if b is None else b.ikss_ka.get("3ph")
        try:
            return float(x)
        except (TypeError, ValueError):
            return math.nan

    out: dict = {}
    over: list = []  # (id bus, Ik" dasar kA, ib kA)
    try:
        res = run_short_circuit(net, year, sopt)
    except Exception:  # galat mesin: kriteria tidak dinilai untuk semua bus, studi tetap berjalan
        res = None
        skip("hubung singkat pulau tidak dihitung", in_bus)
    if res is None:
        pass
    elif res.status == "blocked":
        skip("hubung singkat terhalang data model", in_bus)
    else:
        unsolved = set(res.unsolved_buses)
        topo = reduce(net, year)
        for ids in components(topo.net, year):
            members = model_buses(ids, topo)
            if not members:
                continue
            # bus tanpa hasil, atau Ik" bukan bilangan hingga positif: pulau tidak dinilai (bukan tanpa batas)
            if any(m in unsolved or not (ik3(m) > 0.0 and math.isfinite(ik3(m))) for m in members):
                skip("hubung singkat pulau tidak dihitung", members)
                continue
            try:
                point = FaultPoint("bus", next(b for b in ids if b not in topo.stars))
                fc = build_fault_case(net, year, ids, point, "max", typ, sopt.base_mva, topo=topo)
                if any(s.mode == "gridcode" for s in fc.isources):
                    skip("inverter grid code", members)
                    continue
                fx = _factors(fc)
                n = fc.Y[1].shape[0]
                z1 = zbus_diag(fx.lu[1], n)
                u = fx.u
                m_inv = len(fc.isources)
                if m_inv:
                    at = np.array([s.at for s in fc.isources], dtype=int)
                    ip = np.array([s.i_pu for s in fc.isources], dtype=float)
                    a3 = np.exp(-1j * np.angle(fx.z_inv[at, np.arange(m_inv)]))
                    a = fx.z_inv @ (ip * a3 * u[at])
                else:
                    a = np.zeros(n, dtype=complex)
                kv = np.asarray(fc.kv, dtype=float)
                i_base = fc.base_mva / (math.sqrt(3.0) * kv)
                ik_base = np.full(n, np.nan)
                limit = np.full(n, np.inf)
                limit_bus: list = [None] * n
                index = {}
                isl_over: list = []
                pos_of = {bid: i for i, bid in enumerate(fc.model_bus) if bid}
                for m in members:  # urutan model, wakil lebih dulu
                    k = pos_of[topo.alias.get(m, m)]
                    index[m] = k
                    ik = ik3(m)
                    ik_base[k] = ik
                    lim = rise * ik
                    ib = obm[m].ib
                    if pos(ib):
                        if ik > float(ib):
                            isl_over.append((m, ik, float(ib)))
                            lim = min(lim, (1.0 + SC_BASE_TOL / 100.0) * ik)
                        else:
                            lim = min(lim, float(ib))
                    if lim < limit[k]:
                        limit[k], limit_bus[k] = lim, m
                if not np.all(np.isfinite(i_base[list(index.values())])):
                    raise ValueError("tegangan bus tidak sah")
                base = ScBase(index, ik_base, limit, limit_bus, i_base, np.asarray(fc.c, dtype=float), z1, u, a,
                              fx.lu[1], float(typ.inverter_k), float(fc.base_mva))
            except Exception:  # galat mesin atau pemetaan: kriteria tidak dinilai, bukan optimis diam-diam
                skip("hubung singkat pulau tidak dihitung", members)
                continue
            over.extend(isl_over)
            for m in members:
                out[m] = base

    issues: list = []
    if skipped:
        ids = [b for v in skipped.values() for b in v]
        parts = "; ".join(f"{why} ({fm(len(v))} bus): {_listed(v)}" for why, v in skipped.items())
        issues.append(_issue(
            "HC06", "caution", "Kriteria hubung singkat tidak dinilai",
            f"Kriteria hubung singkat tidak dinilai karena {parts}. Kapasitas tampung PLTS bus itu hanya dibatasi "
            "kriteria aliran daya.", ids[0],
        ))
    if over:
        shown = "; ".join(f"{m} (Ik\" {fm(ik, 2)} kA, kapasitas pemutus {fm(ib, 1)} kA)"
                          for m, ik, ib in over[:LIST_MAX])
        more = f"; dan {fm(len(over) - LIST_MAX)} lainnya" if len(over) > LIST_MAX else ""
        issues.append(_issue(
            "HC02", "caution", "Elemen sudah melanggar di kasus dasar (arus hubung singkat)",
            f"{fm(len(over))} bus sudah melebihi kapasitas pemutus pada kasus dasar hubung singkat: {shown}{more}. "
            f"Bus itu tidak membuat kapasitas tampung 0; dinilai melanggar hanya bila Ik\" naik lebih dari "
            f"{fm(SC_BASE_TOL, 0)} %.", over[0][0],
        ))
    return out, issues


def sc_limit(base: ScBase, bus_id: str, opt=None) -> tuple:
    """(P_sc MW, id bus model pembatas, Ik"3 kA di bus itu pada P_sc) untuk PLTS tambahan di bus model `bus_id`.
    (math.inf, "", NaN) bila tidak ada batas (tanpa kopling ke bus mana pun). Bus yang batasnya sudah terlampaui pada
    P = 0 memberi P_sc = 0. `opt` tidak dipakai: batas sudah ditetapkan `sc_base` dari `opt.sc_rise_pct`."""
    j = base.index[bus_id]
    b = base._b(j)
    az, au = np.abs(base.z1), np.abs(base.u)
    fin = np.isfinite(base.limit)
    with np.errstate(invalid="ignore", divide="ignore"):
        r = (base.limit / base.i_base - base.e / az) * au * az  # |a + b P| <= r
        a2 = np.abs(base.a) ** 2
        bb = np.real(base.a * np.conj(b))
        c2 = np.abs(b) ** 2
        ok = fin & (c2 > 0.0)
        p = np.full(base.z1.size, np.inf)
        # P = 0 sudah melanggar (r < 0 atau |a| > r; diskriminan negatif hanya mungkin di sini): tidak ada P >= 0 yang
        # memenuhi -> 0, bukan akar yang dijepit dan masih melanggar. Selain itu 0 ada di antara kedua akar (diskriminan
        # >= 0; dijepit hanya untuk galat pembulatan saat |a| = r): akar besar.
        bad = fin & (~(r >= 0.0) | (a2 - r**2 > SC_EQ_REL * np.maximum(a2, 1e-300)))
        good = ok & ~bad
        disc = np.maximum(bb**2 - c2 * (a2 - r**2), 0.0)
        p[good] = np.maximum((-bb[good] + np.sqrt(disc[good])) / c2[good], 0.0)
        p[bad] = 0.0
    if not np.any(np.isfinite(p)):
        return math.inf, "", math.nan
    k = int(np.argmin(p))
    p_sc = float(p[k])
    ik = float((base.e[k] / az[k] + abs(base.a[k] + b[k] * p_sc) / (au[k] * az[k])) * base.i_base[k])
    return p_sc, base.limit_bus[k], ik

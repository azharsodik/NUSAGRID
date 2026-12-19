"""Diagnosis aliran daya yang tidak konvergen (DG11), spec §7.

Berjalan setelah PF07, dengan batas waktu dan dapat dibatalkan. Langkah berurutan: detektor data pada pulau yang
gagal, uji beban bertahap, uji tanpa batas Q, lalu elemen ekstrem di sekitar bus tersangka. Tidak ada patch dan model
tidak diubah. Langkah yang tidak sempat dikerjakan dikembalikan sebagai daftar nama berbahasa Indonesia.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, replace
from typing import Optional

from ..core.diagnose import diagnose
from ..core.topology import Winding
from ..core.validate import Issue
from ..fmt import code
from ..fmt import fm
from .convert import build_plan, model_buses
from .manager import run_power_flow
from .native import solve_newton

STEP_DATA = "pemeriksaan data pada pulau yang gagal"
STEP_LOAD = "uji beban bertahap (75, 50, dan 25 % beban puncak)"
STEP_QLIM = "uji tanpa batas daya reaktif pembangkit"
STEP_NEAR = "pemeriksaan elemen di sekitar bus tersangka"
STEPS = (STEP_DATA, STEP_LOAD, STEP_QLIM, STEP_NEAR)

LOAD_STEPS = (0.75, 0.5, 0.25)
Z_MIN_PU, Z_MAX_PU = 1e-4, 10.0
HOPS = 2


class _Stop(Exception):
    """Batas waktu habis atau dibatalkan di tengah langkah; temuan yang sudah ada tetap dipakai."""


class _Ctl:
    def __init__(self, budget_s: float, cancel: Optional[threading.Event]):
        self.deadline = time.monotonic() + budget_s
        self.cancel = cancel

    def ok(self) -> bool:
        return not (self.cancel is not None and self.cancel.is_set()) and time.monotonic() < self.deadline

    def check(self) -> None:
        if not self.ok():
            raise _Stop()


@dataclass
class Cause:
    rank: int
    title: str
    evidence: tuple = ()
    kind: str = ""
    id: str = ""


def _failed(result) -> list:
    return [i for i in result.islands if i.status == "not_converged"]


def _elem_buses(net, k: str, ident: str) -> tuple:
    if k == "bus":
        return (ident,)
    if k in ("line", "trafo"):
        for e in net.lines if k == "line" else net.trafos:
            if e.id == ident:
                return (e.a, e.b)
        return ()
    for e in {"gen": net.gens, "load": net.loads, "cap": getattr(net, "caps", [])}.get(k, []):
        if e.id == ident:
            return (e.bus,)
    return ()


def _step_data(net, year, failed_buses: set) -> list:
    out = []
    ignored = set(net.ignored)
    for iss in diagnose(net, year):
        if iss.confidence != "tinggi" or iss.ignore_key in ignored:
            continue  # temuan yang diabaikan pengguna tidak dijadikan penyebab
        if any(b in failed_buses for b in _elem_buses(net, iss.k, iss.id)):
            out.append(Cause(0, iss.msg, tuple(iss.evidence), iss.k, iss.id))
    return out


def _island_solved(res, bus_sets: list) -> bool:
    by = {frozenset(i.bus_ids): i for i in res.islands}
    return all(by.get(s) is not None and by[s].status == "solved" for s in bus_sets)


def _step_load(net, year, options, failed_buses: set, bus_sets: list, ctl, out: list, state: dict) -> None:
    base = options.level
    for f in LOAD_STEPS:
        ctl.check()
        res = run_power_flow(net, year, replace(options, level=base * f, crosscheck=False))
        if _island_solved(res, bus_sets):
            pct = fm(base * f * 100.0, 0)
            ev = [f"Perhitungan konvergen sampai {pct} % beban puncak, dan gagal pada tingkat yang lebih tinggi."]
            vs = [b for k, b in res.buses.items() if k in failed_buses]
            if vs:
                lo = min(vs, key=lambda b: b.vm_pu)
                ev.append(f"Pada tingkat itu bus bertegangan terendah adalah {code(lo.id)} ({fm(lo.vm_pu, 3)} pu).")
                out.append(Cause(0, "Beban melampaui kemampuan jaringan (tegangan runtuh)", tuple(ev), "bus", lo.id))
            else:
                out.append(Cause(0, "Beban melampaui kemampuan jaringan (tegangan runtuh)", tuple(ev)))
            state["collapse"] = True
            return
    out.append(
        Cause(
            0,
            "Gagal pada semua tingkat beban uji: data atau topologi lebih mungkin menjadi penyebab",
            ("Perhitungan tidak konvergen bahkan pada 25 % beban puncak.",),
        )
    )


def _step_qlim(net, year, options, bus_sets: list, ctl, out: list) -> None:
    if not options.enforce_q_limits:
        return
    ctl.check()
    res = run_power_flow(net, year, replace(options, enforce_q_limits=False, crosscheck=False))
    if _island_solved(res, bus_sets):
        out.append(
            Cause(
                0,
                "Batas daya reaktif pembangkit terlalu sempit",
                ("Perhitungan konvergen bila batas daya reaktif pembangkit dilepas.",),
            )
        )


def _suspect_bus(isl, pf07_ids: dict) -> Optional[str]:
    """Bus dengan galat terbesar: dari solver native pada pulau itu, atau dari temuan PF07 bila tidak ada."""
    try:
        sol = solve_newton(isl.case)
        if sol.suspect is not None:
            return isl.case.bus_ids[sol.suspect]
    except Exception:
        # Galat solver native tidak boleh menjatuhkan diagnosis; tanpa bus tersangka dari solver, pakai bus dari PF07
        # (bisa None), dan langkah sekitar bus tersangka dilewati untuk pulau itu.
        pass
    return pf07_ids.get(frozenset(isl.bus_ids))


def _near(isl, suspect: str, collapse: bool) -> list:
    case = isl.case
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    if suspect not in idx:
        return []
    reach = {idx[suspect]}
    for _ in range(HOPS):
        reach |= {int(t) for f, t in zip(case.f, case.t) if int(f) in reach} | {
            int(f) for f, t in zip(case.f, case.t) if int(t) in reach
        }
    causes = []
    for i, (kind, el) in enumerate(isl.branches):
        if int(case.f[i]) not in reach or int(case.t[i]) not in reach:
            continue
        # belitan trafo tiga belitan (trafo sintetis model hitung) dilaporkan sebagai trafo tiga belitan asalnya
        ident, name = el.id, code(el.id)
        if isinstance(el, Winding):
            kind, ident, name = "trafo3", el.trafo3, f"{code(el.trafo3)} belitan {el.side.upper()}"
        z = math.hypot(float(case.r[i]), float(case.x[i]))
        if z < Z_MIN_PU or z > Z_MAX_PU:
            word = "nyaris nol" if z < Z_MIN_PU else "sangat besar"
            causes.append(
                Cause(
                    0,
                    f"Impedansi cabang tidak wajar: {name}",
                    (f"Impedansi {name} {fm(z, 6)} pu ({word}), di sekitar bus tersangka {code(suspect)}.",),
                    kind,
                    ident,
                )
            )
        tmin, tmax, tpos = getattr(el, "tap_min", None), getattr(el, "tap_max", None), getattr(el, "tap_pos", None)
        if kind in ("trafo", "trafo3") and tpos is not None and tmin is not None and tmax is not None and tpos in (tmin, tmax):
            end = "terendah" if tpos == tmin else "tertinggi"
            causes.append(
                Cause(
                    0,
                    f"Tap trafo di ujung rentang: {name}",
                    (f"Posisi tap {fm(tpos, 0)} sama dengan posisi {end} rentangnya.",),
                    kind,
                    ident,
                )
            )
    over = []
    for ld, p, q in isl.loads:
        j = idx.get(ld.bus)
        if j is None or j not in reach:
            continue
        rating = sum(
            float(isl.ratings[i] or 0.0)
            for i in range(len(isl.branches))
            if int(case.f[i]) == j or int(case.t[i]) == j
        )
        sva = math.hypot(float(p), float(q))  # daya semu pada tingkat beban yang didiagnosis
        if rating > 0 and sva > rating:
            over.append((ld, sva, rating))
    if over and not collapse:  # bila tegangan runtuh sudah terbukti, temuan ini mubazir
        lines = [f"{code(ld.id)} di {code(ld.bus)}: {fm(sva, 1)} MVA > {fm(rt, 1)} MVA" for ld, sva, rt in over[:10]]
        if len(over) > 10:
            lines.append(f"…dan {len(over) - 10} lainnya")
        causes.append(
            Cause(
                0,
                f"{len(over)} beban melebihi kapasitas cabang pemasok",
                tuple(lines),
                "load",
                over[0][0].id,
            )
        )
    return causes


def _step_near(net, year, options, failed: list, result, ctl, out: list, state: dict) -> None:
    ctl.check()
    plan = build_plan(net, year, options)
    pf07 = {}
    for iss in result.issues:
        if iss.rule == "PF07" and iss.id:
            for i in failed:
                if iss.id in i.bus_ids:
                    pf07[frozenset(i.bus_ids)] = iss.id
    idxs = {frozenset(i.bus_ids) for i in failed}
    for isl in plan.islands:
        # pulau hasil memuat bus model (anggota saklar, tanpa bus bintang); pulau rencana memuat bus model hitung
        key = frozenset(model_buses(isl.bus_ids, plan.topo))
        if isl.status == "ready" and key in idxs and isl.case is not None:
            ctl.check()
            s = _suspect_bus(isl, {frozenset(isl.bus_ids): pf07[key]} if key in pf07 else {})
            if s:
                out.extend(_near(isl, s, state.get("collapse", False)))


def diagnose_failure(
    net,
    year: int,
    options,
    result,
    budget_s: float = 10.0,
    cancel: Optional[threading.Event] = None,
) -> tuple:
    """Daftar penyebab berperingkat dan nama langkah yang tidak sempat diperiksa."""
    ctl = _Ctl(budget_s, cancel)
    failed = _failed(result)
    bus_sets = [frozenset(i.bus_ids) for i in failed]
    failed_buses = set().union(*bus_sets) if bus_sets else set()
    causes: list = []
    skipped: list = []
    state: dict = {}
    runners = (
        (STEP_DATA, lambda out: out.extend(_step_data(net, year, failed_buses))),
        (STEP_LOAD, lambda out: _step_load(net, year, options, failed_buses, bus_sets, ctl, out, state)),
        (STEP_QLIM, lambda out: _step_qlim(net, year, options, bus_sets, ctl, out)),
        (STEP_NEAR, lambda out: _step_near(net, year, options, failed, result, ctl, out, state)),
    )
    stop = False
    for name, fn in runners:
        if not stop and not ctl.ok():
            stop = True
        if stop:
            skipped.append(name)
            continue
        if not failed:
            continue
        out: list = []
        try:
            fn(out)
        except _Stop:
            stop = True
            skipped.append(name)  # sebagian selesai; temuan yang sudah ada tetap dipakai
        causes.extend(out)
    for n, c in enumerate(causes, 1):
        c.rank = n
    return causes, skipped


def causes_to_issues(causes: list) -> list:
    """Penyebab menjadi temuan DG11: peringkat 1 alarm, sisanya caution. Tanpa patch."""
    return [
        Issue(
            "alarm" if c.rank == 1 else "caution",
            "DG11",
            c.title,
            " ".join(c.evidence),
            c.kind,
            c.id,
            evidence=tuple(c.evidence),
        )
        for c in causes
    ]

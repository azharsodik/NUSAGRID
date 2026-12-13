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
from ..core.validate import Issue
from ..fmt import code
from ..fmt import fm
from .convert import build_plan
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
    for iss in diagnose(net, year):
        if iss.confidence != "tinggi":
            continue
        if any(b in failed_buses for b in _elem_buses(net, iss.k, iss.id)):
            out.append(Cause(0, iss.msg, tuple(iss.evidence), iss.k, iss.id))
    return out


def _island_solved(res, bus_sets: list) -> bool:
    by = {frozenset(i.bus_ids): i for i in res.islands}
    return all(by.get(s) is not None and by[s].status == "solved" for s in bus_sets)


def _step_load(net, year, options, failed_buses: set, bus_sets: list) -> list:
    base = options.level
    for f in LOAD_STEPS:
        res = run_power_flow(net, year, replace(options, level=base * f, crosscheck=False))
        if _island_solved(res, bus_sets):
            pct = fm(base * f * 100.0, 0)
            ev = [f"Perhitungan konvergen sampai {pct} % beban puncak, dan gagal pada tingkat yang lebih tinggi."]
            vs = [b for k, b in res.buses.items() if k in failed_buses]
            if vs:
                lo = min(vs, key=lambda b: b.vm_pu)
                ev.append(f"Pada tingkat itu bus bertegangan terendah adalah {code(lo.id)} ({fm(lo.vm_pu, 3)} pu).")
                return [Cause(0, "Beban melampaui kemampuan jaringan (tegangan runtuh)", tuple(ev), "bus", lo.id)]
            return [Cause(0, "Beban melampaui kemampuan jaringan (tegangan runtuh)", tuple(ev))]
    return [
        Cause(
            0,
            "Gagal pada semua tingkat beban uji: data atau topologi lebih mungkin menjadi penyebab",
            ("Perhitungan tidak konvergen bahkan pada 25 % beban puncak.",),
        )
    ]


def _step_qlim(net, year, options, bus_sets: list) -> list:
    if not options.enforce_q_limits:
        return []
    res = run_power_flow(net, year, replace(options, enforce_q_limits=False, crosscheck=False))
    if _island_solved(res, bus_sets):
        return [
            Cause(
                0,
                "Batas daya reaktif pembangkit terlalu sempit",
                ("Perhitungan konvergen bila batas daya reaktif pembangkit dilepas.",),
            )
        ]
    return []


def _suspect_bus(isl, pf07_ids: dict) -> Optional[str]:
    """Bus dengan galat terbesar: dari solver native pada pulau itu, atau dari temuan PF07 bila tidak ada."""
    try:
        sol = solve_newton(isl.case)
        if sol.suspect is not None:
            return isl.case.bus_ids[sol.suspect]
    except Exception:
        pass
    return pf07_ids.get(frozenset(isl.bus_ids))


def _near(isl, suspect: str) -> list:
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
        z = math.hypot(float(case.r[i]), float(case.x[i]))
        if z < Z_MIN_PU or z > Z_MAX_PU:
            word = "nyaris nol" if z < Z_MIN_PU else "sangat besar"
            causes.append(
                Cause(
                    0,
                    f"Impedansi cabang tidak wajar: {code(el.id)}",
                    (f"Impedansi {code(el.id)} {fm(z, 6)} pu ({word}), di sekitar bus tersangka {code(suspect)}.",),
                    kind,
                    el.id,
                )
            )
        tmin, tmax, tpos = getattr(el, "tap_min", None), getattr(el, "tap_max", None), getattr(el, "tap_pos", None)
        if kind == "trafo" and tpos is not None and tmin is not None and tmax is not None and tpos in (tmin, tmax):
            end = "terendah" if tpos == tmin else "tertinggi"
            causes.append(
                Cause(
                    0,
                    f"Tap trafo di ujung rentang: {code(el.id)}",
                    (f"Posisi tap {fm(tpos, 0)} sama dengan posisi {end} rentangnya.",),
                    "trafo",
                    el.id,
                )
            )
    for ld, p, _q in isl.loads:
        j = idx.get(ld.bus)
        if j is None or j not in reach:
            continue
        rating = sum(
            float(isl.ratings[i] or 0.0)
            for i in range(len(isl.branches))
            if int(case.f[i]) == j or int(case.t[i]) == j
        )
        if rating > 0 and p > rating:
            causes.append(
                Cause(
                    0,
                    f"Beban melebihi rating cabang pemasok: {code(ld.id)}",
                    (f"Beban {fm(p, 1)} MW di bus {code(ld.bus)}, rating cabang pemasok hanya {fm(rating, 1)} MVA.",),
                    "load",
                    ld.id,
                )
            )
    return causes


def _step_near(net, year, options, failed: list, result) -> list:
    plan = build_plan(net, year, options)
    pf07 = {}
    for iss in result.issues:
        if iss.rule == "PF07" and iss.id:
            for i in failed:
                if iss.id in i.bus_ids:
                    pf07[frozenset(i.bus_ids)] = iss.id
    out = []
    idxs = {frozenset(i.bus_ids) for i in failed}
    for isl in plan.islands:
        if isl.status == "ready" and frozenset(isl.bus_ids) in idxs and isl.case is not None:
            s = _suspect_bus(isl, pf07)
            if s:
                out.extend(_near(isl, s))
    return out


def diagnose_failure(
    net,
    year: int,
    options,
    result,
    budget_s: float = 10.0,
    cancel: Optional[threading.Event] = None,
) -> tuple:
    """Daftar penyebab berperingkat dan nama langkah yang tidak sempat diperiksa."""
    start = time.monotonic()
    failed = _failed(result)
    bus_sets = [frozenset(i.bus_ids) for i in failed]
    failed_buses = set().union(*bus_sets) if bus_sets else set()
    causes: list = []
    skipped: list = []
    stop = False
    runners = (
        (STEP_DATA, lambda: _step_data(net, year, failed_buses)),
        (STEP_LOAD, lambda: _step_load(net, year, options, failed_buses, bus_sets)),
        (STEP_QLIM, lambda: _step_qlim(net, year, options, bus_sets)),
        (STEP_NEAR, lambda: _step_near(net, year, options, failed, result)),
    )
    for name, fn in runners:
        if not stop and ((cancel is not None and cancel.is_set()) or time.monotonic() - start >= budget_s):
            stop = True
        if stop:
            skipped.append(name)
            continue
        if failed:
            causes.extend(fn())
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

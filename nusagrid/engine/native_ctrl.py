"""Kendali OLTC dan shunt bertingkat di mesin native, meniru pengendali pandapower 3.5.6 yang dipakai mesin pandapower.

Aturan OLTC (`DiscreteTapControl`), pada tegangan V bus kendali sisi `TapCtrl.side`:
    coeff = (1 bila sisi tap hv, selain itu -1) x (-1 bila bus kendali sisi hv) x (-1 bila langkah tap negatif)
    coeff = 1 : V < vmin dan pos > tap_min -> pos - 1;  V > vmax dan pos < tap_max -> pos + 1
    coeff = -1: V < vmin dan pos < tap_max -> pos + 1;  V > vmax dan pos > tap_min -> pos - 1
    tercapai bila vmin < V < vmax (ketat), atau tap mentok di batas yang searah kesalahan. OLTC yang bus kendalinya bus
    REF pulau tidak bekerja (dianggap tercapai), seperti `nothing_to_do` pandapower (bus jaringan luar).
Aturan shunt (`DiscreteShuntController`, Q pandapower = -Mvar, sign = -tanda(Mvar)):
    V > vset + tol -> tingkat + sign;  V <= vset - tol -> tingkat - sign;  dipotong ke 0..jumlah tingkat
    tercapai bila |V - vset| < tol; juga reaktor (V < vset dan tingkat 0) atau (V > vset dan tingkat maks), dan
    kapasitor (V < vset dan tingkat maks) atau (V > vset dan tingkat 0).
Putaran (`run_control`): selesaikan, lalu selama ada kendali yang belum tercapai, langkahkan semua yang belum tercapai
sekaligus, susun ulang kasus, dan selesaikan lagi mulai dari tegangan sebelumnya; paling banyak `CTRL_MAX_STEPS`
langkah. Bila habis, jaring pengaman yang sama dengan mesin pandapower: pulau dihitung pada posisi awal dan setiap
OLTC dan shunt terkendali dilaporkan PF21 dengan teks yang sama (`convert.skipped_controls`).
"""
from __future__ import annotations

import dataclasses
from typing import Optional

import numpy as np

from ..core.model import cap_steps, num
from ..fmt import fm
from .admittance import build_admittance
from .convert import (
    IslandPlan, Plan, _tap_shift, _trafo_sides, control_log, controlled_case, recorded_tap, shunt_limit_text,
    skipped_controls, tap_limit_text, uncontrolled_log,
)
from .native import solve_newton
from .schema import REF, ControlState, PFCase, RawSolution

# Langkah kendali paling banyak, sama dengan run_control(max_iter=30) pandapower.
CTRL_MAX_STEPS = 30
# Isi tembolok admitansi per keadaan kendali paling banyak (LRU).
ADM_CACHE_MAX = 64


def _coeff(c) -> int:
    """Arah langkah OLTC, sama dengan `TrafoController._set_tap_side_coeff` (pengubah rasio: tap_sign = 1)."""
    t = c.trafo
    coeff = 1 if _tap_shift(t)[0] == "hv" else -1
    if c.side == "hv":
        coeff = -coeff
    if float(t.tap_step) < 0:
        coeff = -coeff
    return coeff


def _tap_rule(c, coeff: int, pos: float, vm: float) -> tuple:
    """(tercapai, posisi berikut) satu OLTC pada tegangan bus kendali `vm`."""
    lo, hi = float(c.trafo.tap_min), float(c.trafo.tap_max)
    if coeff == 1:
        reached = (vm < c.vmin and pos == lo) or (vm > c.vmax and pos == hi)
        step = -1 if (vm < c.vmin and pos > lo) else (1 if (vm > c.vmax and pos < hi) else 0)
    else:
        reached = (vm < c.vmin and pos == hi) or (vm > c.vmax and pos == lo)
        step = 1 if (vm < c.vmin and pos < hi) else (-1 if (vm > c.vmax and pos > lo) else 0)
    return reached or (c.vmin < vm < c.vmax), pos + step


def _shunt_rule(c, step: int, vm: float) -> tuple:
    """(tercapai, tingkat berikut) satu shunt terkendali pada tegangan busnya `vm`."""
    mvar = num(c.cap.mvar)
    sign = -1 if mvar > 0 else 1  # tanda Q pandapower (-Mvar); Mvar nol ditolak konverter
    if abs(vm - c.vset) < c.tol:
        reached = True
    elif sign > 0:  # reaktor (Q pandapower >= 0)
        reached = (vm < c.vset and step == 0) or (vm > c.vset and step == c.steps)
    else:
        reached = (vm < c.vset and step == c.steps) or (vm > c.vset and step == 0)
    nxt = step
    if vm > c.vset + c.tol:
        nxt = step + sign
    elif vm <= c.vset - c.tol:
        nxt = step - sign
    return reached, int(min(max(nxt, 0), c.steps))


def state_key(taps: list, shunts: list, tap_pos: dict, step_of: dict) -> tuple:
    """Kunci tembolok admitansi untuk keadaan kendali: (posisi tap per OLTC, tingkat per shunt), urutan `taps` dan
    `shunts` yang dijalankan."""
    return tuple(tap_pos[c.k] for c in taps), tuple(step_of[c.cap.id] for c in shunts)


def _state_case(base: PFCase, isl: IslandPlan, cnet, plan: Plan, taps: dict, steps: dict, rec_taps: dict,
                rec_steps: dict) -> PFCase:
    """Kasus `base` dengan cabang trafo dan shunt per bus pada keadaan kendali (`taps`, `steps`). Hanya elemen yang
    posisinya berbeda dari tercatat yang disusun ulang, sehingga keadaan tercatat memberi `base` itu sendiri."""
    moved = ControlState(
        taps={k: p for k, p in taps.items() if p != rec_taps[k]},
        steps={i: s for i, s in steps.items() if s != rec_steps[i]},
    )
    if not (moved.taps or moved.steps):
        return base
    cc = controlled_case(isl, cnet, plan, moved)
    if base is isl.case:
        return cc
    return dataclasses.replace(base, r=cc.r, x=cc.x, g=cc.g, b=cc.b, tap=cc.tap, shift=cc.shift, bs=cc.bs)


def solve_controlled(
    isl: IslandPlan, cnet, plan: Plan, case: Optional[PFCase] = None, tol: float = 1e-8, max_iter: int = 30, *,
    state0: Optional[ControlState] = None, v0=None, adm_cache: Optional[dict] = None,
) -> RawSolution:
    """Aliran daya native satu pulau dengan kendali OLTC dan shunt bertingkat (opsi `tap_control` dan
    `shunt_control`, data dari `isl.controls`). Tidak pernah melempar galat numerik.

    case: kasus yang dihitung (None = `isl.case`; deret waktu memberi kasus jam dengan cabang dan shunt tercatat).
    state0: posisi tap dan tingkat awal (None = posisi tercatat model; elemen yang tidak ada = tercatat).
    v0: tegangan awal (None = start datar). adm_cache: tembolok (Ybus, Yf, Yt) per keadaan kendali (kunci = tuple
    posisi), paling banyak `ADM_CACHE_MAX` isi; satu tembolok per pulau, dipakai bersama antarpanggilan (deret waktu).
    Hasil memuat `state` (ControlState: taps, steps, at_limit, skipped) dan `case` (kasus terkendali akhir). Tanpa
    kendali yang dijalankan, hasilnya sama dengan `solve_newton` langsung (state None)."""
    opt = plan.options
    enforce = bool(opt.enforce_q_limits)
    base = case if case is not None else isl.case
    taps = list(isl.controls.taps) if opt.tap_control else []
    shunts = list(isl.controls.shunts) if opt.shunt_control else []
    cache = adm_cache if adm_cache is not None else {}

    def adm_of(key: tuple, c: PFCase) -> tuple:
        adm = cache.pop(key, None)
        if adm is None:
            adm = build_admittance(c)
            while len(cache) >= ADM_CACHE_MAX:
                cache.pop(next(iter(cache)))
        cache[key] = adm  # paling baru di belakang
        return adm

    if not taps and not shunts:
        adm = adm_of((), base) if adm_cache is not None else None
        return solve_newton(base, tol, max_iter, adm, v0=v0, enforce_q=enforce)

    rec_taps = {c.k: recorded_tap(c.trafo) for c in taps}
    rec_steps = {c.cap.id: cap_steps(c.cap)[1] for c in shunts}
    s0 = state0 or ControlState()
    tap_pos = {c.k: float(s0.taps.get(c.k, rec_taps[c.k])) for c in taps}
    step_of = {c.cap.id: int(s0.steps.get(c.cap.id, rec_steps[c.cap.id])) for c in shunts}
    start_taps, start_steps = dict(tap_pos), dict(step_of)

    idx = {b: i for i, b in enumerate(base.bus_ids)}
    bm = cnet.bus_map()
    tap_bus = []  # (indeks bus kendali, id bus, coeff, aktif)
    for c in taps:
        hv, lv, _, _ = _trafo_sides(c.trafo, bm)
        b = (hv if c.side == "hv" else lv).id
        tap_bus.append((idx[b], b, _coeff(c), int(base.kind[idx[b]]) != REF))
    shunt_bus = [(idx[c.cap.bus], c.cap.bus) for c in shunts]

    def solve(v_start):
        key = state_key(taps, shunts, tap_pos, step_of)
        cc = _state_case(base, isl, cnet, plan, tap_pos, step_of, rec_taps, rec_steps)
        return cc, solve_newton(cc, tol, max_iter, adm_of(key, cc), v0=v_start, enforce_q=enforce)

    cc, sol = solve(v0)
    first = (cc, sol)
    steps_done = 0
    while sol.converged:
        vm = np.abs(sol.v)
        pending = False
        new_taps, new_steps = dict(tap_pos), dict(step_of)
        for c, (i, _, coeff, active) in zip(taps, tap_bus):
            if not active:
                continue  # bus kendali REF: tidak bekerja
            ok, nxt = _tap_rule(c, coeff, tap_pos[c.k], float(vm[i]))
            if not ok:
                pending = True
                new_taps[c.k] = nxt
        for c, (i, _) in zip(shunts, shunt_bus):
            ok, nxt = _shunt_rule(c, step_of[c.cap.id], float(vm[i]))
            if not ok:
                pending = True
                new_steps[c.cap.id] = nxt
        if not pending:
            break
        if steps_done == CTRL_MAX_STEPS:
            return _safety_net(first, taps, shunts, start_taps, start_steps)
        steps_done += 1
        tap_pos, step_of = new_taps, new_steps
        cc, sol = solve(sol.v)
    if not sol.converged:
        if steps_done:
            sol.log.append(
                f"Kendali native: aliran daya tidak konvergen setelah {steps_done} langkah kendali (posisi tap "
                f"{', '.join(f'{c.trafo.id} {fm(tap_pos[c.k], 0)}' for c in taps) or '-'}; tingkat shunt "
                f"{', '.join(f'{c.cap.id} {step_of[c.cap.id]}' for c in shunts) or '-'})."
            )
        return sol
    vm = np.abs(sol.v)
    state = ControlState(taps=dict(tap_pos), steps=dict(step_of))
    for c, (i, b, _, _) in zip(taps, tap_bus):
        text = tap_limit_text(c, tap_pos[c.k], float(vm[i]), b)
        if text is not None:
            state.at_limit.append(("trafo", c.trafo.id, text))
    for c, (i, b) in zip(shunts, shunt_bus):
        text = shunt_limit_text(c, step_of[c.cap.id], float(vm[i]), b)
        if text is not None:
            state.at_limit.append(("cap", c.cap.id, text))
    sol.state, sol.case = state, cc
    sol.log.extend(control_log(state, taps, shunts, "native", "native"))
    sol.log.append(f"Kendali native mencapai keadaan tetap dalam {steps_done} langkah.")
    return sol


def _safety_net(first: tuple, taps: list, shunts: list, start_taps: dict, start_steps: dict) -> RawSolution:
    """Hasil pada posisi awal setelah kendali tidak mencapai keadaan tetap dalam `CTRL_MAX_STEPS` langkah: setiap OLTC
    dan shunt terkendali dicatat sebagai kontrol yang tidak dijalankan (PF21), seperti mesin pandapower."""
    cc, sol = first
    state = ControlState(taps=dict(start_taps), steps=dict(start_steps))
    state.skipped = skipped_controls(taps, shunts, state.taps, state.steps)
    sol.state, sol.case = state, cc
    sol.log.extend([
        uncontrolled_log(taps, shunts),
        f"Kendali native belum mencapai keadaan tetap setelah {CTRL_MAX_STEPS} langkah.",
    ])
    return sol

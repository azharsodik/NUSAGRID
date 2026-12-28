"""Manajer mesin: memilih mesin, membangun rencana hitung, menjalankan solver per pulau, menyusun hasil.

Lapisan antarmuka hanya perlu memanggil `run_power_flow`. Mesin lain dapat didaftarkan pada `ENGINES`
selama memenuhi antarmuka kecil: `id`, `name`, `version`, `solver`, `available()` dan `solve(case, tol, max_iter)`.
Mesin yang juga punya `solve_island(isl, net, plan, tol, max_iter)` dipanggil per pulau dengan data per elemen; `net`
adalah model hitung hasil reduksi topologi (`plan.topo.net`), tempat elemen pulau merujuk busnya.

Mesin bawaan: pandapower bila terpasang (batas Q pembangkit dan kontrol otomatis dijalankan, hasil dicek silang
dengan mesin native), selain itu mesin native (batas Q, OLTC, dan shunt bertingkat dijalankan, slack terdistribusi
tidak; PF16 menyebutnya). Kontrol yang dijalankan tiap mesin: `ENGINE_CONTROLS`.

Pulau dengan PLTS/PLTB bermode Q(V): mesin native menyelesaikan Q(V) di dalam Newton (`gen_q.native_qv_case`, satu
hitungan pulau, kontrol otomatis di dalamnya). Bila hitungan itu tidak konvergen, dan untuk pandapower (mulai dari q
hasil native bila konvergen), dipakai putaran luar `gen_q.solve_qv` yang membungkus hitungan pulau; putaran yang habis
memberi PF26. Pulau lain memakai jalur biasa.
"""
from __future__ import annotations

import dataclasses
import math
from datetime import datetime
from typing import Optional

import numpy as np

from ..core.model import Network
from ..core.validate import Issue
from ..fmt import code, fm
from . import pp_pf
from .convert import IslandPlan, Plan, build_plan
from .external import PandapowerEngine
from .gen_q import QV_TOL_MVAR, item_q, native_qv_case, qv_slots, solve_qv, with_q
from .native import NativeEngine
from .postprocess import assemble
from .schema import PV, EngineError, PowerFlowOptions, PowerFlowResult, RawSolution

ENGINES = {"native": NativeEngine, "pandapower": PandapowerEngine}


def engine_info() -> list:
    """Daftar mesin terdaftar: id, nama, versi, dan ketersediaannya pada komputer ini."""
    out = []
    for key, cls in ENGINES.items():
        eng = cls()
        ok = eng.available()
        out.append({"id": key, "name": eng.name, "version": eng.version if ok else "", "available": ok})
    return out


def get_engine(engine) -> object:
    """Mesin dari id (teks) atau objek yang sudah berupa mesin."""
    if hasattr(engine, "solve"):
        return engine
    cls = ENGINES.get(engine)
    if cls is None:
        raise EngineError(f"Mesin hitung tidak dikenal: {engine}. Pilihan: {', '.join(ENGINES)}.")
    eng = cls()
    if not eng.available():
        raise EngineError(f"Mesin hitung {engine} tidak tersedia pada komputer ini.")
    return eng


def default_engine(opt: PowerFlowOptions) -> str:
    """Mesin bila tidak dipilih: `opt.engine`, lalu pandapower bila terpasang, selain itu native."""
    if opt.engine:
        return opt.engine
    return "pandapower" if PandapowerEngine().available() else "native"


# Kontrol otomatis: (kunci opsi, nama pada pesan, akibat bila tidak dijalankan). Kontrol yang dijalankan tiap mesin ada
# di ENGINE_CONTROLS; mesin lain tidak menjalankan satu pun.
CONTROLS = (
    ("enforce_q_limits", "batas daya reaktif", "pembangkit di bus PV dapat melampaui batas Q-nya"),
    ("tap_control", "OLTC", "tap trafo tetap pada posisi tercatat"),
    ("shunt_control", "kendali tingkat shunt", "shunt tetap pada tingkat tercatat"),
    ("distributed_slack", "slack terdistribusi", "selisih daya hanya ditanggung bus slack"),
)
ENGINE_CONTROLS = {
    "pandapower": ("enforce_q_limits", "tap_control", "shunt_control", "distributed_slack"),
    "native": ("enforce_q_limits", "tap_control", "shunt_control"),
}
NATIVE_CONTROLS = ENGINE_CONTROLS["native"]


def _run_controls(eng_id: str):
    """Argumen `build_plan(run_controls=...)` untuk mesin: True bila semua kontrol dijalankan, selain itu himpunan
    kunci opsi kontrol yang dijalankan (batas Q tidak termasuk: selalu disusun konverter)."""
    keys = ENGINE_CONTROLS.get(eng_id, ())
    if set(keys) == {key for key, _, _ in CONTROLS}:
        return True
    return frozenset(k for k in keys if k != "enforce_q_limits")


def _positive(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def control_data(plan: Plan, net: Network) -> dict:
    """Jumlah elemen berdata per kontrol pada pulau yang dihitung (kunci opsi -> jumlah), terlepas dari opsinya:
    bus PV dengan batas Q, trafo bertanda OLTC, shunt bertanda kendali, dan pembangkit pengatur (bus slack atau PV)
    dengan bobot slack positif."""
    weight = {g.id: g.slack_w for g in net.gens}
    out = dict.fromkeys((k for k, _, _ in CONTROLS), 0)
    for isl in plan.islands:
        if isl.status != "ready":
            continue
        case = isl.case
        out["enforce_q_limits"] += int(np.sum((case.kind == PV) & (np.isfinite(case.qmin) | np.isfinite(case.qmax))))
        out["tap_control"] += sum(1 for kind, e in isl.branches if kind == "trafo" and e.oltc)
        out["shunt_control"] += sum(1 for c in isl.caps if c.ctrl)
        out["distributed_slack"] += sum(1 for s in isl.gens if s.regulating and _positive(weight.get(s.id)))
    return out


def _pf16(plan: Plan, net: Network) -> Optional[Issue]:
    """PF16 tunggal bila mesin native dipakai sementara kontrol otomatis yang tidak dijalankannya (kini hanya slack
    terdistribusi) diminta dan datanya ada pada model. Rinciannya menyebut setiap kontrol itu dan akibatnya, ditambah
    saran memilih atau memasang pandapower."""
    data = control_data(plan, net)
    hit = [
        (name, effect) for key, name, effect in CONTROLS
        if key not in NATIVE_CONTROLS and getattr(plan.options, key) and data[key]
    ]
    if not hit:
        return None
    names = [n for n, _ in hit]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " dan " + names[-1]
    effects = "; ".join(e for _, e in hit)
    if PandapowerEngine().available():
        advice = "Pilih mesin pandapower untuk menjalankannya."
    else:
        advice = "Pasang pandapower dengan perintah pip install pandapower, lalu hitung ulang."
    det = f"Mesin native tidak menjalankan {listed}, sehingga {effects}. {advice}"
    return Issue("caution", "PF16", "Kontrol otomatis tidak dijalankan", det, "bus", "")


def _control_assumption(plan: Plan, net: Network, eng, raw: dict) -> str:
    """Satu baris asumsi hasil yang mencatat status setiap kontrol otomatis. Jumlah yang dijalankan dihitung dari
    hasil mesin (`raw`): OLTC dan shunt yang dilewati hitungan ulang tanpa pengendali (`ControlState.skipped`) tidak
    terhitung dijalankan dan masuk ke jumlah yang dilewati (PF21)."""
    runs = ENGINE_CONTROLS.get(eng.id, ())
    data = control_data(plan, net)
    skipped = {"trafo": 0, "cap": 0}
    for sol in raw.values():
        for kind, _, _ in (sol.state.skipped if sol.state is not None else ()):
            if kind in skipped:
                skipped[kind] += 1
    ran = {
        "tap_control": sum(len(i.controls.taps) for i in plan.islands if i.status == "ready") - skipped["trafo"],
        "shunt_control": sum(len(i.controls.shunts) for i in plan.islands if i.status == "ready") - skipped["cap"],
        "distributed_slack": sum(
            sum(1 for w in i.controls.slack_w.values() if w > 0) for i in plan.islands if i.status == "ready"
        ),
    }
    unit = {"tap_control": "trafo", "shunt_control": "shunt", "distributed_slack": "pembangkit berbobot"}
    parts = []
    for key, name, _ in CONTROLS:
        if not getattr(plan.options, key):
            state = "mati"
        elif not data[key]:
            state = "aktif, tanpa data pada model"
        elif key not in runs:
            state = f"tidak dijalankan mesin {eng.id}"
        elif key == "enforce_q_limits":
            unsettled = sum(1 for sol in raw.values() if sol.q_unsettled)
            state = f"tidak tuntas diberlakukan pada {unsettled} pulau (lihat PF24)" if unsettled else "diberlakukan"
        else:
            state = f"dijalankan pada {ran[key]} {unit[key]}"
            if ran[key] < data[key]:
                state += f" ({data[key] - ran[key]} dilewati, lihat PF21)"
        parts.append(f"{name} {state}")
    return "Kontrol otomatis: " + "; ".join(parts) + "."


def _solve_island(eng, isl: IslandPlan, cnet: Network, plan: Plan, per_island: bool) -> RawSolution:
    """Satu pulau dengan mesin `eng`. Galat mesin selain `EngineError` dilaporkan pada hasil, tidak dilempar."""
    opt = plan.options
    try:
        if per_island:
            return eng.solve_island(isl, cnet, plan, opt.tolerance, opt.max_iter)
        return eng.solve(isl.case, opt.tolerance, opt.max_iter)
    except EngineError:
        raise
    except Exception as exc:  # mesin eksternal gagal: laporkan, jangan jatuhkan aplikasi
        # pesan mentah hanya di log solver; temuan memakai pesan Indonesia tetap
        return RawSolution(
            False, np.full(isl.case.n, np.nan + 0j), 0, float("nan"),
            [f"Mesin {eng.id} gagal menghitung pulau ini.", f"Pesan asli: {type(exc).__name__}: {exc}"],
            None, f"mesin {eng.id} gagal menghitung pulau ini (rincian di log solver)",
        )


def _solve_qv_island(eng, isl: IslandPlan, cnet: Network, plan: Plan, items: list, per_island: bool) -> tuple:
    """Pulau dengan pembangkit Q(V). Kembalian: (pulau dengan Q akhir, solusi).

    Satu hitungan native dengan Q(V) di dalam Newton (`native_qv_case`, kontrol otomatis native di dalamnya). Mesin
    native: bila konvergen, Q = kurva pada tegangan hasil dan selesai. Mesin lain: q hasil native (bila konvergen)
    menjadi awal putaran. Selain itu putaran `gen_q.solve_qv` di sekitar `_solve_island`, mulai dari Q kurva pada 1 pu
    (`GenSlot.q` dari konverter). Putaran yang habis sementara hitungan konvergen menambah PF26 pada rencana; hasil
    putaran konvergen terakhir tetap dipakai, juga bila hitungan sesudahnya tidak konvergen."""
    base = np.array([s.q for s in isl.gens])
    last = {"n": 0, "failed": False}
    names = ", ".join(isl.gens[k].id for k, _, _ in items)

    def full(qv: np.ndarray) -> np.ndarray:
        q = base.copy()
        for (k, _, _), x in zip(items, qv):
            q[k] = x
        return q

    q0 = np.array([isl.gens[k].q for k, _, _ in items])
    native = eng if eng.id == "native" else NativeEngine()
    nat = _solve_island(native, dataclasses.replace(isl, case=native_qv_case(isl.case, isl, items)), cnet, plan,
                        per_island if native is eng else True)
    if nat.converged:
        q0 = item_q(items, np.abs(nat.v))
        if native is eng:
            nat.log.append(f"Q(V) ({names}): diselesaikan di dalam Newton native dalam satu hitungan.")
            return with_q(isl, full(q0)), nat
    pre = [] if native is not eng else [
        f"Q(V) ({names}): hitungan dengan Q(V) di dalam Newton tidak konvergen; dipakai putaran luar."
    ]

    def solve(qv: np.ndarray) -> RawSolution:
        last["n"] += 1
        sol = _solve_island(eng, with_q(isl, full(qv)), cnet, plan, per_island)
        last["failed"] = not sol.converged
        return sol

    sol, qv, done = solve_qv(solve, items, q0)
    out = with_q(isl, full(qv))  # pulau dengan q solusi yang dikembalikan
    n = last["n"]
    sol.log[:0] = pre
    if done:
        start = "mulai dari Q hasil Newton native, " if nat.converged else ""
        sol.log.append(
            f"Q(V) ({names}): {start}keadaan tetap dalam {n} putaran (toleransi {fm(QV_TOL_MVAR, 2)} Mvar)."
        )
    elif sol.converged:
        dq = np.abs(item_q(items, np.abs(sol.v)) - qv)
        worst = items[int(np.argmax(dq))][0]
        why = (
            f"hitungan ke-{n} tidak konvergen, hasil hitungan konvergen sebelumnya dipakai" if last["failed"]
            else f"{n} putaran tanpa keadaan tetap"
        )
        sol.log.append(f"Q(V) ({names}): {why}; selisih Q kurva terbesar {fm(float(dq.max()), 3)} Mvar.")
        stop = f"Hitungan ke-{n} tidak konvergen" if last["failed"] else f"Sesudah {n} putaran"
        plan.issues.append(Issue(
            "caution", "PF26", f"Q(V) tidak mencapai keadaan tetap di pulau {code(out.slack)}",
            f"{stop}, Q pembangkit {names} masih berbeda dari kurva Q(V) pada tegangan hasil sampai "
            f"{fm(float(dq.max()), 2)} Mvar (toleransi {fm(QV_TOL_MVAR, 2)} Mvar). Hasil putaran konvergen terakhir "
            "dilaporkan. "
            "Kurva yang terlalu curam pada jaringan lemah membuat Q berayun; perlebar V1 sampai V2 atau kecilkan Qmaks.",
            "gen", out.gens[worst].id,
        ))
    else:
        sol.log.append(f"Q(V) ({names}): hitungan ke-{n} tidak konvergen; putaran dihentikan.")
    return out, sol


def run_power_flow(
    net: Network,
    year: int,
    options: Optional[PowerFlowOptions] = None,
    engine=None,
    now: Optional[datetime] = None,
) -> PowerFlowResult:
    """Hitung aliran daya seluruh pulau jaringan pada varian `year` dan kembalikan hasil terstruktur.

    engine: id mesin atau objek mesin; None = `default_engine(options)`.
    Model tidak diubah. Hasil memuat temuan (kode PFxx) dan metadata keterlacakan.
    Kegagalan numerik tidak melempar galat: dilaporkan sebagai temuan PF07 pada hasil.
    """
    opt = options or PowerFlowOptions()
    eng = get_engine(engine if engine is not None else default_engine(opt))
    plan = build_plan(net, year, opt, run_controls=_run_controls(eng.id))
    raw: dict = {}
    if not plan.blocked:
        per_island = hasattr(eng, "solve_island")
        cnet = plan.topo.net if plan.topo is not None else net  # model hitung: elemen pulau merujuk bus di sini
        for j, isl in enumerate(plan.islands):
            if isl.status != "ready":
                continue
            items = qv_slots(isl)
            if items:  # putaran Q(V) membungkus hitungan pulau (kontrol otomatis di dalam setiap hitungan)
                isl, sol = _solve_qv_island(eng, isl, cnet, plan, items, per_island)
                plan.islands[j] = isl  # pascaproses memakai Q akhir
            else:
                sol = _solve_island(eng, isl, cnet, plan, per_island)
            if opt.crosscheck and eng.id != "native" and sol.converged and sol.crosscheck is None:
                # atas kasus terkendali akhir (tap hasil kontrol) bila ada; tidak pernah melempar
                sol.crosscheck = pp_pf.crosscheck(sol.case or isl.case, sol, opt.tolerance, opt.max_iter)
                if sol.crosscheck.get("error"):
                    sol.log.append(f"Cek silang dengan mesin native gagal dijalankan: {sol.crosscheck['error']}")
            raw[isl.index] = sol
        if eng.id == "native":
            pf16 = _pf16(plan, net)
            if pf16 is not None:
                plan.issues.append(pf16)
        plan.assumptions.append(_control_assumption(plan, net, eng, raw))
    return assemble(plan, net, raw, eng, now)

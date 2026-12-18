"""Aliran daya seimbang dengan pandapower per elemen, beserta cek silang terhadap mesin native.

Setiap pulau siap hitung (`IslandPlan`) dibangun ulang sebagai jaringan pandapower per elemen: bus, saluran,
trafo dengan data lengkap (rating belitan, tap, magnetisasi, geser fasa), beban, kapasitor, satu jaringan luar
di bus slack, satu generator per bus PV (dengan batas Q), dan pembangkit bus PQ sebagai sgen. Data per elemen
diambil dari rencana hitung yang sama dengan mesin native, sehingga kedua mesin memodelkan hal yang sama:
cek silang membandingkan tegangan pandapower dengan penyelesaian native atas kasus `PFCase` yang tipe busnya
sudah disesuaikan dengan batas Q (`final_case`).

Kontrol otomatis: OLTC dijalankan dengan `DiscreteTapControl` dan shunt bertingkat terkendali dengan
`DiscreteShuntController` (`runpp(run_control=True)`). Posisi tap dan tingkat shunt akhir dibaca ke `ControlState`,
dan cek silang serta pascaproses memakai kasus terkendali (`convert.controlled_case`). Slack terdistribusi
(`runpp(distributed_slack=True)`, bila opsinya aktif dan ada bobot slack positif) membagi selisih daya ke pembangkit
berbobot; P akhir pembangkit dibaca ke `ControlState.gen_p` dan masuk kasus terkendali sebagai P bus PV.

pandapower diimpor di dalam fungsi: modul ini dapat diimpor tanpa pandapower terpasang.
"""
from __future__ import annotations

import dataclasses
import math

import numpy as np

from ..core.model import Network, cap_steps, load_zip, num, pos
from ..fmt import code, fm
from . import pp_net
from .convert import (
    IslandPlan, Plan, _num0, _tap_shift, _trafo_sides, controlled_case, slack_shares, trafo_vkr, with_gen_p,
)
from .native import _mismatch, _sbus_spec, fmt_e, solve_newton
from .schema import PQ, PV, REF, ControlState, PFCase, RawSolution
from .typical import Typicals

# Batas lolos cek silang (constraints: |dV| <= 1e-6 pu, sudut <= 1e-4 derajat).
CC_DV_PU = 1e-6
CC_DVA_DEG = 1e-4
# Selisih Q pembangkit terhadap batasnya (Mvar) yang dianggap berada pada batas.
Q_AT_LIMIT_MVAR = 1e-6
# Pengganti batas Q tak berhingga untuk pandapower.
Q_NONE = 1e9


def _tap_args(t, control: bool = False) -> dict:
    """Argumen tap pandapower (pengubah rasio). Kosong bila langkah atau geser posisinya nol, kecuali trafo yang
    dikendalikan OLTC (`control`): selalu lengkap, termasuk tap_min dan tap_max untuk pengendali tap."""
    side, s = _tap_shift(t)
    if s == 0.0 and not control:
        return {}
    neutral = _num0(t.tap_neutral)
    tap_pos = _num0(t.tap_pos) if t.tap_pos is not None else neutral
    out = dict(
        tap_side=side,
        tap_neutral=neutral,
        tap_pos=tap_pos,
        tap_step_percent=_num0(t.tap_step),
        tap_changer_type="Ratio",
    )
    if control:
        out.update(tap_min=float(t.tap_min), tap_max=float(t.tap_max))
    return out


def trafo_args(t, bm: dict, typ: Typicals) -> dict:
    """Argumen trafo dua belitan pandapower dengan data lengkap aliran daya (rating belitan, tap, magnetisasi,
    geser fasa), sama dengan cabang `PFCase` dari konverter. Vkr kosong diisi nilai tipikal (pemakaiannya dicatat
    konverter). Dipakai aliran daya seimbang dan tak seimbang supaya kedua mesin memodelkan trafo yang sama."""
    hv, lv, kv_hv, kv_lv = _trafo_sides(t, bm)
    return dict(
        hv=hv.id,
        lv=lv.id,
        sn_mva=float(t.mva),
        vn_hv_kv=float(kv_hv),
        vn_lv_kv=float(kv_lv),
        vkr_percent=trafo_vkr(t, typ)[0],
        vk_percent=float(t.vk),
        pfe_kw=max(0.0, _num0(t.pfe)),
        i0_percent=max(0.0, _num0(t.i0)),
        shift_degree=_num0(t.shift),
        tap=_tap_args(t),
    )


def _tap_ctrls(isl: IslandPlan, plan: Plan) -> list:
    """OLTC yang dijalankan pada pulau ini: [TapCtrl] bila opsi kontrol tap aktif."""
    return list(isl.controls.taps) if plan.options.tap_control else []


def _shunt_ctrls(isl: IslandPlan, plan: Plan) -> list:
    """Shunt terkendali yang dijalankan pada pulau ini: [ShuntCtrl] bila opsi kontrol shunt aktif."""
    return list(isl.controls.shunts) if plan.options.shunt_control else []


def _slack_w(isl: IslandPlan, plan: Plan) -> dict:
    """Bobot slack terdistribusi yang dijalankan pada pulau ini: {id pembangkit: bobot > 0} bila opsinya aktif dan
    ada bobot positif, selain itu kosong (slack tunggal)."""
    if not plan.options.distributed_slack:
        return {}
    return {g: w for g, w in isl.controls.slack_w.items() if w > 0}


def _build(isl: IslandPlan, net: Network, plan: Plan) -> tuple:
    """(PPNet, {indeks gen pandapower: indeks bus kasus}, {indeks trafo pandapower: indeks cabang k},
    {id shunt: indeks shunt pandapower}).

    Elemen dibuat dengan pembuat vektor pandapower (satu panggilan per jenis elemen): pada jaringan ribuan bus,
    pembuatan per elemen jauh lebih lambat daripada perhitungannya sendiri."""
    import pandapower as pp

    case = isl.case
    pn = pp_net.empty(plan.options.base_mva, plan.f_hz)
    ppn = pp_net.PPNet(pn)
    bm = net.bus_map()
    typ = plan.typicals if plan.typicals is not None else Typicals()
    ids = list(case.bus_ids)
    bidx = pp.create_buses(pn, len(ids), vn_kv=[float(bm[b].kv) for b in ids], name=ids)
    for b, i in zip(ids, bidx):
        i = int(i)
        ppn.bus_of[i] = b
        ppn.idx_of[b] = i
    at = ppn.idx_of

    lines = [e for kind, e in isl.branches if kind == "line"]
    if lines:
        li = pp.create_lines_from_parameters(
            pn,
            [at[l.a] for l in lines],
            [at[l.b] for l in lines],
            length_km=[float(l.len) for l in lines],
            r_ohm_per_km=[float(l.r) for l in lines],
            x_ohm_per_km=[float(l.x) for l in lines],
            c_nf_per_km=[float(l.c or 0.0) for l in lines],
            max_i_ka=[float(l.rate) / (math.sqrt(3) * float(l.kv)) if pos(l.rate) else 99.0 for l in lines],
            parallel=[int(l.ckt or 1) for l in lines],
            endtemp_degree=typ.line_endtemp_c,
            name=[l.id for l in lines],
        )
        ppn.line_of.update({int(i): l.id for i, l in zip(li, lines)})

    # trafo dikelompokkan menurut ada/tidaknya tap: kolom tap trafo tanpa tap tetap kosong seperti pembuatan per elemen
    controlled = {c.k for c in _tap_ctrls(isl, plan)}
    groups: dict = {}
    trafo_k: dict = {}
    for k, (kind, t) in enumerate(isl.branches):
        if kind != "trafo":
            continue
        a = trafo_args(t, bm, typ)
        if k in controlled:
            a["tap"] = _tap_args(t, control=True)
        groups.setdefault(tuple(sorted(a["tap"])), []).append((k, t, a))
    for keys, rows in groups.items():
        tap = {key: [a["tap"][key] for _, _, a in rows] for key in keys}
        ti = pp.create_transformers_from_parameters(
            pn,
            [at[a["hv"]] for _, _, a in rows],
            [at[a["lv"]] for _, _, a in rows],
            sn_mva=[a["sn_mva"] for _, _, a in rows],
            vn_hv_kv=[a["vn_hv_kv"] for _, _, a in rows],
            vn_lv_kv=[a["vn_lv_kv"] for _, _, a in rows],
            vkr_percent=[a["vkr_percent"] for _, _, a in rows],
            vk_percent=[a["vk_percent"] for _, _, a in rows],
            pfe_kw=[a["pfe_kw"] for _, _, a in rows],
            i0_percent=[a["i0_percent"] for _, _, a in rows],
            shift_degree=[a["shift_degree"] for _, _, a in rows],
            name=[t.id for _, t, _ in rows],
            **tap,
        )
        ppn.trafo_of.update({int(i): t.id for i, (_, t, _) in zip(ti, rows)})
        trafo_k.update({int(i): k for i, (k, _, _) in zip(ti, rows)})

    if isl.loads:
        pp.create_loads(
            pn,
            [at[d.bus] for d, _, _ in isl.loads],
            p_mw=[float(p) for _, p, _ in isl.loads],
            q_mvar=[float(q) for _, _, q in isl.loads],
            const_z_p_percent=[100.0 * load_zip(d)[0] for d, _, _ in isl.loads],
            const_i_p_percent=[100.0 * load_zip(d)[1] for d, _, _ in isl.loads],
            const_z_q_percent=[100.0 * load_zip(d)[0] for d, _, _ in isl.loads],
            const_i_q_percent=[100.0 * load_zip(d)[1] for d, _, _ in isl.loads],
            name=[d.id for d, _, _ in isl.loads],
        )
    caps = isl.caps
    shunt_at: dict = {}
    if caps:
        # Q pandapower per tingkat (negatif = kapasitor) x tingkat aktif tercatat; data lama: satu tingkat aktif
        si = pp.create_shunts(
            pn,
            [at[c.bus] for c in caps],
            q_mvar=[-num(c.mvar) for c in caps],
            p_mw=0.0,
            step=[cap_steps(c)[1] for c in caps],
            max_step=[cap_steps(c)[0] for c in caps],
            name=[c.id for c in caps],
        )
        shunt_at = {c.id: int(i) for c, i in zip(caps, si)}
    # slack terdistribusi: bobot bus = jumlah bobot pembangkit pengaturnya (bus slack: jaringan luar). Tanpa bobot,
    # argumen slack_weight tidak diberikan supaya jaringan sama dengan sebelum tahap 3.
    weights = _slack_w(isl, plan)
    w_bus: dict = {}
    for s in isl.gens:
        if s.id in weights:
            w_bus[s.bus] = w_bus.get(s.bus, 0.0) + weights[s.id]
    pv: list = []
    for i, b in enumerate(ids):
        k = int(case.kind[i])
        if k == REF:
            extra = {"slack_weight": w_bus.get(b, 0.0)} if weights else {}
            pp.create_ext_grid(pn, at[b], vm_pu=float(case.vm_set[i]), va_degree=0.0, name=b, **extra)
        elif k == PV:
            pv.append(i)
    gen_at: dict = {}
    if pv:
        extra = {"slack_weight": [w_bus.get(ids[i], 0.0) for i in pv]} if weights else {}
        gi = pp.create_gens(
            pn,
            [at[ids[i]] for i in pv],
            p_mw=[float(case.pg[i]) for i in pv],
            vm_pu=[float(case.vm_set[i]) for i in pv],
            min_q_mvar=[float(case.qmin[i]) if math.isfinite(case.qmin[i]) else -Q_NONE for i in pv],
            max_q_mvar=[float(case.qmax[i]) if math.isfinite(case.qmax[i]) else Q_NONE for i in pv],
            name=[ids[i] for i in pv],
            **extra,
        )
        gen_at = {int(g): i for g, i in zip(gi, pv)}
    kind_of = {b: int(case.kind[i]) for i, b in enumerate(ids)}
    sg = [s for s in isl.gens if kind_of[s.bus] == PQ]
    if sg:
        pp.create_sgens(pn, [at[s.bus] for s in sg], p_mw=[float(s.p) for s in sg], q_mvar=0.0, name=[s.id for s in sg])
    return ppn, gen_at, trafo_k, shunt_at


def build_island_net(isl: IslandPlan, net: Network, plan: Plan) -> pp_net.PPNet:
    """Jaringan pandapower per elemen untuk satu pulau siap hitung."""
    return _build(isl, net, plan)[0]  # tanpa pengendali: jaringan pada posisi tap dan tingkat shunt tercatat


def final_case(case: PFCase, limited: dict, q_at: dict) -> PFCase:
    """Kasus dengan tipe bus akhir: bus PV yang mencapai batas Q menjadi PQ dengan injeksi tetap
    P = pg dan Q = q_at[i] (Mvar). Kasus asli tidak diubah."""
    if not limited:
        return case
    kind, pd, qd, pg = case.kind.copy(), case.pd.copy(), case.qd.copy(), case.pg.copy()
    for i in limited:
        i = int(i)
        kind[i] = PQ
        pd[i] -= pg[i]
        pg[i] = 0.0
        qd[i] -= float(q_at[i])
    return dataclasses.replace(case, kind=kind, pd=pd, qd=qd, pg=pg)


def q_at_limit(case: PFCase, limited: dict) -> dict:
    """Q pembangkitan (Mvar) bus yang mencapai batas: batas atas atau bawah bus itu."""
    return {int(i): float(case.qmax[int(i)] if side == "max" else case.qmin[int(i)]) for i, side in limited.items()}


def crosscheck(case: PFCase, raw: RawSolution, tol: float = 1e-8, max_iter: int = 30) -> dict:
    """Bandingkan tegangan hasil mesin lain dengan penyelesaian native atas kasus bertipe bus akhir.

    Kembalian: {"dv_pu", "dva_deg", "bus" (id bus dengan selisih terparah), "ok", "engine": "native"}.
    Bila mesin native tidak konvergen, selisih tidak dapat dihitung: dv_pu dan dva_deg None, ok False,
    dan "reason" = "native tidak konvergen". Tidak pernah melempar galat: bila cek silang sendiri gagal,
    "reason" = "cek silang gagal dijalankan" dan pesan aslinya di "error".
    """
    try:
        return _compare(case, raw, tol, max_iter)
    except Exception as exc:  # kasus akhir yang tidak lazim: cek silang gagal, perhitungan utama tetap jalan
        return {
            "dv_pu": None, "dva_deg": None, "bus": case.bus_ids[0], "ok": False, "engine": "native",
            "reason": "cek silang gagal dijalankan", "error": f"{type(exc).__name__}: {exc}",
        }


def _compare(case: PFCase, raw: RawSolution, tol: float, max_iter: int) -> dict:
    # Ybus yang sudah dibangun mesin utama berlaku juga untuk kasus akhir (batas Q tidak mengubah cabang atau shunt)
    ref = solve_newton(final_case(case, raw.limited, q_at_limit(case, raw.limited)), tol, max_iter, raw.admittance)
    if not ref.converged:
        i = ref.suspect if ref.suspect is not None else 0
        return {
            "dv_pu": None, "dva_deg": None, "bus": case.bus_ids[int(i)], "ok": False, "engine": "native",
            "reason": "native tidak konvergen",
        }
    dv = np.abs(np.abs(raw.v) - np.abs(ref.v))
    dva = np.abs(np.degrees(np.angle(raw.v / ref.v)))
    worst = int(np.argmax(np.maximum(dv / CC_DV_PU, dva / CC_DVA_DEG)))
    dv_max, dva_max = float(dv.max()), float(dva.max())
    return {
        "dv_pu": dv_max,
        "dva_deg": dva_max,
        "bus": case.bus_ids[worst],
        "ok": bool(dv_max <= CC_DV_PU and dva_max <= CC_DVA_DEG),
        "engine": "native",
    }


def _version() -> str:
    import pandapower

    return str(pandapower.__version__)


def solve_island(isl: IslandPlan, net: Network, plan: Plan, tol: float = 1e-8, max_iter: int = 30) -> RawSolution:
    """Jalankan pandapower pada satu pulau. Tidak pernah melempar galat: kegagalan (menyusun jaringan, runpp, atau
    membaca hasil) dilaporkan pada hasil dengan pesan Indonesia tetap; pesan asli pandapower hanya di log solver."""
    case = isl.case
    stage = "hitung"
    ctrl_exc = None  # galat pengendali yang memicu hitungan ulang tanpa pengendali
    taps: list = []
    shunts: list = []
    try:
        with pp_net.quiet():
            ppn, gen_at, trafo_k, shunt_at = _build(isl, net, plan)
            taps, shunts = _tap_ctrls(isl, plan), _shunt_ctrls(isl, plan)
            controls = bool(taps or shunts)
            ds = bool(_slack_w(isl, plan))  # slack terdistribusi dijalankan (opsi aktif dan ada bobot positif)
            _add_controllers(ppn, taps, trafo_k, shunts, shunt_at)
            try:
                _runpp(ppn, plan, tol, max_iter, _init_kwargs(case, ppn), run_control=controls, distributed_slack=ds)
            except Exception as exc:
                if not controls or type(exc).__name__ != "ControllerNotConverged":
                    raise
                # Jaring pengaman (Keputusan 6): pengendali yang tidak mencapai keadaan tetap tidak boleh menggagalkan
                # pulau. Hitung ulang sekali tanpa pengendali, pada posisi tap dan tingkat shunt tercatat. Slack
                # terdistribusi bukan pengendali, jadi tetap dijalankan.
                ctrl_exc = exc
                ppn, gen_at, trafo_k, shunt_at = _build(isl, net, plan)
                _runpp(ppn, plan, tol, max_iter, _init_kwargs(case, ppn), distributed_slack=ds)
            stage = "baca"
            enforce = bool(plan.options.enforce_q_limits)
            gen_p = _gen_p(isl, ppn, gen_at) if ds else {}
            if not controls and not ds:
                sol = _read(case, ppn, gen_at, enforce)
            elif ctrl_exc is not None:
                sol = _uncontrolled(isl, ppn, gen_at, taps, shunts, ctrl_exc, enforce, gen_p)
            else:
                state = _control_state(ppn, taps, trafo_k, shunts, shunt_at)
                state.gen_p = gen_p
                ctrl_case = controlled_case(isl, net, plan, state)
                sol = _read(ctrl_case, ppn, gen_at, enforce)
                sol.state, sol.case = state, ctrl_case
                sol.log.extend(_control_log(state, taps, shunts))
            if plan.options.distributed_slack:
                sol.log.append(_ds_log(isl, gen_p))
            return sol
    except Exception as exc:  # tidak konvergen (juga pengendali), galat saat menyusun jaringan, atau saat membaca hasil
        try:
            suspect = solve_newton(case, tol, max_iter).suspect
        except Exception:  # bus tersangka hanya pelengkap
            suspect = None
        if stage == "hitung":
            head = (
                f"pandapower {_version()}, runpp Newton-Raphson per elemen, start datar: gagal menghitung pulau ini "
                f"(paling banyak {max_iter} iterasi)."
            )
            message = "pandapower tidak konvergen"
        else:
            head = f"pandapower {_version()}: hasil pulau ini tidak dapat dibaca."
            message = "hasil pandapower tidak dapat dibaca"
        log = [head, f"Pesan asli pandapower: {type(exc).__name__}: {exc}".strip()]
        if ctrl_exc is not None:
            log.insert(
                1,
                f"{_ctrl_subject(taps, shunts)} tidak mencapai keadaan tetap; hitungan ulang pada "
                f"{_recorded(taps, shunts)} tercatat juga gagal. Pesan asli pengendali: {type(ctrl_exc).__name__}: {ctrl_exc}",
            )
        return RawSolution(False, np.full(case.n, np.nan + 0j), 0, float("nan"), log, suspect, message)


def _ctrl_subject(taps: list, shunts: list) -> str:
    """Subjek kalimat untuk pengendali pulau yang tidak mencapai keadaan tetap. pandapower tidak menyebut pengendali
    mana yang berayun, jadi bila keduanya terpasang yang disebut keduanya."""
    if taps and shunts:
        return "Pengendali kontrol otomatis pulau ini (tap OLTC dan tingkat shunt)"
    return "Pengendali tingkat shunt" if shunts else "Pengendali tap OLTC"


def _recorded(taps: list, shunts: list) -> str:
    """Yang dipakai hitungan ulang tanpa pengendali: posisi tap, tingkat shunt, atau keduanya (tercatat)."""
    return " dan ".join(t for t, on in (("posisi tap", taps), ("tingkat shunt", shunts)) if on)


def _uncontrolled(
    isl: IslandPlan, ppn: pp_net.PPNet, gen_at: dict, taps: list, shunts: list, exc: Exception, enforce: bool,
    gen_p: dict,
) -> RawSolution:
    """Hasil hitungan ulang tanpa pengendali setelah pengendali tidak mencapai keadaan tetap: kasus pulau (tap dan
    tingkat shunt tercatat; P bus PV dari `gen_p` bila slack terdistribusi ikut dijalankan), keadaan dengan posisi
    tercatat, dan setiap OLTC dan shunt terkendali dicatat sebagai kontrol yang tidak dijalankan (PF21)."""
    state = ControlState(gen_p=dict(gen_p))
    subject = _ctrl_subject(taps, shunts)
    for c in taps:
        t = c.trafo
        tap = _num0(t.tap_pos) if t.tap_pos is not None else _num0(t.tap_neutral)
        state.taps[c.k] = tap
        moving = " (tap terus berpindah)" if not shunts else ""
        state.skipped.append((
            "trafo", t.id,
            f"{subject} tidak mencapai keadaan tetap{moving}, sehingga pulau dihitung tanpa "
            f"kontrol tap pada posisi tap tercatat {fm(tap, 0)}. Periksa pita tegangan {fm(c.vmin, 3)} sampai "
            f"{fm(c.vmax, 3)} pu dan langkah tap.",
        ))
    for c in shunts:
        k = c.cap
        step = cap_steps(k)[1]
        state.steps[k.id] = step
        moving = " (tingkat terus berpindah)" if not taps else ""
        state.skipped.append((
            "cap", k.id,
            f"{subject} tidak mencapai keadaan tetap{moving}, sehingga pulau dihitung tanpa kontrol tingkat shunt pada "
            f"tingkat tercatat {step} dari {c.steps}. Periksa pita tegangan {fm(k.ctrl_vmin, 3)} sampai "
            f"{fm(k.ctrl_vmax, 3)} pu dan Mvar per tingkat: satu tingkat dapat menggeser tegangan bus lebih dari lebar pita.",
        ))
    case = with_gen_p(isl.case, isl, gen_p)
    sol = _read(case, ppn, gen_at, enforce)
    sol.state, sol.case = state, case
    names = [c.trafo.id for c in taps] + [c.cap.id for c in shunts]
    sol.log.extend([
        f"{subject} tidak mencapai keadaan tetap; pulau dihitung ulang tanpa pengendali pada "
        f"{_recorded(taps, shunts)} tercatat ({', '.join(names)}).",
        f"Pesan asli pengendali: {type(exc).__name__}: {exc}".strip(),
    ])
    return sol


def _init_kwargs(case: PFCase, ppn: pp_net.PPNet) -> dict:
    """Argumen start runpp: start datar, kecuali ada trafo bergeser fasa. Pada kasus itu besar tegangan tetap datar dan
    sudut awal mengikuti geser fasa (`admittance.shift_angles`), sama dengan start mesin native."""
    import pandas as pd

    from .admittance import shift_angles

    va0 = shift_angles(case)
    if not np.any(va0):
        return {"init": "flat"}
    va = pd.Series(0.0, index=ppn.net.bus.index)
    for i, b in enumerate(case.bus_ids):
        va[ppn.idx_of[b]] = va0[i]
    return {"init": "auto", "init_vm_pu": "flat", "init_va_degree": va}


def _runpp(
    ppn: pp_net.PPNet, plan: Plan, tol: float, max_iter: int, init: dict, run_control: bool = False,
    distributed_slack: bool = False,
) -> None:
    import pandapower as pp

    extra = {"run_control": True} if run_control else {}  # tanpa kontrol: panggilan sama dengan sebelum tahap 3
    if distributed_slack:
        extra["distributed_slack"] = True
    pp.runpp(
        ppn.net,
        algorithm="nr",
        enforce_q_lims=bool(plan.options.enforce_q_limits),
        trafo_model="pi",
        calculate_voltage_angles=True,
        numba=False,
        tolerance_mva=tol,  # pandapower membandingkan galat dalam per-unit dengan nilai ini
        max_iteration=max_iter,
        **init,
        **extra,
    )


def _add_controllers(ppn: pp_net.PPNet, taps: list, trafo_k: dict, shunts: list, shunt_at: dict) -> None:
    """Pasang `DiscreteTapControl` untuk setiap OLTC (tegangan bus sisi `side` trafo dijaga di dalam pita) dan
    `DiscreteShuntController` untuk setiap shunt terkendali (tegangan bus shunt dijaga di vset +- tol)."""
    if taps:
        from pandapower.control import DiscreteTapControl

        ti_of = {k: ti for ti, k in trafo_k.items()}
        for c in taps:
            DiscreteTapControl(ppn.net, ti_of[c.k], c.vmin, c.vmax, side=c.side)
    if shunts:
        from pandapower.control import DiscreteShuntController

        for c in shunts:
            DiscreteShuntController(ppn.net, shunt_at[c.cap.id], vm_set_pu=c.vset, tol=c.tol)


def _control_state(ppn: pp_net.PPNet, taps: list, trafo_k: dict, shunts: list, shunt_at: dict) -> ControlState:
    """Posisi tap dan tingkat shunt akhir dari jaringan pandapower yang sudah dihitung, serta OLTC dan shunt yang
    mentok di batasnya sementara tegangan bus kendalinya masih di luar pita."""
    pn = ppn.net
    ti_of = {k: ti for ti, k in trafo_k.items()}
    state = ControlState()
    for c in taps:
        ti = ti_of[c.k]
        pos = float(pn.trafo.at[ti, "tap_pos"])
        state.taps[c.k] = pos
        bus = int(pn.trafo.at[ti, f"{c.side}_bus"])
        vm = float(pn.res_bus.at[bus, "vm_pu"])
        at_edge = pos in (float(c.trafo.tap_min), float(c.trafo.tap_max))
        if at_edge and not (c.vmin <= vm <= c.vmax):
            edge = "maks" if pos == float(c.trafo.tap_max) else "min"
            low = vm < c.vmin
            text = (
                f"Posisi tap {fm(pos, 0)} pada batas {edge}; tegangan bus kendali {code(ppn.bus_of[bus])} "
                f"{fm(vm, 3)} pu masih {'di bawah' if low else 'di atas'} pita {fm(c.vmin, 3)} sampai {fm(c.vmax, 3)} pu."
            )
            state.at_limit.append(("trafo", c.trafo.id, text))
    for c in shunts:
        k = c.cap
        si = shunt_at[k.id]
        step = int(pn.shunt.at[si, "step"])
        state.steps[k.id] = step
        bus = int(pn.shunt.at[si, "bus"])
        vm = float(pn.res_bus.at[bus, "vm_pu"])
        vmin, vmax = float(k.ctrl_vmin), float(k.ctrl_vmax)
        if step in (0, c.steps) and not (vmin <= vm <= vmax):
            low = vm < vmin
            text = (
                f"Tingkat aktif {step} dari {c.steps} pada batas {'maks' if step == c.steps else 'min'}; tegangan bus "
                f"{code(ppn.bus_of[bus])} {fm(vm, 3)} pu masih {'di bawah' if low else 'di atas'} pita "
                f"{fm(vmin, 3)} sampai {fm(vmax, 3)} pu."
            )
            state.at_limit.append(("cap", k.id, text))
    return state


def _control_log(state: ControlState, taps: list, shunts: list) -> list:
    out = []
    if taps:
        pos = ", ".join(f"{c.trafo.id} {fm(state.taps[c.k], 0)}" for c in taps)
        out.append(f"Kontrol tap OLTC (pandapower DiscreteTapControl): {len(taps)} trafo; posisi tap akhir {pos}.")
    if shunts:
        steps = ", ".join(f"{c.cap.id} {state.steps[c.cap.id]} dari {c.steps}" for c in shunts)
        out.append(
            f"Kontrol tingkat shunt (pandapower DiscreteShuntController): {len(shunts)} shunt; tingkat aktif akhir {steps}."
        )
    hit = [i for kind, i, _ in state.at_limit if kind == "trafo"]
    if hit:
        out.append(f"Tap mentok di batas: {', '.join(hit)}.")
    hit = [i for kind, i, _ in state.at_limit if kind == "cap"]
    if hit:
        out.append(f"Tingkat shunt mentok di batas: {', '.join(hit)}.")
    return out


def _gen_p(isl: IslandPlan, ppn: pp_net.PPNet, gen_at: dict) -> dict:
    """P akhir pembangkit (MW) setelah slack terdistribusi: {id pembangkit: P}.

    Bus PV: pandapower punya satu gen per bus dengan bobot = jumlah bobot pembangkitnya, jadi tambahan P bus
    (`res_gen.p_mw` dikurangi P terjadwal bus) dibagi menurut bobot tiap pembangkit; pembangkit tanpa bobot tetap pada
    P terjadwal. Bus slack: P jaringan luar (`res_ext_grid.p_mw`) dibagi seperti biasa (`convert.slack_shares`).
    Pembangkit di bus PQ tidak ikut dan tidak dicatat."""
    pn = ppn.net
    case = isl.case
    weights = isl.controls.slack_w
    p_bus = {case.bus_ids[i]: float(pn.res_gen.at[g, "p_mw"]) for g, i in gen_at.items()}
    out: dict = {}
    for b, p in p_bus.items():
        slots = [s for s in isl.gens if s.bus == b and not s.at_slack]
        wsum = sum(weights.get(s.id, 0.0) for s in slots)
        extra = p - sum(s.p for s in slots)
        for s in slots:
            out[s.id] = s.p + (extra * weights.get(s.id, 0.0) / wsum if wsum > 0 else 0.0)
    p_ext = float(pn.res_ext_grid.p_mw.sum())
    for g, share in slack_shares(isl).items():
        out[g] = p_ext * share
    return out


def _ds_log(isl: IslandPlan, gen_p: dict) -> str:
    """Baris log slack terdistribusi: pembangkit berbobot dan P akhirnya, atau keterangan slack tunggal."""
    if not gen_p:
        return (
            "Slack terdistribusi diminta, tetapi tidak ada pembangkit pengatur dengan bobot slack lebih dari 0; "
            "pulau dihitung dengan slack tunggal."
        )
    weights = isl.controls.slack_w
    parts = ", ".join(f"{g} bobot {fm(w, 2)} P {fm(gen_p[g], 2)} MW" for g, w in weights.items() if g in gen_p)
    return f"Slack terdistribusi (pandapower distributed_slack): {len(weights)} pembangkit berbobot; {parts}."


def _read(case: PFCase, ppn: pp_net.PPNet, gen_at: dict, enforce: bool) -> RawSolution:
    """Tegangan, bus pada batas Q, dan galat terhadap persamaan NUSAGRID dari jaringan pandapower yang sudah dihitung."""
    from .admittance import build_admittance

    pn = ppn.net
    res = pn.res_bus.loc[[ppn.idx_of[b] for b in case.bus_ids]]
    V = res["vm_pu"].to_numpy(dtype=float) * np.exp(1j * np.radians(res["va_degree"].to_numpy(dtype=float)))
    limited: dict = {}
    if enforce:
        for g, i in gen_at.items():
            q = float(pn.res_gen.at[g, "q_mvar"])
            if math.isfinite(case.qmax[i]) and abs(q - case.qmax[i]) <= Q_AT_LIMIT_MVAR:
                limited[i] = "max"
            elif math.isfinite(case.qmin[i]) and abs(q - case.qmin[i]) <= Q_AT_LIMIT_MVAR:
                limited[i] = "min"
    fc = final_case(case, limited, q_at_limit(case, limited))
    adm = build_admittance(case)  # sama dengan kasus akhir: batas Q tidak mengubah cabang atau shunt
    Ybus = adm[0]
    pv, pq = np.flatnonzero(fc.kind == PV), np.flatnonzero(fc.kind == PQ)
    resid = float(np.linalg.norm(_mismatch(Ybus, V, _sbus_spec(fc, np.abs(V)), np.r_[pv, pq], pq), np.inf)) if len(pv) + len(pq) else 0.0
    ppc_out = getattr(pn, "_ppc", None)
    iters = int(ppc_out.get("iterations", 0) or 0) if isinstance(ppc_out, dict) else 0
    log = [
        f"pandapower {_version()}, runpp Newton-Raphson per elemen (model trafo pi), start datar: konvergen dalam "
        f"{iters} iterasi; galat terhadap persamaan NUSAGRID {fmt_e(resid)} pu."
    ]
    if enforce and limited:
        ids = ", ".join(case.bus_ids[i] for i in sorted(limited))
        log.append(f"Batas daya reaktif diberlakukan: {len(limited)} bus PV dihitung sebagai PQ ({ids}).")
    elif not enforce:
        log.append("Batas daya reaktif tidak diberlakukan (opsi studi).")
    return RawSolution(True, V, iters, resid, log, limited=limited, admittance=adm)

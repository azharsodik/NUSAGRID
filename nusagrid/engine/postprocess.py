"""Pascaproses: tegangan kompleks dari solver menjadi hasil terstruktur, temuan, dan metadata.

Semua besaran turunan (aliran cabang, pembangkitan slack, rugi, pembebanan) dihitung di sini dari
tegangan bus, sehingga solver mana pun (native atau eksternal) menghasilkan hasil yang bentuknya sama.
Metadata mengikuti prinsip Reproducible Engineering pada Blueprint: mesin dan versinya, hash model,
opsi, asumsi, solver, toleransi, waktu, dan status validasi.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Optional

import numpy as np

from ..core.constants import SEVERITY_RANK
from ..core.model import Network, cap_steps, load_zip, num
from ..core.profiles import canonical
from ..core.topology import Reduced, Winding
from ..core.validate import Issue
from ..fmt import code, fm, kv_text
from . import native
from .admittance import branch_flows, build_admittance, bus_injection
from .convert import IslandPlan, Plan, model_buses, slack_shares
from .pp_pf import CC_DV_PU, CC_DVA_DEG
from .schema import (
    KIND_TEXT,
    PV,
    REF,
    BranchResult,
    BusResult,
    GenResult,
    IslandResult,
    Limits,
    PowerFlowResult,
    RawSolution,
    ShuntResult,
    load_at,
)

# Ambang selisih daya (MW) untuk menilai slack: defisit (PF08) dan penyerapan (PF13).
SLACK_TOLERANCE_MW = 0.5
# Toleransi P pembangkit di atas kapasitas (MW) setelah slack terdistribusi (PF22).
GEN_P_TOLERANCE_MW = 1e-6

# Status validasi mesin yang dicatat pada metadata. Hanya mencantumkan hal yang benar-benar diuji
# oleh tests/test_engine_solver.py dan tests/test_engine_run.py; ubah bersama pengujian.
ENGINE_VALIDATION = (
    "Diuji terhadap rumus analitik dua bus, penyelesaian independen (scipy fsolve), kasus IEEE 9, 14 dan 30 bus, "
    "serta perbandingan silang dengan pandapower."
)


# Atribut tata letak. Mesin tidak membacanya, jadi menggeser bus atau titik jangkar saluran tidak boleh membuat
# hasil menjadi usang. Nama dan id tetap dihitung karena muncul pada teks hasil.
LAYOUT_KEYS = {"buses": ("x", "y", "w", "site", "lat", "lon"), "lines": ("ax", "bx", "route"), "trafos": ("ax", "bx")}


def electrical_dict(net: Network, profiles: bool = True) -> dict:
    """Isi model tanpa tata letak: yang menentukan hasil hitung. `profiles=False`: tanpa kunci "profiles"."""
    d = net.to_dict(profiles)
    d.pop("ignored", None)  # pengecualian temuan tidak memengaruhi hasil hitung
    for coll, keys in LAYOUT_KEYS.items():
        for row in d.get(coll, []):
            for key in keys:
                row.pop(key, None)
    return d


def model_hash(net: Network) -> str:
    """Sidik jari isi model tanpa tata letak (12 karakter pertama SHA-256 dari JSON kanonik), untuk melacak versi data."""
    def dumps(x) -> bytes:
        return json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    # sama dengan SHA-256 dari dumps(electrical_dict(net)); JSON profil diambil dari simpanan di objek profil
    d = electrical_dict(net, profiles=False)
    profs = net.profiles or {}
    h = hashlib.sha256(b"{")
    for i, key in enumerate(sorted([*d, "profiles"] if profs else d)):
        h.update((b"," if i else b"") + dumps(key) + b":")
        if key == "profiles":
            h.update(b"{" + b",".join(dumps(pid) + b":" + canonical(profs[pid]) for pid in sorted(profs)) + b"}")
        else:
            h.update(dumps(d[key]))
    h.update(b"}")
    return h.hexdigest()[:12]


def status_voltage(vm: float, lim: Limits) -> str:
    if vm < lim.v_alarm_low or vm > lim.v_alarm_high:
        return "alarm"
    if vm < lim.v_caution_low or vm > lim.v_caution_high:
        return "caution"
    return "ok"


def status_loading(pct: Optional[float], lim: Limits) -> str:
    if pct is None:
        return "ok"
    if pct >= lim.load_alarm:
        return "alarm"
    if pct >= lim.load_caution:
        return "caution"
    return "ok"


# Kode status tervektor untuk deret per jam (peta panas dan overlay satu jam): urutan RANK, 0 = tanpa nilai (NaN)
STATUS_BY_CODE = (None, "ok", "caution", "alarm")
V_DIGITS, PCT_DIGITS = 6, 4  # pembulatan float32 sebelum dinilai, sama dengan statistik deret waktu


def status_codes(values, kind: str, lim: Limits) -> np.ndarray:
    """Kode status (uint8, indeks STATUS_BY_CODE) untuk larik nilai: "bus" = tegangan pu (aturan status_voltage),
    selain itu pembebanan % (aturan status_loading). Nilai dibulatkan dulu (V_DIGITS atau PCT_DIGITS) seperti
    statistik deret waktu, sehingga nilai float32 tepat di batas (0,94999999 untuk 0,95) tidak terhitung melewatinya.
    NaN memberi 0."""
    vals = np.round(np.asarray(values, dtype=np.float64), V_DIGITS if kind == "bus" else PCT_DIGITS)
    fin = np.isfinite(vals)
    v = np.where(fin, vals, 0.0)
    if kind == "bus":
        alarm = (v < lim.v_alarm_low) | (v > lim.v_alarm_high)
        caution = (v < lim.v_caution_low) | (v > lim.v_caution_high)
    else:
        alarm, caution = v >= lim.load_alarm, v >= lim.load_caution
    out = np.where(fin, 1, 0).astype(np.uint8)
    out[fin & caution] = 2
    out[fin & alarm] = 3
    return out


def _sci(x: float) -> str:
    return f"{x:.1e}".replace(".", ",")


def _issue(sev, rule, msg, det, kind, ident) -> Issue:
    return Issue(sev, rule, msg, det, kind, ident)


def _branch_mva(isl: IslandPlan, case, sf: np.ndarray, st: np.ndarray) -> np.ndarray:
    """MVA cabang untuk pembebanan: |S| terbesar kedua ujung; belitan trafo tiga belitan di terminalnya."""
    mva = np.zeros(len(isl.branches))
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    for k, (_, e) in enumerate(isl.branches):
        if isinstance(e, Winding):
            terminal = e.a if e.side == "hv" else e.b
            mva[k] = abs(sf[k] if int(case.f[k]) == idx[terminal] else st[k])
        else:  # abs skalar per cabang: np.abs larik bisa berbeda 1 ulp
            mva[k] = max(abs(sf[k]), abs(st[k]))
    return mva


def branch_loading(isl: IslandPlan, case, sf: np.ndarray, st: np.ndarray) -> np.ndarray:
    """Pembebanan (persen rating) per cabang pulau, urutan `isl.branches`; NaN bila cabang tanpa rating."""
    rating = np.array([r if r else np.nan for r in isl.ratings], dtype=float)
    return _branch_mva(isl, case, sf, st) / rating * 100.0


def _solved_island(
    plan: Plan, isl: IslandPlan, sol: RawSolution, res: PowerFlowResult, ir: IslandResult, bm: dict,
    ends3: Optional[dict] = None,
) -> None:
    """Hasil satu pulau konvergen. `bm`: bus model hitung. `ends3`: id trafo tiga belitan -> {"hv"|"mv"|"lv": id bus
    model}, untuk melaporkan belitan pada bus terminalnya; bus bintang tidak dilaporkan."""
    ends3 = ends3 or {}
    stars = plan.topo.stars if plan.topo is not None else set()
    # kasus terkendali akhir (tap hasil kontrol) bila mesin menjalankan kontrol, selain itu kasus pulau
    case, V, lim = sol.case or isl.case, sol.v, plan.options.limits
    state_taps = sol.state.taps if sol.state is not None else {}
    n = case.n
    adm = sol.admittance if sol.admittance is not None else build_admittance(case)
    sbus = bus_injection(case, V, adm)
    sf, st = branch_flows(case, V, adm)
    vm = np.abs(V)
    va = np.degrees(np.angle(V))
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    ref = int(np.flatnonzero(case.kind == REF)[0])

    # ---- muatan dan pembangkitan per bus
    p_load, q_load = np.zeros(n), np.zeros(n)
    # beban ZIP dilaporkan pada tegangan hasil; tanpa ZIP sama dengan beban pada 1 pu
    for d, p, q in isl.loads:
        z, c = load_zip(d)
        k = 1.0 - z - c + z * vm[idx[d.bus]] ** 2 + c * vm[idx[d.bus]]
        p_load[idx[d.bus]] += p * k
        q_load[idx[d.bus]] += q * k
    ld = load_at(case, vm)  # beban bersih per bus pada tegangan hasil (dipakai bus slack dan PV, tanpa injeksi tetap)
    at_bus: dict = {}
    for s in isl.gens:
        at_bus.setdefault(s.bus, []).append(s)
    p_gen, q_gen = np.zeros(n), np.zeros(n)
    for i, b in enumerate(case.bus_ids):
        k = int(case.kind[i])
        if k == REF:
            p_gen[i] = sbus[i].real + ld[i].real
            q_gen[i] = sbus[i].imag + ld[i].imag
        elif k == PV:
            p_gen[i] = case.pg[i]
            q_gen[i] = sbus[i].imag + ld[i].imag
        else:
            p_gen[i] = sum(s.p for s in at_bus.get(b, []))
            q_gen[i] = sum(s.q for s in at_bus.get(b, []))  # mode Q PLTS/PLTB; tanpa mode Q nol

    # ---- pembangkit: slack mengikuti kebutuhan (dibagi pro rata kapasitas tersedia), PV mengikuti jadwal atau P akhir
    # slack terdistribusi (`state.gen_p`)
    p_slack = float(p_gen[ref])
    slack_slots = [s for s in isl.gens if s.at_slack]
    shares = slack_shares(isl)
    shared = any(shares.values())
    gen_p = sol.state.gen_p if sol.state is not None else {}
    limited_at = {case.bus_ids[int(i)]: side for i, side in sol.limited.items() if 0 <= int(i) < n}
    for s in isl.gens:
        i = idx[s.bus]
        if s.at_slack:
            p = p_slack * shares[s.id] if shared else 0.0
        else:
            p = gen_p.get(s.id, s.p)
        k = int(case.kind[i])
        if k in (REF, PV):
            same = [g for g in at_bus[s.bus]]
            csum = sum(g.cap for g in same)
            q = float(q_gen[i]) * (s.cap / csum) if csum > 0 else 0.0
        else:
            q = s.q  # pembangkit bus PQ: Q mode Q (tanpa mode Q nol)
        side = limited_at.get(s.bus, "") if s.regulating and k == PV else ""
        if side:  # bus pada batas: Q bus = jumlah batas pembangkitnya, jadi setiap pembangkit tepat di batasnya sendiri
            q = s.qmax if side == "max" else s.qmin
        res.gens[s.id] = GenResult(
            s.id, s.bus, float(p), float(q), float(s.cap), float(s.avail), bool(s.at_slack),
            float(s.qmin), float(s.qmax), side, float(s.vset) if s.regulating else None,
        )
        # slack terdistribusi tidak membatasi P per pembangkit (pandapower): P akhir di atas kapasitas dilaporkan.
        # Hanya bila slack terdistribusi benar-benar dijalankan (gen_p terisi); slack tunggal ditangani PF08/PF13.
        # Hanya pembangkit yang ikut (bus slack atau berbobot); P terjadwal pembangkit lain sudah dilaporkan PF20.
        if gen_p and (s.at_slack or s.id in isl.controls.slack_w) and p > s.cap + GEN_P_TOLERANCE_MW:
            res.issues.append(
                _issue(
                    "caution",
                    "PF22",
                    f"{s.name}: P melebihi kapasitas setelah slack terdistribusi",
                    f"P hasil {fm(p, 1)} MW melebihi kapasitas {fm(s.cap, 1)} MW sebesar {fm(p - s.cap, 1)} MW. "
                    "Slack terdistribusi tidak membatasi P per pembangkit; periksa bobot slack atau tambah pembangkitan.",
                    "gen",
                    s.id,
                )
            )
        if side:
            hit = s.qmax if side == "max" else s.qmin
            res.issues.append(
                _issue(
                    "info",
                    "PF14",
                    f"{s.name} berada pada batas Q {'maksimum' if side == 'max' else 'minimum'}",
                    f"Q {fm(q, 1)} Mvar pada batas {'maks' if side == 'max' else 'min'} {fm(hit, 1)} Mvar di bus {code(s.bus)}; "
                    "bus dihitung sebagai bus beban sehingga tegangannya tidak lagi tertahan di setpoint.",
                    "gen",
                    s.id,
                )
            )

    if sol.q_unsettled:
        ids = [case.bus_ids[int(i)] for i in sol.q_unsettled]
        res.issues.append(
            _issue(
                "caution",
                "PF24",
                "Batas Q pembangkit tidak tuntas diberlakukan",
                f"Sesudah {native.Q_MAX_ROUNDS} putaran pengalihan, batas daya reaktif di bus "
                f"{', '.join(code(b) for b in ids)} belum tuntas: Q masih melewati batas, atau bus masih ditahan di batas "
                "padahal seharusnya kembali mengatur tegangan. Periksa batas Q dan setpoint pembangkit di sekitarnya.",
                "bus",
                ids[0],
            )
        )

    # ---- bus
    for i, b in enumerate(case.bus_ids):
        if b in stars:  # bus bintang internal trafo tiga belitan: tidak dilaporkan
            continue
        bus = bm[b]
        status = status_voltage(float(vm[i]), lim)
        res.buses[b] = BusResult(
            b, bus.nm, float(bus.kv), isl.index, KIND_TEXT[int(case.kind[i])], float(vm[i]), float(va[i]),
            float(vm[i] * bus.kv), float(p_gen[i]), float(q_gen[i]), float(p_load[i]), float(q_load[i]), status,
        )
        if status != "ok":
            low = vm[i] < 1.0
            rule = "PF10" if low else "PF11"
            limit = (lim.v_alarm_low if status == "alarm" else lim.v_caution_low) if low else (
                lim.v_alarm_high if status == "alarm" else lim.v_caution_high
            )
            res.issues.append(
                _issue(
                    status,
                    rule,
                    f"Tegangan {code(b)} {'rendah' if low else 'tinggi'}: {fm(vm[i], 3)} pu",
                    f"{bus.nm} ({kv_text(bus.kv)} kV) bertegangan {fm(vm[i] * bus.kv, 1)} kV; "
                    f"batas {'bawah' if low else 'atas'} {fm(limit, 3)} pu.",
                    "bus",
                    b,
                )
            )

    # ---- shunt: tingkat akhir (hasil kontrol bila dijalankan, selain itu tercatat), Q pada tegangan hasil
    state_steps = sol.state.steps if sol.state is not None else {}
    for c in isl.caps:
        steps, step = cap_steps(c)
        step = int(state_steps.get(c.id, step))
        q = num(c.mvar) * step * float(vm[idx[c.bus]]) ** 2
        res.shunts[c.id] = ShuntResult(c.id, c.bus, float(q), step, int(steps))

    # ---- cabang
    loss_p = loss_q = 0.0
    mva, loading = _branch_mva(isl, case, sf, st), branch_loading(isl, case, sf, st)
    for k, (kind, e) in enumerate(isl.branches):
        # ujung f trafo adalah sisi tap, belum tentu ujung a elemen: hasil selalu dilaporkan dari ujung a ke b
        sa, sb = (sf[k], st[k]) if int(case.f[k]) == idx[e.a] else (st[k], sf[k])
        winding = isinstance(e, Winding)
        if winding:  # belitan trafo tiga belitan: dari bus terminalnya ke bus bintang; pembebanan di terminal
            sa, sb = (sa, sb) if e.side == "hv" else (sb, sa)
        smax = float(mva[k])
        rating = isl.ratings[k]
        pct = float(loading[k]) if rating else None
        status = status_loading(pct, lim)
        lp, lq = float(sf[k].real + st[k].real), float(sf[k].imag + st[k].imag)
        loss_p += lp
        loss_q += lq
        tap = None
        if kind == "trafo" and k in state_taps:
            tap = float(state_taps[k])
        elif kind == "trafo":
            raw_tap = isl.trafo_meta[k][1] if k < len(isl.trafo_meta) and isl.trafo_meta[k] else None
            tap = raw_tap if raw_tap is not None else getattr(e, "tap_neutral", None)
            tap = float(tap) if tap is not None else None
        if winding:
            # kunci trafo3:<id>:<belitan>; ujung a = bus terminal model, ujung b = bus bintang internal
            terminal = ends3.get(e.trafo3, {}).get(e.side, e.a if e.side == "hv" else e.b)
            star = e.b if e.side == "hv" else e.a
            rkind, rid, a, b = "trafo3", f"{e.trafo3}:{e.side}", terminal, star
            label, target = f"Trafo 3 belitan {e.trafo3} belitan {e.side.upper()}", e.trafo3
            what = f"Aliran di terminal belitan {fm(smax, 0)} MVA dari rating belitan {fm(rating, 0)} MVA; "
        else:
            rkind, rid, a, b = kind, e.id, e.a, e.b
            label, target = ("Saluran " if kind == "line" else "Trafo ") + e.id, e.id
            what = f"Aliran terbesar {fm(smax, 0)} MVA dari rating {fm(rating, 0)} MVA; "
        res.branches[f"{rkind}:{rid}"] = BranchResult(
            rkind, rid, a, b, float(sa.real), float(sa.imag), float(sb.real), float(sb.imag),
            smax, float(rating) if rating else None, pct, lp, lq, status, tap,
        )
        if status != "ok":
            res.issues.append(
                _issue(
                    status,
                    "PF12",
                    f"{label} terbebani {fm(pct, 0)} %",
                    what + f"batas {fm(lim.load_alarm if status == 'alarm' else lim.load_caution, 0)} %.",
                    rkind,
                    target,
                )
            )

    # ---- ringkasan pulau dan pemeriksaan slack
    p_shunt = float(np.sum(case.gs * vm**2))
    ir.status = "solved"
    ir.converged = True
    ir.iterations = sol.iterations
    ir.residual_pu = float(sol.residual)
    ir.solver_log = list(sol.log)
    ir.gen_mw, ir.gen_mvar = float(p_gen.sum()), float(q_gen.sum())
    ir.load_mw, ir.load_mvar = float(p_load.sum()), float(q_load.sum())
    ir.loss_mw, ir.loss_mvar = loss_p, loss_q
    ir.balance_error_mw = ir.gen_mw - ir.load_mw - loss_p - p_shunt

    avail_slack = sum(s.avail for s in slack_slots)
    sb = case.bus_ids[ref]
    if p_slack > avail_slack + SLACK_TOLERANCE_MW:
        cap_slack = sum(s.cap for s in slack_slots)
        res.issues.append(
            _issue(
                "alarm",
                "PF08",
                f"Defisit pembangkitan pada slack {code(sb)}",
                f"Bus slack harus menyuplai {fm(p_slack, 1)} MW, melebihi kapasitas tersedia {fm(avail_slack, 1)} MW "
                f"(terpasang {fm(cap_slack, 1)} MW). Tambah pembangkit atau kurangi beban pulau.",
                "bus",
                sb,
            )
        )
    elif p_slack < -SLACK_TOLERANCE_MW:
        res.issues.append(
            _issue(
                "caution",
                "PF13",
                f"Bus slack {code(sb)} menyerap daya",
                f"Pembangkit lain menyuplai {fm(-p_slack, 1)} MW lebih banyak dari kebutuhan pulau, sehingga slack menyerapnya.",
                "bus",
                sb,
            )
        )

    if sol.state is not None:
        for kind, ident, text in sol.state.at_limit:
            label = {"trafo": "Trafo", "cap": "Shunt"}.get(kind, kind)
            res.issues.append(
                _issue("caution", "PF17", f"{label} {ident}: kontrol mentok di batas, pita tegangan tidak tercapai", text, kind, ident)
            )
        for kind, ident, text in sol.state.skipped:
            label = {"trafo": "Trafo", "cap": "Shunt"}.get(kind, kind)
            res.issues.append(_issue("caution", "PF21", f"{label} {ident}: kontrol tidak dijalankan", text, kind, ident))
    if sol.crosscheck is not None and not sol.crosscheck.get("ok", True):
        res.issues.append(_crosscheck_issue(isl, sol.crosscheck))
    for u, fields in _typical_used(isl):
        res.issues.append(
            _issue("info", "PF18", f"{u.label} memakai nilai tipikal", "Data kosong diisi nilai tipikal: " + ", ".join(fields) + ".", u.kind, u.id)
        )


Q_FIELDS = ("Q min", "Q maks")


def _typical_used(isl: IslandPlan) -> list:
    """Nilai tipikal yang benar-benar memengaruhi hasil. Batas Q hanya berlaku untuk pembangkit pengatur di bus PV;
    di bus slack atau bus beban batas itu tidak dipakai, jadi tidak dilaporkan."""
    case = isl.case
    kind_of = {b: int(case.kind[i]) for i, b in enumerate(case.bus_ids)}
    used_q = {s.id for s in isl.gens if s.regulating and kind_of.get(s.bus) == PV}
    out = []
    for u in isl.typicals.items():
        fields = [f for f in u.fields if not (u.kind == "gen" and f in Q_FIELDS and u.id not in used_q)]
        if fields:
            out.append((u, fields))
    return out


def _crosscheck_issue(isl: IslandPlan, cc: dict) -> Issue:
    bus = cc.get("bus")
    if isinstance(bus, (int, np.integer)) and not isinstance(bus, bool):
        bus = isl.case.bus_ids[int(bus)]
    if cc.get("dv_pu") is None or cc.get("dva_deg") is None:  # mesin pembanding tidak menghasilkan tegangan
        return _issue(
            "caution",
            "PF15",
            "Cek silang antarmesin tidak dapat memastikan hasil",
            (
                f"Mesin {cc.get('engine', 'kedua')} tidak konvergen pada kasus yang sama, sehingga hasil tidak dapat "
                f"dibandingkan (bus dengan galat terbesar: {code(bus)}). "
                if cc.get("reason", "native tidak konvergen") == "native tidak konvergen"
                else f"Cek silang dengan mesin {cc.get('engine', 'kedua')} gagal dijalankan; rinciannya ada di log solver. "
            )
            + "Periksa data model sebelum mempercayai hasil.",
            "bus",
            str(bus),
        )
    return _issue(
        "caution",
        "PF15",
        f"Cek silang antarmesin tidak cocok di {code(bus)}",
        f"Selisih tegangan terbesar {_sci(float(cc.get('dv_pu', 0.0)))} pu dan selisih sudut "
        f"{_sci(float(cc.get('dva_deg', 0.0)))}° di bus {code(bus)} terhadap mesin {cc.get('engine', 'kedua')}. "
        "Batas lolos 1,0e-06 pu dan 1,0e-04°. Periksa data model sebelum mempercayai hasil.",
        "bus",
        str(bus),
    )


def _unsolved_island(
    isl: IslandPlan, sol: Optional[RawSolution], res: PowerFlowResult, ir: IslandResult, topo: Optional[Reduced] = None
) -> None:
    """Pulau siap hitung yang tidak konvergen."""
    ir.status = "not_converged"
    ir.converged = False
    msg = sol.message if sol and sol.message else "tidak konvergen"
    if sol is not None:
        ir.iterations, ir.residual_pu = sol.iterations, float(sol.residual)
        ir.solver_log = list(sol.log)
    suspect = isl.bus_ids[sol.suspect] if sol is not None and sol.suspect is not None else isl.bus_ids[0]
    names = ", ".join(code(b) for b in model_buses(isl.bus_ids, topo))
    # bus bintang internal tidak pernah ditulis: sebut trafo tiga belitannya (bus wakil sudah bus model)
    t3 = _star_of(topo).get(suspect) if topo is not None else None
    where = f"titik bintang trafo 3 belitan {t3}" if t3 is not None else code(suspect)
    tail = ""
    if sol is not None and np.isfinite(sol.residual):
        tail = f" Galat maksimum terakhir {_sci(sol.residual)} pu setelah {sol.iterations} iterasi."
    res.issues.append(
        _issue(
            "alarm",
            "PF07",
            f"Perhitungan tidak konvergen: {names}",
            f"{msg[:1].upper() + msg[1:]}.{tail} Bus dengan galat terbesar: {where}. "
            "Periksa impedansi, pembebanan, dan keseimbangan pembangkitan di sekitar bus itu.",
            "bus",
            suspect,
        )
    )


def _crosscheck_severity(c: dict) -> tuple:
    """Urutan keparahan hasil cek silang satu pulau: yang gagal lebih dulu, lalu skor ternormalisasi yang sama dengan
    pp_pf._compare (|dV| / batas dan selisih sudut / batas). Pembanding tanpa selisih (gagal) paling parah."""
    if c.get("dv_pu") is None or c.get("dva_deg") is None:
        score = math.inf
    else:
        score = max(float(c["dv_pu"]) / CC_DV_PU, float(c["dva_deg"]) / CC_DVA_DEG)
    return (not c.get("ok", True), score)


def _star_of(topo: Reduced) -> dict:
    """Id bus bintang -> id trafo tiga belitan."""
    return {f"{t3}*": t3 for t3, _ in topo.windings.values()}


def _expand_topology(res: PowerFlowResult, net: Network, topo: Reduced) -> None:
    """Petakan hasil model hitung kembali ke model asli:
    - bus anggota mendapat salinan hasil wakilnya (id, nama, dan kV sendiri), urutan bus mengikuti model;
    - pembangkit dan shunt dilaporkan pada busnya sendiri;
    - temuan pada bus wakil menyebut bus yang tergabung; temuan pada bus bintang menjadi temuan trafo tiga belitan."""
    if topo.members:
        out: dict = {}
        for b in net.buses:
            rep = topo.alias.get(b.id, b.id)
            r = res.buses.get(rep)
            if r is None:
                continue
            out[b.id] = r if b.id == rep else dataclasses.replace(r, id=b.id, name=b.nm, kv=float(b.kv), vm_kv=float(r.vm_pu * b.kv))
        res.buses = out
        res.merged = {m: r for m, r in topo.alias.items() if m in out}
        own = {g.id: g.bus for g in net.gens}
        for gid, g in res.gens.items():
            if own.get(gid, g.bus) != g.bus:
                res.gens[gid] = dataclasses.replace(g, bus=own[gid])
        own = {c.id: c.bus for c in net.caps}
        for cid, c in res.shunts.items():
            if own.get(cid, c.bus) != c.bus:
                res.shunts[cid] = dataclasses.replace(c, bus=own[cid])
        own = {f"{kind}:{e.id}": (e.a, e.b) for kind, e in net.links()}  # ujung cabang pada model asli
        for key, br in res.branches.items():
            if key in own and own[key] != (br.a, br.b):
                res.branches[key] = dataclasses.replace(br, a=own[key][0], b=own[key][1])
    res.issues = topology_issue_refs(res.issues, topo)


def topology_issue_refs(issues: list, topo: Reduced) -> list:
    """Temuan model hitung dirujukkan ke model asli: temuan pada bus bintang menjadi temuan trafo tiga belitan;
    temuan pada bus wakil menyebut bus yang tergabung oleh saklar."""
    star_of = _star_of(topo)
    out = []
    for i in issues:
        if i.k == "bus" and i.id in star_of:
            i = dataclasses.replace(i, k="trafo3", id=star_of[i.id])
        elif i.k == "bus" and i.id in topo.members:
            joined = ", ".join(code(m) for m in topo.members[i.id] if m != i.id)
            i = dataclasses.replace(i, det=f"{i.det} (tergabung oleh saklar: {joined})")
        out.append(i)
    return out


def assemble(plan: Plan, net: Network, raw: dict, engine, now: Optional[datetime] = None) -> PowerFlowResult:
    """Susun hasil lengkap dari rencana hitung dan keluaran mentah solver per pulau (kunci: indeks pulau)."""
    opt = plan.options
    res = PowerFlowResult("ok", plan.year, opt.level)
    res.issues = list(plan.issues)
    topo = plan.topo
    bm = (topo.net if topo is not None else net).bus_map()  # bus model hitung (wakil dan bus bintang)
    ends3 = {t.id: {"hv": t.hv, "mv": t.mv, "lv": t.lv} for t in net.trafo3s}
    checks = []
    for isl in plan.islands:
        if isl.status == "empty":
            continue
        buses = model_buses(isl.bus_ids, topo)
        ir = IslandResult(
            isl.index, buses, isl.slack, isl.status, load_mw=float(isl.load_mw), load_mvar=float(isl.load_mvar)
        )
        res.islands.append(ir)
        if isl.status != "ready":
            res.unsolved_buses.extend(buses)
            res.unserved_mw += float(isl.load_mw)
            continue
        sol = raw.get(isl.index)
        if sol is not None and sol.converged:
            _solved_island(plan, isl, sol, res, ir, bm, ends3)
            if sol.crosscheck is not None:
                checks.append(sol.crosscheck)
        else:
            _unsolved_island(isl, sol, res, ir, topo)
            res.unsolved_buses.extend(buses)
            res.unserved_mw += float(isl.load_mw)
    if topo is not None and (topo.members or topo.stars):
        _expand_topology(res, net, topo)
    if topo is not None:
        res.excluded = dict(topo.excluded)
    if plan.blocked:
        res.status = "blocked"
    elif any(i.status != "solved" for i in res.islands):
        res.status = "partial"
    res.issues.sort(key=lambda i: -SEVERITY_RANK[i.sev])

    counts = {"alarm": 0, "caution": 0, "info": 0}
    for i in res.issues:
        counts[i.sev] += 1
    crosscheck = None
    if checks:
        worst = max(checks, key=_crosscheck_severity)
        crosscheck = {
            "ok": all(bool(c.get("ok", True)) for c in checks),
            "engine": worst.get("engine"),
            "dv_pu": max((float(c["dv_pu"]) for c in checks if c.get("dv_pu") is not None), default=None),
            "dva_deg": max((float(c["dva_deg"]) for c in checks if c.get("dva_deg") is not None), default=None),
            "bus": worst.get("bus"),
        }
        if any(c.get("reason") for c in checks):
            crosscheck["reason"] = next(c["reason"] for c in checks if c.get("reason"))
        star = _star_of(topo).get(crosscheck["bus"]) if topo is not None else None
        if star is not None:  # bus bintang tidak dilaporkan: pakai bus HV trafo tiga belitannya
            crosscheck["bus"] = ends3[star]["hv"]
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    res.meta = {
        "engine": engine.id,
        "engine_name": engine.name,
        "engine_version": engine.version,
        "solver": engine.solver,
        "tolerance_pu": opt.tolerance,
        "max_iter": opt.max_iter,
        "base_mva": opt.base_mva,
        "year": plan.year,
        "level": opt.level,
        "growth": plan.growth,
        "crosscheck": crosscheck,
        "options": {
            "enforce_q_limits": opt.enforce_q_limits,
            "crosscheck": opt.crosscheck,
            "tap_control": opt.tap_control,
            "shunt_control": opt.shunt_control,
            "distributed_slack": opt.distributed_slack,
            "f_hz": plan.f_hz,
            "vm_setpoint": opt.vm_setpoint,
            "availability": dict(opt.availability),
            "dispatch": dict(opt.dispatch) if opt.dispatch else None,
            "limits": asdict(opt.limits),
        },
        "assumptions": list(plan.assumptions),
        "model_hash": model_hash(net),
        "timestamp": stamp,
        "input_check": counts,
        "engine_validation": ENGINE_VALIDATION,
    }
    return res

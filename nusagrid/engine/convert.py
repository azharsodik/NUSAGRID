"""Pengubah (converter): model Network pada satu tahun varian menjadi kasus hitung per pulau jaringan.

Di sinilah semua asumsi pemodelan diterapkan dan dicatat, supaya solver tetap generik:
  * basis daya 100 MVA, basis tegangan per bus = tegangan nominal bus;
  * saluran: R dan X per km dikali panjang, dibagi jumlah sirkuit; pengisian saluran diabaikan;
  * trafo: X = Vk% x basis / MVA trafo, R diabaikan, rasio nominal;
  * beban daya konstan: P = P dasar x faktor pertumbuhan x level, Q dari faktor daya;
  * pembangkit: kapasitas tersedia = kapasitas x faktor ketersediaan jenis, dibagi pro rata sampai
    beban pulau terpenuhi; bus slack menyerap rugi-rugi dan selisih;
  * satu bus slack per pulau: bus bertipe Slack dengan kapasitas tersedia terbesar.

Tahap ini menghasilkan temuan PF01 sampai PF06 dan PF09; PF07, PF08, dan PF10 sampai PF13 muncul pada
pascaproses (daftar lengkap pada RULES dan docs/Catatan-Desain.md, bagian 4). Bentuknya sama dengan temuan
validasi (core.validate.Issue), supaya daftar masalah di antarmuka dapat memuat keduanya.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..core.model import Network, growth, in_service, num, pos, q_mvar
from ..core.validate import Fix, Issue, components
from ..fmt import code, fm, kv_text, same_kv
from .schema import PQ, PV, REF, CaseError, PFCase, PowerFlowOptions

# Daftar kode temuan mesin hitung: kode -> (tingkat bawaan, arti singkat).
RULES = {
    "PF01": ("alarm", "Data elemen belum lengkap atau tidak valid"),
    "PF02": ("alarm", "Tegangan saluran tidak sama dengan tegangan bus"),
    "PF03": ("info", "Bus Slack tambahan dihitung sebagai PV atau PQ"),
    "PF04": ("caution", "Bus PV tanpa pembangkit dihitung sebagai PQ"),
    "PF05": ("caution", "Pulau tanpa bus slack tidak dihitung"),
    "PF06": ("alarm", "Pulau berbeban tanpa pembangkit tidak dihitung"),
    "PF07": ("alarm", "Perhitungan tidak konvergen"),
    "PF08": ("alarm", "Defisit pembangkitan pada bus slack"),
    "PF09": ("caution", "Elemen tidak ikut dihitung karena bus belum beroperasi"),
    "PF10": ("caution", "Tegangan bus di bawah batas"),
    "PF11": ("caution", "Tegangan bus di atas batas"),
    "PF12": ("caution", "Pembebanan saluran atau trafo"),
    "PF13": ("caution", "Bus slack menyerap daya"),
}


@dataclass
class GenSlot:
    """Pembangkit beroperasi pada satu pulau, dengan hasil pembagian beban."""

    id: str
    name: str
    tp: str
    bus: str
    cap: float  # kapasitas terpasang, MW
    avail: float  # kapasitas tersedia saat beban puncak, MW
    p: float = 0.0  # keluaran terjadwal, MW (tidak dipakai bila di bus slack)
    at_slack: bool = False
    fixed: bool = False  # keluaran ditetapkan pengguna


@dataclass
class IslandPlan:
    index: int
    bus_ids: list
    status: str  # ready | no_slack | no_generation | empty
    slack: Optional[str] = None
    case: Optional[PFCase] = None
    branches: list = field(default_factory=list)  # [(jenis, elemen)] sejajar dengan case.f dan case.t
    ratings: list = field(default_factory=list)  # rating MVA per cabang
    gens: list = field(default_factory=list)  # [GenSlot]
    loads: list = field(default_factory=list)  # [(Load, P, Q)]
    load_mw: float = 0.0
    load_mvar: float = 0.0
    utilisation: float = 0.0  # faktor pembagian pro rata
    kinds: dict = field(default_factory=dict)  # id bus -> REF/PV/PQ yang dipakai


@dataclass
class Plan:
    year: int
    options: PowerFlowOptions
    growth: float
    islands: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    blocked: bool = False
    assumptions: list = field(default_factory=list)


def _issue(sev: str, rule: str, msg: str, det: str, kind: str, ident: str, fix: Optional[Fix] = None) -> Issue:
    return Issue(sev, rule, msg, det, kind, ident, fix)


def _assumptions(opt: PowerFlowOptions, gf: float, year: int) -> list:
    av = ", ".join(f"{k} {fm(v, 2)}" for k, v in opt.availability.items())
    return [
        f"Basis daya {fm(opt.base_mva, 0)} MVA; basis tegangan setiap bus sama dengan tegangan nominalnya.",
        f"Beban berdaya konstan: P = P dasar x pertumbuhan {fm(gf, 3)} (tahun {year}) x level {fm(opt.level * 100, 0)} %; Q dari faktor daya.",
        "Saluran: R dan X per km dikali panjang lalu dibagi jumlah sirkuit; rating dikali jumlah sirkuit. "
        "Pengisian saluran (kapasitansi) diabaikan karena data belum tersedia.",
        "Trafo: X = Vk % x basis daya / MVA trafo; R diabaikan; rasio nominal tanpa pengatur tap.",
        f"Pembangkit: kapasitas tersedia = kapasitas x faktor ketersediaan jenis ({av}); dibagi pro rata terhadap "
        "kapasitas tersedia sampai beban pulau terpenuhi. Bus slack menyerap rugi-rugi dan selisih.",
        f"Satu bus slack per pulau jaringan: bus bertipe Slack dengan kapasitas tersedia terbesar. Tegangan bus slack dan PV "
        f"{fm(opt.vm_setpoint, 3)} pu; batas daya reaktif pembangkit tidak diberlakukan.",
        "Pembangkit pada bus PQ (mis. PLTS) menginjeksi daya aktif pada faktor daya 1.",
    ]


def _check_data(net: Network, year: int, bm: dict, in_bus: set):
    """Periksa elemen beroperasi. Kembalikan (temuan, saluran, trafo, pembangkit, beban, kapasitor) yang layak hitung."""
    issues: list = []
    lines, trafos, gens, loads, caps = [], [], [], [], []

    def need(kind: str, e, label: str, missing: list, fix: Optional[Fix] = None) -> None:
        issues.append(
            _issue(
                "alarm",
                "PF01",
                f"{label}: data belum lengkap",
                f"Isi {', '.join(missing)} sebelum menghitung aliran daya.",
                kind,
                e.id,
                fix,
            )
        )

    def ends_ok(kind: str, e, label: str) -> bool:
        ok = True
        for side in (e.a, e.b):
            if side not in bm:
                issues.append(_issue("alarm", "PF01", f"{label}: bus {code(side)} tidak ditemukan", "Hubungkan elemen ke bus yang ada.", kind, e.id))
                ok = False
        if ok and e.a == e.b:
            issues.append(_issue("alarm", "PF01", f"{label}: kedua ujung pada bus yang sama", f"Ujung dan pangkal berada di {code(e.a)}.", kind, e.id))
            ok = False
        if ok and (e.a not in in_bus or e.b not in in_bus):
            late = e.a if e.a not in in_bus else e.b
            issues.append(
                _issue(
                    "caution",
                    "PF09",
                    f"{label} tidak ikut dihitung",
                    f"Bus {code(late)} baru beroperasi pada {bm[late].cod}, setelah varian {year}.",
                    kind,
                    e.id,
                )
            )
            ok = False
        return ok

    for l in net.lines:
        if l.cod > year:
            continue
        label = f"Saluran {l.id}"
        if not ends_ok("line", l, label):
            continue
        miss = [n for n, v in (("R", l.r), ("X", l.x), ("panjang", l.len)) if not pos(v)]
        if not isinstance(l.ckt, (int, float)) or l.ckt < 1:
            miss.append("jumlah sirkuit")
        if miss:
            need("line", l, label, miss, Fix("fillZ", "Isi dari konduktor") if ("R" in miss or "X" in miss) else None)
            continue
        A, B = bm[l.a], bm[l.b]
        if not same_kv(l.kv, A.kv) or not same_kv(l.kv, B.kv):
            fix = Fix("toTrafo", "Ganti dengan trafo") if not same_kv(A.kv, B.kv) else Fix("kvToBus", "Samakan dengan bus")
            issues.append(
                _issue(
                    "alarm",
                    "PF02",
                    f"Tegangan {label} tidak sesuai bus",
                    f"Saluran {kv_text(l.kv)} kV pada bus {code(A.id)} ({kv_text(A.kv)} kV) dan {code(B.id)} ({kv_text(B.kv)} kV). "
                    "Basis per-unit tidak konsisten.",
                    "line",
                    l.id,
                    fix,
                )
            )
            continue
        lines.append(l)
    for t in net.trafos:
        if t.cod > year:
            continue
        label = f"Trafo {t.id}"
        if not ends_ok("trafo", t, label):
            continue
        miss = [n for n, v in (("kapasitas MVA", t.mva), ("Vk %", t.vk)) if not pos(v)]
        if miss:
            need("trafo", t, label, miss)
            continue
        trafos.append(t)
    for g in net.gens:
        if not in_service(g, year):
            continue
        if g.bus not in bm:
            issues.append(_issue("alarm", "PF01", f"{g.nm}: bus {code(g.bus)} tidak ditemukan", "Pasang pembangkit pada bus yang ada.", "gen", g.id))
            continue
        if g.bus not in in_bus:
            issues.append(_issue("caution", "PF09", f"{g.nm} tidak ikut dihitung", f"Bus {code(g.bus)} baru beroperasi pada {bm[g.bus].cod}.", "gen", g.id))
            continue
        if not pos(g.mw):
            need("gen", g, g.nm, ["kapasitas MW"])
            continue
        gens.append(g)
    for d in net.loads:
        if d.bus not in bm:
            issues.append(_issue("alarm", "PF01", f"{d.nm}: bus {code(d.bus)} tidak ditemukan", "Pasang beban pada bus yang ada.", "load", d.id))
            continue
        if d.bus not in in_bus:
            continue  # beban pada bus rencana ikut berstatus rencana
        if pos(d.mw) and not (d.pf is not None and 0 < d.pf <= 1):
            need("load", d, d.nm, ["faktor daya (lebih dari 0 sampai 1)"], Fix("pf90", "Setel 0,90"))
            continue
        loads.append(d)
    for c in net.caps:
        if c.cod > year:
            continue
        if c.bus not in bm:
            issues.append(_issue("alarm", "PF01", f"{c.nm}: bus {code(c.bus)} tidak ditemukan", "Pasang kapasitor pada bus yang ada.", "cap", c.id))
            continue
        if c.bus not in in_bus:
            issues.append(_issue("caution", "PF09", f"{c.nm} tidak ikut dihitung", f"Bus {code(c.bus)} baru beroperasi pada {bm[c.bus].cod}.", "cap", c.id))
            continue
        caps.append(c)
    return issues, lines, trafos, gens, loads, caps


def build_plan(net: Network, year: int, options: Optional[PowerFlowOptions] = None) -> Plan:
    """Ubah model pada tahun `year` menjadi rencana hitung: daftar pulau jaringan beserta kasusnya."""
    opt = options or PowerFlowOptions()
    gf = growth(year) * opt.level
    plan = Plan(year, opt, growth(year), assumptions=_assumptions(opt, growth(year), year))
    bm = net.bus_map()
    in_bus = {b.id for b in net.buses if b.cod <= year}
    if not in_bus:
        plan.issues.append(
            _issue("alarm", "PF01", "Tidak ada bus yang beroperasi", f"Model belum memiliki bus yang beroperasi pada varian {year}.", "bus", "")
        )
        plan.blocked = True
        return plan
    issues, lines, trafos, gens, loads, caps = _check_data(net, year, bm, in_bus)
    plan.issues.extend(issues)
    if any(i.sev == "alarm" for i in issues):
        plan.blocked = True
        return plan

    line_ids = {l.id for l in lines}
    trafo_ids = {t.id for t in trafos}
    override = opt.dispatch or {}

    for k, ids in enumerate(components(net, year)):
        idx = {b: i for i, b in enumerate(ids)}
        names = ", ".join(code(i) for i in ids)
        g_i = [g for g in gens if g.bus in idx]
        l_i = [d for d in loads if d.bus in idx]
        c_i = [c for c in caps if c.bus in idx]
        load_mw = sum(num(d.mw) * gf for d in l_i)
        load_mvar = sum(q_mvar(d.mw, d.pf, gf) for d in l_i)
        isl = IslandPlan(k, ids, "empty", loads=[], load_mw=load_mw, load_mvar=load_mvar)

        slots = [
            GenSlot(g.id, g.nm, g.tp, g.bus, num(g.mw), num(g.mw) * opt.availability.get(g.tp, 1.0))
            for g in g_i
        ]
        isl.gens = slots
        if not slots and load_mw <= 0:
            plan.islands.append(isl)  # tidak ada yang perlu dihitung
            continue
        if not slots:
            isl.status = "no_generation"
            plan.islands.append(isl)
            plan.issues.append(
                _issue(
                    "alarm",
                    "PF06",
                    f"Pulau tanpa pembangkit: {names}",
                    f"Beban {fm(load_mw, 0)} MW tanpa pembangkit atau impor pada varian {year}; pulau ini tidak dihitung.",
                    "bus",
                    ids[0],
                )
            )
            continue

        avail_at: dict = {}
        for s in slots:
            avail_at[s.bus] = avail_at.get(s.bus, 0.0) + s.avail
        candidates = [b for b in ids if bm[b].tp == "Slack"]
        if not candidates:
            isl.status = "no_slack"
            plan.islands.append(isl)
            big = max(ids, key=lambda b: (avail_at.get(b, 0.0), -idx[b]))
            plan.issues.append(
                _issue(
                    "caution",
                    "PF05",
                    f"Pulau tanpa bus slack tidak dihitung: {names}",
                    "Aliran daya memerlukan satu bus referensi pada setiap pulau jaringan.",
                    "bus",
                    big,
                    Fix("mkSlack", f"Jadikan {code(big)} slack"),
                )
            )
            continue
        slack = max(candidates, key=lambda b: (avail_at.get(b, 0.0), -idx[b]))
        isl.slack = slack
        for s in slots:
            s.at_slack = s.bus == slack

        # ---- pembagian beban pembangkit (pro rata kapasitas tersedia)
        for s in slots:
            if s.id in override and not s.at_slack:
                s.p, s.fixed = max(0.0, float(override[s.id])), True
        free = [s for s in slots if not s.fixed]
        demand = max(0.0, load_mw - sum(s.p for s in slots if s.fixed))
        a_total = sum(s.avail for s in free)
        u = min(1.0, demand / a_total) if a_total > 0 else 0.0
        isl.utilisation = u
        for s in free:
            s.p = s.avail * u

        # ---- tipe bus
        kinds = {}
        has_gen = {s.bus for s in slots}
        for b in ids:
            tp = bm[b].tp
            if b == slack:
                kinds[b] = REF
            elif tp == "Slack":
                kinds[b] = PV if b in has_gen else PQ
                plan.issues.append(
                    _issue(
                        "info",
                        "PF03",
                        f"Bus {code(b)} bertipe Slack dihitung sebagai {'PV' if b in has_gen else 'PQ'}",
                        f"Pulau {names} sudah memakai {code(slack)} sebagai slack; hanya satu slack per pulau.",
                        "bus",
                        b,
                    )
                )
            elif tp == "PV" and b in has_gen:
                kinds[b] = PV
            else:
                kinds[b] = PQ
                if tp == "PV":
                    plan.issues.append(
                        _issue(
                            "caution",
                            "PF04",
                            f"Bus {code(b)} bertipe PV dihitung sebagai PQ",
                            "Tidak ada pembangkit beroperasi pada bus ini pada varian ini, sehingga tegangannya tidak dapat diatur.",
                            "bus",
                            b,
                        )
                    )
        isl.kinds = kinds

        # ---- larik per bus
        n = len(ids)
        pd, qd, bs = np.zeros(n), np.zeros(n), np.zeros(n)
        pg = np.zeros(n)
        for d in l_i:
            i = idx[d.bus]
            p = num(d.mw) * gf
            q = q_mvar(d.mw, d.pf, gf)
            pd[i] += p
            qd[i] += q
            isl.loads.append((d, p, q))
        for c in c_i:
            bs[idx[c.bus]] += num(c.mvar)
        for s in slots:
            i = idx[s.bus]
            if kinds[s.bus] == PV and not s.at_slack:
                pg[i] += s.p
            elif kinds[s.bus] == PQ:
                pd[i] -= s.p
        kind_arr = np.array([kinds[b] for b in ids])
        base_kv = np.array([float(bm[b].kv) for b in ids])
        vm = np.where(kind_arr == PQ, 1.0, opt.vm_setpoint)

        # ---- cabang: saluran lalu trafo, urutan sama dengan Network.links()
        f, t, r, x, ratings = [], [], [], [], []
        for l in (e for e in net.lines if e.id in line_ids and e.a in idx and e.b in idx):
            zb = float(bm[l.a].kv) ** 2 / opt.base_mva
            scale = l.len / l.ckt / zb
            f.append(idx[l.a])
            t.append(idx[l.b])
            r.append(l.r * scale)
            x.append(l.x * scale)
            ratings.append(num(l.rate) * l.ckt if pos(l.rate) else None)
            isl.branches.append(("line", l))
        for tr in (e for e in net.trafos if e.id in trafo_ids and e.a in idx and e.b in idx):
            f.append(idx[tr.a])
            t.append(idx[tr.b])
            r.append(0.0)
            x.append(tr.vk / 100.0 * opt.base_mva / tr.mva)
            ratings.append(float(tr.mva))
            isl.branches.append(("trafo", tr))
        m = len(f)
        isl.ratings = ratings
        try:
            isl.case = PFCase(
                opt.base_mva, ids, base_kv, kind_arr, pd, qd, np.zeros(n), bs, vm, pg,
                f, t, r, x, np.zeros(m), np.ones(m), np.zeros(m),
            )
        except CaseError as exc:  # pemeriksaan awal seharusnya sudah menangkap ini; jaga agar tidak menjatuhkan aplikasi
            plan.issues.append(
                _issue("alarm", "PF01", f"Kasus hitung tidak valid: {names}", f"{exc}", "bus", ids[0])
            )
            plan.blocked = True
            continue
        isl.status = "ready"
        plan.islands.append(isl)
    return plan

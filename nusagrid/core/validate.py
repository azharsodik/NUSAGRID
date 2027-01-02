"""Aturan validasi V01 sampai V12 dan deteksi pulau jaringan.

Dipindahkan dari validate() dan components() pada prototipe (source/network/model.js).
Kata-kata pesan sengaja sama dengan prototipe, karena pengujian membandingkannya karakter demi karakter.

Tingkat keparahan internal: alarm (tampil sebagai Galat), caution (Peringatan), info (Info).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

from ..fmt import code, fm, js_round, kv_text, same_kv
from .constants import SEVERITY_RANK
from .model import GEN_OPF_KEYS, Network, in_service, num, pos, r_ok
from .patch import Patch


@dataclass(frozen=True)
class Fix:
    """Perbaikan satu klik yang ditawarkan sebuah temuan."""

    key: str
    label: str


@dataclass(frozen=True)
class Issue:
    sev: str  # alarm | caution | info
    rule: str  # V01..V12
    msg: str
    det: str
    k: str  # jenis elemen sasaran: bus, line, trafo, gen, load, cap
    id: str  # id elemen sasaran
    fix: Optional[Fix] = None
    confidence: str = ""  # tinggi | sedang | rendah; kosong untuk aturan V
    evidence: tuple = ()  # kalimat bukti
    patch: Optional[Patch] = None
    explains: tuple = ()  # pasangan (jenis, id) elemen lain yang dijelaskan temuan akar ini
    ignore_key: str = ""


def live_bus_ids(net: Network, year: int) -> set:
    """Id bus yang beroperasi pada tahun varian (COD paling lambat `year`)."""
    return {b.id for b in net.buses if b.cod <= year}


def open_branch_ends(net: Network, year: int) -> set:
    """{(id cabang, id bus)} dari saklar bus-cabang terbuka yang beroperasi. Saklar sebelum COD tidak berpengaruh."""
    return {(s.b, s.a) for s in net.switches if s.cod <= year and s.et == "bc" and not s.closed}


def branch_opened(e, opened: set) -> bool:
    """Saluran atau trafo dua belitan dikeluarkan oleh saklar bus-cabang terbuka di salah satu ujungnya."""
    return (e.id, e.a) in opened or (e.id, e.b) in opened


def closed_bus_switches(net: Network, year: int) -> list:
    """Saklar bus-bus tertutup yang beroperasi (urutan model)."""
    return [s for s in net.switches if s.cod <= year and s.et == "bb" and s.closed]


def switch_targets(net: Network, a: str, et: str) -> list:
    """Ujung kedua yang sah untuk saklar di bus `a`, urutan model: id saluran dan trafo yang menyentuh `a` untuk
    bus-cabang ("bc"), atau id bus lain ber-kV sama untuk bus-bus ("bb")."""
    if et == "bc":
        return list(dict.fromkeys(e.id for _k, e in net.links() if a in (e.a, e.b)))
    A = net.bus(a)
    if A is None:
        return []
    return [b.id for b in net.buses if b.id != a and b.kv is not None and A.kv is not None and same_kv(b.kv, A.kv)]


def trafo3_connects(t, year: int, live: set) -> bool:
    """Trafo tiga belitan menghubungkan: trafo beroperasi dan ketiga busnya beroperasi (`live`: id bus beroperasi)."""
    return t.cod <= year and all(b in live for b in (t.hv, t.mv, t.lv))


def components(net: Network, year: int) -> list:
    """Pulau jaringan pada tahun varian: kumpulan id bus yang terhubung oleh saluran, trafo, trafo tiga belitan,
    atau saklar bus-bus tertutup.

    Urutan hasil mengikuti prototipe (indeks akar union-find menaik), supaya hasil identik bila
    dua pulau memiliki beban sama.
    """
    bs = [b for b in net.buses if b.cod <= year]
    idx = {b.id: i for i, b in enumerate(bs)}
    par = list(range(len(bs)))

    def find(i: int) -> int:
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i

    def union(a: str, b: str) -> None:
        if a not in idx or b not in idx:
            return
        par[find(idx[a])] = find(idx[b])

    # Saklar sebelum COD tidak berpengaruh. Saklar bus-cabang terbuka membuat cabangnya tidak menghubungkan.
    opened = open_branch_ends(net, year)
    for l in net.lines:
        if l.cod <= year and not branch_opened(l, opened):
            union(l.a, l.b)
    for t in net.trafos:
        if t.cod <= year and not branch_opened(t, opened):
            union(t.a, t.b)
    for t in net.trafo3s:  # hanya bila trafo dan ketiga busnya beroperasi
        if trafo3_connects(t, year, idx):
            union(t.hv, t.mv)
            union(t.hv, t.lv)
    for s in closed_bus_switches(net, year):
        union(s.a, s.b)
    groups: dict = {}
    for b in bs:
        groups.setdefault(find(idx[b.id]), []).append(b.id)
    return [groups[k] for k in sorted(groups)]


def topology_issues(net: Network, year: Optional[int] = None) -> list:
    """PF01 (alarm) untuk data saklar dan trafo tiga belitan yang tidak sah. Dipakai panel Validasi (semua elemen,
    `year` None) dan mesin hitung (hanya elemen dengan COD paling lambat `year`), seperti data saluran yang tidak sah."""
    out: list = []
    bm = net.bus_map()

    def bad(msg, det, k, ident):
        out.append(Issue("alarm", "PF01", msg, det, k, ident))

    for t in net.trafo3s:
        if year is not None and t.cod > year:
            continue
        label = f"Trafo 3 belitan {t.id}"
        missing = [b for b in (t.hv, t.mv, t.lv) if b not in bm]
        for b in missing:
            bad(f"{label}: bus {code(b)} tidak ditemukan", "Hubungkan setiap belitan ke bus yang ada.", "trafo3", t.id)
        miss = [
            n
            for n, v in (
                ("MVA HV", t.mva_hv), ("MVA MV", t.mva_mv), ("MVA LV", t.mva_lv),
                ("Vk HV-MV", t.vk_hm), ("Vk HV-LV", t.vk_hl), ("Vk MV-LV", t.vk_ml),
            )
            if not pos(v)
        ]
        if miss:
            bad(f"{label}: data belum lengkap", f"Isi {', '.join(miss)} sebelum menghitung aliran daya.", "trafo3", t.id)
        else:
            from .topology import winding_vk  # topology mengimpor modul ini

            # reaktansi belitan nol (pandapower: "Equivalent transformer with zero impedance")
            zero = [side for side, vki in zip(("HV", "MV", "LV"), winding_vk(t)[2]) if vki == 0]
            if zero:
                bad(
                    f"{label}: belitan {', '.join(zero)} berimpedansi nol",
                    "Vk ketiga pasangan memberi reaktansi nol pada belitan itu setelah diubah ke model bintang. "
                    "Periksa Vk HV-MV, HV-LV, dan MV-LV beserta MVA belitannya.",
                    "trafo3",
                    t.id,
                )
        if len({t.hv, t.mv, t.lv}) < 3:
            bad(
                f"{label}: bus belitan berulang",
                f"Bus HV {code(t.hv)}, MV {code(t.mv)}, dan LV {code(t.lv)} harus tiga bus yang berbeda.",
                "trafo3",
                t.id,
            )
        if not missing:
            kh, km, kl = bm[t.hv].kv, bm[t.mv].kv, bm[t.lv].kv
            if None not in (kh, km, kl) and (kh < km or km < kl):
                bad(
                    f"{label}: urutan tegangan belitan terbalik",
                    f"Bus HV {code(t.hv)} ({kv_text(kh)} kV), MV {code(t.mv)} ({kv_text(km)} kV), dan LV {code(t.lv)} "
                    f"({kv_text(kl)} kV) harus berurutan HV ≥ MV ≥ LV.",
                    "trafo3",
                    t.id,
                )
        for pair, vkr, vk in (("HV-MV", t.vkr_hm, t.vk_hm), ("HV-LV", t.vkr_hl, t.vk_hl), ("MV-LV", t.vkr_ml, t.vk_ml)):
            if vkr is not None and pos(vk) and vkr >= vk:
                bad(
                    f"{label}: Vkr {pair} tidak lebih kecil dari Vk",
                    f"Vkr {pair} {fm(vkr, 2)} % harus lebih kecil dari Vk {fm(vk, 2)} %.",
                    "trafo3",
                    t.id,
                )

    branches = {}
    for e in list(net.lines) + list(net.trafos):
        branches.setdefault(e.id, []).append(e)
    for s in net.switches:
        if year is not None and s.cod > year:
            continue
        label = f"Saklar {s.id}"
        if s.et not in ("bb", "bc"):
            bad(f"{label}: jenis saklar tidak dikenal", f"Jenis '{s.et}' tidak dikenal (pilihan: bb, bc).", "switch", s.id)
            continue
        ends = (s.a, s.b) if s.et == "bb" else (s.a,)
        missing = [b for b in ends if b not in bm]
        for b in missing:
            bad(f"{label}: bus {code(b)} tidak ditemukan", "Hubungkan saklar ke bus yang ada.", "switch", s.id)
        if s.et == "bb":
            if not missing and None not in (bm[s.a].kv, bm[s.b].kv) and not same_kv(bm[s.a].kv, bm[s.b].kv):
                A, B = bm[s.a], bm[s.b]
                bad(
                    f"{label}: tegangan kedua bus berbeda",
                    f"Saklar menghubungkan {code(A.id)} ({kv_text(A.kv)} kV) dan {code(B.id)} ({kv_text(B.kv)} kV).",
                    "switch",
                    s.id,
                )
        elif s.b not in branches:
            bad(f"{label}: cabang {s.b} tidak ditemukan", "Pasang saklar pada saluran atau trafo yang ada.", "switch", s.id)
        elif not missing and not any(s.a in (e.a, e.b) for e in branches[s.b]):
            bad(
                f"{label}: cabang {s.b} tidak menyentuh bus {code(s.a)}",
                f"Saklar bus-cabang harus berada di salah satu ujung cabang {s.b}.",
                "switch",
                s.id,
            )
    return out


def _gen_cost_fault(g) -> str:
    """Pesan untuk data biaya, P minimum, atau laju yang tidak sah; kosong bila sah."""
    for key in GEN_OPF_KEYS:
        v = getattr(g, key)
        if v is not None and not (isinstance(v, (int, float)) and math.isfinite(v)):
            label = {"pmin": "P min", "ramp": "Laju naik/turun"}.get(key, "Biaya " + key)
            return f"{label} harus berupa angka berhingga."
    if g.pmin is not None and g.pmin < 0:
        return f"P min {fm(g.pmin, 1)} MW tidak boleh negatif."
    if g.ramp is not None and g.ramp < 0:
        return f"Laju naik/turun {fm(g.ramp, 2)} %/menit tidak boleh negatif."
    if g.pmin is not None and pos(g.mw) and g.pmin > g.mw:
        return f"P min {fm(g.pmin, 1)} MW melebihi kapasitas {fm(g.mw, 1)} MW."
    return ""


def validate(net: Network, year: int) -> list:
    """Jalankan seluruh aturan pada varian `year` dan kembalikan daftar Issue, terparah lebih dulu."""
    out: list = []
    bm = net.bus_map()

    def add(sev, rule, msg, det, k, ident, fix=None):
        out.append(Issue(sev, rule, msg, det, k, ident, fix))

    inc = {b.id: 0 for b in net.buses}
    for l in net.lines:
        if l.a in inc:
            inc[l.a] += 1
        if l.b in inc:
            inc[l.b] += 1
    for t in net.trafos:
        if t.a in inc:
            inc[t.a] += 1
        if t.b in inc:
            inc[t.b] += 1
    for t in net.trafo3s:
        for side in (t.hv, t.mv, t.lv):
            if side in inc:
                inc[side] += 1
    for s in net.switches:
        for side in (s.a, s.b) if s.et == "bb" else (s.a,):
            if side in inc:
                inc[side] += 1

    # V01 bus tidak terhubung
    for b in net.buses:
        if not inc[b.id]:
            add(
                "alarm",
                "V01",
                f"Bus {code(b.id)} tidak terhubung",
                "Tidak ada saluran atau trafo pada bus ini. Hubungkan ke jaringan atau hapus bus.",
                "bus",
                b.id,
                Fix("delBus", "Hapus bus"),
            )

    # V05 nama bus ganda (kunci: nama huruf kecil tanpa spasi tepi)
    names: dict = {}
    for b in net.buses:
        names.setdefault(b.nm.strip().lower(), []).append(b)
    for group in names.values():
        if len(group) > 1:
            for b in group[1:]:
                ids = " dan ".join(code(q.id) for q in group)
                add(
                    "caution",
                    "V05",
                    f"Nama bus ganda: {b.nm}",
                    f"Nama yang sama dipakai oleh {ids}. Impor dan laporan memakai nama sebagai kunci.",
                    "bus",
                    b.id,
                    Fix("dupName", "Tambah akhiran"),
                )

    for l in net.lines:
        A, B = bm.get(l.a), bm.get(l.b)
        nmz = f"{code(l.a)}–{code(l.b)}"
        if not (r_ok(l.r) and pos(l.x)):
            add(
                "alarm",
                "V02",
                f"Saluran {l.id} tanpa impedansi",
                f"R atau X belum diisi pada saluran {nmz}. Aliran daya tidak dapat dihitung sebelum data ini lengkap.",
                "line",
                l.id,
                Fix("fillZ", "Isi dari konduktor"),
            )
        if A and B and None not in (l.kv, A.kv, B.kv) and (not same_kv(l.kv, A.kv) or not same_kv(l.kv, B.kv)):
            fix = Fix("toTrafo", "Ganti dengan trafo") if not same_kv(A.kv, B.kv) else Fix("kvToBus", "Samakan dengan bus")
            add(
                "alarm",
                "V03",
                f"Tegangan saluran {l.id} tidak sesuai bus",
                f"Saluran {kv_text(l.kv)} kV pada bus {code(A.id)} ({kv_text(A.kv)} kV) dan {code(B.id)} ({kv_text(B.kv)} kV).",
                "line",
                l.id,
                fix,
            )
        if not pos(l.rate):
            add(
                "caution",
                "V06",
                f"Saluran {l.id} tanpa rating",
                f"Rating termal belum diisi pada saluran {nmz}. Pembebanan saluran tidak dapat dinilai.",
                "line",
                l.id,
                Fix("fillRate", "Isi dari konduktor") if l.cond is not None else None,
            )
        if not pos(l.len):
            add("caution", "V04", f"Saluran {l.id} tanpa panjang", f"Panjang saluran {nmz} kosong atau nol.", "line", l.id)

    for t in net.trafos:
        A, B = bm.get(t.a), bm.get(t.b)
        if not pos(t.mva):
            add("alarm", "V02", f"Trafo {t.id} tanpa kapasitas", "Kapasitas MVA belum diisi.", "trafo", t.id)
        if A and B and same_kv(A.kv, B.kv):
            add(
                "caution",
                "V03",
                f"Trafo {t.id} tidak mengubah tegangan",
                f"Kedua sisi trafo berada pada {kv_text(A.kv)} kV. Periksa tegangan bus.",
                "trafo",
                t.id,
            )
        if not pos(t.vk):
            add("caution", "V04", f"Trafo {t.id} tanpa impedansi", "Vk (%) belum diisi.", "trafo", t.id)

    # data saklar dan trafo tiga belitan yang tidak sah memblokir hitungan (PF01)
    out.extend(topology_issues(net))

    for g in net.gens:
        B = bm.get(g.bus)
        if not pos(g.mw):
            add("alarm", "V02", f"Pembangkit {g.nm} tanpa kapasitas", "Kapasitas MW kosong atau nol.", "gen", g.id)
        why = _gen_cost_fault(g)
        if why:
            add("alarm", "V02", f"Data biaya pembangkit {g.nm} tidak sah", why, "gen", g.id)
        if B and g.cod < B.cod:
            add(
                "caution",
                "V07",
                f"{g.nm} beroperasi lebih awal dari bus {code(B.id)}",
                f"COD pembangkit {g.cod} lebih awal dari COD bus {B.cod}.",
                "gen",
                g.id,
                Fix("busCod", "Samakan COD bus"),
            )
        if g.ret is not None and g.ret <= g.cod:
            add(
                "caution",
                "V07",
                f"{g.nm}: tahun pensiun sebelum COD",
                f"Pensiun {g.ret} tidak setelah COD {g.cod}.",
                "gen",
                g.id,
            )

    for d in net.loads:
        pf = 0.0 if d.pf is None else d.pf
        if d.q is None and pf < 0.85:
            shown = "kosong" if d.pf is None else str(d.pf).replace(".", ",")
            add(
                "caution",
                "V08",
                f"Faktor daya rendah: {d.nm}",
                f"Faktor daya {shown} di bawah batas data 0,85. Periksa data pengukuran.",
                "load",
                d.id,
                Fix("pf90", "Setel 0,90"),
            )

    # V09 sampai V11: pulau jaringan
    growth = net.growth_factor(year)
    islands = []
    for ids in components(net, year):
        gw = sum(num(g.mw) for g in net.gens if g.bus in ids and in_service(g, year))
        ld = sum(num(d.mw) * growth for d in net.loads if d.bus in ids)
        has_slack = any(bm[i].tp == "Slack" for i in ids)
        islands.append({"ids": ids, "gw": gw, "ld": ld, "sl": has_slack})
    islands.sort(key=lambda c: -c["ld"])
    for i, c in enumerate(islands):
        ids = c["ids"]
        names_txt = ", ".join(code(x) for x in ids)
        if i > 0:
            joins = [
                e.cod
                for _, e in net.links()
                if e.cod > year and ((e.a in ids) != (e.b in ids))
            ]
            j = min(joins) if joins else None
            tail = f" Terhubung ke sistem utama pada {j}." if j else " Tidak ada rencana interkoneksi."
            add(
                "info",
                "V09",
                f"Pulau jaringan terpisah: {names_txt}",
                f"Pembangkit {js_round(c['gw'])} MW, beban {js_round(c['ld'])} MW pada varian {year}." + tail,
                "bus",
                ids[0],
            )
        if c["ld"] > 0 and c["gw"] <= 0:
            add(
                "alarm",
                "V11",
                f"Pulau tanpa pembangkit: {names_txt}",
                f"Beban {js_round(c['ld'])} MW tanpa pembangkit atau impor pada varian {year}.",
                "bus",
                ids[0],
            )
        elif c["gw"] > 0 and not c["sl"]:
            per_bus = [
                (i2, sum(num(g.mw) for g in net.gens if g.bus == i2 and in_service(g, year))) for i2 in ids
            ]
            per_bus.sort(key=lambda p: -p[1])  # stabil: seri mengikuti urutan bus
            big = per_bus[0][0]
            add(
                "caution",
                "V10",
                f"Pulau tanpa bus slack: {names_txt}",
                "Aliran daya memerlukan satu bus referensi pada setiap pulau jaringan.",
                "bus",
                big,
                Fix("mkSlack", f"Jadikan {code(big)} slack"),
            )

    # V12 elemen berstatus rencana
    n_plan = (
        sum(1 for e in net.lines if e.cod > year)
        + sum(1 for e in net.trafos if e.cod > year)
        + sum(1 for e in net.gens if e.cod > year)
        + sum(1 for e in net.caps if e.cod > year)
        + sum(1 for e in net.trafo3s if e.cod > year)
        + sum(1 for e in net.switches if e.cod > year)
    )
    if n_plan > 0:
        add(
            "info",
            "V12",
            f"{n_plan} elemen berstatus rencana",
            f"Elemen dengan COD setelah {year} ditampilkan putus-putus dan tidak ikut perhitungan varian ini.",
            "bus",
            net.buses[0].id if net.buses else "",
        )

    out.sort(key=lambda i: -SEVERITY_RANK[i.sev])
    return out


def counts(issues: list) -> dict:
    """Jumlah temuan per tingkat: {'alarm': n, 'caution': n, 'info': n}."""
    c = {"alarm": 0, "caution": 0, "info": 0}
    for i in issues:
        c[i.sev] += 1
    return c


def worst_by_element(issues: list) -> dict:
    """Tingkat terparah per elemen ('kind:id' -> sev), tanpa temuan info. Dipakai penanda ✖ dan ▲."""
    sev: dict = {}
    for i in issues:
        if i.sev == "info":
            continue
        key = f"{i.k}:{i.id}"
        if key not in sev or SEVERITY_RANK[i.sev] > SEVERITY_RANK[sev[key]]:
            sev[key] = i.sev
    return sev

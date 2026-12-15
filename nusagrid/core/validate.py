"""Aturan validasi V01 sampai V12 dan deteksi pulau jaringan.

Dipindahkan dari validate() dan components() pada prototipe (source/network/model.js).
Kata-kata pesan sengaja sama dengan prototipe, karena pengujian membandingkannya karakter demi karakter.

Tingkat keparahan internal: alarm (tampil sebagai Galat), caution (Peringatan), info (Info).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..fmt import code, js_round, kv_text, same_kv
from .constants import SEVERITY_RANK
from .model import Network, in_service, num, pos, r_ok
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


def components(net: Network, year: int) -> list:
    """Pulau jaringan pada tahun varian: kumpulan id bus yang terhubung oleh saluran atau trafo.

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

    for l in net.lines:
        if l.cod <= year:
            union(l.a, l.b)
    for t in net.trafos:
        if t.cod <= year:
            union(t.a, t.b)
    groups: dict = {}
    for b in bs:
        groups.setdefault(find(idx[b.id]), []).append(b.id)
    return [groups[k] for k in sorted(groups)]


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

    for g in net.gens:
        B = bm.get(g.bus)
        if not pos(g.mw):
            add("alarm", "V02", f"Pembangkit {g.nm} tanpa kapasitas", "Kapasitas MW kosong atau nol.", "gen", g.id)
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

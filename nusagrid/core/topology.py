"""Reduksi topologi: model pada satu tahun varian menjadi model hitung tanpa saklar dan trafo tiga belitan.

- Bus yang dihubungkan saklar bus-bus tertutup digabung (union-find). Wakil adalah bus pertama dalam urutan model,
  dengan tipe terkuat di antara anggota (Slack > PV > PQ). Beban, pembangkit, shunt, ujung cabang, dan bus kendali
  OLTC di bus anggota dipindah ke wakil; cabang yang kedua ujungnya tergabung (loop diri) dikeluarkan.
- Cabang yang saklar bus-cabangnya terbuka dikeluarkan seluruhnya.
- Setiap trafo tiga belitan dipecah menjadi tiga trafo dua belitan ke bus bintang internal, setara dengan model
  `trafo3w` pandapower (`build_branch._trafo_df_from_trafo3w`, tap di terminal HV).

Aturan beroperasi (COD) sama dengan `validate.components`. Modul ini tidak mengimpor pandapower.
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field, replace

from .model import Bus, Network, Trafo, Trafo3, pos
from .validate import branch_opened, closed_bus_switches, live_bus_ids, open_branch_ends, trafo3_connects

SIDES = ("hv", "mv", "lv")
_TYPE_RANK = {"Slack": 0, "PV": 1}  # tipe lain (PQ) paling lemah


@dataclass
class Winding(Trafo):
    """Belitan trafo tiga belitan sebagai trafo dua belitan sintetis ke bus bintang. Berbeda dengan trafo dua belitan
    biasa, vk dan vkr bertanda (boleh negatif, seperti `trafo3w` pandapower): konverter memakai Vkr apa adanya bila
    terisi, dan tanda reaktansi mengikuti tanda vk."""

    trafo3: str = ""  # id trafo tiga belitan asal
    side: str = ""  # "hv" | "mv" | "lv"


@dataclass
class Reduced:
    """Model hitung hasil reduksi beserta pemetaan kembali ke model asli."""

    net: Network  # tanpa saklar dan trafo tiga belitan
    alias: dict = field(default_factory=dict)  # id bus anggota -> id bus wakil (hanya bus yang digabung)
    members: dict = field(default_factory=dict)  # id bus wakil -> [id anggota, termasuk wakil], urutan model
    stars: set = field(default_factory=set)  # id bus bintang internal
    windings: dict = field(default_factory=dict)  # id trafo sintetis -> (id trafo tiga belitan, "hv"|"mv"|"lv")
    opened: list = field(default_factory=list)  # (jenis, id cabang beroperasi) yang dikeluarkan saklar terbuka
    # "jenis:id" cabang beroperasi yang dikeluarkan topologi -> predikat kalimat "<Jenis> ini ..." yang menyebut
    # saklarnya: saklar bus-cabang terbuka, atau kedua ujung tergabung oleh saklar bus-bus tertutup (loop diri)
    excluded: dict = field(default_factory=dict)


def _hv_base(z: tuple, sn: tuple) -> tuple:
    """Nilai pasangan (hm, ml, hl) dirujuk ke MVA HV (pandapower `z_br_to_bus_vector`)."""
    return (
        sn[0] * z[0] / min(sn[0], sn[1]),
        sn[0] * z[1] / min(sn[1], sn[2]),
        sn[0] * z[2] / min(sn[0], sn[2]),
    )


def _star(z: tuple, sn: tuple) -> tuple:
    """Delta (hm, ml, hl) basis MVA HV ke bintang (hv, mv, lv), masing-masing basis MVA belitannya
    (pandapower `wye_delta_vector`)."""
    return (
        0.5 * sn[0] / sn[0] * (z[0] + z[2] - z[1]),
        0.5 * sn[1] / sn[0] * (z[1] + z[0] - z[2]),
        0.5 * sn[2] / sn[0] * (z[2] + z[1] - z[0]),
    )


def complete(t: Trafo3) -> bool:
    """Data impedansi trafo tiga belitan lengkap: MVA ketiga belitan dan vk ketiga pasangan positif."""
    return all(pos(v) for v in (t.mva_hv, t.mva_mv, t.mva_lv, t.vk_hm, t.vk_hl, t.vk_ml))


def winding_vk(t: Trafo3) -> tuple:
    """(vk, vkr, vki) per belitan (hv, mv, lv), dalam % basis MVA belitannya; vkr (0, 0, 0) bila Vkr salah satu
    pasangan kosong. Rumus pada `trafo3_windings`. Data harus lengkap (`complete`)."""
    sn = (float(t.mva_hv), float(t.mva_mv), float(t.mva_lv))
    vk_d = _hv_base((float(t.vk_hm), float(t.vk_ml), float(t.vk_hl)), sn)
    pairs_r = (t.vkr_hm, t.vkr_ml, t.vkr_hl)
    has_r = all(v is not None for v in pairs_r)
    vkr_d = _hv_base(tuple(float(v) for v in pairs_r), sn) if has_r else (0.0, 0.0, 0.0)
    vki_d = tuple(math.sqrt(max(0.0, k * k - r * r)) for k, r in zip(vk_d, vkr_d))
    vkr_w, vki_w = _star(vkr_d, sn), _star(vki_d, sn)
    vk_w = tuple(math.copysign(math.hypot(r, i), i) for r, i in zip(vkr_w, vki_w))
    return vk_w, vkr_w, vki_w


def trafo3_windings(t: Trafo3, bm: dict) -> tuple:
    """Tiga trafo dua belitan (hv, mv, lv) setara trafo tiga belitan `t`, ke bus bintang `"{id}*"` berkV sama dengan
    bus HV. Meniru pandapower 3.5.6 `_calculate_sc_voltages_of_equivalent_transformers` (aliran daya):

        delta  : z_hm, z_ml, z_hl dirujuk ke MVA HV (dibagi MVA terkecil pasangannya)
        vki    = sqrt(vk^2 - vkr^2) per pasangan
        bintang: vkr dan vki masing-masing, z_hv = (hm + hl - ml)/2, z_mv = (ml + hm - hl)/2 x MVA_mv/MVA_hv,
                 z_lv = (hl + ml - hm)/2 x MVA_lv/MVA_hv
        vk     = tanda(vki) x sqrt(vki^2 + vkr^2)   (reaktansi belitan boleh negatif)

    Belitan HV dari bus HV ke bintang (rating kV HV/kV HV), belitan MV dan LV dari bintang ke busnya (rating kV HV/kV
    bus). Tap hanya pada belitan HV (`tap_side="hv"`, tap di terminal); geser fasa MV dan LV pada belitannya.
    Vkr kosong pada salah satu pasangan: Vkr ketiga belitan kosong (nilai tipikal per belitan dari konverter).
    Kembalian: tiga `Winding` dengan vk dan vkr bertanda. `bm`: peta id bus -> Bus untuk bus HV, MV, dan LV.
    """
    star = f"{t.id}*"
    sn = (float(t.mva_hv), float(t.mva_mv), float(t.mva_lv))
    has_r = all(v is not None for v in (t.vkr_hm, t.vkr_ml, t.vkr_hl))
    vk_w, vkr_w, _ = winding_vk(t)

    kv_hv = float(bm[t.hv].kv)
    ends = {"hv": (t.hv, star), "mv": (star, t.mv), "lv": (star, t.lv)}
    shift = {"hv": None, "mv": t.shift_mv, "lv": t.shift_lv}
    out = []
    for k, side in enumerate(SIDES):
        a, b = ends[side]
        tap = (
            dict(tap_side="hv", tap_pos=t.tap_pos, tap_neutral=t.tap_neutral, tap_min=t.tap_min, tap_max=t.tap_max,
                 tap_step=t.tap_step)
            if side == "hv"
            else {}
        )
        out.append(
            Winding(
                f"{t.id}:{side}",
                f"{t.nm} ({side.upper()})",
                a,
                b,
                sn[k],
                vk_w[k],
                t.cod,
                vkr=vkr_w[k] if has_r else None,
                kv_hv=kv_hv,
                kv_lv=float(bm[getattr(t, side)].kv),
                shift=shift[side],
                **tap,
                trafo3=t.id,
                side=side,
            )
        )
    return tuple(out)


def reduce(net: Network, year: int) -> Reduced:
    """Model hitung pada tahun varian `year`. Model asli tidak diubah; elemen yang berubah adalah salinan.
    Model tanpa saklar dan trafo tiga belitan dikembalikan apa adanya (`reduce(net, y).net is net`)."""
    if not net.trafo3s and not net.switches:
        return Reduced(net)
    live = live_bus_ids(net, year)
    order = {b.id: i for i, b in enumerate(net.buses)}

    # union-find: akar adalah anggota dengan urutan model terkecil
    par: dict = {}

    def find(x: str) -> str:
        par.setdefault(x, x)
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x

    joining = []  # saklar bus-bus yang ikut menggabung
    for s in closed_bus_switches(net, year):
        if s.a == s.b or s.a not in live or s.b not in live:  # saklar ke dirinya sendiri: diabaikan
            continue
        joining.append(s)
        ra, rb = find(s.a), find(s.b)
        if ra != rb:
            lo, hi = (ra, rb) if order[ra] < order[rb] else (rb, ra)
            par[hi] = lo
    members: dict = {}
    for b in net.buses:
        if b.id in par:
            members.setdefault(find(b.id), []).append(b.id)
    members = {r: ids for r, ids in members.items() if len(ids) > 1}
    alias = {m: r for r, ids in members.items() for m in ids if m != r}

    def at(bus_id):
        return alias.get(bus_id, bus_id)

    bm = net.bus_map()
    buses = []
    for b in net.buses:
        if b.id in alias:
            continue
        if b.id in members:
            tp = min((bm[m].tp for m in members[b.id]), key=lambda x: _TYPE_RANK.get(x, 2))
            b = replace(b, tp=tp) if tp != b.tp else b
        buses.append(b)

    opened_ends = open_branch_ends(net, year)
    opened: list = []
    excluded: dict = {}
    group_switches: dict = {}  # id bus wakil -> id saklar bus-bus yang menggabung kelompoknya
    for s in joining:
        group_switches.setdefault(find(s.a), []).append(s.id)

    def opening(e) -> list:
        return [s.id for s in net.switches if s.cod <= year and s.et == "bc" and not s.closed and s.b == e.id
                and s.a in (e.a, e.b)]

    def branches(kind: str, items: list) -> list:
        out = []
        for e in items:
            if branch_opened(e, opened_ends):
                if e.cod <= year:
                    opened.append((kind, e.id))
                    excluded[f"{kind}:{e.id}"] = f"dikeluarkan dari perhitungan oleh saklar {', '.join(opening(e))} yang terbuka"
                continue
            a, b = at(e.a), at(e.b)
            if a == b and e.a != e.b:  # kedua ujung tergabung: loop diri
                if e.cod <= year:
                    ids = ", ".join(group_switches.get(a, ()))
                    excluded[f"{kind}:{e.id}"] = f"tidak dihitung karena kedua ujungnya tergabung oleh saklar {ids} yang tertutup"
                continue
            changes = {k: v for k, v in (("a", a), ("b", b)) if v != getattr(e, k)}
            ctrl = getattr(e, "ctrl_bus", None)
            if ctrl is not None and at(ctrl) != ctrl:
                changes["ctrl_bus"] = at(ctrl)
            out.append(replace(e, **changes) if changes else e)
        return out

    lines = branches("line", net.lines)
    trafos = branches("trafo", net.trafos)

    def moved(items: list) -> list:
        return [replace(e, bus=at(e.bus)) if e.bus in alias else e for e in items]

    stars: set = set()
    windings: dict = {}
    for t in net.trafo3s:
        # bus berulang atau data tidak lengkap (keduanya PF01): tidak dipecah
        if not trafo3_connects(t, year, live) or len({t.hv, t.mv, t.lv}) < 3 or not complete(t):
            continue
        tt = replace(t, hv=at(t.hv), mv=at(t.mv), lv=at(t.lv))
        star = Bus(f"{t.id}*", f"{t.nm} (bintang)", bm[t.hv].kv, "PQ", t.cod)
        buses.append(star)
        stars.add(star.id)
        for w, side in zip(trafo3_windings(tt, bm), SIDES):
            trafos.append(w)
            windings[w.id] = (t.id, side)

    out = copy.copy(net)
    out.buses, out.lines, out.trafos = buses, lines, trafos
    out.gens, out.loads, out.caps = moved(net.gens), moved(net.loads), moved(net.caps)
    out.trafo3s, out.switches = [], []
    return Reduced(out, alias, members, stars, windings, opened, excluded)

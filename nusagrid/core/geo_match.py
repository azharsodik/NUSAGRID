"""Pencocokan fitur berkas geografis (KML, KMZ, GeoJSON) dengan GI dan saluran model.

`build_import_plan` menyusun `GeoImportPlan` tanpa mengubah model; `Document.apply_geo_import` menerapkannya
sebagai satu langkah riwayat. Tanpa Qt dan tanpa pandapower.

Aturan (spesifikasi §9.1, §14.4–§14.6):
- Point dicocokkan lewat nama ternormalkan (`norm_name`: tegangan di depan atau di belakang nama diabaikan) dengan
  kode GI, nama GI di `SITE`, nama bus GI itu, dan kode busnya.
- LineString dicocokkan lewat ID saluran (tanpa membedakan huruf besar-kecil); bila tidak cocok, lewat pasangan
  nama GI ujung dari properti `dari`/`ke` atau `from`/`to`, atau dari nama fitur yang dipisah " - ", " – ", " — ",
  " ke ", atau " to " (awalan SUTT/SUTET/SKTT/SKTM dan tegangannya dibuang dulu). Pasangan GI memberi rute yang
  sama ke semua salurannya (beberapa sirkuit).
- Arah LineString dari GI ujung yang berkoordinat; bila keduanya belum berkoordinat, dari urutan pasangan GI (nama
  fitur atau `dari`/`ke`), dan tanpa urutan itu LineString dianggap dari ujung a ke ujung b saluran.
- Rencana hanya memuat perubahan: GI yang koordinatnya bergeser lebih dari 1 m dan saluran yang titik beloknya
  berbeda. Penghitung cocok tetap menghitung semua yang cocok, sehingga mengimpor ulang berkas ekspor sendiri
  memberi penghitung > 0 dan rencana kosong.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from ..fmt import code
from .constants import SITE
from .geo import haversine_km, normalize_geo
from .route import site_coords

ENDPOINT_M = 50.0   # titik ujung LineString sedekat ini dengan GI ujungnya dibuang
SAME_M = 1.0        # selisih koordinat sampai sejauh ini dianggap sama
_LIST_MAX = 20      # nama paling banyak per baris ringkasan

_PREFIX = re.compile(r"^(?:gardu induk|gitet|gi)\b\.?\s*")
_KV = r"\(?\s*\d+(?:[.,]\d+)?(?:\s*/\s*\d+(?:[.,]\d+)?)?\s*kv\b\s*\)?"   # 150 kV, 150/20 kV, (150 kV)
_KV_PREFIX = re.compile(r"^" + _KV + r"\s*")
_KV_SUFFIX = re.compile(r"\s*" + _KV + r"$")
_LINE_PREFIX = re.compile(r"^\s*(?:sutet|sutt|sktt|sktm)\b\.?\s*(?:" + _KV + r")?\s*", re.IGNORECASE)
_PAIR_SEP = re.compile(r"\s+(?:-|–|—|ke|to)\s+", re.IGNORECASE)
_PAIR_PROPS = (("dari", "ke"), ("from", "to"))


def norm_name(s: str) -> str:
    """Nama untuk dicocokkan: bentuk Unicode NFKC, huruf kecil, spasi diringkas, tanpa awalan GI/GITET/Gardu Induk
    dan tanpa tegangan di depan atau di belakang nama ("150 kV", "150/20 kV", "(150 kV)"). Nama yang hanya berisi
    tegangan tidak dikosongkan, agar tidak cocok dengan GI lain."""
    s = " ".join(unicodedata.normalize("NFKC", str(s or "")).lower().split())
    s = _PREFIX.sub("", s)
    bare = _KV_SUFFIX.sub("", _KV_PREFIX.sub("", s))
    return (bare or s).strip()


@dataclass
class GeoImportPlan:
    sites: dict = field(default_factory=dict)          # {site: (lat, lon)} koordinat baru, termasuk dari ujung rute
    routes: dict = field(default_factory=dict)         # {id saluran: titik belok}; () = garis lurus
    site_matches: int = 0                              # GI yang cocok dengan Point dan diterapkan (berubah atau tidak)
    line_matches: int = 0                              # LineString yang diterapkan
    circuits: int = 0                                  # saluran yang mendapat rute
    overwritten_sites: list = field(default_factory=list)   # kode GI
    overwritten_lines: list = field(default_factory=list)   # ID saluran
    filled_from_route: list = field(default_factory=list)   # kode GI
    unmatched: list = field(default_factory=list)      # nama fitur
    ambiguous: list = field(default_factory=list)
    duplicates: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def is_empty(self) -> bool:
        """True bila penerapan tidak mengubah apa pun."""
        return not self.sites and not self.routes

    def summary_lines(self) -> list:
        out = [f"{self.site_matches} GI cocok, {len(self.overwritten_sites)} akan ditimpa.",
               f"{self.line_matches} rute cocok untuk {self.circuits} saluran."]
        if self.overwritten_lines:
            # tambahan di luar brief: "ditimpa" juga berlaku untuk rute (Keputusan 4), jadi jumlahnya ditampilkan
            out.append(f"Rute yang akan ditimpa ({len(self.overwritten_lines)}): {_names(self.overwritten_lines)}.")
        if self.filled_from_route:
            out.append(f"Koordinat GI diisi dari ujung rute: {_names(self.filled_from_route)}.")
        for label, names in (("Tidak cocok", self.unmatched), ("Ambigu", self.ambiguous),
                             ("Ganda", self.duplicates)):
            if names:
                out.append(f"{label} ({len(names)}): {_names(names)}.")
        return out


def _names(names: list) -> str:
    head = ", ".join(names[:_LIST_MAX])
    rest = len(names) - _LIST_MAX
    return f"{head}, dan {rest} lainnya" if rest > 0 else head


def _label(f) -> str:
    return f.name or "(tanpa nama)"


def _add_once(lst: list, item) -> None:
    if item not in lst:
        lst.append(item)


def _dist_m(p, q) -> float:
    return haversine_km(p[0], p[1], q[0], q[1]) * 1000.0


def _valid(coords) -> bool:
    try:
        return bool(coords) and all(-90.0 <= float(la) <= 90.0 and -180.0 <= float(lo) <= 180.0
                                    for la, lo in coords)
    except (TypeError, ValueError):
        return False


def _name_index(net) -> dict:
    """{nama ternormalkan: {site, ...}} dari kode bus, kode GI, kunci GI, nama GI di SITE, dan nama bus."""
    idx: dict = {}

    def put(name, site):
        n = norm_name(name)
        if n:
            idx.setdefault(n, set()).add(site)

    for b in net.buses:
        if not b.site:
            continue
        put(b.id, b.site)   # ekspor NUSAGRID menulis dari/ke sebagai kode bus
        put(code(b.site), b.site)
        put(b.site, b.site)
        if b.site in SITE:
            put(SITE[b.site]["n"], b.site)
        put(b.nm, b.site)
    return idx


def _lookup(idx: dict, name: str):
    """-> (site atau None, ambigu?)."""
    sites = idx.get(norm_name(name), set())
    if len(sites) == 1:
        return next(iter(sites)), False
    return None, len(sites) > 1


def _prop_pair(f):
    """Nama GI ujung dari properti `dari`/`ke` atau `from`/`to`; None bila tidak ada."""
    props = {str(k).lower(): v for k, v in (f.props or {}).items()}
    for ka, kb in _PAIR_PROPS:
        a, b = props.get(ka), props.get(kb)
        if a and b and str(a).strip() and str(b).strip():
            return str(a), str(b)
    return None


def _pair_names(f):
    pair = _prop_pair(f)
    if pair is not None:
        return pair
    parts = _PAIR_SEP.split(_LINE_PREFIX.sub("", f.name or ""))
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0], parts[1]
    return None


def build_import_plan(net, feats, warnings=()) -> GeoImportPlan:
    """Cocokkan fitur dengan GI dan saluran `net` lalu susun rencana impor. `net` tidak diubah."""
    plan = GeoImportPlan(warnings=list(warnings))
    idx = _name_index(net)
    model = site_coords(net)
    bus_map = net.bus_map()

    points, lines = [], []
    for f in feats:
        if not _valid(f.coords):
            plan.warnings.append(f"{_label(f)}: koordinat tidak sah, dilewati.")
            continue
        (points if f.kind == "point" else lines if f.kind == "line" else []).append(f)

    # 1. Point: per GI, kandidat koordinat
    cand: dict = {}   # site -> [(coord, label)]
    for f in points:
        site, amb = _lookup(idx, f.name)
        if amb:
            _add_once(plan.ambiguous, _label(f))
        elif site is None:
            plan.unmatched.append(_label(f))
        else:
            cand.setdefault(site, []).append((normalize_geo(*f.coords[0]), _label(f)))

    coords = dict(model)
    for site, items in cand.items():
        first = items[0][0]
        if any(_dist_m(first, c) > SAME_M for c, _ in items[1:]):
            for _, lab in items:
                _add_once(plan.duplicates, lab)
            continue
        plan.site_matches += 1
        old = model.get(site)
        if old is None or _dist_m(old, first) > SAME_M:
            plan.sites[site] = first
            coords[site] = first
            if old is not None:
                plan.overwritten_sites.append(code(site))
    plan.overwritten_sites.sort()

    # 2. LineString: target saluran per fitur
    by_id = {l.id.lower(): l for l in net.lines}
    by_pair: dict = {}   # frozenset({GI a, GI b}) -> [saluran] dalam urutan net.lines
    for l in net.lines:
        if l.a in bus_map and l.b in bus_map:
            by_pair.setdefault(frozenset((bus_map[l.a].site, bus_map[l.b].site)), []).append(l)
    targets = []   # (fitur, titik ternormalkan, [saluran], (GI awal, GI akhir) LineString atau None)
    for f in lines:
        found, order = None, None
        for key in (f.name, (f.props or {}).get("kode"), (f.props or {}).get("id")):
            if key is not None and str(key).strip().lower() in by_id:
                found = [by_id[str(key).strip().lower()]]
                break
        if found is not None:
            pair = _prop_pair(f)
            if pair is not None:
                (sa, amb_a), (sb, amb_b) = _lookup(idx, pair[0]), _lookup(idx, pair[1])
                if not amb_a and not amb_b and sa is not None and sb is not None and sa != sb:
                    order = (sa, sb)
        else:
            pair = _pair_names(f)
            if pair is None:
                plan.unmatched.append(_label(f))
                continue
            (sa, amb_a), (sb, amb_b) = _lookup(idx, pair[0]), _lookup(idx, pair[1])
            if amb_a or amb_b:
                _add_once(plan.ambiguous, _label(f))
                continue
            if sa is None or sb is None or sa == sb:
                plan.unmatched.append(_label(f))
                continue
            found = by_pair.get(frozenset((sa, sb)), [])
            if not found:
                plan.unmatched.append(_label(f))
                continue
            order = (sa, sb)
        targets.append((f, tuple(normalize_geo(*p) for p in f.coords), found, order))

    # 3. Ganda: saluran yang diberi lebih dari satu geometri berbeda
    claims: dict = {}   # id saluran -> [indeks target]
    for i, (_, pts, found, _) in enumerate(targets):
        for l in found:
            claims.setdefault(l.id, []).append(i)
    conflicted, redundant = set(), set()
    for ids in claims.values():
        if any(targets[j][1] != targets[ids[0]][1] for j in ids[1:]):
            conflicted.update(ids)
    for i, (_, pts, found, _) in enumerate(targets):
        if i not in conflicted and all(claims[l.id][0] != i for l in found):
            redundant.add(i)   # semua salurannya sudah diberi geometri yang sama oleh fitur sebelumnya
    for i in sorted(conflicted):
        _add_once(plan.duplicates, _label(targets[i][0]))

    # 4. Rute per saluran
    routed: set = set()
    for i, (f, pts, found, order) in enumerate(targets):
        if i in conflicted or i in redundant:
            continue
        applied = False
        for l in found:
            if l.id in routed:
                continue   # sudah diberi geometri yang sama oleh fitur sebelumnya: setiap saluran diproses sekali
            routed.add(l.id)
            a, b = bus_map.get(l.a), bus_map.get(l.b)
            if a is None or b is None or a.site == b.site:
                plan.warnings.append(f"{l.id}: kedua ujung saluran di GI yang sama atau bus tidak ada, rute dilewati.")
                continue
            route = _route_for(plan, coords, a.site, b.site, pts, order)
            applied = True
            plan.circuits += 1
            old = l.route or ()
            if route != old:
                plan.routes[l.id] = route
                if old:
                    _add_once(plan.overwritten_lines, l.id)
        if applied:
            plan.line_matches += 1
    return plan


def _route_for(plan: GeoImportPlan, coords: dict, sa: str, sb: str, pts: tuple, order=None) -> tuple:
    """Titik belok dari GI a ke GI b. GI ujung tanpa koordinat diisi dari ujung LineString (dicatat di rencana).

    Arah LineString ditentukan dari GI ujung yang berkoordinat. Bila keduanya belum berkoordinat, dipakai `order`
    (GI awal, GI akhir) dari pasangan nama atau `dari`/`ke`; tanpa `order` LineString dianggap dari a ke b."""
    pa, pb = coords.get(sa), coords.get(sb)
    first, last = pts[0], pts[-1]
    if pa is not None and pb is not None:
        rev = _dist_m(first, pb) < _dist_m(first, pa)
    elif pa is not None:
        rev = _dist_m(last, pa) < _dist_m(first, pa)
    elif pb is not None:
        rev = _dist_m(first, pb) < _dist_m(last, pb)
    else:
        rev = order is not None and order[0] == sb
    if rev:
        pts = pts[::-1]
    for site, end in ((sa, pts[0]), (sb, pts[-1])):
        if coords.get(site) is None:
            coords[site] = end
            plan.sites[site] = end
            plan.filled_from_route.append(code(site))
    pa, pb = coords[sa], coords[sb]
    start, stop = 0, len(pts)
    if _dist_m(pts[0], pa) < ENDPOINT_M:
        start = 1
    if stop > start and _dist_m(pts[-1], pb) < ENDPOINT_M:
        stop -= 1
    return tuple(pts[start:stop])

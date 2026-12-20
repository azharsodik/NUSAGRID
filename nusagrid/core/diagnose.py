"""Pemeriksa model cerdas: detektor kesalahan data DG01 sampai DG10, DG12 (panjang saluran lawan rute di peta), dan ambang angkanya.

Detektor hanya membaca model dan mengusulkan Patch; model berubah hanya lewat Document.apply_patches.
Setiap temuan membawa keyakinan ("tinggi", "sedang", "rendah"), kalimat bukti, dan kunci "Abaikan".

Urutan: detektor akar (DG06 untuk kV bus, DG01, DG09) lebih dulu, lalu turunannya. Temuan turunan yang elemennya sudah
dijelaskan temuan akar (kolom `explains`) dibuang, supaya satu kesalahan tampil sekali.

Detektor topologi dan suara (DG01, DG02, DG03, DG07, serta DG09 rating-lawan-bus) hanya melihat elemen yang beroperasi
pada tahun varian. Pemeriksaan lokal satu elemen (DG04, DG05, DG06, DG08, DG09 rating tertukar, DG10) berjalan pada
semua elemen, termasuk yang baru beroperasi kemudian, supaya kesalahan pada elemen rencana tetap terlihat. Ketetanggaan
dihitung sekali per panggilan (lihat _Ctx), sehingga diagnose() linear terhadap ukuran model.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from typing import Optional

from ..fmt import code, kv_text, same_kv
from ..fmt import fm as _fm
from .model import Network, Trafo, in_service, next_id, pos
from .patch import Op, Patch
from .route import line_route_km, site_coords
from .plausible import conductors_for_kv, lib_conductor, LIBRARY, mva_at, range_for
from .validate import Issue

fm = lru_cache(maxsize=8192)(_fm)  # fungsi murni; nilai kisaran dan beban yang sama berulang pada model besar

HIGH, MEDIUM, LOW = "tinggi", "sedang", "rendah"
TYPICAL_MVA = 60.0  # MVA trafo usulan bila saluran tanpa rating dan tidak ada trafo sepasangan di model
TYPICAL_VK = 12.5  # Vk (%) trafo usulan bila tidak ada trafo sepasangan di model


@dataclass(frozen=True)
class Thresholds:
    """Ambang angka semua detektor, di satu tempat supaya mudah disetel."""

    param_dev: float = 0.25  # DG05
    param_match: float = 0.05  # DG05
    len_min_ratio: float = 0.95  # DG07
    len_max_ratio: float = 2.5  # DG07
    len_suggest: float = 1.15  # DG07
    route_dev: float = 0.10  # DG12: selisih panjang saluran terhadap panjang rute
    rate_ratio: float = 2.0  # DG08
    vk_min: float = 4.0  # DG10
    vk_max: float = 20.0  # DG10
    kv_rating_tol: float = 0.10  # DG09, juga suara trafo pada DG01
    scale_factors: tuple = (1e3, 1e-3, 1e2, 1e-2)  # DG06


def _sev(confidence: str) -> str:
    return "info" if confidence == LOW else "caution"


def _val(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return f"{v:g}" if isinstance(v, float) else str(v)


def ignore_key(rule: str, kind: str, ident: str, field: str, value) -> str:
    """Kunci "Abaikan": kode temuan, elemen, dan nilai kolom yang diperiksa (spec §13.2)."""
    return f"{rule}|{kind}|{ident}|{field}={_val(value)}"


def _near(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol * max(abs(a), abs(b))


def _kv_ok(v) -> bool:
    return pos(v)


def _num_kv(b) -> float:
    return float(b.kv) if _kv_ok(b.kv) else 0.0


class _Ctx:
    """Data turunan satu kali per pemeriksaan: elemen beroperasi, ketetanggaan, dan cache suara kV."""

    def __init__(self, net: Network, year: int, th: Thresholds):
        self.net, self.year, self.th = net, year, th
        self.bm = {b.id: b for b in net.buses if in_service(b, year)}
        bm = self.bm
        self.lines = [l for l in net.lines if in_service(l, year) and l.a in bm and l.b in bm]
        self.trafos = [t for t in net.trafos if in_service(t, year) and t.a in bm and t.b in bm]
        # semua elemen tanpa melihat tahun, untuk pemeriksaan lokal satu elemen
        self.ab = ab = {b.id: b for b in net.buses}
        self.all_lines = [l for l in net.lines if l.a in ab and l.b in ab]
        self.all_trafos = [t for t in net.trafos if t.a in ab and t.b in ab]
        self.adj_l: dict = defaultdict(list)
        self.adj_t: dict = defaultdict(list)
        for l in self.lines:
            if l.a != l.b:
                self.adj_l[l.a].append(l)
                self.adj_l[l.b].append(l)
        for t in self.trafos:
            if t.a != t.b:
                self.adj_t[t.a].append(t)
                self.adj_t[t.b].append(t)
        # saklar bus-bus beroperasi (terbuka atau tertutup): kedua busnya setegangan, jadi memberi suara kV
        self.adj_s: dict = defaultdict(list)
        for s in net.switches:
            if s.et == "bb" and s.cod <= year and s.a in bm and s.b in bm and s.a != s.b:
                self.adj_s[s.a].append(s)
                self.adj_s[s.b].append(s)
        self._votes: dict = {}
        self._dg01: dict = {}
        self._tally: dict = {}
        self._pairs: Optional[dict] = None
        self.kv_doubt: set = set()  # id saluran yang kV-nya atau kolomnya sudah dipersoalkan (DG01/02/03/06); detektor konduktor melewatinya
        self.bad_kv: set = set()  # id bus yang kV-nya salah skala (DG06): tidak memberi suara dan tidak diperiksa DG01
        self._ranges: dict = {}
        self._conflict: dict = {}
        self._all_adj: Optional[dict] = None
        self.cond_doubt: set = set()  # saluran yang konduktornya diduga tertukar (DG05); DG08 melewatinya
        self.scaled: set = set()  # (jenis, id, kolom) yang sudah dilaporkan DG06; DG07 dan DG10 tidak menampilkannya ganda
        self._coords: Optional[dict] = None
        self._route_km: dict = {}

    def route_km(self, l) -> Optional[float]:
        """Panjang rute (km) saluran berute yang dapat dinilai DG12 (kedua ujung berkoordinat, bukan ekuivalen), atau None.
        Koordinat GI dihitung sekali per pemeriksaan, dan hanya bila ada saluran berute."""
        if not l.route or l.eq:
            return None
        if l.id not in self._route_km:
            if self._coords is None:
                self._coords = site_coords(self.net)
            self._route_km[l.id] = line_route_km(l, self.ab, self._coords)
        return self._route_km[l.id]

    def planned_kv_doubt(self) -> set:
        """Saluran yang belum beroperasi dan kV-nya tidak sama dengan kV salah satu bus ujungnya. DG02/DG03 tidak
        memeriksanya pada tahun ini, jadi kolom yang kisarannya bergantung pada kV saluran tidak dipercaya."""
        live = {l.id for l in self.lines}
        out = set()
        for l in self.all_lines:
            if l.id in live or not _kv_ok(l.kv):
                continue
            if any(_kv_ok(X.kv) and not same_kv(X.kv, l.kv) for X in (self.ab[l.a], self.ab[l.b])):
                out.add(l.id)
        return out

    def kv_unknown(self, bid: str) -> bool:
        """kV bus tidak dipercaya: kosong, salah skala (DG06), atau dipersoalkan DG01 (keyakinan apa pun)."""
        b = self.ab.get(bid)
        return b is None or not _kv_ok(b.kv) or bid in self.bad_kv or self.dg01(bid) is not None

    def kv_conflict(self, bid: str) -> bool:
        """kV bus bertentangan dengan cabang yang tersambung, termasuk cabang rencana. Dipakai untuk bus yang tidak bisa
        diperiksa silang DG01 (bus rencana atau tanpa cabang beroperasi): kelas kisarannya tidak dipercaya."""
        if bid not in self._conflict:
            B = self.ab[bid]
            tol = self.th.kv_rating_tol
            if self._all_adj is None:  # ketetanggaan semua cabang tanpa melihat tahun, dibuat sekali bila dibutuhkan
                self._all_adj = defaultdict(list)
                for e in self.all_lines + self.all_trafos:
                    if e.a != e.b:
                        self._all_adj[e.a].append(e)
                        self._all_adj[e.b].append(e)
            bad = False
            for e in self._all_adj.get(bid, ()):
                if isinstance(e, Trafo):
                    bad = _kv_ok(e.kv_hv) and _kv_ok(e.kv_lv) and not (_near(B.kv, e.kv_hv, tol) or _near(B.kv, e.kv_lv, tol))
                else:
                    bad = _kv_ok(e.kv) and not same_kv(e.kv, B.kv)
                if bad:
                    break
            self._conflict[bid] = bad
        return self._conflict[bid]

    def kv_usable(self, bid: str) -> bool:
        """kV bus boleh dipakai memilih kelas kisaran: tidak dipersoalkan, dan bila bertentangan dengan suatu cabang
        (termasuk cabang rencana), cabang beroperasi tetap mendukungnya. Usulan tinggi masih harus lolos supported()."""
        return not self.kv_unknown(bid) and (not self.kv_conflict(bid) or self.supported(bid))

    def range(self, kind: str, field: str, kv: float):
        """range_for dengan cache: kisaran hanya bergantung pada kelas tegangan, dan modelnya sering ribuan elemen."""
        k = (kind, field, kv)
        if k not in self._ranges:
            self._ranges[k] = range_for(kind, field, kv)
        return self._ranges[k]

    # suara kV untuk satu bus
    def votes(self, bid: str) -> list:
        """Daftar (kV, catatan, sumber) untuk bus bid; sumber = id cabang yang memberi suara.

        Catatan baru dijadikan kalimat (_say) bila dibutuhkan temuan, supaya pemeriksaan tetap cepat."""
        if bid in self._votes:
            return self._votes[bid]
        out: list = []
        B = self.bm.get(bid)
        if B is not None:
            for l in self.adj_l.get(bid, ()):
                o = self.bm[l.b if l.a == bid else l.a]
                if _kv_ok(l.kv):
                    out.append((l.kv, ("line", l), l.id))
                if _kv_ok(o.kv) and o.id not in self.bad_kv:
                    out.append((o.kv, ("bus", o, l), l.id))
            tol = self.th.kv_rating_tol
            for t in self.adj_t.get(bid, ()):
                o = self.bm[t.b if t.a == bid else t.a]
                hv, lv = t.kv_hv, t.kv_lv
                if not (_kv_ok(hv) and _kv_ok(lv) and _kv_ok(o.kv)) or o.id in self.bad_kv:
                    continue  # trafo tanpa rating tidak memberi suara
                m_hv, m_lv = _near(o.kv, hv, tol), _near(o.kv, lv, tol)
                if m_hv == m_lv:
                    continue  # pasangan tidak jelas
                r = lv if m_hv else hv
                v = B.kv if _kv_ok(B.kv) and _near(r, B.kv, tol) else r
                out.append((v, ("trafo", t, o, r), t.id))
            for s in self.adj_s.get(bid, ()):
                o = self.bm[s.b if s.a == bid else s.a]
                if _kv_ok(o.kv) and o.id not in self.bad_kv:
                    out.append((o.kv, ("switch", s, o), s.id))
        self._votes[bid] = out
        return out

    def tally(self, bid: str, exclude: str = "") -> list:
        """Suara dikelompokkan per nilai kV: [(kV, [catatan], {sumber})], urut suara terbanyak lebih dulu."""
        if not exclude and bid in self._tally:
            return self._tally[bid]
        groups: list = []
        for kv, s, src in self.votes(bid):
            if src == exclude:
                continue
            for g in groups:
                if same_kv(g[0], kv):
                    g[1].append(s)
                    g[2].add(src)
                    break
            else:
                groups.append((kv, [s], {src}))
        groups.sort(key=lambda g: -len(g[1]))  # sort stabil: urutan kemunculan untuk jumlah sama
        if not exclude:
            self._tally[bid] = groups
        return groups

    def supported(self, bid: str, exclude: str = "") -> bool:
        """Bus didukung tetangganya: di luar cabang `exclude`, suara terbanyak tegas menunjuk kV bus itu."""
        B = self.bm.get(bid)
        if B is None or not _kv_ok(B.kv) or bid in self.bad_kv:
            return False
        g = self.tally(bid, exclude)
        if not g or not same_kv(g[0][0], B.kv):
            return False
        return len(g) == 1 or len(g[0][1]) > len(g[1][1])

    def dg01(self, bid: str) -> Optional[tuple]:
        """(M, keyakinan, kelompok M, kelompok B.kv atau None, semua kelompok) atau None bila tidak ada temuan."""
        if bid in self._dg01:
            return self._dg01[bid]
        res = None
        B = self.bm.get(bid)
        if B is not None and _kv_ok(B.kv) and bid not in self.bad_kv:
            groups = self.tally(bid)
            own = next((g for g in groups if same_kv(g[0], B.kv)), None)
            others = [g for g in groups if not same_kv(g[0], B.kv)]
            if others:
                gm = others[0]
                # Keyakinan diputuskan dari jumlah cabang berbeda, bukan jumlah suara: satu saluran memberi
                # dua suara (kV-nya dan kV bus ujung lain), sedangkan trafo berating hanya satu. Jumlah suara
                # hanya untuk teks bukti dan sebagai syarat tambahan.
                n_m, n_b = len(gm[1]), len(own[1]) if own else 0
                c_m, c_b = len(gm[2]), len(own[2]) if own else 0
                tie = len(others) > 1 and len(others[1][2]) == c_m  # dua kemungkinan sama kuat
                conf = None
                if n_m > n_b and c_m >= 2 and not tie:
                    if c_b == 0:
                        conf = HIGH
                    elif c_m > 2 * c_b:
                        # bukti bertentangan: M harus menang lebih dari dua banding satu dalam cabang
                        conf = MEDIUM
                elif n_m > n_b and c_b == 0:
                    # satu cabang saja, atau dua kemungkinan sama kuat: satu sumber bukti
                    conf = LOW
                if conf:
                    res = (gm[0], conf, gm, own, groups)
        self._dg01[bid] = res
        return res

    # trafo lain di model menurut pasangan kV busnya
    def trafo_like(self, hi: float, lo: float) -> list:
        if self._pairs is None:
            self._pairs = defaultdict(list)
            for t in self.trafos:
                A, B = self.bm[t.a], self.bm[t.b]
                if _kv_ok(A.kv) and _kv_ok(B.kv) and pos(t.mva) and pos(t.vk):
                    self._pairs[_pair_key(A.kv, B.kv)].append(t)
        return self._pairs.get(_pair_key(hi, lo), [])


def _say(note: tuple) -> str:
    """Kalimat bukti untuk satu catatan suara."""
    if note[0] == "line":
        l = note[1]
        return f"Saluran {l.id} bertegangan {kv_text(l.kv)} kV"
    if note[0] == "bus":
        o, l = note[1], note[2]
        return f"Bus {code(o.id)} di ujung lain {l.id} bertegangan {kv_text(o.kv)} kV"
    if note[0] == "switch":
        s, o = note[1], note[2]
        return f"Bus {code(o.id)} di seberang saklar {s.id} bertegangan {kv_text(o.kv)} kV"
    t, o, r = note[1], note[2], note[3]
    return (
        f"Trafo {t.id} berating {kv_text(t.kv_hv)}/{kv_text(t.kv_lv)} kV dan bus {code(o.id)} "
        f"{kv_text(o.kv)} kV, jadi sisi ini {kv_text(r)} kV"
    )


def _pair_key(a: float, b: float) -> tuple:
    return (round(max(a, b), 6), round(min(a, b), 6))


# perbaikan saluran yang juga dipakai V03 (Document.apply_fix)
def _effective_year(net: Network, line, year: int) -> int:
    """Tahun pemeriksaan untuk satu saluran: V03 juga melaporkan saluran rencana, jadi tahun dinaikkan sampai
    saluran dan kedua busnya beroperasi."""
    cods = [line.cod] + [b.cod for b in net.buses if b.id in (line.a, line.b)]
    return max([year] + cods)


def _line_kv_patch(ctx: _Ctx, line) -> Optional[Patch]:
    A, B = ctx.bm.get(line.a), ctx.bm.get(line.b)
    if A is None or B is None or not (_kv_ok(line.kv) and _kv_ok(A.kv) and _kv_ok(B.kv)):
        return None
    ops = []
    for X in (A, B):
        if same_kv(X.kv, line.kv):
            continue
        f = ctx.dg01(X.id)
        if f and f[1] in (HIGH, MEDIUM) and same_kv(f[0], line.kv):
            ops.append(Op("set", "bus", X.id, "kv", X.kv, f[0]))
    if ops:
        names = " dan ".join(code(op.id) for op in ops)
        return Patch(f"Ubah tegangan bus {names} menjadi {kv_text(ops[0].new)} kV", tuple(ops))
    if same_kv(A.kv, B.kv) and not same_kv(line.kv, A.kv):
        return Patch(
            f"Ubah tegangan saluran {line.id} menjadi {kv_text(A.kv)} kV",
            (Op("set", "line", line.id, "kv", line.kv, A.kv),),
        )
    return None


def _trafo_plan(ctx: _Ctx, line) -> tuple:
    """(Patch, keyakinan, bukti) untuk mengganti saluran dengan trafo."""
    A, B = ctx.net.bus(line.a), ctx.net.bus(line.b)
    hi, lo = (A, B) if _num_kv(A) >= _num_kv(B) else (B, A)
    like = ctx.trafo_like(_num_kv(hi), _num_kv(lo)) if _kv_ok(hi.kv) and _kv_ok(lo.kv) else []
    if like:
        counts: dict = {}
        for t in like:
            counts.setdefault((t.mva, t.vk), []).append(t)
        (mva, vk), ts = max(counts.items(), key=lambda kv: len(kv[1]))  # jumlah sama: yang pertama
        conf = MEDIUM
        ev = (
            f"MVA {fm(mva, 0)} dan Vk {fm(vk, 1)} % diambil dari trafo {', '.join(t.id for t in ts)} "
            f"dengan pasangan {kv_text(hi.kv)}/{kv_text(lo.kv)} kV di model"
        )
    else:
        mva = float(line.rate) if pos(line.rate) else TYPICAL_MVA
        vk = TYPICAL_VK
        conf = LOW
        src = "rating saluran" if pos(line.rate) else "nilai tipikal"
        ev = (
            f"Tidak ada trafo {kv_text(hi.kv)}/{kv_text(lo.kv)} kV lain di model; MVA {fm(mva, 0)} dari {src} "
            f"dan Vk {fm(vk, 1)} % memakai nilai tipikal"
        )
    tid = next_id("T-", ctx.net.trafos)
    t = Trafo(tid, f"Trafo {code(hi.id)}/{code(lo.id)}", hi.id, lo.id, mva, vk, line.cod)
    patch = Patch(
        f"Ganti saluran {line.id} dengan trafo {tid}",
        (Op("del", "line", line.id, element=asdict(line)), Op("add", "trafo", tid, element=asdict(t))),
    )
    return patch, conf, ev


def kv_votes(net: Network, bus_id: str, year: int) -> dict:
    """Setiap nilai kV yang diusulkan untuk bus, dengan daftar kalimat buktinya."""
    ctx = _Ctx(net, year, Thresholds())
    return {kv: [_say(n) for n in notes] for kv, notes, _ in ctx.tally(bus_id)}


def line_kv_patch(net: Network, line, year: int) -> Optional[Patch]:
    """Perbaikan tegangan saluran yang mengubah pihak minoritas: bus yang ditandai DG01 dan mayoritasnya
    sama dengan kV saluran, atau kV saluran bila kedua busnya sama. None bila tidak ada usulan."""
    return _line_kv_patch(_Ctx(net, _effective_year(net, line, year), Thresholds()), line)


def line_to_trafo_patch(net: Network, line, year: int) -> Patch:
    """Ganti saluran dengan trafo; MVA dan Vk dari trafo lain sepasangan kV, atau nilai tipikal."""
    return _trafo_plan(_Ctx(net, _effective_year(net, line, year), Thresholds()), line)[0]


# detektor
def _dg01(ctx: _Ctx) -> list:
    out = []
    for B in ctx.bm.values():
        f = ctx.dg01(B.id)
        if not f:
            continue
        m, conf, gm, own, groups = f
        total = sum(len(g[1]) for g in groups)
        evidence = [_say(n) for n in gm[1]]
        for g in groups:
            if g is not gm:
                evidence += [f"Bertentangan: {_say(n)}" for n in g[1]]
        if conf == LOW and len(gm[2]) < 2:
            det = f"Hanya satu cabang memberi bukti {kv_text(m)} kV; periksa tegangan bus."
        elif conf == LOW:
            det = f"Bukti di sekitar bus tidak tegas; salah satunya menunjuk {kv_text(m)} kV."
        else:
            det = f"{len(gm[1])} dari {total} bukti di sekitar bus menunjuk {kv_text(m)} kV."
        explains = tuple(("line", l.id) for l in ctx.adj_l.get(B.id, ()) if _kv_ok(l.kv) and same_kv(l.kv, m))
        out.append(
            Issue(
                _sev(conf),
                "DG01",
                f"Bus {code(B.id)} tercatat {kv_text(B.kv)} kV, tetangganya {kv_text(m)} kV",
                det,
                "bus",
                B.id,
                confidence=conf,
                evidence=tuple(evidence),
                patch=Patch(
                    f"Ubah tegangan bus {code(B.id)} menjadi {kv_text(m)} kV",
                    (Op("set", "bus", B.id, "kv", B.kv, m),),
                ),
                explains=explains,
                ignore_key=ignore_key("DG01", "bus", B.id, "kv", B.kv),
            )
        )
    return out


def _support_text(ctx: _Ctx, X, line) -> str:
    g = ctx.tally(X.id, exclude=line.id)
    n = len(g[0][1]) if g else 0
    return f"Bus {code(X.id)} {kv_text(X.kv)} kV didukung {n} bukti dari cabang lain"


def _dg02(ctx: _Ctx) -> list:
    out = []
    for l in ctx.lines:
        A, B = ctx.bm[l.a], ctx.bm[l.b]
        if not (_kv_ok(l.kv) and _kv_ok(A.kv) and _kv_ok(B.kv)):
            continue
        if not same_kv(A.kv, B.kv) or same_kv(l.kv, A.kv):
            continue
        if ctx.dg01(A.id) or ctx.dg01(B.id):
            continue
        both = ctx.supported(A.id, l.id) and ctx.supported(B.id, l.id)
        conf = HIGH if both else MEDIUM
        ev = [f"Bus {code(A.id)} dan {code(B.id)} di kedua ujung sama-sama {kv_text(A.kv)} kV"]
        for X in (A, B):
            if ctx.supported(X.id, l.id):
                ev.append(_support_text(ctx, X, l))
            else:
                ev.append(f"Bus {code(X.id)} tidak punya cabang lain yang menguatkan {kv_text(X.kv)} kV")
        for q in ctx.adj_l.get(l.a, ()):
            if q is not l and {q.a, q.b} == {l.a, l.b} and _kv_ok(q.kv) and same_kv(q.kv, A.kv):
                ev.append(f"Saluran sejajar {q.id} di jalur yang sama bertegangan {kv_text(q.kv)} kV")
        out.append(
            Issue(
                _sev(conf),
                "DG02",
                f"Saluran {l.id} tercatat {kv_text(l.kv)} kV, kedua busnya {kv_text(A.kv)} kV",
                f"Kedua bus ujung sama-sama {kv_text(A.kv)} kV; tegangan saluran kemungkinan salah ketik.",
                "line",
                l.id,
                confidence=conf,
                evidence=tuple(ev),
                patch=Patch(
                    f"Ubah tegangan saluran {l.id} menjadi {kv_text(A.kv)} kV",
                    (Op("set", "line", l.id, "kv", l.kv, A.kv),),
                ),
                ignore_key=ignore_key("DG02", "line", l.id, "kv", l.kv),
            )
        )
    return out


def _dg03(ctx: _Ctx) -> list:
    out = []
    for l in ctx.lines:
        A, B = ctx.bm[l.a], ctx.bm[l.b]
        if not (_kv_ok(A.kv) and _kv_ok(B.kv)) or same_kv(A.kv, B.kv):
            continue
        if not (ctx.supported(A.id, l.id) and ctx.supported(B.id, l.id)):
            continue
        patch, conf, ev_trafo = _trafo_plan(ctx, l)
        ev = (_support_text(ctx, A, l), _support_text(ctx, B, l), ev_trafo)
        out.append(
            Issue(
                _sev(conf),
                "DG03",
                f"Saluran {l.id} menghubungkan {kv_text(A.kv)} kV dan {kv_text(B.kv)} kV",
                "Kedua bus didukung tetangganya; sambungan dua tegangan berbeda seharusnya trafo.",
                "line",
                l.id,
                confidence=conf,
                evidence=ev,
                patch=patch,
                ignore_key=ignore_key("DG03", "line", l.id, "kv_a/kv_b", f"{_val(A.kv)}/{_val(B.kv)}"),
            )
        )
    return out


# ---- detektor konduktor ----
def _cond_out_of_range(l) -> Optional[object]:
    """Konduktor pustaka saluran bila kV saluran di luar kisaran sahnya (kriteria DG04), selain itu None."""
    c = lib_conductor(l.cond)
    if c is None or not _kv_ok(l.kv) or c.kv_min <= l.kv <= c.kv_max:
        return None
    return c


def _cond_ops(l, c) -> tuple:
    """Op set cond, r, x, dan c ke nilai konduktor pustaka `c`; hanya kolom yang nilainya berubah."""
    ops = []
    for f, new in (("cond", c.id), ("r", c.r), ("x", c.x), ("c", c.c)):
        old = getattr(l, f)
        if new is not None and old != new:
            ops.append(Op("set", "line", l.id, f, old, new))
    return tuple(ops)


def _dg04(ctx: _Ctx) -> list:
    out = []
    usage: dict = {}  # kV -> urutan (konduktor, jumlah) saluran yang memakai konduktor sah di kV itu
    tol = ctx.th.param_match
    for l in ctx.all_lines:
        c = lib_conductor(l.cond)
        if c is not None and _kv_ok(l.kv) and c.kv_min <= l.kv <= c.kv_max:
            d = usage.setdefault(round(float(l.kv), 6), {})
            d[c.id] = d.get(c.id, 0) + 1
    for l in ctx.all_lines:
        bad = _cond_out_of_range(l)
        if bad is None or l.id in ctx.kv_doubt:
            continue
        valid = conductors_for_kv(l.kv)
        if not valid:
            continue  # tidak ada konduktor pustaka untuk kV ini: tidak ada usulan
        used = usage.get(round(float(l.kv), 6), {})
        # urutan pilihan: konduktor sah yang R dan X-nya cocok dengan saluran, lalu yang paling sering dipakai, lalu pustaka
        matches = [o for o in valid if _num(l.r) and _num(l.x) and _near(l.r, o.r, tol) and _near(l.x, o.x, tol)]
        if matches:
            new = max(matches, key=lambda o: used.get(o.id, 0))  # jumlah sama: urutan pustaka
            conf = MEDIUM
            ev = f"R dan X saluran cocok dengan {new.id} ({new.name}) dalam {fm(tol * 100, 0)} %, dan {new.id} sah pada {kv_text(l.kv)} kV"
        elif used:
            top = max(used.items(), key=lambda kv: kv[1])[0]  # jumlah sama: yang pertama muncul
            new, conf = lib_conductor(top), MEDIUM
            ev = f"{used[top]} saluran lain {kv_text(l.kv)} kV memakai {new.id} ({new.name})"
        else:
            new, conf = valid[0], LOW
            ev = f"Tidak ada saluran lain {kv_text(l.kv)} kV; {new.id} adalah konduktor pustaka pertama untuk kV ini"
        out.append(
            Issue(
                _sev(conf),
                "DG04",
                f"Saluran {l.id} memakai {bad.id} yang tidak sah pada {kv_text(l.kv)} kV",
                f"{bad.id} hanya sah pada {kv_text(bad.kv_min)} sampai {kv_text(bad.kv_max)} kV.",
                "line",
                l.id,
                confidence=conf,
                evidence=(
                    f"Saluran {l.id} bertegangan {kv_text(l.kv)} kV, di luar kisaran {bad.id} "
                    f"({kv_text(bad.kv_min)} sampai {kv_text(bad.kv_max)} kV)",
                    ev,
                ),
                patch=Patch(f"Ganti konduktor saluran {l.id} menjadi {new.id}", _cond_ops(l, new)),
                ignore_key=ignore_key("DG04", "line", l.id, "cond", l.cond),
            )
        )
    return out


def _dg05(ctx: _Ctx) -> list:
    out = []
    tol, dev = ctx.th.param_match, ctx.th.param_dev
    for l in ctx.all_lines:
        c = lib_conductor(l.cond)
        if c is None or l.id in ctx.kv_doubt or _cond_out_of_range(l) is not None:
            continue  # cond kosong atau tak dikenal dilewati; DG04 sudah menangani kV tak sah
        bad = []
        for f, lib in (("r", c.r), ("x", c.x), ("c", c.c)):
            v = getattr(l, f)
            if v is None or lib is None or lib == 0:
                continue
            if abs(v - lib) > dev * abs(lib):
                bad.append((f, v, lib))
        if not bad:
            continue
        f0, v0 = bad[0][0], bad[0][1]
        ev = [f"{f.upper()} saluran {fm(v, 4)} menyimpang {fm(abs(v - lib) / abs(lib) * 100, 0)} % dari {c.id} ({fm(lib, 4)})"
              for f, v, lib in bad]
        match = None
        if l.r is not None and l.x is not None:
            for o in LIBRARY:
                if o.id != c.id and _near(l.r, o.r, tol) and _near(l.x, o.x, tol):
                    if match is None or (_kv_ok(l.kv) and o.kv_min <= l.kv <= o.kv_max and not
                                         (match.kv_min <= l.kv <= match.kv_max)):
                        match = o  # utamakan yang sah pada kV saluran
        if match is not None:
            ctx.cond_doubt.add(l.id)
            ev.append(f"R dan X saluran cocok dengan {match.id} ({match.name}) dalam {fm(tol * 100, 0)} %")
            patch = Patch(f"Ganti konduktor saluran {l.id} menjadi {match.id}", (Op("set", "line", l.id, "cond", l.cond, match.id),))
        else:
            ev.append(f"Tidak ada konduktor pustaka lain yang cocok dengan R dan X saluran; nilai {c.id} dari pustaka dipakai")
            ev.append(f"Bila R dan X saluran sudah benar, kemungkinan kode konduktor {c.id} yang keliru; abaikan usulan ini dan ganti kodenya")
            ops = tuple(
                Op("set", "line", l.id, f, getattr(l, f), new)
                for f, new in (("r", c.r), ("x", c.x), ("c", c.c))
                if new is not None and getattr(l, f) != new
            )
            names = [o.field.upper() for o in ops]
            fields = ", ".join(names[:-1]) + " dan " + names[-1] if len(names) > 1 else names[0]
            patch = Patch(f"Isi {fields} saluran {l.id} dari pustaka {c.id}", ops)
        out.append(
            Issue(
                _sev(MEDIUM),
                "DG05",
                f"Parameter saluran {l.id} tidak cocok dengan konduktor {c.id}",
                f"{', '.join(f.upper() for f, _, _ in bad)} menyimpang lebih dari {fm(dev * 100, 0)} % dari pustaka {c.id}.",
                "line",
                l.id,
                confidence=MEDIUM,
                evidence=tuple(ev),
                patch=patch,
                ignore_key=ignore_key("DG05", "line", l.id, f0, v0),
            )
        )
    return out


def _dg08(ctx: _Ctx) -> list:
    out = []
    ratio = ctx.th.rate_ratio
    for l in ctx.all_lines:
        c = lib_conductor(l.cond)
        if (c is None or l.id in ctx.kv_doubt or l.id in ctx.cond_doubt or not _kv_ok(l.kv) or not pos(l.rate)
                or _cond_out_of_range(l) is not None):
            continue
        cap = mva_at(c, l.kv)
        q = l.rate / cap
        if 1 / ratio <= q <= ratio:
            continue
        # salah satuan lebih mungkin daripada rating yang sama sekali lain: pakai faktor skala yang masuk batas wajar
        fits = [(abs(math.log(l.rate * f / cap)), f) for f in ctx.th.scale_factors if 1 / ratio <= l.rate * f / cap <= ratio]
        scale = min(fits)[1] if fits else None
        new = float(round(l.rate * scale, 9)) if scale else float(round(cap))
        out.append(
            Issue(
                _sev(MEDIUM),
                "DG08",
                f"Rating saluran {l.id} tidak cocok dengan konduktor {c.id}",
                f"Rating {fm(l.rate, 0)} MVA adalah {fm(q, 1)} kali kapasitas {c.id} pada {kv_text(l.kv)} kV.",
                "line",
                l.id,
                confidence=MEDIUM,
                evidence=(
                    f"{c.id} berarus {fm(c.amp, 0)} A pada {kv_text(l.kv)} kV berkapasitas {fm(cap, 0)} MVA per sirkuit",
                    f"Rating saluran {fm(l.rate, 0)} MVA per sirkuit; batas wajar {fm(1 / ratio, 1)} sampai {fm(ratio, 1)} kali",
                ) + ((f"Dikali {fm(scale, 0 if scale >= 1 else 3)} menjadi {fm(new, 0)} MVA, masuk batas wajar: kemungkinan salah satuan",)
                     if scale else (f"Tidak ada faktor skala yang masuk batas wajar; kapasitas {c.id} dipakai",)),
                patch=Patch(f"Ubah rating saluran {l.id} menjadi {fm(new, 0)} MVA", (Op("set", "line", l.id, "rate", l.rate, new),)),
                ignore_key=ignore_key("DG08", "line", l.id, "rate", l.rate),
            )
        )
    return out


# ---- detektor skala, panjang, dan trafo ----
def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Jarak garis lurus (km) antara dua koordinat."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def _num(v) -> bool:
    return isinstance(v, (int, float)) and math.isfinite(v)


# Faktor salah satuan yang paling lazim per kolom (kind, field): m ke km, kW ke MW, V ke kV, pecahan ke %, persen ke pecahan.
PREFERRED_FACTOR = {
    ("line", "len"): 1e-3,
    ("load", "mw"): 1e-3,
    ("bus", "kv"): 1e-3,
    ("trafo", "vk"): 1e2,
    ("load", "pf"): 1e-2,
}
NEAR_RANGE = 10.0  # di luar kisaran kurang dari 10 kali: nilai biasa yang tak lazim, bukan salah skala
# Kolom yang sisi bawah dekatnya (lo/10 <= nilai < lo) tidak dilaporkan: beban trafo distribusi dan gawang pendek
# memang kecil. Sisi atas tetap dilaporkan.
QUIET_LOW_NEAR = frozenset({("load", "mw"), ("line", "len")})


def _scale_issue(ctx: _Ctx, kind: str, el, field: str, label: str, rng, corroborate=None, near_ok: bool = True) -> Optional[Issue]:
    """Temuan DG06 untuk satu kolom, atau None bila nilai kosong atau dalam kisaran.

    Di luar kisaran kurang dari 10 kali: rendah tanpa patch (bukan salah skala). Lebih dari itu, faktor yang membawa
    nilai ke kisaran dikumpulkan; faktor lazim kolom itu (PREFERRED_FACTOR) dipakai, tinggi bila satu-satunya calon
    atau diperkuat `corroborate(nilai baru)`, selain itu sedang. Tanpa faktor lazim, satu calon lain berkeyakinan
    sedang. Selebihnya rendah tanpa patch. `near_ok` False: nilai di luar kisaran tanpa pola skala tidak dilaporkan
    (trafo vk, dilaporkan DG10)."""
    v = getattr(el, field)
    if not _num(v) or v <= 0 or rng.lo <= v <= rng.hi:
        return None
    near = rng.lo / NEAR_RANGE <= v < rng.lo or rng.hi < v <= rng.hi * NEAR_RANGE
    if near and v < rng.lo and (kind, field) in QUIET_LOW_NEAR:
        return None  # beban kecil dan gawang pendek itu biasa: sisi bawah yang dekat tidak dilaporkan
    fits = [] if near else [(f, round(v * f, 9)) for f in ctx.th.scale_factors if rng.lo <= v * f <= rng.hi]
    if not fits and not near_ok:
        return None
    pref = PREFERRED_FACTOR.get((kind, field))
    pref_fit = next((x for x in fits if pref is not None and math.isclose(x[0], pref)), None)

    def ftxt(f: float) -> str:
        return fm(f, 0 if f >= 1 else 3)

    ev = [f"{label} {fm(v, 4)} di luar kisaran wajar {fm(rng.lo, 4)} sampai {fm(rng.hi, 4)}", f"Sumber kisaran: {rng.source}"]
    chosen = None
    corro = [x for x in fits if corroborate(x[1])] if corroborate is not None else []
    contradicted = corroborate is not None and bool(fits) and not corro  # koordinat ada tetapi tidak cocok dengan satu faktor pun
    if len(corro) == 1:
        chosen, conf = corro[0], HIGH
        ev.append(f"Dikali {ftxt(corro[0][0])} menjadi {fm(corro[0][1], 4)}, masuk kisaran, dan jarak antarbus dari koordinat menguatkan"
                  + ("" if len(fits) == 1 else "; faktor lain tidak cocok dengan koordinat"))
    elif pref_fit is not None:
        chosen = pref_fit
        if len(fits) == 1:
            conf = HIGH
            ev.append(f"Dikali {ftxt(pref)} (salah satuan lazim) menjadi {fm(pref_fit[1], 4)}, masuk kisaran; tidak ada faktor lain yang cocok")
        else:
            conf = MEDIUM
            ev.append(f"Dikali {ftxt(pref)} (salah satuan lazim) menjadi {fm(pref_fit[1], 4)}; faktor lain juga cocok: "
                      + ", ".join(f"× {ftxt(f)} = {fm(n, 4)}" for f, n in fits if f != pref_fit[0]))
    elif len(fits) == 1:
        chosen, conf = fits[0], MEDIUM
        ev.append(f"Dikali {ftxt(fits[0][0])} menjadi {fm(fits[0][1], 4)}, masuk kisaran; hanya faktor ini yang cocok, tetapi bukan salah satuan yang lazim")
    else:
        conf = LOW
        if fits:
            ev.append("Beberapa faktor skala cocok: " + ", ".join(f"× {ftxt(f)} = {fm(n, 4)}" for f, n in fits))
    if contradicted and conf == HIGH:
        conf = MEDIUM
        ev.append("Jarak antarbus dari koordinat tidak cocok dengan nilai usulan; periksa juga koordinat bus")
    if fits:
        ctx.scaled.add((kind, el.id, field))
    if chosen is not None:
        f, new = chosen
        patch = Patch(f"Ubah {label} menjadi {fm(new, 4)}", (Op("set", kind, el.id, field, v, new),))
        det = f"Nilai {fm(v, 4)} kemungkinan salah satuan atau salah ketik; {fm(new, 4)} masuk kisaran wajar."
    else:
        patch = None
        det = (f"Nilai {fm(v, 4)} di luar kisaran wajar, tetapi lebih dari satu faktor skala cocok; periksa sendiri." if fits
               else f"Nilai {fm(v, 4)} di luar kisaran wajar; periksa apakah memang benar.")
    return Issue(
        _sev(conf),
        "DG06",
        f"{label} {el.id if kind != 'bus' else code(el.id)} bernilai {fm(v, 4)}, di luar kisaran wajar",
        det,
        kind,
        el.id,
        confidence=conf,
        evidence=tuple(ev),
        patch=patch,
        ignore_key=ignore_key("DG06", kind, el.id, field, v),
    )


def _dg06_bus(ctx: _Ctx) -> list:
    """DG06 untuk kV bus: detektor akar. Bus yang ditandai tidak diperiksa DG01 dan salurannya dijelaskan.

    Kisarannya tidak bergantung pada topologi, jadi semua bus diperiksa, termasuk bus rencana. Temuan tanpa pola skala
    (rendah) pada bus yang juga ditandai DG01 dibuang: DG01 sudah melaporkan kolom yang sama dengan usulan."""
    out = []
    for b in ctx.ab.values():
        if not _kv_ok(b.kv):
            continue
        rng = ctx.range("bus", "kv", b.kv)
        i = rng and _scale_issue(ctx, "bus", b, "kv", f"Tegangan bus {code(b.id)} (kV)", rng)
        if not i:
            continue
        if ("bus", b.id, "kv") in ctx.scaled:  # pola salah skala: bus tidak lagi dipercaya dan salurannya dijelaskan
            ctx.bad_kv.add(b.id)
            i = replace(i, explains=tuple(("line", l.id) for l in ctx.adj_l.get(b.id, ())))
        out.append(i)
    # ctx.dg01 baru boleh dipanggil setelah bad_kv lengkap (suara tetangga bergantung padanya)
    return [i for i in out if i.id in ctx.bad_kv or ctx.dg01(i.id) is None]


def _dg06(ctx: _Ctx) -> list:
    out = []
    items = []  # (jenis, elemen, kolom, label, kV acuan kisaran, corroborate, near_ok)
    for l in ctx.all_lines:
        if l.id in ctx.kv_doubt or not _kv_ok(l.kv):
            continue  # kV saluran dipersoalkan atau kosong: kisaran per kelas tegangan tidak bisa dipakai
        if l.eq:
            continue  # impedansi ekuivalen hasil impor (1 km berisi total ohm): kisaran per km tidak berlaku
        for f, lab in (("r", "R"), ("x", "X"), ("len", "Panjang")):
            items.append(("line", l, f, f"{lab} saluran {l.id}", l.kv, _len_check(ctx, l) if f == "len" else None, True, None))
    for ld in ctx.net.loads:
        if ld.bus not in ctx.ab:
            continue
        # kelas kisaran MW dari kV bus beban sendiri (juga bila bus itu rencana); kV yang dipersoalkan DG06/DG01 tidak dipakai
        kv = ctx.ab[ld.bus].kv if ctx.kv_usable(ld.bus) else None
        if kv is not None:
            items.append(("load", ld, "mw", f"Beban {ld.id} (MW)", kv, None, True, ld.bus))
        items.append(("load", ld, "pf", f"Faktor daya beban {ld.id}", kv or 20.0, None, True, None))
    for t in ctx.all_trafos:
        cap_bus = None
        if _kv_ok(t.kv_hv):
            hv = t.kv_hv
        else:  # tanpa rating: kelas dari bus sisi tinggi yang kV-nya dipercaya
            lv = [(ctx.ab[x].kv, x) for x in (t.a, t.b) if ctx.kv_usable(x)]
            hv, cap_bus = max(lv) if lv else (None, None)
        if hv is not None:
            items.append(("trafo", t, "vk", f"Vk trafo {t.id} (%)", hv, None, False, cap_bus))
    for kind, el, field, label, kv, corro, near_ok, cap_bus in items:
        rng = ctx.range(kind, field, kv)
        i = rng and _scale_issue(ctx, kind, el, field, label, rng, corro, near_ok)
        if i and cap_bus is not None and i.confidence == HIGH and not ctx.supported(cap_bus):
            i = _cap_unverified_kv(ctx, i, cap_bus)
        if i:
            out.append(i)
    return out


def _cap_unverified_kv(ctx: _Ctx, i: Issue, bid: str) -> Issue:
    """Kelas kisaran MW beban berasal dari kV busnya. DG01 hanya memeriksa silang bus yang beroperasi dan punya
    cabang; bus rencana atau bus tanpa cabang bisa saja salah ketik kV tanpa ketahuan, jadi usulan skala MW di bus
    seperti itu diturunkan ke sedang dan tidak ikut "Perbaiki semua"."""
    B = ctx.ab[bid]
    why = "bus belum beroperasi pada tahun ini" if bid not in ctx.bm else "dukungan cabang tidak cukup"
    ev = i.evidence + (f"Tegangan bus {code(B.id)} {kv_text(B.kv)} kV belum dikuatkan cabang lain ({why}), jadi keyakinan diturunkan",)
    return replace(i, sev=_sev(MEDIUM), confidence=MEDIUM, evidence=ev)


def _len_check(ctx: _Ctx, l):
    """Fungsi yang menguatkan panjang usulan bila koordinat kedua bus ada dan panjang itu dalam batas wajar DG07."""
    A, B = ctx.ab[l.a], ctx.ab[l.b]
    if not all(_num(x) for x in (A.lat, A.lon, B.lat, B.lon)):
        return None
    d = _haversine(A.lat, A.lon, B.lat, B.lon)
    if d < 0.1:
        return None  # bus berimpit atau sangat dekat: koordinat tidak memberi informasi (sama seperti DG07)
    lo, hi = ctx.th.len_min_ratio, ctx.th.len_max_ratio
    return lambda new: lo * d <= new <= hi * d


def _dg07(ctx: _Ctx) -> list:
    out = []
    lo_r, hi_r, sug = ctx.th.len_min_ratio, ctx.th.len_max_ratio, ctx.th.len_suggest
    for l in ctx.lines:
        A, B = ctx.bm[l.a], ctx.bm[l.b]
        if not (pos(l.len) and all(_num(x) for x in (A.lat, A.lon, B.lat, B.lon))) or ("line", l.id, "len") in ctx.scaled:
            continue
        if ctx.route_km(l) is not None:
            continue  # DG12 menilai saluran berute terhadap panjang rutenya
        d = _haversine(A.lat, A.lon, B.lat, B.lon)
        if d < 0.1 or (lo_r * d <= l.len <= hi_r * d):
            continue
        new = round(sug * d, 1)
        under = l.len < lo_r * d
        out.append(
            Issue(
                _sev(LOW),
                "DG07",
                f"Panjang saluran {l.id} tidak sesuai jarak antarbus",
                f"Panjang {fm(l.len, 1)} km {'lebih pendek dari' if under else 'jauh lebih panjang dari'} jarak garis lurus {fm(d, 1)} km.",
                "line",
                l.id,
                confidence=LOW,
                evidence=(
                    f"Jarak garis lurus bus {code(A.id)} ke {code(B.id)} dari koordinat adalah {fm(d, 1)} km",
                    f"Panjang saluran {fm(l.len, 1)} km; batas wajar {fm(lo_r, 2)} sampai {fm(hi_r, 2)} kali jarak",
                    "Koordinat bus bisa saja yang salah; periksa keduanya",
                ),
                patch=Patch(f"Ubah panjang saluran {l.id} menjadi {fm(new, 1)} km", (Op("set", "line", l.id, "len", l.len, new),)),
                ignore_key=ignore_key("DG07", "line", l.id, "len", l.len),
            )
        )
    return out


def _dg12(ctx: _Ctx) -> list:
    out = []
    dev = ctx.th.route_dev
    for l in ctx.lines:
        if not pos(l.len) or ("line", l.id, "len") in ctx.scaled:
            continue
        km = ctx.route_km(l)
        if km is None or abs(l.len - km) <= dev * km:
            continue
        new = round(km, 1)
        out.append(
            Issue(
                _sev(MEDIUM),
                "DG12",
                "Panjang saluran berbeda dari panjang rute di peta",
                f"Saluran {l.id}: panjang {fm(l.len, 1)} km, panjang rute di peta {fm(km, 1)} km.",
                "line",
                l.id,
                confidence=MEDIUM,
                evidence=(
                    f"Panjang rute saluran {l.id} dari GI {code(ctx.ab[l.a].site)} lewat {len(l.route)} titik belok ke GI {code(ctx.ab[l.b].site)} adalah {fm(km, 1)} km",
                    f"Panjang saluran {fm(l.len, 1)} km berselisih {fm(abs(l.len - km), 1)} km dari rute; batas {fm(dev * 100, 0)} % dari panjang rute",
                    "Rute atau panjang saluran bisa saja yang salah; periksa keduanya",
                ),
                # rute yang terbulat ke 0 km tidak boleh menjadi panjang saluran (tidak sah): temuan tanpa perbaikan otomatis
                patch=Patch(f"Ubah panjang saluran {l.id} menjadi panjang rute {fm(new, 1)} km", (Op("set", "line", l.id, "len", l.len, new),))
                if new > 0 else None,
                ignore_key=ignore_key("DG12", "line", l.id, "len", l.len),
            )
        )
    return out


def _dg09(ctx: _Ctx) -> list:
    out = []
    tol = ctx.th.kv_rating_tol
    live = {t.id for t in ctx.trafos}
    for t in ctx.all_trafos:  # rating tertukar diperiksa pada semua trafo; cocok-tidaknya dengan bus hanya yang beroperasi
        hv, lv = t.kv_hv, t.kv_lv
        if not (_kv_ok(hv) and _kv_ok(lv)):
            continue
        A, B = ctx.ab[t.a], ctx.ab[t.b]
        if hv < lv:
            out.append(
                Issue(
                    _sev(HIGH),
                    "DG09",
                    f"Rating trafo {t.id} tertukar",
                    f"Sisi tinggi {kv_text(hv)} kV lebih rendah dari sisi rendah {kv_text(lv)} kV.",
                    "trafo",
                    t.id,
                    confidence=HIGH,
                    evidence=(f"Rating sisi tinggi {kv_text(hv)} kV < sisi rendah {kv_text(lv)} kV; sisi tinggi tidak mungkin lebih rendah",),
                    patch=Patch(
                        f"Tukar rating trafo {t.id} menjadi {kv_text(lv)}/{kv_text(hv)} kV",
                        (Op("set", "trafo", t.id, "kv_hv", hv, lv), Op("set", "trafo", t.id, "kv_lv", lv, hv)),
                    ),
                    ignore_key=ignore_key("DG09", "trafo", t.id, "kv_hv/kv_lv", f"{_val(hv)}/{_val(lv)}"),
                )
            )
            continue
        if t.id not in live:
            continue
        if not (_kv_ok(A.kv) and _kv_ok(B.kv)) or ctx.bad_kv & {A.id, B.id} or ctx.dg01(A.id) or ctx.dg01(B.id):
            continue  # kV bus yang dipersoalkan DG06/DG01 menjelaskan ketidakcocokan ini
        hi_b, lo_b = max(A.kv, B.kv), min(A.kv, B.kv)
        if _near(hv, hi_b, tol) and _near(lv, lo_b, tol):
            continue
        out.append(
            Issue(
                _sev(LOW),
                "DG09",
                f"Rating trafo {t.id} tidak cocok dengan tegangan bus",
                f"Rating {kv_text(hv)}/{kv_text(lv)} kV, bus ujung {kv_text(hi_b)}/{kv_text(lo_b)} kV; selisih lebih dari {fm(tol * 100, 0)} %.",
                "trafo",
                t.id,
                confidence=LOW,
                evidence=(
                    f"Trafo {t.id} berating {kv_text(hv)}/{kv_text(lv)} kV",
                    f"Bus {code(A.id)} {kv_text(A.kv)} kV dan bus {code(B.id)} {kv_text(B.kv)} kV",
                    "Rating atau tegangan bus bisa yang salah; tidak ada usulan otomatis",
                ),
                ignore_key=ignore_key("DG09", "trafo", t.id, "kv_hv/kv_lv", f"{_val(hv)}/{_val(lv)}"),
            )
        )
    return out


def _dg10(ctx: _Ctx) -> list:
    out = []
    lo, hi = ctx.th.vk_min, ctx.th.vk_max
    for t in ctx.all_trafos:
        if not pos(t.vk) or ("trafo", t.id, "vk") in ctx.scaled:
            continue  # pola skala diserahkan ke DG06
        ev, field, val = [], "vk", t.vk
        if not lo <= t.vk <= hi:
            ev.append(f"Vk {fm(t.vk, 2)} % di luar {fm(lo, 1)} sampai {fm(hi, 1)} %")
        if pos(t.vkr) and t.vkr >= t.vk:
            ev.append(f"Vkr {fm(t.vkr, 2)} % tidak lebih kecil dari Vk {fm(t.vk, 2)} %")
        if not ev:
            continue
        out.append(
            Issue(
                _sev(LOW),
                "DG10",
                f"Impedansi trafo {t.id} tidak lazim",
                "; ".join(ev) + ".",
                "trafo",
                t.id,
                confidence=LOW,
                evidence=tuple(ev),
                ignore_key=ignore_key("DG10", "trafo", t.id, field, val),
            )
        )
    return out


# Urutan menjalankan: akar lebih dulu, lalu turunan. Task berikutnya menambah DG04 sampai DG10 di sini.
ROOT_DETECTORS = (_dg06_bus, _dg01, _dg09)
# DG06 (kolom saluran, beban, trafo) setelah DG02/DG03 supaya kV saluran sudah dipersoalkan, dan sebelum DG04/DG05/DG08
# supaya konduktor tidak menambal kolom yang sama.
DERIVED_DETECTORS = (_dg02, _dg03, _dg06, _dg04, _dg05, _dg08, _dg07, _dg12, _dg10)


def diagnose(net: Network, year: int, th: Optional[Thresholds] = None) -> list:
    """Jalankan semua detektor pada varian `year` dan kembalikan daftar Issue berkode DG.

    Temuan turunan yang elemennya dijelaskan temuan akar dibuang. Kunci yang diabaikan pengguna tidak
    disaring di sini; pemanggil memisahkannya memakai `net.ignored`.
    """
    ctx = _Ctx(net, year, th or Thresholds())
    out: list = []
    for det in ROOT_DETECTORS:
        out += det(ctx)
    explained = {e for i in out for e in i.explains}  # pasangan (jenis, id); id hanya unik per jenis
    ctx.kv_doubt = {i for k, i in explained if k == "line"} | ctx.planned_kv_doubt()
    for det in DERIVED_DETECTORS:
        new = [i for i in det(ctx) if (i.k, i.id) not in explained]
        out += new
        # kV yang dipersoalkan (DG02/DG03) dan kolom salah skala (DG06), keyakinan apa pun, diselesaikan dulu; detektor konduktor menunggu
        ctx.kv_doubt |= {i.id for i in new if i.rule in ("DG02", "DG03") and i.k == "line"}
        ctx.kv_doubt |= {i for k, i, _ in ctx.scaled if k == "line"}  # kolom saluran salah skala (DG06)
    return out

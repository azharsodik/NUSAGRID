"""Dokumen proyek: model aktif, varian, pilihan, perintah penyuntingan, undo/redo, dan status simpan.

Semua perubahan model lewat perintah di sini, sehingga setiap perubahan tercatat satu langkah
riwayat (batas 40, sama dengan prototipe) dan dapat diurungkan. Modul ini tidak bergantung pada Qt;
antarmuka mendaftar diri lewat subscribe() dan membaca keadaan terbaru saat diberi tahu.

Teks pesan dan riwayat dipertahankan dari prototipe.
"""
from __future__ import annotations

import datetime as _dt
import math
import os
from dataclasses import dataclass, replace
from typing import Callable, Optional

from ..fmt import clamp, code, fm, js_round, kv_text, parse_num, to_fixed
from .additions import hosting_element
from .constants import (
    BS_MODE_TEXT,
    COLL,
    DIAGRAM_H,
    DIAGRAM_W,
    GEN_TYPES,
    HISTORY_LIMIT,
    KIND_NAME,
    Q_MODE_TEXT,
    VARIANTS,
    conductor,
)
from .geo import normalize_geo
from .diagnose import line_kv_patch, line_to_trafo_patch
from .layout import layered_layout
from .profiles import lookup
from .model import (
    ANSI_RATING_TEXT, BREAKER_KEYS, GEN_T3_KEYS, KIND_CLASS, NEUTRAL_KEYS, SC_MODE_TEXT, SC_NONNEGATIVE_KEYS, SC_POSITIVE_KEYS, Bus, Cap,
    Gen, Line, Load, Network, Switch, Trafo, Trafo3, gen_data_error, next_id, pos, r_ok,
)
from .route import site_coords
from .sample import init_model, route_km
from .validate import Issue, switch_targets
from .viewmodel import branch_targets, profile_kind

# Peristiwa yang dikirim ke pendengar
EV_MODEL = "model"  # isi model berubah (termasuk undo/redo)
EV_SELECTION = "selection"
EV_YEAR = "year"
EV_MESSAGE = "message"
EV_SAVED = "saved"


BUS_STEP_Y = 80  # jarak vertikal bus baru pada GI yang sama di diagram (px)


def snap10(v: float) -> float:
    """Bulatkan ke kelipatan 10 terdekat (kisi diagram), tengah ke atas seperti Math.round."""
    return js_round(v / 10) * 10


MOVE_MIN, MOVE_MARGIN = 4000, 400


def move_limits(net) -> tuple[float, float]:
    """Batas atas (x, y) posisi bus saat digeser: 4000 px, atau sejauh bus terjauh model ditambah margin,
    supaya model hasil impor/penataan yang lebih lebar dari 4000 px tetap bisa digeser tanpa terpental."""
    xs = [b.x for b in net.buses] or [0.0]
    ys = [b.y for b in net.buses] or [0.0]
    return max(MOVE_MIN, max(xs) + MOVE_MARGIN), max(MOVE_MIN, max(ys) + MOVE_MARGIN)


def name_of(kind: str, e) -> str:
    """Nama pendek elemen untuk pesan dan riwayat."""
    if e is None:
        return ""
    if kind == "bus":
        return code(e.id)
    if kind == "line":
        return f"{e.id} ({code(e.a)}–{code(e.b)})"
    return getattr(e, "nm", None) or e.id


def _drop_branch_switches(net: Network, before: list) -> None:
    """Hapus saklar bus-cabang yang merujuk saluran atau trafo yang baru dihapus dari `net` (`before`: links() sebelum
    penghapusan). Saklar yang cabangnya masih ada dengan id dan ujung yang sama dibiarkan."""
    kept = {id(e) for _, e in net.links()}
    gone = {(e.id, end) for _, e in before if id(e) not in kept for end in (e.a, e.b)}
    if not gone:
        return
    still = {(e.id, end) for _, e in net.links() for end in (e.a, e.b)}
    net.switches = [s for s in net.switches if not (s.et == "bc" and (s.b, s.a) in gone and (s.b, s.a) not in still)]


SWITCH_ET = {"bb": "Bus-bus", "bc": "Bus-cabang"}


def _switch_retarget(net: Network, s: Switch, et: str) -> Optional[str]:
    """Ujung kedua saklar `s` setelah jenisnya menjadi `et`; None bila bus a tidak punya sasaran yang sah.
    Bus-cabang: cabang yang menghubungkan bus a dengan bus b lama, selain itu cabang pertama pada bus a.
    Bus-bus: bus ujung jauh cabang lama bila ber-kV sama dengan bus a, selain itu bus pertama yang ber-kV sama."""
    targets = switch_targets(net, s.a, et)
    if not targets:
        return None
    if s.b in targets:
        return s.b
    if et == "bc":
        return next((e.id for _k, e in net.links() if {e.a, e.b} == {s.a, s.b}), targets[0])
    far = next(((e.b if e.a == s.a else e.a) for _k, e in net.links() if e.id == s.b and s.a in (e.a, e.b)), None)
    return far if far in targets else targets[0]


def _now() -> str:
    return _dt.datetime.now().strftime("%H:%M")


def _fingerprint(net: Network) -> tuple:
    """Isi model sebagai tuple untuk pemeriksaan riwayat (NUSAGRID_HISTORY_CHECK=1). Membandingkan dengan == memakai
    identitas lebih dulu, jadi nilai yang tidak berubah (termasuk NaN) selalu sama."""
    from .constants import KIND_ORDER

    growth = tuple(sorted(net.growth.items())) if net.growth is not None else None
    profiles = tuple(sorted(net.profiles.items())) if net.profiles is not None else None
    return (tuple(tuple(tuple(vars(e).values()) for e in net.collection(k)) for k in KIND_ORDER),
            net.f_hz, net.ignored, growth, profiles, net.load_prof,
            net.currency)


def _history_check() -> bool:
    return os.environ.get("NUSAGRID_HISTORY_CHECK") == "1"


def _rating_ok(v) -> bool:
    """Dasar rating ANSI: kosong atau salah satu kode pada ANSI_RATING_TEXT."""
    return v is None or v in tuple(ANSI_RATING_TEXT)


@dataclass
class HistoryEntry:
    snap: Network  # model sebelum langkah ini diterapkan
    txt: str
    t: str


class Document:
    def __init__(self, net: Optional[Network] = None, year: int = 2026, title: str = "Model contoh", sample: bool = True):
        self.net: Network = net if net is not None else init_model()
        self.year: int = year
        self.title = title
        self.path: Optional[str] = None
        self.is_sample = sample  # penanda data ilustrasi pada bilah status
        self.selection: Optional[tuple] = None  # (jenis, id)
        self.past: list = []
        self.future: list = []
        self.dirty = False
        self.saved_at: Optional[str] = None  # None sampai pertama kali disimpan
        self.loaded_at = _now()
        self.base_label = "Model dimuat: varian awal, data ilustrasi" if sample else f"Model dimuat: {title}"
        self.message = "Model dimuat: Eksisting 2026, data ilustrasi" if sample else f"Model dimuat: {title}"
        self._subs: list = []
        self._work_fp: Optional[tuple] = None  # sidik model aktif saat salinan kerja dibuat (pemeriksaan riwayat)

    # pendengar
    def subscribe(self, fn: Callable[[str], None]) -> Callable[[], None]:
        self._subs.append(fn)
        return lambda: self._subs.remove(fn) if fn in self._subs else None

    def _emit(self, *events: str) -> None:
        for fn in list(self._subs):
            for ev in events:
                fn(ev)

    # akses
    def selected(self):
        """Elemen terpilih atau None bila belum memilih atau elemennya sudah hilang."""
        if not self.selection:
            return None
        return self.net.get(*self.selection)

    def variant_name(self) -> str:
        return next(n for y, n in VARIANTS if y == self.year)

    def set_message(self, txt: str) -> None:
        self.message = txt
        self._emit(EV_MESSAGE)

    # pilihan dan varian
    def select(self, kind: Optional[str], ident: Optional[str] = None) -> None:
        new = (kind, ident) if kind else None
        if new == self.selection:
            return
        self.selection = new
        self._emit(EV_SELECTION)

    def set_year(self, year: int) -> None:
        if year == self.year:
            return
        self.year = year
        self.message = f"Varian jaringan: {self.variant_name()}. Elemen dengan COD setelah {year} berstatus rencana."
        self._emit(EV_YEAR, EV_MESSAGE)

    # inti perintah
    def _work(self) -> Network:
        """Salinan kerja model aktif untuk satu perintah. Elemennya dipakai bersama dengan model aktif dan riwayat
        (salin-saat-ubah, lihat Network.fork): elemen yang diubah harus diambil lewat own/own_all. Dengan
        NUSAGRID_HISTORY_CHECK=1 (tes) `_commit` memastikan model aktif tidak ikut berubah."""
        self._work_fp = _fingerprint(self.net) if _history_check() else None
        return self.net.fork()

    def _commit(self, txt: str, new_net: Network, selection="keep") -> None:
        if self._work_fp is not None:
            fp, self._work_fp = self._work_fp, None
            if _fingerprint(self.net) != fp:
                raise AssertionError(f"Perintah \"{txt}\" mengubah elemen yang dipakai bersama riwayat undo; "
                                     "ambil elemen lewat Network.own sebelum mengubahnya.")
        self.past.append(HistoryEntry(self.net, txt, _now()))
        self.past = self.past[-HISTORY_LIMIT:]
        self.future = []
        self.net = new_net
        self.dirty = True
        self.message = txt
        if selection != "keep":
            self.selection = selection
        self._prune_selection()
        self._emit(EV_MODEL, EV_SELECTION, EV_MESSAGE)

    def _prune_selection(self) -> None:
        if self.selection and self.net.get(*self.selection) is None:
            self.selection = None

    def undo(self) -> bool:
        if not self.past:
            return False
        p = self.past.pop()
        self.future.insert(0, HistoryEntry(self.net, p.txt, p.t))
        self.net = p.snap
        self.message = f"Diurungkan: {p.txt}"
        self.dirty = True
        self._prune_selection()
        self._emit(EV_MODEL, EV_SELECTION, EV_MESSAGE)
        return True

    def redo(self) -> bool:
        if not self.future:
            return False
        f = self.future.pop(0)
        self.past.append(HistoryEntry(self.net, f.txt, f.t))
        self.net = f.snap
        self.message = f"Diulang: {f.txt}"
        self.dirty = True
        self._prune_selection()
        self._emit(EV_MODEL, EV_SELECTION, EV_MESSAGE)
        return True

    def mark_saved(self, path: Optional[str] = None) -> None:
        if path:
            self.path = path
        self.saved_at = _now()
        self.dirty = False
        self.message = "Model disimpan"
        self._emit(EV_SAVED, EV_MESSAGE)

    def replace_model(self, net: Network, txt: str, title: Optional[str] = None) -> None:
        """Ganti seluruh model (impor, buka berkas). Satu langkah riwayat sehingga dapat diurungkan."""
        if title:
            self.title = title
        self.is_sample = False
        self._commit(txt, net, selection=None)

    # penambahan elemen
    def add_bus(self, x: float, y: float, lat: Optional[float] = None, lon: Optional[float] = None, *,
                from_click: bool = True) -> str:
        """Tambah bus baru (satu langkah riwayat). lat/lon None: bus belum berkoordinat.

        from_click True: (x, y) titik klik pada diagram; bus dipusatkan di sana, dikisi 10, dan dijaga di dalam
        diagram. False: (x, y) dipakai apa adanya sebagai posisi bus (diagram melebar mengikutinya).
        """
        net = self._work()
        ident = next_id("n", net.buses, pad=False)
        if from_click:
            x, y = clamp(snap10(x - 50), 20, DIAGRAM_W - 130), clamp(snap10(y), 60, DIAGRAM_H - 60)
        net.buses.append(
            Bus(
                ident,
                f"Bus baru {ident[1:]}",
                150,
                "PQ",
                self.year,
                x,
                y,
                100,
                ident,
                lat,
                lon,
            )
        )
        self._commit(f"Tambah bus {code(ident)}", net, ("bus", ident))
        return ident

    def create_link(self, kind: str, a: str, b: str) -> str:
        net = self._work()
        A, B = net.bus(a), net.bus(b)
        if kind == "line":
            ident = next_id("L-", net.lines)
            d = route_km(A, B)
            net.lines.append(
                Line(ident, a, b, A.kv, float(to_fixed(d, 1)) if d > 1 else 5.0, None, None, None, None, self.year, 1)
            )
            txt = f"Tambah saluran {ident} ({code(a)}–{code(b)}): impedansi belum diisi, lihat Validasi"
        else:
            ident = next_id("T-", net.trafos)
            net.trafos.append(Trafo(ident, f"Trafo {code(a)}/{code(b)}", a, b, 100, 12.5, self.year))
            txt = f"Tambah trafo {ident} ({code(a)}/{code(b)})"
        self._commit(txt, net, (kind, ident))
        return ident

    def create_trafo3(self, hv: str, mv: str, lv: str) -> str:
        """Tambah trafo tiga belitan dengan nilai bawaan (100/100/50 MVA, Vk 12/20/8 %). Mengembalikan id."""
        net = self._work()
        ident = next_id("T3-", net.trafo3s)
        net.trafo3s.append(
            # nama tanpa jenis: judul panel properti sudah diawali "Trafo 3 belitan"
            Trafo3(ident, f"{code(hv)}/{code(mv)}/{code(lv)}", hv, mv, lv, 100, 100, 50, 12, 20, 8, self.year)
        )
        self._commit(f"Tambah trafo 3 belitan {ident} ({code(hv)}/{code(mv)}/{code(lv)})", net, ("trafo3", ident))
        return ident

    def create_switch(self, a: str, b: str) -> str:
        """Tambah saklar bus-bus tertutup antara bus a dan b. Mengembalikan id."""
        net = self._work()
        ident = next_id("S-", net.switches)
        # nama tanpa jenis: judul panel properti sudah diawali "Saklar"
        net.switches.append(Switch(ident, f"{code(a)}–{code(b)}", a, b, "bb", True, self.year))
        self._commit(f"Tambah saklar {ident} ({code(a)}–{code(b)})", net, ("switch", ident))
        return ident

    def toggle_switch(self, ident: str) -> bool:
        """Buka atau tutup saklar sebagai satu langkah riwayat. False bila saklar tidak ada."""
        if self.net.get("switch", ident) is None:
            return False
        net = self._work()
        s = net.own("switch", ident)
        s.closed = not s.closed

        def state(closed: bool) -> str:
            return "tertutup" if closed else "terbuka"

        self._commit(f"Saklar {ident}: {state(not s.closed)} → {state(s.closed)}", net)
        return True

    def attach(self, kind: str, bus_id: str) -> tuple:
        """Pasang beban, shunt, pembangkit, atau BESS pada bus. Mengembalikan (jenis, id)."""
        net = self._work()
        year = self.year
        if kind == "load":
            ident = next_id("D-", net.loads)
            net.loads.append(Load(ident, f"Beban baru {ident[2:]}", bus_id, 10.0, 0.9))
            txt, k = f"Pasang beban {ident} pada {code(bus_id)}", "load"
        elif kind == "cap":
            ident = next_id("K-", net.caps)
            net.caps.append(Cap(ident, f"Shunt baru {ident[2:]}", bus_id, 10.0, year))
            txt, k = f"Pasang shunt {ident} pada {code(bus_id)}", "cap"
        else:
            ident = next_id("G-", net.gens)
            bs = kind == "bess"
            net.gens.append(
                Gen(
                    ident,
                    ("BESS baru " if bs else "PLTS baru ") + ident[2:],
                    "bess" if bs else "solar",
                    25.0 if bs else 50.0,
                    year,
                    year + (15 if bs else 30),
                    bus_id,
                )
            )
            txt, k = f"Pasang {'BESS ' if bs else 'pembangkit '}{ident} pada {code(bus_id)}", "gen"
        self._commit(txt, net, (k, ident))
        return k, ident

    def add_hosting(self, bus_id: str, kind: str, mw: float, pf: float) -> tuple[str, str]:
        """Pasang hasil kapasitas tampung (`kind` "pv" atau "load") pada bus sebagai satu langkah riwayat; elemen baru
        terpilih. Mengembalikan (jenis, id)."""
        net = self._work()
        e = hosting_element(net, self.year, bus_id, kind, mw, pf)
        k, items = ("gen", net.gens) if kind == "pv" else ("load", net.loads)
        items.append(e)
        what = "PLTS" if kind == "pv" else "beban"
        self._commit(f"Tambahkan {what} {fm(mw, 1)} MW pada {code(bus_id)} (kapasitas tampung)", net, (k, e.id))
        return k, e.id

    def apply_dispatch(self, res) -> int:
        """Terapkan dispatch hasil OPF (`engine.opf.OpfResult`) ke model sebagai satu langkah riwayat "Terapkan
        dispatch OPF (<jam>)". Mengembalikan jumlah pembangkit yang berubah (0: tidak ada langkah riwayat).

        `p` ditulis untuk semua pembangkit di hasil, dijepit ke batas P yang dipakai OPF dan dibulatkan ke 1e-6 MW
        (BESS ditahan 0 MW, jadi `p`-nya menjadi 0). `vset` (tegangan bus hasil, dibulatkan ke 1e-6 pu) hanya untuk
        pembangkit yang tegangannya diatur OPF (`OpfGen.regulating`: bus REF/PV rencana hitung, termasuk bus gabungan
        saklar) dan hanya pada AC-OPF (spec §12.1). Catatan: bila beberapa pembangkit berada di bus slack, aliran
        daya tidak memakai `p` mereka dan membagi P slack pro rata, jadi P per pembangkit di bus slack sesudah aliran
        daya bisa berbeda dari hasil OPF; jumlah P, tegangan, dan aliran cabang tetap sama.

        Hasil yang tidak berlaku ditolak dengan ValueError: status selain "optimal"/"check", varian lain, atau model
        yang sudah berubah sejak OPF dihitung."""
        from ..engine.postprocess import model_hash

        if res is None or res.status not in ("optimal", "check"):
            raise ValueError("Hanya hasil OPF optimal (atau perlu diperiksa) yang dapat diterapkan.")
        if res.year != self.year or res.model_hash != model_hash(self.net):
            raise ValueError("Hasil OPF tidak berlaku untuk model dan varian sekarang; hitung OPF lagi.")
        vm = {b.id: b.vm for b in res.buses}
        new = {}
        for g in res.gens:
            cur = self.net.get("gen", g.id)
            p = float(g.p)
            if g.p_lo is not None:
                p = max(p, g.p_lo)
            if g.p_hi is not None:
                p = min(p, g.p_hi)
            p = round(p, 6) + 0.0  # + 0.0: tanpa -0.0
            v = round(float(vm[g.bus]), 6) if res.mode == "ac" and g.regulating else cur.vset
            if cur.p != p or cur.vset != v:
                new[g.id] = (p, v)
        if not new:
            return 0
        net = self._work()
        for gid, (p, v) in new.items():
            e = net.own("gen", gid)
            e.p, e.vset = p, v
        self._commit(f"Terapkan dispatch OPF ({res.hour_label})", net)
        return len(new)

    def apply_vvo(self, res) -> bool:
        """Terapkan hasil VVO satu jam (`engine.vvo.VvoResult`) ke model sebagai satu langkah riwayat "Terapkan VVO
        (<label>)" (spesifikasi §2.5, §13.6). True bila ada langkah riwayat.

        Yang ditulis, hanya bila berbeda dari nilai tersimpan:
        - `tap_pos` trafo dan `step` kapasitor untuk posisi "sesudah" tuas tap/kapasitor dan posisi tahan `res.held`
          (perangkat berkendali yang kelompok tuasnya dimatikan), supaya aliran daya dengan kendali mati mengulang
          hasil VVO;
        - `vset` (dibulatkan 1e-6 pu) pembangkit `gens` tuas setelan tegangan yang setelan efektifnya (vset tersimpan,
          atau setelan opsi aliran daya bila kosong) berbeda;
        - untuk tuas Q PLTS/PLTB yang berubah dan ber-P > 0 jam itu: `q_mode="pf"` dan `pf_g` = P/√(P²+Q²) bertanda
          (+ bila Q >= 0), dibulatkan 1e-6 dan dijaga 0 < |pf_g| <= 1. P 0 (malam): tidak ditulis.

        False tanpa perubahan untuk: tidak ada hasil, status "failed", hasil periode, hasil VVO01 (tanpa tuas, walau
        posisi tahan berbeda), varian lain atau model yang sudah berubah sejak VVO dihitung (usang), dan hasil yang
        posisinya sudah sama dengan model."""
        from ..engine.convert import recorded_tap
        from ..engine.postprocess import model_hash
        from ..engine.schema import PowerFlowOptions
        from .model import cap_steps

        if res is None or res.scope != "hour" or res.period is not None or res.status not in ("ok", "check"):
            return False
        if any(i.rule == "VVO01" for i in res.issues):
            return False
        if res.year != self.year or res.model_hash != model_hash(self.net):
            return False
        trafo: dict = {}
        cap: dict = {}
        gen: dict = {}  # id -> {field: nilai}
        pos = dict(res.held)
        pos.update({lv.key: lv.after for lv in res.levers if lv.kind in ("tap", "cap")})
        for key, value in pos.items():
            kind, ident = key.split(":", 1)
            if kind == "trafo":
                t = self.net.get("trafo", ident)
                v = float(value)  # tuas: bulat; tahan: posisi hasil kendali (bisa tercatat pecahan)
                if t is not None and float(recorded_tap(t)) != v:
                    trafo[ident] = v
            elif kind == "cap":
                c = self.net.get("cap", ident)
                v = int(round(float(value)))
                if c is not None and cap_steps(c)[1] != v:  # tingkat aktif efektif (kosong = semua tingkat)
                    cap[ident] = v
        # vset kosong/<= 0 = setelan tegangan opsi aliran daya (convert.py); bandingkan dengan nilai efektif itu
        # supaya tuas yang tidak bergerak tidak menulis vset (dan tidak membuat langkah riwayat)
        vm_default = float((res.options.get("pf") or {}).get("vm_setpoint", PowerFlowOptions().vm_setpoint))
        for lv in res.levers:
            if lv.kind == "vset":
                v = round(float(lv.after), 6) + 0.0
                for gid in lv.gens:
                    g = self.net.get("gen", gid)
                    if g is None:
                        continue
                    eff = float(g.vset) if (g.vset or 0) > 0 else vm_default
                    if abs(eff - v) > 5e-7:
                        gen.setdefault(gid, {})["vset"] = v
            elif lv.kind == "q" and lv.after != lv.before and lv.p_mw is not None and float(lv.p_mw) > 0.0:
                g = self.net.get("gen", lv.ident)
                if g is None:
                    continue
                p, q = float(lv.p_mw), float(lv.after)
                a = min(1.0, max(1e-6, round(p / math.hypot(p, q), 6)))
                pf = a if q >= 0.0 else -a
                if g.q_mode != "pf" or g.pf_g != pf:
                    gen.setdefault(lv.ident, {}).update(q_mode="pf", pf_g=pf)
        if not (trafo or cap or gen):
            return False
        net = self._work()
        for tid, v in trafo.items():
            net.own("trafo", tid).tap_pos = v
        for cid, v in cap.items():
            net.own("cap", cid).step = v
        for gid, fields in gen.items():
            e = net.own("gen", gid)
            for k, v in fields.items():
                setattr(e, k, v)
        self._commit(f"Terapkan VVO ({res.label})", net)
        return True

    def move_bus(self, bus_id: str, x: float, y: float) -> bool:
        """Geser bus pada diagram. Posisi mengikuti kisi 10 px dan tetap di dalam kanvas."""
        xmax, ymax = move_limits(self.net)
        nx, ny = clamp(snap10(x), 0, xmax), clamp(snap10(y), 40, ymax)
        cur = self.net.bus(bus_id)
        if cur is None or (cur.x == nx and cur.y == ny):
            return False
        net = self._work()
        b = net.own("bus", bus_id)
        b.x, b.y = nx, ny
        self._commit(f"Pindah bus {code(bus_id)}", net)
        return True

    def move_site(self, site: str, lat: float, lon: float) -> bool:
        """Pindahkan GI di peta: semua bus GI itu mendapat koordinat yang sama (satu langkah riwayat)."""
        lat, lon = normalize_geo(lat, lon)
        members = [b for b in self.net.buses if b.site == site]
        if not members or all((b.lat, b.lon) == (lat, lon) for b in members):
            return False
        net = self._work()
        for b in members:
            mine = net.own("bus", b.id)
            mine.lat, mine.lon = lat, lon
        self._commit(f"Pindah GI {code(site)}", net)
        return True

    def apply_geo_import(self, plan, source: str) -> bool:
        """Terapkan `GeoImportPlan` (core.geo_match) sebagai satu langkah riwayat: semua bus GI mendapat koordinat
        GI itu (sama dengan move_site) dan saluran mendapat titik belok baru. False bila rencana kosong."""
        if plan.is_empty():
            return False
        net = self._work()
        for site, (lat, lon) in plan.sites.items():
            lat, lon = normalize_geo(lat, lon)
            for b in [b for b in net.buses if b.site == site]:
                if (b.lat, b.lon) != (lat, lon):
                    mine = net.own("bus", b.id)
                    mine.lat, mine.lon = lat, lon
        for line_id, route in plan.routes.items():
            ln = net.get("line", line_id)
            if ln is None:
                continue
            new = tuple(normalize_geo(*p) for p in route) or None  # tuple baru, tidak pernah mengubah tuple lama
            if (ln.route or None) != new:
                net.own("line", line_id).route = new
        self._commit(f"Impor lokasi dan rute {source}", net)
        return True

    def _set_route(self, line_id: str, route: Optional[tuple], txt: str) -> bool:
        net = self._work()
        net.own("line", line_id).route = route or None  # tuple baru, tidak pernah mengubah tuple lama
        self._commit(txt, net)
        return True

    def insert_bend(self, line_id: str, index: int, lat: float, lon: float) -> bool:
        """Sisipkan titik belok: index 0 = pertama setelah GI a, index = jumlah titik belok = ditambahkan di akhir."""
        ln = self.net.get("line", line_id)
        if ln is None:
            return False
        bends = ln.route or ()
        if not 0 <= index <= len(bends):
            return False
        pt = normalize_geo(lat, lon)
        return self._set_route(line_id, bends[:index] + (pt,) + bends[index:], f"Tambah titik belok {line_id}")

    def move_bend(self, line_id: str, index: int, lat: float, lon: float) -> bool:
        ln = self.net.get("line", line_id)
        bends = (ln.route or ()) if ln is not None else ()
        if not 0 <= index < len(bends):
            return False
        pt = normalize_geo(lat, lon)
        if bends[index] == pt:
            return False
        return self._set_route(line_id, bends[:index] + (pt,) + bends[index + 1:], f"Geser titik belok {line_id}")

    def delete_bend(self, line_id: str, index: int) -> bool:
        ln = self.net.get("line", line_id)
        bends = (ln.route or ()) if ln is not None else ()
        if not 0 <= index < len(bends):
            return False
        return self._set_route(line_id, bends[:index] + bends[index + 1:], f"Hapus titik belok {line_id}")

    def add_bus_to_site(self, bus_id: str) -> str:
        """Tambah bus 150 kV pada GI milik `bus_id` (satu langkah riwayat, bus baru terpilih). Koordinat dan site
        mengikuti GI; di diagram bus diletakkan di bawah bus terbawah GI itu, turun per 80 px sampai tidak bertumpuk.
        Mengembalikan id bus baru, atau "" bila `bus_id` tidak ada."""
        src = self.net.bus(bus_id)
        if src is None:
            return ""
        net = self._work()
        members = [b for b in net.buses if b.site == src.site]
        low = max(members, key=lambda b: b.y)
        w = 100.0
        x, y = low.x, low.y + BUS_STEP_Y
        while any(abs(b.y - y) < BUS_STEP_Y and b.x < x + w and x < b.x + b.w for b in net.buses):
            y += BUS_STEP_Y
        lat, lon = site_coords(net).get(src.site, (None, None))
        ident = next_id("n", net.buses, pad=False)
        net.buses.append(Bus(ident, f"Bus baru {ident[1:]}", 150, "PQ", self.year, x, y, w, src.site, lat, lon))
        self._commit(f"Tambah bus {code(ident)} di GI {code(src.site)}", net, ("bus", ident))
        return ident

    def relayout(self, all_buses: bool) -> int:
        """Tata ulang diagram secara berlapis. `all_buses` False = hanya bus tanpa posisi.
        Satu langkah riwayat; tidak ada langkah bila tidak ada bus yang berpindah."""
        net = self._work()
        net.own_all("bus")  # tata letak mengubah posisi bus di tempat
        layered_layout(net, only_unplaced=not all_buses)
        old = self.net.bus_map()
        moved = sum(1 for b in net.buses if (b.x, b.y, b.w) != (old[b.id].x, old[b.id].y, old[b.id].w))
        if not moved:
            return 0
        self._commit("Tata ulang diagram", net)
        return moved

    # penyuntingan nilai
    def edit_field(self, kind: str, ident: str, key: str, label: str, raw, text: bool, decimals: Optional[int] = None) -> bool:
        """Ubah satu isian dari teks pengguna. Mengembalikan True bila model berubah."""
        net = self._work()
        e = net.own(kind, ident)
        if e is None:
            return False
        old = getattr(e, key)
        if text:
            v = str(raw).strip()
            if v == "":
                return False
        else:
            try:
                v = parse_num(raw)
            except ValueError:
                self.set_message(f"Nilai tidak valid untuk {label}: {raw}")
                return False
            if key in ("cod", "ret", "steps", "step") and v is not None:
                if v != int(v):
                    self.set_message(f"Nilai tidak valid untuk {label}: {raw}. Isi {'tahun' if key in ('cod', 'ret') else 'bilangan'} bulat.")
                    return False
                v = int(v)
            if key in NEUTRAL_KEYS and v is not None and not v >= 0:
                self.set_message(f"Nilai tidak valid untuk {label}: {raw}. Impedansi netral tidak boleh negatif.")
                return False
            if key in BREAKER_KEYS and v is not None and not v >= 0:
                self.set_message(f"Nilai tidak valid untuk {label}: {raw}. Data pemutus tidak boleh negatif.")
                return False
            if key in SC_POSITIVE_KEYS and v is not None and not pos(v):
                self.set_message(f"Nilai tidak valid untuk {label}: {raw}. Isi angka lebih besar dari nol atau kosongkan.")
                return False
            cost_c0 = kind == "gen" and key == "c0"  # biaya konstan boleh negatif (bukan C0 saluran)
            if key in SC_NONNEGATIVE_KEYS and not cost_c0 and v is not None and not r_ok(v):
                self.set_message(f"Nilai tidak valid untuk {label}: {raw}. Isi angka yang tidak negatif atau kosongkan.")
                return False
        if key == "ansi_rating" and not _rating_ok(v):
            self.set_message(f"Nilai tidak valid untuk {label}: {raw}. Pilih Simetris atau Total.")
            return False
        if old == v:
            return False
        if kind == "gen" and key in GEN_T3_KEYS:
            why = gen_data_error(replace(e, **{key: v}))
            if why:
                self.set_message(f"Nilai tidak valid untuk {label}: {raw}. {why}")
                return False
        if v is None and key == "cod":
            self.set_message("COD tidak boleh kosong.")
            return False
        setattr(e, key, v)
        year_field = key in ("cod", "ret")

        def f(q) -> str:
            if text:
                return str(q)
            if q is None:
                return "kosong"
            return str(q) if year_field else fm(q, 1 if decimals is None else decimals)

        self._commit(f"Ubah {label} {name_of(kind, e)}: {f(old)} → {f(v)}", net)
        return True

    def set_chip(self, kind: str, ident: str, key: str, val, label: str) -> bool:
        net = self._work()
        e = net.own(kind, ident)
        if e is None or getattr(e, key) == val or (key == "ansi_rating" and not _rating_ok(val)):
            return False
        old = getattr(e, key)
        if key == "prof" and val is not None:
            p = lookup(self.net, val)
            if p is None or p.kind != profile_kind(kind, e):
                self.set_message(f"Profil {val} tidak dikenal atau jenisnya tidak cocok untuk {name_of(kind, e)}.")
                return False
        if key == "ps_branch" and val is not None and val not in branch_targets(self.net):
            self.set_message(f"Cabang {val} tidak dikenal.")
            return False
        if kind == "gen" and key in ("bs_mode", "q_mode"):
            why = gen_data_error(replace(e, **{key: val}))
            if why:
                self.set_message(why)
                return False
        tail = ""
        if kind == "switch" and key == "et":
            # ujung kedua ikut diganti ke sasaran yang sah untuk jenis barunya, dalam langkah riwayat yang sama
            b = _switch_retarget(self.net, e, val)
            if b is None:
                A = self.net.bus(e.a)
                what = "saluran atau trafo pada" if val == "bc" else (
                    f"bus lain bertegangan {kv_text(A.kv)} kV selain" if A is not None and A.kv is not None else "bus lain selain"
                )
                self.set_message(f"Saklar {e.id} tidak dapat dijadikan {SWITCH_ET.get(val, val).lower()}: tidak ada {what} bus {code(e.a)}.")
                return False
            e.b = b
            tail = f" (ke {code(b) if val == 'bb' else b})"
        setattr(e, key, val)
        from_lib = kind == "line" and key == "cond"
        if from_lib:
            c = conductor(val)
            e.r, e.x, e.rate = c.r, c.x, c.mva

        def shown(v) -> str:
            if kind == "gen" and key == "tp" and v in GEN_TYPES:
                return GEN_TYPES[v]["n"]
            if from_lib and conductor(v):
                return conductor(v).name
            if kind == "switch" and key == "closed":
                return "Tertutup" if v else "Terbuka"
            if kind == "switch" and key == "et":
                return SWITCH_ET.get(v, str(v))
            if kind == "switch" and key == "b" and e.et == "bb" and v is not None:
                return code(v)
            if key == "ansi_rating" and v is not None:
                return ANSI_RATING_TEXT.get(v, str(v))
            if key == "prof":
                p = None if v is None else lookup(self.net, v)
                return p.nm if p else ("bawaan" if v is None else str(v))
            if key == "sc_mode" and v is not None:
                return SC_MODE_TEXT.get(v, str(v))
            if key in ("bs_mode", "q_mode"):
                return "tanpa" if v is None else {**BS_MODE_TEXT, **Q_MODE_TEXT}[v]
            if key == "ps_branch":
                return "beban pulau" if v is None else branch_targets(self.net).get(v, str(v))
            if isinstance(v, bool):
                return "Ya" if v else "Tidak"
            return "kosong" if v is None else str(v)

        self._commit(
            f"Ubah {label} {name_of(kind, e)}: {shown(old)} → {shown(val)}{tail}"
            + (" (R, X, rating dari pustaka)" if from_lib else ""),
            net,
        )
        return True

    def set_frequency(self, f_hz: float) -> bool:
        """Ubah frekuensi sistem (Hz) sebagai satu langkah riwayat. Nilai yang sama tidak mengubah apa pun."""
        if self.net.f_hz == f_hz:
            return False
        net = self._work()
        net.f_hz = float(f_hz)
        self._commit(f"Frekuensi sistem {fm(f_hz, 0)} Hz", net)
        return True

    def set_currency(self, text: str) -> bool:
        """Ubah label mata uang biaya sebagai satu langkah riwayat. Teks kosong atau sama tidak mengubah apa pun."""
        currency = str(text).strip()
        if not currency or self.net.currency == currency:
            return False
        net = self._work()
        net.currency = currency
        self._commit(f"Mata uang {currency}", net)
        return True

    # penghapusan
    def delete_selected(self) -> bool:
        if not self.selection:
            return False
        kind, ident = self.selection
        net = self._work()
        e = net.get(kind, ident)
        if e is None:
            return False
        nm = name_of(kind, e)
        branches_before = net.links()
        if kind == "bus":
            net.lines = [l for l in net.lines if ident not in (l.a, l.b)]
            net.trafos = [t for t in net.trafos if ident not in (t.a, t.b)]
            net.trafo3s = [t for t in net.trafo3s if ident not in (t.hv, t.mv, t.lv)]
            net.switches = [s for s in net.switches if s.a != ident and not (s.et == "bb" and s.b == ident)]
            net.gens = [g for g in net.gens if g.bus != ident]
            net.loads = [d for d in net.loads if d.bus != ident]
            net.caps = [c for c in net.caps if c.bus != ident]
            net.buses = [b for b in net.buses if b.id != ident]
        else:
            setattr(net, COLL[kind], [q for q in net.collection(kind) if q.id != ident])
        _drop_branch_switches(net, branches_before)
        self._commit(
            f"Hapus {KIND_NAME[kind].lower()} {nm}" + (" beserta elemen terhubung" if kind == "bus" else ""),
            net,
            selection=None,
        )
        return True

    # perbaikan satu klik dari panel Validasi
    def apply_fix(self, issue: Issue) -> bool:
        if issue.fix is None:
            return False
        net = self._work()
        e = net.own(issue.k, issue.id)
        if e is None:
            return False
        key = issue.fix.key
        txt = ""
        keep_selection = "keep"
        if key == "delBus":
            net.buses = [b for b in net.buses if b.id != issue.id]
            txt = f"Perbaiki: hapus bus {code(issue.id)}"
            keep_selection = None
        elif key == "fillZ":
            c = conductor(e.cond or "hawk")
            e.cond, e.r, e.x = c.id, c.r, c.x
            if not (e.rate is not None and e.rate > 0):
                e.rate = c.mva
            txt = f"Perbaiki: impedansi {e.id} diisi dari konduktor {c.name}"
        elif key == "fillRate":
            c = conductor(e.cond or "hawk")
            e.rate = c.mva
            txt = f"Perbaiki: rating {e.id} diisi {c.mva:g} MVA"
        elif key in ("kvToBus", "toTrafo"):
            # V03/PF02 memakai logika pemeriksa model (spec §13.6): kvToBus mengubah pihak minoritas (saluran
            # atau bus yang ditandai DG01), toTrafo mengambil MVA dan Vk dari trafo sepasangan kV di model.
            line = self.net.get("line", issue.id)
            if line is None or self.net.bus(line.a) is None or self.net.bus(line.b) is None:
                return False
            if key == "kvToBus":
                p = line_kv_patch(self.net, line, self.year)
                if p is None:
                    return False
                if len(p.ops) == 1 and p.ops[0].kind == "line":
                    txt = f"Perbaiki: tegangan {e.id} disamakan menjadi {kv_text(p.ops[0].new)} kV"
                else:
                    txt = f"Perbaiki: {p.label[0].lower()}{p.label[1:]}"
            else:
                p = line_to_trafo_patch(self.net, line, self.year)
                txt = f"Perbaiki: saluran {e.id} diganti trafo {p.ops[1].id}"
            return self.apply_patches([p], txt)
        elif key == "pf90":
            e.pf = 0.9
            txt = f"Perbaiki: faktor daya {e.nm} disetel 0,90"
        elif key == "busCod":
            B = net.own("bus", e.bus)
            B.cod = e.cod
            txt = f"Perbaiki: COD bus {code(B.id)} disamakan menjadi {e.cod}"
        elif key == "mkSlack":
            net.own("bus", issue.id).tp = "Slack"
            txt = f"Perbaiki: {code(issue.id)} dijadikan bus slack"
        elif key == "dupName":
            e.nm = f"{e.nm} ({code(e.id)})"
            txt = f"Perbaiki: nama bus {code(e.id)} diberi akhiran"
        else:
            return False
        self._commit(txt, net, selection=keep_selection)
        return True

    # patch dari temuan dan pengecualian
    @staticmethod
    def _same(a, b) -> bool:
        num_ = (int, float)
        if isinstance(a, num_) and isinstance(b, num_) and not isinstance(a, bool) and not isinstance(b, bool):
            return abs(a - b) <= 1e-12
        return a == b

    def apply_patches(self, patches: list, text: str) -> bool:
        """Terapkan semua operasi patch sebagai satu perintah undo. Nilai lama diperiksa dulu; bila ada yang
        tidak cocok, model tidak diubah dan hasilnya False. Dua operasi set pada kolom yang sama (jenis, id, kolom)
        dalam satu panggilan juga ditolak, karena yang kedua akan menimpa yang pertama."""
        cols = [(op.kind, op.id, op.field) for patch in patches for op in patch.ops if op.action == "set"]
        if len(cols) != len(set(cols)):
            self.message = "Dua perbaikan mengubah kolom yang sama; terapkan satu per satu."
            self._emit(EV_MESSAGE)
            return False
        net = self._work()
        before = net.links()
        ok = True
        for patch in patches:
            for op in patch.ops:
                e = net.get(op.kind, op.id)
                if op.action == "add":
                    if e is not None or op.element is None:
                        ok = False
                        break
                    net.collection(op.kind).append(KIND_CLASS[op.kind](**op.element))
                elif op.action == "del":
                    if e is None:
                        ok = False
                        break
                    setattr(net, COLL[op.kind], [q for q in net.collection(op.kind) if q.id != op.id])
                elif op.action == "set":
                    if e is None or not hasattr(e, op.field) or not self._same(getattr(e, op.field), op.old):
                        ok = False
                        break
                    setattr(net.own(op.kind, op.id), op.field, op.new)
                else:
                    ok = False
                    break
            if not ok:
                break
        if not ok:
            self.message = "Model berubah sejak temuan dihitung; periksa ulang."
            self._emit(EV_MESSAGE)
            return False
        _drop_branch_switches(net, before)  # saklar bus-cabang pada cabang yang dihapus patch ikut terhapus
        self._commit(text, net)
        return True

    def ignore_issue(self, issue: Issue) -> bool:
        key = issue.ignore_key
        if not key or key in self.net.ignored:
            return False
        net = self._work()
        net.ignored = net.ignored + (key,)
        self._commit(f"Abaikan temuan {issue.rule} {issue.id}", net)
        return True

    def restore_ignored(self, key: str) -> bool:
        if key not in self.net.ignored:
            return False
        net = self._work()
        net.ignored = tuple(k for k in net.ignored if k != key)
        self._commit(f"Pulihkan temuan yang diabaikan: {key}", net)
        return True

    def history_rows(self) -> list:
        """Baris riwayat untuk panel: (waktu, teks, label) dari yang terbaru, diakhiri baris dasar."""
        rows = [(f.t, f.txt, "Diurungkan", "future") for f in self.future]
        rows += [(p.t, p.txt, "Diterapkan", "past") for p in reversed(self.past)]
        rows.append((self.loaded_at, self.base_label, "Dasar", "base"))
        return rows

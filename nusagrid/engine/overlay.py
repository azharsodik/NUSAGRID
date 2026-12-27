"""Hasil aliran daya per elemen, tanpa Qt: label pada bus, saluran, dan trafo di kanvas, kolom hasil pada tabel data,
rincian pada panel properti, dan teks tooltip.

Antarmuka hanya menggambar apa yang disusun di sini, seperti engine.present untuk tab Aliran daya. Bentuk label
mengikuti rancangan workspace Analysis: bus "1,010 pu", saluran "→ 120 MW · 53 %". Tanda ▲ (waspada) dan ✖ (galat)
selalu menyertai warna, sehingga status tidak bergantung pada warna saja.

Aturan yang dijaga pengujian (tests/test_engine_overlay.py):
  - status elemen di kanvas adalah yang terparah antara status batas (tegangan atau pembebanan) dan temuan PFxx
    pada elemen itu, sehingga bus dengan defisit slack (PF08) tampil galat walau tegangannya wajar;
  - status sel tabel hanya menurut batas nilai itu sendiri (sel tegangan tidak ditandai karena PF08);
  - elemen tanpa hasil (rencana, atau pada pulau yang tidak terhitung) tidak mendapat label palsu;
  - rincian pada panel properti (`Overlay.detail`) memakai angka yang sama dengan label dan tabel, hanya dengan
    ketelitian lebih tinggi; elemen tanpa hasil mendapat spanduk yang menyebut sebabnya, dan temuan PFxx elemen itu
    selalu ikut.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

from ..core.constants import KIND_NAME
from ..core.viewmodel import Col
from ..fmt import code, fm, kv_text
from .present import STATUS_WORD, WINDINGS, branch_label, end_text
from .schema import PowerFlowResult

RANK = {"ok": 0, "caution": 1, "alarm": 2}
MARK = {"alarm": "✖ ", "caution": "▲ "}  # tanda status label; juga dipakai ui/canvas (diagram dan peta)
TONE = {"ok": "", "caution": "ca", "alarm": "al"}  # nada ChipItem
SEVERITY_WORD = {"alarm": "Galat", "caution": "Waspada", "info": "Info"}

STALE_TEXT = "Hasil aliran daya usang, label hasil disembunyikan."
DETAIL_STALE_TEXT = "Hasil aliran daya usang, rincian hasil elemen disembunyikan. Tekan F5 untuk menghitung ulang."
DETAIL_KINDS = ("bus", "line", "trafo", "trafo3", "gen")  # jenis elemen yang memiliki hasil; beban dan kapasitor tidak


def worst(*statuses: str) -> str:
    """Status terparah dari beberapa status (ok < caution < alarm); nilai tak dikenal dianggap ok."""
    return max(statuses, key=lambda s: RANK.get(s, 0), default="ok")


@dataclass(frozen=True)
class Tag:
    """Isi satu label hasil pada kanvas."""

    text: str  # isi label tanpa tanda status
    short: str  # isi ringkas untuk peta
    status: str  # ok | caution | alarm
    tip: str  # tooltip, beberapa baris
    forward: Optional[bool] = None  # cabang: True bila daya mengalir dari ujung a ke ujung b

    @property
    def tone(self) -> str:
        return TONE[self.status]

    @property
    def mark(self) -> str:
        return MARK.get(self.status, "")

    @property
    def label(self) -> str:
        return self.mark + self.text


@dataclass(frozen=True)
class Detail:
    """Rincian hasil satu elemen untuk panel properti.

    cards: paling banyak dua kartu bacaan (label, nilai, satuan, status, kata status, petunjuk), bentuk yang sama
    dengan engine.present.cards. rows: baris rincian (label, nilai, satuan). banner: (nada, teks) bila elemen tidak
    memiliki hasil. findings: temuan perhitungan (PFxx) pada elemen itu, terparah lebih dulu.
    Objek ini dapat dibandingkan, sehingga antarmuka tahu kapan bagian hasilnya perlu digambar ulang.
    """

    note: str
    banner: Optional[tuple] = None
    cards: tuple = ()
    rows: tuple = ()
    findings: tuple = ()


def _mw(v: float) -> str:
    return fm(abs(v), 0 if abs(v) >= 10 else 1)


def _q_flow(br) -> tuple:
    """Arah aliran daya reaktif cabang: (besar Mvar, dari, ke).

    Daya reaktif tidak selalu searah daya aktif: pada ujung kirim daya aktif, nilai negatif berarti reaktif mengalir
    ke arah sebaliknya. Nilai yang bulat ke nol pada satu desimal ditulis searah daya aktif.
    """
    fwd = br.p_from_mw >= br.p_to_mw
    q = br.q_from_mvar if fwd else br.q_to_mvar
    a, b = (br.a, br.b) if fwd else (br.b, br.a)
    if q < -0.05:
        a, b = b, a
    return abs(q), a, b


def _heaviest(ws: list) -> Optional[tuple]:
    """(belitan, hasil) dengan pembebanan terbesar di antara belitan berating; None bila tidak ada yang berating."""
    rated = [w for w in ws if w[1].loading_pct is not None]
    return max(rated, key=lambda w: w[1].loading_pct) if rated else None


def _winding_flow(br) -> str:
    """Arah daya aktif belitan terhadap busnya, mis. "dari H ke trafo"."""
    return f"dari {code(br.a)} ke trafo" if br.p_from_mw >= 0 else f"dari trafo ke {code(br.a)}"


class Overlay:
    """Hasil aliran daya yang sudah diindeks untuk digambar: tingkat dan catatan temuan per elemen."""

    def __init__(self, result: PowerFlowResult):
        self.result = result
        # simpul gabungan (saklar bus-bus tertutup): anggota -> wakil, dan wakil -> anggota (urutan model)
        self.merged: dict = dict(getattr(result, "merged", {}) or {})
        self.members: dict = defaultdict(list)
        for bid in result.buses:
            if bid in self.merged:
                self.members[self.merged[bid]].append(bid)
        self.levels: dict = {}  # {(jenis, id): 'caution' | 'alarm'}, hanya temuan yang menandai elemen
        self.notes: dict = defaultdict(list)  # {(jenis, id): [baris tooltip]}
        for i in result.issues:
            key = (i.k, i.id)
            self.notes[key].append(f"{SEVERITY_WORD.get(i.sev, i.sev)}: {i.msg}")
            if i.sev in ("alarm", "caution"):
                self.levels[key] = worst(self.levels.get(key, "ok"), i.sev)

    # ------------------------------------------------------------ status
    def level(self, kind: str, ident: str) -> str:
        return self.levels.get((kind, ident), "ok")

    def bus_status(self, bus_id: str) -> Optional[str]:
        """Status untuk mewarnai bus: terparah antara batas tegangan dan temuan. None bila bus tanpa hasil."""
        b = self.result.buses.get(bus_id)
        if b is None:
            return "alarm" if bus_id in self.result.unsolved_buses else None
        return worst(b.status, self.level("bus", bus_id))

    def branch_status(self, kind: str, ident: str) -> Optional[str]:
        if kind == "trafo3":
            ws = self.windings(ident)
            return worst(*(br.status for _s, br in ws), self.level(kind, ident)) if ws else None
        br = self.result.branches.get(f"{kind}:{ident}")
        return None if br is None else worst(br.status, self.level(kind, ident))

    def windings(self, ident: str) -> list:
        """Hasil belitan trafo tiga belitan `ident`: [(belitan, BranchResult)] urutan HV, MV, LV; kosong bila tanpa hasil."""
        out = []
        for side in WINDINGS:
            br = self.result.branches.get(f"trafo3:{ident}:{side}")
            if br is not None:
                out.append((side, br))
        return out

    # ------------------------------------------------------------ label kanvas
    def bus(self, bus_id: str) -> Optional[Tag]:
        b = self.result.buses.get(bus_id)
        notes = self.notes.get(("bus", bus_id), [])
        if b is None:
            if bus_id not in self.result.unsolved_buses:
                return None
            tip = "\n".join([f"{code(bus_id)}: pulau tidak terhitung, bebannya tidak terlayani", *notes])
            return Tag("tanpa hasil", "tanpa hasil", self.bus_status(bus_id), tip)
        text = f"{fm(b.vm_pu, 3)} pu"
        lines = [f"{b.name}, {code(b.id)}, {kv_text(b.kv)} kV", f"Tegangan {text}, {fm(b.vm_kv, 1)} kV, sudut {fm(b.va_deg, 1)}°"]
        rep = self.merged.get(bus_id)
        if rep is not None:
            # pembangkitan dan beban simpul gabungan hanya pada bus wakil, supaya tidak terbaca ganda
            lines.append(f"Tergabung ke {code(rep)} oleh saklar tertutup; pembangkitan dan beban simpul dicatat pada {code(rep)}")
        else:
            if self.members.get(bus_id):
                joined = ", ".join(code(m) for m in self.members[bus_id])
                lines.append(f"Simpul gabungan dengan {joined} oleh saklar tertutup; pembangkitan dan beban untuk seluruh simpul")
            if b.p_gen_mw or b.q_gen_mvar:
                lines.append(f"Pembangkitan {fm(b.p_gen_mw, 1)} MW, {fm(b.q_gen_mvar, 1)} Mvar")
            if b.p_load_mw or b.q_load_mvar:
                lines.append(f"Beban {fm(b.p_load_mw, 1)} MW, {fm(b.q_load_mvar, 1)} Mvar")
        return Tag(text, text, self.bus_status(bus_id), "\n".join(lines + notes))

    def site(self, bus_ids: list) -> Optional[Tag]:
        """Label satu lokasi GI pada peta: bus terparah di lokasi itu (status, lalu simpangan tegangan terbesar).

        Lokasi dengan beberapa bus menyebut kode bus yang ditampilkan; tooltip merinci semua bus.
        """
        tags = [(bid, self.bus(bid)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None

        def severity(item) -> tuple:
            bid, t = item
            b = self.result.buses.get(bid)
            return (RANK[t.status], abs(b.vm_pu - 1.0) if b else 1.0)

        bid, t = max(tags, key=severity)
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags))

    def branch(self, kind: str, ident: str) -> Optional[Tag]:
        if kind == "trafo3":
            return self.trafo3(ident)
        br = self.result.branches.get(f"{kind}:{ident}")
        if br is None:
            return None
        send = max(br.p_from_mw, br.p_to_mw)  # daya di ujung pengirim; jumlah kedua ujung adalah rugi
        fwd = br.p_from_mw >= br.p_to_mw
        flow = f"{_mw(send)} MW"
        if br.loading_pct is None:
            text = short = flow
        else:
            text = f"{flow} · {fm(br.loading_pct, 0)} %"
            short = f"{fm(br.loading_pct, 0)} %"
        a, b = (br.a, br.b) if fwd else (br.b, br.a)
        q, qa, qb = _q_flow(br)
        lines = [
            f"{branch_label(br)}, {end_text(br, br.a)}–{end_text(br, br.b)}",
            f"Aliran {flow}, dari {end_text(br, a)} ke {end_text(br, b)}",
            f"Reaktif {fm(q, 1)} Mvar, dari {end_text(br, qa)} ke {end_text(br, qb)}",
            f"Rugi {fm(br.loss_mw, 2)} MW, {fm(br.loss_mvar, 2)} Mvar",
        ]
        if br.loading_pct is None:
            lines.append("Pembebanan tidak dinilai karena rating belum diisi")
        else:
            lines.append(f"Pembebanan {fm(br.loading_pct, 1)} % dari {fm(br.rating_mva, 0)} MVA (arus puncak {fm(br.s_max_mva, 1)} MVA)")
        return Tag(text, short, self.branch_status(kind, ident), "\n".join(lines + self.notes.get((kind, ident), [])), fwd)

    def trafo3(self, ident: str) -> Optional[Tag]:
        """Label trafo tiga belitan: pembebanan belitan terberat, mis. "MV 85 %" (tanpa rating: aliran belitan HV).
        Status terparah dari ketiga belitan dan temuan trafo itu; tooltip merinci tiap belitan dengan busnya."""
        ws = self.windings(ident)
        if not ws:
            return None
        top = _heaviest(ws)
        if top is None:
            br = ws[0][1]
            text = f"{_mw(max(br.p_from_mw, br.p_to_mw))} MW"
        else:
            text = f"{top[0].upper()} {fm(top[1].loading_pct, 0)} %"
        lines = [f"{ident}, trafo 3 belitan {'–'.join(code(br.a) for _s, br in ws)}"]
        for side, br in ws:
            load = (f"pembebanan {fm(br.loading_pct, 1)} % dari {fm(br.rating_mva, 0)} MVA" if br.loading_pct is not None
                    else "pembebanan tidak dinilai karena MVA belitan belum diisi")
            lines.append(f"Belitan {side.upper()} ({code(br.a)}): {fm(abs(br.p_from_mw), 1)} MW {_winding_flow(br)}, {load}")
        loss_p, loss_q = sum(br.loss_mw for _s, br in ws), sum(br.loss_mvar for _s, br in ws)
        lines.append(f"Rugi {fm(loss_p, 2)} MW, {fm(loss_q, 2)} Mvar")
        return Tag(text, text, self.branch_status("trafo3", ident), "\n".join(lines + self.notes.get(("trafo3", ident), [])))

    # ------------------------------------------------------------ rincian pada panel properti
    def detail(self, kind: str, e) -> Optional[Detail]:
        """Rincian hasil elemen `e` (objek model) untuk panel properti; None untuk jenis tanpa hasil (beban, kapasitor).

        Elemen tanpa hasil (rencana, pensiun, atau pada pulau yang tidak terhitung) mendapat spanduk yang menyebut
        sebabnya dan tidak mendapat angka. Temuan perhitungan pada elemen itu selalu ikut.
        """
        if kind not in DETAIL_KINDS:
            return None
        res = self.result
        note = f"Varian {res.year}, beban {fm(res.level * 100, 0)} %."
        findings = tuple(i for i in res.issues if i.k == kind and i.id == e.id)
        if kind == "bus":
            built = self._bus_detail(e.id)
        elif kind == "gen":
            built = self._gen_detail(e.id)
        elif kind == "trafo3":
            built = self._trafo3_detail(e.id)
        else:
            built = self._branch_detail(kind, e.id)
        if built is None:
            return Detail(note, self.missing(kind, e), findings=findings)
        return Detail(note, None, built[0], built[1], findings)

    def _bus_detail(self, bus_id: str) -> Optional[tuple]:
        b = self.result.buses.get(bus_id)
        if b is None:
            return None
        cards = (
            ("Tegangan", fm(b.vm_pu, 3), "pu", b.status, STATUS_WORD[b.status], f"{fm(b.vm_kv, 1)} kV"),
            ("Sudut", fm(b.va_deg, 1), "°", "", "", "terhadap bus slack"),
        )
        rows = [("Tipe dipakai perhitungan", b.kind, "")]
        islands = self.result.islands
        if len(islands) > 1:
            pos = next((n for n, isl in enumerate(islands, 1) if isl.index == b.island), None)
            if pos is not None:
                rows.append(("Pulau jaringan", f"{pos} dari {len(islands)}", ""))
        rep = self.merged.get(bus_id)
        if rep is not None:  # pembangkitan dan beban simpul gabungan tampil pada bus wakil saja
            rows.append(("Tergabung ke", code(rep), ""))
            return cards, tuple(rows)
        if self.members.get(bus_id):
            rows.append(("Simpul gabungan dengan", ", ".join(code(m) for m in self.members[bus_id]), ""))
        if b.p_gen_mw or b.q_gen_mvar:
            rows += [("Pembangkitan", fm(b.p_gen_mw, 1), "MW"), ("Pembangkitan reaktif", fm(b.q_gen_mvar, 1), "Mvar")]
        if b.p_load_mw or b.q_load_mvar:
            rows += [("Beban", fm(b.p_load_mw, 1), "MW"), ("Beban reaktif", fm(b.q_load_mvar, 1), "Mvar")]
        return cards, tuple(rows)

    def _trafo3_detail(self, ident: str) -> Optional[tuple]:
        ws = self.windings(ident)
        if not ws:
            return None
        top = _heaviest(ws)
        if top is None:
            load = ("Pembebanan terberat", "–", "%", "offline", "Tanpa rating", "Isi MVA belitan untuk menilai pembebanan")
        else:
            side, br = top
            word = STATUS_WORD[br.status]
            load = ("Pembebanan terberat", fm(br.loading_pct, 1), "%", br.status, word, f"belitan {side.upper()}, dari {fm(br.rating_mva, 0)} MVA")
        side, br = ws[0]
        flow = (f"Aliran daya {side.upper()}", fm(abs(br.p_from_mw), 1), "MW", "", "", _winding_flow(br))
        rows = []
        for side, br in ws:
            head = f"Belitan {side.upper()} ({code(br.a)})"
            rows.append((f"{head}, {_winding_flow(br)}", fm(abs(br.p_from_mw), 1), "MW"))
            rows.append((f"{head}, pembebanan", "–" if br.loading_pct is None else fm(br.loading_pct, 1), "%"))
        rows.append(("Rugi aktif", fm(sum(br.loss_mw for _s, br in ws), 2), "MW"))
        rows.append(("Rugi reaktif", fm(sum(br.loss_mvar for _s, br in ws), 2), "Mvar"))
        return (load, flow), tuple(rows)

    def _branch_detail(self, kind: str, ident: str) -> Optional[tuple]:
        br = self.result.branches.get(f"{kind}:{ident}")
        if br is None:
            return None
        fwd = br.p_from_mw >= br.p_to_mw
        send, recv = max(br.p_from_mw, br.p_to_mw), min(br.p_from_mw, br.p_to_mw)
        a, b = (br.a, br.b) if fwd else (br.b, br.a)
        q, qa, qb = _q_flow(br)
        if br.loading_pct is None:
            load = ("Pembebanan", "–", "%", "offline", "Tanpa rating", "Isi rating untuk menilai pembebanan")
        else:
            word = STATUS_WORD[br.status]
            load = ("Pembebanan", fm(br.loading_pct, 1), "%", br.status, word, f"dari {fm(br.rating_mva, 0)} MVA")
        cards = (("Aliran daya aktif", fm(abs(send), 1), "MW", "", "", f"dari {end_text(br, a)} ke {end_text(br, b)}"), load)
        rows = (
            (f"Daya reaktif, {end_text(br, qa)} ke {end_text(br, qb)}", fm(q, 1), "Mvar"),
            ("Daya aktif, ujung terima", fm(abs(recv), 1), "MW"),
            ("Rugi aktif", fm(br.loss_mw, 2), "MW"),
            ("Rugi reaktif", fm(br.loss_mvar, 2), "Mvar"),
            ("Daya semu puncak", fm(br.s_max_mva, 1), "MVA"),
        )
        return cards, rows

    def _gen_detail(self, gen_id: str) -> Optional[tuple]:
        g = self.result.gens.get(gen_id)
        if g is None:
            return None
        hint = "pada bus slack, mengikuti kebutuhan pulau" if g.slack else f"dari kapasitas {fm(g.cap_mw, 0)} MW"
        cards = (
            ("Daya aktif", fm(g.p_mw, 1), "MW", "", "", hint),
            ("Daya reaktif", fm(g.q_mvar, 1), "Mvar", "", "", f"pada bus {code(g.bus)}"),
        )
        rows = []
        if g.cap_mw > 0:
            rows.append(("Faktor muat", fm(g.p_mw / g.cap_mw * 100, 0), "%"))
        rows.append(("Daya tersedia", fm(g.avail_mw, 1), "MW"))
        return cards, tuple(rows)

    def missing(self, kind: str, e) -> tuple:
        """Spanduk (nada, teks) untuk elemen yang tidak memiliki hasil, menurut sebab yang paling dekat. Dipakai juga
        ekspor untuk jenis tanpa rincian panel properti (shunt)."""
        res = self.result
        name = KIND_NAME[kind]
        if res.status == "blocked":
            return ("alarm", "Perhitungan tidak dijalankan karena data model belum lengkap. Lihat temuan pada tab Aliran daya.")
        cod, ret = getattr(e, "cod", None), getattr(e, "ret", None)
        if cod is not None and cod > res.year:
            return ("offline", f"{name} ini baru beroperasi pada {cod}, jadi belum dihitung pada varian {res.year}.")
        if ret is not None and ret <= res.year:
            return ("offline", f"{name} ini pensiun pada {ret}, jadi tidak dihitung pada varian {res.year}.")
        why = (getattr(res, "excluded", None) or {}).get(f"{kind}:{getattr(e, 'id', '')}")
        if why is not None:  # keadaan saklar yang disengaja, bukan galat data
            return ("offline", f"{name} ini {why}.")
        ends = {
            "bus": (getattr(e, "id", None),), "gen": (getattr(e, "bus", None),), "cap": (getattr(e, "bus", None),),
            "trafo3": (getattr(e, "hv", None), getattr(e, "mv", None), getattr(e, "lv", None)),
        }.get(kind, (getattr(e, "a", None), getattr(e, "b", None)))
        if any(x in res.unsolved_buses for x in ends):
            tail = " Beban pada pulau itu tidak terlayani." if kind == "bus" else ""
            return ("alarm", f"{name} ini berada pada pulau jaringan yang tidak terhitung, sehingga tidak ada hasil.{tail}")
        return ("caution", f"{name} ini tidak termasuk dalam perhitungan. Periksa temuan pada tab Validasi.")


# ---------------------------------------------------------------- kolom hasil pada tabel data
def _bus_res(ctx, e):
    return ctx.res.result.buses.get(e.id) if ctx.res else None


def _branch_res(kind: str):
    def get(ctx, e):
        return ctx.res.result.branches.get(f"{kind}:{e.id}") if ctx.res else None

    return get


def _gen_res(ctx, e):
    return ctx.res.result.gens.get(e.id) if ctx.res else None


def _marked(status: str, text: str) -> str:
    return MARK.get(status, "") + text


def _vm_text(e, c):
    b = _bus_res(c, e)
    return "–" if b is None else _marked(b.status, fm(b.vm_pu, 3))


def _va_text(e, c):
    b = _bus_res(c, e)
    return "–" if b is None else fm(b.va_deg, 1)


def _send(br) -> float:
    return max(br.p_from_mw, br.p_to_mw)


def _flow_text(get):
    def text(e, c):
        br = get(c, e)
        if br is None:
            return "–"
        return ("→ " if br.p_from_mw >= br.p_to_mw else "← ") + fm(abs(_send(br)), 1)

    return text


def _load_text(get):
    def text(e, c):
        br = get(c, e)
        if br is None or br.loading_pct is None:
            return "–"
        return _marked(br.status, fm(br.loading_pct, 1))

    return text


def _num_sort(get, field_name: str):
    def key(e, c):
        r = get(c, e)
        return None if r is None else getattr(r, field_name)

    return key


def _tone(get, attr: str = "status"):
    def tone(e, c):
        r = get(c, e)
        return "ok" if r is None else getattr(r, attr)

    return tone


def _branch_cols(kind: str) -> tuple:
    get = _branch_res(kind)
    return (
        Col("r_p", "P MW", 70, "n", 1, text=_flow_text(get), sort=lambda e, c: (lambda br: None if br is None else abs(_send(br)))(get(c, e))),
        Col("r_ld", "Muat %", 76, "n", 1, text=_load_text(get), sort=_num_sort(get, "loading_pct"), tone=_tone(get)),
    )


RESULT_COLS = {
    "bus": (
        Col("r_vm", "V pu", 76, "n", 3, text=_vm_text, sort=_num_sort(_bus_res, "vm_pu"), tone=_tone(_bus_res)),
        Col("r_va", "Sudut °", 78, "n", 1, text=_va_text, sort=_num_sort(_bus_res, "va_deg")),
    ),
    "line": _branch_cols("line"),
    "trafo": _branch_cols("trafo"),
    "gen": (
        Col("r_p", "P MW", 70, "n", 1, text=lambda e, c: "–" if _gen_res(c, e) is None else fm(_gen_res(c, e).p_mw, 1), sort=_num_sort(_gen_res, "p_mw")),
        Col("r_q", "Q Mvar", 78, "n", 1, text=lambda e, c: "–" if _gen_res(c, e) is None else fm(_gen_res(c, e).q_mvar, 1), sort=_num_sort(_gen_res, "q_mvar")),
    ),
}


TABLE_COLUMNS_TEXT = {"bus": "V dan Sudut", "line": "P dan Muat", "trafo": "P dan Muat", "gen": "P dan Q"}


def table_note(status: str, level: float, kind: str) -> str:
    """Catatan di atas tabel tentang kolom hasil. status: none | fresh | stale (UiState.pf_status)."""
    if kind not in RESULT_COLS:
        return ""
    if status == "fresh":
        return f"Kolom {TABLE_COLUMNS_TEXT[kind]} berasal dari hasil aliran daya beban {fm(level * 100, 0)} % dan tidak dapat disunting."
    if status == "stale":
        return "Kolom hasil aliran daya disembunyikan karena hasilnya usang. Tekan F5 untuk menghitung ulang."
    return ""


def table_cols(kind: str, base: tuple, overlay: Optional[Overlay]) -> tuple:
    """Kolom tabel untuk satu jenis elemen: kolom bawaan, ditambah kolom hasil (sebelum Status) bila hasil sah."""
    extra = RESULT_COLS.get(kind)
    if overlay is None or not extra:
        return base
    return base[:-1] + extra + base[-1:]

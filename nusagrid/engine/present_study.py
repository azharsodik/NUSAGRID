"""Model tampilan hasil hubung singkat dan aliran daya tak seimbang, tanpa Qt.

Sama dengan engine.present (aliran daya) dan engine.overlay: teks, angka, status, dan label kanvas disusun di sini
supaya dapat diuji tanpa layar. Antarmuka hanya menggambarnya.

Bentuk yang dipakai bersama:
  kartu   (label, nilai, satuan, status, kata status, petunjuk), sama dengan present.cards
  tabel   Table(kolom, baris); baris = Cell per kolom, status baris, dan elemen yang dipilih saat baris diklik
  label   overlay.Tag; kelas ScOverlay dan UbOverlay memiliki antarmuka yang sama dengan overlay.Overlay
          (bus, site, branch, bus_status, branch_status), sehingga kanvas dapat menggambar hasil studi mana pun
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

from ..fmt import code, fm, kv_text
from .overlay import RANK, SEVERITY_WORD, Tag, worst
from .postprocess import model_hash
from .present import ISLAND_STATUS, STATUS_WORD, IslandRow, local_time, sci

PHASE = ("A", "B", "C")
SEV_ORDER = {"alarm": 0, "caution": 1, "info": 2}

# Pilihan studi pada tab Analisis: (kunci, nama)
STUDIES = (("pf", "Aliran daya"), ("sc", "Hubung singkat"), ("ub", "Tak seimbang"))
STUDY_NAME = dict(STUDIES)
SC_CASES = (("max", "Maksimum"), ("min", "Minimum"))
SC_CASE_NAME = dict(SC_CASES)
FAULT_SHORT = {"3ph": "3F", "2ph": "2F", "1ph": "1F"}
FAULT_LONG = {"3ph": "3 fasa", "2ph": "2 fasa", "1ph": "1 fasa ke tanah"}

STALE_TEXT = {
    "pf": "Hasil aliran daya usang, label hasil disembunyikan.",
    "sc": "Hasil hubung singkat usang, label hasil disembunyikan.",
    "ub": "Hasil aliran daya tak seimbang usang, label hasil disembunyikan.",
}


@dataclass(frozen=True)
class Column:
    title: str
    width: int  # 0 = mengisi sisa lebar
    align: str = "right"  # left | right
    unit: str = ""


@dataclass(frozen=True)
class Cell:
    text: str
    status: str = "ok"  # ok | caution | alarm; sel bertanda ▲ atau ✖ dan berwarna


@dataclass(frozen=True)
class TableRow:
    cells: tuple
    status: str  # status baris, untuk tanda pada kolom pertama
    kind: str  # jenis elemen yang dipilih saat baris diklik
    id: str
    tip: str = ""


@dataclass(frozen=True)
class Table:
    columns: tuple
    rows: tuple
    note: str = ""


def sort_issues(issues: list) -> list:
    """Temuan terparah lebih dulu; urutan asli dipertahankan di dalam tingkat yang sama."""
    return sorted(issues, key=lambda i: SEV_ORDER.get(i.sev, 3))


def bad_count(issues: list) -> tuple:
    """(jumlah galat dan peringatan, ada galat?) untuk lencana tab."""
    bad = [i for i in issues if i.sev in ("alarm", "caution")]
    return len(bad), any(i.sev == "alarm" for i in bad)


def _violation_card(issues: list, rules: tuple, hint: str) -> tuple:
    viol = [i for i in issues if i.rule in rules]
    n_alarm = sum(1 for i in viol if i.sev == "alarm")
    tone = "alarm" if n_alarm else ("caution" if viol else "ok")
    word = "Ada galat" if n_alarm else ("Perlu ditinjau" if viol else "Normal")
    return ("Pelanggaran", str(len(viol)), "item", tone, word, hint)


# ================================================================== hubung singkat
def sc_is_current(res, net, year: int, case: str) -> bool:
    if res is None:
        return False
    return res.year == year and res.case == case and res.meta.get("model_hash") == model_hash(net)


def _fault_of_max(b) -> Optional[str]:
    vals = [(f, v) for f, v in b.ikss_ka.items() if v is not None]
    return max(vals, key=lambda x: x[1])[0] if vals else None


def sc_cards(res) -> list:
    """Empat kartu: Ik" 3 fasa terbesar, Ik" 1 fasa terbesar, Sk" terbesar, dan beban kapasitas pemutus."""
    if not res.buses:
        return []
    out = []
    for f in ("3ph", "1ph"):
        if f not in res.faults:
            continue
        b = res.max_bus(f)
        if b is None:
            continue
        out.append((f'Ik" {FAULT_LONG[f].split(" ke ")[0]} maks.', fm(b.ikss_ka[f], 2), "kA", "ok", "Informasi", f"{b.name}, {code(b.id)}"))
    with_sk = [b for b in res.buses.values() if b.skss_mva is not None]
    if with_sk:
        b = max(with_sk, key=lambda x: x.skss_mva)
        out.append(('Sk" maks.', fm(b.skss_mva, 0), "MVA", "ok", "Informasi", f"3 fasa, {code(b.id)}"))
    rated = [b for b in res.buses.values() if b.duty_pct is not None]
    if rated:
        b = max(rated, key=lambda x: x.duty_pct)
        out.append(("Beban pemutus maks.", fm(b.duty_pct, 0), "%", b.status, STATUS_WORD[b.status], f"{code(b.id)}, kapasitas {fm(b.ib_ka, 1)} kA"))
    else:
        out.append(("Beban pemutus maks.", "–", "%", "offline", "Belum dinilai", "Kapasitas pemutus bus belum diisi"))
    return out


def sc_table(res) -> Table:
    """Arus hubung singkat per bus, tegangan tertinggi lebih dulu lalu arus terbesar."""
    cols = [Column("Bus", 0, "left")]
    for f in res.faults:
        cols.append(Column(FAULT_SHORT[f], 48, unit="kA"))
    cols.append(Column("PMT", 52, unit="%"))
    rows = []
    for b in sorted(res.buses.values(), key=lambda x: (-x.kv, -(x.ik_max() or 0.0))):
        cells = [Cell(f"{code(b.id)} · {kv_text(b.kv)} kV")]
        top = _fault_of_max(b)
        for f in res.faults:
            v = b.ikss_ka.get(f)
            # bila kapasitas pemutus dilampaui, sel gangguan penentunya ikut bertanda
            cells.append(Cell("–" if v is None else fm(v, 2), b.status if f == top else "ok"))
        cells.append(Cell("–" if b.duty_pct is None else fm(b.duty_pct, 0), b.status))
        rows.append(TableRow(tuple(cells), b.status, "bus", b.id, _sc_tip(res, b)))
    for bid in res.unsolved_buses:
        cells = [Cell(code(bid))] + [Cell("–") for _ in res.faults] + [Cell("–")]
        rows.append(TableRow(tuple(cells), "caution", "bus", bid, f"{code(bid)}: tidak dihitung, pulau tanpa sumber"))
    note = ("Ik\" awal simetris (kA) per jenis gangguan. PMT: Ik\" terbesar terhadap kapasitas pemutus bus. "
            "Arahkan kursor ke baris untuk ip, Ith, dan Sk\".")
    return Table(tuple(cols), tuple(rows), note)


def _sc_tip(res, b) -> str:
    lines = [f"{b.name}, {code(b.id)}, {kv_text(b.kv)} kV, kasus {SC_CASE_NAME.get(res.case, res.case).lower()}"]
    for f in res.faults:
        v = b.ikss_ka.get(f)
        lines.append(f'Ik" {FAULT_LONG[f]}: ' + ("tidak dihitung" if v is None else f"{fm(v, 2)} kA"))
    if b.skss_mva is not None:
        lines.append(f'Sk" 3 fasa {fm(b.skss_mva, 0)} MVA')
    if b.ip_ka is not None:
        lines.append(f"Arus puncak ip {fm(b.ip_ka, 2)} kA")
    if b.ith_ka is not None:
        lines.append(f"Arus termal Ith {fm(b.ith_ka, 2)} kA ({fm(res.meta.get('tk_s', 1.0), 1)} s)")
    if b.duty_pct is not None:
        lines.append(f"Kapasitas pemutus {fm(b.ib_ka, 1)} kA, terpakai {fm(b.duty_pct, 0)} %")
    else:
        lines.append("Kapasitas pemutus belum diisi")
    return "\n".join(lines)


def sc_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return ("caution", "Model, varian, atau kasus berubah sejak hasil ini dihitung. Hitung ulang untuk memperbarui.")
    if res.status == "blocked":
        return ("alarm", "Perhitungan tidak dijalankan karena data belum lengkap. Perbaiki temuan di bawah, lalu hitung ulang.")
    if res.status == "partial":
        return ("caution", f"{len(res.unsolved_buses)} bus tidak terhitung (pulau tanpa sumber atau perhitungan gagal). "
                           "Lihat temuan di bawah.")
    return None


def sc_headline(res) -> str:
    if res.status == "blocked":
        return "Hubung singkat tidak dijalankan: data model belum lengkap. Lihat temuan pada tab Analisis."
    case = SC_CASE_NAME.get(res.case, res.case).lower()
    b = res.max_bus("3ph") if "3ph" in res.faults else None
    head = f"Hubung singkat {res.year}, kasus {case}"
    if b is not None:
        head += f': Ik" 3 fasa terbesar {fm(b.ikss_ka["3ph"], 2)} kA di {code(b.id)}'
    n = sum(1 for i in res.issues if i.rule in ("SC03", "SC04"))
    tail = f"{n} bus melewati ambang kapasitas pemutus" if n else "tanpa pelanggaran kapasitas pemutus"
    if res.status == "partial":
        tail += f", {len(res.unsolved_buses)} bus tidak terhitung"
    return f"{head}, {tail}."


def sc_basis_rows(res) -> list:
    m = res.meta
    return [
        ("Mesin hitung", m.get("engine", ""), False),
        ("Metode", m.get("method", ""), False),
        ("Kasus", SC_CASE_NAME.get(m.get("case"), m.get("case")), False),
        ("Faktor tegangan c", m.get("c_factor", ""), False),
        ("Jenis gangguan", ", ".join(m.get("faults", [])), False),
        ("Lama gangguan untuk Ith", f"{fm(m.get('tk_s', 1.0), 1)} s", False),
        ("Varian", str(m.get("year", res.year)), False),
        ("Dihitung", local_time(m.get("time", "")), False),
        ("Sidik model", str(m.get("model_hash", ""))[:12], True),
        ("Validasi mesin", m.get("validation", ""), False),
    ]


class ScOverlay:
    """Label hasil hubung singkat pada kanvas: Ik" terbesar di bus; cabang tanpa label."""

    def __init__(self, result):
        self.result = result
        self.levels: dict = {}
        self.notes: dict = defaultdict(list)
        for i in result.issues:
            if i.rule == "SC01":
                continue  # nilai tipikal: tercantum pada tab Analisis, terlalu ramai untuk tooltip
            self.notes[(i.k, i.id)].append(f"{SEVERITY_WORD.get(i.sev, i.sev)}: {i.msg}")
            if i.sev in ("alarm", "caution"):
                self.levels[(i.k, i.id)] = worst(self.levels.get((i.k, i.id), "ok"), i.sev)

    def bus_status(self, bus_id: str) -> Optional[str]:
        b = self.result.buses.get(bus_id)
        if b is None:
            return "caution" if bus_id in self.result.unsolved_buses else None
        return worst(b.status, self.levels.get(("bus", bus_id), "ok"))

    def branch_status(self, _kind: str, _ident: str) -> Optional[str]:
        return None

    def branch(self, _kind: str, _ident: str) -> Optional[Tag]:
        return None

    def bus(self, bus_id: str) -> Optional[Tag]:
        res = self.result
        b = res.buses.get(bus_id)
        notes = self.notes.get(("bus", bus_id), [])
        if b is None:
            if bus_id not in res.unsolved_buses:
                return None
            tip = "\n".join([f"{code(bus_id)}: tidak dihitung", *notes])
            return Tag("tanpa hasil", "tanpa hasil", "caution", tip)
        f = _fault_of_max(b)
        if f is None:
            return Tag("tanpa hasil", "tanpa hasil", self.bus_status(bus_id), _sc_tip(res, b))
        v = fm(b.ikss_ka[f], 1)
        return Tag(f"{v} kA {FAULT_SHORT[f]}", f"{v} kA", self.bus_status(bus_id), "\n".join([_sc_tip(res, b), *notes]))

    def site(self, bus_ids: list) -> Optional[Tag]:
        tags = [(bid, self.bus(bid)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None

        def severity(item) -> tuple:
            bid, t = item
            b = self.result.buses.get(bid)
            return (RANK[t.status], (b.ik_max() or 0.0) if b else 0.0)

        bid, t = max(tags, key=severity)
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags))


# ================================================================== aliran daya tak seimbang
def ub_is_current(res, net, year: int, level: float) -> bool:
    if res is None:
        return False
    return res.year == year and abs(res.level - level) < 1e-9 and res.meta.get("model_hash") == model_hash(net)


def _vmin(res):
    """(bus, fasa, tegangan) dengan tegangan fasa terendah, atau None."""
    best = None
    for b in res.buses.values():
        for p, v in enumerate(b.vm_pu):
            if best is None or v < best[2]:
                best = (b, p, v)
    return best


def ub_cards(res) -> list:
    """Empat kartu: ketidakseimbangan tegangan terbesar, tegangan fasa terendah, pembebanan fasa terbesar, pelanggaran."""
    if not res.buses:
        return []
    limit = res.meta.get("vuf_limit_pct", 2.0)
    b = res.max_vuf()
    st = "caution" if b.vuf_pct > limit else "ok"
    out = [("VUF maks.", fm(b.vuf_pct, 2), "%", st, STATUS_WORD[st], f"{code(b.id)}, batas {fm(limit, 1)} %")]
    bus, p, v = _vmin(res)
    out.append(("Tegangan fasa min.", fm(v, 3), "pu", bus.status, STATUS_WORD[bus.status], f"Fasa {PHASE[p]}, {code(bus.id)}"))
    rated = [br for br in res.branches.values() if br.rated]
    if rated:
        br = max(rated, key=lambda x: x.loading_max())
        ph = PHASE[br.loading_pct.index(br.loading_max())]
        out.append(("Pembebanan maks.", fm(br.loading_max(), 0), "%", br.status, STATUS_WORD[br.status], f"Fasa {ph}, {br.id}"))
    else:
        out.append(("Pembebanan maks.", "–", "%", "offline", "Tanpa rating", "Tidak ada cabang berating"))
    out.append(_violation_card(res.issues, ("UB05", "UB06", "UB07"), "Ketidakseimbangan, tegangan, pembebanan"))
    return out


def ub_phase_rows(res) -> list:
    """Beban per fasa pada pulau yang dihitung: (label, nilai, satuan)."""
    if not res.load_mw:
        return []
    rows = [(f"Beban fasa {PHASE[i]}", fm(res.load_mw.get(p, 0.0), 1), "MW") for i, p in enumerate(("a", "b", "c"))]
    vals = [res.load_mw.get(p, 0.0) for p in ("a", "b", "c")]
    mean = sum(vals) / 3
    if mean > 0:
        rows.append(("Simpangan fasa terbesar", fm(max(abs(v - mean) for v in vals) / mean * 100, 1), "%"))
    return rows


def ub_bus_table(res) -> Table:
    cols = (Column("Bus", 0, "left"), Column("Va", 48, unit="pu"), Column("Vb", 48, unit="pu"), Column("Vc", 48, unit="pu"), Column("VUF", 48, unit="%"))
    limit = res.meta.get("vuf_limit_pct", 2.0)
    v_sev = {i.id: i.sev for i in res.issues if i.rule == "UB06"}  # status tegangan fasa terburuk per bus
    rows = []
    for b in sorted(res.buses.values(), key=lambda x: (-x.kv, x.id)):
        worst_p = max(range(3), key=lambda p: abs(b.vm_pu[p] - 1.0))
        cells = [Cell(f"{code(b.id)} · {kv_text(b.kv)} kV")]
        for p, v in enumerate(b.vm_pu):
            cells.append(Cell(fm(v, 3), v_sev.get(b.id, "ok") if p == worst_p else "ok"))
        cells.append(Cell(fm(b.vuf_pct, 2), "caution" if b.vuf_pct > limit else "ok"))
        tip = "\n".join([
            f"{b.name}, {code(b.id)}, {kv_text(b.kv)} kV",
            "Tegangan fasa " + " / ".join(f"{PHASE[i]} {fm(v, 3)} pu, {fm(b.va_deg[i], 1)}°" for i, v in enumerate(b.vm_pu)),
            f"Ketidakseimbangan tegangan {fm(b.vuf_pct, 2)} % (batas {fm(limit, 1)} %)",
        ])
        rows.append(TableRow(tuple(cells), b.status, "bus", b.id, tip))
    for bid in res.unsolved_buses:
        rows.append(TableRow((Cell(code(bid)), Cell("–"), Cell("–"), Cell("–"), Cell("–")), "alarm", "bus", bid, f"{code(bid)}: tidak terhitung"))
    return Table(cols, tuple(rows), "Tegangan fasa terhadap tegangan nominal fasa-netral; VUF = |V2| / |V1|.")


def ub_branch_table(res) -> Table:
    cols = (Column("Cabang", 0, "left"), Column("A", 42, unit="%"), Column("B", 42, unit="%"), Column("C", 42, unit="%"), Column("In", 52, unit="kA"))
    rows = []
    ordered = sorted(res.branches.values(), key=lambda x: (not x.rated, -x.loading_max(), x.kind, x.id))
    for br in ordered:
        cells = [Cell(br.id)]
        top = br.loading_max()
        for v in br.loading_pct:
            cells.append(Cell(fm(v, 0) if br.rated else "–", br.status if br.rated and v == top else "ok"))
        cells.append(Cell("–" if br.i_n_ka is None else fm(br.i_n_ka, 3)))
        rows.append(TableRow(tuple(cells), br.status, br.kind, br.id, _ub_branch_tip(br)))
    return Table(cols, tuple(rows), "Pembebanan per fasa (% rating), arus terbesar dari kedua ujung; In arus netral saluran.")


def _ub_branch_tip(br) -> str:
    kind = "Saluran" if br.kind == "line" else "Trafo"
    lines = [
        f"{kind} {br.id}, {code(br.a)}–{code(br.b)}",
        "Arus fasa " + " / ".join(f"{PHASE[i]} {fm(v, 3)}" for i, v in enumerate(br.i_ka)) + " kA",
    ]
    if br.i_n_ka is not None:
        lines.append(f"Arus netral {fm(br.i_n_ka, 3)} kA")
    if br.rated:
        lines.append("Pembebanan " + " / ".join(f"{PHASE[i]} {fm(v, 1)} %" for i, v in enumerate(br.loading_pct)))
    else:
        lines.append("Pembebanan tidak dinilai karena rating belum diisi")
    lines.append(f"Rugi ketiga fasa {fm(br.loss_mw, 2)} MW")
    return "\n".join(lines)


def ub_island_rows(res) -> list:
    out = []
    for n, isl in enumerate(res.islands, 1):
        st = isl["status"]
        ids = isl["bus_ids"]
        if st == "solved":
            tone, word = "ok", "Konvergen"
            if isl.get("message"):
                detail = isl["message"]
            elif isl.get("iterations"):
                detail = f"{isl['iterations']} iterasi Newton, sisa {sci(isl.get('residual', 0.0))} pu"
            elif "iterations" in isl:
                detail = "Langsung terpenuhi oleh titik awal aliran daya seimbang"
            else:
                detail = "Terhitung"
        elif st == "empty":
            tone, word, detail = "offline", "Kosong", "Tanpa beban dan pembangkit, tidak dihitung"
        else:
            tone, word = ISLAND_STATUS.get(st, ("alarm", st))
            detail = isl.get("message") or "Tidak dihitung"
        out.append(IslandRow(n, f"Pulau {n}, {len(ids)} bus", detail, tone, word, ids[0] if ids else None))
    return out


def ub_banner(res, stale: bool) -> Optional[tuple]:
    if stale:
        return ("caution", "Model, varian, atau tingkat beban berubah sejak hasil ini dihitung. Hitung ulang untuk memperbarui.")
    if res.status == "blocked":
        return ("alarm", "Perhitungan tidak dijalankan karena data belum lengkap atau pembagian fasa beban tidak valid. "
                         "Perbaiki temuan di bawah, lalu hitung ulang.")
    if res.status == "partial":
        n_isl = sum(1 for i in res.islands if i["status"] not in ("solved", "empty"))
        return ("caution", f"{len(res.unsolved_buses)} bus pada {n_isl} pulau tidak terhitung. Angka di bawah hanya untuk pulau "
                           "yang terhitung.")
    return None


def ub_headline(res) -> str:
    if res.status == "blocked":
        return "Aliran daya tak seimbang tidak dijalankan: data model belum lengkap. Lihat temuan pada tab Analisis."
    head = f"Aliran daya tak seimbang {res.year}"
    if res.status == "partial":
        return f"{head}: sebagian pulau tidak terhitung ({len(res.unsolved_buses)} bus)."
    b = res.max_vuf()
    n = sum(1 for i in res.issues if i.rule in ("UB05", "UB06", "UB07"))
    tail = f"{n} pelanggaran" if n else "tanpa pelanggaran"
    v = f": ketidakseimbangan tegangan terbesar {fm(b.vuf_pct, 2)} % di {code(b.id)}" if b else ""
    return f"{head}{v}, {tail}."


def ub_basis_rows(res) -> list:
    m = res.meta
    return [
        ("Mesin hitung", m.get("engine", ""), False),
        ("Metode", m.get("method", ""), False),
        ("Varian dan beban", f"{m.get('year', res.year)}, beban {fm(m.get('level', res.level) * 100, 0)} %", False),
        ("Batas ketidakseimbangan", f"{fm(m.get('vuf_limit_pct', 2.0), 1)} %", False),
        ("Dihitung", local_time(m.get("time", "")), False),
        ("Sidik model", str(m.get("model_hash", ""))[:12], True),
        ("Validasi mesin", m.get("validation", ""), False),
    ]


class UbOverlay:
    """Label hasil tak seimbang pada kanvas: tegangan fasa terendah dan VUF di bus, pembebanan fasa terbesar di cabang."""

    def __init__(self, result):
        self.result = result
        self.levels: dict = {}
        self.notes: dict = defaultdict(list)
        for i in result.issues:
            if i.rule == "UB03":
                continue
            self.notes[(i.k, i.id)].append(f"{SEVERITY_WORD.get(i.sev, i.sev)}: {i.msg}")
            if i.sev in ("alarm", "caution"):
                self.levels[(i.k, i.id)] = worst(self.levels.get((i.k, i.id), "ok"), i.sev)

    def bus_status(self, bus_id: str) -> Optional[str]:
        b = self.result.buses.get(bus_id)
        if b is None:
            return "alarm" if bus_id in self.result.unsolved_buses else None
        return worst(b.status, self.levels.get(("bus", bus_id), "ok"))

    def branch_status(self, kind: str, ident: str) -> Optional[str]:
        br = self.result.branches.get(f"{kind}:{ident}")
        return None if br is None else worst(br.status, self.levels.get((kind, ident), "ok"))

    def bus(self, bus_id: str) -> Optional[Tag]:
        res = self.result
        b = res.buses.get(bus_id)
        notes = self.notes.get(("bus", bus_id), [])
        if b is None:
            if bus_id not in res.unsolved_buses:
                return None
            return Tag("tanpa hasil", "tanpa hasil", "alarm", "\n".join([f"{code(bus_id)}: pulau tidak terhitung", *notes]))
        v = min(b.vm_pu)
        ph = PHASE[b.vm_pu.index(v)]
        text = f"{ph} {fm(v, 3)} pu · {fm(b.vuf_pct, 1)} %"
        tip = [
            f"{b.name}, {code(b.id)}, {kv_text(b.kv)} kV",
            "Tegangan fasa " + " / ".join(f"{PHASE[i]} {fm(x, 3)}" for i, x in enumerate(b.vm_pu)) + " pu",
            f"Ketidakseimbangan tegangan {fm(b.vuf_pct, 2)} %",
        ]
        return Tag(text, f"{fm(b.vuf_pct, 1)} %", self.bus_status(bus_id), "\n".join(tip + notes))

    def site(self, bus_ids: list) -> Optional[Tag]:
        tags = [(bid, self.bus(bid)) for bid in bus_ids]
        tags = [(bid, t) for bid, t in tags if t is not None]
        if not tags:
            return None

        def severity(item) -> tuple:
            bid, t = item
            b = self.result.buses.get(bid)
            return (RANK[t.status], b.vuf_pct if b else 0.0)

        bid, t = max(tags, key=severity)
        prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""
        return Tag(prefix + t.text, prefix + t.short, t.status, "\n\n".join(x.tip for _b, x in tags))

    def branch(self, kind: str, ident: str) -> Optional[Tag]:
        br = self.result.branches.get(f"{kind}:{ident}")
        if br is None:
            return None
        tip = "\n".join([_ub_branch_tip(br), *self.notes.get((kind, ident), [])])
        if not br.rated:
            amps = max(br.i_ka)
            return Tag(f"{fm(amps, 3)} kA", f"{fm(amps, 2)} kA", self.branch_status(kind, ident), tip)
        top = br.loading_max()
        ph = PHASE[br.loading_pct.index(top)]
        return Tag(f"{ph} {fm(top, 0)} %", f"{fm(top, 0)} %", self.branch_status(kind, ident), tip)

"""Model tampilan hasil aliran daya, tanpa Qt: kartu ringkasan, neraca daya, baris pulau, dasar perhitungan.

Teks dan angka yang ditampilkan antarmuka disusun di sini supaya dapat diuji tanpa layar. Antarmuka hanya
menggambar hasilnya, sama seperti core.viewmodel untuk model jaringan.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from ..fmt import code, fm
from .native import fmt_e
from .postprocess import ENGINE_VALIDATION, model_hash
from .schema import PowerFlowResult

STATUS_WORD = {"ok": "Normal", "caution": "Waspada", "alarm": "Galat"}

# status pulau pada IslandResult -> (nada lencana, kata)
ISLAND_STATUS = {
    "solved": ("ok", "Konvergen"),
    "not_converged": ("alarm", "Tidak konvergen"),
    "no_slack": ("caution", "Tanpa slack"),
    "no_generation": ("alarm", "Tanpa pembangkit"),
    "unsupported": ("alarm", "Belum didukung"),  # aliran daya tak seimbang: pulau berisi trafo tiga belitan
}


@dataclass(frozen=True)
class IslandRow:
    number: int  # urutan tampil, mulai 1
    title: str
    detail: str
    tone: str  # ok | caution | alarm
    tone_label: str
    slack: Optional[str]  # id bus slack bila ada, untuk dipilih saat baris diklik


# Opsi yang menentukan angka hasil selain model, varian, dan tingkat beban: kunci -> nilai bawaan PowerFlowOptions
# (dipakai bila metadata hasil lama belum memuat kunci itu).
OPTION_DEFAULTS = {"enforce_q_limits": True, "tap_control": True, "shunt_control": True, "distributed_slack": False}


def is_current(res: Optional[PowerFlowResult], net, year: int, level: float, options: Optional[dict] = None) -> bool:
    """Hasil masih sah bila model, varian, tingkat beban, dan opsi kontrol sama dengan saat dihitung.

    `options`: kunci dari OPTION_DEFAULTS (batas Q, OLTC, kendali shunt, slack terdistribusi) -> nilai sekarang,
    dibandingkan dengan `res.meta["options"]`. None (atau kunci yang tidak diberikan) berarti opsi itu tidak diperiksa."""
    if res is None:
        return False
    mo = res.meta.get("options", {})
    for key, value in (options or {}).items():
        if bool(mo.get(key, OPTION_DEFAULTS[key])) != bool(value):
            return False
    return res.year == year and abs(res.level - level) < 1e-9 and res.meta.get("model_hash") == model_hash(net)


def _limits(res: PowerFlowResult) -> dict:
    return res.meta.get("options", {}).get("limits", {})


def _sum_solved(res: PowerFlowResult, field_name: str) -> float:
    """Jumlah besaran hanya dari pulau yang terhitung, supaya neraca tidak bercampur dengan beban yang tidak terlayani."""
    return sum(getattr(i, field_name) for i in res.islands if i.status == "solved")


def cards(res: PowerFlowResult) -> list:
    """Empat kartu hasil: (label, nilai, satuan, status, kata status, petunjuk). Kosong bila tidak ada bus terhitung."""
    vmin = res.min_voltage()
    if vmin is None:
        return []
    lim = _limits(res)
    loss, load = _sum_solved(res, "loss_mw"), _sum_solved(res, "load_mw")
    out = [("Rugi sistem", fm(loss, 1), "MW", "ok", "Informasi", f"{fm(loss / load * 100, 1)} % dari beban" if load > 0 else "Tanpa beban")]
    out.append(
        (
            "Tegangan minimum",
            fm(vmin.vm_pu, 3),
            "pu",
            vmin.status,
            STATUS_WORD[vmin.status],
            f"{vmin.name}, batas {fm(lim.get('v_caution_low', 0.95), 3)} pu",
        )
    )
    br = res.max_loading()
    if br is None:
        out.append(("Pembebanan maks.", "–", "%", "offline", "Tanpa rating", "Tidak ada cabang berating"))
    else:
        out.append(
            (
                "Pembebanan maks.",
                fm(br.loading_pct, 0),
                "%",
                br.status,
                STATUS_WORD[br.status],
                f"{branch_label(br)}, batas {fm(lim.get('load_alarm', 100.0), 0)} %",
            )
        )
    viol = res.violations()
    n_alarm = sum(1 for i in viol if i.sev == "alarm")
    tone = "alarm" if n_alarm else ("caution" if viol else "ok")
    word = "Ada galat" if n_alarm else ("Perlu ditinjau" if viol else "Normal")
    out.append(("Pelanggaran", str(len(viol)), "item", tone, word, "Tegangan dan pembebanan"))
    return out


def balance_rows(res: PowerFlowResult) -> list:
    """Neraca daya pulau yang terhitung: (label, nilai, satuan). Beban pulau yang gagal dilaporkan terpisah."""
    rows = [
        ("Beban", fm(_sum_solved(res, "load_mw"), 1), "MW"),
        ("Beban reaktif", fm(_sum_solved(res, "load_mvar"), 1), "Mvar"),
        ("Pembangkitan", fm(_sum_solved(res, "gen_mw"), 1), "MW"),
        ("Pembangkitan reaktif", fm(_sum_solved(res, "gen_mvar"), 1), "Mvar"),
        ("Rugi", fm(_sum_solved(res, "loss_mw"), 2), "MW"),
        ("Rugi reaktif", fm(_sum_solved(res, "loss_mvar"), 2), "Mvar"),
    ]
    if res.unserved_mw > 0:
        rows.append(("Tidak terlayani", fm(res.unserved_mw, 1), "MW"))
    return rows


def island_rows(res: PowerFlowResult) -> list:
    out = []
    for n, isl in enumerate(res.islands, 1):
        tone, word = ISLAND_STATUS.get(isl.status, ("alarm", isl.status))
        title = f"Pulau {n}, {len(isl.bus_ids)} bus" + (f", slack {code(isl.slack)}" if isl.slack else "")
        if isl.status == "solved":
            detail = f"Beban {fm(isl.load_mw, 1)} MW, bangkit {fm(isl.gen_mw, 1)} MW, rugi {fm(isl.loss_mw, 2)} MW"
        else:
            detail = f"Beban {fm(isl.load_mw, 1)} MW tidak terlayani"
        out.append(IslandRow(n, title, detail, tone, word, isl.slack))
    return out


def banner(res: PowerFlowResult, stale: bool) -> Optional[tuple]:
    """Pesan keadaan di atas hasil: (nada, teks), atau None bila hasil sah dan lengkap."""
    if stale:
        return ("caution", "Model, varian, tingkat beban, atau opsi berubah sejak hasil ini dihitung. Hitung ulang untuk memperbarui.")
    if res.status == "blocked":
        return ("alarm", "Perhitungan tidak dijalankan karena data belum lengkap. Perbaiki temuan di bawah, lalu hitung ulang.")
    if res.status == "partial":
        n_isl = sum(1 for i in res.islands if i.status != "solved")
        return (
            "caution",
            f"{len(res.unsolved_buses)} bus pada {n_isl} pulau tidak terhitung, beban {fm(res.unserved_mw, 1)} MW tidak terlayani. "
            "Angka di bawah hanya untuk pulau yang terhitung.",
        )
    return None


def headline(res: PowerFlowResult) -> str:
    """Satu kalimat untuk bilah status setelah perhitungan."""
    if res.status == "blocked":
        return "Aliran daya tidak dijalankan: data model belum lengkap. Lihat temuan pada tab Aliran daya."
    if res.status == "partial":
        return (
            f"Aliran daya {res.year}: sebagian pulau tidak terhitung ({len(res.unsolved_buses)} bus, "
            f"beban {fm(res.unserved_mw, 1)} MW tidak terlayani)."
        )
    vmin = res.min_voltage()
    n = len(res.violations())
    tail = f"{n} pelanggaran" if n else "tanpa pelanggaran"
    v = f", tegangan minimum {fm(vmin.vm_pu, 3)} pu" if vmin else ""
    return f"Aliran daya {res.year}: rugi {fm(res.total('loss_mw'), 1)} MW{v}, {tail}."


def sci(x: float) -> str:
    """Angka ilmiah gaya Indonesia tanpa nol di depan eksponen, mis. 1,0e-8."""
    return re.sub(r"e([+-])0+(\d)", r"e\1\2", fmt_e(x))


def local_time(iso: str) -> str:
    """Cap waktu UTC pada metadata, ditampilkan dalam waktu setempat."""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%d-%m-%Y %H:%M")
    except (TypeError, ValueError):
        return str(iso)


def crosscheck_text(res: PowerFlowResult) -> str:
    """Hasil cek silang antarmesin sebagai satu kalimat; 'tidak dijalankan' bila tidak ada."""
    cc = res.meta.get("crosscheck")
    if not cc:
        return "tidak dijalankan"
    if cc.get("ok", True):
        dv = cc.get("dv_pu")
        return f"cocok (|ΔV| maks. {sci(dv)} pu)" if dv is not None else "cocok"
    if cc.get("reason"):
        return f"tidak dapat dipastikan ({cc['reason']})"
    # bus tidak tercatat pada metadata: kalimat tanpa lokasi daripada menampilkan kode kosong
    return f"tidak cocok di {code(cc['bus'])}" if cc.get("bus") is not None else "tidak cocok"


WINDINGS = ("hv", "mv", "lv")  # belitan trafo tiga belitan; kunci hasil trafo3:<id>:<belitan>


def branch_label(br) -> str:
    """Nama cabang hasil untuk pengguna: id saluran atau trafo; belitan trafo tiga belitan "T3-01 (HV)"."""
    if br.kind != "trafo3":
        return br.id
    t3, side = br.id.rsplit(":", 1)
    return f"{t3} ({side.upper()})"


def branch_owner(br) -> tuple:
    """(jenis, id) elemen model pemilik cabang hasil: belitan trafo tiga belitan dimiliki trafo itu."""
    return ("trafo3", br.id.rsplit(":", 1)[0]) if br.kind == "trafo3" else (br.kind, br.id)


def end_text(br, bus_id: str) -> str:
    """Ujung cabang hasil untuk pengguna: kode bus. Ujung dalam belitan trafo tiga belitan adalah bus bintang internal
    yang tidak ada pada model, jadi ditulis sebagai id trafo itu."""
    if br.kind == "trafo3" and bus_id == br.b:
        return branch_owner(br)[1]
    return code(bus_id)


def branch_table(res: PowerFlowResult):
    """Cabang terhitung: saluran, trafo, dan satu baris per belitan trafo tiga belitan, dengan aliran di ujung kirim
    dan pembebanan. Terberat lebih dulu; cabang tanpa rating paling bawah. Belitan dinilai terhadap MVA belitannya."""
    from .present_study import Cell, Column, Table, TableRow

    cols = (
        Column("Cabang", 0, "left"),
        Column("Ujung", 64, "left"),
        Column("P", 46, unit="MW"),
        Column("Muat", 46, unit="%"),
    )
    order = {"line": 0, "trafo": 1, "trafo3": 2}
    ranked = sorted(
        res.branches.values(),
        key=lambda b: (b.loading_pct is None, -(b.loading_pct or 0.0), order.get(b.kind, 3), b.id),
    )
    rows = []
    for br in ranked:
        rated = br.loading_pct is not None
        status = br.status if rated else "ok"
        ends = code(br.a) if br.kind == "trafo3" else f"{code(br.a)}–{code(br.b)}"
        cells = (
            Cell(branch_label(br)),
            Cell(ends),
            Cell(fm(abs(max(br.p_from_mw, br.p_to_mw)), 1)),
            Cell(fm(br.loading_pct, 0) if rated else "–", status),
        )
        tip = f"{branch_label(br)} terbebani {fm(br.loading_pct, 1)} % dari {fm(br.rating_mva, 0)} MVA" if status != "ok" else ""
        rows.append(TableRow(cells, status, *branch_owner(br), tip))
    return Table(tuple(cols), tuple(rows), "Pembebanan terhadap rating; belitan trafo tiga belitan terhadap MVA belitannya.")


def _q_text(v: float) -> str:
    return "–" if v is None or math.isinf(v) else fm(v, 1)


def gen_table(res: PowerFlowResult):
    """Pembangkit terhitung: P, Q, batas Q, dan apakah Q menempel pada batas. Baris di batas bertanda waspada dan
    diurutkan paling atas; sisanya urut id."""
    from .present_study import Cell, Column, Table, TableRow

    cols = (
        Column("Pembangkit", 0, "left"),
        Column("P", 46, unit="MW"),
        Column("Q", 46, unit="Mvar"),
        Column("Q min", 46),
        Column("Q maks", 46),
        Column("Batas", 50),
    )
    rows = []
    # pembangkit pada batas Q lebih dulu: antarmuka membatasi jumlah baris yang digambar
    for g in sorted(res.gens.values(), key=lambda x: (x.at_q_limit == "", x.id)):
        limit = {"max": "Q maks", "min": "Q min"}.get(g.at_q_limit, "")
        status = "caution" if limit else "ok"
        cells = (
            Cell(g.id),
            Cell(fm(g.p_mw, 1)),
            Cell(fm(g.q_mvar, 1), status),
            Cell(_q_text(g.q_min), "caution" if g.at_q_limit == "min" else "ok"),
            Cell(_q_text(g.q_max), "caution" if g.at_q_limit == "max" else "ok"),
            Cell(limit, status),
        )
        tip = f"Q pembangkit {g.id} menempel pada batas {limit.lower()}" if limit else ""
        rows.append(TableRow(cells, status, "gen", g.id, tip))
    return Table(tuple(cols), tuple(rows), "Pembangkit di bus slack mengikuti kebutuhan pulau.")


def shunt_table(res: PowerFlowResult):
    """Shunt terhitung: bus, Q pada tegangan hasil (positif = kapasitor), dan tingkat aktif dari jumlah tingkat.
    Shunt yang mentok di batas kendalinya (PF17) bertanda waspada dan diurutkan paling atas; sisanya urut id."""
    from .present_study import Cell, Column, Table, TableRow

    cols = (
        Column("Shunt", 0, "left"),
        Column("Bus", 52, "left"),
        Column("Q", 52, unit="Mvar"),
        Column("Tingkat", 64),
    )
    pf17 = {i.id: i for i in res.issues if i.rule == "PF17" and i.k == "cap"}
    rows = []
    for sh in sorted(res.shunts.values(), key=lambda x: (x.id not in pf17, x.id)):
        status = "caution" if sh.id in pf17 else "ok"
        cells = (Cell(sh.id), Cell(code(sh.bus)), Cell(fm(sh.q_mvar, 1)), Cell(f"{int(sh.step)} dari {int(sh.steps)}", status))
        tip = pf17[sh.id].det if sh.id in pf17 else ""
        rows.append(TableRow(cells, status, "cap", sh.id, tip))
    return Table(tuple(cols), tuple(rows), "Q pada tegangan hasil; positif = kapasitor, negatif = reaktor.")


def basis_rows(res: PowerFlowResult) -> list:
    """Dasar perhitungan: (judul, nilai, mono?). Setiap hasil membawa catatan agar studi dapat ditelusuri dan diulang."""
    m = res.meta
    rows = [
        ("Mesin hitung", f"{m['engine_name']} versi {m['engine_version']}", False),
        ("Metode", m["solver"], False),
        ("Cek silang", crosscheck_text(res), False),
        ("Toleransi dan iterasi", f"{sci(m['tolerance_pu'])} pu, paling banyak {m['max_iter']} iterasi per strategi", False),
        ("Basis daya", f"{fm(m['base_mva'], 0)} MVA", False),
        ("Varian dan beban", f"{m['year']}, beban {fm(m['level'] * 100, 0)} %, faktor pertumbuhan {fm(m['growth'], 3)}", False),
        ("Dihitung", local_time(m["timestamp"]), False),
        ("Sidik model", str(m["model_hash"])[:12], True),
        ("Validasi mesin", m.get("engine_validation", ENGINE_VALIDATION), False),
    ]
    return rows


def assumptions(res: PowerFlowResult) -> list:
    return list(res.meta.get("assumptions", []))

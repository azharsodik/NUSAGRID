"""Model tampilan hasil aliran daya, tanpa Qt: kartu ringkasan, neraca daya, baris pulau, dasar perhitungan.

Teks dan angka yang ditampilkan antarmuka disusun di sini supaya dapat diuji tanpa layar. Antarmuka hanya
menggambar hasilnya, sama seperti core.viewmodel untuk model jaringan.
"""
from __future__ import annotations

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
}


@dataclass(frozen=True)
class IslandRow:
    number: int  # urutan tampil, mulai 1
    title: str
    detail: str
    tone: str  # ok | caution | alarm
    tone_label: str
    slack: Optional[str]  # id bus slack bila ada, untuk dipilih saat baris diklik


def is_current(res: Optional[PowerFlowResult], net, year: int, level: float) -> bool:
    """Hasil masih sah bila model, varian, dan tingkat beban sama dengan saat dihitung."""
    if res is None:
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
                f"{br.id}, batas {fm(lim.get('load_alarm', 100.0), 0)} %",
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
        return ("caution", "Model, varian, atau tingkat beban berubah sejak hasil ini dihitung. Hitung ulang untuk memperbarui.")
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


def basis_rows(res: PowerFlowResult) -> list:
    """Dasar perhitungan: (judul, nilai, mono?). Setiap hasil membawa catatan agar studi dapat ditelusuri dan diulang."""
    m = res.meta
    rows = [
        ("Mesin hitung", f"{m['engine_name']} versi {m['engine_version']}", False),
        ("Metode", m["solver"], False),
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

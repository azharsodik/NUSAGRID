"""Pembaca berkas kasus MATPOWER (`.m`, format versi 2), murni Python.

Hanya membaca data; pemetaan ke model NUSAGRID ada di modul lain. Kolom sesudah kolom standar
(mis. hasil OPF) diabaikan. Tidak butuh numpy maupun pandapower.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

# Indeks kolom (basis 0) MATPOWER versi 2.
# mpc.bus
BUS_I, BUS_TYPE, PD, QD, GS, BS, BUS_AREA, VM, VA, BASE_KV, ZONE, VMAX, VMIN = range(13)
# mpc.gen
(GEN_BUS, PG, QG, QMAX, QMIN, VG, MBASE, GEN_STATUS, PMAX, PMIN) = range(10)
RAMP_30 = 18
# mpc.branch
(F_BUS, T_BUS, BR_R, BR_X, BR_B, RATE_A, RATE_B, RATE_C, TAP, SHIFT, BR_STATUS) = range(11)

MIN_COLS = {"bus": 13, "gen": 10, "branch": 11}


class MpcError(ValueError):
    """Berkas MATPOWER tidak bisa dibaca."""


@dataclass
class MpcCase:
    name: str
    base_mva: float
    bus: list[list[float]]
    gen: list[list[float]]
    branch: list[list[float]]
    bus_name: Optional[list[str]] = None
    gencost: Optional[list[list[float]]] = None  # baris [MODEL, STARTUP, SHUTDOWN, NCOST, data...]


def _strip_comments(text: str) -> str:
    """Buang komentar `%` di luar string berkutip tunggal; tanda kutip sesudah nama/penutup = transpose."""
    out_lines = []
    for line in text.splitlines():
        res = []
        in_str = False
        prev = ""
        for ch in line:
            if in_str:
                res.append(ch)
                if ch == "'":
                    in_str = False
            elif ch == "%":
                break
            else:
                if ch == "'" and not (prev.isalnum() or prev in ")]}'._"):
                    in_str = True
                res.append(ch)
            if ch.strip():
                prev = ch
        out_lines.append("".join(res))
    return "\n".join(out_lines)


def _parse_matrix(name: str, body: str) -> list[list[float]]:
    rows: list[list[float]] = []
    for chunk in re.split(r"[;\n]", body):
        tokens = [t for t in re.split(r"[\s,]+", chunk.strip()) if t]
        if not tokens:
            continue
        row = []
        for t in tokens:
            try:
                row.append(float(t))
            except ValueError:
                raise MpcError(f"Nilai '{t}' di mpc.{name} baris {len(rows) + 1} bukan angka") from None
        rows.append(row)
    need = MIN_COLS.get(name)
    if need:
        for i, row in enumerate(rows, 1):
            if len(row) < need:
                raise MpcError(f"Baris {i} mpc.{name} hanya punya {len(row)} kolom (minimal {need})")
    return rows


def parse_mpc(text: str, name: str = "") -> MpcCase:
    clean = _strip_comments(text.lstrip("﻿"))
    clean = re.sub(r"\.\.\.[^\n]*\n?", " ", clean)  # baris lanjutan

    if not name:
        m = re.search(r"^\s*function\s+\w+\s*=\s*(\w+)", clean, re.M)
        name = m.group(1) if m else ""

    m = re.search(r"mpc\.version\s*=\s*['\"]?([^'\";\s]+)", clean)
    if m and m.group(1) != "2":
        raise MpcError(f"Versi format MATPOWER '{m.group(1)}' tidak didukung (hanya versi 2)")

    m = re.search(r"mpc\.baseMVA\s*=\s*([^;\n]+)", clean)
    if not m:
        raise MpcError("Berkas MATPOWER tidak memuat mpc.baseMVA")
    try:
        base_mva = float(m.group(1).strip())
    except ValueError:
        raise MpcError(f"Nilai '{m.group(1).strip()}' di mpc.baseMVA bukan angka") from None
    if base_mva <= 0:
        raise MpcError("mpc.baseMVA harus lebih dari nol")

    mats: dict[str, list[list[float]]] = {}
    for key in ("bus", "gen", "branch"):
        mm = re.search(rf"mpc\.{key}\s*=\s*\[(.*?)\]", clean, re.S)
        if not mm:
            raise MpcError(f"Berkas MATPOWER tidak memuat mpc.{key}")
        mats[key] = _parse_matrix(key, mm.group(1))
    if not mats["bus"]:
        raise MpcError("mpc.bus kosong")

    mm = re.search(r"mpc\.gencost\s*=\s*\[(.*?)\]", clean, re.S)
    gencost = _parse_matrix("gencost", mm.group(1)) if mm else None

    bus_name = None
    mm = re.search(r"mpc\.bus_name\s*=\s*\{(.*?)\}", clean, re.S)
    if mm:
        bus_name = [s.strip() for s in re.findall(r"'([^']*)'", mm.group(1))]
        if len(bus_name) != len(mats["bus"]):
            raise MpcError(
                f"mpc.bus_name berisi {len(bus_name)} nama, sedangkan mpc.bus punya {len(mats['bus'])} baris")

    return MpcCase(name=name, base_mva=base_mva, bus=mats["bus"], gen=mats["gen"],
                   branch=mats["branch"], bus_name=bus_name, gencost=gencost)

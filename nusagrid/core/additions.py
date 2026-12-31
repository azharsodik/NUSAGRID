"""Elemen tambahan kapasitas tampung: elemen yang dipasang "Tambahkan ke model", dan faktor daya yang dipakainya.

`pf_q` di sini agar mesin (lewat `engine/gen_q`) dan perintah model memakai satu rumus.
"""
from __future__ import annotations

import math

from ..fmt import code
from .model import Gen, Load, Network, next_id

PV_LIFE = 30  # umur PLTS tambahan (tahun)


def pf_q(p: float, pf_g: float) -> float:
    """Q (Mvar, injeksi) pada faktor daya tetap bertanda: + memberi Q, - menyerap Q; |pf_g| = 1 memberi 0."""
    a = abs(float(pf_g))
    if a >= 1.0:
        return 0.0
    return math.copysign(1.0, pf_g) * float(p) * math.tan(math.acos(a))


def hosting_element(net: Network, year: int, bus_id: str, kind: str, mw: float, pf: float) -> Gen | Load:
    """Elemen tambahan `kind` ("pv" atau "load") sebesar `mw` di bus `bus_id`, belum dimasukkan ke model. `pf`: faktor
    daya bertanda studi (`pf_pv` atau `pf_load`; beban positif = induktif, jadi `Load.q` = `pf_q(mw, pf)`).

    `mw` adalah MW efektif (hasil studi). Model mengalikan P dan Q beban dengan pertumbuhan varian, jadi beban
    disimpan sebesar `mw` / pertumbuhan; PLTS tidak terkena pertumbuhan."""
    if kind == "pv":
        ident = next_id("G-", net.gens)
        g = Gen(ident, f"PLTS tampung {code(bus_id)}", "solar", float(mw), year, year + PV_LIFE, bus_id)
        if abs(float(pf)) < 1.0:
            g.q_mode, g.pf_g = "pf", float(pf)
        return g
    if kind == "load":
        ident = next_id("D-", net.loads)
        g = net.growth_factor(year)
        base = float(mw) / g if g > 0 else float(mw)
        return Load(ident, f"Beban tampung {code(bus_id)}", bus_id, base, abs(float(pf)), q=pf_q(base, pf))
    raise ValueError("Jenis harus 'pv' atau 'load'.")

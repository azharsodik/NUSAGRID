"""Acuan uji OPF: jaringan pandapower langsung dari berkas MATPOWER (bukan lewat model NUSAGRID).

`pandapower.converter.from_mpc` tidak bisa membaca `.m` tanpa paket tambahan, jadi ppc disusun dari `parse_mpc`.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from nusagrid.core import matpower as mp
from nusagrid.core.matpower import parse_mpc
from nusagrid.engine import pp_net

DATA = Path(__file__).parent / "data" / "matpower"
BASE_KV = 138.0  # pengganti BASE_KV = 0 (§12.6)

REF_COST = {
    ("case14", "ac"): 8081.53, ("case14", "dc"): 7642.59,
    ("case_ieee30", "ac"): 8906.14, ("case_ieee30", "dc"): 8343.40,
    ("case118", "ac"): 129693.38, ("case118", "dc"): 125947.88,
}


def ref_net(path: str):
    """pandapowerNet dari berkas `.m` (jalur lengkap, atau nama berkas di `tests/data/matpower`)."""
    from pandapower.converter.pypower.from_ppc import from_ppc

    case = parse_mpc((DATA / path).read_text(encoding="utf-8"))
    bus = np.array(case.bus)
    bus[bus[:, mp.BASE_KV] == 0, mp.BASE_KV] = BASE_KV
    ppc = {"version": "2", "baseMVA": case.base_mva, "bus": bus, "gen": np.array(case.gen),
           "branch": np.array(case.branch), "gencost": np.array(case.gencost)}
    with pp_net.quiet():
        return from_ppc(ppc, f_hz=60)

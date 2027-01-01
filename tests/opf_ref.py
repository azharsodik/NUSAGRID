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
    ("case118", "ac"): 129660.69, ("case118", "dc"): 125947.88,  # case118 AC: MATPOWER; DC: pandapower
}


def contoh_opf():
    """Model contoh yang layak OPF pada 2026. Pada model asli, pulau KTP (beban 98,5 MW, G-04 tersedia 51 MW) dan PTB
    (37,9 MW, G-05 16 MW) hanya terlayani karena slack aliran daya tidak berbatas P; OPF membatasi P di MW x
    ketersediaan, jadi kedua pembangkit itu diperbesar. Model contoh sendiri tidak diubah."""
    from nusagrid.core.sample import init_model

    net = init_model()
    g = {x.id: x for x in net.gens}
    g["G-04"].mw, g["G-05"].mw = 130.0, 50.0
    return net


def chain118(n: int = 17):
    """Tolok ukur kinerja: `n` salinan case118 (impor NUSAGRID) disambung rantai lewat saluran antara bus 69 (slack)
    salinan berurutan; hanya salinan pertama mempertahankan bus slack, sisanya PV. n = 17: 2.006 bus, 918 pembangkit.
    Layak OPF dengan batas 0,94-1,06 pu, termal tanpa batas, dan ketersediaan 1."""
    import copy

    from nusagrid.core.import_mpc import import_matpower
    from nusagrid.core.model import Line

    base = import_matpower(str(DATA / "case118.m")).net
    net = copy.deepcopy(base)
    net.buses, net.lines, net.trafos, net.gens, net.loads, net.caps = [], [], [], [], [], []
    tmpl = base.lines[0]
    for k in range(n):
        c = copy.deepcopy(base)
        p = f"k{k}-"
        for b in c.buses:
            b.id = p + b.id
            if b.tp == "Slack" and k:
                b.tp = "PV"
        for e in c.lines + c.trafos:
            e.id, e.a, e.b = p + e.id, p + e.a, p + e.b
        for e in c.gens + c.loads + c.caps:
            e.id, e.bus = p + e.id, p + e.bus
        net.buses += c.buses
        net.lines += c.lines
        net.trafos += c.trafos
        net.gens += c.gens
        net.loads += c.loads
        net.caps += c.caps
        if k:
            net.lines.append(Line(f"tie{k}", f"k{k - 1}-case118-69", f"k{k}-case118-69", tmpl.kv, 1.0, None, tmpl.r,
                                  tmpl.x, None, tmpl.cod, c=tmpl.c, eq=True))
    return net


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

"""Bahan bantu pengujian mesin hitung: pemuat kasus acuan dan pembuat kasus kecil.

Bukan berkas uji (tidak diawali test_), diimpor oleh test_engine_*.py.
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import numpy as np

from nusagrid.core.model import Bus, Cap, Gen, Line, Load, Network, Switch, Trafo, Trafo3
from nusagrid.engine.schema import PQ, PV, REF, PFCase

DATA = Path(__file__).resolve().parent / "data"


def load_fixture(name: str) -> dict:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def load_case(name: str) -> PFCase:
    d = load_fixture(name)
    return PFCase(
        d["base_mva"], d["bus_ids"], d["base_kv"], d["kind"], d["pd"], d["qd"], d["gs"], d["bs"], d["vm_set"], d["pg"],
        d["f"], d["t"], d["r"], d["x"], d["b"], d["tap"], d["shift"],
    )


def two_bus(p_mw: float, q_mvar: float = 0.0, r: float = 0.0, x: float = 0.1, v1: float = 1.0) -> PFCase:
    """Dua bus: slack dan satu bus beban, satu saluran (r, x dalam pu pada 100 MVA)."""
    return PFCase(
        100.0, ["a", "b"], [100, 100], [REF, PQ], [0, p_mw], [0, q_mvar], [0, 0], [0, 0], [v1, 1.0], [0, 0],
        [0], [1], [r], [x], [0], [1], [0],
    )


def replace_g(case: PFCase, g) -> PFCase:
    """Salinan kasus dengan larik konduktansi cabang g diganti."""
    return dataclasses.replace(case, g=np.asarray(g, dtype=float))


def five_bus() -> PFCase:
    """Lima bus dengan trafo ber-tap, pergeseran fase, shunt dan pengisian saluran.

    Dipakai untuk uji penyelesaian independen dan perbandingan dengan pandapower. Agar konversi pandapower
    (from_ppc) setara dengan pi-model, pengisian saluran (b) hanya ada pada saluran biasa: tegangan sama,
    tap 1, tanpa pergeseran. Semua cabang berbeda tegangan, ber-tap, atau bergeser fase memiliki b = 0,
    seperti trafo pada model NUSAGRID."""
    return PFCase(
        100.0,
        ["b1", "b2", "b3", "b4", "b5"],
        [110, 110, 33, 33, 33],
        [REF, PV, PQ, PQ, PQ],
        pd=[0.0, 20.0, 45.0, 30.0, 25.0],
        qd=[0.0, 5.0, 18.0, 12.0, 9.0],
        gs=[0, 0, 0, 0, 0],
        bs=[0, 0, 0, 6.0, 0],
        vm_set=[1.02, 1.01, 1.0, 1.0, 1.0],
        pg=[0.0, 60.0, 0.0, 0.0, 0.0],
        f=[0, 0, 1, 2, 3, 2],
        t=[1, 2, 3, 3, 4, 4],
        r=[0.01, 0.02, 0.015, 0.03, 0.02, 0.025],
        x=[0.06, 0.09, 0.07, 0.11, 0.08, 0.10],
        b=[0.04, 0.0, 0.0, 0.02, 0.0, 0.0],
        tap=[1.0, 0.975, 1.0, 1.0, 1.04, 1.0],
        shift=[0.0, 0.0, 0.0, 0.0, 0.0, 5.0],
    )


def dense_ybus(case: PFCase) -> np.ndarray:
    """Matriks admitansi bus padat yang dirakit satu per satu dari rumus pi-model, bebas dari kode sparse mesin."""
    n = case.n
    Y = np.zeros((n, n), dtype=complex)
    for k in range(case.nbr):
        f, t = int(case.f[k]), int(case.t[k])
        ys = 1.0 / complex(case.r[k], case.x[k])
        a = case.tap[k] * np.exp(1j * np.radians(case.shift[k]))
        half_b = 1j * case.b[k] / 2.0
        Y[f, f] += (ys + half_b) / (a * np.conj(a))
        Y[t, t] += ys + half_b
        Y[f, t] += -ys / np.conj(a)
        Y[t, f] += -ys / a
    for i in range(n):
        Y[i, i] += complex(case.gs[i], case.bs[i]) / case.base_mva
    return Y


__all__ = ["PQ", "PV", "REF", "dense_ybus", "five_bus", "load_case", "load_fixture", "two_bus"]


def mini() -> Network:
    """Model jaringan kecil: dua bus 150 kV dan satu bus 275 kV, satu saluran, satu trafo, dua pembangkit, satu beban."""
    return Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000), Bus("c", "GI C", 275, "PV", 2000)],
        lines=[Line("L-1", "a", "b", 150, 50.0, "hawk", 0.1, 0.4, 200.0, 2000, 1)],
        trafos=[Trafo("T-1", "IBT C", "c", "b", 100.0, 10.0, 2000)],
        gens=[Gen("G-1", "PLTU A", "coal", 100.0, 2000, None, "a"), Gen("G-2", "PLTU C", "coal", 50.0, 2000, None, "c")],
        loads=[Load("D-1", "Beban B", "b", 60.0, 0.9)],
        caps=[Cap("K-1", "Kapasitor B", "b", 10.0, 2000)],
    )


def topo_net() -> Network:
    """Model kecil dengan topologi tahap 4: trafo tiga belitan T3-01 (H 150 kV, M 70 kV, L 20 kV) dan saklar bus-bus
    tertutup S-01 yang menggabungkan M dengan M2. Bus M2 (anggota, wakilnya M) memiliki pembangkit dan beban sendiri,
    sehingga hasil simpul gabungan dapat terhitung ganda bila dijumlah per bus."""
    return Network(
        buses=[Bus("A", "GI A", 150, "Slack", 2020), Bus("H", "GI H", 150, "PQ", 2020), Bus("M", "GI M", 70, "PQ", 2020),
               Bus("L", "GI L", 20, "PQ", 2020), Bus("M2", "GI M2", 70, "PQ", 2020)],
        lines=[Line("L-01", "A", "H", 150, 20.0, None, 0.1, 0.4, 300, 2020)],
        gens=[Gen("G-01", "Impor A", "import", 500.0, 2020, None, "A", vset=1.0),
              Gen("G-02", "PLTD M2", "diesel", 10.0, 2020, None, "M2")],
        loads=[Load("D-01", "Beban M", "M", 40.0, None, q=15.0), Load("D-02", "Beban L", "L", 18.0, None, q=6.0),
               Load("D-03", "Beban M2", "M2", 12.0, None, q=4.0)],
        trafo3s=[Trafo3("T3-01", "IBT tiga belitan", "H", "M", "L", mva_hv=100, mva_mv=100, mva_lv=50, vk_hm=12, vk_hl=20,
                        vk_ml=8, cod=2020)],
        switches=[Switch("S-01", "Kopel M-M2", "M", "M2", "bb", True, 2020)],
        growth={2026: 1.0},
    )

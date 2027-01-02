"""Nilai tipikal untuk data hubung singkat dan aliran daya tak seimbang yang belum diisi pada model.

Semua angka di sini adalah nilai umum dari praktik dan literatur (orde besaran), BUKAN data peralatan.
Setiap pemakaiannya dicatat per elemen (`TypicalUse`) dan dilaporkan sebagai temuan, supaya engineer tahu
angka mana yang perlu diganti dengan data pabrikan atau hasil uji sebelum hasilnya dipakai untuk keputusan.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from ..fmt import fm

# Jenis pembangkit berbasis inverter (sumber arus terbatas); sisanya mesin sinkron.
INVERTER_TYPES = ("solar", "wind", "bess")
GRID_TYPES = ("import",)
K_Q_DEFAULT = 2.0  # faktor arus reaktif grid code bila `Gen.k_q` kosong
# Biaya tipikal (c0, c1, c2) per jenis pembangkit untuk OPF, c1 dalam USD/MWh. Nilai ilustratif, bukan data pasar.
COST_TYPICAL: dict[str, tuple[float, float, float]] = {
    tp: (0.0, c1, 0.0)
    for tp, c1 in (
        ("coal", 40.0), ("gas", 70.0), ("diesel", 200.0), ("hydro", 5.0), ("bio", 60.0), ("solar", 0.0),
        ("wind", 0.0), ("bess", 0.0), ("import", 100.0), ("other", 80.0),
    )
}
# Laju naik/turun tipikal (persen kapasitas per menit) untuk OPF periode. Nilai ilustratif, bukan data peralatan.
RAMP_TYPICAL: dict[str, float] = {"coal": 1.0, "gas": 5.0, "diesel": 10.0, "hydro": 20.0, "bio": 2.0}
RAMP_OTHER = 5.0
RAMP_FREE = ("solar", "wind", "bess", "import")  # tanpa batas laju


def ramp_limit(g) -> tuple[Optional[float], bool]:
    """(batas laju MW per jam atau None bila tanpa batas, tipikal_dipakai). Jenis `RAMP_FREE` selalu tanpa batas."""
    if g.tp in RAMP_FREE or g.mw is None:
        return None, False
    typical = g.ramp is None
    ramp = RAMP_TYPICAL.get(g.tp, RAMP_OTHER) if typical else float(g.ramp)
    return ramp * 60.0 * g.mw / 100.0, typical


def gen_cost(g) -> tuple[tuple[float, float, float], bool]:
    """((c0, c1, c2), tipikal_dipakai). Setiap field biaya yang kosong diisi sendiri-sendiri dari tipikal jenisnya."""
    own = (g.c0, g.c1, g.c2)
    typ = COST_TYPICAL.get(g.tp, COST_TYPICAL["other"])
    return tuple(t if v is None else float(v) for v, t in zip(own, typ)), any(v is None for v in own)


@dataclass
class Typicals:
    """Nilai tipikal yang dipakai bila data elemen kosong. Dapat diubah per studi."""

    # Mesin sinkron: reaktansi subtransien X"d (pu, basis daya pengenal) per jenis.
    xdss: dict = field(
        default_factory=lambda: {"coal": 0.20, "gas": 0.15, "diesel": 0.15, "hydro": 0.25, "bio": 0.20}
    )
    xdss_other: float = 0.20
    cos_phi: float = 0.85  # faktor daya pengenal mesin sinkron: daya pengenal = MW / cos phi
    rg_ratio: float = 0.07  # R"G = 0,07 x X"d (IEC 60909-0, mesin tegangan tinggi)
    # X/R nyata mesin sinkron X"d / Ra (resistansi stator) untuk jaringan R ANSI dan komponen DC idc IEC. Dipakai bila
    # `Gen.xr_g` kosong (C37.010: generator besar 40 sampai 120).
    gen_xr: float = 40.0
    # Trafo step-up pembangkit sinkron (tidak ada pada model; ditambahkan hanya untuk hubung singkat).
    gsu_vk: float = 12.0
    gsu_vkr: float = 0.3
    gsu_vector_group: str = "YNd"
    # Pembangkit inverter: arus hubung singkat = k x arus pengenal (IEC 60909-0:2016, sumber arus penuh); k dari
    # `Gen.k_sc`, bila kosong nilai ini.
    inverter_k: float = 1.2
    # Saluran: aturan praktis saluran udara Z0 = 3 x Z1; kapasitansi diabaikan bila kosong.
    line_z0_factor: float = 3.0
    line_endtemp_c: float = 80.0  # suhu akhir penghantar untuk kasus arus minimum
    # Trafo jaringan.
    trafo_vkr: float = 0.3
    trafo_vector_group: str = "YNyn"
    trafo_mag0_percent: float = 100.0
    trafo_si0_hv_partial: float = 0.9
    trafo3_vector_group: str = "YNyn0d5"  # trafo tiga belitan tanpa vector group (hanya urutan nol)
    # Jaringan luar (impor) dan sumber ekuivalen pada bus slack: daya hubung singkat per tegangan.
    grid_sk_by_kv: dict = field(default_factory=lambda: {500: 15000.0, 275: 5000.0, 150: 3000.0, 70: 1500.0, 20: 500.0})
    grid_sk_min_ratio: float = 0.8  # Sk" minimum = 0,8 x Sk" maksimum
    grid_rx: float = 0.1
    grid_x0x: float = 1.0
    grid_r0x0: float = 0.1
    # Batas daya reaktif pembangkit untuk aliran daya (Mvar, dari daya pengenal Sn).
    q_min_sync: float = 0.3  # mesin sinkron: Qmin = -0,3 x Sn; Qmaks = Sn x sin(acos cos_phi)
    q_inverter: float = 0.33  # inverter: +-0,33 x Sn

    def q_limits(self, g, log: "TypicalLog") -> tuple:
        """(Qmin, Qmaks) tipikal pembangkit dalam Mvar. Impor tanpa batas.

        Sn dari pp_net.machine_sn (dicatat bila daya pengenal kosong). Batas yang kosong pada pembangkit dicatat.
        """
        if g.tp in GRID_TYPES:
            return -math.inf, math.inf
        from .pp_net import machine_sn

        sn = machine_sn(g, self, log)
        if g.tp in INVERTER_TYPES:
            lo, hi = -self.q_inverter * sn, self.q_inverter * sn
        else:
            lo, hi = -self.q_min_sync * sn, sn * math.sin(math.acos(self.cos_phi))
        for name, val in (("Q min", g.qmin), ("Q maks", g.qmax)):
            if val is None:
                log.add("gen", g.id, g.nm, name)
        return lo, hi

    def grid_sk(self, kv: float) -> float:
        if kv in self.grid_sk_by_kv:
            return float(self.grid_sk_by_kv[kv])
        near = min(self.grid_sk_by_kv, key=lambda k: abs(k - kv))
        return float(self.grid_sk_by_kv[near]) * kv / near

    def terminal_kv(self, sn_mva: float) -> float:
        """Tegangan terminal tipikal mesin sinkron menurut daya pengenalnya (kV)."""
        if sn_mva >= 100:
            return 13.8
        if sn_mva >= 20:
            return 11.0
        return 6.3

    def lines(self, trafo3: bool = False, inverter_k: str = "typical") -> list:
        """Ringkasan untuk daftar asumsi hasil. trafo3: model memiliki trafo tiga belitan (baris nilai tipikalnya
        hanya ditulis bila ada, sehingga asumsi model tanpa trafo tiga belitan tidak berubah). inverter_k: asal k
        inverter yang dipakai, `data_source` ("typical" juga bila tidak ada inverter: teks lama)."""
        xd = ", ".join(f"{k} {v:.2f}" for k, v in self.xdss.items())
        if inverter_k == "data":
            inv = "Pembangkit inverter (PLTS, PLTB, BESS): sumber arus k x arus pengenal dengan k dari data pembangkit, "
        elif inverter_k == "mixed":
            inv = (f"Pembangkit inverter (PLTS, PLTB, BESS): sumber arus k x arus pengenal dengan k dari data "
                   f"pembangkit; yang kosong memakai k = {fm(self.inverter_k, 1)} tipikal (SC01), ")
        else:
            inv = f"Pembangkit inverter (PLTS, PLTB, BESS): sumber arus k = {self.inverter_k:.1f} x arus pengenal, "
        return [
            f'Mesin sinkron: X"d tipikal per jenis ({xd} pu), daya pengenal = MW / {self.cos_phi:.2f}, '
            f'R"G = {self.rg_ratio:.2f} x X"d.',
            f"Setiap mesin sinkron diberi trafo step-up tipikal {self.gsu_vector_group} (Vk {self.gsu_vk:.0f} %, "
            f"Vkr {self.gsu_vkr:.1f} %, daya = daya pengenal mesin) sebagai power station unit IEC 60909. "
            "Trafo ini tidak ada pada model dan hanya dipakai untuk hubung singkat.",
            inv + "tanpa kontribusi urutan nol.",
            f"Saluran tanpa data urutan nol: Z0 = {self.line_z0_factor:.0f} x Z1; kapasitansi kosong dianggap nol.",
            f"Trafo tanpa data: Vkr {self.trafo_vkr:.1f} %, vector group {self.trafo_vector_group}, Vk0 = Vk, Vkr0 = Vkr.",
        ] + ([
            f"Trafo 3 belitan tanpa data urutan nol: vector group {self.trafo3_vector_group}, Vk0 = Vk dan "
            "Vkr0 = Vkr per pasangan belitan.",
        ] if trafo3 else []) + [
            "Jaringan luar tanpa data: Sk\" menurut tegangan ("
            + ", ".join(f"{k} kV {v:.0f} MVA" for k, v in self.grid_sk_by_kv.items())
            + f"), R/X {self.grid_rx:.1f}, X0/X {self.grid_x0x:.1f}.",
        ]


def data_source(typical_used: bool, data_used: bool) -> str:
    """Asal suatu besaran untuk teks asumsi: "data" (hanya data elemen), "mixed" (data dan tipikal), "typical"
    (tipikal saja, atau tidak dipakai sama sekali: teks lama tidak berubah)."""
    if data_used:
        return "mixed" if typical_used else "data"
    return "typical"


@dataclass
class TypicalUse:
    """Satu elemen yang memakai nilai tipikal: jenis, id, dan nama data yang diisi."""

    kind: str
    id: str
    label: str
    fields: list


class TypicalLog:
    """Pengumpul pemakaian nilai tipikal selama penerjemahan model."""

    def __init__(self) -> None:
        self._items: dict = {}

    def add(self, kind: str, ident: str, label: str, name: str) -> None:
        key = (kind, ident)
        if key not in self._items:
            self._items[key] = TypicalUse(kind, ident, label, [])
        if name not in self._items[key].fields:
            self._items[key].fields.append(name)

    def items(self) -> list:
        return list(self._items.values())

    def __len__(self) -> int:
        return len(self._items)

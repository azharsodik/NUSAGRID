"""Pustaka konduktor global dan kisaran nilai wajar, dasar pemeriksa model cerdas (DG05 sampai DG10).

Seluruh angka bersifat tipikal dan global (kampus dan industri), bukan data resmi satu utilitas. Setiap baris mencatat
sumbernya di kolom `source`. Status: diterima sebagai data tipikal sementara (2026-12-15); disesuaikan bila ada data katalog atau lapangan.

Legenda sumber:
- IEC 61089 / DIN 48204: konduktor ACSR (Al/St), resistansi DC pada 20 C.
- IEC 60228: resistansi konduktor kabel (Al atau Cu) pada 20 C.
- IEC 60104 / IEC 60889: kawat paduan aluminium 6201 (AAAC) dan Al keras.
- IEC 60502-2 (hingga 36 kV), IEC 60840 (36 sampai 170 kV), IEC 62067 (di atas 170 kV): kabel XLPE.
- Glover/Sarma, Grainger/Stevenson, Kundur: tabel tipikal reaktansi, kapasitansi, dan tegangan hubung singkat.
- "Entri lama": R, X, dan MVA sama persis dengan `constants.CONDUCTORS`, dipakai model contoh.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class LibConductor:
    id: str
    name: str
    kind: str  # "ACSR", "AAAC", atau "XLPE"
    r: float  # ohm/km
    x: float  # ohm/km
    c: Optional[float]  # nF/km
    amp: float  # arus kontinu per sirkuit (A)
    kv_min: float
    kv_max: float
    source: str


LIBRARY: tuple[LibConductor, ...] = (
    # ---- Entri lama (R, X sama persis dengan constants.CONDUCTORS; amp dipilih agar mva_at dekat dengan MVA lama) ----
    LibConductor("hawk", "ACSR Hawk (477 kcmil, 240/40 mm2)", "ACSR", 0.119, 0.397, 9.0, 800, 66, 170,
                 "Entri lama. R: IEC 61089 Al/St 240/40 R20=0.1198; arus: katalog 477 kcmil 26/7 pada 100 C; C: Grainger/Stevenson"),
    LibConductor("dove", "ACSR 150/25 mm2 (kode lama dove, bukan Dove 556,5 kcmil)", "ACSR", 0.19, 0.41, 8.5, 520, 20, 150,
                 "Entri lama. R mendekati IEC 61089 Al/St 150/25 R20=0.1939; arus ~520 A pada 100 C (DIN 48204 80 C: 470 A)"),
    LibConductor("zebra", "ACSR Zebra (berkas 2 sub-konduktor)", "ACSR", 0.033, 0.32, 11.5, 1250, 220, 275,
                 "Entri lama. R = Zebra 54/7 (0.0674 ohm/km, katalog 428/484 mm2) / 2 berkas; X dan C: Grainger/Stevenson tabel berkas"),
    LibConductor("xlpe", "Kabel XLPE 1000 mm2 Al", "XLPE", 0.027, 0.13, 180.0, 850, 110, 170,
                 "Entri lama. R: IEC 60228 Al 1000 mm2 R20=0.0291; C dan arus: katalog kabel 150 kV (IEC 60840), tanam trefoil"),
    # ---- Tegangan rendah dan menengah ----
    LibConductor("xlpe-lv-150", "Kabel XLPE 4x150 mm2 Al (0,6/1 kV)", "XLPE", 0.206, 0.08, None, 270, 0.2, 1.0,
                 "IEC 60228 Al 150 mm2 R20=0.206; X tipikal kabel 4-inti; arus tanam: IEC 60502-1 / katalog NA2XY"),
    LibConductor("aaac-lv-150", "AAAC 150 mm2 (SUTR)", "AAAC", 0.219, 0.33, None, 380, 0.2, 1.0,
                 "R dihitung dari resistivitas paduan 6201 0.0328 ohm.mm2/m (IEC 60104) pada 150 mm2; X tipikal jarak antar-fasa 0.4 m"),
    LibConductor("aaac-150", "AAAC 150 mm2 (SUTM)", "AAAC", 0.219, 0.35, 9.5, 400, 6, 36,
                 "R dihitung dari resistivitas paduan 6201 0.0328 ohm.mm2/m (IEC 60104); X, C: Grainger/Stevenson jarak 1.2 m; arus katalog AAAC"),
    LibConductor("aaac-240", "AAAC 240 mm2 (SUTM)", "AAAC", 0.137, 0.34, 10.0, 530, 6, 36,
                 "R dihitung dari resistivitas paduan 6201 0.0328 ohm.mm2/m (IEC 60104); X, C: Grainger/Stevenson; arus katalog AAAC"),
    LibConductor("xlpe-mv-240", "Kabel XLPE 3x240 mm2 Al (12/20 kV)", "XLPE", 0.125, 0.10, 300.0, 360, 6, 24,
                 "IEC 60228 Al 240 mm2 R20=0.125; X, C dan arus tanam: IEC 60502-2 / katalog NA2XSEY 12/20 kV"),
    LibConductor("xlpe-mv-300", "Kabel XLPE 3x300 mm2 Al (18/30 kV)", "XLPE", 0.100, 0.11, 270.0, 400, 24, 36,
                 "IEC 60228 Al 300 mm2 R20=0.100; X, C dan arus tanam: IEC 60502-2 / katalog 18/30 kV"),
    # ---- Tegangan tinggi ----
    LibConductor("xlpe-66-630", "Kabel XLPE 630 mm2 Al (36/66 kV)", "XLPE", 0.0469, 0.12, 190.0, 650, 36, 72.5,
                 "IEC 60228 Al 630 mm2 R20=0.0469; X, C dan arus: IEC 60840 / katalog kabel 66 kV"),
    LibConductor("xlpe-220-1600", "Kabel XLPE 1600 mm2 Cu (220 kV)", "XLPE", 0.0113, 0.11, 200.0, 1100, 170, 300,
                 "IEC 60228 Cu 1600 mm2 R20=0.0113; X, C dan arus: IEC 60840 / katalog kabel 220 kV"),
    LibConductor("acsr-zebra-3b", "ACSR Zebra berkas 3", "ACSR", 0.0225, 0.29, 12.5, 2700, 300, 420,
                 "R = Zebra 0.0674 ohm/km / 3; arus 3 x ~900 A (katalog Zebra 75 C); X dan C: Grainger/Stevenson (berkas 3), Kundur tabel saluran 345-400 kV"),
    LibConductor("acsr-zebra-4b", "ACSR Zebra berkas 4", "ACSR", 0.0168, 0.265, 13.5, 3600, 420, 550,
                 "R = Zebra 0.0674 ohm/km / 4; arus 4 x ~900 A (katalog Zebra 75 C); X dan C: Grainger/Stevenson (berkas 4), Kundur tabel saluran 500 kV"),
    LibConductor("xlpe-500-2500", "Kabel XLPE 2500 mm2 Cu (500 kV)", "XLPE", 0.0072, 0.10, 170.0, 1300, 300, 550,
                 "R mendekati IEC 62067 Cu 2500 mm2 (penampang besar, efek kulit); X, C dan arus: katalog kabel 400-500 kV"),
)

_BY_ID = {c.id: c for c in LIBRARY}


def lib_conductor(cid: Optional[str]) -> Optional[LibConductor]:
    return _BY_ID.get(cid) if cid else None


def conductors_for_kv(kv: float) -> list[LibConductor]:
    return [c for c in LIBRARY if c.kv_min <= kv <= c.kv_max]


def mva_at(c: LibConductor, kv: float) -> float:
    return math.sqrt(3) * kv * c.amp / 1000.0


@dataclass(frozen=True)
class Range:
    lo: float
    hi: float
    source: str


# Kelas tegangan (kV) yang dipakai tabel kisaran. Nilai kV lain dipetakan ke kelas terdekat (jarak log).
KV_CLASSES = (0.4, 11, 20, 33, 66, 110, 150, 220, 275, 400, 500)

_SRC_LINE = "Batas rekayasa dari pustaka konduktor ini (IEC 61089/60228/60502/60840), Glover/Sarma, Grainger/Stevenson"
_SRC_LOAD = "Batas rekayasa (bukan standar): ukuran tipikal beban per bus menurut kelas tegangan; ditinjau pengguna"
_SRC_PF = "Faktor daya beban 0.5 sampai 1.0: Grainger/Stevenson; di luar itu hampir pasti salah ketik"
_SRC_LEN = "Batas rekayasa (bukan standar): panjang tipikal satu saluran menurut kelas tegangan (Glover/Sarma, Grainger/Stevenson); ditinjau pengguna"
_SRC_VK = "IEC 60076-5 dan tabel tipikal trafo (Kundur, Glover/Sarma); SPLN D3 untuk trafo distribusi dan GI"
_SRC_KV = "Rentang tegangan sistem dari IEC 60038 (0.22 kV sampai 800 kV)"

# (lo, hi) per kelas, urutan sama dengan KV_CLASSES.
_R = (0.04, 2.0), (0.05, 1.5), (0.04, 1.2), (0.03, 1.0), (0.02, 0.8), (0.015, 0.6), (0.01, 0.5), (0.008, 0.3), \
     (0.005, 0.25), (0.004, 0.15), (0.003, 0.1)
_X = (0.05, 0.5), (0.07, 0.5), (0.07, 0.5), (0.07, 0.5), (0.08, 0.5), (0.08, 0.5), (0.08, 0.5), (0.08, 0.5), \
     (0.08, 0.5), (0.07, 0.4), (0.07, 0.4)
_C = (5, 800), (5, 500), (5, 500), (5, 500), (5, 400), (5, 400), (5, 400), (5, 300), (5, 300), (5, 250), (5, 250)
_MW = (0.0005, 1), (0.01, 30), (0.05, 60), (0.1, 100), (0.5, 200), (1, 400), (1, 800), (5, 1500), (5, 1500), \
      (20, 3000), (20, 3000)
_LEN = (0.01, 5), (0.05, 50), (0.05, 80), (0.1, 100), (0.1, 150), (0.5, 250), (0.5, 300), (1, 400), (1, 500), \
       (5, 700), (5, 800)
_VK = (2, 8), (3, 10), (3, 10), (4, 12), (5, 16), (6, 20), (6, 20), (8, 25), (8, 25), (8, 25), (8, 25)

for _tbl in (_R, _X, _C, _LEN, _MW, _VK):
    assert len(_tbl) == len(KV_CLASSES), "tabel kisaran tidak sama panjang dengan KV_CLASSES"

RANGES: dict[tuple[str, str, float], Range] = {}


def _fill(kind: str, field: str, values, source: str) -> None:
    assert len(values) == len(KV_CLASSES), (kind, field)
    for kv, (lo, hi) in zip(KV_CLASSES, values):
        RANGES[(kind, field, kv)] = Range(lo, hi, source)


_fill("line", "r", _R, _SRC_LINE + " (ohm/km)")
_fill("line", "x", _X, _SRC_LINE + " (ohm/km)")
_fill("line", "c", _C, _SRC_LINE + " (nF/km; saluran udara 8-14, kabel 100-400)")
_fill("line", "len", _LEN, _SRC_LEN + " (km)")
_fill("load", "mw", _MW, _SRC_LOAD)
_fill("load", "pf", [(0.5, 1.0)] * len(KV_CLASSES), _SRC_PF)
_fill("trafo", "vk", _VK, _SRC_VK + " (%, kelas sisi tinggi)")
_fill("bus", "kv", [(0.2, 800)] * len(KV_CLASSES), _SRC_KV)


def range_for(kind: str, field: str, kv: float) -> Optional[Range]:
    """Kisaran wajar untuk kelas tegangan terdekat (jarak log). None bila jenis atau kolom tidak dikenal.

    Bila dua kelas berjarak log sama, dipilih kelas yang lebih rendah.
    """
    if kv is None or kv <= 0:
        return None
    best = None
    for cls in KV_CLASSES:
        if (kind, field, cls) in RANGES and (best is None or abs(math.log(kv / cls)) < abs(math.log(kv / best))):
            best = cls
    return RANGES[(kind, field, best)] if best is not None else None

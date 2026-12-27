"""Konstanta domain modul Network (dipindahkan dari prototipe source/network/model.js)."""
from __future__ import annotations

from dataclasses import dataclass

# Lokasi gardu induk contoh (data ilustrasi, bukan data resmi).
SITE = {
    "pnk": {"n": "GI Pontianak", "lat": -0.03, "lon": 109.34},
    "sgk": {"n": "GI Singkawang", "lat": 0.91, "lon": 108.99},
    "smb": {"n": "GI Sambas", "lat": 1.36, "lon": 109.30},
    "sgg": {"n": "GI Sanggau", "lat": 0.12, "lon": 110.60},
    "stg": {"n": "GI Sintang", "lat": 0.08, "lon": 111.49},
    "ktp": {"n": "GI Ketapang", "lat": -1.83, "lon": 109.98},
    "ptb": {"n": "GI Putussibau", "lat": 0.83, "lon": 112.93},
    "ses": {"n": "Titik interkoneksi Sesco", "lat": 1.05, "lon": 110.05},
}

KVS = (500, 275, 150, 70, 20)  # hanya saran; tegangan bus boleh nilai desimal apa pun > 0
BUS_TYPES = ("Slack", "PV", "PQ")

# Jenis pembangkit: nama tampilan, huruf simbol, kunci warna token.
GEN_TYPES = {
    "coal": {"n": "PLTU", "l": "U", "tok": "gen-coal"},
    "gas": {"n": "PLTG/GU", "l": "G", "tok": "gen-gas"},
    "diesel": {"n": "PLTD", "l": "D", "tok": "gen-diesel"},
    "hydro": {"n": "PLTA/MH", "l": "A", "tok": "gen-hydro"},
    "bio": {"n": "PLTBm", "l": "B", "tok": "gen-bio"},
    "solar": {"n": "PLTS", "l": "S", "tok": "gen-solar"},
    "wind": {"n": "PLTB", "l": "W", "tok": "gen-wind"},
    "bess": {"n": "BESS", "l": "E", "tok": "gen-bess"},
    "import": {"n": "Impor", "l": "I", "tok": "gen-import"},
    "other": {"n": "Lainnya", "l": "L", "tok": "gen-other"},
}
GEN_ORDER = ("coal", "gas", "diesel", "hydro", "bio", "solar", "wind", "bess", "import", "other")

# Deret waktu tahap 3. Kolom BESS dan mode Q pada Gen kosong = nilai bawaan di bawah.
BESS_DEFAULTS = {"eff": 0.90, "soc_min": 0.10, "soc_max": 0.90, "soc0": 0.50}
BESS_HOURS_TYPICAL = 2.0  # kapasitas energi tipikal: jam x daya
QV_DEFAULTS = {"qv_v1": 0.97, "qv_v2": 1.03, "qv_q": 0.33}
PF_G_DEFAULT = 1.0
# strategi BESS dan mode Q: nilai model -> teks panel; kosong = tidak dipakai
BS_MODE_TEXT = {"jadwal": "Jadwal", "pangkas": "Pangkas puncak"}
BS_MODES = tuple(BS_MODE_TEXT)
Q_MODE_TEXT = {"pf": "Faktor daya", "qv": "Q(V)"}
Q_MODES = tuple(Q_MODE_TEXT)


@dataclass(frozen=True)
class Conductor:
    id: str
    name: str
    r: float  # ohm per km
    x: float  # ohm per km
    mva: float  # rating termal


CONDUCTORS = (
    Conductor("hawk", "ACSR Hawk", 0.119, 0.397, 260),
    Conductor("dove", "ACSR 150/25 (kode dove)", 0.19, 0.41, 160),
    Conductor("zebra", "ACSR Zebra 2x", 0.033, 0.32, 500),
    Conductor("xlpe", "Kabel XLPE", 0.027, 0.13, 220),
)


def conductor(cid):
    for c in CONDUCTORS:
        if c.id == cid:
            return c
    return None


# Faktor pertumbuhan beban terhadap 2026 (data ilustrasi).
GROW = {2026: 1.0, 2030: 1.225, 2035: 1.578}

# Varian jaringan: tahun dan nama tampilan.
VARIANTS = (
    (2026, "2026 Eksisting"),
    (2030, "2030 RUPTL"),
    (2035, "2035 RUPTL"),
)

# Nama koleksi dan nama tampilan per jenis elemen.
COLL = {
    "bus": "buses", "line": "lines", "trafo": "trafos", "trafo3": "trafo3s",
    "gen": "gens", "load": "loads", "cap": "caps", "switch": "switches",
}
KIND_NAME = {
    "bus": "Bus", "line": "Saluran", "trafo": "Trafo", "trafo3": "Trafo 3 belitan",
    "gen": "Pembangkit", "load": "Beban", "cap": "Shunt", "switch": "Saklar",
}
KIND_ORDER = ("bus", "line", "trafo", "trafo3", "gen", "load", "cap", "switch")
# Jenis elemen opsional (tahap 4): koleksi kosong tidak ditulis ke kamus model, lembar Excel, atau pohon model,
# supaya model dan berkas lama tetap sama persis.
OPTIONAL_KINDS = ("trafo3", "switch")

SEVERITY_RANK = {"alarm": 3, "caution": 2, "info": 1}
SEVERITY_LABEL = {"alarm": "Galat", "caution": "Peringatan", "info": "Info"}

# Riwayat penyuntingan dibatasi 40 langkah, sama dengan prototipe.
HISTORY_LIMIT = 40

# Ukuran kanvas diagram satu garis (satuan piksel diagram) dan tinggi batang bus.
DIAGRAM_W = 778
DIAGRAM_H = 620
BAR_H = 18

DISCLAIMER = (
    "Data sintetis, bukan data resmi. Hasil wajib direview engineer berwenang "
    "sebelum dipakai untuk keputusan."
)

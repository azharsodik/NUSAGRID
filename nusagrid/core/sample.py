"""Model contoh jaringan transmisi Kalimantan Barat (data ilustrasi, bukan data resmi).

Dipindahkan dari initModel() prototipe. Hasilnya dicocokkan dengan keluaran prototipe pada
tests/golden/network_golden.json.
"""
from __future__ import annotations

import math

from ..fmt import to_fixed
from .constants import SITE, conductor
from .model import Bus, Cap, Gen, Line, Load, Network, Trafo


def route_km(a, b) -> float:
    """Jarak haversine antara dua titik (lat, lon) dikali 1,2 untuk jalur saluran. Hasil dalam km."""
    if None in (a.lat, a.lon, b.lat, b.lon):
        return 0.0
    R, r = 6371.0, math.pi / 180
    dl = (b.lat - a.lat) * r
    dn = (b.lon - a.lon) * r
    h = math.sin(dl / 2) ** 2 + math.cos(a.lat * r) * math.cos(b.lat * r) * math.sin(dn / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h)) * 1.2


def init_model() -> Network:
    def B(id_, nm, kv, tp, cod, x, y, w, site):
        s = SITE[site]
        return Bus(id_, nm, kv, tp, cod, x, y, w, site, s["lat"], s["lon"])

    buses = [
        B("pnk", "GI Pontianak", 150, "Slack", 2005, 40, 335, 230, "pnk"),
        B("sgk", "GI Singkawang", 150, "PV", 2010, 40, 205, 170, "sgk"),
        B("sg2", "GI Singkawang 275 kV", 275, "PQ", 2018, 300, 205, 90, "sgk"),
        B("smb", "GI Sambas", 150, "PQ", 2015, 40, 84, 120, "smb"),
        B("ses", "Titik interkoneksi Sesco", 275, "PV", 2018, 430, 84, 170, "ses"),
        B("se1", "Sesco 150 kV", 150, "PQ", 2022, 430, 205, 150, "ses"),
        B("sgg", "GI Sanggau", 150, "PV", 2012, 340, 335, 180, "sgg"),  # lebih lebar agar kapasitor K-03 muat bersama label hasil
        B("stg", "GI Sintang", 150, "PQ", 2020, 590, 335, 130, "stg"),
        B("ktp", "GI Ketapang", 150, "Slack", 2010, 40, 500, 170, "ktp"),
        B("ptb", "GI Putussibau", 150, "Slack", 2012, 590, 500, 120, "ptb"),
    ]
    bm = {b.id: b for b in buses}

    def L(id_, a, b, kv, cond, rate, cod):
        c = conductor(cond)
        return Line(id_, a, b, kv, float(to_fixed(route_km(bm[a], bm[b]), 1)), cond, c.r, c.x, rate, cod, 1)

    lines = [
        L("L-01", "pnk", "sgk", 150, "hawk", 260, 2010),
        L("L-02", "sgk", "smb", 150, "dove", 160, 2015),
        L("L-03", "pnk", "sgg", 150, "hawk", 260, 2012),
        L("L-04", "sgg", "stg", 150, "hawk", 180, 2020),
        L("L-05", "stg", "ptb", 150, "dove", 100, 2032),
        L("L-06", "pnk", "ktp", 150, "hawk", 180, 2030),
        L("L-07", "sg2", "ses", 275, "zebra", 500, 2018),
        L("L-08", "se1", "sgg", 150, "hawk", 220, 2022),
    ]
    trafos = [
        Trafo("T-01", "IBT SGK 275/150 kV", "sg2", "sgk", 500, 12.5, 2018),
        Trafo("T-02", "IBT SES 275/150 kV", "ses", "se1", 250, 12, 2022, ax=540, bx=540),
    ]

    def G(id_, nm, tp, mw, cod, ret, bus):
        return Gen(id_, nm, tp, mw, cod, ret, bus)

    gens = [
        G("G-01", "PLTU A", "coal", 100, 2016, 2046, "pnk"),
        G("G-02", "PLTU B", "coal", 230, 2019, 2050, "sgk"),
        G("G-03", "PLTD Kota", "diesel", 280, 2005, 2036, "pnk"),
        G("G-04", "PLTD Ketapang", "diesel", 60, 2010, 2046, "ktp"),
        G("G-05", "PLTMH Timur", "hydro", 20, 2012, 2060, "ptb"),
        G("G-06", "PLTBm C", "bio", 35, 2018, 2048, "sgg"),
        G("G-07", "PLTS Utara", "solar", 20, 2023, 2058, "sgk"),
        G("G-08", "PLTS Utara fase 2", "solar", 60, 2026, 2062, "sgk"),
        G("G-09", "Impor Sesco", "import", 230, 2018, 2060, "ses"),
        G("G-10", "BESS Selatan", "bess", 25, 2027, 2042, "pnk"),
        G("G-11", "PLTG B", "gas", 200, 2029, 2064, "pnk"),
        G("G-12", "BESS Pontianak", "bess", 50, 2029, 2044, "pnk"),
        G("G-13", "PLTS Sanggau", "solar", 80, 2028, 2063, "sgg"),
        G("G-14", "PLTS Sintang", "solar", 60, 2029, 2064, "stg"),
        G("G-15", "PLTS Ketapang", "solar", 80, 2030, 2065, "ktp"),
        G("G-16", "PLTS Sambas", "solar", 70, 2030, 2066, "smb"),
        G("G-17", "PLTB Barat", "wind", 50, 2030, 2060, "smb"),
        G("G-18", "BESS Sanggau", "bess", 50, 2031, 2046, "sgg"),
        G("G-19", "PLTBm D", "bio", 55, 2033, 2060, "ktp"),
        G("G-20", "PLTS Sanggau fase 2", "solar", 100, 2033, 2068, "sgg"),
        G("G-21", "PLTS Pontianak Timur", "solar", 90, 2033, 2069, "pnk"),
        G("G-22", "BESS Ketapang", "bess", 50, 2034, 2049, "ktp"),
        G("G-23", "PLTS Sintang fase 2", "solar", 80, 2035, 2071, "stg"),
        G("G-24", "PLTB Ketapang", "wind", 50, 2035, 2065, "ktp"),
    ]

    share = {"pnk": 0.40, "sgk": 0.15, "smb": 0.06, "sgg": 0.12, "stg": 0.09, "ktp": 0.13, "ptb": 0.05}
    loads = []
    for i, (b, s) in enumerate(share.items(), start=1):
        loads.append(
            Load(
                f"D-0{i}",
                "Beban " + SITE[b]["n"].replace("GI ", ""),
                b,
                float(to_fixed(757.4 * s, 1)),
                0.82 if b == "ktp" else 0.92,
            )
        )
    caps = [
        Cap("K-01", "Kapasitor GI Sintang", "stg", 10, 2022),
        Cap("K-02", "Kapasitor GI Ketapang", "ktp", 15, 2024),
        # Kompensasi reaktif ilustratif: ditambahkan agar contoh tetap layak hitung dengan batas Q pembangkit aktif
        # (spec §18.2). Dipasang di bus yang tegangannya diatur pembangkit: sgg bertipe PV; ktp dan ptb bertipe Slack,
        # tetapi dihitung sebagai PV setelah tersambung ke pulau utama (2030 dan 2032), yaitu saat kapasitornya beroperasi.
        # Tegangan bus karenanya tetap sama dengan perhitungan tanpa batas Q.
        Cap("K-03", "Kapasitor GI Sanggau", "sgg", 120, 2020),
        Cap("K-04", "Kapasitor GI Ketapang 2", "ktp", 40, 2030),
        Cap("K-05", "Kapasitor GI Putussibau", "ptb", 80, 2032),
    ]
    return Network(buses, lines, trafos, gens, loads, caps)

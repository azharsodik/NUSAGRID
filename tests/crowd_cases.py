"""Tata letak padat yang deterministik untuk menguji penempat label hasil.

Model contoh sengaja dirapatkan secara acak menurut benih (hanya `random.random()`, supaya urutannya sama pada semua
versi Python): delapan lokasi pada peta atau sepuluh bus pada skematik ditumpuk dalam gugus kecil. Pada tata letak
seperti ini tidak semua tabrakan label dapat dihindari, sehingga yang diuji adalah anggaran tabrakan, bukan nol.
"""
import random

BUS_IDS = ("pnk", "sgk", "sg2", "smb", "ses", "se1", "sgg", "stg", "ktp", "ptb")
SITE_BUS_IDS = ("pnk", "sgk", "smb", "sgg", "stg", "ktp", "ptb", "ses")  # satu bus pembawa koordinat untuk tiap lokasi


def crowded_geo(net, seed: int):
    """Delapan lokasi dalam gugus sekitar 14 sampai 33 px pada peta."""
    r = random.Random(seed).random
    spread = (0.10, 0.14, 0.18, 0.24)[int(r() * 4)]  # derajat; satu derajat sekitar 136 px
    cx, cy = 109.4 + r() * 1.2, r() * 0.8
    out = net.clone()
    for ident in SITE_BUS_IDS:
        b = out.get("bus", ident)
        b.lat, b.lon = cy + (r() - 0.5) * spread, cx + (r() - 0.5) * spread * 1.4
    return out


def crowded_schematic(net, seed: int):
    """Sepuluh bus dalam gugus selebar 90 sampai 220 px pada skematik (kelipatan 10, seperti kisi diagram)."""
    r = random.Random(seed).random
    spread = (90, 130, 170, 220)[int(r() * 4)]
    cx, cy = 500 + int(r() * 30) * 10, 250 + int(r() * 15) * 10
    out = net.clone()
    for ident in BUS_IDS:
        b = out.get("bus", ident)
        b.x = cx + round((r() - 0.5) * spread * 1.6, -1)
        b.y = cy + round((r() - 0.5) * spread, -1)
    return out

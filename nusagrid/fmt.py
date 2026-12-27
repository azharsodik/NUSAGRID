"""Format angka dan teks bergaya Indonesia (titik ribuan, koma desimal).

Perilaku dipertahankan dari prototipe (framework/common.js dan comp.js), termasuk
pembulatan toFixed() JavaScript: nilai persis di tengah dibulatkan ke atas,
berbeda dari round() Python yang membulatkan ke genap.
"""
from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Context, Decimal

__all__ = ["fm", "fm_fast", "fm_i", "kv_text", "same_kv", "parse_num", "js_round", "code", "hh", "clamp", "to_fixed"]

_CTX = Context(prec=80)
_NUM = re.compile(r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_GROUPED = re.compile(r"^[1-9][0-9]{0,2}(\.[0-9]{3})+$")
_THOUSANDS = re.compile(r"\B(?=(\d{3})+(?!\d))")


def to_fixed(x: float, d: int) -> str:
    """Setara Number.prototype.toFixed: nilai biner persis, tengah dibulatkan ke atas."""
    q = Decimal(1).scaleb(-d)
    return format(Decimal(x).quantize(q, rounding=ROUND_HALF_UP, context=_CTX), "f")


def js_round(v: float) -> int:
    """Setara Math.round: .5 dibulatkan ke arah +tak hingga."""
    return int(math.floor(v + 0.5))


def fm(x, d: int = 0) -> str:
    """Format angka Indonesia, mis. fm(1234.5, 1) -> '1.234,5'. Kosong atau tak hingga menjadi '–'."""
    if x is None:
        return "–"
    try:
        xf = float(x)
    except (TypeError, ValueError):
        return "–"
    if not math.isfinite(xf):
        return "–"
    s = to_fixed(abs(xf), d)
    ip, _, fp = s.partition(".")
    ip = _THOUSANDS.sub(".", ip)
    neg = xf < 0 and float(s) != 0
    return ("−" if neg else "") + ip + ("," + fp if fp else "")


_POW10 = tuple(10.0 ** d for d in range(10))
_FIXED = tuple(f"%.{d}f" for d in range(10))


def fm_fast(x, d: int = 0) -> str:
    """Sama dengan fm(x, d) tetapi jauh lebih cepat untuk float biasa (label per jam deret waktu). Format Python
    membulatkan nilai biner persis seperti toFixed kecuali pada nilai yang persis di tengah (mis. 0,125 ke 2 desimal:
    Python ke genap, toFixed ke atas), jadi nilai di dekat tengah, nilai sangat besar, dan masukan bukan float biasa
    memakai fm."""
    if x.__class__ is not float or d.__class__ is not int or not 0 <= d < 10:
        return fm(x, d)
    a = abs(x)
    scaled = a * _POW10[d]
    if not scaled < 1e12:  # juga NaN dan tak hingga
        return fm(x, d)
    frac = scaled - int(scaled)
    if -1e-9 < frac - 0.5 < 1e-9:  # dekat tengah: pembulatan toFixed
        return fm(x, d)
    s = _FIXED[d] % a
    if a >= 999.5:
        ip, _, fp = s.partition(".")
        s = _THOUSANDS.sub(".", ip) + ("," + fp if fp else "")
    else:
        s = s.replace(".", ",")
    if x < 0 and s.strip("0,.") != "":
        return "−" + s
    return s


def kv_text(kv) -> str:
    """Tegangan untuk teks: bulat tanpa desimal, selain itu sampai 2 desimal tanpa nol di belakang (13,8; 0,4)."""
    s = fm(kv, 2)
    return s.rstrip("0").rstrip(",") if "," in s else s


def same_kv(a, b) -> bool:
    """Dua tegangan dianggap sama bila selisih relatifnya kurang dari 1e-6."""
    return abs(a - b) <= 1e-6 * max(abs(a), abs(b), 1)


def fm_i(v, d: int, year: bool = False) -> str:
    """Nilai untuk kolom isian: kosong bila tidak ada, bilangan bulat tanpa pemisah untuk tahun."""
    if v is None:
        return ""
    try:
        vf = float(v)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(vf):
        return ""
    return str(js_round(vf)) if year else fm(vf, d)


def parse_num(s):
    """Baca angka dari teks pengguna.

    Menerima '1.234,5' (Indonesia), '1234.5', '1.234' (dibaca 1234), spasi, dan minus Unicode.
    Penyimpangan dari prototipe: '0.119' dibaca 0,119 (kelompok ribuan tidak pernah diawali nol),
    sedangkan prototipe membacanya 119.
    Mengembalikan None untuk teks kosong dan melempar ValueError bila bukan angka.
    """
    t = "" if s is None else str(s)
    t = re.sub(r"\s", "", t.strip().replace("−", "-"))
    if t == "":
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".", 1)
    elif _GROUPED.match(t):
        t = t.replace(".", "")
    if not _NUM.match(t):
        raise ValueError(f"bukan angka: {s!r}")
    n = float(t)
    if not math.isfinite(n):
        raise ValueError(f"bukan angka: {s!r}")
    return n


def code(ident) -> str:
    """Kode tampilan sebuah id, mis. 'pnk' -> 'PNK'."""
    return str(ident).upper()


def hh(n: int) -> str:
    return f"{int(n) % 100:02d}"


def clamp(v, a, b):
    return max(a, min(b, v))

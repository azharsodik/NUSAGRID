"""Impor kasus MATPOWER (`.m`) sebagai model NUSAGRID.

Pemetaan (simbol: Sb = basis daya berkas, Zb = kV^2 / Sb, f = 60 Hz):
  * bus -> Bus (tipe 3/2/1 -> Slack/PV/PQ; BASE_KV 0 diganti tegangan dasar pilihan pengguna);
  * PD/QD bus -> Load dengan Q tetap; BS bus -> Cap; GS bus tidak dimodelkan (peringatan);
  * cabang TAP = 0, SHIFT = 0, kV kedua ujung sama -> Line sepanjang 1 km dengan R, X, C dalam ohm dan nF;
  * cabang lain -> Trafo: ujung a = bus "from" (sisi tap), rasio tetap TAP, geser fasa SHIFT, impedansi
    Vk/Vkr dari R + jX. B cabang trafo menjadi shunt di kedua bus (rangkaian pi MATPOWER);
  * gen -> Gen jenis "other" dengan P terjadwal, setpoint tegangan, dan batas Q dari berkas; PMIN > 0 -> `pmin`;
    RAMP_30 > 0 -> `ramp` (%/menit);
  * gencost (biaya daya aktif) -> `c0`, `c1`, `c2`. Polinomial sampai orde dua disalin; orde lebih tinggi dan model
    piecewise linear didekati dengan garis lurus lewat titik ujung (peringatan). STARTUP/SHUTDOWN tidak dipakai.
Elemen tak aktif (status 0, bus tipe 4) dilewati dan setiap hal dicatat sebagai peringatan impor.
Tidak butuh pandapower.
"""
from __future__ import annotations

import math
import os
from typing import Optional

from . import matpower as mp
from .constants import KIND_ORDER, VARIANTS
from .excel_io import ImportIssue, ImportResult
from .layout import auto_layout
from .matpower import MpcCase, MpcError, parse_mpc
from .model import Bus, Cap, Gen, Line, Load, Network, Trafo

F_HZ = 60.0
COD = min(y for y, _ in VARIANTS)
BUS_TP = {3: "Slack", 2: "PV", 1: "PQ"}

# Kolom yang dipakai pemetaan; nilainya harus berhingga.
_USED = {
    "bus": {mp.BUS_I: "BUS_I", mp.BUS_TYPE: "BUS_TYPE", mp.PD: "PD", mp.QD: "QD", mp.GS: "GS", mp.BS: "BS",
            mp.BASE_KV: "BASE_KV"},
    "gen": {mp.GEN_BUS: "GEN_BUS", mp.PG: "PG", mp.QG: "QG", mp.QMAX: "QMAX", mp.QMIN: "QMIN", mp.VG: "VG",
            mp.GEN_STATUS: "GEN_STATUS", mp.PMAX: "PMAX"},
    "branch": {mp.F_BUS: "F_BUS", mp.T_BUS: "T_BUS", mp.BR_R: "BR_R", mp.BR_X: "BR_X", mp.BR_B: "BR_B",
               mp.RATE_A: "RATE_A", mp.TAP: "TAP", mp.SHIFT: "SHIFT", mp.BR_STATUS: "BR_STATUS"},
}


def _g(v: float) -> str:
    """Angka untuk pesan impor dengan koma desimal (format proyek, seperti `fmt.fm`), tanpa pemisah ribuan."""
    return f"{v:g}".replace(".", ",")


EQ_LINES_NOTE = ("Saluran hasil impor adalah impedansi ekuivalen dari sumber, tanpa konduktor dan tanpa rating termal bila "
                 "sumber tidak memberikannya; temuan \"saluran tanpa rating\" wajar muncul dan kisaran R dan X per km tidak diperiksa.")


def vset_conflicts(gens) -> list[tuple[str, list[float]]]:
    """(bus, nilai setpoint berbeda) untuk bus dengan beberapa pembangkit bersetpoint tegangan berbeda."""
    by_bus: dict[str, list[float]] = {}
    for g in gens:
        if g.vset is not None:
            by_bus.setdefault(g.bus, []).append(g.vset)
    return [(b, sorted(set(v))) for b, v in by_bus.items() if len(set(v)) > 1]


def _plain(v: float):
    """Bilangan bulat disimpan sebagai int (138, bukan 138.0); nilai lain apa adanya."""
    return int(v) if float(v).is_integer() else float(v)


def line_through(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float]:
    """(c0, c1, c2) garis lurus lewat dua titik biaya (MW, biaya/jam); x1 > x0."""
    c1 = (y1 - y0) / (x1 - x0)
    return y0 - c1 * x0, c1, 0.0


def _gen_cost(row: list[float], pmin: float, pmax: float) -> tuple[Optional[tuple], str]:
    """((c0, c1, c2), catatan) dari satu baris gencost; biaya None bila baris tidak dapat dipakai. `pmin` dan `pmax`
    adalah titik ujung untuk pendekatan polinomial berorde lebih dari dua."""
    if len(row) < 4 or row[0] not in (1, 2) or not (row[3] >= 1 and float(row[3]).is_integer()):
        return None, "MODEL atau NCOST tidak sah"
    model, n = int(row[0]), int(row[3])
    data = row[4:4 + n * (2 if model == 1 else 1)]
    if len(data) < n * (2 if model == 1 else 1):
        return None, f"data biaya kurang dari NCOST = {n}"
    if not all(math.isfinite(v) for v in data):
        return None, "data biaya bukan bilangan berhingga"
    if model == 1:
        xs, ys = data[0::2], data[1::2]
        if n < 2 or xs[-1] <= xs[0]:
            return None, "biaya piecewise linear memerlukan paling sedikit dua titik dengan P naik"
        return line_through(xs[0], ys[0], xs[-1], ys[-1]), "biaya piecewise linear"
    if n <= 3:  # koefisien tersusun dari orde tertinggi
        c = data[::-1] + [0.0] * (3 - n)
        return (c[0], c[1], c[2]), ""

    def f(p: float) -> float:
        y = 0.0
        for a in data:
            y = y * p + a
        return y

    lo = pmin if 0 < pmin < pmax else 0.0
    return line_through(lo, f(lo), pmax, f(pmax)), f"polinomial dengan {n} koefisien"


def _check_finite(case: MpcCase, base_kv: float) -> None:
    if not (math.isfinite(case.base_mva) and case.base_mva > 0):
        raise MpcError(f"Nilai {case.base_mva} di mpc.baseMVA bukan bilangan berhingga yang lebih dari nol")
    if not (isinstance(base_kv, (int, float)) and math.isfinite(base_kv) and base_kv > 0):
        raise MpcError(f"Tegangan dasar {base_kv} kV tidak sah (harus bilangan berhingga lebih dari nol)")
    for table, cols in _USED.items():
        for i, row in enumerate(getattr(case, table), 1):
            for c, name in cols.items():
                if not math.isfinite(row[c]):
                    raise MpcError(f"Nilai {row[c]} di mpc.{table} baris {i}, kolom {name}, bukan bilangan berhingga")


def _bus_no(v: float, where: str) -> int:
    if v != int(v):
        raise MpcError(f"Nomor bus {_g(v)} di {where} bukan bilangan bulat")
    return int(v)


def mpc_to_network(case: MpcCase, base_kv: float = 138.0) -> tuple[Network, list[ImportIssue]]:
    """Model NUSAGRID dari kasus MATPOWER, beserta peringatan impor. Berkas tidak sah: `MpcError`."""
    _check_finite(case, base_kv)
    issues: list[ImportIssue] = []

    def warn(table: str, row: int, msg: str) -> None:
        issues.append(ImportIssue("warning", table, row, "", msg))

    stem = case.name or "mpc"
    sb = float(case.base_mva)
    net = Network(f_hz=F_HZ, growth={y: 1.0 for y, _ in VARIANTS})

    # ---- bus
    kv_of: dict[int, float] = {}
    isolated: dict[int, int] = {}  # nomor bus tipe 4 -> baris
    bus_row: dict[int, list] = {}
    no_kv = 0
    for i, row in enumerate(case.bus, 1):
        n = _bus_no(row[mp.BUS_I], f"mpc.bus baris {i}")
        if n in bus_row or n in isolated:
            raise MpcError(f"Nomor bus {n} ganda di mpc.bus baris {i}")
        tp = int(row[mp.BUS_TYPE]) if row[mp.BUS_TYPE] == int(row[mp.BUS_TYPE]) else 0
        if tp == 4:
            isolated[n] = i
            continue
        if tp not in BUS_TP:
            raise MpcError(f"Tipe bus {_g(row[mp.BUS_TYPE])} di mpc.bus baris {i} tidak dikenal (pilihan: 1, 2, 3, 4)")
        kv = row[mp.BASE_KV]
        if kv < 0:
            raise MpcError(f"BASE_KV {_g(kv)} di mpc.bus baris {i} negatif")
        if kv == 0:
            kv = base_kv
            no_kv += 1
        kv_of[n] = kv
        bus_row[n] = row
        name = case.bus_name[i - 1] if case.bus_name and case.bus_name[i - 1] else f"Bus {n}"
        bid = f"{stem}-{n}"
        net.buses.append(Bus(id=bid, nm=name, kv=_plain(kv), tp=BUS_TP[tp], cod=COD, site=bid))
        if row[mp.GS] != 0:
            warn("mpc.bus", i, f"GS {_g(row[mp.GS])} MW di bus {n} tidak dimodelkan.")
    skipped_at: dict[int, dict] = {n: {"cabang": 0, "pembangkit": 0} for n in isolated}

    def known(n: int, where: str) -> bool:
        """Bus ada dan aktif. Bus tipe 4: elemen dihitung untuk peringatan bus itu lalu dilewati."""
        if n in bus_row:
            return True
        if n in isolated:
            return False
        raise MpcError(f"Bus {n} pada {where} tidak ada di mpc.bus")

    bid = lambda n: f"{stem}-{n}"  # noqa: E731
    shunt: dict[int, float] = {n: row[mp.BS] for n, row in bus_row.items()}

    # ---- cabang
    for k, br in enumerate(case.branch, 1):
        where = f"mpc.branch baris {k}"
        f, t = _bus_no(br[mp.F_BUS], where), _bus_no(br[mp.T_BUS], where)
        ok_f, ok_t = known(f, where), known(t, where)
        label = f"{f}–{t}"
        if br[mp.BR_STATUS] == 0:
            warn("mpc.branch", k, f"Cabang {label} berstatus 0 (tidak aktif) dilewati.")
            continue
        if not (ok_f and ok_t):
            for n in (f, t):
                if n in isolated:
                    skipped_at[n]["cabang"] += 1
            continue
        r, x, b = br[mp.BR_R], br[mp.BR_X], br[mp.BR_B]
        if f == t or x <= 0 or r < 0:
            why = "kedua ujung pada bus yang sama" if f == t else "R negatif atau X tidak positif tidak didukung"
            warn("mpc.branch", k, f"Cabang {label} dilewati: {why} (R = {_g(r)}, X = {_g(x)} pu).")
            continue
        tap, shift = br[mp.TAP], br[mp.SHIFT]
        rate = br[mp.RATE_A] if br[mp.RATE_A] > 0 else None
        kf, kt = kv_of[f], kv_of[t]
        if tap == 0 and shift == 0 and kf == kt:
            zb = kf**2 / sb
            net.lines.append(Line(
                id=f"L{k}", a=bid(f), b=bid(t), kv=_plain(kf), len=1.0, cond=None, r=r * zb, x=x * zb,
                rate=rate, cod=COD, ckt=1, c=b / zb / (2 * math.pi * F_HZ) * 1e9, eq=True,
            ))
            continue
        ratio = tap if tap != 0 else 1.0
        mva = rate if rate is not None else sb
        from_hv = kf >= kt
        net.trafos.append(Trafo(
            id=f"T{k}", nm=f"Trafo {label}", a=bid(f), b=bid(t), mva=mva,
            vk=math.hypot(r, x) * 100 * mva / sb, vkr=r * 100 * mva / sb, cod=COD,
            kv_hv=_plain(max(kf, kt)), kv_lv=_plain(min(kf, kt)),
            tap_side="hv" if from_hv else "lv", tap_neutral=0, tap_pos=1, tap_step=(ratio - 1) * 100,
            # pandapower mengukur geser fasa dari sisi tinggi; bila bus "from" di sisi rendah tandanya dibalik
            shift=shift if from_hv else -shift,
        ))
        if b != 0:
            # rangkaian pi MATPOWER: b/2 di sisi "to", b/2/TAP^2 di sisi "from" (sisi rasio ideal)
            shunt[f] += b * sb / 2 / ratio**2
            shunt[t] += b * sb / 2
            warn("mpc.branch", k, f"B cabang trafo {label} ({_g(b)} pu) dimodelkan sebagai shunt di kedua bus.")

    # ---- pembangkit
    active_at: set[int] = set()
    costs = case.gencost or []
    if costs and len(costs) == 2 * len(case.gen):
        warn("mpc.gencost", 0, "Biaya daya reaktif (paruh kedua mpc.gencost) tidak dimodelkan.")
    elif costs and len(costs) != len(case.gen):
        warn("mpc.gencost", 0, f"mpc.gencost berisi {len(costs)} baris, sedangkan mpc.gen {len(case.gen)} baris; "
                               "baris dipasangkan menurut urutan.")
    for k, g in enumerate(case.gen, 1):
        where = f"mpc.gen baris {k}"
        n = _bus_no(g[mp.GEN_BUS], where)
        if g[mp.GEN_STATUS] <= 0:
            known(n, where)
            warn("mpc.gen", k, f"Pembangkit {k} di bus {n} berstatus 0 (tidak aktif) dilewati.")
            continue
        if not known(n, where):
            skipped_at[n]["pembangkit"] += 1
            continue
        pg, pmax = g[mp.PG], g[mp.PMAX]
        mw = pmax
        if pmax <= 0:
            mw = max(pg, 1.0)
            warn("mpc.gen", k, f"PMAX {_g(pmax)} MW pembangkit {k} di bus {n} tidak positif; kapasitas diisi {_g(mw)} MW.")
        if bus_row[n][mp.BUS_TYPE] == 1 and g[mp.QG] != 0:
            warn("mpc.gen", k, f"QG {_g(g[mp.QG])} Mvar pembangkit {k} di bus PQ {n} tidak dimodelkan (pembangkit bus PQ "
                               "menginjeksi daya aktif saja).")
        active_at.add(n)
        gen = Gen(
            id=f"G{k}", nm=f"Pembangkit {k} (bus {n})", tp="other", mw=mw, cod=COD, ret=None, bus=bid(n),
            p=pg, vset=g[mp.VG], qmin=g[mp.QMIN], qmax=g[mp.QMAX],
        )
        pmin = g[mp.PMIN]
        if math.isfinite(pmin) and pmin > 0:
            if pmin > mw:
                warn("mpc.gen", k, f"PMIN {_g(pmin)} MW pembangkit {k} di bus {n} melebihi kapasitas; diisi {_g(mw)} MW.")
            gen.pmin = _plain(min(pmin, mw))
        ramp30 = g[mp.RAMP_30] if len(g) > mp.RAMP_30 else 0.0  # MW per 30 menit
        if math.isfinite(ramp30) and ramp30 > 0:
            gen.ramp = _plain(ramp30 / 30.0 / mw * 100.0)
        if k <= len(costs):
            cost, note = _gen_cost(costs[k - 1], pmin, mw)
            if cost is None:
                warn("mpc.gencost", k, f"Biaya pembangkit {k} di bus {n} tidak diimpor: {note}.")
            else:
                gen.c0, gen.c1, gen.c2 = cost
                if note:
                    warn("mpc.gencost", k, f"Pembangkit {k} di bus {n}: {note} didekati dengan garis lurus lewat titik "
                                           "ujung.")
        net.gens.append(gen)
    for bus, vals in vset_conflicts(net.gens):
        n = bus[len(stem) + 1:]
        biggest = max((g for g in net.gens if g.bus == bus), key=lambda g: g.mw)
        warn("mpc.gen", 0, f"Bus {n} punya pembangkit dengan setpoint tegangan berbeda ({', '.join(_g(v) for v in vals)} pu); "
                           f"aliran daya memakai setpoint unit terbesar ({_g(biggest.vset)} pu).")
    for n, b in zip(bus_row, net.buses):  # urutan sama: keduanya diisi per baris mpc.bus aktif
        if b.tp == "PV" and n not in active_at:
            b.tp = "PQ"
            warn("mpc.bus", 0, f"Bus {n} bertipe PV tanpa pembangkit aktif dijadikan PQ.")

    # ---- beban dan shunt
    for n, row in bus_row.items():
        pd, qd = row[mp.PD], row[mp.QD]
        if pd != 0 or qd != 0:
            s = math.hypot(pd, qd)
            net.loads.append(Load(id=f"D{n}", nm=f"Beban {n}", bus=bid(n), mw=pd, pf=pd / s if s else 1.0, q=qd))
    for n, mvar in shunt.items():
        if mvar != 0:
            net.caps.append(Cap(id=f"K{n}", nm=f"Shunt {n}", bus=bid(n), mvar=mvar, cod=COD))

    # ---- bus tipe 4
    for n, i in isolated.items():
        row = case.bus[i - 1]
        parts = [f"{v} {what}" for what, v in skipped_at[n].items() if v]
        if row[mp.PD] != 0 or row[mp.QD] != 0:
            parts.append("1 beban")
        if row[mp.BS] != 0:
            parts.append("1 shunt")
        tail = f" beserta {', '.join(parts)} yang terhubung" if parts else ""
        warn("mpc.bus", i, f"Bus {n} bertipe 4 (terisolasi) dilewati{tail}.")

    if no_kv:
        warn("mpc.bus", 0, f"Tegangan dasar {_g(base_kv)} kV dipakai untuk {no_kv} bus tanpa BASE_KV.")
    warn("", 0, f"Frekuensi {_g(F_HZ)} Hz dipakai karena berkas MATPOWER tidak memuat frekuensi; hasil aliran daya "
                "tidak bergantung pada nilai ini.")
    return net, issues


def _read(path: str) -> MpcCase:
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    return parse_mpc(text, name=os.path.splitext(os.path.basename(path))[0])


def needs_base_kv(path: str) -> bool:
    """True bila berkas terbaca dan ada bus dengan BASE_KV 0 (perlu tegangan dasar dari pengguna)."""
    try:
        case = _read(path)
    except (MpcError, OSError, UnicodeDecodeError):
        return False
    return any(row[mp.BASE_KV] == 0 for row in case.bus)


def import_matpower(path: str, base_kv: float = 138.0) -> ImportResult:
    """Impor berkas MATPOWER. Tidak pernah melempar galat untuk berkas yang salah: masalah dicatat pada hasil."""
    res = ImportResult(title=os.path.splitext(os.path.basename(path))[0])
    try:
        net, issues = mpc_to_network(_read(path), base_kv)
    except MpcError as exc:
        res.issues.append(ImportIssue("error", "", 0, "", f"{exc}."))
        return res
    except (OSError, UnicodeDecodeError) as exc:
        res.issues.append(ImportIssue("error", "", 0, "", f"berkas tidak dapat dibaca ({exc.__class__.__name__})."))
        return res
    res.net = net
    res.issues.extend(issues)
    res.found = list(KIND_ORDER)
    if net.lines:
        res.issues.append(ImportIssue("info", "", 0, "", EQ_LINES_NOTE))
    res.placed = auto_layout(net)
    if res.placed:
        res.issues.append(ImportIssue("warning", "", 0, "", f"{res.placed} bus belum punya posisi diagram; tata letak "
                                                            "awal dibuat otomatis."))
    return res

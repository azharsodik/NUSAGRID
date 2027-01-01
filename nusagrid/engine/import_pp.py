"""Impor jaringan pandapower (`.json`) sebagai model NUSAGRID.

Pemetaan (indeks pandapower i menjadi id `B{i}`, `L{i}`, `T{i}`, `T3W{i}`, `S{i}`):
  * bus -> Bus PQ (tegangan nominal vn_kv, titik GeoJSON `geo` -> lon, lat);
  * ext_grid -> bus Slack dengan pembangkit jenis impor; gen -> pembangkit jenis "other" di bus PV (Slack bila
    `slack=True`); `slack_weight` -> `slack_w` (hanya bila ada pembangkit gen berbobot); sgen -> beban negatif (P dan Q
    sama, dengan peringatan); poly_cost dan pwl_cost daya aktif milik ext_grid/gen -> biaya `c0`, `c1`, `c2` (pwl_cost
    didekati dengan garis lurus lewat titik ujung, dengan peringatan); min_p_mw positif ext_grid/gen -> `pmin`; load -> beban dengan Q tetap, persen impedansi dan arus konstan P -> `zp`, `ip`;
    shunt -> shunt (Cap) bertingkat: Mvar per tingkat = -q_mvar pada tegangan bus, max_step/step -> `steps`/`step`
    (tidak ditulis bila 1 dari 1);
  * controller: DiscreteTapControl -> OLTC trafo (`oltc`, `ctrl_bus` sisi hv/lv, pita); DiscreteShuntController ->
    shunt terkendali (`ctrl`, pita vm_set_pu +- tol); pengendali lain diperingatkan dan tidak diimpor;
  * line -> saluran (parameter per km, `parallel` -> jumlah sirkuit, rating per sirkuit = sqrt(3) x kV x max_i_ka x df);
  * trafo -> trafo dengan ujung a = sisi tinggi; `parallel` digabung menjadi satu trafo setara (MVA dan Pfe dikali
    jumlah paralel). Tap rasio disalin apa adanya; tap bersudut dan pengubah fasa ideal diubah menjadi rasio dan geser
    fasa tetap yang setara pada posisi tap saat ini;
  * trafo3w -> trafo tiga belitan: vk/vkr_hv -> HV-MV, vk/vkr_mv -> MV-LV, vk/vkr_lv -> HV-LV; shift_mv/lv_degree ->
    shift_mv/lv; tap rasio di sisi HV (bukan di titik bintang) disalin. Tap di sisi lain, di titik bintang, atau
    bersudut menjadi tap netral; Pfe dan i0 diabaikan (keduanya dengan peringatan);
  * switch -> saklar: et "b" bus-bus, et "l"/"t" bus-cabang (saluran/trafo), status `closed` disalin; et "t3" tidak
    didukung. Bus tidak digabung saat impor: reduksi topologi aliran daya yang menggabungkannya.
Elemen tak aktif dan jenis elemen yang tidak didukung dilewati. Setiap hal yang dilewati, diganti, atau diasumsikan
dicatat sebagai peringatan impor.

pandapower diimpor di dalam fungsi: modul ini dapat diimpor tanpa pandapower terpasang.
"""
from __future__ import annotations

import json
import math
import os
from typing import Optional

import numpy as np

from ..core.constants import KIND_ORDER, VARIANTS
from ..core.excel_io import ImportIssue, ImportResult
from ..core.import_mpc import COD, EQ_LINES_NOTE, _g, _plain, line_through, vset_conflicts
from ..core.layout import auto_layout
from ..core.model import Bus, Cap, Gen, Line, Load, Network, Switch, Trafo, Trafo3
from ..core.topology import reduce
from ..core.validate import components
from ..fmt import same_kv
from . import pp_net
from .convert import BAND_STEPS, _trafo_sides

NO_PANDAPOWER = "Impor jaringan pandapower memerlukan pandapower. Pasang dengan: pip install pandapower"
# Tabel elemen pandapower yang tidak dipetakan (selain yang ditemukan lewat pandapower.toolbox.pp_elements).
UNSUPPORTED = (
    "impedance", "ward", "xward", "dcline", "storage", "motor", "asymmetric_load", "asymmetric_sgen",
    "svc", "tcsc", "ssc", "vsc", "b2b_vsc", "bus_dc", "line_dc", "load_dc", "source_dc", "measurement",
)
SUPPORTED = ("bus", "ext_grid", "gen", "sgen", "load", "shunt", "line", "trafo", "trafo3w", "switch",
             "poly_cost", "pwl_cost")


class PpImportError(ValueError):
    """Jaringan pandapower tidak dapat dipetakan (data wajib tidak sah)."""


def _present(v) -> bool:
    if v is None:
        return False
    if isinstance(v, str):
        return v.strip() != ""
    import pandas as pd

    try:
        return not bool(pd.isna(v))
    except (TypeError, ValueError):  # nilai bukan skalar
        return True


def _val(v) -> Optional[float]:
    """Bilangan berhingga, atau None untuk nilai kosong, NaN, atau bukan angka."""
    if not _present(v) or isinstance(v, str):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _num(row: dict, col: str, where: str, default: Optional[float] = None, *, nan_ok: bool = True) -> Optional[float]:
    """Nilai kolom dengan bawaan. `default` bila kolom tidak ada, atau bila sel kosong (None/NaN) dan `nan_ok`
    (kolom yang di pandapower boleh tidak diisi, mis. max_p_mw). Kolom yang dipakai pandapower dalam perhitungan
    (mis. scaling, parallel) memakai `nan_ok=False`: sel kosong di sana membuat runpp gagal, jadi ditolak. Nilai yang
    ada harus bilangan berhingga (nol tetap nol), selain itu `PpImportError`."""
    if col not in row:
        return default
    raw = row.get(col)
    if not _present(raw) and nan_ok:
        return default
    v = _val(raw)
    if v is None:
        raise PpImportError(f"Nilai {raw!r} di {where}, kolom {col}, bukan bilangan berhingga")
    return v


def _parallel(row: dict, where: str) -> int:
    """Jumlah unit paralel (kosong = 1); harus bilangan bulat paling kecil 1."""
    par = _num(row, "parallel", where, 1.0, nan_ok=False)
    if par < 1 or par != int(par):
        raise PpImportError(f"Jumlah paralel {_g(par)} di {where} tidak sah (harus bilangan bulat paling kecil 1)")
    return int(par)


def _derating(row: dict, where: str) -> float:
    """Faktor derating df (kosong = 1); harus positif, sama dengan syarat pandapower."""
    df = _num(row, "df", where, 1.0, nan_ok=False)
    if df <= 0:
        raise PpImportError(f"Faktor derating df {_g(df)} di {where} tidak positif")
    return df


def _flag(v, default: bool) -> bool:
    return bool(v) if _present(v) else default


def _name(v, fallback: str) -> str:
    return str(v).strip() if _present(v) and str(v).strip() else fallback


def _geo(v) -> Optional[tuple]:
    """(lon, lat) dari titik GeoJSON pandapower, atau None bila kosong atau di luar rentang koordinat."""
    if not _present(v):
        return None
    try:
        g = json.loads(v) if isinstance(v, str) else v
        if g.get("type") != "Point":
            return None
        lon, lat = (float(c) for c in g["coordinates"][:2])
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    if -180 <= lon <= 180 and -90 <= lat <= 90:
        return lon, lat
    return None


def _rows(ppnet, table: str) -> dict:
    df = ppnet[table] if table in ppnet else None
    return {} if df is None or not len(df) else df.to_dict("index")


def _tap(t: dict, i: int, warn) -> tuple:
    """(kolom tap NUSAGRID, geser fasa tambahan derajat) yang setara dengan tap pandapower 3 pada posisi saat ini.

    Sama dengan `build_branch._calc_tap_from_dataframe`: hanya jenis Ratio, Symmetrical, dan Ideal yang berpengaruh;
    s = langkah % x (posisi - netral) / 100 (kosong = 0). Ratio/Symmetrical dengan sudut langkah θ mengubah tegangan
    rating sisi tap menjadi |1 + s e^(jθ)| kali dan menambah geser fasa arctan(±s sin θ / (1 + s cos θ)), tanda + di
    sisi tinggi. Ideal hanya menambah geser fasa: ±(posisi - netral) x θ, atau ±2 arcsin(s / 2) bila θ kosong.
    Tabel karakteristik tap (`tap_dependency_table`) berlaku untuk semua jenis pengubah dan tidak didukung."""
    where = f"net.trafo indeks {i}"
    if _present(t.get("tap2_changer_type")) and _num(t, "tap2_pos", where) is not None:
        warn("trafo", f"Tap kedua trafo {i} tidak didukung NUSAGRID dan diabaikan (hasil dapat berbeda).")
    if _flag(t.get("tap_dependency_table"), False):
        warn("trafo", f"Tap trafo {i} memakai tabel karakteristik (rasio, sudut, dan impedansi per posisi) yang tidak "
                      "didukung NUSAGRID; trafo dihitung pada rasio rating tanpa tap (hasil dapat berbeda).")
        return {}, 0.0
    kind = str(t.get("tap_changer_type")) if _present(t.get("tap_changer_type")) else ""
    side = str(t.get("tap_side")) if _present(t.get("tap_side")) else ""
    pos, neutral = _num(t, "tap_pos", where), _num(t, "tap_neutral", where)
    step, deg = _num(t, "tap_step_percent", where, 0.0), _num(t, "tap_step_degree", where, 0.0)
    diff = pos - neutral if pos is not None and neutral is not None else None
    moved = diff not in (None, 0.0) and (step or deg)
    if kind not in ("Ratio", "Symmetrical", "Ideal") or side not in ("hv", "lv"):
        if moved:
            why = f"jenis pengubah tap '{kind}'" if kind else "tanpa jenis pengubah tap"
            warn("trafo", f"Tap trafo {i} ({why}) tidak berpengaruh pada aliran daya pandapower dan tidak diimpor.")
        return {}, 0.0
    sign = 1.0 if side == "hv" else -1.0
    if kind == "Ideal":
        if not moved:
            return {}, 0.0
        ang = sign * diff * deg if deg else sign * 2 * math.degrees(math.asin(diff * step / 200.0))
        warn("trafo", f"Pengubah fasa ideal trafo {i} pada posisi {_g(pos)} diubah menjadi geser fasa tetap "
                      f"{_g(ang)}° tanpa perubahan rasio.")
        return {}, ang
    s = step * diff / 100.0 if diff is not None else 0.0
    if not deg or s == 0.0:
        cols = dict(tap_side=side, tap_pos=_plain(pos) if diff is not None else None,
                    tap_neutral=_plain(neutral) if neutral is not None else None, tap_step=_plain(step),
                    tap_min=_opt(_num(t, "tap_min", where)), tap_max=_opt(_num(t, "tap_max", where)))
        return cols, 0.0
    th = math.radians(deg)
    den = 1.0 + s * math.cos(th)
    if den == 0.0:
        raise PpImportError(f"Tap trafo {i} pada posisi {_g(pos)} tidak sah: 1 + s cos θ bernilai nol")
    mag = math.hypot(den, s * math.sin(th))
    ang = math.degrees(math.atan(sign * s * math.sin(th) / den))
    warn("trafo", f"Tap trafo {i} dengan langkah sudut {_g(deg)}° pada posisi {_g(pos)} diubah menjadi rasio tetap "
                  f"{_g(mag)} di sisi {side} dan geser fasa tambahan {_g(ang)}° (setara pada posisi ini).")
    return dict(tap_side=side, tap_pos=1, tap_neutral=0, tap_step=(mag - 1.0) * 100.0), ang


def _opt(f: Optional[float]):
    return None if f is None else _plain(f)


def _tap3(t: dict, i: int, warn) -> dict:
    """Kolom tap trafo tiga belitan NUSAGRID dari tap `trafo3w` pandapower. NUSAGRID hanya memodelkan tap rasio di
    terminal HV (`tap_side="hv"`, `tap_at_star_point=False`). Tap di sisi lain, di titik bintang, bersudut, atau
    dengan tabel karakteristik menjadi tap netral (kolom tap kosong) dengan peringatan. Seperti trafo dua belitan,
    hanya jenis Ratio, Symmetrical, dan Ideal yang berpengaruh pada aliran daya pandapower."""
    where = f"net.trafo3w indeks {i}"
    label = f"Tap trafo3w {i}"
    kind = str(t.get("tap_changer_type")) if _present(t.get("tap_changer_type")) else ""
    side = str(t.get("tap_side")) if _present(t.get("tap_side")) else ""
    pos, neutral = _num(t, "tap_pos", where), _num(t, "tap_neutral", where)
    step, deg = _num(t, "tap_step_percent", where, 0.0), _num(t, "tap_step_degree", where, 0.0)
    if pos is None or not (step or deg):
        return {}  # tanpa tap
    moved = neutral is not None and pos != neutral
    if kind not in ("Ratio", "Symmetrical", "Ideal"):
        if moved:
            why = f"jenis pengubah tap '{kind}'" if kind else "tanpa jenis pengubah tap"
            warn("trafo3w", f"{label} ({why}) tidak berpengaruh pada aliran daya pandapower dan tidak diimpor.")
        return {}
    why = None
    if _flag(t.get("tap_dependency_table"), False):
        why = "memakai tabel karakteristik"
    elif _flag(t.get("tap_at_star_point"), False):
        why = "berada di titik bintang"
    elif side != "hv":
        why = f"berada di sisi {side or 'yang tidak diisi'}"
    elif kind == "Ideal" or deg:
        why = "bersudut (pengubah fasa)"
    if why:
        warn("trafo3w", f"{label} {why}; NUSAGRID hanya memodelkan tap rasio di sisi HV, jadi trafo diimpor dengan "
                        "tap netral (hasil dapat berbeda).")
        return {}
    return dict(tap_pos=_plain(pos), tap_neutral=_opt(neutral), tap_step=_plain(step),
                tap_min=_opt(_num(t, "tap_min", where)), tap_max=_opt(_num(t, "tap_max", where)))


def _zip(r: dict, k, where: str, warn) -> tuple:
    """(zp, ip) beban dari persen impedansi dan arus konstan pandapower; 0 = kosong (daya konstan, tanpa kolom).
    Model NUSAGRID memakai persen yang sama untuk P dan Q: bila persen Q berbeda dari persen P, dipakai persen P.
    Kolom lama `const_z_percent`/`const_i_percent` (berlaku untuk P dan Q) juga dibaca."""
    def pct(new: str, old: str, default: float) -> float:
        col = new if new in r else old
        return _num(r, col, where, default, nan_ok=False)

    zp, ip = pct("const_z_p_percent", "const_z_percent", 0.0), pct("const_i_p_percent", "const_i_percent", 0.0)
    zq, iq = pct("const_z_q_percent", "const_z_percent", zp), pct("const_i_q_percent", "const_i_percent", ip)
    if (zq, iq) != (zp, ip):
        warn("load", f"Beban {k}: bagian ZIP daya reaktif (Z {_g(zq)} %, I {_g(iq)} %) berbeda dengan daya aktif "
                     f"(Z {_g(zp)} %, I {_g(ip)} %); NUSAGRID memakai satu pembagian untuk P dan Q, jadi dipakai persen P "
                     "(hasil dapat berbeda).")
    return (_plain(zp) if zp else None), (_plain(ip) if ip else None)


def _int_ok(v: Optional[float], lo: float) -> bool:
    return v is not None and float(v).is_integer() and v >= lo


def _controllers(ppnet, trafo_of: dict, cap_of: dict, bus_id, warn) -> None:
    """Pemetaan `net.controller`: DiscreteTapControl -> OLTC trafo (`oltc`, `ctrl_bus` sisi hv/lv, pita
    vm_lower_pu..vm_upper_pu); DiscreteShuntController -> shunt terkendali (`ctrl`, pita vm_set_pu +- tol).
    Pengendali lain, yang tidak aktif, atau yang elemennya tidak diimpor diperingatkan dan tidak diimpor.

    trafo_of: indeks trafo pandapower -> Trafo; cap_of: indeks shunt -> (Cap, id bus shunt, bertingkat?);
    bus_id(i): id bus NUSAGRID untuk bus pandapower i (None bila tidak aktif)."""
    rows = _rows(ppnet, "controller")
    for i, row in rows.items():
        obj = row.get("object")
        kind = type(obj).__name__
        label = f"Pengendali {i} ({kind})"
        if not _flag(row.get("in_service"), True):
            warn("controller", f"{label} tidak aktif dan tidak diimpor.")
            continue
        if kind == "DiscreteTapControl":
            if getattr(obj, "element", "trafo") != "trafo":
                warn("controller", f"{label} mengatur trafo tiga belitan; NUSAGRID belum mendukung OLTC trafo tiga "
                                   "belitan, jadi pengendali tidak diimpor.")
                continue
            idx = np.atleast_1d(obj.element_index)
            lows = np.broadcast_to(np.asarray(obj.vm_lower_pu, dtype=float), idx.shape)
            highs = np.broadcast_to(np.asarray(obj.vm_upper_pu, dtype=float), idx.shape)
            sides = np.broadcast_to(np.asarray(obj.side), idx.shape)
            for ti, lo, hi, side in zip(idx, lows, highs, sides):
                ti, lo, hi, side = int(ti), float(lo), float(hi), str(side)
                t = trafo_of.get(ti)
                why = None
                if t is None:
                    why = f"trafo {ti} tidak diimpor"
                elif t.oltc:
                    why = f"trafo {ti} sudah diatur pengendali lain"
                elif side not in ("hv", "lv"):
                    why = f"sisi kendali '{side}' bukan hv atau lv"
                elif not (math.isfinite(lo) and math.isfinite(hi)):
                    why = "pita tegangan tidak terisi"
                elif t.tap_min is None or t.tap_max is None or not t.tap_step:
                    why = f"tap trafo {ti} tidak diimpor sebagai tap rasio dengan batas dan langkah"
                if why:
                    warn("controller", f"{label}: {why}; OLTC tidak diimpor.")
                    continue
                t.oltc, t.ctrl_bus = True, t.a if side == "hv" else t.b
                t.ctrl_vmin, t.ctrl_vmax = _plain(round(lo, 10)), _plain(round(hi, 10))
                need = BAND_STEPS * abs(float(t.tap_step)) / 100.0
                if hi - lo < need - 1e-12:
                    warn("controller", f"{label}: pita tegangan trafo {ti} {_g(lo)} sampai {_g(hi)} pu lebih sempit dari "
                                       f"dua langkah tap ({_g(need)} pu); OLTC diimpor, tetapi aliran daya tidak "
                                       "menjalankannya (PF21) sampai pitanya dilebarkan.")
        elif kind == "DiscreteShuntController":
            si = getattr(obj, "shunt_index", None)
            si = int(si) if np.ndim(si) == 0 and _val(si) is not None else si
            found = cap_of.get(si) if isinstance(si, int) else None
            vset, tol = _val(getattr(obj, "vm_set_pu", None)), _val(getattr(obj, "tol", None))
            ctrl_bus = getattr(obj, "controlled_bus", None)
            why = None
            if found is None:
                why = f"shunt {si} tidak diimpor"
            elif not found[2]:
                why = f"tingkat aktif shunt {si} tidak di antara 0 dan jumlah tingkat"
            elif found[0].ctrl:
                why = f"shunt {si} sudah diatur pengendali lain"
            elif ctrl_bus is not None and bus_id(ctrl_bus) != found[1]:
                why = f"bus kendali {ctrl_bus} bukan bus shunt (NUSAGRID mengatur tegangan bus shunt sendiri)"
            elif _val(getattr(obj, "increment", 1)) != 1:
                why = f"kenaikan {getattr(obj, 'increment', None)} tingkat per langkah tidak didukung (hanya 1)"
            elif vset is None or tol is None or tol <= 0:
                why = "setpoint atau toleransi tegangan tidak sah"
            if why:
                warn("controller", f"{label}: {why}; kendali shunt tidak diimpor.")
                continue
            c = found[0]
            c.ctrl = True
            c.ctrl_vmin, c.ctrl_vmax = _plain(round(vset - tol, 10)), _plain(round(vset + tol, 10))
        else:
            warn("controller", f"{label} tidak didukung NUSAGRID dan tidak diimpor.")


def _set_pmin(g, row: dict, table: str, label: str, warn) -> None:
    """`min_p_mw` pandapower -> `pmin`, hanya bila berhingga dan positif; dipotong ke kapasitas."""
    v = _val(row.get("min_p_mw"))
    if v is None or v <= 0:
        return
    if v > g.mw:
        warn(table, f"{label}: min_p_mw {_g(v)} MW melebihi kapasitas; diisi {_g(g.mw)} MW.")
    g.pmin = _plain(min(v, g.mw))


def _costs(ppnet, gens: list, warn) -> None:
    """Isi `c0`, `c1`, `c2` pembangkit dari `poly_cost` dan `pwl_cost` (daya aktif, elemen ext_grid dan gen)."""
    by_id = {g.id: g for g in gens}

    def target(table: str, k, r: dict):
        et = str(r.get("et"))
        if et not in ("ext_grid", "gen"):
            warn(table, f"Biaya {k} untuk elemen '{et}' tidak diimpor: hanya biaya ext_grid dan gen yang dipakai.")
            return None
        v = _val(r.get("element"))
        # elemen yang tidak diimpor sudah diperingatkan
        return None if v is None else by_id.get(f"{'X' if et == 'ext_grid' else 'G'}{int(v)}")

    for k, r in _rows(ppnet, "poly_cost").items():
        g = target("poly_cost", k, r)
        if g is None:
            continue
        where = f"net.poly_cost indeks {k}"
        g.c0, g.c1, g.c2 = (_num(r, c, where, 0.0) for c in ("cp0_eur", "cp1_eur_per_mw", "cp2_eur_per_mw2"))
        if any(_val(r.get(c)) for c in ("cq0_eur", "cq1_eur_per_mvar", "cq2_eur_per_mvar2")):
            warn("poly_cost", f"Biaya daya reaktif pada biaya {k} tidak dimodelkan.")

    for k, r in _rows(ppnet, "pwl_cost").items():
        if str(r.get("power_type")) == "q":
            warn("pwl_cost", f"Biaya daya reaktif (biaya {k}) tidak dimodelkan.")
            continue
        g = target("pwl_cost", k, r)
        if g is None:
            continue
        try:  # segmen [P awal, P akhir, kemiringan]
            seg = [[float(v) for v in s] for s in r.get("points")]
            x0, x1 = seg[0][0], seg[-1][1]
            y0 = x0 * seg[0][2]  # konvensi pandapower: biaya di titik awal = P awal x kemiringan pertama
            y1 = y0 + sum((hi - lo) * slope for lo, hi, slope in seg)
            ok = x1 > x0 and math.isfinite(y0) and math.isfinite(y1)
        except (TypeError, ValueError, IndexError):
            ok = False
        if not ok:
            warn("pwl_cost", f"Titik biaya {k} tidak sah; biaya tidak diimpor.")
            continue
        g.c0, g.c1, g.c2 = line_through(x0, y0, x1, y1)
        warn("pwl_cost", f"Biaya piecewise linear {k} didekati dengan garis lurus lewat titik ujung.")


def pp_to_network(ppnet) -> tuple[Network, list[ImportIssue]]:
    """Model NUSAGRID dari jaringan pandapower, beserta peringatan impor. Data wajib tidak sah: `PpImportError`."""
    issues: list[ImportIssue] = []

    def warn(table: str, msg: str) -> None:
        issues.append(ImportIssue("warning", f"net.{table}" if table else "", 0, "", msg))

    def need(row: dict, col: str, where: str) -> float:
        v = _val(row.get(col))
        if v is None:
            raise PpImportError(f"Nilai {row.get(col)!r} di {where}, kolom {col}, bukan bilangan berhingga")
        return v

    f_hz = _val(getattr(ppnet, "f_hz", None))
    net = Network(f_hz=f_hz if f_hz and f_hz > 0 else 50.0, growth={y: 1.0 for y, _ in VARIANTS})
    if net.f_hz != f_hz:
        warn("", "Frekuensi jaringan tidak sah; dipakai 50 Hz.")

    # ---- bus
    bus_rows = _rows(ppnet, "bus")
    kv_of: dict[int, float] = {}
    active: set[int] = set()
    for i, r in bus_rows.items():
        kv = need(r, "vn_kv", f"net.bus indeks {i}")
        if kv <= 0:
            raise PpImportError(f"Tegangan nominal {_g(kv)} kV bus {i} tidak positif")
        kv_of[i] = kv
        if _flag(r.get("in_service"), True):
            active.add(i)
        else:
            warn("bus", f"Bus {i} tidak aktif dilewati beserta elemen yang terhubung.")
    parent = {i: i for i in active}

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def known(i, where: str) -> int:
        try:
            n = int(i)
        except (TypeError, ValueError):
            n = None
        if n is None or n not in kv_of:
            raise PpImportError(f"Bus {i} pada {where} tidak ada di net.bus")
        return n

    # Switch bus-bus diimpor sebagai saklar (bus tidak digabung). Kelompok bus yang disatukan switch bus-bus tertutup
    # setegangan hanya dipakai di sini untuk menyelaraskan setpoint tegangan jaringan luar dan pembangkit, karena
    # aliran daya menghitung kelompok itu sebagai satu simpul.
    sw_rows = _rows(ppnet, "switch")
    for k, s in sw_rows.items():
        if str(s.get("et")) != "b" or not _flag(s.get("closed"), True):
            continue
        b, e = known(s.get("bus"), f"net.switch indeks {k}"), known(s.get("element"), f"net.switch indeks {k}")
        if b in active and e in active and same_kv(kv_of[b], kv_of[e]):
            ra, rb = root(b), root(e)
            parent[max(ra, rb)] = min(ra, rb)
    group = {f"B{i}": root(i) for i in active}  # id bus -> kelompok switch bus-bus tertutup

    no_geo = 0
    for i, r in bus_rows.items():
        if i not in active:
            continue
        bid = f"B{i}"
        b = Bus(id=bid, nm=_name(r.get("name"), f"Bus {i}"), kv=_plain(kv_of[i]), tp="PQ", cod=COD, site=bid)
        geo = _geo(r.get("geo"))
        if geo:
            b.lon, b.lat = geo
        elif _present(r.get("geo")):
            no_geo += 1
        net.buses.append(b)
    if no_geo:
        warn("bus", f"Koordinat {no_geo} bus bukan titik bujur-lintang yang sah dan tidak diimpor.")
    bm = net.bus_map()

    def at(i, table: str, k, label: str) -> Optional[str]:
        """Id bus NUSAGRID untuk bus pandapower i; None (dengan peringatan) bila bus itu tidak aktif."""
        n = known(i, f"net.{table} indeks {k}")
        if n not in active:
            warn(table, f"{label} dilewati karena bus {n} tidak aktif.")
            return None
        return f"B{n}"

    def skip_off(table: str, k, r: dict, label: str) -> bool:
        if _flag(r.get("in_service"), True):
            return False
        warn(table, f"{label} tidak aktif dilewati.")
        return True

    # ---- beban (total beban dipakai untuk kapasitas jaringan luar tanpa max_p_mw)
    for k, r in _rows(ppnet, "load").items():
        label = f"Beban {k}"
        if skip_off("load", k, r, label):
            continue
        bus = at(r.get("bus"), "load", k, label)
        if bus is None:
            continue
        where = f"net.load indeks {k}"
        sc = _num(r, "scaling", where, 1.0, nan_ok=False)
        p, q = need(r, "p_mw", where) * sc, need(r, "q_mvar", where) * sc
        zp, ip = _zip(r, k, where, warn)
        s = math.hypot(p, q)
        net.loads.append(Load(id=f"D{k}", nm=_name(r.get("name"), label), bus=bus, mw=p, pf=abs(p) / s if s else 1.0,
                              q=q, zp=zp, ip=ip))
    total_load = sum(d.mw for d in net.loads)

    sgen_n = 0
    for k, r in _rows(ppnet, "sgen").items():
        label = f"Sgen {k}"
        if skip_off("sgen", k, r, label):
            continue
        bus = at(r.get("bus"), "sgen", k, label)
        if bus is None:
            continue
        where = f"net.sgen indeks {k}"
        sc = _num(r, "scaling", where, 1.0, nan_ok=False)
        p, q = need(r, "p_mw", where) * sc, need(r, "q_mvar", where) * sc
        s = math.hypot(p, q)
        net.loads.append(Load(id=f"SG{k}", nm=_name(r.get("name"), label), bus=bus, mw=-p,
                              pf=abs(p) / s if s else 1.0, q=-q))
        sgen_n += 1
    if sgen_n:
        warn("sgen", f"{sgen_n} sgen diimpor sebagai beban negatif dengan P dan Q yang sama: model NUSAGRID belum punya "
                     "pembangkit tanpa pengatur tegangan, dan beban negatif menghasilkan injeksi P/Q yang sama.")

    # ---- jaringan luar dan pembangkit
    ext_vm: dict = {}  # kelompok bus -> (setpoint, id bus jaringan luar pertama)
    weights: list = []  # [(Gen, bobot slack pandapower, dari tabel gen?)]
    for k, r in _rows(ppnet, "ext_grid").items():
        label = f"Jaringan luar {k}"
        if skip_off("ext_grid", k, r, label):
            continue
        bus = at(r.get("bus"), "ext_grid", k, label)
        if bus is None:
            continue
        where = f"net.ext_grid indeks {k}"
        vm = need(r, "vm_pu", where)
        va = _num(r, "va_degree", where, 0.0, nan_ok=False)
        if va != 0.0:
            warn("ext_grid", f"Sudut tegangan {_g(va)}° jaringan luar {k} diganti 0°: NUSAGRID memakai sudut acuan 0° "
                             "di bus slack, sehingga semua sudut bergeser sama besar.")
        mw = _num(r, "max_p_mw", where)
        if mw is None or mw <= 0:
            mw = 1.5 * total_load if total_load > 0 else 1.0
            warn("ext_grid", f"Jaringan luar {k} tanpa max_p_mw; kapasitas diisi {_g(mw)} MW "
                             "(1,5 x total beban jaringan).")
        bm[bus].tp = "Slack"
        prev = ext_vm.get(group[bus])
        if prev is not None and vm != prev[0]:
            via = "" if prev[1] == bus else " (tersambung lewat switch bus–bus tertutup)"
            warn("ext_grid", f"Setpoint {_g(vm)} pu jaringan luar {k} diganti {_g(prev[0])} pu: bus {prev[1]}{via} "
                             "sudah memiliki jaringan luar lain dengan setpoint itu.")
            vm = prev[0]
        ext_vm.setdefault(group[bus], (vm, bus))
        net.gens.append(Gen(id=f"X{k}", nm=_name(r.get("name"), label), tp="import", mw=mw, cod=COD, ret=None,
                            bus=bus, vset=vm))
        _set_pmin(net.gens[-1], r, "ext_grid", label, warn)
        weights.append((net.gens[-1], _num(r, "slack_weight", where, 0.0), False))

    no_q = 0
    for k, r in _rows(ppnet, "gen").items():
        label = f"Pembangkit {k}"
        if skip_off("gen", k, r, label):
            continue
        bus = at(r.get("bus"), "gen", k, label)
        if bus is None:
            continue
        where = f"net.gen indeks {k}"
        p = need(r, "p_mw", where) * _num(r, "scaling", where, 1.0, nan_ok=False)
        vm = need(r, "vm_pu", where)
        prev = ext_vm.get(group[bus])
        if prev is not None and vm != prev[0]:
            warn("gen", f"Setpoint {_g(vm)} pu pembangkit {k} di bus jaringan luar diganti {_g(prev[0])} pu "
                        "(setpoint jaringan luar).")
            vm = prev[0]
        if _flag(r.get("slack"), False):
            bm[bus].tp = "Slack"
        elif bm[bus].tp != "Slack":
            bm[bus].tp = "PV"
        if p < 0:
            net.loads.append(Load(id=f"GN{k}", nm=f"P negatif {label.lower()}", bus=bus, mw=-p, pf=1.0, q=0.0))
            warn("gen", f"P {_g(p)} MW pembangkit {k} negatif: pembangkit diimpor dengan P = 0 dan beban {_g(-p)} MW "
                        "di bus yang sama.")
            p = 0.0
        mw = _num(r, "max_p_mw", where)
        if mw is None or mw <= 0:
            mw = p if p > 0 else 1.0
            warn("gen", f"Pembangkit {k} tanpa max_p_mw positif; kapasitas diisi {_g(mw)} MW.")
        qmin, qmax = _num(r, "min_q_mvar", where), _num(r, "max_q_mvar", where)
        if qmin is None or qmax is None:
            no_q += 1
        sn = _num(r, "sn_mva", where)
        net.gens.append(Gen(id=f"G{k}", nm=_name(r.get("name"), label), tp="other", mw=mw, cod=COD, ret=None,
                            bus=bus, sn=sn if sn and sn > 0 else None, p=p, vset=vm, qmin=qmin, qmax=qmax))
        _set_pmin(net.gens[-1], r, "gen", label, warn)
        weights.append((net.gens[-1], _num(r, "slack_weight", where, 0.0), True))
    if no_q:
        warn("gen", f"{no_q} pembangkit tanpa batas Q lengkap; bila batas Q diberlakukan, NUSAGRID memakai batas "
                    "tipikal (pandapower: tanpa batas).")

    _costs(ppnet, net.gens, warn)

    # Bobot slack terdistribusi hanya bermakna bila ada pembangkit (tabel gen) berbobot. Tanpa itu bobot bawaan jaringan
    # luar (1) tidak ditulis, supaya model impor lama tidak berubah.
    if any(w and from_gen for _, w, from_gen in weights):
        for g, w, _ in weights:
            g.slack_w = _plain(w) if w else None

    for bus, vals in vset_conflicts(net.gens):
        biggest = max((g for g in net.gens if g.bus == bus), key=lambda g: g.mw)
        warn("gen", f"Bus {bus} punya pembangkit dengan setpoint tegangan berbeda ({', '.join(_g(v) for v in vals)} pu); "
                    f"aliran daya memakai setpoint unit terbesar ({_g(biggest.vset)} pu).")

    # ---- shunt
    cap_of: dict = {}  # indeks shunt -> (Cap, id bus, bertingkat?) untuk pemetaan pengendali
    for k, r in _rows(ppnet, "shunt").items():
        label = f"Shunt {k}"
        if skip_off("shunt", k, r, label):
            continue
        bus = at(r.get("bus"), "shunt", k, label)
        if bus is None:
            continue
        where = f"net.shunt indeks {k}"
        step = _num(r, "step", where, 1.0, nan_ok=False)
        vn = _num(r, "vn_kv", where, float(bm[bus].kv))
        if vn <= 0:
            raise PpImportError(f"Tegangan nominal {_g(vn)} kV shunt {k} tidak positif")
        ratio = (float(bm[bus].kv) / vn) ** 2  # Q pada tegangan nominal bus, sama dengan pandapower
        q = need(r, "q_mvar", where)
        p = _num(r, "p_mw", where, 0.0, nan_ok=False)
        if p != 0.0:
            warn("shunt", f"P {_g(p)} MW shunt {k} tidak dimodelkan (shunt hanya daya reaktif).")
        if _flag(r.get("step_dependency_table"), False):
            warn("shunt", f"Tabel karakteristik langkah shunt {k} tidak didukung; dipakai Q x langkah.")
        # q_mvar pandapower adalah Q per tingkat (negatif = kapasitor); Mvar NUSAGRID per tingkat (positif = kapasitor).
        # Jumlah dan tingkat aktif ditulis hanya bila bukan 1 dari 1, supaya model impor lama tidak berubah. Tingkat
        # yang bukan bilangan bulat di antara 0 dan max_step disimpan sebagai satu tingkat sebesar Q x langkah.
        max_step = _num(r, "max_step", where, 1.0)  # runpp tidak memakai max_step: sel kosong = 1
        stepped = _int_ok(max_step, 1) and _int_ok(step, 0) and step <= max_step
        cap = Cap(id=f"K{k}", nm=_name(r.get("name"), label), bus=bus, mvar=-q * ratio * (1.0 if stepped else step),
                  cod=COD)
        if stepped and (max_step, step) != (1, 1):
            cap.steps, cap.step = int(max_step), int(step)
        net.caps.append(cap)
        cap_of[int(k)] = (cap, bus, stepped)

    # ---- saluran
    g_n = load_n = 0
    line_of: dict = {}  # indeks saluran -> Line untuk pemetaan switch
    for k, r in _rows(ppnet, "line").items():
        label = f"Saluran {k}"
        if skip_off("line", k, r, label):
            continue
        a, b = at(r.get("from_bus"), "line", k, label), at(r.get("to_bus"), "line", k, label)
        if a is None or b is None:
            continue
        where = f"net.line indeks {k}"
        ln, rr, xx = need(r, "length_km", where), need(r, "r_ohm_per_km", where), need(r, "x_ohm_per_km", where)
        c = need(r, "c_nf_per_km", where)
        par = _parallel(r, where)
        why = None
        if a == b:
            why = "kedua ujung pada bus yang sama"
        elif not same_kv(bm[a].kv, bm[b].kv):
            why = f"tegangan kedua bus berbeda ({_g(bm[a].kv)} dan {_g(bm[b].kv)} kV)"
        elif ln <= 0 or xx <= 0 or rr < 0:
            why = f"panjang dan X harus positif, R tidak negatif (panjang {_g(ln)} km, R {_g(rr)}, X {_g(xx)} ohm/km)"
        if why:
            warn("line", f"{label} dilewati: {why}.")
            continue
        if _num(r, "g_us_per_km", where, 0.0, nan_ok=False) != 0.0:
            g_n += 1
        ml = _num(r, "max_loading_percent", where)
        if ml is not None and ml != 100.0:
            load_n += 1
        imax, df = _num(r, "max_i_ka", where), _derating(r, where)
        rate = math.sqrt(3) * float(bm[a].kv) * imax * df if imax is not None and imax > 0 else None
        # ekuivalen hanya pola turunan MATPOWER/PSS (panjang 1 km berisi total ohm, tanpa tipe standar); saluran
        # dengan tipe standar atau panjang nyata membawa R/X per km asli dan tetap dinilai kewajarannya
        std = r.get("std_type")
        eq = True if ln == 1.0 and not (_present(std) and str(std).strip()) else None
        net.lines.append(Line(id=f"L{k}", a=a, b=b, kv=bm[a].kv, len=ln, cond=None, r=rr, x=xx, rate=rate, cod=COD,
                              ckt=int(par), c=c, eq=eq))
        line_of[int(k)] = net.lines[-1]
    if g_n:
        warn("line", f"Konduktansi shunt (g_us_per_km) {g_n} saluran tidak dimodelkan NUSAGRID.")
    if load_n:
        warn("line", f"Batas pembebanan OPF (max_loading_percent) {load_n} saluran tidak diimpor; NUSAGRID memakai "
                     "rating saluran 100 %.")

    # ---- trafo
    mag_n = df_n = 0
    trafo_of: dict = {}  # indeks trafo -> Trafo untuk pemetaan pengendali
    for k, r in _rows(ppnet, "trafo").items():
        label = f"Trafo {k}"
        if skip_off("trafo", k, r, label):
            continue
        hv, lv = at(r.get("hv_bus"), "trafo", k, label), at(r.get("lv_bus"), "trafo", k, label)
        if hv is None or lv is None:
            continue
        where = f"net.trafo indeks {k}"
        sn, vk, vkr = need(r, "sn_mva", where), need(r, "vk_percent", where), need(r, "vkr_percent", where)
        vn_hv, vn_lv = need(r, "vn_hv_kv", where), need(r, "vn_lv_kv", where)
        pfe, i0 = need(r, "pfe_kw", where), need(r, "i0_percent", where)
        shift = _num(r, "shift_degree", where, 0.0, nan_ok=False)
        par = _parallel(r, where)
        why = None
        if hv == lv:
            why = "kedua ujung pada bus yang sama"
        elif sn <= 0 or vk <= 0 or vn_hv <= 0 or vn_lv <= 0:
            why = "MVA, Vk, dan rating belitan harus positif"
        if why:
            warn("trafo", f"{label} dilewati: {why}.")
            continue
        if not 0 <= vkr < vk:
            warn("trafo", f"Vkr {_g(vkr)} % trafo {k} tidak di antara 0 dan Vk {_g(vk)} %; NUSAGRID memakai Vkr tipikal.")
        if i0 < 0:
            warn("trafo", f"i0 negatif ({_g(i0)} %) trafo {k} dipakai sebagai {_g(-i0)} %: pandapower memakai besarnya "
                          "saja (magnetisasi induktif).")
            i0 = -i0
        if pfe < 0:
            warn("trafo", f"Pfe negatif ({_g(pfe)} kW) trafo {k} diganti 0 (hasil dapat berbeda).")
            pfe = 0.0
        if i0 or pfe:
            mag_n += 1
        if par > 1:
            warn("trafo", f"{label} dengan {int(par)} unit paralel diimpor sebagai satu trafo setara "
                          f"{_g(sn * par)} MVA (Pfe dikali {int(par)}).")
        if _derating(r, where) != 1.0:
            df_n += 1
        tap, extra = _tap(r, k, warn)
        t = Trafo(id=f"T{k}", nm=_name(r.get("name"), label), a=hv, b=lv, mva=_plain(sn * par), vk=vk, vkr=vkr,
                  cod=COD, kv_hv=_plain(vn_hv), kv_lv=_plain(vn_lv), pfe=pfe * par, i0=i0, shift=shift + extra, **tap)
        if _trafo_sides(t, bm)[0].id != hv:
            warn("trafo", f"Sisi tinggi {label} tidak dapat dikenali dari tegangan bus dan rating belitan; NUSAGRID "
                          f"memakai bus {_trafo_sides(t, bm)[0].id} sebagai sisi tinggi (hasil dapat berbeda).")
        net.trafos.append(t)
        trafo_of[int(k)] = t
    if mag_n:
        warn("trafo", f"{mag_n} trafo memiliki magnetisasi (i0 atau Pfe). NUSAGRID memakai model trafo pi (sama dengan "
                      "runpp trafo_model=\"pi\"); runpp bawaan memakai model T, sehingga hasilnya sedikit berbeda.")
    if df_n:
        warn("trafo", f"Faktor derating (df) {df_n} trafo tidak dimodelkan; pembebanan dihitung terhadap MVA penuh.")

    # ---- trafo tiga belitan
    sides = ("hv", "mv", "lv")
    for k, r in _rows(ppnet, "trafo3w").items():
        label = f"Trafo tiga belitan {k}"
        if skip_off("trafo3w", k, r, label):
            continue
        ends = [at(r.get(f"{s}_bus"), "trafo3w", k, label) for s in sides]
        if None in ends:
            continue
        where = f"net.trafo3w indeks {k}"
        sn = [need(r, f"sn_{s}_mva", where) for s in sides]
        vk = [need(r, f"vk_{s}_percent", where) for s in sides]  # pasangan HV-MV, MV-LV, HV-LV
        vkr = [need(r, f"vkr_{s}_percent", where) for s in sides]
        vn = [need(r, f"vn_{s}_kv", where) for s in sides]
        pfe, i0 = _num(r, "pfe_kw", where, 0.0, nan_ok=False), _num(r, "i0_percent", where, 0.0, nan_ok=False)
        shift_mv = _num(r, "shift_mv_degree", where, 0.0, nan_ok=False)
        shift_lv = _num(r, "shift_lv_degree", where, 0.0, nan_ok=False)
        kv = [float(bm[e].kv) for e in ends]
        why = None
        if len(set(ends)) < 3:
            why = "dua belitan pada bus yang sama"
        elif min(sn) <= 0 or min(vk) <= 0:
            why = "MVA dan Vk setiap belitan harus positif"
        elif not kv[0] >= kv[1] >= kv[2]:
            why = f"tegangan bus HV, MV, dan LV ({', '.join(_g(v) for v in kv)} kV) tidak berurutan HV ≥ MV ≥ LV"
        if why:
            warn("trafo3w", f"{label} dilewati: {why}.")
            continue
        off = [s.upper() for s, v, b in zip(sides, vn, kv) if not same_kv(v, b)]
        if off:
            warn("trafo3w", f"Rating belitan {', '.join(off)} trafo3w {k} berbeda dengan tegangan busnya; NUSAGRID "
                            "memakai tegangan bus sebagai rating belitan (hasil dapat berbeda).")
        if pfe or i0:
            warn("trafo3w", f"Magnetisasi trafo3w {k} (Pfe {_g(pfe)} kW, i0 {_g(i0)} %) diabaikan: trafo tiga belitan "
                            "NUSAGRID belum memodelkan rugi besi dan arus magnetisasi (hasil dapat berbeda).")
        if not all(0 <= x < y for x, y in zip(vkr, vk)):
            warn("trafo3w", f"Vkr trafo3w {k} tidak di antara 0 dan Vk setiap pasangan; NUSAGRID memakai Vkr tipikal.")
            vkr = [None, None, None]
        p = _opt
        net.trafo3s.append(Trafo3(
            id=f"T3W{k}", nm=_name(r.get("name"), label), hv=ends[0], mv=ends[1], lv=ends[2],
            mva_hv=p(sn[0]), mva_mv=p(sn[1]), mva_lv=p(sn[2]), vk_hm=p(vk[0]), vk_hl=p(vk[2]), vk_ml=p(vk[1]), cod=COD,
            vkr_hm=p(vkr[0]), vkr_hl=p(vkr[2]), vkr_ml=p(vkr[1]),
            shift_mv=p(shift_mv) if shift_mv else None, shift_lv=p(shift_lv) if shift_lv else None,
            **_tap3(r, k, warn)))

    # ---- saklar (setelah cabang: saklar bus-cabang merujuk cabang yang diimpor)
    for k, s in sw_rows.items():
        where = f"net.switch indeks {k}"
        et, closed = str(s.get("et")), _flag(s.get("closed"), True)
        b = known(s.get("bus"), where)
        label = f"Switch {k}"
        if et == "t3":
            warn("switch", f"{label} pada trafo tiga belitan tidak didukung NUSAGRID dan tidak diimpor (trafo tetap "
                           "terhubung ke bus itu" + ("; switch ini terbuka, jadi hasil dapat berbeda)." if not closed
                                                     else ")."))
            continue
        if et not in ("b", "l", "t"):
            warn("switch", f"{label} dengan jenis elemen '{et}' tidak didukung NUSAGRID dan tidak diimpor.")
            continue
        if b not in active:
            continue  # bus tidak aktif sudah diperingatkan
        sw = dict(id=f"S{k}", nm=_name(s.get("name"), f"Saklar {k}"), a=f"B{b}", closed=closed, cod=COD)
        if et == "b":
            e = known(s.get("element"), where)
            if e not in active or e == b:
                continue
            if not same_kv(kv_of[b], kv_of[e]):
                warn("switch", f"{label} bus–bus menghubungkan bus {b} ({_g(kv_of[b])} kV) dan bus {e} "
                               f"({_g(kv_of[e])} kV) yang berbeda tegangan; tidak diimpor.")
                continue
            z = _num(s, "z_ohm", where, 0.0)
            if closed and z != 0.0:
                warn("switch", f"{label} bus–bus tertutup dengan impedansi {_g(z)} ohm dianggap tanpa impedansi "
                               "(kedua bus menjadi satu simpul).")
            net.switches.append(Switch(b=f"B{e}", et="bb", **sw))
            continue
        try:
            e = int(s.get("element"))
        except (TypeError, ValueError):
            raise PpImportError(f"Elemen {s.get('element')!r} pada {where} bukan indeks cabang") from None
        br = (line_of if et == "l" else trafo_of).get(e)
        what = f"saluran {e}" if et == "l" else f"trafo {e}"
        if br is None:
            continue  # cabang tidak diimpor (sudah diperingatkan)
        if sw["a"] not in (br.a, br.b):
            warn("switch", f"{label} tidak berada di ujung {what}; tidak diimpor.")
            continue
        net.switches.append(Switch(b=br.id, et="bc", **sw))
        if not closed:
            lost = ("pengisian saluran dari ujung yang tetap terhubung" if et == "l"
                    else "magnetisasi dari sisi yang tetap terhubung")
            warn("switch", f"{what.capitalize()} dengan switch terbuka diimpor beserta saklarnya; aliran daya "
                           f"mengeluarkan cabang itu seluruhnya ({lost} tidak dihitung).")

    # ---- pengendali (kontrol otomatis)
    _controllers(ppnet, trafo_of, cap_of, lambda i: f"B{int(i)}" if int(i) in active else None, warn)

    # ---- jenis elemen lain
    kinds = list(UNSUPPORTED)
    try:
        from pandapower.toolbox import pp_elements

        kinds += sorted(set(pp_elements(bus=True, bus_elements=True, branch_elements=True, other_elements=True))
                        - set(SUPPORTED) - set(UNSUPPORTED))
    except (ImportError, TypeError):
        pass
    for kind in kinds:
        n = len(ppnet[kind]) if kind in ppnet and hasattr(ppnet[kind], "__len__") else 0
        if n:
            warn(kind, f"{n} {kind} tidak didukung NUSAGRID dan tidak diimpor")

    # ---- lebih dari satu slack per pulau (bus slack yang disatukan saklar bus-bus tertutup dihitung satu simpul)
    alias = reduce(net, COD).alias
    for ids in components(net, COD):
        sl = list(dict.fromkeys(alias.get(b, b) for b in ids if bm[b].tp == "Slack"))
        if len(sl) > 1:
            warn("ext_grid", f"Pulau dengan bus {', '.join(ids[:5])}{', ...' if len(ids) > 5 else ''} memiliki "
                             f"{len(sl)} bus slack ({', '.join(sl)}); NUSAGRID memakai satu slack per pulau dan "
                             "menghitung slack lain sebagai bus PV (hasil dapat berbeda).")
    return net, issues


def import_pandapower(path: str) -> ImportResult:
    """Impor berkas jaringan pandapower (`pandapower.to_json`). Tidak pernah melempar galat untuk berkas yang salah:
    masalah dicatat pada hasil."""
    res = ImportResult(title=os.path.splitext(os.path.basename(path))[0])
    if not pp_net.available():
        res.issues.append(ImportIssue("error", "", 0, "", NO_PANDAPOWER))
        return res
    try:
        import pandapower as pp

        with pp_net.quiet():
            ppnet = pp.from_json(path)
        if not isinstance(ppnet, pp.pandapowerNet) or "bus" not in ppnet:
            raise ValueError("bukan pandapowerNet")
    except Exception as exc:  # berkas tidak ada, bukan JSON, atau bukan jaringan pandapower
        res.issues.append(ImportIssue("error", "", 0, "", f"berkas bukan jaringan pandapower yang dapat dibaca "
                                                         f"({exc.__class__.__name__})."))
        return res
    try:
        net, issues = pp_to_network(ppnet)
    except PpImportError as exc:
        res.issues.append(ImportIssue("error", "", 0, "", f"{exc}."))
        return res
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError) as exc:  # tabel tidak lengkap/tidak sah
        res.issues.append(ImportIssue("error", "", 0, "", f"data jaringan pandapower tidak lengkap atau tidak sah "
                                                         f"({exc.__class__.__name__}: {exc})."))
        return res
    if not net.buses:
        res.issues.extend(issues)
        res.issues.append(ImportIssue("error", "", 0, "", "Jaringan pandapower tidak memiliki bus aktif."))
        return res
    res.net = net
    res.issues.extend(issues)
    res.found = list(KIND_ORDER)
    if any(l.eq for l in net.lines):
        res.issues.append(ImportIssue("info", "", 0, "", EQ_LINES_NOTE))
    try:
        res.placed = auto_layout(net)
    except Exception as exc:  # tata letak hanya titik awal: model tetap diimpor
        res.issues.append(ImportIssue("warning", "", 0, "", f"Tata letak diagram otomatis gagal dibuat "
                                                            f"({exc.__class__.__name__}); posisi bus perlu diatur manual."))
    if res.placed:
        res.issues.append(ImportIssue("warning", "", 0, "", f"{res.placed} bus belum punya posisi diagram; tata letak "
                                                            "awal dibuat otomatis."))
    return res

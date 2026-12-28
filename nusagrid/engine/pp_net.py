"""Penerjemah model Network menjadi jaringan pandapower per elemen (bukan format ppc).

Dipakai oleh hubung singkat (IEC 60909) dan aliran daya tak seimbang, yang memerlukan data per elemen
(urutan nol, vector group, X"d, sumber inverter) yang tidak ada pada kasus netral `PFCase`.
Data yang kosong diisi nilai tipikal dari `typical.Typicals` dan setiap pemakaiannya dicatat pada
`TypicalLog`, sehingga hasil dapat menandai elemen yang angkanya belum berasal dari data peralatan.

pandapower diimpor di dalam fungsi: modul ini dapat diimpor tanpa pandapower terpasang.
"""
from __future__ import annotations

import contextlib
import copy
import gc
import importlib.util
import logging
import threading
import math
import re
import warnings
from dataclasses import dataclass, field
from itertools import product
from typing import Optional

from ..core.model import Bus, Gen, Line, Trafo, Trafo3, pos, r_ok
from ..fmt import code
from .typical import GRID_TYPES, INVERTER_TYPES, TypicalLog, Typicals


def available() -> bool:
    """True bila pandapower terpasang (tanpa mengimpornya)."""
    return importlib.util.find_spec("pandapower") is not None


@dataclass
class PPNet:
    """Jaringan pandapower beserta peta indeks ke id NUSAGRID."""

    net: object
    bus_of: dict = field(default_factory=dict)  # indeks bus pandapower -> id bus NUSAGRID (hanya bus model)
    idx_of: dict = field(default_factory=dict)  # id bus NUSAGRID -> indeks bus pandapower
    line_of: dict = field(default_factory=dict)  # indeks saluran pandapower -> id saluran
    trafo_of: dict = field(default_factory=dict)  # indeks trafo pandapower -> id trafo (trafo step-up tidak masuk)
    sources: int = 0  # jumlah sumber arus hubung singkat (jaringan luar, mesin, inverter)
    aux_of: dict = field(default_factory=dict)  # id bus -> indeks bus bantu beban (aliran daya, bus ber-ZIP)


_QUIET_LOCK = threading.Lock()
_QUIET = {"depth": 0, "level": None, "warn": None}


@contextlib.contextmanager
def quiet():
    """Redam peringatan dan log pandapower selama perhitungan. Isinya (mis. ip dan Ith dekat generator, numba
    tidak terpasang) sudah dicatat sebagai asumsi hasil, jadi tidak perlu tampil di konsol.

    Aman dipakai dari beberapa utas: keadaan awal disimpan oleh pemakai pertama dan dipulihkan oleh yang terakhir keluar."""
    logger = logging.getLogger("pandapower")
    with _QUIET_LOCK:
        if _QUIET["depth"] == 0:
            _QUIET["level"] = logger.level
            _QUIET["warn"] = warnings.catch_warnings()
            _QUIET["warn"].__enter__()
            warnings.simplefilter("ignore")
            logger.setLevel(logging.ERROR)
        _QUIET["depth"] += 1
    try:
        yield
    finally:
        with _QUIET_LOCK:
            _QUIET["depth"] -= 1
            if _QUIET["depth"] == 0:
                logger.setLevel(_QUIET["level"])
                _QUIET["warn"].__exit__(None, None, None)
                _QUIET["warn"] = None


# Jaringan kosong per (frekuensi, basis daya). pandapower menyusun puluhan tabel kosong pada setiap
# create_empty_network (sekitar 0,35 s); menyalin cetakan jauh lebih cepat (sekitar 0,03 s).
_EMPTY: dict = {}


def empty(base_mva: float = 100.0, f_hz: float = 50.0):
    """Jaringan pandapower kosong baru (salinan cetakan, tidak pernah dipakai bersama)."""
    import pandapower as pp

    key = (float(f_hz), float(base_mva))
    if key not in _EMPTY:
        first = not _EMPTY
        _EMPTY[key] = pp.create_empty_network(f_hz=key[0], sn_mva=key[1])
        if first:
            _freeze_loaded()
    return copy.deepcopy(_EMPTY[key])


def _freeze_loaded() -> None:
    """Bekukan objek yang hidup setelah pandapower (beserta pandas, numpy, scipy) selesai dimuat, sekali per proses.

    Modul-modul itu meninggalkan ~150.000 objek yang hidup sepanjang aplikasi; tanpa dibekukan, tiap koleksi gc
    generasi 2 menelusurinya, dan satu suntingan model 2.000 bus yang kebetulan memicu koleksi itu tersendat
    sekitar 70 ms (terukur). Sampah dikumpulkan dulu supaya tidak ikut dibekukan. Objek yang hidup saat itu dan
    kelak menjadi sampah berputar tidak akan dikumpulkan lagi; karena ini terjadi sekali di awal (pemanasan mesin
    saat aplikasi mulai, atau aliran daya pertama), yang hidup saat itu hampir semuanya memang bertahan sepanjang
    aplikasi. Sama dengan pembekuan peta dasar (ui/basemap_item._freeze_basemap)."""
    gc.collect()
    gc.freeze()


def vector_group(vg: Optional[str], typ: Typicals) -> str:
    """Vector group dalam bentuk yang dikenal pandapower: angka jam dibuang (YNd11 -> YNd)."""
    if not vg or not str(vg).strip():
        return typ.trafo_vector_group
    s = re.sub(r"\d+$", "", str(vg).strip())
    return s or typ.trafo_vector_group


def add_bus(ppn: PPNet, b: Bus) -> int:
    import pandapower as pp

    i = pp.create_bus(ppn.net, vn_kv=float(b.kv), name=b.id)
    ppn.bus_of[i] = b.id
    ppn.idx_of[b.id] = i
    return i


def line_zero(l: Line, typ: Typicals, log: TypicalLog) -> tuple:
    """(R0, X0) saluran dalam ohm per km; nilai kosong diisi faktor tipikal x Z1 dan dicatat."""
    label = f"Saluran {l.id}"
    r0, x0 = l.r0, l.x0
    if not pos(x0):
        x0 = typ.line_z0_factor * l.x
        log.add("line", l.id, label, "X0")
    if r0 is None or r0 < 0:
        r0 = typ.line_z0_factor * l.r
        log.add("line", l.id, label, "R0")
    return float(r0), float(x0)


def trafo_zero(t: Trafo, vkr: float, typ: Typicals, log: TypicalLog) -> tuple:
    """(vector group tanpa angka jam, Vk0 %, Vkr0 %) trafo; nilai kosong diisi tipikal dan dicatat."""
    label = f"Trafo {t.id}"
    vk = float(t.vk)
    if not (t.vg and str(t.vg).strip()):
        log.add("trafo", t.id, label, "vector group")
    vk0 = float(t.vk0) if pos(t.vk0) else vk
    if not pos(t.vk0):
        log.add("trafo", t.id, label, "Vk0")
    if t.vkr0 is not None and 0 <= t.vkr0 < vk0:
        vkr0 = float(t.vkr0)
    else:
        vkr0 = min(vkr, 0.5 * vk0)
        log.add("trafo", t.id, label, "Vkr0")
    return vector_group(t.vg, typ), vk0, vkr0


# Sisi YN satu-satunya per vector group trafo dua belitan: tempat pandapower memasang rn_ohm/xn_ohm. YNyn tidak ada:
# pandapower menjumlahkan satu Zn ke Zk0 sebelum pembagian si0, mesin native menaruh Zn pada belitannya sendiri.
EARTHED_SIDE = {"ynd": "hv", "yny": "hv", "dyn": "lv", "yyn": "lv"}
# Vector group trafo tiga belitan (huruf saja) yang dimodelkan pandapower 3.5.6 pada urutan nol
# (`pd2ppc_zero._add_trafo3w_sc_impedance_zero`); kombinasi Y/D saja terbuka di semua belitan.
TRAFO3_PP_GROUPS = frozenset({"".join(g) for g in product("dy", repeat=3)}) | frozenset(
    {"ynyd", "yndy", "yynd", "ydyn", "ynynd", "yndyn", "yndd", "ynyy", "dynyn"}
)
_VG3 = re.compile(r"(YN|Y|D)\d*(YN|Y|D)\d*(YN|Y|D)\d*", re.IGNORECASE)
TRAFO3_PAIRS = ("hm", "ml", "hl")  # urutan pasangan topology.winding_vk; pandapower vk_hv, vk_mv, vk_lv


def neutral_ohm(e, side: str, log: Optional[TypicalLog] = None, kind: str = "", label: str = "") -> complex:
    """Rn + jXn ohm belitan `side` trafo atau trafo tiga belitan. Kosong = ditanahkan langsung (0). Nilai negatif,
    tak hingga, atau bukan angka (mis. dari berkas JSON) diperlakukan kosong dan, bila `log` diberikan, dicatat
    sebagai nilai tipikal ("Rn HV", ...)."""
    parts = []
    for p in ("rn", "xn"):
        v = getattr(e, f"{p}_{side}", None)
        if v is None:
            v = 0.0
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            if log is not None:
                log.add(kind, e.id, label, f"{p.capitalize()} {side.upper()}")
            v = 0.0
        parts.append(float(v))
    return complex(*parts)


def trafo3_vkr(t3: Trafo3, typ: Typicals, log: TypicalLog) -> dict:
    """Vkr % per pasangan (hm, ml, hl). Bila salah satu kosong, ketiganya tipikal (paling besar 0,5 x Vk) dan
    dicatat. Satu aturan untuk mesin native (`fault_case`) dan trafo3w pandapower."""
    vk = {k: float(getattr(t3, f"vk_{k}")) for k in TRAFO3_PAIRS}
    if all(getattr(t3, f"vkr_{k}") is not None for k in TRAFO3_PAIRS):
        return {k: float(getattr(t3, f"vkr_{k}")) for k in TRAFO3_PAIRS}
    log.add("trafo3", t3.id, f"Trafo 3 belitan {t3.id}", "Vkr")
    return {k: min(typ.trafo_vkr, 0.5 * vk[k]) for k in TRAFO3_PAIRS}


def trafo3_zero(t3: Trafo3, vkr: dict, log: TypicalLog) -> tuple:
    """(Vk0 %, Vkr0 %) per pasangan; kosong: Vk0 = Vk, Vkr0 = min(Vkr, 0,5 x Vk0), dicatat."""
    label = f"Trafo 3 belitan {t3.id}"
    vk0, vkr0 = {}, {}
    for k in TRAFO3_PAIRS:
        v0, r0 = getattr(t3, f"vk0_{k}"), getattr(t3, f"vkr0_{k}")
        vk0[k] = float(v0) if pos(v0) else float(getattr(t3, f"vk_{k}"))
        if not pos(v0):
            log.add("trafo3", t3.id, label, "Vk0")
        if r0 is not None and 0 <= r0 < vk0[k]:
            vkr0[k] = float(r0)
        else:
            vkr0[k] = min(vkr[k], 0.5 * vk0[k])
            log.add("trafo3", t3.id, label, "Vkr0")
    return vk0, vkr0


def trafo3_letters(t3: Trafo3, typ: Typicals, log: Optional[TypicalLog] = None) -> list:
    """Huruf belitan (hv, mv, lv): "yn" | "y" | "d". Kosong atau tidak dikenali: nilai tipikal (dicatat bila `log`)."""
    m = _VG3.fullmatch(str(t3.vg or "").strip())
    if m is None:
        if log is not None:
            log.add("trafo3", t3.id, f"Trafo 3 belitan {t3.id}", "vector group")
        m = _VG3.fullmatch(typ.trafo3_vector_group)
    return [g.lower() for g in m.groups()]


def sc_unsupported(trafos: list, trafo3s: list, typ: Typicals) -> list:
    """Alasan pandapower tidak dapat menyatakan elemen sama dengan mesin native pada hubung singkat (kosong bila
    dapat): trafo YNyn dengan impedansi netral, trafo tiga belitan dengan impedansi netral, atau vector group trafo
    tiga belitan di luar `TRAFO3_PP_GROUPS`."""
    out = []
    for t in trafos:
        if vector_group(t.vg, typ).lower() == "ynyn" and any(neutral_ohm(t, s) for s in ("hv", "lv")):
            out.append(f"impedansi netral trafo YNyn {code(t.id)}")
    for t3 in trafo3s:
        if any(neutral_ohm(t3, s) for s in ("hv", "mv", "lv")):
            out.append(f"impedansi netral trafo 3 belitan {code(t3.id)}")
        letters = trafo3_letters(t3, typ)
        if "".join(letters) not in TRAFO3_PP_GROUPS:
            out.append(f"vector group {_vg3_text(letters)} trafo 3 belitan {code(t3.id)}")
    return out


def _vg3_text(letters: list) -> str:
    """Huruf belitan menjadi vector group tanpa angka jam, belitan HV huruf besar (mis. YNynd)."""
    return letters[0].upper() + "".join(letters[1:])


def add_line(ppn: PPNet, l: Line, typ: Typicals, log: TypicalLog, *, zero_seq: bool) -> int:
    """Saluran dengan parameter per km; sirkuit paralel lewat `parallel`. Rating per sirkuit menjadi max_i_ka."""
    import pandapower as pp

    kv = float(l.kv)
    max_i = float(l.rate) / (math.sqrt(3) * kv) if pos(l.rate) else 99.0
    kw = {}
    if zero_seq:
        r0, x0 = line_zero(l, typ, log)
        kw = dict(r0_ohm_per_km=r0, x0_ohm_per_km=x0, c0_nf_per_km=float(l.c0 or 0.0))
    i = pp.create_line_from_parameters(
        ppn.net,
        ppn.idx_of[l.a],
        ppn.idx_of[l.b],
        length_km=float(l.len),
        r_ohm_per_km=float(l.r),
        x_ohm_per_km=float(l.x),
        c_nf_per_km=float(l.c or 0.0),
        max_i_ka=max_i,
        parallel=int(l.ckt or 1),
        endtemp_degree=typ.line_endtemp_c,
        name=l.id,
        **kw,
    )
    ppn.line_of[i] = l.id
    return i


def add_trafo(
    ppn: PPNet,
    t: Trafo,
    kv_of: dict,
    typ: Typicals,
    log: TypicalLog,
    *,
    vkr_typical: bool,
    zero_seq: bool,
    hv: Optional[str] = None,
    vn_kv: Optional[tuple] = None,
    tap: Optional[dict] = None,
    pfe_kw: float = 0.0,
    i0_percent: float = 0.0,
    shift_degree: float = 0.0,
    neutral: bool = False,
) -> int:
    """Trafo dua belitan; sisi tegangan tinggi adalah bus dengan kV terbesar.

    vkr_typical: isi Vkr kosong dengan nilai tipikal (hubung singkat, aliran daya tak seimbang: sama dengan aliran
    daya seimbang) atau dengan nol.

    Data lengkap aliran daya seimbang (bawaan: perilaku hubung singkat dan tak seimbang tidak berubah):
      hv            id bus sisi tinggi (bawaan: bus dengan kV terbesar);
      vn_kv         (rating sisi tinggi, rating sisi rendah) kV (bawaan: kV bus);
      tap           argumen tap pandapower (tap_side, tap_neutral, tap_pos, tap_step_percent, tap_changer_type);
      pfe_kw, i0_percent, shift_degree  magnetisasi dan geser fasa.

    neutral (hubung singkat, bersama zero_seq): impedansi pentanahan netral belitan YN (`EARTHED_SIDE`) menjadi
    rn_ohm/xn_ohm pandapower. YNyn dengan data netral tidak dapat dinyatakan sama (`sc_unsupported`); pemanggil
    tidak menyusunnya. Aliran daya tak seimbang tidak memakainya (mesin native tak seimbang tanpa netral).
    """
    import pandapower as pp

    label = f"Trafo {t.id}"
    if hv is None:
        hv, lv = (t.a, t.b) if kv_of[t.a] >= kv_of[t.b] else (t.b, t.a)
    else:
        lv = t.b if hv == t.a else t.a
    vn_hv, vn_lv = vn_kv if vn_kv is not None else (kv_of[hv], kv_of[lv])
    vk = float(t.vk)
    if r_ok(t.vkr) and t.vkr < vk:  # sama dengan convert.trafo_vkr: Vkr = 0 adalah data
        vkr = float(t.vkr)
    elif vkr_typical:
        vkr = min(typ.trafo_vkr, 0.5 * vk)
        log.add("trafo", t.id, label, "Vkr")
    else:
        vkr = 0.0
    kw = {}
    if zero_seq:
        vg, vk0, vkr0 = trafo_zero(t, vkr, typ, log)
        kw = dict(
            vector_group=vg,
            vk0_percent=vk0,
            vkr0_percent=vkr0,
            mag0_percent=typ.trafo_mag0_percent,
            mag0_rx=0.0,
            si0_hv_partial=typ.trafo_si0_hv_partial,
        )
        if neutral:
            zn = {side: neutral_ohm(t, side, log, "trafo", label) for side in ("hv", "lv")}
            side = EARTHED_SIDE.get(vg.lower())
            if side and zn[side]:
                kw.update(rn_ohm=zn[side].real, xn_ohm=zn[side].imag)
    i = pp.create_transformer_from_parameters(
        ppn.net,
        hv_bus=ppn.idx_of[hv],
        lv_bus=ppn.idx_of[lv],
        sn_mva=float(t.mva),
        vn_hv_kv=float(vn_hv),
        vn_lv_kv=float(vn_lv),
        vkr_percent=vkr,
        vk_percent=vk,
        pfe_kw=float(pfe_kw),
        i0_percent=float(i0_percent),
        shift_degree=float(shift_degree),
        name=t.id,
        **kw,
        **(tap or {}),
    )
    ppn.trafo_of[i] = t.id
    return i


def add_trafo3_sc(ppn: PPNet, t3: Trafo3, kv_of: dict, typ: Typicals, log: TypicalLog) -> int:
    """Trafo tiga belitan sebagai trafo3w pandapower untuk hubung singkat; ujung hv/mv/lv `t3` adalah id bus pada
    `ppn` (bus wakil setelah penggabungan saklar). Rating belitan = kV bus, tanpa tap dan magnetisasi, geser fasa 0
    (sama dengan trafo dua belitan pada hubung singkat). Vkr, Vk0/Vkr0 per pasangan, dan vector group memakai aturan
    nilai tipikal yang sama dengan mesin native (`trafo3_vkr`, `trafo3_zero`, `trafo3_letters`). Impedansi netral
    tidak didukung trafo3w (`sc_unsupported`); nilai tidak sah tetap dicatat seperti mesin native."""
    import pandapower as pp

    label = f"Trafo 3 belitan {t3.id}"
    vkr = trafo3_vkr(t3, typ, log)
    vk0, vkr0 = trafo3_zero(t3, vkr, log)
    letters = trafo3_letters(t3, typ, log)
    for side, letter in zip(("hv", "mv", "lv"), letters):  # seperti mesin native: hanya belitan YN yang dibaca
        if letter == "yn":
            neutral_ohm(t3, side, log, "trafo3", label)
    vg = _vg3_text(letters)
    pairs = dict(zip(("hv", "mv", "lv"), TRAFO3_PAIRS))  # pandapower: vk_hv = HV-MV, vk_mv = MV-LV, vk_lv = HV-LV
    kw = {}
    for side, k in pairs.items():
        kw |= {
            f"vk_{side}_percent": float(getattr(t3, f"vk_{k}")),
            f"vkr_{side}_percent": vkr[k],
            f"vk0_{side}_percent": vk0[k],
            f"vkr0_{side}_percent": vkr0[k],
        }
    i = pp.create_transformer3w_from_parameters(
        ppn.net,
        ppn.idx_of[t3.hv],
        ppn.idx_of[t3.mv],
        ppn.idx_of[t3.lv],
        kv_of[t3.hv],
        kv_of[t3.mv],
        kv_of[t3.lv],
        float(t3.mva_hv),
        float(t3.mva_mv),
        float(t3.mva_lv),
        pfe_kw=0.0,
        i0_percent=0.0,
        vector_group=vg,
        name=t3.id,
        **kw,
    )
    return i


def machine_sn(g: Gen, typ: Typicals, log: TypicalLog) -> float:
    if pos(g.sn):
        return float(g.sn)
    log.add("gen", g.id, g.nm, "daya pengenal")
    return float(g.mw) if g.tp in INVERTER_TYPES else float(g.mw) / typ.cos_phi


def machine_xdss(g: Gen, typ: Typicals, log: TypicalLog) -> float:
    if pos(g.xdss):
        return float(g.xdss)
    log.add("gen", g.id, g.nm, 'X"d')
    return float(typ.xdss.get(g.tp, typ.xdss_other))


def grid_sk(g: Gen, kv: float, typ: Typicals, log: TypicalLog) -> float:
    if pos(g.sk):
        return float(g.sk)
    log.add("gen", g.id, g.nm, 'Sk" jaringan luar')
    return typ.grid_sk(kv)


def inverter_k(g: Gen, typ: Typicals, log: TypicalLog) -> float:
    """Arus hubung singkat inverter, kali arus pengenal: `Gen.k_sc`, bila kosong nilai tipikal (dicatat)."""
    if pos(g.k_sc):
        return float(g.k_sc)
    log.add("gen", g.id, g.nm, "k arus hubung singkat")
    return float(typ.inverter_k)


def source_sk(g: Gen, kv: float, typ: Typicals, log: TypicalLog) -> float:
    """Daya hubung singkat awal sebuah sumber dilihat dari busnya (MVA), untuk sumber ekuivalen bus slack."""
    if g.tp in GRID_TYPES:
        return grid_sk(g, kv, typ, log)
    sn = machine_sn(g, typ, log)
    if g.tp in INVERTER_TYPES:
        return inverter_k(g, typ, log) * sn
    log.add("gen", g.id, g.nm, "trafo step-up")
    return sn / (machine_xdss(g, typ, log) + typ.gsu_vk / 100.0)


def add_sc_source(ppn: PPNet, g: Gen, bus: Bus, typ: Typicals, log: TypicalLog) -> None:
    """Sumber arus hubung singkat sebuah pembangkit (IEC 60909).

    * impor: jaringan luar dengan Sk" maksimum dan minimum;
    * inverter: sumber arus k x arus pengenal, tanpa urutan nol;
    * mesin sinkron: power station unit, yaitu mesin pada bus terminal tersembunyi ditambah trafo step-up
      tipikal YNd yang ditanahkan di sisi jaringan (memberi jalur urutan nol untuk gangguan satu fasa).
    """
    import pandapower as pp

    net, kv = ppn.net, float(bus.kv)
    at = ppn.idx_of[bus.id]
    if g.tp in GRID_TYPES:
        sk = grid_sk(g, kv, typ, log)
        pp.create_ext_grid(
            net, at, vm_pu=1.0, name=g.id,
            s_sc_max_mva=sk, s_sc_min_mva=sk * typ.grid_sk_min_ratio,
            rx_max=typ.grid_rx, rx_min=typ.grid_rx,
            x0x_max=typ.grid_x0x, x0x_min=typ.grid_x0x,
            r0x0_max=typ.grid_r0x0, r0x0_min=typ.grid_r0x0,
        )
        ppn.sources += 1
        return
    sn = machine_sn(g, typ, log)
    if g.tp in INVERTER_TYPES:
        k = inverter_k(g, typ, log)
        pp.create_sgen(net, at, p_mw=float(g.mw), sn_mva=sn, k=k, generator_type="current_source", name=g.id)
        ppn.sources += 1
        return
    xdss = machine_xdss(g, typ, log)
    log.add("gen", g.id, g.nm, "trafo step-up")
    ukv = typ.terminal_kv(sn)
    term = pp.create_bus(net, vn_kv=ukv, name=f"{g.id}:terminal")
    tr = pp.create_transformer_from_parameters(
        net, hv_bus=at, lv_bus=term, sn_mva=sn, vn_hv_kv=kv, vn_lv_kv=ukv,
        vkr_percent=typ.gsu_vkr, vk_percent=typ.gsu_vk, pfe_kw=0.0, i0_percent=0.0,
        vector_group=typ.gsu_vector_group, vk0_percent=typ.gsu_vk, vkr0_percent=typ.gsu_vkr,
        mag0_percent=typ.trafo_mag0_percent, mag0_rx=0.0, si0_hv_partial=typ.trafo_si0_hv_partial,
        power_station_unit=True, name=f"{g.id}:step-up",
    )
    zb = ukv**2 / sn
    pp.create_gen(
        net, term, p_mw=float(g.mw), vm_pu=1.0, sn_mva=sn, vn_kv=ukv, xdss_pu=xdss,
        rdss_ohm=typ.rg_ratio * xdss * zb, cos_phi=typ.cos_phi, power_station_trafo=tr, name=g.id,
    )
    ppn.sources += 1


def label_of(kind: str, ident: str) -> str:
    return {"line": "Saluran", "trafo": "Trafo", "gen": "Pembangkit", "bus": "Bus", "load": "Beban"}.get(kind, kind) + " " + code(ident)

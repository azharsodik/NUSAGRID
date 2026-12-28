"""Pengubah (converter): model Network pada satu tahun varian menjadi kasus hitung per pulau jaringan.

Di sinilah semua asumsi pemodelan diterapkan dan dicatat, supaya solver tetap generik:
  * basis daya 100 MVA, basis tegangan per bus = tegangan nominal bus (zb = kV bus^2 / basis);
  * saluran: R dan X per km dikali panjang, dibagi jumlah sirkuit; pengisian saluran
    b = 2 pi f x C (nF/km) x 1e-9 x panjang x sirkuit x zb (C kosong = 0);
  * trafo: model pi yang sama dengan pandapower (trafo_model="pi"), lihat `_trafo_branch`;
  * beban daya konstan: P = P dasar x faktor pertumbuhan x level, Q dari faktor daya;
  * pembangkit: kapasitas tersedia = kapasitas x faktor ketersediaan jenis, dibagi pro rata sampai
    beban pulau terpenuhi; P terjadwal (kolom P atau dispatch pengguna) tetap; bus slack menyerap
    rugi-rugi dan selisih; setpoint tegangan dan batas Q dari data pembangkit atau nilai tipikal;
  * satu bus slack per pulau: bus bertipe Slack dengan kapasitas tersedia terbesar;
  * shunt: Mvar per tingkat x tingkat aktif (kosong: satu tingkat, semua aktif); negatif = reaktor;
  * topologi (`core.topology.reduce`): bus yang digabung saklar bus-bus tertutup menjadi satu bus hitung, cabang
    dengan saklar bus-cabang terbuka dikeluarkan, trafo tiga belitan menjadi tiga belitan ke bus bintang. Data
    diperiksa pada model asli; pulau dan kasus disusun pada model hitung (`Plan.topo.net`).

Data OLTC dan shunt terkendali yang lengkap disusun menjadi `IslandPlan.controls`; yang tidak lengkap atau tidak
berlaku dilewati dengan PF21. Bila opsi slack terdistribusi aktif, bobot slack pembangkit pengatur (bus slack dan PV)
juga dicatat di sana; bobot negatif atau pada pembangkit di bus PQ dilewati dengan PF21. Semua itu hanya untuk kontrol
yang akan dijalankan (opsinya aktif dan mesinnya menjalankan kontrol, `run_controls`); kontrol lain tidak diperiksa
(mesin native melaporkan slack terdistribusi dengan PF16).
Teks PF17 (kontrol mentok) dan PF21 (pengendali tidak mencapai keadaan tetap) dibentuk di sini (`tap_limit_text`,
`shunt_limit_text`, `skipped_controls`, `control_log`), sehingga mesin pandapower dan native memberi teks yang sama.
Persentase ZIP beban yang tidak berlaku (negatif, atau jumlah lebih dari 100) dihitung sebagai daya konstan pada kedua
mesin dengan PF23, tanpa bergantung pada opsi kontrol.
Mode Q PLTS/PLTB di bus PQ (faktor daya atau Q(V), `gen_q`) mengisi `GenSlot.q` dan dikurangkan dari `qd` bus;
di bus Slack/PV mode Q diabaikan dengan PF25.
Tahap ini menghasilkan temuan PF01 sampai PF06, PF09, PF19, PF20, PF21, PF23, dan PF25; temuan lain muncul pada pascaproses
(daftar lengkap pada RULES dan docs/Catatan-Desain.md, bagian 4). Bentuknya sama dengan temuan
validasi (core.validate.Issue), supaya daftar masalah di antarmuka dapat memuat keduanya.
"""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..core.constants import PF_G_DEFAULT, QV_DEFAULTS
from ..core.model import (
    Cap, Network, Trafo, cap_mvar, cap_steps, gen_data_error, in_service, load_q, load_zip, num, pos, r_ok,
    zip_invalid,
)
from ..core.topology import Reduced, Winding, reduce
from ..core.validate import Fix, Issue, components, topology_issues, trafo3_connects
from ..fmt import code, fm, kv_text, same_kv
from .gen_q import Q_TYPES, QV_DAMP, QV_MAX_ITER, QV_TOL_MVAR, pf_q, qv_curve
from .schema import PQ, PV, REF, CaseError, PFCase, PowerFlowOptions
from .typical import GRID_TYPES, TypicalLog, Typicals

# Daftar kode temuan mesin hitung: kode -> (tingkat bawaan, arti singkat).
RULES = {
    "PF01": ("alarm", "Data elemen belum lengkap atau tidak valid"),
    "PF02": ("alarm", "Tegangan saluran tidak sama dengan tegangan bus"),
    "PF03": ("info", "Bus Slack tambahan dihitung sebagai PV atau PQ"),
    "PF04": ("caution", "Bus PV tanpa pembangkit dihitung sebagai PQ"),
    "PF05": ("caution", "Pulau tanpa bus slack tidak dihitung"),
    "PF06": ("alarm", "Pulau berbeban tanpa pembangkit tidak dihitung"),
    "PF07": ("alarm", "Perhitungan tidak konvergen"),
    "PF08": ("alarm", "Defisit pembangkitan pada bus slack"),
    "PF09": ("caution", "Elemen tidak ikut dihitung karena bus belum beroperasi"),
    "PF10": ("caution", "Tegangan bus di bawah batas"),
    "PF11": ("caution", "Tegangan bus di atas batas"),
    "PF12": ("caution", "Pembebanan saluran atau trafo"),
    "PF13": ("caution", "Bus slack menyerap daya"),
    "PF14": ("info", "Pembangkit pada batas daya reaktif"),
    "PF15": ("caution", "Cek silang antarmesin tidak cocok"),
    "PF16": ("caution", "Kontrol otomatis tidak dijalankan"),
    "PF17": ("caution", "Kontrol mentok di batas, pita tegangan tidak tercapai"),
    "PF18": ("info", "Nilai tipikal dipakai"),
    "PF19": ("caution", "Setpoint tegangan pembangkit berbeda pada satu bus"),
    "PF20": ("caution", "Daya aktif terjadwal pembangkit melebihi kapasitas"),
    "PF21": ("caution", "Data kontrol tidak lengkap atau tidak berlaku"),
    "PF22": ("caution", "Daya aktif pembangkit melebihi kapasitas setelah slack terdistribusi"),
    "PF23": ("caution", "Persentase beban ZIP tidak berlaku"),
    "PF24": ("caution", "Batas Q pembangkit tidak tuntas diberlakukan"),
    "PF25": ("info", "Mode Q diabaikan: pembangkit mengatur tegangan bus"),
    "PF26": ("caution", "Q(V) tidak mencapai keadaan tetap"),
}


@dataclass
class GenSlot:
    """Pembangkit beroperasi pada satu pulau, dengan hasil pembagian beban."""

    id: str
    name: str
    tp: str
    bus: str
    cap: float  # kapasitas terpasang, MW
    avail: float  # kapasitas tersedia saat beban puncak, MW
    p: float = 0.0  # keluaran terjadwal, MW (tidak dipakai bila di bus slack)
    at_slack: bool = False
    fixed: bool = False  # keluaran ditetapkan pengguna (dispatch atau kolom P)
    vset: float = 1.0  # setpoint tegangan pembangkit (pu); kosong = setpoint opsi
    qmin: float = -math.inf  # batas Q pembangkit (Mvar), dari data atau nilai tipikal
    qmax: float = math.inf
    regulating: bool = False  # berada di bus REF atau PV (mengatur tegangan)
    # mode Q PLTS/PLTB di bus PQ (`gen_q`): Q injeksi (Mvar), mode "pf"/"qv", faktor daya, dan kurva (v1, v2, qmax Mvar)
    q: float = 0.0
    qmode: Optional[str] = None
    pf_g: float = 1.0
    qv: Optional[tuple] = None


@dataclass
class TapCtrl:
    """OLTC yang dikendalikan: cabang ke-k pada `IslandPlan.branches`, sisi bus kendali ("hv"/"lv"), dan pita (pu)."""

    k: int
    trafo: Trafo
    side: str
    vmin: float
    vmax: float


@dataclass
class ShuntCtrl:
    """Shunt bertingkat yang dikendalikan: jumlah tingkat, dan pita tegangan bus shunt sebagai setpoint dan toleransi
    (pu): vset = (vmin + vmax)/2, tol = (vmax - vmin)/2."""

    cap: Cap
    steps: int
    vset: float
    tol: float


@dataclass
class IslandControls:
    """Data kontrol otomatis satu pulau yang datanya lengkap. Dijalankan mesin yang mendukungnya."""

    taps: list = field(default_factory=list)  # [TapCtrl]
    shunts: list = field(default_factory=list)  # [ShuntCtrl]
    # slack terdistribusi (bila opsinya aktif): id pembangkit pengatur (bus slack atau PV) -> bobot > 0
    slack_w: dict = field(default_factory=dict)


@dataclass
class IslandPlan:
    index: int
    bus_ids: list
    status: str  # ready | no_slack | no_generation | empty
    slack: Optional[str] = None
    case: Optional[PFCase] = None
    branches: list = field(default_factory=list)  # [(jenis, elemen)] sejajar dengan case.f dan case.t
    ratings: list = field(default_factory=list)  # rating MVA per cabang
    gens: list = field(default_factory=list)  # [GenSlot]
    loads: list = field(default_factory=list)  # [(Load, P, Q)]
    load_mw: float = 0.0
    load_mvar: float = 0.0
    utilisation: float = 0.0  # faktor pembagian pro rata
    kinds: dict = field(default_factory=dict)  # id bus -> REF/PV/PQ yang dipakai
    typicals: TypicalLog = field(default_factory=TypicalLog)  # nilai tipikal yang dipakai pada pulau ini
    trafo_meta: list = field(default_factory=list)  # per cabang: (hv_is_f, tap_pos) untuk trafo, None untuk saluran
    controls: IslandControls = field(default_factory=IslandControls)
    caps: list = field(default_factory=list)  # [Cap] shunt beroperasi pada pulau, urutan model


@dataclass
class Plan:
    year: int
    options: PowerFlowOptions
    growth: float
    islands: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    blocked: bool = False
    assumptions: list = field(default_factory=list)
    f_hz: float = 50.0
    typicals: Optional[Typicals] = None  # nilai tipikal yang dipakai konverter (mesin per elemen memakai yang sama)
    # reduksi topologi (saklar, trafo tiga belitan): pulau dan kasus memakai topo.net; None = model tanpa reduksi
    topo: Optional[Reduced] = None


def _issue(sev: str, rule: str, msg: str, det: str, kind: str, ident: str, fix: Optional[Fix] = None) -> Issue:
    return Issue(sev, rule, msg, det, kind, ident, fix)


def _assumptions(
    opt: PowerFlowOptions, gf: float, year: int, f_hz: float, typ: Typicals, counts: Optional[dict] = None
) -> list:
    """Daftar asumsi pemodelan. `counts`: jumlah saluran tanpa C ("line_c"), trafo dengan Vkr tipikal ("trafo_vkr"),
    pembangkit dengan batas Q tipikal ("gen_q"), trafo tiga belitan yang dihitung ("trafo3"), dan cabang yang
    dikeluarkan saklar bus-cabang terbuka ("opened")."""
    cnt = counts or {}
    av = ", ".join(f"{k} {fm(v, 2)}" for k, v in opt.availability.items())
    n_c, n_vkr, n_q = cnt.get("line_c", 0), cnt.get("trafo_vkr", 0), cnt.get("gen_q", 0)
    line = (
        "Saluran: R dan X per km dikali panjang lalu dibagi jumlah sirkuit; rating dikali jumlah sirkuit. "
        f"Pengisian saluran (kapasitansi) B = 2 pi f x C x panjang x jumlah sirkuit pada {fm(f_hz, 0)} Hz"
    )
    line += f"; {n_c} saluran tanpa data C dihitung tanpa pengisian." if n_c else "."
    trafo = (
        "Trafo: model pi; Z = Vk % x basis daya / MVA trafo dengan R dari Vkr %"
        + (f" ({n_vkr} trafo memakai Vkr tipikal {fm(typ.trafo_vkr, 1)} %, paling besar 0,5 x Vk)" if n_vkr else "")
        + ". Rasio dari rating belitan dan posisi tap terhadap tegangan bus (kosong: rating = tegangan bus, tap netral); "
        "magnetisasi dari Pfe dan i0 (kosong: tanpa magnetisasi); geser fasa dari data trafo."
    )
    q_typ = (
        f"; {n_q} pembangkit memakai batas tipikal (mesin sinkron Qmaks = Sn x sin(acos {fm(typ.cos_phi, 2)}), "
        f"Qmin = -{fm(typ.q_min_sync, 1)} x Sn; inverter +-{fm(typ.q_inverter, 2)} x Sn; impor tanpa batas)"
        if n_q
        else ""
    )
    out = [
        f"Basis daya {fm(opt.base_mva, 0)} MVA; basis tegangan setiap bus sama dengan tegangan nominalnya.",
        f"Beban berdaya konstan: P = P dasar x pertumbuhan {fm(gf, 3)} (tahun {year}) x level {fm(opt.level * 100, 0)} %; Q dari faktor daya.",
        line,
        trafo,
        f"Pembangkit: kapasitas tersedia = kapasitas x faktor ketersediaan jenis ({av}); dibagi pro rata terhadap "
        "kapasitas tersedia sampai beban pulau terpenuhi. P terjadwal pembangkit (kolom P atau dispatch pengguna) tetap. "
        "Bus slack menyerap rugi-rugi dan selisih.",
        f"Satu bus slack per pulau jaringan: bus bertipe Slack dengan kapasitas tersedia terbesar. Tegangan bus slack dan PV "
        f"mengikuti setpoint pembangkit terbesar di bus itu (kosong: {fm(opt.vm_setpoint, 3)} pu). Batas daya reaktif bus PV "
        f"= jumlah batas pembangkitnya{q_typ}; bus slack tanpa batas.",
        "Pembangkit pada bus PQ (mis. PLTS) menginjeksi daya aktif pada faktor daya 1.",
    ]
    if cnt.get("trafo3", 0):
        out.append(
            f"Trafo tiga belitan ({cnt['trafo3']}): tiga trafo dua belitan ke bus bintang internal, setara model trafo3w "
            "pandapower (impedansi belitan boleh negatif); tanpa rugi besi dan magnetisasi; tap tetap di sisi HV; "
            "rating belitan = tegangan bus."
        )
    if cnt.get("opened", 0):
        out.append(
            f"Saklar terbuka: {cnt['opened']} cabang dikeluarkan dari hitungan seluruhnya; pengisian saluran yang tetap "
            "bertegangan dari ujung lain diabaikan."
        )
    return out


def model_buses(ids, topo: Optional[Reduced]) -> list:
    """Id bus model untuk daftar bus model hitung `ids`: bus wakil diganti anggotanya (urutan model, wakil lebih
    dulu), bus bintang trafo tiga belitan dilewati. Tanpa reduksi: `ids` apa adanya."""
    if topo is None or not (topo.members or topo.stars):
        return list(ids)
    out: list = []
    for b in ids:
        if b not in topo.stars:
            out.extend(topo.members.get(b, (b,)))
    return out


def island_trafo3s(ids, topo: Optional[Reduced]) -> list:
    """Id trafo tiga belitan (urutan model) yang bus bintangnya ada pada pulau model hitung `ids`. Dipakai studi yang
    belum memodelkan trafo tiga belitan (hubung singkat, aliran daya tak seimbang) untuk melewati pulau itu."""
    if topo is None or not topo.stars:
        return []
    idx = set(ids)
    return list(dict.fromkeys(t3 for t3, _ in topo.windings.values() if f"{t3}*" in idx))


def _num0(v) -> float:
    return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else 0.0


def _trafo_sides(t: Trafo, bm: dict) -> tuple:
    """(bus sisi tinggi, bus sisi rendah, rating sisi tinggi kV, rating sisi rendah kV).

    Sisi tinggi: bus yang kV-nya cocok dengan `kv_hv`; bila tidak ada, bus yang cocok dengan `kv_lv` menjadi sisi rendah;
    selain itu bus dengan kV terbesar (seri: ujung a). Rating kosong = kV bus sisi itu.
    """
    A, B = bm[t.a], bm[t.b]
    m_hv = [X for X in (A, B) if pos(t.kv_hv) and same_kv(t.kv_hv, X.kv)]
    m_lv = [X for X in (A, B) if pos(t.kv_lv) and same_kv(t.kv_lv, X.kv)]
    if len(m_hv) == 1:
        hv = m_hv[0]
    elif len(m_lv) == 1:
        hv = B if m_lv[0] is A else A
    else:
        hv = A if float(A.kv) >= float(B.kv) else B
    lv = B if hv is A else A
    kv_hv = float(t.kv_hv) if pos(t.kv_hv) else float(hv.kv)
    kv_lv = float(t.kv_lv) if pos(t.kv_lv) else float(lv.kv)
    return hv, lv, kv_hv, kv_lv


def _tap_shift(t: Trafo) -> tuple:
    """(sisi tap "hv"/"lv", s) dengan s = langkah/100 x (posisi - netral). Langkah atau netral kosong = 0;
    posisi kosong = posisi netral (tanpa geser rasio)."""
    side = t.tap_side if t.tap_side in ("hv", "lv") else "hv"
    neutral = _num0(t.tap_neutral)
    tap_pos = _num0(t.tap_pos) if t.tap_pos is not None else neutral
    return side, _num0(t.tap_step) / 100.0 * (tap_pos - neutral)


def trafo_vkr(t: Trafo, typ: Typicals) -> tuple:
    """(Vkr %, tipikal?) : Vkr data bila 0 <= Vkr < Vk (Vkr = 0: trafo tanpa rugi tembaga, mis. kasus uji IEEE),
    selain itu tipikal (paling besar 0,5 x Vk).
    Belitan trafo tiga belitan (`Winding`): Vkr bertanda dipakai apa adanya bila terisi (seperti pandapower trafo3w);
    kosong = tipikal (paling besar 0,5 x |Vk|)."""
    vk = float(t.vk)
    if isinstance(t, Winding):
        if t.vkr is not None:
            return float(t.vkr), False
        return min(typ.trafo_vkr, 0.5 * abs(vk)), True
    if r_ok(t.vkr) and t.vkr < vk:
        return float(t.vkr), False
    return min(typ.trafo_vkr, 0.5 * vk), True


def _trafo_branch(t: Trafo, bm: dict, base: float, typ: Typicals, log: TypicalLog) -> tuple:
    """Cabang pi trafo dua belitan: (ujung f, ujung t, r, x, g, b, tap, shift, hv_is_f), sama dengan pandapower.

    Dengan Bh, Bl = kV bus sisi tinggi dan rendah, s = langkah tap pada sisi tap (0 di sisi lain):
        vh = kv_hv (1 + s_hv),  vl = kv_lv (1 + s_lv)
        n  = (vh / Bh) / (vl / Bl)
        z  = (vkr + j tanda(vk) sqrt(vk^2 - vkr^2)) / 100 x (vl / Bl)^2 x basis / MVA  (dirujuk ke sisi rendah)
        y  = (Pfe/1000 - j sqrt(max(0, (i0/100 x MVA)^2 - (Pfe/1000)^2))) / basis x (Bl / vl)^2
    pandapower menaruh cabang dari sisi tinggi: tap = n, geser fasa = shift, z dan y (g + jb, pi dibagi dua ujung).
    Ujung f NUSAGRID adalah sisi tap. Bila sisi tap adalah sisi rendah, cabang yang setara dengan ujung f di sisi rendah:
        tap = 1/n, geser fasa = -shift, z' = z n^2, y' = y / n^2.
    Trafo dua belitan biasa selalu vk > 0. Belitan trafo tiga belitan (`Winding`) boleh vk dan vkr negatif: reaktansi
    mengikuti tanda vk, seperti pandapower (`_calc_r_x_from_dataframe`); Vkr tipikalnya dicatat pada trafo tiga belitan.
    """
    hv, lv, kv_hv, kv_lv = _trafo_sides(t, bm)
    side, s = _tap_shift(t)
    vh = kv_hv * (1.0 + (s if side == "hv" else 0.0))
    vl = kv_lv * (1.0 + (s if side == "lv" else 0.0))
    bh, bl = float(hv.kv), float(lv.kv)
    n = (vh / bh) / (vl / bl)
    vk = float(t.vk)
    vkr, typical = trafo_vkr(t, typ)
    if typical and isinstance(t, Winding):
        log.add("trafo3", t.trafo3, f"Trafo 3 belitan {t.trafo3}", "Vkr")
    elif typical:
        log.add("trafo", t.id, f"Trafo {t.id}", "Vkr")
    xk = math.copysign(math.sqrt(max(0.0, vk**2 - vkr**2)), vk)
    z = complex(vkr, xk) / 100.0 * (vl / bl) ** 2 * base / float(t.mva)
    pfe = max(0.0, _num0(t.pfe)) / 1000.0
    ym = max(0.0, _num0(t.i0)) / 100.0 * float(t.mva)
    y = complex(pfe, -math.sqrt(max(0.0, ym**2 - pfe**2))) / base * (bl / vl) ** 2
    shift = _num0(t.shift)
    if side == "hv":
        return hv.id, lv.id, z.real, z.imag, y.real, y.imag, n, shift, True
    z, y = z * n**2, y / n**2
    return lv.id, hv.id, z.real, z.imag, y.real, y.imag, 1.0 / n, -shift, False


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


# Lebar pita OLTC paling sedikit sekian langkah tap. Satu langkah tidak cukup: dengan tap di sisi tinggi rasio berubah
# 1/(1 + s), sehingga satu langkah dapat menggeser tegangan bus kendali lebih dari langkah tap dan tap berayun.
BAND_STEPS = 2.0


def _pct(v) -> str:
    """Persentase untuk pesan: kosong = 0, sampai 2 desimal tanpa nol di belakang (80; 12,5)."""
    s = fm(num(v), 2)
    return s.rstrip("0").rstrip(",") if "," in s else s


def _tap_text(v) -> str:
    """Posisi tap untuk pesan: tanpa desimal bila bulat, selain itu satu desimal (koma)."""
    return fm(v, 0 if float(v).is_integer() else 1)


def _oltc(t: Trafo, bm: dict) -> tuple:
    """((sisi kendali "hv"/"lv", vmin, vmax), None) bila data OLTC trafo lengkap, selain itu (None, temuan PF21).

    Lengkap: tap_min, tap_max, dan langkah tap terisi (langkah tidak nol), tap_min < tap_max, pita 0 < vmin < vmax,
    dan bus kendali kosong (sisi tegangan rendah) atau salah satu ujung trafo.
    Berlaku (pengendali tap pandapower dapat mencapai keadaan tetap): tap_min, tap_max, dan posisi tap tercatat
    (kosong: netral) bilangan bulat dengan posisi di antara tap_min dan tap_max, karena pengendali melangkah satu
    posisi dan membandingkan posisi dengan batas secara persis; lebar pita paling sedikit dua langkah tap
    (`BAND_STEPS` x |langkah tap| / 100 pu), karena pita yang lebih sempit dapat membuat tap berayun tanpa henti."""
    why = []
    miss = [n for n, v in (("tap min", t.tap_min), ("tap maks", t.tap_max), ("langkah tap", t.tap_step)) if not _finite(v)]
    if not miss and t.tap_step == 0:
        miss.append("langkah tap yang tidak nol")
    miss += [n for n, v in (("V min kendali", t.ctrl_vmin), ("V maks kendali", t.ctrl_vmax)) if not _finite(v)]
    if miss:
        why.append("isi " + ", ".join(miss))
    tap = t.tap_pos if t.tap_pos is not None else _num0(t.tap_neutral)
    limits = _finite(t.tap_min) and _finite(t.tap_max)
    if limits and t.tap_min >= t.tap_max:
        why.append(f"tap min {_tap_text(t.tap_min)} harus lebih kecil dari tap maks {_tap_text(t.tap_max)}")
    elif limits:
        frac = [n for n, v in (("tap min", t.tap_min), ("tap maks", t.tap_max), ("posisi tap", tap)) if not float(v).is_integer()]
        if frac:
            why.append(f"{', '.join(frac)} harus bilangan bulat")
        elif not (t.tap_min <= tap <= t.tap_max):
            why.append(
                f"posisi tap {_tap_text(tap)} di luar rentang {_tap_text(t.tap_min)} sampai {_tap_text(t.tap_max)}"
            )
    band = _finite(t.ctrl_vmin) and _finite(t.ctrl_vmax)
    if band and not (0 < t.ctrl_vmin < t.ctrl_vmax):
        why.append(f"pita tegangan {fm(t.ctrl_vmin, 3)} sampai {fm(t.ctrl_vmax, 3)} pu tidak berlaku (perlu 0 < V min < V maks)")
    elif band and _finite(t.tap_step) and t.tap_step != 0 and t.ctrl_vmax - t.ctrl_vmin < BAND_STEPS * abs(t.tap_step) / 100.0 - 1e-12:
        why.append(
            f"pita tegangan {fm(t.ctrl_vmin, 3)} sampai {fm(t.ctrl_vmax, 3)} pu harus paling sedikit dua langkah tap "
            f"({fm(BAND_STEPS * abs(t.tap_step) / 100.0, 4)} pu) supaya tap tidak berayun"
        )
    ctrl = t.ctrl_bus or None
    if ctrl is not None and ctrl not in (t.a, t.b):
        why.append(f"bus kendali {code(ctrl)} bukan ujung trafo ({code(t.a)} atau {code(t.b)})")
    if why:
        det = "; ".join(why)
        return None, _issue(
            "caution",
            "PF21",
            f"Trafo {t.id}: OLTC tidak dijalankan",
            f"{det[:1].upper() + det[1:]}. Tap tetap pada posisi tercatat {_tap_text(tap)}.",
            "trafo",
            t.id,
        )
    hv, _, _, _ = _trafo_sides(t, bm)
    side = "hv" if ctrl == hv.id else "lv"
    return (side, float(t.ctrl_vmin), float(t.ctrl_vmax)), None


def _shunt(c: Cap, slack: bool) -> tuple:
    """(ShuntCtrl, None) bila data kendali tingkat shunt lengkap dan berlaku, selain itu (None, temuan PF21).

    Lengkap: Mvar per tingkat terisi dan tidak nol, pita V min dan V maks terisi. Berlaku: pita 0 < vmin < vmax,
    jumlah tingkat (kosong: satu) bilangan bulat paling sedikit 1, tingkat aktif tercatat (kosong: semua tingkat)
    bilangan bulat di antara 0 dan jumlah tingkat, dan shunt tidak berada di bus slack (tegangannya tetap; pengendali
    pandapower tidak bekerja di sana)."""
    why = []
    miss = [] if _finite(c.mvar) and c.mvar != 0 else ["Mvar per tingkat yang tidak nol"]
    miss += [n for n, v in (("V min kendali", c.ctrl_vmin), ("V maks kendali", c.ctrl_vmax)) if not _finite(v)]
    if miss:
        why.append("isi " + ", ".join(miss))
    steps = c.steps if c.steps is not None else 1
    if not _finite(steps) or not float(steps).is_integer() or steps < 1:
        shown = _tap_text(steps) if _finite(steps) else steps
        why.append(f"jumlah tingkat {shown} harus bilangan bulat paling sedikit 1")
    elif c.step is not None:
        if not _finite(c.step) or not float(c.step).is_integer():
            why.append(f"tingkat aktif {_tap_text(c.step) if _finite(c.step) else c.step} harus bilangan bulat")
        elif not (0 <= c.step <= steps):
            why.append(f"tingkat aktif {_tap_text(c.step)} di luar rentang 0 sampai {_tap_text(steps)}")
    if _finite(c.ctrl_vmin) and _finite(c.ctrl_vmax) and not (0 < c.ctrl_vmin < c.ctrl_vmax):
        why.append(
            f"pita tegangan {fm(c.ctrl_vmin, 3)} sampai {fm(c.ctrl_vmax, 3)} pu tidak berlaku (perlu 0 < V min < V maks)"
        )
    if slack:
        why.append(
            f"shunt berada di bus slack {code(c.bus)} yang tegangannya tetap, sehingga tingkatnya tidak dapat "
            "mengatur tegangan"
        )
    if why:
        det = "; ".join(why)
        return None, _issue(
            "caution",
            "PF21",
            f"Shunt {c.id}: kendali tingkat tidak dijalankan",
            f"{det[:1].upper() + det[1:]}. Shunt tetap pada tingkat tercatat {cap_steps(c)[1]}.",
            "cap",
            c.id,
        )
    vmin, vmax = float(c.ctrl_vmin), float(c.ctrl_vmax)
    return ShuntCtrl(c, int(steps), (vmin + vmax) / 2.0, (vmax - vmin) / 2.0), None


def shunt_bs(isl: IslandPlan, steps: Optional[dict] = None) -> np.ndarray:
    """Shunt per bus (Mvar pada 1 pu): Mvar per tingkat x tingkat aktif. `steps`: id shunt -> tingkat (keadaan
    kontrol akhir); shunt lain pada tingkat tercatat."""
    steps = steps or {}
    idx = {b: i for i, b in enumerate(isl.bus_ids)}
    bs = np.zeros(len(isl.bus_ids))
    for c in isl.caps:
        bs[idx[c.bus]] += (num(c.mvar) * steps[c.id]) if c.id in steps else cap_mvar(c)
    return bs


def _slack_weights(slots: list, gen_of: dict, kinds: dict) -> tuple:
    """({id pembangkit: bobot > 0}, [temuan PF21]) untuk slack terdistribusi (Keputusan 4).

    Hanya pembangkit pengatur tegangan (bus slack dan PV) yang ikut. Bobot kosong, nol, atau bukan bilangan berarti
    tidak ikut; bobot negatif tidak berlaku (PF21 caution, dianggap 0); bobot pada pembangkit di bus PQ diabaikan
    (PF21 info)."""
    weights, issues = {}, []
    for s in slots:
        w = gen_of[s.id].slack_w
        if not _finite(w) or w == 0:
            continue
        if w < 0:
            issues.append(_issue(
                "caution", "PF21", f"{s.name}: bobot slack tidak berlaku",
                f"Bobot slack {fm(w, 2)} negatif; pembangkit ini tidak ikut slack terdistribusi (bobot dianggap 0).",
                "gen", s.id,
            ))
        elif kinds[s.bus] not in (REF, PV):
            issues.append(_issue(
                "info", "PF21", f"{s.name}: bobot slack diabaikan",
                f"Pembangkit berada di bus beban {code(s.bus)} dan tidak mengatur tegangan; slack terdistribusi hanya "
                "diikuti pembangkit di bus Slack dan PV.",
                "gen", s.id,
            ))
        else:
            weights[s.id] = float(w)
    return weights, issues


def slack_shares(isl: IslandPlan) -> dict:
    """Bagian P bus slack per pembangkit di bus slack: pro rata kapasitas tersedia (semua nol: kapasitas terpasang).
    Kembalian: id pembangkit -> pecahan (jumlahnya 1, atau semuanya 0 bila tidak ada kapasitas)."""
    slots = [s for s in isl.gens if s.at_slack]
    weights = [s.avail for s in slots]
    if sum(weights) <= 0:
        weights = [s.cap for s in slots]
    wsum = sum(weights)
    return {s.id: (w / wsum if wsum > 0 else 0.0) for s, w in zip(slots, weights)}


def with_gen_p(case: PFCase, isl: IslandPlan, gen_p: dict) -> PFCase:
    """Kasus dengan P pembangkitan bus PV dari P akhir pembangkit (`gen_p`, hasil slack terdistribusi); pembangkit
    yang tidak tercatat tetap pada P terjadwal. Tanpa `gen_p`, kasus itu sendiri."""
    if not gen_p:
        return case
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    pg = case.pg.copy()
    pv = {s.bus for s in isl.gens if not s.at_slack and int(case.kind[idx[s.bus]]) == PV}
    for b in pv:
        pg[idx[b]] = 0.0
    for s in isl.gens:
        if s.bus in pv:
            pg[idx[s.bus]] += float(gen_p.get(s.id, s.p))
    return dataclasses.replace(case, pg=pg)


def controlled_case(isl: IslandPlan, net: Network, plan: Plan, state) -> PFCase:
    """Kasus pulau dengan keadaan kontrol akhir (`schema.ControlState`): cabang trafo terkendali dibangun ulang
    dengan posisi tap akhir, shunt per bus disusun dari tingkat akhir, dan P bus PV dari P akhir pembangkit (slack
    terdistribusi). Tanpa keadaan atau tanpa kontrol, kasus pulau itu sendiri."""
    case = isl.case
    if state is None:
        return case
    if not (state.taps or state.steps):
        return with_gen_p(case, isl, state.gen_p)
    bm = net.bus_map()
    typ = plan.typicals if plan.typicals is not None else Typicals()
    r, x, g, b, tap, shift = (a.copy() for a in (case.r, case.x, case.g, case.b, case.tap, case.shift))
    for k, tap_pos in state.taps.items():
        _, tr = isl.branches[k]
        moved = dataclasses.replace(tr, tap_pos=float(tap_pos))
        _, _, r[k], x[k], g[k], b[k], tap[k], shift[k], _ = _trafo_branch(moved, bm, plan.options.base_mva, typ, TypicalLog())
    bs = shunt_bs(isl, state.steps) if state.steps else case.bs
    return with_gen_p(dataclasses.replace(case, r=r, x=x, g=g, b=b, tap=tap, shift=shift, bs=bs), isl, state.gen_p)


# ---- teks kontrol otomatis bersama mesin pandapower dan native (PF17, PF21, log solver)
def recorded_tap(t: Trafo) -> float:
    """Posisi tap tercatat trafo (kosong: netral)."""
    return _num0(t.tap_pos) if t.tap_pos is not None else _num0(t.tap_neutral)


def tap_limit_text(c: TapCtrl, pos: float, vm: float, bus: str) -> Optional[str]:
    """Teks PF17 bila OLTC mentok di batas tap sementara tegangan bus kendali `bus` (`vm` pu) masih di luar pita,
    selain itu None."""
    if pos not in (float(c.trafo.tap_min), float(c.trafo.tap_max)) or c.vmin <= vm <= c.vmax:
        return None
    edge = "maks" if pos == float(c.trafo.tap_max) else "min"
    low = vm < c.vmin
    return (
        f"Posisi tap {fm(pos, 0)} pada batas {edge}; tegangan bus kendali {code(bus)} "
        f"{fm(vm, 3)} pu masih {'di bawah' if low else 'di atas'} pita {fm(c.vmin, 3)} sampai {fm(c.vmax, 3)} pu."
    )


def shunt_limit_text(c: ShuntCtrl, step: int, vm: float, bus: str) -> Optional[str]:
    """Teks PF17 bila shunt terkendali mentok di tingkat 0 atau maks sementara tegangan busnya masih di luar pita,
    selain itu None."""
    k = c.cap
    vmin, vmax = float(k.ctrl_vmin), float(k.ctrl_vmax)
    if step not in (0, c.steps) or vmin <= vm <= vmax:
        return None
    low = vm < vmin
    return (
        f"Tingkat aktif {step} dari {c.steps} pada batas {'maks' if step == c.steps else 'min'}; tegangan bus "
        f"{code(bus)} {fm(vm, 3)} pu masih {'di bawah' if low else 'di atas'} pita "
        f"{fm(vmin, 3)} sampai {fm(vmax, 3)} pu."
    )


def ctrl_subject(taps: list, shunts: list) -> str:
    """Subjek kalimat untuk pengendali pulau yang tidak mencapai keadaan tetap. pandapower tidak menyebut pengendali
    mana yang berayun, jadi bila keduanya terpasang yang disebut keduanya."""
    if taps and shunts:
        return "Pengendali kontrol otomatis pulau ini (tap OLTC dan tingkat shunt)"
    return "Pengendali tingkat shunt" if shunts else "Pengendali tap OLTC"


def ctrl_recorded(taps: list, shunts: list) -> str:
    """Yang dipakai hitungan ulang tanpa pengendali: posisi tap, tingkat shunt, atau keduanya (tercatat)."""
    return " dan ".join(t for t, on in (("posisi tap", taps), ("tingkat shunt", shunts)) if on)


def skipped_controls(taps: list, shunts: list, tap_of: dict, step_of: dict) -> list:
    """[(jenis, id, teks PF21)] untuk setiap OLTC dan shunt terkendali pulau yang dihitung ulang tanpa pengendali
    setelah pengendali tidak mencapai keadaan tetap. `tap_of`: indeks cabang -> posisi tap yang dipakai;
    `step_of`: id shunt -> tingkat yang dipakai."""
    out = []
    subject = ctrl_subject(taps, shunts)
    for c in taps:
        tap = tap_of[c.k]
        moving = " (tap terus berpindah)" if not shunts else ""
        out.append((
            "trafo", c.trafo.id,
            f"{subject} tidak mencapai keadaan tetap{moving}, sehingga pulau dihitung tanpa "
            f"kontrol tap pada posisi tap tercatat {fm(tap, 0)}. Periksa pita tegangan {fm(c.vmin, 3)} sampai "
            f"{fm(c.vmax, 3)} pu dan langkah tap.",
        ))
    for c in shunts:
        k = c.cap
        step = step_of[k.id]
        moving = " (tingkat terus berpindah)" if not taps else ""
        out.append((
            "cap", k.id,
            f"{subject} tidak mencapai keadaan tetap{moving}, sehingga pulau dihitung tanpa kontrol tingkat shunt pada "
            f"tingkat tercatat {step} dari {c.steps}. Periksa pita tegangan {fm(k.ctrl_vmin, 3)} sampai "
            f"{fm(k.ctrl_vmax, 3)} pu dan Mvar per tingkat: satu tingkat dapat menggeser tegangan bus lebih dari lebar pita.",
        ))
    return out


def uncontrolled_log(taps: list, shunts: list) -> str:
    """Baris log hitungan ulang tanpa pengendali."""
    names = [c.trafo.id for c in taps] + [c.cap.id for c in shunts]
    return (
        f"{ctrl_subject(taps, shunts)} tidak mencapai keadaan tetap; pulau dihitung ulang tanpa pengendali pada "
        f"{ctrl_recorded(taps, shunts)} tercatat ({', '.join(names)})."
    )


def control_log(state, taps: list, shunts: list, tap_engine: str, shunt_engine: str) -> list:
    """Baris log keadaan kontrol akhir: posisi tap, tingkat shunt, dan yang mentok di batas. `tap_engine` dan
    `shunt_engine`: keterangan mesin dalam kurung, mis. "native" atau "pandapower DiscreteTapControl"."""
    out = []
    if taps:
        pos_ = ", ".join(f"{c.trafo.id} {fm(state.taps[c.k], 0)}" for c in taps)
        out.append(f"Kontrol tap OLTC ({tap_engine}): {len(taps)} trafo; posisi tap akhir {pos_}.")
    if shunts:
        steps = ", ".join(f"{c.cap.id} {state.steps[c.cap.id]} dari {c.steps}" for c in shunts)
        out.append(f"Kontrol tingkat shunt ({shunt_engine}): {len(shunts)} shunt; tingkat aktif akhir {steps}.")
    hit = [i for kind, i, _ in state.at_limit if kind == "trafo"]
    if hit:
        out.append(f"Tap mentok di batas: {', '.join(hit)}.")
    hit = [i for kind, i, _ in state.at_limit if kind == "cap"]
    if hit:
        out.append(f"Tingkat shunt mentok di batas: {', '.join(hit)}.")
    return out


def _check_data(net: Network, year: int, bm: dict, in_bus: set):
    """Periksa elemen beroperasi. Kembalikan (temuan, saluran, trafo, pembangkit, beban, kapasitor) yang layak hitung."""
    issues: list = []
    lines, trafos, gens, loads, caps = [], [], [], [], []

    def need(kind: str, e, label: str, missing: list, fix: Optional[Fix] = None) -> None:
        issues.append(
            _issue(
                "alarm",
                "PF01",
                f"{label}: data belum lengkap",
                f"Isi {', '.join(missing)} sebelum menghitung aliran daya.",
                kind,
                e.id,
                fix,
            )
        )

    def ends_ok(kind: str, e, label: str) -> bool:
        ok = True
        for side in (e.a, e.b):
            if side not in bm:
                issues.append(_issue("alarm", "PF01", f"{label}: bus {code(side)} tidak ditemukan", "Hubungkan elemen ke bus yang ada.", kind, e.id))
                ok = False
        if ok and e.a == e.b:
            issues.append(_issue("alarm", "PF01", f"{label}: kedua ujung pada bus yang sama", f"Ujung dan pangkal berada di {code(e.a)}.", kind, e.id))
            ok = False
        if ok and (e.a not in in_bus or e.b not in in_bus):
            late = e.a if e.a not in in_bus else e.b
            issues.append(
                _issue(
                    "caution",
                    "PF09",
                    f"{label} tidak ikut dihitung",
                    f"Bus {code(late)} baru beroperasi pada {bm[late].cod}, setelah varian {year}.",
                    kind,
                    e.id,
                )
            )
            ok = False
        return ok

    for l in net.lines:
        if l.cod > year:
            continue
        label = f"Saluran {l.id}"
        if not ends_ok("line", l, label):
            continue
        miss = [n for n, v in (("R", l.r), ("X", l.x), ("panjang", l.len)) if not (r_ok(v) if n == "R" else pos(v))]
        if not isinstance(l.ckt, (int, float)) or l.ckt < 1:
            miss.append("jumlah sirkuit")
        if miss:
            need("line", l, label, miss, Fix("fillZ", "Isi dari konduktor") if ("R" in miss or "X" in miss) else None)
            continue
        A, B = bm[l.a], bm[l.b]
        if not same_kv(l.kv, A.kv) or not same_kv(l.kv, B.kv):
            fix = Fix("toTrafo", "Ganti dengan trafo") if not same_kv(A.kv, B.kv) else Fix("kvToBus", "Samakan dengan bus")
            issues.append(
                _issue(
                    "alarm",
                    "PF02",
                    f"Tegangan {label} tidak sesuai bus",
                    f"Saluran {kv_text(l.kv)} kV pada bus {code(A.id)} ({kv_text(A.kv)} kV) dan {code(B.id)} ({kv_text(B.kv)} kV). "
                    "Basis per-unit tidak konsisten.",
                    "line",
                    l.id,
                    fix,
                )
            )
            continue
        lines.append(l)
    for t in net.trafos:
        if t.cod > year:
            continue
        label = f"Trafo {t.id}"
        if not ends_ok("trafo", t, label):
            continue
        miss = [n for n, v in (("kapasitas MVA", t.mva), ("Vk %", t.vk)) if not pos(v)]
        miss += [n for n, v in (("rating sisi tinggi (positif)", t.kv_hv), ("rating sisi rendah (positif)", t.kv_lv)) if v is not None and not pos(v)]
        if miss:
            need("trafo", t, label, miss)
            continue
        _, _, kv_hv, kv_lv = _trafo_sides(t, bm)
        if kv_hv < kv_lv:
            issues.append(
                _issue(
                    "alarm",
                    "PF01",
                    f"{label}: rating belitan terbalik",
                    f"Rating sisi tinggi {kv_text(kv_hv)} kV lebih kecil dari sisi rendah {kv_text(kv_lv)} kV. "
                    "Tukar kedua rating belitan.",
                    "trafo",
                    t.id,
                )
            )
            continue
        if 1.0 + _tap_shift(t)[1] <= 0:
            need("trafo", t, label, ["posisi dan langkah tap (rasio menjadi nol atau negatif)"])
            continue
        trafos.append(t)
    for g in net.gens:
        if not in_service(g, year):
            continue
        if g.bus not in bm:
            issues.append(_issue("alarm", "PF01", f"{g.nm}: bus {code(g.bus)} tidak ditemukan", "Pasang pembangkit pada bus yang ada.", "gen", g.id))
            continue
        if g.bus not in in_bus:
            issues.append(_issue("caution", "PF09", f"{g.nm} tidak ikut dihitung", f"Bus {code(g.bus)} baru beroperasi pada {bm[g.bus].cod}.", "gen", g.id))
            continue
        if not pos(g.mw):
            need("gen", g, g.nm, ["kapasitas MW"])
            continue
        if g.qmin is not None and g.qmax is not None and g.qmin > g.qmax:
            need("gen", g, g.nm, ["Q min yang tidak melebihi Q maks"])
            continue
        if g.p is not None and g.p > g.mw + 1e-9:
            issues.append(
                _issue(
                    "caution",
                    "PF20",
                    f"{g.nm}: P terjadwal melebihi kapasitas",
                    f"P terjadwal {fm(g.p, 1)} MW lebih besar dari kapasitas {fm(g.mw, 1)} MW. Periksa kolom P pembangkit.",
                    "gen",
                    g.id,
                )
            )
        gens.append(g)
    for d in net.loads:
        if d.bus not in bm:
            issues.append(_issue("alarm", "PF01", f"{d.nm}: bus {code(d.bus)} tidak ditemukan", "Pasang beban pada bus yang ada.", "load", d.id))
            continue
        if d.bus not in in_bus:
            continue  # beban pada bus rencana ikut berstatus rencana
        if pos(d.mw) and d.q is None and not (d.pf is not None and 0 < d.pf <= 1):
            need("load", d, d.nm, ["faktor daya (lebih dari 0 sampai 1)"], Fix("pf90", "Setel 0,90"))
            continue
        if zip_invalid(d):  # load_zip memperlakukannya sebagai daya konstan pada kedua mesin
            issues.append(
                _issue(
                    "caution",
                    "PF23",
                    f"{d.nm}: persentase ZIP tidak berlaku",
                    f"Impedansi konstan {_pct(d.zp)} % dan arus konstan {_pct(d.ip)} % tidak berlaku (keduanya perlu "
                    "tidak negatif dengan jumlah paling besar 100 %). Beban dihitung sebagai daya konstan.",
                    "load",
                    d.id,
                )
            )
        loads.append(d)
    for c in net.caps:
        if c.cod > year:
            continue
        if c.bus not in bm:
            issues.append(_issue("alarm", "PF01", f"{c.nm}: bus {code(c.bus)} tidak ditemukan", "Pasang shunt pada bus yang ada.", "cap", c.id))
            continue
        if c.bus not in in_bus:
            issues.append(_issue("caution", "PF09", f"{c.nm} tidak ikut dihitung", f"Bus {code(c.bus)} baru beroperasi pada {bm[c.bus].cod}.", "cap", c.id))
            continue
        caps.append(c)
    issues.extend(topology_issues(net, year))  # saklar dan trafo tiga belitan yang beroperasi
    for t in net.trafo3s:  # trafo tiga belitan dengan bus yang belum beroperasi tidak dipecah (topology.reduce)
        ends = (t.hv, t.mv, t.lv)
        if t.cod <= year and all(b in bm for b in ends) and not trafo3_connects(t, year, in_bus):
            late = next(b for b in ends if b not in in_bus)
            issues.append(
                _issue(
                    "caution",
                    "PF09",
                    f"Trafo 3 belitan {t.id} tidak ikut dihitung",
                    f"Bus {code(late)} baru beroperasi pada {bm[late].cod}, setelah varian {year}.",
                    "trafo3",
                    t.id,
                )
            )
    return issues, lines, trafos, gens, loads, caps


def _set_q_mode(s: GenSlot, g) -> Optional[Issue]:
    """Isi mode Q pembangkit (Ketetapan 3): hanya "solar"/"wind" berdata mode Q yang sah. Di bus PQ `s.q` diisi
    (mode "pf": dari P; mode "qv": kurva pada V = 1 pu, diselesaikan putaran `gen_q.solve_qv`). Di bus PV/REF mode Q
    diabaikan dengan PF25 (info)."""
    if g.q_mode is None or g.tp not in Q_TYPES or gen_data_error(g) is not None:
        return None
    if s.regulating:
        return _issue(
            "info", "PF25", "Mode Q diabaikan: pembangkit mengatur tegangan bus",
            f"{s.name} berada di bus {code(s.bus)} yang tegangannya diatur (Slack atau PV); Q-nya mengikuti pengaturan "
            "tegangan, bukan mode Q.",
            "gen", s.id,
        )
    s.qmode = g.q_mode
    s.pf_g = float(g.pf_g) if g.pf_g is not None else PF_G_DEFAULT
    if g.q_mode == "pf":
        s.q = pf_q(s.p, s.pf_g)
    else:
        v1, v2, qq = (float(getattr(g, k)) if getattr(g, k) is not None else QV_DEFAULTS[k] for k in QV_DEFAULTS)
        s.qv = (v1, v2, qq * s.cap)
        s.q = qv_curve(1.0, *s.qv)
    return None


def _q_mode_assumption(slots: list) -> str:
    """Asumsi hasil untuk pembangkit bermode Q di bus PQ."""
    parts = []
    for s in slots:
        if s.qmode == "pf":
            parts.append(f"{s.id} faktor daya {fm(s.pf_g, 3)}")
        else:
            v1, v2, qmax = s.qv
            parts.append(f"{s.id} Q(V) {fm(v1, 3)}–{fm(v2, 3)} pu, Qmaks {fm(qmax, 1)} Mvar")
    return (
        "Mode Q PLTS/PLTB di bus PQ: " + "; ".join(parts) + ". Faktor daya bertanda: + memberi Q, − menyerap Q. Q(V): "
        "+Qmaks pada V ≤ V1, −Qmaks pada V ≥ V2, linear di antaranya; diselesaikan di dalam Newton native, dengan "
        f"putaran teredam sebagai cadangan dan untuk pandapower (redaman {fm(QV_DAMP, 1)}, paling banyak "
        f"{QV_MAX_ITER} hitungan, toleransi {fm(QV_TOL_MVAR, 2)} Mvar)."
    )


def _runs(run_controls, key: str) -> bool:
    """Apakah kontrol `key` dijalankan mesin menurut `run_controls` (True, False, atau himpunan kunci opsi)."""
    if isinstance(run_controls, bool):
        return run_controls
    return key in run_controls


def build_plan(
    net: Network,
    year: int,
    options: Optional[PowerFlowOptions] = None,
    *,
    typicals: Optional[Typicals] = None,
    run_controls: bool | frozenset = True,
) -> Plan:
    """Ubah model pada tahun `year` menjadi rencana hitung: daftar pulau jaringan beserta kasusnya.

    typicals: nilai tipikal untuk data kosong (Vkr trafo, batas Q pembangkit); None = `Typicals()` bawaan.
    run_controls: kontrol otomatis yang dijalankan mesin: True (semua, pandapower), False (tidak ada), atau himpunan
    kunci opsi ("tap_control", "shunt_control", "distributed_slack"); mesin native memakai {"tap_control",
    "shunt_control"}. Data kontrol yang tidak dijalankan (OLTC, shunt terkendali, bobot slack) tidak disusun dan tidak
    diperiksa (tanpa PF21).
    """
    opt = options or PowerFlowOptions()
    run_tap, run_shunt, run_ds = (_runs(run_controls, k) for k in ("tap_control", "shunt_control", "distributed_slack"))
    gf = net.growth_factor(year) * opt.level
    f_hz = float(net.f_hz) if pos(net.f_hz) else 50.0
    typ = typicals if typicals is not None else Typicals()
    plan = Plan(year, opt, net.growth_factor(year), f_hz=f_hz, typicals=typ)
    topo = plan.topo = reduce(net, year)
    bm = net.bus_map()
    in_bus = {b.id for b in net.buses if b.cod <= year}
    if not in_bus:
        plan.assumptions = _assumptions(opt, net.growth_factor(year), year, f_hz, typ)
        plan.issues.append(
            _issue("alarm", "PF01", "Tidak ada bus yang beroperasi", f"Model belum memiliki bus yang beroperasi pada varian {year}.", "bus", "")
        )
        plan.blocked = True
        return plan
    # pemeriksaan data pada model asli (temuan menyebut elemen asli); pulau dan kasus pada model hitung
    issues, lines, trafos, gens, loads, caps = _check_data(net, year, bm, in_bus)
    plan.issues.extend(issues)
    windings = [t for t in topo.net.trafos if isinstance(t, Winding)]
    counts = {
        "line_c": sum(1 for l in lines if not pos(l.c)),
        "trafo_vkr": sum(1 for t in trafos if trafo_vkr(t, typ)[1])
        + len({w.trafo3 for w in windings if trafo_vkr(w, typ)[1]}),
        "gen_q": 0,  # diisi per pulau: hanya pembangkit pengatur di bus PV yang batas Q-nya dipakai
        "trafo3": len({w.trafo3 for w in windings}),
        "opened": len(topo.opened),
    }
    plan.assumptions = _assumptions(opt, net.growth_factor(year), year, f_hz, typ, counts)
    if any(i.sev == "alarm" for i in issues):
        plan.blocked = True
        return plan

    cnet = topo.net
    line_ids = {l.id for l in lines}
    trafo_ids = {t.id for t in trafos} | {w.id for w in windings}
    # pembangkit, beban, dan shunt layak hitung dalam model hitung (bus anggota dipindah ke wakil); urutan dan jumlah
    # elemen model hitung sama dengan model asli
    def computed(orig: list, comp: list, ok: list) -> list:
        keep = {id(e) for e in ok}
        return [c for e, c in zip(orig, comp) if id(e) in keep]

    gens = computed(net.gens, cnet.gens, gens)
    loads = computed(net.loads, cnet.loads, loads)
    caps = computed(net.caps, cnet.caps, caps)
    obm, bm = bm, cnet.bus_map()
    override = opt.dispatch or {}
    q_modes: list = []  # pembangkit bermode Q yang dipakai (bus PQ), untuk asumsi

    for k, ids in enumerate(components(cnet, year)):
        idx = {b: i for i, b in enumerate(ids)}
        names = ", ".join(code(i) for i in model_buses(ids, topo))
        g_i = [g for g in gens if g.bus in idx]
        l_i = [d for d in loads if d.bus in idx]
        c_i = [c for c in caps if c.bus in idx]
        load_mw = sum(num(d.mw) * gf for d in l_i)
        load_mvar = sum(load_q(d, gf) for d in l_i)
        isl = IslandPlan(k, ids, "empty", loads=[], load_mw=load_mw, load_mvar=load_mvar)

        slots = [
            GenSlot(g.id, g.nm, g.tp, g.bus, num(g.mw), num(g.mw) * opt.availability.get(g.tp, 1.0))
            for g in g_i
        ]
        isl.gens = slots
        if not slots and load_mw <= 0:
            plan.islands.append(isl)  # tidak ada yang perlu dihitung
            continue
        if not slots:
            isl.status = "no_generation"
            plan.islands.append(isl)
            plan.issues.append(
                _issue(
                    "alarm",
                    "PF06",
                    f"Pulau tanpa pembangkit: {names}",
                    f"Beban {fm(load_mw, 0)} MW tanpa pembangkit atau impor pada varian {year}; pulau ini tidak dihitung.",
                    "bus",
                    ids[0],
                )
            )
            continue

        avail_at: dict = {}
        for s in slots:
            avail_at[s.bus] = avail_at.get(s.bus, 0.0) + s.avail
        candidates = [b for b in ids if bm[b].tp == "Slack"]
        if not candidates:
            isl.status = "no_slack"
            plan.islands.append(isl)
            big = max(ids, key=lambda b: (avail_at.get(b, 0.0), -idx[b]))
            plan.issues.append(
                _issue(
                    "caution",
                    "PF05",
                    f"Pulau tanpa bus slack tidak dihitung: {names}",
                    "Aliran daya memerlukan satu bus referensi pada setiap pulau jaringan.",
                    "bus",
                    big,
                    Fix("mkSlack", f"Jadikan {code(big)} slack"),
                )
            )
            continue
        slack = max(candidates, key=lambda b: (avail_at.get(b, 0.0), -idx[b]))
        isl.slack = slack
        for s in slots:
            s.at_slack = s.bus == slack

        # ---- pembagian beban pembangkit (pro rata kapasitas tersedia)
        gen_of = {g.id: g for g in g_i}
        for s in slots:
            if s.at_slack:
                continue
            if s.id in override:
                s.p, s.fixed = max(0.0, float(override[s.id])), True
            elif gen_of[s.id].p is not None:
                s.p, s.fixed = max(0.0, float(gen_of[s.id].p)), True
        free = [s for s in slots if not s.fixed]
        demand = max(0.0, load_mw - sum(s.p for s in slots if s.fixed))
        a_total = sum(s.avail for s in free)
        u = min(1.0, demand / a_total) if a_total > 0 else 0.0
        isl.utilisation = u
        for s in free:
            s.p = s.avail * u

        # ---- tipe bus
        kinds = {}
        has_gen = {s.bus for s in slots}
        for b in ids:
            tp = bm[b].tp
            if b == slack:
                kinds[b] = REF
            elif tp == "Slack":
                kinds[b] = PV if b in has_gen else PQ
                plan.issues.append(
                    _issue(
                        "info",
                        "PF03",
                        f"Bus {code(b)} bertipe Slack dihitung sebagai {'PV' if b in has_gen else 'PQ'}",
                        f"Pulau {names} sudah memakai {code(slack)} sebagai slack; hanya satu slack per pulau.",
                        "bus",
                        b,
                    )
                )
            elif tp == "PV" and b in has_gen:
                kinds[b] = PV
            else:
                kinds[b] = PQ
                if tp == "PV":
                    plan.issues.append(
                        _issue(
                            "caution",
                            "PF04",
                            f"Bus {code(b)} bertipe PV dihitung sebagai PQ",
                            "Tidak ada pembangkit beroperasi pada bus ini pada varian ini, sehingga tegangannya tidak dapat diatur.",
                            "bus",
                            b,
                        )
                    )
        for b in ids:  # beberapa bus Slack digabung saklar bus-bus menjadi satu bus hitung
            merged = [m for m in topo.members.get(b, ()) if obm[m].tp == "Slack"]
            if len(merged) > 1:
                plan.issues.append(
                    _issue(
                        "info",
                        "PF03",
                        f"Bus Slack {', '.join(code(m) for m in merged)} dihitung sebagai satu bus",
                        f"Saklar bus-bus tertutup menggabungkan bus itu menjadi {code(b)}; hanya satu slack per bus hitung.",
                        "bus",
                        b,
                    )
                )
        isl.kinds = kinds

        # ---- setpoint tegangan dan batas Q pembangkit
        # Batas Q hanya berlaku untuk pembangkit pengatur di bus PV. Di bus slack dan bus beban batas itu tidak
        # dipakai, jadi tidak dihitung (juga tidak memakai daya pengenal tipikal) dan tetap tak berhingga.
        for s in slots:
            g = gen_of[s.id]
            s.regulating = kinds[s.bus] in (REF, PV)
            s.vset = float(g.vset) if pos(g.vset) else opt.vm_setpoint
            if not (s.regulating and kinds[s.bus] == PV):
                continue
            if g.tp not in GRID_TYPES and (g.qmin is None or g.qmax is None):
                counts["gen_q"] += 1
            lo = float(g.qmin) if g.qmin is not None else None
            hi = float(g.qmax) if g.qmax is not None else None
            if lo is None or hi is None:
                t_lo, t_hi = typ.q_limits(g, isl.typicals)
                lo = min(t_lo, hi) if lo is None and hi is not None else (t_lo if lo is None else lo)
                hi = max(t_hi, lo) if hi is None else hi
            s.qmin, s.qmax = lo, hi
        for s in slots:
            q_mode_issue = _set_q_mode(s, gen_of[s.id])
            if q_mode_issue is not None:
                plan.issues.append(q_mode_issue)
            if s.qmode is not None:
                q_modes.append(s)
        vset_bus: dict = {}
        for b in ids:
            regs = [s for s in slots if s.bus == b and s.regulating]
            if not regs:
                continue
            big = max(regs, key=lambda s: s.cap)  # seri: urutan model
            vset_bus[b] = big.vset
            if any(abs(s.vset - big.vset) > 1e-9 for s in regs):
                vals = ", ".join(f"{s.name} {fm(s.vset, 3)} pu" for s in regs)
                plan.issues.append(
                    _issue(
                        "caution",
                        "PF19",
                        f"Setpoint tegangan berbeda pada bus {code(b)}",
                        f"{vals}. Dipakai {fm(big.vset, 3)} pu dari {big.name} (kapasitas terbesar).",
                        "bus",
                        b,
                    )
                )
        if opt.distributed_slack and run_ds:
            isl.controls.slack_w, w_issues = _slack_weights(slots, gen_of, kinds)
            plan.issues.extend(w_issues)

        # ---- larik per bus
        n = len(ids)
        pd, qd = np.zeros(n), np.zeros(n)
        pz, qz, pi_, qi = np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n)
        pg = np.zeros(n)
        for d in l_i:
            i = idx[d.bus]
            p = num(d.mw) * gf
            q = load_q(d, gf)
            z, c = load_zip(d)  # bagian impedansi dan arus konstan; sisanya daya konstan (P dan Q dibagi sama)
            pd[i] += p * (1.0 - z - c)
            qd[i] += q * (1.0 - z - c)
            pz[i] += p * z
            qz[i] += q * z
            pi_[i] += p * c
            qi[i] += q * c
            isl.loads.append((d, p, q))
        isl.caps = c_i
        bs = shunt_bs(isl)  # Mvar per tingkat x tingkat aktif tercatat
        for c in c_i:
            if c.ctrl and opt.shunt_control and run_shunt:
                ctrl, issue = _shunt(c, kinds[c.bus] == REF)
                if issue is not None:
                    plan.issues.append(issue)
                else:
                    isl.controls.shunts.append(ctrl)
        for s in slots:
            i = idx[s.bus]
            if kinds[s.bus] == PV and not s.at_slack:
                pg[i] += s.p
            elif kinds[s.bus] == PQ:
                pd[i] -= s.p
                if s.q:
                    qd[i] -= s.q
        kind_arr = np.array([kinds[b] for b in ids])
        base_kv = np.array([float(bm[b].kv) for b in ids])
        vm = np.array([1.0 if kinds[b] == PQ else vset_bus.get(b, opt.vm_setpoint) for b in ids])
        qmin, qmax = np.full(n, -np.inf), np.full(n, np.inf)
        for b in ids:
            if kinds[b] == PV:
                regs = [s for s in slots if s.bus == b and s.regulating]
                qmin[idx[b]] = sum(s.qmin for s in regs)
                qmax[idx[b]] = sum(s.qmax for s in regs)

        # ---- cabang: saluran lalu trafo, urutan sama dengan Network.links()
        f, t, r, x, ratings = [], [], [], [], []
        gb, bb, tap, shift = [], [], [], []
        for l in (e for e in cnet.lines if e.id in line_ids and e.a in idx and e.b in idx):
            zb = float(bm[l.a].kv) ** 2 / opt.base_mva
            scale = l.len / l.ckt / zb
            f.append(idx[l.a])
            t.append(idx[l.b])
            r.append(l.r * scale)
            x.append(l.x * scale)
            gb.append(0.0)
            bb.append(2 * math.pi * f_hz * (float(l.c) if pos(l.c) else 0.0) * 1e-9 * l.len * l.ckt * zb)
            tap.append(1.0)
            shift.append(0.0)
            ratings.append(num(l.rate) * l.ckt if pos(l.rate) else None)
            isl.branches.append(("line", l))
            isl.trafo_meta.append(None)
        for tr in (e for e in cnet.trafos if e.id in trafo_ids and e.a in idx and e.b in idx):
            bf, bt, rr, xx, gg, bbb, nn, sh, hv_is_f = _trafo_branch(tr, bm, opt.base_mva, typ, isl.typicals)
            f.append(idx[bf])
            t.append(idx[bt])
            r.append(rr)
            x.append(xx)
            gb.append(gg)
            bb.append(bbb)
            tap.append(nn)
            shift.append(sh)
            ratings.append(float(tr.mva))
            isl.branches.append(("trafo", tr))
            isl.trafo_meta.append((hv_is_f, tr.tap_pos))
            if tr.oltc and opt.tap_control and run_tap:
                ctrl, issue = _oltc(tr, bm)
                if issue is not None:
                    plan.issues.append(issue)
                else:
                    isl.controls.taps.append(TapCtrl(len(isl.branches) - 1, tr, *ctrl))
        isl.ratings = ratings
        try:
            isl.case = PFCase(
                opt.base_mva, ids, base_kv, kind_arr, pd, qd, np.zeros(n), bs, vm, pg,
                f, t, r, x, bb, tap, shift, gb, qmin, qmax, pz, qz, pi_, qi,
            )
        except CaseError as exc:  # pemeriksaan awal seharusnya sudah menangkap ini; jaga agar tidak menjatuhkan aplikasi
            plan.issues.append(
                _issue("alarm", "PF01", f"Kasus hitung tidak valid: {names}", f"{exc}", "bus", ids[0])
            )
            plan.blocked = True
            continue
        isl.status = "ready"
        plan.islands.append(isl)
    if counts["gen_q"]:
        plan.assumptions = _assumptions(opt, net.growth_factor(year), year, f_hz, typ, counts)
    if q_modes:
        pq_line = "Pembangkit pada bus PQ (mis. PLTS) menginjeksi daya aktif pada faktor daya 1."
        plan.assumptions = [
            line[:-1] + ", kecuali yang bermode Q (di bawah)." if line == pq_line else line for line in plan.assumptions
        ]
        plan.assumptions.append(_q_mode_assumption(q_modes))
    return plan

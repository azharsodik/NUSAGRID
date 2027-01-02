"""Model data jaringan: bus, saluran, trafo, pembangkit, beban, kapasitor.

Satu model, banyak tampilan (skematik, geografik, tabel). Varian adalah filter tahun,
bukan salinan model: elemen berstatus rencana bila COD lebih besar dari tahun varian.
Modul ini tidak bergantung pada Qt.
"""
from __future__ import annotations

import copy
import math
from dataclasses import asdict, dataclass, field, fields
from typing import Iterator, Optional

from ..fmt import clamp, fm
from .constants import (
    BESS_DEFAULTS, BS_MODE_TEXT, BS_MODES, COLL, GROW, KIND_ORDER, OPTIONAL_KINDS, PF_G_DEFAULT, Q_MODE_TEXT, Q_MODES,
    QV_DEFAULTS,
)
from .profiles import Profile, profile_from_row, profile_row


def pos(v) -> bool:
    """True bila v angka berhingga dan lebih besar dari nol (kosong dan NaN dianggap tidak)."""
    return v is not None and isinstance(v, (int, float)) and math.isfinite(v) and v > 0


def num(v) -> float:
    """Nilai angka untuk penjumlahan: kosong dianggap nol."""
    return 0.0 if v is None else float(v)


def growth(year: int) -> float:
    """Faktor pertumbuhan beban terhadap 2026 pada tahun varian (data ilustrasi; tahun di luar tabel dianggap 1,0)."""
    return GROW.get(year, 1.0)


def r_ok(v) -> bool:
    """Resistansi saluran sah: terisi dan tidak negatif (R = 0 dengan X > 0 sah)."""
    return v is not None and isinstance(v, (int, float)) and math.isfinite(v) and v >= 0


def load_q(d, gf: float = 1.0) -> float:
    """Daya reaktif beban (Mvar) pada faktor beban gf: Q tetap bila terisi, selain itu dari faktor daya."""
    q = getattr(d, "q", None)
    if q is not None:
        return float(q) * gf
    return q_mvar(d.mw, d.pf, gf)


def q_mvar(mw, pf, gf: float = 1.0) -> float:
    """Daya reaktif beban dari P dan faktor daya (cos φ dibatasi 0,01 sampai 1)."""
    p = clamp(0.01 if pf is None else pf, 0.01, 1.0)
    return num(mw) * gf * math.tan(math.acos(min(1.0, max(0.01, p))))


def cap_steps(c) -> tuple:
    """(jumlah tingkat, tingkat aktif) kapasitor atau reaktor. Kosong = satu tingkat aktif; `step` kosong = semua
    tingkat aktif; tingkat aktif dijepit ke 0..jumlah."""
    n = max(1, int(c.steps)) if getattr(c, "steps", None) is not None else 1
    s = getattr(c, "step", None)
    return n, n if s is None else max(0, min(n, int(s)))


def cap_mvar(c) -> float:
    """Daya reaktif aktif (Mvar): mvar per tingkat dikali tingkat aktif."""
    return num(c.mvar) * cap_steps(c)[1]


def zip_invalid(d) -> bool:
    """Persentase ZIP beban tidak berlaku: zp atau ip negatif, atau zp + ip lebih dari 100 (toleransi 1e-9)."""
    zp, ip = num(getattr(d, "zp", None)), num(getattr(d, "ip", None))
    return zp < 0 or ip < 0 or zp + ip > 100.0 + 1e-9


def load_zip(d) -> tuple:
    """Bagian impedansi konstan dan arus konstan beban sebagai pecahan (zp/100, ip/100); kosong = 0. Persentase yang
    tidak berlaku (`zip_invalid`) dihitung sebagai daya konstan (0, 0)."""
    if zip_invalid(d):
        return 0.0, 0.0
    return num(getattr(d, "zp", None)) / 100.0, num(getattr(d, "ip", None)) / 100.0


def has_zip(net) -> bool:
    """Ada beban dengan bagian impedansi atau arus konstan (zp atau ip lebih dari 0)."""
    return any(z > 0 or c > 0 for z, c in (load_zip(d) for d in net.loads))


@dataclass
class Bus:
    id: str
    nm: str
    kv: float
    tp: str
    cod: int
    x: float = 0.0  # tata letak pada diagram satu garis
    y: float = 0.0
    w: float = 100.0
    site: str = ""
    lat: Optional[float] = None  # kosong = koordinat belum diketahui (tidak tampil di peta)
    lon: Optional[float] = None
    ib: Optional[float] = None  # kapasitas pemutus (kA); kosong = tidak dibandingkan dengan arus hubung singkat
    ib_peak: Optional[float] = None  # rating puncak/making atau closing-latching crest (kA)
    t_open: Optional[float] = None  # waktu buka minimum atau pisah kontak (s)
    ansi_rating: Optional[str] = None  # dasar rating ANSI: "sym" | "total"


@dataclass
class Line:
    id: str
    a: str
    b: str
    kv: float
    len: Optional[float]
    cond: Optional[str]
    r: Optional[float]
    x: Optional[float]
    rate: Optional[float]
    cod: int
    ckt: int = 1
    ax: Optional[float] = None  # titik jangkar vertikal pada bus a (opsional)
    bx: Optional[float] = None
    # Data tambahan untuk hubung singkat dan aliran daya tak seimbang. Kosong = nilai tipikal atau diabaikan
    # (lihat engine/typical.py); aliran daya seimbang belum memakainya.
    c: Optional[float] = None  # kapasitansi urutan positif (nF/km)
    r0: Optional[float] = None  # resistansi urutan nol (ohm/km)
    x0: Optional[float] = None  # reaktansi urutan nol (ohm/km)
    c0: Optional[float] = None  # kapasitansi urutan nol (nF/km)
    eq: Optional[bool] = None  # impedansi ekuivalen hasil impor (1 km berisi total ohm, tanpa konduktor): R, X, panjang tidak dinilai per km
    route: Optional[tuple] = None  # titik belok rute ((lat, lon), ...) dari GI a ke GI b; tuple tak berubah, kosong = garis lurus

    def __post_init__(self):
        # Daftar apa pun (mis. hasil JSON) menjadi tuple berisi tuple (float, float); kosong menjadi None.
        if self.route is not None:
            pts = tuple((float(p[0]), float(p[1])) for p in self.route)
            self.route = pts or None


@dataclass
class Trafo:
    id: str
    nm: str
    a: str
    b: str
    mva: Optional[float]
    vk: Optional[float]
    cod: int
    ax: Optional[float] = None
    bx: Optional[float] = None
    vkr: Optional[float] = None  # komponen resistif tegangan hubung singkat (%)
    vg: Optional[str] = None  # vector group, mis. YNyn0, YNd11, Dyn5
    vk0: Optional[float] = None  # tegangan hubung singkat urutan nol (%)
    vkr0: Optional[float] = None  # komponen resistif urutan nol (%)
    # Data aliran daya. Kosong = nilai tipikal atau perilaku lama (tanpa tap, tanpa magnetisasi).
    kv_hv: Optional[float] = None  # rating sisi tinggi (kV)
    kv_lv: Optional[float] = None  # rating sisi rendah (kV)
    pfe: Optional[float] = None  # rugi besi (kW)
    i0: Optional[float] = None  # arus magnetisasi (%)
    tap_side: Optional[str] = None  # sisi tap: "hv" atau "lv"
    tap_pos: Optional[float] = None  # posisi tap saat ini
    tap_neutral: Optional[float] = None  # posisi tap netral
    tap_min: Optional[float] = None
    tap_max: Optional[float] = None
    tap_step: Optional[float] = None  # langkah tap (%)
    shift: Optional[float] = None  # geser fasa (derajat)
    # Kontrol tegangan OLTC. Kosong = tap tetap pada posisi tercatat. ctrl_bus harus bus a atau b; kosong = sisi tegangan rendah.
    oltc: Optional[bool] = None
    ctrl_bus: Optional[str] = None
    ctrl_vmin: Optional[float] = None  # pita tegangan bus kendali (pu)
    ctrl_vmax: Optional[float] = None
    # Impedansi pentanahan netral belitan YN (ohm, di sisi tegangan pengenal belitan itu). Kosong = ditanahkan langsung.
    rn_hv: Optional[float] = None
    xn_hv: Optional[float] = None
    rn_lv: Optional[float] = None
    xn_lv: Optional[float] = None


@dataclass
class Gen:
    id: str
    nm: str
    tp: str
    mw: Optional[float]
    cod: int
    ret: Optional[int]
    bus: str
    sn: Optional[float] = None  # daya pengenal (MVA)
    xdss: Optional[float] = None  # reaktansi subtransien X"d (pu, basis daya pengenal); mesin sinkron
    sk: Optional[float] = None  # daya hubung singkat jaringan luar (MVA); hanya jenis impor
    # Data aliran daya. Kosong = nilai bawaan mesin aliran daya.
    p: Optional[float] = None  # daya aktif terjadwal (MW)
    vset: Optional[float] = None  # setpoint tegangan (pu)
    qmin: Optional[float] = None  # batas Q bawah (Mvar)
    qmax: Optional[float] = None  # batas Q atas (Mvar)
    slack_w: Optional[float] = None  # bobot slack terdistribusi; kosong = tidak ikut
    # Data hubung singkat. Kosong = nilai tipikal (engine/typical.py). k_sc, sc_mode, k_q, k2 hanya untuk inverter;
    # xr_g hanya untuk mesin sinkron.
    k_sc: Optional[float] = None  # arus hubung singkat inverter, kali arus pengenal
    sc_mode: Optional[str] = None  # "iec" | "gridcode" (SC_MODES); kosong = iec
    k_q: Optional[float] = None  # faktor arus reaktif grid code
    k2: Optional[float] = None  # faktor arus urutan negatif; kosong = 0
    xr_g: Optional[float] = None  # X/R mesin (X"d/Ra)
    prof: Optional[str] = None  # id profil deret waktu; kosong = bawaan jenis (core/profiles.assigned)
    # BESS di deret waktu (hanya tp "bess"). Kosong = nilai bawaan (constants.BESS_DEFAULTS) atau tidak dipakai.
    e_mwh: Optional[float] = None  # kapasitas energi; kosong = BESS_HOURS_TYPICAL x mw
    eff: Optional[float] = None  # efisiensi bolak-balik
    soc_min: Optional[float] = None
    soc_max: Optional[float] = None
    soc0: Optional[float] = None  # SOC awal periode
    bs_mode: Optional[str] = None  # "jadwal" | "pangkas" (BS_MODES); kosong = BESS seperti tahap 1
    ps_target: Optional[float] = None  # target pangkas puncak (MW)
    ps_branch: Optional[str] = None  # kunci cabang target, mis. "line:L-01"; kosong = beban pulau
    vf_target: Optional[float] = None  # target isi lembah (MW); kosong = ps_target
    # Mode Q (hanya PLTS/PLTB). Kosong = Q nol di bus PQ.
    q_mode: Optional[str] = None  # "pf" | "qv" (Q_MODES)
    pf_g: Optional[float] = None  # faktor daya tetap bertanda: + memberi Q, - menyerap Q
    qv_v1: Optional[float] = None  # titik kurva Q(V) (pu)
    qv_v2: Optional[float] = None
    qv_q: Optional[float] = None  # Q maksimum kurva, pecahan kapasitas
    # Biaya pembangkit untuk OPF: biaya/jam = c2 P² + c1 P + c0 (mata uang `Network.currency`). Kosong = tipikal per
    # jenis (engine/typical.gen_cost). pmin = P minimum saat menyala (MW); kosong = 0.
    c0: Optional[float] = None
    c1: Optional[float] = None
    c2: Optional[float] = None
    pmin: Optional[float] = None
    ramp: Optional[float] = None  # %/menit dari mw; kosong = tipikal per jenis (engine/typical.ramp_limit)


@dataclass
class Load:
    id: str
    nm: str
    bus: str
    mw: Optional[float]
    pf: Optional[float]
    # Pembagian daya per fasa (persen dari total). Ketiganya kosong = seimbang (1/3 tiap fasa).
    pa: Optional[float] = None
    pb: Optional[float] = None
    pc: Optional[float] = None
    q: Optional[float] = None  # Q tetap (Mvar); bila terisi menggantikan Q dari faktor daya dan ikut faktor beban yang sama
    # Model beban ZIP (persen dari P dan Q): impedansi konstan dan arus konstan; sisanya daya konstan. Kosong = daya konstan.
    zp: Optional[float] = None
    ip: Optional[float] = None
    prof: Optional[str] = None  # id profil deret waktu; kosong = bawaan model atau tipikal


@dataclass
class Cap:
    id: str
    nm: str
    bus: str
    mvar: Optional[float]  # Mvar per tingkat (negatif = reaktor)
    cod: int
    steps: Optional[int] = None  # jumlah tingkat; kosong = satu tingkat
    step: Optional[int] = None  # tingkat aktif; kosong = semua tingkat aktif
    ctrl: Optional[bool] = None  # tingkat dikendalikan otomatis
    ctrl_vmin: Optional[float] = None  # pita tegangan bus sendiri (pu)
    ctrl_vmax: Optional[float] = None


@dataclass
class Trafo3:
    """Trafo tiga belitan. Rating tegangan belitan sama dengan kV bus di ujungnya; tap tetap di sisi HV (tanpa OLTC).
    Pasangan vk/vkr (%): hm = HV-MV, hl = HV-LV, ml = MV-LV."""

    id: str
    nm: str
    hv: str
    mv: str
    lv: str
    mva_hv: Optional[float]
    mva_mv: Optional[float]
    mva_lv: Optional[float]
    vk_hm: Optional[float]
    vk_hl: Optional[float]
    vk_ml: Optional[float]
    cod: int
    vkr_hm: Optional[float] = None
    vkr_hl: Optional[float] = None
    vkr_ml: Optional[float] = None
    vg: Optional[str] = None  # vector group; hanya untuk urutan nol
    shift_mv: Optional[float] = None  # geser fasa belitan MV dan LV (derajat); kosong = 0
    shift_lv: Optional[float] = None
    tap_pos: Optional[float] = None
    tap_neutral: Optional[float] = None
    tap_min: Optional[float] = None
    tap_max: Optional[float] = None
    tap_step: Optional[float] = None  # langkah tap (%)
    # Urutan nol per pasangan (%). Kosong = sama dengan urutan positif (nilai tipikal).
    vk0_hm: Optional[float] = None
    vk0_hl: Optional[float] = None
    vk0_ml: Optional[float] = None
    vkr0_hm: Optional[float] = None
    vkr0_hl: Optional[float] = None
    vkr0_ml: Optional[float] = None
    # Impedansi pentanahan netral belitan YN (ohm, di sisi belitan itu). Kosong = ditanahkan langsung.
    rn_hv: Optional[float] = None
    xn_hv: Optional[float] = None
    rn_mv: Optional[float] = None
    xn_mv: Optional[float] = None
    rn_lv: Optional[float] = None
    xn_lv: Optional[float] = None


@dataclass
class Switch:
    """Saklar/PMT. et "bb": bus-bus, b = id bus. et "bc": bus-cabang, b = id saluran atau trafo dua belitan dan a = bus
    di salah satu ujungnya."""

    id: str
    nm: str
    a: str
    b: str
    et: str
    closed: bool
    cod: int


# impedansi pentanahan netral (trafo dan trafo tiga belitan); tidak boleh negatif
NEUTRAL_KEYS = ("rn_hv", "xn_hv", "rn_mv", "xn_mv", "rn_lv", "xn_lv")


# data pemutus pada bus: angka yang tidak boleh negatif, dan pilihan dasar rating ANSI
BREAKER_KEYS = ("ib", "ib_peak", "t_open")
ANSI_RATING_TEXT = {"sym": "Simetris", "total": "Total"}  # nilai model -> teks panel
ANSI_RATINGS = tuple(ANSI_RATING_TEXT)


# mode hubung singkat inverter: nilai model -> teks panel
SC_MODE_TEXT = {"iec": "IEC 60909 sumber arus", "gridcode": "Arus reaktif sesuai grid code"}
SC_MODES = tuple(SC_MODE_TEXT)
# data hubung singkat pembangkit (tahap 3)
GEN_SC_KEYS = ("k_sc", "sc_mode", "k_q", "k2", "xr_g")


# data BESS dan mode Q pembangkit (deret waktu tahap 3): kunci angka -> nama isian pada pesan galat
GEN_T3_NUMBERS = {
    "e_mwh": "Energi (MWh)", "eff": "Efisiensi", "soc_min": "SOC min", "soc_max": "SOC maks", "soc0": "SOC awal",
    "ps_target": "Target puncak", "vf_target": "Target lembah", "pf_g": "Faktor daya", "qv_v1": "Q(V) V1",
    "qv_v2": "Q(V) V2", "qv_q": "Q(V) Qmaks",
}
_T3_NUM = tuple(GEN_T3_NUMBERS)
# urutan kolom: kunci angka di atas dengan kunci mode dan teks di antaranya
GEN_T3_KEYS = (*_T3_NUM[:5], "bs_mode", _T3_NUM[5], "ps_branch", _T3_NUM[6], "q_mode", *_T3_NUM[7:])


def _gen_data_fault(g) -> Optional[tuple]:
    """(pesan, kunci isian penyebabnya) untuk aturan data BESS atau mode Q pertama yang dilanggar, atau None. Aturan
    pasangan menyebut isian yang terisi saja (yang kosong memakai nilai bawaan dan tidak dapat dikosongkan)."""
    def filled(*keys):
        return tuple(k for k in keys if getattr(g, k) is not None)

    for key, name in GEN_T3_NUMBERS.items():
        v = getattr(g, key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)):
            return f"{name} harus berupa angka.", (key,)
    for key, name, texts, modes in (
        ("bs_mode", "Strategi BESS", BS_MODE_TEXT, BS_MODES), ("q_mode", "Mode Q", Q_MODE_TEXT, Q_MODES),
    ):
        v = getattr(g, key)
        if v is not None and v not in modes:
            return f"{name} '{v}' tidak dikenal (pilihan: {', '.join(texts)}).", (key,)
    d = {**BESS_DEFAULTS, **QV_DEFAULTS, "pf_g": PF_G_DEFAULT}
    val = {k: d[k] if getattr(g, k) is None else getattr(g, k) for k in d}
    if g.e_mwh is not None and not g.e_mwh > 0:
        return "Energi (MWh) harus lebih besar dari nol.", ("e_mwh",)
    if not 0 < val["eff"] <= 1:
        return "Efisiensi harus lebih dari 0 dan paling besar 1.", ("eff",)
    lo, hi = val["soc_min"], val["soc_max"]
    if not 0 <= lo < hi <= 1:
        why = f"SOC min ({fm(lo, 2)}) dan SOC maks ({fm(hi, 2)}) harus memenuhi 0 ≤ min < maks ≤ 1."
        return why, filled("soc_min", "soc_max")
    if g.soc0 is not None and not lo <= g.soc0 <= hi:
        why = f"SOC awal ({fm(g.soc0, 2)}) harus di antara SOC min ({fm(lo, 2)}) dan SOC maks ({fm(hi, 2)})."
        return why, ("soc0",)
    if not 0 < abs(val["pf_g"]) <= 1:
        return "Faktor daya harus bukan nol dan berada di antara -1 dan 1.", ("pf_g",)
    if not val["qv_v1"] < val["qv_v2"]:
        why = f"Q(V) V1 ({fm(val['qv_v1'], 3)}) harus lebih kecil dari V2 ({fm(val['qv_v2'], 3)})."
        return why, filled("qv_v1", "qv_v2")
    if val["qv_q"] < 0:
        return "Q(V) Qmaks tidak boleh negatif.", ("qv_q",)
    if g.ps_target is not None and g.vf_target is not None and g.vf_target > g.ps_target:
        why = (f"Target lembah ({fm(g.vf_target, 2)}) tidak boleh lebih besar dari Target puncak "
               f"({fm(g.ps_target, 2)}).")
        return why, ("vf_target",)
    return None


def gen_data_error(g) -> Optional[str]:
    """Pesan untuk data BESS atau mode Q yang tidak sah, atau None. Isian kosong dinilai dengan nilai bawaannya,
    kecuali SOC awal: hanya yang diisi yang harus berada di antara SOC min dan SOC maks."""
    fault = _gen_data_fault(g)
    return fault[0] if fault else None


def gen_data_bad_keys(g) -> tuple:
    """Kunci isian penyebab pesan `gen_data_error(g)`; kosong bila sah."""
    fault = _gen_data_fault(g)
    return fault[1] if fault else ()


# biaya pembangkit, P minimum, dan laju naik/turun (OPF)
GEN_OPF_KEYS = ("c0", "c1", "c2", "pmin", "ramp")

# vector group yang dimodelkan mesin native (tanpa angka jam): trafo dua belitan (engine/fault_case._VG2) dan trafo
# tiga belitan (setiap belitan YN, Y, atau D; engine/pp_net._VG3)
VECTOR_GROUPS = ("YNyn", "YNd", "Dyn", "YNy", "Yyn", "Yy", "Yd", "Dy", "Dd")
VECTOR_GROUPS3 = tuple(h + m + l for h in ("YN", "Y", "D") for m in ("yn", "y", "d") for l in ("yn", "y", "d"))
# isian hubung singkat yang kosong sah; bila terisi harus > 0 (selain itu mesin memakai nilai tipikal)
SC_POSITIVE_KEYS = ("x0", "vk0", "vk0_hm", "vk0_hl", "vk0_ml", "sn", "xdss", "sk", "k_sc", "xr_g")
# idem, tetapi nol sah
SC_NONNEGATIVE_KEYS = ("r0", "c0", "vkr0", "vkr0_hm", "vkr0_hl", "vkr0_ml", "k_q", "k2")


# Kunci opsional yang tidak ditulis ke kamus bila kosong, supaya model tanpa data tambahan
# menghasilkan kamus (dan sidik model) yang sama dengan versi sebelumnya.
OPTIONAL_KEYS = (
    "ax", "bx", "route",
    "ib", "ib_peak", "t_open", "ansi_rating",
    "c", "r0", "x0", "c0",
    "vkr", "vg", "vk0", "vkr0",
    "sn", "xdss", "sk",
    "pa", "pb", "pc", "q", "eq",
    "kv_hv", "kv_lv", "pfe", "i0", "tap_side", "tap_pos", "tap_neutral", "tap_min", "tap_max", "tap_step", "shift",
    "p", "vset", "qmin", "qmax",
    "oltc", "ctrl_bus", "ctrl_vmin", "ctrl_vmax",
    "slack_w",
    *GEN_SC_KEYS,
    "zp", "ip",
    "steps", "step", "ctrl",
    "vkr_hm", "vkr_hl", "vkr_ml", "shift_mv", "shift_lv",
    "vk0_hm", "vk0_hl", "vk0_ml", "vkr0_hm", "vkr0_hl", "vkr0_ml",
    *NEUTRAL_KEYS,
    "prof",
    *GEN_T3_KEYS,
    *GEN_OPF_KEYS,
)
KIND_CLASS = {
    "bus": Bus, "line": Line, "trafo": Trafo, "trafo3": Trafo3, "gen": Gen, "load": Load, "cap": Cap, "switch": Switch,
}


def in_service(e, year: int) -> bool:
    """Elemen beroperasi pada tahun varian: COD tercapai dan belum pensiun."""
    ret = getattr(e, "ret", None)
    return e.cod <= year and (ret is None or year < ret)


@dataclass
class Network:
    buses: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    trafos: list = field(default_factory=list)
    gens: list = field(default_factory=list)
    loads: list = field(default_factory=list)
    caps: list = field(default_factory=list)
    f_hz: float = 50.0  # frekuensi sistem (Hz); hanya ditulis ke kamus bila bukan 50
    ignored: tuple = ()  # kunci temuan yang diabaikan pengguna; hanya ditulis ke kamus bila tidak kosong
    growth: Optional[dict] = None  # {tahun: faktor pertumbuhan beban}; None = tabel GROW. Hanya ditulis ke kamus bila bukan None
    # Elemen topologi (tahap 4); hanya ditulis ke kamus bila tidak kosong. Diletakkan di akhir supaya konstruktor
    # posisional lama (buses, lines, trafos, gens, loads, caps) tetap berlaku.
    trafo3s: list = field(default_factory=list)
    switches: list = field(default_factory=list)
    # Deret waktu; hanya ditulis ke kamus bila terisi
    profiles: Optional[dict] = None  # {id: Profile}; Profile tak berubah, jadi salinan cukup menyalin kamusnya
    load_prof: Optional[str] = None  # id profil untuk beban tanpa profil sendiri
    currency: str = "USD"  # label mata uang biaya (tanpa konversi); hanya ditulis ke kamus bila bukan "USD"

    def growth_factor(self, year: int) -> float:
        """Faktor pertumbuhan beban pada tahun varian; tahun di luar tabel dianggap 1,0."""
        table = GROW if self.growth is None else self.growth
        return float(table.get(year, 1.0))

    # akses
    def collection(self, kind: str) -> list:
        return getattr(self, COLL[kind])

    def get(self, kind: str, ident: str):
        for e in self.collection(kind):
            if e.id == ident:
                return e
        return None

    def bus(self, ident: str) -> Optional[Bus]:
        return self.get("bus", ident)

    def bus_map(self) -> dict:
        return {b.id: b for b in self.buses}

    def all_elements(self) -> Iterator[tuple]:
        for k in KIND_ORDER:
            for e in self.collection(k):
                yield k, e

    def links(self) -> list:
        """Saluran dan trafo sebagai pasangan (jenis, elemen), urutan sama dengan prototipe."""
        return [("line", e) for e in self.lines] + [("trafo", e) for e in self.trafos]

    def connections_of(self, bus_id: str) -> int:
        """Jumlah saluran, trafo, belitan trafo tiga belitan, dan saklar yang menyentuh bus."""
        n = sum(1 for l in self.lines if l.a == bus_id or l.b == bus_id)
        n += sum(1 for t in self.trafos if t.a == bus_id or t.b == bus_id)
        n += sum((t.hv, t.mv, t.lv).count(bus_id) for t in self.trafo3s)
        return n + sum(1 for s in self.switches if s.a == bus_id or (s.et == "bb" and s.b == bus_id))

    # salinan dan serialisasi
    def clone(self) -> "Network":
        """Salinan terpisah sepenuhnya. Field elemen semuanya bernilai tunggal (dijaga tes), sehingga salinan dangkal
        per elemen sama dengan deepcopy tetapi sekitar 6 kali lebih cepat pada model 2.000 bus."""
        c = copy.copy(self)
        for k in KIND_ORDER:
            setattr(c, COLL[k], [copy.copy(e) for e in self.collection(k)])
        c.growth = dict(self.growth) if self.growth is not None else None
        c.profiles = dict(self.profiles) if self.profiles is not None else None
        c._owned = set()
        return c

    def fork(self) -> "Network":
        """Salinan kerja untuk satu perintah Document (salin-saat-ubah): daftar elemen dan tabel pertumbuhan disalin,
        objek elemen dipakai bersama dengan aslinya dan dengan riwayat undo. Mengubah elemen salinan harus lewat `own`
        atau `own_all`, yang menyalin elemen itu lebih dulu; menambah, menghapus, dan mengganti elemen dalam daftar
        aman. Riwayat 40 langkah model 2.000 bus dengan salinan per elemen berisi ~240.000 objek yang ikut ditelusuri
        setiap gc generasi 2; dengan elemen bersama hanya elemen yang benar-benar diubah yang bertambah."""
        c = copy.copy(self)
        for k in KIND_ORDER:
            setattr(c, COLL[k], list(self.collection(k)))
        c.growth = dict(self.growth) if self.growth is not None else None
        c.profiles = dict(self.profiles) if self.profiles is not None else None
        c._owned = set()  # id() elemen yang sudah disalin oleh salinan ini (bukan field: tidak ikut kamus dan ==)
        return c

    def _take(self, e):
        owned = self.__dict__.setdefault("_owned", set())
        if id(e) in owned:
            return e
        e = copy.copy(e)
        owned.add(id(e))
        return e

    def own(self, kind: str, ident: str):
        """Elemen `ident` yang boleh diubah di salinan ini: disalin dangkal dan menggantikan elemen bersama di
        daftarnya (field elemen bernilai tunggal, dijaga tes). Memanggil lagi untuk elemen yang sama mengembalikan
        salinan yang sama. None bila tidak ada."""
        col = self.collection(kind)
        for i, e in enumerate(col):
            if e.id == ident:
                col[i] = self._take(e)
                return col[i]
        return None

    def own_all(self, kind: str) -> list:
        """Semua elemen satu jenis disalin sehingga boleh diubah (untuk perubahan massal seperti tata letak)."""
        col = [self._take(e) for e in self.collection(kind)]
        setattr(self, COLL[kind], col)
        return col

    def to_dict(self, profiles: bool = True) -> dict:
        """Kamus siap JSON. Titik jangkar opsional (ax, bx) dihilangkan bila kosong. `profiles=False`: tanpa kunci
        "profiles" (sidik model menyisipkan JSON profil yang disimpan, `core.profiles.canonical`)."""

        def row(e) -> dict:
            d = asdict(e)
            for key in OPTIONAL_KEYS:
                if key in d and d[key] is None:
                    del d[key]
            return d

        d = {COLL[k]: [row(e) for e in self.collection(k)] for k in KIND_ORDER if k not in OPTIONAL_KINDS or self.collection(k)}
        if self.f_hz != 50.0:
            d["f_hz"] = self.f_hz
        if self.currency != "USD":
            d["currency"] = self.currency
        if self.ignored:
            d["ignored"] = list(self.ignored)
        if self.growth is not None:
            d["growth"] = {str(y): f for y, f in self.growth.items()}
        if self.profiles and profiles:  # kosong sama dengan tidak ada: sidik model tidak berubah
            d["profiles"] = {pid: profile_row(p) for pid, p in self.profiles.items()}
        if self.load_prof is not None:
            d["load_prof"] = self.load_prof
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Network":
        n = cls()
        if d.get("f_hz") is not None:
            n.f_hz = float(d["f_hz"])
        n.currency = str(d.get("currency") or "USD")
        n.ignored = tuple(d.get("ignored") or ())
        if d.get("growth") is not None:
            n.growth = {int(y): float(f) for y, f in d["growth"].items()}
        if d.get("profiles") is not None:
            n.profiles = {pid: profile_from_row(pid, r) for pid, r in d["profiles"].items()}
        n.load_prof = d.get("load_prof")
        for k in KIND_ORDER:
            klass = KIND_CLASS[k]
            names = {f.name for f in fields(klass)}
            for row in d.get(COLL[k], []):
                n.collection(k).append(klass(**{key: val for key, val in row.items() if key in names}))
        for g in n.gens:
            why = gen_data_error(g)
            if why:
                raise ValueError(f"Pembangkit {g.id}: {why}")
        return n

    def counts(self) -> dict:
        return {k: len(self.collection(k)) for k in KIND_ORDER}


def next_id(prefix: str, items: list, pad: bool = True) -> str:
    """ID berikutnya dengan awalan, mis. 'L-' -> 'L-09' (pad=True) atau 'n' -> 'n4' (pad=False).

    Mengikuti nextId prototipe: angka terbesar pada ID yang ada ditambah satu, dan dijamin unik. Awalan dilepas dulu,
    supaya angka di dalam awalan (mis. 'T3-') tidak ikut terbaca.
    """
    m = 0
    for e in items:
        s = str(e.id)
        digits = "".join(ch for ch in (s[len(prefix):] if s.startswith(prefix) else s) if ch.isdigit())
        if digits:
            m = max(m, int(digits))
    taken = {e.id for e in items}
    n = m + 1
    while True:
        cand = prefix + ("0" if pad and n < 10 else "") + str(n)
        if cand not in taken:
            return cand
        n += 1

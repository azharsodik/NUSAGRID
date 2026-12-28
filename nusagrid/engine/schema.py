"""Struktur data mesin hitung: kasus netral untuk solver, opsi studi, dan hasil terstruktur.

Modul ini tidak bergantung pada Qt maupun pada model Network. Solver hanya mengenal `PFCase`
(larik angka per bus dan per cabang), sehingga mesin dapat dijalankan dari antarmuka, skrip, atau
tes, dan dapat diganti dengan mesin lain lewat adapter (prinsip Engine Independence pada Blueprint).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

# Kode tipe bus (sama dengan MATPOWER dan pandapower).
REF, PV, PQ = 3, 2, 1
KIND_TEXT = {REF: "Slack", PV: "PV", PQ: "PQ"}


class CaseError(ValueError):
    """Kasus hitung tidak valid: dimensi tidak cocok, tanpa referensi, atau nilai tidak berhingga."""


class EngineError(RuntimeError):
    """Mesin yang diminta tidak tersedia atau gagal dijalankan."""


# ------------------------------------------------------------------ masukan solver
@dataclass
class PFCase:
    """Satu pulau jaringan siap dihitung. Daya dalam MW dan Mvar, impedansi cabang dalam per-unit.

    Per bus (panjang n):
      kind   REF, PV, atau PQ. Tepat satu REF.
      pd, qd beban bersih di bus (beban dikurangi injeksi tetap pembangkit pada bus PQ), MW dan Mvar.
      gs, bs shunt pada tegangan 1 pu, MW dan Mvar (kapasitor bernilai positif).
      vm_set setpoint tegangan bus REF dan PV; untuk bus PQ nilai awal iterasi.
      pg     daya aktif terjadwal pembangkit pada bus PV (diabaikan pada REF dan PQ), MW.
      pz, qz, pi, qi bagian beban berimpedansi konstan (pz, qz) dan berarus konstan (pi, qi) pada tegangan 1 pu,
             MW dan Mvar; pd dan qd hanya bagian daya konstan. Bawaan nol. Beban pada |V| = v:
             pd + pz v^2 + pi v (lihat `load_at`).
      qmin, qmax batas Q pembangkit di bus, Mvar; -inf dan +inf berarti tanpa batas (bawaan).
    qv     PLTS/PLTB bermode Q(V) di bus PQ yang diselesaikan di dalam Newton native: (bus, v1, v2, qmax), larik
           sejajar per pembangkit (indeks bus, titik kurva pu, Q maksimum Mvar). Injeksi Q bus = jumlah kurva
           `gen_q.qv_curve` pada |V| bus itu; `qd` tidak memuat Q pembangkit itu. None (bawaan) = tanpa Q(V).
    Per cabang (panjang nbr): f dan t (indeks bus), r, x, b (pengisian total), tap, shift (derajat),
    g (konduktansi shunt total, pu; bawaan nol).
    """

    base_mva: float
    bus_ids: list
    base_kv: np.ndarray
    kind: np.ndarray
    pd: np.ndarray
    qd: np.ndarray
    gs: np.ndarray
    bs: np.ndarray
    vm_set: np.ndarray
    pg: np.ndarray
    f: np.ndarray
    t: np.ndarray
    r: np.ndarray
    x: np.ndarray
    b: np.ndarray
    tap: np.ndarray
    shift: np.ndarray
    g: np.ndarray = field(default=None)
    qmin: np.ndarray = field(default=None)
    qmax: np.ndarray = field(default=None)
    pz: np.ndarray = field(default=None)
    qz: np.ndarray = field(default=None)
    pi: np.ndarray = field(default=None)
    qi: np.ndarray = field(default=None)
    qv: Optional[tuple] = None

    _BUS = ("base_kv", "pd", "qd", "gs", "bs", "vm_set", "pg")
    _BRANCH = ("r", "x", "b", "tap", "shift", "g")
    _QLIM = ("qmin", "qmax")
    _ZIP = ("pz", "qz", "pi", "qi")

    def __post_init__(self) -> None:
        self.bus_ids = list(self.bus_ids)
        self.kind = np.asarray(self.kind, dtype=int)
        self.f = np.asarray(self.f, dtype=int)
        self.t = np.asarray(self.t, dtype=int)
        if self.g is None:
            self.g = np.zeros(len(self.f))
        if self.qmin is None:
            self.qmin = np.full(len(self.bus_ids), -np.inf)
        if self.qmax is None:
            self.qmax = np.full(len(self.bus_ids), np.inf)
        for name in self._ZIP:
            if getattr(self, name) is None:
                setattr(self, name, np.zeros(len(self.bus_ids)))
        for name in self._BUS + self._BRANCH + self._QLIM + self._ZIP:
            setattr(self, name, np.asarray(getattr(self, name), dtype=float))
        if self.qv is not None:
            bus, v1, v2, qmax = self.qv
            self.qv = (np.asarray(bus, dtype=int),) + tuple(np.asarray(x, dtype=float) for x in (v1, v2, qmax))
        self.check()

    @property
    def n(self) -> int:
        return len(self.bus_ids)

    @property
    def nbr(self) -> int:
        return len(self.f)

    def check(self) -> None:
        n, m = self.n, self.nbr
        if n < 1:
            raise CaseError("Kasus tanpa bus.")
        if not (np.isfinite(self.base_mva) and self.base_mva > 0):
            raise CaseError("Basis daya harus berupa angka positif.")
        for name in ("kind",) + self._BUS + self._QLIM + self._ZIP:
            if getattr(self, name).shape != (n,):
                raise CaseError(f"Larik {name} harus memiliki {n} elemen (satu per bus).")
        for name in ("f", "t") + self._BRANCH:
            if getattr(self, name).shape != (m,):
                raise CaseError(f"Larik {name} harus memiliki {m} elemen (satu per cabang).")
        for name in self._BUS + self._BRANCH + self._ZIP:
            if not np.all(np.isfinite(getattr(self, name))):
                raise CaseError(f"Larik {name} memuat nilai yang bukan angka berhingga.")
        if np.any(np.isnan(self.qmin)) or np.any(np.isnan(self.qmax)):
            raise CaseError("Batas Q memuat nilai yang bukan angka.")
        if np.any(self.qmin > self.qmax):
            raise CaseError("Batas Q bawah melebihi batas atas.")
        if self.qv is not None:
            bus, v1, v2, qmax = self.qv
            if not (bus.ndim == 1 and v1.shape == v2.shape == qmax.shape == bus.shape):
                raise CaseError("Larik Q(V) harus sejajar (satu per pembangkit).")
            if len(bus) and (bus.min() < 0 or bus.max() >= n):
                raise CaseError("Indeks bus Q(V) berada di luar daftar bus.")
            if not (np.all(np.isfinite(v1)) and np.all(np.isfinite(v2)) and np.all(np.isfinite(qmax))):
                raise CaseError("Data Q(V) memuat nilai yang bukan angka berhingga.")
            if np.any(v2 <= v1):
                raise CaseError("Titik Q(V) V1 harus lebih kecil dari V2.")
        if not np.all(np.isin(self.kind, (REF, PV, PQ))):
            raise CaseError("Tipe bus harus REF, PV, atau PQ.")
        if int(np.sum(self.kind == REF)) != 1:
            raise CaseError("Setiap kasus harus memiliki tepat satu bus referensi (slack).")
        if m:
            if self.f.min() < 0 or self.t.min() < 0 or self.f.max() >= n or self.t.max() >= n:
                raise CaseError("Indeks bus cabang berada di luar daftar bus.")
            if np.any(self.f == self.t):
                raise CaseError("Ada cabang yang menghubungkan bus ke dirinya sendiri.")
            if np.any((self.r == 0) & (self.x == 0)):
                raise CaseError("Ada cabang dengan impedansi nol.")
            if np.any(self.tap <= 0):
                raise CaseError("Rasio tap harus positif.")
        if np.any(self.vm_set <= 0):
            raise CaseError("Tegangan bus harus positif.")


def load_at(case: PFCase, vm: np.ndarray) -> np.ndarray:
    """Beban kompleks per bus (MW + j Mvar) pada besar tegangan `vm` (pu): daya konstan, impedansi konstan (v^2),
    dan arus konstan (v)."""
    vm = np.asarray(vm, dtype=float)
    return (case.pd + case.pz * vm**2 + case.pi * vm) + 1j * (case.qd + case.qz * vm**2 + case.qi * vm)


@dataclass
class ControlState:
    """Keadaan akhir kontrol otomatis yang dijalankan mesin pada satu pulau.

    taps     indeks cabang trafo (urutan `IslandPlan.branches`) -> posisi tap akhir.
    steps    id shunt -> tingkat aktif akhir.
    gen_p    id pembangkit -> P akhir (MW) setelah slack terdistribusi.
    at_limit [(jenis elemen, id, teks)]: kontrol yang mentok di batas sementara pita tegangan tidak tercapai (PF17).
    skipped  [(jenis elemen, id, teks)]: kontrol yang diminta tetapi tidak dapat dijalankan mesin, sehingga elemennya
             dihitung pada posisi tercatat (PF21).
    """

    taps: dict = field(default_factory=dict)
    steps: dict = field(default_factory=dict)
    gen_p: dict = field(default_factory=dict)
    at_limit: list = field(default_factory=list)
    skipped: list = field(default_factory=list)


@dataclass
class RawSolution:
    """Keluaran mentah sebuah solver: tegangan kompleks per bus dan keterangan konvergensi."""

    converged: bool
    v: np.ndarray  # tegangan kompleks (pu) urutan bus pada kasus
    iterations: int
    residual: float  # galat daya maksimum (pu) pada iterasi terakhir
    log: list = field(default_factory=list)
    suspect: Optional[int] = None  # indeks bus dengan galat terbesar bila tidak konvergen
    message: str = ""
    limited: dict = field(default_factory=dict)  # indeks bus -> "max"/"min": bus PV yang dihitung sebagai PQ karena batas Q
    # indeks bus yang masih melewati batas Q (atau masih ditahan padahal harus kembali PV) ketika putaran pengalihan habis
    q_unsettled: list = field(default_factory=list)
    crosscheck: Optional[dict] = None  # {"dv_pu", "dva_deg", "bus", "ok", "engine"}: perbandingan dengan mesin kedua
    # (Ybus, Yf, Yt) kasus yang sudah dibangun solver, dipakai ulang oleh cek silang dan pascaproses. Batas Q hanya
    # mengubah tipe bus dan injeksi, bukan cabang atau shunt, jadi matriks ini juga berlaku untuk kasus akhir.
    admittance: Optional[tuple] = field(default=None, repr=False, compare=False)
    state: Optional[ControlState] = None  # keadaan kontrol akhir; None = tanpa kontrol otomatis
    # kasus terkendali (tap, tingkat shunt, dan P akhir) sebelum batas Q; None = kasus pulau (`IslandPlan.case`)
    case: Optional[PFCase] = field(default=None, repr=False, compare=False)


# ------------------------------------------------------------------ opsi studi
# Faktor ketersediaan saat beban puncak per jenis pembangkit. Nilai ilustrasi yang sama dengan
# rancangan workspace Analysis (AVAIL pada alogic.js); dapat diubah pengguna.
AVAIL_DEFAULT = {
    "coal": 0.90,
    "gas": 0.90,
    "diesel": 0.85,
    "hydro": 0.80,
    "bio": 0.85,
    "solar": 0.60,
    "wind": 0.35,
    "bess": 0.0,
    "import": 1.0,
    "other": 1.0,
}


@dataclass
class Limits:
    """Batas penilaian hasil. Nilai bawaan mengikuti rancangan workspace Analysis (stV dan stL)."""

    v_caution_low: float = 0.95
    v_caution_high: float = 1.05
    v_alarm_low: float = 0.90
    v_alarm_high: float = 1.10
    load_caution: float = 80.0  # persen rating
    load_alarm: float = 100.0


# Asumsi studi selain aliran daya seimbang bila model memuat beban ZIP (Keputusan 5).
ZIP_CONSTANT_NOTE = "Model beban ZIP hanya berlaku pada aliran daya seimbang; di sini beban ZIP dihitung sebagai daya konstan."


@dataclass
class PowerFlowOptions:
    """Opsi studi aliran daya. Semua nilai tercatat pada metadata hasil agar studi dapat diulang."""

    level: float = 1.0  # tingkat beban terhadap beban puncak (1,0 = 100 %)
    base_mva: float = 100.0
    vm_setpoint: float = 1.01  # tegangan bus slack dan PV (pu)
    availability: dict = field(default_factory=lambda: dict(AVAIL_DEFAULT))
    dispatch: Optional[dict] = None  # {id pembangkit: MW} menimpa pembagian pro rata
    tolerance: float = 1e-8  # galat daya maksimum, per-unit
    max_iter: int = 30
    limits: Limits = field(default_factory=Limits)
    enforce_q_limits: bool = True  # berlakukan batas daya reaktif pembangkit (bila mesin mendukung)
    crosscheck: bool = True  # bandingkan hasil dengan mesin kedua
    engine: Optional[str] = None  # mesin hitung; None = pandapower bila tersedia
    # kontrol otomatis (hanya mesin pandapower): tap OLTC, shunt bertingkat terkendali, slack terdistribusi
    tap_control: bool = True
    shunt_control: bool = True
    distributed_slack: bool = False


# ------------------------------------------------------------------ hasil
@dataclass
class BusResult:
    id: str
    name: str
    kv: float
    island: int
    kind: str  # jenis yang dipakai perhitungan: Slack, PV, PQ
    vm_pu: float
    va_deg: float
    vm_kv: float
    p_gen_mw: float
    q_gen_mvar: float
    p_load_mw: float
    q_load_mvar: float
    status: str  # ok | caution | alarm


@dataclass
class BranchResult:
    kind: str  # line | trafo
    id: str
    a: str
    b: str
    p_from_mw: float
    q_from_mvar: float
    p_to_mw: float
    q_to_mvar: float
    s_max_mva: float
    rating_mva: Optional[float]
    loading_pct: Optional[float]
    loss_mw: float
    loss_mvar: float
    status: str
    tap_pos: Optional[float] = None  # posisi tap efektif trafo (tap_pos, lalu tap_neutral); saluran selalu None


@dataclass
class GenResult:
    id: str
    bus: str
    p_mw: float
    q_mvar: float
    cap_mw: float
    avail_mw: float
    slack: bool  # berada pada bus slack: dayanya mengikuti kebutuhan pulau
    q_min: float = -math.inf  # batas daya reaktif (Mvar), dari data atau nilai tipikal
    q_max: float = math.inf
    at_q_limit: str = ""  # "max", "min", atau "" bila Q di dalam batas
    vset: Optional[float] = None  # setpoint tegangan (pu) bila pembangkit mengatur tegangan


@dataclass
class ShuntResult:
    """Shunt bertingkat pada tegangan hasil: Q = Mvar per tingkat x tingkat aktif x V^2 (positif = kapasitor)."""

    id: str
    bus: str
    q_mvar: float
    step: int  # tingkat aktif akhir (hasil kontrol bila dijalankan, selain itu tercatat)
    steps: int  # jumlah tingkat


@dataclass
class IslandResult:
    index: int
    bus_ids: list
    slack: Optional[str]
    status: str  # solved | not_converged | no_slack | no_generation
    converged: bool = False
    iterations: int = 0
    residual_pu: float = 0.0
    solver_log: list = field(default_factory=list)
    load_mw: float = 0.0
    load_mvar: float = 0.0
    gen_mw: float = 0.0
    gen_mvar: float = 0.0
    loss_mw: float = 0.0
    loss_mvar: float = 0.0
    balance_error_mw: float = 0.0  # pembangkitan - beban - rugi; harus mendekati nol


@dataclass
class PowerFlowResult:
    """Hasil studi aliran daya satu varian. Kunci: id bus, 'jenis:id' untuk cabang, id pembangkit."""

    status: str  # ok | partial | blocked
    year: int
    level: float
    islands: list = field(default_factory=list)
    buses: dict = field(default_factory=dict)
    branches: dict = field(default_factory=dict)
    gens: dict = field(default_factory=dict)
    shunts: dict = field(default_factory=dict)  # id shunt -> ShuntResult
    issues: list = field(default_factory=list)  # daftar core.validate.Issue (kode PFxx)
    unsolved_buses: list = field(default_factory=list)
    unserved_mw: float = 0.0  # beban pada pulau yang tidak dapat dihitung
    meta: dict = field(default_factory=dict)
    # id bus anggota -> id bus wakil, untuk bus yang digabung saklar bus-bus tertutup. Hasil bus anggota adalah salinan
    # hasil wakilnya, termasuk pembangkitan dan beban seluruh simpul; tampilan dan ekspor memakainya agar tidak dijumlah ganda.
    merged: dict = field(default_factory=dict)
    # "jenis:id" cabang yang dikeluarkan topologi (saklar bus-cabang terbuka, kedua ujung tergabung) -> sebab yang
    # menyebut saklarnya (`core.topology.Reduced.excluded`); panel properti dan ekspor memakainya sebagai keterangan.
    excluded: dict = field(default_factory=dict)

    # ringkasan untuk kartu hasil
    def total(self, field_name: str) -> float:
        return sum(getattr(i, field_name) for i in self.islands)

    def min_voltage(self) -> Optional[BusResult]:
        return min(self.buses.values(), key=lambda b: b.vm_pu) if self.buses else None

    def max_voltage(self) -> Optional[BusResult]:
        return max(self.buses.values(), key=lambda b: b.vm_pu) if self.buses else None

    def max_loading(self) -> Optional[BranchResult]:
        rated = [b for b in self.branches.values() if b.loading_pct is not None]
        return max(rated, key=lambda b: b.loading_pct) if rated else None

    def violations(self) -> list:
        return [i for i in self.issues if i.rule in ("PF10", "PF11", "PF12") and i.sev in ("alarm", "caution")]

"""Deret waktu: aliran daya native per jam selama satu hari, satu minggu, atau satu tahun.

`build_plan` dipanggil sekali pada level 1,0 tanpa dispatch dan tanpa kontrol. Per pulau, matriks admitansi disusun
sekali dan beban serta pembangkit dikelompokkan per profil. Per jam t hanya vektor beban dan pembangkitan yang disusun
ulang, lalu Newton native dimulai dari tegangan jam konvergen terakhir (jam pertama dari start datar):
  * beban: P dan Q dasar (x pertumbuhan tahun) dikali profil(t); pembagian ZIP tetap;
  * pembangkit berprofil (bukan BESS) tanpa kolom P: P = kapasitas x profil(t), tetap; faktor ketersediaan tidak dipakai;
  * pembangkit lain tanpa kolom P dibagi pro rata kapasitas tersedia terhadap sisa beban, sama dengan `build_plan`;
  * pembangkit berprofil di bus slack mengurangi injeksi bus slack; P slack sisa dibagi pro rata (`slack_shares`) ke
    pembangkit tanpa profil di bus slack, atau dicatat sebagai slack/selisih (`rest_mw`) bila tidak ada.
Jam yang gagal dari awal hangat diulang dari start datar; bila tetap gagal, barisnya NaN dan `ok[t]` False (TS03).

Kendali OLTC dan shunt bertingkat (opsi `tap_control` dan `shunt_control`) dijalankan per jam dengan aturan pengendali
pandapower (`native_ctrl.solve_controlled`): jam pertama mulai dari posisi tercatat model, jam berikutnya dari posisi
akhir jam konvergen terakhir; kasus jam = vektor jam itu dengan cabang dan shunt dari keadaan kendali. Matriks
admitansi disimpan per keadaan (LRU, `native_ctrl.ADM_CACHE_MAX`). Posisi per jam di `ctrl_pos`; operasi per elemen
(`ctrl_ops`) = jumlah |selisih posisi| antarjam konvergen berturutan, mulai dari posisi tercatat. Jam yang kendalinya
tidak mencapai keadaan tetap dalam `CTRL_MAX_STEPS` langkah dihitung pada posisi awal jam itu (TS07); jam gagal tidak
mengubah keadaan. Slack terdistribusi tidak dijalankan (TS05).

BESS berstrategi (`bs_mode`, modul `ts_storage`) memakai jalur pembangkit berprofil dengan P jam itu dari strateginya
(jadwal atau pangkas puncak), dipotong ke daya dan ruang SOC; SOC maju hanya pada jam konvergen (TS09 sampai TS12).
BESS pangkas cabang memerlukan satu hitungan tambahan per jam dengan P BESS itu 0 untuk membaca aliran cabangnya.
PLTS/PLTB bermode Q di bus PQ: Q faktor daya dari P jam itu; Q(V) di dalam Newton native (`gen_q.native_qv_case`,
satu hitungan per jam dengan awal hangat). Bila hitungan itu tidak konvergen, putaran cadangan `gen_q.solve_qv` mulai
dari q akhir jam konvergen sebelumnya (PF26 sekali per pulau dengan jam-jamnya). Pembatalan diperiksa juga di antara
pulau dan di dalam putaran cadangan.

Sesudah jam terakhir disusun statistik per bus dan cabang (`bus_stats`, `branch_stats`) atas semua jam ketika nilai
elemen itu terhitung (pulau yang gagal tidak menghapus jam itu dari pulau lain), dan ringkasan energi (`energy`) atas
jam `ok` saja. Bila opsi cek silang aktif dan pandapower terpasang, jam beban total tertinggi dan terendah dihitung
ulang dengan pandapower pada pulau paling banyak `CC_MAX_BUS` bus, pada posisi tap dan tingkat shunt jam itu tanpa
pengendali (PF15 bila tidak cocok; ringkasan di `meta["crosscheck"]`).

Modul ini tanpa Qt. Overlay, ringkasan teks, dan ekspor ada di present_study dan export_study.
"""
from __future__ import annotations

import dataclasses
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

import numpy as np

from ..core.constants import SEVERITY_RANK
from ..core.model import Network, cap_steps, load_zip
from ..core.profiles import HOURS, TYPICAL, assigned, bess_clip, hour_label, hourly, lookup
from ..core.topology import Winding
from ..core.validate import Issue
from ..fmt import code, fm
from . import gen_q, pp_pf
from .admittance import branch_flows, build_admittance
from .convert import IslandPlan, build_plan, ctrl_subject, recorded_tap, slack_shares
from .external import PandapowerEngine
from .manager import CONTROLS, control_data
from .native import solve_newton
from .gen_q import QV_DAMP, QV_TOL_MVAR, Q_TYPES, pf_q, qv_slots, solve_qv
from .native_ctrl import ADM_CACHE_MAX, CTRL_MAX_STEPS, solve_controlled, state_key
from .postprocess import (
    _crosscheck_issue, _crosscheck_severity, _star_of, _typical_used, branch_loading, model_hash, topology_issue_refs,
)
from .schema import PQ, PV, REF, ControlState, PowerFlowOptions
from .ts_curtail import (
    CURT_SURPLUS_PASSES, CURT_V_PASSES, CURT_V_TOL_PU, FAILED, NO_ROOM, PASSES, SURPLUS, VOLTAGE, Hour, curtail_hour,
)
from .ts_storage import advance, dispatch, make_batteries

PERIODS = (("day", "Hari", 24), ("week", "Minggu", 168), ("year", "Tahun", 8760))

# Kode temuan deret waktu: kode -> (tingkat, arti singkat). Tingkat "peringatan" (TS02, TS06) dan "perhatian" (TS03,
# TS04) memakai tingkat caution yang ada; aplikasi hanya mengenal alarm, caution, dan info.
RULES = {
    "TS01": ("info", "Profil tipikal bawaan dipakai"),
    "TS02": ("caution", "Id profil tidak dikenal atau jenisnya tidak cocok"),
    "TS03": ("caution", "Jam tidak konvergen dikeluarkan dari statistik"),
    "TS04": ("caution", "Pembangkitan berlebih di bus slack"),
    "TS05": ("info", "Slack terdistribusi tidak dijalankan"),
    "TS06": ("caution", "Profil bernilai di atas 1 dinormalkan"),
    "TS07": ("caution", "Kendali tidak mencapai keadaan tetap"),
    "TS08": ("info", "PLTS/PLTB dibatasi"),
    "TS09": ("caution", "Target pangkas BESS tidak tercapai"),
    "TS10": ("caution", "Data BESS tidak sah atau tidak lengkap"),
    "TS11": ("info", "Kapasitas energi BESS tipikal dipakai"),
    "TS12": ("info", "Arah aliran cabang target tidak dapat ditentukan"),
}
# Kontrol otomatis yang dijalankan deret waktu (batas Q selalu disusun konverter).
TS_CONTROLS = frozenset({"tap_control", "shunt_control"})

# Ambang P slack sisa di bawah minus kapasitas slack (MW) untuk TS04.
OVER_TOL_MW = 1e-6
# Jam yang disebut paling banyak pada rincian temuan.
LIST_MAX = 5
# Cek silang hanya pada pulau sampai sebesar ini (bus kasus).
CC_MAX_BUS = 300
# Kelonggaran cek silang untuk besar tegangan yang disimpan sebagai float32 (pu).
FLOAT32_TOL_PU = 2e-7
# Jenis pembangkit yang dihitung sebagai energi terbarukan.
RENEWABLE = ("solar", "wind", "hydro", "bio")


@dataclass
class TimeSeriesOptions:
    """Periode (jam mulai dalam tahun, jumlah jam) dan opsi aliran daya. Dari opsi aliran daya dipakai batas,
    toleransi, iterasi maksimum, setpoint tegangan, faktor ketersediaan (pembangkit tanpa profil), batas Q, dan cek
    silang, serta kendali tap dan kendali shunt (dijalankan per jam bila aktif); level, dispatch, mesin, dan slack
    terdistribusi tidak dipakai. `curtail`: pembatasan daya PLTS/PLTB berprofil (Ketetapan 6)."""

    start: int = 0
    hours: int = 24
    pf: PowerFlowOptions = field(default_factory=PowerFlowOptions)
    curtail: bool = True  # batasi PLTS/PLTB berprofil saat surplus dan tegangan tinggi (engine/ts_curtail.py)


@dataclass(frozen=True)
class BusStat:
    """Statistik tegangan satu bus atas jam ketika tegangannya terhitung. `vmin_h` dan `vmax_h` = jam ke- dalam tahun
    (0 = 1 Jan 00:00); `h_low` dan `h_high` = jumlah jam di bawah `v_caution_low` dan di atas `v_caution_high`."""

    vmin: float
    vmin_h: int
    vmax: float
    vmax_h: int
    h_low: int
    h_high: int


@dataclass(frozen=True)
class BranchStat:
    """Statistik pembebanan satu cabang atas jam ketika pembebanannya terhitung: maksimum (%), jam ke- dalam tahun, dan
    jumlah jam pada atau di atas `load_alarm`."""

    max_pct: float
    max_h: int
    h_over: int


@dataclass(frozen=True)
class EnergySummary:
    """Energi = jumlah P x 1 jam atas jam `ok` saja (neto). `rest_mwh`: slack/selisih. `gen_pos_mwh` dan `rest_pos_mwh`:
    hanya jam bernilai positif, max(P, 0); selisihnya terhadap neto adalah surplus yang diserap slack.
    `renewable_share` (0..1): energi positif PLTS, PLTB, PLTA/MH, dan PLTBm dibagi total energi positif termasuk
    slack/selisih. `peak_h`: jam ke- dalam tahun.
    Nilai None bila tidak dapat dihitung (tidak ada jam `ok`, atau pembaginya nol)."""

    load_mwh: float
    loss_mwh: float
    loss_pct: Optional[float]
    gen_mwh: dict  # id pembangkit -> MWh
    type_mwh: dict  # jenis pembangkit -> MWh
    rest_mwh: float
    renewable_share: Optional[float]
    peak_mw: Optional[float]
    peak_h: Optional[int]
    failed_hours: int
    gen_pos_mwh: dict = field(default_factory=dict)  # id pembangkit -> MWh
    rest_pos_mwh: float = 0.0
    bess_mwh: dict = field(default_factory=dict)  # id BESS berstrategi -> (MWh buang, MWh isi), keduanya positif
    curt_mwh: dict = field(default_factory=dict)  # id PLTS/PLTB -> MWh dibatasi (> 0); kosong bila tidak dibatasi


@dataclass
class TimeSeriesResult:
    """Hasil per jam. Baris = jam ke-(start + baris) tahun varian. Kolom `vm` mengikuti `bus_ids` (urutan bus model),
    `loading` mengikuti `branch_keys` (urutan `net.links()` lalu belitan trafo tiga belitan "trafo3:<id>:<sisi>"),
    `gen_p` mengikuti `gen_ids`. NaN: elemen tidak dihitung (belum beroperasi, pulau tidak dihitung, cabang tanpa
    rating) atau jam pulau itu tidak konvergen. `load_mw`, `loss_mw`, dan `rest_mw` (P slack yang tidak dimiliki
    pembangkit mana pun) dijumlah atas pulau yang dihitung; `rest_pos_mw` menjumlah max(P, 0) slack itu per pulau,
    sehingga surplus satu pulau tidak menutup selisih pulau lain. NaN pada jam yang tidak `ok`.

    Kendali (kosong bila tidak ada OLTC atau shunt terkendali yang dijalankan): `ctrl_keys` ("trafo:<id>", "cap:<id>";
    urutan pulau lalu OLTC, lalu shunt), `ctrl_pos` (float32, jam x kendali: posisi tap atau tingkat shunt; NaN pada jam
    pulau itu gagal), `ctrl_ops` (kunci -> jumlah operasi), dan `ctrl_start` (kunci -> posisi tercatat model).

    BESS berstrategi (`bs_mode` terisi; urutan model): `bess_ids` dan `soc` (float32, jam x BESS, 0..1, SOC sesudah
    jam itu). Jam gagal tidak mengubah SOC; NaN bila BESS tidak dihitung (pulau tidak dihitung, belum beroperasi,
    atau datanya tidak sah). P BESS bertanda (+ buang) di `gen_p`.

    Pembatasan PLTS/PLTB (`curt_mw`, float32, jam x `gen_ids`): MW dibatasi, 0 bila tidak, NaN bila P pembangkit itu
    NaN (jam pulau gagal, pulau tidak dihitung); nol kolom bila tidak ada pembatasan sama sekali. `gen_p` memuat P
    sesudah pembatasan. `curt_why`: id -> alasan terurut ("surplus", "tegangan").

    `bess_lim`: id BESS berstrategi -> (E MWh, SOC min, SOC maks) yang dipakai (nilai tipikal bila kosong); BESS yang
    datanya tidak sah atau tidak lengkap (TS10) tidak tercatat. `bess_short`: id -> jumlah jam target pangkas tidak
    tercapai (TS09; dicatat pada setiap BESS pangkas yang sisa akhir urutannya, beban pulau atau cabang yang sama, di
    atas targetnya sendiri)."""

    year: int
    start: int
    hours: int
    bus_ids: list
    branch_keys: list
    gen_ids: list
    vm: np.ndarray
    loading: np.ndarray
    gen_p: np.ndarray
    load_mw: np.ndarray
    loss_mw: np.ndarray
    rest_mw: np.ndarray
    ok: np.ndarray
    rest_pos_mw: np.ndarray
    profiles: dict = field(default_factory=dict)  # "load:<id>" | "gen:<id>" -> (id profil, sumber)
    issues: list = field(default_factory=list)
    assumptions: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    status: str = "ok"  # ok | warning | error
    bus_stats: dict = field(default_factory=dict)  # id bus -> BusStat; bus tanpa hasil tidak tercatat
    branch_stats: dict = field(default_factory=dict)  # kunci cabang -> BranchStat; tanpa hasil atau rating tidak tercatat
    energy: Optional[EnergySummary] = None
    ctrl_keys: list = field(default_factory=list)
    ctrl_pos: np.ndarray = field(default_factory=lambda: np.zeros((0, 0), dtype=np.float32))
    ctrl_ops: dict = field(default_factory=dict)
    ctrl_start: dict = field(default_factory=dict)
    bess_ids: list = field(default_factory=list)
    soc: np.ndarray = field(default_factory=lambda: np.zeros((0, 0), dtype=np.float32))
    curt_mw: np.ndarray = field(default_factory=lambda: np.zeros((0, 0), dtype=np.float32))
    curt_why: dict = field(default_factory=dict)
    bess_lim: dict = field(default_factory=dict)
    bess_short: dict = field(default_factory=dict)


def ts_is_current(
    res: Optional[TimeSeriesResult], net: Network, year: int, start: int, hours: int, options: Optional[dict] = None
) -> bool:
    """Hasil masih berlaku untuk model, tahun, dan periode itu (periode dipotong di akhir tahun seperti mesinnya).
    `options`: opsi kontrol aliran daya sekarang, dibandingkan dengan `res.meta["options"]`; None berarti tidak
    diperiksa."""
    if res is None:
        return False
    mo = res.meta.get("options", {})
    if any(mo.get(key) != bool(value) for key, value in (options or {}).items()):
        return False
    return (
        res.year == year and res.start == start and res.hours == _period_hours(start, hours)
        and res.meta.get("model_hash") == model_hash(net)
    )


def _period_hours(start: int, hours: int) -> int:
    return max(0, min(int(hours), HOURS - int(start)))


def _issue(rule: str, msg: str, det: str, kind: str = "bus", ident: str = "") -> Issue:
    return Issue(RULES[rule][0], rule, msg, det, kind, ident)


def _num_text(x: float) -> str:
    """Angka tanpa nol di belakang koma, mis. 250 atau 1,25."""
    s = fm(x, 3)
    return s.rstrip("0").rstrip(",") if "," in s else s


def _hours_text(year: int, start: int, rows: list) -> str:
    shown = ", ".join(f"jam ke-{fm(start + r)} ({hour_label(year, start + r)})" for r in rows[:LIST_MAX])
    more = f", dan {len(rows) - LIST_MAX} jam lainnya" if len(rows) > LIST_MAX else ""
    return shown + more


@dataclass
class _Isl:
    """Persiapan satu pulau siap hitung."""

    isl: IslandPlan
    adm: tuple
    ref: int
    # beban per kelompok profil: kolom profil (k,) dan larik bus (k, n) untuk daya, impedansi, dan arus konstan
    lcol: np.ndarray
    lp: np.ndarray  # (6, k, n): pd, qd, pz, qz, pi, qi
    lmw: np.ndarray  # (k,) P total pada 1 pu
    # pembangkit (urutan isl.gens)
    gcol: np.ndarray  # kolom profil (-1 = tanpa profil)
    gmw: np.ndarray  # kapasitas terpasang (berprofil) atau P tetap
    gfree: np.ndarray  # dibagi pro rata (tanpa profil, tanpa kolom P)
    gavail: np.ndarray
    gbus: np.ndarray
    g_pv: np.ndarray  # menjadi pg bus PV (di luar slack)
    g_pq: np.ndarray  # mengurangi beban bus (bus beban, atau berprofil di bus slack)
    g_slack_free: np.ndarray  # pembangkit tanpa profil di bus slack
    shares: np.ndarray  # bagian P slack sisa per pembangkit (nol di luar bus slack tanpa profil)
    a_total: float
    slack_cap: float  # kapasitas tersedia pembangkit tanpa profil di bus slack (TS04)
    out_bus: np.ndarray  # kolom bus model
    in_bus: np.ndarray  # indeks bus kasus untuk kolom itu
    out_br: np.ndarray
    out_gen: np.ndarray
    y_ref: np.ndarray  # baris Ybus bus slack (padat)
    load_col: list  # kolom profil tiap beban, urutan isl.loads (cek silang)
    # kendali yang dijalankan (isl.controls): kolom ctrl_keys, posisi tercatat, keadaan sekarang, tembolok admitansi
    taps: list = field(default_factory=list)
    shunts: list = field(default_factory=list)
    ctrl_col: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=int))
    rec_taps: dict = field(default_factory=dict)
    rec_steps: dict = field(default_factory=dict)
    rec_key: tuple = ()  # state_key posisi tercatat
    state: Optional[ControlState] = None  # None = posisi tercatat
    ops: Optional[np.ndarray] = None
    cache: dict = field(default_factory=dict)
    # catatan per jam
    failed: list = field(default_factory=list)
    over: list = field(default_factory=list)
    q_open: list = field(default_factory=list)
    hunted: list = field(default_factory=list)  # kendali tidak mencapai keadaan tetap (TS07)
    last_v: Optional[np.ndarray] = None
    # (admitansi, baris Ybus bus slack) per keadaan kendali selain tercatat (LRU, ADM_CACHE_MAX)
    y_refs: dict = field(default_factory=dict)
    # BESS berstrategi (ts_storage.Battery, urutan isl.gens), kolomnya di isl.gens, dan PLTS/PLTB berprofil (beban neto)
    bats: list = field(default_factory=list)
    bcol: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=int))
    ren: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=int))
    branch_bats: bool = False
    # mode Q: pembangkit "pf" (kolom, sign x tan(acos|pf|)), item Q(V) (gen_q.qv_slots), kolom bermode Q, q Q(V)
    # akhir jam konvergen terakhir, dan jam Q(V) tidak mencapai keadaan tetap (PF26)
    qpf_k: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=int))
    qpf_tan: np.ndarray = field(default_factory=lambda: np.zeros(0))
    qv_items: list = field(default_factory=list)
    q_k: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=int))
    q_last: Optional[np.ndarray] = None
    qv_open: list = field(default_factory=list)
    # masukan jam konvergen terakhir untuk cek silang: (P BESS, q Q(V), MW dibatasi), masing-masing None bila tidak ada
    last_in: tuple = (None, None, None)
    # pembatasan (ts_curtail): aktif, bus kasus tiap PLTS/PLTB berprofil (pr.ren), di bus PQ, batas tegangan, dan
    # catatan per jam (baris, MW dibatasi, karena surplus, karena tegangan, tegangan tetap di atas batas); jam dengan
    # pembangkit yang tegangannya tidak turun dengan pembatasan (baris, bool sejajar pr.ren); jam hitungan ulang
    # pembatasan tegangan tidak konvergen; alasan syarat TS04 tersisa per jam di `over` (ts_curtail, "mati", sejajar)
    curt_opt: bool = False
    curt_on: bool = False
    ren_bus: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=int))
    ren_pq: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    v_lim: float = 0.0
    curt_log: list = field(default_factory=list)
    stuck_log: list = field(default_factory=list)
    v_failed: list = field(default_factory=list)
    over_why: list = field(default_factory=list)

    @property
    def ctrl(self) -> bool:
        return bool(self.taps or self.shunts)

    def positions(self) -> tuple:
        """`state_key` keadaan sekarang: (posisi tap per OLTC, tingkat per shunt)."""
        st = self.state
        return self.rec_key if st is None else state_key(self.taps, self.shunts, st.taps, st.steps)


@dataclass
class Period:
    """Persiapan deret waktu satu periode tanpa putaran jam: rencana, pulau siap hitung (`preps`), matriks profil `P`
    (jam, kolom), temuan persiapan (urutan seperti `run_time_series`), profil tipikal yang dipakai, kerangka hasil
    kosong, dan catatan BESS. `preps` memuat keadaan per jam yang berubah selama putaran jam (`q_last`, `state`,
    `last_v`, `last_in`, `ops`, `y_refs`); pemakai lain tidak boleh bergantung padanya, kecuali lewat `hour_inputs` dan
    `hour_voltage` (dipakai VVO untuk "sebelum" jam profil dan jam biasa periode)."""

    plan: object
    topo: object
    cnet: Network
    pf: PowerFlowOptions
    start: int
    hours: int
    preps: list
    P: np.ndarray
    issues: list
    used_typical: dict
    res: TimeSeriesResult
    bess_notes: list


def prepare_period(net: Network, year: int, opt: TimeSeriesOptions) -> Period:
    """Persiapan `run_time_series` sampai sebelum putaran jam: validasi jam mulai, rencana, kerangka hasil, profil per
    elemen, persiapan dan kendali per pulau, serta TS01 dan TS05. Model tidak diubah."""
    start = int(opt.start)
    if not 0 <= start < HOURS:
        raise ValueError(f"Jam mulai {start} di luar 0 sampai {HOURS - 1}.")
    hours = _period_hours(start, opt.hours)
    pf = dataclasses.replace(opt.pf, level=1.0, dispatch=None, engine="native")
    plan = build_plan(net, year, pf, run_controls=TS_CONTROLS)
    topo = plan.topo
    cnet = topo.net if topo is not None else net

    bus_ids = [b.id for b in net.buses]
    branch_keys = [f"{k}:{e.id}" for k, e in net.links()]
    branch_keys += [f"trafo3:{t.id}:{s}" for t in net.trafo3s for s in ("hv", "mv", "lv")]
    gen_ids = [g.id for g in net.gens]
    res = TimeSeriesResult(
        year, start, hours, bus_ids, branch_keys, gen_ids,
        np.full((hours, len(bus_ids)), np.nan, dtype=np.float32),
        np.full((hours, len(branch_keys)), np.nan, dtype=np.float32),
        np.full((hours, len(gen_ids)), np.nan),
        np.zeros(hours), np.zeros(hours), np.zeros(hours), np.zeros(hours, dtype=bool), np.zeros(hours),
    )
    res.bess_ids = [g.id for g in net.gens if g.tp == "bess" and g.bs_mode is not None]
    res.soc = np.full((hours, len(res.bess_ids)), np.nan, dtype=np.float32)
    res.curt_mw = np.zeros((hours, 0), dtype=np.float32)
    issues = list(plan.issues)
    ready = [isl for isl in plan.islands if isl.status == "ready"] if not plan.blocked else []

    # ---- profil per elemen, nilai per jam (dinormalkan bila maksimumnya > 1)
    cols: dict = {}
    series: list = []

    def prof_col(pid: str, bess: bool = False) -> int:
        if bess:  # profil BESS: -1..1, dipotong (bukan dinormalkan)
            key = ("bess", pid)
            if key not in cols:
                vals, clipped = bess_clip(hourly(lookup(net, pid), year))
                if clipped:
                    issues.append(_issue(
                        "TS06", f"Profil BESS {pid} dipotong",
                        f"Profil BESS {pid} memuat nilai di luar −1 sampai 1; nilai itu dipotong ke −1 atau 1 (pu daya "
                        "BESS, + membuang).",
                    ))
                cols[key] = len(series)
                series.append(vals[start:start + hours])
            return cols[key]
        if pid not in cols:
            vals = hourly(lookup(net, pid), year)
            peak = float(vals.max())
            if peak > 1.0:
                vals = vals / peak
                issues.append(_issue(
                    "TS06", f"Profil {pid} dinormalkan",
                    f"Nilai terbesar profil {pid} adalah {_num_text(peak)}, di atas 1. Semua nilainya dibagi "
                    f"{_num_text(peak)} sehingga puncaknya 1 (beban: pu beban puncak; PLTS/PLTB: pu kapasitas terpasang).",
                ))
            cols[pid] = len(series)
            series.append(vals[start:start + hours])
        return cols[pid]

    gen_of = {g.id: g for g in net.gens}
    used_typical: dict = {}  # id profil tipikal -> {"load": [id], "gen": [id]}
    preps: list = []
    bess_notes: list = []
    for isl in ready:
        pr = _prepare(net, isl, res, topo, gen_of, prof_col, issues, used_typical, year, bess_notes)
        pr.curt_opt = bool(opt.curtail)
        pr.curt_on, pr.v_lim = pr.curt_opt and len(pr.ren) > 0, float(pf.limits.v_caution_high)
        preps.append(pr)
    P = np.column_stack(series) if series else np.zeros((hours, 0))
    _prepare_controls(preps, res)

    if used_typical:
        def counted(n_load: int, n_gen: int) -> str:
            parts = ([f"{fm(n_load)} beban"] if n_load else []) + ([f"{fm(n_gen)} pembangkit"] if n_gen else [])
            return " dan ".join(parts)

        det = []
        for pid, who in used_typical.items():
            ids = who["load"] + who["gen"]
            listed = ", ".join(code(i) for i in ids[:10]) + (f", dan {fm(len(ids) - 10)} lainnya" if len(ids) > 10 else "")
            det.append(f"{pid} ({TYPICAL[pid].nm}): {counted(len(who['load']), len(who['gen']))} ({listed})")
        n_load = sum(len(v["load"]) for v in used_typical.values())
        n_gen = sum(len(v["gen"]) for v in used_typical.values())
        issues.append(_issue(
            "TS01", "Profil tipikal bawaan dipakai pada " + counted(n_load, n_gen),
            "; ".join(det) + ". Bentuk profil tipikal adalah data ilustrasi; pasang profil terukur bila ada.",
        ))
    ts05 = _ts05(plan, net, pf)
    if ts05 is not None:
        issues.append(ts05)
    return Period(plan, topo, cnet, pf, start, hours, preps, P, issues, used_typical, res, bess_notes)


def run_time_series(
    net: Network,
    year: int,
    options: Optional[TimeSeriesOptions] = None,
    *,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
    now: Optional[datetime] = None,
    hour_hook: Optional[Callable[[_Isl, int, np.ndarray], None]] = None,
) -> Optional[TimeSeriesResult]:
    """Hitung aliran daya per jam pada periode `options` tahun varian `year`. Model tidak diubah.

    progress(selesai, jumlah) dipanggil setelah setiap jam; cancel() diperiksa sebelum setiap jam, di antara pulau, dan
    di dalam putaran Q(V) cadangan; bila bernilai True hitungan berhenti dan fungsi mengembalikan None. Kegagalan
    numerik tidak melempar galat.

    `hour_hook(pr, r, f)`: dipanggil sekali setelah setiap pulau `pr` pada baris r konvergen (f = nilai profil jam itu),
    sebelum pulau berikutnya; hanya baca (`hour_inputs`, `hour_voltage`). Dipakai VVO periode. `gen_q.Cancelled`
    dari kait berarti batal (hasil None). None: tidak ada yang berubah."""
    t0 = time.perf_counter()
    opt = options or TimeSeriesOptions()
    per = prepare_period(net, year, opt)
    plan, topo, cnet, pf, start, hours = per.plan, per.topo, per.cnet, per.pf, per.start, per.hours
    preps, P, issues, res, bess_notes = per.preps, per.P, per.issues, per.res, per.bess_notes

    # ---- per jam
    tol, max_iter, enforce_q = pf.tolerance, pf.max_iter, bool(pf.enforce_q_limits)
    # cek silang: jam beban total tertinggi dan terendah sejauh ini: (beban, baris, [(V, (P BESS, q Q(V)))] per pulau)
    peak = trough = None
    for r in range(hours):
        if cancel is not None and cancel():
            return None
        f = P[r]
        hour_ok = bool(preps)
        load = loss = rest = rest_pos = 0.0
        for i, pr in enumerate(preps):
            if i and cancel is not None and cancel():
                return None
            try:
                out = _solve_hour(pr, f, r, tol, max_iter, enforce_q, res, cnet, plan, cancel)
                if out is not None and hour_hook is not None:
                    hour_hook(pr, r, f)
            except gen_q.Cancelled:
                return None
            if out is None:
                hour_ok = False
                continue
            load += out[0]
            loss += out[1]
            rest += out[2]
            rest_pos += max(out[2], 0.0)
        res.ok[r] = hour_ok
        if hour_ok:
            res.load_mw[r], res.loss_mw[r], res.rest_mw[r], res.rest_pos_mw[r] = load, loss, rest, rest_pos
            stored = float(res.load_mw[r])
            if peak is None or stored > peak[0]:
                peak = (stored, r, [(pr.last_v, pr.last_in) for pr in preps])
            if trough is None or stored < trough[0]:
                trough = (stored, r, [(pr.last_v, pr.last_in) for pr in preps])
        else:
            res.load_mw[r] = res.loss_mw[r] = res.rest_mw[r] = res.rest_pos_mw[r] = np.nan
        if progress is not None:
            progress(r + 1, hours)

    cc_meta, cc_note = None, None
    if pf.crosscheck and res.ok.any() and PandapowerEngine().available():
        checked = _crosscheck(net, cnet, plan, preps, P, res, (peak, trough), tol, max_iter, cancel)
        if checked is None:
            return None
        cc_meta, cc_issues, cc_note = checked
        issues += cc_issues
    for pr in preps:
        isl, sb = pr.isl, pr.isl.case.bus_ids[pr.ref]
        if pr.failed:
            issues.append(_issue(
                "TS03", f"Jam tidak konvergen di pulau {code(isl.slack)}",
                f"{fm(len(pr.failed))} jam tidak konvergen dan dikeluarkan dari statistik dan energi: "
                f"{_hours_text(year, start, pr.failed)}. Jam itu dicoba dari tegangan jam sebelumnya lalu dari start "
                "datar. Periksa pembebanan dan pembangkitan pulau pada jam itu.",
                "bus", sb,
            ))
        if pr.over:
            tried = _ts04_tail(pr.over_why)
            issues.append(_issue(
                "TS04", f"Pembangkitan berlebih di slack {code(sb)}",
                f"Pada {fm(len(pr.over))} jam bus slack menyerap daya melampaui kapasitas tersedia pembangkit tanpa "
                f"profil di bus itu ({fm(pr.slack_cap, 1)} MW); jam pertama {_hours_text(year, start, pr.over[:1])}. "
                + tried,
                "bus", sb,
            ))
        if pr.hunted:
            issues.append(_issue(
                "TS07", f"Kendali tidak mencapai keadaan tetap di pulau {code(isl.slack)}",
                f"{ctrl_subject(pr.taps, pr.shunts)} tidak mencapai keadaan tetap dalam {fm(CTRL_MAX_STEPS)} langkah "
                f"pada {fm(len(pr.hunted))} jam: {_hours_text(year, start, pr.hunted)}. Jam itu dihitung pada posisi "
                "awal jam itu (posisi akhir jam sebelumnya) dan tidak menambah jumlah operasi. Periksa pita tegangan, "
                "langkah tap, dan Mvar per tingkat: satu langkah dapat menggeser tegangan lebih dari lebar pita.",
                "bus", sb,
            ))
        if pr.q_open:
            issues.append(Issue(
                "caution", "PF24", f"Batas Q pembangkit tidak tuntas diberlakukan di pulau {code(isl.slack)}",
                f"Pada {fm(len(pr.q_open))} jam pengalihan batas daya reaktif belum tuntas: "
                f"{_hours_text(year, start, pr.q_open)}. Periksa batas Q dan setpoint pembangkit.",
                "bus", sb,
            ))
        if pr.qv_open:
            names = ", ".join(isl.gens[k].id for k, _, _ in pr.qv_items)
            issues.append(Issue(
                "caution", "PF26", f"Q(V) tidak mencapai keadaan tetap di pulau {code(isl.slack)}",
                f"Pada {fm(len(pr.qv_open))} jam Q pembangkit {names} masih berbeda dari kurva Q(V) pada tegangan hasil "
                f"lebih dari {fm(QV_TOL_MVAR, 2)} Mvar sesudah {fm(gen_q.QV_MAX_ITER)} putaran, atau hitungan putaran "
                f"berikutnya tidak konvergen: {_hours_text(year, start, pr.qv_open)}. Hasil putaran konvergen terakhir "
                "dilaporkan. Kurva yang terlalu curam pada jaringan lemah membuat Q berayun; perlebar V1 sampai V2 atau "
                "kecilkan Qmaks.",
                "gen", isl.gens[pr.qv_items[0][0]].id,
            ))
        for b in pr.bats:
            if b.short:
                res.bess_short[b.id] = len(b.short)
                issues.append(_ts09(pr, b, year, start))
        for u, fields in _typical_used(isl):
            issues.append(Issue(
                "info", "PF18", f"{u.label} memakai nilai tipikal", "Data kosong diisi nilai tipikal: " + ", ".join(fields) + ".",
                u.kind, u.id,
            ))
    _store_curtailment(preps, res)
    if res.curt_why or any(pr.stuck_log or pr.v_failed for pr in preps):
        ts08 = _ts08(preps, res, pf.limits.v_caution_high)
        if ts08 is not None:
            issues.append(ts08)
    if topo is not None and (topo.members or topo.stars):
        issues = topology_issue_refs(issues, topo)
    issues.sort(key=lambda i: -SEVERITY_RANK[i.sev])
    res.issues = issues
    res.assumptions = (_assumptions(plan, net, opt, pf, year, start, hours) + _stage3_assumptions(preps, bess_notes)
                       + _curtail_assumptions(res, pf) + ([cc_note] if cc_note else []))
    res.bus_stats, res.branch_stats = _statistics(res, pf.limits)
    res.energy = _energy(res, net)
    res.ctrl_ops = {k: float(v) for pr in preps if pr.ctrl for k, v in zip(
        (res.ctrl_keys[c] for c in pr.ctrl_col), pr.ops)}

    unready = any(isl.status not in ("ready", "empty") for isl in plan.islands)
    if plan.blocked or unready or not res.ok.any():
        res.status = "error"
    elif not res.ok.all() or any(i.sev != "info" for i in issues):
        res.status = "warning"
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    res.meta = {
        "model_hash": model_hash(net),
        "engine": "native",
        "elapsed_s": time.perf_counter() - t0,
        "timestamp": stamp,
        "year": year,
        "growth": plan.growth,
        "crosscheck": cc_meta,
        "options": {
            "start": start,
            "hours": hours,
            "tolerance_pu": pf.tolerance,
            "max_iter": pf.max_iter,
            "base_mva": pf.base_mva,
            "enforce_q_limits": pf.enforce_q_limits,
            "tap_control": pf.tap_control,
            "shunt_control": pf.shunt_control,
            "distributed_slack": pf.distributed_slack,
            "crosscheck": pf.crosscheck,
            "curtail": bool(opt.curtail),
            "f_hz": plan.f_hz,
            "vm_setpoint": pf.vm_setpoint,
            "availability": dict(pf.availability),
            "limits": asdict(pf.limits),
        },
    }
    return res


def _prepare(net, isl, res, topo, gen_of, prof_col, issues, used_typical, year: int, bess_notes: list) -> _Isl:
    """Indeks dan larik per pulau, penugasan profil, BESS berstrategi, mode Q, dan temuan TS02, TS10, TS11, TS12."""
    case = isl.case
    n = case.n
    idx = {b: i for i, b in enumerate(case.bus_ids)}

    def note_typical(pid: str, kind: str, ident: str) -> None:
        if pid in TYPICAL and pid not in (net.profiles or {}):
            used_typical.setdefault(pid, {"load": [], "gen": []})[kind].append(ident)

    # beban dikelompokkan per profil
    groups: dict = {}
    load_col: list = []
    for d, p, q in isl.loads:
        pid, src = assigned(net, "load", d)
        if src == "tidak-dikenal":
            bad = d.prof or net.load_prof
            issues.append(_issue(
                "TS02", f"Beban {d.id}: profil {bad} tidak dikenal",
                f"Profil {bad} tidak ada atau bukan profil beban; {d.nm} memakai {pid}.",
                "load", d.id,
            ))
        res.profiles[f"load:{d.id}"] = (pid, src)
        note_typical(pid, "load", d.id)
        c = prof_col(pid)
        load_col.append(c)
        g = groups.setdefault(c, (np.zeros((6, n)), [0.0]))
        z, ic = load_zip(d)
        i = idx[d.bus]
        k = 1.0 - z - ic
        for row, v in enumerate((p * k, q * k, p * z, q * z, p * ic, q * ic)):
            g[0][row, i] += v
        g[1][0] += p
    lcol = np.array(list(groups), dtype=int)
    lp = np.stack([g[0] for g in groups.values()], axis=1) if groups else np.zeros((6, 0, n))
    lmw = np.array([g[1][0] for g in groups.values()])

    # pembangkit
    m = len(isl.gens)
    gcol, gmw = np.full(m, -1), np.zeros(m)
    gfree, gavail, gbus = np.zeros(m, dtype=bool), np.zeros(m), np.zeros(m, dtype=int)
    g_pv, g_pq, g_slack_free = np.zeros(m, dtype=bool), np.zeros(m, dtype=bool), np.zeros(m, dtype=bool)
    unprof: list = []
    bcols: list = []
    for j, s in enumerate(isl.gens):
        g = gen_of[s.id]
        gbus[j], gavail[j] = idx[s.bus], s.avail
        pid, src = assigned(net, "gen", g)
        kind = int(case.kind[gbus[j]])
        if g.tp == "bess" and g.bs_mode is not None:
            # BESS berstrategi (ts_storage): P jam itu tetap seperti pembangkit berprofil, juga di bus slack
            bcols.append(j)
            g_pq[j] = kind == PQ or s.at_slack
            g_pv[j] = kind == PV and not s.at_slack
            if g.prof and g.bs_mode == "pangkas":
                issues.append(_issue(
                    "TS02", f"{s.name}: profil BESS diabaikan",
                    f"Profil {g.prof} tidak dipakai karena strategi BESS adalah pangkas puncak.", "gen", s.id,
                ))
            continue
        if g.tp == "bess" and g.prof:
            used = "0 MW karena berada di bus slack" if s.at_slack else f"{_num_text(s.p)} MW"
            issues.append(_issue(
                "TS02", f"{s.name}: profil BESS diabaikan",
                f"Profil {g.prof} pada BESS tanpa strategi tidak dipakai (strategi jadwal memakainya); BESS dihitung "
                f"{used}.", "gen", s.id,
            ))
        elif src == "tidak-dikenal":
            if s.fixed:
                then = ("pembangkit ini berada di bus slack sehingga P mengikuti neraca pulau" if s.at_slack
                        else "kolom P pembangkit dipakai")
            else:
                then = f"dipakai {pid}" if pid else "pembangkit ini dihitung tanpa profil (dibagi pro rata)"
            issues.append(_issue(
                "TS02", f"{s.name}: profil {g.prof} tidak dikenal",
                f"Profil {g.prof} tidak ada atau bukan profil pembangkit; {then}.", "gen", s.id,
            ))
        if g.tp == "bess":
            # tahap 1: BESS tanpa profil; P = kolom P di luar bus slack (seperti aliran daya biasa), selain itu 0 MW,
            # juga di bus slack (tidak ikut berbagi P slack sisa). s.p = 0 untuk BESS tanpa kolom P (ketersediaan 0).
            gmw[j] = 0.0 if s.at_slack else s.p
            g_pq[j] = kind == PQ
        elif pid is not None and not s.fixed:
            gcol[j], gmw[j] = prof_col(pid), s.cap
            res.profiles[f"gen:{s.id}"] = (pid, src)
            note_typical(pid, "gen", s.id)
            g_pq[j] = kind == PQ or s.at_slack
        else:
            gmw[j] = s.p  # tetap (kolom P); diganti pro rata bila tidak tetap
            gfree[j] = not s.fixed
            if s.at_slack:
                g_slack_free[j] = True
                unprof.append(s)
            else:
                g_pq[j] = kind == PQ
        g_pv[j] = kind == PV and not s.at_slack
    sh = slack_shares(dataclasses.replace(isl, gens=unprof))
    shares = np.array([sh.get(s.id, 0.0) if g_slack_free[j] else 0.0 for j, s in enumerate(isl.gens)])

    # kolom hasil
    bcol = {b: i for i, b in enumerate(res.bus_ids)}
    out_bus, in_bus = [], []
    for b in res.bus_ids:
        rep = topo.alias.get(b, b) if topo is not None else b
        if rep in idx:
            out_bus.append(bcol[b])
            in_bus.append(idx[rep])
    kcol = {k: i for i, k in enumerate(res.branch_keys)}
    out_br = [kcol[f"trafo3:{e.trafo3}:{e.side}" if isinstance(e, Winding) else f"{kind}:{e.id}"]
              for kind, e in isl.branches]
    gcolumn = {g: i for i, g in enumerate(res.gen_ids)}
    adm = build_admittance(case)
    ref = int(np.flatnonzero(case.kind == REF)[0])
    pr = _Isl(
        isl, adm, ref,
        lcol, lp, lmw, gcol, gmw, gfree, gavail, gbus, g_pv, g_pq, g_slack_free, shares,
        float(gavail[gfree].sum()), float(sum(s.avail for s in unprof)),
        np.array(out_bus, dtype=int), np.array(in_bus, dtype=int), np.array(out_br, dtype=int),
        np.array([gcolumn[s.id] for s in isl.gens], dtype=int), adm[0][ref].toarray().ravel(), load_col,
    )
    if bcols:
        bats, found, notes = make_batteries(net, isl, gen_of, bcols, lambda pid: prof_col(pid, bess=True), year)
        for b in bats:
            b.out = res.bess_ids.index(b.id)
            if b.e_mwh > 0:  # BESS diam (TS10) tidak tercatat
                res.bess_lim[b.id] = (b.e_mwh, b.soc_min, b.soc_max)
            if b.mode == "jadwal" and not b.idle:  # BESS diam (TS10) tidak memakai profil
                res.profiles[f"gen:{b.id}"] = assigned(net, "gen", gen_of[b.id])
        issues.extend(_issue(*x) for x in found)
        bess_notes.extend(notes)
        pr.bats, pr.bcol = bats, np.array(bcols, dtype=int)
        pr.branch_bats = any(b.branch_col >= 0 and not b.idle for b in bats)
    # PLTS/PLTB berprofil tanpa kolom P: beban neto BESS pangkas dan pembatasan daya
    pr.ren = np.array([j for j, s in enumerate(isl.gens) if gcol[j] >= 0 and s.tp in Q_TYPES], dtype=int)
    pr.ren_bus = gbus[pr.ren]
    pr.ren_pq = case.kind[pr.ren_bus] == PQ
    qpf = [j for j, s in enumerate(isl.gens) if s.qmode == "pf"]
    pr.qv_items = qv_slots(isl)
    if qpf or pr.qv_items:
        pr.qpf_k = np.array(qpf, dtype=int)
        pr.qpf_tan = np.array([pf_q(1.0, isl.gens[j].pf_g) for j in qpf])  # Q per MW
        pr.q_k = np.array(qpf + [k for k, _, _ in pr.qv_items], dtype=int)
        pr.q_last = np.array([isl.gens[k].q for k, _, _ in pr.qv_items])
    return pr


def _prepare_controls(preps: list, res: TimeSeriesResult) -> None:
    """Kolom kendali hasil (`ctrl_keys`, `ctrl_start`, `ctrl_pos`) dan data kendali per pulau."""
    keys: list = []
    for pr in preps:
        c = pr.isl.controls
        pr.taps, pr.shunts = list(c.taps), list(c.shunts)
        first = len(keys)
        for t in pr.taps:
            pr.rec_taps[t.k] = recorded_tap(t.trafo)
            keys.append(f"trafo:{t.trafo.id}")
            res.ctrl_start[keys[-1]] = pr.rec_taps[t.k]
        for sc in pr.shunts:
            pr.rec_steps[sc.cap.id] = cap_steps(sc.cap)[1]
            keys.append(f"cap:{sc.cap.id}")
            res.ctrl_start[keys[-1]] = pr.rec_steps[sc.cap.id]
        pr.rec_key = state_key(pr.taps, pr.shunts, pr.rec_taps, pr.rec_steps)
        pr.ctrl_col = np.arange(first, len(keys))
        pr.ops = np.zeros(len(pr.ctrl_col))
    res.ctrl_keys = keys
    res.ctrl_pos = np.full((res.hours, len(keys)), np.nan, dtype=np.float32)


def hour_case(pr: _Isl, f: np.ndarray, pb: Optional[np.ndarray] = None, qv: Optional[np.ndarray] = None,
              cut: Optional[np.ndarray] = None, add: Optional[tuple] = None) -> tuple:
    """(kasus pulau pada jam dengan nilai profil `f`, P per pembangkit (MW, urutan isl.gens; pembangkit tanpa profil
    di bus slack bernilai P pro rata yang tidak dipakai), beban bus tanpa injeksi pembangkit (6, n), Q per pembangkit
    (Mvar, injeksi; None bila pulau tanpa mode Q)). `pb`: P BESS berstrategi (sejajar `pr.bats`). `qv`: Q pembangkit
    Q(V) (sejajar `pr.qv_items`; None = `pr.q_last`). `cut`: MW dibatasi per PLTS/PLTB berprofil (sejajar `pr.ren`),
    dikurangkan sebelum pembagian pro rata. Mode Q "pf" memakai P jam itu (sesudah pembatasan). `add`: (bus kasus
    pulau, P MW, Q Mvar) injeksi tambahan di satu bus (beban tambahan: P dan Q negatif); P mengurangi permintaan sebelum
    pembagian pro rata pembangkit pengatur, lalu dikurangkan dari pd dan qd bus itu."""
    lf = f[pr.lcol]
    ld = np.tensordot(lf, pr.lp, axes=(0, 1))  # (6, n)
    p = np.where(pr.gcol >= 0, pr.gmw * f[np.maximum(pr.gcol, 0)], pr.gmw)
    if pb is not None:
        p[pr.bcol] = pb
    if cut is not None:
        p[pr.ren] = np.maximum(p[pr.ren] - cut, 0.0)
    demand = float(lf @ pr.lmw) - float(p[~pr.gfree].sum())
    if add is not None:
        demand -= float(add[1])
    demand = max(0.0, demand)
    u = min(1.0, demand / pr.a_total) if pr.a_total > 0 else 0.0
    p = np.where(pr.gfree, pr.gavail * u, p)
    n = pr.isl.case.n
    pg = np.bincount(pr.gbus[pr.g_pv], p[pr.g_pv], n)
    pd = ld[0] - np.bincount(pr.gbus[pr.g_pq], p[pr.g_pq], n)
    qd, q = ld[1], None
    if len(pr.q_k):
        q = np.zeros(len(p))
        q[pr.qpf_k] = p[pr.qpf_k] * pr.qpf_tan
        if pr.qv_items:
            q[[k for k, _, _ in pr.qv_items]] = pr.q_last if qv is None else qv
        qd = ld[1] - np.bincount(pr.gbus[pr.q_k], q[pr.q_k], n)
    if add is not None:
        if not len(pr.q_k):
            qd = qd.copy()  # qd masih pandangan ld; ld dikembalikan tanpa tambahan
        pd[add[0]] -= add[1]
        qd[add[0]] -= add[2]
    case = dataclasses.replace(pr.isl.case, pd=pd, qd=qd, pz=ld[2], qz=ld[3], pi=ld[4], qi=ld[5], pg=pg)
    return case, p, ld, q


def hour_inputs(pr: _Isl) -> tuple:
    """(P BESS, q Q(V), MW dibatasi, keadaan kendali) jam konvergen terakhir pulau `pr` sesudah `_solve_hour`: masukan
    `hour_case` yang memberi kasus jam itu persis (`hour_case(pr, f, pb, qv, cut)`, dengan tap dan tingkat tercatat)
    dan posisi kendali akhirnya (`ControlState`, None = tercatat). P BESS, q Q(V), dan MW dibatasi masing-masing None
    bila tidak ada. Hanya baca; berlaku hanya bila `_solve_hour` terakhir untuk pulau itu konvergen (bila tidak,
    nilainya dari jam konvergen sebelumnya). Kontrak untuk pemakai di luar modul ini (VVO); uji
    `test_vvo_hour.test_sebelum_sama_deret_waktu_semua_masukan` menjaganya."""
    return (*pr.last_in, pr.state)


def hour_voltage(pr: _Isl):
    """Tegangan bus kompleks (kasus pulau) jam konvergen terakhir pulau `pr` sesudah `_solve_hour`, pasangan
    `hour_inputs` (solusi kasus `hour_case` jam itu pada posisi kendali akhirnya). Hanya baca: pemanggil tidak boleh
    mengubah larik ini. Kontrak untuk pemakai di luar modul ini (VVO periode)."""
    return pr.last_v


def _state_adm(pr: _Isl, sol) -> tuple:
    """(kasus, admitansi, baris Ybus bus slack) untuk solusi `sol` pulau terkendali. Keadaan selain tercatat
    disimpan bersama baris Ybus-nya (LRU, `ADM_CACHE_MAX`)."""
    st = sol.state
    key = state_key(pr.taps, pr.shunts, st.taps, st.steps)
    if key == pr.rec_key:
        return sol.case, pr.adm, pr.y_ref
    hit = pr.y_refs.pop(key, None)
    if hit is None:
        adm = pr.cache.get(key) or build_admittance(sol.case)
        hit = (adm, adm[0][pr.ref].toarray().ravel())
        while len(pr.y_refs) >= ADM_CACHE_MAX:
            pr.y_refs.pop(next(iter(pr.y_refs)))
    pr.y_refs[key] = hit  # paling baru di belakang
    return sol.case, hit[0], hit[1]


def _store_soc(pr: _Isl, res, r: int) -> None:
    for b in pr.bats:
        res.soc[r, b.out] = b.soc


def _net_load(pr: _Isl, f: np.ndarray) -> float:
    """Beban pulau jam itu (P pada 1 pu) dikurangi P PLTS/PLTB berprofil pulau (sebelum pembatasan)."""
    load = float(f[pr.lcol] @ pr.lmw)
    if len(pr.ren):
        load -= float((pr.gmw[pr.ren] * f[pr.gcol[pr.ren]]).sum())
    return load


def _qv_in_newton(pr: _Isl, f, pb, cut, v0, solve) -> Optional[tuple]:
    """Jam pulau Q(V) dengan Q(V) di dalam Newton native: kasus jam dengan Q pembangkit Q(V) 0 di `qd` dan
    `PFCase.qv`, awal hangat `v0` lalu start datar. Kembalian seperti `run` di `_solve_hour` (q = kurva pada tegangan
    hasil, selesai True), atau None bila tidak konvergen (pemanggil memakai putaran cadangan)."""
    zero = np.zeros(len(pr.qv_items))
    case = gen_q.native_qv_case(hour_case(pr, f, pb, zero, cut)[0], pr.isl, pr.qv_items, zero)
    sol = solve(case, v0)
    if not sol.converged and v0 is not None:
        sol = solve(case, None)
    if not sol.converged:
        return None
    qv = gen_q.item_q(pr.qv_items, np.abs(sol.v))
    case, p, ld, _q = hour_case(pr, f, pb, qv, cut)
    return sol, case, p, ld, qv, True


def _solve_hour(pr: _Isl, f, r: int, tol, max_iter, enforce_q, res, cnet=None, plan=None,
                cancel: Optional[Callable[[], bool]] = None) -> Optional[tuple]:
    """Hitung satu pulau pada baris r dan isi matriks hasil. Kembalian (beban, rugi, slack/selisih) dalam MW, atau
    None bila tidak konvergen (keadaan kendali, Q(V), dan SOC tidak berubah).

    BESS berstrategi: P diminta dan dibatasi per jam (`ts_storage.dispatch`); BESS pangkas cabang memerlukan satu
    hitungan dengan P BESS cabang 0 untuk membaca aliran cabangnya, lalu jam dihitung ulang. Pulau dengan Q(V) dihitung
    dengan Q(V) di dalam Newton (`_qv_in_newton`); bila tidak konvergen, dalam putaran `gen_q.solve_qv` mulai dari q
    akhir jam konvergen terakhir (`cancel` diperiksa di dalamnya; batal melempar `gen_q.Cancelled`)."""
    if pr.ctrl:
        def solve(case, v0):
            return solve_controlled(pr.isl, cnet, plan, case, tol, max_iter, state0=pr.state, v0=v0,
                                    adm_cache=pr.cache)
    else:
        def solve(case, v0):
            return solve_newton(case, tol, max_iter, pr.adm, v0=v0, enforce_q=enforce_q)

    def run(pb, v0, cut=None):
        """(solusi, kasus, P, beban, q Q(V) atau None, Q(V) selesai); awal hangat `v0`, lalu start datar."""
        if not pr.qv_items:
            case, p, ld, _q = hour_case(pr, f, pb, None, cut)
            sol = solve(case, v0)
            if not sol.converged and v0 is not None:
                sol = solve(case, None)
            return sol, case, p, ld, None, True
        warm = [v0]

        def solve_q(qv):
            case = hour_case(pr, f, pb, qv, cut)[0]
            sol = solve(case, warm[0])
            if not sol.converged and warm[0] is not None:
                sol = solve(case, None)
            if sol.converged:
                warm[0] = sol.v
            return sol

        got = _qv_in_newton(pr, f, pb, cut, v0, solve)
        if got is not None:
            return got
        sol, qv, done = solve_qv(solve_q, pr.qv_items, pr.q_last, cancel)
        case, p, ld, _q = hour_case(pr, f, pb, qv, cut)
        return sol, case, p, ld, qv, done

    pb, short, v0 = None, [], pr.last_v
    if pr.bats:
        net_load = _net_load(pr, f)
        pb, short = dispatch(pr.bats, f, net_load)
        if pr.branch_bats:  # hitungan pertama dengan BESS cabang 0 MW: aliran cabang target
            sol0, case0 = run(pb, v0)[:2]
            if not sol0.converged:
                pr.failed.append(r)
                _store_soc(pr, res, r)
                return None
            case0, adm0, _ = _state_adm(pr, sol0) if pr.ctrl else (case0, pr.adm, pr.y_ref)
            sf0 = branch_flows(case0, sol0.v, adm0)[0]
            flows = {i: float(sf0[b.branch_col].real) for i, b in enumerate(pr.bats) if b.branch_col >= 0}
            pb, short = dispatch(pr.bats, f, net_load, flows)
            v0 = sol0.v  # hitungan kedua dari tegangan hitungan pertama
    sol, case, p, ld, qv, q_done = run(pb, v0)
    if not sol.converged:
        pr.failed.append(r)
        _store_soc(pr, res, r)
        return None
    cut = None
    if pr.curt_on:
        def measure(out) -> Hour:
            c, _adm, y = _state_adm(pr, out[0]) if pr.ctrl else (out[1], pr.adm, pr.y_ref)
            return Hour(out, _p_rest(c, out[0].v, y, pr.ref), np.abs(out[0].v[pr.ren_bus]))

        warm = [sol.v]

        def again(trial) -> Optional[Hour]:
            out = run(pb, warm[0], trial)
            if not out[0].converged:
                return None
            warm[0] = out[0].v
            return measure(out)

        got = curtail_hour(measure((sol, case, p, ld, qv, q_done)), again, p[pr.ren].copy(), pr.slack_cap,
                           OVER_TOL_MW, pr.ren_pq, pr.v_lim)
        if got.cut.any():
            cut = got.cut
            sol, case, p, ld, qv, q_done = got.hour.out
            pr.curt_log.append((r, cut, got.surplus, got.voltage, got.v_open))
        if got.stuck.any():
            pr.stuck_log.append((r, got.stuck))
        if got.v_failed:
            pr.v_failed.append(r)
    if qv is not None:
        pr.q_last = qv
        if not q_done:
            pr.qv_open.append(r)
    if sol.q_unsettled:
        pr.q_open.append(r)
    adm, y_ref = pr.adm, pr.y_ref
    if pr.ctrl:
        st = sol.state
        if st.skipped:  # habis putaran: dihitung pada posisi awal jam itu (state.taps/steps = posisi awal)
            pr.hunted.append(r)
        before = pr.positions()
        pr.state = ControlState(taps=dict(st.taps), steps=dict(st.steps))
        key = pr.positions()
        now_pos = np.array(key[0] + key[1], dtype=float)
        pr.ops += np.abs(now_pos - np.array(before[0] + before[1], dtype=float))  # jam berayun: selisih nol
        res.ctrl_pos[r, pr.ctrl_col] = now_pos
        case, adm, y_ref = _state_adm(pr, sol)
    if pr.bats:
        for b, x in zip(pr.bats, pb):
            if not b.idle:
                advance(b, float(x))
        for i in short:
            pr.bats[i].short.append(r)
        _store_soc(pr, res, r)
    pr.last_in = (pb, qv, cut)
    V = sol.v
    pr.last_v = V
    vm = np.abs(V)
    res.vm[r, pr.out_bus] = vm[pr.in_bus]
    sf, st = branch_flows(case, V, adm)
    res.loading[r, pr.out_br] = branch_loading(pr.isl, case, sf, st)
    ref = pr.ref
    # P pembangkitan bus slack = injeksi ke jaringan + beban bersih bus itu (pembangkit berprofil sudah dikurangkan)
    p_rest = _p_rest(case, V, y_ref, ref)
    if p_rest < -pr.slack_cap - OVER_TOL_MW:
        pr.over.append(r)
        pr.over_why.append((got.surplus_left or PASSES) if pr.curt_on else "mati" if not pr.curt_opt else NO_ROOM)
    gp = np.where(pr.g_slack_free, p_rest * pr.shares, p)
    res.gen_p[r, pr.out_gen] = gp
    owned = bool(pr.shares.any())
    load = float(ld[0].sum() + ld[2] @ vm**2 + ld[4] @ vm)
    loss = float((sf + st).real.sum())  # shunt kasus tanpa konduktansi (gs = 0), seperti rugi aliran daya biasa
    return load, loss, 0.0 if owned else p_rest


def _p_rest(case, V: np.ndarray, y_ref: np.ndarray, ref: int) -> float:
    """P pembangkitan bus slack (MW) = injeksi ke jaringan + beban bersih bus itu (pembangkit berprofil sudah
    dikurangkan)."""
    s_ref = V[ref] * np.conj(y_ref @ V) * case.base_mva
    vm = abs(V[ref])
    return float(s_ref.real) + float(case.pd[ref] + case.pz[ref] * vm ** 2 + case.pi[ref] * vm)


def _hour_island(pr: _Isl, f: np.ndarray, pos: Optional[np.ndarray] = None, inp: tuple = (None, None, None)) -> IslandPlan:
    """Pulau pada jam dengan nilai profil `f`: kasus, beban, dan P pembangkit jam itu, untuk dibangun per elemen oleh
    pandapower (ZIP, trafo, dan batas Q sama dengan aliran daya biasa). `pos`: posisi kendali jam itu (urutan kolom
    pulau di `ctrl_keys`); trafo OLTC dan shunt terkendali diganti dengan posisi tap dan tingkat itu. `inp`: (P BESS,
    q Q(V), MW dibatasi) jam itu (`_Isl.last_in`); Q mode Q per jam dipakai sebagai `GenSlot.q` (sgen pandapower)."""
    case, p, _ld, q = hour_case(pr, f, *inp)
    loads = [(d, mw * f[c], mvar * f[c]) for (d, mw, mvar), c in zip(pr.isl.loads, pr.load_col)]
    gens = [dataclasses.replace(s, p=float(v), q=0.0 if q is None else float(q[k]))
            for k, (s, v) in enumerate(zip(pr.isl.gens, p))]
    extra = {}
    if pos is not None and len(pos):
        branches = list(pr.isl.branches)
        for t, v in zip(pr.taps, pos):
            branches[t.k] = ("trafo", dataclasses.replace(t.trafo, tap_pos=float(v)))
        step = {c.cap.id: int(v) for c, v in zip(pr.shunts, pos[len(pr.taps):])}
        extra = {"branches": branches,
                 "caps": [dataclasses.replace(c, step=step[c.id]) if c.id in step else c for c in pr.isl.caps]}
    return dataclasses.replace(pr.isl, case=case, loads=loads, gens=gens, **extra)


def _compare_hour(plan, res, r: int, case, v: np.ndarray, other: np.ndarray) -> dict:
    """Bandingkan hasil deret waktu baris `r` satu pulau dengan tegangan pandapower `other` (urutan bus kasus). Besar
    tegangan diambil dari matriks `res.vm` yang dilaporkan (dipetakan lewat id bus, termasuk anggota saklar); sudut
    dari tegangan kompleks `v` penyelesaian jam itu. Toleransi besar tegangan ditambah pembulatan float32. Bus yang
    tegangannya kosong dilewati: selisih pada bus lain tetap berarti tidak cocok, dan "reason" (tidak dapat
    dipastikan) hanya bila tidak ada bus terbanding yang berbeda."""
    idx = {b: i for i, b in enumerate(case.bus_ids)}
    alias = plan.topo.alias if plan.topo is not None else {}
    dv = np.zeros(case.n)
    missing = []
    for col, b in enumerate(res.bus_ids):
        i = idx.get(alias.get(b, b))
        if i is not None:
            d = abs(abs(other[i]) - float(res.vm[r, col]))
            if np.isfinite(d):
                dv[i] = max(dv[i], d)
            else:
                missing.append(b)
    finite = np.isfinite(v) & np.isfinite(other)
    missing += [case.bus_ids[int(i)] for i in np.flatnonzero(~finite)]
    dva = np.zeros(case.n)
    dva[finite] = np.abs(np.degrees(np.angle(v[finite] / other[finite])))
    limit = pp_pf.CC_DV_PU + FLOAT32_TOL_PU
    worst = int(np.argmax(np.maximum(dv / limit, dva / pp_pf.CC_DVA_DEG)))
    dv_max, dva_max = float(dv.max()), float(dva.max())
    ok = bool(dv_max <= limit and dva_max <= pp_pf.CC_DVA_DEG)
    if missing and ok:
        return {"dv_pu": None, "dva_deg": None, "bus": missing[0], "ok": False, "reason": "hasil deret waktu kosong"}
    return {"dv_pu": dv_max, "dva_deg": dva_max, "bus": case.bus_ids[worst], "ok": ok}


def _missing_issue(cc: dict) -> Issue:
    """PF15 bila tegangan deret waktu suatu bus kosong (NaN) pada jam yang dicek, sedangkan pandapower menghitungnya."""
    return Issue(
        "caution", "PF15", f"Cek silang antarmesin tidak dapat dipastikan di {code(cc['bus'])}",
        f"Tegangan bus {code(cc['bus'])} tidak terhitung pada hasil deret waktu, sedangkan pandapower menghitungnya. "
        "Periksa data model sebelum mempercayai hasil.",
        "bus", str(cc["bus"]),
    )


def _crosscheck(net, cnet, plan, preps, P, res, extremes, tol, max_iter, cancel) -> Optional[tuple]:
    """Cek silang hasil jam beban total tertinggi dan terendah (`extremes`: (beban, baris, [(V, masukan jam)] per
    pulau)) dengan
    pandapower, pada posisi tap dan tingkat shunt jam itu tanpa pengendali. Kembalian (ringkasan atau None, temuan
    PF15, kalimat asumsi), atau None bila dibatalkan."""
    picked = {r: volts for _load, r, volts in extremes}
    small = [pr for pr in preps if pr.isl.case.n <= CC_MAX_BUS]
    if not small:
        return None, [], f"Cek silang tidak dijalankan: semua pulau lebih dari {fm(CC_MAX_BUS)} bus."
    # pada posisi kendali yang tersimpan per jam: pandapower tanpa pengendali dan tanpa slack terdistribusi
    plain = dataclasses.replace(plan, options=dataclasses.replace(
        plan.options, tap_control=False, shunt_control=False, distributed_slack=False,
    ))
    checks, issues = [], []
    for r, volts in picked.items():
        hour = res.start + r
        for pr, (v, inp) in zip(preps, volts):
            if pr.isl.case.n > CC_MAX_BUS:
                continue
            if cancel is not None and cancel():
                return None
            isl = _hour_island(pr, P[r], res.ctrl_pos[r, pr.ctrl_col], inp)
            sol = pp_pf.solve_island(isl, cnet, plain, tol, max_iter)
            if sol.converged:
                cc = _compare_hour(plan, res, r, isl.case, v, sol.v)
            else:  # tanpa "reason": _crosscheck_issue menyebut mesin pembanding tidak konvergen
                cc = {"dv_pu": None, "dva_deg": None, "bus": isl.case.bus_ids[0], "ok": False}
            cc["engine"] = "pandapower"
            if not cc["ok"]:
                issue = _crosscheck_issue(isl, cc) if cc.get("reason") is None else _missing_issue(cc)
                issues.append(dataclasses.replace(
                    issue, det=f"Pada jam ke-{fm(hour)} ({hour_label(res.year, hour)}): {issue.det}",
                ))
                if not sol.converged:
                    cc["reason"] = "pandapower tidak konvergen"
            checks.append(dict(cc, hour=hour))
    # selisih terukur didahulukan: "tidak dapat dipastikan" hanya bila tidak ada pulau yang benar-benar tidak cocok
    mismatch = [c for c in checks if not c["ok"] and "reason" not in c]
    worst = max(mismatch or checks, key=_crosscheck_severity)
    meta = {k: worst[k] for k in ("ok", "engine", "dv_pu", "dva_deg", "bus")}
    if not meta["ok"] and worst.get("reason"):
        meta["reason"] = worst["reason"]
    if plan.topo is not None and meta["bus"] in _star_of(plan.topo):
        t3 = _star_of(plan.topo)[meta["bus"]]
        meta["bus"] = next(t.hv for t in net.trafo3s if t.id == t3)
    meta["hours"] = [res.start + r for r in picked]
    meta["checks"] = checks
    listed = " dan ".join(f"jam ke-{fm(h)} ({hour_label(res.year, h)})" for h in meta["hours"])
    skipped = meta["skipped"] = len(preps) - len(small)
    note = f"Cek silang dengan pandapower pada jam beban total tertinggi dan terendah: {listed}."
    if skipped:
        note += f" {fm(skipped)} pulau lebih dari {fm(CC_MAX_BUS)} bus tidak dicek."
    return meta, issues, note


def _statistics(res: TimeSeriesResult, lim) -> tuple:
    """(bus_stats, branch_stats), tervektor, atas semua jam ketika nilai elemen itu terhitung (NaN dilewati): jam
    yang gagal di satu pulau tetap dipakai untuk elemen pulau lain. Nilai float32 dibulatkan supaya nilai tepat di
    batas (mis. 0,95) tidak terhitung melewatinya. Elemen tanpa nilai di semua jam tidak tercatat."""
    hour = res.start + np.arange(res.hours)

    def table(matrix, keys, nd):
        m = np.round(matrix.astype(float), nd)
        has = np.flatnonzero(np.isfinite(m).any(axis=0))
        return [keys[i] for i in has], m[:, has]

    bus_stats: dict = {}
    keys, v = table(res.vm, res.bus_ids, 6)
    if keys:
        lo, hi = np.nanargmin(v, axis=0), np.nanargmax(v, axis=0)
        col = np.arange(len(keys))
        low, high = (v < lim.v_caution_low).sum(axis=0), (v > lim.v_caution_high).sum(axis=0)
        for k, a, ha, b, hb, nl, nh in zip(keys, v[lo, col], hour[lo], v[hi, col], hour[hi], low, high):
            bus_stats[k] = BusStat(float(a), int(ha), float(b), int(hb), int(nl), int(nh))
    branch_stats: dict = {}
    keys, pct = table(res.loading, res.branch_keys, 4)
    if keys:
        top = np.nanargmax(pct, axis=0)
        over = (pct >= lim.load_alarm).sum(axis=0)
        for k, a, h, n in zip(keys, pct[top, np.arange(len(keys))], hour[top], over):
            branch_stats[k] = BranchStat(float(a), int(h), int(n))
    return bus_stats, branch_stats


def _energy(res: TimeSeriesResult, net) -> EnergySummary:
    rows = np.flatnonzero(res.ok)
    load, loss = float(res.load_mw[rows].sum()), float(res.loss_mw[rows].sum())
    rest = float(res.rest_mw[rows].sum())
    p = res.gen_p[rows]
    has = np.isfinite(p).any(axis=0)
    total = np.nansum(p, axis=0)
    gen_mwh = {g: float(total[i]) for i, g in enumerate(res.gen_ids) if has[i]}
    type_of = {g.id: g.tp for g in net.gens}
    type_mwh: dict = {}
    for g, v in gen_mwh.items():
        type_mwh[type_of[g]] = type_mwh.get(type_of[g], 0.0) + v
    positive = np.nansum(np.maximum(p, 0.0), axis=0)
    gen_pos = {g: float(positive[i]) for i, g in enumerate(res.gen_ids) if has[i]}
    rest_pos = float(res.rest_pos_mw[rows].sum())
    produced = sum(gen_pos.values()) + rest_pos
    peak = int(rows[np.argmax(res.load_mw[rows])]) if len(rows) else None
    curt_mwh = {}
    if res.curt_mw.shape[1]:
        cut = np.nansum(res.curt_mw[rows].astype(float), axis=0)
        curt_mwh = {g: float(cut[i]) for i, g in enumerate(res.gen_ids) if cut[i] > 0}
    bess_mwh = {}
    for b in res.bess_ids:
        i = res.gen_ids.index(b)
        if has[i]:
            bess_mwh[b] = (float(positive[i]), float(np.nansum(np.maximum(-p[:, i], 0.0))))
    return EnergySummary(
        load, loss, loss / load * 100.0 if load > 0 else None, gen_mwh, type_mwh, rest,
        sum(v for g, v in gen_pos.items() if type_of[g] in RENEWABLE) / produced if produced > 0 else None,
        None if peak is None else float(res.load_mw[peak]), None if peak is None else res.start + peak,
        int(res.hours - len(rows)), gen_pos, rest_pos, bess_mwh, curt_mwh,
    )


def _store_curtailment(preps: list, res: TimeSeriesResult) -> None:
    """`curt_mw` dan `curt_why` dari catatan per jam; nol kolom bila tidak ada pembatasan sama sekali."""
    if not any(pr.curt_log for pr in preps):
        return
    curt = np.where(np.isnan(res.gen_p), np.nan, 0.0).astype(np.float32)
    why: dict = {}
    for pr in preps:
        cols = pr.out_gen[pr.ren]
        for r, cut, surplus, voltage, _open in pr.curt_log:
            curt[r, cols] = cut
            for c, s_, v_ in zip(cols, surplus, voltage):
                if s_:
                    why.setdefault(res.gen_ids[c], set()).add(SURPLUS)
                if v_:
                    why.setdefault(res.gen_ids[c], set()).add(VOLTAGE)
    res.curt_mw = curt
    order = (SURPLUS, VOLTAGE)
    res.curt_why = {g: tuple(x for x in order if x in why[g]) for g in res.gen_ids if g in why}


def _ts04_tail(why: list) -> str:
    """Kalimat penutup TS04 menurut alasan syarat TS04 tersisa per jam (`_Isl.over_why`)."""
    if all(w == "mati" for w in why):
        return "PLTS/PLTB tidak dibatasi karena opsi Batasi PLTS/PLTB mati."
    text = {
        NO_ROOM: "tidak ada lagi P PLTS/PLTB berprofil pulau ini yang dapat dibatasi",
        PASSES: f"batas {fm(CURT_SURPLUS_PASSES)} hitungan ulang pembatasan tercapai sebelum surplus habis",
        FAILED: "hitungan ulang pembatasan tidak konvergen (dipakai hasil konvergen terakhir)",
    }
    parts = [f"pada {fm(why.count(w))} jam {t}" for w, t in text.items() if why.count(w)]
    return "Pembatasan PLTS/PLTB sudah dicoba: " + "; ".join(parts) + "."


def _ts08(preps: list, res: TimeSeriesResult, v_lim: float) -> Optional[Issue]:
    """TS08 atas jam `ok` (seperti ringkasan energi): PLTS/PLTB dibatasi (MWh, jumlah jam, alasan), PLTS/PLTB yang
    tegangan busnya tidak turun dengan pembatasan (P dibiarkan penuh), dan jam hitungan ulang pembatasan tegangan yang
    tidak konvergen; paling banyak `LIST_MAX` pembangkit, MWh terbesar dulu. None bila tidak ada yang disebut."""
    rows = np.flatnonzero(res.ok)
    ok = set(rows.tolist())
    n_gen = len(res.gen_ids)
    if res.curt_mw.shape[1]:
        m = res.curt_mw[rows].astype(float)
        mwh = np.nansum(m, axis=0)
        n_h = (np.nan_to_num(m) > 0).sum(axis=0)
    else:
        mwh, n_h = np.zeros(n_gen), np.zeros(n_gen, dtype=int)
    v_open, stuck = np.zeros(n_gen, dtype=int), np.zeros(n_gen, dtype=int)
    failed = 0
    for pr in preps:
        cols = pr.out_gen[pr.ren]
        for r, _cut, _s, _v, still in pr.curt_log:
            if r in ok:
                v_open[cols[still]] += 1
        for r, mask in pr.stuck_log:
            if r in ok:
                stuck[cols[mask]] += 1
        failed += sum(1 for r in pr.v_failed if r in ok)
    hit = [i for i in np.argsort(-mwh, kind="stable") if n_h[i] > 0 or stuck[i] > 0]
    if not hit and not failed:
        return None
    reason = {SURPLUS: "surplus", VOLTAGE: "tegangan tinggi"}
    parts = []
    for i in hit[:LIST_MAX]:
        g = res.gen_ids[i]
        bits = []
        if n_h[i]:
            text = (f"{fm(float(mwh[i]), 1)} MWh pada {fm(int(n_h[i]))} jam, karena "
                    + " dan ".join(reason[x] for x in res.curt_why.get(g, ())))
            if v_open[i]:
                text += f" (tegangan bus tetap di atas batas pada {fm(int(v_open[i]))} jam meski dibatasi)"
            bits.append(text)
        if stuck[i]:
            bits.append(f"tegangan tidak turun dengan pembatasan; P dibiarkan penuh pada {fm(int(stuck[i]))} jam")
        parts.append(f"{code(g)}: " + ", ".join(bits))
    more = f"; dan {fm(len(hit) - LIST_MAX)} pembangkit lainnya" if len(hit) > LIST_MAX else ""
    curt = [i for i in hit if n_h[i]]
    used = {x for g in res.curt_why.values() for x in g}
    notes = ([" Surplus: bus slack tidak dapat menyerap kelebihan pembangkitan (kondisi TS04); kekurangan serap dibagi "
              "pro rata P jam itu."] if SURPLUS in used else []) + (
        [f" Tegangan tinggi: tegangan bus PQ pembangkit di atas batas perhatian {fm(v_lim, 2)} pu."]
        if VOLTAGE in used or stuck.any() else [])
    if failed:
        notes.append(f" Hitungan ulang pembatasan tegangan tidak konvergen pada {fm(failed)} jam; jam itu memakai "
                     "hitungan konvergen dengan P terbesar yang tegangannya tidak di atas batas, atau hitungan konvergen "
                     "terakhir bila tidak ada.")
    if curt:
        msg = f"PLTS/PLTB dibatasi: {fm(len(curt))} pembangkit, {fm(float(mwh[curt].sum()), 1)} MWh"
    elif stuck.any():
        msg = "PLTS/PLTB tidak dibatasi: tegangan tidak turun dengan pembatasan"
    else:
        msg = "Pembatasan tegangan PLTS/PLTB tidak konvergen"
    body = ("; ".join(parts) + more + ".") if parts else ""
    if hit:
        return _issue("TS08", msg, (body + "".join(notes)).strip(), "gen", res.gen_ids[hit[0]])
    pr = next(pr for pr in preps if pr.v_failed)
    return _issue("TS08", msg, "".join(notes).strip(), "bus", pr.isl.case.bus_ids[pr.ref])


def _curtail_assumptions(res: TimeSeriesResult, pf: PowerFlowOptions) -> list:
    """Asumsi pembatasan PLTS/PLTB (kosong bila tidak ada pembatasan)."""
    if not res.curt_why:
        return []
    tol = fm(CURT_V_TOL_PU, 3)
    return [
        "Pembatasan PLTS/PLTB berprofil per pulau per jam, sesudah P BESS jam itu ditetapkan: bila bus slack tidak dapat "
        "menyerap surplus (kondisi TS04), kekurangan serap dibagi pro rata P jam itu dan jam dihitung ulang paling "
        f"banyak {fm(CURT_SURPLUS_PASSES)} kali; lalu PLTS/PLTB di bus PQ yang tegangannya di atas "
        f"{fm(pf.limits.v_caution_high, 2)} pu + {tol} pu dibatasi dengan metode sekan (hitungan pada P penuh, 75 %, lalu "
        f"interpolasi linear ke batas, dapat menaikkan P kembali; paling banyak {fm(CURT_V_PASSES)} hitungan per jam; "
        f"selesai bila tegangan dalam ±{tol} pu dari batas). Semua PLTS/PLTB peka di atas batas pada satu pulau dibatasi "
        "dengan satu pecahan P penuh bersama; syarat selesai memakai tegangan tertinggi di antara bus mereka. Jam itu "
        "memakai P terbesar yang dicoba dengan tegangan tidak di atas batas. Bila tegangan bus hampir tidak turun dari P "
        "penuh ke 75 %, pembatasan tidak menolong dan P dibiarkan penuh (TS08). Energi dan porsi terbarukan memakai P "
        "sesudah pembatasan."
    ]


def _ts09(pr: _Isl, b, year: int, start: int) -> Issue:
    """TS09: target pangkas BESS `b` tidak tercapai pada jam `b.short` (sisa akhir urutannya di atas target `b`)."""
    if b.branch_col >= 0:
        kind, e = pr.isl.branches[b.branch_col]
        what = f"aliran cabang {kind}:{e.id}"
    else:
        what = "beban neto pulau"
    who = ", ".join(x.name for x in pr.bats if x.group == b.group and not x.idle)
    return _issue(
        "TS09", f"Target pangkas {b.name} tidak tercapai",
        f"Pada {fm(len(b.short))} jam {what} tetap di atas target {_num_text(b.target)} MW karena SOC atau daya "
        f"{who} kurang: {_hours_text(year, start, b.short)}. Yang dihitung hanya kekurangan pangkas puncak; isi lembah "
        "yang tidak tercapai tidak dicatat.",
        "gen", b.id,
    )


def _stage3_assumptions(preps: list, bess_notes: list) -> list:
    """Asumsi BESS berstrategi dan mode Q per jam (kosong bila model tanpa data itu)."""
    out = []
    bats = [b for pr in preps for b in pr.bats]
    if bats:
        text = (
            "BESS berstrategi: P > 0 membuang. Efisiensi satu arah = akar efisiensi bolak-balik; buang SOC − P/(η E), "
            "isi SOC + |P| η / E. Daya diminta dipotong ke ±daya BESS lalu ke ruang SOC (SOC min sampai SOC maks); SOC "
            "dicatat sesudah jam itu dan jam gagal tidak mengubahnya."
        )
        modes = {b.mode for b in bats if not b.idle}
        if "jadwal" in modes:
            text += " Jadwal: P = profil BESS(t) × daya."
        if "pangkas" in modes:
            text += (" Pangkas puncak: buang bila beban neto pulau (beban pada 1 pu dikurangi PLTS/PLTB berprofil) di "
                     "atas target, isi bila di bawah target lembah; semua BESS pangkas beban pulau satu pulau "
                     "melayani sisa berurutan (urutan model), masing-masing menurut targetnya.")
        text += (" Kausal, jam demi jam, tanpa melihat ke depan. Kolom P BESS berstrategi tidak dipakai; P BESS "
                 "diperlakukan seperti pembangkit berprofil, juga di bus slack.")
        if any(b.branch_col >= 0 and not b.idle for b in bats):
            text += (" Pangkas cabang: setiap jam dihitung dua hitungan, pertama dengan BESS cabang 0 MW untuk membaca "
                     "aliran cabang target menuju sisi BESS (besarnya saja bila cabang di jaring tertutup, TS12), lalu "
                     "dengan P BESS; aliran berbalik membuat BESS mengisi; kepekaan aliran cabang terhadap P BESS "
                     "dianggap 1, sehingga aliran hasil dapat sedikit berbeda dari target. BESS dengan cabang target "
                     "sama melayani sisa aliran berurutan (urutan model).")
        out.append(text)
        if bess_notes:
            out.append("Nilai bawaan BESS dipakai: " + "; ".join(bess_notes) + ".")
    if any(len(pr.q_k) for pr in preps):
        out.append(
            "Mode Q per jam: faktor daya tetap dihitung dari P jam itu; Q(V) diselesaikan per jam di dalam Newton "
            "native (awal hangat dari jam konvergen sebelumnya); bila tidak konvergen, dengan putaran teredam "
            f"(redaman {fm(QV_DAMP, 1)}, paling banyak {fm(gen_q.QV_MAX_ITER)} hitungan, toleransi "
            f"{fm(QV_TOL_MVAR, 2)} Mvar) mulai dari Q akhir jam konvergen sebelumnya."
        )
    return out


def _ts05(plan, net, pf) -> Optional[Issue]:
    """TS05 bila kontrol otomatis yang tidak dijalankan deret waktu (kini hanya slack terdistribusi) diminta dan
    datanya ada."""
    data = control_data(plan, net)
    hit = [
        (name, effect) for key, name, effect in CONTROLS
        if key != "enforce_q_limits" and key not in TS_CONTROLS and getattr(pf, key) and data[key]
    ]
    if not hit:
        return None
    names = [n for n, _ in hit]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " dan " + names[-1]
    return _issue(
        "TS05", f"{listed[:1].upper() + listed[1:]} tidak dijalankan",
        f"Deret waktu tidak menjalankan {listed}, sehingga {'; '.join(e for _, e in hit)} pada setiap jam.",
    )


def _assumptions(plan, net, opt: TimeSeriesOptions, pf: PowerFlowOptions, year: int, start: int, hours: int) -> list:
    last = start + max(hours, 1) - 1
    period = (
        f"Periode {fm(hours)} jam: jam ke-{fm(start)} ({hour_label(year, start)}) sampai jam ke-{fm(last)} "
        f"({hour_label(year, last)}) tahun varian {year}; satu tahun 8.760 jam, 29 Februari dilewati."
    )
    if hours < int(opt.hours):
        period += f" Periode {fm(int(opt.hours))} jam dipotong di jam ke-8.759 (31 Des 23:00)."
    out = [
        period,
        f"Beban: P = P dasar x pertumbuhan {fm(plan.growth, 3)} (tahun {year}) x profil(t); Q mengikuti faktor yang sama "
        "dan pembagian ZIP tetap. Beban tanpa profil memakai profil beban model, atau tip-campuran.",
        "Pembangkit berprofil (PLTS dan PLTB tanpa profil memakai tip-pv dan tip-angin): P = kapasitas x profil(t), "
        "tetap; faktor ketersediaan tidak dipakai. Kolom P pembangkit menang atas profil. Pembangkit lain tanpa kolom P "
        "dibagi pro rata kapasitas tersedia terhadap sisa beban setiap jam. P bus slack (rugi dan selisih) dibagi pro "
        "rata ke pembangkit tanpa profil di bus slack; bila tidak ada, dicatat sebagai slack/selisih. BESS tanpa "
        "strategi memakai kolom P di luar bus slack; BESS tanpa kolom P, atau di bus slack, 0 MW.",
        "Newton-Raphson native per jam: jam pertama dari start datar, jam berikutnya dari tegangan jam konvergen "
        "terakhir; jam yang gagal diulang dari start datar. Bila opsinya aktif, kendali tap dan shunt dijalankan per jam "
        "dan matriks admitansi pulau disusun ulang hanya bila posisi tap atau tingkat shunt berubah; slack "
        "terdistribusi tidak dijalankan. Batas daya reaktif "
        + ("diberlakukan." if pf.enforce_q_limits else "tidak diberlakukan."),
    ]
    run = [name for key, name in (("tap_control", "OLTC"), ("shunt_control", "kendali tingkat shunt"))
           if any(getattr(i.controls, "taps" if key == "tap_control" else "shunts") for i in plan.islands
                  if i.status == "ready")]
    if run:
        out.append(
            f"{' dan '.join(run)} dijalankan per jam dengan aturan pengendali pandapower (paling banyak "
            f"{fm(CTRL_MAX_STEPS)} langkah per jam): jam pertama mulai dari posisi tercatat model, jam berikutnya dari "
            "posisi akhir jam konvergen terakhir. Operasi = jumlah perubahan posisi antarjam. Jam yang kendalinya tidak "
            "mencapai keadaan tetap dihitung pada posisi awal jam itu (TS07)."
        )
    if opt.pf.dispatch:
        out.append(
            f"Dispatch pengguna ({fm(len(opt.pf.dispatch))} pembangkit) diabaikan: isian itu berlaku untuk satu keadaan, "
            "bukan untuk setiap jam."
        )
    if opt.pf.level != 1.0:
        out.append(f"Level beban {fm(opt.pf.level * 100, 0)} % diabaikan; tingkat beban mengikuti profil.")
    if opt.pf.engine not in (None, "native"):
        out.append(f"Mesin {opt.pf.engine} tidak dipakai; deret waktu selalu memakai mesin native.")
    out += [a for a in plan.assumptions if not a.startswith("Beban berdaya konstan")]
    return out

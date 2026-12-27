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
from ..core.profiles import HOURS, TYPICAL, assigned, hour_label, hourly, lookup
from ..core.topology import Winding
from ..core.validate import Issue
from ..fmt import code, fm
from . import pp_pf
from .admittance import branch_flows, build_admittance
from .convert import IslandPlan, build_plan, ctrl_subject, recorded_tap, slack_shares
from .external import PandapowerEngine
from .manager import CONTROLS, control_data
from .native import solve_newton
from .native_ctrl import CTRL_MAX_STEPS, solve_controlled, state_key
from .postprocess import (
    _crosscheck_issue, _crosscheck_severity, _star_of, _typical_used, branch_loading, model_hash, topology_issue_refs,
)
from .schema import PQ, PV, REF, ControlState, PowerFlowOptions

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
    terdistribusi tidak dipakai."""

    start: int = 0
    hours: int = 24
    pf: PowerFlowOptions = field(default_factory=PowerFlowOptions)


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
    pulau itu gagal), `ctrl_ops` (kunci -> jumlah operasi), dan `ctrl_start` (kunci -> posisi tercatat model)."""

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

    @property
    def ctrl(self) -> bool:
        return bool(self.taps or self.shunts)

    def positions(self) -> tuple:
        """`state_key` keadaan sekarang: (posisi tap per OLTC, tingkat per shunt)."""
        st = self.state
        return self.rec_key if st is None else state_key(self.taps, self.shunts, st.taps, st.steps)


def run_time_series(
    net: Network,
    year: int,
    options: Optional[TimeSeriesOptions] = None,
    *,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
    now: Optional[datetime] = None,
) -> Optional[TimeSeriesResult]:
    """Hitung aliran daya per jam pada periode `options` tahun varian `year`. Model tidak diubah.

    progress(selesai, jumlah) dipanggil setelah setiap jam; cancel() diperiksa sebelum setiap jam dan bila bernilai
    True hitungan berhenti dan fungsi mengembalikan None. Kegagalan numerik tidak melempar galat."""
    t0 = time.perf_counter()
    opt = options or TimeSeriesOptions()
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
    issues = list(plan.issues)
    ready = [isl for isl in plan.islands if isl.status == "ready"] if not plan.blocked else []

    # ---- profil per elemen, nilai per jam (dinormalkan bila maksimumnya > 1)
    cols: dict = {}
    series: list = []

    def prof_col(pid: str) -> int:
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
    for isl in ready:
        preps.append(_prepare(net, isl, res, topo, gen_of, prof_col, issues, used_typical))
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

    # ---- per jam
    tol, max_iter, enforce_q = pf.tolerance, pf.max_iter, bool(pf.enforce_q_limits)
    # cek silang: tegangan kompleks hasil jam beban total tertinggi dan terendah sejauh ini: (beban, baris, V per pulau)
    peak = trough = None
    for r in range(hours):
        if cancel is not None and cancel():
            return None
        f = P[r]
        hour_ok = bool(preps)
        load = loss = rest = rest_pos = 0.0
        for pr in preps:
            out = _solve_hour(pr, f, r, tol, max_iter, enforce_q, res, cnet, plan)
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
                peak = (stored, r, [pr.last_v for pr in preps])
            if trough is None or stored < trough[0]:
                trough = (stored, r, [pr.last_v for pr in preps])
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
            issues.append(_issue(
                "TS04", f"Pembangkitan berlebih di slack {code(sb)}",
                f"Pada {fm(len(pr.over))} jam bus slack menyerap daya melampaui kapasitas tersedia pembangkit tanpa "
                f"profil di bus itu ({fm(pr.slack_cap, 1)} MW); jam pertama {_hours_text(year, start, pr.over[:1])}. "
                "Pembatasan daya pembangkit berprofil belum dimodelkan.",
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
        for u, fields in _typical_used(isl):
            issues.append(Issue(
                "info", "PF18", f"{u.label} memakai nilai tipikal", "Data kosong diisi nilai tipikal: " + ", ".join(fields) + ".",
                u.kind, u.id,
            ))
    if topo is not None and (topo.members or topo.stars):
        issues = topology_issue_refs(issues, topo)
    issues.sort(key=lambda i: -SEVERITY_RANK[i.sev])
    res.issues = issues
    res.assumptions = _assumptions(plan, net, opt, pf, year, start, hours) + ([cc_note] if cc_note else [])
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
            "f_hz": plan.f_hz,
            "vm_setpoint": pf.vm_setpoint,
            "availability": dict(pf.availability),
            "limits": asdict(pf.limits),
        },
    }
    return res


def _prepare(net, isl, res, topo, gen_of, prof_col, issues, used_typical) -> _Isl:
    """Indeks dan larik per pulau, penugasan profil, dan temuan TS02."""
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
    for j, s in enumerate(isl.gens):
        g = gen_of[s.id]
        gbus[j], gavail[j] = idx[s.bus], s.avail
        pid, src = assigned(net, "gen", g)
        if g.tp == "bess" and g.prof:
            used = "0 MW karena berada di bus slack" if s.at_slack else f"{_num_text(s.p)} MW"
            issues.append(_issue(
                "TS02", f"{s.name}: profil BESS diabaikan",
                f"Profil {g.prof} pada BESS belum dipakai pada tahap ini; BESS dihitung {used}.", "gen", s.id,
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
        kind = int(case.kind[gbus[j]])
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
    out_br = [kcol[f"trafo3:{e.trafo3}:{e.side}" if isinstance(e, Winding) else f"{kind}:{e.id}"] for kind, e in isl.branches]
    gcolumn = {g: i for i, g in enumerate(res.gen_ids)}
    adm = build_admittance(case)
    ref = int(np.flatnonzero(case.kind == REF)[0])
    return _Isl(
        isl, adm, ref,
        lcol, lp, lmw, gcol, gmw, gfree, gavail, gbus, g_pv, g_pq, g_slack_free, shares,
        float(gavail[gfree].sum()), float(sum(s.avail for s in unprof)),
        np.array(out_bus, dtype=int), np.array(in_bus, dtype=int), np.array(out_br, dtype=int),
        np.array([gcolumn[s.id] for s in isl.gens], dtype=int), adm[0][ref].toarray().ravel(), load_col,
    )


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


def hour_case(pr: _Isl, f: np.ndarray) -> tuple:
    """(kasus pulau pada jam dengan nilai profil `f`, P per pembangkit (MW, urutan isl.gens; pembangkit tanpa profil
    di bus slack bernilai P pro rata yang tidak dipakai), beban bus tanpa injeksi pembangkit (6, n))."""
    lf = f[pr.lcol]
    ld = np.tensordot(lf, pr.lp, axes=(0, 1))  # (6, n)
    p = np.where(pr.gcol >= 0, pr.gmw * f[np.maximum(pr.gcol, 0)], pr.gmw)
    demand = max(0.0, float(lf @ pr.lmw) - float(p[~pr.gfree].sum()))
    u = min(1.0, demand / pr.a_total) if pr.a_total > 0 else 0.0
    p = np.where(pr.gfree, pr.gavail * u, p)
    n = pr.isl.case.n
    pg = np.bincount(pr.gbus[pr.g_pv], p[pr.g_pv], n)
    pd = ld[0] - np.bincount(pr.gbus[pr.g_pq], p[pr.g_pq], n)
    case = dataclasses.replace(pr.isl.case, pd=pd, qd=ld[1], pz=ld[2], qz=ld[3], pi=ld[4], qi=ld[5], pg=pg)
    return case, p, ld


def _solve_hour(pr: _Isl, f, r: int, tol, max_iter, enforce_q, res, cnet=None, plan=None) -> Optional[tuple]:
    """Hitung satu pulau pada baris r dan isi matriks hasil. Kembalian (beban, rugi, slack/selisih) dalam MW, atau
    None bila tidak konvergen (keadaan kendali tidak berubah)."""
    case, p, ld = hour_case(pr, f)
    adm, y_ref = pr.adm, pr.y_ref
    if pr.ctrl:
        def solve(v0):
            return solve_controlled(pr.isl, cnet, plan, case, tol, max_iter, state0=pr.state, v0=v0,
                                    adm_cache=pr.cache)
    else:
        def solve(v0):
            return solve_newton(case, tol, max_iter, pr.adm, v0=v0, enforce_q=enforce_q)
    sol = solve(pr.last_v)
    if not sol.converged and pr.last_v is not None:
        sol = solve(None)
    if not sol.converged:
        pr.failed.append(r)
        return None
    if sol.q_unsettled:
        pr.q_open.append(r)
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
        case = sol.case
        if key != pr.rec_key:  # cabang atau shunt berbeda dari kasus tercatat: admitansi keadaan ini
            adm = pr.cache.get(key) or build_admittance(case)
            y_ref = adm[0][pr.ref].toarray().ravel()
    V = sol.v
    pr.last_v = V
    vm = np.abs(V)
    res.vm[r, pr.out_bus] = vm[pr.in_bus]
    sf, st = branch_flows(case, V, adm)
    res.loading[r, pr.out_br] = branch_loading(pr.isl, case, sf, st)
    ref = pr.ref
    # P pembangkitan bus slack = injeksi ke jaringan + beban bersih bus itu (pembangkit berprofil sudah dikurangkan)
    s_ref = V[ref] * np.conj(y_ref @ V) * case.base_mva
    p_rest = float(s_ref.real) + float(case.pd[ref] + case.pz[ref] * vm[ref] ** 2 + case.pi[ref] * vm[ref])
    if p_rest < -pr.slack_cap - OVER_TOL_MW:
        pr.over.append(r)
    gp = np.where(pr.g_slack_free, p_rest * pr.shares, p)
    res.gen_p[r, pr.out_gen] = gp
    owned = bool(pr.shares.any())
    load = float(ld[0].sum() + ld[2] @ vm**2 + ld[4] @ vm)
    loss = float((sf + st).real.sum())  # shunt kasus tanpa konduktansi (gs = 0), seperti rugi aliran daya biasa
    return load, loss, 0.0 if owned else p_rest


def _hour_island(pr: _Isl, f: np.ndarray, pos: Optional[np.ndarray] = None) -> IslandPlan:
    """Pulau pada jam dengan nilai profil `f`: kasus, beban, dan P pembangkit jam itu, untuk dibangun per elemen oleh
    pandapower (ZIP, trafo, dan batas Q sama dengan aliran daya biasa). `pos`: posisi kendali jam itu (urutan kolom
    pulau di `ctrl_keys`); trafo OLTC dan shunt terkendali diganti dengan posisi tap dan tingkat itu."""
    case, p, _ld = hour_case(pr, f)
    loads = [(d, mw * f[c], mvar * f[c]) for (d, mw, mvar), c in zip(pr.isl.loads, pr.load_col)]
    # Q 0 seperti kasus native jam itu (qd dari beban saja): Q mode Q per jam belum dimodelkan di deret waktu
    gens = [dataclasses.replace(s, p=float(v), q=0.0) for s, v in zip(pr.isl.gens, p)]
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
    """Cek silang hasil jam beban total tertinggi dan terendah (`extremes`: (beban, baris, V per pulau)) dengan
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
        for pr, v in zip(preps, volts):
            if pr.isl.case.n > CC_MAX_BUS:
                continue
            if cancel is not None and cancel():
                return None
            isl = _hour_island(pr, P[r], res.ctrl_pos[r, pr.ctrl_col])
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
    return EnergySummary(
        load, loss, loss / load * 100.0 if load > 0 else None, gen_mwh, type_mwh, rest,
        sum(v for g, v in gen_pos.items() if type_of[g] in RENEWABLE) / produced if produced > 0 else None,
        None if peak is None else float(res.load_mw[peak]), None if peak is None else res.start + peak,
        int(res.hours - len(rows)), gen_pos, rest_pos,
    )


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
        "rata ke pembangkit tanpa profil di bus slack; bila tidak ada, dicatat sebagai slack/selisih. BESS tanpa kolom P, "
        "atau di bus slack, 0 MW.",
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

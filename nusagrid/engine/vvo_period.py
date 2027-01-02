"""VVO periode (spesifikasi `2027-01-01-vvo-design.md` §2.4, §4, §6, §6.1; ketetapan §13): VVO dijalankan tiap jam
deret waktu dan dibandingkan dengan deret waktu biasa pada periode yang sama, dalam satu jalan.

Deret waktu biasa (`run_time_series`) dijalankan dengan kait per jam (`hour_hook`). Setelah setiap pulau pada baris r
konvergen, kait membaca masukan jam itu lewat `hour_inputs` (P BESS, Q Q(V), pembatasan, posisi kendali) dan
menyusun kasus jam itu dengan `hour_case`, persis seperti "sebelum" jam profil (`vvo._profile_before`). Jadi P, BESS,
dan pembatasan diambil dari jam biasa dan ditahan (§13.4), dan "tanpa VVO" adalah jam biasa itu sendiri.

Per jam dan pulau:
  * keadaan jam biasa dinilai dari tegangan hasil jam biasa (tanpa aliran daya tambahan);
  * pencarian (`vvo.search_island`, mode periode) mulai dari posisi akhir VVO jam sebelumnya (jam pertama: posisi jam
    biasa; Q inverter dijepit ke batas jam itu), dengan awal hangat tegangan VVO jam sebelumnya (start datar bila
    gagal) dan ambang `opt.threshold` x rugi jam biasa (§4: langkah baru hanya bila memperbaiki lebih dari ambang).
    Bila posisi awal sama dengan posisi jam biasa, keadaan jam biasa dipakai sebagai "sebelum" tanpa aliran daya
    tambahan. Mode periode: hanya calon yang taksirannya melewati ambang, penghalusan kontinu hanya bila ada langkah
    tap/tingkat diterima, tanpa start datar akhir (§13.9, Ketetapan T3-a). Ketetapan T6-a: memo penolakan per pulau
    (`vvo.MEMO_GAIN`, `vvo.MEMO_HOURS`; jam yang posisi awalnya sama dengan pencarian penuh yang menolak semua calon
    tidak mencoba calon), paling banyak `vvo.PERIOD_REJECTS` percobaan ditolak, dan Newton berpola tetap pada pulau
    besar (`IslandCtx.jac`);
  * bila hasilnya lebih buruk dari jam biasa (`vvo.better`), keadaan jam biasa dipakai (`fallback_hours`);
  * bila keadaan awal VVO (posisi jam sebelumnya) tidak konvergen, atau pencarian gagal secara numerik, jam itu
    memakai keadaan jam biasa dan dicatat VVO04 (Ketetapan T3-b); bila jam biasa pulau itu sendiri tidak konvergen
    (kait tidak dipanggil), posisi VVO jam sebelumnya dipertahankan dan jam itu dicatat VVO04.
Kelompok tuas yang dimatikan ditahan pada posisi kendali otomatis jam biasa (§13.6). Operasi = Σ|Δposisi| tap dan
tingkat antarjam, mulai dari posisi tercatat model, sama dengan `TimeSeriesResult.ctrl_ops` (pembanding "base").
Konteks pulau (tembolok admitansi per posisi, turunan tap, peta bus) disimpan antarjam.
"""
from __future__ import annotations

import dataclasses
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

import numpy as np

from ..core.model import Network
from ..core.profiles import hour_label
from ..fmt import code, fm
from .convert import build_plan
from .gen_q import Cancelled
from .opf import _sorted_issues
from .postprocess import model_hash
from .schema import RawSolution
from .timeseries import (
    TS_CONTROLS, TimeSeriesOptions, _hours_text, _period_hours, hour_case, hour_inputs, hour_voltage,
    run_time_series,
)
from .vvo import (
    MAX_PF, MEMO_HOURS, OBJ_TEXT, RULES, VIOL_EPS, IslandCtx, LeverPlan, VvoOptions, VvoResult, _adm_of,
    _check_options, _ctrl_pos, _issue, _judge, better, hour_levers, island_ctx, lever_plan, search_island, state_case,
    study_limits,
)


@dataclass
class VvoPeriod:
    """Hasil periode. Larik per jam (baris = jam ke-(start + baris)): `loss_base` (deret waktu biasa) dan `loss_vvo`
    (MW; NaN pada jam yang tidak `ok` di deret waktu). `viol_h_*`: jumlah jam dengan pelanggaran (batas studi) di
    pulau mana pun. Operasi tap/tingkat: Σ|Δposisi| antarjam mulai dari posisi tercatat. `lever_ops`: kunci
    "trafo:<id>"/"cap:<id>" -> (operasi VVO, posisi VVO tersering). `fallback_hours`: jam dengan paling sedikit satu
    pulau memakai keadaan jam biasa karena hasil VVO lebih buruk. `failed_hours`: jam ke- (dalam tahun) VVO04.
    `ctrl_keys`/`ctrl_pos`: posisi VVO per jam OLTC dan shunt berkendali (urutan `TimeSeriesResult.ctrl_keys`; NaN
    bila pulau itu tidak konvergen jam itu)."""

    start: int
    hours: int
    loss_base: np.ndarray
    loss_vvo: np.ndarray
    viol_h_base: int = 0
    viol_h_vvo: int = 0
    tap_ops_base: int = 0
    tap_ops_vvo: int = 0
    cap_ops_base: int = 0
    cap_ops_vvo: int = 0
    lever_ops: dict = field(default_factory=dict)
    fallback_hours: int = 0
    failed_hours: list = field(default_factory=list)
    ctrl_keys: list = field(default_factory=list)
    ctrl_pos: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))


@dataclass
class _IslRun:
    """Keadaan VVO satu pulau antarjam: konteks dasar (tembolok dipakai bersama), posisi akhir tuas dan posisi
    OLTC/shunt berkendali jam sebelumnya, dan tegangan VVO jam sebelumnya; rencana tuas (`vvo.lever_plan`) disusun
    sekali, per jam hanya batas Q dan posisi awal yang dilengkapi (`vvo.hour_levers`)."""

    ctx: IslandCtx
    lp: LeverPlan
    pos: Optional[dict] = None
    ctrl: Optional[dict] = None
    v: Optional[np.ndarray] = None
    memo: Optional[tuple] = None  # memo penolakan: (posisi awal, taksiran perbaikan, baris) pencarian tanpa langkah


class _Run:
    """Keadaan satu jalan periode, diisi kait per jam."""

    def __init__(self, net: Network, year: int, opt: VvoOptions, cancel, hours: int):
        self.net, self.year, self.opt, self.cancel = net, year, opt, cancel
        self.plan = self.cnet = None
        self.isl: dict = {}
        self.d_loss = np.zeros(hours)
        self.viol_base = np.zeros(hours, dtype=bool)
        self.viol_vvo = np.zeros(hours, dtype=bool)
        self.obj_base, self.obj_vvo = np.zeros(hours), np.zeros(hours)
        self.vsum_base, self.vsum_vvo = np.zeros(hours), np.zeros(hours)
        self.hooked: dict = {}  # indeks pulau -> jam yang dihitung
        self.fallback: set = set()
        self.failed: set = set()
        self.capped: set = set()
        self.ctrl_hist: dict = {}  # baris -> {kunci: posisi}
        self.ops: dict = {}  # kunci -> operasi VVO
        self.any_lever = False
        self.n_pf = 0

    def context(self) -> tuple:
        """(rencana, model hitung) dengan argumen yang sama dengan `timeseries.prepare_period` (dibangun sekali)."""
        if self.plan is None:
            pf = dataclasses.replace(self.opt.pf, level=1.0, dispatch=None, engine="native")
            self.plan = build_plan(self.net, self.year, pf, run_controls=TS_CONTROLS)
            self.cnet = self.plan.topo.net if self.plan.topo is not None else self.net
        return self.plan, self.cnet


def _hour_ctx(ctx0: IslandCtx, base, q0: dict, before: dict) -> IslandCtx:
    """Konteks jam ini dari konteks dasar pulau: kasus jam, Q injeksi, dan posisi tahan = posisi kendali jam biasa.
    Tembolok admitansi, turunan tap, dan peta tetap dipakai bersama (kasus jam hanya berbeda injeksi)."""
    rec_taps, rec_steps = ctx0.rec_taps, ctx0.rec_steps
    taps = {k: float(before.get(f"trafo:{tid}", rec_taps[k])) for tid, k in ctx0.tap_k.items()}
    steps = {cid: int(round(before.get(f"cap:{cid}", rec_steps[cid]))) for cid in rec_steps}
    return dataclasses.replace(ctx0, base=base, q0=dict(q0), hold_taps=taps, hold_steps=steps)


def _clip(lv, x: float) -> float:
    return float(min(max(float(x), lv.lo), lv.hi))


def _ordinary(ctx: IslandCtx, levers: list, objective: str, v: np.ndarray) -> tuple:
    """(Evaluation, kasus, hasil Newton) keadaan jam biasa dari tegangan hasil deret waktu (`v`, solusi konvergen kasus
    jam itu pada posisi kendali jam itu), tanpa aliran daya tambahan. Kasus jam menahan Q(V) dan pembatasan pada nilai
    jam itu, jadi tegangan itu juga solusinya. Bus PV yang tertahan batas Q di deret waktu tidak tercatat di
    `limited` (hanya mempengaruhi taksiran kepekaan dan awal pengalihan percobaan; penerimaan tetap Newton penuh)."""
    case, key = state_case(ctx, levers, {})
    adm = _adm_of(ctx, key, case)
    sol = RawSolution(True, v, 0, 0.0, [], admittance=adm)
    return _judge(ctx, case, sol, adm, objective), case, sol


def _island_hour(run: _Run, pr, r: int, f: np.ndarray) -> dict:
    """VVO satu pulau pada baris r (dipanggil kait setelah jam biasa pulau itu konvergen). Mengisi catatan `run` dan
    mengembalikan posisi OLTC/shunt berkendali yang dipakai jam itu ("trafo:<id>"/"cap:<id>" -> posisi)."""
    opt = run.opt
    isl = pr.isl
    pb, qv, cut, state = hour_inputs(pr)
    case, p, _ld, q = hour_case(pr, f, pb, qv, cut)
    q0 = {s.id: 0.0 if q is None else float(q[k]) for k, s in enumerate(isl.gens)}
    ts_pos = _ctrl_pos(isl, state)
    st = run.isl.get(isl.index)
    if st is None:
        plan, cnet = run.context()
        st = run.isl[isl.index] = _IslRun(island_ctx(isl, cnet, plan, opt, base=case, q0=q0, before=ts_pos),
                                          lever_plan(isl, opt))
        st.ctx.jac = {}  # Newton jarang pola tetap (T6-a); dipakai bersama semua jam pulau ini lewat _hour_ctx
        ctx = st.ctx
    else:
        ctx = _hour_ctx(st.ctx, case, q0, ts_pos)
    ord_start = {**ts_pos, **{f"gen:{g}:q": x for g, x in q0.items()}}
    levers, _ = hour_levers(st.lp, opt, p, ord_start)
    run.any_lever = run.any_lever or bool(levers)
    pre = _ordinary(ctx, levers, opt.objective, hour_voltage(pr))
    ordinary = pre[0]
    ord_pos = {lv.key: float(lv.start) for lv in levers}
    chosen, pos = ordinary, ord_pos
    if levers:
        prev = st.pos if st.pos is not None else ord_pos
        same = True
        for lv in levers:  # salinan jam ini (hour_levers); posisi jam biasa tersimpan di ord_pos
            lv.start = _clip(lv, prev.get(lv.key, lv.start))
            same = same and lv.start == ord_pos[lv.key]  # M9: "sebelum" = jam biasa, sudah dinilai
        starts = {lv.key: lv.start for lv in levers}
        memo = st.memo
        memo_gain = memo[1] if memo is not None and memo[0] == starts and r - memo[2] < MEMO_HOURS else None
        try:
            out = search_island(ctx, levers, opt, opt.threshold * max(ordinary.loss_mw, 0.0), run.cancel, v0=st.v,
                                period=True, pre=pre if same else None, memo_gain=memo_gain)
        except Cancelled:
            raise
        except Exception:  # noqa: BLE001 - kegagalan numerik satu pulau-jam tidak menghentikan periode (VVO04)
            out = None
        if out is not None:
            run.n_pf += out.n_pf
            if out.capped:
                run.capped.add(r)
            if not out.skipped:  # memo dari pencarian penuh terakhir; dilewati: memo lama (dan umurnya) tetap
                st.memo = (starts, out.gain0, r) if out.tried and out.pos == starts else None
        if out is None or not out.before.converged:
            run.failed.add(r)  # VVO04: keadaan awal VVO tidak konvergen (atau gagal) jam ini; jam biasa dipakai
        elif better(ordinary, out.after, 0.0):
            run.fallback.add(r)
        else:
            chosen, pos = out.after, dict(out.pos)
    # posisi OLTC/shunt berkendali jam ini: tuas dari keadaan terpilih, yang lain ditahan pada posisi jam biasa
    ctrl = {k: float(pos.get(k, v)) for k, v in ts_pos.items()}
    prev_ctrl = st.ctrl if st.ctrl is not None else _ctrl_pos(isl, None)
    for k, v in ctrl.items():
        run.ops[k] = run.ops.get(k, 0.0) + abs(v - prev_ctrl[k])
    st.ctrl, st.pos, st.v = ctrl, pos, chosen.v
    run.d_loss[r] += chosen.loss_mw - ordinary.loss_mw
    run.viol_base[r] |= ordinary.viol > VIOL_EPS
    run.viol_vvo[r] |= chosen.viol > VIOL_EPS
    run.obj_base[r] += ordinary.obj
    run.obj_vvo[r] += chosen.obj
    run.vsum_base[r] += ordinary.viol
    run.vsum_vvo[r] += chosen.viol
    run.ctrl_hist.setdefault(r, {}).update(ctrl)
    run.hooked.setdefault(isl.index, set()).add(r)
    return ctrl


def _common(values: np.ndarray) -> float:
    vals = values[np.isfinite(values)]
    if not len(vals):
        return math.nan
    u, n = np.unique(vals, return_counts=True)
    return float(u[int(np.argmax(n))])


def _label(year: int, start: int, hours: int) -> str:
    end = start + max(hours, 1) - 1
    return f"{hour_label(year, start)} sampai {hour_label(year, end)} ({fm(hours)} jam)"


def _assumptions(opt: VvoOptions, label: str) -> list:
    v_min, v_max, thermal = study_limits(opt)
    th = "tanpa batas" if not math.isfinite(thermal) else f"{fm(thermal, 0)} % rating"
    groups = [name for on, name in ((opt.taps, "tap OLTC"), (opt.caps, "tingkat kapasitor/reaktor"),
                                    (opt.gen_v, "tegangan pembangkit"), (opt.grid_v, "tegangan jaringan luar"),
                                    (opt.inv_q, f"Q PLTS/PLTB (faktor daya paling kecil {fm(opt.pf_min, 2)})")) if on]
    return [
        f"VVO periode: {label}. Tiap jam dibandingkan dengan deret waktu biasa pada jam yang sama (tanpa VVO); beban, "
        "P pembangkit, BESS, dan pembatasan PLTS/PLTB sama dengan deret waktu biasa.",
        f"Tujuan: {OBJ_TEXT[opt.objective]}. Pelanggaran didahulukan: batas tegangan semua bus {fm(v_min, 3)}–"
        f"{fm(v_max, 3)} pu; batas pembebanan cabang {th} (daya semu); cabang tanpa rating tidak dibatasi.",
        "Tuas: " + (", ".join(groups) if groups else "tidak ada (semua kelompok dimatikan)") + ". Hanya OLTC dan "
        "kapasitor yang berkendali di aliran daya yang diatur; perangkat berkendali dalam kelompok yang dimatikan "
        "mengikuti kendali otomatis deret waktu.",
        "Jam pertama mulai dari posisi jam deret waktu biasa; jam berikutnya dari posisi akhir VVO jam sebelumnya. "
        f"Langkah baru diambil hanya bila memperbaiki tujuan lebih dari {fm(opt.threshold * 100, 2)} % rugi jam itu "
        "atau mengurangi pelanggaran. Jam yang hasil VVO-nya lebih buruk dari jam biasa memakai keadaan jam biasa.",
        "Operasi tap dan kapasitor = jumlah |selisih posisi| antarjam, mulai dari posisi tersimpan model, dengan dan "
        "tanpa VVO.",
        "VVO06: beban ZIP dan BESS dihitung seperti deret waktu; P pembangkit dan pembatasan PLTS/PLTB ditahan dan "
        "tidak dihitung ulang terhadap tegangan hasil VVO; PLTS/PLTB bermode Q(V) ditahan pada Q jam biasa.",
    ]


def run_vvo_period(net: Network, year: int, opt: VvoOptions, cancel: Optional[Callable[[], bool]] = None,
                   progress: Optional[Callable[[int, int], None]] = None) -> Optional[VvoResult]:
    """VVO periode `opt.start`..`opt.start + opt.hours` (dipotong di akhir tahun) pada tahun varian `year`. Model tidak
    diubah. `progress(selesai, jumlah)` per jam; `cancel()` diperiksa sebelum setiap jam, di antara pulau, dan
    sebelum setiap aliran daya pencarian; bila True hasilnya None. Hasil: `scope="period"`, `period` terisi,
    `loss_before`/`loss_after` = MWh periode (jam `ok`), `obj_*`/`viol_*` dijumlah atas jam `ok`, `levers` kosong."""
    t0 = time.perf_counter()
    opt = dataclasses.replace(opt, scope="period")
    _check_options(opt)
    if cancel is not None and cancel():
        return None
    topt = TimeSeriesOptions(start=int(opt.start), hours=int(opt.hours),
                             pf=dataclasses.replace(opt.pf, crosscheck=False))
    run = _Run(net, year, opt, cancel, _period_hours(max(int(opt.start), 0), int(opt.hours)))

    def hook(pr, r, f):
        _island_hour(run, pr, r, f)

    try:
        ts = run_time_series(net, year, topt, progress=progress, cancel=cancel, hour_hook=hook)
    except Cancelled:
        return None
    if ts is None:
        return None
    return _result(net, year, opt, ts, run, t0)


def _result(net: Network, year: int, opt: VvoOptions, ts, run: _Run, t0: float) -> VvoResult:
    start, hours = ts.start, ts.hours
    ok = ts.ok
    label = _label(year, start, hours)
    res = VvoResult("failed", "period", opt.objective, year, label, model_hash=model_hash(net), options=asdict(opt),
                    assumptions=_assumptions(opt, label))
    # jam biasa yang tidak konvergen: pulau itu tidak dihitung, posisi VVO jam sebelumnya dipertahankan (VVO04)
    failed = set(run.failed) | {r for r in range(hours) if not ok[r]}
    loss_base = ts.loss_mw.astype(float).copy()
    loss_vvo = loss_base + run.d_loss[:hours]
    keys = list(ts.ctrl_keys)
    ctrl_pos = np.full((hours, len(keys)), np.nan)
    col = {k: j for j, k in enumerate(keys)}
    for r, got in run.ctrl_hist.items():
        for k, v in got.items():
            ctrl_pos[r, col[k]] = v
    ops = {k: int(round(run.ops.get(k, 0.0))) for k in keys}
    lever_ops = {k: (ops[k], _common(ctrl_pos[:, col[k]])) for k in keys}

    def total(prefix: str, src: dict) -> int:
        return int(round(sum(v for k, v in src.items() if k.startswith(prefix))))

    per = VvoPeriod(
        start, hours, loss_base, loss_vvo,
        viol_h_base=int(np.sum(run.viol_base[:hours] & ok)), viol_h_vvo=int(np.sum(run.viol_vvo[:hours] & ok)),
        tap_ops_base=total("trafo:", ts.ctrl_ops), tap_ops_vvo=total("trafo:", ops),
        cap_ops_base=total("cap:", ts.ctrl_ops), cap_ops_vvo=total("cap:", ops),
        lever_ops=lever_ops, fallback_hours=len(run.fallback), failed_hours=sorted(start + r for r in failed),
        ctrl_keys=keys, ctrl_pos=ctrl_pos,
    )
    res.period = per
    res.loss_before = float(np.sum(loss_base[ok]))
    res.loss_after = float(np.sum(loss_vvo[ok]))
    res.obj_before = float(np.sum(run.obj_base[:hours][ok]))
    res.obj_after = float(np.sum(run.obj_vvo[:hours][ok]))
    res.viol_before = float(np.sum(run.vsum_base[:hours][ok]))
    res.viol_after = float(np.sum(run.vsum_vvo[:hours][ok]))
    res.n_pf = run.n_pf

    issues: list = []
    first_slack = next((isl.slack or isl.bus_ids[0] for isl in run.plan.islands if isl.status == "ready"), "") \
        if run.plan is not None else ""
    if failed:
        issues.append(_issue(
            "VVO04", f"{RULES['VVO04'][1]} pada {fm(len(failed))} jam",
            f"Pada {_hours_text(year, start, sorted(failed))} aliran daya tidak konvergen, sehingga jam itu tidak "
            "dioptimalkan. Bila jam deret waktu biasa pulau itu tidak konvergen, posisi VVO jam sebelumnya "
            "dipertahankan dan jam itu tidak masuk MWh; bila posisi VVO jam sebelumnya yang tidak konvergen pada jam "
            "itu, keadaan jam biasa yang dipakai.", "bus", first_slack))
    if run.capped:
        issues.append(_issue(
            "VVO05", f"{RULES['VVO05'][1]} pada {fm(len(run.capped))} jam",
            f"Pencarian berhenti pada batas {fm(MAX_PF)} aliran daya per pulau pada "
            f"{_hours_text(year, start, sorted(run.capped))}. Hasil jam itu tetap terverifikasi dan tidak lebih buruk "
            "dari jam biasa, tetapi mungkin belum optimum lokal.", "bus", first_slack))
    if run.plan is not None:
        for isl in run.plan.islands:
            if isl.status in ("ready", "empty"):
                continue
            why = {"no_slack": "tanpa bus slack", "no_generation": "tanpa pembangkit"}.get(isl.status,
                                                                                         "tidak siap hitung")
            issues.append(_issue("VVO02", f"{RULES['VVO02'][1]}: pulau {code(isl.bus_ids[0])}",
                                 f"Pulau {code(isl.bus_ids[0])} {why}, sehingga tidak dioptimalkan; pulau lain tetap "
                                 "dioptimalkan.", "bus", isl.bus_ids[0]))
    if run.hooked and not run.any_lever:
        issues.append(_issue(
            "VVO01", RULES["VVO01"][1],
            "Tidak ada tuas yang dapat diatur pada periode ini: tidak ada OLTC atau kapasitor berkendali, pembangkit "
            "pengatur tegangan, atau PLTS/PLTB dengan ruang Q, atau kelompok tuasnya dimatikan. Hasil sama dengan "
            "deret waktu biasa.", "bus", first_slack))
    bad = [r for r in range(hours) if ok[r] and run.viol_vvo[r]]
    if bad:
        issues.append(_issue(
            "VVO03", f"{RULES['VVO03'][1]} pada {fm(len(bad))} jam",
            f"Sesudah VVO masih ada pelanggaran tegangan atau pembebanan pada {_hours_text(year, start, bad)}. "
            "Tuas yang ada tidak cukup untuk menghapusnya; tiap jam tetap tidak lebih buruk dari jam biasa.",
            "bus", first_slack))
    res.issues = _sorted_issues(issues + list(ts.issues))
    if not ok.any():
        res.status = "failed"
    else:
        res.status = "check" if per.viol_h_vvo > 0 else "ok"
    res.elapsed_s = time.perf_counter() - t0
    return res

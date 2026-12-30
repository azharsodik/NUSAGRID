""""Periksa setahun" kapasitas tampung: deret waktu 8.760 jam satu bus dan satu jenis tambahan, dengan dan tanpa
elemen tambahan (elemen yang sama dengan "Tambahkan ke model", `core/additions.hosting_element`).

Jam melanggar: jam `ok` yang punya bus (seluruh jaringan) di luar [v_min, v_max] atau cabang dengan pembebanan di atas
batas termal, ditambah jam yang tidak `ok`. Batasnya `hosting._limits`, sama dengan studi."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

import numpy as np

from ..core.additions import hosting_element
from ..core.model import Network
from .hosting import THERMAL, V_HIGH, V_LOW, HostingOptions, _limits
from .postprocess import model_hash
from .timeseries import TimeSeriesOptions, TimeSeriesResult, run_time_series, ts_is_current

HOURS = 8760
FAIL = "fail"
# opsi aliran daya yang tercatat di meta["options"] deret waktu (kunci meta -> field PowerFlowOptions)
_CONTROLS = ("enforce_q_limits", "tap_control", "shunt_control", "distributed_slack")
_VALUES = {"tolerance_pu": "tolerance", "max_iter": "max_iter", "base_mva": "base_mva", "vm_setpoint": "vm_setpoint",
           "availability": "availability"}


@dataclass
class YearCheck:
    """Hasil periksa setahun. `viol_base` dan `viol_with`: jam melanggar tanpa dan dengan tambahan; `viol_new`: jam
    yang melanggar dengan tambahan tetapi tidak tanpa. `by_crit` ("v_high", "v_low", "thermal", "fail"; satu jam bisa
    masuk beberapa kriteria) dan `worst` ((id bus atau kunci cabang, jumlah jam) yang paling sering melanggar; None
    bila tidak ada) berlaku untuk hasil dengan tambahan. Energi PLTS tambahan (MWh) dan persentase dibatasi; None
    untuk beban (`curt_pct` juga None bila tidak ada energi tersedia). `issues`: temuan hitungan dengan tambahan."""

    bus: str
    kind: str
    mw: float
    year: int
    hours: int
    viol_base: int
    viol_with: int
    viol_new: int
    by_crit: dict
    worst: Optional[tuple]
    avail_mwh: Optional[float]
    curt_mwh: Optional[float]
    curt_pct: Optional[float]
    model_hash: str
    options: dict
    issues: list = field(default_factory=list)


def _base_is_current(base: Optional[TimeSeriesResult], net: Network, year: int, opt: HostingOptions) -> bool:
    """`base` setara dengan hitungan tanpa tambahan yang akan dijalankan: model, tahun, setahun penuh, pembatasan aktif,
    dan opsi aliran daya yang memengaruhi hasil (cek silang tidak)."""
    controls = {k: getattr(opt.pf, k) for k in _CONTROLS}
    if not ts_is_current(base, net, year, 0, HOURS, {**controls, "curtail": True}):
        return False
    mo = base.meta.get("options", {})
    return (all(mo.get(k) == getattr(opt.pf, f) for k, f in _VALUES.items())
            and mo.get("limits") == asdict(opt.pf.limits))


def _violations(res: TimeSeriesResult, v_min: float, v_max: float, thermal: float) -> tuple:
    """(jam melanggar, {kriteria: jam}, elemen x jam) sebagai larik boolean. NaN tidak pernah melanggar."""
    ok = res.ok.astype(bool)
    high = (res.vm > v_max) & ok[:, None]
    low = (res.vm < v_min) & ok[:, None]
    over = (res.loading > thermal) & ok[:, None]
    crit = {V_HIGH: high.any(axis=1), V_LOW: low.any(axis=1), THERMAL: over.any(axis=1), FAIL: ~ok}
    return np.logical_or.reduce(list(crit.values())), crit, np.hstack([high | low, over])


def check_year(
    net: Network,
    year: int,
    bus_id: str,
    kind: str,
    mw: float,
    opt: HostingOptions,
    base: Optional[TimeSeriesResult] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
) -> Optional[YearCheck]:
    """Periksa setahun tambahan `kind` sebesar `mw` di bus `bus_id` pada tahun varian `year`. Model tidak diubah.

    `base`: hasil deret waktu yang sudah ada, dipakai sebagai hitungan tanpa tambahan hanya bila masih berlaku.
    progress(jam selesai, jam total) atas semua hitungan yang dijalankan. Mengembalikan None bila cancel() bernilai
    True."""
    mw = float(mw)
    if not (math.isfinite(mw) and mw >= 0.0):
        raise ValueError("MW tambahan harus angka 0 atau lebih.")
    if bus_id not in {b.id for b in net.buses}:
        raise ValueError(f"Bus {bus_id} tidak ada di model.")
    added = net.clone()
    element = hosting_element(added, year, bus_id, kind, mw, opt.pf_pv if kind == "pv" else opt.pf_load)
    (added.gens if kind == "pv" else added.loads).append(element)

    reuse = _base_is_current(base, net, year, opt)
    nets = [added] if reuse else [net, added]
    total = HOURS * len(nets)
    ts = TimeSeriesOptions(start=0, hours=HOURS, pf=opt.pf, curtail=True)
    results = [base] if reuse else []
    for n, model in enumerate(nets):
        if cancel is not None and cancel():
            return None
        step = None if progress is None else (lambda done, _hours, at=n * HOURS: progress(at + done, total))
        res = run_time_series(model, year, ts, progress=step, cancel=cancel)
        if res is None:
            return None
        results.append(res)
    without, with_ = results

    v_min, v_max, thermal = _limits(opt, opt.pf.limits)
    bad_base = _violations(without, v_min, v_max, thermal)[0]
    bad, crit, by_element = _violations(with_, v_min, v_max, thermal)
    counts = by_element.sum(axis=0)
    worst = None
    if counts.any():
        k = int(np.argmax(counts))
        worst = ((list(with_.bus_ids) + list(with_.branch_keys))[k], int(counts[k]))

    avail = curt = pct = None
    if kind == "pv":
        col = with_.gen_ids.index(element.id)
        curt = float(np.nansum(with_.curt_mw[:, col], dtype=float)) if with_.curt_mw.shape[1] else 0.0
        avail = float(np.nansum(with_.gen_p[:, col], dtype=float)) + curt
        pct = 100.0 * curt / avail if avail > 0.0 else None

    return YearCheck(
        bus=bus_id, kind=kind, mw=mw, year=year, hours=HOURS,
        viol_base=int(bad_base.sum()), viol_with=int(bad.sum()), viol_new=int((bad & ~bad_base).sum()),
        by_crit={k: int(v.sum()) for k, v in crit.items()}, worst=worst,
        avail_mwh=avail, curt_mwh=curt, curt_pct=pct,
        model_hash=model_hash(net), options=asdict(opt), issues=list(with_.issues),
    )


def year_check_is_current(chk: Optional[YearCheck], net: Network, year: int, opt: HostingOptions) -> bool:
    """Hasil periksa masih berlaku untuk model, tahun varian, dan opsi studi itu."""
    if chk is None:
        return False
    return chk.year == year and chk.options == asdict(opt) and chk.model_hash == model_hash(net)

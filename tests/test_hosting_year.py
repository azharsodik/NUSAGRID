""""Periksa setahun" kapasitas tampung (engine/hosting_year.py): jam melanggar dengan dan tanpa tambahan selama
8.760 jam. Mesin deret waktu sungguhan hanya dipakai beberapa kali (lambat); hitungan jumlah jam dan Batal memakai
tiruan."""
import dataclasses

import numpy as np
import pytest

from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions
from nusagrid.engine import hosting as H
from nusagrid.engine import hosting_year as Y
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.timeseries import TimeSeriesOptions, TimeSeriesResult, run_time_series

from test_hosting import radial

YEAR = 2026


def options(**kw) -> H.HostingOptions:
    return H.HostingOptions(pf=PowerFlowOptions(engine="native", crosscheck=False), **kw)


@pytest.fixture(scope="module")
def dasar():
    """Deret waktu setahun model contoh tanpa tambahan (hitungan sungguhan, sekali)."""
    return run_time_series(init_model(), YEAR, TimeSeriesOptions(0, 8760, options().pf, curtail=True))


def test_periksa_jumlah_jam(dasar, monkeypatch):
    net = init_model()
    opt = options()
    study = H.run_hosting_capacity(net, YEAR, dataclasses.replace(opt, buses=("smb",)))
    mw = study.buses[0].pv.mw
    assert mw > 0
    done = []
    before = model_hash(net)
    chk = Y.check_year(net, YEAR, "smb", "pv", mw, opt, base=dasar, progress=lambda i, n: done.append((i, n)))
    assert model_hash(net) == before
    assert done[-1] == (8760, 8760) and len(done) == 8760  # dasar dipakai ulang
    assert (chk.bus, chk.kind, chk.mw, chk.year, chk.hours) == ("smb", "pv", mw, YEAR, 8760)
    assert 0 <= chk.viol_new <= chk.viol_with <= 8760
    assert chk.viol_with - chk.viol_new <= chk.viol_base  # jam lama boleh hilang karena tambahan
    assert set(chk.by_crit) == {"v_high", "v_low", "thermal", "fail"}
    assert chk.avail_mwh > 0 and 0 <= chk.curt_mwh <= chk.avail_mwh
    assert chk.model_hash == before and chk.options == dataclasses.asdict(opt)
    assert Y.year_check_is_current(chk, net, YEAR, opt)
    assert not Y.year_check_is_current(None, net, YEAR, opt)
    assert not Y.year_check_is_current(chk, net, YEAR + 1, opt)
    assert not Y.year_check_is_current(chk, net, YEAR, options(v_max=1.04))
    net.loads[0].mw += 1.0
    assert not Y.year_check_is_current(chk, net, YEAR, opt)


def test_periksa_pembatasan(monkeypatch):
    """PLTS besar di ujung radial berbeban kecil dibatasi; energi tersedia = P sesudah pembatasan + pembatasan."""
    net = radial(load=2.0)
    runs = []

    def record(n, *a, **kw):
        runs.append((n, run_time_series(n, *a, **kw)))
        return runs[-1][1]

    monkeypatch.setattr(Y, "run_time_series", record)
    before = model_hash(net)
    chk = Y.check_year(net, YEAR, "c", "pv", 30.0, options())
    assert model_hash(net) == before and len(runs) == 2
    assert chk.curt_mwh > 0 and 0 < chk.curt_pct <= 100
    res = runs[1][1]
    col = res.gen_ids.index(runs[1][0].gens[-1].id)
    total = np.nansum(res.gen_p[:, col], dtype=float) + np.nansum(res.curt_mw[:, col], dtype=float)
    assert chk.avail_mwh == pytest.approx(total)
    assert chk.curt_mwh == pytest.approx(np.nansum(res.curt_mw[:, col], dtype=float))
    assert chk.curt_pct == pytest.approx(100.0 * chk.curt_mwh / chk.avail_mwh)


def fake_result(net, opt) -> TimeSeriesResult:
    """Hasil deret waktu tiruan setahun tanpa pelanggaran, dengan metadata yang membuatnya berlaku untuk `net`."""
    n = 8760
    buses = [b.id for b in net.buses]
    keys = [f"line:{x.id}" for x in net.lines]
    gens = [g.id for g in net.gens]
    zero = np.zeros(n)
    res = TimeSeriesResult(
        YEAR, 0, n, buses, keys, gens, np.ones((n, len(buses))), np.full((n, len(keys)), 10.0),
        np.ones((n, len(gens))), zero, zero, zero, np.ones(n, dtype=bool), zero)
    pf = opt.pf
    res.meta = {"model_hash": model_hash(net), "options": {
        "tolerance_pu": pf.tolerance, "max_iter": pf.max_iter, "base_mva": pf.base_mva,
        "enforce_q_limits": pf.enforce_q_limits, "tap_control": pf.tap_control, "shunt_control": pf.shunt_control,
        "distributed_slack": pf.distributed_slack, "curtail": True, "vm_setpoint": pf.vm_setpoint,
        "availability": dict(pf.availability), "limits": dataclasses.asdict(pf.limits)}}
    return res


def stub(monkeypatch, edit=None):
    """Tiruan `run_time_series`: `edit(res)` mengubah hasil model bertambahan (yang punya elemen baru)."""
    calls = []
    size = len(radial().gens) + len(radial().loads)

    def fake(net, year, opt, *, progress=None, cancel=None):
        calls.append(net)
        res = fake_result(net, options())
        if edit is not None and len(net.gens) + len(net.loads) > size:
            edit(res)
        for i in (4380, 8760):
            if cancel is not None and cancel():
                return None
            if progress is not None:
                progress(i, 8760)
        return res

    monkeypatch.setattr(Y, "run_time_series", fake)
    return calls


def test_periksa_hitungan_jam(monkeypatch):
    net = radial()
    opt = options(v_min=0.95, v_max=1.05, thermal=100.0)

    def edit(res):
        res.vm[0:10, 2] = 1.06  # tegangan tinggi di c
        res.vm[5:8, 1] = 0.90  # tegangan rendah di b (jam yang sama)
        res.loading[20:24, 1] = 130.0
        res.vm[30, 2] = 1.05  # tepat di batas: tidak melanggar
        res.loading[30, 0] = 100.0
        res.ok[40:42] = False
        res.vm[40:42, 2] = 1.20  # jam gagal hanya dihitung "fail"

    calls = stub(monkeypatch, edit)
    base = fake_result(net, opt)
    base.vm[0:2, 2] = 1.06
    base.vm[100, 2] = 1.06  # jam lama yang hilang dengan tambahan
    done = []
    chk = Y.check_year(net, YEAR, "c", "load", 1.0, opt, base=base, progress=lambda i, n: done.append((i, n)))
    assert len(calls) == 1 and done == [(4380, 8760), (8760, 8760)]
    assert (chk.viol_base, chk.viol_with, chk.viol_new) == (3, 16, 14)
    assert chk.by_crit == {"v_high": 10, "v_low": 3, "thermal": 4, "fail": 2}
    assert chk.worst == ("c", 10)

    base.vm[:] = 1.0
    base.loading[:, 1] = 130.0
    chk = Y.check_year(net, YEAR, "c", "load", 1.0, opt, base=base)
    assert (chk.viol_base, chk.viol_new) == (8760, 0)


def test_periksa_tanpa_pelanggaran(monkeypatch):
    stub(monkeypatch)
    chk = Y.check_year(radial(), YEAR, "c", "load", 1.0, options())
    assert (chk.viol_base, chk.viol_with, chk.viol_new, chk.worst) == (0, 0, 0, None)


def test_periksa_beban_tanpa_energi(monkeypatch):
    stub(monkeypatch)
    chk = Y.check_year(radial(), YEAR, "c", "load", 1.0, options())
    assert chk.avail_mwh is None and chk.curt_mwh is None and chk.curt_pct is None


def test_periksa_pakai_ulang_dasar(monkeypatch):
    net = radial()
    opt = options()
    calls = stub(monkeypatch)
    done = []
    Y.check_year(net, YEAR, "c", "load", 1.0, opt, base=fake_result(net, opt), progress=lambda i, n: done.append((i, n)))
    assert len(calls) == 1 and done[-1] == (8760, 8760)
    calls.clear()
    done.clear()
    Y.check_year(net, YEAR, "c", "load", 1.0, opt, progress=lambda i, n: done.append((i, n)))
    assert len(calls) == 2 and done == [(4380, 17520), (8760, 17520), (13140, 17520), (17520, 17520)]


@pytest.mark.parametrize("change", [
    lambda r: setattr(r, "year", YEAR + 1),
    lambda r: setattr(r, "hours", 24),
    lambda r: setattr(r, "start", 24),
    lambda r: r.meta.update(model_hash="lain"),
    lambda r: r.meta["options"].update(curtail=False),
    lambda r: r.meta["options"].update(tap_control=False),
    lambda r: r.meta["options"].update(vm_setpoint=1.0),
    lambda r: r.meta["options"].update(availability={}),
    lambda r: r.meta["options"]["limits"].update(v_caution_high=1.02),
])
def test_periksa_dasar_usang(monkeypatch, change):
    net = radial()
    opt = options()
    calls = stub(monkeypatch)
    base = fake_result(net, opt)
    change(base)
    Y.check_year(net, YEAR, "c", "load", 1.0, opt, base=base)
    assert len(calls) == 2


@pytest.mark.parametrize("stop", [1, 2, 3])
def test_periksa_batal(monkeypatch, stop):
    """Batal di tengah hitungan pertama, di antara kedua hitungan, atau di tengah hitungan kedua."""
    stub(monkeypatch)
    done = []
    chk = Y.check_year(radial(), YEAR, "c", "load", 1.0, options(), progress=lambda i, n: done.append(i),
                       cancel=lambda: len(done) >= stop)
    assert chk is None and len(done) == stop


def test_periksa_batal_mesin_asli():
    done = []
    chk = Y.check_year(radial(), YEAR, "c", "pv", 1.0, options(), progress=lambda i, n: done.append(i),
                       cancel=lambda: len(done) >= 5)
    assert chk is None and len(done) == 5


def test_model_tidak_berubah(monkeypatch):
    net = radial()
    before = model_hash(net)
    stub(monkeypatch)
    for kind in H.KINDS:
        Y.check_year(net, YEAR, "c", kind, 3.0, options())
    assert model_hash(net) == before and len(net.gens) == 1 and len(net.loads) == 1


@pytest.mark.parametrize("bus, kind, mw", [("x", "pv", 1.0), ("c", "x", 1.0), ("c", "pv", float("nan")),
                                           ("c", "load", -1.0)])
def test_periksa_masukan_tidak_sah(monkeypatch, bus, kind, mw):
    calls = stub(monkeypatch)
    with pytest.raises(ValueError):
        Y.check_year(radial(), YEAR, bus, kind, mw, options())
    assert calls == []

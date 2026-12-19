import threading
import time
from types import SimpleNamespace

from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions, run_power_flow
from nusagrid.engine.diagnose_pf import STEPS, Cause, causes_to_issues, diagnose_failure

YEAR = 2030


def _fail(net, **kw):
    opt = PowerFlowOptions(crosscheck=False, **kw)
    res = run_power_flow(net, YEAR, opt)
    assert any(i.status == "not_converged" for i in res.islands)
    return opt, res


def test_beban_berlebih_menunjuk_runtuh_tegangan():
    net = init_model()
    opt, res = _fail(net, level=4.0)
    causes, skipped = diagnose_failure(net, YEAR, opt, res)
    assert skipped == []
    assert "beban melampaui kemampuan jaringan" in causes[0].title.lower()
    assert sum("tegangan runtuh" in c.title for c in causes) == 1
    assert not any("kapasitas cabang pemasok" in c.title for c in causes)
    assert any("%" in e and "konvergen sampai" in e for e in causes[0].evidence)
    iss = causes_to_issues(causes)
    assert iss[0].rule == "DG11" and iss[0].sev == "alarm"
    assert all(i.sev == "caution" for i in iss[1:])
    assert all(i.patch is None for i in iss)


def test_impedansi_nyaris_nol_menunjuk_cabang():
    net = init_model()
    net.lines[0].r = 1e-9  # R ikut nyaris nol; X saja tidak cukup membuat impedansi di bawah 1e-4 pu
    net.lines[0].x = 1e-9
    opt, res = _fail(net)
    causes, _ = diagnose_failure(net, YEAR, opt, res)
    lid = net.lines[0].id
    assert any(c.kind == "line" and c.id == lid and lid in c.title for c in causes)


def test_dibatalkan_melaporkan_langkah_tersisa():
    net = init_model()
    opt, res = _fail(net, level=4.0)
    ev = threading.Event()
    ev.set()
    causes, skipped = diagnose_failure(net, YEAR, opt, res, cancel=ev)
    assert causes == [] and skipped == list(STEPS)


def test_batas_waktu():
    net = init_model()
    opt, res = _fail(net, level=4.0)
    t0 = time.monotonic()
    causes, skipped = diagnose_failure(net, YEAR, opt, res, budget_s=0.0)
    assert causes == [] and skipped == list(STEPS)
    assert time.monotonic() - t0 < 1.0


def test_cause_dataclass():
    c = Cause(1, "x", ("a",))
    assert c.kind == "" and c.id == ""


def _stub_result():
    isl = SimpleNamespace(status="not_converged", bus_ids=["pnk"])
    return SimpleNamespace(islands=[isl], buses={}, issues=[])


def test_batas_waktu_di_tengah_langkah(monkeypatch):
    from nusagrid.engine import diagnose_pf as dp

    net = init_model()
    opt, res = _fail(net, level=4.0)

    def slow(*a, **k):
        time.sleep(0.3)
        return _stub_result()

    monkeypatch.setattr(dp, "run_power_flow", slow)
    t0 = time.monotonic()
    causes, skipped = diagnose_failure(net, YEAR, opt, res, budget_s=0.5)
    assert time.monotonic() - t0 < 1.5
    assert dp.STEP_LOAD in skipped and dp.STEP_NEAR in skipped


def test_dibatalkan_di_tengah_langkah(monkeypatch):
    from nusagrid.engine import diagnose_pf as dp

    net = init_model()
    opt, res = _fail(net, level=4.0)
    ev = threading.Event()
    calls = []

    def stub(*a, **k):
        calls.append(1)
        ev.set()
        return _stub_result()

    monkeypatch.setattr(dp, "run_power_flow", stub)
    causes, skipped = diagnose_failure(net, YEAR, opt, res, cancel=ev)
    assert len(calls) == 1
    assert dp.STEP_LOAD in skipped and dp.STEP_QLIM in skipped and dp.STEP_NEAR in skipped


def test_langkah_data_melewati_temuan_yang_diabaikan():
    from nusagrid.core.diagnose import diagnose
    from nusagrid.engine.diagnose_pf import _step_data

    net = init_model()
    net.bus("sgg").kv = 20  # DG01 tinggi pada SGG
    (iss,) = [i for i in diagnose(net, YEAR) if i.rule == "DG01" and i.id == "sgg"]
    assert iss.confidence == "tinggi"
    assert [(c.kind, c.id) for c in _step_data(net, YEAR, {"sgg"})] == [("bus", "sgg")]
    net.ignored = (iss.ignore_key,)
    assert _step_data(net, YEAR, {"sgg"}) == []


def test_sekitar_bus_tersangka_pada_model_dengan_saklar_dan_trafo3():
    """Pulau hasil memakai bus model (anggota saklar, tanpa bus bintang); langkah sekitar bus tersangka tetap
    menemukan pulau rencana hitung yang sama dan melaporkan belitan sebagai trafo tiga belitan."""
    from nusagrid.core.model import Bus, Switch, Trafo3
    from nusagrid.engine.diagnose_pf import STEP_NEAR, _step_near

    net = init_model()
    net.buses += [Bus("pn2", "GI Pontianak 2", 150, "PQ", 2020), Bus("pm", "GI M", 70, "PQ", 2020),
                  Bus("pl", "GI L", 20, "PQ", 2020)]
    net.switches.append(Switch("S-01", "Kopel PNK", "pnk", "pn2", "bb", True, 2020))
    net.trafo3s.append(Trafo3("T3-01", "IBT", "pn2", "pm", "pl", 100, 100, 50, 12, 20, 8, 2020,
                              tap_pos=8, tap_neutral=0, tap_min=-8, tap_max=8, tap_step=1.25))
    net.lines[0].r = 1e-9
    net.lines[0].x = 1e-9
    opt, res = _fail(net)
    (isl,) = [i for i in res.islands if i.status == "not_converged"]
    assert "pn2" in isl.bus_ids and "T3-01*" not in isl.bus_ids  # bus model, bukan bus model hitung
    out: list = []
    from nusagrid.engine.diagnose_pf import _Ctl

    _step_near(net, YEAR, opt, [isl], res, _Ctl(10.0, None), out, {})
    lid = net.lines[0].id
    assert any(c.kind == "line" and c.id == lid for c in out), [(c.kind, c.id, c.title) for c in out]
    causes, skipped = diagnose_failure(net, YEAR, opt, res)
    assert STEP_NEAR not in skipped
    assert any(c.kind == "line" and c.id == lid for c in causes)
    # belitan sintetis dilaporkan sebagai trafo tiga belitan asalnya, tidak pernah sebagai trafo dua belitan
    assert any(c.kind == "trafo3" and c.id == "T3-01" and "belitan HV" in c.title for c in causes)
    assert not any(c.kind == "trafo" and c.id.startswith("T3-01") for c in causes)

import threading
import time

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

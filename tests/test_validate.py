"""Validasi V01 sampai V12 dan pulau jaringan: dibandingkan dengan keluaran prototipe."""
from nusagrid.core.model import Network
from nusagrid.core.sample import init_model
from nusagrid.core.validate import components, counts, validate, worst_by_element


def _issue_dict(i):
    return {
        "sev": i.sev,
        "rule": i.rule,
        "msg": i.msg,
        "det": i.det,
        "k": i.k,
        "id": i.id,
        "fix": None if i.fix is None else {"key": i.fix.key, "label": i.fix.label},
    }


def test_model_contoh_sama_dengan_prototipe(golden):
    expected = golden["cases"]["dasar"]["model"]
    assert init_model().to_dict() == expected


def test_semua_kasus_sama_dengan_prototipe(golden):
    for name, case in golden["cases"].items():
        net = Network.from_dict(case["model"])
        for y in golden["years"]:
            exp = case["results"][str(y)]
            got = [_issue_dict(i) for i in validate(net, y)]
            # Penyimpangan sengaja dari prototipe (tahap 2): saluran dengan R = 0 dan X > 0 tidak lagi V02.
            r0 = {l.id for l in net.lines if l.r == 0 and l.x is not None and l.x > 0}
            want = [i for i in exp["issues"] if not (i["rule"] == "V02" and i["k"] == "line" and i["id"] in r0)]
            assert got == want, f"{name} {y}"
            assert components(net, y) == exp["components"], f"{name} {y} komponen"


def test_semua_aturan_tercakup(golden):
    seen = set()
    for case in golden["cases"].values():
        for res in case["results"].values():
            seen.update(i["rule"] for i in res["issues"])
    assert seen == {f"V{n:02d}" for n in range(1, 13)}


def test_regresi_model_contoh():
    net = init_model()
    for year, exp in {2026: {"V08": 1, "V09": 2, "V12": 1}, 2030: {"V08": 1, "V09": 1, "V12": 1}, 2035: {"V08": 1}}.items():
        got = {}
        for i in validate(net, year):
            got[i.rule] = got.get(i.rule, 0) + 1
        assert got == exp, year


def test_counts_dan_penanda():
    net = init_model()
    iss = validate(net, 2026)
    assert counts(iss) == {"alarm": 0, "caution": 1, "info": 3}
    assert worst_by_element(iss) == {"load:D-06": "caution"}


def test_validasi_kv_desimal_sama_tidak_temuan():
    from nusagrid.core.model import Bus, Line
    from nusagrid.engine.convert import build_plan

    net = init_model()
    net.buses.extend([Bus("x1", "GI X1", 13.8, "PQ", 2020), Bus("x2", "GI X2", 13.8, "PQ", 2020)])
    net.lines.append(Line("L-X", "x1", "x2", 13.8, 5.0, None, 0.1, 0.2, 100.0, 2020, 1))
    assert not [i for i in validate(net, 2026) if i.k == "line" and i.id == "L-X" and i.rule == "V03"]
    assert not [i for i in build_plan(net, 2026).issues if i.rule == "PF02"]
    net.lines[-1].kv = 13.9  # beda nyata tetap dilaporkan
    assert [i for i in validate(net, 2026) if i.id == "L-X" and i.rule == "V03"]


def _line_net(r, x):
    from nusagrid.core.model import Bus, Line

    net = Network(
        buses=[Bus("a", "A", 150, "Slack", 2000), Bus("b", "B", 150, "PQ", 2000)],
        lines=[Line("L-1", "a", "b", 150, 10.0, "hawk", r, x, 200.0, 2000, 1)],
    )
    return [i for i in validate(net, 2026) if i.rule == "V02"]


def test_v02_saluran_r_nol_sah():
    assert _line_net(0.0, 0.4) == []


def test_v02_saluran_x_nol_galat():
    assert len(_line_net(0.1, 0.0)) == 1
    assert len(_line_net(0.1, None)) == 1
    assert len(_line_net(None, 0.4)) == 1
    assert len(_line_net(-0.1, 0.4)) == 1

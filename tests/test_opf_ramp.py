"""Kolom laju naik/turun pembangkit (ramp, %/menit) dan laju tipikal (OPF tahap 3)."""
from types import SimpleNamespace

import pytest

from nusagrid.core.document import Document
from nusagrid.core.excel_io import export_workbook, import_workbook
from nusagrid.core.import_mpc import mpc_to_network
from nusagrid.core.matpower import parse_mpc
from nusagrid.core.sample import init_model as sample_network
from nusagrid.core.validate import validate
from nusagrid.core.viewmodel import Ctx, describe, value_bad
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.typical import RAMP_FREE, RAMP_OTHER, RAMP_TYPICAL, ramp_limit


def _g(tp, mw=100.0, ramp=None):
    return SimpleNamespace(tp=tp, mw=mw, ramp=ramp)


def test_ramp_tipikal_per_jenis():
    assert RAMP_TYPICAL == {"coal": 1.0, "gas": 5.0, "diesel": 10.0, "hydro": 20.0, "bio": 2.0}
    assert RAMP_OTHER == 5.0 and RAMP_FREE == ("solar", "wind", "bess", "import")
    assert ramp_limit(_g("coal")) == (60.0, True)
    assert ramp_limit(_g("gas")) == (300.0, True)
    assert ramp_limit(_g("coal", ramp=2.0)) == (120.0, False)
    assert ramp_limit(_g("solar", ramp=1.0)) == (None, False)
    assert ramp_limit(_g("import")) == (None, False)
    assert ramp_limit(_g("other")) == (300.0, True)


def test_ramp_sidik_lama_tetap():
    net = sample_network()
    assert model_hash(net) == "78d852818964"  # nilai sebelum field ada (test_opf_fields)
    assert not any("ramp" in row for row in net.to_dict()["gens"])
    net.gens[0].ramp = 3.5
    assert model_hash(net) != "78d852818964"


def test_ramp_excel_bolak_balik(tmp_path):
    net = sample_network()
    ident = net.gens[0].id
    net.gens[0].ramp = 3.5
    path = str(tmp_path / "m.xlsx")
    export_workbook(net, path, 2026)
    back = import_workbook(path).net
    assert back.get("gen", ident).ramp == 3.5
    assert all(g.ramp is None for g in back.gens if g.id != ident)


def test_ramp_excel_kosong_tidak_menulis_kolom(tmp_path):
    import openpyxl

    path = str(tmp_path / "m.xlsx")
    export_workbook(sample_network(), path, 2026)
    head = [c.value for c in openpyxl.load_workbook(path)["Pembangkit"][1]]
    assert "Laju naik/turun (%/menit)" not in head


def test_ramp_negatif_ditolak():
    net = sample_network()
    g = next(g for g in net.gens if g.tp == "gas")

    def temuan():
        return [i for i in validate(net, 2026) if i.k == "gen" and i.id == g.id and i.sev == "alarm"]

    assert not temuan()
    g.ramp = 0.0
    assert not temuan() and not value_bad("ramp", 0.0, g)
    g.ramp = -1.0
    assert len(temuan()) == 1 and "Laju" in temuan()[0].msg + temuan()[0].det
    assert value_bad("ramp", -1.0, g)


KASUS = """function mpc = kasus
mpc.version = '2';
mpc.baseMVA = 100;
mpc.bus = [
    1 3 0  0 0 0 1 1 0 150 1 1.1 0.9;
    2 1 20 5 0 0 1 1 0 150 1 1.1 0.9;
];
mpc.gen = [
    1 10 0 50 -50 1 100 1 100 0 {ekor};
];
mpc.branch = [ 1 2 0.01 0.1 0 100 0 0 0 0 1 ];
"""


@pytest.mark.parametrize("ekor, harap", [
    ("0 0 0 0 0 0 0 0 15 0 0", 0.5),  # RAMP_30 = 15 MW per 30 menit
    ("0 0 0 0 0 0 0 0 0 0 0", None),
    ("", None),  # tanpa kolom RAMP_30
])
def test_ramp_impor_mpc(ekor, harap):
    net, _ = mpc_to_network(parse_mpc(KASUS.format(ekor=ekor)))
    assert net.gens[0].ramp == harap


def _fields(doc, g):
    return {f.key: f for f in describe(doc.net, "gen", g, Ctx(doc.net, 2026)).fields if f.key}


def test_ramp_panel_properti():
    doc = Document()
    by_tp = {g.tp: g for g in doc.net.gens}
    for tp, g in by_tp.items():
        f = _fields(doc, g)
        assert ("ramp" in f) == (tp != "bess"), tp
    f = _fields(doc, by_tp["gas"])["ramp"]
    assert f.label == "Laju naik/turun (%/menit)" and f.hint == "tipikal 5"
    assert _fields(doc, by_tp["solar"])["ramp"].hint == "tanpa batas"
    assert doc.edit_field("gen", by_tp["gas"].id, "ramp", "Laju", "3", False, 2)
    assert doc.net.get("gen", by_tp["gas"].id).ramp == 3.0
    assert not doc.edit_field("gen", by_tp["gas"].id, "ramp", "Laju", "inf", False, 2)

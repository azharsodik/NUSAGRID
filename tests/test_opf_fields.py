"""Field biaya pembangkit (c0, c1, c2, pmin) dan mata uang model (OPF tahap 1)."""
import math

import pytest

from nusagrid.core.document import Document
from nusagrid.core.excel_io import export_csv, export_workbook, import_csv, import_workbook
from nusagrid.core.model import Network
from nusagrid.core.sample import init_model as sample_network
from nusagrid.core.validate import validate
from nusagrid.core.viewmodel import Ctx, describe, value_bad
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.typical import COST_TYPICAL, gen_cost
from nusagrid.ui.right_panel import PropertiesPage

KEYS = ("c0", "c1", "c2", "pmin")


def _gas(net):
    return next(g for g in net.gens if g.tp == "gas")


def test_field_kosong_sidik_sama():
    net = sample_network()
    assert model_hash(net) == "78d852818964"  # nilai sebelum field biaya ada
    d = net.to_dict()
    assert "currency" not in d
    assert not any(k in row for row in d["gens"] for k in KEYS)
    assert Network.from_dict(d).currency == "USD"


def test_field_terisi_masuk_kamus_dan_sidik():
    net = sample_network()
    h0 = model_hash(net)
    net.currency = "IDR"
    net.gens[0].c1 = 40.0
    assert model_hash(net) != h0
    back = Network.from_dict(net.to_dict())
    assert back.currency == "IDR" and back.gens[0].c1 == 40.0 and back.gens[0].c2 is None


def _isi(net):
    g = net.gens[0]
    g.c0, g.c1, g.c2, g.pmin = 12.5, 55.5, 0.01, 20.0
    net.currency = "IDR"
    return g.id


def _periksa(back, ident):
    g = back.get("gen", ident)
    assert (g.c0, g.c1, g.c2, g.pmin) == (12.5, 55.5, 0.01, 20.0) and back.currency == "IDR"
    assert all(getattr(x, k) is None for x in back.gens if x.id != ident for k in KEYS)


def test_excel_bolak_balik_biaya(tmp_path):
    net = sample_network()
    ident = _isi(net)
    path = str(tmp_path / "m.xlsx")
    export_workbook(net, path, 2026)
    _periksa(import_workbook(path).net, ident)


def test_csv_bolak_balik_biaya(tmp_path):
    net = sample_network()
    ident = _isi(net)
    _periksa(import_csv(export_csv(net, str(tmp_path))).net, ident)


def test_excel_tanpa_biaya_tidak_menulis_kolom(tmp_path):
    import openpyxl

    path = str(tmp_path / "m.xlsx")
    export_workbook(sample_network(), path, 2026)
    wb = openpyxl.load_workbook(path)
    head = [c.value for c in wb["Pembangkit"][1]]
    assert not {"Biaya c0", "Biaya c1", "Biaya c2", "P min (MW)"} & set(head)
    assert "Mata uang" not in [row[0] for row in wb["Info"].iter_rows(values_only=True)]
    assert import_workbook(path).net.currency == "USD"


def _temuan(net, ident):
    return [i for i in validate(net, 2026) if i.k == "gen" and i.id == ident and i.sev == "alarm"]


@pytest.mark.parametrize("key, val", [
    ("pmin", -1.0), ("pmin", 1e9), ("pmin", math.inf), ("c0", math.inf), ("c1", math.nan), ("c2", -math.inf),
])
def test_validasi_pmin(key, val):
    net = sample_network()
    g = _gas(net)
    assert not _temuan(net, g.id)
    setattr(g, key, val)
    assert len(_temuan(net, g.id)) == 1


def test_validasi_pmin_di_batas_sah():
    net = sample_network()
    g = _gas(net)
    for v in (0.0, g.mw):
        g.pmin = v
        assert not _temuan(net, g.id) and not value_bad("pmin", v, g)
    assert value_bad("pmin", g.mw + 1, g) and value_bad("pmin", -1.0, g)


def test_gen_cost_tipikal():
    g = _gas(sample_network())
    assert gen_cost(g) == ((0.0, 70.0, 0.0), True)
    g.c1 = 10.0
    assert gen_cost(g) == ((0.0, 10.0, 0.0), True)
    g.c0, g.c2 = 3.0, 0.5
    assert gen_cost(g) == ((3.0, 10.0, 0.5), False)
    assert {k: v[1] for k, v in COST_TYPICAL.items()} == {
        "coal": 40, "gas": 70, "diesel": 200, "hydro": 5, "bio": 60,
        "solar": 0, "wind": 0, "bess": 0, "import": 100, "other": 80,
    }
    assert all(v[0] == 0 and v[2] == 0 for v in COST_TYPICAL.values())


def _fields(doc, g):
    return {f.key: f for f in describe(doc.net, "gen", g, Ctx(doc.net, 2026)).fields if f.key}


def test_panel_grup_biaya():
    doc = Document()
    g = _gas(doc.net)
    d = describe(doc.net, "gen", g, Ctx(doc.net, 2026))
    assert "Biaya" in [f.label for f in d.fields if f.kind == "head"]
    f = _fields(doc, g)
    assert [f[k].hint for k in KEYS] == ["tipikal 0", "tipikal 70", "tipikal 0", "bawaan 0"]
    assert f["c1"].unit == "USD/MWh"
    # c0 biaya boleh negatif, tidak mengikuti aturan C0 saluran
    assert doc.edit_field("gen", g.id, "c0", "Biaya c0", "-5", False, 2)
    assert doc.net.get("gen", g.id).c0 == -5.0 and not _fields(doc, doc.net.get("gen", g.id))["c0"].bad
    assert not doc.edit_field("gen", g.id, "c1", "Biaya c1", "inf", False, 2)


@pytest.mark.parametrize("key", ["k_q", "k2"])
def test_isian_hubung_singkat_gen_tetap_tidak_negatif(key):
    """Pengecualian nilai negatif hanya untuk biaya c0, bukan isian hubung singkat pembangkit."""
    doc = Document()
    pv = next(g for g in doc.net.gens if g.tp == "solar")
    assert not doc.edit_field("gen", pv.id, key, key, "-1", False, 2)
    assert getattr(doc.net.get("gen", pv.id), key) is None and "tidak negatif" in doc.message


def test_set_mata_uang():
    doc = Document()
    assert not doc.set_currency("USD") and not doc.set_currency("  ")
    assert doc.set_currency(" IDR ") and doc.net.currency == "IDR"
    assert _fields(doc, _gas(doc.net))["c1"].unit == "IDR/MWh"
    doc.undo()
    assert doc.net.currency == "USD"


def test_panel_isian_mata_uang(win):
    from conftest import pump

    panel = win.findChild(PropertiesPage)
    inp = panel._refs["currency"]
    assert inp.text() == "USD"
    inp.setText("IDR")
    inp.editingFinished.emit()
    pump()
    assert win.doc.net.currency == "IDR"
    win.doc.undo()
    pump()
    assert panel._refs["currency"].text() == "USD"

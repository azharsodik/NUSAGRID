"""Kolom model kontrol, ZIP, dan shunt bertingkat: opsional, bolak-balik, dan tampil di panel."""
import pytest
from openpyxl import load_workbook

from nusagrid.core.document import Document
from nusagrid.core.excel_io import TABLE_COLS, export_csv, export_workbook, import_csv, import_workbook
from nusagrid.core.model import Cap, Load, Network, cap_mvar, cap_steps, load_zip
from nusagrid.core.viewmodel import Ctx, chip_options, describe, value_bad

BARU = {
    "trafos": ("oltc", "ctrl_bus", "ctrl_vmin", "ctrl_vmax"),
    "gens": ("slack_w",),
    "loads": ("zp", "ip"),
    "caps": ("steps", "step", "ctrl", "ctrl_vmin", "ctrl_vmax"),
}


def test_kolom_baru_opsional_sidik_lama_tetap():
    net = Document().net
    d = net.to_dict()
    for coll, keys in BARU.items():
        assert all(k not in row for row in d[coll] for k in keys)
    assert Network.from_dict(d).to_dict() == d


def test_cap_steps_dan_mvar():
    c = Cap("K", "K", "b", 10.0, 2026)
    assert cap_steps(c) == (1, 1) and cap_mvar(c) == 10.0
    c.steps = 4
    assert cap_steps(c) == (4, 4) and cap_mvar(c) == 40.0
    c.step = 2
    assert cap_mvar(c) == 20.0
    c.step = 9
    assert cap_steps(c) == (4, 4)
    c.step = -3
    assert cap_steps(c) == (4, 0) and cap_mvar(c) == 0.0
    c.step = 4
    c.mvar = -5.0  # reaktor
    assert cap_mvar(c) == -20.0


def test_load_zip():
    d = Load("D", "D", "b", 10.0, 0.9)
    assert load_zip(d) == (0.0, 0.0)
    d.zp, d.ip = 30.0, 20.0
    assert load_zip(d) == pytest.approx((0.3, 0.2))


def _model_terisi() -> Network:
    net = Document().net
    t = net.trafos[0]
    t.oltc, t.ctrl_bus, t.ctrl_vmin, t.ctrl_vmax = True, t.b, 0.98, 1.02
    net.gens[0].slack_w = 2.0
    d = net.loads[0]
    d.zp, d.ip = 30.0, 20.0
    c = net.caps[0]
    c.steps, c.step, c.ctrl, c.ctrl_vmin, c.ctrl_vmax = 4, 2, True, 0.97, 1.03
    return net


def test_kolom_kontrol_bolak_balik_excel_dan_csv(tmp_path):
    net = _model_terisi()
    d = net.to_dict()
    assert d["trafos"][0]["oltc"] is True and d["caps"][0]["steps"] == 4 and d["gens"][0]["slack_w"] == 2.0

    p = str(tmp_path / "kontrol.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.to_dict() == d
    assert res.net.trafos[0].oltc is True and res.net.caps[0].ctrl is True

    folder = str(tmp_path / "csv")
    paths = export_csv(net, folder)
    back = import_csv(paths)
    assert back.errors == [] and back.warnings == []
    assert back.net.to_dict() == d


def test_judul_kolom_baru():
    heads = {k: [c.header for c in cols] for k, cols in TABLE_COLS.items()}
    assert heads["trafo"][-4:] == ["OLTC", "Bus kendali", "Pita bawah (pu)", "Pita atas (pu)"]
    at = heads["gen"].index("Energi (MWh)")  # sesudahnya hanya kolom BESS dan mode Q (deret waktu tahap 3)
    assert len(heads["gen"][at:]) == 14
    assert heads["gen"][at - 7] == "Bobot slack" and heads["gen"][at - 6:at] == [
        "k arus hubung singkat", "Mode hubung singkat", "k_q grid code", "k2 urutan negatif", "X/R mesin", "Profil"]
    assert heads["load"][-3:] == ["Impedansi konstan (%)", "Arus konstan (%)", "Profil"]
    assert heads["cap"][-5:] == ["Jumlah tingkat", "Tingkat aktif", "Kendali", "Pita bawah (pu)", "Pita atas (pu)"]
    assert heads["cap"][3] == "Kapasitas (Mvar)"


def test_kolom_bool_ditulis_ya_dan_nilai_asing_diperingatkan(tmp_path):
    net = _model_terisi()
    net.lines[0].eq = True
    p = str(tmp_path / "b.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    wb = load_workbook(p)
    ws = wb["Trafo"]
    head = [c.value for c in ws[1]]
    assert ws.cell(row=2, column=head.index("OLTC") + 1).value == "ya"
    assert wb["Saluran"].cell(row=2, column=[c.value for c in wb["Saluran"][1]].index("Ekuivalen") + 1).value == "ya"
    ws.cell(row=2, column=head.index("OLTC") + 1).value = "mungkin"
    wb["Shunt"].cell(row=2, column=[c.value for c in wb["Shunt"][1]].index("Kendali") + 1).value = " YA "
    wb.save(p)
    res = import_workbook(p)
    assert res.errors == []
    assert res.net.trafos[0].oltc is None and res.net.caps[0].ctrl is True
    msg = [i for i in res.warnings if i.col == "OLTC"]
    assert len(msg) == 1 and msg[0].msg == "nilai 'mungkin' tidak dikenal (isi 'ya' atau kosong). Dikosongkan."


# ---------------------------------------------------------------- panel
def _rows(kind, e, net, year=2030):
    d = describe(net, kind, e, Ctx(net, year))
    return d, {f.key: f for f in d.fields if f.key}


def test_panel_menampilkan_kolom_baru():
    net = _model_terisi()
    t, c = net.trafos[0], net.caps[0]
    d, f = _rows("trafo", t, net)
    keys = [g.key for g in d.chips]
    assert "oltc" in keys and "ctrl_bus" in keys and "ctrl_vmin" in f and "ctrl_vmax" in f
    oltc = next(g for g in d.chips if g.key == "oltc")
    assert [(v, on) for v, _t, on in oltc.options] == [(True, True), (False, False)]
    cb = next(g for g in d.chips if g.key == "ctrl_bus")
    assert [v for v, _t, _on in cb.options] == [t.a, t.b]
    assert [on for _v, _t, on in cb.options] == [False, True]
    assert f["ctrl_vmin"].value == "0,980" and f["ctrl_vmax"].unit == "pu"
    assert "zp" in _rows("load", net.loads[0], net)[1] and "ip" in _rows("load", net.loads[0], net)[1]
    assert "slack_w" in _rows("gen", net.gens[0], net)[1]
    dc, fc = _rows("cap", c, net)
    assert {"steps", "step", "ctrl_vmin", "ctrl_vmax"} <= set(fc) and "ctrl" in [g.key for g in dc.chips]


def test_chip_ctrl_bus_perlu_trafo():
    assert chip_options("trafo", "ctrl_bus") == []
    assert chip_options("trafo", "oltc") == [(True, "Ya"), (False, "Tidak")]


def test_validasi_panel_kolom_baru():
    d = Load("D", "D", "b", 10.0, 0.9)
    assert not value_bad("zp", None)
    assert value_bad("zp", -1.0) and value_bad("zp", 101.0) and not value_bad("zp", 100.0)
    d.zp, d.ip = 70.0, 40.0
    assert value_bad("zp", 70.0, d) and value_bad("ip", 40.0, d)  # jumlah lebih dari 100
    d.ip = 30.0
    assert not value_bad("zp", 70.0, d)
    assert value_bad("steps", 0) and not value_bad("steps", 1)
    c = Cap("K", "K", "b", 10.0, 2026, steps=4)
    assert not value_bad("step", 0, c) and not value_bad("step", 4, c)
    assert value_bad("step", 5, c) and value_bad("step", -1, c)
    for k in ("ctrl_vmin", "ctrl_vmax"):
        assert value_bad(k, 0.79) and value_bad(k, 1.21) and not value_bad(k, 0.8) and not value_bad(k, 1.2)
    assert value_bad("slack_w", -0.1) and not value_bad("slack_w", 0.0)
    assert value_bad("zp", float("nan"))


def test_edit_jumlah_tingkat_bulat():
    doc = Document()
    kid = doc.net.caps[0].id
    assert doc.edit_field("cap", kid, "steps", "Jumlah tingkat", "4", False)
    assert doc.net.caps[0].steps == 4 and isinstance(doc.net.caps[0].steps, int)
    assert not doc.edit_field("cap", kid, "step", "Tingkat aktif", "1,5", False)
    assert doc.edit_field("cap", kid, "step", "Tingkat aktif", "2", False)
    assert doc.net.caps[0].step == 2 and isinstance(doc.net.caps[0].step, int)

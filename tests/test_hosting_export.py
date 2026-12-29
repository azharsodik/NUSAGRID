"""Ekspor kapasitas tampung (engine/export_study.py): lembar dan kolom, penulisan status, CSV, hasil usang. Tanpa Qt."""
import copy
import csv
import dataclasses

import pytest
from openpyxl import load_workbook
from test_hosting import YEAR, radial

from nusagrid.engine import hosting as H
from nusagrid.engine.export import StaleResultError
from nusagrid.engine.export_study import export_hc_csv, export_hc_workbook, hc_summary, hc_tables
from nusagrid.fmt import kv_text

BASE_COLS = ["Bus", "Nama", "kV", "Pulau"]
PV_COLS = ["PLTS (MW)", "Pembatas PLTS", "Elemen PLTS", "Nilai PLTS (pu/%)", "Jam PLTS"]
LOAD_COLS = ["Beban (MW)", "Pembatas beban", "Elemen beban", "Nilai beban (pu/%)", "Jam beban"]


@pytest.fixture(scope="module")
def net():
    return radial()


@pytest.fixture(scope="module")
def res(net):
    return H.run_hosting_capacity(net, YEAR, H.HostingOptions(kinds=("pv", "load"), workers=1))


@pytest.fixture(scope="module")
def res_pv(net):
    return H.run_hosting_capacity(net, YEAR, H.HostingOptions(workers=1))


def rows_of(t):
    return {r[0]: dict(zip([c.header for c in t.cols], r)) for r in t.rows}


def column_b(ws) -> str:
    return "\n".join(str(r[1]) for r in ws.iter_rows(values_only=True) if len(r) > 1 and r[1] is not None)


def test_ekspor_lembar_dan_kolom(net, res, tmp_path):
    path = tmp_path / "hc.xlsx"
    export_hc_workbook(res, net, str(path), "Proyek uji", "Dasar")
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Per bus", "Asumsi"]
    assert [c.value for c in wb["Per bus"][1]] == BASE_COLS + PV_COLS + LOAD_COLS + ["Keterangan"]
    values = list(wb["Per bus"].iter_rows(values_only=True))
    rows = {r[0]: dict(zip(values[0], r)) for r in values[1:]}
    assert set(rows) == {"A", "B", "C"}
    assert rows["A"]["PLTS (MW)"] in (None, "") and rows["A"]["Keterangan"] == "Dilewati: bus slack"
    assert rows["C"]["Pulau"] == 1
    c = next(b for b in res.buses if b.id == "c")
    assert rows["C"]["PLTS (MW)"] == pytest.approx(c.pv.mw, abs=0.005)
    assert rows["C"]["Pembatas PLTS"] == H.CRIT_TEXT[c.pv.crit]
    assert rows["C"]["Jam PLTS"] == f"jam ke-{c.pv.row:,}".replace(",", ".") + f" ({c.pv.hour_label})"
    assert rows["C"]["Nilai PLTS (pu/%)"] == pytest.approx(c.pv.value, abs=0.0005)
    summary = column_b(wb["Ringkasan"])
    assert "Proyek uji" in summary and f"Dasar ({YEAR})" in summary
    assert res.issues and all(i.rule in summary and i.msg in summary for i in res.issues)
    notes = column_b(wb["Asumsi"])
    assert all(a in notes for a in res.assumptions)
    assert "Jam kandidat PLTS, pulau 1: jam ke-" in notes and "Jam kandidat beban, pulau 1: jam ke-" in notes
    assert any(i.rule == "HC01" for i in res.issues) and "HC01: " in notes


def test_ekspor_hanya_pv(net, res_pv):
    (t,) = hc_tables(res_pv, net)
    assert t.key == "Per bus" and [c.header for c in t.cols] == BASE_COLS + PV_COLS + ["Keterangan"]
    summary = "\n".join(str(v) for row in hc_summary(res_pv) for v in row)
    assert "Kapasitas tampung PLTS" in summary and "Kapasitas tampung beban" not in summary


def test_ekspor_status_dan_elemen(net, res):
    """"upper" ditulis "≥ MW" tanpa pembatas; "zero" 0 dengan pembatasnya; elemen lewat teks tampilan."""
    fake = copy.copy(res)
    b = dataclasses.replace(
        res.buses[1], pv=H.KindResult(100.0, "upper", None, None, 12, "x"),
        load=H.KindResult(0.0, "zero", H.THERMAL, "trafo3:T:hv", -1, H.LEVEL_LABEL, 101.0),
    )
    c = dataclasses.replace(res.buses[2], pv=H.KindResult(1.5, "ok", H.V_HIGH, "c", 30, "y", 1.06), load=None)
    fake.buses = [res.buses[0], b, c]
    rows = rows_of(hc_tables(fake, net)[0])
    assert rows["B"]["PLTS (MW)"] == "≥ 100,00"
    assert (rows["B"]["Pembatas PLTS"], rows["B"]["Elemen PLTS"], rows["B"]["Jam PLTS"]) == ("", "", "")
    assert rows["B"]["Beban (MW)"] == 0.0 and rows["B"]["Pembatas beban"] == "Pembebanan"
    assert rows["B"]["Elemen beban"] == "T (hv)" and rows["B"]["Jam beban"] == H.LEVEL_LABEL
    assert rows["C"]["Elemen PLTS"] == "C"  # id bus ditulis seperti kolom Bus
    assert (rows["B"]["Nilai PLTS (pu/%)"], rows["B"]["Nilai beban (pu/%)"], rows["C"]["Nilai PLTS (pu/%)"]) == (None, 101.0, 1.06)
    assert rows["C"]["Beban (MW)"] is None and "beban tidak dihitung" in rows["C"]["Keterangan"]


def test_ekspor_csv_angka(net, res, tmp_path):
    paths = export_hc_csv(res, net, str(tmp_path / "csv"), "Uji")
    assert [p.replace("\\", "/").rsplit("/", 1)[1] for p in paths] == [f"Uji_hasil-{YEAR}_Per bus.csv"]
    with open(paths[0], newline="", encoding="utf-8-sig") as f:
        values = list(csv.reader(f, delimiter=";"))
    assert values[0] == BASE_COLS + PV_COLS + LOAD_COLS + ["Keterangan"]
    rows = {r[0]: dict(zip(values[0], r)) for r in values[1:]}
    for b in res.buses:
        for header, kr in (("PLTS (MW)", b.pv), ("Beban (MW)", b.load)):
            text = rows[b.id.upper()][header]
            if kr is None:
                assert text == ""
            else:
                assert float(text.replace("≥ ", "").replace(".", "").replace(",", ".")) == pytest.approx(kr.mw, abs=0.005)
    c = next(b for b in res.buses if b.id == "c")
    assert float(rows["C"]["Nilai PLTS (pu/%)"].replace(",", ".")) == pytest.approx(c.pv.value, abs=0.0005)
    assert not list((tmp_path / "csv").glob("*.part"))


def test_ekspor_batas_atas_ke_berkas(net, tmp_path):
    upper = H.run_hosting_capacity(net, YEAR, H.HostingOptions(p_max=0.5, workers=1))
    path = export_hc_csv(upper, net, str(tmp_path))[0]
    with open(path, encoding="utf-8-sig") as f:
        assert "≥ 0,50" in f.read()


def test_ekspor_hasil_usang(net, res, tmp_path):
    changed = copy.deepcopy(net)
    changed.loads[0].mw += 1.0
    with pytest.raises(StaleResultError):
        export_hc_workbook(res, changed, str(tmp_path / "usang.xlsx"))
    with pytest.raises(StaleResultError):
        export_hc_csv(res, changed, str(tmp_path / "usang"))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("kv,text", [(0.4, "0,4"), (13.8, "13,8"), (0.38, "0,38"), (150.0, "150"), (1100.0, "1100")])
def test_ekspor_kv_desimal(net, res_pv, tmp_path, kv, text):
    """Kolom kV di Excel (format General, nilai utuh) dan CSV; teks pilihan bus pada Asumsi memakai kv_text."""
    fake = copy.copy(res_pv)
    fake.buses = [dataclasses.replace(b, kv=kv) for b in res_pv.buses]
    fake.options = dataclasses.replace(res_pv.options, kv=kv)
    with open(export_hc_csv(fake, net, str(tmp_path / "csv"))[0], newline="", encoding="utf-8-sig") as f:
        values = list(csv.reader(f, delimiter=";"))
    assert [r[values[0].index("kV")] for r in values[1:]] == [text] * len(fake.buses)
    path = tmp_path / "hc.xlsx"
    export_hc_workbook(fake, net, str(path))
    wb = load_workbook(path)
    cell = wb["Per bus"].cell(row=2, column=BASE_COLS.index("kV") + 1)
    assert cell.value == kv and cell.number_format == "General"
    assert f"bus {kv_text(kv)} kV" in column_b(wb["Asumsi"])

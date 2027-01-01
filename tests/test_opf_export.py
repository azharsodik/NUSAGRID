"""Ekspor hasil OPF ke Excel dan CSV."""
import csv
import os

import pytest
from openpyxl import load_workbook

from nusagrid.core.sample import init_model
from nusagrid.engine.export import StaleResultError
from nusagrid.engine.export_study import export_opf_csv, export_opf_workbook, opf_tables
from nusagrid.engine.opf import run_opf
from opf_ref import contoh_opf


@pytest.fixture(scope="module")
def hasil():
    net = contoh_opf()
    res = run_opf(net, 2026)
    assert res.status == "optimal"
    return res, net


def _header(ws) -> list:
    return [c.value for c in ws[1]]


def test_ekspor_opf(hasil, tmp_path):
    res, net = hasil
    path = str(tmp_path / "opf.xlsx")
    export_opf_workbook(res, net, path, "Proyek uji", "Dasar")
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Pembangkit", "Bus", "Kendala", "Asumsi"]
    assert {"Kode", "Nama", "Bus", "P (MW)", f"Biaya ({res.currency}/jam)"} <= set(_header(wb["Pembangkit"]))
    assert f"LMP ({res.currency}/MWh)" in _header(wb["Bus"]) and "Kendala" in _header(wb["Kendala"])
    assert wb["Pembangkit"].max_row == len(res.gens) + 1 and wb["Bus"].max_row == len(net.buses) + 1
    summary = {r[0].value: r[1].value for r in wb["Ringkasan"].iter_rows() if r[0].value}
    assert summary["Status"] == "Optimal" and res.currency in summary["Biaya per jam"]

    files = export_opf_csv(res, net, str(tmp_path / "csv"), "uji", "Proyek uji", "Dasar")
    assert [os.path.basename(f) for f in files] == [
        f"uji-opf_hasil-2026_{t.key}.csv" for t in opf_tables(res, net)]
    assert [t.key for t in opf_tables(res, net)] == ["Pembangkit", "Bus", "Kendala"]
    with open(files[1], encoding="utf-8-sig") as f:
        table = list(csv.reader(f, delimiter=";"))
    assert len(table) == len(net.buses) + 1 and table[0][0] == "Bus" and "," in table[1][3]


def test_ekspor_tidak_layak(tmp_path):
    net = init_model()
    res = run_opf(net, 2026)
    assert res.status == "infeasible"
    gens, buses, bindings = opf_tables(res, net)
    assert gens.rows == () and bindings.rows == ()
    assert all(r[3] is None and r[-1] for r in buses.rows)
    export_opf_workbook(res, net, str(tmp_path / "x.xlsx"))


def test_ekspor_usang_ditolak(hasil, tmp_path):
    res, _ = hasil
    net = contoh_opf()
    net.loads[0].mw += 1.0
    with pytest.raises(StaleResultError):
        export_opf_csv(res, net, str(tmp_path / "tidak-dibuat"))
    assert not (tmp_path / "tidak-dibuat").exists()

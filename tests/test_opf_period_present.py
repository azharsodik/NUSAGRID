"""OPF periode (tahap 3), Task 6 tanpa layar: ringkasan, tabel, ekspor Excel/CSV, dan overlay LMP rata-rata."""
import csv
import dataclasses
import os

import numpy as np
import pytest
from openpyxl import load_workbook

from nusagrid.core.profiles import hour_label
from nusagrid.engine.export import StaleResultError
from nusagrid.engine.export_study import export_opf_period_csv, export_opf_period_workbook
from nusagrid.engine.opf import OpfOptions
from nusagrid.engine.opf_period import run_opf_period
from nusagrid.engine.present_study import (
    OpfOverlay, duration_text, opf_period_banner, opf_period_summary, opf_period_tables,
)
from nusagrid.fmt import code, fm
from opf_period_ref import contoh_bess


def hitung(hours: int = 48, compare: bool = True, net=None):
    if net is None:
        net, year = contoh_bess()
    else:
        year = 2026
    res = run_opf_period(net, year, OpfOptions(mode="dc", cond="period", start=0, hours=hours, compare=compare))
    assert res.status in ("optimal", "check"), res.issues
    return res, net


@pytest.fixture(scope="module")
def hasil():
    return hitung()


def test_ringkasan_periode(hasil):
    res, _net = hasil
    cur = res.currency
    s = dict(opf_period_summary(res))
    assert s["Status"] == "Optimal"
    assert s["Biaya periode"] == f"{fm(res.cost, 0)} {cur}"
    assert s["Biaya tanpa BESS"] == f"{fm(res.cost_nobess, 0)} {cur}"
    assert s["Nilai BESS"] == f"{fm(res.value, 0)} {cur}"
    assert s["Keausan BESS"].startswith(f"{fm(res.wear_cost, 0)} {cur}")
    assert s["BESS diisi"] == f"{fm(res.charge_mwh, 1)} MWh"
    assert s["BESS dibuang"] == f"{fm(res.discharge_mwh, 1)} MWh"
    e = sum(b.e_mwh for b in res.bess)
    assert s["Siklus setara"] == fm(res.discharge_mwh / e, 2)
    assert s["Pembangkitan"] == f"{fm(res.gen_mwh, 1)} MWh" and s["Beban"] == f"{fm(res.load_mwh, 1)} MWh"
    assert s["Jam laju mengikat"] == f"{fm(res.ramp_hours)} jam"
    assert s["Jam tidak layak"] == f"{fm(res.infeasible_hours)} jam"
    voll = dataclasses.replace(res, value_voll=True, unserved_avoided_mwh=12.5)
    s = dict(opf_period_summary(voll))
    assert s["Nilai BESS"].endswith("(termasuk VOLL)")
    assert s["Energi tak terlayani yang dihindari BESS"] == f"{fm(12.5, 1)} MWh"


def test_ringkasan_tanpa_pembanding_dan_tanpa_bess():
    res, _net = hitung(compare=False)
    s = dict(opf_period_summary(res))
    assert res.value is None
    assert s["Nilai BESS"] == "Tidak dihitung (pembanding tanpa BESS dimatikan)"
    assert s["Biaya tanpa BESS"] == "Tidak dihitung"
    from opf_ref import contoh_opf

    res, _net = hitung(net=contoh_opf())
    s = dict(opf_period_summary(res))
    assert "Nilai BESS" not in s and "Biaya tanpa BESS" not in s and "BESS diisi" not in s


def test_tabel_periode(hasil):
    res, _net = hasil
    t = opf_period_tables(res)
    assert list(t) == ["Jam", "Pembangkit", "BESS"]
    cols, rows = t["Jam"]
    heads = [h for h, _nd in cols]
    cur = res.currency
    assert heads == ["Jam", f"Biaya ({cur})", f"Biaya tanpa BESS ({cur})", "Pembangkitan (MW)", "Beban (MW)",
                     "P BESS (MW)", f"LMP min ({cur}/MWh)", f"LMP rata-rata ({cur}/MWh)", f"LMP maks ({cur}/MWh)",
                     "Status"]
    assert len(rows) == res.hours
    assert rows[0][0] == hour_label(res.year, res.start)
    assert rows[5][1] == pytest.approx(res.hour_cost[5], abs=0.01)
    assert rows[5][2] == pytest.approx(res.hour_cost_nobess[5], abs=0.01)
    assert rows[5][7] == pytest.approx(res.lmp_avg[5], abs=1e-3) and rows[5][9] == "Optimal"
    cols, rows = t["Pembangkit"]
    assert [h for h, _ in cols][:4] == ["Kode", "Bus", "Jenis", "Energi (MWh)"]
    assert len(rows) == len(res.gens) and rows[0][0] == res.gens[0].id
    assert rows[0][3] == pytest.approx(res.gens[0].mwh, abs=1e-3)
    cols, rows = t["BESS"]
    assert [h for h, _ in cols][:5] == ["Kode", "Bus", "E (MWh)", "Diisi (MWh)", "Dibuang (MWh)"]
    assert [r[0] for r in rows] == [b.id for b in res.bess] == res.bess_ids
    assert rows[0][4] == pytest.approx(res.bess[0].discharge_mwh, abs=1e-3)


def test_ekspor_periode_excel_csv(hasil, tmp_path):
    res, net = hasil
    path = str(tmp_path / "periode.xlsx")
    export_opf_period_workbook(res, net, path, "Proyek uji", "Dasar")
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Jam", "Pembangkit", "BESS", "Asumsi"]
    summary = {r[0]: r[1] for r in wb["Ringkasan"].iter_rows(values_only=True) if r[0]}
    assert summary["Biaya periode"] == f"{fm(res.cost, 0)} {res.currency}"
    assert summary["Nilai BESS"] == f"{fm(res.value, 0)} {res.currency}"
    assert summary["Proyek"] == "Proyek uji"
    jam = list(wb["Jam"].iter_rows(values_only=True))
    hdr = jam.index(next(r for r in jam if r[0] == "Jam"))
    data = jam[hdr + 1:]
    assert len(data) == res.hours
    assert data[3][1] == pytest.approx(res.hour_cost[3], abs=0.01)
    gen = list(wb["Pembangkit"].iter_rows(values_only=True))
    assert any(r[0] == res.gens[0].id and r[3] == pytest.approx(res.gens[0].mwh, abs=1e-3) for r in gen)
    bess = list(wb["BESS"].iter_rows(values_only=True))
    assert any(r[0] == "B-A" for r in bess)
    asm = [r[1] for r in wb["Asumsi"].iter_rows(values_only=True) if isinstance(r[0], int)]
    assert asm == list(res.assumptions)

    folder = str(tmp_path / "csv")
    paths = export_opf_period_csv(res, net, folder, "Uji")
    assert [os.path.basename(p) for p in paths] == [f"Uji-opf-periode_hasil-{res.year}_{k}.csv"
                                                   for k in ("Jam", "Pembangkit", "BESS")]
    with open(paths[0], encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=";"))
    assert len(rows) == res.hours + 1
    assert rows[1][1] == fm(res.hour_cost[0], 2).replace(".", "")

    net.loads[0].mw += 1.0  # model berubah: ekspor menolak sebelum berkas dibuat
    with pytest.raises(StaleResultError):
        export_opf_period_workbook(res, net, str(tmp_path / "usang.xlsx"))
    with pytest.raises(StaleResultError):
        export_opf_period_csv(res, net, str(tmp_path / "usang"))
    assert not os.path.exists(tmp_path / "usang.xlsx") and not os.path.exists(tmp_path / "usang")
    net.loads[0].mw -= 1.0


def test_overlay_periode(hasil):
    res, net = hasil
    ov = OpfOverlay(res, net)
    j = res.bus_ids.index("pnk")
    avg = float(np.nanmean(res.bus_lmp[:, j]))
    tag = ov.bus("pnk")
    assert tag is not None and tag.text == f"{fm(avg, 1)} {res.currency}/MWh"
    assert "LMP rata-rata" in tag.tip and code("pnk") in tag.tip
    assert ov.legend() and ov.branch("line", "x") is None
    long, net2 = hitung(hours=200)
    assert long.bus_lmp is None
    ov = OpfOverlay(long, net2)
    assert ov.legend() == [] and ov.bus("pnk") is None and ov.bus_status("pnk") is None


def test_banner_dan_durasi(hasil):
    res, _net = hasil
    assert opf_period_banner(res, False) is None
    stale = opf_period_banner(res, True)
    assert stale[0] == "caution" and "Hitung ulang" in stale[1]
    assert opf_period_banner(dataclasses.replace(res, status="failed"), False)[0] == "alarm"
    assert opf_period_banner(dataclasses.replace(res, status="check"), False)[0] == "caution"
    assert duration_text(0.2) == "kurang dari 1 detik"
    assert duration_text(42.4) == "42 detik"
    assert duration_text(150) == "3 menit"
    assert duration_text(2.5 * 3600) == "2,5 jam"


def test_ekspor_hasil_gagal(tmp_path):
    """Hasil gagal sebelum LP (model terblokir): hours > 0 tetapi tanpa data per jam. Ekspor tetap jalan dengan
    ringkasan, temuan, dan asumsi, tanpa baris per jam."""
    from nusagrid.engine.opf_period import OpfPeriodResult
    from nusagrid.engine.postprocess import model_hash

    net, year = contoh_bess()
    res = OpfPeriodResult("failed", "dc", year, 0, 48, "x", model_hash=model_hash(net), assumptions=["a"])
    assert {k: len(rows) for k, (_c, rows) in opf_period_tables(res).items()} == {"Jam": 0, "Pembangkit": 0, "BESS": 0}
    path = str(tmp_path / "gagal.xlsx")
    export_opf_period_workbook(res, net, path)
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Jam", "Pembangkit", "BESS", "Asumsi"]
    summary = {r[0]: r[1] for r in wb["Ringkasan"].iter_rows(values_only=True) if r[0]}
    assert summary["Status"] == "Gagal dipecahkan" and summary["Biaya periode"] == "–"
    paths = export_opf_period_csv(res, net, str(tmp_path / "csv"))
    with open(paths[0], encoding="utf-8-sig", newline="") as f:
        assert len(list(csv.reader(f, delimiter=";"))) == 1  # judul saja

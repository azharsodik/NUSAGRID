"""Tampilan dan ekspor hasil VVO tanpa Qt: tabel tuas dan tegangan (satu jam), ringkasan periode dan operasi, overlay
tegangan sesudah dengan tanda tuas berubah, serta buku kerja Excel dan CSV (kepala, baris, satuan)."""
import csv
import dataclasses

import pytest
from openpyxl import load_workbook

from nusagrid.engine.export import StaleResultError
from nusagrid.engine.export_study import export_vvo_csv, export_vvo_workbook
from nusagrid.engine.postprocess import status_voltage
from nusagrid.engine.present_study import VvoOverlay, vvo_summary, vvo_tables
from nusagrid.engine.schema import Limits
from nusagrid.engine import vvo
from nusagrid.engine.vvo import VvoOptions, run_vvo
from nusagrid.fmt import code, fm
from vvo_ref import YEAR, small_vvo_net


@pytest.fixture(scope="module")
def hour():
    net = small_vvo_net()
    res = run_vvo(net, YEAR, VvoOptions(cond="level"))
    assert res.status == "ok" and res.levers
    return net, res


@pytest.fixture(scope="module")
def period():
    net = small_vvo_net()
    res = run_vvo(net, YEAR, VvoOptions(scope="period", hours=24))
    assert res.status in ("ok", "check") and res.period is not None
    return net, res


def _text(v, nd):
    return fm(v, nd)


def num(text: str) -> float:
    return float(text.replace(".", "").replace(",", ".").replace("\u2212", "-"))


def test_tabel_tuas_sebelum_sesudah(hour):
    _net, res = hour
    tables = vvo_tables(res)
    assert set(tables) == {"tuas", "tegangan"}
    tuas = tables["tuas"]
    assert len(tuas.rows) == len(res.levers)
    by_id = {(r.kind, r.id): r for r in tuas.rows}
    nd = {"tap": 0, "cap": 0, "vset": 3, "q": 2}
    kind_of = {"tap": "trafo", "cap": "cap", "vset": "bus", "q": "gen"}
    for lv in res.levers:
        row = by_id[(kind_of[lv.kind], lv.ident)]
        cells = [c.text for c in row.cells]
        assert cells[-2] == _text(lv.before, nd[lv.kind]) and cells[-1] == _text(lv.after, nd[lv.kind])
        assert "→" in row.tip or lv.before == lv.after
    # tuas yang berubah lebih dulu
    order = [abs(num(r.cells[-1].text) - num(r.cells[-2].text)) > 1e-9 for r in tuas.rows]
    assert sorted(order, reverse=True) == order and any(order)
    teg = tables["tegangan"]
    assert {c.unit for c in teg.columns[1:]} == {"pu"}
    after = [num(r.cells[2].text) for r in teg.rows]
    assert after == sorted(after) and 0 < len(teg.rows) <= 10
    low = min(res.buses, key=lambda b: b.v_after)
    assert teg.rows[0].id == low.id and teg.rows[0].kind == "bus"
    lim = Limits()
    assert teg.rows[0].cells[2].status == status_voltage(low.v_after, lim)
    summary = dict(vvo_summary(res))
    assert summary["Lingkup"] == "Satu jam"
    assert summary["Rugi sebelum"] == f"{fm(res.loss_before, 3)} MW"
    assert summary["Rugi sesudah"] == f"{fm(res.loss_after, 3)} MW"


def test_ringkasan_periode_mwh(period):
    _net, res = period
    per = res.period
    tables = vvo_tables(res)
    assert set(tables) == {"ringkasan_periode", "operasi"}
    rows = {r.cells[0].text: [c.text for c in r.cells[1:]] for r in tables["ringkasan_periode"].rows}
    assert rows["Rugi (MWh)"] == [fm(res.loss_before, 2), fm(res.loss_after, 2)]
    assert rows["Jam melanggar"] == [fm(per.viol_h_base), fm(per.viol_h_vvo)]
    assert rows["Operasi tap"] == [fm(per.tap_ops_base), fm(per.tap_ops_vvo)]
    assert rows["Operasi kapasitor"] == [fm(per.cap_ops_base), fm(per.cap_ops_vvo)]
    ops = tables["operasi"]
    assert {(r.kind, r.id) for r in ops.rows} == {tuple(k.split(":", 1)) for k in per.lever_ops}
    for r in ops.rows:
        n, common = per.lever_ops[f"{r.kind}:{r.id}"]
        assert [c.text for c in r.cells[1:]] == [fm(n), fm(common, 0)]
    summary = dict(vvo_summary(res))
    assert summary["Lingkup"] == "Periode"
    assert summary["Rugi tanpa VVO"] == f"{fm(res.loss_before, 3)} MWh"
    assert summary["Rugi dengan VVO"] == f"{fm(res.loss_after, 3)} MWh"
    assert summary["Jam melanggar"] == f"{fm(per.viol_h_base)} → {fm(per.viol_h_vvo)} jam"
    assert summary["Operasi tap"] == f"{fm(per.tap_ops_base)} → {fm(per.tap_ops_vvo)}"
    assert summary["Operasi kapasitor"] == f"{fm(per.cap_ops_base)} → {fm(per.cap_ops_vvo)}"


def test_overlay_tegangan_dan_tanda(hour, period):
    net, res = hour
    ov = VvoOverlay(res, net)
    lim = Limits()
    for b in res.buses:
        tag = ov.bus(b.id)
        assert tag.text.startswith(f"{fm(b.v_after, 3)} pu")
        assert tag.status == ov.bus_status(b.id) == status_voltage(b.v_after, lim)
        assert f"{fm(b.v_before, 3)} → {fm(b.v_after, 3)} pu" in tag.tip
    taps = [lv for lv in res.levers if lv.kind == "tap"]
    for lv in taps:
        tag = ov.branch("trafo", lv.ident)
        assert tag is not None and f"tap {fm(lv.before, 0)} → {fm(lv.after, 0)}" in tag.tip
        assert tag.text == f"tap {fm(lv.before, 0)} → {fm(lv.after, 0)}"
    cap = next(lv for lv in res.levers if lv.kind == "cap")
    cap_bus = net.get("cap", cap.ident).bus
    tag = ov.bus(cap_bus)
    assert tag.text.endswith("◆") and f"tingkat {fm(cap.before, 0)} → {fm(cap.after, 0)}" in tag.tip
    moved = {net.get("cap", lv.ident).bus for lv in res.levers if lv.kind == "cap" and lv.after != lv.before}
    moved |= {net.get("gen", lv.ident).bus for lv in res.levers if lv.kind == "q" and lv.after != lv.before}
    moved |= {lv.ident for lv in res.levers if lv.kind == "vset" and lv.after != lv.before}
    quiet = [b.id for b in res.buses if b.id not in moved]
    assert quiet and not ov.bus(quiet[0]).text.endswith("◆")
    assert ov.branch("line", net.lines[0].id) is None and ov.bus("tidak-ada") is None
    site = ov.site([cap_bus, quiet[0]])
    assert site is not None and code(cap_bus) in site.tip or code(quiet[0]) in site.tip
    # tuas tanpa perubahan: tanpa label cabang
    same = dataclasses.replace(res, levers=[dataclasses.replace(lv, after=lv.before) for lv in res.levers])
    ov2 = VvoOverlay(same, net)
    assert all(ov2.branch("trafo", lv.ident) is None for lv in taps)
    # hasil periode: tanpa label
    pnet, pres = period
    ov3 = VvoOverlay(pres, pnet)
    assert ov3.bus(pnet.buses[0].id) is None and ov3.bus_status(pnet.buses[0].id) is None


def test_ekspor_excel_csv(hour, period, tmp_path):
    net, res = hour
    path = str(tmp_path / "vvo.xlsx")
    export_vvo_workbook(res, path, net=net)
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Tuas", "Tegangan", "Asumsi"]
    summary = {r[0].value: r[1].value for r in wb["Ringkasan"].iter_rows() if r[0].value}
    assert summary["Rugi sebelum"].endswith(" MW") and summary["Lingkup"] == "Satu jam"
    head = [c.value for c in wb["Tegangan"][1]]
    assert head == ["Bus", "Nama", "kV", "V sebelum (pu)", "V sesudah (pu)"]
    assert wb["Tegangan"].max_row == 1 + len(res.buses)
    tuas_head = [c.value for c in wb["Tuas"][1]]
    assert {"Sebelum", "Sesudah", "Satuan", "P jam (MW)"} <= set(tuas_head)
    assert wb["Tuas"].max_row == 1 + len(res.levers)
    units = {r[tuas_head.index("Jenis")].value: r[tuas_head.index("Satuan")].value
             for r in wb["Tuas"].iter_rows(min_row=2)}
    assert units["Tap OLTC"] == "posisi" and units["Kapasitor"] == "tingkat" and units["Q inverter"] == "Mvar"
    kv = {r[0].value: r[2].value for r in wb["Tegangan"].iter_rows(min_row=2)}
    b0 = net.buses[0]
    assert kv[code(b0.id)] == b0.kv

    files = export_vvo_csv(res, str(tmp_path / "csv"), net=net, base="uji")
    assert [f.rsplit("_", 1)[1] for f in files] == ["Tuas.csv", "Tegangan.csv"]
    with open(files[1], encoding="utf-8-sig") as f:
        rows = list(csv.reader(f, delimiter=";"))
    assert rows[0] == ["Bus", "Nama", "kV", "V sebelum (pu)", "V sesudah (pu)"] and len(rows) == 1 + len(res.buses)
    assert "uji-vvo" in files[0]

    pnet, pres = period
    path = str(tmp_path / "vvo-periode.xlsx")
    export_vvo_workbook(pres, path, net=pnet)
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "RingkasanPeriode", "RugiPerJam", "Operasi", "Asumsi"]
    rp = {r[0].value: [c.value for c in r[1:]] for r in wb["RingkasanPeriode"].iter_rows(min_row=2)}
    assert [c.value for c in wb["RingkasanPeriode"][1]] == ["Kasus", "Rugi (MWh)", "Jam melanggar", "Operasi tap",
                                                          "Operasi kapasitor"]
    per = pres.period
    assert rp["Tanpa VVO"] == [pytest.approx(pres.loss_before, abs=1e-3), per.viol_h_base, per.tap_ops_base,
                               per.cap_ops_base]
    assert rp["Dengan VVO"] == [pytest.approx(pres.loss_after, abs=1e-3), per.viol_h_vvo, per.tap_ops_vvo,
                                per.cap_ops_vvo]
    head = [c.value for c in wb["RugiPerJam"][1]]
    assert head == ["Jam", "Waktu", "Rugi tanpa VVO (MW)", "Rugi dengan VVO (MW)"]
    assert wb["RugiPerJam"].max_row == 1 + pres.period.hours
    files = export_vvo_csv(pres, str(tmp_path / "csv2"), net=pnet)
    assert [f.rsplit("_", 1)[1] for f in files] == ["RingkasanPeriode.csv", "RugiPerJam.csv", "Operasi.csv"]

    # model berubah: ekspor ditolak sebelum berkas dibuat
    other = net.clone()
    other.loads[0].mw += 1.0
    with pytest.raises(StaleResultError):
        export_vvo_workbook(res, str(tmp_path / "usang.xlsx"), net=other)
    with pytest.raises(StaleResultError):
        export_vvo_csv(res, str(tmp_path / "usang"), net=other)
    assert not (tmp_path / "usang").exists() and not (tmp_path / "usang.xlsx").exists()


def test_overlay_vset_di_bus_model(hour):
    """M6: tuas vset berkunci bus hitung (kopel bus); tanda ◆ dan catatannya ada di bus model pembangkitnya."""
    net, res = hour
    g = net.gens[0]
    fake = vvo.VvoLeverResult("bus:hitung-9:v", "vset", "hitung-9", "Setelan tegangan", 1.0, 1.02, 0.95, 1.05,
                              (g.id,))
    ov = VvoOverlay(dataclasses.replace(res, levers=[fake]), net)
    tag = ov.bus(g.bus)
    assert tag is not None and tag.text.endswith("◆") and "Setelan tegangan" in tag.tip
    assert "hitung-9" not in ov._notes


def test_judul_periode_mwh_dari_hasil(period):
    """M5: MWh pesan status periode = res.loss_before/res.loss_after (jam `ok`), sama dengan kartu, juga bila jam
    yang tidak `ok` punya rugi berhingga."""
    from nusagrid.ui.state import vvo_headline

    _net, res = period
    per = res.period
    base = per.loss_base.copy()
    base[0] = 1e6  # jam bukan `ok` dengan rugi berhingga: tidak masuk MWh hasil
    odd = dataclasses.replace(res, loss_before=12.345, loss_after=10.0, period=dataclasses.replace(per, loss_base=base))
    text = vvo_headline(odd)
    assert f"rugi {fm(12.345, 1)} → {fm(10.0, 1)} MWh" in text

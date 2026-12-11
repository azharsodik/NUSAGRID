"""Model tampilan dan ekspor hasil hubung singkat dan aliran daya tak seimbang, diuji tanpa layar."""
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nusagrid.core.sample import init_model  # noqa: E402
from nusagrid.engine import present_study as ps  # noqa: E402
from nusagrid.engine.export import StaleResultError  # noqa: E402
from nusagrid.engine.export_study import (  # noqa: E402
    export_sc_workbook,
    export_ub_workbook,
    sc_summary,
    sc_tables,
    ub_summary,
    ub_tables,
)
from nusagrid.engine.shortcircuit import ShortCircuitOptions, available, run_short_circuit  # noqa: E402
from nusagrid.engine.unbalanced import run_unbalanced  # noqa: E402

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
needs_pp = pytest.mark.skipif(not available(), reason="pandapower tidak terpasang")


def unbalanced_net():
    """Model contoh dengan beban D-01 tak seimbang (50/30/20 %); varian 2026 punya pelanggaran fasa di STG."""
    net = init_model()
    d = net.loads[0]
    d.pa, d.pb, d.pc = 50.0, 30.0, 20.0
    return net


@pytest.fixture(scope="module")
def sc():
    net = init_model()
    net.bus("pnk").ib = 10.0  # Ik" 1 fasa PNK 10,43 kA: melewati kapasitas
    net.bus("sgk").ib = 12.5  # 11,87 kA: 95 %, waspada
    return net, run_short_circuit(net, 2026, now=NOW)


@pytest.fixture(scope="module")
def ub():
    net = unbalanced_net()
    return net, run_unbalanced(net, 2026, now=NOW)


# ---------------------------------------------------------------- hubung singkat
@needs_pp
def test_sc_kartu_dan_status_pemutus(sc):
    _net, res = sc
    cards = {c[0]: c for c in ps.sc_cards(res)}
    assert list(cards) == ['Ik" 3 fasa maks.', 'Ik" 1 fasa maks.', 'Sk" maks.', "Beban pemutus maks."]
    assert cards['Ik" 3 fasa maks.'][1:3] == ("12,31", "kA") and "SES" in cards['Ik" 3 fasa maks.'][5]
    duty = cards["Beban pemutus maks."]
    assert duty[3] == "alarm" and duty[4] == "Galat" and duty[5].startswith("PNK")


@needs_pp
def test_sc_tanpa_kapasitas_pemutus_tidak_dinilai():
    res = run_short_circuit(init_model(), 2026, now=NOW)
    duty = ps.sc_cards(res)[-1]
    assert duty[1] == "–" and duty[3] == "offline" and "belum diisi" in duty[5]


@needs_pp
def test_sc_tabel_urut_tegangan_lalu_arus_dan_menandai_sel_penentu(sc):
    _net, res = sc
    t = ps.sc_table(res)
    assert [c.title for c in t.columns] == ["Bus", "3F", "2F", "1F", "PMT"]
    assert [r.id for r in t.rows][:2] == ["ses", "sg2"]  # 275 kV lebih dulu
    kv150 = [r.id for r in t.rows if r.cells[0].text.endswith("150 kV")]
    assert kv150[0] == "sgk"  # arus terbesar pada 150 kV
    pnk = next(r for r in t.rows if r.id == "pnk")
    assert pnk.status == "alarm" and pnk.kind == "bus"
    assert [c.status for c in pnk.cells[1:]] == ["ok", "ok", "alarm", "alarm"]  # 1 fasa penentu, lalu kolom PMT
    assert pnk.cells[3].text == "10,43" and "Ith" in pnk.tip and "ip" in pnk.tip
    assert next(r for r in t.rows if r.id == "sgk").status == "caution"


@needs_pp
def test_sc_headline_banner_dan_dasar(sc):
    net, res = sc
    assert ps.sc_headline(res) == ('Hubung singkat 2026, kasus maksimum: Ik" 3 fasa terbesar 12,31 kA di SES, '
                                   "2 bus melewati ambang kapasitas pemutus.")
    assert ps.sc_banner(res, False) is None and ps.sc_banner(res, True)[0] == "caution"
    basis = dict((k, v) for k, v, _m in ps.sc_basis_rows(res))
    assert basis["Kasus"] == "Maksimum" and "1,10" in basis["Faktor tegangan c"] and basis["Varian"] == "2026" and basis["Mesin hitung"].startswith("pandapower")
    assert ps.sc_is_current(res, net, 2026, "max") and not ps.sc_is_current(res, net, 2026, "min")
    assert not ps.sc_is_current(res, net, 2030, "max")


@needs_pp
def test_sc_label_kanvas(sc):
    _net, res = sc
    ov = ps.ScOverlay(res)
    t = ov.bus("pnk")
    assert t.text == "10,4 kA 1F" and t.short == "10,4 kA" and t.status == "alarm" and "SC03" not in t.tip
    assert "Peringatan" not in t.tip and "Galat: Bus PNK" in t.tip
    assert ov.bus("ses").text == "12,9 kA 1F" and ov.bus("ses").status == "ok"
    assert ov.branch("line", "L-01") is None and ov.branch_status("line", "L-01") is None
    site = ov.site(["ses", "se1"])  # lokasi dengan dua bus: arus terbesar
    assert site.text.startswith("SES ") and "\n\n" in site.tip
    assert ov.bus("tidak-ada") is None


@needs_pp
def test_sc_pulau_tanpa_sumber_tanpa_label_palsu():
    net = init_model()
    for g in net.gens:
        if g.bus == "ptb":
            g.cod = 2099
    res = run_short_circuit(net, 2026, now=NOW)
    assert "ptb" in res.unsolved_buses
    tag = ps.ScOverlay(res).bus("ptb")
    assert tag.text == "tanpa hasil" and tag.status == "caution"
    row = next(r for r in ps.sc_table(res).rows if r.id == "ptb")
    assert all(c.text == "–" for c in row.cells[1:])
    assert "tidak terhitung" in ps.sc_headline(res) and ps.sc_banner(res, False)[0] == "caution"


@needs_pp
def test_sc_ekspor_tabel_dan_berkas(sc, tmp_path):
    net, res = sc
    tables = sc_tables(res, net)
    bus = tables[0]
    assert [t.key for t in tables] == ["Bus", "Temuan"] and len(bus.rows) == len(net.buses)
    hdr = [c.header for c in bus.cols]
    pnk = dict(zip(hdr, next(r for r in bus.rows if r[0] == "PNK")))
    assert pnk['Ik" 1 fasa ke tanah (kA)'] == pytest.approx(10.43, abs=0.01) and pnk["Status"] == "Galat"
    assert pnk["Kapasitas pemutus (kA)"] == 10.0 and pnk["Temuan"] == "SC03"
    summary = dict(sc_summary(res, "Uji", "2026 Eksisting"))
    assert summary["Kasus"] == "Maksimum" and summary["Beban pemutus maks."].startswith("104 %, galat")
    path = tmp_path / "sc.xlsx"
    export_sc_workbook(res, net, str(path), "Uji")
    from openpyxl import load_workbook

    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Bus", "Temuan"] and wb["Ringkasan"]["A1"].value.endswith("hubung singkat IEC 60909")
    changed = net.clone()
    changed.bus("pnk").ib = 40.0
    with pytest.raises(StaleResultError):
        sc_tables(res, changed)


@needs_pp
def test_sc_kasus_minimum_tercatat():
    res = run_short_circuit(init_model(), 2026, ShortCircuitOptions(case="min"), now=NOW)
    assert "kasus minimum" in ps.sc_headline(res)


# ---------------------------------------------------------------- tak seimbang
def test_ub_kartu(ub):
    _net, res = ub
    cards = {c[0]: c for c in ps.ub_cards(res)}
    assert list(cards) == ["VUF maks.", "Tegangan fasa min.", "Pembebanan maks.", "Pelanggaran"]
    assert cards["VUF maks."][1] == "4,40" and cards["VUF maks."][3] == "caution" and cards["VUF maks."][5].startswith("PNK")  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)
    vmin = cards["Tegangan fasa min."]
    assert vmin[1] == "0,869" and vmin[3] == "alarm" and vmin[5] == "Fasa A, STG"  # batas Q, kompensasi reaktif contoh (spec §18.2), magnetisasi urutan nol trafo
    assert cards["Pelanggaran"][1] == "6" and cards["Pelanggaran"][3] == "alarm"  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)


def test_ub_beban_per_fasa(ub):
    _net, res = ub
    rows = ps.ub_phase_rows(res)
    assert [r[0] for r in rows] == ["Beban fasa A", "Beban fasa B", "Beban fasa C", "Simpangan fasa terbesar"]
    a, b, c = (float(r[1].replace(",", ".")) for r in rows[:3])
    assert a > b > c and rows[3][2] == "%"


def test_ub_tabel_bus_menandai_sel_penyebab(ub):
    _net, res = ub
    t = ps.ub_bus_table(res)
    stg = next(r for r in t.rows if r.id == "stg")
    assert stg.status == "alarm"
    assert [c.status for c in stg.cells[1:]] == ["alarm", "ok", "ok", "caution"]  # Va 0,869 dan VUF di atas batas
    pnk = next(r for r in t.rows if r.id == "pnk")
    assert [c.status for c in pnk.cells[1:]] == ["ok", "ok", "caution", "caution"]  # Vc 1,050 dan VUF; batas Q aktif dan kompensasi reaktif contoh (spec §18.2)
    smb = next(r for r in t.rows if r.id == "smb")
    assert smb.cells[2].status == "caution" and smb.cells[4].status == "ok"  # tegangan fasa B saja


def test_ub_tabel_cabang_tanpa_rating_tanpa_persen():
    net = unbalanced_net()
    net.get("line", "L-08").rate = None
    res = run_unbalanced(net, 2026, now=NOW)
    br = res.branches["line:L-08"]
    assert br.rated is False and br.status == "ok"
    row = next(r for r in ps.ub_branch_table(res).rows if r.id == "L-08")
    assert [c.text for c in row.cells[1:4]] == ["–", "–", "–"]
    tag = ps.UbOverlay(res).branch("line", "L-08")
    assert tag.text.endswith("kA") and tag.forward is None
    assert "rating belum diisi" in tag.tip


def test_ub_label_kanvas(ub):
    _net, res = ub
    ov = ps.UbOverlay(res)
    t = ov.bus("stg")
    assert t.text == "A 0,869 pu · 4,0 %" and t.status == "alarm" and "UB06" not in t.tip  # batas Q, kompensasi reaktif contoh (spec §18.2), magnetisasi urutan nol trafo
    br = ov.branch("line", "L-08")
    assert br.text.startswith("A ") and br.text.endswith(" %") and br.forward is None
    assert ov.branch_status("line", "L-08") == "ok" and ov.bus_status("tidak-ada") is None


def test_ub_pulau_dan_headline(ub):
    _net, res = ub
    rows = ps.ub_island_rows(res)
    assert rows[0].tone == "ok" and "iterasi Newton" in rows[0].detail
    assert any("titik awal" in r.detail for r in rows[1:])
    assert ps.ub_headline(res) == "Aliran daya tak seimbang 2026: ketidakseimbangan tegangan terbesar 4,40 % di PNK, 6 pelanggaran."  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)


def test_ub_gagal_dilaporkan_per_pulau():
    """Titik operasi tanpa penyelesaian (lihat tes mesin): pulau ditandai galat dengan batas kontinuasi."""
    from nusagrid.engine import PowerFlowOptions
    from nusagrid.engine.unbalanced import UnbalancedOptions

    net = init_model()
    for d in net.loads:
        if d.bus == "stg":
            d.pa, d.pb, d.pc = 45.0, 30.0, 25.0
    res = run_unbalanced(net, 2026, UnbalancedOptions(pf=PowerFlowOptions(level=0.8)), now=NOW)
    if res.status != "partial":
        pytest.skip("kasus model contoh berubah; batas runtuh diuji pada tes mesin")
    rows = ps.ub_island_rows(res)
    bad = [r for r in rows if r.tone == "alarm"]
    assert bad and bad[0].tone_label == "Tidak konvergen"
    assert ps.ub_banner(res, False)[0] == "caution" and "sebagian pulau" in ps.ub_headline(res)


def test_ub_diblokir_pembagian_fasa_tidak_valid():
    net = init_model()
    net.loads[0].pa = 60.0  # dua kolom lain kosong: UB01
    res = run_unbalanced(net, 2026, now=NOW)
    assert res.status == "blocked" and ps.ub_cards(res) == []
    assert ps.ub_banner(res, False)[0] == "alarm" and ps.ub_headline(res).startswith("Aliran daya tak seimbang tidak dijalankan")
    assert ps.sort_issues(res.issues)[0].sev == "alarm"


def test_ub_ekspor_tabel_dan_berkas(ub, tmp_path):
    net, res = ub
    tables = ub_tables(res, net)
    assert [t.key for t in tables] == ["Bus", "Cabang", "Pulau", "Temuan"]
    assert len(tables[0].rows) == len(net.buses) and len(tables[1].rows) == len(net.lines) + len(net.trafos)
    hdr = [c.header for c in tables[0].cols]
    stg = dict(zip(hdr, next(r for r in tables[0].rows if r[0] == "STG")))
    assert stg["Va (pu)"] == pytest.approx(0.8687, abs=5e-4) and stg["Status"] == "Galat" and stg["Temuan"] == "UB05, UB06"  # batas Q, kompensasi reaktif contoh (spec §18.2), magnetisasi urutan nol trafo
    summary = dict(ub_summary(res))
    assert summary["Tingkat beban"].startswith("100 %") and summary["VUF maks."].startswith("4,40 %, waspada")  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)
    path = tmp_path / "ub.xlsx"
    export_ub_workbook(res, net, str(path))
    from openpyxl import load_workbook

    assert load_workbook(path).sheetnames == ["Ringkasan", "Bus", "Cabang", "Pulau", "Temuan"]
    with pytest.raises(StaleResultError):
        ub_tables(res, init_model())


def test_ub_status_hasil(ub):
    net, res = ub
    assert ps.ub_is_current(res, net, 2026, 1.0)
    assert not ps.ub_is_current(res, net, 2026, 0.8) and not ps.ub_is_current(None, net, 2026, 1.0)


def test_lencana_menghitung_galat_dan_peringatan(ub):
    _net, res = ub
    n, alarm = ps.bad_count(res.issues)
    assert n == 6 and alarm  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)

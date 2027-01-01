"""Model tampilan dan ekspor hasil hubung singkat dan aliran daya tak seimbang, diuji tanpa layar."""
import os
import sys
from datetime import datetime, timezone

import cmath
import math
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nusagrid.core.model import Bus, Gen, Load, Network, Trafo3  # noqa: E402
from nusagrid.core.profiles import hour_label  # noqa: E402
from nusagrid.core.sample import init_model  # noqa: E402
from nusagrid.core.validate import Issue  # noqa: E402
from nusagrid.engine import PowerFlowOptions  # noqa: E402
from nusagrid.engine import present_study as ps  # noqa: E402
from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series  # noqa: E402
from nusagrid.engine.export import StaleResultError  # noqa: E402
from nusagrid.engine.postprocess import status_loading, status_voltage  # noqa: E402
from nusagrid.engine.export_study import (  # noqa: E402
    export_sc_workbook,
    export_ub_workbook,
    sc_summary,
    sc_tables,
    ub_summary,
    ub_tables,
)
from nusagrid.engine.fault import FaultOptions, FaultPoint, run_fault  # noqa: E402
from nusagrid.engine.shortcircuit import ShortCircuitOptions, available, run_short_circuit  # noqa: E402
from nusagrid.engine.unbalanced import run_unbalanced  # noqa: E402
from nusagrid.fmt import code, fm  # noqa: E402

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
    assert [c.title for c in t.columns] == ["Bus", "3F", "2F", "1F", "ip", "Ib"] and t.columns[0].unit == "· kV"
    assert [r.id for r in t.rows][:2] == ["ses", "sg2"]  # 275 kV lebih dulu
    kv150 = [r.id for r in t.rows if r.cells[0].text.endswith(" · 150")]
    assert kv150[0] == "sgk"  # arus terbesar pada 150 kV
    pnk = next(r for r in t.rows if r.id == "pnk")
    assert pnk.status == "alarm" and pnk.kind == "bus"
    assert [c.status for c in pnk.cells[1:]] == ["ok", "ok", "alarm", "ok", "ok"]  # 1 fasa penentu tugas pemutusan
    assert pnk.cells[3].text == "10,43" and "Ith" in pnk.tip and "ip" in pnk.tip
    assert next(r for r in t.rows if r.id == "sgk").status == "caution"


@needs_pp
def test_sc_headline_banner_dan_dasar(sc):
    net, res = sc
    assert ps.sc_headline(res) == ('Hubung singkat 2026, kasus maksimum: Ik" 3 fasa terbesar 12,31 kA di SES, '
                                   "2 bus melewati ambang kapasitas pemutus.")
    assert ps.sc_banner(res, False) is None and ps.sc_banner(res, True)[0] == "caution"
    basis = dict((k, v) for k, v, _m in ps.sc_basis_rows(res))
    assert basis["Kasus"] == "Maksimum" and "1,10" in basis["Faktor tegangan c"] and basis["Varian"] == "2026" and basis["Mesin hitung"].startswith("Mesin native NUSAGRID")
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
    assert [t.key for t in tables] == ["Bus", "Sumber", "Temuan"] and len(bus.rows) == len(net.buses)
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
    assert wb.sheetnames == ["Ringkasan", "Bus", "Sumber", "Temuan"] and wb["Ringkasan"]["A1"].value.endswith("hubung singkat IEC 60909")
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


# ---------------------------------------------------------------- gangguan satu titik
def fault_1ph(net=None, at="pnk", **kw):
    net = net or init_model()
    return net, run_fault(net, 2026, FaultPoint("bus", at), FaultOptions(kind="1ph", cross_check=False, **kw), now=NOW)


def trafo3_net():
    return Network(
        buses=[Bus("h", "GI H", 150, "PQ", 2020), Bus("m", "GI M", 66, "PQ", 2020), Bus("l", "GI L", 20, "PQ", 2020)],
        trafo3s=[Trafo3("X1", "Trafo X1", "h", "m", "l", 100.0, 100.0, 50.0, 12.0, 18.0, 6.0, 2020,
                        vkr_hm=0.3, vkr_hl=0.4, vkr_ml=0.2, vg="YNyn0d5")],
        gens=[Gen("EG", "Jaringan luar", "import", 100, 2020, None, "h", sk=3000.0)],
    )


def test_overlay_gangguan_label_dan_arah():
    _net, res = fault_1ph()
    ov = ps.FaultOverlay(res)
    assert ov.fault_marker == ("bus", "pnk", None)
    assert ov.bus_status("pnk") == "alarm"
    tag = ov.bus("pnk")
    assert tag.text == f"V min {fm(res.buses['pnk'].v_min_pu, 2)} pu" and tag.status == "alarm"
    for bid, b in res.buses.items():
        if bid != "pnk":
            want = "alarm" if b.v_min_pu < 0.5 else ("caution" if b.v_min_pu < 0.8 else "ok")
            assert ov.bus(bid).status == want, bid
    top = res.branches[0]
    br = ov.branch(top.kind, top.id)
    assert br.text == f"3I0 {fm(top.i0x3_max_ka, 2)} kA"
    assert br.forward is top.forward and top.forward is not None
    assert all(f"Ujung {code(e.bus)}: Ia " in br.tip for e in top.ends) and "3I0 " in br.tip
    small = [r for r in res.branches if r.i_max_ka < 0.01 * res.ikss_ka]
    assert small
    assert all(ov.branch(r.kind, r.id) is None for r in small)
    assert ov.branch("line", "tidak-ada") is None and ov.branch_status("line", "tidak-ada") is None
    site = ov.site(["pnk", "sgk"])
    assert site.status == "alarm" and site.text.startswith("PNK V min ")


def test_overlay_gangguan_saluran_tiga_fasa_dan_sirkuit():
    net = init_model()
    lid = "L-01"
    net.get("line", lid).ckt = 2
    res = run_fault(net, 2026, FaultPoint("line", lid, pos=50.0), FaultOptions(cross_check=False), now=NOW)
    ov = ps.FaultOverlay(res)
    assert ov.fault_marker == ("line", lid, 50.0)
    rows = [r for r in res.branches if r.id == lid]
    top = max(rows, key=lambda r: r.i_max_ka)
    tag = ov.branch("line", lid)
    assert len(rows) == 2 and tag.text == f"{fm(top.i_max_ka, 2)} kA" and tag.forward is top.forward
    assert "Sirkuit 1 (terganggu)" in tag.tip and "Sirkuit sehat" in tag.tip
    assert ps.fault_headline(res).startswith("Gangguan 3 fasa di saluran L-01 sirkuit 1, 50,0 %")


def test_overlay_gangguan_trafo3_memakai_arus_bus_luar():
    net = trafo3_net()
    net.trafo3s[0].vg = "Yyn0d5"  # HV tidak diketanahkan: sirkulasi delta LV jauh lebih besar daripada arus ke bus
    res = run_fault(net, 2026, FaultPoint("bus", "m"), FaultOptions(kind="1ph", cross_check=False), now=NOW)
    rows = {r.winding: r for r in res.branches}
    assert max(abs(x) for x in rows["lv"].ends[0].i_abc_ka) < 1e-9
    assert rows["lv"].i0x3_max_ka > rows["mv"].i0x3_max_ka > 0
    tag = ps.FaultOverlay(res).branch("trafo3", "X1")
    assert tag.text == f"3I0 {fm(abs(rows['mv'].ends[0].i0x3_ka), 2)} kA" and tag.forward is rows["mv"].forward
    lines = tag.tip.split("\n")
    assert lines[lines.index("Belitan LV") + 2].startswith("Ujung bintang, arus sirkulasi belitan delta: ")
    assert tag.tip.count("arus sirkulasi belitan delta") == 1


def test_overlay_gangguan_tanah_trafo3_memilih_belitan_3i0_terbesar():
    """Arus fasa (kA) terbesar ada di belitan LV (delta) yang 3I0 luarnya nol; label tanah harus dari belitan HV."""
    net = trafo3_net()
    net.gens.append(Gen("PLTD", "PLTD L", "diesel", 30, 2020, None, "l"))
    res = run_fault(net, 2026, FaultPoint("bus", "h"), FaultOptions(kind="1ph", cross_check=False), now=NOW)
    rows = {r.winding: r for r in res.branches}
    outer = {w: max(abs(x) for x in r.ends[0].i_abc_ka) for w, r in rows.items()}
    assert outer["lv"] > outer["hv"] > 0.01 * res.ikss_ka
    assert abs(rows["lv"].ends[0].i0x3_ka) < 1e-9 < abs(rows["hv"].ends[0].i0x3_ka)
    tag = ps.FaultOverlay(res).branch("trafo3", "X1")
    assert tag.text == f"3I0 {fm(abs(rows['hv'].ends[0].i0x3_ka), 2)} kA"
    assert tag.forward is rows["hv"].forward and rows["hv"].forward is not rows["lv"].forward


def test_tabel_cabang_menandai_sirkulasi_delta():
    net = trafo3_net()
    net.trafo3s[0].vg = "Yyn0d5"
    res = run_fault(net, 2026, FaultPoint("bus", "m"), FaultOptions(kind="1ph", cross_check=False), now=NOW)
    t = ps.fault_branch_table(res)
    assert t.rows[0].cells[0].text == "X1 belitan LV"
    assert t.rows[0].cells[1].text == "bintang*" and "bintang*: arus sirkulasi belitan delta" in t.note
    ends = [r.cells[1].text for r in t.rows]
    assert ends.count("bintang*") == 1 and ends.count("bintang") == 2


def test_tabel_cabang_urut_arus():
    _net, res = fault_1ph()
    t = ps.fault_branch_table(res)
    assert [c.title for c in t.columns] == ["Cabang", "Ujung", "I maks", "3I0"]
    assert len(t.rows) == 2 * len(res.branches)
    values = [float(r.cells[2].text.replace(".", "").replace(",", ".")) for r in t.rows]
    assert values == sorted(values, reverse=True)
    top = res.branches[0]
    assert (t.rows[0].kind, t.rows[0].id) == (top.kind, top.id)
    assert t.rows[0].cells[2].text == fm(top.i_max_ka, 2)


def test_tabel_arus_gangguan():
    _net, res = fault_1ph()
    t = ps.fault_point_table(res)
    assert [c.title for c in t.columns] == ["Arus", "Besar", "Sudut"]
    assert [r.cells[0].text for r in t.rows] == ["Ia", "Ib", "Ic", "I0", "I1", "I2"]
    values = (*res.i_abc_ka, *res.i_seq_ka)
    assert [r.cells[1].text for r in t.rows] == [fm(abs(x), 2) for x in values]
    assert t.rows[0].cells[2].text == fm(math.degrees(cmath.phase(values[0])), 1)
    assert t.rows[1].cells[2].text == "–"  # fasa B tanpa arus pada gangguan 1 fasa: sudut tidak bermakna
    assert all((r.kind, r.id) == ("bus", "pnk") for r in t.rows)
    assert ps.fault_point_table(run_fault(init_model(), 2026, FaultPoint("bus", "tidak-ada"))).rows == ()


def test_overlay_saluran_terganggu_tanpa_panah():
    res = run_fault(init_model(), 2026, FaultPoint("line", "L-01", 90.0), FaultOptions(cross_check=False), now=NOW)
    (row,) = [r for r in res.branches if r.id == "L-01"]
    tag = ps.FaultOverlay(res).branch("line", "L-01")
    assert row.forward is None and tag.forward is None


def test_tabel_sumber_dan_bus_gangguan():
    _net, res = fault_1ph()
    src = ps.fault_source_table(res)
    assert [c.title for c in src.columns] == ["Sumber", "I maks", "I0", "I1", "I2"]
    by_id = {s.gen: s for s in res.sources}
    for r in src.rows:
        assert [c.text for c in r.cells[2:]] == [fm(abs(x), 2) for x in by_id[r.id].i_seq_ka]
    assert [r.id for r in src.rows] == [s.gen for s in sorted(res.sources, key=lambda s: -s.i_max_ka)]
    bus = ps.fault_bus_table(res)
    assert [c.title for c in bus.columns] == ["Bus", "Va", "Vb", "Vc"]
    assert [r.id for r in bus.rows] == [b.id for b in sorted(res.buses.values(), key=lambda b: b.v_min_pu)]
    assert bus.rows[0].status == "alarm" and bus.rows[0].cells[1].status == "alarm"


def test_gangguan_kartu_headline_banner_dan_dasar():
    _net, res = fault_1ph()
    cards = ps.fault_cards(res)
    assert [c[0] for c in cards] == ['Ik" gangguan', "Arus tanah 3I0", "Tegangan bus min."]
    assert cards[0][1:3] == (fm(res.ikss_ka, 2), "kA") and cards[1][1] == fm(res.ie_ka, 2) and cards[2][3] == "alarm"
    assert ps.fault_headline(res) == f'Gangguan 1 fasa ke tanah di GI Pontianak: Ik" {fm(res.ikss_ka, 2)} kA'
    assert ps.fault_banner(res, False) is None
    assert ps.fault_banner(res, True)[0] == "caution"
    rows = {label: value for label, value, _m in ps.fault_basis_rows(res)}
    assert rows["Jenis gangguan"] == "1 fasa ke tanah" and rows["Titik gangguan"] == "Bus PNK"
    assert rows["Impedansi gangguan"] == "0 Ω" and "Cek silang pandapower" not in rows
    res.check = (10.0, 10.05)
    rows = {label: value for label, value, _m in ps.fault_basis_rows(res)}
    assert rows["Cek silang pandapower"] == "native 10,000 kA, pandapower 10,050 kA"
    _net, zf = fault_1ph(rf_ohm=1.5, xf_ohm=-2.0)
    assert {label: v for label, v, _m in ps.fault_basis_rows(zf)}["Impedansi gangguan"] == "1,50 − j2,00 Ω"
    three = run_fault(init_model(), 2026, FaultPoint("bus", "pnk"), FaultOptions(cross_check=False), now=NOW)
    assert ps.fault_cards(three)[1][1] == "–"


def test_gangguan_terblokir_tanpa_angka():
    res = run_fault(init_model(), 2026, FaultPoint("bus", "tidak-ada"), now=NOW)
    assert res.status == "blocked"
    assert ps.fault_cards(res) == []
    assert ps.fault_banner(res, False)[0] == "alarm"
    assert "tidak dihitung" in ps.fault_headline(res)
    ov = ps.FaultOverlay(res)
    assert ov.bus("pnk") is None and ov.site(["pnk"]) is None


def test_fault_is_current_usang():
    net, res = fault_1ph()
    point, opt = FaultPoint("bus", "pnk"), FaultOptions(kind="1ph")
    assert ps.fault_is_current(res, net, 2026, point, opt)
    assert not ps.fault_is_current(None, net, 2026, point, opt)
    assert not ps.fault_is_current(res, net, 2030, point, opt)
    assert not ps.fault_is_current(res, net, 2026, FaultPoint("bus", "sgk"), opt)
    for other in (FaultOptions(), FaultOptions(kind="1ph", case="min"), FaultOptions(kind="1ph", rf_ohm=1.0),
                  FaultOptions(kind="1ph", xf_ohm=1.0)):
        assert not ps.fault_is_current(res, net, 2026, point, other)
    net.get("line", "L-01").len += 1.0
    assert not ps.fault_is_current(res, net, 2026, point, opt)


# ---------------------------------------------------------------- hubung singkat: Ib, tugas pemutus, ANSI
def test_sc_tabel_iec_kolom_ip_ib_dan_sel_tugas_puncak():
    net = init_model()
    net.bus("pnk").ib_peak = 20.0  # hanya rating puncak: tugas puncak penentu
    res = run_short_circuit(net, 2026, ShortCircuitOptions(cross_check=False), now=NOW)
    t = ps.sc_table(res)
    assert [c.title for c in t.columns] == ["Bus", "3F", "2F", "1F", "ip", "Ib"]
    pnk = next(r for r in t.rows if r.id == "pnk")
    b = res.buses["pnk"]
    assert pnk.status == b.status != "ok"
    assert [c.status for c in pnk.cells[1:]] == ["ok", "ok", "ok", b.status, "ok"]  # sel ip, bukan Ik"
    assert "idc" in pnk.tip and "Ib asimetris" in pnk.tip and "tmin" in pnk.tip and "Tugas puncak" in pnk.tip
    duty = ps.sc_cards(res)[-1]
    assert "puncak" in duty[5] and "20" in duty[5] and "belum diisi" not in duty[5]


def test_sc_ansi_kartu_tabel_dan_tooltip():
    net = init_model()
    net.bus("pnk").ib = 10.0
    res = run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi", cross_check=False), now=NOW)
    assert ps.sc_standard(res) == "ansi"
    assert ps.sc_is_current(res, net, 2026, "max", "ansi") and not ps.sc_is_current(res, net, 2026, "max", "iec")
    cards = ps.sc_cards(res)
    assert [c[0] for c in cards] == ["Isym terbesar", "X/R pada bus itu", "Tugas terburuk"]
    t = ps.sc_table(res)
    assert [c.title for c in t.columns] == ["Bus", "Isym", "X/R", "Ipuncak", "I int"]
    pnk = next(r for r in t.rows if r.id == "pnk")
    a = res.buses["pnk"].ansi
    assert pnk.cells[4].text == fm(a.i_int_ka, 2) and pnk.cells[4].status == res.buses["pnk"].status
    for word in ("NACD", "MF", "siklus", "idc", "Ib asimetris", "tmin", "Tugas interrupting"):
        assert word in pnk.tip, word
    assert "pendekatan" in t.note
    basis = dict((k, v) for k, v, _m in ps.sc_basis_rows(res))
    assert basis["Standar"].startswith("ANSI")


def test_sc_ansi_gagal_tidak_disebut_belum_diisi():
    import dataclasses

    net = init_model()
    net.bus("pnk").ib = 10.0
    res = run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi", cross_check=False), now=NOW)
    for bid, b in res.buses.items():  # tiru galat ANSI pada semua pulau
        res.buses[bid] = dataclasses.replace(b, ansi=None, duties={}, duty_pct=None, status="ok")
    tip = next(r for r in ps.sc_table(res).rows if r.id == "pnk").tip
    assert "SC05" in tip and "belum diisi" not in tip
    duty = ps.sc_cards(res)[-1]
    assert "SC05" in duty[5] and "belum diisi" not in duty[5]


def test_overlay_label_ansi():
    net = init_model()
    res = run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi", cross_check=False), now=NOW)
    tag = ps.ScOverlay(res).bus("pnk")
    a = res.buses["pnk"].ansi
    assert tag.text == f"{fm(a.i_int_ka, 1)} kA int" and "I interrupting" in tag.tip
    iec = run_short_circuit(net, 2026, ShortCircuitOptions(cross_check=False), now=NOW)
    assert ps.ScOverlay(iec).bus("pnk").text.endswith("kA 1F")


def _two_islands(rated_d: bool) -> Network:
    """Pulau 1: A-B 150 kV; pulau 2: C-D 150 kV. Rating pemutus hanya (bila diminta) di D."""
    from nusagrid.core.model import Line

    return Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020),
               Bus("C", "Bus C", 150, "Slack", 2020), Bus("D", "Bus D", 150, "PQ", 2020, ib=10.0 if rated_d else None)],
        lines=[Line("L1", "A", "B", 150, 20, None, 0.119, 0.397, 200, 2020),
               Line("L2", "C", "D", 150, 20, None, 0.119, 0.397, 200, 2020)],
        gens=[Gen("G1", "Impor 1", "import", 100, 2020, None, "A", sk=3000.0),
              Gen("G2", "Impor 2", "import", 100, 2020, None, "C", sk=3000.0)],
    )


def _ansi_fails_on_island_cd(monkeypatch):
    from nusagrid.engine import sc_ansi

    real = sc_ansi.ansi_all_bus

    def flaky(cx, *a, **k):
        if "D" in cx.model_bus:
            raise RuntimeError("uji")
        return real(cx, *a, **k)

    monkeypatch.setattr(sc_ansi, "ansi_all_bus", flaky)


@pytest.mark.parametrize("rated_d", [True, False])
def test_sc_ansi_sebagian_gagal_kartu_status_dan_teks_sama(monkeypatch, rated_d):
    """Bus berating tanpa hasil ANSI: status waspada (overlay dan ekspor), kartu tidak menyebut "belum diisi" bila
    ada bus berating, dan sebab "tidak dinilai" di panel sama dengan ekspor."""
    _ansi_fails_on_island_cd(monkeypatch)
    net = _two_islands(rated_d)
    res = run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi", cross_check=False), now=NOW)
    d = res.buses["D"]
    assert d.ansi is None and res.buses["A"].ansi is not None
    want = "caution" if rated_d else "ok"
    assert d.status == want and ps.ScOverlay(res).bus_status("D") == want
    hint = ps.sc_cards(res)[-1][5]
    if rated_d:
        assert hint == "Tugas pemutus tidak dapat dinilai: sebagian bus tanpa hasil ANSI (SC05)"
    else:
        assert hint == "Kapasitas pemutus belum diisi; sebagian bus tanpa hasil ANSI (SC05)"
    tip_line = next(r for r in ps.sc_table(res).rows if r.id == "D").tip.splitlines()[-1]
    assert tip_line == ps.no_duty_text(d, "ansi") and "SC05" in tip_line
    for t in sc_tables(res, net)[:2]:  # lembar Bus dan ANSI
        titles = [c.header for c in t.cols]
        row = next(r for r in t.rows if r[0] == code("D"))
        assert row[titles.index("Status")] == ps.STATUS_WORD[want]
        assert tip_line in row[titles.index("Keterangan")]


def test_sc_teks_tidak_dinilai_memakai_set_rating_standar():
    """ANSI <= 1 kV hanya memakai rating pemutusan: rating puncak saja berarti kapasitas belum diisi, di panel dan
    ekspor sama; IEC memakai rating puncak."""
    net = Network(buses=[Bus("A", "Bus A", 0.4, "Slack", 2020, ib_peak=50.0)],
                  gens=[Gen("G1", "Impor", "import", 1, 2020, None, "A", sk=20.0)])
    for std, ip, want in (("ansi", True, "Kapasitas pemutus belum diisi"),
                          ("iec", False, "Tugas pemutus tidak dapat dinilai: arus tugasnya tidak dihitung")):
        res = run_short_circuit(net, 2026, ShortCircuitOptions(standard=std, ip=ip, cross_check=False), now=NOW)
        b = res.buses["A"]
        assert b.duties == {} and ps.no_duty_text(b, std) == want
        assert next(r for r in ps.sc_table(res).rows if r.id == "A").tip.splitlines()[-1] == want
        t = sc_tables(res, net)[0]
        titles = [c.header for c in t.cols]
        assert t.rows[0][titles.index("Keterangan")] == want


# ---------------------------------------------------------------- inverter mode grid code
def _inverter_net(mode="gridcode") -> Network:
    net = init_model()
    for g in net.gens:
        if g.id == "G-07":  # PLTS di bus sgk
            g.sc_mode = mode
    return net


def test_tooltip_inverter_gridcode():
    net = _inverter_net()
    res = run_short_circuit(net, 2026, ShortCircuitOptions(cross_check=False), now=NOW)
    b = res.buses["sgk"]
    tip = ps.ScOverlay(res).bus("sgk").tip
    assert f"grid code, {b.gc_iter} iterasi" in tip and b.gc_iter > 0

    point = run_fault(net, 2026, FaultPoint("bus", "sgk"), FaultOptions(cross_check=False), now=NOW)
    n = point.meta["inverter_iterations"]
    assert n > 0
    assert f"G-07" in point.meta["inverters"]
    src = {r.id: r.tip for r in ps.fault_source_table(point).rows}
    assert f"grid code, {n} iterasi" in src["G-07"]
    assert f"grid code, {n} iterasi" in ps.FaultOverlay(point).bus("sgk").tip
    assert "grid code" not in ps.FaultOverlay(point).bus("pnk").tip


def test_tooltip_inverter_mode_iec_tanpa_iterasi():
    res = run_short_circuit(_inverter_net(None), 2026, ShortCircuitOptions(cross_check=False), now=NOW)
    tip = ps.ScOverlay(res).bus("sgk").tip
    assert "Inverter: IEC 60909 sumber arus" in tip and "iterasi" not in tip


def test_tooltip_ansi_kasus_minimum_menyebut_inverter_iec():
    opt = ShortCircuitOptions(standard="ansi", case="min", cross_check=False)
    res = run_short_circuit(_inverter_net(None), 2026, opt, now=NOW)
    tip = ps.ScOverlay(res).bus("sgk").tip
    assert "ANSI: inverter IEC 60909 sumber arus" in tip and "\nInverter:" not in tip
    top = run_short_circuit(_inverter_net(None), 2026, ShortCircuitOptions(standard="ansi", cross_check=False), now=NOW)
    assert "ANSI: inverter IEC" not in ps.ScOverlay(top).bus("sgk").tip


# ---------------------------------------------------------------- deret waktu
def test_overlay_deret_waktu():
    from nusagrid.engine.timeseries import BranchStat, BusStat

    net = init_model()
    res = run_time_series(net, 2026, TimeSeriesOptions(start=0, hours=24, pf=PowerFlowOptions(crosscheck=False)), now=NOW)
    res.bus_stats["pnk"] = BusStat(0.93, 19, 1.0, 3, 4, 0)
    res.bus_stats["sgk"] = BusStat(0.99, 19, 1.02, 3, 0, 0)
    ov = ps.TsOverlay(res)
    tag = ov.bus("pnk")
    assert ov.bus_status("pnk") == "caution" and tag.status == "caution"
    assert "0,930 pu" in tag.text and "4 jam" in tag.text and "0,930" in tag.tip
    assert ov.bus_status("sgk") == "ok" and "1,020 pu" in ov.bus("sgk").text
    dead = "stg"
    del res.bus_stats[dead]
    assert ov.bus(dead) is None and ov.bus_status(dead) is None and ov.site([dead]) is None
    assert ov.site(["sgk", "pnk", dead]).text == f"{code('pnk')} {tag.text}"

    key = next(k for k in res.branch_stats if k.startswith("line:"))
    lid = key.split(":", 1)[1]
    res.branch_stats[key] = BranchStat(103.4, 19, 2)
    br = ps.TsOverlay(res).branch("line", lid)
    assert br.text == "103 %" and br.status == "alarm" and "103,4 %" in br.tip and "2 jam" in br.tip
    assert ov.branch("line", "tidak-ada") is None and ov.branch_status("line", "tidak-ada") is None


def test_overlay_deret_waktu_trafo3_belitan_terberat():
    from engine_cases import topo_net
    from nusagrid.engine.timeseries import BranchStat

    res = run_time_series(topo_net(), 2026, TimeSeriesOptions(pf=PowerFlowOptions(crosscheck=False)), now=NOW)
    for side, pct in (("hv", 40.0), ("mv", 85.0), ("lv", 20.0)):
        res.branch_stats[f"trafo3:T3-01:{side}"] = BranchStat(pct, 19, 0)
    ov = ps.TsOverlay(res)
    assert ov.branch("trafo3", "T3-01").text == "MV 85 %" and ov.branch_status("trafo3", "T3-01") == "caution"


def test_headline_deret_waktu():
    res = run_time_series(init_model(), 2026, TimeSeriesOptions(pf=PowerFlowOptions(crosscheck=False)), now=NOW)
    text = ps.ts_headline(res)
    assert "Deret waktu 2026" in text and "24 jam" in text and fm(res.energy.load_mwh, 0) in text
    assert fm(res.energy.peak_mw, 1) in text and hour_label(2026, res.energy.peak_h) in text
    bad = run_time_series(Network(buses=[Bus("a", "GI A", 150, "PQ", 2000)], lines=[], trafos=[], gens=[], loads=[], caps=[]), 2026)
    assert "tidak ada jam" in ps.ts_headline(bad)


@pytest.mark.parametrize("cc, expected", [
    ({"ok": True, "skipped": 0}, "Cocok dengan pandapower pada jam beban tertinggi dan terendah"),
    ({"ok": True, "skipped": 2},
     "Cocok dengan pandapower pada jam beban tertinggi dan terendah; 2 pulau lebih dari 300 bus tidak dicek"),
    ({"ok": False, "skipped": 0}, "Tidak cocok dengan pandapower (lihat temuan PF15)"),
    ({"ok": False, "skipped": 0, "reason": "pandapower tidak konvergen"},
     "Tidak dapat dipastikan (pandapower tidak konvergen)"),
    (None, "Tidak dijalankan"),
], ids=["cocok", "dilewati", "tidak_cocok", "tidak_konvergen", "mati"])
def test_cek_silang_deret_waktu(cc, expected):
    res = run_time_series(init_model(), 2026, TimeSeriesOptions(hours=1, pf=PowerFlowOptions(crosscheck=False)), now=NOW)
    res.meta["crosscheck"] = cc
    assert dict((r[0], r[1]) for r in ps.ts_basis_rows(res))["Cek silang"] == expected


def _ts_texts(res) -> list:
    """Semua teks tampilan deret waktu: judul, kartu, tabel, label overlay, dasar perhitungan, dan temuan."""
    out = [ps.ts_headline(res)] + [" ".join(str(x) for x in c) for c in ps.ts_cards(res)]
    for table in (ps.ts_bus_table(res), ps.ts_branch_table(res), ps.ts_ctrl_table(res)):
        out.append(table.note)
        out += [" ".join(c.text for c in r.cells) + " " + r.tip for r in table.rows]
    ov = ps.TsOverlay(res)
    tags = [ov.bus(b) for b in res.bus_ids] + [ov.site(list(res.bus_ids))]
    tags += [ov.branch(*k.split(":")[:2]) for k in res.branch_keys]
    out += [f"{t.text} {t.short} {t.tip}" for t in tags if t is not None]
    out += [f"{a} {b}" for a, b, _ in ps.ts_basis_rows(res)]
    out += [f"{i.msg} {i.det}" for i in res.issues]
    return out


def test_teks_tegangan_nan(monkeypatch):
    """Bus yang |V|-nya NaN di semua jam (penyelesaian per jam dipalsukan) tidak memunculkan "inf" atau "nan" pada
    label, tabel, kartu, maupun temuan cek silang."""
    import re

    import numpy as np

    from nusagrid.engine import timeseries
    from test_timeseries import two_islands

    real = timeseries.solve_newton

    def forged(case, *a, **kw):
        sol = real(case, *a, **kw)
        if "c" in case.bus_ids:
            v = sol.v.copy()
            v[list(case.bus_ids).index("c")] = np.nan
            sol.v = v
        return sol

    monkeypatch.setattr(timeseries, "solve_newton", forged)
    res = run_time_series(two_islands(), 2026, TimeSeriesOptions(hours=24), now=NOW)
    assert np.isnan(res.vm[:, list(res.bus_ids).index("c")]).all()
    assert "c" not in res.bus_stats
    texts = _ts_texts(res)
    bad = [t for t in texts if re.search(r"\b(inf|nan)\b", t, re.IGNORECASE)]
    assert not bad, bad
    if available():
        (pf15,) = [i for i in res.issues if i.rule == "PF15" and i.id == "c"][:1]
        assert "tidak terhitung" in pf15.det


def test_tabel_operasi_kendali():
    from test_timeseries import CTRL_PF, oltc_ts

    res = run_time_series(oltc_ts(), 2026, TimeSeriesOptions(hours=24, pf=PowerFlowOptions(tap_control=True, **CTRL_PF)), now=NOW)
    table = ps.ts_ctrl_table(res)
    assert [c.title for c in table.columns] == ["Elemen", "Operasi", "Posisi", "Akhir"]
    (row,) = table.rows
    pos = res.ctrl_pos[:, 0]
    assert (row.kind, row.id) == ("trafo", "T-1")
    assert [c.text for c in row.cells] == [
        "T-1", fm(res.ctrl_ops["trafo:T-1"]), f"{fm(pos.min())} – {fm(pos.max())}", fm(pos[-1]),
    ]
    assert "tercatat 0" in row.tip
    plain = run_time_series(init_model(), 2026, TimeSeriesOptions(hours=1, pf=PowerFlowOptions(crosscheck=False)), now=NOW)
    assert ps.ts_ctrl_table(plain).rows == ()


# ---------------------------------------------------------------- deret waktu: satu jam
def _deret(net, hours=24, **kw):
    return run_time_series(net, 2026, TimeSeriesOptions(hours=hours, pf=PowerFlowOptions(crosscheck=False, **kw)))


def test_overlay_satu_jam():
    net = init_model()
    res = _deret(net)
    r = 19
    ov = ps.TsHourOverlay(res, r)
    assert ov.result is res and ov.row == r
    lim = ov.lim
    j = res.bus_ids.index("pnk")
    v = float(res.vm[r, j])
    tag = ov.bus("pnk")
    assert tag.text == f"{fm(v, 3)} pu" and tag.status == status_voltage(v, lim) == ov.bus_status("pnk")
    assert hour_label(res.year, r) in tag.tip
    key = next(k for i, k in enumerate(res.branch_keys) if k.startswith("line:") and math.isfinite(res.loading[r, i]))
    pct = float(res.loading[r, res.branch_keys.index(key)])
    ident = key.split(":", 1)[1]
    br = ov.branch("line", ident)
    assert br.text == f"{fm(pct, 1)} %" and br.forward is None
    assert br.status == status_loading(pct, lim) == ov.branch_status("line", ident)
    assert ov.site(["pnk"]).text == tag.text
    assert ov.bus("tidak-ada") is None and ov.branch("line", "tidak-ada") is None

    # elemen tanpa nilai pada jam itu: None; status mengikuti nilai jam itu, bukan statistik periode
    res.vm[r, j] = float("nan")
    res.loading[r, res.branch_keys.index(key)] = float("nan")
    other = res.bus_ids.index("sgk")
    res.vm[r, other] = 0.5
    ov = ps.TsHourOverlay(res, r)
    assert ov.bus("pnk") is None and ov.bus_status("pnk") is None and ov.site(["pnk"]) is None
    assert ov.branch("line", ident) is None and ov.branch_status("line", ident) is None
    assert ov.bus_status("sgk") == "alarm"
    site = ov.site(["pnk", "sgk"])
    assert site.text == f"SGK {fm(0.5, 3)} pu" and site.status == "alarm"
    assert ps.TsHourOverlay(res, r - 1).bus("pnk") is not None


def test_overlay_satu_jam_trafo3():
    net = trafo3_net()
    net.buses[0].tp = "Slack"
    net.loads += [Load("DM", "Beban M", "m", 30.0, 0.9), Load("DL", "Beban L", "l", 20.0, 0.9)]
    res = _deret(net)
    cols = [res.branch_keys.index(f"trafo3:X1:{s}") for s in ("hv", "mv", "lv")]
    r = 3
    res.loading[r, cols] = [20.0, 30.0, 95.0]  # belitan terberat jam itu: LV
    res.loading[r + 1, cols] = [float("nan"), 30.0, 10.0]
    ov = ps.TsHourOverlay(res, r)
    tag = ov.branch("trafo3", "X1")
    assert tag.text == f"LV {fm(95.0, 1)} %" and tag.forward is None
    assert tag.status == ov.branch_status("trafo3", "X1") == status_loading(95.0, ov.lim)
    assert all(f"Belitan {s}" in tag.tip for s in ("HV", "MV", "LV"))
    assert ps.TsHourOverlay(res, r + 1).branch("trafo3", "X1").text == f"MV {fm(30.0, 1)} %"


def test_overlay_satu_jam_tanpa_tingkat_temuan_periode():
    """Status satu jam hanya dari nilai jam itu: temuan periode (mis. TS03 di bus slack) tetap di tooltip, tetapi tidak
    mewarnai jam yang nilainya dalam batas."""
    res = _deret(init_model())
    r = 3
    j = res.bus_ids.index("pnk")
    res.vm[r, j] = 1.0
    i, key = next((i, k) for i, k in enumerate(res.branch_keys) if k.startswith("line:"))
    ident = key.split(":", 1)[1]
    res.loading[r, i] = 10.0
    res.issues += [Issue("caution", "TS03", "Jam gagal uji", "", "bus", "pnk"),
                   Issue("caution", "TS07", "Kendali uji", "", "line", ident)]
    ov = ps.TsHourOverlay(res, r)
    assert ov.bus_status("pnk") == ov.bus("pnk").status == ov.site(["pnk"]).status == "ok"
    assert ov.branch_status("line", ident) == ov.branch("line", ident).status == "ok"
    assert "Jam gagal uji" in ov.bus("pnk").tip and "Kendali uji" in ov.branch("line", ident).tip
    assert ps.TsOverlay(res).levels[("bus", "pnk")] == "caution"  # overlay periode tetap memakainya


# ---------------------------------------------------------------- deret waktu tahap 3: BESS dan pembatasan
def _bess_curt():
    from test_ts_curtail import bess_curt_net

    net = bess_curt_net()
    return net, _deret(net)


def test_ts_tabel_bess_dan_pembatasan():
    import numpy as np

    net, res = _bess_curt()
    t = ps.ts_bess_table(res, net)
    (row,) = t.rows
    soc = res.soc[:, 0].astype(float)
    out, into = res.energy.bess_mwh["B1"]
    assert (row.kind, row.id) == ("gen", "B1")
    assert [c.text for c in row.cells] == [
        "B1", "Pangkas", fm(40.0, 1), f"{fm(soc.min() * 100, 0)}–{fm(soc.max() * 100, 0)}",
        fm(out, 1), fm(into, 1), fm(res.bess_short["B1"]),
    ]
    assert res.bess_short["B1"] > 0 and row.cells[6].status == "caution" and row.status == "caution"
    assert "strategi pangkas puncak" in row.tip and "BESS B" in row.tip
    assert res.bess_lim["B1"] == (40.0, 0.1, 0.9)

    c = ps.ts_curt_table(res, net)
    assert [r.id for r in c.rows] == ["PV1", "PV2"]  # MWh terbesar dulu
    pv1 = c.rows[0]
    j = res.gen_ids.index("PV1")
    hours = int(np.count_nonzero(np.nan_to_num(res.curt_mw[:, j]) > 0))
    assert [x.text for x in pv1.cells] == ["PV1", fm(res.energy.curt_mwh["PV1"], 1), fm(hours), "surplus"]
    assert pv1.kind == "gen"

    plain = _deret(init_model(), hours=2)
    assert ps.ts_bess_table(plain, init_model()).rows == () and ps.ts_curt_table(plain, init_model()).rows == ()


def test_ts_pembatasan_jam_hanya_jam_konvergen():
    """Kolom Jam tabel Pembatasan menghitung hanya jam konvergen (res.ok), seperti MWh dibatasi dan TS08."""
    import dataclasses

    import numpy as np

    net, res = _bess_curt()
    j = res.gen_ids.index("PV1")
    cut = np.flatnonzero(np.nan_to_num(res.curt_mw[:, j]) > 0)
    ok = res.ok.copy()
    ok[cut[0]] = False  # jam gagal di pulau lain: P PLTS pulau ini tetap tercatat
    bad = dataclasses.replace(res, ok=ok)
    (row,) = [r for r in ps.ts_curt_table(bad, net).rows if r.id == "PV1"]
    assert row.cells[2].text == fm(len(cut) - 1)
    assert dict((g, h) for g, _m, h, _w in ps.ts_curt_rows(bad))["PV1"] == len(cut) - 1


def test_ts_tooltip_jam_bess():
    net, res = _bess_curt()
    r = 19
    ov = ps.TsHourOverlay(res, r, net)
    soc = float(res.soc[r, 0])
    tip = ov.bus("b").tip
    assert f"SOC {fm(soc * 100, 0)} %" in tip and "BESS B" in tip
    j = res.gen_ids.index("PV1")
    noon = int(res.curt_mw[:, j].argmax())
    tip = ps.TsHourOverlay(res, noon, net).bus("b").tip
    assert f"dibatasi {fm(float(res.curt_mw[noon, j]), 1)} MW" in tip
    assert ps.TsHourOverlay(res, noon, net).bus("b").text == ps.TsHourOverlay(res, noon).bus("b").text  # label tetap
    assert "SOC" not in ps.TsHourOverlay(res, r).bus("b").tip  # tanpa model: tooltip seperti tahap 2
    res.gen_p[r, res.gen_ids.index("B1")] = float("nan")  # jam tanpa nilai P: bukan "diam"
    tip = ps.TsHourOverlay(res, r, net).bus("b").tip
    assert "P tanpa nilai" in tip and "diam" not in tip
    assert ps._gens_by_id(net)["B1"].nm == "BESS B"


# ---------------------------------------------------------------- inverter mode grid code
def _inverter_net(mode="gridcode") -> Network:
    net = init_model()
    for g in net.gens:
        if g.id == "G-07":  # PLTS di bus sgk
            g.sc_mode = mode
    return net


def test_tooltip_inverter_gridcode():
    net = _inverter_net()
    res = run_short_circuit(net, 2026, ShortCircuitOptions(cross_check=False), now=NOW)
    b = res.buses["sgk"]
    tip = ps.ScOverlay(res).bus("sgk").tip
    assert f"grid code, {b.gc_iter} iterasi" in tip and b.gc_iter > 0

    point = run_fault(net, 2026, FaultPoint("bus", "sgk"), FaultOptions(cross_check=False), now=NOW)
    n = point.meta["inverter_iterations"]
    assert n > 0
    assert f"G-07" in point.meta["inverters"]
    src = {r.id: r.tip for r in ps.fault_source_table(point).rows}
    assert f"grid code, {n} iterasi" in src["G-07"]
    assert f"grid code, {n} iterasi" in ps.FaultOverlay(point).bus("sgk").tip
    assert "grid code" not in ps.FaultOverlay(point).bus("pnk").tip


def test_tooltip_inverter_mode_iec_tanpa_iterasi():
    res = run_short_circuit(_inverter_net(None), 2026, ShortCircuitOptions(cross_check=False), now=NOW)
    tip = ps.ScOverlay(res).bus("sgk").tip
    assert "Inverter: IEC 60909 sumber arus" in tip and "iterasi" not in tip

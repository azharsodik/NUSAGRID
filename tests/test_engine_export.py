"""Ekspor hasil aliran daya (engine/export.py): isi tabel, keselarasan dengan panel properti dan tab Aliran daya,
penolakan hasil usang, serta berkas Excel dan CSV yang ditulis. Tanpa Qt.
"""
import csv
import os

import pytest
from engine_cases import mini
from openpyxl import load_workbook

from nusagrid.core.constants import DISCLAIMER
from nusagrid.core.model import Bus, Gen, Line, Load, Network, Trafo3
from nusagrid.core.profiles import hour_label
from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions, run_power_flow
from nusagrid.engine.export import (
    BRANCH_COLS,
    BUS_COLS,
    CONVENTION_NOTE,
    KV,
    SCI,
    StaleResultError,
    csv_num,
    export_result_csv,
    export_result_workbook,
    result_csv_name,
    result_tables,
    summary_rows,
)
from nusagrid.engine.export_study import export_fault_workbook, export_ts_csv, export_ts_workbook
from nusagrid.engine.fault import FaultOptions, FaultPoint, run_fault
from nusagrid.engine.overlay import Overlay
from nusagrid.engine.present import headline
from nusagrid.engine.timeseries import TimeSeriesOptions, run_time_series
from nusagrid.fmt import fm


@pytest.fixture()
def net():
    return init_model()


@pytest.fixture()
def res(net):
    return run_power_flow(net, 2026)


def table(tables, key):
    return next(t for t in tables if t.key == key)


def rows_by_id(t):
    return {r[0]: dict(zip([c.header for c in t.cols], r)) for r in t.rows}


def partial_net():
    """Pulau (a, b, c) tidak konvergen karena beban 4000 MW; pulau (s, t) terhitung."""
    n = mini()
    n.loads[0].mw = 4000.0
    n.buses += [Bus("s", "GI S", 150, "Slack", 2000), Bus("t", "GI T", 150, "PQ", 2000)]
    n.lines.append(Line("L-2", "s", "t", 150, 10.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    n.gens.append(Gen("G-9", "PLTU S", "coal", 100.0, 2000, None, "s"))
    n.loads.append(Load("D-2", "Beban T", "t", 20.0, 0.95))
    return n


# ------------------------------------------------------------------ isi tabel
def test_urutan_lembar_dan_satu_baris_per_elemen_termasuk_yang_tanpa_hasil(net, res):
    tables = result_tables(res, net)
    assert [t.key for t in tables] == ["Bus", "Saluran", "Trafo", "Pembangkit", "Shunt", "Pulau", "Temuan"]
    counts = {t.key: len(t.rows) for t in tables}
    assert counts == {"Bus": 10, "Saluran": 8, "Trafo": 2, "Pembangkit": 24, "Shunt": 5, "Pulau": 3, "Temuan": len(res.issues)}
    assert all(len(r) == len(t.cols) for t in tables for r in t.rows)


def test_baris_bus_waspada_status_menurut_nilai_dan_temuan_terpisah(net, res):
    bus = rows_by_id(table(result_tables(res, net), "Bus"))
    stg, ktp = bus["STG"], bus["KTP"]
    assert (stg["V (pu)"], stg["V (kV)"], stg["Status"], stg["Temuan"]) == (0.9038, 135.57, "Waspada", "PF10")
    assert fm(stg["V (pu)"], 3) == Overlay(res).detail("bus", net.get("bus", "stg")).cards[0][1] == "0,904"
    assert stg["Pulau"] == 1 and stg["Tipe dihitung"] == "PQ" and stg["Keterangan"] == ""
    assert ktp["Status"] == "Normal" and ktp["Temuan"] == "PF08"  # tegangan wajar, galatnya ada pada temuan
    assert ktp["Pulau"] == 2 and bus["PNK"]["Sudut (°)"] == 0.0


def test_angka_saluran_sama_dengan_panel_properti_dan_konsisten_dengan_rugi(net, res):
    t = table(result_tables(res, net), "Saluran")
    row = rows_by_id(t)["L-08"]
    d = Overlay(res).detail("line", net.get("line", "L-08"))
    assert (row["Arah aktif"], row["P kirim (MW)"], row["Pembebanan (%)"]) == ("SE1 ke SGG", 115.94, 53.1)  # R trafo tipikal 0,3 % (spec §18.2)
    assert d.cards[0][1] == "115,9" and d.cards[0][5] == "dari SE1 ke SGG" and d.cards[1][1] == "53,1"  # R trafo tipikal 0,3 % (spec §18.2)
    assert (row["Arah reaktif"], row["Q (Mvar)"]) == ("SGG ke SE1", 14.71) and d.rows[0][:2] == ("Daya reaktif, SGG ke SE1", "14,7")  # R trafo tipikal 0,3 % (spec §18.2)
    assert row["P kirim (MW)"] == max(row["P ujung a (MW)"], row["P ujung b (MW)"])
    assert row["P terima (MW)"] == abs(min(row["P ujung a (MW)"], row["P ujung b (MW)"]))
    for r in t.rows:
        x = dict(zip([c.header for c in t.cols], r))
        if x["P kirim (MW)"] is not None:
            assert x["P kirim (MW)"] - x["P terima (MW)"] == pytest.approx(x["Rugi (MW)"], abs=0.011)


def test_arah_aktif_dan_reaktif_mengikuti_ujung_kirim_bila_aliran_mundur(net, res):
    row = rows_by_id(table(result_tables(res, net), "Saluran"))["L-01"]  # aktif dari ujung b ke ujung a
    assert row["P ujung a (MW)"] < 0 < row["P ujung b (MW)"]
    assert row["Arah aktif"] == "SGK ke PNK" and row["Arah reaktif"] == "PNK ke SGK"


def test_baris_tanpa_hasil_memakai_kalimat_panel_properti_dan_data_model(net, res):
    tables = result_tables(res, net)
    ov = Overlay(res)
    line = next(x for x in net.lines if x.cod > 2026)
    row = rows_by_id(table(tables, "Saluran"))[line.id]
    assert row["Keterangan"] == ov.detail("line", line).banner[1] and row["Keterangan"].startswith("Saluran ini baru beroperasi")
    assert row["Rating (MVA)"] == line.rate * line.ckt
    assert all(row[h] is None for h in ("P ujung a (MW)", "P kirim (MW)", "Q (Mvar)", "Rugi (MW)", "Pembebanan (%)"))
    assert row["Status"] == "" and row["Arah aktif"] == ""
    gen = next(g for g in net.gens if g.cod > 2026)
    grow = rows_by_id(table(tables, "Pembangkit"))[gen.id]
    assert grow["Kapasitas (MW)"] == gen.mw and grow["P (MW)"] is None and grow["Keterangan"] == ov.detail("gen", gen).banner[1]


def test_saluran_tanpa_rating_dan_saluran_rencana_dua_sirkuit():
    n = mini()
    n.buses, n.trafos, n.gens, n.caps = n.buses[:2], [], n.gens[:1], []
    n.lines[0].rate = None
    n.lines.append(Line("L-9", "a", "b", 150, 40.0, "hawk", 0.1, 0.4, 150.0, 2030, 2))  # rencana, dua sirkuit
    res = run_power_flow(n, 2026)
    rows = rows_by_id(table(result_tables(res, n), "Saluran"))
    assert rows["L-1"]["Status"] == "Tanpa rating" and rows["L-1"]["Pembebanan (%)"] is None and rows["L-1"]["Rating (MVA)"] is None
    assert rows["L-1"]["P kirim (MW)"] is not None
    assert rows["L-9"]["Rating (MVA)"] == 300.0 and rows["L-9"]["P kirim (MW)"] is None  # rating model dikali sirkuit


def test_baris_pembangkit_slack_dan_faktor_muat(net, res):
    gens = rows_by_id(table(result_tables(res, net), "Pembangkit"))
    assert (gens["G-01"]["P (MW)"], gens["G-01"]["Faktor muat (%)"], gens["G-01"]["Pada bus slack"]) == (72.35, 72.4, "Ya")  # R trafo tipikal 0,3 % (spec §18.2)
    assert gens["G-02"]["Pada bus slack"] == "Tidak" and gens["G-02"]["Bus"] == "SGK" and gens["G-02"]["Jenis"] == "PLTU"


def test_neraca_tiap_pulau_sama_dengan_jumlah_baris_bus_dan_cabang(net, res):
    tables = result_tables(res, net)
    bus = table(tables, "Bus")
    isl = rows_by_id(table(tables, "Pulau"))
    h = [c.header for c in bus.cols]
    for no, row in isl.items():
        members = [dict(zip(h, r)) for r in bus.rows if dict(zip(h, r))["Pulau"] == no]
        assert len(members) == row["Jumlah bus"]
        assert sum(m["P beban (MW)"] for m in members) == pytest.approx(row["Beban (MW)"], abs=0.05)
        assert sum(m["P bangkit (MW)"] for m in members) == pytest.approx(row["Bangkit (MW)"], abs=0.05)
    loss = sum(r[13] for k in ("Saluran", "Trafo") for r in table(tables, k).rows if r[13] is not None)
    assert loss == pytest.approx(isl[1]["Rugi (MW)"], abs=0.02)


def test_pulau_tidak_terhitung_dan_temuannya():
    n = partial_net()
    res = run_power_flow(n, 2026)
    tables = result_tables(res, n)
    bus = rows_by_id(table(tables, "Bus"))
    assert bus["A"]["V (pu)"] is None and bus["A"]["Keterangan"].startswith("Bus ini berada pada pulau jaringan yang tidak terhitung")
    assert bus["B"]["Temuan"] == "PF07" and bus["S"]["V (pu)"] is not None
    bad = next(r for r in rows_by_id(table(tables, "Pulau")).values() if r["Status"] == "Tidak konvergen")
    assert bad["Beban (MW)"] == pytest.approx(4000.0, abs=1) and bad["Iterasi"] is None and bad["Bangkit (MW)"] is None
    assert dict(summary_rows(res))["Status hasil"] == "Sebagian pulau tidak terhitung"


def test_hasil_diblokir_tetap_dapat_diekspor_dengan_temuan_penyebabnya(tmp_path):
    n = mini()
    n.lines[0].r = n.lines[0].x = 0.0
    res = run_power_flow(n, 2026)
    tables = result_tables(res, n)
    assert [r[1] for r in table(tables, "Temuan").rows] == ["PF01"]
    assert rows_by_id(table(tables, "Saluran"))["L-1"]["Temuan"] == "PF01"
    assert all(r[5] is None for r in table(tables, "Bus").rows)
    assert dict(summary_rows(res))["Status hasil"] == "Tidak dijalankan, data belum lengkap"
    export_result_workbook(res, n, str(tmp_path / "b.xlsx"))
    assert os.path.isfile(tmp_path / "b.xlsx")


def test_lembar_temuan_memuat_tingkat_kode_elemen_dan_rincian(net, res):
    rows = table(result_tables(res, net), "Temuan").rows
    assert rows[0][:4] == ("Galat", "PF08", "Bus", "KTP") and "Tambah pembangkit" in rows[0][5]
    # Urutan terparah dulu. Tanpa pandapower PF16 (caution) menggeser PF10 satu baris; dengan pandapower tepat di indeks 2.
    codes = [r[1] for r in rows]
    k = codes.index("PF10")
    assert rows[k][:4] == ("Peringatan", "PF10", "Bus", "STG")
    assert k == 2 + codes.count("PF16")
    assert all(r[0] == "Galat" for r in rows[:2]) and all(r[0] != "Galat" for r in rows[2:])


# ------------------------------------------------------------------ hasil usang
def test_hasil_usang_ditolak_tanpa_membuat_berkas(net, res, tmp_path):
    net.loads[0].mw += 10
    with pytest.raises(StaleResultError):
        result_tables(res, net)
    with pytest.raises(StaleResultError):
        export_result_workbook(res, net, str(tmp_path / "x.xlsx"))
    with pytest.raises(StaleResultError):
        export_result_csv(res, net, str(tmp_path / "csv"))
    assert os.listdir(tmp_path) == []
    with pytest.raises(StaleResultError):
        result_tables(None, net)


def test_tata_letak_yang_bergeser_tidak_membuat_hasil_usang(net, res):
    net.buses[0].x += 40
    net.buses[0].lat = (net.buses[0].lat or 0) + 0.1
    assert len(result_tables(res, net)) == 7


# ------------------------------------------------------------------ ringkasan
def test_ringkasan_memuat_varian_kalimat_hasil_kartu_dasar_dan_asumsi(res):
    rows = summary_rows(res, "Contoh", "2026 Eksisting")
    d = dict(rows)
    assert d["Proyek"] == "Contoh" and d["Varian"] == "2026 Eksisting (2026)" and d["Tingkat beban"].startswith("100 %")
    assert d["Ringkasan"] == headline(res) and d["Status hasil"] == "Lengkap"
    assert d["Tegangan minimum"] == "0,904 pu, waspada (GI Sintang, batas 0,950 pu)"
    assert d["Rugi sistem"] == "22,0 MW (2,9 % dari beban)"  # kartu informasi tanpa kata status; R trafo tipikal 0,3 % (spec §18.2)
    assert d["Sidik model"] == res.meta["model_hash"] and d["Konvensi"] == CONVENTION_NOTE and d["Catatan"] == DISCLAIMER
    asumsi = [v for k, v in rows if k == "Asumsi"] + [v for (k, v), (pk, _pv) in zip(rows[1:], rows) if k == "" and v and pk in ("Asumsi", "")]
    assert any("Pengisian saluran" in a for a in asumsi)


def test_ringkasan_menyebut_tingkat_beban_yang_dipakai(net):
    res = run_power_flow(net, 2026, PowerFlowOptions(level=0.8))
    assert dict(summary_rows(res))["Tingkat beban"] == "80 % dari beban puncak varian"


# ------------------------------------------------------------------ angka CSV
def test_csv_num_format_indonesia_desimal_kolom_dan_notasi_ilmiah():
    assert csv_num(None, 2) == "" and csv_num("PNK", None) == "PNK"
    assert [csv_num(v, KV) for v in (0.4, 13.8, 0.38, 150, 20.0, None)] == ["0,4", "13,8", "0,38", "150", "20", ""]
    assert csv_num(45.4, 2) == "45,40" and csv_num(260.0, 1) == "260,0" and csv_num(150, 0) == "150"
    assert csv_num(-0.004, 2) == "0,00" and csv_num(-0.006, 2) == "-0,01" and csv_num(-75.86, 2) == "-75,86"
    assert csv_num(1e-12, SCI) == "1,0e-12" and csv_num(1234.5, 1) == "1234,5"  # tanpa pemisah ribuan


# ------------------------------------------------------------------ berkas Excel
def test_buku_excel_memuat_angka_yang_sama_dengan_tabel_sebagai_bilangan(net, res, tmp_path):
    path = str(tmp_path / "hasil.xlsx")
    export_result_workbook(res, net, path, "Contoh", "2026 Eksisting")
    assert not os.path.exists(path + ".tmp")
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Bus", "Saluran", "Trafo", "Pembangkit", "Shunt", "Pulau", "Temuan"]
    for t in result_tables(res, net):
        ws = wb[t.key]
        assert [c.value for c in ws[1]] == [c.header for c in t.cols]
        got = [tuple(c.value for c in r) for r in ws.iter_rows(min_row=2)]
        want = [tuple(None if v == "" else v for v in r) for r in t.rows]
        assert got == want
        assert ws.freeze_panes == "B2" and ws.auto_filter.ref.startswith("A1:")
    bus = wb["Bus"]
    assert isinstance(bus["F2"].value, float) and bus["F2"].number_format == "0.0000"
    assert wb["Pulau"]["G2"].number_format == "0.0E+00" and wb["Pulau"]["G2"].value == pytest.approx(1.2e-12)
    stg = next(r for r in bus.iter_rows(min_row=2) if r[0].value == "STG")
    assert stg[12].value == "Waspada" and stg[12].fill.fgColor.rgb.endswith("FFF1D6")
    ring = {r[0].value: r[1].value for r in wb["Ringkasan"].iter_rows(min_row=3) if r[0].value}
    assert ring["Proyek"] == "Contoh" and ring["Sidik model"] == res.meta["model_hash"]
    assert wb["Saluran"].page_setup.orientation == "landscape" and wb["Saluran"].page_setup.fitToWidth == 1


def test_menulis_ulang_menimpa_buku_lama_dan_jalur_gagal_tidak_meninggalkan_sisa(net, res, tmp_path):
    path = str(tmp_path / "hasil.xlsx")
    path_obj = tmp_path / "hasil.xlsx"
    path_obj.write_bytes(b"lama")
    export_result_workbook(res, net, path)
    assert load_workbook(path).sheetnames[0] == "Ringkasan"
    with pytest.raises(OSError):
        export_result_workbook(res, net, str(tmp_path / "tidak-ada" / "x.xlsx"))
    assert sorted(os.listdir(tmp_path)) == ["hasil.xlsx"]


# ------------------------------------------------------------------ berkas CSV
def test_csv_per_tabel_berformat_indonesia_dengan_bom_dan_isi_sama_dengan_tabel(net, res, tmp_path):
    folder = tmp_path / "csv"
    paths = export_result_csv(res, net, str(folder), "Contoh", "Contoh", "2026 Eksisting")
    names = [os.path.basename(p) for p in paths]
    assert names == [result_csv_name("Contoh", 2026, k) for k in ("Ringkasan", "Bus", "Saluran", "Trafo", "Pembangkit", "Shunt", "Pulau", "Temuan")]
    assert names[1] == "Contoh_hasil-2026_Bus.csv"
    raw = (folder / names[2]).read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    for t, p in zip(result_tables(res, net), paths[1:]):
        with open(p, encoding="utf-8-sig", newline="") as f:
            got = list(csv.reader(f, delimiter=";"))
        assert got[0] == [c.header for c in t.cols]
        assert got[1:] == [[csv_num(v, c.nd) for v, c in zip(r, t.cols)] for r in t.rows]
    with open(paths[2], encoding="utf-8-sig", newline="") as f:
        l08 = next(r for r in csv.reader(f, delimiter=";") if r[0] == "L-08")
    head = [c.header for c in BRANCH_COLS]
    # R trafo tipikal 0,3 % (spec §18.2)
    assert l08[head.index("P kirim (MW)")] == "115,94" and l08[head.index("Arah reaktif")] == "SGG ke SE1"
    with open(paths[0], encoding="utf-8-sig", newline="") as f:
        ring = {r[0]: r[1] for r in csv.reader(f, delimiter=";")}
    with open(paths[0], encoding="utf-8-sig", newline="") as f:
        lines = list(csv.reader(f, delimiter=";"))
    assert ring["Varian"] == "2026 Eksisting (2026)" and all(any(cell for cell in r) for r in lines)  # tanpa baris pemisah kosong


def test_kolom_bus_dan_cabang_tidak_berubah_tanpa_disadari():
    assert [c.header for c in BUS_COLS] == [
        "Kode", "Nama", "kV nominal", "Tipe dihitung", "Pulau", "V (pu)", "V (kV)", "Sudut (°)", "P bangkit (MW)",
        "Q bangkit (Mvar)", "P beban (MW)", "Q beban (Mvar)", "Status", "Temuan", "Keterangan",
    ]
    assert len(BRANCH_COLS) == 22 and BRANCH_COLS[8].header == "Arah aktif" and BRANCH_COLS[11].header == "Arah reaktif"


def test_ekspor_lembar_pembangkit_dan_tap(net, res):
    g, f = list(res.gens.values())[:2]
    g.q_min, g.q_max, g.at_q_limit = -3.0, 5.0, "max"
    f.q_min, f.q_max, f.at_q_limit = float("-inf"), float("inf"), ""  # pembangkit tanpa batas Q
    tables = result_tables(res, net)
    gens = rows_by_id(table(tables, "Pembangkit"))[g.id]
    assert (gens["Q min (Mvar)"], gens["Q maks (Mvar)"], gens["Batas"]) == (-3.0, 5.0, "Q maks")
    assert [c.header for c in table(tables, "Pembangkit").cols][6:11] == ["P (MW)", "Q (Mvar)", "Q min (Mvar)", "Q maks (Mvar)", "Batas"]
    free = rows_by_id(table(tables, "Pembangkit"))[f.id]
    assert (free["Q min (Mvar)"], free["Q maks (Mvar)"], free["Batas"]) == (None, None, "")
    key = next(k for k, b in res.branches.items() if k.startswith("trafo:"))
    res.branches[key].tap_pos = 2.0
    trafos = rows_by_id(table(result_tables(res, net), "Trafo"))
    assert trafos[key.split(":", 1)[1]]["Posisi tap"] == 2.0
    lines = rows_by_id(table(result_tables(res, net), "Saluran"))
    assert all(r["Posisi tap"] is None for r in lines.values())


def test_ekspor_ringkasan_memuat_mesin_dan_cek_silang(net, res, tmp_path):
    res.meta["crosscheck"] = {"ok": True, "dv_pu": 3.2e-9, "dva_deg": 1e-8, "bus": "a"}
    rows = dict(summary_rows(res))
    assert "versi" in rows["Mesin hitung"] and rows["Cek silang"] == "cocok (|ΔV| maks. 3,2e-9 pu)"
    path = str(tmp_path / "h.xlsx")
    export_result_workbook(res, net, path)
    wb = load_workbook(path)
    head = [c.value for c in wb["Pembangkit"][1]]
    assert "Batas" in head and "Q min (Mvar)" in head
    assert "Posisi tap" in [c.value for c in wb["Trafo"][1]]



# ------------------------------------------------------------------ topologi tahap 4
@pytest.fixture()
def topo():
    from engine_cases import topo_net

    n = topo_net()
    return n, run_power_flow(n, 2026, PowerFlowOptions(enforce_q_limits=False), engine="native")


def test_ekspor_trafo3_per_belitan(topo, tmp_path):
    """Lembar "Trafo 3 belitan": satu baris per belitan berlabel "T3-01 (HV)", ujung a = bus belitan, ujung b = trafo
    itu sendiri; bus bintang internal tidak muncul di lembar mana pun."""
    net, res = topo
    tables = result_tables(res, net)
    assert [t.key for t in tables] == ["Bus", "Saluran", "Trafo", "Trafo 3 belitan", "Pembangkit", "Shunt", "Pulau", "Temuan"]
    t3 = table(tables, "Trafo 3 belitan")
    assert t3.cols == BRANCH_COLS
    rows = rows_by_id(t3)
    assert list(rows) == ["T3-01 (HV)", "T3-01 (MV)", "T3-01 (LV)"]
    for side, bus, mva in (("hv", "H", 100.0), ("mv", "M", 100.0), ("lv", "L", 50.0)):
        br = res.branches[f"trafo3:T3-01:{side}"]
        r = rows[f"T3-01 ({side.upper()})"]
        assert (r["Nama"], r["Ujung a"], r["Ujung b"]) == ("IBT tiga belitan", bus, "T3-01")
        assert r["P ujung a (MW)"] == round(br.p_from_mw, 2) and r["Q ujung b (Mvar)"] == round(br.q_to_mvar, 2)
        assert r["Rating (MVA)"] == mva and r["Pembebanan (%)"] == round(br.loading_pct, 1)
        assert r["Arah aktif"] in (f"{bus} ke T3-01", f"T3-01 ke {bus}")
    assert rows["T3-01 (HV)"]["Arah aktif"] == "H ke T3-01" and rows["T3-01 (LV)"]["Arah aktif"] == "T3-01 ke L"
    for t in tables:
        assert not any("*" in str(v) for r in t.rows for v in r), t.key
        assert not any(f":{s}" in str(v) for r in t.rows for v in r for s in ("hv", "mv", "lv")), t.key
    summary = summary_rows(res)
    card = next(v for k, v in summary if k == "Pembebanan maks.")
    assert "(T3-01 (" in card
    assert not any(f":{s}" in f"{k} {v}" for k, v in summary for s in ("hv", "mv", "lv"))
    export_result_workbook(res, net, str(tmp_path / "h.xlsx"))
    assert load_workbook(tmp_path / "h.xlsx").sheetnames[4] == "Trafo 3 belitan"


def test_ekspor_trafo3_tanpa_hasil_memakai_kalimat_sebab(topo):
    net, _res = topo
    net.trafo3s[0].cod = 2030
    res = run_power_flow(net, 2026, PowerFlowOptions(enforce_q_limits=False), engine="native")
    rows = rows_by_id(table(result_tables(res, net), "Trafo 3 belitan"))
    assert [r["Rating (MVA)"] for r in rows.values()] == [100.0, 100.0, 50.0]
    assert all(r["P ujung a (MW)"] is None and r["Keterangan"].startswith("Trafo 3 belitan ini baru beroperasi pada 2030")
               for r in rows.values())


def test_ekspor_bus_tergabung_jumlah_sama_model(topo):
    """Bus anggota simpul gabungan: tegangan dan sudut tetap ditulis, P dan Q pembangkitan dan beban simpul hanya pada
    bus wakil, sehingga jumlah kolom bus sama dengan jumlah model (tidak terhitung ganda)."""
    net, res = topo
    bus = table(result_tables(res, net), "Bus")
    rows = rows_by_id(bus)
    m, m2 = rows["M"], rows["M2"]
    assert m2["V (pu)"] == m["V (pu)"] == round(res.buses["M"].vm_pu, 4) and m2["Sudut (°)"] == m["Sudut (°)"]
    assert m2["V (kV)"] == round(res.buses["M2"].vm_kv, 2)
    assert all(m2[k] is None for k in ("P bangkit (MW)", "Q bangkit (Mvar)", "P beban (MW)", "Q beban (Mvar)"))
    assert m2["Keterangan"].startswith("Tergabung ke M ")
    assert m["P beban (MW)"] == 52.0 and m["Keterangan"].startswith("Simpul gabungan dengan M2")
    (isl,) = res.islands

    def total(col):
        return sum(r[col] or 0.0 for r in rows.values())

    assert total("P beban (MW)") == pytest.approx(sum(d.mw for d in net.loads)) == pytest.approx(isl.load_mw)
    assert total("Q beban (Mvar)") == pytest.approx(sum(d.q for d in net.loads), abs=0.01)
    assert total("P bangkit (MW)") == pytest.approx(isl.gen_mw, abs=0.01)
    assert total("Q bangkit (Mvar)") == pytest.approx(isl.gen_mvar, abs=0.01)
    # lembar Pembangkit tetap menyebut bus pembangkit itu sendiri
    assert rows_by_id(table(result_tables(res, net), "Pembangkit"))["G-02"]["Bus"] == "M2"


def test_ekspor_tanpa_topologi_sama():
    """Model contoh tanpa saklar dan trafo tiga belitan: jumlah lembar, kolom, dan isi ekspor sama dengan tahap 3
    (acuan dihitung sebelum tahap 4 Task 7; mesin native agar tidak bergantung pada pandapower terpasang)."""
    import hashlib

    net = init_model()
    res = run_power_flow(net, 2026, engine="native")
    tables = result_tables(res, net)
    assert [t.key for t in tables] == ["Bus", "Saluran", "Trafo", "Pembangkit", "Shunt", "Pulau", "Temuan"]
    rows = [(t.key, [c.header for c in t.cols], [r for r in t.rows if not (t.key == "Temuan" and r[1] == "PF16")])
            for t in tables]
    assert hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()[:16] == "e693fa11f6c5d1ac"


# ------------------------------------------------------------------ gangguan satu titik
def test_ekspor_gangguan(tmp_path):
    net = init_model()
    res = run_fault(net, 2026, FaultPoint("bus", "pnk"), FaultOptions(kind="1ph", cross_check=False))
    path = os.path.join(tmp_path, "gangguan.xlsx")
    export_fault_workbook(res, net, path, title="Uji", variant_name="Dasar")
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Arus gangguan", "Cabang", "Sumber", "Tegangan", "Temuan", "Dasar perhitungan"]
    point = list(wb["Arus gangguan"].iter_rows(values_only=True))
    assert point[0] == ("Arus", "Besar (kA)", "Sudut (°)")
    assert [r[0] for r in point[1:]] == ["Ia", "Ib", "Ic", "I0", "I1", "I2"]
    assert [r[1] for r in point[1:]] == pytest.approx([abs(x) for x in (*res.i_abc_ka, *res.i_seq_ka)], abs=1e-4)
    assert point[2][2] is None and -180.0 <= point[1][2] <= 180.0
    summary = " ".join(str(c.value) for row in wb["Ringkasan"].iter_rows() for c in row if c.value is not None)
    assert fm(res.ikss_ka, 2) in summary and "Dasar (2026)" in summary and DISCLAIMER in summary

    rows = list(wb["Cabang"].iter_rows(values_only=True))
    head = {name: i for i, name in enumerate(rows[0])}
    top = res.branches[0]
    first = next(r for r in rows[1:] if r[head["ID"]] == top.id)
    assert first[head["Ia (kA)"]] == pytest.approx(abs(top.ends[0].i_abc_ka[0]), abs=1e-4)
    assert -180.0 <= first[head["Sudut Ia (°)"]] <= 180.0
    assert first[head["3I0 (kA)"]] == pytest.approx(abs(top.ends[0].i0x3_ka), abs=1e-4)
    ids = {r[head["ID"]] for r in rows[1:]}
    assert {l.id for l in net.lines} | {t.id for t in net.trafos} <= ids  # yang tanpa hasil tetap tercantum

    src = list(wb["Sumber"].iter_rows(values_only=True))
    assert len(src) == 1 + len(res.sources) and src[0][-1] == "I maks (kA)"
    sh = {name: i for i, name in enumerate(src[0])}
    assert [src[1][sh[f"{n} (kA)"]] for n in ("I0", "I1", "I2")] == pytest.approx(
        [abs(x) for x in res.sources[0].i_seq_ka], abs=1e-4)
    volt = list(wb["Tegangan"].iter_rows(values_only=True))
    assert len(volt) == 1 + len(net.buses)
    pnk = next(r for r in volt if r[0] == "PNK")
    assert pnk[3] == pytest.approx(0.0, abs=1e-4) and pnk[4] is None  # tegangan nol: sudut tidak bermakna
    vh = {name: i for i, name in enumerate(volt[0])}
    for row in volt[1:]:
        for p in ("a", "b", "c"):
            pu, kv = row[vh[f"V{p} (pu)"]], row[vh[f"V{p} (kV)"]]
            if pu is None:
                assert kv is None
            else:
                assert kv == pytest.approx(pu * row[vh["kV nominal"]] / 3 ** 0.5, abs=0.02)
    basis = {r[0] for r in wb["Dasar perhitungan"].iter_rows(values_only=True)}
    assert {"Metode", "Titik gangguan", "Asumsi"} <= basis

    net.bus("pnk").nm = "Ubah"
    with pytest.raises(StaleResultError):
        export_fault_workbook(res, net, path)


def test_ekspor_gangguan_terblokir(tmp_path):
    net = init_model()
    res = run_fault(net, 2026, FaultPoint("bus", "tidak-ada"))
    path = os.path.join(tmp_path, "gangguan.xlsx")
    export_fault_workbook(res, net, path)
    rows = dict((r[0], r[1]) for r in load_workbook(path)["Ringkasan"].iter_rows(values_only=True) if r[0])
    assert rows["Status hasil"] == "Tidak dihitung"


def test_ekspor_gangguan_menandai_sirkulasi_delta(tmp_path):
    net = Network(
        buses=[Bus("h", "GI H", 150, "PQ", 2020), Bus("m", "GI M", 66, "PQ", 2020), Bus("l", "GI L", 20, "PQ", 2020)],
        trafo3s=[Trafo3("X1", "Trafo X1", "h", "m", "l", 100.0, 100.0, 50.0, 12.0, 18.0, 6.0, 2020, vg="Yyn0d5")],
        gens=[Gen("EG", "Jaringan luar", "import", 100, 2020, None, "h", sk=3000.0)],
    )
    res = run_fault(net, 2026, FaultPoint("bus", "m"), FaultOptions(kind="1ph", cross_check=False))
    path = os.path.join(tmp_path, "gangguan.xlsx")
    export_fault_workbook(res, net, path)
    rows = list(load_workbook(path)["Cabang"].iter_rows(values_only=True))
    col = rows[0].index("Ujung")
    marked = [(r[rows[0].index("Belitan")], r[col]) for r in rows[1:] if "sirkulasi" in r[col]]
    assert marked == [("LV", "bintang (sirkulasi delta)")]


# ------------------------------------------------------------------ hubung singkat semua bus: Ib dan ANSI
def _sc_bus_sheet(res, net, key="Bus"):
    from nusagrid.engine.export_study import sc_tables

    t = table(sc_tables(res, net), key)
    return {r[0]: dict(zip([c.header for c in t.cols], r)) for r in t.rows}


def test_ekspor_iec_kolom_ib(tmp_path):
    from nusagrid.engine.export_study import export_sc_workbook
    from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit

    n = init_model()
    n.bus("pnk").ib_peak = 20.0
    r = run_short_circuit(n, 2026, ShortCircuitOptions(cross_check=False))
    rows = _sc_bus_sheet(r, n)
    pnk = rows["PNK"]
    for col in ("Ib (kA)", "idc (kA)", "Ib asimetris (kA)", "tmin (s)", "Rating puncak (kA)", "Tugas penentu"):
        assert col in pnk, col
    b = r.buses["pnk"]
    assert pnk["Ib (kA)"] == pytest.approx(b.ib_sym_ka, abs=1e-3) and pnk["Ib (kA)"] > 0
    assert pnk["idc (kA)"] == pytest.approx(b.idc_ka, abs=1e-3) and pnk["idc (kA)"] > 0
    assert pnk["tmin (s)"] == pytest.approx(0.1) and pnk["Rating puncak (kA)"] == 20.0
    # hanya rating puncak diisi: tugas puncak dinilai, bukan "kapasitas belum diisi"
    assert pnk["Tugas penentu"] == "puncak" and pnk["Beban pemutus (%)"] == pytest.approx(b.duty_pct, abs=0.1)
    assert "belum diisi" not in pnk["Keterangan"]
    assert "belum diisi" in rows["SES"]["Keterangan"]
    path = tmp_path / "sc.xlsx"
    export_sc_workbook(r, n, str(path))
    assert load_workbook(path).sheetnames == ["Ringkasan", "Bus", "Sumber", "Temuan"]


def test_ekspor_ansi(tmp_path):
    from nusagrid.engine.export_study import export_sc_workbook
    from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit

    n = init_model()
    n.bus("pnk").ib = 10.0
    r = run_short_circuit(n, 2026, ShortCircuitOptions(standard="ansi", cross_check=False))
    pnk = _sc_bus_sheet(r, n, "ANSI")["PNK"]
    a = r.buses["pnk"].ansi
    assert pnk["MF"] == pytest.approx(a.mf, abs=1e-4) and pnk["Siklus pisah kontak"] == pytest.approx(3.0)
    assert pnk["X/R"] == pytest.approx(a.xr, rel=1e-3) and pnk["NACD"] == pytest.approx(a.nacd, abs=1e-3)
    assert pnk["I interrupting (kA)"] == pytest.approx(a.i_int_ka, abs=1e-3)
    assert pnk["Isym (kA)"] == pytest.approx(a.i_sym_ka, abs=1e-3) and pnk["Rating"] == "sym"
    assert pnk["Tugas interrupting (%)"] == pytest.approx(r.buses["pnk"].duties["interrupting"], abs=0.1)
    path = tmp_path / "ansi.xlsx"
    export_sc_workbook(r, n, str(path))
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Bus", "ANSI", "Sumber", "Temuan"]
    summary = {str(row[0].value): str(row[1].value) for row in wb["Ringkasan"].iter_rows() if row[0].value}
    assert summary["Standar"].startswith("ANSI/IEEE C37")  # dasar perhitungan ikut
    assert any("bukan tabel C37.010/C37.13" in v for v in summary.values())  # asumsi ANSI ikut


@pytest.mark.parametrize("standard,case", [("iec", "max"), ("ansi", "min")])
def test_ekspor_mode_inverter(tmp_path, standard, case):
    from nusagrid.engine.export_study import export_sc_workbook
    from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit

    n = init_model()
    pv = next(g for g in n.gens if g.id == "G-07")
    pv.sc_mode = "gridcode"
    opt = ShortCircuitOptions(standard=standard, case=case, cross_check=False)
    path = tmp_path / "sc.xlsx"
    export_sc_workbook(run_short_circuit(n, 2026, opt), n, str(path))
    rows = list(load_workbook(path)["Sumber"].iter_rows(values_only=True))
    by = {r[0]: dict(zip(rows[0], r)) for r in rows[1:]}
    row = by["G-07"]
    assert row["Mode hubung singkat"] == "Arus reaktif sesuai grid code"
    assert (row["k (× In)"], row["k_q grid code"], row["k2 urutan negatif"]) == (1.2, 2.0, 0.0)
    assert "k arus hubung singkat" in row["Nilai tipikal"] and "k_q grid code" in row["Nilai tipikal"]

    if case == "max":
        res = run_fault(n, 2026, FaultPoint("bus", "sgk"), FaultOptions(cross_check=False))
        export_fault_workbook(res, n, str(path))
        rows = list(load_workbook(path)["Sumber"].iter_rows(values_only=True))
        by = {r[0]: dict(zip(rows[0], r)) for r in rows[1:]}
        assert by["G-07"]["Mode hubung singkat"] == "Arus reaktif sesuai grid code"
        assert by["G-07"]["k_q grid code"] == 2.0
        sync = next(g.id for g in n.gens if g.id in by and g.tp not in ("solar", "wind", "bess"))
        assert by[sync]["Mode hubung singkat"] in (None, "")


def test_ekspor_nilai_tipikal_lengkap_dan_inverter_hanya_ansi(tmp_path):
    from nusagrid.engine.export_study import export_sc_workbook
    from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit

    def sources(path):
        rows = list(load_workbook(path)["Sumber"].iter_rows(values_only=True))
        return {r[0]: dict(zip(rows[0], r)) for r in rows[1:]}

    n = init_model()
    next(g for g in n.gens if g.id == "G-07").sc_mode = "gridcode"
    path = tmp_path / "x.xlsx"
    res = run_fault(n, 2026, FaultPoint("bus", "sgk"), FaultOptions(cross_check=False))
    export_fault_workbook(res, n, str(path))
    by = sources(path)
    logged = {u.id: ", ".join(u.fields) for u in res.typical if u.kind == "gen"}
    assert {k: v["Nilai tipikal"] or "" for k, v in by.items()} == {k: logged.get(k, "") for k in by}
    assert by["G-07"]["Nilai tipikal"] == "daya pengenal, k arus hubung singkat, k_q grid code"
    for field in ("daya pengenal", 'X"d', "trafo step-up"):
        assert field in by["G-01"]["Nilai tipikal"]

    for case in ("max", "min"):
        r = run_short_circuit(n, 2026, ShortCircuitOptions(standard="ansi", case=case, cross_check=False))
        export_sc_workbook(r, n, str(path))
        row = sources(path)["G-07"]
        assert "daya pengenal" in row["Nilai tipikal"]
        assert ("ANSI" in (row["Keterangan"] or "")) == (case == "min")


# ---------------------------------------------------------------- deret waktu
def test_ekspor_deret_waktu(tmp_path):
    net = init_model()
    res = run_time_series(net, 2026, TimeSeriesOptions(start=0, hours=24, pf=PowerFlowOptions(crosscheck=False)))
    path = tmp_path / "ts.xlsx"
    export_ts_workbook(res, net, str(path), "Proyek uji", "Dasar")
    wb = load_workbook(path)
    assert wb.sheetnames == ["Ringkasan", "Bus", "Cabang", "Energi pembangkit", "Profil dipakai", "Temuan", "Asumsi"]

    def rows(name):
        values = list(wb[name].iter_rows(values_only=True))
        return [dict(zip(values[0], r)) for r in values[1:]]

    energy = {r["ID"]: r["Energi (MWh)"] for r in rows("Energi pembangkit")}
    for g, v in res.energy.gen_mwh.items():
        assert energy[g] == pytest.approx(v, abs=1e-3)
    assert energy["Total"] == pytest.approx(sum(res.energy.gen_mwh.values()) + res.energy.rest_mwh, abs=1e-3)
    summary = {r[0]: r[1] for r in wb["Ringkasan"].iter_rows(values_only=True) if r[0]}
    assert summary["Energi beban"] == f"{fm(res.energy.load_mwh, 1)} MWh"
    assert summary["Rugi"] == f"{fm(res.energy.loss_mwh, 1)} MWh ({fm(res.energy.loss_pct, 2)} % dari beban)"
    assert summary["Varian"] == "Dasar (2026)" and summary["Jam gagal"] == "0"
    assert summary["Status hasil"] in ("Lengkap", "Selesai dengan peringatan")
    assert len(rows("Bus")) == len(net.buses) and len(rows("Profil dipakai")) == len(res.profiles)
    pnk = next(r for r in rows("Bus") if r["Kode"] == "PNK")
    assert pnk["Vmin (pu)"] == pytest.approx(res.bus_stats["pnk"].vmin, abs=1e-4)
    assert any(r["Kode"] == "TS01" for r in rows("Temuan"))
    assert [r["Asumsi"] for r in rows("Asumsi")] == res.assumptions
    with pytest.raises(StaleResultError):
        net.loads[0].mw += 1.0
        export_ts_workbook(res, net, str(tmp_path / "usang.xlsx"))
    assert not (tmp_path / "usang.xlsx").exists()


@pytest.mark.parametrize("with_coal", [False, True], ids=["selisih", "pltu_slack"])
def test_ekspor_deret_waktu_surplus(tmp_path, with_coal):
    gens = [Gen("PV1", "PLTS A", "solar", 500.0, 2000, None, "a")]
    if with_coal:
        gens.insert(0, Gen("G1", "PLTU A", "coal", 100.0, 2000, None, "a"))
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 200.0, 2000)],
        gens=gens, loads=[Load("D1", "Beban B", "b", 60.0, 0.9)], trafos=[], caps=[], growth={2026: 1.0},
    )
    # pembatasan mati: surplus tetap diserap slack (ekspor baris "Surplus diserap slack")
    res = run_time_series(net, 2026, TimeSeriesOptions(pf=PowerFlowOptions(crosscheck=False), curtail=False))
    path = tmp_path / "surplus.xlsx"
    export_ts_workbook(res, net, str(path))
    wb = load_workbook(path)
    values = list(wb["Energi pembangkit"].iter_rows(values_only=True))
    rows = [dict(zip(values[0], r)) for r in values[1:]]
    total, body = rows[-1], rows[:-1]
    assert sum(r["Porsi (%)"] or 0 for r in body) == pytest.approx(100.0, abs=0.05)
    assert all(0 <= r["Porsi (%)"] <= 100 for r in body if r["Porsi (%)"] not in (None, ""))
    negative = [r for r in body if r["Energi (MWh)"] < 0]
    assert negative and all(r["Porsi (%)"] in (None, "") and "urplus diserap slack" in r["Nama"] for r in negative)
    assert total["ID"] == "Total" and total["Porsi (%)"] in (None, "")
    assert total["Energi (MWh)"] == pytest.approx(sum(res.energy.gen_mwh.values()) + res.energy.rest_mwh, abs=1e-2)
    summary = {r[0]: r[1] for r in wb["Ringkasan"].iter_rows(values_only=True) if r[0]}
    assert float(summary["Porsi terbarukan"].rstrip(" %").replace(",", ".")) <= 100.0
    if not with_coal:
        assert "Surplus diserap slack" in summary


def test_ekspor_deret_waktu_cek_silang(tmp_path):
    net = init_model()
    res = run_time_series(net, 2026, TimeSeriesOptions(hours=1, pf=PowerFlowOptions(crosscheck=False)))
    res.meta["crosscheck"] = {"ok": False, "skipped": 1, "reason": "pandapower tidak konvergen"}
    path = tmp_path / "cc.xlsx"
    export_ts_workbook(res, net, str(path))
    summary = {r[0]: r[1] for r in load_workbook(path)["Ringkasan"].iter_rows(values_only=True) if r[0]}
    assert summary["Cek silang"] == (
        "tidak dapat dipastikan (pandapower tidak konvergen); 1 pulau lebih dari 300 bus tidak dicek"
    )


def test_ekspor_lembar_kendali(tmp_path):
    from test_timeseries import CTRL_PF, oltc_ts

    net = oltc_ts()
    res = run_time_series(net, 2026, TimeSeriesOptions(hours=24, pf=PowerFlowOptions(tap_control=True, **CTRL_PF)))
    path = tmp_path / "kendali.xlsx"
    export_ts_workbook(res, net, str(path))
    wb = load_workbook(path)
    assert wb.sheetnames == [
        "Ringkasan", "Bus", "Cabang", "Energi pembangkit", "Profil dipakai", "Kendali", "Temuan", "Asumsi",
    ]
    values = list(wb["Kendali"].iter_rows(values_only=True))
    (row,) = [dict(zip(values[0], r)) for r in values[1:]]
    pos = res.ctrl_pos[:, 0].astype(float)
    assert (row["Jenis"], row["ID"]) == ("Trafo OLTC", "T-1")
    assert row["Operasi"] == res.ctrl_ops["trafo:T-1"] and row["Posisi tercatat"] == 0
    assert (row["Posisi min."], row["Posisi maks."], row["Posisi akhir"]) == (pos.min(), pos.max(), pos[-1])
    summary = {r[0]: r[1] for r in wb["Ringkasan"].iter_rows(values_only=True) if r[0]}
    assert "Energi PLTU (neto)" in summary and "Energi slack/selisih (positif)" in summary


def _csv_rows(path):
    with open(path, "rb") as f:
        assert f.read(3) == b"\xef\xbb\xbf"
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.reader(f, delimiter=";"))


@pytest.mark.parametrize("ctrl", [False, True], ids=["tanpa_kendali", "kendali"])
def test_ekspor_csv_deret(tmp_path, ctrl):
    from test_timeseries import CTRL_PF, oltc_ts

    net = oltc_ts()
    opt = PowerFlowOptions(tap_control=ctrl, **CTRL_PF)
    res = run_time_series(net, 2026, TimeSeriesOptions(start=24, hours=24, pf=opt))
    res.vm[2, 0] = float("nan")
    res.ok[3] = False
    paths = export_ts_csv(res, net, str(tmp_path / "keluar"), "Uji")
    keys = ["DeretJam", "DeretTegangan", "DeretPembebanan", "DeretPembangkit"] + (["DeretKendali"] if ctrl else [])
    assert [os.path.basename(p) for p in paths] == [f"Uji_hasil-2026_{k}.csv" for k in keys]
    assert sorted(os.listdir(tmp_path / "keluar")) == sorted(os.path.basename(p) for p in paths)
    tables = {k: _csv_rows(p) for k, p in zip(keys, paths)}
    for rows in tables.values():
        assert len(rows) == res.hours + 1
        assert rows[0][:2] == ["Jam", "Waktu"]
        assert [r[:2] for r in rows[1:3]] == [["24", hour_label(2026, 24)], ["25", hour_label(2026, 25)]]
        assert all(len(r) == len(rows[0]) for r in rows)

    jam = tables["DeretJam"]
    assert jam[0] == ["Jam", "Waktu", "Konvergen", "Beban (MW)", "Rugi (MW)", "Slack/selisih (MW)"]
    assert [r[2] for r in jam[1:]] == ["ya" if ok else "tidak" for ok in res.ok]

    def check(key, matrix, nd):
        for r, row in enumerate(tables[key][1:]):
            for j, text in enumerate(row[2:]):
                v = float(matrix[r, j])
                if v != v:
                    assert text == ""
                else:
                    assert len(text.partition(",")[2]) == nd and "." not in text
                    assert float(text.replace(",", ".")) == pytest.approx(v, abs=0.51 * 10**-nd)

    assert tables["DeretTegangan"][0][2:] == [b.upper() for b in res.bus_ids]
    assert tables["DeretPembebanan"][0][2:] == res.branch_keys
    assert tables["DeretPembangkit"][0][2:] == res.gen_ids
    check("DeretTegangan", res.vm, 4)
    assert tables["DeretTegangan"][3][2] == ""
    check("DeretPembebanan", res.loading, 2)
    check("DeretPembangkit", res.gen_p, 3)
    for n, column in enumerate((res.load_mw, res.loss_mw, res.rest_mw), start=3):
        assert [r[n] for r in jam[1:]] == [csv_num(float(v), 3) for v in column]
    if ctrl:
        assert tables["DeretKendali"][0][2:] == res.ctrl_keys == ["trafo:T-1"]
        check("DeretKendali", res.ctrl_pos, 0)  # posisi bulat: "3", bukan "3,00"


@pytest.mark.parametrize("calls, kept", [(10, []), (100, ["DeretJam"])], ids=["berkas_pertama", "berkas_kedua"])
def test_ekspor_csv_deret_gagal_di_tengah_tanpa_berkas_terpotong(tmp_path, monkeypatch, calls, kept):
    from nusagrid.engine import export_study

    net = init_model()
    res = run_time_series(net, 2026, TimeSeriesOptions(hours=24, pf=PowerFlowOptions(crosscheck=False)))
    real, left = export_study.csv_num, [calls]

    def failing(v, nd):
        left[0] -= 1
        if left[0] < 0:
            raise OSError(28, "Disk penuh")
        return real(v, nd)

    monkeypatch.setattr(export_study, "csv_num", failing)
    folder = tmp_path / "gagal"
    with pytest.raises(OSError, match="Disk penuh"):
        export_ts_csv(res, net, str(folder), "Uji")
    # berkas yang sudah lengkap tetap ada; yang gagal tidak meninggalkan nama akhir maupun .part
    assert sorted(os.listdir(folder)) == [f"Uji_hasil-2026_{k}.csv" for k in kept]


def test_ekspor_csv_deret_usang_ditolak(tmp_path):
    net = init_model()
    res = run_time_series(net, 2026, TimeSeriesOptions(hours=2, pf=PowerFlowOptions(crosscheck=False)))
    net.loads[0].mw += 1.0
    with pytest.raises(StaleResultError):
        export_ts_csv(res, net, str(tmp_path / "usang"))
    with pytest.raises(StaleResultError):
        export_ts_csv(None, net, str(tmp_path / "usang"))
    assert not (tmp_path / "usang").exists()


# ---------------------------------------------------------------- deret waktu tahap 3: BESS dan pembatasan
def _bess_curt_res():
    from test_ts_curtail import bess_curt_net

    net = bess_curt_net()
    return net, run_time_series(net, 2026, TimeSeriesOptions(hours=24, pf=PowerFlowOptions(crosscheck=False)))


def test_ekspor_excel_bess_pembatasan(tmp_path):
    net, res = _bess_curt_res()
    path = tmp_path / "bess.xlsx"
    export_ts_workbook(res, net, str(path))
    wb = load_workbook(path)
    assert wb.sheetnames == [
        "Ringkasan", "Bus", "Cabang", "Energi pembangkit", "Profil dipakai", "BESS", "Pembatasan", "Temuan", "Asumsi",
    ]

    def rows(name):
        values = list(wb[name].iter_rows(values_only=True))
        return [dict(zip(values[0], r)) for r in values[1:]]

    (b,) = rows("BESS")
    soc = res.soc[:, 0].astype(float)
    out, into = res.energy.bess_mwh["B1"]
    assert (b["ID"], b["Nama"], b["Bus"], b["Strategi"]) == ("B1", "BESS B", "B", "Pangkas puncak")
    assert b["Energi (MWh)"] == pytest.approx(40.0)
    assert b["SOC min. periode"] == pytest.approx(soc.min(), abs=1e-4)
    assert b["SOC maks. periode"] == pytest.approx(soc.max(), abs=1e-4)
    assert b["Energi dibuang (MWh)"] == pytest.approx(out, abs=1e-3)
    assert b["Energi diisi (MWh)"] == pytest.approx(into, abs=1e-3)
    assert b["Jam target tak tercapai"] == res.bess_short["B1"] > 0
    curt = {r["ID"]: r for r in rows("Pembatasan")}
    assert sorted(curt) == ["PV1", "PV2"]
    j = res.gen_ids.index("PV1")
    assert curt["PV1"]["Energi dibatasi (MWh)"] == pytest.approx(res.energy.curt_mwh["PV1"], abs=1e-3)
    assert curt["PV1"]["Jam dibatasi"] == int((res.curt_mw[:, j] > 0).sum())
    assert curt["PV1"]["Alasan"] == "surplus" and curt["PV1"]["Jenis"] == "PLTS"

    plain = init_model()
    res0 = run_time_series(plain, 2026, TimeSeriesOptions(hours=2, pf=PowerFlowOptions(crosscheck=False)))
    export_ts_workbook(res0, plain, str(tmp_path / "biasa.xlsx"))
    names = load_workbook(tmp_path / "biasa.xlsx").sheetnames
    assert "BESS" not in names and "Pembatasan" not in names


def test_ekspor_csv_soc_pembatasan(tmp_path):
    net, res = _bess_curt_res()
    folder = tmp_path / "keluar"
    paths = export_ts_csv(res, net, str(folder), "Uji")
    keys = ["DeretJam", "DeretTegangan", "DeretPembebanan", "DeretPembangkit", "DeretSOC", "DeretPembatasan"]
    assert [os.path.basename(p) for p in paths] == [f"Uji_hasil-2026_{k}.csv" for k in keys]
    assert sorted(os.listdir(folder)) == sorted(os.path.basename(p) for p in paths)  # tanpa .part tersisa
    soc = _csv_rows(paths[4])
    assert soc[0] == ["Jam", "Waktu", "B1"] and len(soc) == res.hours + 1
    for r, row in enumerate(soc[1:]):
        assert row[2] == csv_num(float(res.soc[r, 0]), 4) and len(row[2].partition(",")[2]) == 4
    cut = _csv_rows(paths[5])
    assert cut[0] == ["Jam", "Waktu", "PV1", "PV2"]  # hanya pembangkit yang pernah dibatasi
    cols = [res.gen_ids.index(g) for g in ("PV1", "PV2")]
    for r, row in enumerate(cut[1:]):
        assert row[2:] == [csv_num(float(res.curt_mw[r, j]), 3) for j in cols]

    plain = init_model()
    res0 = run_time_series(plain, 2026, TimeSeriesOptions(hours=2, pf=PowerFlowOptions(crosscheck=False)))
    names = [os.path.basename(p) for p in export_ts_csv(res0, plain, str(tmp_path / "biasa"), "Uji")]
    assert not any("DeretSOC" in n or "DeretPembatasan" in n for n in names)


def test_kv_desimal_pada_ekspor_aliran_daya(tmp_path):
    net = init_model()
    net.buses[0].kv, net.buses[1].kv = 0.4, 13.8
    res = run_power_flow(net, 2026)
    path = os.path.join(tmp_path, "pf.xlsx")
    export_result_workbook(res, net, path)
    ws = load_workbook(path)["Bus"]
    col = [c.value for c in ws[1]].index("kV nominal") + 1
    cells = [ws.cell(row=r, column=col) for r in (2, 3, 4)]
    assert [c.value for c in cells] == [0.4, 13.8, net.buses[2].kv] and {c.number_format for c in cells} == {"General"}
    bus_csv = next(p for p in export_result_csv(res, net, os.path.join(tmp_path, "csv")) if p.endswith("_Bus.csv"))
    with open(bus_csv, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=";"))
    k = rows[0].index("kV nominal")
    assert [r[k] for r in rows[1:4]] == ["0,4", "13,8", str(int(net.buses[2].kv))]

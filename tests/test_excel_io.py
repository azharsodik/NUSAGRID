"""Impor dan ekspor: bolak-balik harus identik, dan isi yang salah dicatat tanpa membuat aplikasi mati."""
import csv
import hashlib
import json
import os

import pytest
from openpyxl import Workbook, load_workbook

from nusagrid.core.constants import KIND_ORDER, OPTIONAL_KINDS
from nusagrid.core.excel_io import (
    SHEET_ALIASES,
    SHEET_NAME,
    TABLE_COLS,
    export_csv,
    export_geojson,
    export_workbook,
    identify_csv,
    import_csv,
    import_workbook,
    to_geojson,
)
from nusagrid.core.profiles import HOURS, Profile
from nusagrid.core.sample import init_model
from nusagrid.core.validate import validate
from nusagrid.core.viewmodel import value_bad


def test_excel_bolak_balik(tmp_path):
    net = init_model()
    p = str(tmp_path / "model.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030 RUPTL")
    res = import_workbook(p)
    assert res.errors == []
    assert res.warnings == []
    assert res.title == "Uji"
    assert res.net.to_dict() == net.to_dict()
    assert res.summary() == "10 bus, 8 saluran, 2 trafo, 24 pembangkit, 7 beban, 5 shunt"  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)


def _data_tak_berlaku():
    net = init_model()
    net.loads[0].zp, net.loads[0].ip = 80.0, 50.0  # jumlah lebih dari 100
    net.loads[1].zp, net.loads[1].ip = -10.0, 30.0  # negatif
    net.loads[2].zp, net.loads[2].ip = 60.0, 40.0  # berlaku
    net.caps[0].steps = -2
    net.caps[1].steps, net.caps[1].step = 2, 3
    net.caps[2].step = -1
    net.caps[3].steps, net.caps[3].step = 3, 3  # berlaku
    net.gens[0].slack_w = -0.5
    net.gens[1].slack_w = 2.0  # berlaku
    return net


def _cek_peringatan_data_tak_berlaku(res, net):
    assert res.errors == []
    assert res.net.to_dict() == net.to_dict()  # berkas tidak ditolak, nilai tetap seperti tercatat
    got = sorted((w.table, w.row, w.col) for w in res.warnings)
    assert got == sorted([
        ("Beban", 2, "Impedansi konstan (%), Arus konstan (%)"),
        ("Beban", 3, "Impedansi konstan (%), Arus konstan (%)"),
        ("Shunt", 2, "Jumlah tingkat"),
        ("Shunt", 3, "Tingkat aktif"),
        ("Shunt", 4, "Tingkat aktif"),
        ("Pembangkit", 2, "Bobot slack"),
    ])
    msgs = {(w.table, w.row): w.msg for w in res.warnings}
    assert "80" in msgs[("Beban", 2)] and "50" in msgs[("Beban", 2)] and "daya konstan" in msgs[("Beban", 2)]
    assert "−10" in msgs[("Beban", 3)]
    assert "−2" in msgs[("Shunt", 2)]
    assert "3" in msgs[("Shunt", 3)] and "0 sampai 2" in msgs[("Shunt", 3)]
    assert "−1" in msgs[("Shunt", 4)]
    assert "−0,5" in msgs[("Pembangkit", 2)]


def test_impor_excel_memperingatkan_zip_tingkat_dan_bobot_tak_berlaku(tmp_path):
    net = _data_tak_berlaku()
    p = str(tmp_path / "model.xlsx")
    export_workbook(net, p, 2026, "Uji", "2026 Eksisting")
    _cek_peringatan_data_tak_berlaku(import_workbook(p), net)


def test_impor_csv_memperingatkan_zip_tingkat_dan_bobot_tak_berlaku(tmp_path):
    net = _data_tak_berlaku()
    _cek_peringatan_data_tak_berlaku(import_csv(export_csv(net, str(tmp_path), "T")), net)


def test_excel_isi_lembar(tmp_path):
    p = str(tmp_path / "model.xlsx")
    export_workbook(init_model(), p, 2026, "Uji", "2026 Eksisting")
    wb = load_workbook(p)
    assert wb.sheetnames == ["Info", "Bus", "Saluran", "Trafo", "Pembangkit", "Beban", "Shunt"]
    ws = wb["Saluran"]
    assert [c.value for c in ws[1]][-1] == "Status (2026)"
    assert ws.max_row == 9
    # angka tersimpan sebagai angka, bukan teks
    assert isinstance(ws.cell(row=2, column=5).value, float)
    assert ws.freeze_panes == "A2"
    assert [c.value for c in wb["Pembangkit"][2]][2] == "PLTU"


def test_csv_bolak_balik(tmp_path):
    net = init_model()
    paths = export_csv(net, str(tmp_path), "T")
    # saklar dan trafo 3 belitan yang kosong tidak ditulis
    assert [os.path.basename(p) for p in paths] == [f"T_{SHEET_NAME[k]}.csv" for k in SHEET_NAME if k not in OPTIONAL_KINDS]
    raw = open(paths[1], "rb").read()
    assert raw.startswith(b"\xef\xbb\xbf")  # BOM supaya Excel membaca UTF-8
    first = raw.decode("utf-8-sig").splitlines()[1]
    assert ";" in first and "133,8" in first  # pemisah titik koma dan koma desimal
    res = import_csv(paths)
    assert res.errors == []
    assert res.net.to_dict() == net.to_dict()


def test_csv_dikenali_dari_judul_kolom():
    for kind, cols in TABLE_COLS.items():
        assert identify_csv([c.header for c in cols]) == kind
    assert identify_csv(["a", "b"]) is None


def test_csv_pemisah_koma_dan_titik_desimal(tmp_path):
    # CSV dari Excel berlokal Inggris: pemisah koma, desimal titik
    p = tmp_path / "bus.csv"
    p.write_text("Kode,Nama,Tegangan (kV),Tipe,COD\nA,GI A,150,slack,2020\nB,GI B,150,pq,2021\n", encoding="utf-8")
    res = import_csv([str(p)])
    assert res.errors == []
    assert [b.tp for b in res.net.buses] == ["Slack", "PQ"]


def test_bus_tanpa_posisi_ditata_otomatis(tmp_path):
    p = tmp_path / "bus.csv"
    p.write_text("Kode;Nama;Tegangan (kV);Tipe;COD\nA;GI A;150;Slack;2020\nB;GI B;150;PQ;2021\nC;GI C;275;PQ;2022\n", encoding="utf-8")
    l = tmp_path / "saluran.csv"
    l.write_text("Kode;Dari;Ke;Tegangan (kV);COD\nL-1;A;B;150;2020\n", encoding="utf-8")
    res = import_csv([str(p), str(l)])
    assert res.errors == []
    assert res.placed == 3
    pos = {(b.x, b.y) for b in res.net.buses}
    assert len(pos) == 3 and (0.0, 0.0) not in pos
    assert any("tata letak awal" in w.msg for w in res.warnings)
    assert any("tanpa koordinat" in w.msg for w in res.warnings)


def _wb_with(rows_by_sheet, path):
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in rows_by_sheet.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    wb.save(path)


def test_kesalahan_isi_dicatat(tmp_path):
    p = str(tmp_path / "salah.xlsx")
    _wb_with(
        {
            "Bus": [
                ["Kode", "Nama", "Tegangan (kV)", "Tipe", "COD"],
                ["A", "GI A", 150, "Slack", 2020],
                ["A", "GI ganda", 150, "PQ", 2020],  # kode ganda
                ["B", "GI B", 0, "PQ", 2020],  # tegangan tidak valid
                ["C", "GI C", 150, "abc", 2020],  # tipe tidak dikenal
                ["D", "GI D", 150, "PQ", "dua ribu"],  # COD bukan angka
                [None, "tanpa kode", 150, "PQ", 2020],
            ],
            "Saluran": [
                ["Kode", "Dari", "Ke", "Tegangan (kV)", "Panjang (km)", "Konduktor", "COD"],
                ["L-1", "A", "C", 150, "12,5", "hawk", 2020],
                ["L-2", "A", "Z", 150, 5, None, 2020],  # bus Z tidak ada
                ["L-3", "A", "C", 150, "xx", "kawat aneh", 2020],  # panjang salah, konduktor tak dikenal
            ],
            "Pembangkit": [
                ["Kode", "Nama", "Jenis", "Bus", "Kapasitas (MW)", "COD"],
                ["G-1", "PLTU A", "PLTU", "A", 100, 2020],
                ["G-2", "Aneh", "nuklir", "A", 100, 2020],
            ],
        },
        p,
    )
    res = import_workbook(p)
    msgs = [i.text() for i in res.issues]
    assert [b.id for b in res.net.buses] == ["A", "C"]
    assert [l.id for l in res.net.lines] == ["L-1", "L-3"]
    assert res.net.lines[0].len == 12.5 and res.net.lines[0].cond == "hawk"
    assert res.net.lines[1].len is None and res.net.lines[1].cond is None
    assert [g.id for g in res.net.gens] == ["G-1"]
    assert any("kode 'A' ganda" in m for m in msgs)
    assert any("0 kV tidak valid" in m for m in msgs)
    assert any("tidak dikenal, dipakai PQ" in m for m in msgs)
    assert any("'dua ribu' bukan angka" in m for m in msgs)
    assert any("bus 'Z' tidak ada" in m for m in msgs)
    assert any("jenis 'nuklir' tidak dikenal" in m for m in msgs)
    assert any("Lembar 'Bus' baris 7, kolom 'Kode': wajib diisi" in m for m in msgs)
    assert "trafo" in res.missing


def test_bukan_templat(tmp_path):
    p = str(tmp_path / "lain.xlsx")
    _wb_with({"Sheet1": [["a", "b"], [1, 2]]}, p)
    res = import_workbook(p)
    assert not res.ok and res.errors
    bad = tmp_path / "rusak.xlsx"
    bad.write_bytes(b"bukan xlsx")
    res = import_workbook(str(bad))
    assert not res.ok and "tidak dapat dibuka" in res.errors[0].msg


def test_kolom_wajib_hilang(tmp_path):
    p = str(tmp_path / "x.xlsx")
    _wb_with({"Bus": [["Kode", "Nama"], ["A", "GI A"]]}, p)
    res = import_workbook(p)
    assert not res.ok
    assert "kolom wajib tidak ditemukan" in res.errors[0].msg


def test_geojson(tmp_path):
    g = to_geojson(init_model(), 2026)
    kinds = [f["properties"]["jenis"] for f in g["features"]]
    assert kinds.count("gardu") == 8  # satu titik per kunci peta
    assert kinds.count("saluran") == 8  # kedelapan saluran menghubungkan gardu berbeda
    sgk = next(f for f in g["features"] if f["properties"].get("kode") == "SGK")
    assert sgk["properties"]["tegangan_kv"] == [275, 150]  # GI Singkawang punya bus 275 dan 150 kV
    assert sgk["geometry"]["coordinates"] == [108.99, 0.91]  # bujur lebih dulu
    p = str(tmp_path / "g.geojson")
    export_geojson(init_model(), p, 2030)
    assert json.load(open(p, encoding="utf-8"))["type"] == "FeatureCollection"


def test_excel_bolak_balik_kolom_baru(tmp_path):
    net = init_model()
    net.buses[0].kv = 13.8
    net.f_hz = 60.0
    t = net.trafos[0]
    t.kv_hv, t.kv_lv, t.pfe, t.i0 = 154.0, 20.0, 12.5, 0.3
    t.tap_side, t.tap_pos, t.tap_neutral, t.tap_min, t.tap_max, t.tap_step, t.shift = "hv", 2, 0, -9, 9, 1.25, 30.0
    g = net.gens[0]
    g.p, g.vset, g.qmin, g.qmax = 40.0, 1.02, -10.0, 25.0
    p = str(tmp_path / "baru.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    res = import_workbook(p)
    assert res.errors == []
    assert res.net.f_hz == 60.0
    assert res.net.buses[0].kv == 13.8
    assert res.net.to_dict() == net.to_dict()


def test_excel_kv_di_luar_daftar_diterima(tmp_path):
    p = str(tmp_path / "kv.xlsx")
    _wb_with({"Bus": [["Kode", "Nama", "Tegangan (kV)", "Tipe", "COD"], ["A", "GI A", 33, "Slack", 2020]]}, p)
    res = import_workbook(p)
    assert res.errors == []
    assert res.net.buses[0].kv == 33


def test_excel_lama_tanpa_kolom_baru_terbuka(tmp_path):
    p = str(tmp_path / "lama.xlsx")
    _wb_with(
        {
            "Bus": [["Kode", "Nama", "Tegangan (kV)", "Tipe", "COD"], ["A", "GI A", 150, "Slack", 2020], ["B", "GI B", 20, "PQ", 2020]],
            "Trafo": [["Kode", "Nama", "Dari", "Ke", "COD"], ["T1", "T", "A", "B", 2020]],
            "Pembangkit": [["Kode", "Nama", "Jenis", "Bus", "COD"], ["G1", "PLTU", "PLTU", "A", 2020]],
        },
        p,
    )
    res = import_workbook(p)
    assert res.errors == []
    assert res.net.f_hz == 50.0 and "f_hz" not in res.net.to_dict()
    t, g = res.net.trafos[0], res.net.gens[0]
    for k in ("kv_hv", "kv_lv", "pfe", "i0", "tap_side", "tap_pos", "tap_neutral", "tap_min", "tap_max", "tap_step", "shift"):
        assert getattr(t, k) is None
    for k in ("p", "vset", "qmin", "qmax"):
        assert getattr(g, k) is None


def test_excel_pengecualian_bolak_balik(tmp_path):
    net = init_model()
    net.ignored = ("DG05|line|L-01|r=1", "DG07|line|L-02|len=3")
    p = str(tmp_path / "ign.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    assert "Pengecualian" in load_workbook(p).sheetnames
    res = import_workbook(p)
    assert res.errors == []
    assert res.net.ignored == net.ignored


def test_excel_tanpa_lembar_pengecualian_terbuka(tmp_path):
    p = str(tmp_path / "plain.xlsx")
    export_workbook(init_model(), p, 2030, "Uji", "2030")
    assert "Pengecualian" not in load_workbook(p).sheetnames
    res = import_workbook(p)
    assert res.errors == [] and res.net.ignored == ()


def test_excel_roundtrip_q_dan_pertumbuhan(tmp_path):
    net = init_model()
    net.loads[0].q = -5.5
    net.growth = {2026: 1.0, 2030: 1.0, 2035: 1.0}
    p = str(tmp_path / "qg.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    wb = load_workbook(p)
    assert "Pertumbuhan" in wb.sheetnames
    assert [c.value for c in wb["Pertumbuhan"][1]] == ["Tahun", "Faktor"]
    res = import_workbook(p)
    assert res.errors == []
    assert res.net.loads[0].q == -5.5 and res.net.growth == net.growth
    assert res.net.to_dict() == net.to_dict()


def test_excel_tanpa_pertumbuhan_dan_q_tidak_menulis_lembar(tmp_path):
    p = str(tmp_path / "plain2.xlsx")
    export_workbook(init_model(), p, 2030, "Uji", "2030")
    assert "Pertumbuhan" not in load_workbook(p).sheetnames
    res = import_workbook(p)
    assert res.net.growth is None and all(d.q is None for d in res.net.loads)


def test_csv_bolak_balik_frekuensi_dan_pertumbuhan(tmp_path):
    from pathlib import Path

    from nusagrid.core.import_mpc import import_matpower
    from nusagrid.engine import PowerFlowOptions, run_power_flow

    case14 = Path(__file__).parent / "data" / "matpower" / "case14.m"
    net = import_matpower(str(case14)).net
    net.growth = {2026: 1.0, 2030: 1.25, 2035: 1.6}
    paths = export_csv(net, str(tmp_path), "C")
    assert any(os.path.basename(p) == "C_Model.csv" for p in paths)
    res = import_csv(paths)
    assert res.errors == [] and not [w for w in res.warnings if "Model" in w.table]
    assert res.net.f_hz == 60.0 and res.net.growth == net.growth
    opt = PowerFlowOptions(enforce_q_limits=False, level=1.0)
    a = run_power_flow(net, 2035, opt, engine="native")
    b = run_power_flow(res.net, 2035, opt, engine="native")
    assert a.status == "ok" and {k: v.vm_pu for k, v in a.buses.items()} == {k: v.vm_pu for k, v in b.buses.items()}


def test_csv_model_bawaan_tanpa_berkas_model_dan_berkas_lama_tetap_terbaca(tmp_path):
    net = init_model()
    paths = export_csv(net, str(tmp_path), "T")
    assert not any(p.endswith("T_Model.csv") for p in paths)  # 50 Hz dan tabel pertumbuhan bawaan: tidak ada berkas
    res = import_csv(paths)
    assert res.net.f_hz == 50.0 and res.net.growth is None


def test_csv_model_nilai_tak_sah_dilewati_dengan_peringatan(tmp_path):
    net = init_model()
    paths = export_csv(net, str(tmp_path), "T")
    m = tmp_path / "T_Model.csv"
    m.write_text("Parameter;Nilai\nFrekuensi (Hz);abc\nPertumbuhan 2030;-1\nLain;1\n", encoding="utf-8")
    res = import_csv(paths + [str(m)])
    assert res.errors == [] and len(res.warnings) == 3
    assert res.net.f_hz == 50.0 and res.net.growth is None


# ---------------------------------------------------------------- Kapasitor -> Shunt
def _tulis_nama_lama(tmp_path):
    p = str(tmp_path / "lama.xlsx")
    export_workbook(init_model(), p, 2030, "Uji", "2030")
    wb = load_workbook(p)
    wb["Shunt"].title = "Kapasitor"
    wb.save(p)
    return p


def test_lembar_kapasitor_lama_tetap_dibaca(tmp_path):
    res = import_workbook(_tulis_nama_lama(tmp_path))
    assert res.errors == []
    assert len(res.net.caps) == 5 and "cap" in res.found and "cap" not in res.missing


def test_csv_kapasitor_lama_tetap_dibaca(tmp_path):
    net = init_model()
    paths = export_csv(net, str(tmp_path), "T")
    cap_path = [p for p in paths if p.endswith("_Shunt.csv")][0]
    lama = cap_path.replace("_Shunt.csv", "_Kapasitor.csv")
    os.rename(cap_path, lama)
    res = import_csv([lama if p == cap_path else p for p in paths])
    assert res.errors == []
    assert len(res.net.caps) == 5


def test_ekspor_memakai_lembar_shunt(tmp_path):
    p = str(tmp_path / "b.xlsx")
    export_workbook(init_model(), p, 2030, "Uji", "2030")
    names = load_workbook(p).sheetnames
    assert "Shunt" in names and "Kapasitor" not in names
    assert SHEET_NAME["cap"] == "Shunt" and SHEET_ALIASES["cap"] == ("Kapasitor",)


def test_reaktor_mvar_negatif_diterima(tmp_path):
    net = init_model()
    net.caps[0].mvar = -20.0
    assert not [f for f in validate(net, 2030) if net.caps[0].id in str(f)]
    assert value_bad("mvar", -20.0, net.caps[0]) is False
    p = str(tmp_path / "r.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.caps[0].mvar == -20.0


# ---------------------------------------------------------------- saklar dan trafo 3 belitan (tahap 4)
def _net_topologi():
    from nusagrid.core.model import Switch, Trafo3

    net = init_model()
    net.trafo3s = [
        Trafo3(
            "T3-01", "Trafo 3 belitan Siantan", "sg2", "sgk", "smb", 100, 100, 50, 12, 20, 8, 2028,
            vkr_hm=0.3, vkr_hl=0.45, vkr_ml=0.25, vg="YNyn0d1", shift_mv=0.0, shift_lv=150.0,
            tap_pos=1, tap_neutral=0, tap_min=-8, tap_max=8, tap_step=1.25,
        ),
        Trafo3("T3-02", "Trafo 3 belitan minimum", "ses", "se1", "sgg", 60, 60, 30, 10.5, 17.25, 6, 2030),
    ]
    net.switches = [
        Switch("S-01", "Kopel pnk", "pnk", "sgk", "bb", True, 2020),
        Switch("S-02", "Kopel terbuka", "sgg", "stg", "bb", False, 2026),
        Switch("S-03", "PMT L-01 sisi pnk", "pnk", "L-01", "bc", True, 2020),
        Switch("S-04", "PMT T-01 sisi sgk", "sgk", "T-01", "bc", False, 2031),
    ]
    return net


def test_round_trip_xlsx_dan_csv_trafo3_saklar(tmp_path):
    net = _net_topologi()
    p = str(tmp_path / "topologi.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.to_dict() == net.to_dict()
    assert [s.closed for s in res.net.switches] == [True, False, True, False]  # terbuka tetap terbuka
    assert res.summary().endswith("2 trafo 3 belitan, 4 saklar")

    ws = load_workbook(p)["Saklar"]
    head = [c.value for c in ws[1]]
    assert head[:7] == ["Kode", "Nama", "Dari", "Ke", "Jenis", "Tertutup", "COD"]
    rows = [[c.value for c in r] for r in ws.iter_rows(min_row=2)]
    assert [r[4] for r in rows] == ["bus-bus", "bus-bus", "bus-cabang", "bus-cabang"]
    assert [r[5] for r in rows] == ["ya", "tidak", "ya", "tidak"]
    t3 = load_workbook(p)["Trafo 3 belitan"]
    t3_head = [c.value for c in t3[1]][:-1]  # tanpa kolom Status
    assert len(t3_head) == len(TABLE_COLS["trafo3"]) == 35  # satu kolom per field Trafo3

    paths = export_csv(net, str(tmp_path / "csv"), "T")
    assert [os.path.basename(p) for p in paths] == [f"T_{SHEET_NAME[k]}.csv" for k in KIND_ORDER]
    res = import_csv(paths)
    assert res.errors == [] and res.warnings == [] and res.missing == []
    assert res.net.to_dict() == net.to_dict()


def test_saklar_tertutup_kosong_berarti_tertutup(tmp_path):
    net = _net_topologi()
    p = str(tmp_path / "s.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    wb = load_workbook(p)
    ws = wb["Saklar"]
    ws["F2"] = None  # kosong: tertutup
    ws["F3"] = "Tidak"  # huruf besar tetap dikenali
    ws["F4"] = "mungkin"  # tidak dikenal: peringatan, dianggap tertutup
    wb.save(p)
    res = import_workbook(p)
    assert res.errors == []
    assert [s.closed for s in res.net.switches] == [True, False, True, False]
    assert [(w.table, w.row, w.col) for w in res.warnings] == [("Saklar", 4, "Tertutup")]
    assert "tertutup" in res.warnings[0].msg


def test_berkas_lama_tanpa_lembar_baru_tanpa_peringatan(tmp_path):
    net = init_model()  # model contoh tanpa saklar dan trafo 3 belitan: berkas berformat lama
    p = str(tmp_path / "lama.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    assert not {"Saklar", "Trafo 3 belitan"} & set(load_workbook(p).sheetnames)
    res = import_workbook(p)
    assert res.issues == [] and res.missing == []
    assert res.net.trafo3s == [] and res.net.switches == []
    res = import_csv(export_csv(net, str(tmp_path / "csv"), "T"))
    assert res.issues == [] and res.missing == []


def test_lembar_kosong_tidak_ditulis(tmp_path):
    net = _net_topologi()
    net.trafo3s = []
    p = str(tmp_path / "s.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    names = load_workbook(p).sheetnames
    assert "Saklar" in names and "Trafo 3 belitan" not in names
    paths = export_csv(net, str(tmp_path / "csv"), "T")
    assert [os.path.basename(x) for x in paths if "Saklar" in x or "Trafo 3" in x] == ["T_Saklar.csv"]
    net = _net_topologi()
    net.switches = []
    export_workbook(net, p, 2030, "Uji", "2030")
    names = load_workbook(p).sheetnames
    assert "Trafo 3 belitan" in names and "Saklar" not in names


def test_saklar_bus_cabang_rujukan_tidak_ada_peringatan_impor(tmp_path):
    from nusagrid.core.model import Switch, Trafo3

    net = _net_topologi()
    net.switches += [
        Switch("S-05", "Cabang hilang", "pnk", "L-99", "bc", True, 2020),
        Switch("S-06", "Bus hilang", "pnk", "zzz", "bb", True, 2020),
        Switch("S-07", "Bus a hilang", "yyy", "L-02", "bc", True, 2020),
        Switch("S-08", "Saklar ke diri sendiri", "pnk", "pnk", "bb", True, 2020),
    ]
    net.trafo3s += [
        Trafo3("T3-03", "LV hilang", "sg2", "sgk", "zzz", 100, 100, 50, 12, 20, 8, 2028),
        Trafo3("T3-04", "Bus berulang", "sg2", "sg2", "smb", 100, 100, 50, 12, 20, 8, 2028),
    ]
    p = str(tmp_path / "s.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    for res in (import_workbook(p), import_csv(export_csv(net, str(tmp_path / "csv"), "T"))):
        assert res.errors == []
        got = sorted((w.table, w.row, w.col) for w in res.warnings)
        assert got == sorted([
            ("Saklar", 6, "Ke"),
            ("Saklar", 7, "Ke"),
            ("Saklar", 8, "Dari"),
            ("Saklar", 9, "Dari, Ke"),
            ("Trafo 3 belitan", 4, "Bus LV"),
            ("Trafo 3 belitan", 5, "Bus HV, Bus MV"),
        ])
        msgs = {(w.table, w.row): w.msg for w in res.warnings}
        assert "L-99" in msgs[("Saklar", 6)] and "dilewati" in msgs[("Saklar", 6)]
        assert "dilewati" in msgs[("Saklar", 7)] and "dilewati" in msgs[("Trafo 3 belitan", 4)]
        assert "dilewati" not in msgs[("Saklar", 9)] and "dilewati" not in msgs[("Trafo 3 belitan", 5)]
        # baris dengan rujukan tidak ada dilewati; saklar dan trafo yang hanya janggal tetap dibaca
        assert [s.id for s in res.net.switches] == ["S-01", "S-02", "S-03", "S-04", "S-08"]
        assert [t.id for t in res.net.trafo3s] == ["T3-01", "T3-02", "T3-04"]


def test_saklar_jenis_tidak_dikenal_dilewati(tmp_path):
    net = _net_topologi()
    p = str(tmp_path / "s.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    wb = load_workbook(p)
    wb["Saklar"]["E2"] = "bb"  # kode singkat tetap diterima
    wb["Saklar"]["E3"] = "kopel"
    wb.save(p)
    res = import_workbook(p)
    assert [(w.table, w.row, w.col) for w in res.errors] == [("Saklar", 3, "Jenis")]
    assert [s.id for s in res.net.switches] == ["S-01", "S-03", "S-04"]
    assert res.net.switches[0].et == "bb"


# ---- rute saluran (peta tahap 2) ----
def _model_berute():
    net = init_model()
    net.get("line", "L-01").route = ((0.2, 109.2), (0.5, 109.123457))  # 6 desimal, seperti hasil Document
    net.get("line", "L-03").route = ((0.1, 110.0),)
    return net


def test_rute_excel_bolak_balik(tmp_path):
    net = _model_berute()
    p = str(tmp_path / "rute.xlsx")
    export_workbook(net, p, 2026)
    assert "Rute" in load_workbook(p).sheetnames
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.get("line", "L-01").route == ((0.2, 109.2), (0.5, 109.123457))
    assert res.net.get("line", "L-03").route == ((0.1, 110.0),)
    assert res.net.to_dict() == net.to_dict()


def test_rute_csv_bolak_balik(tmp_path):
    net = _model_berute()
    paths = export_csv(net, str(tmp_path), "T")
    assert [os.path.basename(p) for p in paths if p.endswith("_Rute.csv")] == ["T_Rute.csv"]
    with open(str(tmp_path / "T_Rute.csv"), encoding="utf-8-sig") as f:
        assert f.readline().strip() == "ID saluran;Urutan;Lintang;Bujur"
    res = import_csv(list(reversed(paths)))  # urutan berkas tidak berpengaruh
    assert res.errors == [] and res.warnings == []
    assert res.net.to_dict() == net.to_dict()


def test_tanpa_rute_tanpa_lembar(tmp_path):
    net = init_model()
    p = str(tmp_path / "m.xlsx")
    export_workbook(net, p, 2026)
    assert "Rute" not in load_workbook(p).sheetnames
    paths = export_csv(net, str(tmp_path / "c"), "T")
    assert not [q for q in paths if q.endswith("_Rute.csv")]
    for res in (import_workbook(p), import_csv(paths)):
        assert not [i for i in res.issues if "Rute" in i.table]


def _lembar_rute_salah(tmp_path, rows):
    net = init_model()
    p = str(tmp_path / "m.xlsx")
    export_workbook(net, p, 2026)
    wb = load_workbook(p)
    ws = wb.create_sheet(" rute ")  # nama dan judul dicocokkan dengan _norm
    ws.append(["ID  saluran", "urutan", "LINTANG", "Bujur"])
    for r in rows:
        ws.append(r)
    wb.save(p)
    return p


def test_rute_baris_salah_dilewati(tmp_path):
    rows = [
        ["L-99", 1, 0.1, 109.0],      # baris 2: ID tak dikenal
        ["L-01", 1, 95, 109.0],       # baris 3: lintang di luar rentang
        ["L-01", 1, 0.1, "abc"],      # baris 4: bujur bukan angka
        ["L-01", None, 0.1, 109.0],   # baris 5: urutan kosong
        ["L-01", 3, 0.3, 109.3],      # baris 6
        ["L-01", 1, 0.1, 109.1],      # baris 7: diacak, harus naik ke depan
        ["L-01", 3, 0.4, 109.4],      # baris 8: urutan ganda, tetap sesudah baris 6
        ["L-03", 1, float("nan"), 109.0],  # baris 9: NaN
        [None, None, None, None],     # baris kosong dilewati tanpa peringatan
    ]
    res = import_workbook(_lembar_rute_salah(tmp_path, rows))
    w = [(i.row, i.level, i.table) for i in res.issues if i.table == "Rute"]
    assert w == [(r, "warning", "Rute") for r in (2, 3, 4, 5, 9)]
    assert res.net.get("line", "L-01").route == ((0.1, 109.1), (0.3, 109.3), (0.4, 109.4))
    assert res.net.get("line", "L-03").route is None
    assert res.errors == []


def test_rute_csv_tanpa_tabel_saluran_atau_ganda(tmp_path):
    net = _model_berute()
    paths = export_csv(net, str(tmp_path), "T")
    rute = [p for p in paths if p.endswith("_Rute.csv")][0]
    tanpa = [p for p in paths if p.endswith("_Bus.csv") or p == rute]
    res = import_csv(tanpa)  # tidak boleh melempar galat
    assert not res.net.lines
    assert [i for i in res.issues if i.table == "T_Rute.csv"]  # satu peringatan, bukan galat
    dobel = tmp_path / "T2_Rute.csv"
    dobel.write_bytes(open(rute, "rb").read())
    res = import_csv(paths + [str(dobel)])
    assert [i.level for i in res.issues if i.table == "Rute"] == ["error"]
    assert res.net.get("line", "L-03").route == ((0.1, 110.0),)


def test_geojson_memakai_rute():
    g = to_geojson(_model_berute(), 2026)
    f = next(f for f in g["features"] if f["properties"].get("kode") == "L-01")
    assert f["geometry"]["coordinates"] == [[109.34, -0.03], [109.2, 0.2], [109.123457, 0.5], [108.99, 0.91]]
    lurus = next(f for f in g["features"] if f["properties"].get("kode") == "L-02")
    assert lurus["geometry"]["coordinates"] == [[108.99, 0.91], [109.3, 1.36]]


def test_rute_urutan_tak_hingga_dan_nan_dilewati():
    from nusagrid.core.excel_io import ImportResult, _Reader, _read_route

    res = ImportResult()
    res.net = init_model()
    rows = [
        ["ID saluran", "Urutan", "Lintang", "Bujur"],
        ["L-01", float("inf"), 0.1, 109.0],  # baris 2
        ["L-01", float("nan"), 0.1, 109.0],  # baris 3
        ["L-01", 1, 0.2, 109.2],
    ]
    _read_route(_Reader(res), rows)  # tidak melempar
    assert [(i.row, i.level) for i in res.issues if i.table == "Rute"] == [(2, "warning"), (3, "warning")]
    assert res.net.get("line", "L-01").route == ((0.2, 109.2),)


def test_kolom_bilangan_bulat_tak_hingga_tidak_melempar():
    from nusagrid.core.excel_io import _Reader

    cod = next(c for c in TABLE_COLS["bus"] if c.key == "cod")
    for v in (float("inf"), float("-inf"), float("nan")):
        val, err = _Reader._convert(v, cod)  # tidak melempar OverflowError atau ValueError
        assert val is None and "bilangan bulat" in err
    assert _Reader._convert(2030.0, cod) == (2030, None)


def test_rute_impor_dibulatkan_6_desimal():
    """Titik belok hasil impor dinormalkan seperti titik yang disunting di peta: 6 desimal, lintang dipotong ke batas
    proyeksi; nilai di luar ±90/±180 tetap dilewati dengan peringatan."""
    from nusagrid.core.excel_io import ImportResult, _Reader, _read_route

    res = ImportResult()
    res.net = init_model()
    rows = [
        ["ID saluran", "Urutan", "Lintang", "Bujur"],
        ["L-01", 1, 0.12345678, 109.87654321],
        ["L-01", 2, 89.5, 109.0],
        ["L-01", 3, 95.0, 109.0],  # baris 4: di luar rentang
    ]
    _read_route(_Reader(res), rows)
    assert res.net.get("line", "L-01").route == ((0.123457, 109.876543), (85.051129, 109.0))
    assert [(i.row, i.level) for i in res.issues if i.table == "Rute"] == [(4, "warning")]


def test_geojson_hasil_studi_bila_ada_view():
    class Tag:
        def __init__(self, text, status):
            self.text, self.short, self.status, self.tip = text, text, status, ""

    class View:
        def site(self, bus_ids):
            return Tag("1,000 pu", "ok") if bus_ids else None

        def branch(self, kind, ident):
            return Tag("40 MW · 55 %", "alarm") if kind == "line" and ident == "L-01" else None

    g = to_geojson(init_model(), 2026, View())
    gi = [f["properties"] for f in g["features"] if f["properties"]["jenis"] == "gardu"]
    assert all(p["hasil"] == "1,000 pu" and p["status_hasil"] == "ok" for p in gi)
    lines = {f["properties"]["kode"]: f["properties"] for f in g["features"] if f["properties"]["jenis"] == "saluran"}
    assert lines["L-01"]["hasil"] == "40 MW · 55 %" and lines["L-01"]["status_hasil"] == "alarm"
    assert "hasil" not in lines["L-02"] and "status_hasil" not in lines["L-02"]   # label tidak ada
    g = to_geojson(init_model(), 2026)
    assert not any("hasil" in f["properties"] or "status_hasil" in f["properties"] for f in g["features"])


def test_pentanahan_bertahan_di_excel(tmp_path):
    net = _net_topologi()
    t = net.trafos[0]
    t.vg, t.rn_hv, t.xn_hv, t.rn_lv, t.xn_lv = "YNd11", 40.0, 1.5, 0.0, 2.25
    t3 = net.trafo3s[0]
    t3.vk0_hm, t3.vk0_hl, t3.vk0_ml, t3.vkr0_hm, t3.vkr0_hl, t3.vkr0_ml = 11.0, 19.0, 7.5, 0.3, 0.45, 0.25
    t3.rn_hv, t3.xn_hv, t3.rn_mv, t3.xn_mv, t3.rn_lv, t3.xn_lv = 1.0, 2.0, 5.0, 3.0, 4.0, 6.0
    p = str(tmp_path / "netral.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.to_dict() == net.to_dict()
    assert res.net.trafos[0].rn_hv == 40.0 and res.net.trafo3s[0].vk0_hm == 11.0 and res.net.trafo3s[0].rn_mv == 5.0

    head = [c.value for c in load_workbook(p)["Trafo"][1]]
    assert head[head.index("Vkr0 (%)") + 1:][:4] == ["Rn HV (ohm)", "Xn HV (ohm)", "Rn LV (ohm)", "Xn LV (ohm)"]
    head3 = [c.value for c in load_workbook(p)["Trafo 3 belitan"][1]]
    assert head3[head3.index("Vector group") + 1:][:12] == [
        "Vk0 HV-MV (%)", "Vk0 HV-LV (%)", "Vk0 MV-LV (%)", "Vkr0 HV-MV (%)", "Vkr0 HV-LV (%)", "Vkr0 MV-LV (%)",
        "Rn HV (ohm)", "Xn HV (ohm)", "Rn MV (ohm)", "Xn MV (ohm)", "Rn LV (ohm)", "Xn LV (ohm)",
    ]

    res = import_csv(export_csv(net, str(tmp_path / "csv"), "N"))
    assert res.errors == [] and res.net.to_dict() == net.to_dict()


def test_rn_negatif_ditolak_impor_excel(tmp_path):
    p = str(tmp_path / "neg.xlsx")
    _wb_with(
        {
            "Bus": [["Kode", "Nama", "Tegangan (kV)", "Tipe", "COD"], ["A", "A", 150, "Slack", 2020],
                    ["B", "B", 70, "PQ", 2020], ["C", "C", 20, "PQ", 2020]],
            "Trafo": [["Kode", "Nama", "Dari", "Ke", "COD", "Rn HV (ohm)", "Xn LV (ohm)"],
                      ["T1", "T", "A", "B", 2020, -1, 0]],
            "Trafo 3 belitan": [["Kode", "Nama", "Bus HV", "Bus MV", "Bus LV", "COD", "Xn MV (ohm)"],
                                ["T3", "T", "A", "B", "C", 2020, -1]],
        },
        p,
    )
    res = import_workbook(p)
    assert res.errors == []
    t, t3 = res.net.trafos[0], res.net.trafo3s[0]
    assert t.rn_hv is None and t.xn_lv == 0.0 and t3.xn_mv is None
    got = [(w.table, w.row, w.col) for w in res.warnings if "negatif" in w.msg]
    assert got == [("Trafo", 2, "Rn HV (ohm)"), ("Trafo 3 belitan", 2, "Xn MV (ohm)")]


def test_pemutus_bertahan_di_excel(tmp_path):
    net = init_model()
    b = net.bus("pnk")
    b.ib, b.ib_peak, b.t_open, b.ansi_rating = 25.0, 63.0, 0.05, "total"
    net.bus("sgk").ansi_rating = "sym"
    p = str(tmp_path / "pemutus.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.to_dict() == net.to_dict()
    got = res.net.bus("pnk")
    assert (got.ib_peak, got.t_open, got.ansi_rating) == (63.0, 0.05, "total")

    head = [c.value for c in load_workbook(p)["Bus"][1]]
    assert head[head.index("Kapasitas pemutus (kA)") + 1:][:3] == ["Rating puncak (kA)", "Waktu buka (s)", "Rating ANSI"]

    res = import_csv(export_csv(net, str(tmp_path / "csv"), "N"))
    assert res.errors == [] and res.net.to_dict() == net.to_dict()


def _bus_pemutus(tmp_path, *rows):
    p = str(tmp_path / "bus.xlsx")
    head = ["Kode", "Nama", "Tegangan (kV)", "Tipe", "COD", "Rating puncak (kA)", "Waktu buka (s)", "Rating ANSI"]
    _wb_with({"Bus": [head] + [list(r) for r in rows]}, p)
    return import_workbook(p)


def test_ansi_rating_tidak_dikenal_diabaikan(tmp_path):
    res = _bus_pemutus(
        tmp_path,
        ["A", "A", 150, "Slack", 2020, None, None, "abc"],
        ["B", "B", 150, "PQ", 2020, None, None, "Total"],  # huruf besar/kecil tidak dibedakan
    )
    assert res.errors == []
    assert [b.ansi_rating for b in res.net.buses] == [None, "total"]
    got = [(w.table, w.row, w.col) for w in res.warnings if "abc" in w.msg]
    assert got == [("Bus", 2, "Rating ANSI")]


def test_pemutus_negatif_ditolak_impor_excel(tmp_path):
    res = _bus_pemutus(tmp_path, ["A", "A", 150, "Slack", 2020, -63, -0.05, None], ["B", "B", 150, "PQ", 2020, 0, 0, None])
    assert res.errors == []
    a, b = res.net.buses
    assert a.ib_peak is None and a.t_open is None and b.ib_peak == 0.0 and b.t_open == 0.0
    got = [(w.table, w.row, w.col) for w in res.warnings if "negatif" in w.msg]
    assert got == [("Bus", 2, "Rating puncak (kA)"), ("Bus", 2, "Waktu buka (s)")]


def test_rating_ansi_menerima_label_panel(tmp_path):
    res = _bus_pemutus(
        tmp_path,
        ["A", "A", 150, "Slack", 2020, None, None, "Simetris"],
        ["B", "B", 150, "PQ", 2020, None, None, "TOTAL"],
        ["C", "C", 150, "PQ", 2020, None, None, "simetris"],
    )
    assert res.errors == [] and not [w for w in res.warnings if w.col == "Rating ANSI"]
    assert [b.ansi_rating for b in res.net.buses] == ["sym", "total", "sym"]


# ------------------------------------------------------------------ kolom hubung singkat pembangkit (tahap 3)
_SC_HEADERS = ["k arus hubung singkat", "Mode hubung singkat", "k_q grid code", "k2 urutan negatif", "X/R mesin"]
_GEN_HEADERS_LAMA = [
    "Kode", "Nama", "Jenis", "Bus", "Kapasitas (MW)", "COD", "Pensiun", "Daya pengenal (MVA)", 'X"d (pu)',
    'Sk" jaringan luar (MVA)', "P terjadwal (MW)", "Setpoint tegangan (pu)", "Q min (Mvar)", "Q maks (Mvar)",
    "Bobot slack",
]


def test_kolom_pembangkit_sc_bolak_balik(tmp_path):
    net = init_model()
    a, b = net.gens[0], net.gens[1]
    a.k_sc, a.sc_mode, a.k_q, a.k2, a.xr_g = 1.5, "gridcode", 3.0, 0.0, 80.0
    b.sc_mode = "iec"
    p = str(tmp_path / "sc.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.to_dict() == net.to_dict()
    head = [c.value for c in load_workbook(p)["Pembangkit"][1]]
    assert head[head.index("Bobot slack") + 1:][:5] == _SC_HEADERS

    res = import_csv(export_csv(net, str(tmp_path / "csv"), "N"))
    assert res.errors == [] and res.net.to_dict() == net.to_dict()


def test_kolom_pembangkit_sc_tidak_ditulis_bila_kosong(tmp_path):
    net = init_model()
    p = str(tmp_path / "lama.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    head = [c.value for c in load_workbook(p)["Pembangkit"][1]]
    assert head == _GEN_HEADERS_LAMA + ["Status (2030)"]
    path = next(f for f in export_csv(net, str(tmp_path / "csv"), "N") if f.endswith("_Pembangkit.csv"))
    with open(path, encoding="utf-8-sig") as f:
        assert next(csv.reader(f, delimiter=";")) == _GEN_HEADERS_LAMA


def _gen_sc(tmp_path, *rows):
    p = str(tmp_path / "gen.xlsx")
    head = ["Kode", "Nama", "Jenis", "Bus", "COD"] + _SC_HEADERS
    _wb_with(
        {
            "Bus": [["Kode", "Nama", "Tegangan (kV)", "Tipe", "COD"], ["A", "A", 150, "Slack", 2020]],
            "Pembangkit": [head] + [[f"G{i}", "G", "solar", "A", 2020, *r] for i, r in enumerate(rows, 1)],
        },
        p,
    )
    return import_workbook(p)


def test_mode_hubung_singkat_menerima_kunci_dan_teks(tmp_path):
    res = _gen_sc(
        tmp_path,
        [None, "Arus reaktif sesuai grid code"],
        [None, "GRIDCODE"],
        [None, "IEC 60909 sumber arus"],
        [None, "iec"],
    )
    assert res.errors == [] and not [w for w in res.warnings if w.col in _SC_HEADERS]
    assert [g.sc_mode for g in res.net.gens] == ["gridcode", "gridcode", "iec", "iec"]


def test_kolom_pembangkit_sc_tidak_sah(tmp_path):
    res = _gen_sc(
        tmp_path,
        [0, "abc", -1, -0.5, 0],
        [-1.2, None, None, None, -40],
        [1.3, None, 0, 0, 40],  # sah: k_q dan k2 boleh nol
    )
    assert res.errors == []
    a, b, c = res.net.gens
    assert (a.k_sc, a.sc_mode, a.k_q, a.k2, a.xr_g) == (None,) * 5
    assert (b.k_sc, b.xr_g) == (None, None)
    assert (c.k_sc, c.k_q, c.k2, c.xr_g) == (1.3, 0.0, 0.0, 40.0)
    got = sorted((w.row, w.col) for w in res.warnings if w.table == "Pembangkit" and w.col in _SC_HEADERS)
    assert got == sorted([(2, h) for h in _SC_HEADERS] + [(3, "k arus hubung singkat"), (3, "X/R mesin")])
    for w in res.warnings:
        if w.col in _SC_HEADERS:
            assert "Dikosongkan." in w.msg


# ---------------------------------------------------------------- profil deret waktu
_HARIAN = Profile(
    "P-1", "Beban pasar", "beban",
    day=([round(0.1 * (h % 7) + 1 / 3, 6) for h in range(24)], [1.5] + [0.25] * 23),  # di atas 1 disimpan apa adanya
    month=[1.0, 0.9, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.25, 1.0, 1e-7],
)
_JAMAN = Profile("P-2", "Surya atap", "pembangkit", hours=[round((h % 24) / 17, 6) for h in range(HOURS)])


def _net_profil():
    net = init_model()
    net.profiles = {p.id: p for p in (_HARIAN, _JAMAN)}
    net.load_prof = "P-1"
    net.loads[0].prof = "tip-rumah"
    next(g for g in net.gens if g.tp == "solar").prof = "P-2"
    return net


def test_profil_bolak_balik_excel(tmp_path):
    net = _net_profil()
    p = str(tmp_path / "profil.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    wb = load_workbook(p)
    ws = wb["Profil"]
    assert [c.value for c in ws[1]] == ["ID", "Nama", "Jenis", "Hari"] + [f"H{h:02d}" for h in range(24)]
    assert [(r[0].value, r[3].value) for r in ws.iter_rows(min_row=2)] == [
        ("P-1", "kerja"), ("P-1", "libur"), ("P-1", "bulan"), ("P-2", "8760")]
    ws = wb["Profil 8760"]
    assert [c.value for c in ws[1]] == ["Jam", "P-2"]
    assert ws.max_row == HOURS + 1 and ws["A2"].value == 0 and ws.cell(HOURS + 1, 1).value == HOURS - 1
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.profiles == net.profiles and res.net.load_prof == "P-1"
    assert res.net.to_dict() == net.to_dict()


def test_profil_bolak_balik_csv(tmp_path):
    net = _net_profil()
    paths = export_csv(net, str(tmp_path), "T")
    names = [os.path.basename(p) for p in paths]
    assert {"T_Profil.csv", "T_Profil8760.csv", "T_Model.csv"} <= set(names)
    assert "Profil beban bawaan;P-1" in (tmp_path / "T_Model.csv").read_text(encoding="utf-8-sig")
    res = import_csv(paths)
    assert res.errors == [] and res.warnings == []
    assert res.net.to_dict() == net.to_dict()


def test_load_prof_tipikal_tanpa_profil_model(tmp_path):
    net = init_model()
    net.load_prof = "tip-industri"
    p = str(tmp_path / "a.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    assert "Profil" not in load_workbook(p).sheetnames
    res = import_workbook(p)
    assert res.net.load_prof == "tip-industri" and res.net.profiles is None
    res = import_csv(export_csv(net, str(tmp_path / "csv"), "T"))
    assert res.warnings == [] and res.net.to_dict() == net.to_dict()


def _baris(pid, jenis="beban", hari="kerja", nilai=None):
    return [pid, f"Nama {pid}", jenis, hari] + (list(nilai) if nilai is not None else [0.5] * 24)


def _impor_profil(tmp_path, rows, jam=None):
    """Impor model contoh yang lembar Profil (dan Profil 8760) nya diisi `rows` (dan `jam`, dengan judul)."""
    p = str(tmp_path / "x.xlsx")
    export_workbook(init_model(), p, 2030, "Uji", "2030")
    wb = load_workbook(p)
    ws = wb.create_sheet("Profil")
    ws.append(["ID", "Nama", "Jenis", "Hari"] + [f"H{h:02d}" for h in range(24)])
    for r in rows:
        ws.append(r)
    if jam is not None:
        ws = wb.create_sheet("Profil 8760")
        for r in jam:
            ws.append(r)
    wb.save(p)
    res = import_workbook(p)
    assert res.errors == [] and len(res.net.buses) == len(init_model().buses)
    return res


@pytest.mark.parametrize("nilai", [-0.1, "abc", "nan", "inf", "-inf", None, True])
def test_profil_tidak_sah_nilai(tmp_path, nilai):
    bad = [0.5] * 24
    bad[5] = nilai
    res = _impor_profil(tmp_path, [_baris("A"), _baris("A", hari="libur", nilai=bad), _baris("B"),
                                   _baris("B", hari="libur")])
    assert list(res.net.profiles) == ["B"]
    assert [(w.table, w.row, w.col) for w in res.warnings] == [("Profil", 3, "H05")]


@pytest.mark.parametrize("rows, baris", [
    ([_baris("A")], 2),  # baris libur tidak ada
    ([_baris("A", nilai=[0.5] * 23), _baris("A", hari="libur")], 2),  # nilai kurang
    ([_baris("tip-pv", "pembangkit"), _baris("tip-pv", "pembangkit", "libur")], 2),
    ([_baris("A", "lain"), _baris("A", "lain", "libur")], 2),
    ([_baris("A", hari="minggu")], 2),
    ([_baris("A"), _baris("A", "pembangkit", "libur")], 3),  # jenis antarbaris berbeda
    ([_baris(None)], 2),
])
def test_profil_tidak_sah(tmp_path, rows, baris):
    res = _impor_profil(tmp_path, rows)
    assert res.net.profiles is None
    assert res.warnings and {w.table for w in res.warnings} == {"Profil"}
    assert baris in [w.row for w in res.warnings]


def test_profil_id_ganda_baris_pertama_dipakai(tmp_path):
    res = _impor_profil(tmp_path, [_baris("A"), _baris("A", hari="libur"), _baris("A", nilai=[0.9] * 24)])
    assert res.net.profiles["A"].day[0] == (0.5,) * 24
    assert [(w.table, w.row) for w in res.warnings] == [("Profil", 4)]


def _jam(ids, n=HOURS, **ganti):
    rows = [["Jam", *ids]] + [[h, *([0.5] * len(ids))] for h in range(n)]
    for k, v in ganti.items():
        rows[int(k[1:]) + 1][1] = v  # r<jam>=nilai kolom profil pertama
    return rows


@pytest.mark.parametrize("jam, table, row", [
    (_jam(["A"], n=100), "Profil 8760", 0),
    (_jam(["A"], r7=-1.0), "Profil 8760", 9),
    (_jam(["A"], r7="inf"), "Profil 8760", 9),
    (_jam(["A"], r7=None), "Profil 8760", 9),
    (_jam([]), "Profil", 2),  # tidak ada kolom untuk id yang dideklarasikan
    (None, "Profil", 2),  # lembar Profil 8760 tidak ada
])
def test_profil_8760_tidak_sah(tmp_path, jam, table, row):
    res = _impor_profil(tmp_path, [["A", "N", "beban", "8760"]], jam)
    assert res.net.profiles is None
    assert [(w.table, w.row) for w in res.warnings] == [(table, row)]


def test_profil_8760_kolom_tanpa_deklarasi_dan_ganda(tmp_path):
    res = _impor_profil(tmp_path, [["A", "N", "beban", "8760"]], _jam(["A", "Z", "A"]))
    assert list(res.net.profiles) == ["A"]
    assert [(w.table, w.row, w.col) for w in res.warnings] == [
        ("Profil 8760", 1, "Z"), ("Profil 8760", 1, "A")]


def test_profil_kolom_kurang(tmp_path):
    p = str(tmp_path / "x.xlsx")
    export_workbook(init_model(), p, 2030, "Uji", "2030")
    wb = load_workbook(p)
    wb.create_sheet("Profil").append(["ID", "Nama", "Jenis", "Hari"] + [f"H{h:02d}" for h in range(20)])
    wb.save(p)
    res = import_workbook(p)
    assert res.errors == [] and res.net.profiles is None
    assert [(w.table, w.row) for w in res.warnings] == [("Profil", 1)] and "H23" in res.warnings[0].msg


# Sidik isi berkas model contoh (export_workbook 2030 "Uji" "2030", export_csv "T") dari main fbf4021, dihitung
# dengan kode main itu sendiri. Sel "Diekspor" (waktu) dan "Aplikasi" (versi) pada lembar Info dikosongkan.
_SIDIK_XLSX = {
    "Info": "825303f7ebcb2772", "Bus": "c2811357303f88a5", "Saluran": "fe6ca371de51bd58",
    "Trafo": "83ab675e130b240d", "Pembangkit": "f235e53529be27e8", "Beban": "611de474d9f67125",
    "Shunt": "58ea7ce8e98bc184",
}
_SIDIK_CSV = {
    "T_Bus.csv": "cfa9a2103c62dd5d", "T_Saluran.csv": "55d5aa9014cd2c03", "T_Trafo.csv": "bc8a9f58ac53de63",
    "T_Pembangkit.csv": "e7526d6c23b6fd12", "T_Beban.csv": "4051ca65cbd8c3ee", "T_Shunt.csv": "0a3b244a9d942236",
}
_SIDIK_KAMUS = "0f00747994257c0f"


def _sidik(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


@pytest.mark.parametrize("profiles", [None, {}])
def test_berkas_tanpa_profil_sama(tmp_path, profiles):
    net = init_model()
    net.profiles = profiles
    assert _sidik(json.dumps(net.to_dict(), sort_keys=True, ensure_ascii=False).encode("utf-8")) == _SIDIK_KAMUS
    p = str(tmp_path / "a.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    sheets = {}
    for ws in load_workbook(p):
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        for r in rows:
            if r[0] in ("Diekspor", "Aplikasi"):
                r[1] = None
        sheets[ws.title] = _sidik(repr(rows).encode("utf-8"))
    assert list(sheets) == list(_SIDIK_XLSX) and sheets == _SIDIK_XLSX
    files = {os.path.basename(x): _sidik(open(x, "rb").read()) for x in export_csv(net, str(tmp_path / "csv"), "T")}
    assert list(files) == list(_SIDIK_CSV) and files == _SIDIK_CSV


_JUDUL_ASING = "judul kolom tidak cocok"


def _log_asing(tmp_path, n=720):
    p = tmp_path / "log.csv"
    p.write_text("Jam;Daya (MW)\n" + "".join(f"{h};1,5\n" for h in range(n)), encoding="utf-8")
    return str(p)


def test_csv_jam_asing_tidak_dianggap_profil_8760(tmp_path):
    net = _net_profil()
    paths = export_csv(net, str(tmp_path), "T")
    log = _log_asing(tmp_path)
    for urut in ([log, *paths], [*paths, log]):  # berkas Profil boleh dibaca sesudahnya
        res = import_csv(urut)
        assert [(e.table, _JUDUL_ASING in e.msg) for e in res.errors] == [("", True)]
        assert res.warnings == [] and res.net.to_dict() == net.to_dict()


def test_csv_jam_asing_tanpa_profil_8760(tmp_path):
    paths = export_csv(init_model(), str(tmp_path), "T")
    res = import_csv([_log_asing(tmp_path), *paths])
    assert len(res.errors) == 1 and _JUDUL_ASING in res.errors[0].msg
    assert res.warnings == [] and res.net.profiles is None


def test_profil_8760_tanpa_kolom_dikenal_tidak_membaca_baris(tmp_path):
    jam = [["Jam", "Z"]] + [["x", 1]] * 50
    res = _impor_profil(tmp_path, [["A", "N", "beban", "8760"]], jam)
    assert [(w.table, w.row, w.col) for w in res.warnings] == [("Profil 8760", 1, "Z"), ("Profil", 2, "")]


def test_profil_8760_peringatan_jam_dibatasi(tmp_path):
    res = _impor_profil(tmp_path, [["A", "N", "beban", "8760"]], _jam(["A"]) + [[0, 0.5]] * 500)
    assert list(res.net.profiles) == ["A"]
    assert len(res.warnings) == 11 and "490 baris lain" in res.warnings[-1].msg


# ------------------------------------------------------------------ BESS, mode Q, profil BESS (deret waktu tahap 3)
_T3_HEADERS = [
    "Energi (MWh)", "Efisiensi", "SOC min", "SOC maks", "SOC awal", "Strategi BESS", "Target puncak (MW)",
    "Cabang target", "Target lembah (MW)", "Mode Q", "Faktor daya", "Q(V) V1", "Q(V) V2", "Q(V) Qmaks",
]


def _net_tahap3():
    net = init_model()
    net.profiles = {
        "B-h": Profile("B-h", "jadwal harian", "bess", day=((-0.5,) * 24, (0.8,) * 24), month=(1.0,) * 12),
        "B-j": Profile("B-j", "jadwal setahun", "bess", hours=tuple(round((h % 14) / 10 - 0.5, 6) for h in range(HOURS))),
    }
    a, b = net.gens[0], net.gens[1]
    a.tp, a.bs_mode, a.prof = "bess", "jadwal", "B-h"
    a.e_mwh, a.eff, a.soc_min, a.soc_max, a.soc0 = 40.0, 0.85, 0.2, 0.8, 0.5
    a.ps_target, a.ps_branch, a.vf_target = 120.0, "line:L-01", 80.0
    b.tp, b.q_mode, b.pf_g, b.qv_v1, b.qv_v2, b.qv_q = "solar", "qv", -0.95, 0.96, 1.04, 0.4
    return net


def test_pulang_pergi_bess_dan_mode_q(tmp_path):
    net = _net_tahap3()
    p = str(tmp_path / "t3.xlsx")
    export_workbook(net, p, 2030, "Uji", "2030")
    wb = load_workbook(p)
    head = [c.value for c in wb["Pembangkit"][1]]
    assert head[head.index("Profil") + 1:-1] == _T3_HEADERS
    assert {r[2].value for r in wb["Profil"].iter_rows(min_row=2)} == {"BESS"}
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.profiles == net.profiles and res.net.to_dict() == net.to_dict()

    res = import_csv(export_csv(net, str(tmp_path / "csv"), "T"))
    assert res.errors == [] and res.warnings == []
    assert res.net.profiles == net.profiles and res.net.to_dict() == net.to_dict()


def test_tanpa_data_tahap3_tanpa_kolom_baru(tmp_path):
    p = str(tmp_path / "lama.xlsx")
    export_workbook(_net_profil(), p, 2030, "Uji", "2030")
    head = [c.value for c in load_workbook(p)["Pembangkit"][1]]
    assert not set(_T3_HEADERS) & set(head)


def test_profil_bess_negatif_sah_dan_dipotong(tmp_path):
    """Nilai di luar -1..1 diterima apa adanya saat baca berkas; pemotongan (TS06) terjadi saat dipakai."""
    res = _impor_profil(tmp_path, [
        _baris("A", "BESS", nilai=[-1.2] * 24), _baris("A", "BESS", "libur"),
        _baris("B", "beban", nilai=[-0.1] * 24), _baris("B", "beban", "libur"),
    ])
    assert list(res.net.profiles) == ["A"] and res.net.profiles["A"].kind == "bess"
    assert res.net.profiles["A"].day[0][0] == -1.2
    assert [(w.row, w.col) for w in res.warnings] == [(4, "H00")]
    res = _impor_profil(tmp_path, [["J", "J", "BESS", "8760"] + [None] * 24],
                        jam=[["Jam", "J"]] + [[h, -1.2] for h in range(HOURS)])
    assert res.warnings == [] and res.net.profiles["J"].hours[0] == -1.2


def _gen_t3(tmp_path, header, *values):
    p = str(tmp_path / "gen3.xlsx")
    _wb_with(
        {
            "Bus": [["Kode", "Nama", "Tegangan (kV)", "Tipe", "COD"], ["A", "A", 150, "Slack", 2020]],
            "Pembangkit": [["Kode", "Nama", "Jenis", "Bus", "COD"] + header]
            + [[f"G-{i}", "G", "BESS", "A", 2020, *r] for i, r in enumerate(values, 1)],
        },
        p,
    )
    return import_workbook(p)


def _peringatan_gen(res):
    assert res.errors == [] and not [w for w in res.warnings if "Baris dilewati" in w.msg]
    return [w for w in res.warnings if w.table == "Pembangkit"]


def test_excel_rentang_soc_dikosongkan(tmp_path):
    res = _gen_t3(tmp_path, ["SOC min", "SOC maks"], [0.9, 0.1], [0.2, 0.8])
    assert [(g.id, g.soc_min, g.soc_max) for g in res.net.gens] == [("G-1", None, None), ("G-2", 0.2, 0.8)]
    w = _peringatan_gen(res)
    assert [(i.row, i.col) for i in w] == [(2, "SOC min"), (2, "SOC maks")]
    assert all("G-1" in i.msg and "SOC" in i.msg and i.msg.endswith("Dikosongkan.") for i in w)


def test_excel_isian_salah_dikosongkan(tmp_path):
    res = _gen_t3(tmp_path, ["Efisiensi"], [1.5])
    assert [(g.id, g.eff) for g in res.net.gens] == [("G-1", None)]
    (w,) = _peringatan_gen(res)
    assert (w.level, w.table, w.row, w.col) == ("warning", "Pembangkit", 2, "Efisiensi")
    assert "Dikosongkan" in w.msg


def test_excel_beberapa_isian_salah(tmp_path):
    res = _gen_t3(tmp_path, ["Efisiensi", "SOC awal", "Mode Q"], [0, 2, "xyz"])
    (g,) = res.net.gens
    assert (g.eff, g.soc0, g.q_mode) == (None, None, None)
    w = _peringatan_gen(res)
    assert sorted(i.col for i in w) == ["Efisiensi", "Mode Q", "SOC awal"]
    assert all(i.level == "warning" and "Dikosongkan" in i.msg for i in w)


def test_mode_bess_dan_q_menerima_teks_panel(tmp_path):
    res = _gen_t3(tmp_path, ["Strategi BESS", "Mode Q"], ["Pangkas puncak", "Faktor daya"], ["JADWAL", "Q(V)"])
    assert res.errors == [] and [w for w in res.warnings if w.table == "Pembangkit"] == []
    assert [(g.bs_mode, g.q_mode) for g in res.net.gens] == [("pangkas", "pf"), ("jadwal", "qv")]

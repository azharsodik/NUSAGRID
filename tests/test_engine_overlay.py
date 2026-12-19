"""Hasil aliran daya per elemen (engine/overlay.py): label bus, saluran, trafo, lokasi peta, kolom hasil tabel, catatan
tabel, rincian pada panel properti, dan sidik model yang tidak peka tata letak.

Teks yang dibaca pengguna disusun di engine, bukan di Qt, sehingga bunyi, tanda status, arah aliran, dan angkanya
diuji tanpa layar. Angka acuan berasal dari model contoh tahun 2026 (hasil mesin sudah divalidasi terhadap pandapower).
"""
import dataclasses
from types import SimpleNamespace

import pytest
from engine_cases import mini

from nusagrid.core.model import Bus, Gen, Line, Load, in_service
from nusagrid.core.sample import init_model
from nusagrid.core.validate import Issue
from nusagrid.core.viewmodel import COLS, Col, Ctx, cell_text, cell_tone
from nusagrid.engine import PowerFlowOptions, run_power_flow
from nusagrid.engine.overlay import (
    DETAIL_KINDS,
    DETAIL_STALE_TEXT,
    MARK,
    RANK,
    RESULT_COLS,
    STALE_TEXT,
    TABLE_COLUMNS_TEXT,
    Detail,
    Overlay,
    Tag,
    _q_flow,
    table_cols,
    table_note,
    worst,
)
from nusagrid.engine.postprocess import electrical_dict, model_hash
from nusagrid.fmt import fm


@pytest.fixture(scope="module")
def net():
    return init_model()


@pytest.fixture(scope="module")
def res(net):
    return run_power_flow(net, 2026)


@pytest.fixture(scope="module")
def ov(res):
    return Overlay(res)


def partial_net():
    """Pulau (a, b, c) tidak konvergen karena beban 4000 MW; pulau (s, t) terhitung."""
    n = mini()
    n.loads[0].mw = 4000.0
    n.buses += [Bus("s", "GI S", 150, "Slack", 2000), Bus("t", "GI T", 150, "PQ", 2000)]
    n.lines.append(Line("L-2", "s", "t", 150, 10.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    n.gens.append(Gen("G-9", "PLTU S", "coal", 100.0, 2000, None, "s"))
    n.loads.append(Load("D-2", "Beban T", "t", 20.0, 0.95))
    return n


# ------------------------------------------------------------------ status dan tanda
def test_status_terparah_urut_ok_waspada_galat():
    assert RANK == {"ok": 0, "caution": 1, "alarm": 2}
    assert worst("ok", "caution") == "caution" and worst("caution", "alarm", "ok") == "alarm" and worst("ok", "ok") == "ok"
    assert worst("alarm") == "alarm" and worst() == "ok"
    assert worst("ok", "tidak dikenal") == "ok"  # nilai tak dikenal tidak pernah memperparah


def test_tag_nada_tanda_dan_label_menyertai_status():
    ok, ca, al = (Tag("1,010 pu", "1,010 pu", s, "") for s in ("ok", "caution", "alarm"))
    assert (ok.tone, ok.mark, ok.label) == ("", "", "1,010 pu")
    assert (ca.tone, ca.mark, ca.label) == ("ca", "▲ ", "▲ 1,010 pu")
    assert (al.tone, al.mark, al.label) == ("al", "✖ ", "✖ 1,010 pu")
    assert MARK == {"alarm": "✖ ", "caution": "▲ "}  # status tidak boleh bergantung pada warna saja


# ------------------------------------------------------------------ label bus
def test_label_bus_model_contoh_2026(net, ov):
    got = {b.id: (ov.bus(b.id).text, ov.bus(b.id).status) for b in net.buses}
    assert got == {
        "pnk": ("1,010 pu", "ok"), "sgk": ("1,010 pu", "ok"), "sg2": ("1,009 pu", "ok"), "smb": ("0,952 pu", "ok"),
        "ses": ("1,010 pu", "ok"), "se1": ("1,014 pu", "ok"), "sgg": ("1,010 pu", "ok"),  # R trafo tipikal 0,3 % (spec §18.2)
        "stg": ("0,904 pu", "caution"), "ktp": ("1,010 pu", "alarm"), "ptb": ("1,010 pu", "alarm"),
    }
    assert ov.bus("stg").label == "▲ 0,904 pu"


def test_bus_dengan_defisit_slack_galat_walau_tegangannya_wajar(res, ov):
    """PF08 pada KTP: tegangan 1,010 pu wajar menurut batas, tetapi bus berdiri sendiri tanpa cadangan pembangkit."""
    assert res.buses["ktp"].status == "ok"  # menurut batas tegangan
    assert ov.bus_status("ktp") == "alarm" and ov.bus("ktp").status == "alarm"  # menurut batas dan temuan
    assert ov.bus("ktp").label == "✖ 1,010 pu"
    assert "Galat: Defisit pembangkitan pada slack KTP" in ov.bus("ktp").tip


def test_tooltip_bus_memuat_nama_kode_tegangan_sudut_beban_dan_temuan(ov):
    assert ov.bus("stg").tip.split("\n") == [
        "GI Sintang, STG, 150 kV",
        "Tegangan 0,904 pu, 135,6 kV, sudut −14,8°",  # R trafo tipikal 0,3 % (spec §18.2)
        "Beban 68,2 MW, 29,1 Mvar",
        "Waspada: Tegangan STG rendah: 0,904 pu",
    ]
    tip = ov.bus("ktp").tip
    assert "Pembangkitan 98,5 MW, 53,5 Mvar" in tip and "Beban 98,5 MW, 68,8 Mvar" in tip


def test_bus_tak_dikenal_atau_tanpa_hasil_tidak_diberi_label(ov):
    assert ov.bus("zzz") is None and ov.bus_status("zzz") is None
    assert ov.branch("line", "L-99") is None and ov.branch_status("line", "L-99") is None


def test_bus_pada_pulau_yang_tidak_terhitung_ditulis_tanpa_hasil_dan_galat():
    res = run_power_flow(partial_net(), 2026)
    assert res.status == "partial" and sorted(res.unsolved_buses) == ["a", "b", "c"]
    o = Overlay(res)
    t = o.bus("a")
    assert (t.text, t.short, t.status, t.label) == ("tanpa hasil", "tanpa hasil", "alarm", "✖ tanpa hasil")
    assert t.tip.startswith("A: pulau tidak terhitung, bebannya tidak terlayani")
    assert o.bus_status("a") == "alarm" and o.branch("line", "L-1") is None
    ok = o.bus("s")  # pulau lain tetap terhitung dan tidak ikut galat
    assert ok.status == "ok" and ok.text.endswith(" pu") and o.bus_status("t") == "ok"


# ------------------------------------------------------------------ label lokasi pada peta
def test_lokasi_dengan_satu_bus_memakai_labelnya_tanpa_awalan(ov):
    t = ov.site(["stg"])
    assert (t.text, t.short, t.status) == ("0,904 pu", "0,904 pu", "caution")


def test_lokasi_dengan_dua_bus_menampilkan_bus_dengan_simpangan_terbesar_dan_awalan_kode(ov):
    assert ov.site(["sgk", "sg2"]).text == "SGK 1,010 pu"  # simpangan 0,010 melawan 0,009
    assert ov.site(["ses", "se1"]).text == "SE1 1,014 pu"  # simpangan 0,014 melawan 0,010; R trafo tipikal 0,3 % (spec §18.2)
    tip = ov.site(["ses", "se1"]).tip
    assert tip.count("\n\n") == 1 and tip.startswith("Titik interkoneksi Sesco, SES") and "Sesco 150 kV, SE1" in tip


def test_lokasi_memilih_status_terparah_sebelum_simpangan_tegangan(ov):
    t = ov.site(["pnk", "stg"])  # STG waspada walau simpangan PNK lebih kecil
    assert (t.text, t.status) == ("STG 0,904 pu", "caution")
    t = ov.site(["stg", "ktp"])  # KTP galat (PF08) mengalahkan STG waspada
    assert (t.text, t.status) == ("KTP 1,010 pu", "alarm")


def test_lokasi_tanpa_bus_berhasil_tidak_diberi_label(ov):
    assert ov.site([]) is None and ov.site(["zzz"]) is None


# ------------------------------------------------------------------ label saluran dan trafo
def test_label_saluran_dan_trafo_model_contoh_2026(net, ov):
    got = {x.id: (ov.branch("line", x.id).text, ov.branch("line", x.id).short) for x in net.lines if ov.branch("line", x.id)}
    assert got == {
        "L-01": ("80 MW · 32 %", "32 %"), "L-02": ("47 MW · 33 %", "33 %"), "L-03": ("37 MW · 14 %", "14 %"),  # R trafo tipikal 0,3 % (spec §18.2)
        "L-04": ("72 MW · 44 %", "44 %"), "L-07": ("53 MW · 11 %", "11 %"), "L-08": ("116 MW · 53 %", "53 %"),
    }
    assert [(ov.branch("trafo", t.id).text, ov.branch("trafo", t.id).short) for t in net.trafos] == [
        ("53 MW · 11 %", "11 %"), ("116 MW · 47 %", "47 %")
    ]


def test_saluran_rencana_tidak_mendapat_label_hasil(net, ov):
    for ident in ("L-05", "L-06"):  # COD 2032 dan 2030: belum beroperasi pada 2026
        assert ov.branch("line", ident) is None and ov.branch_status("line", ident) is None


def test_arah_aliran_mengikuti_ujung_pengirim(res, ov):
    for key, br in res.branches.items():
        kind, ident = key.split(":")
        tag = ov.branch(kind, ident)
        assert tag.forward == (br.p_from_mw >= br.p_to_mw), key
        # jumlah injeksi kedua ujung adalah rugi: daya yang dilabeli adalah ujung pengirim, bukan penerima
        assert br.p_from_mw + br.p_to_mw == pytest.approx(br.loss_mw, abs=1e-6), key
    assert ov.branch("line", "L-08").forward is True  # SE1 ke SGG
    assert ov.branch("line", "L-01").forward is False  # SGK ke PNK, berlawanan dengan urutan a-b


def test_tooltip_saluran_memuat_arah_rugi_dan_pembebanan(ov):
    assert ov.branch("line", "L-08").tip.split("\n") == [
        "L-08, SE1–SGG",
        "Aliran 116 MW, dari SE1 ke SGG",
        "Reaktif 14,7 Mvar, dari SGG ke SE1",  # tanda negatif di ujung kirim: reaktif berlawanan arah dengan aktif
        "Rugi 10,13 MW, 33,80 Mvar",  # R trafo tipikal 0,3 % (spec §18.2)
        "Pembebanan 53,1 % dari 220 MVA (arus puncak 116,9 MVA)",
    ]
    assert "dari SGK ke PNK" in ov.branch("line", "L-01").tip  # arah dibalik karena aliran mundur


def test_arah_reaktif_ditulis_sendiri_dan_searah_aktif_bila_nilainya_bulat_ke_nol():
    def br(p_from, p_to, q_from, q_to):
        return SimpleNamespace(a="x", b="y", p_from_mw=p_from, p_to_mw=p_to, q_from_mvar=q_from, q_to_mvar=q_to)

    assert _q_flow(br(50, -48, 12.0, -3.0)) == (12.0, "x", "y")  # reaktif keluar dari x, searah aktif
    assert _q_flow(br(50, -48, -12.0, 20.0)) == (12.0, "y", "x")  # reaktif masuk ke x: berlawanan
    assert _q_flow(br(-48, 50, 5.0, -12.0)) == (12.0, "x", "y")  # ujung kirim aktif adalah y; -12 di y berarti dari x
    assert _q_flow(br(-48, 50, 5.0, 12.0)) == (12.0, "y", "x")
    assert _q_flow(br(50, -48, -0.04, 1.0)) == (0.04, "x", "y")  # 0,0 Mvar pada satu desimal: tidak diberi arah sebaliknya
    assert _q_flow(br(50, -48, -0.06, 1.0)) == (0.06, "y", "x")
    assert _q_flow(br(50, -48, -0.05, 1.0))[1:] == ("x", "y")  # tepat di batas: kebalikan baru berlaku di bawah -0,05


def test_saluran_tanpa_rating_hanya_menulis_aliran():
    n = mini()
    n.buses, n.trafos, n.gens, n.caps = n.buses[:2], [], n.gens[:1], []
    n.lines[0].rate = None
    res = run_power_flow(n, 2026)
    t = Overlay(res).branch("line", "L-1")
    assert " · " not in t.text and t.text == t.short and t.text.endswith(" MW")
    assert t.status == "ok" and "rating belum diisi" in t.tip


def test_status_cabang_adalah_terparah_antara_batas_dan_temuan():
    n = mini()
    n.lines[0].rate = 40.0  # beban 60 MW melampaui rating
    res = run_power_flow(n, 2026)
    t = Overlay(res).branch("line", "L-1")
    assert res.branches["line:L-1"].loading_pct > 100 and t.status == "alarm" and t.label.startswith("✖ ")


def test_temuan_info_hanya_menjadi_catatan_dan_tidak_mewarnai(res):
    info = Issue("info", "PF99", "Catatan saja", "", "bus", "pnk")
    caution = Issue("caution", "PF10", "Waspada satu", "", "bus", "sgk")
    alarm = Issue("alarm", "PF08", "Galat satu", "", "bus", "sgk")
    o = Overlay(dataclasses.replace(res, issues=[info, caution, alarm]))
    assert o.level("bus", "pnk") == "ok" and o.bus_status("pnk") == "ok"
    assert o.notes[("bus", "pnk")] == ["Info: Catatan saja"] and "Info: Catatan saja" in o.bus("pnk").tip
    assert o.level("bus", "sgk") == "alarm"  # galat mengalahkan waspada pada elemen yang sama
    assert o.notes[("bus", "sgk")] == ["Waspada: Waspada satu", "Galat: Galat satu"]


def test_temuan_terparah_menang_berapa_pun_urutannya_dan_temuan_waspada_menandai_elemen(res):
    alarm_dulu = Issue("alarm", "PF08", "Galat dulu", "", "bus", "sgk")
    waspada_kemudian = Issue("caution", "PF10", "Waspada kemudian", "", "bus", "sgk")
    waspada_saja = Issue("caution", "PF10", "Waspada saja", "", "bus", "pnk")
    o = Overlay(dataclasses.replace(res, issues=[alarm_dulu, waspada_kemudian, waspada_saja]))
    assert o.level("bus", "sgk") == "alarm"  # temuan yang lebih ringan sesudahnya tidak menurunkan tingkat
    assert o.level("bus", "pnk") == "caution" and o.bus_status("pnk") == "caution"  # tegangan wajar, temuan waspada tetap menandai
    t = o.bus("pnk")
    assert (t.status, t.tone, t.label) == ("caution", "ca", "▲ 1,010 pu")


def test_temuan_pada_cabang_menaikkan_status_label_tetapi_tidak_sel_tabel(net, res):
    assert res.branches["line:L-01"].status == "ok" and res.branches["trafo:T-01"].status == "ok"
    galat = Issue("alarm", "PF90", "Galat pada saluran", "", "line", "L-01")
    waspada = Issue("caution", "PF91", "Waspada pada trafo", "", "trafo", "T-01")
    o = Overlay(dataclasses.replace(res, issues=[galat, waspada]))
    assert o.branch_status("line", "L-01") == "alarm" and o.branch("line", "L-01").label.startswith("✖ ")
    assert o.branch_status("trafo", "T-01") == "caution" and o.branch("trafo", "T-01").tone == "ca"
    assert "Galat: Galat pada saluran" in o.branch("line", "L-01").tip
    assert o.branch_status("line", "L-08") == res.branches["line:L-08"].status  # saluran lain tidak terpengaruh
    r = {i.id: cell_tone(next(c for c in table_cols("line", COLS["line"], o) if c.key == "r_ld"), i, Ctx(net, 2026, {}, o)) for i in net.lines}
    assert r["L-01"] == "ok"  # sel tabel hanya menurut batas pembebanannya sendiri


def test_aliran_di_bawah_sepuluh_megawatt_ditulis_satu_desimal_dan_selebihnya_bulat(res):
    def tag(p_from, p_to):
        br = dataclasses.replace(res.branches["line:L-03"], p_from_mw=p_from, p_to_mw=p_to, loading_pct=None)
        return Overlay(dataclasses.replace(res, branches={**res.branches, "line:L-03": br})).branch("line", "L-03")

    assert tag(4.56, -4.5).text == "4,6 MW" and tag(-4.5, 4.56).text == "4,6 MW"  # ujung pengirim, besar tanpa tanda
    assert tag(9.4, -9.3).text == "9,4 MW"
    assert tag(10.0, -9.9).text == "10 MW" and tag(116.1, -110.0).text == "116 MW"
    assert "Aliran 4,6 MW" in tag(4.56, -4.5).tip


# ------------------------------------------------------------------ kolom hasil pada tabel
def rows(kind, coll, net, ov):
    ctx = Ctx(net, 2026, {}, ov)
    out = {}
    for e in coll:
        out[e.id] = {c.key: (cell_text(kind, c, e, ctx), cell_tone(c, e, ctx), c.sort(e, ctx)) for c in table_cols(kind, COLS[kind], ov) if c.key.startswith("r_")}
    return out


def test_kolom_hasil_bus_teks_nada_dan_kunci_urut(net, ov):
    r = rows("bus", net.buses, net, ov)
    assert r["stg"]["r_vm"][:2] == ("▲ 0,904", "caution") and r["stg"]["r_va"][:2] == ("−14,8", "ok")  # R trafo tipikal 0,3 % (spec §18.2)
    assert r["smb"]["r_vm"][:2] == ("0,952", "ok") and r["pnk"]["r_va"][:2] == ("0,0", "ok")
    assert r["stg"]["r_vm"][2] == pytest.approx(0.90378, abs=1e-5)  # urut menurut angka, bukan menurut teks bertanda


def test_sel_tegangan_hanya_ditandai_menurut_batas_nilainya_sendiri(net, ov):
    """KTP galat di kanvas (PF08), tetapi sel tegangannya 1,010 pu wajar: sel tidak ikut ditandai."""
    r = rows("bus", net.buses, net, ov)
    assert ov.bus_status("ktp") == "alarm"
    assert r["ktp"]["r_vm"][:2] == ("1,010", "ok")


def test_kolom_hasil_saluran_arah_aliran_dan_pembebanan(net, ov):
    r = rows("line", net.lines, net, ov)
    assert r["L-08"]["r_p"][:2] == ("→ 115,9", "ok") and r["L-08"]["r_ld"][:2] == ("53,1", "ok")  # R trafo tipikal 0,3 % (spec §18.2)
    assert r["L-01"]["r_p"][0] == "← 80,5"  # aliran mundur ditulis dengan panah kiri
    assert r["L-01"]["r_p"][2] == pytest.approx(80.49, abs=0.01)  # urut menurut besar aliran tanpa tanda; R trafo tipikal 0,3 % (spec §18.2)
    for ident in ("L-05", "L-06"):
        assert r[ident] == {"r_p": ("–", "ok", None), "r_ld": ("–", "ok", None)}


def test_kolom_hasil_trafo_dan_pembangkit(net, ov):
    t = rows("trafo", net.trafos, net, ov)
    assert t["T-01"]["r_p"][0] == "→ 53,2" and t["T-02"]["r_ld"][0] == "46,7"  # R trafo tipikal 0,3 % (spec §18.2)
    g = rows("gen", net.gens, net, ov)
    assert g["G-09"]["r_p"][0] == "169,5" and g["G-09"]["r_q"][0] == "−11,4"  # R trafo tipikal 0,3 % (spec §18.2); Mvar negatif memakai minus tipografis
    assert g["G-10"] == {"r_p": ("–", "ok", None), "r_q": ("–", "ok", None)}  # belum beroperasi pada 2026


def test_pembebanan_berlebih_menandai_sel_saluran():
    n = mini()
    n.lines[0].rate = 40.0
    n.buses, n.trafos = n.buses[:2], []
    n.gens, n.caps = n.gens[:1], []
    o = Overlay(run_power_flow(n, 2026))
    r = rows("line", n.lines, n, o)
    assert r["L-1"]["r_ld"][0].startswith("✖ ") and r["L-1"]["r_ld"][1] == "alarm"


def test_kolom_hasil_disisipkan_sebelum_kolom_status_dan_hanya_bila_hasil_sah(ov):
    for kind in ("bus", "line", "trafo", "gen"):
        base = COLS[kind]
        cols = table_cols(kind, base, ov)
        assert cols[-1] is base[-1] and cols[-1].key == "st"
        assert cols[: len(base) - 1] == base[:-1]
        assert cols[len(base) - 1 : -1] == RESULT_COLS[kind]
        assert all(c.key.startswith("r_") and c.t == "n" and c.width for c in RESULT_COLS[kind])
        assert table_cols(kind, base, None) is base  # tanpa hasil sah tabel tidak berubah
    for kind in ("load", "cap"):
        assert table_cols(kind, COLS[kind], ov) is COLS[kind]  # beban dan kapasitor tidak punya hasil per elemen


def test_kolom_hasil_tidak_dapat_disunting_dan_kuncinya_unik(ov):
    for kind in ("bus", "line", "trafo", "gen"):
        cols = table_cols(kind, COLS[kind], ov)
        keys = [c.key for c in cols]
        assert len(keys) == len(set(keys)), f"kunci kolom ganda pada tabel {kind}"
        assert not any(c.t in ("in", "inn") for c in cols if c.key.startswith("r_"))


def test_sel_tanpa_nada_dianggap_ok_dan_ctx_tanpa_hasil_menghasilkan_strip(net):
    plain = Col("x", "X", 50, "n")
    assert cell_tone(plain, None, Ctx(net, 2026)) == "ok"
    assert Ctx(net, 2026).res is None
    ctx = Ctx(net, 2026)  # tanpa hasil: kolom hasil yang dipaksa tetap aman dan menulis strip
    for kind, coll in (("bus", net.buses), ("line", net.lines), ("trafo", net.trafos), ("gen", net.gens)):
        for c in RESULT_COLS[kind]:
            assert cell_text(kind, c, coll[0], ctx) == "–" and c.sort(coll[0], ctx) is None


def test_catatan_tabel_menurut_keadaan_hasil():
    assert table_note("fresh", 0.8, "bus") == "Kolom V dan Sudut berasal dari hasil aliran daya beban 80 % dan tidak dapat disunting."
    assert table_note("fresh", 1.0, "line") == "Kolom P dan Muat berasal dari hasil aliran daya beban 100 % dan tidak dapat disunting."
    assert table_note("fresh", 0.6, "gen").startswith("Kolom P dan Q berasal dari hasil aliran daya beban 60 %")
    assert table_note("stale", 1.0, "bus") == "Kolom hasil aliran daya disembunyikan karena hasilnya usang. Tekan F5 untuk menghitung ulang."
    assert table_note("none", 1.0, "bus") == ""
    assert table_note("fresh", 1.0, "load") == table_note("stale", 1.0, "cap") == ""  # tabel tanpa kolom hasil tidak diberi catatan
    assert set(TABLE_COLUMNS_TEXT) == set(RESULT_COLS)


def test_teks_usang_menyebut_label_hasil_disembunyikan():
    assert STALE_TEXT == "Hasil aliran daya usang, label hasil disembunyikan."


# ------------------------------------------------------------------ rincian pada panel properti
def num(text: str) -> float:
    """Angka dari teks berformat Indonesia ('1.234,5', '−14,7')."""
    return float(text.replace(".", "").replace(",", ".").replace("\u2212", "-"))


def test_rincian_hanya_untuk_jenis_yang_punya_hasil(net, ov):
    assert DETAIL_KINDS == ("bus", "line", "trafo", "trafo3", "gen")  # trafo tiga belitan: tahap 4
    assert ov.detail("load", net.loads[0]) is None and ov.detail("cap", net.caps[0]) is None
    for kind, items in (("bus", net.buses), ("line", net.lines), ("trafo", net.trafos), ("gen", net.gens)):
        assert all(isinstance(ov.detail(kind, e), Detail) for e in items)


def test_rincian_bus_waspada_model_contoh_2026(net, ov):
    d = ov.detail("bus", net.bus_map()["stg"])
    assert d.note == "Varian 2026, beban 100 %." and d.banner is None
    assert d.cards == (
        ("Tegangan", "0,904", "pu", "caution", "Waspada", "135,6 kV"),
        ("Sudut", "\u221214,8", "°", "", "", "terhadap bus slack"),  # R trafo tipikal 0,3 % (spec §18.2)
    )
    assert d.rows == (
        ("Tipe dipakai perhitungan", "PQ", ""),
        ("Pulau jaringan", "1 dari 3", ""),
        ("Beban", "68,2", "MW"),
        ("Beban reaktif", "29,1", "Mvar"),
    )
    assert [i.rule for i in d.findings] == ["PF10"]


def test_rincian_bus_slack_memuat_pembangkitan_dan_beban_serta_sudut_nol(net, res, ov):
    d = ov.detail("bus", net.bus_map()["pnk"])
    assert d.cards[1][:3] == ("Sudut", "0,0", "°") and ("Tipe dipakai perhitungan", "Slack", "") in d.rows
    labels = [r[0] for r in d.rows]
    assert labels == ["Tipe dipakai perhitungan", "Pulau jaringan", "Pembangkitan", "Pembangkitan reaktif", "Beban", "Beban reaktif"]
    b = res.buses["pnk"]
    assert d.rows[2:] == (
        ("Pembangkitan", fm(b.p_gen_mw, 1), "MW"),
        ("Pembangkitan reaktif", fm(b.q_gen_mvar, 1), "Mvar"),
        ("Beban", fm(b.p_load_mw, 1), "MW"),
        ("Beban reaktif", fm(b.q_load_mvar, 1), "Mvar"),
    )
    assert len({b.p_gen_mw, b.q_gen_mvar, b.p_load_mw, b.q_load_mvar}) == 4  # keempat angka berbeda, tertukar pasti terlihat
    assert d.findings == ()  # bus tanpa temuan tidak memiliki bagian temuan


def test_kartu_tegangan_menilai_nilainya_sendiri_dan_temuan_dipisah(net, ov):
    """KTP: 1,010 pu wajar (kartu normal), sedangkan defisit slack (PF08) tampil sebagai temuan galat."""
    d = ov.detail("bus", net.bus_map()["ktp"])
    assert d.cards[0][3:5] == ("ok", "Normal") and ov.bus_status("ktp") == "alarm"
    assert [(i.rule, i.sev) for i in d.findings] == [("PF08", "alarm")]


def test_baris_pulau_hanya_muncul_pada_jaringan_berpulau_banyak(net, ov):
    assert ("Pulau jaringan", "2 dari 3", "") in ov.detail("bus", net.bus_map()["ktp"]).rows
    n = mini()
    res1 = run_power_flow(n, 2026)
    assert len(res1.islands) == 1
    assert all(r[0] != "Pulau jaringan" for r in Overlay(res1).detail("bus", n.buses[0]).rows)


def test_baris_bus_tanpa_pembangkit_atau_beban_dilewati():
    n = mini()
    n.buses.append(Bus("t", "GI T", 150, "PQ", 2000))
    n.lines.append(Line("L-2", "b", "t", 150, 10.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    o = Overlay(run_power_flow(n, 2026))
    labels = [r[0] for r in o.detail("bus", n.buses[-1]).rows]
    assert labels == ["Tipe dipakai perhitungan"]  # tanpa pembangkitan dan beban: tidak ada baris nol


def test_bus_dengan_hanya_daya_reaktif_tetap_memuat_barisnya_dan_tooltipnya(net, res):
    q_only = dataclasses.replace(res.buses["pnk"], p_gen_mw=0.0, q_gen_mvar=4.2, p_load_mw=0.0, q_load_mvar=1.5)
    o = Overlay(dataclasses.replace(res, buses={**res.buses, "pnk": q_only}))
    rows = {r[0]: r[1:] for r in o.detail("bus", net.bus_map()["pnk"]).rows}
    assert {"Pembangkitan", "Pembangkitan reaktif", "Beban", "Beban reaktif"} <= set(rows)
    assert rows["Pembangkitan"] == ("0,0", "MW") and rows["Pembangkitan reaktif"] == ("4,2", "Mvar")
    assert rows["Beban"] == ("0,0", "MW") and rows["Beban reaktif"] == ("1,5", "Mvar")
    tip = o.bus("pnk").tip
    assert "Pembangkitan 0,0 MW, 4,2 Mvar" in tip and "Beban 0,0 MW, 1,5 Mvar" in tip


def test_rincian_saluran_angka_sama_dengan_label_dan_tabel(net, res, ov):
    d = ov.detail("line", next(x for x in net.lines if x.id == "L-08"))
    br = res.branches["line:L-08"]
    assert d.cards == (
        ("Aliran daya aktif", "115,9", "MW", "", "", "dari SE1 ke SGG"),  # R trafo tipikal 0,3 % (spec §18.2)
        ("Pembebanan", "53,1", "%", "ok", "Normal", "dari 220 MVA"),
    )
    assert d.rows == (
        ("Daya reaktif, SGG ke SE1", "14,7", "Mvar"),
        ("Daya aktif, ujung terima", "105,8", "MW"),
        ("Rugi aktif", "10,13", "MW"),
        ("Rugi reaktif", "33,80", "Mvar"),
        ("Daya semu puncak", "116,9", "MVA"),
    )
    sent, got = num(d.cards[0][1]), num(d.rows[1][1])
    assert sent - got == pytest.approx(br.loss_mw, abs=0.11)  # yang dikirim dikurangi yang diterima adalah rugi
    assert d.cards[1][1] == fm(br.loading_pct, 1) and ov.branch("line", "L-08").text == "116 MW · 53 %"


def test_rincian_arah_aktif_mengikuti_ujung_pengirim_bila_aliran_mundur(net, ov):
    d = ov.detail("line", next(x for x in net.lines if x.id == "L-01"))
    assert d.cards[0][5] == "dari SGK ke PNK"  # tersimpan PNK ke SGK, tetapi dayanya dikirim dari SGK
    assert d.rows[0][0] == "Daya reaktif, PNK ke SGK"  # reaktif justru berlawanan arah dengan aktif


def test_rincian_trafo_model_contoh_2026(net, ov):
    d = ov.detail("trafo", next(x for x in net.trafos if x.id == "T-01"))
    assert d.cards[0] == ("Aliran daya aktif", "53,2", "MW", "", "", "dari SG2 ke SGK")
    assert d.cards[1] == ("Pembebanan", "10,7", "%", "ok", "Normal", "dari 500 MVA")
    assert [r[0] for r in d.rows][1:] == ["Daya aktif, ujung terima", "Rugi aktif", "Rugi reaktif", "Daya semu puncak"]


def test_rincian_saluran_tanpa_rating_tidak_menilai_pembebanan():
    n = mini()
    n.buses, n.trafos, n.gens, n.caps = n.buses[:2], [], n.gens[:1], []
    n.lines[0].rate = None
    d = Overlay(run_power_flow(n, 2026)).detail("line", n.lines[0])
    assert d.cards[1] == ("Pembebanan", "–", "%", "offline", "Tanpa rating", "Isi rating untuk menilai pembebanan")


def test_kartu_pembebanan_berlebih_berstatus_galat_dan_temuannya_ikut():
    n = mini()
    n.lines[0].rate = 40.0
    d = Overlay(run_power_flow(n, 2026)).detail("line", n.lines[0])
    assert d.cards[1][3:5] == ("alarm", "Galat") and num(d.cards[1][1]) > 100
    assert {i.sev for i in d.findings} == {"alarm"} and d.findings


def test_rincian_pembangkit_pada_bus_slack_dan_bukan_slack(net, res, ov):
    slack = next(g for g in net.gens if res.gens.get(g.id) and res.gens[g.id].slack)
    d = ov.detail("gen", slack)
    rs = res.gens[slack.id]
    assert d.cards[0][5] == "pada bus slack, mengikuti kebutuhan pulau" and d.cards[1][5] == f"pada bus {slack.bus.upper()}"
    assert d.cards[0][:3] == ("Daya aktif", fm(rs.p_mw, 1), "MW") and d.cards[1][:3] == ("Daya reaktif", fm(rs.q_mvar, 1), "Mvar")
    other = next(g for g in net.gens if res.gens.get(g.id) and not res.gens[g.id].slack)
    r = res.gens[other.id]
    d = ov.detail("gen", other)
    assert d.cards[0] == ("Daya aktif", fm(r.p_mw, 1), "MW", "", "", f"dari kapasitas {fm(r.cap_mw, 0)} MW")
    assert d.cards[1] == ("Daya reaktif", fm(r.q_mvar, 1), "Mvar", "", "", f"pada bus {other.bus.upper()}")
    assert fm(r.p_mw, 1) != fm(r.q_mvar, 1) and fm(rs.p_mw, 1) != fm(rs.q_mvar, 1)  # tertukar pasti terlihat
    assert d.rows[0] == ("Faktor muat", fm(r.p_mw / r.cap_mw * 100, 0), "%")
    assert d.rows[-1] == ("Daya tersedia", fm(r.avail_mw, 1), "MW")


def test_pembangkit_tanpa_kapasitas_tidak_menulis_faktor_muat(net, res):
    g = next(iter(res.gens.values()))
    zero = dataclasses.replace(res, gens={**res.gens, g.id: dataclasses.replace(g, cap_mw=0.0, avail_mw=0.0)})
    d = Overlay(zero).detail("gen", next(x for x in net.gens if x.id == g.id))
    assert [r[0] for r in d.rows] == ["Daya tersedia"]


# ---- elemen tanpa hasil
def test_elemen_rencana_dan_pensiun_mendapat_spanduk_dan_tanpa_angka(net, ov):
    plan = next(g for g in net.gens if g.cod > 2026)
    d = ov.detail("gen", plan)
    assert d.banner == ("offline", f"Pembangkit ini baru beroperasi pada {plan.cod}, jadi belum dihitung pada varian 2026.")
    assert d.cards == () and d.rows == ()
    o = Overlay(run_power_flow(init_model(), 2045))
    old = next(g for g in net.gens if g.ret is not None and g.ret <= 2045)
    assert o.detail("gen", old).banner == ("offline", f"Pembangkit ini pensiun pada {old.ret}, jadi tidak dihitung pada varian 2045.")


def test_bus_rencana_dan_saluran_rencana_tidak_diberi_angka(net, ov):
    n = mini()
    n.buses.append(Bus("t", "GI T", 150, "PQ", 2030))  # bus yang baru beroperasi 2030, tanpa sambungan
    planned_bus = n.buses[-1]
    d = Overlay(run_power_flow(n, 2026)).detail("bus", planned_bus)
    assert d.banner == ("offline", "Bus ini baru beroperasi pada 2030, jadi belum dihitung pada varian 2026.") and (d.cards, d.rows) == ((), ())
    planned_line = next(x for x in net.lines if x.cod > 2026)
    d = ov.detail("line", planned_line)
    assert d.banner == ("offline", f"Saluran ini baru beroperasi pada {planned_line.cod}, jadi belum dihitung pada varian 2026.")
    assert (d.cards, d.rows) == ((), ())


def test_elemen_pada_pulau_yang_tidak_terhitung_mendapat_spanduk_galat():
    n = partial_net()
    o = Overlay(run_power_flow(n, 2026))
    bus = o.detail("bus", n.buses[0])
    assert bus.banner == ("alarm", "Bus ini berada pada pulau jaringan yang tidak terhitung, sehingga tidak ada hasil. Beban pada pulau itu tidak terlayani.")
    assert (bus.cards, bus.rows) == ((), ())
    line = o.detail("line", n.lines[0])
    assert line.banner == ("alarm", "Saluran ini berada pada pulau jaringan yang tidak terhitung, sehingga tidak ada hasil.")
    gen = o.detail("gen", n.gens[0])
    assert gen.banner[0] == "alarm" and gen.banner[1].startswith("Pembangkit ini berada pada pulau")
    ok = o.detail("bus", next(b for b in n.buses if b.id == "s"))  # pulau yang terhitung tidak ikut
    assert ok.banner is None and ok.cards
    assert [i.rule for i in o.detail("bus", n.buses[1]).findings] == ["PF07"]  # temuan tidak konvergen melekat pada bus b
    assert bus.findings == ()  # bus a pada pulau yang sama tidak memilikinya


def test_hasil_diblokir_menjadi_spanduk_galat_untuk_semua_elemen():
    n = mini()
    n.lines[0].r = n.lines[0].x = 0.0  # data belum lengkap
    res = run_power_flow(n, 2026)
    assert res.status == "blocked"
    o = Overlay(res)
    for kind, e in (("bus", n.buses[0]), ("line", n.lines[0]), ("trafo", n.trafos[0]), ("gen", n.gens[0])):
        d = o.detail(kind, e)
        assert d.banner == ("alarm", "Perhitungan tidak dijalankan karena data model belum lengkap. Lihat temuan pada tab Aliran daya.")
        assert (d.cards, d.rows) == ((), ())
    assert [i.rule for i in o.detail("line", n.lines[0]).findings] == ["PF01"]  # penyebabnya ikut pada elemen tanpa hasil
    assert o.detail("bus", n.buses[0]).findings == ()


def test_elemen_beroperasi_tanpa_hasil_dan_bukan_di_pulau_gagal_mendapat_spanduk_waspada(net, res):
    gone = dataclasses.replace(res, gens={k: v for k, v in res.gens.items() if k != "G-01"})
    d = Overlay(gone).detail("gen", next(g for g in net.gens if g.id == "G-01"))
    assert d.banner == ("caution", "Pembangkit ini tidak termasuk dalam perhitungan. Periksa temuan pada tab Validasi.")


def test_elemen_tanpa_tahun_operasi_tidak_membuat_rincian_gagal(net, res):
    ghost = SimpleNamespace(id="X-1", cod=None, ret=None, a="zzz", b="yyy", bus="zzz", nm="Hantu")
    for kind in ("bus", "line", "trafo", "gen"):
        d = Overlay(res).detail(kind, ghost)
        assert d.banner[0] == "caution" and (d.cards, d.rows, d.findings) == ((), (), ())


def test_batas_tahun_beroperasi_dan_pensiun_sama_dengan_definisi_in_service(res):
    """Mulai beroperasi pada tahun varian berarti sudah beroperasi; pensiun pada tahun varian berarti sudah keluar."""
    year = res.year
    o = Overlay(res)

    def ghost(cod, ret):  # tanpa hasil dan bukan di pulau gagal, sehingga hanya tahunnya yang menentukan
        return SimpleNamespace(id="X-1", cod=cod, ret=ret, a="zzz", b="yyy", bus="zzz", nm="Hantu")

    cases = {(year, None): "caution", (year + 1, None): "offline", (2000, year): "offline", (2000, year + 1): "caution"}
    for (cod, ret), tone in cases.items():
        g = ghost(cod, ret)
        assert o.detail("gen", g).banner[0] == tone
        assert in_service(g, year) == (tone == "caution")
    assert o.detail("gen", ghost(year + 1, None)).banner[1] == f"Pembangkit ini baru beroperasi pada {year + 1}, jadi belum dihitung pada varian {year}."
    assert o.detail("gen", ghost(2000, year)).banner[1] == f"Pembangkit ini pensiun pada {year}, jadi tidak dihitung pada varian {year}."


# ---- temuan, kesetaraan, dan teks usang
def test_rincian_memuat_semua_temuan_elemen_itu_termasuk_info_dan_tidak_milik_elemen_lain(res):
    info = Issue("info", "PF99", "Catatan saja", "", "bus", "pnk")
    other_kind = Issue("alarm", "PF98", "Jenis lain", "", "line", "pnk")  # id sama, jenis berbeda
    other_id = Issue("alarm", "PF97", "Bus lain", "", "bus", "sgk")
    mine = Issue("caution", "PF10", "Tegangan rendah", "", "bus", "pnk")
    bus = SimpleNamespace(id="pnk", cod=2000, ret=None)
    o = Overlay(dataclasses.replace(res, issues=[mine, other_kind, info, other_id]))
    assert o.detail("bus", bus).findings == (mine, info)  # urutan hasil dipertahankan


def test_rincian_dapat_dibandingkan_untuk_menentukan_perlunya_menggambar_ulang(net, res):
    stg = net.bus_map()["stg"]
    assert Overlay(res).detail("bus", stg) == Overlay(res).detail("bus", stg)
    res50 = run_power_flow(net, 2026, PowerFlowOptions(level=0.5))
    a, b = Overlay(res).detail("bus", stg), Overlay(res50).detail("bus", stg)
    assert a != b and b.note == "Varian 2026, beban 50 %."
    assert hash(a) == hash(Overlay(res).detail("bus", stg))  # beku dan dapat di-hash


def test_teks_usang_rincian_menyebut_rincian_disembunyikan_dan_pintasan():
    assert DETAIL_STALE_TEXT == "Hasil aliran daya usang, rincian hasil elemen disembunyikan. Tekan F5 untuk menghitung ulang."
    assert DETAIL_STALE_TEXT != STALE_TEXT  # teks kanvas menyebut label, bukan rincian


# ------------------------------------------------------------------ sidik model tanpa tata letak
def test_sidik_model_tidak_berubah_bila_hanya_tata_letak_digeser():
    n = init_model()
    before = model_hash(n)
    for b in n.buses:
        b.x, b.y, b.w = b.x + 37.0, b.y - 11.0, b.w + 20.0
        b.lat, b.lon = (b.lat or 0.0) + 0.5, (b.lon or 0.0) - 0.25
        b.site = b.site + "-baru"
    for ln in n.lines:
        ln.ax, ln.bx = 12.0, 34.0
    for t in n.trafos:
        t.ax, t.bx = 5.0, 6.0
    assert model_hash(n) == before


@pytest.mark.parametrize(
    "edit",
    [
        lambda n: setattr(n.loads[0], "mw", n.loads[0].mw + 1.0),
        lambda n: setattr(n.lines[0], "r", n.lines[0].r * 1.1),
        lambda n: setattr(n.lines[0], "x", n.lines[0].x * 1.1),
        lambda n: setattr(n.lines[0], "len", n.lines[0].len + 5.0),
        lambda n: setattr(n.lines[0], "ckt", n.lines[0].ckt + 1),
        lambda n: setattr(n.lines[0], "rate", n.lines[0].rate + 10.0),
        lambda n: setattr(n.trafos[0], "vk", n.trafos[0].vk + 0.5),
        lambda n: setattr(n.trafos[0], "mva", n.trafos[0].mva + 10.0),
        lambda n: setattr(n.gens[0], "mw", n.gens[0].mw + 5),
        lambda n: setattr(n.buses[0], "kv", 275),
        lambda n: setattr(n.buses[0], "cod", n.buses[0].cod + 1),
        lambda n: setattr(n.buses[0], "nm", "Nama lain"),  # nama muncul pada teks hasil, jadi ikut disidik
        lambda n: n.lines.pop(),
    ],
)
def test_sidik_model_berubah_bila_isi_listrik_atau_nama_berubah(edit):
    n = init_model()
    before = model_hash(n)
    edit(n)
    assert model_hash(n) != before


def test_kamus_listrik_tidak_memuat_tata_letak_dan_tidak_mengubah_model():
    n = init_model()
    snapshot = n.to_dict()
    d = electrical_dict(n)
    for coll, keys in (("buses", ("x", "y", "w", "site", "lat", "lon")), ("lines", ("ax", "bx")), ("trafos", ("ax", "bx"))):
        assert d[coll] and all(k not in row for row in d[coll] for k in keys)
    assert n.to_dict() == snapshot  # salinan, model asli tidak dirusak
    assert all("id" in row and "nm" in row for row in d["buses"])


# ---------------------------------------------------------------- topologi tahap 4
@pytest.fixture(scope="module")
def topo():
    from engine_cases import topo_net

    n = topo_net()
    return n, run_power_flow(n, 2026, PowerFlowOptions(enforce_q_limits=False), engine="native")


def test_overlay_trafo3_belitan_terberat(topo):
    """Label trafo tiga belitan menampilkan pembebanan belitan terberat; status terparah dari ketiga belitan; tooltip
    merinci tiap belitan dengan busnya sendiri, tanpa bus bintang internal."""
    _net, res = topo
    ov = Overlay(res)
    ws = {s: res.branches[f"trafo3:T3-01:{s}"] for s in ("hv", "mv", "lv")}
    side, top = max(ws.items(), key=lambda kv: kv[1].loading_pct)
    tag = ov.branch("trafo3", "T3-01")
    assert tag.text == tag.short == f"{side.upper()} {fm(top.loading_pct, 0)} %"
    assert tag.forward is None
    assert tag.status == ov.branch_status("trafo3", "T3-01") == worst(*(w.status for w in ws.values()))
    for s, bus in (("hv", "H"), ("mv", "M"), ("lv", "L")):
        assert f"Belitan {s.upper()} ({bus})" in tag.tip and fm(ws[s].loading_pct, 1) in tag.tip
    assert "*" not in tag.tip
    # temuan pada trafo itu ikut menentukan status dan tooltip
    flagged = dataclasses.replace(res, issues=[Issue("alarm", "PF12", "Uji", "", "trafo3", "T3-01")])
    assert Overlay(flagged).branch("trafo3", "T3-01").status == "alarm"
    assert "Galat: Uji" in Overlay(flagged).branch("trafo3", "T3-01").tip
    # rincian panel properti: kartu belitan terberat dan baris per belitan
    d = ov.detail("trafo3", _net.get("trafo3", "T3-01"))
    assert "trafo3" in DETAIL_KINDS and d.banner is None
    assert d.cards[0][:3] == ("Pembebanan terberat", fm(top.loading_pct, 1), "%")
    assert any(r[0].startswith("Belitan LV (L)") for r in d.rows)
    assert "*" not in repr(d)
    # trafo tanpa hasil: tidak ada label palsu
    assert ov.branch("trafo3", "T3-99") is None and ov.branch_status("trafo3", "T3-99") is None


def test_bus_tergabung_ditandai(topo):
    """Bus anggota simpul gabungan (saklar bus-bus tertutup) menampilkan tegangan dan sudutnya, tetapi pembangkitan dan
    beban simpul hanya pada bus wakil; anggota ditandai "tergabung dengan" wakilnya."""
    net, res = topo
    assert res.merged == {"M2": "M"}
    ov = Overlay(res)
    rep, mem = ov.bus("M"), ov.bus("M2")
    assert rep.text == mem.text == f"{fm(res.buses['M'].vm_pu, 3)} pu"
    assert "Tergabung dengan M" in mem.tip and "Pembangkitan" not in mem.tip and "Beban" not in mem.tip
    assert "Simpul gabungan dengan M2" in rep.tip and "Beban" in rep.tip and "Pembangkitan" in rep.tip
    d = ov.detail("bus", net.get("bus", "M2"))
    labels = [r[0] for r in d.rows]
    assert ("Tergabung dengan", "M", "") in d.rows and "Beban" not in labels and "Pembangkitan" not in labels
    d = ov.detail("bus", net.get("bus", "M"))
    assert ("Simpul gabungan dengan", "M2", "") in d.rows and "Beban" in [r[0] for r in d.rows]
    # bus tanpa saklar tidak berubah
    assert "ergabung" not in ov.bus("L").tip

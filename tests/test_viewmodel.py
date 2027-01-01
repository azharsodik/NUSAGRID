"""Model tampilan: status, kolom tabel, panel properti, pohon model, dan kartu ringkasan."""
from nusagrid.core.model import Trafo3
from nusagrid.core.profiles import Profile
from nusagrid.core.sample import init_model
from nusagrid.core.validate import counts, validate, worst_by_element
from nusagrid.core.viewmodel import (
    COLS,
    Ctx,
    cell_bad,
    cell_edit_text,
    cell_sort_key,
    cell_text,
    describe,
    q_mvar,
    status_of,
    summary_cards,
    tree_groups,
    value_bad,
)


def _ctx(year=2026, net=None):
    net = net or init_model()
    return Ctx(net, year, worst_by_element(validate(net, year)))


def test_status_elemen():
    c = _ctx(2026)
    net = c.net
    assert status_of("load", net.get("load", "D-06"), c) == "caution"  # pf 0,82
    assert status_of("line", net.get("line", "L-05"), c) == "plan"  # COD 2032
    assert status_of("gen", net.get("gen", "G-01"), c) == "ok"
    assert status_of("bus", net.bus("pnk"), c) == "ok"
    c2 = _ctx(2040)
    assert status_of("gen", c2.net.get("gen", "G-03"), c2) == "ret"  # PLTD Kota pensiun 2036


def test_ringkasan_cocok_pratinjau():
    net = init_model()
    c = _ctx(2026, net)
    n = counts(validate(net, 2026))
    cards = summary_cards(net, c, n["alarm"], n["caution"])
    assert [(x[0], x[1], x[2]) for x in cards] == [
        ("Bus", "10", ""),
        ("Saluran", "1.253", "km"),
        ("Pembangkit", "1.035", "MW"),
        ("Validasi", "1", "temuan"),
    ]
    assert cards[1][5] == "8 ruas, 2 trafo" and cards[2][5] == "Beban puncak 758 MW"
    assert cards[3][3] == "caution" and cards[3][4] == "Waspada"


def test_tabel_dan_pengurutan():
    c = _ctx(2030)
    net = c.net
    bus_cols = {col.key: col for col in COLS["bus"]}
    pnk = net.bus("pnk")
    assert cell_text("bus", bus_cols["id"], pnk, c) == "PNK"
    assert cell_text("bus", bus_cols["cn"], pnk, c) == "3"  # L-01, L-03, L-06
    assert cell_text("bus", bus_cols["st"], pnk, c) == "Operasi"
    load_cols = {col.key: col for col in COLS["load"]}
    d1 = net.get("load", "D-01")
    assert cell_text("load", load_cols["pv"], d1, c) == "371,2"  # 303,0 x 1,225
    assert cell_text("load", load_cols["mw"], d1, c) == "303,0"
    assert cell_edit_text(load_cols["mw"], d1) == "303,0"
    line_cols = {col.key: col for col in COLS["line"]}
    l = net.get("line", "L-01")
    l.r = None
    assert cell_bad(line_cols["r"], l) and not cell_bad(line_cols["x"], l)
    assert cell_text("line", line_cols["r"], l, c) == ""
    keys = sorted(net.buses, key=lambda b: cell_sort_key("bus", bus_cols["cn"], b, c))
    assert keys[0].id in {"smb", "ptb", "ktp", "se1"} or net.connections_of(keys[0].id) == 1


def test_q_mvar():
    assert round(q_mvar(303, 0.92), 1) == 129.1
    assert q_mvar(None, 0.9) == 0.0
    assert q_mvar(10, None) > 0  # cos φ kosong dibatasi 0,01


def test_pohon_dan_pencarian():
    c = _ctx(2026)
    groups = {k: leaves for k, _, leaves in tree_groups(c.net, c)}
    assert len(groups["bus"]) == 10 and len(groups["gen"]) == 24
    assert groups["line"][0].tag == "L-01" and groups["line"][0].text == "PNK–SGK 150 kV"
    assert groups["gen"][0].tag == "100 MW"
    found = {k: leaves for k, _, leaves in tree_groups(c.net, c, "sanggau")}
    assert [x.id for x in found["bus"]] == ["sgg"]
    assert {x.id for x in found["gen"]} == {"G-13", "G-18", "G-20"}  # pencarian memakai nama, kode, dan tag
    leaf = next(x for x in groups["line"] if x.id == "L-05")
    assert leaf.planned


def test_deskripsi_bus_pnk():
    c = _ctx(2026)
    d = describe(c.net, "bus", c.net.bus("pnk"), c)
    assert d.title == "Bus PNK" and d.sub == "GI Pontianak · 150 kV"
    assert [g.label for g in d.chips] == ["Tegangan", "Tipe bus", "Rating ANSI"]
    assert [(f.label, f.value) for f in d.fields] == [
        ("Nama", "GI Pontianak"),
        ("COD", "2005"),
        ("Pemutus", ""),
        ("Kapasitas pemutus", ""),
        ("Rating puncak", ""),
        ("Waktu buka", ""),
        ("Rating ANSI", ""),
        ("Ringkasan", ""),
        ("Lokasi", "−0,03; 109,34"),
        ("Bus pada GI ini", "1"),
    ]
    assert d.related[0].text == "Saluran L-01 ke SGK" and d.related[0].sub == "150 kV · 134 km"
    assert len([r for r in d.related if r.kind == "gen"]) == 6  # batas 8 pembangkit; PNK punya 6


def test_deskripsi_saluran_tanpa_data():
    c = _ctx(2026)
    l = c.net.get("line", "L-02")
    l.r = l.x = None
    d = describe(c.net, "line", l, c)
    ro = {f.label: f.value for f in d.fields if f.kind == "ro"}
    assert ro["Impedansi total"] == "belum lengkap" and ro["X (basis 100 MVA)"] == "belum lengkap"
    bad = {f.label: f.bad for f in d.fields if f.kind == "num"}
    assert bad["R"] and bad["X"] and not bad["Rating"]


def test_deskripsi_bus_kv_desimal():
    c = _ctx(2026)
    b = c.net.bus("pnk")
    b.kv = 13.8
    d = describe(c.net, "bus", b, c)
    assert d.sub == "GI Pontianak · 13,8 kV"
    kv = next(g for g in d.chips if g.key == "kv")
    assert [o[1] for o in kv.options][-1] == "13,8 kV"  # kV di luar saran tetap tampil
    assert [o[2] for o in kv.options] == [False] * 5 + [True]
    b.kv = 150
    kv = next(g for g in describe(c.net, "bus", b, c).chips if g.key == "kv")
    assert len(kv.options) == 5 and [o[2] for o in kv.options] == [False, False, True, False, False]


def test_spec_trafo_memuat_tap_dan_rating():
    c = _ctx()
    t = c.net.trafos[0]
    d = describe(c.net, "trafo", t, c)
    keys = [f.key for f in d.fields]
    assert "tap_pos" in keys and "kv_hv" in keys and "kv_lv" in keys
    heads = [f for f in d.fields if f.kind == "head"]
    assert [h.label for h in heads] == ["Tap", "Hubung singkat", "Pentanahan netral", "Ringkasan"]
    assert any(g.key == "tap_side" and [o[1] for o in g.options] == ["Sisi tinggi", "Sisi rendah"] for g in d.chips)
    g = c.net.gens[0]
    dg = describe(c.net, "gen", g, c)
    assert [f.label for f in dg.fields if f.kind == "head"] == ["Operasi", "Biaya", "Hubung singkat", "Ringkasan"]
    assert {"p", "vset", "qmin", "qmax"} <= {f.key for f in dg.fields}
    assert "c" in {f.key for f in describe(c.net, "line", c.net.lines[0], c).fields}


def test_saluran_r_nol_impedansi_lengkap():
    from nusagrid.core.model import Bus, Line, Network
    from nusagrid.core.viewmodel import Ctx, describe

    net = Network(
        buses=[Bus("a", "A", 150, "Slack", 2000), Bus("b", "B", 150, "PQ", 2000)],
        lines=[Line("L-1", "a", "b", 150, 10.0, "hawk", 0.0, 0.4, 200.0, 2000, 1), Line("L-2", "a", "b", 150, 10.0, "hawk", None, 0.4, 200.0, 2000, 1)],
    )
    ctx = Ctx(net, 2026)
    z = lambda e: {f.label: f.value for f in describe(net, "line", e, ctx).fields}["Impedansi total"]
    assert z(net.lines[0]) == "4,00" and z(net.lines[1]) == "belum lengkap"


def test_saluran_r_nol_tidak_bad_di_tabel_dan_panel():
    from nusagrid.core.model import Bus, Line, Network
    from nusagrid.core.viewmodel import COLS, Ctx, cell_bad, describe

    def l(r):
        return Line("L-1", "a", "b", 150, 10.0, "hawk", r, 0.4, 200.0, 2000, 1)

    net = Network(buses=[Bus("a", "A", 150, "Slack", 2000), Bus("b", "B", 150, "PQ", 2000)], lines=[l(0.0)])
    col = next(c for c in COLS["line"] if c.key == "r")
    for r, bad in ((0.0, False), (0.1, False), (-0.1, True), (None, True)):
        e = l(r)
        assert cell_bad(col, e) is bad, r
        f = next(f for f in describe(net, "line", e, Ctx(net, 2026)).fields if f.key == "r")
        assert f.bad is bad, r


def test_spec_trafo3_dan_saklar():
    from nusagrid.core.document import Document
    from nusagrid.core.viewmodel import default_sort_key

    d = Document()
    t3 = d.create_trafo3("sg2", "sgk", "smb")
    s = d.create_switch("pnk", "sgk")
    d.net.switches.append(type(d.net.switches[0])("S-02", "PMT L-01", "pnk", "L-01", "bc", False, 2020))
    c = Ctx(d.net, 2026)

    dt = describe(d.net, "trafo3", d.net.get("trafo3", t3), c)
    assert dt.title.startswith("Trafo 3 belitan ") and dt.delete_label == "Hapus trafo 3 belitan"
    assert [f.label for f in dt.fields if f.kind == "head"] == ["Umum", "Impedansi", "Tap", "Hubung singkat", "Pentanahan netral", "Ringkasan"]
    keys = [f.key for f in dt.fields]
    assert {"nm", "mva_hv", "mva_mv", "mva_lv", "cod", "shift_mv", "shift_lv"} <= set(keys)
    assert {"vk_hm", "vk_hl", "vk_ml", "vkr_hm", "vkr_hl", "vkr_ml"} <= set(keys)
    assert {"tap_pos", "tap_neutral", "tap_min", "tap_max", "tap_step"} <= set(keys)
    vk = next(f for f in dt.fields if f.key == "vk_hl")
    assert (vk.value, vk.unit) == ("20,0", "%")
    assert next(f for f in dt.fields if f.key == "mva_lv").unit == "MVA"
    assert next(f for f in dt.fields if f.label == "Rasio tegangan").value == "275/150/150"
    assert [(r.kind, r.id) for r in dt.related] == [("bus", "sg2"), ("bus", "sgk"), ("bus", "smb")]
    t = d.net.get("trafo3", t3)
    t.mva_mv = None
    assert next(f for f in describe(d.net, "trafo3", t, c).fields if f.key == "mva_mv").bad

    ds = describe(d.net, "switch", d.net.get("switch", s), c)
    assert ds.title.startswith("Saklar ")
    assert [g.label for g in ds.chips] == ["Jenis", "Ujung kedua", "Status"]
    jenis, _ujung, status = ds.chips
    assert [(o[1], o[2]) for o in jenis.options] == [("Bus-bus", True), ("Bus-cabang", False)]
    assert [(o[1], o[2]) for o in status.options] == [("Tertutup", True), ("Terbuka", False)]
    assert [(r.kind, r.id) for r in ds.related] == [("bus", "pnk"), ("bus", "sgk")]
    dbc = describe(d.net, "switch", d.net.get("switch", "S-02"), c)
    assert [(r.kind, r.id) for r in dbc.related] == [("bus", "pnk"), ("line", "L-01")]

    # chip Status mengubah closed sebagai satu langkah riwayat
    assert d.set_chip("switch", s, "closed", False, status.label)
    assert d.net.get("switch", s).closed is False
    assert "Tertutup → Terbuka" in d.past[-1].txt
    st = describe(d.net, "switch", d.net.get("switch", s), c).chips[2]
    assert [(o[1], o[2]) for o in st.options] == [("Tertutup", False), ("Terbuka", True)]
    assert d.undo() and d.net.get("switch", s).closed is True

    # tabel data dan pohon model memuat kedua jenis baru
    c = Ctx(d.net, 2026)
    assert set(COLS) >= {"trafo3", "switch"}
    row = {col.key: cell_text("switch", col, d.net.get("switch", "S-02"), c) for col in COLS["switch"]}
    assert row["et"] == "Bus-cabang" and row["ab"] == "PNK–L-01" and row["closed"] == "Terbuka"
    row = {col.key: cell_text("trafo3", col, t, c) for col in COLS["trafo3"]}
    assert row["kvv"] == "275/150/150"
    assert default_sort_key("trafo3") == default_sort_key("switch") == "id"
    groups = {k: [l.id for l in leaves] for k, _, leaves in tree_groups(d.net, c)}
    assert groups["trafo3"] == [t3] and groups["switch"] == [s, "S-02"]


def test_panel_panjang_rute():
    c = _ctx(2026)
    l = c.net.get("line", "L-01")
    ro = lambda: {f.label: f.value for f in describe(c.net, "line", l, c).fields if f.kind == "ro"}
    assert "Panjang rute" not in ro()
    assert ro()["Jarak lurus GI"] == "111,5"  # PNK ke SGK
    l.route = ((0.2, 109.2), (0.5, 109.1))
    r = ro()
    assert "Jarak lurus GI" not in r and r["Panjang rute"] not in ("–", "111,5")
    f = next(f for f in describe(c.net, "line", l, c).fields if f.label == "Panjang rute")
    assert f.unit == "km"
    c.net.bus("sgk").lat = c.net.bus("sg2").lat = None  # GI Singkawang punya dua bus
    assert ro()["Panjang rute"] == "–"
    l.route = None
    assert ro()["Jarak lurus GI"] == "–"


def test_panel_saluran_bus_ujung_hilang():
    c = _ctx(2026)
    l = c.net.get("line", "L-01")
    l.b = "tidak-ada"
    ro = {f.label: f.value for f in describe(c.net, "line", l, c).fields if f.kind == "ro"}
    assert ro["Jarak lurus GI"] == "–"


def _doc_netral():
    from nusagrid.core.document import Document
    from nusagrid.core.model import Trafo3

    d = Document()
    d.net.trafo3s.append(Trafo3("T3-01", "T3", "sg2", "sgk", "smb", 100, 100, 50, 12, 20, 8, 2026))
    return d


def _netral_rows(d, kind, ident):
    desc = describe(d.net, kind, d.net.get(kind, ident), Ctx(d.net, d.year))
    at = [f.label for f in desc.fields].index("Pentanahan netral")
    assert desc.fields[at].kind == "head"
    return {f.key: f for f in desc.fields[at + 1:] if f.kind == "num"}


def test_panel_pentanahan_netral():
    d = _doc_netral()
    assert list(_netral_rows(d, "trafo", "T-01")) == ["rn_hv", "xn_hv", "rn_lv", "xn_lv"]
    assert list(_netral_rows(d, "trafo3", "T3-01"))[:6] == ["rn_hv", "xn_hv", "rn_mv", "xn_mv", "rn_lv", "xn_lv"]
    row = _netral_rows(d, "trafo", "T-01")["rn_hv"]
    assert (row.value, row.unit, row.bad) == ("", "Ω", False)


def test_panel_mengisi_rn_dan_undo():
    d = _doc_netral()
    assert d.edit_field("trafo", "T-01", "rn_hv", "Rn HV", "40,5", False, 2)
    assert d.net.get("trafo", "T-01").rn_hv == 40.5
    d.undo()
    assert d.net.get("trafo", "T-01").rn_hv is None


def test_rn_negatif_ditolak_panel():
    d = _doc_netral()
    for kind, ident, key in (("trafo", "T-01", "rn_hv"), ("trafo3", "T3-01", "xn_lv")):
        n = len(d.past)
        assert d.edit_field(kind, ident, key, "Rn", "-1", False, 2) is False
        assert getattr(d.net.get(kind, ident), key) is None and len(d.past) == n
        assert "tidak boleh negatif" in d.message
    assert d.edit_field("trafo", "T-01", "rn_hv", "Rn HV", "0", False, 2)  # nol sah
    # nilai negatif yang sudah ada di model (mis. berkas JSON) ditandai
    assert value_bad("rn_hv", -1.0) and value_bad("xn_mv", -0.1) and not value_bad("rn_hv", 0.0)
    assert not value_bad("rn_hv", None)


def test_panel_grup_pemutus():
    c = _ctx(2026)
    d = describe(c.net, "bus", c.net.bus("pnk"), c)
    at = [f.label for f in d.fields].index("Pemutus")
    assert d.fields[at].kind == "head"
    assert [(f.key, f.kind) for f in d.fields[at + 1:at + 5]] == [
        ("ib", "num"), ("ib_peak", "num"), ("t_open", "num"), ("ansi_rating", "chips"),
    ]
    g = next(g for g in d.chips if g.key == "ansi_rating")
    assert g.label == "Rating ANSI"
    assert g.options == [("sym", "Simetris", False), ("total", "Total", False), (None, "Kosong", True)]


def test_panel_mengisi_pemutus_dan_menolak_negatif():
    from nusagrid.core.document import Document

    d = Document()
    for key in ("ib", "ib_peak", "t_open"):
        n = len(d.past)
        assert d.edit_field("bus", "pnk", key, "X", "-1", False, 2) is False
        assert getattr(d.net.bus("pnk"), key) is None and len(d.past) == n
        assert "tidak boleh negatif" in d.message
        assert value_bad(key, -1.0) and not value_bad(key, 0.0) and not value_bad(key, None)
    assert d.edit_field("bus", "pnk", "t_open", "Waktu buka", "0,05", False, 3)
    assert d.net.bus("pnk").t_open == 0.05
    assert d.set_chip("bus", "pnk", "ansi_rating", "total", "Rating ANSI")
    assert d.net.bus("pnk").ansi_rating == "total"
    assert d.message.endswith("kosong → Total")
    assert d.set_chip("bus", "pnk", "ansi_rating", None, "Rating ANSI")
    assert d.net.bus("pnk").ansi_rating is None


def test_rating_ansi_hanya_menerima_pilihan_sah():
    from nusagrid.core.document import Document

    d = Document()
    before, n = d.net.to_dict(), len(d.past)
    for raw, text in (("5", False), ("-3", False), ("abc", True)):
        assert d.edit_field("bus", "pnk", "ansi_rating", "Rating ANSI", raw, text, 0) is False
    assert d.set_chip("bus", "pnk", "ansi_rating", "abc", "Rating ANSI") is False
    assert d.net.to_dict() == before and len(d.past) == n


# ---------------------------------------------------------------- isian hubung singkat (tahap 3)
def _hk(net, kind, ident):
    """(kunci baris pada kelompok "Hubung singkat" menurut urutan panel, {kunci: baris}, {kunci: pilihan})."""
    d = describe(net, kind, net.get(kind, ident), Ctx(net, 2026))
    at = [f.label for f in d.fields].index("Hubung singkat")
    assert d.fields[at].kind == "head"
    rows = []
    for f in d.fields[at + 1:]:
        if f.kind in ("head", "ro"):
            break
        rows.append(f)
    return [f.key for f in rows], {f.key: f for f in rows}, {g.key: g for g in d.chips}


def _model_hk():
    from nusagrid.core.document import Document

    d = Document()
    t3 = d.create_trafo3("sg2", "sgk", "smb")
    return d.net, t3


def test_spec_hubung_singkat_per_jenis():
    net, t3 = _model_hk()
    assert _hk(net, "line", "L-01")[0] == ["r0", "x0", "c0"]
    assert _hk(net, "trafo", net.trafos[0].id)[0] == ["vg", "vk0", "vkr0"]
    assert _hk(net, "trafo3", t3)[0] == ["vg", "vk0_hm", "vk0_hl", "vk0_ml", "vkr0_hm", "vkr0_hl", "vkr0_ml"]
    g = net.get("gen", "G-01")
    g.tp = "coal"
    assert _hk(net, "gen", g.id)[0] == ["sn", "xdss", "xr_g"]
    g.tp = "import"
    assert _hk(net, "gen", g.id)[0] == ["sk"]
    g.tp = "solar"
    assert _hk(net, "gen", g.id)[0] == ["sn", "k_sc", "sc_mode"]
    g.sc_mode = "gridcode"
    keys, _rows, chips = _hk(net, "gen", g.id)
    assert keys == ["sn", "k_sc", "sc_mode", "k_q", "k2"]
    assert chips["sc_mode"].options == [
        ("iec", "IEC 60909 sumber arus", False),
        ("gridcode", "Arus reaktif sesuai grid code", True),
        (None, "Kosong", False),
    ]
    # kelompok yang sudah ada tetap
    labels = [f.label for f in describe(net, "trafo", net.trafos[0], Ctx(net, 2026)).fields]
    assert labels.index("Hubung singkat") < labels.index("Pentanahan netral")


def test_pilihan_vector_group_sama_dengan_mesin():
    from nusagrid.core.model import VECTOR_GROUPS, VECTOR_GROUPS3
    from nusagrid.engine.fault_case import _VG2
    from nusagrid.engine.pp_net import _VG3

    assert sorted(v.lower() for v in VECTOR_GROUPS) == sorted(_VG2)
    assert len(set(VECTOR_GROUPS3)) == 27 and all(_VG3.fullmatch(v) for v in VECTOR_GROUPS3)


def test_chip_vector_group_dengan_angka_jam_dan_tidak_didukung():
    net, t3 = _model_hk()
    t = net.trafos[0]
    for vg, extra, bad in ((None, None, False), ("", None, False), ("YNd", None, False),
                           ("YNd11", ("YNd11", "YNd11", True), False),
                           ("Zyn5", ("Zyn5", "Zyn5 (tidak didukung)", True), True)):
        t.vg = vg
        g = _hk(net, "trafo", t.id)[2]["vg"]
        assert g.options[len(VG2_LABELS):] == ([extra] if extra else []), vg
        assert g.bad is bad, vg
        assert [o[1] for o in g.options[: len(VG2_LABELS)]] == VG2_LABELS
        assert sum(o[2] for o in g.options) == 1
    net.get("trafo3", t3).vg = "YNyn0d5"
    g = _hk(net, "trafo3", t3)[2]["vg"]
    assert g.options[-1] == ("YNyn0d5", "YNyn0d5", True) and not g.bad


VG2_LABELS = ["YNyn", "YNd", "Dyn", "YNy", "Yyn", "Yy", "Yd", "Dy", "Dd", "Kosong (tipikal YNyn)"]


def _id_num(text):
    return float(text.removeprefix("tipikal ").replace(".", "").replace(",", "."))


def test_placeholder_tipikal():
    from nusagrid.engine.convert import trafo_vkr
    from nusagrid.engine.pp_net import (
        grid_sk, inverter_k, line_zero, machine_sn, machine_xdss, trafo3_vkr, trafo3_zero, trafo_zero,
    )
    from nusagrid.engine.typical import K_Q_DEFAULT, TypicalLog, Typicals

    typ, log = Typicals(), TypicalLog()
    net, t3 = _model_hk()
    hint = lambda kind, ident: {k: f.hint for k, f in _hk(net, kind, ident)[1].items() if f.kind == "num"}

    def sama(hints, expected):
        assert set(hints) == set(expected)
        for key, (value, d) in expected.items():
            assert abs(_id_num(hints[key]) - value) <= 0.5 * 10**-d + 1e-9, (key, hints[key], value)

    g = net.get("gen", "G-01")
    g.tp, g.mw = "coal", 100.0
    sama(hint("gen", g.id), {
        "sn": (machine_sn(g, typ, log), 1), "xdss": (machine_xdss(g, typ, log), 2), "xr_g": (typ.gen_xr, 0),
    })
    assert hint("gen", g.id)["xdss"] == "tipikal 0,20"
    g.tp = "import"
    sama(hint("gen", g.id), {"sk": (grid_sk(g, net.bus(g.bus).kv, typ, log), 0)})
    g.tp, g.sc_mode = "solar", "gridcode"
    h = hint("gen", g.id)
    assert h.pop("k2") == "bawaan 0"
    sama(h, {"sn": (machine_sn(g, typ, log), 1), "k_sc": (inverter_k(g, typ, log), 1), "k_q": (K_Q_DEFAULT, 0)})

    l = net.get("line", "L-01")
    l.r, l.x = 0.05, 0.4
    h = hint("line", l.id)
    assert h.pop("c0") == "bawaan 0"
    r0, x0 = line_zero(l, typ, log)
    sama(h, {"r0": (r0, 3), "x0": (x0, 3)})
    l.r0 = 0.2
    assert hint("line", l.id)["r0"] == ""  # terisi: tanpa placeholder
    l.r0, l.x = None, None
    h = hint("line", l.id)
    assert h["x0"] == "" and h["r0"] == "tipikal 0,150"  # X belum ada: hanya R0 yang dapat dihitung

    t = net.trafos[0]
    for vk, vkr, vk0 in ((12.0, None, None), (12.0, 0.8, None), (0.4, None, None), (12.0, 8.0, 10.0)):
        t.vk, t.vkr, t.vk0 = vk, vkr, vk0
        _vg, e_vk0, e_vkr0 = trafo_zero(t, trafo_vkr(t, typ)[0], typ, log)
        expected = {"vkr0": (e_vkr0, 2)} | ({} if vk0 else {"vk0": (e_vk0, 1)})
        sama({k: v for k, v in hint("trafo", t.id).items() if v}, expected)


def test_placeholder_trafo3_sama_dengan_mesin():
    from nusagrid.engine.pp_net import trafo3_vkr, trafo3_zero
    from nusagrid.engine.typical import TypicalLog, Typicals

    typ = Typicals()
    net, ident = _model_hk()
    t = net.get("trafo3", ident)
    for vkr in ((None, None, None), (0.8, None, None), (0.8, 0.9, 0.7), (9.0, 9.0, 9.0)):
        t.vkr_hm, t.vkr_hl, t.vkr_ml = vkr
        vk0, vkr0 = trafo3_zero(t, trafo3_vkr(t, typ, TypicalLog()), TypicalLog())
        rows = _hk(net, "trafo3", ident)[1]
        for p in ("hm", "hl", "ml"):
            assert abs(_id_num(rows[f"vk0_{p}"].hint) - vk0[p]) <= 0.05 + 1e-9, (vkr, p)
            assert abs(_id_num(rows[f"vkr0_{p}"].hint) - vkr0[p]) <= 0.005 + 1e-9, (vkr, p)
    t.vk_hl = None  # belum lengkap: mesin tidak dapat menghitung, tanpa placeholder dan tanpa galat
    assert _hk(net, "trafo3", ident)[1]["vkr0_hm"].hint == ""


def test_baris_ringkasan_terpisah_dari_kelompok():
    net, ident = _model_hk()
    g = net.get("gen", "G-01")

    def seq(kind, i):
        return [(f.kind, f.label) for f in describe(net, kind, net.get(kind, i), Ctx(net, 2026)).fields]

    for kind, i, ro in (
        ("bus", "pnk", ["Lokasi", "Bus pada GI ini"]),
        ("line", "L-01", ["Impedansi total", "X (basis 100 MVA)", "Sirkuit", "Jarak lurus GI"]),
        ("trafo", net.trafos[0].id, ["Rasio tegangan", "X (basis 100 MVA)"]),
        ("trafo3", ident, ["Rasio tegangan"]),
        ("gen", g.id, ["Status pada 2026"]),
        ("load", net.loads[0].id, ["P pada varian 2026", "Q pada varian 2026"]),
    ):
        rows = seq(kind, i)
        at = rows.index(("head", "Ringkasan"))
        assert rows[at + 1 :] == [("ro", x) for x in ro], kind
        assert all(k != "ro" for k, _ in rows[:at]), kind
    assert ("head", "Ringkasan") not in seq("cap", net.caps[0].id)  # tanpa baris baca-saja


def test_chip_kosong_menyebut_vector_group_tipikal():
    net, ident = _model_hk()
    for kind, i, text in (("trafo", net.trafos[0].id, "Kosong (tipikal YNyn)"),
                          ("trafo3", ident, "Kosong (tipikal YNyn0d5)")):
        assert _hk(net, kind, i)[2]["vg"].options[-1] == (None, text, True)


def test_nilai_hubung_singkat_tidak_sah_ditandai():
    net, _t3 = _model_hk()
    g = net.get("gen", "G-01")
    g.tp, g.sc_mode, g.k_sc, g.k_q, g.k2 = "solar", "gridcode", 0.0, -1.0, -0.5
    rows = _hk(net, "gen", g.id)[1]
    assert rows["k_sc"].bad and rows["k_q"].bad and rows["k2"].bad
    g.k_sc, g.k_q, g.k2 = None, 0.0, 0.0
    rows = _hk(net, "gen", g.id)[1]
    assert not (rows["k_sc"].bad or rows["k_q"].bad or rows["k2"].bad)
    g.sc_mode = "abc"
    keys, rows, chips = _hk(net, "gen", g.id)
    assert chips["sc_mode"].bad and rows["sc_mode"].bad and "k_q" not in keys
    assert chips["sc_mode"].options[-1] == ("abc", "abc (tidak sah)", True)
    g.tp, g.xr_g = "coal", -5.0
    assert _hk(net, "gen", g.id)[1]["xr_g"].bad
    t = net.trafos[0]
    t.vk, t.vk0, t.vkr0 = 12.0, None, 12.0  # mesin mensyaratkan Vkr0 < Vk0
    assert _hk(net, "trafo", t.id)[1]["vkr0"].bad


def test_panel_tahan_nilai_bukan_angka():
    """Isian pendamping bukan angka (berkas rusak) tidak boleh menjatuhkan panel properti."""
    net = init_model()
    ctx = _ctx(2026, net)
    cases = []
    line = net.lines[0]
    line.r0, line.x0 = "abc", None
    cases.append(("line", line, "r0"))
    trafo = net.trafos[0]
    trafo.vkr0, trafo.vk0 = "x", None
    cases.append(("trafo", trafo, "vkr0"))
    t3 = Trafo3("T3-X", "uji", net.buses[0].id, net.buses[1].id, net.buses[2].id, mva_hv=60, mva_mv=60, mva_lv=20, cod=2020,
                vk_hm=12.0, vk_ml=8.0, vk_hl=18.0, vkr0_hm="x")
    net.trafo3s.append(t3)
    cases.append(("trafo3", t3, "vkr0_hm"))
    for kind, e, key in cases:
        fields = {f.key: f for f in describe(net, kind, e, ctx).fields}
        assert fields[key].bad, (kind, key)
    t3.vkr_hm = t3.vkr_ml = t3.vkr_hl = "x"
    describe(net, "trafo3", t3, ctx)


def _pick(net, kind, e):
    rows = [f for f in describe(net, kind, e, _ctx(2026, net)).fields if f.key == "prof"]
    return rows[0] if rows else None


def test_panel_pilihan_profil():
    net = init_model()
    net.profiles = {
        "P-b": Profile("P-b", "Pasar", "beban", day=([0.5] * 24, [0.5] * 24)),
        "P-g": Profile("P-g", "Atap", "pembangkit", day=([0.5] * 24, [0.5] * 24)),
    }
    f = _pick(net, "load", net.loads[0])
    assert f.kind == "pick" and f.value == "" and not f.bad
    assert f.options == ((None, "Bawaan (Campuran tipikal)"), ("P-b", "Pasar"), ("tip-campuran", "Campuran"),
                         ("tip-rumah", "Rumah tangga"), ("tip-komersial", "Komersial"), ("tip-industri", "Industri"))
    net.load_prof = "P-b"
    assert _pick(net, "load", net.loads[0]).options[0] == (None, "Bawaan (Pasar)")
    g = net.gens[0]
    for tp, teks in (("solar", "PLTS tipikal"), ("wind", "PLTB tipikal"), ("coal", "tanpa profil")):
        g.tp = tp
        f = _pick(net, "gen", g)
        assert f.options == ((None, f"Bawaan ({teks})"), ("P-g", "Atap"), ("tip-pv", "PLTS"), ("tip-angin", "PLTB"))
    g.tp = "bess"
    assert _pick(net, "gen", g) is None


def test_panel_pilihan_profil_tidak_dikenal_tetap_tampil():
    net = init_model()
    d = net.loads[0]
    d.prof = "hilang"
    f = _pick(net, "load", d)
    assert f.value == "hilang" and f.bad and f.options[-1] == ("hilang", "hilang (tidak dikenal)")


# ------------------------------------------------------------------ BESS dan mode Q (deret waktu tahap 3)
_BESS_KEYS = {"bs_mode", "e_mwh", "eff", "soc_min", "soc_max", "soc0"}
_PANGKAS_KEYS = {"ps_target", "vf_target", "ps_branch"}
_Q_KEYS = {"q_mode", "pf_g", "qv_v1", "qv_v2", "qv_q"}


def _gen_fields(net, g):
    return {f.key: f for f in describe(net, "gen", g, _ctx(2026, net)).fields if f.key}


def test_isian_bess_tampil_hanya_untuk_bess():
    net = init_model()
    g = net.gens[0]
    for tp in ("coal", "solar", "wind", "import"):
        g.tp = tp
        d = describe(net, "gen", g, _ctx(2026, net))
        assert not (_BESS_KEYS | _PANGKAS_KEYS) & set(_gen_fields(net, g))
        assert "BESS" not in [f.label for f in d.fields if f.kind == "head"]
    g.tp = "bess"
    assert _BESS_KEYS <= set(_gen_fields(net, g)) and not _PANGKAS_KEYS & set(_gen_fields(net, g))
    assert "BESS" in [f.label for f in describe(net, "gen", g, _ctx(2026, net)).fields if f.kind == "head"]
    g.bs_mode = "pangkas"
    fields = _gen_fields(net, g)
    assert _PANGKAS_KEYS <= set(fields)
    assert fields["e_mwh"].hint.startswith("tipikal ") and fields["eff"].hint == "bawaan 0,90"
    pick = fields["ps_branch"]
    assert pick.kind == "pick" and pick.options[0] == (None, "Beban pulau")
    values = [v for v, _t in pick.options]
    assert f"line:{net.lines[0].id}" in values and f"trafo:{net.trafos[0].id}" in values
    g.ps_branch = "line:tidak-ada"
    assert _gen_fields(net, g)["ps_branch"].bad
    chips = {c.key: c for c in describe(net, "gen", g, _ctx(2026, net)).chips}
    assert chips["bs_mode"].options == [
        (None, "Tanpa", False), ("jadwal", "Jadwal", False), ("pangkas", "Pangkas puncak", True)]


def test_isian_mode_q_hanya_pv_angin():
    net = init_model()
    g = net.gens[0]
    for tp in ("coal", "bess", "import"):
        g.tp = tp
        assert not _Q_KEYS & set(_gen_fields(net, g))
    for tp in ("solar", "wind"):
        g.tp, g.q_mode = tp, None
        assert _Q_KEYS & set(_gen_fields(net, g)) == {"q_mode"}
        g.q_mode = "pf"
        assert _Q_KEYS & set(_gen_fields(net, g)) == {"q_mode", "pf_g"}
        g.q_mode = "qv"
        assert _Q_KEYS & set(_gen_fields(net, g)) == {"q_mode", "qv_v1", "qv_v2", "qv_q"}
    chips = {c.key: c for c in describe(net, "gen", g, _ctx(2026, net)).chips}
    assert chips["q_mode"].options == [(None, "Tanpa", False), ("pf", "Faktor daya", False), ("qv", "Q(V)", True)]


def test_profil_bess_tampil_bila_jadwal():
    net = init_model()
    day = ([0.5] * 24, [0.5] * 24)
    net.profiles = {"P-g": Profile("P-g", "Atap", "pembangkit", day=day),
                    "P-s": Profile("P-s", "Jadwal baterai", "bess", day=day)}
    g = net.gens[0]
    g.tp = "bess"
    for mode in (None, "pangkas"):
        g.bs_mode = mode
        assert _pick(net, "gen", g) is None
    g.bs_mode = "jadwal"
    assert _pick(net, "gen", g).options == ((None, "Bawaan (tanpa profil)"), ("P-s", "Jadwal baterai"))
    for tp in ("solar", "coal"):
        g.tp = tp
        assert "P-s" not in [v for v, _t in _pick(net, "gen", g).options]
    assert "P-s" not in [v for v, _t in _pick(net, "load", net.loads[0]).options]

"""Elemen model tahap 4: saklar (bus-bus dan bus-cabang) dan trafo tiga belitan."""
from nusagrid.core.document import Document
from nusagrid.core.model import Bus, Line, Network, Switch, Trafo3, next_id
from nusagrid.core.validate import components, validate
from nusagrid.engine.convert import build_plan
from nusagrid.engine.postprocess import model_hash

# Sidik model contoh sebelum elemen saklar dan trafo tiga belitan ditambahkan (commit e8b5168).
HASH_MODEL_CONTOH = "78d852818964"


def _bus(ident, kv=150, tp="PQ", cod=2020):
    return Bus(ident, f"Bus {ident}", kv, tp, cod)


def _t3(ident="T3-01", hv="H", mv="M", lv="L", **kw):
    args = dict(mva_hv=100, mva_mv=100, mva_lv=50, vk_hm=12, vk_hl=20, vk_ml=8, cod=2020)
    args.update(kw)
    return Trafo3(ident, f"Trafo3 {ident}", hv, mv, lv, **args)


def _net_trafo3():
    return Network(
        buses=[_bus("H", 150, "Slack"), _bus("M", 70), _bus("L", 20)],
        trafo3s=[_t3()],
    )


def _island_of(groups, bus_id):
    return next(g for g in groups if bus_id in g)


def test_sidik_model_lama_tetap():
    d = Document()
    assert model_hash(d.net) == HASH_MODEL_CONTOH
    dd = d.net.to_dict()
    assert "trafo3s" not in dd and "switches" not in dd
    assert model_hash(Network.from_dict(dd)) == HASH_MODEL_CONTOH


def test_round_trip_dict_trafo3_dan_saklar():
    net = Network(
        buses=[_bus("A"), _bus("B"), _bus("C", 70), _bus("D", 20)],
        lines=[Line("L-01", "A", "B", 150, 10, None, 0.1, 0.4, 200, 2020)],
        trafo3s=[_t3("T3-01", "A", "C", "D", vkr_hm=0.3, shift_lv=150.0, vg="YNyn0d5", tap_pos=1.0, tap_step=1.25)],
        switches=[
            Switch("S-01", "Saklar A–B", "A", "B", "bb", True, 2020),
            Switch("S-02", "PMT L-01", "A", "L-01", "bc", False, 2025),
        ],
    )
    d = net.to_dict()
    assert len(d["trafo3s"]) == 1 and len(d["switches"]) == 2
    assert "vkr_hl" not in d["trafo3s"][0]  # kunci opsional kosong tidak ditulis
    back = Network.from_dict(d)
    assert back.to_dict() == d
    assert back.switches[1].closed is False and back.trafo3s[0].shift_lv == 150.0
    c = net.clone()
    assert c.to_dict() == d and c.switches[0] is not net.switches[0] and c.trafo3s[0] is not net.trafo3s[0]


def test_components_saklar():
    net = Network(buses=[_bus("A"), _bus("B")], switches=[Switch("S-01", "S", "A", "B", "bb", True, 2020)])
    assert components(net, 2026) == [["A", "B"]]
    net.switches[0].closed = False
    assert len(components(net, 2026)) == 2
    net.switches[0].closed = True
    net.switches[0].cod = 2030  # saklar sebelum COD tidak berpengaruh
    assert len(components(net, 2026)) == 2
    assert components(net, 2030) == [["A", "B"]]

    # saklar bus-cabang terbuka pada satu-satunya saluran memecah pulau
    net = Network(
        buses=[_bus("A"), _bus("B")],
        lines=[Line("L-01", "A", "B", 150, 10, None, 0.1, 0.4, 200, 2020)],
        switches=[Switch("S-01", "PMT", "B", "L-01", "bc", False, 2020)],
    )
    assert len(components(net, 2026)) == 2
    net.switches[0].closed = True
    assert components(net, 2026) == [["A", "B"]]
    net.switches[0].closed = False
    net.switches[0].cod = 2030  # belum beroperasi: tidak berpengaruh
    assert components(net, 2026) == [["A", "B"]]
    assert len(components(net, 2030)) == 2


def test_components_trafo3():
    net = _net_trafo3()
    assert components(net, 2026) == [["H", "M", "L"]]
    net.trafo3s[0].cod = 2030
    assert len(components(net, 2026)) == 3
    net.trafo3s[0].cod = 2020
    net.buses[2].cod = 2030  # bus LV belum beroperasi: trafo tidak menghubungkan apa pun
    assert len(components(net, 2026)) == 2
    assert _island_of(components(net, 2026), "H") == ["H"]


def test_connections_of_menghitung_trafo3_dan_saklar():
    net = _net_trafo3()
    net.buses.append(_bus("X", 20))
    net.switches.append(Switch("S-01", "S", "L", "X", "bb", True, 2020))
    assert [net.connections_of(b) for b in ("H", "M", "L", "X")] == [1, 1, 2, 1]
    assert "V01" not in {i.rule for i in validate(net, 2026)}


def test_create_trafo3_dan_saklar():
    d = Document()
    t3 = d.create_trafo3("sg2", "sgk", "smb")
    assert t3 == "T3-01" and d.selection == ("trafo3", "T3-01")
    t = d.net.get("trafo3", t3)
    assert (t.hv, t.mv, t.lv, t.cod) == ("sg2", "sgk", "smb", 2026)
    assert (t.mva_hv, t.mva_mv, t.mva_lv, t.vk_hm, t.vk_hl, t.vk_ml) == (100, 100, 50, 12, 20, 8)
    assert t.nm == "SG2/SGK/SMB"
    assert d.create_trafo3("sg2", "sgk", "smb") == "T3-02"
    s = d.create_switch("pnk", "sgk")
    assert s == "S-01" and d.selection == ("switch", "S-01")
    sw = d.net.get("switch", s)
    assert (sw.a, sw.b, sw.et, sw.closed, sw.cod) == ("pnk", "sgk", "bb", True, 2026)
    assert sw.nm == "PNK–SGK"
    assert d.create_switch("pnk", "smb") == "S-02"


def test_judul_panel_elemen_baru_tidak_mengulang_jenis():
    from nusagrid.core.viewmodel import Ctx, describe

    d = Document()
    t3 = d.create_trafo3("sg2", "sgk", "smb")
    s = d.create_switch("pnk", "sgk")
    c = Ctx(d.net, 2026)
    assert describe(d.net, "trafo3", d.net.get("trafo3", t3), c).title == "Trafo 3 belitan SG2/SGK/SMB"
    assert describe(d.net, "switch", d.net.get("switch", s), c).title == "Saklar PNK–SGK"


def _ujung_kedua(d, s):
    from nusagrid.core.viewmodel import Ctx, describe

    ds = describe(d.net, "switch", d.net.get("switch", s), Ctx(d.net, d.year))
    g = next(g for g in ds.chips if g.key == "b")
    return [(v, on) for v, _t, on in g.options]


def test_saklar_bus_cabang_diatur_di_aplikasi():
    """Chip Jenis memilih ujung kedua yang sah untuk jenis barunya dalam satu langkah riwayat; chip Ujung kedua
    memilih cabang pada bus a (bus-cabang) atau bus ber-kV sama (bus-bus)."""
    from nusagrid.core.viewmodel import Ctx, describe

    d = Document()
    s = d.create_switch("pnk", "sgk")
    ds = describe(d.net, "switch", d.net.get("switch", s), Ctx(d.net, 2026))
    assert [g.label for g in ds.chips] == ["Jenis", "Ujung kedua", "Status"]
    opts = _ujung_kedua(d, s)
    assert ("sgk", True) in opts and all(v != "pnk" and d.net.bus(v).kv == 150 for v, _ in opts)

    # Bus-bus -> bus-cabang: cabang yang menghubungkan kedua bus didahulukan
    n_past = len(d.past)
    assert d.set_chip("switch", s, "et", "bc", "Jenis")
    sw = d.net.get("switch", s)
    assert (sw.et, sw.b) == ("bc", "L-01") and len(d.past) == n_past + 1
    assert "Bus-bus → Bus-cabang" in d.past[-1].txt and "L-01" in d.past[-1].txt
    assert not _pf01(d.net, "switch", s)
    assert _ujung_kedua(d, s) == [("L-01", True), ("L-03", False), ("L-06", False)]

    # ganti cabang
    assert d.set_chip("switch", s, "b", "L-03", "Ujung kedua")
    assert d.net.get("switch", s).b == "L-03" and not _pf01(d.net, "switch", s)

    # bus-cabang -> bus-bus: bus ujung jauh cabang itu
    assert d.set_chip("switch", s, "et", "bb", "Jenis")
    sw = d.net.get("switch", s)
    assert (sw.et, sw.b) == ("bb", "sgg") and not _pf01(d.net, "switch", s)
    assert d.undo() and (d.net.get("switch", s).et, d.net.get("switch", s).b) == ("bc", "L-03")

    # saklar bus-cabang dari Excel dengan cabang yang salah dapat diperbaiki lewat chip
    d.net.switches.append(Switch("S-09", "PMT rusak", "pnk", "sgk", "bc", True, 2020))
    assert _pf01(d.net, "switch", "S-09")
    assert [v for v, _ in _ujung_kedua(d, "S-09")] == ["L-01", "L-03", "L-06"]
    assert d.set_chip("switch", "S-09", "b", "L-06", "Ujung kedua") and not _pf01(d.net, "switch", "S-09")


def test_saklar_jenis_bus_cabang_ditolak_tanpa_cabang():
    d = Document()
    nb = d.add_bus(400, 300, 0.0, 109.0)
    s = d.create_switch(nb, "pnk")
    n_past = len(d.past)
    assert not d.set_chip("switch", s, "et", "bc", "Jenis")
    sw = d.net.get("switch", s)
    assert (sw.et, sw.b) == ("bb", "pnk") and len(d.past) == n_past
    assert "tidak ada saluran atau trafo" in d.message
    assert _ujung_kedua(d, s)[0][0] != nb


def test_next_id_awalan_berangka():
    items = [Switch("T3-09", "", "a", "b", "bb", True, 2020)]
    assert next_id("T3-", items) == "T3-10"
    assert next_id("L-", [Switch("L-09", "", "a", "b", "bb", True, 2020)]) == "L-10"


def test_hapus_bus_ikut_hapus_saklar_dan_trafo3():
    d = Document()
    d.create_trafo3("sg2", "sgk", "smb")
    d.create_switch("pnk", "sgk")
    d.create_switch("smb", "sgg")  # tidak menyentuh sgk
    d.net.switches.append(Switch("S-03", "PMT L-01", "pnk", "L-01", "bc", True, 2020))
    before = d.net.to_dict()
    n_past = len(d.past)
    d.select("bus", "sgk")
    assert d.delete_selected()
    assert len(d.past) == n_past + 1
    assert d.net.trafo3s == []
    assert [s.id for s in d.net.switches] == ["S-02"]  # S-01 merujuk sgk; S-03 merujuk L-01 yang ikut terhapus
    assert d.undo()
    assert d.net.to_dict() == before


def test_hapus_cabang_ikut_hapus_saklar_bc():
    d = Document()
    d.net.switches.append(Switch("S-01", "PMT L-01", "pnk", "L-01", "bc", True, 2020))
    d.net.switches.append(Switch("S-02", "PMT T-01", "sgk", "T-01", "bc", True, 2020))
    d.select("line", "L-01")
    assert d.delete_selected()
    assert [s.id for s in d.net.switches] == ["S-02"]
    d.select("trafo", "T-01")
    assert d.delete_selected()
    assert d.net.switches == []


def test_toggle_switch_satu_langkah_riwayat():
    d = Document()
    s = d.create_switch("pnk", "sgk")
    n_past = len(d.past)
    assert d.toggle_switch(s)
    assert len(d.past) == n_past + 1
    assert d.net.get("switch", s).closed is False
    assert d.past[-1].txt == "Saklar S-01: tertutup → terbuka"
    assert d.toggle_switch(s)
    assert d.past[-1].txt == "Saklar S-01: terbuka → tertutup"
    assert d.net.get("switch", s).closed is True
    d.undo()
    assert d.net.get("switch", s).closed is False
    assert not d.toggle_switch("S-99")


def _pf01(net, kind, ident, year=2026):
    return [i for i in validate(net, year) if i.rule == "PF01" and i.sev == "alarm" and (i.k, i.id) == (kind, ident)]


def test_validasi_saklar_dan_trafo3_pf01():
    # trafo tiga belitan yang sah tidak memunculkan PF01
    assert not _pf01(_net_trafo3(), "trafo3", "T3-01")
    # ujung yang tidak ada
    net = _net_trafo3()
    net.trafo3s[0].lv = "Z"
    assert _pf01(net, "trafo3", "T3-01")
    # urutan kV HV >= MV >= LV dilanggar
    net = _net_trafo3()
    net.trafo3s[0].mv, net.trafo3s[0].lv = "L", "M"
    assert _pf01(net, "trafo3", "T3-01")
    # vk atau MVA kosong
    for key in ("vk_hm", "vk_hl", "vk_ml", "mva_hv", "mva_mv", "mva_lv"):
        net = _net_trafo3()
        setattr(net.trafo3s[0], key, None)
        assert _pf01(net, "trafo3", "T3-01"), key
    # vkr >= vk
    for vkr, vk in (("vkr_hm", 12), ("vkr_hl", 20), ("vkr_ml", 8)):
        net = _net_trafo3()
        setattr(net.trafo3s[0], vkr, vk)
        assert _pf01(net, "trafo3", "T3-01"), vkr

    def sw_net(*switches):
        return Network(
            buses=[_bus("A"), _bus("B"), _bus("C", 70)],
            lines=[Line("L-01", "A", "B", 150, 10, None, 0.1, 0.4, 200, 2020)],
            switches=list(switches),
        )

    assert not _pf01(sw_net(Switch("S-01", "S", "A", "B", "bb", True, 2020)), "switch", "S-01")
    assert not _pf01(sw_net(Switch("S-01", "S", "B", "L-01", "bc", False, 2020)), "switch", "S-01")
    # ujung yang tidak ada
    assert _pf01(sw_net(Switch("S-01", "S", "A", "Z", "bb", True, 2020)), "switch", "S-01")
    assert _pf01(sw_net(Switch("S-01", "S", "Z", "L-01", "bc", True, 2020)), "switch", "S-01")
    assert _pf01(sw_net(Switch("S-01", "S", "A", "L-99", "bc", True, 2020)), "switch", "S-01")
    # saklar bus-bus antara bus dengan kV berbeda
    assert _pf01(sw_net(Switch("S-01", "S", "A", "C", "bb", True, 2020)), "switch", "S-01")
    # saklar bus-cabang yang cabangnya tidak menyentuh bus a
    assert _pf01(sw_net(Switch("S-01", "S", "C", "L-01", "bc", True, 2020)), "switch", "S-01")


def test_pf01_topologi_memblokir_aliran_daya():
    net = _net_trafo3()
    net.trafo3s[0].vk_hm = None
    plan = build_plan(net, 2026)
    assert plan.blocked and any(i.rule == "PF01" and i.k == "trafo3" for i in plan.issues)
    # elemen yang belum beroperasi tidak diperiksa mesin hitung
    net.trafo3s[0].cod = 2030
    assert not any(i.k == "trafo3" for i in build_plan(net, 2026).issues)
    net = Network(buses=[_bus("A", 150, "Slack"), _bus("B", 70)], switches=[Switch("S-01", "S", "A", "B", "bb", True, 2020)])
    plan = build_plan(net, 2026)
    assert plan.blocked and any(i.rule == "PF01" and i.k == "switch" for i in plan.issues)


def test_excel_dan_pohon_model_lama_tanpa_jenis_baru(tmp_path):
    from openpyxl import load_workbook

    from nusagrid.core.excel_io import export_csv, export_workbook, import_csv, import_workbook
    from nusagrid.core.viewmodel import Ctx, tree_groups

    d = Document()
    path = str(tmp_path / "model.xlsx")
    export_workbook(d.net, path, 2026)
    assert load_workbook(path).sheetnames == ["Info", "Bus", "Saluran", "Trafo", "Pembangkit", "Beban", "Shunt"]
    res = import_workbook(path)
    assert res.missing == [] and not [i for i in res.issues if "Saklar" in i.table or "Trafo 3" in i.table]
    paths = export_csv(d.net, str(tmp_path / "csv"))
    assert not any("Saklar" in p or "Trafo 3" in p for p in paths)
    assert import_csv(paths).missing == []
    assert [k for k, _, _ in tree_groups(d.net, Ctx(d.net, 2026))] == ["bus", "line", "trafo", "gen", "load", "cap"]
    d.create_switch("pnk", "sgk")
    d.create_trafo3("sg2", "sgk", "smb")
    groups = {k: leaves for k, _, leaves in tree_groups(d.net, Ctx(d.net, 2026))}
    assert [l.id for l in groups["switch"]] == ["S-01"] and [l.id for l in groups["trafo3"]] == ["T3-01"]


def test_patch_saluran_jadi_trafo_ikut_hapus_saklar_bc():
    from nusagrid.core.diagnose import line_to_trafo_patch

    d = Document()
    d.net.switches.append(Switch("S-01", "PMT L-01", "pnk", "L-01", "bc", True, 2020))
    d.net.switches.append(Switch("S-02", "S", "pnk", "sgk", "bb", True, 2020))
    before = d.net.to_dict()
    p = line_to_trafo_patch(d.net, d.net.get("line", "L-01"), d.year)
    assert d.apply_patches([p], "Ganti L-01 dengan trafo")
    assert d.net.get("line", "L-01") is None
    assert [s.id for s in d.net.switches] == ["S-02"]
    assert not [i for i in validate(d.net, d.year) if i.rule == "PF01"]
    assert d.undo()
    assert d.net.to_dict() == before

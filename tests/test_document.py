"""Perintah penyuntingan, undo/redo, perbaikan satu klik, dan riwayat."""
from nusagrid.core.constants import HISTORY_LIMIT
from nusagrid.core.document import EV_MODEL, EV_SELECTION, Document, name_of
from nusagrid.core.validate import validate


def _rules(doc):
    return sorted({i.rule for i in validate(doc.net, doc.year)})


def test_tambah_bus_dan_saluran():
    d = Document()
    events = []
    d.subscribe(events.append)
    bid = d.add_bus(300, 400, 0.5, 110.0)
    assert bid == "n3"
    assert d.selection == ("bus", "n3")
    b = d.net.bus("n3")
    assert (b.x, b.y, b.cod) == (250, 400, 2026)  # x-50 lalu kisi 10; COD = tahun varian
    assert EV_MODEL in events and EV_SELECTION in events
    lid = d.create_link("line", "pnk", bid)
    assert lid == "L-09"
    l = d.net.get("line", lid)
    assert l.r is None and l.cond is None and l.kv == 150
    assert "V02" in _rules(d)  # saluran baru belum punya impedansi
    assert d.message.startswith("Tambah saluran L-09 (PNK–N3)")


def test_bus_tanpa_koordinat_dan_posisi_apa_adanya():
    d = Document()
    bid = d.add_bus(300, 400)
    b = d.net.bus(bid)
    assert b.lat is None and b.lon is None and (b.x, b.y) == (250, 400)
    n = len(d.past)
    far = d.add_bus(1234.5, 333, 48.85, 2.35, from_click=False)  # posisi apa adanya: tanpa kisi dan batas diagram
    b = d.net.bus(far)
    assert (b.x, b.y, b.lat, b.lon) == (1234.5, 333, 48.85, 2.35)
    assert len(d.past) == n + 1


def test_sidik_model_tetap():
    """Sidik model contoh sama seperti sebelum peta geografis tahap 1 (lat/lon tetap data tata letak)."""
    from nusagrid.engine.postprocess import model_hash

    assert model_hash(Document().net) == "78d852818964"


def test_undo_redo_dan_batas_riwayat():
    d = Document()
    for i in range(HISTORY_LIMIT + 5):
        d.edit_field("load", "D-01", "mw", "P", str(100 + i), False, 1)
    assert len(d.past) == HISTORY_LIMIT
    assert d.net.get("load", "D-01").mw == 100 + HISTORY_LIMIT + 4
    d.undo()
    assert d.net.get("load", "D-01").mw == 100 + HISTORY_LIMIT + 3
    assert d.message.startswith("Diurungkan: Ubah P")
    d.redo()
    assert d.net.get("load", "D-01").mw == 100 + HISTORY_LIMIT + 4
    assert d.message.startswith("Diulang:")
    d.undo()
    d.edit_field("load", "D-01", "mw", "1", False, 1)
    assert d.future == []  # perubahan baru menghapus jalur ulang
    assert d.redo() is False


def test_edit_nilai_tidak_valid_dan_tidak_berubah():
    d = Document()
    n = len(d.past)
    assert d.edit_field("line", "L-01", "len", "Panjang", "abc", False, 1) is False
    assert d.message == "Nilai tidak valid untuk Panjang: abc"
    assert d.edit_field("line", "L-01", "cod", "COD", "2010,5", False, 0) is False
    assert d.edit_field("line", "L-01", "cod", "COD", "", False, 0) is False
    assert d.message == "COD tidak boleh kosong."
    assert d.edit_field("line", "L-01", "cod", "COD", "2010", False, 0) is False  # nilai sama
    assert d.edit_field("bus", "pnk", "nm", "Nama", "   ", True) is False
    assert len(d.past) == n


def test_edit_angka_indonesia():
    d = Document()
    assert d.edit_field("line", "L-01", "len", "Panjang", "1.234,5", False, 1)
    assert d.net.get("line", "L-01").len == 1234.5
    assert d.edit_field("line", "L-01", "r", "R", "", False, 3)  # kosong menjadi None
    assert d.net.get("line", "L-01").r is None
    assert "V02" in _rules(d)
    assert d.message == "Ubah R L-01 (PNK–SGK): 0,119 → kosong"


def test_ganti_konduktor_mengisi_dari_pustaka():
    d = Document()
    d.set_chip("line", "L-01", "cond", "zebra", "Konduktor")
    l = d.net.get("line", "L-01")
    assert (l.r, l.x, l.rate) == (0.033, 0.32, 500)
    assert d.message.endswith("(R, X, rating dari pustaka)")
    assert "ACSR Hawk → ACSR Zebra 2x" in d.message


def test_hapus_bus_beserta_elemen():
    d = Document()
    d.select("bus", "stg")
    assert d.delete_selected()
    assert d.net.bus("stg") is None
    assert not [l for l in d.net.lines if "stg" in (l.a, l.b)]
    assert not [g for g in d.net.gens if g.bus == "stg"]
    assert d.selection is None
    assert d.message == "Hapus bus STG beserta elemen terhubung"
    d.undo()
    assert d.net.bus("stg") is not None


def test_semua_perbaikan_satu_klik_menghilangkan_temuan():
    d = Document()
    d.create_link("line", "pnk", "stg")  # tanpa impedansi dan rating
    d.net.get("line", "L-09").kv = 275  # tegangan tidak cocok, dua bus 150 kV
    d.net.get("line", "L-09").len = 0
    seen = set()
    for _ in range(12):
        issues = [i for i in validate(d.net, d.year) if i.fix]
        if not issues:
            break
        for i in issues:
            seen.add(i.fix.key)
            assert d.apply_fix(i)
            break
    assert not [i for i in validate(d.net, d.year) if i.fix]
    assert {"fillZ", "kvToBus"} <= seen  # fillZ juga mengisi rating, seperti prototipe

    d = Document()
    d.net.get("line", "L-03").rate = None
    i = next(i for i in validate(d.net, 2026) if i.fix and i.fix.key == "fillRate")
    d.apply_fix(i)
    assert d.net.get("line", "L-03").rate == 260
    assert d.message == "Perbaiki: rating L-03 diisi 260 MVA"


def test_perbaikan_lain():
    d = Document()
    d.net.loads[0].pf = 0.7
    i = next(i for i in validate(d.net, 2026) if i.fix and i.fix.key == "pf90")
    d.apply_fix(i)
    assert d.net.loads[0].pf == 0.9

    d = Document()
    d.net.get("line", "L-01").b = "sg2"  # 150 kV ke 275 kV
    i = next(i for i in validate(d.net, 2026) if i.fix and i.fix.key == "toTrafo")
    d.apply_fix(i)
    assert d.net.get("line", "L-01") is None
    assert any(t.id == "T-03" and (t.a, t.b) == ("sg2", "pnk") for t in d.net.trafos)

    d = Document()
    d.net.bus("ktp").tp = "PQ"
    i = next(i for i in validate(d.net, 2026) if i.fix and i.fix.key == "mkSlack")
    d.apply_fix(i)
    assert d.net.bus("ktp").tp == "Slack"

    d = Document()
    d.net.get("gen", "G-01").cod = 2000
    d.net.bus("pnk").cod = 2005
    i = next(i for i in validate(d.net, 2026) if i.fix and i.fix.key == "busCod")
    d.apply_fix(i)
    assert d.net.bus("pnk").cod == 2000

    d = Document()
    d.net.bus("smb").nm = d.net.bus("pnk").nm
    i = next(i for i in validate(d.net, 2026) if i.fix and i.fix.key == "dupName")
    d.apply_fix(i)
    assert d.net.bus("smb").nm == "GI Pontianak (SMB)"


def test_pasang_elemen_dan_pindah_bus():
    d = Document(year=2030)
    assert d.attach("bess", "pnk") == ("gen", "G-25")
    g = d.net.get("gen", "G-25")
    assert (g.tp, g.mw, g.cod, g.ret) == ("bess", 25.0, 2030, 2045)
    assert d.attach("cap", "pnk") == ("cap", "K-06")  # batas Q aktif dan kompensasi reaktif contoh (spec §18.2)
    assert d.attach("load", "pnk")[0] == "load"
    assert d.move_bus("pnk", 47, 333)
    b = d.net.bus("pnk")
    assert (b.x, b.y) == (50, 330)
    assert d.move_bus("pnk", 50, 330) is False


def test_ganti_model_dan_status():
    d = Document()
    assert d.is_sample
    d.replace_model(Document().net, "Impor Excel: 10 bus", title="Berkas")
    assert not d.is_sample and d.dirty and d.title == "Berkas"
    d.mark_saved("/tmp/x.xlsx")
    assert not d.dirty and d.path == "/tmp/x.xlsx" and d.message == "Model disimpan"
    rows = d.history_rows()
    assert rows[0][1] == "Impor Excel: 10 bus" and rows[-1][3] == "base"


def test_varian_dan_nama():
    d = Document()
    d.set_year(2035)
    assert d.variant_name() == "2035 RUPTL"
    assert "COD setelah 2035" in d.message
    e = d.net.get("line", "L-01")
    assert name_of("line", e) == "L-01 (PNK–SGK)"
    assert name_of("bus", d.net.bus("pnk")) == "PNK"


def test_relayout_satu_langkah_undo():
    d = Document()
    before = {b.id: (b.x, b.y, b.w) for b in d.net.buses}
    n_past = len(d.past)
    assert d.relayout(True) == len(before)
    assert len(d.past) == n_past + 1 and d.past[-1].txt == "Tata ulang diagram"
    assert {b.id: (b.x, b.y, b.w) for b in d.net.buses} != before
    assert d.undo()
    assert {b.id: (b.x, b.y, b.w) for b in d.net.buses} == before


def test_relayout_tanpa_bus_baru_tidak_ada_langkah():
    d = Document()
    n_past = len(d.past)
    assert d.relayout(False) == 0
    assert len(d.past) == n_past



def test_geser_bus_di_luar_4000_px_tidak_terpental():
    """Model hasil impor/penataan bisa lebih lebar dari 4000 px; geser pertama tidak boleh memantulkan bus."""
    d = Document()
    d.net.buses[0].x = 6000.0
    d.net.buses[0].y = 5000.0
    bid = d.net.buses[0].id
    assert d.move_bus(bid, 6100, 5100)
    b = d.net.bus(bid)
    assert (b.x, b.y) == (6100, 5100)
    assert not d.move_bus(bid, 6100, 5100)
    d.move_bus(bid, 99999, 99999)  # tetap ada batas atas (model + margin)
    assert d.net.bus(bid).x < 99999


def test_geser_bus_batas_bawaan_4000_tetap():
    d = Document()
    bid = d.net.buses[0].id
    d.move_bus(bid, 9000, 9000)
    assert d.net.bus(bid).x <= 4000 + 400 and d.net.bus(bid).y <= 4000 + 400


def test_clone_salinan_terpisah_dan_setara():
    """Salinan undo setara dengan aslinya, dan mengubah salinan (elemen, daftar, tabel pertumbuhan) tidak menyentuh aslinya."""
    from dataclasses import fields

    from nusagrid.core.constants import KIND_ORDER

    d = Document()
    net = d.net
    net.growth = {2026: 1.0, 2030: 1.2}
    net.ignored = ("DG06:line:L-01",)
    before = net.to_dict()
    c = net.clone()
    assert c.to_dict() == before
    for k in KIND_ORDER:
        for e in c.collection(k):
            assert all(e is not o for o in net.collection(k))
            for f in fields(e):
                if isinstance(getattr(e, f.name), (int, float)) and not isinstance(getattr(e, f.name), bool):
                    setattr(e, f.name, getattr(e, f.name) + 1)
        c.collection(k).clear()
    c.growth[2030] = 9.0
    assert net.to_dict() == before


def test_fork_berbagi_elemen_dan_own_menyalin():
    """Salinan kerja perintah (fork) setara dengan aslinya dan berbagi objek elemen. Daftar dan tabel pertumbuhan
    terpisah; elemen yang diambil lewat own/own_all disalin sekali per salinan, sehingga mengubahnya tidak menyentuh
    aslinya."""
    from dataclasses import fields

    from nusagrid.core.constants import KIND_ORDER

    d = Document()
    net = d.net
    net.growth = {2026: 1.0, 2030: 1.2}
    before = net.to_dict()
    c = net.fork()
    assert c.to_dict() == before
    for k in KIND_ORDER:
        assert c.collection(k) is not net.collection(k)
        assert all(a is b for a, b in zip(c.collection(k), net.collection(k)))
    first = c.buses[0]
    owned = c.own("bus", first.id)
    assert owned is not first and c.buses[0] is owned and c.own("bus", "tidak-ada") is None
    owned.x += 10
    assert c.own("bus", first.id) is owned and c.own_all("bus")[0] is owned  # tidak disalin dua kali
    assert c.fork().own("bus", first.id) is not owned  # salinan berikutnya menyalin lagi
    for k in KIND_ORDER:
        for e in c.own_all(k):
            assert all(e is not o for o in net.collection(k))
            for f in fields(e):
                if isinstance(getattr(e, f.name), (int, float)) and not isinstance(getattr(e, f.name), bool):
                    setattr(e, f.name, getattr(e, f.name) + 1)
        c.collection(k).clear()
    c.growth[2030] = 9.0
    assert net.to_dict() == before


def test_riwayat_berbagi_elemen_yang_tidak_diubah():
    """Satu suntingan hanya menambah elemen yang diubah: model sebelum dan sesudah berbagi semua elemen lain, dan
    undo mengembalikan nilai lama."""
    d = Document()
    load = d.net.loads[0]
    other = d.net.buses[0]
    assert d.edit_field("load", load.id, "mw", "P", "123", False)
    snap = d.past[-1].snap
    assert d.net.buses[0] is other and snap.buses[0] is other
    assert d.net.get("load", load.id) is not load and snap.get("load", load.id) is load
    assert d.undo() and d.net.get("load", load.id).mw == load.mw


def test_pemeriksaan_riwayat_menangkap_perubahan_elemen_bersama(monkeypatch):
    """Perintah yang mengubah elemen bersama tanpa own merusak riwayat undo; dengan NUSAGRID_HISTORY_CHECK=1
    _commit menolaknya."""
    import pytest

    monkeypatch.setenv("NUSAGRID_HISTORY_CHECK", "1")
    d = Document()
    net = d._work()
    net.buses[0].x += 10  # salah: elemen bersama
    with pytest.raises(AssertionError, match="Network.own"):
        d._commit("uji", net)


def test_field_elemen_model_bernilai_tunggal():
    """Network.clone menyalin elemen secara dangkal; itu hanya aman selama setiap field elemen bernilai tunggal
    (teks, angka, bool, None). Field berisi daftar atau kamus harus ikut disalin di clone."""
    from dataclasses import fields

    from nusagrid.core.model import KIND_CLASS

    for kind, cls in KIND_CLASS.items():
        for f in fields(cls):
            if (kind, f.name) == ("line", "route"):
                continue  # tuple tak berubah: aman disalin dangkal; perintah selalu memasang tuple baru
            t = str(f.type)
            assert not any(w in t for w in ("list", "dict", "tuple", "set", "List", "Dict")), f"{kind}.{f.name}: {t}"


def test_route_tuple_tak_berubah():
    from nusagrid.core.model import Line

    assert isinstance(Line("L", "a", "b", 150, 1, None, None, None, None, 2026, route=[[1, 2]]).route, tuple)


def _gi_tiga_bus(d):
    d.net.buses[0].site = d.net.buses[1].site = "gx"
    d.net.buses[0].lat, d.net.buses[0].lon = 1.0, 100.0
    d.net.buses[1].lat = d.net.buses[1].lon = None
    bid = d.add_bus(300, 400)
    d.net.bus(bid).site = "gx"
    return bid


def test_pindah_gi_semua_bus():
    d = Document()
    _gi_tiga_bus(d)
    n = len(d.past)
    assert d.move_site("gx", 1.23456789, 110.5)
    assert len(d.past) == n + 1
    assert [(b.lat, b.lon) for b in d.net.buses if b.site == "gx"] == [(1.234568, 110.5)] * 3
    assert d.message == "Pindah GI GX"
    d.undo()
    assert d.net.buses[1].lat is None
    d.redo()
    n = len(d.past)
    assert d.move_site("gx", 1.23456789, 110.5) is False and len(d.past) == n
    assert d.move_site("tidak-ada", 1, 1) is False


def test_pindah_gi_bujur_tidak_pernah_180():
    d = Document()
    d.move_site(d.net.buses[0].site, 0.0, 179.9999999)
    assert d.net.buses[0].lon == -180.0


def test_rute_undo_redo():
    d = Document()
    lid = d.net.lines[0].id
    n = len(d.past)
    assert d.insert_bend(lid, 0, 1.0, 100.0)
    assert d.insert_bend(lid, 1, 2.0, 101.0)
    assert d.move_bend(lid, 0, 1.5, 100.5)
    assert d.delete_bend(lid, 1)
    assert len(d.past) == n + 4
    assert d.net.get("line", lid).route == ((1.5, 100.5),)
    for _ in range(4):
        d.undo()
    assert d.net.get("line", lid).route is None
    for _ in range(4):
        d.redo()
    assert d.net.get("line", lid).route == ((1.5, 100.5),)
    assert d.move_bend(lid, 0, 1.5, 100.5) is False
    d.delete_bend(lid, 0)
    assert d.net.get("line", lid).route is None


def test_indeks_belok_di_luar_rentang():
    d = Document()
    lid = d.net.lines[0].id
    n = len(d.past)
    assert d.move_bend(lid, 0, 1, 1) is False
    assert d.delete_bend(lid, 0) is False
    assert d.insert_bend(lid, 1, 1, 1) is False
    assert d.insert_bend(lid, -1, 1, 1) is False
    d.insert_bend(lid, 0, 1, 1)
    assert d.move_bend(lid, -1, 2, 2) is False and d.delete_bend(lid, -1) is False
    assert d.move_bend(lid, 1, 2, 2) is False and d.delete_bend(lid, 1) is False
    assert d.insert_bend("tidak-ada", 0, 1, 1) is False
    assert len(d.past) == n + 1


def test_tambah_bus_ke_gi():
    d = Document()
    src = d.net.buses[0]
    bid = d.add_bus_to_site(src.id)
    b = d.net.bus(bid)
    assert (b.site, b.lat, b.lon, b.kv) == (src.site, src.lat, src.lon, 150)
    assert d.selection == ("bus", bid)
    assert d.message == f"Tambah bus {bid.upper()} di GI {src.site.upper()}"
    for o in d.net.buses:
        if o.id != bid:
            assert not (abs(o.y - b.y) < 80 and o.x < b.x + b.w and b.x < o.x + o.w)
    b2_id = d.add_bus_to_site(bid)
    b2 = d.net.bus(b2_id)
    assert b2.y > b.y and (b2.y - b.y) % 80 == 0  # turun per 80 px sampai kosong
    assert not any(o.id != b2_id and abs(o.y - b2.y) < 80 and o.x < b2.x + b2.w and b2.x < o.x + o.w for o in d.net.buses)


def test_tambah_bus_ke_gi_tanpa_koordinat():
    d = Document()
    bid = d.add_bus(300, 400)
    b = d.net.bus(bid)
    new_id = d.add_bus_to_site(bid)
    new = d.net.bus(new_id)
    assert new.site == b.site and new.lat is None and new.lon is None


def test_pilih_profil_divalidasi_dan_bisa_diundo():
    doc = Document()
    d = doc.net.loads[0]
    assert not doc.set_chip("load", d.id, "prof", "tip-pv", "Profil")  # jenis tidak cocok
    assert not doc.set_chip("load", d.id, "prof", "hilang", "Profil")
    assert doc.net.get("load", d.id).prof is None and not doc.past
    assert doc.set_chip("load", d.id, "prof", "tip-rumah", "Profil")
    assert doc.net.get("load", d.id).prof == "tip-rumah"
    assert doc.past[-1].txt == f"Ubah Profil {d.nm}: bawaan → Rumah tangga"
    assert doc.set_chip("load", d.id, "prof", None, "Profil")
    assert doc.undo() and doc.net.get("load", d.id).prof == "tip-rumah"
    assert doc.undo() and doc.net.get("load", d.id).prof is None
    g = next(g for g in doc.net.gens if g.tp != "bess")
    assert doc.set_chip("gen", g.id, "prof", "tip-pv", "Profil")

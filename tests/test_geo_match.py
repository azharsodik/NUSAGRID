"""Pencocokan fitur KML/GeoJSON dengan GI dan saluran model, rencana impor, dan penerapan satu langkah riwayat."""
import dataclasses

from nusagrid.core.document import Document
from nusagrid.core.geo import normalize_geo
from nusagrid.core.geo_files import GeoFeature
from nusagrid.core.geo_match import ENDPOINT_M, GeoImportPlan, build_import_plan, norm_name
from nusagrid.core.route import site_coords
from nusagrid.core.sample import init_model

M_PER_DEG = 111_194.9  # meter per derajat lintang (bumi bulat 6.371 km)


def pt(name, lat, lon, **props):
    return GeoFeature("point", name, dict(props), ((lat, lon),))


def ln(name, coords, **props):
    return GeoFeature("line", name, dict(props), tuple(coords))


def near(p, m):
    """Titik `m` meter di utara `p`."""
    return (p[0] + m / M_PER_DEG, p[1])


def _ends(net, line):
    bm = net.bus_map()
    sc = site_coords(net)
    sa, sb = bm[line.a].site, bm[line.b].site
    return sa, sb, sc[sa], sc[sb]


def _mid(A, B):
    return ((A[0] + B[0]) / 2 + 0.1, (A[1] + B[1]) / 2)


def test_norm_name():
    assert norm_name("GI Pontianak 150 kV") == "pontianak"
    assert norm_name("GITET  Sambas") == "sambas"
    assert norm_name("Gardu Induk Ketapang 70kV") == "ketapang"
    assert norm_name("Giri Mulya") == "giri mulya"
    assert norm_name("  gi   SINGKAWANG  ") == "singkawang"
    assert norm_name("GI") == ""


def test_point_cocok_lewat_nama_kode_dan_bus():
    net = init_model()
    plan = build_import_plan(net, [pt("GI Pontianak 150 kV", -0.05, 109.30), pt("SGK", 0.92, 109.0)])
    assert plan.sites["pnk"] == (-0.05, 109.30) and "sgk" in plan.sites and plan.site_matches == 2
    assert plan.overwritten_sites == ["PNK", "SGK"]  # contoh sudah berkoordinat, selisih > 1 m
    # nama bus ("Sesco 150 kV" -> "sesco") dan nama GI di SITE ("Titik interkoneksi Sesco")
    plan = build_import_plan(net, [pt("Sesco", 1.06, 110.05)])
    assert set(plan.sites) == {"ses"}
    plan = build_import_plan(net, [pt("Titik Interkoneksi Sesco", 1.06, 110.05)])
    assert set(plan.sites) == {"ses"}
    assert plan.unmatched == [] and plan.ambiguous == []


def test_nama_contoh_tidak_bentrok_antar_gi():
    """Setiap GI contoh dikenali lewat kode, nama SITE, dan nama busnya tanpa bentrok dengan GI lain."""
    net = init_model()
    for b in net.buses:
        plan = build_import_plan(net, [pt(b.nm, 0.5, 110.5)])
        assert list(plan.sites) == [b.site], b.nm
        assert plan.ambiguous == []


def test_point_ambigu_tidak_diterapkan():
    net = init_model()
    net.bus("pnk").nm = "Sungai Raya"
    net.bus("ktp").nm = "GI Sungai Raya 150 kV"
    plan = build_import_plan(net, [pt("Sungai Raya", -0.1, 109.4)])
    assert plan.sites == {} and plan.ambiguous == ["Sungai Raya"]
    assert plan.site_matches == 0 and plan.is_empty()
    assert "Ambigu (1): Sungai Raya." in plan.summary_lines()


def test_point_ganda_berbeda_koordinat_tidak_diterapkan():
    net = init_model()
    plan = build_import_plan(net, [pt("Pontianak", -0.05, 109.30), pt("Pontianak", -0.06, 109.31)])
    assert "pnk" not in plan.sites and plan.duplicates == ["Pontianak"] and plan.site_matches == 0
    assert "Ganda (1): Pontianak." in plan.summary_lines()
    plan = build_import_plan(net, [pt("Pontianak", -0.05, 109.30), pt("GI Pontianak", -0.05, 109.30)])
    assert plan.sites == {"pnk": (-0.05, 109.30)} and plan.duplicates == [] and plan.site_matches == 1


def test_point_tidak_berubah_tidak_masuk_rencana():
    """Selisih 1 m atau kurang bukan perubahan (Ruling N), tetapi tetap dihitung cocok."""
    net = init_model()
    plan = build_import_plan(net, [pt("Pontianak", *near((-0.03, 109.34), 0.5))])
    assert plan.site_matches == 1 and plan.sites == {} and plan.overwritten_sites == [] and plan.is_empty()
    plan = build_import_plan(net, [pt("Pontianak", *near((-0.03, 109.34), 3))])
    assert plan.overwritten_sites == ["PNK"] and not plan.is_empty()


def test_point_tanpa_koordinat_model_tidak_ditimpa():
    net = init_model()
    for b in net.buses:
        if b.site == "sgk":
            b.lat = b.lon = None
    plan = build_import_plan(net, [pt("Singkawang", 0.9123456789, 108.99)])
    assert plan.sites == {"sgk": (0.912346, 108.99)} and plan.overwritten_sites == []


def test_linestring_lewat_id_dibalik_dan_ujung_dibuang():
    net = init_model()
    l = net.lines[0]
    _, _, A, B = _ends(net, l)
    mid = _mid(A, B)
    # titik ujung 10 m dari GI (dibuang), arah B -> A (dibalik)
    feats = [ln(l.id.lower(), (near(B, 10), mid, near(A, 10)))]
    plan = build_import_plan(net, feats)
    assert plan.routes[l.id] == (normalize_geo(*mid),) and plan.line_matches == 1 and plan.circuits == 1
    assert plan.overwritten_lines == [] and plan.unmatched == []
    assert ENDPOINT_M == 50.0


def test_linestring_lewat_props_kode_dan_id():
    net = init_model()
    l = net.lines[2]
    _, _, A, B = _ends(net, l)
    mid = _mid(A, B)
    for props in ({"kode": l.id}, {"id": l.id.lower()}):
        plan = build_import_plan(net, [ln("Jalur tanpa nama baku", (A, mid, B), **props)])
        assert plan.routes == {l.id: (normalize_geo(*mid),)}


def test_ujung_jauh_menjadi_titik_belok():
    net = init_model()
    l = net.lines[0]
    _, _, A, B = _ends(net, l)
    mid = _mid(A, B)
    far = near(A, 200)
    plan = build_import_plan(net, [ln(l.id, (far, mid, B))])
    assert plan.routes[l.id] == (normalize_geo(*far), normalize_geo(*mid))
    # tepat di bawah batas 50 m tetap dibuang
    plan = build_import_plan(net, [ln(l.id, (near(A, 49), mid, near(B, 49)))])
    assert plan.routes[l.id] == (normalize_geo(*mid),)


def test_pasangan_gi_beberapa_sirkuit():
    net = init_model()
    l1 = net.get("line", "L-01")  # pnk - sgk
    net.lines.append(dataclasses.replace(l1, id="L-09", ckt=2))
    _, _, A, B = _ends(net, l1)
    mid = _mid(A, B)
    expected = {"L-01": (normalize_geo(*mid),), "L-09": (normalize_geo(*mid),)}
    for feat in (ln("Pontianak - Singkawang", (A, mid, B)),
                 ln("Jalur SUTT", (A, mid, B), dari="PNK", ke="SGK"),
                 ln("Jalur SUTT", (A, mid, B), **{"from": "GI Pontianak", "to": "GI Singkawang 275 kV"}),
                 ln("GI Singkawang ke GI Pontianak", (B, mid, A)),  # pasangan terbalik, arah juga terbalik
                 ln("Pontianak – Singkawang", (A, mid, B)),
                 ln("Pontianak to Singkawang", (A, mid, B))):
        plan = build_import_plan(net, [feat])
        assert plan.routes == expected, feat.name
        assert plan.line_matches == 1 and plan.circuits == 2
        assert "1 rute cocok untuk 2 saluran." in plan.summary_lines()


def test_pemisah_tanpa_spasi_tidak_memotong_nama():
    net = init_model()
    l = net.get("line", "L-01")
    _, _, A, B = _ends(net, l)
    plan = build_import_plan(net, [ln("Pontianak-Singkawang", (A, _mid(A, B), B))])
    assert plan.routes == {} and plan.unmatched == ["Pontianak-Singkawang"]


def test_ujung_ambigu_membuat_linestring_ambigu():
    net = init_model()
    net.bus("sgk").nm = "Sungai Raya"
    net.bus("ktp").nm = "Sungai Raya"
    l = net.get("line", "L-01")
    _, _, A, B = _ends(net, l)
    plan = build_import_plan(net, [ln("Pontianak - Sungai Raya", (A, _mid(A, B), B))])
    assert plan.routes == {} and plan.ambiguous == ["Pontianak - Sungai Raya"] and plan.unmatched == []


def test_linestring_ganda_tidak_diterapkan():
    net = init_model()
    l = net.get("line", "L-01")
    _, _, A, B = _ends(net, l)
    mid = _mid(A, B)
    plan = build_import_plan(net, [ln("L-01", (A, mid, B)), ln("Pontianak - Singkawang", (A, near(mid, 500), B))])
    assert plan.routes == {} and plan.duplicates == ["L-01", "Pontianak - Singkawang"] and plan.line_matches == 0
    # dua LineString identik: diterapkan satu kali, tanpa ganda
    plan = build_import_plan(net, [ln("L-01", (A, mid, B)), ln("l-01", (A, mid, B))])
    assert plan.routes == {"L-01": (normalize_geo(*mid),)} and plan.duplicates == [] and plan.line_matches == 1


def test_gi_tanpa_koordinat_diisi_dari_ujung_rute():
    net = init_model()
    l = net.get("line", "L-01")
    _, sb, A, B = _ends(net, l)
    assert sb == "sgk"
    for b in net.buses:
        if b.site == sb:
            b.lat = b.lon = None
    mid = _mid(A, B)
    end = (0.9512345678, 109.0)
    for coords in ((A, mid, end), (end, mid, A)):
        plan = build_import_plan(net, [ln(l.id, coords)])
        assert plan.sites == {sb: normalize_geo(*end)}
        assert plan.filled_from_route == ["SGK"]
        assert plan.routes[l.id] == (normalize_geo(*mid),)  # ujung itu tidak menjadi titik belok
        assert any(s.startswith("Koordinat GI diisi dari ujung rute: SGK") for s in plan.summary_lines())


def test_point_diterapkan_sebelum_ujung_rute():
    """Point mengisi GI yang belum berkoordinat lebih dulu; ujung rute tidak dipakai untuk GI itu."""
    net = init_model()
    for b in net.buses:
        if b.site == "sgk":
            b.lat = b.lon = None
    l = net.get("line", "L-01")
    A = site_coords(net)["pnk"]
    P = (0.91, 108.99)
    mid = _mid(A, P)
    plan = build_import_plan(net, [ln(l.id, (A, mid, near(P, 10))), pt("Singkawang", *P)])
    assert plan.sites == {"sgk": P} and plan.filled_from_route == []
    assert plan.routes[l.id] == (normalize_geo(*mid),)


def test_tidak_cocok_dan_ringkasan():
    net = init_model()
    plan = build_import_plan(net, [pt("Antah Berantah", 0.0, 110.0), ln("X - Y", ((0.0, 110.0), (0.1, 110.1)))],
                             ["1 Polygon dilewati."])
    assert plan.unmatched == ["Antah Berantah", "X - Y"]
    lines = plan.summary_lines()
    assert lines[0] == "0 GI cocok, 0 akan ditimpa."
    assert lines[1] == "0 rute cocok untuk 0 saluran."
    assert "Tidak cocok (2): Antah Berantah, X - Y." in lines
    assert not any(s.startswith(("Ambigu", "Ganda", "Koordinat GI")) for s in lines)
    assert plan.warnings == ["1 Polygon dilewati."] and plan.is_empty()


def test_ringkasan_tidak_cocok_paling_banyak_20_nama():
    net = init_model()
    plan = build_import_plan(net, [pt(f"P{i}", 0.0, 110.0) for i in range(25)])
    names = ", ".join(f"P{i}" for i in range(20))
    assert f"Tidak cocok (25): {names}, dan 5 lainnya." in plan.summary_lines()


def test_koordinat_tidak_sah_dilewati():
    net = init_model()
    plan = build_import_plan(net, [pt("Pontianak", 95.0, 109.0)])
    assert plan.sites == {} and plan.site_matches == 0
    assert plan.warnings == ["Pontianak: koordinat tidak sah, dilewati."]


def _roundtrip_features(net):
    sc = site_coords(net)
    bm = net.bus_map()
    feats = [pt(s.upper(), *c) for s, c in sc.items()]
    for l in net.lines:
        a, b = bm[l.a].site, bm[l.b].site
        feats.append(ln(l.id, (sc[a], *(l.route or ()), sc[b]), dari=a.upper(), ke=b.upper()))
    return feats


def test_bolak_balik_tanpa_perubahan():
    """Ruling N: berkas yang sama dengan model -> penghitung > 0, rencana kosong, tidak ada yang ditimpa."""
    net = init_model()
    net.get("line", "L-03").route = ((0.2, 109.9), (0.15, 110.3))
    plan = build_import_plan(net, _roundtrip_features(net))
    assert plan.site_matches == len(site_coords(net)) == 8
    assert plan.line_matches == len(net.lines) and plan.circuits == len(net.lines)
    assert plan.is_empty() and plan.sites == {} and plan.routes == {}
    assert plan.overwritten_sites == [] and plan.overwritten_lines == []
    assert plan.unmatched == [] and plan.ambiguous == [] and plan.duplicates == []
    assert plan.summary_lines()[:2] == ["8 GI cocok, 0 akan ditimpa.", "8 rute cocok untuk 8 saluran."]


def test_rute_ditimpa_dan_rute_lurus():
    net = init_model()
    l = net.get("line", "L-03")
    l.route = ((0.2, 109.9),)
    _, _, A, B = _ends(net, l)
    plan = build_import_plan(net, [ln("L-03", (A, B))])  # garis lurus menggantikan rute bertitik belok
    assert plan.routes == {"L-03": ()} and plan.overwritten_lines == ["L-03"]
    assert "Rute yang akan ditimpa (1): L-03." in plan.summary_lines()
    # saluran tanpa titik belok yang mendapat rute baru tidak dihitung ditimpa
    l2 = net.get("line", "L-04")
    _, _, A2, B2 = _ends(net, l2)
    plan = build_import_plan(net, [ln("L-04", (A2, _mid(A2, B2), B2))])
    assert "L-04" in plan.routes and plan.overwritten_lines == []


def test_rencana_tidak_mengubah_model():
    net = init_model()
    before = net.to_dict()
    l = net.get("line", "L-01")
    _, _, A, B = _ends(net, l)
    build_import_plan(net, [pt("Pontianak", -0.05, 109.30), ln("L-01", (A, _mid(A, B), B))])
    assert net.to_dict() == before


def test_rencana_kosong():
    plan = GeoImportPlan()
    assert plan.is_empty()
    assert plan.summary_lines() == ["0 GI cocok, 0 akan ditimpa.", "0 rute cocok untuk 0 saluran."]


def test_terapkan_satu_langkah_riwayat():
    doc = Document(init_model(), title="Kalbar", sample=False)
    l = doc.net.get("line", "L-01")
    _, _, A, B = _ends(doc.net, l)
    mid = _mid(A, B)
    before = doc.net.to_dict()
    plan = build_import_plan(doc.net, [pt("Pontianak", -0.05, 109.30), ln("L-01", ((-0.05, 109.30), mid, B))])
    n = len(doc.past)
    assert not doc.dirty
    assert doc.apply_geo_import(plan, "jalur.kml")
    assert len(doc.past) == n + 1 and doc.past[-1].txt == "Impor lokasi dan rute jalur.kml"
    assert doc.dirty and doc.message == "Impor lokasi dan rute jalur.kml"
    assert all((b.lat, b.lon) == (-0.05, 109.30) for b in doc.net.buses if b.site == "pnk")
    assert doc.net.get("line", "L-01").route == (normalize_geo(*mid),)
    doc.undo()
    assert doc.net.to_dict() == before
    assert doc.net.get("line", "L-01").route is None
    assert not doc.apply_geo_import(build_import_plan(doc.net, []), "kosong.kml")
    assert len(doc.past) == n


def test_terapkan_mengisi_semua_bus_gi_dan_rute_lurus_menjadi_none():
    doc = Document()
    net = doc.net
    for b in net.buses:
        if b.site == "sgk":  # bus sgk dan sg2
            b.lat = b.lon = None
    net.get("line", "L-03").route = ((0.2, 109.9),)
    sc = site_coords(net)
    end = (0.95, 109.0)
    plan = build_import_plan(net, [ln("L-02", (end, sc["smb"])), ln("L-03", (sc["pnk"], sc["sgg"]))])
    assert plan.sites == {"sgk": end}
    assert plan.routes == {"L-03": ()}  # L-02 lurus sama dengan model (None): tidak masuk rencana
    assert doc.apply_geo_import(plan, "a.geojson")
    assert [(b.lat, b.lon) for b in doc.net.buses if b.site == "sgk"] == [end, end]
    assert doc.net.get("line", "L-02").route is None
    assert doc.net.get("line", "L-03").route is None  # tuple kosong disimpan sebagai None, sama dengan _set_route
    doc.undo()
    assert doc.net.get("line", "L-03").route == ((0.2, 109.9),)
    assert all(b.lat is None for b in doc.net.buses if b.site == "sgk")


def test_dari_berkas_geojson(tmp_path):
    import json
    from nusagrid.core.geo_files import read_geo_file
    p = tmp_path / "jalur.geojson"
    p.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"nama": "GI Pontianak"},
         "geometry": {"type": "Point", "coordinates": [109.30, -0.05]}},
        {"type": "Feature", "properties": {"nama": "Saluran", "dari": "PNK", "ke": "SGK"},
         "geometry": {"type": "LineString", "coordinates": [[109.30, -0.05], [109.2, 0.5], [108.99, 0.91]]}},
    ]}), encoding="utf-8")
    feats, warnings = read_geo_file(str(p))
    doc = Document()
    plan = build_import_plan(doc.net, feats, warnings)
    assert plan.sites == {"pnk": (-0.05, 109.30)} and plan.routes == {"L-01": ((0.5, 109.2),)}
    assert doc.apply_geo_import(plan, p.name) and doc.past[-1].txt == "Impor lokasi dan rute jalur.geojson"


def test_id_dan_pasangan_identik_saluran_dihitung_sekali():
    """Fitur ID dan fitur pasangan GI dengan geometri sama: setiap saluran diproses sekali."""
    net = init_model()
    l1 = net.get("line", "L-01")
    l1.route = ((0.3, 109.0),)
    net.lines.append(dataclasses.replace(l1, id="L-09", ckt=2))
    _, _, A, B = _ends(net, l1)
    mid = _mid(A, B)
    coords = (A, mid, B)
    plan = build_import_plan(net, [ln("L-01", coords), ln("Pontianak - Singkawang", coords)])
    route = (normalize_geo(*mid),)
    assert plan.routes == {"L-01": route, "L-09": route}
    assert plan.line_matches == 2 and plan.circuits == 2 and plan.duplicates == []
    assert plan.overwritten_lines == ["L-01", "L-09"]
    lines = plan.summary_lines()
    assert "2 rute cocok untuk 2 saluran." in lines
    assert "Rute yang akan ditimpa (2): L-01, L-09." in lines


def test_ringkasan_membatasi_nama_gi_dari_ujung_rute():
    plan = GeoImportPlan(filled_from_route=[f"G{i:02d}" for i in range(23)])
    line = plan.summary_lines()[-1]
    assert line == ("Koordinat GI diisi dari ujung rute: " + ", ".join(plan.filled_from_route[:20])
                    + ", dan 3 lainnya.")


def test_norm_name_nama_utilitas_indonesia():
    """Tegangan di depan atau di belakang nama diabaikan; awalan "GI." dan bentuk Unicode NFD ikut dikenali."""
    for s in ("GI 150 kV Pontianak", "GI Pontianak 150/20 kV", "PONTIANAK (150 kV)", "GI. Pontianak",
              "GI (150 kV) Pontianak", "Pontianak 150 / 20kV", "GI Pontianak 70,5 kV"):
        assert norm_name(s) == "pontianak", s
    assert norm_name("GITET 500kV Ungaran") == "ungaran"
    assert norm_name("Gardu Induk. 150 kV Ungaran") == "ungaran"
    assert norm_name("GI Pe\u0301tak") == norm_name("GI P\u00e9tak") == "p\u00e9tak"   # NFD == NFC
    # nama yang hanya berisi tegangan tidak menjadi kosong (agar tidak cocok dengan apa pun)
    assert norm_name("150 kV") == "150 kv"
    assert norm_name("GI 150 kV") == "150 kv"
    assert norm_name("GI 150/20 kV") == "150/20 kv"


def test_point_dan_pasangan_dengan_tegangan_di_depan_nama():
    net = init_model()
    plan = build_import_plan(net, [pt("GI 150 kV Pontianak", -0.05, 109.30), pt("GITET 275kV Singkawang", 0.92, 109.0)])
    assert set(plan.sites) == {"pnk", "sgk"} and plan.unmatched == [] and plan.ambiguous == []
    l = net.get("line", "L-01")
    _, _, A, B = _ends(net, l)
    mid = _mid(A, B)
    for name in ("SUTT 150 kV Pontianak - Singkawang", "GI Pontianak 150/20 kV - GI Singkawang (150 kV)"):
        plan = build_import_plan(net, [ln(name, (A, mid, B))])
        assert plan.routes.get("L-01") == (normalize_geo(*mid),), name
        assert plan.unmatched == []


def _no_coords(net):
    for b in net.buses:
        b.lat = b.lon = None


def test_kedua_ujung_tanpa_koordinat_arah_dari_pasangan_nama():
    """Kedua GI ujung belum berkoordinat: arah LineString diambil dari urutan pasangan nama, bukan dari a->b."""
    net = init_model()
    l = net.get("line", "L-01")
    sa, sb, A, B = _ends(net, l)
    assert (sa, sb) == ("pnk", "sgk")
    _no_coords(net)
    mid = _mid(A, B)
    # digambar dari SGK ke PNK, dinamai "SGK - PNK"
    for f in (ln("SGK - PNK", (B, mid, A)), ln("Singkawang ke Pontianak", (B, mid, A)),
              ln("PNK - SGK", (A, mid, B))):
        plan = build_import_plan(net, [f])
        assert plan.sites["pnk"] == normalize_geo(*A), f.name
        assert plan.sites["sgk"] == normalize_geo(*B), f.name
        assert plan.routes["L-01"] == (normalize_geo(*mid),)


def test_kedua_ujung_tanpa_koordinat_arah_dari_id_dan_dari_ke():
    net = init_model()
    l = net.get("line", "L-01")
    _, _, A, B = _ends(net, l)
    _no_coords(net)
    mid = _mid(A, B)
    for f in (ln("L-01", (B, mid, A), dari="SGK", ke="PNK"), ln("x", (B, mid, A), kode="L-01", From="Singkawang", to="GI Pontianak"),
              ln("L-01", (A, mid, B), dari="PNK", ke="SGK")):
        plan = build_import_plan(net, [f])
        assert plan.sites["pnk"] == normalize_geo(*A), f.props
        assert plan.sites["sgk"] == normalize_geo(*B), f.props
    # ID tanpa dari/ke: urutan tidak diketahui, LineString dianggap dari a ke b (perilaku lama)
    plan = build_import_plan(net, [ln("L-01", (B, mid, A))])
    assert plan.sites["pnk"] == normalize_geo(*B) and plan.sites["sgk"] == normalize_geo(*A)


def test_dari_ke_berupa_kode_bus():
    """Ekspor NUSAGRID menulis dari/ke sebagai kode bus; kode bus yang berbeda dari kode GI tetap dikenali."""
    net = init_model()
    ren = {"pnk": "b101", "sgk": "b202", "sg2": "b203"}
    for b in net.buses:
        if b.id in ren:
            b.id = ren[b.id]
    for l in net.lines:
        l.a, l.b = ren.get(l.a, l.a), ren.get(l.b, l.b)
    sc = site_coords(net)
    A, B = sc["pnk"], sc["sgk"]
    mid = _mid(A, B)
    plan = build_import_plan(net, [ln("rute 1", (A, mid, B), dari="B101", ke="b202")])
    assert plan.unmatched == [] and plan.ambiguous == []
    assert plan.routes.get("L-01") == (normalize_geo(*mid),)
    assert build_import_plan(net, [pt("B101", -0.05, 109.30)]).sites == {"pnk": (-0.05, 109.30)}

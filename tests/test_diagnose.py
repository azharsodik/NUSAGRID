"""Pemeriksa model cerdas: kerangka detektor dan detektor tegangan DG01, DG02, DG03."""
from nusagrid.core import diagnose as diagnose_mod
from nusagrid.core.diagnose import Thresholds, diagnose, kv_votes, line_kv_patch, line_to_trafo_patch
from nusagrid.core.document import Document
from nusagrid.core.model import Bus, Line, Load, Trafo
from nusagrid.core.sample import init_model
from nusagrid.core.validate import Issue, validate


def dg(issues, rule):
    return [i for i in issues if i.rule == rule]


def _feeder(net, trafo=True):
    """Tambah jaringan 20 kV kecil: segitiga d1-d2-d3, dipasok dari PNK lewat trafo 150/20 kV (opsional)."""
    net.buses += [
        Bus("d1", "GH D1", 20, "PQ", 2020),
        Bus("d2", "GH D2", 20, "PQ", 2020),
        Bus("d3", "GH D3", 20, "PQ", 2020),
    ]
    net.lines += [
        Line("L-21", "d1", "d2", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
        Line("L-22", "d2", "d3", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
        Line("L-23", "d1", "d3", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
    ]
    if trafo:
        net.trafos.append(Trafo("T-21", "Trafo PNK/D1", "pnk", "d1", 60, 12.5, 2020, kv_hv=150, kv_lv=20))
    return net


def test_thresholds_bawaan():
    th = Thresholds()
    assert (th.param_dev, th.param_match, th.kv_rating_tol, th.vk_min, th.vk_max) == (0.25, 0.05, 0.10, 4.0, 20.0)
    assert (th.len_min_ratio, th.len_max_ratio, th.len_suggest, th.rate_ratio) == (0.95, 2.5, 1.15, 2.0)
    assert th.scale_factors == (1e3, 1e-3, 1e2, 1e-2)


def test_model_contoh_tanpa_temuan_palsu():
    for year in (2026, 2030, 2035):
        bad = [i for i in diagnose(init_model(), year) if i.confidence in ("tinggi", "sedang")]
        assert bad == [], [(i.rule, i.id, i.msg) for i in bad]
        bad = [i for i in diagnose(_feeder(init_model()), year) if i.confidence in ("tinggi", "sedang")]
        assert bad == [], [(i.rule, i.id, i.msg) for i in bad]


def test_dg01_bus_salah_kv_ditunjuk_dan_patch_mengembalikan():
    # bus 20 kV dengan dua saluran 20 kV dan tanpa trafo; kV-nya diganti menjadi 150
    net = _feeder(init_model())
    net.bus("d2").kv = 150
    (i,) = dg(diagnose(net, 2026), "DG01")
    assert i.id == "d2" and i.k == "bus" and i.confidence == "tinggi" and i.sev == "caution"
    assert i.patch.ops[0].new == 20 and i.patch.ops[0].old == 150 and i.patch.ops[0].field == "kv"
    assert dg(diagnose(net, 2026), "DG02") == []  # dijelaskan oleh DG01, tidak tampil terpisah
    assert dg(diagnose(net, 2026), "DG03") == []
    assert set(i.explains) >= {("line", "L-21"), ("line", "L-22")}
    assert i.ignore_key == "DG01|bus|d2|kv=150"
    assert i.evidence and all(isinstance(s, str) for s in i.evidence)
    assert i.msg == "Bus D2 tercatat 150 kV, tetangganya 20 kV"
    votes = kv_votes(net, "d2", 2026)
    assert len(votes[20]) == 4 and 150 not in votes

    d = Document(net)
    assert d.apply_patches([i.patch], "Perbaiki DG01")
    assert d.net.bus("d2").kv == 20
    assert diagnose(d.net, 2026) == []


def test_dg01_trafo_berating_memberi_suara():
    net = _feeder(init_model())
    net.bus("d1").kv = 150  # d1 juga tersambung trafo 150/20 dari PNK
    votes = kv_votes(net, "d1", 2026)
    assert any("T-21" in s for s in votes[20])
    (i,) = dg(diagnose(net, 2026), "DG01")
    assert i.id == "d1" and i.confidence == "tinggi" and i.patch.ops[0].new == 20
    # trafo tanpa rating tidak memberi suara
    net.trafos[-1].kv_hv = net.trafos[-1].kv_lv = None
    assert not any("T-21" in s for v in kv_votes(net, "d1", 2026).values() for s in v)


def test_dg01_bukti_bertentangan_berkeyakinan_sedang():
    net = _feeder(init_model())
    net.lines.append(Line("L-X", "pnk", "d2", 20, 5.0, None, 0.2, 0.3, 10.0, 2020))
    net.bus("d2").kv = 150  # PNK 150 kV memberi satu suara untuk 150
    (i,) = dg(diagnose(net, 2026), "DG01")
    assert i.id == "d2" and i.confidence == "sedang" and i.patch.ops[0].new == 20
    assert ("line", "L-X") in i.explains
    assert dg(diagnose(net, 2026), "DG02") == []  # L-X (20 kV di antara dua bus 150 kV) dijelaskan DG01


def _bus_g(net, n_trafo):
    """Bus G 150 kV dengan dua saluran 20 kV (ke bus 20 kV) dan n_trafo trafo berating 150/20 kV ke bus 20 kV."""
    net.buses += [Bus("g", "GI G", 150, "PQ", 2020), Bus("e1", "GH E1", 20, "PQ", 2020), Bus("e2", "GH E2", 20, "PQ", 2020)]
    net.lines += [
        Line("L-31", "g", "e1", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
        Line("L-32", "g", "e2", 20, 5.0, None, 0.2, 0.3, 10.0, 2020),
    ]
    for k in range(n_trafo):
        net.buses.append(Bus(f"f{k}", f"GH F{k}", 20, "PQ", 2020))
        net.trafos.append(Trafo(f"T-3{k}", f"Trafo G/F{k}", "g", f"f{k}", 60, 12.5, 2020, kv_hv=150, kv_lv=20))
    return net


def test_dg01_trafo_berating_tidak_kalah_oleh_suara_ganda_saluran():
    # Aturan: keyakinan DG01 dihitung dari cabang berbeda, bukan jumlah suara (satu saluran memberi dua
    # suara, trafo berating satu). Tinggi bila tidak ada cabang yang mendukung kV bus; sedang hanya bila
    # cabang untuk M lebih dari dua kali cabang untuk kV bus.
    # a3: dua trafo 150/20 melawan dua saluran 20 kV -> 2 lawan 2 cabang, tidak ada temuan sedang/tinggi.
    net = _bus_g(init_model(), 2)
    assert not [q for q in diagnose(net, 2026) if q.confidence in ("tinggi", "sedang")]
    assert not [q for q in dg(diagnose(net, 2026), "DG01") if q.id == "g"]
    # a2: satu trafo melawan dua saluran -> 2 lawan 1 cabang, bukan mayoritas tegas: tidak ada temuan DG01
    # (rendah pun tidak, karena ada cabang yang mendukung 150 kV).
    net = _bus_g(init_model(), 1)
    assert not [q for q in dg(diagnose(net, 2026), "DG01") if q.id == "g"]
    assert not [q for q in diagnose(net, 2026) if q.confidence in ("tinggi", "sedang")]


def test_dg01_bus_ujung_salah_tetap_tinggi():
    # a4: SGG (tiga saluran 150 kV pada 2026) salah tercatat 20 kV: semua cabang menunjuk 150 kV
    net = init_model()
    net.bus("sgg").kv = 20
    (i,) = dg(diagnose(net, 2026), "DG01")
    assert i.id == "sgg" and i.confidence == "tinggi" and i.patch.ops[0].new == 150
    assert not [q for q in diagnose(net, 2026) if q.rule != "DG01" and q.confidence in ("tinggi", "sedang")]


def test_explains_memakai_jenis_dan_id(monkeypatch):
    # id hanya unik per jenis: bus "L-21" tidak boleh ikut dibuang karena DG01 menjelaskan saluran L-21
    net = _feeder(init_model())
    net.bus("d2").kv = 150
    net.buses.append(Bus("L-21", "GI kembar", 20, "PQ", 2020))

    def fake(ctx):
        return [
            Issue("info", "DGX", "uji", "uji", "bus", "L-21", confidence="rendah"),
            Issue("info", "DGX", "uji", "uji", "line", "L-21", confidence="rendah"),
        ]

    monkeypatch.setattr(diagnose_mod, "DERIVED_DETECTORS", diagnose_mod.DERIVED_DETECTORS + (fake,))
    got = [(q.k, q.id) for q in dg(diagnose(net, 2026), "DGX")]
    assert got == [("bus", "L-21")]


def test_dg01_satu_sumber_bukti_berkeyakinan_rendah():
    # Review Focus 1: bus dengan satu saluran hanya punya satu sumber bukti
    net = init_model()
    net.buses.append(Bus("x", "GI X", 20, "PQ", 2020))
    net.lines.append(Line("L-X", "pnk", "x", 150, 5.0, None, 0.1, 0.4, 100.0, 2020))
    (i,) = dg(diagnose(net, 2026), "DG01")
    assert i.id == "x" and i.confidence == "rendah" and i.sev == "info"
    assert i.patch.ops[0].new == 150
    assert not [q for q in diagnose(net, 2026) if q.confidence == "tinggi"]


def test_bus_terisolasi_tidak_galat():
    net = init_model()
    net.buses.append(Bus("iso", "GI Iso", 20, "PQ", 2020))
    assert kv_votes(net, "iso", 2026) == {}
    assert diagnose(net, 2026) == []
    net.buses.append(Bus("nol", "GI Nol", None, "PQ", 2020))  # kV kosong pun tidak galat
    net.lines.append(Line("L-N", "pnk", "nol", 150, 5.0, None, 0.1, 0.4, 100.0, 2020))
    assert not [q for q in diagnose(net, 2026) if q.confidence in ("tinggi", "sedang")]


def test_topologi_elemen_rencana_dilewati():
    net = init_model()
    net.bus("ktp").kv = 20  # ktp terhubung L-06 yang baru beroperasi 2030; DG01 berbasis tahun tidak melihatnya pada 2026
    assert not [q for q in diagnose(net, 2026) if q.id == "ktp"]
    (i,) = dg(diagnose(net, 2030), "DG01")
    assert i.id == "ktp" and i.confidence == "rendah"


def test_dg02_kv_saluran_salah():
    net = init_model()
    net.get("line", "L-03").kv = 20  # PNK dan SGG keduanya 150 kV, didukung tetangganya
    issues = diagnose(net, 2026)
    assert dg(issues, "DG01") == []
    (i,) = dg(issues, "DG02")
    assert i.id == "L-03" and i.k == "line" and i.confidence == "tinggi"
    assert (i.patch.ops[0].kind, i.patch.ops[0].field, i.patch.ops[0].old, i.patch.ops[0].new) == ("line", "kv", 20, 150)
    assert i.ignore_key == "DG02|line|L-03|kv=20"

    # STG hanya punya L-04 pada 2026: tidak didukung tetangga lain, keyakinan sedang
    net = init_model()
    net.get("line", "L-04").kv = 20
    (i,) = dg(diagnose(net, 2026), "DG02")
    assert i.id == "L-04" and i.confidence == "sedang"


def test_dg03_saluran_seharusnya_trafo_memakai_trafo_model():
    net = init_model()
    net.get("line", "L-01").b = "sg2"  # PNK 150 kV ke SG2 275 kV
    (i,) = dg(diagnose(net, 2026), "DG03")
    assert i.id == "L-01" and i.confidence == "sedang"
    acts = [(op.action, op.kind, op.id) for op in i.patch.ops]
    assert acts == [("del", "line", "L-01"), ("add", "trafo", "T-03")]
    t = i.patch.ops[1].element
    assert (t["a"], t["b"]) == ("sg2", "pnk")
    # MVA dan Vk dari trafo lain berpasangan 275/150 kV (T-01, yang pertama)
    assert (t["mva"], t["vk"]) == (500, 12.5)
    assert any("T-01" in s for s in i.evidence)
    assert i.ignore_key == "DG03|line|L-01|kv_a/kv_b=150/275"  # kunci dari kV kedua bus yang diperiksa DG03
    d = Document(net)
    assert d.apply_patches([i.patch], "Perbaiki DG03")
    assert d.net.get("line", "L-01") is None and d.net.get("trafo", "T-03").mva == 500


def test_dg03_tanpa_trafo_sepasangan_memakai_nilai_tipikal():
    net = _feeder(init_model(), trafo=False)
    net.lines.append(Line("L-X", "pnk", "d1", 150, 5.0, None, 0.1, 0.4, 80.0, 2020))
    (i,) = dg(diagnose(net, 2026), "DG03")
    assert i.id == "L-X" and i.confidence == "rendah" and i.sev == "info"
    t = i.patch.ops[1].element
    assert (t["a"], t["b"], t["mva"], t["vk"]) == ("pnk", "d1", 80.0, 12.5)
    assert any("nilai tipikal" in s for s in i.evidence)
    net.get("line", "L-X").rate = None
    assert line_to_trafo_patch(net, net.get("line", "L-X"), 2026).ops[1].element["mva"] == 60


def test_v03_perbaikan_memakai_logika_baru():
    # L-X 20 kV di antara PNK (ujung a, 150 kV) dan D2 (ujung b, salah tercatat 150 kV). V03 menawarkan
    # "Samakan dengan bus"; logika lama selalu menyalin kV ujung a ke saluran (150). Logika baru mengubah
    # pihak minoritas: bus D2 kembali ke 20 kV, saluran tetap 20 kV.
    net = _feeder(init_model())
    net.lines.append(Line("L-X", "pnk", "d2", 20, 5.0, None, 0.2, 0.3, 10.0, 2020))
    net.bus("d2").kv = 150
    d = Document(net)
    (i,) = [q for q in validate(d.net, 2026) if q.rule == "V03" and q.id == "L-X"]
    assert i.fix.key == "kvToBus"
    n_past = len(d.past)
    assert d.apply_fix(i)
    assert len(d.past) == n_past + 1
    assert d.net.bus("d2").kv == 20 and d.net.get("line", "L-X").kv == 20

    # saluran yang menjadi minoritas: kV saluran disamakan dengan kedua bus
    net = init_model()
    net.get("line", "L-03").kv = 20
    p = line_kv_patch(net, net.get("line", "L-03"), 2026)
    assert [(op.kind, op.id, op.new) for op in p.ops] == [("line", "L-03", 150)]


def test_v03_ganti_trafo_memakai_trafo_model():
    d = Document()
    d.net.get("line", "L-01").b = "sg2"
    i = next(i for i in validate(d.net, 2026) if i.fix and i.fix.key == "toTrafo")
    assert d.apply_fix(i)
    t = d.net.get("trafo", "T-03")
    assert (t.a, t.b, t.mva, t.vk) == ("sg2", "pnk", 500, 12.5)
    assert d.message == "Perbaiki: saluran L-01 diganti trafo T-03"


# ---- detektor konduktor DG04, DG05, DG08 ----
def test_dg04_kabel_20kv_di_saluran_150kv():
    net = init_model()
    net.get("line", "L-03").cond = "xlpe-mv-240"  # kabel 20 kV (6-24 kV) di saluran 150 kV
    issues = diagnose(net, 2026)
    (i,) = dg(issues, "DG04")
    assert i.id == "L-03" and i.k == "line" and i.confidence == "sedang" and i.sev == "caution"
    ops = {o.field: (o.old, o.new) for o in i.patch.ops}
    assert ops["cond"] == ("xlpe-mv-240", "hawk")  # hawk paling sering dipakai saluran 150 kV lain
    assert "r" not in ops and "x" not in ops  # R dan X hawk sudah sama dengan pustaka
    assert ops["c"] == (None, 9.0)
    assert i.ignore_key == "DG04|line|L-03|cond=xlpe-mv-240"
    # satu kesalahan satu temuan: tanpa DG05 dan DG08 pada saluran yang sama
    assert [q for q in issues if q.id == "L-03" and q.rule in ("DG05", "DG08")] == []


def test_dg04_tanpa_saluran_lain_memakai_pustaka_pertama_berkeyakinan_rendah():
    net = _feeder(init_model())
    net.get("line", "L-21").cond = "hawk"  # hawk (66-170 kV) pada 20 kV, tidak ada saluran 20 kV lain berkonduktor
    (i,) = dg(diagnose(net, 2026), "DG04")
    assert i.confidence == "rendah" and i.sev == "info"
    assert {o.field: o.new for o in i.patch.ops}["cond"] == "dove"  # pustaka pertama sah di 20 kV


def test_dg05_parameter_tidak_cocok_ganti_ke_konduktor_yang_cocok():
    net = init_model()
    l = net.get("line", "L-03")  # hawk
    l.r, l.x = 0.19, 0.41  # nilai dove
    issues = diagnose(net, 2026)
    (i,) = dg(issues, "DG05")
    assert i.id == "L-03" and i.confidence == "sedang"
    assert [(o.field, o.old, o.new) for o in i.patch.ops] == [("cond", "hawk", "dove")]
    assert i.ignore_key.startswith("DG05|line|L-03|r=")
    assert dg(issues, "DG04") == []


def test_dg05_tanpa_konduktor_cocok_mengisi_dari_pustaka():
    net = init_model()
    l = net.get("line", "L-03")  # hawk
    l.r, l.x = 0.5, 0.9
    (i,) = dg(diagnose(net, 2026), "DG05")
    ops = {o.field: (o.old, o.new) for o in i.patch.ops}
    assert ops == {"r": (0.5, 0.119), "x": (0.9, 0.397), "c": (None, 9.0)}  # C ikut diisi dari pustaka


def test_dg05_c_dibandingkan_hanya_bila_keduanya_ada():
    net = init_model()
    l = net.get("line", "L-03")
    l.c = 9.0
    assert dg(diagnose(net, 2026), "DG05") == []
    l.c = 90.0
    (i,) = dg(diagnose(net, 2026), "DG05")
    assert ("c", 90.0, 9.0) in [(o.field, o.old, o.new) for o in i.patch.ops]
    assert i.ignore_key == "DG05|line|L-03|c=90"


def test_dg05_cond_kosong_dilewati():
    net = init_model()
    for cond in (None, "tidak-dikenal"):
        l = net.get("line", "L-03")
        l.cond, l.r, l.x = cond, 5.0, 5.0
        issues = diagnose(net, 2026)
        assert [q for q in issues if q.id == "L-03" and q.rule in ("DG04", "DG05", "DG08")] == []
    # kolom yang diperiksa kosong
    l.cond, l.kv, l.r, l.x, l.rate = "hawk", 150, None, None, None
    assert [q for q in diagnose(net, 2026) if q.id == "L-03" and q.rule in ("DG04", "DG05", "DG08")] == []


def test_dg08_rating_tidak_cocok():
    net = init_model()
    net.get("line", "L-03").rate = 2600  # hawk 150 kV ~ 208 MVA
    issues = diagnose(net, 2026)
    (i,) = dg(issues, "DG08")
    assert i.id == "L-03" and i.confidence == "sedang"
    (op,) = i.patch.ops
    assert (op.field, op.old, op.new) == ("rate", 2600, 208)
    assert i.ignore_key == "DG08|line|L-03|rate=2600"
    net.get("line", "L-03").rate = 20  # terlalu kecil
    assert len(dg(diagnose(net, 2026), "DG08")) == 1


def _cond_rules(issues, lid):
    return [q.rule for q in issues if q.id == lid and q.k == "line" and q.rule in ("DG04", "DG05", "DG08")]


def test_kv_salah_saluran_hanya_dg02_tanpa_temuan_konduktor():
    net = init_model()
    net.get("line", "L-03").kv = 20
    issues = diagnose(net, 2026)
    assert [q.rule for q in issues if q.id == "L-03"] == ["DG02"]
    assert _cond_rules(issues, "L-03") == []


def test_kv_salah_dalam_kisaran_konduktor_tidak_memicu_dg08():
    net = init_model()
    net.get("line", "L-03").kv = 70  # hawk masih sah, tetapi mva_at turun sekitar 2,1 kali
    issues = diagnose(net, 2026)
    assert [q.rule for q in issues if q.id == "L-03"] == ["DG02"]


def test_setelah_patch_dg02_model_bersih_lagi():
    net = init_model()
    net.get("line", "L-03").kv = 20
    (i,) = dg(diagnose(net, 2026), "DG02")
    doc = Document(net)
    assert doc.apply_patches([i.patch], "Perbaiki DG02")
    assert diagnose(doc.net, 2026) == []


# ---- Task 5: DG06, DG07, DG09, DG10 ----
import pytest

from nusagrid.core.model import Load


@pytest.mark.parametrize(
    "kind,id,field,wrong,right",
    [
        ("bus", "pnk", "kv", 150000, 150),
        ("load", "D-X", "mw", 25000.0, 25.0),
        ("trafo", "T-21", "vk", 0.125, 12.5),
        ("load", "D-X", "pf", 90, 0.9),
        ("line", "L-21", "len", 12000, 12),
    ],
)
def test_dg06_salah_skala(kind, id, field, wrong, right):
    net = _feeder(init_model())
    net.loads.append(Load("D-X", "Beban X", "d1", 25.0, 0.9))  # bus 20 kV: 25 MW wajar, 250 MW tidak
    net.get("line", "L-21").len = 12.0
    setattr(net.get(kind, id), field, wrong)
    (i,) = [q for q in dg(diagnose(net, 2026), "DG06") if q.k == kind and q.id == id]
    assert i.confidence == "tinggi" and i.sev == "caution"
    (op,) = i.patch.ops
    assert (op.field, op.old) == (field, wrong) and op.new == pytest.approx(right)
    doc = Document(net)
    assert doc.apply_patches([i.patch], "x")
    assert getattr(doc.net.get(kind, id), field) == pytest.approx(right)
    assert dg(diagnose(doc.net, 2026), "DG06") == []


def test_dg06_faktor_lazim_dengan_faktor_lain_cocok_berkeyakinan_sedang():
    net = init_model()
    net.get("line", "L-03").len = 12000  # 150 kV: 12 dan 120 km sama-sama masuk kisaran; L-03 sejauh 141 km, tidak menguatkan
    (i,) = [q for q in dg(diagnose(net, 2026), "DG06") if q.id == "L-03"]
    assert i.confidence == "sedang" and i.sev == "caution"
    assert i.patch.ops[0].new == 12.0


def test_dg06_panjang_meter_menjadi_tinggi_bila_koordinat_menguatkan():
    net = init_model()
    net.buses += [Bus("k1", "K1", 150, "PQ", 2020, lat=0.0, lon=109.0), Bus("k2", "K2", 150, "PQ", 2020, lat=0.09, lon=109.0)]
    net.lines.append(Line("L-K", "k1", "k2", 150, 12000.0, None, 0.119, 0.397, 200.0, 2020))  # 12 km ditulis dalam meter
    (i,) = [q for q in dg(diagnose(net, 2026), "DG06") if q.id == "L-K"]
    assert i.confidence == "tinggi" and i.patch.ops[0].new == 12.0
    net.get("bus", "k2").lat = None  # tanpa koordinat tidak ada penguat, dan 120 km juga cocok
    (i,) = [q for q in dg(diagnose(net, 2026), "DG06") if q.id == "L-K"]
    assert i.confidence == "sedang" and i.patch.ops[0].new == 12.0


@pytest.mark.parametrize("km", [400, 350])
def test_dg06_panjang_sah_di_atas_batas_atas_tanpa_patch(km):
    net = init_model()
    net.get("line", "L-03").len = km  # kisaran 150 kV 0,5-300: nilai sah, bukan salah skala
    (i,) = [q for q in dg(diagnose(net, 2026), "DG06") if q.id == "L-03"]
    assert i.confidence == "rendah" and i.patch is None


def test_dg06_beban_900_mw_tanpa_patch():
    net = init_model()
    net.loads.append(Load("D-X", "X", "pnk", 900.0, 0.9))  # kisaran 150 kV 1-800 MW
    (i,) = [q for q in dg(diagnose(net, 2026), "DG06") if q.id == "D-X"]
    assert i.confidence == "rendah" and i.patch is None


def test_dg06_tanpa_faktor_lazim_satu_calon_sedang():
    net = init_model()
    net.get("line", "L-03").r = 119.0  # R tanpa faktor lazim; hanya x1e-3 yang cocok (x1e-2 = 1,19 di luar): sedang
    (i,) = [q for q in dg(diagnose(net, 2026), "DG06") if q.id == "L-03"]
    assert i.confidence == "sedang" and i.patch.ops[0].new == pytest.approx(0.119)
    net.get("line", "L-03").r = 20.0  # x1e-2 = 0,2 dan x1e-3 = 0,02 sama-sama cocok: rendah tanpa patch
    (i,) = [q for q in dg(diagnose(net, 2026), "DG06") if q.id == "L-03"]
    assert i.confidence == "rendah" and i.patch is None


def test_dg06_kv_bus_akar_tanpa_dg01_dan_saluran_dijelaskan():
    net = init_model()
    net.get("bus", "pnk").kv = 150000
    issues = diagnose(net, 2026)
    assert [(q.rule, q.id) for q in issues] == [("DG06", "pnk")]
    (i,) = issues
    assert ("line", "L-01") in i.explains


def test_dg06_saluran_tidak_diperbaiki_ganda_oleh_dg05_dg08():
    net = init_model()
    net.get("line", "L-03").r = 119.0  # 0,119 x 1000
    issues = diagnose(net, 2026)
    assert [q.rule for q in issues if q.id == "L-03"] == ["DG06"]


def test_dg07_panjang_mustahil():
    net = init_model()
    l = net.get("line", "L-03")
    A, B = net.bus(l.a), net.bus(l.b)
    from nusagrid.core.diagnose import _haversine

    d = _haversine(A.lat, A.lon, B.lat, B.lon)
    l.len = round(0.5 * d, 1)
    (i,) = [q for q in dg(diagnose(net, 2026), "DG07") if q.id == "L-03"]
    assert i.confidence == "rendah" and i.sev == "info"
    (op,) = i.patch.ops
    assert (op.field, op.old, op.new) == ("len", l.len, round(1.15 * d, 1))
    l.len = round(1.2 * d, 1)
    assert [q for q in dg(diagnose(net, 2026), "DG07") if q.id == "L-03"] == []
    # batas atas diuji pada saluran 20 kV pendek (di atas 2,5 kali jarak, tetapi masih dalam kisaran panjang wajar)
    net = _feeder(init_model())
    net.get("bus", "d1").lat, net.get("bus", "d1").lon = 0.0, 109.0
    net.get("bus", "d2").lat, net.get("bus", "d2").lon = 0.09, 109.0  # sekitar 10 km
    net.get("line", "L-21").len = 30.0
    (i,) = dg(diagnose(net, 2026), "DG07")
    assert i.id == "L-21" and i.confidence == "rendah"


def test_dg07_contoh_hanya_rendah():
    for year in (2026, 2030, 2035):
        assert all(q.confidence == "rendah" for q in dg(diagnose(init_model(), year), "DG07"))


def test_dg09_rating_tertukar():
    net = _feeder(init_model())
    t = net.get("trafo", "T-21")
    t.kv_hv, t.kv_lv = 20, 150
    (i,) = dg(diagnose(net, 2026), "DG09")
    assert i.confidence == "tinggi" and i.id == "T-21"
    assert [(o.field, o.old, o.new) for o in i.patch.ops] == [("kv_hv", 20, 150), ("kv_lv", 150, 20)]
    doc = Document(net)
    assert doc.apply_patches([i.patch], "x")
    assert diagnose(doc.net, 2026) == []


def test_dg09_rating_tidak_cocok_bus():
    net = _feeder(init_model())
    t = net.get("trafo", "T-21")
    t.kv_hv, t.kv_lv = 150, 33
    (i,) = dg(diagnose(net, 2026), "DG09")
    assert i.confidence == "rendah" and i.patch is None
    t.kv_lv = 20.5  # dalam toleransi 10 %
    assert dg(diagnose(net, 2026), "DG09") == []


def test_dg10_vk_aneh_tanpa_ganda_dengan_dg06():
    net = _feeder(init_model())
    t = net.get("trafo", "T-21")
    t.vk = 0.125  # pola skala: hanya DG06
    issues = diagnose(net, 2026)
    assert dg(issues, "DG10") == [] and len(dg(issues, "DG06")) == 1
    t.vk = 30.0  # tidak ada faktor yang cocok
    issues = diagnose(net, 2026)
    (i,) = dg(issues, "DG10")
    assert i.confidence == "rendah" and i.patch is None and dg(issues, "DG06") == []
    t.vk, t.vkr = 12.5, 13.0
    (i,) = dg(diagnose(net, 2026), "DG10")
    assert i.confidence == "rendah"


def test_nilai_kosong_dilewati():
    net = _feeder(init_model())
    for l in net.lines:
        l.len = l.r = l.x = l.rate = None
    net.lines[0].kv = None
    for t in net.trafos:
        t.vk = t.vkr = t.kv_hv = t.kv_lv = None
    for b in net.buses:
        b.lat = b.lon = None
    for ld in net.loads:
        ld.mw = ld.pf = None
    issues = diagnose(net, 2026)
    assert [q for q in issues if q.rule in ("DG06", "DG07", "DG09", "DG10")] == []
    validate(net, 2026)  # V03 tidak galat bila kV saluran kosong


def realistic_2000():
    """Jaringan 2.000 bus 150 kV bernilai wajar dan bervariasi (len, R, X, MW berjitter, koordinat sesuai panjang)."""
    import math
    import random

    from nusagrid.core.model import Gen, Load, Network

    rnd = random.Random(7)
    n = 2000
    buses, lines, gens, loads = [], [], [], []
    lat, lon = -1.0, 109.0
    for i in range(n):
        lon += rnd.uniform(5.0, 30.0) / 111.0  # sekitar 5 sampai 30 km per langkah, sepanjang bujur
        buses.append(Bus(f"b{i}", f"B{i}", 150, "Slack" if i == 0 else ("PV" if i % 20 == 0 else "PQ"), 2000, lat=lat, lon=lon))
    prev = buses[0]
    for i in range(1, n):
        b = buses[i]
        d = 111.0 * (b.lon - prev.lon) * math.cos(math.radians(abs(b.lat)))
        ln = round(d * rnd.uniform(1.0, 1.15), 2)
        lines.append(Line(f"L{i}", prev.id, b.id, 150, ln, None, round(0.119 * rnd.uniform(0.97, 1.03), 4),
                          round(0.397 * rnd.uniform(0.97, 1.03), 4), round(rnd.uniform(250, 300), 1), 2000, 1))
        loads.append(Load(f"D{i}", f"D{i}", b.id, round(rnd.uniform(20, 80), 1), round(rnd.uniform(0.88, 0.98), 3)))
        prev = b
    gens = [Gen(f"G{i}", f"G{i}", "coal", round(rnd.uniform(80, 200), 1), 2000, None, f"b{i}") for i in range(0, n, 20)]
    return Network(buses, lines, [], gens, loads, [])


def _median_cold(net, runs=5):
    import statistics
    import time

    ts = []
    for _ in range(runs):
        diagnose_mod.fm.cache_clear()  # setiap pengukuran dingin
        t = time.perf_counter()
        res = diagnose(net, 2026)
        ts.append(time.perf_counter() - t)
    return statistics.median(ts), ts, res


@pytest.mark.slow
def test_diagnose_2000_bus_dalam_150_ms():
    """Median 5 kali pemeriksaan penuh model 2.000 bus yang wajar dan bervariasi, tiap kali dengan cache kosong, <= 0,15 s.
    Kasus terburuk (chain_2000 dengan beban 900 MW: sekitar 2.000 temuan) hanya dilaporkan, tidak diuji."""
    from test_engine_pp_pf import chain_2000

    med, ts, res = _median_cold(realistic_2000())
    print(f"\nrealistis dingin: median {med * 1000:.1f} ms; {[round(x * 1000, 1) for x in ts]}; {len(res)} temuan")
    worst_net = chain_2000()
    for d in worst_net.loads:
        d.mw = 900.0  # di atas kisaran 150 kV (sampai 800 MW): satu temuan rendah per beban
    worst, wts, wres = _median_cold(worst_net)
    print(f"terburuk dingin (chain_2000): median {worst * 1000:.1f} ms; {[round(x * 1000, 1) for x in wts]}; {len(wres)} temuan")
    assert len(res) <= 20, [(i.rule, i.id) for i in res[:5]]
    assert med <= 0.15, f"{med:.3f} s"


# ---- tinjauan akhir: C1, I1, I2, I3 ----
@pytest.mark.parametrize("bus,load,mw", [("pnk", "D-01", 303.0), ("sgk", "D-02", 113.6)])
@pytest.mark.parametrize("wrong", [0.15, 0.4, 0.5])
def test_kv_bus_salah_ketik_tidak_menambal_mw_beban(bus, load, mw, wrong):
    net = init_model()
    assert net.get("load", load).mw == mw and net.get("load", load).bus == bus
    net.bus(bus).kv = wrong  # 150 kV tertulis 0,15 kV (atau kV TR): kelas kisaran MW beban tidak bisa dipercaya
    issues = diagnose(net, 2026)
    assert [(i.rule, i.id) for i in issues if i.patch is not None] == [("DG01", bus)]
    (i,) = [q for q in issues if q.id == bus]  # tanpa DG06 rendah pada kolom kV yang sama
    assert i.rule == "DG01" and i.confidence == "tinggi" and i.patch.ops[0].new == 150


def _feeder_300():
    """Feeder 20 kV wajar: 300 bus, gawang 30 m AAAC 150 mm2, beban trafo distribusi 30-50 kVA."""
    import random

    from nusagrid.core.model import Load, Network

    rnd = random.Random(3)
    buses = [Bus("gi", "GI", 150, "Slack", 2000), Bus("f0", "F0", 20, "PQ", 2000)]
    lines, loads = [], []
    for k in range(1, 300):
        buses.append(Bus(f"f{k}", f"F{k}", 20, "PQ", 2000))
        up = f"f{k - 1}" if k % 10 else f"f{rnd.randrange(0, k)}"  # batang utama dengan cabang
        lines.append(Line(f"S{k}", up, f"f{k}", 20, round(rnd.uniform(0.03, 0.05), 3), "aaac-150", 0.219, 0.35, 13.9, 2000, 1, c=9.5))
        loads.append(Load(f"D{k}", f"D{k}", f"f{k}", round(rnd.choice((30, 40, 50)) * 0.85 / 1000, 4), 0.85))
    trafos = [Trafo("T-GI", "Trafo GI", "gi", "f0", 60, 12.5, 2000, kv_hv=150, kv_lv=20)]
    return Network(buses, lines, trafos, [], loads, [])


def test_feeder_distribusi_wajar_tanpa_temuan():
    net = _feeder_300()
    assert min(l.len for l in net.lines) < 0.05 and max(d.mw for d in net.loads) < 0.05  # di bawah batas bawah kisaran
    assert diagnose(net, 2026) == []
    net.get("load", "D5").mw = 425.0  # sisi atas yang dekat tetap dilaporkan: kisaran 20 kV sampai 60 MW
    assert [(i.rule, i.id, i.confidence) for i in diagnose(net, 2026)] == [("DG06", "D5", "rendah")]


def test_elemen_rencana_diperiksa_lokal_pada_tahun_kini():
    net = init_model()
    net.lines.append(Line("L-P", "pnk", "sgg", 150, 169300.0, "hawk", 0.119, 0.397, 200.0, 2032))  # 169,3 km ditulis meter
    net.buses.append(Bus("ktp2", "GH KTP", 20, "PQ", 2032))
    net.trafos.append(Trafo("T-P", "Trafo P", "ktp", "ktp2", 60, 0.125, 2032, kv_hv=150, kv_lv=20))  # Vk dalam pecahan
    net.trafos.append(Trafo("T-Q", "Trafo Q", "ktp", "ktp2", 60, 12.5, 2032, kv_hv=20, kv_lv=150))  # rating tertukar
    issues = diagnose(net, 2026)
    (i,) = [q for q in issues if q.id == "L-P"]
    assert i.rule == "DG06" and i.confidence == "tinggi" and i.patch.ops[0].new == pytest.approx(169.3)
    assert [(q.rule, q.confidence) for q in issues if q.id == "T-P"] == [("DG06", "tinggi")]
    assert [(q.rule, q.confidence) for q in issues if q.id == "T-Q"] == [("DG09", "tinggi")]
    assert not [q for q in issues if q.rule in ("DG01", "DG02", "DG03", "DG07") and q.id in ("L-P", "ktp")]
    assert not [q for q in diagnose(init_model(), 2026) if q.confidence in ("tinggi", "sedang")]  # gerbang tetap


def test_saluran_rencana_dengan_kv_berbeda_tidak_diperiksa_kisarannya():
    net = init_model()
    net.lines.append(Line("L-P", "pnk", "sgg", 20, 5.0, "hawk", 0.119, 0.397, 200.0, 2032))  # kV salah, DG02 menunggu 2032
    assert not [q for q in diagnose(net, 2026) if q.id == "L-P"]  # tanpa DG04/DG06/DG08 dari kelas kV yang salah
    rules = [q.rule for q in diagnose(net, 2032) if q.id == "L-P"]
    assert "DG02" in rules and not {"DG04", "DG06", "DG08"} & set(rules)


def test_dg04_utamakan_konduktor_yang_cocok_r_dan_x():
    net = init_model()
    l = net.get("line", "L-03")  # 150 kV; saluran 150 kV lain kebanyakan hawk
    l.cond, l.r, l.x = "xlpe-mv-240", 0.19, 0.41  # R dan X dove, yang juga sah pada 150 kV
    (i,) = dg(diagnose(net, 2026), "DG04")
    ops = {o.field: (o.old, o.new) for o in i.patch.ops}
    assert ops["cond"] == ("xlpe-mv-240", "dove") and "r" not in ops and "x" not in ops
    assert i.confidence == "sedang" and any("cocok dengan dove" in e for e in i.evidence)


# ---- residu tinjauan akhir: kV bus yang tidak bisa diperiksa silang DG01 ----
def _bus_rencana_berbeban(kv):
    net = init_model()
    net.buses.append(Bus("pl", "GI Rencana", kv, "PQ", 2032))
    net.lines.append(Line("L-PL", "pnk", "pl", 150, 20.0, "hawk", 0.119, 0.397, 200.0, 2032))
    net.loads.append(Load("D-PL", "Beban rencana", "pl", 250.0, 0.9))
    return net


@pytest.mark.parametrize("wrong", [0.4, 0.5, 0.15])
def test_kv_bus_rencana_salah_ketik_tidak_menambal_mw_beban_tinggi(wrong):
    net = _bus_rencana_berbeban(wrong)  # 150 kV tertulis kV TR; DG01 baru memeriksa bus ini pada 2032
    # saluran rencana L-PL 150 kV bertentangan dengan kV bus: kelas kisaran MW tidak bisa dipercaya, beban tidak dinilai
    assert not [q for q in diagnose(net, 2026) if q.id == "D-PL"]
    assert not [i for i in diagnose(net, 2032) if i.id == "D-PL" and i.confidence == "tinggi"]


def test_kv_bus_terisolasi_tidak_menambal_mw_beban_tinggi():
    net = init_model()
    net.buses.append(Bus("iso", "Bus lepas", 0.4, "PQ", 2020))  # tanpa cabang: tidak ada suara kV
    net.loads.append(Load("D-ISO", "Beban lepas", "iso", 250.0, 0.9))
    assert not [i for i in diagnose(net, 2026) if i.id == "D-ISO" and i.confidence == "tinggi"]


def test_mw_beban_salah_skala_di_bus_yang_dikuatkan_tetap_tinggi():
    net = _bus_rencana_berbeban(150)
    net.get("load", "D-PL").mw = 250000.0  # kW ditulis sebagai MW
    (i,) = [q for q in diagnose(net, 2032) if q.id == "D-PL"]  # bus beroperasi dan didukung L-PL
    assert i.rule == "DG06" and i.confidence == "tinggi" and i.patch.ops[0].new == pytest.approx(250.0)
    (j,) = [q for q in diagnose(net, 2026) if q.id == "D-PL"]  # bus belum beroperasi: usulan sama, keyakinan sedang
    assert j.confidence == "sedang" and j.patch.ops[0].new == pytest.approx(250.0)


def test_diagnosis_tidak_menganggap_bus_tersambung_saklar_terisolasi():
    from nusagrid.core.model import Switch

    net = init_model()
    net.buses.append(Bus("pn2", "GI Pontianak 2", 150, "PQ", 2020))  # hanya tersambung lewat kopel bus-bus
    net.loads.append(Load("D-SW", "Beban kopel", "pn2", 250000.0, 0.9))  # kW ditulis sebagai MW
    (i,) = [q for q in diagnose(net, 2026) if q.id == "D-SW"]
    assert i.confidence == "sedang"  # tanpa saklar: bus lepas, kV-nya tidak dikuatkan
    net.switches.append(Switch("S-01", "Kopel PNK", "pnk", "pn2", "bb", True, 2020))
    (i,) = [q for q in diagnose(net, 2026) if q.id == "D-SW"]
    assert i.rule == "DG06" and i.confidence == "tinggi" and i.patch.ops[0].new == pytest.approx(250.0)
    assert any("saklar S-01" in s for s in kv_votes(net, "pn2", 2026)[150])
    # kV bus salah: tetangga di seberang saklar memberi bukti
    net.bus("pn2").kv = 20
    assert any("saklar S-01" in e for q in dg(diagnose(net, 2026), "DG01") if q.id == "pn2" for e in q.evidence)


def test_kv_bus_terisolasi_bertentangan_dengan_saluran_rencana_tidak_menambal_mw():
    net = init_model()
    net.bus("ktp").kv = 0.15  # ktp beroperasi tetapi satu-satunya saluran (L-06) baru 2030
    assert not [q for q in diagnose(net, 2026) if q.id == "D-06" and q.patch is not None]


def test_vk_trafo_tanpa_rating_dengan_kv_bus_tak_terkuatkan_tidak_tinggi():
    net = init_model()
    net.buses.append(Bus("pl", "GI Rencana", 0.4, "PQ", 2032))  # 150 kV tertulis 0,4
    net.trafos.append(Trafo("T-PL", "Trafo P", "pnk", "pl", 60, 1250.0, 2032))  # tanpa rating; Vk 12,5 tertulis x100
    assert not [q for q in diagnose(net, 2026) if q.id == "T-PL" and q.confidence == "tinggi"]


def test_panjang_salah_skala_x100_dipilih_dari_koordinat():
    net = init_model()
    net.get("line", "L-01").len = 13380.0  # 133,8 km tertulis x100
    (i,) = [q for q in diagnose(net, 2026) if q.id == "L-01"]
    assert i.rule == "DG06" and i.confidence == "tinggi" and i.patch.ops[0].new == pytest.approx(133.8)


def test_panjang_salah_skala_tanpa_faktor_cocok_koordinat_tanpa_usulan():
    net = init_model()
    net.get("line", "L-01").len = 9_000_000.0  # tidak ada faktor yang cocok dengan jarak koordinat
    for q in diagnose(net, 2026):
        if q.id == "L-01" and q.rule == "DG06":
            assert q.patch is None or q.confidence == "rendah"


@pytest.mark.parametrize("f", [1000, 0.001, 100, 0.01])
def test_rating_salah_skala_dikembalikan_dengan_faktor(f):
    net = init_model()
    net.get("line", "L-01").rate = 260 * f
    (i,) = [q for q in diagnose(net, 2026) if q.id == "L-01"]
    assert i.rule == "DG08" and i.patch.ops[0].new == pytest.approx(260)


def test_konduktor_tertukar_tidak_memicu_dg08():
    net = init_model()
    net.get("line", "L-02").cond = "hawk"  # R dan X tetap dove; rating 160 MVA
    net.get("line", "L-02").rate = 60  # rating jauh di bawah hawk: tetap akibat konduktor tertukar
    rules = [q.rule for q in diagnose(net, 2026) if q.id == "L-02"]
    assert "DG05" in rules and "DG08" not in rules


def test_panjang_salah_skala_pada_bus_berimpit_tetap_tinggi():
    net = init_model()
    net.buses += [Bus("k1", "K1", 150, "PQ", 2020, lat=0.0, lon=109.0), Bus("k2", "K2", 150, "PQ", 2020, lat=0.0, lon=109.0)]
    net.lines.append(Line("L-K", "k1", "k2", 150, 120000.0, None, 0.119, 0.397, 200.0, 2020))  # 120 km ditulis meter; bus berimpit
    (i,) = [q for q in diagnose(net, 2026) if q.id == "L-K" and q.rule == "DG06"]
    assert i.confidence == "tinggi" and not any("koordinat tidak cocok" in e for e in i.evidence)


# ---- DG12: panjang saluran lawan panjang rute ----
def _berute(len_factor):
    from nusagrid.core.route import line_route_km, site_coords

    net = init_model()
    l = net.get("line", "L-01")
    l.route = ((0.2, 109.2), (0.5, 109.1))
    km = line_route_km(l, net.bus_map(), site_coords(net))
    l.len = km * len_factor
    return net, l, km


def test_dg12_muncul_dan_hilang():
    from nusagrid.fmt import fm as fm_

    net, l, km = _berute(1.11)
    (i,) = dg(diagnose(net, 2026), "DG12")
    assert i.id == "L-01" and i.sev == "caution" and i.confidence == "sedang"
    assert i.msg == "Panjang saluran berbeda dari panjang rute di peta"
    assert "L-01" in i.det and fm_(l.len, 1) in i.det and fm_(km, 1) in i.det
    assert i.ignore_key == f"DG12|line|L-01|len={l.len:g}"
    net2, _, _ = _berute(1.09)
    assert dg(diagnose(net2, 2026), "DG12") == []
    doc = Document(net)
    assert doc.apply_patches([i.patch], "Perbaiki DG12")
    assert doc.net.get("line", "L-01").len == round(km, 1)
    assert dg(diagnose(doc.net, 2026), "DG12") == []


def test_dg12_tidak_menilai():
    net, l, _ = _berute(1.5)
    l.route = None
    assert dg(diagnose(net, 2026), "DG12") == []  # tanpa rute
    net, l, _ = _berute(1.5)
    l.eq = True
    assert dg(diagnose(net, 2026), "DG12") == []
    net, l, _ = _berute(1.5)
    net.bus("pnk").lat = net.bus("pnk").lon = None
    assert dg(diagnose(net, 2026), "DG12") == []  # ujung tanpa koordinat
    net, l, _ = _berute(1.5)
    l.len = None
    assert dg(diagnose(net, 2026), "DG12") == []


def test_dg07_diam_bila_ada_rute():
    net = init_model()
    l = net.get("line", "L-03")
    from nusagrid.core.diagnose import _haversine

    A, B = net.bus(l.a), net.bus(l.b)
    l.len = round(0.5 * _haversine(A.lat, A.lon, B.lat, B.lon), 1)
    assert [q for q in dg(diagnose(net, 2026), "DG07") if q.id == "L-03"]
    l.route = ((A.lat + 0.01, (A.lon + B.lon) / 2),)
    issues = diagnose(net, 2026)
    assert [q for q in dg(issues, "DG07") if q.id == "L-03"] == []
    assert [q for q in dg(issues, "DG12") if q.id == "L-03"]
    # DG12 tidak dapat menilai (koordinat ujung hilang): DG07 pun tidak
    net.bus("sgg").lat = None
    issues = diagnose(net, 2026)
    assert [q for q in issues if q.rule in ("DG07", "DG12") and q.id == "L-03"] == []


def test_dg12_rute_nol_km_dinilai_dg12_bukan_dg07():
    net = init_model()
    l = net.get("line", "L-03")
    A, B = net.bus(l.a), net.bus(l.b)
    l.route = ((A.lat, A.lon),)
    B.lat, B.lon = A.lat, A.lon  # kedua GI berimpit: panjang rute 0 km
    issues = diagnose(net, 2026)
    assert [q for q in dg(issues, "DG12") if q.id == "L-03"]
    assert [q for q in dg(issues, "DG07") if q.id == "L-03"] == []


def test_dg12_melewati_saluran_yang_sudah_dilaporkan_dg06():
    net, l, _ = _berute(1.5)
    l.len = l.len * 1000  # salah skala: DG06
    issues = diagnose(net, 2026)
    assert [q for q in dg(issues, "DG06") if q.id == "L-01"]
    assert [q for q in dg(issues, "DG12") if q.id == "L-01"] == []


def test_dg12_bukti_memakai_kode_gi():
    net, l, _ = _berute(1.5)
    # bus ujung yang id-nya berbeda dari kode GI-nya
    a, b = net.bus(l.a), net.bus(l.b)
    net.buses += [Bus("xa", "Bus A", a.kv, "PQ", 2020, site=a.site, lat=a.lat, lon=a.lon),
                  Bus("xb", "Bus B", b.kv, "PQ", 2020, site=b.site, lat=b.lat, lon=b.lon)]
    l.a, l.b = "xa", "xb"
    (i,) = dg(diagnose(net, 2026), "DG12")
    assert "GI PNK" in i.evidence[0] and "GI SGK" in i.evidence[0]
    assert "GI XA" not in i.evidence[0] and "GI XB" not in i.evidence[0]


def test_dg12_rute_mendekati_nol_tanpa_perbaikan_otomatis():
    for dlat in (0.0, 0.0003):  # 0 km dan sekitar 30 m
        net = init_model()
        l = net.get("line", "L-03")
        A, B = net.bus(l.a), net.bus(l.b)
        B.lat, B.lon = A.lat + dlat, A.lon
        l.route = ((A.lat, A.lon),)
        (i,) = [q for q in dg(diagnose(net, 2026), "DG12") if q.id == "L-03"]
        assert i.patch is None and i.sev == "caution"
    net, _, _ = _berute(1.5)
    (i,) = dg(diagnose(net, 2026), "DG12")
    assert i.patch is not None

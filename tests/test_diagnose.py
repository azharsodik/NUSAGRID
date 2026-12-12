"""Pemeriksa model cerdas: kerangka detektor dan detektor tegangan DG01, DG02, DG03."""
from nusagrid.core.diagnose import Thresholds, diagnose, kv_votes, line_kv_patch, line_to_trafo_patch
from nusagrid.core.document import Document
from nusagrid.core.model import Bus, Line, Trafo
from nusagrid.core.sample import init_model
from nusagrid.core.validate import validate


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
    assert set(i.explains) >= {"L-21", "L-22"}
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
    assert "L-X" in i.explains
    assert dg(diagnose(net, 2026), "DG02") == []  # L-X (20 kV di antara dua bus 150 kV) dijelaskan DG01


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


def test_elemen_rencana_dilewati():
    net = init_model()
    net.bus("ktp").kv = 20  # ktp terhubung L-06 yang baru beroperasi 2030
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

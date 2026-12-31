"""Warna MW kapasitas tampung pada kanvas (engine/present_study.HcOverlay) dan kriteria hubung singkat pada tabel,
diuji tanpa layar dengan hasil buatan."""
from nusagrid.engine.hosting import HostingBus, HostingOptions, HostingResult, KindResult
from nusagrid.engine.present_study import HC_CRIT_SHORT, HcOverlay, hc_table
from nusagrid.fmt import fm


def kr(mw, status="ok", crit="v_high", element="b1", row=12, label="1 Jan 12.00", value=1.051):
    return KindResult(mw, status, crit, element, row, label, value)


def result(buses, kinds=("pv",)) -> HostingResult:
    return HostingResult(2026, HostingOptions(kinds=kinds), buses)


def bus(i, pv=None, load=None, skip=None) -> HostingBus:
    return HostingBus(f"b{i}", f"Bus {i}", 20.0, 0, pv, load, skip)


def test_overlay_kelas():
    res = result([bus(i, kr(float(i))) for i in range(1, 10)])
    ov = HcOverlay(res, "pv")
    assert ov.kind == "pv"
    # kuantil 1/3 dan 2/3 dari 1..9 = 3,667 dan 6,333, dibulatkan ke 2 angka bermakna
    assert ov.bins == (3.7, 6.3)
    want = {**{i: "alarm" for i in (1, 2, 3)}, **{i: "caution" for i in (4, 5, 6)}, **{i: "ok" for i in (7, 8, 9)}}
    for i, s in want.items():
        assert ov.bus_status(f"b{i}") == s
        t = ov.bus(f"b{i}")
        assert t.status == s and t.text == f"{fm(float(i), 1)} MW" == t.short
    assert ov.bus("b1").text == "1,0 MW"
    tip = ov.bus("b2").tip
    assert "PLTS" in tip and "2,0 MW" in tip and "tegangan tinggi" in tip and "B1" in tip and "1,051 pu" in tip
    assert "jam ke-12" in tip
    assert ov.legend() == [("al", "< 3,7 MW"), ("ca", "3,7–6,3 MW"), ("ok", "≥ 6,3 MW")]
    assert ov.bus("tidak-ada") is None and ov.bus_status("tidak-ada") is None


def test_overlay_bulat_dua_angka():
    res = result([bus(i, kr(x)) for i, x in enumerate((120.0, 340.0, 560.0, 1234.0, 0.012, 0.034))])
    a, b = HcOverlay(res, "pv").bins
    assert a == float(f"{a:.2g}") and b == float(f"{b:.2g}") and a < b


def test_overlay_zero_upper_skip():
    res = result([
        *(bus(i, kr(float(i))) for i in range(1, 10)),
        bus(10, kr(0.0, "zero")),
        bus(11, kr(150.0, "upper", None, None, -1, "", None)),
        bus(12, skip="bus slack"),
        bus(13),  # gagal (HC03): tanpa hasil
    ])
    ov = HcOverlay(res, "pv")
    assert ov.bus_status("b10") == "alarm" and ov.bus("b10").text == "0,0 MW"
    assert ov.bus_status("b11") == "ok" and ov.bus("b11").text == "≥ 150,0 MW"
    for b in ("b12", "b13"):
        assert ov.bus(b) is None and ov.bus_status(b) is None
    assert ov.bins == (3.7, 6.3)  # hanya hasil "ok" yang menentukan kelas


def test_overlay_satu_kelas():
    res = result([bus(i, kr(4.2)) for i in range(5)])
    ov = HcOverlay(res, "pv")
    assert ov.bins == (4.2, 4.2)
    assert {ov.bus_status(f"b{i}") for i in range(5)} == {"ok"}
    assert ov.legend() == [("ok", "≥ 4,2 MW")]
    one = HcOverlay(result([bus(0, kr(7.0))]), "pv")  # hanya satu bus dihitung
    assert one.bus_status("b0") == "ok" and len(one.legend()) == 1
    none = HcOverlay(result([bus(0, kr(0.0, "zero"))]), "pv")  # tanpa hasil "ok": tidak galat, tanpa "≥ 0 MW"
    assert none.bus_status("b0") == "alarm" and none.legend() == [("al", "0 MW")]
    up = HcOverlay(result([bus(0, kr(0.0, "zero")), bus(1, kr(150.0, "upper", None, None, -1, "", None))]), "pv")
    assert up.legend() == [("al", "0 MW"), ("ok", "≥ 150,0 MW")]
    assert all("≥ 0 MW" not in t for _n, t in none.legend() + up.legend())
    empty = HcOverlay(result([bus(0, skip="bus slack")]), "pv")
    assert empty.legend() == []
    zero_and_same = HcOverlay(result([bus(0, kr(0.0, "zero")), bus(1, kr(4.2)), bus(2, kr(4.2))]), "pv")
    assert zero_and_same.legend() == [("al", "< 4,2 MW"), ("ok", "≥ 4,2 MW")]


def test_overlay_seri_dua_kelas():
    """A == B karena seri atau pembulatan 2 angka bermakna, hasil berbeda: bus kecil tetap kecil (dua kelas)."""
    res = result([bus(i, kr(x)) for i, x in enumerate((2.0, 10.2, 10.3, 10.4, 10.5, 10.6))])
    ov = HcOverlay(res, "pv")
    assert ov.bins == (10.0, 10.0)
    assert ov.bus_status("b0") == "alarm" and {ov.bus_status(f"b{i}") for i in range(1, 6)} == {"ok"}
    assert ov.legend() == [("al", "< 10 MW"), ("ok", "≥ 10 MW")]
    res = result([bus(i, kr(float(x))) for i, x in enumerate((1, 5, 5, 5, 5, 9))])
    ov = HcOverlay(res, "pv")
    assert ov.bins == (5.0, 5.0)
    assert [ov.bus_status(f"b{i}") for i in range(6)] == ["alarm", "ok", "ok", "ok", "ok", "ok"]
    assert ov.legend() == [("al", "< 5,0 MW"), ("ok", "≥ 5,0 MW")]


def test_overlay_tanpa_cabang():
    ov = HcOverlay(result([bus(1, kr(1.0))]), "pv")
    assert ov.branch("line", "L1") is None and ov.branch_status("line", "L1") is None
    assert ov.branch("trafo3", "T1") is None and ov.branch_status("trafo", "T1") is None


def test_overlay_jenis_beban_dan_lokasi():
    res = result([bus(i, kr(float(i)), kr(10.0 * i, crit="v_low", value=0.94)) for i in range(1, 4)],
                 kinds=("pv", "load"))
    ov = HcOverlay(res, "load")
    assert ov.kind == "load" and ov.bus("b1").text == "10,0 MW" and "Beban" in ov.bus("b1").tip
    t = ov.site(["b2", "b1"])  # satu lokasi dengan dua bus: yang terkecil (kelas terparah) ditampilkan
    assert t.text.startswith("B1 ") and t.status == "alarm"
    assert ov.site(["b9"]) is None


def test_tabel_kriteria_sc():
    res = result([bus(1, kr(12.3, crit="sc", element="b2", row=-1, label="—", value=8.4567))])
    row = hc_table(res).rows[0]
    assert row.cells[2].text == HC_CRIT_SHORT["sc"] and HC_CRIT_SHORT["sc"]
    assert "arus hubung singkat di B2 (8,46 kA)" in row.tip and "—" not in row.tip
    ov = HcOverlay(res, "pv")
    assert "8,46 kA" in ov.bus("b1").tip

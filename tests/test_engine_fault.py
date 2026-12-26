"""Studi gangguan satu titik pada model (engine/fault.py): cek silang pandapower pada model contoh, titik yang tidak
dapat dihitung, bus digabung saklar, saluran dua sirkuit, arah arus, hukum arus Kirchhoff di titik gangguan,
pentanahan netral, geser fasa tidak konsisten, kasus minimum dengan inverter, dan kinerja 2.000 bus."""
import statistics
import time

import numpy as np
import pytest

from nusagrid.core.model import Bus, Gen, Line, Network, Switch, Trafo, Trafo3
from nusagrid.core.sample import init_model
from nusagrid.engine.fault import FaultOptions, FaultPoint, run_fault
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.shortcircuit import available

YEARS = (2010, 2018, 2026)
_SC_CACHE: dict = {}


def all_bus(year: int, case: str):
    from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit

    key = (year, case)
    if key not in _SC_CACHE:
        _SC_CACHE[key] = run_short_circuit(init_model(), year, ShortCircuitOptions(case=case, ip=False, ith=False))
    return _SC_CACHE[key]


def rules(res) -> list:
    return [i.rule for i in res.issues]


def rel(a, b) -> float:
    a, b = np.asarray(a, dtype=complex), np.asarray(b, dtype=complex)
    return float(np.max(np.abs(a - b)) / max(np.max(np.abs(b)), 1e-300))


def bus(i, kv=150, cod=2020, nm=None):
    return Bus(i, nm or f"GI {i}", kv, "PQ", cod)


def line(i, a, b, length=20.0, ckt=1, c0=None, kv=150):
    return Line(i, a, b, kv, length, None, 0.119, 0.397, 200, 2020, ckt, r0=0.3, x0=1.2, c0=c0)


def grid(at, sk=3000.0):
    return Gen("EG", "Jaringan luar", "import", 100, 2020, None, at, sk=sk)


def chain(reverse_l2=False) -> Network:
    """A (jaringan luar) - B - C, radial."""
    l2 = line("L2", "C", "B") if reverse_l2 else line("L2", "B", "C")
    return Network(buses=[bus("A"), bus("B"), bus("C")], lines=[line("L1", "A", "B"), l2], gens=[grid("A")])


# ------------------------------------------------------------------ cek silang pandapower
@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("kind", ["3ph", "2ph", "1ph"])
@pytest.mark.parametrize("year", YEARS)
def test_cocok_dengan_pandapower_model_contoh(year, kind, case):
    if not available():
        pytest.skip("pandapower tidak terpasang")
    net = init_model()
    ref = all_bus(year, case)
    ids = [b.id for b in net.buses if b.cod <= year][::5]
    assert ids
    for b in ids:
        res = run_fault(net, year, FaultPoint("bus", b), FaultOptions(kind=kind, case=case))
        assert res.status == "ok", (b, res.issues)
        expected = ref.buses[b].ikss_ka[kind]
        assert abs(res.ikss_ka - expected) <= 0.01 * expected, (b, res.ikss_ka, expected)
        assert res.check is not None
        assert "SC07" not in rules(res)


def test_kasus_min_tanpa_inverter():
    """Ruling K: kasus minimum tidak memakai sumber arus (inverter), sama dengan pandapower."""
    if not available():
        pytest.skip("pandapower tidak terpasang")
    net = init_model()
    year = 2030
    inverters = {g.id for g in net.gens if g.tp in ("solar", "wind", "bess") and g.cod <= year}
    assert inverters
    for kind in ("3ph", "1ph"):
        res = run_fault(net, year, FaultPoint("bus", "sgk"), FaultOptions(kind=kind, case="min"))
        expected = all_bus(year, "min").buses["sgk"].ikss_ka[kind]
        assert abs(res.ikss_ka - expected) <= 0.01 * expected
        assert res.check is not None and "SC07" not in rules(res)
        assert not inverters & {s.gen for s in res.sources}
    mx = run_fault(net, year, FaultPoint("bus", "sgk"), FaultOptions(case="max"))
    assert inverters & {s.gen for s in mx.sources}


# ------------------------------------------------------------------ titik yang tidak dapat dihitung
def test_pulau_hanya_inverter():
    net = Network(
        buses=[bus("A"), bus("X"), bus("Y")],
        lines=[line("L1", "X", "Y")],
        gens=[grid("A"), Gen("PV", "PLTS", "solar", 20, 2020, None, "X")],
    )
    res = run_fault(net, 2026, FaultPoint("bus", "Y"))
    assert res.status == "blocked"
    sc08 = [i for i in res.issues if i.rule == "SC08"]
    assert sc08 and sc08[0].sev == "alarm"
    assert "pulau hanya berisi sumber arus (inverter)" in sc08[0].msg
    assert res.ikss_ka is None
    # pulau tanpa sumber apa pun
    net.gens.pop()
    res = run_fault(net, 2026, FaultPoint("bus", "Y"))
    assert res.status == "blocked" and "pulau tanpa sumber tegangan" in next(i.msg for i in res.issues if i.rule == "SC08")


def no_ground_path(c0=None) -> Network:
    """Jaringan luar 150 kV, trafo YNd ke 20 kV, saluran 20 kV: sisi D tanpa jalur urutan nol."""
    return Network(
        buses=[bus("A"), bus("B", 20), bus("C", 20)],
        lines=[line("L1", "B", "C", 10.0, c0=c0, kv=20)],
        trafos=[Trafo("T1", "T1", "A", "B", 30.0, 10.0, 2020, vkr=0.5, vg="YNd5")],
        gens=[grid("A")],
    )


def test_gangguan_tanah_tanpa_pentanahan():
    net = no_ground_path()
    one = run_fault(net, 2026, FaultPoint("bus", "C"), FaultOptions(kind="1ph"))
    assert one.status == "ok"
    assert one.ikss_ka == 0.0
    assert np.all(np.abs(one.i_abc_ka) == 0)
    assert "SC09" in rules(one) and "SC08" not in rules(one)
    assert "SC07" not in rules(one)  # pandapower memberi ~1e-45 kA: bukan selisih
    g2 = run_fault(net, 2026, FaultPoint("bus", "C"), FaultOptions(kind="2ph_g"))
    f2 = run_fault(net, 2026, FaultPoint("bus", "C"), FaultOptions(kind="2ph"))
    assert g2.ikss_ka == pytest.approx(f2.ikss_ka, rel=1e-9)
    assert g2.ie_ka == pytest.approx(0.0, abs=1e-12)
    # Ruling I: dengan C0 saluran ada jalur kapasitif: arus kecil tetapi tidak nol
    cap = run_fault(no_ground_path(c0=5.0), 2026, FaultPoint("bus", "C"), FaultOptions(kind="1ph"))
    assert 0.0 < cap.ikss_ka < 0.1
    assert "SC09" in rules(cap)


def opened_and_merged() -> Network:
    """A (jaringan luar) - B - C; M digabung ke B oleh saklar bus-bus; L3 (A-M) dibuka saklar bus-cabang di A;
    L4 dua sirkuit B-C; bus D belum beroperasi."""
    return Network(
        buses=[bus("A"), bus("B"), bus("M"), bus("C"), bus("D", cod=2030)],
        lines=[line("L1", "A", "B"), line("L3", "A", "M"), line("L4", "B", "C", ckt=2), line("L5", "C", "D")],
        gens=[grid("A")],
        switches=[Switch("S1", "Kopel B-M", "B", "M", "bb", True, 2020), Switch("S2", "PMT L3", "A", "L3", "bc", False, 2020)],
    )


@pytest.mark.parametrize(
    "point, name",
    [
        (FaultPoint("bus", "D"), "D"),
        (FaultPoint("bus", "Z"), "Z"),
        (FaultPoint("line", "L3", 50.0), "L3"),
        (FaultPoint("line", "L4", 50.0, circuit=3), "L4"),
        (FaultPoint("line", "LX", 50.0), "LX"),
        (FaultPoint("line", "L5", 50.0), "L5"),
    ],
)
def test_titik_tidak_beroperasi(point, name):
    res = run_fault(opened_and_merged(), 2026, point)
    assert res.status == "blocked"
    sc08 = [i for i in res.issues if i.rule == "SC08"]
    assert sc08 and name in sc08[0].msg
    assert res.ikss_ka is None and not res.branches


def test_bus_digabung_saklar():
    net = opened_and_merged()
    rep = run_fault(net, 2026, FaultPoint("bus", "B"), FaultOptions(kind="1ph"))
    mem = run_fault(net, 2026, FaultPoint("bus", "M"), FaultOptions(kind="1ph"))
    assert mem.status == "ok" and mem.point.id == "M"
    assert mem.ikss_ka == pytest.approx(rep.ikss_ka, rel=1e-12)
    assert rel(mem.i_abc_ka, rep.i_abc_ka) < 1e-12
    assert all(b.id != "L3" for b in mem.branches)
    assert {"A", "B", "M", "C"} <= set(mem.buses)
    assert mem.buses["M"].v_min_pu == pytest.approx(mem.buses["B"].v_min_pu)


# ------------------------------------------------------------------ saluran dua sirkuit
def test_saluran_dua_sirkuit():
    net = Network(buses=[bus("A"), bus("B")], lines=[line("L", "A", "B", 40.0, ckt=2)], gens=[grid("A")])
    year = 2026
    for kind in ("3ph", "1ph"):
        opt = FaultOptions(kind=kind)
        at_a = run_fault(net, year, FaultPoint("bus", "A"), opt)
        at_b = run_fault(net, year, FaultPoint("bus", "B"), opt)
        p0 = run_fault(net, year, FaultPoint("line", "L", 0.0, 1), opt)
        p100 = run_fault(net, year, FaultPoint("line", "L", 100.0, 1), opt)
        assert abs(p0.ikss_ka - at_a.ikss_ka) <= 1e-6 * at_a.ikss_ka
        assert abs(p100.ikss_ka - at_b.ikss_ka) <= 1e-6 * at_b.ikss_ka
        assert rel(p100.i_abc_ka, at_b.i_abc_ka) < 1e-6
    mid = run_fault(net, year, FaultPoint("line", "L", 50.0, 1))
    rows = {b.circuit: b for b in mid.branches if b.kind == "line" and b.id == "L"}
    assert set(rows) == {0, 1} and len([b for b in mid.branches if b.id == "L"]) == 2
    assert rows[1].ends[0].bus == "A" and rows[1].ends[1].bus == "B"
    assert abs(rows[1].i_max_ka - rows[0].i_max_ka) > 0.01 * rows[1].i_max_ka
    assert any("Kopling bersama" in a for a in mid.meta["assumptions"])
    assert not any("Kopling bersama" in a for a in at_a.meta["assumptions"])


# ------------------------------------------------------------------ arah dan hukum arus Kirchhoff
def test_arah_menuju_gangguan():
    res = run_fault(chain(), 2026, FaultPoint("bus", "C"))
    assert {b.id: b.forward for b in res.branches} == {"L1": True, "L2": True}
    assert res.branches[0].i_max_ka == pytest.approx(res.branches[1].i_max_ka, rel=1e-9)
    rev = run_fault(chain(reverse_l2=True), 2026, FaultPoint("bus", "C"))
    assert {b.id: b.forward for b in rev.branches} == {"L1": True, "L2": False}
    # tanpa arus: arah tidak ditentukan
    far = run_fault(chain(), 2026, FaultPoint("bus", "C"), FaultOptions(rf_ohm=1e12))
    assert all(b.forward is None for b in far.branches)


@pytest.mark.parametrize("kind", ["1ph", "2ph_g"])
@pytest.mark.parametrize("at", ["sg2", "pnk", "sgk"])
def test_kcl_cabang_di_bus_gangguan(kind, at):
    """Arus yang tiba di bus gangguan lewat cabang (arus masuk cabang dibalik tanda) ditambah kontribusi sumber di bus
    itu sama dengan arus gangguan."""
    net = init_model()
    res = run_fault(net, 2026, FaultPoint("bus", at), FaultOptions(kind=kind))
    assert res.status == "ok"
    total = np.zeros(3, dtype=complex)
    for b in res.branches:
        for end in b.ends:
            if end.bus == at:
                total -= np.asarray(end.i_abc_ka)
    gen_bus = {g.id: g.bus for g in net.gens}
    for s in res.sources:
        if gen_bus[s.gen] == at:
            total += np.asarray(s.i_abc_ka)
    assert rel(total, res.i_abc_ka) < 1e-6
    i0x3 = sum(-e.i0x3_ka for b in res.branches for e in b.ends if e.bus == at)
    assert res.ie_ka > 0 and abs(i0x3) <= res.ie_ka * (1 + 1e-9)


def test_model_tidak_berubah():
    net = init_model()
    before = model_hash(net)
    dump = net.to_dict()
    res = run_fault(net, 2026, FaultPoint("line", "L-03", 30.0), FaultOptions(kind="1ph"))
    assert res.status == "ok"
    assert model_hash(net) == before and net.to_dict() == dump
    assert res.meta["model_hash"] == before
    row = next(b for b in res.branches if b.id == "L-03")
    assert (row.ends[0].bus, row.ends[1].bus) == ("pnk", "sgg")
    assert res.check is None and any("hanya untuk gangguan di bus" in a for a in res.meta["assumptions"])


def test_saluran_terganggu_dari_dua_ujung_tanpa_arah():
    """Arus masuk ke titik gangguan dari kedua ujung: satu arah untuk baris gabungan a+b akan menyesatkan."""
    net = Network(buses=[bus("A"), bus("B")], lines=[line("L", "A", "B", 40.0, ckt=2)],
                  gens=[grid("A", 500.0), Gen("EG2", "Jaringan kuat", "import", 100, 2020, None, "B", sk=20000.0)])
    res = run_fault(net, 2026, FaultPoint("line", "L", 90.0, 1))
    rows = {b.circuit: b for b in res.branches if b.id == "L"}
    a, b = (max(abs(x) for x in e.i_abc_ka) for e in rows[1].ends)
    assert b > 2 * a > 0
    assert rows[1].forward is None
    assert rows[0].forward is not None  # sirkuit sehat tetap berarah
    # di ujung saluran hanya satu belahan: arahnya tetap
    end = run_fault(net, 2026, FaultPoint("line", "L", 100.0, 1))
    assert next(x for x in end.branches if x.id == "L" and x.circuit == 1).forward is True


def test_arus_urutan_sumber():
    res = run_fault(init_model(), 2026, FaultPoint("bus", "pnk"), FaultOptions(kind="1ph"))
    assert res.sources
    for s in res.sources:
        i0, i1, i2 = s.i_seq_ka
        assert abs(i0 + i1 + i2 - s.i_abc_ka[0]) <= 1e-9 * max(s.i_max_ka, 1.0)
        a = np.exp(2j * np.pi / 3)
        assert abs(i0 + a * a * i1 + a * i2 - s.i_abc_ka[1]) <= 1e-9 * max(s.i_max_ka, 1.0)


@pytest.mark.parametrize("pos,end", [(1e-12, "a"), (100.0 - 1e-12, "b")])
def test_posisi_nyaris_di_ujung_dibulatkan(pos, end):
    net = init_model()
    l = net.get("line", "L-01")
    res = run_fault(net, 2026, FaultPoint("line", "L-01", pos))
    ref = run_fault(net, 2026, FaultPoint("bus", getattr(l, end)))
    assert "SC10" not in rules(res)
    assert res.ikss_ka == pytest.approx(ref.ikss_ka, rel=1e-9)


# ------------------------------------------------------------------ pentanahan netral, geser fasa
def with_20kv(vg="Dyn5", **neutral) -> Network:
    net = init_model()
    net.buses.append(Bus("d20", "GI Singkawang 20 kV", 20, "PQ", 2020))
    net.trafos.append(Trafo("T-20", "Trafo distribusi", "sgk", "d20", 60.0, 12.0, 2020, vkr=0.5, vg=vg, **neutral))
    return net


def test_netral_menurunkan_arus_tanah():
    p = FaultPoint("bus", "d20")
    solid1 = run_fault(with_20kv(), 2026, p, FaultOptions(kind="1ph"))
    ner1 = run_fault(with_20kv(rn_lv=40.0), 2026, p, FaultOptions(kind="1ph"))
    assert ner1.ikss_ka < solid1.ikss_ka / 10
    solid3 = run_fault(with_20kv(), 2026, p)
    ner3 = run_fault(with_20kv(rn_lv=40.0), 2026, p)
    assert ner3.ikss_ka == pytest.approx(solid3.ikss_ka, rel=1e-12)
    if available():  # Dyn dengan Rn sisi YN dapat dinyatakan di pandapower
        assert ner1.check is not None and "SC07" not in rules(ner1)


def test_ynyn_dengan_netral_tanpa_cek_silang():
    """Ruling E: YNyn dengan data netral sengaja berbeda dari pandapower; cek silang dilewati."""
    res = run_fault(with_20kv(vg="YNyn0", rn_lv=40.0), 2026, FaultPoint("bus", "d20"), FaultOptions(kind="1ph"))
    assert res.status == "ok" and res.check is None
    assert any("YNyn" in a for a in res.meta["assumptions"])


def test_geser_fasa_tidak_konsisten_sc10():
    """Ruling N: loop trafo 30 derajat dan 0 derajat."""
    net = Network(
        buses=[bus("A"), bus("B", 20), bus("C", 20)],
        lines=[line("L1", "B", "C", 5.0, kv=20)],
        trafos=[
            Trafo("T1", "T1", "A", "B", 30.0, 10.0, 2020, vkr=0.5, vg="YNd1", shift=30.0),
            Trafo("T2", "T2", "A", "C", 30.0, 10.0, 2020, vkr=0.5, vg="YNd0", shift=0.0),
        ],
        gens=[grid("A")],
    )
    res = run_fault(net, 2026, FaultPoint("bus", "B"))
    assert res.status == "ok"
    sc10 = [i for i in res.issues if i.rule == "SC10"]
    assert sc10 and sc10[0].sev == "caution"
    assert sc10[0].msg == "Geser fasa trafo dalam loop tidak konsisten"
    assert all(b in sc10[0].det for b in ("A", "B", "C")) and "vector group" in sc10[0].det
    assert res.check is None and "SC07" not in rules(res)
    from nusagrid.engine.shortcircuit import RULES

    assert RULES["SC10"][0] == "caution" and {"SC07", "SC08", "SC09"} <= set(RULES)


def test_trafo3_satu_baris_per_belitan():
    net = Network(
        buses=[bus("H"), bus("M", 66), bus("L", 20)],
        trafo3s=[Trafo3("X1", "Trafo X1", "H", "M", "L", 100.0, 100.0, 50.0, 12.0, 18.0, 6.0, 2020,
                        vkr_hm=0.3, vkr_hl=0.4, vkr_ml=0.2, vg="YNyn0d5")],
        gens=[grid("H")],
    )
    res = run_fault(net, 2026, FaultPoint("bus", "M"), FaultOptions(kind="1ph"))
    assert res.status == "ok" and res.ikss_ka > 0
    rows = {b.winding: b for b in res.branches if b.kind == "trafo3"}
    assert set(rows) == {"hv", "mv", "lv"}
    assert {w: r.ends[0].bus for w, r in rows.items()} == {"hv": "H", "mv": "M", "lv": "L"}
    assert all(r.ends[1].bus == "" and r.name == "Trafo X1" for r in rows.values())
    # belitan D: tidak ada arus ke bus LV; arus urutan nol beredar di delta (tampak di ujung bintang)
    assert max(abs(x) for x in rows["lv"].ends[0].i_abc_ka) == pytest.approx(0.0, abs=1e-9)
    assert abs(rows["lv"].ends[1].i0x3_ka) > 0
    assert set(res.buses) == {"H", "M", "L"}  # bus bintang tidak dilaporkan
    # baris nilai tipikal trafo 3 belitan hanya pada model yang memilikinya
    assert sum(a.startswith("Trafo 3 belitan tanpa data urutan nol") for a in res.meta["assumptions"]) == 1
    plain = run_fault(init_model(), 2026, FaultPoint("bus", "pnk"))
    assert not any(a.startswith("Trafo 3 belitan tanpa data urutan nol") for a in plain.meta["assumptions"])
    # Ruling R: ujung bintang memakai kV bus luar belitan, jadi arus seri sama di kedua ujung
    for w in ("hv", "mv"):
        a, b = (np.abs(np.asarray(e.i_abc_ka)) for e in rows[w].ends)
        assert np.allclose(a, b, rtol=1e-9), w
    if available():  # Ruling P: YNynd tanpa netral dibandingkan dengan trafo3w pandapower
        assert res.check is not None and "SC07" not in rules(res)
        assert rel(res.check[0], res.check[1]) < 0.01
        # netral trafo tiga belitan tidak dapat dinyatakan di trafo3w pandapower: cek silang dilewati
        net.trafo3s[0].rn_mv = 5.0
        res = run_fault(net, 2026, FaultPoint("bus", "M"), FaultOptions(kind="1ph"))
        assert res.status == "ok" and res.check is None
        assert any("impedansi netral trafo 3 belitan X1" in a for a in res.meta["assumptions"])


@pytest.mark.parametrize("kind", ["3ph", "1ph"])
def test_arah_trafo3_impedansi_bintang_nol(kind):
    """Ruling Q: belitan MV dengan impedansi bintang ~0 (vk_hm + vk_ml = vk_hl). |V1| tidak menentukan arah;
    arus I1 relatif terhadap arus gangguan yang menentukan."""
    net = Network(
        buses=[bus("A"), bus("H"), bus("M", 66), bus("L", 20)],
        lines=[line("L1", "A", "H")],
        trafo3s=[Trafo3("X1", "Trafo X1", "H", "M", "L", 100.0, 100.0, 50.0, 12.0, 18.0, 6.0, 2020,
                        vkr_hm=0.3, vkr_hl=0.4, vkr_ml=0.2, vg="YNyn0d5")],
        gens=[grid("A")],
    )
    res = run_fault(net, 2026, FaultPoint("bus", "M"), FaultOptions(kind=kind))
    rows = {(b.kind, b.winding): b for b in res.branches}
    assert rows[("trafo3", "mv")].forward is False  # arus dari bintang ke M (ujung a)
    assert rows[("trafo3", "hv")].forward is True  # H -> bintang, menuju gangguan
    assert rows[("line", "")].forward is True  # A -> H
    assert rows[("trafo3", "lv")].forward is None  # tidak ada arus ke bus L


@pytest.mark.parametrize("kind", ["3ph", "1ph"])
def test_arah_trafo_dua_belitan(kind):
    """Trafo Dyn5 (geser fasa 150 derajat) ke sisi gangguan, dibalik a/b, dan trafo pentanahan YNd di bus gangguan
    yang hanya mengalirkan arus urutan nol."""
    def model(reverse: bool) -> Network:
        t = (Trafo("T1", "T1", "B", "A", 30.0, 10.0, 2020, vkr=0.5, vg="Dyn5", shift=150.0) if reverse
             else Trafo("T1", "T1", "A", "B", 30.0, 10.0, 2020, vkr=0.5, vg="Dyn5", shift=150.0))
        return Network(
            buses=[bus("A"), bus("B", 20), bus("C", 20), bus("E", 6)],
            lines=[line("L1", "B", "C", 5.0, kv=20)],
            trafos=[t, Trafo("TE", "Trafo pentanahan", "C", "E", 5.0, 6.0, 2020, vkr=0.5, vg="YNd1")],
            gens=[grid("A")],
        )

    res = run_fault(model(False), 2026, FaultPoint("bus", "C"), FaultOptions(kind=kind))
    fw = {b.id: b.forward for b in res.branches}
    assert fw["T1"] is True and fw["L1"] is True
    # trafo pentanahan: tanpa arus urutan positif; pada 1ph arus netral mengalir dari trafo ke C (ujung a)
    assert fw["TE"] is (False if kind == "1ph" else None)
    rev = run_fault(model(True), 2026, FaultPoint("bus", "C"), FaultOptions(kind=kind))
    assert {b.id: b.forward for b in rev.branches}["T1"] is False


def test_cek_silang_dilewati_pulau_besar(monkeypatch):
    """Ruling O: pulau lebih dari batas bus tidak dibandingkan dengan pandapower."""
    from nusagrid.engine import fault

    monkeypatch.setattr(fault, "CHECK_MAX_BUSES", 2)
    res = run_fault(chain(), 2026, FaultPoint("bus", "C"))
    assert res.status == "ok" and res.check is None
    assert any(a.startswith("Cek silang pandapower dilewati: pulau lebih dari 2 bus") for a in res.meta["assumptions"])
    assert fault.CHECK_MAX_BUSES == 2
    monkeypatch.undo()
    assert run_fault(chain(), 2026, FaultPoint("bus", "C")).check is not None or not available()


def test_hasil_lengkap_dan_meta():
    net = init_model()
    res = run_fault(net, 2026, FaultPoint("bus", "sgg"), FaultOptions(kind="1ph", rf_ohm=2.0, xf_ohm=1.0))
    assert res.status == "ok" and res.check is None  # Zf tidak nol: tanpa cek silang
    assert len(res.i_abc_ka) == 3 and len(res.i_seq_ka) == 3
    assert res.ie_ka == pytest.approx(abs(3 * res.i_seq_ka[0]), rel=1e-12)
    assert [b.i_max_ka for b in res.branches] == sorted((b.i_max_ka for b in res.branches), reverse=True)
    assert res.buses["sgg"].v_min_pu < res.buses["pnk"].v_min_pu
    assert {s.gen for s in res.sources} >= {"G-01", "G-09"}
    assert "SC01" in rules(res)
    m = res.meta
    for key in ("engine", "method", "case", "faults", "c_factor", "year", "model_hash", "time", "assumptions",
                "validation", "point", "kind", "zf_ohm"):
        assert key in m, key
    assert m["kind"] == "1ph" and m["zf_ohm"] == complex(2.0, 1.0)
    assert any("arus reaktif murni" in a for a in m["assumptions"])


@pytest.mark.slow
def test_kinerja_2000_bus():
    from test_perf_pf import spread_2000

    net = spread_2000()
    point = FaultPoint("bus", net.buses[len(net.buses) // 2].id)
    opt = FaultOptions()  # pulau > 300 bus: cek silang pandapower dilewati (Ruling O)
    run_fault(net, 2026, point, opt)
    ts = []
    for _ in range(3):
        t = time.perf_counter()
        res = run_fault(net, 2026, point, opt)
        ts.append(time.perf_counter() - t)
    assert res.status == "ok" and res.check is None
    print(f"\nrun_fault 2000 bus: {[round(x * 1000) for x in ts]} ms")
    assert statistics.median(ts) <= 0.5, f"{statistics.median(ts):.3f} s"


# ------------------------------------------------------------------ inverter mode grid code
def gridcode_net(**kw) -> Network:
    """A (jaringan luar) - B (PLTS grid code) - C."""
    net = chain()
    net.gens.append(Gen("PV", "PLTS", "solar", 50, 2020, None, "B", sn=60.0, k_sc=1.2, sc_mode="gridcode", **kw))
    return net


def test_gridcode_satu_titik():
    from nusagrid.engine.fault import GRIDCODE_NOTE

    res = run_fault(gridcode_net(), 2026, FaultPoint("bus", "C"))
    assert res.status == "ok"
    assert GRIDCODE_NOTE in res.meta["assumptions"]
    assert res.check is None and any("grid code" in a and "pandapower" in a for a in res.meta["assumptions"])
    assert "SC11" not in rules(res) and "SC07" not in rules(res)
    assert any(i.rule == "SC01" and "k_q" in i.det for i in res.issues)  # k_q kosong = 2, tipikal
    pv = next(s for s in res.sources if s.gen == "PV")
    iec = run_fault(_iec_net(), 2026, FaultPoint("bus", "C"))
    pv_iec = next(s for s in iec.sources if s.gen == "PV")
    # arah arus sama dengan mode IEC (sudut prafault terminal), besaran Iq <= k In
    assert pv.i_max_ka <= pv_iec.i_max_ka * (1 + 1e-9)
    assert abs(np.angle(pv.i_seq_ka[1] / pv_iec.i_seq_ka[1])) < 1e-9
    assert res.ikss_ka <= iec.ikss_ka + 1e-9  # fasor, bukan jumlah besaran


@pytest.mark.parametrize("kind", ["3ph", "2ph", "2ph_g", "1ph"])
def test_gridcode_gangguan_di_hulu_tanpa_sc11(kind):
    """Gangguan di bus jaringan luar, hulu inverter radial: iterasi konvergen (arah arus tetap pada sudut prafault)."""
    res = run_fault(gridcode_net(), 2026, FaultPoint("bus", "A"), FaultOptions(kind=kind))
    assert res.status == "ok" and "SC11" not in rules(res)
    assert any(s.gen == "PV" and s.i_max_ka > 0 for s in res.sources)


def _iec_net() -> Network:
    net = gridcode_net()
    net.gens[-1].sc_mode = None
    return net


def test_gridcode_tidak_konvergen_sc11(monkeypatch):
    from nusagrid.engine import fault_native
    from nusagrid.engine.shortcircuit import RULES

    monkeypatch.setattr(fault_native, "_MAX_ITER", 1)
    # Rf 20 ohm: tegangan terminal sekitar 0,8 pu, Iq tidak jenuh sehingga titik awal k In bukan titik tetap
    res = run_fault(gridcode_net(), 2026, FaultPoint("bus", "C"), FaultOptions(rf_ohm=20.0))
    assert res.status == "ok"
    sc11 = [i for i in res.issues if i.rule == "SC11"]
    assert len(sc11) == 1 and sc11[0].sev == "caution"
    assert sc11[0].msg == "Iterasi inverter grid code tidak konvergen"
    assert "1 iterasi" in sc11[0].det and "sisa" in sc11[0].det
    assert RULES["SC11"] == ("caution", "Iterasi inverter grid code tidak konvergen")


def test_gridcode_kasus_min_tanpa_inverter():
    res = run_fault(gridcode_net(), 2026, FaultPoint("bus", "C"), FaultOptions(case="min"))
    assert "PV" not in {s.gen for s in res.sources}
    assert not any("grid code" in a for a in res.meta["assumptions"])

"""Hubung singkat IEC 60909 (pandapower): rumus analitik, model contoh, nilai tipikal, dan kapasitas pemutus.

Rumus acuan (IEC 60909-0, tegangan di atas 1 kV, kasus maksimum c = 1,10):
  jaringan luar  |Zq| = c Un^2 / Sk",  Zq = |Zq| (R/X + j) / akar(1 + (R/X)^2)
  3 fasa         Ik" = c Un / (akar3 |Z1|)
  2 fasa         Ik" = c Un / |Z1 + Z2| = akar3/2 x Ik"3 bila Z2 = Z1
  1 fasa         Ik" = akar3 c Un / |Z1 + Z2 + Z0|
pandapower mendefinisikan Sk" jaringan luar sehingga Ik" di busnya = Sk" / (akar3 Un).
"""
import cmath
import math
import os

import pytest

pytest.importorskip("pandapower")

from nusagrid.core.excel_io import export_workbook, import_workbook  # noqa: E402
from nusagrid.core.model import Bus, Gen, Line, Load, Network  # noqa: E402
from nusagrid.core.sample import init_model  # noqa: E402
from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit  # noqa: E402

C_MAX = 1.1
SQ3 = math.sqrt(3)


def two_bus(sk=3000.0, length=50.0, r=0.119, x=0.397, r0=None, x0=None) -> Network:
    """Jaringan luar 150 kV di bus A, saluran ke bus B."""
    return Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, length, None, r, x, 200, 2020, 1, r0=r0, x0=x0)],
        gens=[Gen("G1", "Jaringan luar", "import", 100, 2020, None, "A", sk=sk)],
        loads=[Load("D1", "Beban B", "B", 50, 0.9)],
    )


def z_grid(sk: float, un: float = 150.0, rx: float = 0.1) -> complex:
    return C_MAX * un**2 / sk * (rx + 1j) / math.sqrt(1 + rx**2)


def rel(a: float, b: float) -> float:
    return abs(a - b) / abs(b)


# ---------------------------------------------------------------- rumus analitik
def test_jaringan_luar_sama_dengan_rumus():
    net = Network(buses=[Bus("A", "Bus A", 150, "Slack", 2020)], gens=[Gen("G1", "Impor", "import", 100, 2020, None, "A", sk=3000.0)])
    r = run_short_circuit(net, 2026)
    b = r.buses["A"]
    ik3 = 3000.0 / (SQ3 * 150.0)
    assert rel(b.ikss_ka["3ph"], ik3) < 1e-9
    assert rel(b.ikss_ka["2ph"], SQ3 / 2 * ik3) < 1e-9
    # nilai tipikal jaringan luar: X0/X = 1 dan R0/X0 = R/X, jadi Z0 = Z1 dan Ik"1 = Ik"3
    assert rel(b.ikss_ka["1ph"], ik3) < 1e-9
    assert rel(b.skss_mva, 3000.0) < 1e-9


def test_saluran_sama_dengan_rumus():
    r = run_short_circuit(two_bus(), 2026)
    zq = z_grid(3000.0)
    zl = complex(0.119, 0.397) * 50
    z1 = zq + zl
    z0 = zq + 3 * zl  # nilai tipikal: Z0 saluran = 3 x Z1; Z0 jaringan luar = Zq
    b = r.buses["B"]
    assert rel(b.ikss_ka["3ph"], C_MAX * 150 / (SQ3 * abs(z1))) < 1e-6
    assert rel(b.ikss_ka["2ph"], C_MAX * 150 / abs(2 * z1)) < 1e-6
    assert rel(b.ikss_ka["1ph"], SQ3 * C_MAX * 150 / abs(2 * z1 + z0)) < 1e-6


def test_data_urutan_nol_saluran_dipakai():
    r = run_short_circuit(two_bus(r0=0.30, x0=1.40), 2026)
    zq = z_grid(3000.0)
    z1 = zq + complex(0.119, 0.397) * 50
    z0 = zq + complex(0.30, 1.40) * 50
    assert rel(r.buses["B"].ikss_ka["1ph"], SQ3 * C_MAX * 150 / abs(2 * z1 + z0)) < 1e-6
    assert not any(i.rule == "SC01" and i.k == "line" for i in r.issues)


def test_mesin_sinkron_memakai_trafo_step_up_dan_memberi_arus_satu_fasa():
    """Mesin sinkron dimodelkan sebagai power station unit (mesin + trafo step-up YNd tipikal). Tanpa itu,
    gangguan satu fasa di 150 kV tidak punya jalur urutan nol dan pandapower memberi 0 kA."""
    net = Network(
        buses=[Bus("A", "GI A", 150, "Slack", 2020)],
        gens=[Gen("G1", "PLTU", "coal", 85, 2020, None, "A", sn=100.0, xdss=0.20)],
    )
    r = run_short_circuit(net, 2026)
    b = r.buses["A"]
    # perkiraan tanpa faktor koreksi KS: c Sn / (akar3 Un (X"d + vk)); KS mengubahnya beberapa persen
    approx = C_MAX * 100.0 / (SQ3 * 150.0 * (0.20 + 0.12))
    assert rel(b.ikss_ka["3ph"], approx) < 0.15
    assert b.ikss_ka["1ph"] > 0.5 * b.ikss_ka["3ph"]
    typical = {u.id: u.fields for u in r.typical}
    assert "trafo step-up" in typical["G1"]
    assert 'X"d' not in typical["G1"] and "daya pengenal" not in typical["G1"]


def test_inverter_tanpa_urutan_nol():
    """PLTS sendirian: sumber arus k x In tanpa jalur urutan nol, jadi gangguan satu fasa 0 kA."""
    net = Network(
        buses=[Bus("A", "GI A", 150, "Slack", 2020), Bus("B", "GI B", 150, "PQ", 2020)],
        lines=[Line("L1", "A", "B", 150, 20, None, 0.119, 0.397, 200, 2020)],
        gens=[Gen("G1", "PLTU", "coal", 85, 2020, None, "A"), Gen("S1", "PLTS", "solar", 50, 2020, None, "B")],
    )
    with_pv = run_short_circuit(net, 2026).buses["B"].ikss_ka["3ph"]
    net.gens.pop()
    without = run_short_circuit(net, 2026).buses["B"].ikss_ka["3ph"]
    assert with_pv > without  # PLTS menambah arus 3 fasa


# ---------------------------------------------------------------- model contoh
@pytest.mark.parametrize("year", [2026, 2030, 2035])
def test_model_contoh_semua_bus_terhitung(year):
    net = init_model()
    before = net.to_dict()
    r = run_short_circuit(net, year)
    assert net.to_dict() == before  # model tidak diubah
    assert r.status == "ok"
    live = {b.id for b in net.buses if b.cod <= year}
    assert set(r.buses) == live
    for b in r.buses.values():
        assert b.ikss_ka["3ph"] > 0
        assert b.ikss_ka["1ph"] > 0  # setiap pulau punya mesin sinkron dengan trafo step-up YN
        # akar3/2 = 0,866 untuk sumber tegangan; sumber inverter (sumber arus) menyumbang arus penuh pada
        # gangguan 2 fasa (IEC 60909-0:2016), dan faktor koreksi mesin KG/KS menggeser rasio, jadi rasio
        # di bus dengan banyak PLTS/BESS/PLTB naik sampai sekitar 0,93
        assert 0.84 < b.ikss_ka["2ph"] / b.ikss_ka["3ph"] < 0.95
        assert b.ip_ka > b.ikss_ka["3ph"] * math.sqrt(2)  # arus puncak memuat komponen DC
        assert b.ith_ka >= b.ikss_ka["3ph"]
    assert r.meta["model_hash"] and r.meta["engine"].startswith("pandapower")
    assert "IEC 60909" in r.meta["method"]


def test_model_contoh_nilai_tipikal_dilaporkan():
    r = run_short_circuit(init_model(), 2026)
    sc01 = [i for i in r.issues if i.rule == "SC01"]
    assert sc01 and all(i.sev == "info" for i in sc01)
    assert len(sc01) == len(r.typical)
    kinds = {i.k for i in sc01}
    assert {"line", "trafo", "gen"} <= kinds
    assert any("nilai tipikal" in a.lower() or "tipikal" in a for a in r.meta["assumptions"])


def test_arus_naik_saat_pembangkit_bertambah():
    net = init_model()
    a = run_short_circuit(net, 2026).buses["pnk"].ikss_ka["3ph"]
    b = run_short_circuit(net, 2035).buses["pnk"].ikss_ka["3ph"]
    assert b > a


def test_kasus_minimum_lebih_kecil():
    net = init_model()
    mx = run_short_circuit(net, 2026, ShortCircuitOptions(case="max", faults=("3ph",)))
    mn = run_short_circuit(net, 2026, ShortCircuitOptions(case="min", faults=("3ph",)))
    for bid in mx.buses:
        assert mn.buses[bid].ikss_ka["3ph"] < mx.buses[bid].ikss_ka["3ph"]


# ---------------------------------------------------------------- kapasitas pemutus dan keadaan khusus
def test_kapasitas_pemutus():
    net = two_bus()
    ik = run_short_circuit(net, 2026).buses["B"].ik_max()
    net.buses[1].ib = ik * 0.8
    r = run_short_circuit(net, 2026)
    assert r.buses["B"].status == "alarm"
    assert [i.rule for i in r.issues if i.id == "B" and i.rule.startswith("SC0") and i.rule != "SC01"] == ["SC03"]
    net.buses[1].ib = ik / 0.95
    r = run_short_circuit(net, 2026)
    assert r.buses["B"].status == "caution"
    assert any(i.rule == "SC04" and i.id == "B" for i in r.issues)
    net.buses[1].ib = ik * 2
    r = run_short_circuit(net, 2026)
    assert r.buses["B"].status == "ok" and math.isclose(r.buses["B"].duty_pct, 50.0, rel_tol=1e-9)
    assert not any(i.rule in ("SC03", "SC04") for i in r.issues)


def test_pulau_tanpa_sumber():
    net = two_bus()
    net.buses.append(Bus("C", "Bus C", 150, "PQ", 2020))
    net.buses.append(Bus("D", "Bus D", 150, "PQ", 2020))
    net.lines.append(Line("L2", "C", "D", 150, 10, None, 0.119, 0.397, 200, 2020))
    r = run_short_circuit(net, 2026)
    assert r.status == "partial"
    assert set(r.unsolved_buses) == {"C", "D"}
    assert any(i.rule == "SC02" for i in r.issues)
    assert {"A", "B"} <= set(r.buses)


def test_data_tidak_lengkap_memblokir():
    net = two_bus()
    net.lines[0].x = None
    r = run_short_circuit(net, 2026)
    assert r.status == "blocked"
    assert any(i.rule == "PF01" and i.sev == "alarm" for i in r.issues)
    assert r.buses == {}


def test_data_lengkap_tanpa_nilai_tipikal():
    net = two_bus(r0=0.3, x0=1.2)
    r = run_short_circuit(net, 2026)
    assert r.typical == []
    assert not any(i.rule == "SC01" for i in r.issues)


def test_pilihan_tidak_valid():
    with pytest.raises(ValueError):
        run_short_circuit(two_bus(), 2026, ShortCircuitOptions(case="sedang"))
    with pytest.raises(ValueError):
        run_short_circuit(two_bus(), 2026, ShortCircuitOptions(faults=("3fasa",)))


# ---------------------------------------------------------------- data baru pada model dan Excel
def test_model_tanpa_data_baru_kamusnya_tetap():
    """Kolom baru kosong tidak ditulis ke kamus, jadi model lama dan sidik modelnya tidak berubah."""
    d = init_model().to_dict()
    for coll in d.values():
        for row in coll:
            assert not {"ib", "c", "r0", "x0", "c0", "vkr", "vg", "vk0", "vkr0", "sn", "xdss", "sk", "pa", "pb", "pc"} & set(row)


def test_data_baru_bertahan_di_excel(tmp_path):
    net = init_model()
    net.buses[0].ib = 40.0
    net.lines[0].c, net.lines[0].r0, net.lines[0].x0, net.lines[0].c0 = 9.1, 0.36, 1.19, 5.2
    net.trafos[0].vkr, net.trafos[0].vg, net.trafos[0].vk0, net.trafos[0].vkr0 = 0.25, "YNyn0", 11.0, 0.3
    net.gens[0].sn, net.gens[0].xdss = 120.0, 0.18
    net.gens[8].sk = 4500.0
    net.loads[0].pa, net.loads[0].pb, net.loads[0].pc = 40.0, 35.0, 25.0
    p = os.path.join(str(tmp_path), "model.xlsx")
    export_workbook(net, p, 2026, "Uji", "2026 Eksisting")
    res = import_workbook(p)
    assert res.errors == [] and res.warnings == []
    assert res.net.to_dict() == net.to_dict()


def test_vector_group_dengan_angka_jam_diterima():
    net = init_model()
    for t in net.trafos:
        t.vg = "YNyn0"
    r = run_short_circuit(net, 2026)
    assert r.status == "ok"
    assert not any(i.rule == "SC05" for i in r.issues)


def test_rumus_bantu_tidak_bergantung_pada_cmath():
    # menjaga agar acuan z_grid konsisten: |Zq| = c Un^2 / Sk
    assert math.isclose(abs(z_grid(3000.0)), C_MAX * 150**2 / 3000.0, rel_tol=1e-12)
    assert math.isclose(cmath.phase(z_grid(3000.0)), math.atan2(1, 0.1), rel_tol=1e-12)

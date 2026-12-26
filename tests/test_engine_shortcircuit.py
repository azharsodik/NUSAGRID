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
from dataclasses import replace

import pytest

pytest.importorskip("pandapower")

from nusagrid.core.excel_io import export_workbook, import_workbook  # noqa: E402
from nusagrid.core.model import Bus, Gen, Line, Load, Network, Trafo, Trafo3  # noqa: E402
from nusagrid.core.sample import init_model  # noqa: E402
from nusagrid.fmt import fm  # noqa: E402
from nusagrid.engine.fault import FaultOptions, FaultPoint, run_fault  # noqa: E402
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
    assert r.meta["model_hash"] and r.meta["engine"].startswith("Mesin native NUSAGRID")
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


# ---------------------------------------------------------------- trafo 3 belitan dan pentanahan netral (tahap 1)
# Ik" 3F, 2F, 1F-T, ip, Ith (kA) lima bus pertama model contoh, dihitung dari kode sebelum trafo 3 belitan dan
# pentanahan netral masuk hitungan semua bus (af6d5d6, sama dengan main untuk model tanpa keduanya).
GOLDEN = {
    (2026, "max"): {"pnk": (8.809953, 7.639424, 10.434679, 22.237684, 8.996274),
                    "sgk": (9.292802, 8.097307, 11.867947, 22.964328, 9.476413),
                    "sg2": (5.06841, 4.410421, 5.663315, 12.508869, 5.163981),
                    "smb": (2.298597, 2.002888, 1.60941, 4.343123, 2.309517),
                    "ses": (12.313301, 10.67742, 12.902455, 30.280662, 12.520825)},
    (2026, "min"): {"pnk": (7.887172, 6.830491, 9.364641, 19.849249, 8.043958),
                    "sgk": (7.961297, 6.894685, 10.282116, 19.772534, 8.102463),
                    "sg2": (4.353483, 3.770227, 4.892295, 10.726432, 4.4259),
                    "smb": (1.939411, 1.679579, 1.327778, 3.505694, 1.946975),
                    "ses": (9.940356, 8.608601, 10.464617, 24.462108, 10.104153)},
    (2030, "max"): {"pnk": (13.817717, 12.104315, 16.297479, 34.27686, 14.14427),
                    "sgk": (10.110799, 8.906433, 12.70384, 24.151584, 10.303708),
                    "sg2": (5.424321, 4.763443, 6.015437, 13.024673, 5.524479),
                    "smb": (2.896571, 2.595978, 2.19927, 5.187123, 2.910279),
                    "ses": (12.691504, 11.052105, 13.272317, 30.824529, 12.903769)},
    (2030, "min"): {"pnk": (11.613701, 10.05776, 13.860813, 29.584649, 11.872913),
                    "sgk": (8.054612, 6.975499, 10.386575, 19.921771, 8.192718),
                    "sg2": (4.387293, 3.799507, 4.921001, 10.781358, 4.458801),
                    "smb": (1.94385, 1.683424, 1.329108, 3.510382, 1.951406),
                    "ses": (9.971024, 8.63516, 10.487337, 24.5097, 10.133891)},
    (2035, "max"): {"pnk": (14.879863, 13.14873, 17.357056, 35.848113, 15.219571),
                    "sgk": (10.311045, 9.104517, 12.903253, 24.436308, 10.507437),
                    "sg2": (5.532962, 4.871039, 6.122951, 13.179449, 5.634974),
                    "smb": (2.94356, 2.641125, 2.244259, 5.253505, 2.957488),
                    "ses": (12.968032, 11.325171, 13.542698, 31.229615, 13.184412)},
    (2035, "min"): {"pnk": (11.751246, 10.176878, 13.993437, 29.82362, 12.004046),
                    "sgk": (8.059497, 6.979729, 10.392028, 19.929795, 8.197461),
                    "sg2": (4.390159, 3.801989, 4.923425, 10.786194, 4.461601),
                    "smb": (1.944073, 1.683616, 1.329174, 3.510628, 1.951628),
                    "ses": (9.990491, 8.652019, 10.501907, 24.547518, 10.153165)},
}


@pytest.mark.parametrize("year,case", list(GOLDEN))
def test_hasil_lama_tidak_berubah(year, case):
    r = run_short_circuit(init_model(), year, ShortCircuitOptions(case=case))
    assert r.status == "ok"
    for b, want in GOLDEN[(year, case)].items():
        row = r.buses[b]
        for f, v in zip(("3ph", "2ph", "1ph"), want[:3]):
            assert rel(row.ikss_ka[f], v) < 1e-3, (b, f)
        assert rel(row.ip_ka, want[3]) < 5e-3 and rel(row.ith_ka, want[4]) < 5e-3, b
    assert not any(i.rule == "SC07" for i in r.issues)
    assert not any("dilewati" in a for a in r.meta["assumptions"])


def t3_net(vg="YNyn0d5", **extra) -> Network:
    """Jaringan luar di X 150 kV - saluran - H; trafo tiga belitan H 150 / M 70 / L 20 kV; beban di M."""
    return Network(
        buses=[Bus("X", "Bus X", 150, "Slack", 2020), Bus("H", "Bus H", 150, "PQ", 2020),
               Bus("M", "Bus M", 70, "PQ", 2020), Bus("L", "Bus L", 20, "PQ", 2020)],
        lines=[Line("L1", "X", "H", 150, 20, None, 0.119, 0.397, 200, 2020, 1, r0=0.3, x0=1.2)],
        trafo3s=[Trafo3("T3", "Trafo T3", "H", "M", "L", 100.0, 100.0, 50.0, 12.0, 18.0, 6.0, 2020,
                        vkr_hm=0.3, vkr_hl=0.4, vkr_ml=0.2, vg=vg, **extra)],
        gens=[Gen("G1", "Jaringan luar", "import", 100, 2020, None, "X", sk=3000.0)],
        loads=[Load("D1", "Beban M", "M", 30, 0.9)],
    )


def fault_ka(net: Network, bus: str, kind: str, case: str = "max") -> float:
    res = run_fault(net, 2026, FaultPoint("bus", bus), FaultOptions(kind=kind, case=case))
    assert res.status == "ok"
    return res.ikss_ka


@pytest.mark.parametrize("case", ["max", "min"])
@pytest.mark.parametrize("vkr_typical", [False, True])
def test_trafo3_dihitung_semua_bus(case, vkr_typical):
    net = t3_net(vk0_hm=10.0, vk0_hl=15.0, vk0_ml=5.0)
    if vkr_typical:  # Vkr tipikal: satu aturan (pp_net.trafo3_vkr) untuk trafo3w pandapower dan mesin native
        net.trafo3s[0].vkr_ml = None
    r = run_short_circuit(net, 2026, ShortCircuitOptions(case=case))
    assert r.status == "ok" and r.unsolved_buses == []
    assert not any(i.rule in ("SC05", "SC06") for i in r.issues)
    assert list(r.buses) == ["X", "H", "M", "L"]  # bus bintang tidak dilaporkan
    for b in ("X", "H", "M", "L"):
        assert r.buses[b].ip_ka is not None
        for f in ("3ph", "2ph", "1ph"):
            ref = fault_ka(net, b, f, case)
            got = r.buses[b].ikss_ka[f]
            if ref < 1e-6:  # sisi delta tanpa jalur urutan nol
                assert got < 1e-6, (b, f, got)
            else:
                assert rel(got, ref) < 0.01, (b, f, got, ref)
    # nilai tipikal trafo tiga belitan dilaporkan dengan nama yang sama seperti mesin native
    use = next(u for u in r.typical if u.kind == "trafo3")
    assert use.id == "T3" and "Vkr0" in use.fields and "Vk0" not in use.fields
    assert ("Vkr" in use.fields) is vkr_typical
    assert not any(i.rule == "SC07" for i in r.issues)
    assert not any("dilewati" in a for a in r.meta["assumptions"])  # cek silang benar-benar berjalan


def test_trafo3_data_tidak_lengkap_sc06(monkeypatch):
    from nusagrid.engine import shortcircuit

    assert shortcircuit.RULES["SC06"] == ("alarm", "Data trafo tiga belitan tidak lengkap")
    net = t3_net()
    net.trafo3s[0].vk_ml = None
    # data tidak lengkap sudah memblokir hitungan lewat PF01; SC06 adalah pengaman pulau bila pemeriksaan itu lolos
    r = run_short_circuit(net, 2026)
    assert r.status == "blocked" and any(i.rule == "PF01" and i.k == "trafo3" for i in r.issues)
    real = shortcircuit._check_data

    def lolos(*a, **k):
        issues, *rest = real(*a, **k)
        return ([i for i in issues if i.rule != "PF01"], *rest)

    monkeypatch.setattr(shortcircuit, "_check_data", lolos)
    r = run_short_circuit(net, 2026)
    assert r.status == "partial"
    sc06 = [i for i in r.issues if i.rule == "SC06"]
    assert [(i.sev, i.k, i.id) for i in sc06] == [("alarm", "trafo3", "T3")]
    assert sc06[0].msg.startswith("Data trafo tiga belitan tidak lengkap")
    assert set(r.unsolved_buses) == {"X", "H", "M", "L"} and r.buses == {}


def trafo_net(vg="Dyn5", **neutral) -> Network:
    """Jaringan luar 150 kV di A, trafo 150/20 kV ke B dengan data netral, saluran 20 kV B-C."""
    return Network(
        buses=[Bus("A", "Bus A", 150, "Slack", 2020), Bus("B", "Bus B", 20, "PQ", 2020),
               Bus("C", "Bus C", 20, "PQ", 2020)],
        lines=[Line("L1", "B", "C", 20, 5, None, 0.2, 0.35, 20, 2020, 1, r0=0.5, x0=1.2)],
        trafos=[Trafo("T1", "Trafo T1", "A", "B", 60.0, 12.0, 2020, vkr=0.5, vg=vg, vk0=11.0, vkr0=0.4, **neutral)],
        gens=[Gen("G1", "Jaringan luar", "import", 100, 2020, None, "A", sk=3000.0)],
    )


def test_netral_pada_pandapower():
    solid = run_short_circuit(trafo_net(), 2026)
    net = trafo_net(rn_lv=40.0)
    r = run_short_circuit(net, 2026)
    assert r.status == "ok"
    for b in ("B", "C"):
        assert r.buses[b].ip_ka is not None
        assert rel(r.buses[b].ikss_ka["1ph"], fault_ka(net, b, "1ph")) < 0.01
        assert r.buses[b].ikss_ka["1ph"] < solid.buses[b].ikss_ka["1ph"] / 5  # netral benar-benar dipakai
        assert r.buses[b].ikss_ka["3ph"] == pytest.approx(solid.buses[b].ikss_ka["3ph"], rel=1e-12)
    assert not any("dilewati" in a for a in r.meta["assumptions"])  # pandapower ikut membandingkan
    assert not any(i.rule == "SC07" for i in r.issues)
    assert "cek silang pandapower" in r.meta["engine"]


@pytest.mark.parametrize("make,why", [
    (lambda: trafo_net(vg="YNyn0", rn_hv=10.0, rn_lv=40.0), "impedansi netral trafo YNyn T1"),
    (lambda: t3_net(rn_hv=5.0), "impedansi netral trafo 3 belitan T3"),
    (lambda: t3_net(vg="YNyn0yn0"), "vector group YNynyn trafo 3 belitan T3"),
])
def test_pulau_tak_didukung_pandapower_dilewati(make, why):
    net = make()
    r = run_short_circuit(net, 2026)
    assert r.status == "ok" and r.unsolved_buses == []
    assert not any(i.rule in ("SC05", "SC06", "SC07") for i in r.issues)
    model = [b.id for b in net.buses]
    assert list(r.buses) == model
    note = [a for a in r.meta["assumptions"] if "dilewati" in a]
    # pulau disebut lewat bus pertama dan ukurannya, bukan seluruh bus (model besar: baris tetap pendek)
    assert note == [f"Cek silang pandapower dilewati pada pulau {net.buses[0].nm} ({len(model)} bus): "
                    f"pandapower tidak mendukung {why}."]
    assert r.meta["engine"] == ENGINE  # tidak ada pulau yang dibandingkan
    for b in model:
        row = r.buses[b]
        assert row.ip_ka is not None and row.ith_ka is not None
        for f in ("3ph", "2ph", "1ph"):
            assert row.ikss_ka[f] == pytest.approx(fault_ka(net, b, f), rel=1e-9, abs=1e-12), (b, f)
        assert row.skss_mva == pytest.approx(SQ3 * row.kv * row.ikss_ka["3ph"], rel=1e-12)
    net.buses[1].ib = r.buses[model[1]].ik_max() * 0.8
    r = run_short_circuit(net, 2026)
    assert r.buses[model[1]].status == "alarm"
    assert [i.id for i in r.issues if i.rule == "SC03"] == [model[1]]


# ---------------------------------------------------------------- mesin native dan cek silang (tahap 2)
ENGINE = "Mesin native NUSAGRID (jaringan urutan 0/1/2)"


def test_meta_mesin_native():
    import pandapower

    r = run_short_circuit(init_model(), 2026)
    assert r.meta["engine"] == f"{ENGINE}; cek silang pandapower {pandapower.__version__}"
    assert r.meta["method"] == ("IEC 60909-0, metode sumber tegangan ekuivalen di titik gangguan; "
                                "κ metode C (fc/f = 0,4)")
    assert any("fc/f = 0,4" in a for a in r.meta["assumptions"])
    assert not any("dihitung pandapower" in a for a in r.meta["assumptions"])
    assert "pandapower" not in r.meta["c_factor"]
    off = run_short_circuit(init_model(), 2026, ShortCircuitOptions(cross_check=False))
    assert off.meta["engine"] == ENGINE
    assert "Cek silang pandapower dimatikan pada pilihan perhitungan." in off.meta["assumptions"]


def test_pilihan_tahap_2():
    opt = ShortCircuitOptions()
    assert (opt.cross_check, opt.standard, opt.tmin_s, opt.ansi_cycles) == (True, "iec", 0.1, 3.0)
    run_short_circuit(two_bus(), 2026, ShortCircuitOptions(standard="ansi"))
    with pytest.raises(ValueError):
        run_short_circuit(two_bus(), 2026, ShortCircuitOptions(standard="jis"))


def test_ip_ith_hanya_bila_diminta():
    b = run_short_circuit(two_bus(), 2026, ShortCircuitOptions(ip=False)).buses["B"]
    assert b.ip_ka is None and b.ith_ka > 0
    b = run_short_circuit(two_bus(), 2026, ShortCircuitOptions(ith=False)).buses["B"]
    assert b.ith_ka is None and b.ip_ka > 0
    b = run_short_circuit(two_bus(), 2026, ShortCircuitOptions(faults=("1ph",))).buses["B"]
    assert b.ip_ka is None and b.ith_ka is None


def test_tanpa_pandapower_tetap_jalan(monkeypatch):
    from nusagrid.engine import shortcircuit

    ref = run_short_circuit(init_model(), 2026)
    monkeypatch.setattr(shortcircuit, "available", lambda: False)
    r = run_short_circuit(init_model(), 2026)
    assert r.status == "ok" and r.meta["engine"] == ENGINE
    assert "Cek silang pandapower dilewati: pandapower tidak terpasang." in r.meta["assumptions"]
    for bid, row in r.buses.items():
        assert (row.ikss_ka, row.ip_ka, row.ith_ka) == (ref.buses[bid].ikss_ka, ref.buses[bid].ip_ka,
                                                        ref.buses[bid].ith_ka)


def test_selisih_pandapower_sc07(monkeypatch):
    from nusagrid.engine import shortcircuit

    real = shortcircuit._pandapower_island

    def meleset(ppn, faults, opt, extra):
        return {b: {f: None if v is None else v * 1.05 for f, v in row.items()}
                for b, row in real(ppn, faults, opt, extra).items()}

    net = two_bus()
    net.buses += [Bus("C", "Bus C", 150, "PQ", 2020)]
    net.gens.append(Gen("G2", "Impor 2", "import", 100, 2020, None, "C", sk=1000.0))
    monkeypatch.setattr(shortcircuit, "_pandapower_island", meleset)
    r = run_short_circuit(net, 2026)
    sc07 = [i for i in r.issues if i.rule == "SC07"]
    assert [(i.sev, i.k) for i in sc07] == [("caution", "bus")] * 2  # satu temuan per pulau
    title = 'Ik" mesin native dan pandapower berselisih lebih dari 1 % di '
    assert [i.msg for i in sc07] == [title + "2 bus", title + "1 bus"]
    assert sc07[1].id == "C" and "di bus C" in sc07[1].det and "kA" in sc07[1].det
    assert r.status == "ok"


def test_pulau_besar_cek_silang_dilewati(monkeypatch):
    from nusagrid.engine import fault

    monkeypatch.setattr(fault, "CHECK_MAX_BUSES", 1)
    r = run_short_circuit(two_bus(), 2026)
    assert r.meta["engine"] == ENGINE
    assert "Cek silang pandapower dilewati pada pulau Bus A (2 bus): lebih dari 1 bus." in r.meta["assumptions"]


@pytest.mark.parametrize("case", ["max", "min"])
def test_pulau_inverter_saja_sc02(case):
    net = two_bus()
    net.buses += [Bus("X", "Bus X", 150, "PQ", 2020), Bus("Y", "Bus Y", 150, "PQ", 2020)]
    net.lines.append(Line("L2", "X", "Y", 150, 10, None, 0.119, 0.397, 200, 2020))
    net.gens.append(Gen("PV", "PLTS", "solar", 20, 2020, None, "X"))
    r = run_short_circuit(net, 2026, ShortCircuitOptions(case=case))
    assert r.status == "partial" and sorted(r.unsolved_buses) == ["X", "Y"]
    assert not any(i.rule == "SC05" for i in r.issues)
    sc02 = [i for i in r.issues if i.rule == "SC02"]
    assert [(i.sev, i.k, i.id) for i in sc02] == [("caution", "bus", "X")]
    assert sc02[0].msg.startswith("Pulau hanya berisi sumber arus (inverter): ")
    assert {"A", "B"} == set(r.buses)


@pytest.mark.parametrize("make", [
    lambda: t3_net(), lambda: trafo_net(vg="YNyn0", rn_hv=10.0, rn_lv=40.0),
])
def test_trafo3_dan_netral_tanpa_cadangan(make):
    r = run_short_circuit(make(), 2026)
    assert r.status == "ok"
    assert all(b.ip_ka is not None and b.ith_ka is not None for b in r.buses.values())


@pytest.mark.parametrize("skip", ["besar", "tanpa_pandapower"])
def test_geser_fasa_tidak_konsisten_sc10(monkeypatch, skip):
    """Dua trafo paralel dengan geser fasa 30 dan 0 derajat: SC10 juga bila cek silang tidak dijalankan."""
    from nusagrid.engine import fault, shortcircuit

    if skip == "besar":
        monkeypatch.setattr(fault, "CHECK_MAX_BUSES", 1)
    else:
        monkeypatch.setattr(shortcircuit, "available", lambda: False)
    net = trafo_net()
    net.trafos[0].shift = 30.0
    assert not any(i.rule == "SC10" for i in run_short_circuit(net, 2026).issues)
    net.trafos.append(Trafo("T2", "Trafo T2", "A", "B", 60.0, 12.0, 2020, vkr=0.5, vg="YNyn0", vk0=11.0, vkr0=0.4))
    r = run_short_circuit(net, 2026)
    sc10 = [i for i in r.issues if i.rule == "SC10"]
    assert [(i.sev, i.k, i.id, i.msg) for i in sc10] == [
        ("caution", "bus", "A", "Geser fasa trafo dalam loop tidak konsisten")]
    assert sc10[0].det.startswith("Pulau: Bus A (3 bus). ") and "vector group" in sc10[0].det
    assert r.status == "ok"


# ---------------------------------------------------------------- Ib, idc, Ib asimetris (tahap 2, Task 4)
def test_t_open_aneh():
    """Review Focus 4: t_open <= 0 memakai bawaan studi dan dicatat; t_open besar memakai kurva mu 0,25 dan
    idc mendekati 0 tanpa peringatan underflow."""
    import warnings

    from nusagrid.engine.sc_native import mu

    net = two_bus()
    net.buses[1].t_open = -1.0
    r = run_short_circuit(net, 2026)
    assert r.buses["B"].tmin_s == 0.1 and r.buses["A"].tmin_s == 0.1
    assert any(a.startswith("Waktu buka ≤ 0 diabaikan pada bus") and "B" in a for a in r.meta["assumptions"])
    assert any("μ" in a and "0,25" in a for a in r.meta["assumptions"])
    assert any("fc/f" in a and "0,055" in a for a in r.meta["assumptions"])

    gen = Network(buses=[Bus("A", "GI A", 150, "Slack", 2020, t_open=5.0), Bus("B", "GI B", 150, "PQ", 2020, t_open=0.25)],
                  lines=[Line("L1", "A", "B", 150, 0.001, None, 0.119, 0.397, 200, 2020)],
                  gens=[Gen("G1", "PLTU", "coal", 85, 2020, None, "A", sn=100.0, xdss=0.20)])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        r = run_short_circuit(gen, 2026)
    a, b = r.buses["A"], r.buses["B"]
    assert a.tmin_s == 5.0 and b.tmin_s == 0.25
    assert not any(x.startswith("Waktu buka") for x in r.meta["assumptions"])
    assert a.ib_sym_ka < a.ikss_ka["3ph"]  # dekat generator: Ib tereduksi
    assert rel(a.ib_sym_ka, b.ib_sym_ka) < 1e-4  # saluran 1 m: arusnya sama, kurva mu 0,25 dipakai untuk 5 s
    assert mu(7.0, 5.0) == mu(7.0, 0.25)
    assert 0.0 <= a.idc_ka < 1e-12 and a.ib_asym_ka == a.ib_sym_ka


def test_kolom_baru_kosong_pada_hasil_lama():
    r = run_short_circuit(init_model(), 2030)
    assert r.status == "ok"
    assert not any(a.startswith("Waktu buka") for a in r.meta["assumptions"])
    assert any("q = 1" in a for a in r.meta["assumptions"])
    for b in r.buses.values():
        ik = b.ikss_ka["3ph"]
        assert b.tmin_s == 0.1
        assert 0.0 < b.ib_sym_ka <= ik * (1 + 1e-9), b.id
        assert b.idc_ka >= 0.0
        assert rel(b.ib_asym_ka, math.hypot(b.ib_sym_ka, b.idc_ka)) < 1e-12
    assert any(b.ib_sym_ka < 0.999 * b.ikss_ka["3ph"] for b in r.buses.values())  # bus dekat pembangkit tereduksi
    one = run_short_circuit(init_model(), 2030, ShortCircuitOptions(faults=("1ph",)))
    b = next(iter(one.buses.values()))
    assert b.tmin_s == 0.1 and b.ib_sym_ka is None and b.idc_ka is None and b.ib_asym_ka is None


def test_ib_gagal_tidak_membuang_ik(monkeypatch):
    """Galat pada hitungan Ib/idc hanya mengosongkan kolom Ib: Ik", ip, Ith, status tetap; SC05 caution."""
    from nusagrid.engine import sc_native

    base = run_short_circuit(init_model(), 2030)

    def boom(*a, **k):
        raise RuntimeError("uji")

    monkeypatch.setattr(sc_native, "breaking", boom)
    r = run_short_circuit(init_model(), 2030)
    assert r.status == base.status and r.unsolved_buses == base.unsolved_buses
    for bid, b in r.buses.items():
        o = base.buses[bid]
        assert (b.ikss_ka, b.ip_ka, b.ith_ka, b.status, b.duty_pct) == (o.ikss_ka, o.ip_ka, o.ith_ka, o.status, o.duty_pct)
        assert b.ib_sym_ka is None and b.idc_ka is None and b.ib_asym_ka is None and b.tmin_s == 0.1
    sc05 = [i for i in r.issues if i.rule == "SC05"]
    assert sc05 and all(i.sev == "caution" and i.msg.startswith("Arus pemutusan Ib/idc gagal pada pulau") for i in sc05)
    assert "Ik\", ip, Ith tetap dihitung." in sc05[0].det
    assert not any(i.rule == "SC05" for i in base.issues)


# ---------------------------------------------------------------- ANSI/IEEE C37 pendekatan (tahap 2, Task 5)
ANSI_HEAD = "Hasil ANSI: pendekatan rumus tertutup, bukan tabel C37.010/C37.13"
ANSI_MAX = "ANSI selalu kasus maksimum (rating peralatan); kasus minimum tidak berlaku untuk ANSI."


def test_ansi_hanya_bila_dipilih_dan_iec_tetap():
    """Mode IEC: kolom ANSI kosong dan asumsi tanpa baris ANSI. Mode ANSI: nilai dan status IEC sama persis, kolom ANSI
    terisi per bus model, baris asumsi ANSI ditambahkan."""
    iec = run_short_circuit(init_model(), 2030)
    assert all(b.ansi is None for b in iec.buses.values())
    assert not any(a.startswith("Hasil ANSI") for a in iec.meta["assumptions"])
    r = run_short_circuit(init_model(), 2030, ShortCircuitOptions(standard="ansi"))
    assert r.status == iec.status and r.unsolved_buses == iec.unsolved_buses
    for bid, b in r.buses.items():
        o = iec.buses[bid]
        assert (b.ikss_ka, b.ip_ka, b.ith_ka, b.ib_sym_ka, b.idc_ka, b.status, b.duty_pct) == (
            o.ikss_ka, o.ip_ka, o.ith_ka, o.ib_sym_ka, o.idc_ka, o.status, o.duty_pct)
        a = b.ansi
        assert a is not None and a.i_sym_ka > 0 and 0.0 <= a.nacd <= 1.0 + 1e-12 and a.mf >= 1.0, bid
        assert a.i_int_ka >= a.i_sym_ka * (1 - 1e-12) and a.i_peak_ka > a.i_sym_ka
        assert a.cycles == 3.0 and a.rating == "sym" and a.lv == (b.kv <= 1.0)
    assert sorted((i.rule, i.msg) for i in r.issues) == sorted((i.rule, i.msg) for i in iec.issues)
    assert any(a.startswith(ANSI_HEAD) for a in r.meta["assumptions"])
    assert ANSI_MAX in r.meta["assumptions"] and ANSI_MAX not in iec.meta["assumptions"]
    text = " ".join(r.meta["assumptions"])
    for part in ("E = 1,0 pu", "motor", "3 fasa", "MF lokal = MF jauh", "17", "6,6", "C37.13", "NACD"):
        assert part in text, part
    assert [a for a in r.meta["assumptions"] if a in iec.meta["assumptions"]] == iec.meta["assumptions"]


def test_ansi_siklus_dan_rating_per_bus_model():
    """Siklus pisah kontak = t_open x f (bawaan 3 siklus bila kosong atau <= 0); rating dari ansi_rating. Bus yang
    digabung saklar memakai X dan R bus wakil dengan siklus dan rating bus itu sendiri."""
    from nusagrid.core.model import Switch

    net = two_bus()
    net.f_hz = 60.0
    net.buses.append(Bus("B2", "Bus B2", 150, "PQ", 2020, t_open=0.05, ansi_rating="total"))
    net.switches = [Switch("S1", "Kopel B-B2", "B", "B2", "bb", True, 2020)]
    net.buses[0].t_open = -1.0
    r = run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi", ansi_cycles=5.0))
    a, b, b2 = (r.buses[k].ansi for k in ("A", "B", "B2"))
    assert a.cycles == 5.0 and b.cycles == 5.0 and b2.cycles == pytest.approx(3.0, abs=1e-12)
    assert b.rating == "sym" and b2.rating == "total"
    assert (b2.x_ohm, b2.r_ohm, b2.i_sym_ka, b2.nacd) == (b.x_ohm, b.r_ohm, b.i_sym_ka, b.nacd)
    want = math.sqrt(1 + 2 * math.exp(-4 * math.pi * 3.0 / b.xr))
    assert rel(b2.mf, want) < 1e-12
    assert any("5,0 siklus" in x for x in r.meta["assumptions"])
    with pytest.raises(ValueError):
        run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi", ansi_cycles=0.0))


def test_ansi_gagal_tidak_membuang_iec(monkeypatch):
    from nusagrid.engine import sc_ansi

    base = run_short_circuit(init_model(), 2030, ShortCircuitOptions(standard="ansi"))

    def boom(*a, **k):
        raise RuntimeError("uji")

    monkeypatch.setattr(sc_ansi, "ansi_all_bus", boom)
    r = run_short_circuit(init_model(), 2030, ShortCircuitOptions(standard="ansi"))
    assert r.status == base.status and r.unsolved_buses == base.unsolved_buses
    for bid, b in r.buses.items():
        o = base.buses[bid]
        assert (b.ikss_ka, b.ip_ka, b.ith_ka, b.ib_sym_ka, b.status) == (o.ikss_ka, o.ip_ka, o.ith_ka, o.ib_sym_ka, o.status)
        assert b.ansi is None
    sc05 = [i for i in r.issues if i.rule == "SC05"]
    assert sc05 and all(i.sev == "caution" and i.msg.startswith("Hasil ANSI gagal pada pulau") for i in sc05)
    assert "hasil IEC tetap dihitung" in sc05[0].det


# ---------------------------------------------------------------- tugas pemutus per standar (tahap 2, Task 6)
def test_status_lama_sama():
    """Model contoh 2030 tanpa kolom pemutus baru (hanya `ib`): status, duty_pct, dan SC03/SC04 sama dengan HEAD
    d6ba6d9 sebelum pemeriksaan tugas per standar (nilai di bawah disalin dari keluaran HEAD itu)."""
    net = init_model()
    for bid, ib in {"pnk": 10.0, "sgk": 13.5, "ses": 20.0, "se1": 9.0, "stg": 1.7}.items():
        net.bus_map()[bid].ib = ib
    r = run_short_circuit(net, 2030)
    want = {"pnk": ("alarm", 162.975), "sgk": ("caution", 94.103), "ses": ("ok", 66.362), "se1": ("alarm", 100.458),
            "stg": ("caution", 96.454)}
    for bid, b in r.buses.items():
        status, duty = want.get(bid, ("ok", None))
        assert b.status == status, bid
        if duty is None:
            assert b.duty_pct is None and b.duties == {}, bid
        else:
            assert b.duty_pct == pytest.approx(duty, abs=1e-3), bid
            assert b.duties == {"pemutusan": b.duty_pct}, bid
    assert [(i.rule, i.id, round(r.buses[i.id].duty_pct)) for i in r.issues if i.rule in ("SC03", "SC04")] == [
        ("SC03", "pnk", 163), ("SC04", "sgk", 94), ("SC03", "se1", 100), ("SC04", "stg", 96)]


def _duty_issues(r, bid):
    return [i for i in r.issues if i.id == bid and i.rule in ("SC03", "SC04")]


def test_tugas_puncak_iec():
    net = two_bus()
    base = run_short_circuit(net, 2026).buses["B"]
    net.buses[1].ib_peak = base.ip_ka * 0.8  # ib kosong: hanya tugas puncak
    r = run_short_circuit(net, 2026)
    b = r.buses["B"]
    assert b.status == "alarm" and b.duties == {"puncak": b.duty_pct} and b.duty_pct == pytest.approx(125.0)
    (issue,) = _duty_issues(r, "B")
    assert (issue.rule, issue.msg) == ("SC03", "Bus B: tugas puncak 125 % dari rating")
    for part in (f"ip {fm(b.ip_ka, 2)} kA", f"rating puncak {fm(net.buses[1].ib_peak, 1)} kA", "IEC 60909", "kasus max"):
        assert part in issue.det, part
    # dua tugas melampaui ambang: satu temuan untuk yang terburuk, yang lain disebut di detail
    net.buses[1].ib = base.ik_max() / 0.95
    r = run_short_circuit(net, 2026)
    b = r.buses["B"]
    assert set(b.duties) == {"pemutusan", "puncak"} and b.duty_pct == b.duties["puncak"]
    (issue,) = _duty_issues(r, "B")
    assert "tugas puncak" in issue.msg and "pemutusan 95 %" in issue.det
    net.buses[1].ib_peak = base.ip_ka * 4  # puncak aman: tidak disebut, pemutusan jadi terburuk
    r = run_short_circuit(net, 2026)
    (issue,) = _duty_issues(r, "B")
    assert (issue.rule, issue.msg) == ("SC04", "Bus B: tugas pemutusan 95 % dari rating")
    assert "puncak" not in issue.det


def test_tugas_ansi_interrupting_dan_first_cycle():
    net = two_bus()
    opt = ShortCircuitOptions(standard="ansi", case="min")
    a = run_short_circuit(net, 2026, opt).buses["B"].ansi
    net.buses[1].ib, net.buses[1].ib_peak = a.i_int_ka * 2, a.i_peak_ka * 0.8
    r = run_short_circuit(net, 2026, opt)
    b = r.buses["B"]
    assert b.duties == {"interrupting": pytest.approx(50.0), "first-cycle": pytest.approx(125.0)}
    assert b.status == "alarm" and b.duty_pct == b.duties["first-cycle"]
    (issue,) = _duty_issues(r, "B")
    assert issue.msg == "Bus B: tugas first-cycle 125 % dari rating"
    for part in (f"{fm(a.i_peak_ka, 2)} kA", f"rating puncak {fm(net.buses[1].ib_peak, 1)} kA", "ANSI", "kasus max"):
        assert part in issue.det, part
    # IEC tetap dilaporkan tetapi tidak menentukan status pada ANSI
    net.buses[1].ib, net.buses[1].ib_peak = a.i_int_ka * 2, None
    iec_ik = b.ik_max()
    b = run_short_circuit(net, 2026, opt).buses["B"]
    assert list(b.duties) == ["interrupting"] and b.ik_max() == iec_ik


def test_tugas_ansi_tegangan_rendah_hanya_first_cycle():
    net = Network(buses=[Bus("A", "Bus A", 0.4, "Slack", 2020)],
                  gens=[Gen("G1", "Impor", "import", 1, 2020, None, "A", sk=20.0)])
    opt = ShortCircuitOptions(standard="ansi")
    a = run_short_circuit(net, 2026, opt).buses["A"].ansi
    assert a.lv
    net.buses[0].ib, net.buses[0].ib_peak = a.i_int_ka / 0.95, a.i_peak_ka * 0.1
    r = run_short_circuit(net, 2026, opt)
    b = r.buses["A"]
    assert b.duties == {"first-cycle": pytest.approx(95.0)} and b.status == "caution"
    assert [i.rule for i in _duty_issues(r, "A")] == ["SC04"]


def test_tugas_ansi_gagal_tanpa_tugas(monkeypatch):
    from nusagrid.engine import sc_ansi

    def boom(*a, **k):
        raise RuntimeError("uji")

    monkeypatch.setattr(sc_ansi, "ansi_all_bus", boom)
    net = two_bus()
    net.buses[1].ib = net.buses[1].ib_peak = 0.1
    r = run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi"))
    b = r.buses["B"]
    # rating terisi tetapi tanpa hasil ANSI: tidak dinilai, status waspada (bukan normal); bus tanpa rating tetap ok
    assert b.duties == {} and b.duty_pct is None and b.status == "caution" and not _duty_issues(r, "B")
    assert b.rated == ("pemutusan", "puncak") and r.buses["A"].status == "ok" and r.buses["A"].rated == ()


def test_rating_terisi_menurut_set_rating_standar():
    """`rated`: rating yang terisi dan dipakai standar itu. ANSI <= 1 kV hanya memakai rating pemutusan."""
    net = Network(buses=[Bus("A", "Bus A", 0.4, "Slack", 2020, ib_peak=50.0)],
                  gens=[Gen("G1", "Impor", "import", 1, 2020, None, "A", sk=20.0)])
    assert run_short_circuit(net, 2026).buses["A"].rated == ("puncak",)
    assert run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi")).buses["A"].rated == ()
    net.buses[0].ib = 100.0
    assert run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi")).buses["A"].rated == ("pemutusan",)


# ---------------------------------------------------------------- X/R nyata generator (tinjauan akhir tahap 2, I1/I2)
XR_NAME = 'X/R mesin (X"d/Ra)'


def unit_net() -> Network:
    """Satu bus 20 kV dengan unit 120 MVA X"d 0,2 (trafo step-up tipikal Vk 12 %, Vkr 0,3 %), waktu buka 0,05 s."""
    return Network(buses=[Bus("G", "Bus G", 20, "Slack", 2020, t_open=0.05, ansi_rating="sym")],
                   gens=[Gen("U1", "Unit", "coal", 102, 2020, None, "G", sn=120.0, xdss=0.2)])


def _unit_rx(gen_xr: float = 40.0) -> tuple:
    """(X, R) pu basis mesin unit + trafo step-up dengan R mesin = X"d / gen_xr (tanpa KS: R/X tidak berubah)."""
    x = 0.2 + math.sqrt(12.0**2 - 0.3**2) / 100.0
    r = 0.2 / gen_xr + 0.3 / 100.0
    return x, r


def test_ansi_generator_memakai_xr_mesin_nyata():
    from nusagrid.engine.sc_ansi import XR_TEST_HV

    a = run_short_circuit(unit_net(), 2026, ShortCircuitOptions(standard="ansi", cross_check=False)).buses["G"].ansi
    x, r = _unit_rx()
    assert a.xr == pytest.approx(x / r, rel=1e-9) and a.xr > 39.9  # bukan R"Gf 0,05 x X"d (X/R sekitar 19)
    cyc = 0.05 * 50.0
    assert a.cycles == pytest.approx(cyc)

    def asym(xr):
        return math.sqrt(1 + 2 * math.exp(-4 * math.pi * cyc / xr))

    mf = max(1.0, asym(x / r) / asym(XR_TEST_HV))
    assert a.mf == pytest.approx(mf, rel=1e-9) and a.mf > 1.2
    assert a.i_int_ka == pytest.approx(mf * a.i_sym_ka, rel=1e-9)
    zb = 20.0**2 / 100.0
    assert a.x_ohm == pytest.approx(x * 100 / 120 * zb, rel=1e-9)
    assert a.r_ohm == pytest.approx(r * 100 / 120 * zb, rel=1e-9)


def test_idc_generator_memakai_xr_mesin_nyata_ip_ik_tetap():
    from nusagrid.engine.typical import Typicals

    opt = ShortCircuitOptions(cross_check=False)
    b = run_short_circuit(unit_net(), 2026, opt).buses["G"]
    x, r = _unit_rx()
    want = math.sqrt(2) * b.ikss_ka["3ph"] * math.exp(-2 * math.pi * 50.0 * 0.05 * r / x)
    assert b.idc_ka == pytest.approx(want, rel=1e-9)
    o = run_short_circuit(unit_net(), 2026, replace(opt, typicals=Typicals(gen_xr=80.0))).buses["G"]
    assert o.idc_ka > b.idc_ka  # X/R mesin mengubah idc ...
    x8, r8 = _unit_rx(80.0)
    assert o.idc_ka == pytest.approx(math.sqrt(2) * o.ikss_ka["3ph"] * math.exp(-2 * math.pi * 2.5 * r8 / x8), rel=1e-9)
    # ... tetapi Ik", ip (kappa dengan R"Gf), dan Ith tidak
    assert (o.ikss_ka, o.ip_ka, o.ith_ka, o.ib_sym_ka) == (b.ikss_ka, b.ip_ka, b.ith_ka, b.ib_sym_ka)


@pytest.mark.parametrize("opt,named", [
    (ShortCircuitOptions(cross_check=False), True),  # idc
    (ShortCircuitOptions(standard="ansi", faults=("1ph",), cross_check=False), True),  # jaringan R ANSI
    (ShortCircuitOptions(faults=("1ph",), cross_check=False), False),  # tanpa idc dan ANSI: R"G saja
])
def test_sc01_xr_mesin_tipikal(opt, named):
    r = run_short_circuit(unit_net(), 2026, opt)
    (sc01,) = [i for i in r.issues if i.rule == "SC01" and i.id == "U1"]
    assert (XR_NAME in sc01.det) == named
    notes = " ".join(r.meta["assumptions"])
    assert ("X/R mesin tipikal 40" in notes) == named


def test_ansi_kasus_min_melaporkan_tipikal_inverter():
    """Jaringan ANSI selalu kasus maksimum: inverter tanpa data ikut dengan nilai tipikal dan dilaporkan SC01 walau
    studi kasus minimum (pada IEC kasus minimum inverter tidak ikut, jadi tanpa SC01)."""
    net = two_bus()
    net.gens.append(Gen("PV", "PLTS B", "solar", 20, 2020, None, "B"))
    for std, want in (("iec", False), ("ansi", True)):
        r = run_short_circuit(net, 2026, ShortCircuitOptions(case="min", standard=std, cross_check=False))
        sc01 = [i for i in r.issues if i.rule == "SC01" and i.id == "PV"]
        assert bool(sc01) == want, std
        if want:
            assert "k arus hubung singkat" in sc01[0].det


@pytest.mark.parametrize("standard,duty", [("iec", "pemutusan"), ("ansi", "interrupting")])
def test_bus_digabung_saklar_rating_sendiri(standard, duty):
    from nusagrid.core.model import Switch

    peak = {"iec": "puncak", "ansi": "first-cycle"}[standard]
    net = two_bus()
    net.buses[1].ib, net.buses[1].ib_peak = 40.0, 100.0
    net.buses.append(Bus("B2", "Bus B2", 150, "PQ", 2020, ib=5.0, ib_peak=20.0, t_open=0.04))
    net.switches = [Switch("S1", "Kopel B-B2", "B", "B2", "bb", True, 2020)]
    r = run_short_circuit(net, 2026, ShortCircuitOptions(standard=standard))
    b, b2 = r.buses["B"], r.buses["B2"]
    assert b.ikss_ka == b2.ikss_ka
    assert (b.tmin_s, b2.tmin_s) == (0.1, 0.04)
    for row, ib, ib_peak in ((b, 40.0, 100.0), (b2, 5.0, 20.0)):
        if standard == "iec":
            amps, crest = row.ik_max(), row.ip_ka
        else:
            amps, crest = row.ansi.i_int_ka, row.ansi.i_peak_ka
        assert row.duties == {duty: pytest.approx(amps / ib * 100), peak: pytest.approx(crest / ib_peak * 100)}
        assert row.duty_pct == max(row.duties.values())
    assert b2.duties[duty] != b.duties[duty] and b2.duties[peak] == pytest.approx(b.duties[peak] * 5.0)
    if standard == "ansi":
        assert (b.ansi.cycles, b2.ansi.cycles) == (3.0, pytest.approx(2.0))


PEAK_NOTE = "Tugas puncak dinilai dari ip hubung singkat 3 fasa."


@pytest.mark.parametrize("opt", [ShortCircuitOptions(faults=("1ph",)), ShortCircuitOptions(ip=False)])
def test_tugas_puncak_tanpa_ip_dilaporkan(opt):
    net = two_bus()
    net.buses[0].ib_peak = net.buses[1].ib_peak = 0.1
    r = run_short_circuit(net, 2026, opt)
    assert all("puncak" not in b.duties for b in r.buses.values())
    (issue,) = [i for i in r.issues if i.rule == "SC05"]  # satu temuan per hitungan
    assert (issue.sev, issue.msg, issue.id) == ("caution", "Tugas puncak tidak dinilai di 2 bus", "A")
    assert "A, B" in issue.det


def test_asumsi_tugas_puncak():
    net = two_bus()
    assert PEAK_NOTE not in run_short_circuit(net, 2026).meta["assumptions"]
    net.buses[1].ib_peak = 100.0
    r = run_short_circuit(net, 2026)
    assert PEAK_NOTE in r.meta["assumptions"] and not any(i.rule == "SC05" for i in r.issues)
    ansi = run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi", faults=("1ph",)))
    assert PEAK_NOTE not in ansi.meta["assumptions"]  # ANSI memakai puncak first-cycle, bukan ip
    assert not any(i.rule == "SC05" for i in ansi.issues)


def test_ansi_cycles_hanya_diperiksa_pada_ansi():
    for bad in (0.0, -1.0):
        assert run_short_circuit(two_bus(), 2026, ShortCircuitOptions(ansi_cycles=bad)).status == "ok"
        with pytest.raises(ValueError):
            run_short_circuit(two_bus(), 2026, ShortCircuitOptions(standard="ansi", ansi_cycles=bad))


# ---------------------------------------------------------------- inverter mode grid code, semua bus (tahap 3 Task 3)
# sidik hasil run_short_circuit model contoh (tanpa cek silang) pada main 72f904e sebelum mode grid code semua bus:
# repr semua Ik"/ip/Ith/Ib/idc/Ib asimetris dan field ANSI per bus, sha256 16 karakter pertama
DIGEST = {
    (2030, "max", "iec"): "9d5e66dfe7187804", (2030, "max", "ansi"): "0b4ce1cf5f417e12",
    (2030, "min", "iec"): "3a22379b191ba591", (2030, "min", "ansi"): "e713f5c6b904652e",
    (2035, "max", "iec"): "892f44d4bdd866f9", (2035, "max", "ansi"): "596a07cdccfb7792",
    (2035, "min", "iec"): "88f889e5ed65897d", (2035, "min", "ansi"): "42be1440c967a9f4",
}


def _digest(r) -> str:
    import hashlib

    parts = []
    for bid in sorted(r.buses):
        b = r.buses[bid]
        a = b.ansi
        parts.append(repr((bid, sorted(b.ikss_ka.items()), b.ip_ka, b.ith_ka, b.ib_sym_ka, b.idc_ka, b.ib_asym_ka,
                           None if a is None else (a.x_ohm, a.r_ohm, a.xr, a.i_sym_ka, a.i_fc_asym_ka, a.i_peak_ka,
                                                   a.mf, a.i_int_ka, a.nacd))))
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


@pytest.mark.parametrize("year,case,std", list(DIGEST))
def test_all_bus_semua_iec_tidak_berubah(year, case, std):
    """Model contoh (15 inverter, semua mode IEC): hasil IEC dan ANSI identik bit dengan main."""
    r = run_short_circuit(init_model(), year, ShortCircuitOptions(case=case, standard=std, cross_check=False))
    assert _digest(r) == DIGEST[(year, case, std)]
    assert not any(i.rule == "SC11" for i in r.issues)
    assert not any("grid code" in a for a in r.meta["assumptions"])


def gridcode_two_bus(**kw) -> Network:
    net = two_bus()
    net.gens.append(Gen("PV", "PLTS B", "solar", 40, 2020, None, "B", sn=50.0, sc_mode="gridcode", **kw))
    return net


def test_pulau_hanya_inverter_gridcode_sc02(monkeypatch):
    """Review Focus 3: pulau berisi inverter grid code saja: SC02 seperti sekarang, tanpa iterasi."""
    from nusagrid.engine import fault_native

    def no_iteration(*a, **k):
        raise AssertionError("iterasi tidak boleh berjalan")

    from nusagrid.engine import sc_ansi, sc_native

    for mod in (fault_native, sc_native, sc_ansi):  # sc_native dan sc_ansi mengimpor nama itu langsung
        monkeypatch.setattr(mod, "iterate_rows", no_iteration)
    net = two_bus()
    net.buses += [Bus("X", "Bus X", 150, "PQ", 2020), Bus("Y", "Bus Y", 150, "PQ", 2020)]
    net.lines.append(Line("L2", "X", "Y", 150, 10, None, 0.119, 0.397, 200, 2020))
    net.gens.append(Gen("PV", "PLTS", "solar", 20, 2020, None, "X", sc_mode="gridcode", k2=0.5))
    for std in ("iec", "ansi"):
        r = run_short_circuit(net, 2026, ShortCircuitOptions(standard=std))
        assert r.status == "partial" and sorted(r.unsolved_buses) == ["X", "Y"]
        assert [i.id for i in r.issues if i.rule == "SC02"] == ["X"]
        assert not any(i.rule in ("SC05", "SC11") for i in r.issues)


def test_cek_silang_dilewati_gridcode(monkeypatch):
    """Ketetapan 6: pulau dengan inverter grid code tidak dibandingkan dengan pandapower; dicatat di asumsi."""
    from nusagrid.engine import shortcircuit

    def boom(*a, **k):
        raise AssertionError("pandapower tidak boleh dipanggil")

    monkeypatch.setattr(shortcircuit, "_pandapower_island", boom)
    monkeypatch.setattr(shortcircuit, "island_ppnet", boom)
    r = run_short_circuit(gridcode_two_bus(), 2026)
    assert r.status == "ok" and not any(i.rule in ("SC05", "SC07", "SC11") for i in r.issues)
    notes = r.meta["assumptions"]
    assert ("Cek silang pandapower dilewati pada pulau Bus A (2 bus): pulau memuat inverter mode grid code "
            "(pandapower tidak mempunyai mode ini).") in notes
    from nusagrid.engine.fault import GRIDCODE_NOTES

    assert all(n in notes for n in GRIDCODE_NOTES)
    assert any(n.startswith("Semua bus: arus inverter grid code diiterasi") for n in notes)
    assert r.meta["engine"] == ENGINE  # tanpa versi pandapower: tidak ada pulau yang dibandingkan


def test_gridcode_semua_bus_hasil():
    """Inverter grid code (k_q 0,5): di busnya sendiri dV = 1,1 (tegangan terminal 0), Iq = 0,55 In < k In, jadi
    Ik" lebih kecil dari mode IEC; Ib <= Ik"; ANSI memakai arus iterasi dan baris asumsinya ada."""
    net = gridcode_two_bus(k_q=0.5)
    opt = ShortCircuitOptions(cross_check=False, standard="ansi")
    r = run_short_circuit(net, 2026, opt)
    iec_net = gridcode_two_bus(k_q=0.5)
    iec_net.gens[-1] = replace(iec_net.gens[-1], sc_mode=None)
    r_iec = run_short_circuit(iec_net, 2026, opt)
    b, bi = r.buses["B"], r_iec.buses["B"]
    in_ka = 50.0 / (SQ3 * 150.0)
    z_bb = z_grid(3000.0) + (0.119 + 0.397j) * 50.0  # ohm
    i_vs = C_MAX * 150.0 / (SQ3 * z_bb)  # fasor kA, sudut 0 di bus B
    assert rel(b.ikss_ka["3ph"], abs(i_vs - 0.55j * in_ka)) < 1e-9  # fasor: arus inverter -j Iq
    assert rel(bi.ikss_ka["3ph"], abs(i_vs) + 1.2 * in_ka) < 1e-9  # mode IEC: besaran k In
    assert b.ib_sym_ka <= b.ikss_ka["3ph"] * (1 + 1e-12)
    assert b.ansi.i_sym_ka < bi.ansi.i_sym_ka
    assert any(a.startswith("ANSI: inverter grid code memakai Iq") for a in r.meta["assumptions"])
    assert not any(i.rule == "SC11" for i in r.issues)


@pytest.mark.parametrize("std", ["iec", "ansi"])
def test_gridcode_semua_bus_tidak_konvergen_sc11(monkeypatch, std):
    from nusagrid.engine import fault_native

    monkeypatch.setattr(fault_native, "_MAX_ITER", 1)
    r = run_short_circuit(gridcode_two_bus(k_q=0.5), 2026, ShortCircuitOptions(standard=std, cross_check=False))
    assert r.status == "ok"
    sc11 = [i for i in r.issues if i.rule == "SC11"]
    assert len(sc11) == 1 and sc11[0].sev == "caution" and sc11[0].id == "A"
    assert sc11[0].msg == "Iterasi inverter grid code tidak konvergen"
    assert "1 iterasi" in sc11[0].det and "sisa terbesar" in sc11[0].det and "bus gangguan IEC" in sc11[0].det
    assert ("bus ANSI" in sc11[0].det) == (std == "ansi")


def test_kolom_salah_jenis_diabaikan():
    """xr_g pada inverter dan k_sc (serta kolom grid code) pada mesin sinkron diabaikan mesin: hasil sama dengan
    kosong (Ketetapan 8)."""
    def make(extra_inv: dict, extra_sync: dict) -> Network:
        net = two_bus()
        net.gens += [Gen("PV", "PLTS B", "solar", 40, 2020, None, "B", sn=50.0, **extra_inv),
                     Gen("U1", "PLTU B", "coal", 85, 2020, None, "B", sn=100.0, **extra_sync)]
        return net

    for std in ("iec", "ansi"):
        opt = ShortCircuitOptions(standard=std, cross_check=False)
        ref = run_short_circuit(make({}, {}), 2026, opt)
        got = run_short_circuit(make({"xr_g": 7.0}, {"k_sc": 3.0, "sc_mode": "gridcode", "k_q": 5.0, "k2": 0.7}),
                                2026, opt)
        assert _digest(got) == _digest(ref), std
        assert got.meta["assumptions"] == ref.meta["assumptions"], std


def test_asumsi_mengikuti_asal_data():
    """Baris asumsi menyebut nilai tipikal hanya bila dipakai: k inverter dan X/R mesin dari data pembangkit,
    campuran, atau tipikal (teks lama)."""
    def notes(inv_k, sync_xr) -> str:
        net = two_bus()
        net.gens += [Gen("PV", "PLTS B", "solar", 40, 2020, None, "B", sn=50.0, k_sc=inv_k[0]),
                     Gen("PV2", "PLTS B2", "solar", 40, 2020, None, "B", sn=50.0, k_sc=inv_k[1]),
                     Gen("U1", "PLTU", "coal", 85, 2020, None, "B", sn=100.0, xr_g=sync_xr[0]),
                     Gen("U2", "PLTU 2", "coal", 85, 2020, None, "B", sn=100.0, xr_g=sync_xr[1])]
        r = run_short_circuit(net, 2026, ShortCircuitOptions(standard="ansi", cross_check=False))
        return "\n".join(r.meta["assumptions"])

    old = notes((None, None), (None, None))
    assert "sumber arus k = 1.2 x arus pengenal" in old
    assert "X/R mesin tipikal 40 (C37.010: 40 sampai 120; model belum punya data X/R pembangkit, SC01)" in old
    assert "X/R mesin tipikal 40 (model belum punya data X/R pembangkit, SC01)" in old
    data = notes((1.5, 1.1), (60.0, 80.0))
    assert "k = 1.2" not in data and "k dari data pembangkit, tanpa kontribusi urutan nol" in data
    assert "tipikal 40" not in data and "dengan X/R mesin dari data pembangkit, bukan" in data
    assert "idc: R mesin sinkron = R stator nyata X\"d/Ra dengan X/R mesin dari data pembangkit;" in data
    mixed = notes((1.5, None), (60.0, None))
    assert "k dari data pembangkit; yang kosong memakai k = 1,2 tipikal (SC01)" in mixed
    assert "X/R mesin dari data pembangkit; yang kosong memakai X/R tipikal 40" in mixed


def test_gridcode_kasus_min_iec_tanpa_inverter_ansi_dengan(monkeypatch):
    """Kasus minimum: IEC tanpa inverter (Ketetapan 4), tetapi ANSI (selalu kasus maksimum) memakai inverter grid
    code; SC11 ANSI tetap dilaporkan dan baris asumsi grid code ada."""
    from nusagrid.engine import fault_native

    net = gridcode_two_bus(k_q=0.5)
    opt = ShortCircuitOptions(case="min", standard="ansi", cross_check=False)
    r = run_short_circuit(net, 2026, opt)
    assert any(a.startswith("ANSI: inverter grid code memakai Iq") for a in r.meta["assumptions"])
    assert r.buses["B"].ansi.iterations > 0 and not any(i.rule == "SC11" for i in r.issues)
    monkeypatch.setattr(fault_native, "_MAX_ITER", 1)
    r = run_short_circuit(net, 2026, opt)
    (sc11,) = [i for i in r.issues if i.rule == "SC11"]
    assert "bus ANSI" in sc11.det and "IEC" not in sc11.det


@pytest.mark.parametrize("case,std", [("min", "ansi"), ("max", "iec"), ("max", "ansi")])
def test_asumsi_grid_code_per_standar(case, std):
    """Baris asumsi grid code mengikuti hasil yang memuatnya: kasus minimum IEC tanpa inverter (hanya aturan iterasi
    dan baris ANSI), kasus maksimum IEC lengkap; baris inverter k x In ANSI hanya bila ada inverter mode IEC."""
    from nusagrid.engine.fault import GRIDCODE_ITERATION_NOTE, GRIDCODE_NOTES

    r = run_short_circuit(gridcode_two_bus(), 2026, ShortCircuitOptions(case=case, standard=std, cross_check=False))
    notes = r.meta["assumptions"]
    iec = case == "max"
    assert all((n in notes) == iec for n in GRIDCODE_NOTES)
    assert any(n.startswith("Semua bus: arus inverter grid code") for n in notes) == iec
    assert (GRIDCODE_ITERATION_NOTE in notes) == (not iec and std == "ansi")
    assert any(n.startswith("ANSI: inverter grid code memakai Iq") for n in notes) == (std == "ansi")
    assert not any("arus inverter k·In" in n or "inverter mode IEC k·In" in n for n in notes)
    # inverter mode IEC ikut: baris k x In menyebut mode IEC bila ada juga inverter grid code
    net = gridcode_two_bus()
    net.gens.append(Gen("PV2", "PLTS 2", "solar", 20, 2020, None, "A", sn=25.0))
    notes = run_short_circuit(net, 2026, ShortCircuitOptions(case=case, standard=std,
                                                              cross_check=False)).meta["assumptions"]
    assert any(n.startswith("ANSI: arus inverter mode IEC k·In") for n in notes) == (std == "ansi")
    notes = run_short_circuit(two_bus(), 2026, ShortCircuitOptions(standard="ansi", cross_check=False)).meta["assumptions"]
    assert not any("k·In" in n for n in notes)  # tanpa inverter


def test_asumsi_k_inverter_kasus_minimum_tanpa_ansi():
    """Kasus minimum IEC tidak memakai inverter: k dari datanya tidak diklaim pada asumsi."""
    net = two_bus()
    net.gens += [Gen("PV", "PLTS B", "solar", 40, 2020, None, "B", sn=50.0, k_sc=1.5),
                 Gen("U1", "PLTU", "coal", 85, 2020, None, "B", sn=100.0)]
    res = run_short_circuit(net, 2026, ShortCircuitOptions(case="min", cross_check=False))
    notes = "\n".join(res.meta["assumptions"])
    assert not res.meta["inverters"]
    assert "k dari data pembangkit" not in notes and "sumber arus k = 1.2 x arus pengenal" in notes

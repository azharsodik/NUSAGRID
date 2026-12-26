"""Hubung singkat dan aliran daya tak seimbang dengan topologi (tahap 4): saklar didukung lewat reduksi yang sama
dengan aliran daya seimbang; pulau berisi trafo tiga belitan dihitung pada hubung singkat dan tidak dihitung
pada aliran daya tak seimbang (UB09); model lama tanpa topologi hasilnya tetap sama."""
import hashlib

import pytest

from nusagrid.core.document import Document
from nusagrid.core.model import Bus, Gen, Line, Load, Network, Switch, Trafo3
from nusagrid.engine import pp_net
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit
from nusagrid.engine.unbalanced import RULES as UB_RULES, run_unbalanced

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")

YEAR = 2026
UB_ENGINES = ["native", pytest.param("pandapower", marks=needs_pp)]


def _bus(ident, kv=150, tp="PQ", cod=2020, ib=None):
    return Bus(ident, f"Bus {ident}", kv, tp, cod, ib=ib)


def _line(ident, a, b, kv=150, length=20.0, cod=2020):
    return Line(ident, a, b, kv, length, None, 0.1, 0.4, 300, cod)


def _grid(bus, ident="G-01", mw=500.0):
    return Gen(ident, f"Impor {ident}", "import", mw, 2020, None, bus, sk=3000.0, vset=1.0)


def _t3(ident="T3-01", hv="H", mv="M", lv="L"):
    return Trafo3(ident, f"Trafo3 {ident}", hv, mv, lv, mva_hv=100, mva_mv=100, mva_lv=50, vk_hm=12, vk_hl=20,
                  vk_ml=8, vkr_hm=0.3, vkr_hl=0.5, vkr_ml=0.2, cod=2020)


def _load(ident, bus, mw, q, shares=(None, None, None)):
    pa, pb, pc = shares
    return Load(ident, f"Beban {ident}", bus, mw, None, pa=pa, pb=pb, pc=pc, q=q)


def _net_saklar(merged=False):
    """A (Slack, impor) - L-01 - B =saklar= B2 - L-02 - C. `merged`: B2 digabung manual ke B (tanpa saklar)."""
    if merged:
        return Network(
            buses=[_bus("A", tp="Slack"), _bus("B", ib=20.0), _bus("C")],
            lines=[_line("L-01", "A", "B"), _line("L-02", "B", "C", length=30.0)],
            gens=[_grid("A")],
            loads=[_load("D-01", "B", 40.0, 12.0, (50, 30, 20)), _load("D-02", "C", 60.0, 20.0, (20, 30, 50))],
            growth={YEAR: 1.0},
        )
    return Network(
        buses=[_bus("A", tp="Slack"), _bus("B", ib=20.0), _bus("B2", ib=5.0), _bus("C")],
        lines=[_line("L-01", "A", "B"), _line("L-02", "B2", "C", length=30.0)],
        gens=[_grid("A")],
        loads=[_load("D-01", "B2", 40.0, 12.0, (50, 30, 20)), _load("D-02", "C", 60.0, 20.0, (20, 30, 50))],
        switches=[Switch("S-01", "Kopel B-B2", "B", "B2", "bb", True, 2020)],
        growth={YEAR: 1.0},
    )


def _with_trafo3_island(net):
    """Tambah pulau kedua berisi trafo tiga belitan: X (Slack, impor) - L-09 - H, trafo H/M/L, beban di M dan L."""
    net.buses += [_bus("X", tp="Slack"), _bus("H"), _bus("M", 70), _bus("L", 20)]
    net.lines.append(_line("L-09", "X", "H"))
    net.gens.append(_grid("X", "G-09"))
    net.loads += [_load("D-08", "M", 20.0, 6.0), _load("D-09", "L", 10.0, 3.0)]
    net.trafo3s = [_t3()]
    return net


# ---------------------------------------------------------------- hubung singkat

@needs_pp
def test_sc_saklar_bus_bus_sama_dengan_bus_digabung():
    res = run_short_circuit(_net_saklar(), YEAR)
    ref = run_short_circuit(_net_saklar(merged=True), YEAR)
    assert res.status == ref.status == "ok"
    assert list(res.buses) == ["A", "B", "B2", "C"]
    for b, r in (("A", "A"), ("B", "B"), ("B2", "B"), ("C", "C")):
        assert res.buses[b].ikss_ka == pytest.approx(ref.buses[r].ikss_ka, rel=1e-12), b
        assert res.buses[b].ip_ka == pytest.approx(ref.buses[r].ip_ka, rel=1e-12)
    b2 = res.buses["B2"]
    assert (b2.id, b2.name) == ("B2", "Bus B2")
    # kapasitas pemutus dinilai per bus: Ik" yang sama melampaui pemutus 5 kA di B2, tidak pemutus 20 kA di B
    ik = b2.ik_max()
    assert 5.0 < ik < 20.0, ik
    assert (res.buses["B"].status, b2.status, b2.ib_ka) == ("ok", "alarm", 5.0)
    assert [(i.k, i.id) for i in res.issues if i.rule == "SC03"] == [("bus", "B2")]
    # saklar dibuka: B2 dan C menjadi pulau tanpa sumber
    net = _net_saklar()
    net.switches[0].closed = False
    res = run_short_circuit(net, YEAR)
    assert res.status == "partial" and sorted(res.unsolved_buses) == ["B2", "C"]
    assert [(i.k, i.id) for i in res.issues if i.rule == "SC02"] == [("bus", "B2")]


@needs_pp
def test_sc_saklar_bus_cabang_terbuka():
    net = _net_saklar(merged=True)
    net.lines.append(_line("L-03", "A", "B"))
    net.switches = [Switch("S-02", "PMT L-03", "A", "L-03", "bc", False, 2020)]
    res = run_short_circuit(net, YEAR)
    ref = run_short_circuit(_net_saklar(merged=True), YEAR)
    for b in ("A", "B", "C"):
        assert res.buses[b].ikss_ka == pytest.approx(ref.buses[b].ikss_ka, rel=1e-12)
    net.switches[0].closed = True
    assert run_short_circuit(net, YEAR).buses["B"].ikss_ka["3ph"] > ref.buses["B"].ikss_ka["3ph"] * 1.01


@needs_pp
def test_sc_trafo3_pulau_dihitung():
    net = _with_trafo3_island(_net_saklar())
    res = run_short_circuit(net, YEAR)
    assert res.status == "ok" and res.unsolved_buses == []
    assert not any(i.rule in ("SC05", "SC06") for i in res.issues)
    assert sorted(res.buses) == ["A", "B", "B2", "C", "H", "L", "M", "X"]  # bus bintang tidak dilaporkan
    assert all(res.buses[b].ikss_ka["3ph"] > 0 and res.buses[b].ip_ka is not None for b in ("H", "M", "L", "X"))
    # pulau lain tetap sama dengan tanpa pulau trafo tiga belitan
    ref = run_short_circuit(_net_saklar(), YEAR)
    for b in ref.buses:
        assert res.buses[b].ikss_ka == pytest.approx(ref.buses[b].ikss_ka, rel=1e-12)
    # trafo tiga belitan pada bus yang digabung saklar: ujungnya mengikuti bus wakil
    net.buses.append(_bus("M2", 70))
    net.switches.append(Switch("S-09", "Kopel M-M2", "M", "M2", "bb", True, 2020))
    net.trafo3s[0].mv = "M2"
    res2 = run_short_circuit(net, YEAR)
    assert res2.status == "ok"
    for b in ("H", "M", "L", "X"):
        assert res2.buses[b].ikss_ka == pytest.approx(res.buses[b].ikss_ka, rel=1e-12), b
    assert res2.buses["M2"].ikss_ka == res2.buses["M"].ikss_ka


# ---------------------------------------------------------------- aliran daya tak seimbang

@pytest.mark.parametrize("engine", UB_ENGINES)
def test_ub_saklar_dan_ub09(engine):
    assert UB_RULES["UB09"] == ("alarm", "Trafo tiga belitan belum didukung pada aliran daya tak seimbang")
    res = run_unbalanced(_net_saklar(), YEAR, engine=engine)
    ref = run_unbalanced(_net_saklar(merged=True), YEAR, engine=engine)
    assert res.status == ref.status == "ok", [(i.rule, i.msg) for i in res.issues]
    assert list(res.buses) == ["A", "B", "B2", "C"]
    for b, r in (("A", "A"), ("B", "B"), ("B2", "B"), ("C", "C")):
        assert res.buses[b].vm_pu == pytest.approx(ref.buses[r].vm_pu, abs=1e-9), b
        assert res.buses[b].va_deg == pytest.approx(ref.buses[r].va_deg, abs=1e-7), b
    assert res.buses["B2"].vm_pu == res.buses["B"].vm_pu
    assert (res.buses["B2"].id, res.buses["B2"].name) == ("B2", "Bus B2")
    assert min(res.buses["C"].vm_pu) < max(res.buses["C"].vm_pu) - 1e-3  # benar-benar tak seimbang
    # cabang dilaporkan dengan ujung model asli
    assert (res.branches["line:L-02"].a, res.branches["line:L-02"].b) == ("B2", "C")
    assert res.branches["line:L-02"].i_ka == pytest.approx(ref.branches["line:L-02"].i_ka, rel=1e-7)
    assert [sorted(i["bus_ids"]) for i in res.islands] == [["A", "B", "B2", "C"]]

    # pulau trafo tiga belitan: tidak dihitung, UB09; pulau lain tetap dihitung
    res3 = run_unbalanced(_with_trafo3_island(_net_saklar()), YEAR, engine=engine)
    assert res3.status == "partial"
    assert sorted(res3.unsolved_buses) == ["H", "L", "M", "X"]
    ub09 = [i for i in res3.issues if i.rule == "UB09"]
    assert [(i.sev, i.k, i.id) for i in ub09] == [("alarm", "trafo3", "T3-01")]
    assert "T3-01" in ub09[0].msg
    assert not any(i.rule == "UB04" for i in res3.issues)
    assert list(res3.buses) == ["A", "B", "B2", "C"]
    for b in res.buses:
        assert res3.buses[b].vm_pu == pytest.approx(res.buses[b].vm_pu, abs=1e-12)
    isl = next(i for i in res3.islands if "H" in i["bus_ids"])
    assert isl["status"] == "unsupported" and sorted(isl["bus_ids"]) == ["H", "L", "M", "X"]


# ---------------------------------------------------------------- model tanpa topologi: hasil identik

def _sig(v):
    return None if v is None else float(f"{v:.6g}")


def _sc_digest(res) -> str:
    rows = [(k, b.name, b.kv, b.island, sorted((f, _sig(v)) for f, v in b.ikss_ka.items()), _sig(b.skss_mva),
             _sig(b.ip_ka), _sig(b.ith_ka), b.ib_ka, _sig(b.duty_pct), b.status) for k, b in res.buses.items()]
    rows.append(sorted((i.sev, i.rule, i.k, i.id, i.msg, i.det) for i in res.issues))
    rows.append((res.status, list(res.unsolved_buses), res.meta["assumptions"], res.meta["model_hash"]))
    return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()[:16]


def _ub_digest(res) -> str:
    rows = [(k, b.name, b.kv, b.island, [round(v, 9) for v in b.vm_pu], [round(v, 7) for v in b.va_deg],
             round(b.vuf_pct, 7), b.status) for k, b in res.buses.items()]
    rows += [(k, r.a, r.b, [round(v, 7) for v in r.i_ka], r.status) for k, r in res.branches.items()]
    rows.append(sorted((i.sev, i.rule, i.k, i.id, i.msg) for i in res.issues))
    rows.append([(i["index"], list(i["bus_ids"]), i["status"]) for i in res.islands])
    rows.append((res.status, list(res.unsolved_buses), res.meta["assumptions"], res.meta["model_hash"]))
    return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()[:16]


# Nilai acuan tak seimbang dihitung pada commit 6ca0709 (sebelum hubung singkat dan tak seimbang memakai reduksi
# topologi). Nilai "sc" dibangkitkan ulang dari mesin native pada tahap 2 (hasil dibulatkan 6 angka penting), lalu
# lagi pada Task 4 karena lima baris asumsi Ib/idc ditambahkan (tanpa baris itu digest tetap a6665c02ad1024c8),
# lalu pada tinjauan akhir tahap 2 karena SC01 X/R mesin dan baris asumsi idc ditambahkan (tanpa keduanya digest
# tetap 4fcc14b39c83270c; Ik", ip, Ith tidak berubah).
DIGEST = {
    "sc": "6cb529a3c5c4439b",
    "ub_native": "40f6dcc6b82fc345",
    "ub_pandapower": "35a5933707abee66",
}


@pytest.mark.parametrize("study", [pytest.param("sc", marks=needs_pp), "ub_native",
                                   pytest.param("ub_pandapower", marks=needs_pp)])
def test_studi_tanpa_topologi_sama(study):
    net = Document().net
    assert not net.switches and not net.trafo3s
    if study == "sc":
        digest = _sc_digest(run_short_circuit(net, YEAR, ShortCircuitOptions()))
    else:
        digest = _ub_digest(run_unbalanced(net, YEAR, engine=study.split("_")[1]))
    assert digest == DIGEST[study]


TRAFO3_TYPICAL_LINE = "Trafo 3 belitan tanpa data urutan nol"


@pytest.mark.parametrize("study", [pytest.param("sc", marks=needs_pp), "ub_native",
                                   pytest.param("ub_pandapower", marks=needs_pp)])
def test_baris_tipikal_trafo3_hanya_bila_ada_trafo3(study):
    def assumptions(net):
        if study == "sc":
            return run_short_circuit(net, YEAR).meta["assumptions"]
        return run_unbalanced(net, YEAR, engine=study.split("_")[1]).meta["assumptions"]

    assert not any(a.startswith(TRAFO3_TYPICAL_LINE) for a in assumptions(_net_saklar()))
    with_t3 = assumptions(_with_trafo3_island(_net_saklar()))
    assert sum(a.startswith(TRAFO3_TYPICAL_LINE) for a in with_t3) == 1


def test_model_tanpa_kolom_baru_sidik_sama():
    """Kolom hubung singkat pembangkit (tahap 3) tidak mengubah sidik model tanpa kolom itu. Nilai acuan diambil dari
    kode sebelum kolom ditambahkan; digest hasil "sc" dijaga `test_studi_tanpa_topologi_sama`."""
    net = Document().net
    assert model_hash(net) == "78d852818964"
    keys = {"k_sc", "sc_mode", "k_q", "k2", "xr_g"}
    assert all(not keys & set(row) for row in net.to_dict()["gens"])
    net.gens[0].k_sc = 1.5
    assert model_hash(net) != "78d852818964"

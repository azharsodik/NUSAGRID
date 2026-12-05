"""Pengubah model: model Network + tahun varian menjadi kasus hitung per pulau, dengan temuan PF01 sampai PF09."""
import math

import numpy as np
import pytest

from nusagrid.core.constants import GROW
from nusagrid.core.document import Document
from nusagrid.core.model import Bus, Cap, Gen, Line, Load, Network, Trafo, q_mvar
from nusagrid.core.sample import init_model
from nusagrid.core.validate import Issue
from nusagrid.core.viewmodel import Ctx, describe
from nusagrid.engine import PowerFlowOptions, build_plan
from nusagrid.engine.schema import AVAIL_DEFAULT, PQ, PV, REF


def mini(**changes) -> Network:
    """Tiga bus: A (slack, 150 kV), B (PQ, 150 kV), C (PV, 275 kV). Saluran A-B, trafo C-B."""
    net = Network(
        buses=[
            Bus("a", "GI A", 150, "Slack", 2000),
            Bus("b", "GI B", 150, "PQ", 2000),
            Bus("c", "GI C", 275, "PV", 2000),
        ],
        lines=[Line("L-1", "a", "b", 150, 50.0, "hawk", 0.1, 0.4, 200.0, 2000, 1)],
        trafos=[Trafo("T-1", "IBT C", "c", "b", 100.0, 10.0, 2000)],
        gens=[
            Gen("G-1", "PLTU A", "coal", 100.0, 2000, None, "a"),
            Gen("G-2", "PLTU C", "coal", 50.0, 2000, None, "c"),
        ],
        loads=[Load("D-1", "Beban B", "b", 60.0, 0.9)],
        caps=[Cap("K-1", "Kapasitor B", "b", 10.0, 2000)],
    )
    for key, val in changes.items():
        setattr(net, key, val)
    return net


def rules(plan) -> list:
    return [i.rule for i in plan.issues]


# ------------------------------------------------------------------ per-unit dan tipe bus
def test_impedansi_per_unit_sama_dengan_nilai_pada_tampilan():
    net = mini()
    plan = build_plan(net, 2026)
    isl = plan.islands[0]
    c = isl.case
    assert plan.blocked is False and isl.status == "ready"
    assert c.bus_ids == ["a", "b", "c"] and c.base_mva == 100.0
    assert c.x[0] == pytest.approx(0.4 * 50.0 * 100 / 150**2)
    assert c.r[0] == pytest.approx(0.1 * 50.0 * 100 / 150**2)
    assert c.x[1] == pytest.approx(10 / 100 * 100 / 100) and c.r[1] == 0.0
    assert (c.f.tolist(), c.t.tolist()) == ([0, 2], [1, 1])  # saluran dulu, lalu trafo
    assert [k for k, _ in isl.branches] == ["line", "trafo"]
    # nilai yang sama tampil pada panel properti
    ctx = Ctx(net, 2026)
    ui_line = {f.label: f.value for f in describe(net, "line", net.lines[0], ctx).fields}["X (basis 100 MVA)"]
    ui_trafo = {f.label: f.value for f in describe(net, "trafo", net.trafos[0], ctx).fields}["X (basis 100 MVA)"]
    assert ui_line == f"{c.x[0]:.4f}".replace(".", ",")
    assert ui_trafo == f"{c.x[1]:.4f}".replace(".", ",")


def test_sirkuit_paralel_membagi_impedansi_dan_melipatkan_rating():
    net = mini()
    net.lines[0].ckt = 2
    isl = build_plan(net, 2026).islands[0]
    one = build_plan(mini(), 2026).islands[0]
    assert isl.case.x[0] == pytest.approx(one.case.x[0] / 2) and isl.case.r[0] == pytest.approx(one.case.r[0] / 2)
    assert isl.ratings[0] == 400.0 and one.ratings[0] == 200.0
    assert isl.ratings[1] == 100.0  # trafo: MVA


def test_tipe_bus_dan_setpoint_tegangan():
    c = build_plan(mini(), 2026).islands[0].case
    assert c.kind.tolist() == [REF, PQ, PV]
    assert c.vm_set.tolist() == [1.01, 1.0, 1.01]
    opt = PowerFlowOptions(vm_setpoint=1.03)
    assert build_plan(mini(), 2026, opt).islands[0].case.vm_set.tolist() == [1.03, 1.0, 1.03]


def test_beban_mengikuti_pertumbuhan_level_dan_faktor_daya():
    net = mini()
    for year, level in ((2026, 1.0), (2030, 1.0), (2030, 0.8)):
        isl = build_plan(net, year, PowerFlowOptions(level=level)).islands[0]
        gf = GROW[year] * level
        assert isl.case.pd[1] == pytest.approx(60.0 * gf)
        assert isl.case.qd[1] == pytest.approx(q_mvar(60.0, 0.9, gf))
        assert isl.load_mw == pytest.approx(60.0 * gf)
    assert build_plan(net, 2030).growth == GROW[2030]


def test_kapasitor_menjadi_shunt_reaktif_pada_bus():
    c = build_plan(mini(), 2026).islands[0].case
    assert c.bs.tolist() == [0.0, 10.0, 0.0] and c.gs.tolist() == [0.0, 0.0, 0.0]


# ------------------------------------------------------------------ pembagian beban pembangkit
def test_pembagian_beban_pro_rata_kapasitas_tersedia():
    isl = build_plan(mini(), 2026).islands[0]
    g1, g2 = isl.gens
    assert (g1.avail, g2.avail) == (100.0 * AVAIL_DEFAULT["coal"], 50.0 * AVAIL_DEFAULT["coal"])
    u = 60.0 / (g1.avail + g2.avail)
    assert isl.utilisation == pytest.approx(u)
    assert g2.p == pytest.approx(g2.avail * u) and g1.p == pytest.approx(g1.avail * u)
    assert g1.at_slack and not g2.at_slack
    assert isl.case.pg[2] == pytest.approx(g2.p)  # bus PV menerima keluaran terjadwal
    assert g1.p + g2.p == pytest.approx(60.0)


def test_kapasitas_kurang_dari_beban_membatasi_pada_kapasitas_tersedia():
    net = mini()
    net.loads[0].mw = 500.0
    isl = build_plan(net, 2026).islands[0]
    assert isl.utilisation == 1.0
    assert [s.p for s in isl.gens] == [s.avail for s in isl.gens]


def test_dispatch_pengguna_menimpa_pro_rata_dan_diabaikan_pada_bus_slack():
    opt = PowerFlowOptions(dispatch={"G-2": 30.0, "G-1": 5.0})
    isl = build_plan(mini(), 2026, opt).islands[0]
    g1, g2 = isl.gens
    assert g2.p == 30.0 and g2.fixed and isl.case.pg[2] == 30.0
    assert not g1.fixed  # pembangkit di bus slack mengikuti kebutuhan, bukan jadwal pengguna


def test_pembangkit_pada_bus_pq_mengurangi_beban_bersih_dengan_faktor_daya_satu():
    net = mini()
    net.gens.append(Gen("G-3", "PLTS B", "solar", 40.0, 2000, None, "b"))
    isl = build_plan(net, 2026).islands[0]
    slot = next(s for s in isl.gens if s.id == "G-3")
    assert isl.case.pd[1] == pytest.approx(60.0 - slot.p)
    assert isl.case.qd[1] == pytest.approx(q_mvar(60.0, 0.9))  # reaktif beban tidak berubah
    assert isl.case.kind.tolist() == [REF, PQ, PV]


def test_dua_slack_dalam_satu_pulau_yang_kedua_diturunkan_pf03():
    net = mini()
    net.buses[2].tp = "Slack"
    plan = build_plan(net, 2026)
    isl = plan.islands[0]
    assert isl.slack == "a"  # kapasitas tersedia terbesar
    assert isl.case.kind.tolist() == [REF, PQ, PV]
    pf03 = [i for i in plan.issues if i.rule == "PF03"]
    assert len(pf03) == 1 and pf03[0].sev == "info" and pf03[0].id == "c" and "PV" in pf03[0].msg


def test_slack_tanpa_pembangkit_diturunkan_menjadi_pq():
    net = mini()
    net.buses[1].tp = "Slack"  # bus B tanpa pembangkit
    net.buses[2].tp = "PQ"
    plan = build_plan(net, 2026)
    isl = plan.islands[0]
    assert isl.slack == "a" and isl.case.kind.tolist() == [REF, PQ, PQ]
    assert [i.msg for i in plan.issues if i.rule == "PF03"] == ["Bus B bertipe Slack dihitung sebagai PQ"]


def test_bus_pv_tanpa_pembangkit_dihitung_pq_pf04():
    net = mini(gens=[Gen("G-1", "PLTU A", "coal", 100.0, 2000, None, "a")])
    plan = build_plan(net, 2026)
    assert plan.islands[0].case.kind.tolist() == [REF, PQ, PQ]
    pf04 = [i for i in plan.issues if i.rule == "PF04"]
    assert len(pf04) == 1 and pf04[0].sev == "caution" and pf04[0].id == "c"


def test_pemilihan_slack_dengan_kapasitas_tersedia_terbesar_seri_mengikuti_urutan_model():
    net = mini()
    net.buses[1].tp = "Slack"
    net.buses[2].tp = "Slack"
    net.gens = [Gen("G-1", "A", "coal", 100.0, 2000, None, "a"), Gen("G-2", "C", "coal", 100.0, 2000, None, "c"),
                Gen("G-3", "B", "coal", 100.0, 2000, None, "b")]
    assert build_plan(net, 2026).islands[0].slack == "a"  # semua setara: bus pertama menurut urutan model
    net.gens[1].mw = 150.0
    assert build_plan(net, 2026).islands[0].slack == "c"


# ------------------------------------------------------------------ pulau
def test_pulau_tanpa_slack_tidak_dihitung_dan_menawarkan_perbaikan_satu_klik_pf05():
    net = mini()
    net.buses[0].tp = "PQ"
    plan = build_plan(net, 2026)
    isl = plan.islands[0]
    assert isl.status == "no_slack" and isl.case is None and not plan.blocked
    pf05 = next(i for i in plan.issues if i.rule == "PF05")
    assert pf05.sev == "caution" and pf05.id == "a" and pf05.fix.key == "mkSlack"  # kapasitas terbesar ada di A
    doc = Document(net, 2026, sample=False)
    assert doc.apply_fix(pf05)
    assert doc.net.bus("a").tp == "Slack"
    assert build_plan(doc.net, 2026).islands[0].status == "ready"


def test_pulau_berbeban_tanpa_pembangkit_pf06():
    net = mini(gens=[])
    plan = build_plan(net, 2026)
    assert plan.islands[0].status == "no_generation"
    pf06 = [i for i in plan.issues if i.rule == "PF06"]
    assert len(pf06) == 1 and pf06[0].sev == "alarm" and "60" in pf06[0].det


def test_pulau_kosong_dilewati_tanpa_temuan():
    net = mini()
    net.buses.append(Bus("z", "GI Z", 150, "PQ", 2000))
    plan = build_plan(net, 2026)
    assert [i.status for i in plan.islands] == ["ready", "empty"]
    assert plan.issues == []


def test_pulau_terpisah_masing_masing_punya_slack():
    plan = build_plan(init_model(), 2026)
    assert [(i.status, i.slack) for i in plan.islands] == [("ready", "pnk"), ("ready", "ktp"), ("ready", "ptb")]
    ktp = plan.islands[1]
    assert ktp.case.n == 1 and ktp.case.nbr == 0 and ktp.case.kind.tolist() == [REF]


def test_model_contoh_menyatukan_pulau_dan_menurunkan_slack_tambahan_pada_2030_dan_2035():
    p30 = build_plan(init_model(), 2030)
    assert [i.slack for i in p30.islands] == ["pnk", "ptb"]
    assert [(i.rule, i.id) for i in p30.issues] == [("PF03", "ktp")]
    assert p30.islands[0].case.kind[p30.islands[0].case.bus_ids.index("ktp")] == PV
    p35 = build_plan(init_model(), 2035)
    assert len(p35.islands) == 1
    assert sorted(i.id for i in p35.issues if i.rule == "PF03") == ["ktp", "ptb"]


# ------------------------------------------------------------------ data tidak lengkap memblokir (PF01, PF02)
@pytest.mark.parametrize(
    "mutate, fragment, kind",
    [
        (lambda n: setattr(n.lines[0], "r", None), "R", "line"),
        (lambda n: setattr(n.lines[0], "x", 0.0), "X", "line"),
        (lambda n: setattr(n.lines[0], "len", None), "panjang", "line"),
        (lambda n: setattr(n.lines[0], "ckt", 0), "jumlah sirkuit", "line"),
        (lambda n: setattr(n.trafos[0], "mva", None), "kapasitas MVA", "trafo"),
        (lambda n: setattr(n.trafos[0], "vk", None), "Vk", "trafo"),
        (lambda n: setattr(n.gens[0], "mw", None), "kapasitas MW", "gen"),
        (lambda n: setattr(n.loads[0], "pf", None), "faktor daya", "load"),
        (lambda n: setattr(n.loads[0], "pf", 1.2), "faktor daya", "load"),
    ],
)
def test_data_tidak_lengkap_memblokir_seluruh_perhitungan_pf01(mutate, fragment, kind):
    net = mini()
    mutate(net)
    plan = build_plan(net, 2026)
    assert plan.blocked and plan.islands == []
    pf01 = [i for i in plan.issues if i.rule == "PF01"]
    assert len(pf01) == 1 and pf01[0].sev == "alarm" and pf01[0].k == kind and fragment in pf01[0].det


def test_perbaikan_satu_klik_membuka_blokir():
    net = mini()
    net.lines[0].r = None
    net.lines[0].x = None
    plan = build_plan(net, 2026)
    issue = next(i for i in plan.issues if i.rule == "PF01")
    assert isinstance(issue, Issue) and issue.fix.key == "fillZ"
    doc = Document(net, 2026, sample=False)
    assert doc.apply_fix(issue)
    assert not build_plan(doc.net, 2026).blocked


def test_tegangan_saluran_tidak_sesuai_bus_pf02_dengan_perbaikan():
    net = mini()
    net.lines[0].kv = 275  # saluran 275 kV pada bus 150 kV
    plan = build_plan(net, 2026)
    pf02 = next(i for i in plan.issues if i.rule == "PF02")
    assert plan.blocked and pf02.sev == "alarm" and pf02.id == "L-1" and pf02.fix.key == "kvToBus"
    doc = Document(net, 2026, sample=False)
    assert doc.apply_fix(pf02) and not build_plan(doc.net, 2026).blocked
    # kedua bus beda tegangan: tawarkan trafo
    net2 = mini()
    net2.lines[0].b = "c"
    assert next(i for i in build_plan(net2, 2026).issues if i.rule == "PF02").fix.key == "toTrafo"


def test_referensi_bus_tidak_dikenal_dan_saluran_ke_diri_sendiri():
    net = mini()
    net.lines[0].b = "zzz"
    assert "tidak ditemukan" in next(i for i in build_plan(net, 2026).issues if i.rule == "PF01").msg
    net = mini()
    net.lines[0].b = "a"
    assert "bus yang sama" in next(i for i in build_plan(net, 2026).issues if i.rule == "PF01").msg
    net = mini()
    net.gens[0].bus = "zzz"
    assert build_plan(net, 2026).blocked
    net = mini()
    net.loads[0].bus = "zzz"
    assert build_plan(net, 2026).blocked
    net = mini()
    net.caps[0].bus = "zzz"
    assert build_plan(net, 2026).blocked


def test_model_tanpa_bus_beroperasi_diblokir():
    for net in (Network(), mini()):
        plan = build_plan(net, 1990)
        assert plan.blocked and rules(plan) == ["PF01"] and "Tidak ada bus" in plan.issues[0].msg


def test_data_tidak_lengkap_pada_elemen_rencana_tidak_memblokir():
    net = mini()
    net.lines.append(Line("L-9", "a", "c", 150, None, None, None, None, None, 2040, 1))  # rencana 2040, masih kosong
    net.gens.append(Gen("G-9", "PLTS X", "solar", None, 2040, None, "b"))
    plan = build_plan(net, 2026)
    assert not plan.blocked and plan.islands[0].status == "ready"
    assert len(plan.islands[0].branches) == 2


# ------------------------------------------------------------------ elemen rencana dan pensiun
def test_elemen_rencana_dan_pensiun_tidak_ikut_dihitung():
    net = init_model()
    p26 = build_plan(net, 2026)
    ids26 = {e.id for isl in p26.islands for _, e in isl.branches}
    assert "L-06" not in ids26 and "L-05" not in ids26  # COD 2030 dan 2032
    gens26 = {s.id for isl in p26.islands for s in isl.gens}
    assert "G-11" not in gens26 and "G-04" in gens26
    p35 = build_plan(net, 2035)
    assert {"L-06", "L-05"} <= {e.id for isl in p35.islands for _, e in isl.branches}
    net2 = mini()
    net2.gens[1].ret = 2026  # pensiun: tidak beroperasi pada 2026
    assert {s.id for s in build_plan(net2, 2026).islands[0].gens} == {"G-1"}


def test_elemen_pada_bus_belum_beroperasi_dikecualikan_dengan_pf09():
    net = mini()
    net.buses.append(Bus("d", "GI D", 150, "PQ", 2040))
    net.lines.append(Line("L-2", "b", "d", 150, 20.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))  # saluran sudah COD, bus D belum
    net.gens.append(Gen("G-3", "PLTS D", "solar", 10.0, 2000, None, "d"))
    net.caps.append(Cap("K-2", "Kapasitor D", "d", 5.0, 2000))
    net.loads.append(Load("D-2", "Beban D", "d", 30.0, 0.9))
    plan = build_plan(net, 2026)
    pf09 = sorted((i.k, i.id) for i in plan.issues if i.rule == "PF09")
    assert pf09 == [("cap", "K-2"), ("gen", "G-3"), ("line", "L-2")]
    assert all(i.sev == "caution" for i in plan.issues if i.rule == "PF09")
    assert not plan.blocked and plan.islands[0].load_mw == pytest.approx(60.0)  # beban pada bus rencana tidak ikut


# ------------------------------------------------------------------ sifat umum
def test_build_plan_tidak_mengubah_model_dan_bersifat_deterministik():
    net = init_model()
    before = net.to_dict()
    a, b = build_plan(net, 2030), build_plan(net, 2030)
    assert net.to_dict() == before
    for x, y in zip(a.islands, b.islands):
        assert x.bus_ids == y.bus_ids and x.status == y.status
        if x.case is not None:
            for name in ("kind", "pd", "qd", "bs", "vm_set", "pg", "f", "t", "r", "x"):
                assert np.array_equal(getattr(x.case, name), getattr(y.case, name))
    assert [(i.rule, i.id) for i in a.issues] == [(i.rule, i.id) for i in b.issues]


def test_asumsi_pemodelan_dicatat_pada_rencana():
    plan = build_plan(mini(), 2030, PowerFlowOptions(level=0.9))
    text = " ".join(plan.assumptions)
    for needle in ("100 MVA", "1,225", "90 %", "Pengisian saluran", "1,010 pu", "slack"):
        assert needle in text, needle


def test_massa_daya_aktif_terjadwal_sama_dengan_beban_pulau():
    plan = build_plan(init_model(), 2030)
    isl = plan.islands[0]
    assert sum(s.p for s in isl.gens) == pytest.approx(isl.load_mw)
    assert math.isclose(isl.utilisation, isl.load_mw / sum(s.avail for s in isl.gens))

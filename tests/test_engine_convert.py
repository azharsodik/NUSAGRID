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
from nusagrid.engine import PowerFlowOptions, build_plan, run_power_flow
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
    # R trafo tipikal 0,3 % (spec §18.2): R = Vkr, X = sqrt(Vk^2 - Vkr^2)
    assert c.x[1] == pytest.approx(math.sqrt(10**2 - 0.3**2) / 100 * 100 / 100) and c.r[1] == pytest.approx(0.3 / 100)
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


# ------------------------------------------------------------------ data aliran daya lengkap (tahap 1)
def trafo_net(**kw) -> Network:
    """Dua bus: A (slack, 150 kV) dan B (PQ, 20 kV) dihubungkan trafo T-1 60 MVA, Vk 12 %."""
    t = Trafo("T-1", "Trafo A", "a", "b", 60.0, 12.0, 2000)
    for key, val in kw.items():
        setattr(t, key, val)
    return Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 20, "PQ", 2000)],
        trafos=[t],
        gens=[Gen("G-1", "PLTU A", "coal", 100.0, 2000, None, "a")],
        loads=[Load("D-1", "Beban B", "b", 20.0, 0.9)],
    )


def test_kapasitansi_saluran_jadi_b():
    net = mini()
    net.lines[0].c, net.lines[0].len = 10.0, 100.0
    plan = build_plan(net, 2026)
    assert plan.f_hz == 50.0
    assert plan.islands[0].case.b[0] == pytest.approx(0.0706858347, abs=1e-9)
    assert plan.islands[0].case.b[1] == 0.0  # trafo tanpa magnetisasi
    net.lines[0].ckt = 2
    assert build_plan(net, 2026).islands[0].case.b[0] == pytest.approx(2 * 0.0706858347, abs=1e-9)


def test_kapasitansi_60hz():
    net = mini(f_hz=60.0)
    net.lines[0].c, net.lines[0].len = 10.0, 100.0
    plan = build_plan(net, 2026)
    assert plan.f_hz == 60.0
    assert plan.islands[0].case.b[0] == pytest.approx(0.0848230016, abs=1e-9)


def test_saluran_tanpa_c_dicatat_di_asumsi():
    plan = build_plan(mini(), 2026)
    assert plan.islands[0].case.b[0] == 0.0
    assert any("1 saluran tanpa data C" in a for a in plan.assumptions)


def test_r_trafo_dari_vkr_dan_tipikal():
    isl = build_plan(trafo_net(vkr=0.3), 2026).islands[0]
    assert isl.case.r[0] == pytest.approx(0.005, abs=1e-9)
    assert isl.case.x[0] == pytest.approx(0.1999374902, abs=1e-9)
    assert [u for u in isl.typicals.items() if u.kind == "trafo"] == []
    isl = build_plan(trafo_net(), 2026).islands[0]
    assert isl.case.r[0] == pytest.approx(0.3 / 100 * 100 / 60, abs=1e-9)
    assert [(u.id, u.fields) for u in isl.typicals.items() if u.kind == "trafo"] == [("T-1", ["Vkr"])]
    # Vkr tipikal dibatasi 0,5 x Vk
    isl = build_plan(trafo_net(vk=0.4), 2026).islands[0]
    assert isl.case.r[0] == pytest.approx(0.2 / 100 * 100 / 60, abs=1e-9)
    # Vkr = 0 adalah data (trafo tanpa rugi tembaga, mis. kasus uji IEEE), bukan data kosong
    isl = build_plan(trafo_net(vkr=0.0), 2026).islands[0]
    assert isl.case.r[0] == 0.0
    assert isl.case.x[0] == pytest.approx(0.12 * 100 / 60, abs=1e-12)
    assert [u for u in isl.typicals.items() if u.kind == "trafo"] == []


def test_tap_hv_rasio():
    isl = build_plan(trafo_net(tap_side="hv", tap_step=1.25, tap_pos=2, tap_neutral=0), 2026).islands[0]
    c = isl.case
    assert c.tap[0] == pytest.approx(1.025, abs=1e-9)
    assert (c.f[0], c.t[0]) == (0, 1)  # ujung f = sisi tap = sisi tinggi
    assert isl.trafo_meta == [(True, 2)]


def test_tap_lv_ujung_f_di_sisi_rendah():
    isl = build_plan(trafo_net(tap_side="lv", tap_step=1.25, tap_pos=-2, tap_neutral=0), 2026).islands[0]
    c = isl.case
    assert (c.f[0], c.t[0]) == (1, 0)
    assert isl.trafo_meta == [(False, -2)]
    n = 1.0 / (1 - 0.025)
    assert c.tap[0] == pytest.approx(1.0 / n, abs=1e-9)
    # impedansi pandapower dirujuk ke sisi rendah bertap (x 0,975^2), lalu dipindah ke sisi f (x n^2): kembali nominal
    assert c.r[0] == pytest.approx(0.3 / 100 * 100 / 60, abs=1e-9)


def test_rating_belitan_off_nominal():
    c = build_plan(trafo_net(kv_hv=154.0), 2026).islands[0].case
    assert c.tap[0] == pytest.approx(154.0 / 150.0, abs=1e-9)
    assert c.shift[0] == 0.0
    c = build_plan(trafo_net(kv_hv=154.0, kv_lv=20.0, shift=30.0), 2026).islands[0].case
    assert c.tap[0] == pytest.approx(154.0 / 150.0, abs=1e-9) and c.shift[0] == 30.0


def test_sisi_tinggi_trafo_mengikuti_rating_bukan_urutan_ujung():
    net = trafo_net(kv_hv=150.0, kv_lv=20.0)
    t = net.trafos[0]
    t.a, t.b = "b", "a"  # ujung pertama di sisi rendah
    isl = build_plan(net, 2026).islands[0]
    c = isl.case
    assert (c.f[0], c.t[0]) == (0, 1)  # bus_ids [a, b]: f = a (150 kV)
    assert isl.trafo_meta == [(True, None)] and c.tap[0] == pytest.approx(1.0, abs=1e-12)


def test_rating_belitan_terbalik_pf01():
    plan = build_plan(trafo_net(kv_hv=20.0, kv_lv=150.0), 2026)
    assert plan.blocked
    pf01 = [i for i in plan.issues if i.rule == "PF01"]
    assert len(pf01) == 1 and pf01[0].sev == "alarm" and pf01[0].k == "trafo" and pf01[0].id == "T-1"
    assert "terbalik" in pf01[0].msg


def test_magnetisasi_masuk_g_dan_b_cabang():
    c = build_plan(trafo_net(pfe=60.0, i0=0.5), 2026).islands[0].case
    assert c.g[0] == pytest.approx(0.0006, abs=1e-9)
    assert c.b[0] == pytest.approx(-math.sqrt(0.005**2 - 0.001**2) * 0.6, abs=1e-9)
    assert c.b[0] == pytest.approx(-0.0029393877, abs=1e-9)
    assert c.gs.tolist() == [0.0, 0.0] and c.bs.tolist() == [0.0, 0.0]


def test_p_terjadwal_dari_model():
    net = mini()
    net.gens[1].p = 30.0
    isl = build_plan(net, 2026).islands[0]
    g2 = isl.gens[1]
    assert g2.p == pytest.approx(30.0, abs=1e-9) and g2.fixed
    assert isl.case.pg[2] == pytest.approx(30.0, abs=1e-9)
    # dispatch pengguna tetap menang
    isl = build_plan(net, 2026, PowerFlowOptions(dispatch={"G-2": 20.0})).islands[0]
    assert isl.gens[1].p == pytest.approx(20.0, abs=1e-9)
    # p pada pembangkit di bus slack diabaikan
    net.gens[0].p = 5.0
    assert not build_plan(net, 2026).islands[0].gens[0].fixed


def test_p_melebihi_kapasitas_pf20():
    net = mini()
    net.gens[1].p = 60.0  # kapasitas 50 MW
    plan = build_plan(net, 2026)
    pf20 = [i for i in plan.issues if i.rule == "PF20"]
    assert len(pf20) == 1 and pf20[0].sev == "caution" and pf20[0].k == "gen" and pf20[0].id == "G-2"
    assert not plan.blocked


def test_vset_konflik_pf19_pakai_terbesar():
    net = mini()
    net.gens.append(Gen("G-3", "PLTD C", "diesel", 80.0, 2000, None, "c", vset=1.04))
    net.gens[1].vset = 1.02
    plan = build_plan(net, 2026)
    isl = plan.islands[0]
    assert isl.case.vm_set[2] == pytest.approx(1.04, abs=1e-9)  # G-3 (80 MW) lebih besar dari G-2 (50 MW)
    pf19 = [i for i in plan.issues if i.rule == "PF19"]
    assert len(pf19) == 1 and pf19[0].sev == "caution" and pf19[0].k == "bus" and pf19[0].id == "c"
    slots = {s.id: s for s in isl.gens}
    assert slots["G-3"].vset == pytest.approx(1.04) and slots["G-2"].vset == pytest.approx(1.02)
    assert slots["G-1"].vset == pytest.approx(1.01)  # kosong: setpoint opsi
    # setpoint pembangkit slack dipakai pada bus slack
    net.gens[0].vset = 1.03
    assert build_plan(net, 2026).islands[0].case.vm_set[0] == pytest.approx(1.03, abs=1e-9)


def test_batas_q_tipikal_dan_dijumlah_per_bus():
    net = mini()
    net.gens[1].mw = 85.0  # sinkron 85 MW -> Sn 100 MVA
    net.gens.append(Gen("G-3", "PLTS C", "solar", 30.0, 2000, None, "c"))  # inverter: +-0,33 x 30
    net.gens.append(Gen("G-4", "PLTU C2", "coal", 10.0, 2000, None, "c", qmin=-2.0, qmax=4.0))
    plan = build_plan(net, 2026)
    isl = plan.islands[0]
    slots = {s.id: s for s in isl.gens}
    qmax_sync = 100.0 * math.sin(math.acos(0.85))
    assert slots["G-2"].qmax == pytest.approx(52.6782687, abs=1e-6)
    assert slots["G-2"].qmax == pytest.approx(qmax_sync, abs=1e-9) and slots["G-2"].qmin == pytest.approx(-30.0, abs=1e-9)
    assert (slots["G-3"].qmin, slots["G-3"].qmax) == (pytest.approx(-9.9, abs=1e-9), pytest.approx(9.9, abs=1e-9))
    assert (slots["G-4"].qmin, slots["G-4"].qmax) == (-2.0, 4.0)
    assert all(s.regulating for s in isl.gens)
    c = isl.case
    assert c.qmax[2] == pytest.approx(qmax_sync + 9.9 + 4.0, abs=1e-9)
    assert c.qmin[2] == pytest.approx(-30.0 - 9.9 - 2.0, abs=1e-9)
    assert (c.qmin[0], c.qmax[0]) == (-math.inf, math.inf)  # bus slack tanpa batas
    assert (c.qmin[1], c.qmax[1]) == (-math.inf, math.inf)  # bus PQ
    logged = {u.id: u.fields for u in isl.typicals.items()}
    assert "Q min" in logged["G-2"] and "Q maks" in logged["G-2"] and "G-4" not in logged


def test_batas_q_impor_tanpa_batas():
    from nusagrid.engine.typical import TypicalLog, Typicals

    log = TypicalLog()
    g = Gen("G-9", "Impor", "import", 100.0, 2000, None, "a")
    assert Typicals().q_limits(g, log) == (-math.inf, math.inf)


def test_model_lama_hanya_berubah_r_trafo():
    net = init_model()
    assert all(l.c is None for l in net.lines)  # model contoh tanpa C
    for year in (2026, 2030, 2035):
        plan = build_plan(net, year)
        for isl in plan.islands:
            c = isl.case
            if c is None:
                continue
            assert np.all(c.tap == 1.0) and np.all(c.shift == 0.0) and np.all(c.g == 0.0) and np.all(c.b == 0.0)
            assert np.all(c.vm_set[c.kind != PQ] == 1.01)
            for k, (kind, e) in enumerate(isl.branches):
                if kind == "trafo":
                    assert c.r[k] == pytest.approx(0.3 / 100 * 100 / e.mva, abs=1e-12)
                    assert c.x[k] == pytest.approx(math.sqrt(e.vk**2 - 0.3**2) / 100 * 100 / e.mva, abs=1e-12)
                    assert (c.f[k], c.t[k]) == (isl.bus_ids.index(e.a), isl.bus_ids.index(e.b))
                    assert isl.trafo_meta[k] == (True, None)
                else:
                    assert isl.trafo_meta[k] is None


def test_aturan_temuan_baru_terdaftar():
    from nusagrid.engine.convert import RULES

    keys = ("PF14", "PF15", "PF16", "PF17", "PF18", "PF19", "PF20", "PF21", "PF22", "PF23", "PF24")
    assert {k: RULES[k][0] for k in keys} == {
        "PF14": "info", "PF15": "caution", "PF16": "caution", "PF17": "caution", "PF18": "info", "PF19": "caution",
        "PF20": "caution", "PF21": "caution", "PF22": "caution", "PF23": "caution",
        "PF24": "caution",
    }
    assert RULES["PF24"][1] == "Batas Q pembangkit tidak tuntas diberlakukan"
    assert RULES["PF23"][1] == "Persentase beban ZIP tidak berlaku"
    assert RULES["PF22"][1] == "Daya aktif pembangkit melebihi kapasitas setelah slack terdistribusi"
    assert RULES["PF17"][1] == "Kontrol mentok di batas, pita tegangan tidak tercapai"
    assert RULES["PF20"][1] == "Daya aktif terjadwal pembangkit melebihi kapasitas"
    assert RULES["PF21"][1] == "Data kontrol tidak lengkap atau tidak berlaku"


def test_opsi_baru_aliran_daya():
    opt = PowerFlowOptions()
    assert opt.enforce_q_limits is True and opt.crosscheck is True and opt.engine is None


def test_hasil_cabang_trafo_tetap_dari_ujung_a_walau_ujung_f_sisi_tap():
    from nusagrid.engine import run_power_flow

    base = run_power_flow(trafo_net(), 2026).branches["trafo:T-1"]
    net = trafo_net()
    net.trafos[0].a, net.trafos[0].b = "b", "a"  # ujung a di sisi rendah: ujung f kasus = b (sisi tap/tinggi)
    flip = run_power_flow(net, 2026).branches["trafo:T-1"]
    assert (flip.a, flip.b) == ("b", "a")
    assert flip.p_from_mw == pytest.approx(base.p_to_mw, abs=1e-6) and flip.q_from_mvar == pytest.approx(base.q_to_mvar, abs=1e-6)
    assert flip.p_to_mw == pytest.approx(base.p_from_mw, abs=1e-6) and flip.p_from_mw < 0  # sisi rendah menerima daya


def test_posisi_tap_kosong_berarti_netral():
    c = build_plan(trafo_net(tap_side="hv", tap_step=1.25, tap_neutral=3), 2026).islands[0].case
    assert c.tap[0] == pytest.approx(1.0, abs=1e-12)
    c = build_plan(trafo_net(tap_side="hv", tap_step=1.25, tap_neutral=3, tap_pos=5), 2026).islands[0].case
    assert c.tap[0] == pytest.approx(1.025, abs=1e-9)


def test_nilai_tipikal_studi_sampai_ke_r_urutan_positif():
    from nusagrid.engine.typical import Typicals

    plan = build_plan(trafo_net(), 2026, typicals=Typicals(trafo_vkr=0.6))
    assert plan.islands[0].case.r[0] == pytest.approx(0.6 / 100 * 100 / 60, abs=1e-9)
    assert any("Vkr tipikal 0,6 %" in a for a in plan.assumptions)
    # aliran daya tak seimbang meneruskan nilai tipikal studinya ke rencana
    from nusagrid.engine import unbalanced as ub

    seen = {}
    orig = ub.build_plan

    def spy(*a, **kw):
        seen.update(kw)
        return orig(*a, **kw)

    ub.build_plan = spy
    try:
        o = ub.UnbalancedOptions(typicals=Typicals(trafo_vkr=0.6))
        ub.run_unbalanced(trafo_net(), 2026, o)
    finally:
        ub.build_plan = orig
    assert seen["typicals"] is o.typicals


def test_load_q_menggantikan_pf():
    net = mini()
    net.loads[0].mw, net.loads[0].pf, net.loads[0].q = 10.0, 0.9, -5.0
    for year, level in ((2026, 1.0), (2030, 0.8)):
        gf = GROW[year] * level
        isl = build_plan(net, year, PowerFlowOptions(level=level)).islands[0]
        assert isl.case.qd[1] == pytest.approx(-5.0 * gf)
        assert isl.load_mvar == pytest.approx(-5.0 * gf)
    # q tidak mensyaratkan faktor daya
    net.loads[0].pf = None
    plan = build_plan(net, 2026)
    assert not plan.blocked and plan.islands[0].case.qd[1] == pytest.approx(-5.0)


def test_growth_model_menggantikan_grow():
    net = mini()
    net.growth = {2026: 1.0, 2030: 1.0, 2035: 1.0}
    plan = build_plan(net, 2035)
    assert plan.growth == 1.0 and plan.islands[0].case.pd[1] == pytest.approx(60.0)
    net.growth = None
    assert build_plan(net, 2035).islands[0].case.pd[1] == pytest.approx(60.0 * GROW[2035])


def test_saluran_r_nol_tidak_memblokir_dan_konvergen():
    from nusagrid.engine import run_power_flow

    net = mini()
    net.lines[0].r = 0.0
    plan = build_plan(net, 2026)
    assert not plan.blocked and not [i for i in plan.issues if i.sev == "alarm"]
    res = run_power_flow(net, 2026, PowerFlowOptions(enforce_q_limits=False))
    assert res.status == "ok" and res.buses
    net.lines[0].r = None
    assert build_plan(net, 2026).blocked


def test_pf16_native_tanpa_batas_q():
    """Mesin native menjalankan batas Q: PF16 hanya menyebut kontrol yang benar-benar tidak dijalankan."""
    net = mini()
    t = net.trafos[0]
    t.oltc, t.tap_min, t.tap_max, t.tap_pos, t.tap_neutral, t.tap_step = True, -9, 9, 0, 0, 1.25
    net.gens[0].slack_w = net.gens[1].slack_w = 1.0
    res = run_power_flow(net, 2026, PowerFlowOptions(distributed_slack=True), engine="native")
    (pf16,) = [i for i in res.issues if i.rule == "PF16"]
    # tahap 2 deret waktu: native juga menjalankan OLTC, jadi PF16 hanya menyebut slack terdistribusi
    assert "batas daya reaktif" not in pf16.det and "OLTC" not in pf16.det and "slack terdistribusi" in pf16.det
    (line,) = [a for a in res.meta["assumptions"] if a.startswith("Kontrol otomatis")]
    assert "batas daya reaktif diberlakukan" in line

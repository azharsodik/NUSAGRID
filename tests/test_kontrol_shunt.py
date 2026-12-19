"""Shunt bertingkat: tingkat aktif tanpa kendali, pengendali tingkat pandapower (DiscreteShuntController), hasil
shunt (`res.shunts`), temuan PF17 dan PF21, reaktor, dan jaring pengaman bila pengendali berayun."""
import math

import pytest

from nusagrid.core.model import Bus, Cap, Gen, Line, Load, Network, load_q
from nusagrid.engine import PowerFlowOptions, pp_net, run_power_flow
from nusagrid.engine.convert import build_plan
from nusagrid.fmt import code, fm

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")
YEAR = 2026


def _net(mw=80.0, mvar=10.0, length=60.0, c=9.0, bus="d", **cap) -> Network:
    """Slack 150 kV -> saluran -> bus beban 150 kV dengan satu shunt bertingkat (bawaan: 6 x 10 Mvar, terkendali
    pada pita 0,98 sampai 1,02 pu, tingkat tercatat 0)."""
    kw = dict(steps=6, step=0, ctrl=True, ctrl_vmin=0.98, ctrl_vmax=1.02)
    kw.update(cap)
    return Network(
        buses=[Bus("s", "GI Sumber", 150, "Slack", 2000), Bus("d", "GI Beban", 150, "PQ", 2000)],
        lines=[Line("L-1", "s", "d", 150, length, "hawk", 0.12, 0.42, 300.0, 2000, 1, c=c)],
        trafos=[],
        gens=[Gen("G-1", "PLTU Sumber", "coal", 500.0, 2000, None, "s")],
        loads=[Load("D-1", "Beban", "d", mw, 0.9)],
        caps=[Cap("K-1", "Shunt GI Beban", bus, mvar, 2000, **kw)],
    )


def _reaktor(**cap) -> Network:
    """Saluran 200 km berbeban ringan: tegangan ujung naik di atas 1 pu tanpa kompensasi."""
    kw = dict(mw=5.0, mvar=-5.0, length=200.0, c=12.0, steps=6, step=0, ctrl_vmin=0.98, ctrl_vmax=1.0)
    kw.update(cap)
    return _net(**kw)


def _opts(**kw):
    return PowerFlowOptions(vm_setpoint=1.0, enforce_q_limits=False, **kw)


def _pp_direct(net: Network, control: bool = True) -> tuple:
    """(tingkat akhir, {id bus: V pu}) dari pandapower langsung dengan DiscreteShuntController."""
    import pandapower as pp
    from pandapower.control import DiscreteShuntController

    pn = pp.create_empty_network(f_hz=net.f_hz, sn_mva=100.0)
    ix = {b.id: pp.create_bus(pn, vn_kv=b.kv) for b in net.buses}
    pp.create_ext_grid(pn, ix["s"], vm_pu=1.0, va_degree=0.0)
    for l in net.lines:
        pp.create_line_from_parameters(
            pn, ix[l.a], ix[l.b], length_km=l.len, r_ohm_per_km=l.r, x_ohm_per_km=l.x, c_nf_per_km=l.c, max_i_ka=1.0,
        )
    gf = net.growth_factor(YEAR)
    for d in net.loads:
        pp.create_load(pn, ix[d.bus], p_mw=d.mw * gf, q_mvar=load_q(d, gf))
    (k,) = net.caps
    si = pp.create_shunt(pn, ix[k.bus], q_mvar=-k.mvar, p_mw=0.0, step=k.step, max_step=k.steps)
    if control:
        DiscreteShuntController(
            pn, si, vm_set_pu=(k.ctrl_vmin + k.ctrl_vmax) / 2, tol=(k.ctrl_vmax - k.ctrl_vmin) / 2,
        )
    with pp_net.quiet():
        pp.runpp(pn, run_control=control, calculate_voltage_angles=True, tolerance_mva=1e-10, init="flat", numba=False)
    return int(pn.shunt.step[si]), {b: float(pn.res_bus.vm_pu[i]) for b, i in ix.items()}


def test_shunt_bertingkat_tanpa_kendali():
    net = _net(steps=4, step=2, ctrl=None)
    plan = build_plan(net, YEAR, _opts())
    case = plan.islands[0].case
    assert case.bs[case.bus_ids.index("d")] == 20.0
    assert plan.islands[0].controls.shunts == []
    res = run_power_flow(net, YEAR, _opts())
    assert res.status == "ok"
    sh = res.shunts["K-1"]
    v = res.buses["d"].vm_pu
    assert (sh.id, sh.bus, sh.step, sh.steps) == ("K-1", "d", 2, 4)
    assert abs(sh.q_mvar - 20.0 * v**2) <= 1e-9
    assert isinstance(sh.step, int) and isinstance(sh.steps, int)


def test_shunt_lama_satu_tingkat_aktif():
    # data lama (tanpa kolom tingkat): mvar penuh, satu tingkat aktif
    net = _net(steps=None, step=None, ctrl=None, ctrl_vmin=None, ctrl_vmax=None)
    case = build_plan(net, YEAR, _opts()).islands[0].case
    assert case.bs[case.bus_ids.index("d")] == 10.0
    res = run_power_flow(net, YEAR, _opts())
    sh = res.shunts["K-1"]
    assert (sh.step, sh.steps) == (1, 1)
    assert abs(sh.q_mvar - 10.0 * res.buses["d"].vm_pu ** 2) <= 1e-9


def test_shunt_terkendali_dicatat_pada_rencana():
    plan = build_plan(_net(), YEAR, _opts())
    (sc,) = plan.islands[0].controls.shunts
    assert sc.cap.id == "K-1" and sc.steps == 6
    assert abs(sc.vset - 1.0) <= 1e-12 and abs(sc.tol - 0.02) <= 1e-12
    assert not [i for i in plan.issues if i.rule == "PF21"]


@needs_pp
@pytest.mark.parametrize("which", ["kapasitor", "reaktor"])
def test_shunt_terkendali_cocok_pandapower_langsung(which):
    net = _net() if which == "kapasitor" else _reaktor()
    step, ref = _pp_direct(net)
    assert step != net.caps[0].step  # pengendali benar-benar mengubah tingkat
    res = run_power_flow(net, YEAR, _opts())
    assert res.status == "ok"
    sh = res.shunts["K-1"]
    assert sh.step == step
    assert max(abs(res.buses[b].vm_pu - v) for b, v in ref.items()) <= 1e-6
    k = net.caps[0]
    assert k.ctrl_vmin < res.buses["d"].vm_pu < k.ctrl_vmax
    assert abs(sh.q_mvar - k.mvar * step * res.buses["d"].vm_pu ** 2) <= 1e-9
    # cek silang dan pascaproses memakai kasus terkendali (tingkat akhir)
    assert res.meta["crosscheck"]["ok"], res.meta["crosscheck"]
    assert not [i for i in res.issues if i.rule in ("PF15", "PF17", "PF21")]
    assert res.islands[0].residual_pu < 1e-7
    assert abs(res.islands[0].balance_error_mw) < 1e-6


@needs_pp
def test_shunt_mentok_pf17():
    # beban berat: semua tingkat kapasitor masuk dan tegangan masih di bawah pita
    res = run_power_flow(_net(mw=120.0, steps=4), YEAR, _opts())
    assert res.status in ("ok", "partial")
    assert res.shunts["K-1"].step == 4
    vd = res.buses["d"].vm_pu
    assert vd < 0.98
    (pf17,) = [i for i in res.issues if i.rule == "PF17"]
    assert pf17.sev == "caution" and pf17.k == "cap" and pf17.id == "K-1"
    text = pf17.msg + " " + pf17.det
    assert "K-1" in text and f"bus {code('d')}" in text
    assert fm(vd, 3) in text and "," in fm(vd, 3)
    assert f"{fm(0.98, 3)} sampai {fm(1.02, 3)} pu" in text
    assert "4 dari 4" in text
    assert res.meta["crosscheck"]["ok"]


@pytest.mark.parametrize(
    "cap, why",
    [
        (dict(ctrl_vmin=None), "v min kendali"),
        (dict(ctrl_vmax=None), "v maks kendali"),
        (dict(ctrl_vmin=1.02, ctrl_vmax=0.98), "pita tegangan"),
        (dict(ctrl_vmin=1.0, ctrl_vmax=1.0), "pita tegangan"),
        (dict(steps=0, step=None), "jumlah tingkat"),
        (dict(step=7), "di luar rentang"),
        (dict(step=-1), "di luar rentang"),
        (dict(step=2.5), "bilangan bulat"),
    ],
)
def test_shunt_pita_tidak_sah_pf21(cap, why):
    net = _net(**cap)
    plan = build_plan(net, YEAR, _opts())
    (pf21,) = [i for i in plan.issues if i.rule == "PF21"]
    assert pf21.sev == "caution" and pf21.k == "cap" and pf21.id == "K-1"
    assert why in pf21.det.lower(), pf21.det
    assert not plan.blocked
    assert plan.islands[0].controls.shunts == []
    # shunt tetap dihitung pada tingkat tercatat, sama dengan hitungan tanpa kontrol
    res = run_power_flow(net, YEAR, _opts())
    ref = run_power_flow(_net(**dict(cap, ctrl=None)), YEAR, _opts())
    assert res.status == "ok" and res.islands[0].status == "solved"
    assert res.shunts["K-1"].step == ref.shunts["K-1"].step
    assert max(abs(res.buses[b].vm_pu - ref.buses[b].vm_pu) for b in ref.buses) <= 1e-12


def test_shunt_di_bus_slack_pf21():
    plan = build_plan(_net(bus="s"), YEAR, _opts())
    (pf21,) = [i for i in plan.issues if i.rule == "PF21"]
    assert pf21.id == "K-1" and "slack" in pf21.det.lower()
    assert plan.islands[0].controls.shunts == []


def test_shunt_control_mati():
    net = _net(step=2)
    res = run_power_flow(net, YEAR, _opts(shunt_control=False))
    assert res.status == "ok"
    assert res.shunts["K-1"].step == 2
    ref = run_power_flow(_net(step=2, ctrl=None), YEAR, _opts())
    assert max(abs(res.buses[b].vm_pu - ref.buses[b].vm_pu) for b in ref.buses) <= 1e-12
    assert res.meta["options"]["shunt_control"] is False
    assert not [i for i in res.issues if i.rule in ("PF17", "PF21")]


def test_reaktor_negatif_menurunkan_tegangan():
    tanpa = run_power_flow(_reaktor(step=0, ctrl=None), YEAR, _opts())
    reaktor = run_power_flow(_reaktor(step=2, ctrl=None), YEAR, _opts())
    assert tanpa.buses["d"].vm_pu > 1.0
    assert reaktor.buses["d"].vm_pu < tanpa.buses["d"].vm_pu
    sh = reaktor.shunts["K-1"]
    assert sh.q_mvar < 0 and abs(sh.q_mvar + 10.0 * reaktor.buses["d"].vm_pu ** 2) <= 1e-9


@needs_pp
def test_reaktor_terkendali_menurunkan_tegangan():
    res = run_power_flow(_reaktor(), YEAR, _opts())
    tanpa = run_power_flow(_reaktor(ctrl=None), YEAR, _opts())
    assert res.shunts["K-1"].step > 0
    assert res.buses["d"].vm_pu < tanpa.buses["d"].vm_pu
    assert 0.98 < res.buses["d"].vm_pu < 1.0


@needs_pp
def test_shunt_berayun_dihitung_ulang_pf21():
    """Pengendali sungguhan yang berayun: satu tingkat reaktor (10 Mvar) menggeser tegangan lebih dari lebar pita
    (0,02 pu), sehingga pandapower melempar ControllerNotConverged. Jaring pengaman menghitung ulang pulau tanpa
    pengendali pada tingkat tercatat."""
    net = _reaktor(mvar=-10.0, steps=4, step=1)
    assert len(build_plan(net, YEAR, _opts()).islands[0].controls.shunts) == 1  # konverter menerima pita ini
    res = run_power_flow(net, YEAR, _opts())
    ref = run_power_flow(_reaktor(mvar=-10.0, steps=4, step=1, ctrl=None), YEAR, _opts())
    assert res.status == "ok" and res.islands[0].status == "solved"
    assert not [i for i in res.issues if i.rule == "PF07"]
    pf21 = [i for i in res.issues if i.rule == "PF21"]
    assert len(pf21) == 1 and pf21[0].id == "K-1" and pf21[0].k == "cap"
    assert "tidak mencapai keadaan tetap" in pf21[0].det
    assert res.shunts["K-1"].step == 1
    assert max(abs(res.buses[b].vm_pu - ref.buses[b].vm_pu) for b in ref.buses) <= 1e-12
    assert res.meta["crosscheck"]["ok"]
    log = " ".join(res.islands[0].solver_log)
    assert "ControllerNotConverged" in log and "dihitung ulang tanpa pengendali" in log


@needs_pp
def test_shunt_dan_oltc_berayun_keduanya_pf21():
    """Bila pulau dihitung ulang tanpa pengendali, OLTC dan shunt terkendali sama-sama dilaporkan PF21."""
    from nusagrid.core.model import Trafo

    net = _reaktor(mvar=-10.0, steps=4, step=1)
    net.buses.append(Bus("e", "GD Beban", 20, "PQ", 2000))
    net.trafos.append(
        Trafo(
            "T-1", "Trafo GI", "d", "e", 60.0, 12.0, 2000, vkr=0.4, kv_hv=150.0, kv_lv=20.0, tap_side="hv", tap_pos=0.0,
            tap_neutral=0.0, tap_min=-9.0, tap_max=9.0, tap_step=1.25, oltc=True, ctrl_vmin=0.985, ctrl_vmax=1.015,
        )
    )
    res = run_power_flow(net, YEAR, _opts())
    assert res.islands[0].status == "solved"
    assert sorted((i.k, i.id) for i in res.issues if i.rule == "PF21") == [("cap", "K-1"), ("trafo", "T-1")]
    assert res.shunts["K-1"].step == 1 and res.branches["trafo:T-1"].tap_pos == 0.0
    assert res.meta["crosscheck"]["ok"]
    # baris asumsi menyebut kontrol yang benar-benar berjalan, bukan yang direncanakan
    (line,) = [a for a in res.meta["assumptions"] if a.startswith("Kontrol otomatis")]
    assert "OLTC dijalankan pada 0 trafo (1 dilewati, lihat PF21)" in line
    assert "kendali tingkat shunt dijalankan pada 0 shunt (1 dilewati, lihat PF21)" in line


def test_hasil_shunt_model_contoh():
    from nusagrid.core.sample import init_model

    net = init_model()
    res = run_power_flow(net, YEAR)
    caps = [c for c in net.caps if c.cod <= YEAR]
    assert set(res.shunts) == {c.id for c in caps if c.bus in res.buses}
    for c in caps:
        if c.id in res.shunts:
            sh = res.shunts[c.id]
            assert abs(sh.q_mvar - c.mvar * res.buses[c.bus].vm_pu ** 2) <= 1e-9

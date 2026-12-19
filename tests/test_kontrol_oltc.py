"""OLTC: pengendali tap pandapower (DiscreteTapControl), keadaan kontrol akhir, cek silang atas kasus terkendali,
temuan PF17 dan PF21, terjemahan kegagalan pengendali, dan hasil model lama yang tidak berubah."""
from pathlib import Path

import pytest

from nusagrid.core.model import Bus, Gen, Line, Load, Network, Trafo, load_q
from nusagrid.engine import PowerFlowOptions, pp_net, run_power_flow
from nusagrid.engine.convert import build_plan
from nusagrid.fmt import code, fm

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")
YEAR = 2026
VMIN, VMAX = 0.985, 1.015  # pita tiga langkah tap (paling sedikit dua)


def _net(mw=40.0, tap_side="hv", **tr) -> Network:
    """Slack 150 kV -> saluran 60 km -> trafo 150/20 kV OLTC (tap -9..9, langkah 1,25 %) -> beban 20 kV."""
    kw = dict(
        vkr=0.4, kv_hv=150.0, kv_lv=20.0, tap_side=tap_side, tap_pos=0.0, tap_neutral=0.0, tap_min=-9.0, tap_max=9.0,
        tap_step=1.25, oltc=True, ctrl_vmin=VMIN, ctrl_vmax=VMAX,
    )
    kw.update(tr)
    return Network(
        buses=[Bus("s", "GI Sumber", 150, "Slack", 2000), Bus("m", "GI Tengah", 150, "PQ", 2000), Bus("d", "GD Beban", 20, "PQ", 2000)],
        lines=[Line("L-1", "s", "m", 150, 60.0, "hawk", 0.12, 0.42, 300.0, 2000, 1, c=9.0)],
        trafos=[Trafo("T-1", "Trafo GI", "m", "d", 60.0, 12.0, 2000, **kw)],
        gens=[Gen("G-1", "PLTU Sumber", "coal", 500.0, 2000, None, "s")],
        loads=[Load("D-1", "Beban 20 kV", "d", mw, 0.9)],
    )


def _opts(**kw):
    return PowerFlowOptions(vm_setpoint=1.0, enforce_q_limits=False, **kw)


def _pp_direct(net: Network) -> tuple:
    """(tap akhir, {id bus: V pu}) dari pandapower langsung dengan DiscreteTapControl pada sisi tegangan rendah."""
    import pandapower as pp
    from pandapower.control import DiscreteTapControl

    pn = pp.create_empty_network(f_hz=net.f_hz, sn_mva=100.0)
    ix = {b.id: pp.create_bus(pn, vn_kv=b.kv) for b in net.buses}
    pp.create_ext_grid(pn, ix["s"], vm_pu=1.0, va_degree=0.0)
    for l in net.lines:
        pp.create_line_from_parameters(
            pn, ix[l.a], ix[l.b], length_km=l.len, r_ohm_per_km=l.r, x_ohm_per_km=l.x, c_nf_per_km=l.c, max_i_ka=1.0,
        )
    (t,) = net.trafos
    ti = pp.create_transformer_from_parameters(
        pn, ix[t.a], ix[t.b], sn_mva=t.mva, vn_hv_kv=t.kv_hv, vn_lv_kv=t.kv_lv, vkr_percent=t.vkr, vk_percent=t.vk,
        pfe_kw=0.0, i0_percent=0.0, tap_side=t.tap_side, tap_neutral=t.tap_neutral, tap_min=t.tap_min, tap_max=t.tap_max,
        tap_step_percent=t.tap_step, tap_pos=t.tap_pos, tap_changer_type="Ratio",
    )
    gf = net.growth_factor(YEAR)
    for d in net.loads:
        pp.create_load(pn, ix[d.bus], p_mw=d.mw * gf, q_mvar=load_q(d, gf))
    DiscreteTapControl(pn, ti, t.ctrl_vmin, t.ctrl_vmax, side="lv")
    with pp_net.quiet():
        pp.runpp(pn, run_control=True, trafo_model="pi", calculate_voltage_angles=True, tolerance_mva=1e-10, init="flat", numba=False)
    return float(pn.trafo.tap_pos[ti]), {b: float(pn.res_bus.vm_pu[i]) for b, i in ix.items()}


@needs_pp
@pytest.mark.parametrize("tap_side", ["hv", "lv"])
def test_oltc_cocok_pandapower_langsung(tap_side):
    net = _net(tap_side=tap_side)
    tap, ref = _pp_direct(net)
    res = run_power_flow(net, YEAR, _opts())
    assert res.status == "ok"
    assert tap != 0.0  # pengendali benar-benar menggeser tap
    assert res.branches["trafo:T-1"].tap_pos == tap
    assert max(abs(res.buses[b].vm_pu - v) for b, v in ref.items()) <= 1e-6
    assert VMIN < res.buses["d"].vm_pu < VMAX


@needs_pp
def test_oltc_cek_silang_atas_kasus_terkendali():
    res = run_power_flow(_net(), YEAR, _opts())
    assert res.branches["trafo:T-1"].tap_pos != 0.0
    cc = res.meta["crosscheck"]
    assert cc["ok"], cc
    assert not [i for i in res.issues if i.rule in ("PF15", "PF17")]
    for isl in res.islands:
        assert abs(isl.balance_error_mw) < 1e-6
        # galat tegangan pandapower terhadap persamaan NUSAGRID atas kasus terkendali (tap akhir) kecil
        assert isl.residual_pu < 1e-7
    assert res.meta["options"]["tap_control"] is True
    assert res.meta["options"]["shunt_control"] is True
    assert res.meta["options"]["distributed_slack"] is False


@needs_pp
def test_oltc_mentok_pf17():
    # tap di sisi rendah: menaikkan tap menaikkan tegangan sisi rendah, jadi beban berat mendorong tap ke tap_max
    res = run_power_flow(_net(mw=60.0, tap_side="lv"), YEAR, _opts())
    assert res.status in ("ok", "partial")
    assert res.branches["trafo:T-1"].tap_pos == 9.0
    vd = res.buses["d"].vm_pu
    assert vd < VMIN
    (pf17,) = [i for i in res.issues if i.rule == "PF17"]
    assert pf17.sev == "caution" and pf17.k == "trafo" and pf17.id == "T-1"
    text = pf17.msg + " " + pf17.det
    assert "T-1" in text and f"bus kendali {code('d')}" in text
    assert f"{vd:.3f}".replace(".", ",") in text
    assert res.meta["crosscheck"]["ok"]


def test_oltc_data_tidak_lengkap_pf21():
    net = _net(tap_max=None, tap_pos=2.0)
    plan = build_plan(net, YEAR, _opts())
    (pf21,) = [i for i in plan.issues if i.rule == "PF21"]
    assert pf21.sev == "caution" and pf21.k == "trafo" and pf21.id == "T-1"
    assert not plan.blocked
    assert plan.islands[0].controls.taps == []
    res = run_power_flow(net, YEAR, _opts())
    assert res.status == "ok"
    assert res.branches["trafo:T-1"].tap_pos == 2.0


@pytest.mark.parametrize(
    "tr",
    [dict(ctrl_vmin=1.02, ctrl_vmax=1.0), dict(ctrl_vmin=None), dict(tap_min=5.0, tap_max=-5.0), dict(tap_step=None)],
)
def test_oltc_data_lain_tidak_lengkap_pf21(tr):
    plan = build_plan(_net(**tr), YEAR, _opts())
    assert [i.id for i in plan.issues if i.rule == "PF21"] == ["T-1"]
    assert plan.islands[0].controls.taps == []


@pytest.mark.parametrize(
    "tr, why",
    [
        # pita lebih sempit dari dua langkah tap (2 x 1,25 % = 0,025 pu): tap pandapower dapat berayun tanpa henti
        (dict(ctrl_vmin=0.999, ctrl_vmax=1.001), "harus paling sedikit dua langkah tap"),
        # regresi peninjau: OLTC sisi tinggi dengan pita tepat satu langkah dulu berayun (PF07) pada 30 MW
        (dict(tap_pos=-9.0, ctrl_vmin=0.992, ctrl_vmax=1.0045, mw=30.0), "harus paling sedikit dua langkah tap"),
        # posisi pecahan dekat batas pada beban berat: pandapower melangkah ke 9,5 dan tidak pernah tepat di tap_max
        (dict(tap_pos=8.5, tap_side="lv", mw=60.0), "posisi tap harus bilangan bulat"),
        (dict(tap_pos=12.0), f"posisi tap 12 di luar rentang {fm(-9, 0)} sampai 9"),
        (dict(tap_max=9.5), "tap maks harus bilangan bulat"),
    ],
)
def test_oltc_tidak_dapat_konvergen_dilewati_pf21(tr, why):
    tr = dict(tr)
    mw = tr.pop("mw", 40.0)
    plan = build_plan(_net(mw=mw, **tr), YEAR, _opts())
    (pf21,) = [i for i in plan.issues if i.rule == "PF21"]
    assert pf21.id == "T-1" and why in pf21.det.lower(), pf21.det
    assert plan.islands[0].controls.taps == []
    # pulau tetap dihitung pada tap tercatat, sama dengan hitungan tanpa kontrol
    res = run_power_flow(_net(mw=mw, **tr), YEAR, _opts())
    ref = run_power_flow(_net(mw=mw, **dict(tr, oltc=None)), YEAR, _opts())
    assert res.status == "ok" and res.islands[0].status == "solved"
    assert not [i for i in res.issues if i.rule == "PF07"]
    assert res.branches["trafo:T-1"].tap_pos == tr.get("tap_pos", 0.0)
    assert max(abs(res.buses[b].vm_pu - ref.buses[b].vm_pu) for b in ref.buses) <= 1e-12


def test_oltc_pita_dua_langkah_diterima():
    plan = build_plan(_net(ctrl_vmin=0.99, ctrl_vmax=1.015), YEAR, _opts())
    assert not [i for i in plan.issues if i.rule == "PF21"]
    assert len(plan.islands[0].controls.taps) == 1


def test_oltc_pita_satu_setengah_langkah_pf21():
    plan = build_plan(_net(ctrl_vmin=0.99, ctrl_vmax=1.00875), YEAR, _opts())
    (pf21,) = [i for i in plan.issues if i.rule == "PF21"]
    assert "paling sedikit dua langkah tap" in pf21.det
    assert plan.islands[0].controls.taps == []


@needs_pp
def test_pengendali_berayun_gagal_diterjemahkan(monkeypatch):
    """Kegagalan pengendali sungguhan (bukan monkeypatch runpp): OLTC berpita sempit dipasang langsung pada rencana,
    melewati pemeriksaan konverter. Jaring pengaman menghitung ulang pulau tanpa pengendali pada tap tercatat:
    pulau terhitung, PF21 (bukan PF07), tegangan sama dengan hitungan tanpa kontrol, pesan asli di log."""
    from nusagrid.engine import manager
    from nusagrid.engine.convert import TapCtrl

    def plan_sempit(net, year, opt, **kw):
        plan = build_plan(net, year, opt, **kw)
        isl = plan.islands[0]
        k = next(i for i, (kind, _) in enumerate(isl.branches) if kind == "trafo")
        isl.controls.taps.append(TapCtrl(k, net.trafos[0], "lv", 0.999, 1.001))
        return plan

    net = _net(ctrl_vmin=0.999, ctrl_vmax=1.001, tap_pos=2.0)
    monkeypatch.setattr(manager, "build_plan", plan_sempit)
    res = run_power_flow(net, YEAR, _opts())
    monkeypatch.undo()
    ref = run_power_flow(_net(oltc=None, tap_pos=2.0), YEAR, _opts())
    assert res.status == "ok" and res.islands[0].status == "solved"
    assert not [i for i in res.issues if i.rule == "PF07"]
    pf21 = [i for i in res.issues if i.rule == "PF21" and "tidak mencapai keadaan tetap" in i.det]
    assert len(pf21) == 1 and pf21[0].id == "T-1" and pf21[0].k == "trafo"
    assert res.branches["trafo:T-1"].tap_pos == 2.0
    assert max(abs(res.buses[b].vm_pu - ref.buses[b].vm_pu) for b in ref.buses) <= 1e-12
    assert res.meta["crosscheck"]["ok"]
    log = " ".join(res.islands[0].solver_log)
    assert "ControllerNotConverged" in log and "dihitung ulang tanpa pengendali" in log


def test_oltc_bus_kendali_bukan_ujung_pf21():
    plan = build_plan(_net(ctrl_bus="s"), YEAR, _opts())
    (pf21,) = [i for i in plan.issues if i.rule == "PF21"]
    assert pf21.id == "T-1" and f"Bus kendali {code('s')} bukan ujung trafo" in pf21.det
    assert plan.islands[0].controls.taps == []


def test_oltc_bus_kendali_dipetakan_ke_sisi():
    for ctrl, side in ((None, "lv"), ("d", "lv"), ("m", "hv")):
        plan = build_plan(_net(ctrl_bus=ctrl), YEAR, _opts())
        (tc,) = plan.islands[0].controls.taps
        assert (tc.side, tc.vmin, tc.vmax, tc.trafo.id) == (side, VMIN, VMAX, "T-1")
        assert plan.islands[0].branches[tc.k][1].id == "T-1"
        assert not [i for i in plan.issues if i.rule == "PF21"]


def test_tap_control_mati_tap_tetap():
    net = _net(tap_pos=3.0)
    res = run_power_flow(net, YEAR, _opts(tap_control=False))
    assert res.status == "ok"
    assert res.branches["trafo:T-1"].tap_pos == 3.0
    ref = run_power_flow(_net(tap_pos=3.0, oltc=None), YEAR, _opts())
    assert max(abs(res.buses[b].vm_pu - ref.buses[b].vm_pu) for b in ref.buses) <= 1e-12
    assert res.meta["options"]["tap_control"] is False


@needs_pp
def test_pengendali_gagal_diterjemahkan(monkeypatch):
    import pandapower
    from pandapower.auxiliary import ControllerNotConverged

    def gagal(*a, **kw):
        raise ControllerNotConverged("Maximum number of iterations per controller is reached")

    monkeypatch.setattr(pandapower, "runpp", gagal)
    res = run_power_flow(_net(), YEAR, _opts())
    assert res.status == "partial"
    (pf07,) = [i for i in res.issues if i.rule == "PF07"]
    assert "Pandapower tidak konvergen" in pf07.det
    assert "Maximum number" not in pf07.det
    log = " ".join(res.islands[0].solver_log)
    assert "ControllerNotConverged" in log and "Maximum number of iterations per controller" in log


# Tegangan (V pu, sudut derajat) sebelum tahap 3 Task 4, mesin bawaan, varian 2026.
_SAMPLE = {
    "pnk": (1.01, 0.0),
    "sgk": (1.0100000000000005, 11.36975985010592),
    "sg2": (1.0090516347523946, 12.11930246224562),
    "smb": (0.952399699279887, 8.485450360919945),
    "ses": (1.0100000000000002, 13.941940194396048),
    "se1": (1.0140887094476285, 10.818207762114001),
    "sgg": (1.0100000000000002, -6.578030743647244),
    "stg": (0.903780699378941, -14.7622201927032),
    "ktp": (1.01, 0.0),
    "ptb": (1.01, 0.0),
}
_CASE14 = {
    "case14-1": (1.06, 0.0),
    "case14-2": (1.045, -4.982589141975021),
    "case14-3": (1.0100000000000002, -12.725099938267942),
    "case14-4": (1.0176708536917651, -10.312901092331588),
    "case14-5": (1.019513859819061, -8.773853898295357),
    "case14-6": (1.0699999999999996, -14.220946463702102),
    "case14-7": (1.0615195324909394, -13.359627365346311),
    "case14-8": (1.0900000000000003, -13.359627365346316),
    "case14-9": (1.0559317206369716, -14.938521295229053),
    "case14-10": (1.0509846249998473, -15.097288463071036),
    "case14-11": (1.0569065185403652, -14.79062203132161),
    "case14-12": (1.0551885631971039, -15.07558452042434),
    "case14-13": (1.050381713628595, -15.156276336221994),
    "case14-14": (1.0355299458535658, -16.033644529205546),
}


@pytest.mark.parametrize("which", ["contoh", "case14"])
@pytest.mark.parametrize("controls", [True, False])
def test_tanpa_kontrol_hasil_sama_dengan_tahap_2(which, controls):
    from nusagrid.core.import_mpc import import_matpower
    from nusagrid.core.sample import init_model

    path = Path(__file__).parent / "data" / "matpower" / "case14.m"
    net, ref = (init_model(), _SAMPLE) if which == "contoh" else (import_matpower(str(path)).net, _CASE14)
    opt = PowerFlowOptions() if controls else PowerFlowOptions(tap_control=False, shunt_control=False, distributed_slack=False)
    res = run_power_flow(net, YEAR, opt)
    assert set(res.buses) == set(ref)
    for b, (vm, va) in ref.items():
        assert abs(res.buses[b].vm_pu - vm) <= 1e-12, b
        assert abs(res.buses[b].va_deg - va) <= 1e-12, b
    if res.meta["crosscheck"] is not None:
        assert res.meta["crosscheck"]["ok"]
    assert not [i for i in res.issues if i.rule in ("PF17", "PF21")]

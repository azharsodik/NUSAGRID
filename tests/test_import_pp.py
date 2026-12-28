"""Impor jaringan pandapower (.json): pemetaan elemen, peringatan impor, dan kecocokan hasil aliran daya NUSAGRID
dengan `runpp` pandapower pada jaringan asli."""
import copy
import math

import pytest

from nusagrid.core.constants import VARIANTS
from nusagrid.engine import PowerFlowOptions, pp_net, run_power_flow
from nusagrid.engine.import_pp import PpImportError, import_pandapower, pp_to_network

needs_pp = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")
NO_PP = "Impor jaringan pandapower memerlukan pandapower. Pasang dengan: pip install pandapower"


def _save(ppnet, tmp_path, name="jaringan"):
    import pandapower as pp

    path = tmp_path / f"{name}.json"
    pp.to_json(ppnet, str(path))
    return str(path)


def _oracle(ppnet):
    """{indeks bus: (V pu, sudut relatif bus slack)} dari runpp pada salinan jaringan.

    NUSAGRID memodelkan trafo dengan model pi (sama dengan `trafo_model="pi"` pandapower); runpp bawaan memakai
    model T, yang hanya berbeda bila trafo punya magnetisasi (i0 atau pfe tidak nol)."""
    import pandapower as pp

    pn = copy.deepcopy(ppnet)
    with pp_net.quiet():
        pp.runpp(pn, enforce_q_lims=False, trafo_model="pi", tolerance_mva=1e-10, init="flat", numba=False)
    slack = int(pn.ext_grid.bus.iloc[0])
    va0 = pn.res_bus.va_degree[slack]
    return {int(i): (r.vm_pu, r.va_degree - va0) for i, r in pn.res_bus.iterrows() if math.isfinite(r.vm_pu)}, slack


def _compare(ppnet, net, rep=None):
    """(hasil, |dV| maks, |dθ| maks) NUSAGRID terhadap runpp. rep: indeks bus -> indeks bus wakil (bus digabung)."""
    ref, slack = _oracle(ppnet)
    rep = rep or {}
    res = run_power_flow(net, 2026, PowerFlowOptions(enforce_q_limits=False, level=1.0))
    at = lambda i: res.buses[f"B{rep.get(i, i)}"]  # noqa: E731
    va0 = at(slack).va_deg
    dv = max(abs(at(i).vm_pu - vm) for i, (vm, _) in ref.items())
    da = max(abs(at(i).va_deg - va0 - va) for i, (_, va) in ref.items())
    return res, dv, da


def _texts(res):
    return [i.msg for i in res.warnings]


def _check_bundled(name, tmp_path):
    import pandapower.networks as pn

    ppnet = getattr(pn, name)()
    res = import_pandapower(_save(ppnet, tmp_path, name))
    assert res.ok and not res.errors, res.errors
    net = res.net
    assert len(net.buses) == len(ppnet.bus)
    assert len(net.lines) == len(ppnet.line)
    assert len(net.trafos) == len(ppnet.trafo)
    assert len(net.gens) == len(ppnet.gen) + len(ppnet.ext_grid)
    assert net.f_hz == ppnet.f_hz
    assert net.growth == {y: 1.0 for y, _ in VARIANTS}
    assert all(b.cod == 2026 for b in net.buses) and all(g.ret is None for g in net.gens)
    out, dv, da = _compare(ppnet, net)
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)
    assert not [i for i in out.issues if i.rule in ("PF07", "PF15")]
    assert out.meta["crosscheck"]["ok"]
    return res


@needs_pp
def test_case14_bawaan_cocok_runpp(tmp_path):
    _check_bundled("case14", tmp_path)


@needs_pp
def test_case118_bawaan_cocok_runpp(tmp_path):
    res = _check_bundled("case118", tmp_path)
    assert any("30" in m and "sudut" in m for m in _texts(res))  # ext_grid va_degree 30
    assert any("i0 negatif" in m for m in _texts(res))


def _mini(with_t3w=True):
    """Jaringan kecil dengan semua jenis elemen yang dipetakan, ditambah elemen yang dilewati."""
    import pandapower as pp

    n = pp.create_empty_network(f_hz=50.0)
    b = [pp.create_bus(n, vn_kv=110.0, name=f"GI {i}", geodata=(106.8 + i / 10, -6.2)) for i in range(8)]
    b20 = pp.create_bus(n, vn_kv=20.0, name="GI 20 kV")
    pp.create_ext_grid(n, b[0], vm_pu=1.02, va_degree=0.0, max_p_mw=500.0)
    pp.create_gen(n, b[3], p_mw=30.0, vm_pu=1.01, min_q_mvar=-50.0, max_q_mvar=50.0, max_p_mw=60.0)
    pp.create_sgen(n, b[5], p_mw=10.0, q_mvar=2.0)
    pp.create_load(n, b[2], p_mw=40.0, q_mvar=12.0)
    pp.create_load(n, b[4], p_mw=25.0, q_mvar=-3.0, scaling=0.8)
    pp.create_load(n, b[7], p_mw=15.0, q_mvar=5.0)  # bus 7 hanya terhubung lewat switch bus-bus
    pp.create_load(n, b20, p_mw=20.0, q_mvar=6.0)
    pp.create_shunt(n, b[4], q_mvar=-5.0, step=2)
    kw = dict(r_ohm_per_km=0.12, x_ohm_per_km=0.4, c_nf_per_km=9.0, max_i_ka=0.6)
    pp.create_line_from_parameters(n, b[0], b[1], length_km=12.0, parallel=2, **kw)
    pp.create_line_from_parameters(n, b[1], b[2], length_km=20.0, **kw)
    pp.create_line_from_parameters(n, b[2], b[3], length_km=15.0, **kw)
    pp.create_line_from_parameters(n, b[3], b[4], length_km=10.0, **kw)
    pp.create_line_from_parameters(n, b[4], b[5], length_km=8.0, **kw)
    pp.create_line_from_parameters(n, b[1], b[6], length_km=18.0, **kw)
    off = pp.create_line_from_parameters(n, b[2], b[4], length_km=9.0, in_service=False, **kw)
    # saluran dengan switch terbuka tanpa pengisian: ujung yang tetap terhubung tidak menarik arus
    sw_line = pp.create_line_from_parameters(n, b[0], b[5], length_km=30.0, r_ohm_per_km=0.1, x_ohm_per_km=0.4,
                                             c_nf_per_km=0.0, max_i_ka=0.6)
    pp.create_switch(n, b[5], sw_line, et="l", closed=False)
    pp.create_switch(n, b[6], b[7], et="b", closed=True)
    pp.create_transformer_from_parameters(
        n, b[1], b20, sn_mva=40.0, vn_hv_kv=110.0, vn_lv_kv=20.0, vkr_percent=0.4, vk_percent=11.0,
        pfe_kw=25.0, i0_percent=0.08, shift_degree=0.0, tap_side="hv", tap_neutral=0, tap_min=-9, tap_max=9,
        tap_pos=2, tap_step_percent=1.25, tap_changer_type="Ratio")
    pp.create_transformer_from_parameters(
        n, b[3], b20, sn_mva=20.0, vn_hv_kv=110.0, vn_lv_kv=20.0, vkr_percent=0.5, vk_percent=10.0,
        pfe_kw=0.0, i0_percent=0.0, shift_degree=0.0, tap_side="lv", tap_neutral=0, tap_pos=-1,
        tap_step_percent=2.5, tap_changer_type="Ratio", parallel=2)
    if with_t3w:
        b_mv = pp.create_bus(n, vn_kv=20.0)
        b_lv = pp.create_bus(n, vn_kv=10.0)
        pp.create_transformer3w_from_parameters(
            n, b[0], b_mv, b_lv, vn_hv_kv=110, vn_mv_kv=20, vn_lv_kv=10, sn_hv_mva=30, sn_mv_mva=20, sn_lv_mva=10,
            vk_hv_percent=10, vk_mv_percent=10, vk_lv_percent=10, vkr_hv_percent=0.3, vkr_mv_percent=0.3,
            vkr_lv_percent=0.3, pfe_kw=0, i0_percent=0)
    return n, off


@needs_pp
def test_jaringan_kecil_lengkap(tmp_path):
    ppnet, off = _mini()
    res = import_pandapower(_save(ppnet, tmp_path))
    assert res.ok and not res.errors, res.errors
    net = res.net
    ids = {b.id for b in net.buses}
    assert {"B6", "B7"} <= ids  # bus tidak digabung: switch bus-bus menjadi saklar
    assert [(s.a, s.b, s.et, s.closed) for s in net.switches] == [("B5", "L7", "bc", False), ("B6", "B7", "bb", True)]
    bm = net.bus_map()
    assert bm["B0"].tp == "Slack" and bm["B3"].tp == "PV" and bm["B5"].tp == "PQ"
    assert (bm["B0"].lon, bm["B0"].lat) == pytest.approx((106.8, -6.2))
    assert bm["B0"].nm == "GI 0"
    assert f"L{off}" not in {l.id for l in net.lines}
    assert "L7" in {l.id for l in net.lines}  # saluran dengan switch terbuka diimpor beserta saklarnya
    l0 = next(l for l in net.lines if l.id == "L0")
    assert (l0.len, l0.r, l0.x, l0.c, l0.ckt) == (12.0, 0.12, 0.4, 9.0, 2)
    assert l0.rate == pytest.approx(math.sqrt(3) * 110.0 * 0.6, rel=1e-12)  # rating per sirkuit
    grid = next(g for g in net.gens if g.tp == "import")
    assert (grid.bus, grid.mw, grid.vset) == ("B0", 500.0, 1.02)
    g = next(g for g in net.gens if g.tp == "other")
    assert (g.bus, g.mw, g.p, g.vset, g.qmin, g.qmax) == ("B3", 60.0, 30.0, 1.01, -50.0, 50.0)
    sg = next(d for d in net.loads if d.bus == "B5")
    assert (sg.mw, sg.q) == (-10.0, -2.0)
    d4 = next(d for d in net.loads if d.bus == "B4")
    assert (d4.mw, d4.q) == pytest.approx((20.0, -2.4))
    assert next(d for d in net.loads if d.id == "D2").bus == "B7"  # beban tetap di busnya sendiri
    (cap,) = net.caps
    assert (cap.bus, cap.mvar) == ("B4", 10.0)
    t0, t1 = net.trafos
    assert (t0.a, t0.b, t0.mva, t0.vk, t0.vkr, t0.pfe, t0.i0) == ("B1", "B8", 40.0, 11.0, 0.4, 25.0, 0.08)
    assert (t0.tap_side, t0.tap_pos, t0.tap_neutral, t0.tap_step, t0.tap_min, t0.tap_max) == ("hv", 2, 0, 1.25, -9, 9)
    assert (t1.mva, t1.tap_side, t1.tap_pos, t1.tap_step) == (40.0, "lv", -1, 2.5)  # parallel 2 = satu trafo 2 x MVA

    (t3,) = net.trafo3s
    assert (t3.hv, t3.mv, t3.lv) == ("B0", "B9", "B10")

    msgs = _texts(res)
    assert not any("trafo3w tidak didukung" in m for m in msgs)
    assert any("sgen" in m and "beban negatif" in m for m in msgs)
    assert any(f"Saluran {off}" in m and "tidak aktif" in m for m in msgs)
    assert any("switch terbuka" in m for m in msgs)
    assert any("model trafo pi" in m for m in msgs)

    out, dv, da = _compare(ppnet, net)
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)
    assert out.meta["crosscheck"]["ok"]
    assert out.merged == {"B7": "B6"}


@needs_pp
def test_tap_sudut_dan_geser_fasa_cocok_runpp(tmp_path):
    """Tap dengan langkah sudut dan pengubah fasa ideal diubah menjadi rasio dan geser fasa setara."""
    import pandapower as pp

    n = pp.create_empty_network()
    b = [pp.create_bus(n, vn_kv=kv) for kv in (110.0, 110.0, 20.0, 20.0)]
    pp.create_ext_grid(n, b[0], vm_pu=1.0, va_degree=12.0)
    pp.create_line_from_parameters(n, b[0], b[1], 10.0, 0.1, 0.4, 10.0, 0.5)
    pp.create_transformer_from_parameters(
        n, b[0], b[2], sn_mva=30.0, vn_hv_kv=110.0, vn_lv_kv=20.0, vkr_percent=0.4, vk_percent=10.0, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=30.0, tap_side="lv", tap_neutral=0, tap_pos=3, tap_step_percent=1.5,
        tap_step_degree=5.0, tap_changer_type="Ratio")
    pp.create_transformer_from_parameters(
        n, b[1], b[3], sn_mva=30.0, vn_hv_kv=110.0, vn_lv_kv=20.0, vkr_percent=0.4, vk_percent=10.0, pfe_kw=0.0,
        i0_percent=0.0, shift_degree=0.0, tap_side="hv", tap_neutral=0, tap_pos=-2, tap_step_degree=2.0,
        tap_changer_type="Ideal")
    pp.create_line_from_parameters(n, b[2], b[3], 5.0, 0.2, 0.3, 0.0, 0.4)
    pp.create_load(n, b[2], p_mw=12.0, q_mvar=4.0)
    pp.create_load(n, b[3], p_mw=8.0, q_mvar=2.0)
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors
    msgs = _texts(res)
    assert sum("langkah sudut" in m or "pengubah fasa ideal" in m.lower() for m in msgs) == 2
    assert any("12" in m and "sudut" in m for m in msgs)  # sudut acuan jaringan luar
    _, dv, da = _compare(n, res.net)
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)


@needs_pp
def test_berkas_rusak_gagal_tanpa_traceback(tmp_path):
    bad = tmp_path / "rusak.json"
    bad.write_text("{ bukan json", encoding="utf-8")
    res = import_pandapower(str(bad))
    assert not res.ok and res.errors
    missing = import_pandapower(str(tmp_path / "tidak_ada.json"))
    assert not missing.ok and missing.errors


def _two_bus():
    import pandapower as pp

    n = pp.create_empty_network()
    b0, b1 = pp.create_bus(n, 20.0), pp.create_bus(n, 20.0)
    pp.create_ext_grid(n, b0)
    pp.create_line_from_parameters(n, b0, b1, 1.0, 0.1, 0.3, 0.0, 0.4)
    pp.create_load(n, b1, 5.0, 1.0)
    return n


@needs_pp
def test_jaringan_tanpa_bus_aktif_gagal_jelas(tmp_path):
    import pandapower as pp

    res = import_pandapower(_save(pp.create_empty_network(), tmp_path, "kosong"))
    assert not res.ok and [i.msg for i in res.errors] == ["Jaringan pandapower tidak memiliki bus aktif."]
    n = _two_bus()
    n.bus["in_service"] = False
    res = import_pandapower(_save(n, tmp_path, "mati"))
    assert not res.ok and [i.msg for i in res.errors] == ["Jaringan pandapower tidak memiliki bus aktif."]
    assert any("Bus 0 tidak aktif" in m for m in _texts(res))


BAD_VALUES = [
    ("load", "scaling", float("nan"), "scaling"),  # to_json menyimpan inf sebagai null: terbaca NaN
    ("line", "parallel", 0, "paralel"),
    ("line", "df", 0.0, "derating"),
    ("ext_grid", "va_degree", float("nan"), "va_degree"),
]


@needs_pp
@pytest.mark.parametrize("table, col, value, word", BAD_VALUES)
def test_nilai_tidak_sah_gagal_jelas(tmp_path, table, col, value, word):
    n = _two_bus()
    n[table].loc[0, col] = value
    res = import_pandapower(_save(n, tmp_path))
    assert not res.ok and len(res.errors) == 1 and word in res.errors[0].msg, res.issues


@needs_pp
@pytest.mark.parametrize("table, col", [("load", "scaling"), ("ext_grid", "va_degree"), ("line", "df")])
def test_nilai_tak_berhingga_ditolak(table, col):
    """Nilai ±inf (mis. dari jaringan di memori atau JSON tulisan tangan) ditolak, tidak diganti nilai bawaan."""
    n = _two_bus()
    n[table].loc[0, col] = float("inf")
    with pytest.raises(PpImportError, match=col):
        pp_to_network(n)


@needs_pp
def test_dua_jaringan_luar_satu_bus_diperingatkan(tmp_path):
    import pandapower as pp

    n = _two_bus()
    b2 = pp.create_bus(n, 20.0)
    pp.create_ext_grid(n, b2, vm_pu=1.03)
    pp.create_switch(n, 0, b2, et="b")
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and {g.vset for g in res.net.gens} == {1.0}
    assert any("1,03 pu jaringan luar 1 diganti 1 pu" in m for m in _texts(res))


@needs_pp
def test_scaling_nol_adalah_data(tmp_path):
    n = _two_bus()
    n.load.loc[0, "scaling"] = 0.0
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors
    assert (res.net.loads[0].mw, res.net.loads[0].q) == (0.0, 0.0)


@needs_pp
def test_tap_tabel_karakteristik_diperingatkan(tmp_path):
    """Tabel karakteristik berlaku untuk semua jenis pengubah, juga pada posisi netral."""
    import pandas as pd
    import pandapower as pp

    n = pp.create_empty_network()
    b0, b1 = pp.create_bus(n, 110.0), pp.create_bus(n, 20.0)
    pp.create_ext_grid(n, b0)
    pp.create_transformer_from_parameters(n, b0, b1, 40, 110, 20, 0.4, 10, 0, 0, tap_side="hv", tap_neutral=0,
                                          tap_pos=0, tap_step_percent=1.5, tap_changer_type="Tabular")
    pp.create_load(n, b1, 10, 2)
    n.trafo_characteristic_table = pd.DataFrame({
        "id_characteristic": [0] * 3, "step": [-1, 0, 1], "voltage_ratio": [0.985, 1.05, 1.015],
        "angle_deg": [0.0] * 3, "vk_percent": [10.0] * 3, "vkr_percent": [0.4] * 3})
    n.trafo.loc[0, "tap_dependency_table"] = True
    n.trafo.loc[0, "id_characteristic_table"] = 0
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok
    assert any("Tap trafo 0" in m and "tabel karakteristik" in m for m in _texts(res))


@needs_pp
def test_tap_rasio_nol_gagal_tanpa_traceback(tmp_path):
    import pandapower as pp

    n = pp.create_empty_network()
    b0, b1 = pp.create_bus(n, 110.0), pp.create_bus(n, 20.0)
    pp.create_ext_grid(n, b0)
    pp.create_transformer_from_parameters(n, b0, b1, 40, 110, 20, 0.4, 10, 0, 0, tap_side="hv", tap_neutral=0,
                                          tap_pos=1, tap_step_percent=100.0, tap_step_degree=180.0,
                                          tap_changer_type="Ratio")
    res = import_pandapower(_save(n, tmp_path))
    assert not res.ok and len(res.errors) == 1 and "Tap trafo 0" in res.errors[0].msg


def test_impor_pp_tanpa_pandapower_gagal_jelas(monkeypatch, tmp_path):
    monkeypatch.setattr(pp_net, "available", lambda: False)
    res = import_pandapower(str(tmp_path / "apa_saja.json"))
    assert not res.ok
    assert [i.msg for i in res.errors] == [NO_PP]


@needs_pp
def test_saluran_impor_pp_ekuivalen_tanpa_dg06_dan_info(tmp_path):
    from nusagrid.core.diagnose import diagnose

    res = _check_bundled("case14", tmp_path)
    assert all(l.eq for l in res.net.lines)
    assert [i for i in diagnose(res.net, 2026) if i.rule == "DG06" and i.k == "line"] == []
    assert any(i.level == "info" and "impedansi ekuivalen" in i.msg for i in res.issues)


@needs_pp
def test_saluran_pp_per_km_nyata_tidak_ditandai_ekuivalen(tmp_path):
    """Saluran dengan tipe standar atau panjang nyata membawa R/X per km asli: tetap dinilai DG06, tanpa catatan
    impedansi ekuivalen."""
    import pandapower as pp

    n = pp.create_empty_network()
    b0, b1, b2 = (pp.create_bus(n, 20.0) for _ in range(3))
    pp.create_ext_grid(n, b0)
    pp.create_line(n, b0, b1, 5.0, "NA2XS2Y 1x95 RM/25 12/20 kV")
    pp.create_line_from_parameters(n, b1, b2, 3.5, 0.3, 0.12, 300.0, 0.2)
    pp.create_load(n, b2, 2.0, 0.5)
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    assert [l.eq for l in res.net.lines] == [None, None]
    assert not any(i.level == "info" and "impedansi ekuivalen" in i.msg for i in res.issues)


@needs_pp
def test_saluran_pp_satu_km_tanpa_tipe_ditandai_ekuivalen(tmp_path):
    """Pola jaringan turunan MATPOWER (panjang 1 km berisi total ohm, tanpa tipe standar) tetap ekuivalen."""
    res = import_pandapower(_save(_two_bus(), tmp_path))
    assert [l.eq for l in res.net.lines] == [True]


@needs_pp
def test_pembangkit_setpoint_berbeda_satu_bus_diperingatkan(tmp_path):
    import pandapower as pp

    n = _two_bus()
    pp.create_gen(n, 1, p_mw=5.0, vm_pu=1.01, max_p_mw=10.0)
    pp.create_gen(n, 1, p_mw=3.0, vm_pu=1.04, max_p_mw=5.0)
    res = import_pandapower(_save(n, tmp_path))
    msgs = [m for m in _texts(res) if "setpoint tegangan berbeda" in m]
    assert len(msgs) == 1 and "1,01" in msgs[0] and "1,04" in msgs[0]


# ---------------------------------------------------------------- kontrol aliran daya (tahap 3)
def _ctrl_net(shunt_steps=8):
    """Slack 150 kV -> saluran 60 km -> bus m (shunt bertingkat 6 Mvar per tingkat) -> trafo 150/20 kV
    (tap -9..9, langkah 1,25 %) -> beban 20 kV. Indeks bus: s=0, m=1, d=2."""
    import pandapower as pp

    n = pp.create_empty_network(f_hz=50.0)
    s, m, d = (pp.create_bus(n, kv) for kv in (150.0, 150.0, 20.0))
    pp.create_ext_grid(n, s, vm_pu=1.0)
    pp.create_line_from_parameters(n, s, m, 60.0, 0.12, 0.42, 9.0, 1.0)
    pp.create_transformer_from_parameters(
        n, m, d, sn_mva=60.0, vn_hv_kv=150.0, vn_lv_kv=20.0, vkr_percent=0.4, vk_percent=12.0, pfe_kw=0.0,
        i0_percent=0.0, tap_side="hv", tap_neutral=0, tap_min=-9, tap_max=9, tap_pos=0, tap_step_percent=1.25,
        tap_changer_type="Ratio")
    pp.create_load(n, d, p_mw=40.0, q_mvar=19.37)
    pp.create_shunt(n, m, q_mvar=-6.0, step=0, max_step=shunt_steps)
    return n


@needs_pp
def test_impor_zip_pp(tmp_path):
    import pandapower as pp

    n = _two_bus()
    n.load.loc[0, ["const_z_p_percent", "const_i_p_percent", "const_z_q_percent", "const_i_q_percent"]] = [30.0, 20.0,
                                                                                                          30.0, 20.0]
    pp.create_load(n, 1, 2.0, 0.5, const_z_p_percent=40.0, const_i_p_percent=0.0, const_z_q_percent=10.0)
    pp.create_load(n, 1, 1.0, 0.2)
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    d0, d1, d2 = res.net.loads
    assert (d0.zp, d0.ip) == (30.0, 20.0)
    assert (d1.zp, d1.ip) == (40.0, None)  # persen Q berbeda: dipakai persen P
    assert (d2.zp, d2.ip) == (None, None)  # daya konstan: tanpa kolom ZIP
    msgs = _texts(res)
    assert not any("daya konstan (hasil dapat berbeda)" in m for m in msgs)  # peringatan lama diganti pemetaan
    (w,) = [m for m in msgs if "Beban 1" in m and "ZIP" in m]
    assert "persen P" in w
    # Pembanding: persen Q yang diimpor (= persen P), dan dua beban di bus yang sama diberi persen berbobot P dan Q,
    # karena runpp merata-ratakan persen beban sebus tanpa bobot (cacat yang dihindari `pp_pf._zip_percent`).
    n.load.loc[[1, 2], "const_z_p_percent"] = 40.0 * 2.0 / 3.0
    n.load.loc[[1, 2], "const_z_q_percent"] = 40.0 * 0.5 / 0.7
    out, dv, da = _compare(n, res.net)
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)
    native = run_power_flow(res.net, 2026, PowerFlowOptions(enforce_q_limits=False, level=1.0), engine="native")
    assert max(abs(native.buses[k].vm_pu - out.buses[k].vm_pu) for k in out.buses) <= 1e-6


@needs_pp
def test_impor_shunt_bertingkat_pp(tmp_path):
    import pandapower as pp

    n = _ctrl_net()
    n.shunt.loc[0, "step"] = 3
    pp.create_shunt(n, 2, q_mvar=-1.5)  # tingkat bawaan 1 dari 1
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    k0, k1 = res.net.caps
    assert (k0.bus, k0.mvar, k0.steps, k0.step, k0.ctrl) == ("B1", 6.0, 8, 3, None)  # Mvar per tingkat
    assert (k1.mvar, k1.steps, k1.step) == (1.5, None, None)  # bawaan: model sama dengan sebelum tahap 3
    _, dv, da = _compare(n, res.net)
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)


@needs_pp
def test_shunt_max_step_kosong_sama_dengan_satu(tmp_path):
    """runpp tidak memakai max_step, jadi sel kosong (NaN) pada berkas lama bukan galat: sama dengan max_step 1."""
    import pandapower as pp

    from nusagrid.engine.postprocess import model_hash

    n = _two_bus()
    pp.create_shunt(n, 1, q_mvar=-1.5)
    ref = import_pandapower(_save(n, tmp_path, "satu"))
    n.shunt.loc[0, "max_step"] = float("nan")
    res = import_pandapower(_save(n, tmp_path, "kosong"))
    assert res.ok and not res.errors, res.errors
    (k,) = res.net.caps
    assert (k.mvar, k.steps, k.step) == (1.5, None, None)
    assert model_hash(res.net) == model_hash(ref.net)


@needs_pp
def test_impor_discretetapcontrol_pp(tmp_path):
    import pandapower as pp
    from pandapower.control import DiscreteTapControl

    n = _ctrl_net()
    b3 = pp.create_bus(n, 20.0)
    pp.create_transformer_from_parameters(
        n, 1, b3, sn_mva=30.0, vn_hv_kv=150.0, vn_lv_kv=20.0, vkr_percent=0.4, vk_percent=12.0, pfe_kw=0.0,
        i0_percent=0.0, tap_side="lv", tap_neutral=0, tap_min=-5, tap_max=5, tap_pos=0, tap_step_percent=2.5,
        tap_changer_type="Ratio")
    pp.create_load(n, b3, 5.0, 1.0)
    DiscreteTapControl(n, 0, 0.985, 1.015, side="lv")
    DiscreteTapControl(n, 1, 0.99, 1.01, side="hv")  # pita 0,02 pu < dua langkah 2,5 %
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    t0, t1 = res.net.trafos
    assert (t0.oltc, t0.ctrl_bus, t0.ctrl_vmin, t0.ctrl_vmax) == (True, "B2", 0.985, 1.015)
    assert (t1.oltc, t1.ctrl_bus, t1.ctrl_vmin, t1.ctrl_vmax) == (True, "B1", 0.99, 1.01)
    (w,) = [m for m in _texts(res) if "trafo 1" in m and "OLTC" in m]
    assert "dua langkah" in w and "0,05" in w
    out = run_power_flow(res.net, 2026, PowerFlowOptions(enforce_q_limits=False, level=1.0))
    assert [i.id for i in out.issues if i.rule == "PF21"] == ["T1"]  # pita sempit dilewati konverter


@needs_pp
def test_impor_discreteshuntcontroller_pp(tmp_path):
    from pandapower.control import DiscreteShuntController

    n = _ctrl_net()
    DiscreteShuntController(n, 0, vm_set_pu=1.0, tol=0.01)
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    (k,) = res.net.caps
    assert (k.ctrl, k.steps, k.step, k.mvar) == (True, 8, 0, 6.0)
    assert (k.ctrl_vmin, k.ctrl_vmax) == pytest.approx((0.99, 1.01), abs=1e-12)


@needs_pp
def test_impor_slack_weight_pp(tmp_path):
    import pandapower as pp

    n = _two_bus()
    pp.create_gen(n, 1, p_mw=2.0, vm_pu=1.0, max_p_mw=10.0, slack_weight=2.0)
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    assert {g.id: g.slack_w for g in res.net.gens} == {"X0": 1.0, "G0": 2.0}
    # tanpa bobot pada pembangkit, bobot bawaan jaringan luar (1) tidak ditulis: model sama dengan sebelum tahap 3
    n.gen.loc[0, "slack_weight"] = 0.0
    res = import_pandapower(_save(n, tmp_path, "tanpa_bobot"))
    assert {g.id: g.slack_w for g in res.net.gens} == {"X0": None, "G0": None}


@needs_pp
def test_pengendali_lain_diperingatkan(tmp_path):
    from pandapower.control import ConstControl, ContinuousTapControl, DiscreteTapControl

    n = _ctrl_net()
    ContinuousTapControl(n, 0, vm_set_pu=1.0)
    ConstControl(n, "load", "p_mw", 0)
    DiscreteTapControl(n, 0, 0.98, 1.02, in_service=False, drop_same_existing_ctrl=False)
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    (t,) = res.net.trafos
    assert (t.oltc, t.ctrl_vmin) == (None, None)
    msgs = [m for m in _texts(res) if "Pengendali" in m]
    assert len(msgs) == 3, msgs
    assert any("ContinuousTapControl" in m for m in msgs)
    assert any("ConstControl" in m for m in msgs)
    assert any("DiscreteTapControl" in m and "tidak aktif" in m for m in msgs)


@needs_pp
def test_hasil_impor_terkendali_cocok_runpp(tmp_path):
    import pandapower as pp
    from pandapower.control import DiscreteShuntController, DiscreteTapControl

    n = _ctrl_net()
    DiscreteTapControl(n, 0, 0.985, 1.015, side="lv")  # pita tiga langkah 1,25 %
    DiscreteShuntController(n, 0, vm_set_pu=1.0, tol=0.01)
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors

    ref = copy.deepcopy(n)
    with pp_net.quiet():
        pp.runpp(ref, run_control=True, enforce_q_lims=False, trafo_model="pi", tolerance_mva=1e-10, init="flat",
                 numba=False)
    out = run_power_flow(res.net, 2026, PowerFlowOptions(enforce_q_limits=False, level=1.0))
    assert out.status == "ok" and not [i for i in out.issues if i.rule in ("PF07", "PF15", "PF16", "PF17", "PF21")]
    assert float(ref.trafo.tap_pos[0]) != 0.0 and int(ref.shunt.step[0]) != 0  # kedua pengendali bergerak
    assert out.branches["trafo:T0"].tap_pos == float(ref.trafo.tap_pos[0])
    assert out.shunts["K0"].step == int(ref.shunt.step[0])
    dv = max(abs(out.buses[f"B{i}"].vm_pu - float(v)) for i, v in ref.res_bus.vm_pu.items())
    assert dv <= 1e-6, dv
    assert out.meta["crosscheck"]["ok"]


# ---------------------------------------------------------------- topologi: trafo tiga belitan dan saklar

def _t3w_net():
    """Bus 150/70/20 kV dengan trafo tiga belitan berbeban di MV dan LV."""
    import pandapower as pp

    n = pp.create_empty_network()
    b = [pp.create_bus(n, vn_kv=kv, name=nm) for kv, nm in ((150.0, "GI A"), (150.0, "GI H"), (70.0, "GI M"),
                                                           (20.0, "GI L"))]
    pp.create_ext_grid(n, b[0], vm_pu=1.02)
    pp.create_line_from_parameters(n, b[0], b[1], 20.0, 0.12, 0.4, 9.0, 0.8)
    pp.create_load(n, b[2], p_mw=40.0, q_mvar=15.0)
    pp.create_load(n, b[3], p_mw=18.0, q_mvar=6.0)
    return n, b


def _add_t3w(n, b, **kw):
    import pandapower as pp

    args = dict(vn_hv_kv=150.0, vn_mv_kv=70.0, vn_lv_kv=20.0, sn_hv_mva=100.0, sn_mv_mva=100.0, sn_lv_mva=50.0,
                vk_hv_percent=12.0, vk_mv_percent=8.0, vk_lv_percent=20.0, vkr_hv_percent=0.3, vkr_mv_percent=0.2,
                vkr_lv_percent=0.5, pfe_kw=0.0, i0_percent=0.0)
    args.update(kw)
    return pp.create_transformer3w_from_parameters(n, b[1], b[2], b[3], **args)


@needs_pp
def test_impor_trafo3w_pp(tmp_path):
    n, b = _t3w_net()
    tap = dict(tap_side="hv", tap_pos=2, tap_neutral=0, tap_min=-8, tap_max=8, tap_step_percent=1.25,
               tap_changer_type="Ratio")
    _add_t3w(n, b, name="IBT 1", shift_mv_degree=30.0, shift_lv_degree=150.0, **tap)
    _add_t3w(n, b, pfe_kw=40.0, i0_percent=0.05)  # magnetisasi diabaikan
    _add_t3w(n, b, **{**tap, "tap_side": "mv"})  # tap di sisi MV: tap netral
    _add_t3w(n, b, tap_at_star_point=True, **tap)  # tap di titik bintang: tap netral
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    t0, t1, t2, t3 = res.net.trafo3s
    assert (t0.id, t0.nm, t0.hv, t0.mv, t0.lv) == ("T3W0", "IBT 1", "B1", "B2", "B3")
    assert (t0.mva_hv, t0.mva_mv, t0.mva_lv) == (100.0, 100.0, 50.0)
    # vk_hv = HV-MV, vk_mv = MV-LV, vk_lv = HV-LV (sama untuk vkr)
    assert (t0.vk_hm, t0.vk_ml, t0.vk_hl) == (12.0, 8.0, 20.0)
    assert (t0.vkr_hm, t0.vkr_ml, t0.vkr_hl) == (0.3, 0.2, 0.5)
    assert (t0.shift_mv, t0.shift_lv) == (30.0, 150.0)
    assert (t0.tap_pos, t0.tap_neutral, t0.tap_min, t0.tap_max, t0.tap_step) == (2, 0, -8, 8, 1.25)
    assert (t1.shift_mv, t1.shift_lv, t1.tap_pos) == (None, None, None)
    for t in (t2, t3):
        assert (t.tap_pos, t.tap_step) == (None, None)  # tap netral
    msgs = _texts(res)
    assert any("trafo3w 1" in m and "diabaikan" in m and "magnetisasi" in m.lower() for m in msgs), msgs
    assert any("trafo3w 2" in m and "sisi mv" in m and "tap netral" in m for m in msgs), msgs
    assert any("trafo3w 3" in m and "titik bintang" in m and "tap netral" in m for m in msgs), msgs
    assert not any("trafo3w 0" in m for m in msgs), msgs
    assert not any("tidak didukung" in m and "trafo3w" in m for m in msgs)


@needs_pp
def test_impor_switch_pp(tmp_path):
    import pandapower as pp

    n = pp.create_empty_network()
    b = [pp.create_bus(n, vn_kv=20.0) for _ in range(4)]
    b04 = pp.create_bus(n, vn_kv=0.4)
    b6, b3k = pp.create_bus(n, vn_kv=6.0), pp.create_bus(n, vn_kv=3.0)
    pp.create_ext_grid(n, b[0])
    line = pp.create_line_from_parameters(n, b[0], b[1], 2.0, 0.1, 0.3, 0.0, 0.4)
    trafo = pp.create_transformer_from_parameters(n, b[1], b04, sn_mva=1.0, vn_hv_kv=20.0, vn_lv_kv=0.4,
                                                  vkr_percent=1.0, vk_percent=6.0, pfe_kw=0.0, i0_percent=0.0)
    t3w = pp.create_transformer3w_from_parameters(
        n, b[0], b6, b3k, vn_hv_kv=20.0, vn_mv_kv=6.0, vn_lv_kv=3.0, sn_hv_mva=5.0, sn_mv_mva=5.0, sn_lv_mva=5.0,
        vk_hv_percent=8.0, vk_mv_percent=8.0, vk_lv_percent=8.0, vkr_hv_percent=0.5, vkr_mv_percent=0.5,
        vkr_lv_percent=0.5, pfe_kw=0.0, i0_percent=0.0)
    pp.create_load(n, b04, 0.5, 0.1)
    pp.create_switch(n, b[1], b[2], et="b", closed=True, name="Kopel 1-2")
    pp.create_switch(n, b[0], line, et="l", closed=False)
    pp.create_switch(n, b[1], trafo, et="t", closed=True)
    pp.create_switch(n, b[0], t3w, et="t3", closed=True)
    pp.create_switch(n, b[2], b[3], et="b", closed=False)
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    net = res.net
    assert {f"B{i}" for i in range(4)} <= {x.id for x in net.buses}  # bus tidak digabung
    got = [(s.id, s.nm, s.a, s.b, s.et, s.closed) for s in net.switches]
    assert got == [
        ("S0", "Kopel 1-2", "B1", "B2", "bb", True),
        ("S1", "Saklar 1", "B0", "L0", "bc", False),
        ("S2", "Saklar 2", "B1", "T0", "bc", True),
        ("S4", "Saklar 4", "B2", "B3", "bb", False),
    ]
    assert all(s.cod == 2026 for s in net.switches)
    assert [l.id for l in net.lines] == ["L0"]  # saluran dengan switch terbuka tetap diimpor
    msgs = _texts(res)
    assert any("Switch 3" in m and "trafo tiga belitan" in m and "tidak diimpor" in m for m in msgs), msgs
    assert not any("digabung" in m for m in msgs)


@needs_pp
def test_hasil_impor_topologi_cocok_runpp(tmp_path):
    import pandapower as pp

    n, b = _t3w_net()
    # tanpa geser fasa: runpp init="flat" (oracle) tidak konvergen dengan geser 30°/150°; pemetaan geser fasa diuji
    # di test_impor_trafo3w_pp dan kecocokannya dengan trafo3w pandapower di test_pf_topologi
    _add_t3w(n, b, tap_side="hv", tap_pos=-2, tap_neutral=0, tap_min=-8, tap_max=8, tap_step_percent=1.25,
             tap_changer_type="Ratio")
    b2 = pp.create_bus(n, vn_kv=70.0, name="GI M2")  # kopel bus-bus tertutup di sisi MV
    pp.create_switch(n, b[2], b2, et="b", closed=True)
    pp.create_load(n, b2, p_mw=10.0, q_mvar=3.0)
    b5 = pp.create_bus(n, vn_kv=150.0)
    pp.create_line_from_parameters(n, b[1], b5, 15.0, 0.12, 0.4, 9.0, 0.8)
    pp.create_load(n, b5, p_mw=20.0, q_mvar=5.0)
    # saluran paralel tanpa pengisian dengan PMT terbuka, dan PMT tertutup pada saluran utama
    off = pp.create_line_from_parameters(n, b[0], b[1], 20.0, 0.12, 0.4, 0.0, 0.8)
    pp.create_switch(n, b[1], off, et="l", closed=False)
    pp.create_switch(n, b[0], 0, et="l", closed=True)
    res = import_pandapower(_save(n, tmp_path))
    assert res.ok and not res.errors, res.errors
    assert len(res.net.trafo3s) == 1 and len(res.net.switches) == 3
    out, dv, da = _compare(n, res.net)
    assert out.status == "ok", [(i.rule, i.msg) for i in out.issues]
    assert dv <= 1e-6 and da <= 1e-4, (dv, da)
    assert out.meta["crosscheck"]["ok"]
    assert {k for k in out.branches if k.startswith("trafo3:")} == {"trafo3:T3W0:hv", "trafo3:T3W0:mv",
                                                                   "trafo3:T3W0:lv"}

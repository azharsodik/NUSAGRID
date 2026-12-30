"""Elemen "Tambahkan ke model" kapasitas tampung (core/additions.py) dan konsistensinya dengan mesin."""
from dataclasses import replace

import pytest

from nusagrid.core.additions import hosting_element
from nusagrid.core.document import Document
from nusagrid.core.model import Gen, Load
from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions, run_power_flow
from nusagrid.engine import hosting as H
from nusagrid.engine.schema import AVAIL_DEFAULT

YEAR = 2026


def test_elemen_pv():
    net = init_model()
    g = hosting_element(net, YEAR, "smb", "pv", 12.34, 1.0)
    assert isinstance(g, Gen) and (g.tp, g.bus, g.mw, g.cod, g.ret) == ("solar", "smb", 12.34, YEAR, YEAR + 30)
    assert g.q_mode is None and g.pf_g is None and g.nm == "PLTS tampung SMB"
    assert g.id not in {x.id for x in net.gens} and len(net.gens) == len(init_model().gens)  # model tidak diubah
    g = hosting_element(net, YEAR, "smb", "pv", 12.34, 0.95)
    assert g.q_mode == "pf" and g.pf_g == 0.95
    g = hosting_element(net, YEAR, "smb", "pv", 12.34, -1.0)  # |pf| = 1: tanpa mode faktor daya
    assert g.q_mode is None and g.pf_g is None


def test_elemen_beban_q():
    net = init_model()
    for pf in (0.95, -0.95):
        load = hosting_element(net, YEAR, "smb", "load", 12.0, pf)
        assert isinstance(load, Load) and (load.bus, load.mw, load.pf) == ("smb", 12.0, 0.95)
        assert load.nm == "Beban tampung SMB"
        p, q = H._added("load", 12.0, 1.0, H.HostingOptions(pf_load=pf))  # injeksi = minus konsumsi
        assert (p, q) == (-12.0, -load.q)
        assert (load.q > 0) == (pf > 0)  # positif = induktif


def test_elemen_jenis_tidak_sah():
    with pytest.raises(ValueError):
        hosting_element(init_model(), YEAR, "smb", "x", 1.0, 1.0)


def _violations(res, base, v_min, v_max, thermal):
    """Pelanggaran tegangan dan pembebanan hasil `res`, dengan aturan "memburuk" untuk yang sudah melanggar di dasar."""
    bv = {k: b.vm_pu for k, b in base.buses.items()}
    bl = {k: b.loading_pct for k, b in base.branches.items()}
    out = []
    for b in res.buses.values():
        hi = bv[b.id] + H.BASE_TOL_V if bv[b.id] > v_max else v_max
        lo = bv[b.id] - H.BASE_TOL_V if bv[b.id] < v_min else v_min
        if not lo <= b.vm_pu <= hi:
            out.append((b.id, b.vm_pu))
    for key, b in res.branches.items():
        base_load = bl[key]
        if b.loading_pct is not None:
            limit = base_load + H.BASE_TOL_LOAD if base_load > thermal else thermal
            if b.loading_pct > limit:
                out.append((b.id, b.loading_pct))
    return out


def test_tambah_konsisten_aliran_daya():
    """§9: PLTS sebesar hasil, dipasang sebagai elemen model, tidak melanggar; hasil + 2 x resolusi melanggar."""
    net = init_model()
    pf = PowerFlowOptions(engine="native", crosscheck=False, availability={**AVAIL_DEFAULT, "solar": 1.0})
    opt = H.HostingOptions(mode="level", buses=("smb",), pf=pf)
    kr = H.run_hosting_capacity(net, YEAR, opt).buses[0].pv
    assert kr.status == "ok" and kr.mw > 1.0
    level = PowerFlowOptions(engine="native", crosscheck=False, availability=pf.availability, level=opt.level_pv)
    v_min, v_max, thermal = H._limits(opt, level.limits)
    base = run_power_flow(net, YEAR, level)

    def with_pv(mw):
        n = net.clone()
        pv = hosting_element(n, YEAR, "smb", "pv", mw, opt.pf_pv)
        n.gens.append(pv)
        # Studi menganggap PLTS tambahan injeksi tetap pada MW penuh (§12.5), sedangkan aliran daya biasa membagi beban
        # pro rata ke semua pembangkit tanpa P, termasuk PLTS ini. `dispatch` mematok MW-nya untuk meniru anggapan studi.
        res = run_power_flow(n, YEAR, replace(level, dispatch={pv.id: mw}))
        assert res.status == "ok" and res.gens[pv.id].p_mw == pytest.approx(mw)
        found = _violations(res, base, v_min, v_max, thermal)
        # PLTS lepas (§12.1): dispatch kasus dengan PLTS ditahan, slack menanggung selisih
        held = {g.id: res.gens[g.id].p_mw for g in net.gens if g.id in res.gens}
        out = run_power_flow(net, YEAR, replace(level, dispatch=held))
        found += [(k, "lepas") for k, b in res.buses.items()
                  if abs(b.vm_pu - out.buses[k].vm_pu) / out.buses[k].vm_pu > opt.step_pct / 100.0]
        return found

    assert with_pv(kr.mw) == []
    assert (kr.crit, kr.element) == (H.STEP, "smb")
    assert ("smb", "lepas") in with_pv(kr.mw + 2 * H.resolution(kr.mw))  # kriteria dan elemen yang sama


def test_add_hosting_satu_langkah_riwayat():
    d = Document()
    n = len(d.past)
    kind, ident = d.add_hosting("smb", "pv", 12.34, 1.0)
    assert kind == "gen" and d.selection == ("gen", ident) and len(d.past) == n + 1
    assert d.message == "Tambahkan PLTS 12,3 MW pada SMB (kapasitas tampung)"
    kind, ident = d.add_hosting("smb", "load", 5.0, 0.95)
    assert kind == "load" and d.net.get("load", ident).mw == 5.0 and d.selection == ("load", ident)
    assert d.message == "Tambahkan beban 5,0 MW pada SMB (kapasitas tampung)"


def test_elemen_dan_pertumbuhan_beban():
    """Model mengalikan beban dengan pertumbuhan varian: MW efektif (P dan Q) tambahan = hasil studi. PLTS tidak."""
    net = init_model()
    year = 2030
    g = net.growth_factor(year)
    assert g != 1.0
    load = hosting_element(net, year, "smb", "load", 12.0, 0.95)
    assert load.mw * g == pytest.approx(12.0)
    assert hosting_element(net, year, "smb", "pv", 12.0, 1.0).mw == 12.0

    opt = PowerFlowOptions(engine="native", crosscheck=False)
    before = run_power_flow(net, year, opt).buses["smb"]
    n = net.clone()
    n.loads.append(load)
    after = run_power_flow(n, year, opt).buses["smb"]
    assert after.p_load_mw - before.p_load_mw == pytest.approx(12.0)
    assert after.q_load_mvar - before.q_load_mvar == pytest.approx(-H._added("load", 12.0, 1.0, H.HostingOptions())[1])

    d = Document()
    d.set_year(year)
    _kind, ident = d.add_hosting("smb", "load", 12.0, 0.95)
    assert d.message == "Tambahkan beban 12,0 MW pada SMB (kapasitas tampung)"  # MW efektif, seperti hasil
    assert d.net.get("load", ident).mw * g == pytest.approx(12.0)

"""Kriteria hubung singkat kapasitas tampung (engine/hosting_sc.py dan integrasinya di engine/hosting.py): bentuk
tertutup sama dengan hubung singkat penuh, membatasi hasil, tanpa pengaruh bila mati, bus yang sudah melebihi rating,
pulau yang tidak dapat dihitung (HC06), hanya PLTS, dan ekspor (kA)."""
import copy
import dataclasses

import pytest

from nusagrid.core.model import Bus, Gen, Line, Load, Network
from nusagrid.core.sample import init_model
from nusagrid.engine import hosting as H
from nusagrid.engine.export_study import hc_tables
from nusagrid.engine.hosting_sc import SC_BASE_TOL, sc_base, sc_limit
from nusagrid.engine.shortcircuit import ShortCircuitOptions, run_short_circuit

YEAR = 2026


def radial(extra: bool = False) -> Network:
    """Radial 20 kV seperti test_hosting.radial: slack a (PLTU) -> b -> c dengan beban. `extra`: pulau kedua x (slack,
    hanya PLTS) - y, yang hubung singkatnya tidak dapat dihitung (SC02: hanya sumber arus)."""
    buses = [Bus("a", "GI A", 20, "Slack", 2000), Bus("b", "Bus B", 20, "PQ", 2000), Bus("c", "Bus C", 20, "PQ", 2000)]
    lines = [Line("L1", "a", "b", 20, 5.0, None, 0.3, 0.4, 50, 2000),
             Line("L2", "b", "c", 20, 5.0, None, 0.3, 0.4, 50, 2000)]
    gens = [Gen("G1", "PLTU A", "coal", 50.0, 2000, None, "a")]
    loads = [Load("D1", "Beban C", "c", 2.0, 0.9)]
    if extra:
        buses += [Bus("x", "X", 20, "Slack", 2000), Bus("y", "Bus Y", 20, "PQ", 2000)]
        lines += [Line("L3", "x", "y", 20, 5.0, None, 0.3, 0.4, 50, 2000)]
        gens += [Gen("GS", "PLTS X", "solar", 10.0, 2000, None, "x")]
        loads += [Load("D2", "Beban Y", "y", 1.0, 0.9)]
    return Network(buses=buses, lines=lines, gens=gens, loads=loads, caps=[], growth={YEAR: 1.0})


def sc3(net: Network, year: int = YEAR) -> dict:
    """Ik" 3 fasa kA per bus (IEC, kasus maksimum, tanpa cek silang)."""
    r = run_short_circuit(net, year, ShortCircuitOptions(faults=("3ph",), ip=False, ith=False, cross_check=False))
    return {b: x.ikss_ka["3ph"] for b, x in r.buses.items()}


def with_pv(net: Network, bus: str, mw: float, gid: str = "PVX") -> Network:
    out = copy.deepcopy(net)
    out.gens.append(Gen(gid, "PLTS uji", "solar", mw, 2000, None, bus))
    return out


def by_id(res):
    return {b.id: b for b in res.buses}


def rules(res, rule):
    return [i for i in res.issues if i.rule == rule]


def run(net, **kw):
    return H.run_hosting_capacity(net, YEAR, H.HostingOptions(workers=1, **kw))


def test_konstanta_sc():
    assert H.RULES["HC06"] == ("caution", "Kriteria hubung singkat tidak dinilai")
    assert H.CRIT_TEXT["sc"] == "Arus hubung singkat" and H.ORDER[-1] == "sc"
    opt = H.HostingOptions()
    assert opt.sc is False and opt.sc_rise_pct == 10.0


@pytest.mark.parametrize("bus", ["sgk", "smb", "stg"])
def test_sc_cocok_dengan_hubung_singkat(bus):
    """P_sc bentuk tertutup sama dengan hubung singkat penuh setelah PLTS dipasang (sgk sudah memuat inverter: bagian
    a_k ikut), dan 1,02 x P_sc melampaui batas."""
    net = init_model()
    opt = H.HostingOptions(sc=True)
    base, _issues = sc_base(net, YEAR, opt)
    p, k, ik = sc_limit(base[bus], bus, opt)
    assert 0 < p < 1e4 and k in base
    lim = base[bus].limit_of(k)
    assert ik == pytest.approx(lim, rel=1e-9)
    assert sc3(with_pv(net, bus, p))[k] == pytest.approx(ik, rel=1e-6)
    assert sc3(with_pv(net, bus, 1.02 * p))[k] > lim
    near = sc3(with_pv(net, bus, 0.98 * p))
    assert near[k] < lim
    assert all(near[m] <= base[bus].limit_of(m) * (1 + 1e-9) for m in base if base[m] is base[bus])
    # bentuk tertutup di semua bus pulau, bukan hanya bus pembatas
    full = sc3(with_pv(net, bus, p))
    closed = base[bus].ik_at(p, base[bus].index[bus])
    for m in base:
        if base[m] is base[bus]:
            assert full[m] == pytest.approx(float(closed[base[bus].index[m]]), rel=1e-6)


def ib_at(net: Network, bus: str, factor: float) -> Network:
    out = copy.deepcopy(net)
    ik = sc3(net)[bus]
    next(b for b in out.buses if b.id == bus).ib = factor * ik
    return out


def test_sc_membatasi_hasil():
    net = ib_at(radial(), "c", 1.02)  # ib 2 % di atas Ik" dasar: lebih ketat dari kenaikan 10 %
    off = by_id(run(net))
    res = run(net, sc=True)
    on = by_id(res)
    for b in ("b", "c"):
        kr = on[b].pv
        assert (kr.crit, kr.element, kr.status, kr.row, kr.hour_label) == ("sc", "c", "ok", -1, "—")
        assert 0 < kr.mw <= off[b].pv.mw
        assert kr.value == pytest.approx(net.buses[2].ib, rel=1e-6)
        # PLTS sebesar hasil di bus itu: Ik" di c tepat di kapasitas pemutus
        assert sc3(with_pv(net, b, kr.mw))["c"] == pytest.approx(net.buses[2].ib, rel=0.005)
    assert not rules(res, "HC04") and not rules(res, "HC06")
    assert any("Kriteria hubung singkat" in a and "10 %" in a and "IEC 60909" in a and "1,2" in a
               for a in res.assumptions)


def test_sc_mati_tidak_berubah():
    net = ib_at(radial(), "c", 1.02)
    plain = run(net)
    off = run(net, sc=False, sc_rise_pct=5.0)
    assert plain.buses == off.buses and plain.issues == off.issues and plain.assumptions == off.assumptions
    assert all(b.pv is None or b.pv.crit != "sc" for b in off.buses)
    assert not any("hubung singkat" in a for a in off.assumptions)


def test_sc_sudah_melebihi_rating():
    net0 = radial()
    base_b = sc3(net0)["b"]
    net = ib_at(net0, "b", 0.9)  # b sudah melebihi kapasitas pemutus di kasus dasar
    res = run(net, sc=True)
    on = by_id(res)
    assert on["b"].pv.mw > 0 and on["c"].pv.mw > 0
    hc02 = [i for i in rules(res, "HC02") if "hubung singkat" in i.msg]
    assert len(hc02) == 1 and hc02[0].id == "b" and "b (Ik\"" in hc02[0].det
    assert on["c"].pv.crit == "sc" and on["c"].pv.element == "b"
    after = sc3(with_pv(net, "c", on["c"].pv.mw))["b"]
    assert base_b < after <= base_b * (1 + SC_BASE_TOL / 100) * (1 + 1e-6)


def test_sc_pulau_gagal_hc06():
    net = radial(extra=True)  # pulau x-y: hanya sumber arus, hubung singkat tidak dihitung (SC02)
    off, res = by_id(run(net)), run(net, sc=True)
    on = by_id(res)
    hc06 = rules(res, "HC06")
    assert len(hc06) == 1 and hc06[0].sev == "caution" and hc06[0].id == "y"
    assert "hubung singkat pulau tidak dihitung (1 bus): y" in hc06[0].det
    assert on["y"].pv == off["y"].pv and on["y"].pv.crit != "sc"  # tetap dari kriteria aliran daya
    assert on["c"].pv.crit == "sc"  # pulau lain tetap dinilai


def test_sc_inverter_grid_code_hc06():
    net = radial()
    net.gens.append(Gen("GC", "PLTS grid code", "solar", 5.0, 2000, None, "b", sc_mode="gridcode"))
    off, res = by_id(run(net)), run(net, sc=True)
    on = by_id(res)
    hc06 = rules(res, "HC06")
    assert len(hc06) == 1 and "inverter grid code (2 bus): b, c" in hc06[0].det
    assert on["b"].pv == off["b"].pv and on["c"].pv == off["c"].pv


def test_sc_hanya_pv():
    net = ib_at(radial(extra=True), "c", 1.02)
    off = run(net, kinds=("load",))
    res = run(net, kinds=("load",), sc=True)
    assert res.buses == off.buses
    assert not rules(res, "HC06") and not any("hubung singkat" in i.msg for i in res.issues)
    assert not any("hubung singkat" in a for a in res.assumptions)


def test_sc_ekspor_ka():
    net = ib_at(radial(), "c", 1.02)
    res = run(net, sc=True)
    t = hc_tables(res, net)[0]
    rows = {r[0]: dict(zip([c.header for c in t.cols], r)) for r in t.rows}
    c = by_id(res)["c"].pv
    assert rows["C"]["Pembatas PLTS"] == "Arus hubung singkat" and rows["C"]["Elemen PLTS"] == "C"
    assert rows["C"]["Nilai PLTS (pu/%/kA)"] == pytest.approx(c.value, abs=0.0005)
    assert rows["C"]["Jam PLTS"] == "—"
    both = H.run_hosting_capacity(net, YEAR, dataclasses.replace(res.options, kinds=("pv", "load")))
    heads = [c.header for c in hc_tables(both, net)[0].cols]
    assert "Nilai PLTS (pu/%/kA)" in heads and "Nilai beban (pu/%)" in heads


def test_sc_proses_ganda_sama():
    net = ib_at(radial(), "c", 1.02)
    one = H.run_hosting_capacity(net, YEAR, H.HostingOptions(sc=True, workers=1))
    two = H.run_hosting_capacity(net, YEAR, H.HostingOptions(sc=True, workers=2))
    assert one.buses == two.buses and one.issues == two.issues


# ---------------------------------------------------------------- ketahanan (tidak boleh optimis diam-diam, spec §4)
@pytest.mark.parametrize("rise", [0.0, -5.0, float("nan")])
def test_sc_kenaikan_tidak_sah(rise):
    with pytest.raises(ValueError, match="Kenaikan"):
        run(radial(), sc=True, sc_rise_pct=rise)


def test_sc_hubung_singkat_galat_hc06(monkeypatch):
    """run_short_circuit melempar galat: studi tetap selesai, semua bus hanya dibatasi aliran daya, dan HC06."""
    from nusagrid.engine import shortcircuit

    net = ib_at(radial(), "c", 1.02)
    off = by_id(run(net))

    def boom(*_a, **_k):
        raise RuntimeError("uji")

    monkeypatch.setattr(shortcircuit, "run_short_circuit", boom)
    res = run(net, sc=True)
    on = by_id(res)
    assert all(on[b].pv == off[b].pv for b in ("b", "c"))
    hc06 = rules(res, "HC06")
    assert len(hc06) == 1 and "hubung singkat pulau tidak dihitung" in hc06[0].det and "b, c" in hc06[0].det


def test_sc_ik_nan_hc06(monkeypatch):
    """Ik" dasar NaN di satu bus: pulau itu tidak dinilai (HC06), bukan tanpa batas."""
    from nusagrid.engine import shortcircuit

    real = shortcircuit.run_short_circuit

    def nan_at_b(*a, **k):
        r = real(*a, **k)
        r.buses["b"].ikss_ka["3ph"] = float("nan")
        return r

    net = ib_at(radial(), "c", 1.02)
    off = by_id(run(net))
    monkeypatch.setattr(shortcircuit, "run_short_circuit", nan_at_b)
    base, issues = sc_base(net, YEAR, H.HostingOptions(sc=True))
    assert not base and [i.rule for i in issues] == ["HC06"]
    res = run(net, sc=True)
    on = by_id(res)
    assert on["c"].pv == off["c"].pv and rules(res, "HC06")


def test_sc_diskriminan_negatif_nol():
    """Batas di bawah Ik" dasar (tak ada P >= 0 yang memenuhi): P_sc = 0, bukan P yang masih melanggar."""
    net = radial()
    opt = H.HostingOptions(sc=True)
    base, _ = sc_base(net, YEAR, opt)
    sb = base["c"]
    k = sb.index["b"]
    sb.limit[k] = 0.5 * sb.ik_base[k]
    sb.limit_bus[k] = "b"
    p, kb, _ik = sc_limit(sb, "c", opt)
    assert p == 0.0 and kb == "b"


def test_sc_di_bawah_resolusi_zero():
    """P_sc di bawah resolusi pencarian: status "zero" dengan kriteria "sc", bukan "ok"."""
    net = ib_at(radial(), "c", 1.0 + 1e-6)
    res = run(net, sc=True)
    kr = by_id(res)["c"].pv
    assert (kr.status, kr.crit, kr.element, kr.mw, kr.row, kr.hour_label) == ("zero", "sc", "c", 0.0, -1, "—")
    assert kr.value == pytest.approx(net.buses[2].ib, rel=1e-6)

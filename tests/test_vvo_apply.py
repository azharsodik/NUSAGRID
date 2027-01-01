"""VVO tahap 2, Task 4: "Terapkan VVO" (`Document.apply_vvo`) sebagai satu suntingan yang bisa di-undo (spesifikasi
§2.5 dan §13.6)."""
import copy
import dataclasses
import math

import pytest

from nusagrid.core.additions import pf_q
from nusagrid.core.document import Document
from nusagrid.engine import vvo
from nusagrid.engine.manager import run_power_flow
from nusagrid.engine.postprocess import model_hash
from nusagrid.engine.schema import PowerFlowOptions
from vvo_ref import YEAR, contoh_vvo, small_vvo_net, ts_vvo_net


def _pf_off(net, opt: vvo.VvoOptions):
    """Aliran daya native dengan kendali tap/shunt mati pada kondisi hasil "level"."""
    pf = dataclasses.replace(opt.pf, engine="native", tap_control=False, shunt_control=False)
    return run_power_flow(net, YEAR, pf)


@pytest.mark.parametrize("make,opt", [
    (contoh_vvo, vvo.VvoOptions(cond="level")),
    (small_vvo_net, vvo.VvoOptions(cond="level")),  # tuas Q PLTS: mode "pf"
    (small_vvo_net, vvo.VvoOptions(cond="level", taps=False, caps=False)),  # posisi tahan (§13.6)
], ids=["contoh", "q_plts", "tahan"])
def test_terapkan_lalu_aliran_daya(make, opt):
    net = make()
    res = vvo.run_vvo(net, YEAR, opt)
    assert res.status in ("ok", "check") and any(lv.after != lv.before for lv in res.levers)
    doc = Document(net, year=YEAR)
    assert doc.apply_vvo(res) is True
    assert doc.net is not net and model_hash(net) == res.model_hash  # model asli tidak diubah
    ref = _pf_off(doc.net, opt)
    for b in res.buses:
        assert ref.buses[b.id].vm_pu == pytest.approx(b.v_after, abs=1e-4), b.id
    assert ref.total("loss_mw") == pytest.approx(res.loss_after, abs=1e-3)
    # yang ditulis: posisi tuas, tahan, vset, dan faktor daya PLTS
    for lv in res.levers:
        if lv.kind == "tap":
            assert doc.net.get("trafo", lv.ident).tap_pos == lv.after
        elif lv.kind == "cap":
            assert doc.net.get("cap", lv.ident).step == int(lv.after)
        elif lv.kind == "vset":
            for g in lv.gens:  # vset kosong = setelan opsi aliran daya (I1: tidak ditulis bila tidak bergerak)
                vs = doc.net.get("gen", g).vset
                assert (vs if vs is not None else opt.pf.vm_setpoint) == pytest.approx(round(lv.after, 6), abs=5e-7)
        elif lv.after != lv.before:
            g = doc.net.get("gen", lv.ident)
            assert g.q_mode == "pf" and 0 < abs(g.pf_g) <= 1
            assert g.pf_g == round(g.pf_g, 6) and (g.pf_g > 0) == (lv.after >= 0)
            assert pf_q(lv.p_mw, g.pf_g) == pytest.approx(lv.after, abs=1e-4)
    for key, pos in res.held.items():
        kind, ident = key.split(":", 1)
        e = doc.net.get(kind, ident)
        assert (e.tap_pos if kind == "trafo" else e.step) == pos


def test_terapkan_undo():
    net = contoh_vvo()
    res = vvo.run_vvo(net, YEAR, vvo.VvoOptions(cond="level"))
    doc = Document(net, year=YEAR)
    before, dump = model_hash(doc.net), copy.deepcopy(doc.net)
    n_past = len(doc.past)
    assert doc.apply_vvo(res)
    assert len(doc.past) == n_past + 1 and "VVO" in doc.past[-1].txt  # satu langkah riwayat
    assert model_hash(doc.net) != before
    assert doc.undo()
    assert model_hash(doc.net) == before and doc.net == dump
    assert doc.redo() and model_hash(doc.net) != before


def test_terapkan_malam_tanpa_pf_nol():
    """Jam malam: P PLTS 0, tuas Q tidak aktif (VVO07); Terapkan tidak menulis q_mode/pf_g PLTS itu. Tuas q buatan
    dengan P 0 dan Q berubah juga tidak ditulis (faktor daya tidak terdefinisi)."""
    net = ts_vvo_net()
    res = vvo.run_vvo(net, YEAR, vvo.VvoOptions(cond="profile", hour=2))
    assert "VVO07" in {i.rule for i in res.issues} and not any(lv.kind == "q" for lv in res.levers)
    doc = Document(net, year=YEAR)
    gens0 = {g.id: (g.q_mode, g.pf_g) for g in net.gens}
    assert doc.apply_vvo(res)
    for g in doc.net.gens:
        assert (g.q_mode, g.pf_g) == gens0[g.id], g.id

    fake = dataclasses.replace(res, levers=res.levers + [
        vvo.VvoLeverResult("gen:PV1:q", "q", "PV1", "PLTS B", 0.0, 0.5, -1.0, 1.0, ("PV1",), 0.0)])
    doc2 = Document(ts_vvo_net(), year=YEAR)
    assert doc2.apply_vvo(fake)
    g = doc2.net.get("gen", "PV1")
    assert g.q_mode is None and g.pf_g == net.get("gen", "PV1").pf_g


def test_periode_tidak_bisa_diterapkan():
    net = small_vvo_net()
    res = vvo.run_vvo(net, YEAR, vvo.VvoOptions(scope="period", hours=2))
    assert res is not None and res.scope == "period"
    doc = Document(net, year=YEAR)
    before = model_hash(doc.net)
    assert doc.apply_vvo(res) is False
    assert model_hash(doc.net) == before and not doc.past


def test_usang_dan_vvo01_tidak_diterapkan():
    net = small_vvo_net()
    opt = vvo.VvoOptions(cond="level")
    res = vvo.run_vvo(net, YEAR, opt)
    doc = Document(net, year=YEAR)
    assert doc.edit_field("load", "D-A", "mw", "Beban", "7", False)  # model berubah: hasil usang
    n = len(doc.past)
    assert doc.apply_vvo(res) is False and len(doc.past) == n
    doc_y = Document(small_vvo_net(), year=YEAR + 1)  # varian lain
    assert doc_y.apply_vvo(res) is False and not doc_y.past
    # VVO01 (tanpa tuas): tidak diterapkan, walau posisi tahan berbeda dari nilai tersimpan (T2-d)
    none = vvo.run_vvo(net, YEAR, vvo.VvoOptions(cond="level", taps=False, caps=False, gen_v=False, inv_q=False))
    assert "VVO01" in {i.rule for i in none.issues} and none.held
    assert any(net.get("cap", "K-A").step != pos for k, pos in none.held.items() if k == "cap:K-A")
    doc0 = Document(net, year=YEAR)
    assert doc0.apply_vvo(none) is False and not doc0.past
    assert Document(net, year=YEAR).apply_vvo(None) is False


def _tanpa_kendali(net):
    opt = vvo.VvoOptions(cond="level", pf=PowerFlowOptions(tap_control=False, shunt_control=False))
    return vvo.run_vvo(net, YEAR, opt)


def test_tanpa_perubahan_tidak_ada_langkah():
    """Model segar dengan vset kosong (= setelan opsi aliran daya): hasil tanpa tuas yang bergerak tidak menulis apa
    pun (final review I1): False, riwayat dan digest model tetap."""
    net = contoh_vvo()
    assert all(g.vset is None for g in net.gens)
    res = _tanpa_kendali(net)
    assert any(lv.kind == "vset" for lv in res.levers)
    same = dataclasses.replace(res, levers=[dataclasses.replace(lv, after=lv.before) for lv in res.levers],
                               held={})
    doc = Document(net, year=YEAR)
    before, n = model_hash(doc.net), len(doc.past)
    assert doc.apply_vvo(same) is False
    assert len(doc.past) == n and model_hash(doc.net) == before
    assert all(g.vset is None for g in doc.net.gens)
    assert math.isfinite(res.loss_after)


def test_vset_berubah_ditulis():
    """Tuas vset yang benar-benar bergerak ditulis; tuas vset lain yang tetap pada setelan efektif tidak."""
    net = contoh_vvo()
    res = _tanpa_kendali(net)
    vs = [lv for lv in res.levers if lv.kind == "vset"]
    moved, rest = vs[0], vs[1:]
    levers = [dataclasses.replace(lv, after=(lv.before + 0.02 if lv is moved else lv.before)) for lv in res.levers]
    doc = Document(net, year=YEAR)
    before = model_hash(doc.net)
    assert doc.apply_vvo(dataclasses.replace(res, levers=levers, held={})) is True
    assert len(doc.past) == 1 and model_hash(doc.net) != before
    for g in moved.gens:
        assert doc.net.get("gen", g).vset == round(moved.before + 0.02, 6)
    for lv in rest:
        for g in lv.gens:
            assert doc.net.get("gen", g).vset is None, g

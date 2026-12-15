"""Patch perbaikan satu undo, penolakan bila nilai lama berubah, dan pengecualian temuan."""
from dataclasses import asdict

from nusagrid.core.document import Document
from nusagrid.core.model import Trafo
from nusagrid.core.patch import Op, Patch, describe_op
from nusagrid.core.validate import Issue
from nusagrid.engine.postprocess import model_hash


def _patch(doc):
    b = doc.net.buses[1]
    lin = doc.net.lines[2]
    t = Trafo("T-99", "Trafo uji", doc.net.buses[0].id, b.id, 60, 12.5, 2026)
    ops = (
        Op("set", "bus", b.id, "kv", b.kv, 20.0),
        Op("add", "trafo", "T-99", element=asdict(t)),
        Op("del", "line", lin.id, element=asdict(lin)),
    )
    return Patch("uji", ops)


def test_patch_set_add_del_satu_undo():
    d = Document()
    before = d.net.to_dict()
    n_past = len(d.past)
    assert d.apply_patches([_patch(d)], "Perbaiki uji") is True
    assert len(d.past) == n_past + 1
    after = d.net.to_dict()
    assert after != before
    assert d.net.buses[1].kv == 20.0
    assert d.net.get("trafo", "T-99") is not None
    assert d.net.get("line", before["lines"][2]["id"]) is None
    assert d.undo() is True
    assert d.net.to_dict() == before


def test_patch_ditolak_bila_nilai_lama_berubah():
    d = Document()
    p = _patch(d)
    b = d.net.buses[1]
    assert d.edit_field("bus", b.id, "kv", "Tegangan", "33", False)
    snap = d.net.to_dict()
    n_past = len(d.past)
    assert d.apply_patches([p], "x") is False
    assert d.net.to_dict() == snap
    assert len(d.past) == n_past
    assert d.message == "Model berubah sejak temuan dihitung; periksa ulang."


def test_patch_ditolak_add_ada_dan_del_hilang():
    d = Document()
    snap = d.net.to_dict()
    ada = Patch("a", (Op("add", "bus", d.net.buses[0].id, element=asdict(d.net.buses[0])),))
    assert d.apply_patches([ada], "x") is False
    hilang = Patch("b", (Op("del", "line", "tidak-ada"),))
    assert d.apply_patches([hilang], "x") is False
    set_hilang = Patch("c", (Op("set", "bus", "tidak-ada", "kv", 1.0, 2.0),))
    assert d.apply_patches([set_hilang], "x") is False
    assert d.net.to_dict() == snap


def test_patch_ganda_pada_kolom_sama_ditolak():
    d = Document()
    b = d.net.buses[1]
    snap, n_past = d.net.to_dict(), len(d.past)
    p1 = Patch("satu", (Op("set", "bus", b.id, "kv", b.kv, 20.0),))
    p2 = Patch("dua", (Op("set", "bus", b.id, "kv", b.kv, 0.15),))
    assert d.apply_patches([p1, p2], "x") is False
    assert d.net.to_dict() == snap and len(d.past) == n_past
    assert d.message == "Dua perbaikan mengubah kolom yang sama; terapkan satu per satu."
    lain = Patch("lain", (Op("set", "bus", b.id, "nm", b.nm, "Nama baru"),))  # kolom lain pada elemen sama boleh
    assert d.apply_patches([p1, lain], "x") is True


def test_abaikan_tidak_mengubah_sidik_model_dan_bisa_undo():
    d = Document()
    h = model_hash(d.net)
    iss = Issue("info", "DG05", "m", "d", "line", "L-01", ignore_key="DG05|line|L-01|r=1")
    assert d.ignore_issue(iss) is True
    assert d.net.ignored == ("DG05|line|L-01|r=1",)
    assert "ignored" in d.net.to_dict()
    assert model_hash(d.net) == h
    assert d.ignore_issue(iss) is False
    assert d.ignore_issue(Issue("info", "DG05", "m", "d", "line", "L-01")) is False
    assert d.undo() is True
    assert d.net.ignored == ()
    assert "ignored" not in d.net.to_dict()


def test_pulihkan_pengecualian():
    d = Document()
    iss = Issue("info", "DG05", "m", "d", "line", "L-01", ignore_key="k1")
    d.ignore_issue(iss)
    assert d.restore_ignored("k1") is True
    assert d.net.ignored == ()
    assert d.restore_ignored("k1") is False


def test_ignored_roundtrip_dict():
    from nusagrid.core.model import Network

    n = Network()
    n.ignored = ("a", "b")
    assert Network.from_dict(n.to_dict()).ignored == ("a", "b")


def test_issue_lama_tetap_berjalan():
    i = Issue("alarm", "V01", "m", "d", "bus", "x")
    assert i.confidence == "" and i.evidence == () and i.patch is None
    assert i.explains == () and i.ignore_key == "" and i.fix is None


def test_describe_op():
    assert describe_op(Op("set", "bus", "sgg", "kv", 150.0, 20.0)) == "Bus SGG: Tegangan 150 → 20 kV"
    assert describe_op(Op("add", "trafo", "T-05")) == "Tambah trafo T-05"
    assert describe_op(Op("del", "line", "L-03")) == "Hapus saluran L-03"

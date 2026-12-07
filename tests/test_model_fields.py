"""Kolom model baru bersifat opsional dan tidak mengubah sidik model lama."""
from nusagrid.core.model import Network
from nusagrid.core.sample import init_model as sample_network
from nusagrid.engine.postprocess import model_hash


def test_kolom_baru_kosong_tidak_mengubah_sidik_model():
    net = sample_network()
    before = model_hash(net)
    net2 = Network.from_dict(net.to_dict())
    assert model_hash(net2) == before and "f_hz" not in net.to_dict()


def test_frekuensi_60_masuk_kamus_dan_sidik():
    net = sample_network()
    h50 = model_hash(net)
    net.f_hz = 60.0
    assert net.to_dict()["f_hz"] == 60.0 and model_hash(net) != h50
    assert Network.from_dict(net.to_dict()).f_hz == 60.0


def test_kv_desimal_dan_field_trafo_pembangkit_bolak_balik():
    net = sample_network()
    net.buses[0].kv = 13.8
    t = net.trafos[0]
    t.kv_hv, t.kv_lv, t.tap_side, t.tap_pos, t.tap_step = 154.0, 20.0, "hv", 2, 1.25
    g = net.gens[0]
    g.p, g.vset, g.qmin, g.qmax = 40.0, 1.02, -10.0, 25.0
    back = Network.from_dict(net.to_dict())
    assert back.buses[0].kv == 13.8 and back.trafos[0].tap_side == "hv" and back.gens[0].qmax == 25.0

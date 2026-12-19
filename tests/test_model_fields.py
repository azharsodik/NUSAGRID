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


def test_model_hash_model_lama_tetap():
    # nilai dihitung di commit dasar (d0153b0), sebelum field q dan growth ada
    assert model_hash(sample_network()) == "78d852818964"
    d = sample_network().to_dict()
    assert "growth" not in d and all("q" not in r for r in d["loads"])


def test_growth_dan_q_masuk_kamus_bolak_balik():
    net = sample_network()
    h0 = model_hash(net)
    net.growth = {2026: 1.0, 2030: 1.0, 2035: 1.0}
    net.loads[0].q = -5.0
    assert model_hash(net) != h0
    back = Network.from_dict(net.to_dict())
    assert back.growth == {2026: 1.0, 2030: 1.0, 2035: 1.0} and back.loads[0].q == -5.0


def test_growth_factor_tabel_bawaan_dan_model():
    net = Network()
    assert net.growth_factor(2035) == 1.578 and net.growth_factor(2040) == 1.0
    net.growth = {2035: 1.2}
    assert net.growth_factor(2035) == 1.2 and net.growth_factor(2030) == 1.0


def test_growth_kunci_json_teks_dibaca_sebagai_tahun():
    import json

    net = sample_network()
    net.growth = {2026: 1.0, 2030: 1.1}
    back = Network.from_dict(json.loads(json.dumps(net.to_dict())))
    assert back.growth == {2026: 1.0, 2030: 1.1}


def test_gen_other_ketersediaan_satu():
    from nusagrid.core.constants import GEN_ORDER, GEN_TYPES
    from nusagrid.engine.schema import AVAIL_DEFAULT

    assert GEN_TYPES["other"] == {"n": "Lainnya", "l": "L", "tok": "gen-other"}
    assert GEN_ORDER[-1] == "other" and AVAIL_DEFAULT["other"] == 1.0
    from nusagrid.tokens import DARK, LIGHT

    assert "gen-other" in LIGHT and "gen-other" in DARK

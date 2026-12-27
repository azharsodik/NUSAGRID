"""Kolom model baru bersifat opsional dan tidak mengubah sidik model lama."""
import pytest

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


NETRAL_T = ("rn_hv", "xn_hv", "rn_lv", "xn_lv")
NOL_T3 = ("vk0_hm", "vk0_hl", "vk0_ml", "vkr0_hm", "vkr0_hl", "vkr0_ml")
NETRAL_T3 = ("rn_hv", "xn_hv", "rn_mv", "xn_mv", "rn_lv", "xn_lv")


def test_model_tanpa_pentanahan_kamusnya_tetap():
    from nusagrid.core.model import Trafo3

    net = sample_network()
    net.trafo3s = [Trafo3("T3-01", "T3", "sg2", "sgk", "smb", 100, 100, 50, 12, 20, 8, 2028)]
    assert all(getattr(net.trafos[0], k) is None for k in NETRAL_T)
    assert all(getattr(net.trafo3s[0], k) is None for k in NOL_T3 + NETRAL_T3)
    d = net.to_dict()
    assert all(not set(NETRAL_T) & set(r) for r in d["trafos"])
    assert set(d["trafo3s"][0]) == {
        "id", "nm", "hv", "mv", "lv", "mva_hv", "mva_mv", "mva_lv", "vk_hm", "vk_hl", "vk_ml", "cod",
    }
    net.trafo3s = []
    assert model_hash(net) == "78d852818964"  # sidik sebelum field pentanahan ada


def test_pentanahan_masuk_kamus_bolak_balik():
    net = sample_network()
    h0 = model_hash(net)
    net.trafos[0].rn_hv = 40.0
    assert model_hash(net) != h0
    assert Network.from_dict(net.to_dict()).trafos[0].rn_hv == 40.0


PEMUTUS = ("ib_peak", "t_open", "ansi_rating")


def test_model_tanpa_pemutus_baru_kamusnya_tetap():
    net = sample_network()
    assert all(getattr(b, k) is None for b in net.buses for k in PEMUTUS)
    assert all(not set(PEMUTUS) & set(r) for r in net.to_dict()["buses"])
    assert model_hash(net) == "78d852818964"  # sidik sebelum field pemutus ada


def test_pemutus_masuk_kamus_bolak_balik():
    net = sample_network()
    h0 = model_hash(net)
    b = net.buses[0]
    b.ib_peak, b.t_open, b.ansi_rating = 63.0, 0.05, "total"
    assert model_hash(net) != h0
    back = Network.from_dict(net.to_dict()).buses[0]
    assert (back.ib_peak, back.t_open, back.ansi_rating) == (63.0, 0.05, "total")


def test_model_tanpa_profil_sidik_sama():
    import hashlib
    import json

    net = sample_network()
    # nilai dihitung dengan kode main fbf4021 (model.py dan sample.py belum berubah), sebelum field profil ada
    assert model_hash(net) == "78d852818964"
    raw = json.dumps(net.to_dict(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert hashlib.sha256(raw.encode("utf-8")).hexdigest() == (
        "3f63841456f617db2de29cd3fc16f0cd06d6f069af68d64c22c0d02b78b033be")


def _model_berprofil():
    from nusagrid.core.profiles import Profile

    net = sample_network()
    net.profiles = {
        "P1": Profile("P1", "harian", "beban", day=((0.5,) * 24, (0.4,) * 24), month=(1.0,) * 12),
        "P2": Profile("P2", "setahun", "pembangkit", hours=tuple(h / 8759 for h in range(8760))),
    }
    net.load_prof = "P1"
    net.loads[0].prof = "P1"
    net.gens[0].prof = "P2"
    return net


def test_profil_masuk_kamus_bolak_balik():
    import json

    h0 = model_hash(sample_network())
    net = _model_berprofil()
    d = net.to_dict()
    assert set(d["profiles"]["P1"]) == {"nm", "kind", "day", "month"}
    assert set(d["profiles"]["P2"]) == {"nm", "kind", "hours"}
    assert isinstance(d["profiles"]["P1"]["day"][0], list) and isinstance(d["profiles"]["P2"]["hours"], list)
    assert d["load_prof"] == "P1" and d["loads"][0]["prof"] == "P1" and d["gens"][0]["prof"] == "P2"
    assert "prof" not in d["loads"][1]
    back = Network.from_dict(json.loads(json.dumps(d)))
    assert back == net and back.profiles == net.profiles and hash(back.profiles["P2"])
    assert model_hash(back) == model_hash(net) != h0


def test_profil_disalin_dan_ikut_sidik_riwayat():
    from nusagrid.core.document import _fingerprint

    net = _model_berprofil()
    for copy_ in (net.clone(), net.fork()):
        assert copy_.profiles == net.profiles and copy_.profiles is not net.profiles and copy_.load_prof == "P1"
        fp = _fingerprint(copy_)
        assert fp == _fingerprint(net)
        del copy_.profiles["P2"]
        assert "P2" in net.profiles and _fingerprint(copy_) != fp
    other = net.fork()
    other.load_prof = None
    assert _fingerprint(other) != _fingerprint(net)


@pytest.mark.parametrize("bad, words", [
    ({"day": [[0.5] * 23, [0.5] * 24]}, "23 nilai"),
    ({"hours": [0.5] * 8759}, "8759 nilai"),
    ({"day": [[0.5] * 23 + [-0.1], [0.5] * 24]}, "negatif"),
    ({"hours": [0.5] * 8759 + ["satu"]}, "bukan angka"),
    ({"day": [[0.5] * 24, [0.5] * 24], "month": [1.0] * 11 + [None]}, "bukan angka"),
    ({"day": [[0.5] * 24, [0.5] * 23 + [float("inf")]]}, "tidak berhingga"),
    ({"day": [[0.5] * 24, [0.5] * 24], "kind": "lain"}, "jenis"),
], ids=["23-nilai", "8759-nilai", "negatif", "teks", "kosong", "tak-hingga", "jenis"])
def test_from_dict_profil_rusak(bad, words):
    row = {"nm": "Uji", "kind": "beban"}
    row.update(bad)
    d = Network().to_dict()
    d["profiles"] = {"P1": row}
    with pytest.raises(ValueError) as err:
        Network.from_dict(d)
    msg = str(err.value)
    assert msg.startswith("Profil P1") and words in msg, msg


# ------------------------------------------------------------------ deret waktu tahap 3: BESS dan mode Q
# dihitung sebelum kolom tahap 3 ada (kode = main 5760b05)
_HASH_CONTOH_5760B05 = "78d852818964"
_GEN_DICT_5760B05 = {"id": "G-1", "nm": "PLTS", "tp": "solar", "mw": 10.0, "cod": 2026, "ret": None, "bus": "b1"}


def test_kolom_tahap3_opsional():
    from nusagrid.core.model import Gen, gen_data_error

    g = Gen("G-1", "PLTS", "solar", 10.0, 2026, None, "b1")
    assert Network(gens=[g]).to_dict()["gens"] == [_GEN_DICT_5760B05]
    assert model_hash(sample_network()) == _HASH_CONTOH_5760B05
    assert gen_data_error(g) is None


def test_kolom_tahap3_masuk_kamus_bolak_balik():
    net = sample_network()
    h0 = model_hash(net)
    g = net.gens[0]
    g.tp, g.bs_mode, g.e_mwh, g.ps_target, g.ps_branch = "bess", "pangkas", 40.0, 120.0, "line:L-01"
    assert model_hash(net) != h0
    assert Network.from_dict(net.to_dict()) == net


@pytest.mark.parametrize("isi, kata", [
    ({"eff": 0.0}, "Efisiensi"),
    ({"eff": 1.01}, "Efisiensi"),
    ({"soc_min": 0.9, "soc_max": 0.1}, "SOC"),
    ({"soc_min": 0.95}, "SOC"),  # soc_maks bawaan 0,90
    ({"soc_max": 1.2}, "SOC"),
    ({"soc_min": -0.1}, "SOC"),
    ({"soc0": 0.95}, "SOC awal"),
    ({"pf_g": 0.0}, "Faktor daya"),
    ({"pf_g": -1.2}, "Faktor daya"),
    ({"qv_v1": 1.05}, "V1"),  # V2 bawaan 1,03
    ({"qv_v1": 1.0, "qv_v2": 1.0}, "V1"),
    ({"qv_q": -0.1}, "Qmaks"),
    ({"e_mwh": 0.0}, "Energi"),
    ({"ps_target": float("nan")}, "Target puncak"),
    ({"eff": "x"}, "Efisiensi"),
    ({"bs_mode": "lain"}, "Strategi BESS"),
    ({"q_mode": "lain"}, "Mode Q"),
])
def test_gen_data_error_menolak(isi, kata):
    from nusagrid.core.model import Gen, gen_data_error

    g = Gen("G-9", "uji", "bess", 10.0, 2026, None, "b1", **isi)
    assert kata in gen_data_error(g)
    with pytest.raises(ValueError, match="G-9"):
        Network.from_dict(Network(gens=[g]).to_dict())


def test_gen_data_error_batas_sah():
    from nusagrid.core.model import Gen, gen_data_error

    g = Gen("G-9", "uji", "bess", 10.0, 2026, None, "b1", eff=1.0, soc_min=0.0, soc_max=1.0, soc0=1.0, pf_g=-1.0,
            qv_q=0.0, bs_mode="jadwal", q_mode="pf")
    assert gen_data_error(g) is None
    # SOC awal kosong tidak dinilai terhadap batas yang diisi pengguna
    g.soc_min, g.soc_max, g.soc0 = 0.6, 0.8, None
    assert gen_data_error(g) is None


def test_konstanta_tahap3():
    from nusagrid.core import constants as c

    assert c.BESS_DEFAULTS == {"eff": 0.90, "soc_min": 0.10, "soc_max": 0.90, "soc0": 0.50}
    assert c.BESS_HOURS_TYPICAL == 2.0 and c.QV_DEFAULTS == {"qv_v1": 0.97, "qv_v2": 1.03, "qv_q": 0.33}
    assert c.BS_MODES == ("jadwal", "pangkas") and c.Q_MODES == ("pf", "qv")

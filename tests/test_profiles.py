"""Pustaka profil tipikal, kalender 8.760 jam, dan penugasan profil per elemen."""
import numpy as np
import pytest

from nusagrid.core import profiles
from nusagrid.core.model import Gen, Load, Network
from nusagrid.core.profiles import Profile
from nusagrid.core.sample import init_model


def test_pustaka_tipikal_faktor():
    assert set(profiles.TYPICAL) == {"tip-campuran", "tip-rumah", "tip-komersial", "tip-industri", "tip-pv", "tip-angin"}
    seri = {}
    for pid, p in profiles.TYPICAL.items():
        assert p.id == pid and p.kind == ("pembangkit" if pid in ("tip-pv", "tip-angin") else "beban")
        v = seri[pid] = profiles.hourly(p, 2030)
        assert v.shape == (profiles.HOURS,) and v.dtype == np.float64
        assert v.min() >= 0.0 and v.max() <= 1.0
        if p.kind == "beban":
            assert v.max() == 1.0
    faktor_beban = {"tip-campuran": (0.65, 0.75), "tip-rumah": (0.55, 0.70), "tip-komersial": (0.50, 0.70),
                    "tip-industri": (0.80, 0.92)}
    for pid, (lo, hi) in faktor_beban.items():
        assert lo <= seri[pid].mean() / seri[pid].max() <= hi, pid
    assert 0.15 <= seri["tip-pv"].mean() <= 0.19
    assert 0.27 <= seri["tip-angin"].mean() <= 0.33

    pv = seri["tip-pv"].reshape(365, 24)
    assert not pv[:, :6].any() and not pv[:, 19:].any()
    assert (pv.argmax(axis=1) == 12).all()
    campuran = seri["tip-campuran"].reshape(365, 24)
    assert set(campuran.argmax(axis=1)) <= {18, 19, 20}
    # lembah harian relatif terhadap puncak hari itu, pada jam 03-05
    assert set(campuran.argmin(axis=1)) <= {3, 4, 5}
    lembah = campuran.min(axis=1) / campuran.max(axis=1)
    assert lembah.min() >= 0.50 and lembah.max() <= 0.60


def test_kalender_kabisat():
    assert profiles.hour_index(2028, 1, 1) == 0
    assert profiles.hour_index(2028, 3, 1) == 1416
    assert profiles.hour_label(2028, 1416) == "Rab 1 Mar 00:00"
    assert profiles.hour_label(2028, 1415) == "Sen 28 Feb 23:00"
    assert profiles.hour_label(2030, 8759) == "Sel 31 Des 23:00"
    with pytest.raises(ValueError):
        profiles.hour_index(2028, 2, 29)
    for h in (-1, 8760):
        with pytest.raises(ValueError):
            profiles.hour_label(2028, h)
    for year in (2028, 2030):
        assert profiles.hourly(profiles.TYPICAL["tip-campuran"], year).shape == (8760,)


def test_jenis_hari():
    p = Profile("P1", "uji", "beban", day=((1.0,) * 24, (0.5,) * 24))
    v = profiles.hourly(p, 2030)
    jumat, sabtu = profiles.hour_index(2030, 1, 4), profiles.hour_index(2030, 1, 5)
    assert (v[jumat:jumat + 24] == 1.0).all() and (v[sabtu:sabtu + 24] == 0.5).all()


def test_faktor_bulan_dan_jam_langsung():
    bulan = tuple(m / 12 for m in range(1, 13))
    v = profiles.hourly(Profile("P1", "uji", "beban", day=((1.0,) * 24, (1.0,) * 24), month=bulan), 2028)
    assert v[0] == 1 / 12 and v[1415] == 2 / 12 and v[1416] == 3 / 12 and v[-1] == 1.0
    jam = tuple(range(8760))
    assert (profiles.hourly(Profile("P2", "uji", "beban", hours=jam), 2028) == np.arange(8760)).all()


def test_profil_tak_berubah_dan_bentuknya_diperiksa():
    p = Profile("P1", "uji", "beban", day=[[1] * 24, [0] * 24], month=[1] * 12)
    assert p.day == ((1.0,) * 24, (0.0,) * 24) and p.month == (1.0,) * 12 and hash(p)
    baris = ((1.0,) * 24, (1.0,) * 24)
    for kw in ({}, {"day": baris, "hours": (1.0,) * 8760}, {"day": baris[:1]}, {"day": (baris[0], (1.0,) * 23)},
               {"hours": (1.0,) * 8759}, {"day": baris, "month": (1.0,) * 11}):
        with pytest.raises(ValueError):
            Profile("P1", "uji", "beban", **kw)


def _net():
    datar = ((1.0,) * 24, (1.0,) * 24)
    net = Network()
    net.profiles = {"P1": Profile("P1", "beban uji", "beban", day=datar),
                    "G1": Profile("G1", "pembangkit uji", "pembangkit", day=datar)}
    return net


def _load(prof=None):
    return Load("D1", "beban", "b1", 10.0, 0.9, prof=prof)


def _gen(tp, prof=None):
    return Gen("G-1", "pembangkit", tp, 10.0, 2026, None, "b1", prof=prof)


def test_lookup_model_dulu_lalu_tipikal():
    net = _net()
    assert profiles.lookup(net, "P1") is net.profiles["P1"]
    assert profiles.lookup(net, "tip-pv") is profiles.TYPICAL["tip-pv"]
    assert profiles.lookup(net, "X") is None and profiles.lookup(Network(), "P1") is None


def test_assigned_bawaan():
    net = _net()
    assert profiles.assigned(net, "load", _load()) == ("tip-campuran", "tipikal")
    assert profiles.assigned(net, "load", _load("P1")) == ("P1", "elemen")
    assert profiles.assigned(net, "load", _load("tip-rumah")) == ("tip-rumah", "elemen")
    assert profiles.assigned(net, "load", _load("X")) == ("tip-campuran", "tidak-dikenal")
    assert profiles.assigned(net, "load", _load("G1")) == ("tip-campuran", "tidak-dikenal")
    assert profiles.assigned(net, "gen", _gen("solar")) == ("tip-pv", "tipikal")
    assert profiles.assigned(net, "gen", _gen("wind")) == ("tip-angin", "tipikal")
    assert profiles.assigned(net, "gen", _gen("coal")) == (None, "tanpa")
    assert profiles.assigned(net, "gen", _gen("coal", "G1")) == ("G1", "elemen")
    assert profiles.assigned(net, "gen", _gen("solar", "P1")) == ("tip-pv", "tidak-dikenal")
    assert profiles.assigned(net, "gen", _gen("coal", "X")) == (None, "tidak-dikenal")
    assert profiles.assigned(net, "gen", _gen("bess", "G1")) == (None, "tanpa")
    net.load_prof = "P1"
    assert profiles.assigned(net, "load", _load()) == ("P1", "model")
    net.load_prof = "G1"
    assert profiles.assigned(net, "load", _load()) == ("tip-campuran", "tidak-dikenal")


def test_profil_kosong_tidak_mengubah_sidik_model():
    from nusagrid.engine.postprocess import model_hash

    net = init_model()
    h, d = model_hash(net), net.to_dict()
    net.profiles = {}
    assert model_hash(net) == h and net.to_dict() == d


def _model_10_profil():
    """Model contoh dengan sepuluh profil 8.760 jam, satu profil harian, dan profil beban model."""
    net = init_model()
    net.profiles = {
        f"P{k}": Profile(f"P{k}", f"profil {k}", "beban" if k % 2 else "pembangkit",
                         hours=tuple(((h * (k + 3)) % 997) / 996 for h in range(8760)))
        for k in range(10)
    }
    net.profiles["H1"] = Profile("H1", "harian é", "beban", day=((0.5,) * 24, (0.25,) * 24), month=(1.0,) * 12)
    net.load_prof = "P1"
    return net


def test_sidik_profil_disimpan(monkeypatch):
    """Sidik profil disimpan di objek profil: panggilan `model_hash` berikutnya tidak menyusun ulang profil 8.760 jam,
    dan nilainya sama dengan sidik main 6643dd9 untuk model yang sama."""
    from nusagrid.engine.postprocess import model_hash

    calls = []
    real = profiles._canonical

    def counted(p):
        calls.append(p.id)
        return real(p)

    monkeypatch.setattr(profiles, "_canonical", counted)
    net = _model_10_profil()
    # dihitung dengan kode main 6643dd9 (git worktree sementara), sebelum sidik profil disimpan
    assert model_hash(net) == "2c01da8042c8"
    assert sorted(calls) == sorted(net.profiles)
    assert model_hash(net) == "2c01da8042c8" and model_hash(net.fork()) == "2c01da8042c8"
    assert len(calls) == len(net.profiles)  # tidak dihitung ulang, juga pada salinan model
    other = _model_10_profil()
    other.profiles["P3"] = Profile("P3", "profil 3", "beban", hours=(0.5,) * 8760)
    assert model_hash(other) != "2c01da8042c8"


# ------------------------------------------------------------------ profil BESS (tahap 3)
def _net_bess():
    net = _net()
    net.profiles["B1"] = Profile("B1", "jadwal BESS", "bess", day=((-0.5,) * 24, (0.8,) * 24))
    return net


def test_jenis_profil_bess():
    assert profiles.PROFILE_KINDS == ("beban", "pembangkit", "bess")
    assert not any(p.kind == "bess" for p in profiles.TYPICAL.values())


@pytest.mark.parametrize("mode, pid, hasil", [
    ("jadwal", "B1", ("B1", "elemen")),
    ("jadwal", "G1", (None, "tidak-dikenal")),
    ("jadwal", "X", (None, "tidak-dikenal")),
    ("jadwal", None, (None, "tanpa")),
    ("pangkas", "B1", (None, "tanpa")),
    (None, "B1", (None, "tanpa")),
])
def test_assigned_bess(mode, pid, hasil):
    g = _gen("bess", pid)
    g.bs_mode = mode
    assert profiles.assigned(_net_bess(), "gen", g) == hasil


def test_profil_bess_tidak_dipakai_elemen_lain():
    net = _net_bess()
    assert profiles.assigned(net, "gen", _gen("solar", "B1")) == ("tip-pv", "tidak-dikenal")
    assert profiles.assigned(net, "load", _load("B1")) == ("tip-campuran", "tidak-dikenal")


def test_profile_from_row_negatif_hanya_bess():
    row = {"nm": "x", "kind": "bess", "day": [[-1.2] * 24, [0.8] * 24], "month": [-1.0] * 12}
    assert profiles.profile_from_row("x", row).day[0][0] == -1.2
    assert profiles.profile_from_row("x", {"kind": "bess", "hours": [-0.5] * 8760}).hours[0] == -0.5
    for kind in ("beban", "pembangkit"):
        with pytest.raises(ValueError, match="negatif"):
            profiles.profile_from_row("x", dict(row, kind=kind))


@pytest.mark.parametrize("row", [[1, 2], None, "teks"])
def test_profile_from_row_bukan_kamus(row):
    with pytest.raises(ValueError, match="bukan"):
        profiles.profile_from_row("x", row)


def test_bess_clip():
    out, clipped = profiles.bess_clip(np.array([-1.2, -1.0, 0.5, 1.0, 1.3]))
    assert out.tolist() == [-1.0, -1.0, 0.5, 1.0, 1.0] and clipped
    out, clipped = profiles.bess_clip((-1.0, 0.8, 1.0))
    assert out.tolist() == [-1.0, 0.8, 1.0] and not clipped

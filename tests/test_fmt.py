"""Format angka: hasil harus sama dengan fm() dan parseNum() pada prototipe."""
import math

import pytest

from nusagrid.fmt import fm, fm_i, kv_text, parse_num, same_kv


def test_fm_cocok_prototipe(golden):
    for c in golden["fm"]:
        assert fm(c["v"], c["d"]) == c["out"], (c["v"], c["d"])


def test_fm_kosong_dan_tak_hingga():
    assert fm(None) == "–"
    assert fm(float("nan")) == "–"
    assert fm(float("inf")) == "–"
    assert fm("abc") == "–"


def test_fm_contoh():
    assert fm(1234.5, 1) == "1.234,5"
    assert fm(-1234.5, 1) == "−1.234,5"
    assert fm(-0.004, 2) == "0,00"  # minus dibuang bila hasil pembulatan nol
    assert fm(2.5, 0) == "3"  # tengah dibulatkan ke atas seperti toFixed JavaScript
    assert fm(1578, 0) == "1.578"


# penyimpangan yang disengaja dari prototipe (lihat parse_num): kelompok ribuan tidak berawalan nol
DEVIASI_PARSE = {"0.119": 0.119, "0.001": 0.001, "00.123": 0.123}


def test_parse_cocok_prototipe(golden):
    for c in golden["parse"]:
        if c["s"] in DEVIASI_PARSE:
            assert parse_num(c["s"]) == pytest.approx(DEVIASI_PARSE[c["s"]])
            continue
        try:
            got = parse_num(c["s"])
        except ValueError:
            got = "NaN"
        exp = c["out"]
        if exp == "NaN" or exp is None:
            assert got == exp, c["s"]
        else:
            assert got == pytest.approx(exp), c["s"]


def test_parse_minus_unicode():
    assert parse_num("−3,2") == -3.2


def test_parse_tolak_garis_bawah_dan_nan():
    for s in ("1_000", "nan", "inf", "0x10"):
        with pytest.raises(ValueError):
            parse_num(s)


def test_fm_i():
    assert fm_i(None, 1) == ""
    assert fm_i(float("nan"), 1) == ""
    assert fm_i(2026.0, 0, year=True) == "2026"
    assert fm_i(12.34, 1) == "12,3"
    assert math.isclose(parse_num(fm(1234.567, 3)), 1234.567)


def test_kv_text():
    assert kv_text(150) == "150"
    assert kv_text(150.0) == "150"
    assert kv_text(13.8) == "13,8"
    assert kv_text(0.4) == "0,4"
    assert kv_text(34.5) == "34,5"
    assert kv_text(None) == "–"


def test_same_kv():
    assert same_kv(150, 150.0)
    assert same_kv(13.8, 13.8 + 1e-9)
    assert not same_kv(13.8, 14)

from pathlib import Path

import pytest

from nusagrid.core import matpower as mp
from nusagrid.core.matpower import MpcError, parse_mpc

DATA = Path(__file__).parent / "data" / "matpower"


def _read(name):
    return parse_mpc((DATA / name).read_text(encoding="utf-8"), name=name)


def test_parse_case14():
    c = _read("case14.m")
    assert (len(c.bus), len(c.gen), len(c.branch)) == (14, 5, 20)
    assert c.base_mva == 100
    assert c.bus[0][mp.BUS_TYPE] == 3
    assert c.bus[0][mp.VM] == 1.06
    assert c.bus[3][mp.QD] == -3.9
    assert c.bus_name is not None and len(c.bus_name) == 14


def test_parse_case118():
    c = _read("case118.m")
    assert (len(c.bus), len(c.gen), len(c.branch)) == (118, 54, 186)
    assert c.bus_name is not None and len(c.bus_name) == 118


def test_parse_case_ieee30():
    c = _read("case_ieee30.m")
    assert (len(c.bus), len(c.branch)) == (30, 41)


MINI = """function mpc = casemini
mpc.version = '2';
mpc.baseMVA = 1e2;  % basis
mpc.bus = [
    1  3  0  0  0  0  1  1.0 0 110 1 1.1 0.9  1 2 3 4;  % bus 1 dengan 4 kolom tambahan
    2  1  1e-3 5 0 0 1 1.0 0 110 1 1.1 ...
       0.9 7 8 9 10  % lanjutan
];
mpc.gen = [ 1 10 0 5 -5 1 100 1 20 0 ];
mpc.branch = [
    1 2 0.01 0.1 0 0 0 0 0 0 1
    1 2 0.02 0.2 0 0 0 0 0 0 1
];
mpc.gencost = [
    2 0 0 3 0.1 5 0;
];
mpc.bus_name = {'A'; 'B'};
"""


def test_parse_variasi_format():
    c = parse_mpc(MINI)
    assert c.name == "casemini"
    assert c.base_mva == 100.0
    assert len(c.bus) == 2 and len(c.bus[0]) == 17
    assert c.bus[1][mp.PD] == pytest.approx(1e-3)
    assert c.bus[1][mp.VMIN] == 0.9
    assert len(c.bus[1]) == 17
    assert c.gen == [[1, 10, 0, 5, -5, 1, 100, 1, 20, 0]]
    assert len(c.branch) == 2
    assert c.bus_name == ["A", "B"]


def test_parse_komentar_dalam_string_dan_tanpa_nama():
    t = MINI.replace("{'A'; 'B'}", "{'A%1'; 'B'}")
    assert parse_mpc(t, name="x").bus_name == ["A%1", "B"]
    assert parse_mpc(t, name="x").name == "x"


def test_parse_berkas_rusak():
    with pytest.raises(MpcError, match="mpc.bus"):
        parse_mpc("mpc.version = '2';\nmpc.baseMVA = 100;\nmpc.gen = [1 2 3 4 5 6 7 8 9 10];\n")
    kurang = MINI.replace("2  1  1e-3 5 0 0 1 1.0 0 110 1 1.1 ...\n       0.9 7 8 9 10", "2 1 0 0 0 0 1 1 0")
    with pytest.raises(MpcError, match=r"Baris 2 mpc.bus hanya punya 9 kolom \(minimal 13\)"):
        parse_mpc(kurang)
    with pytest.raises(MpcError, match=r"Nilai 'abc' di mpc.branch baris 2 bukan angka"):
        parse_mpc(MINI.replace("0.02 0.2", "abc 0.2"))
    with pytest.raises(MpcError, match="versi|Versi"):
        parse_mpc(MINI.replace("'2'", "'1'"))
    with pytest.raises(MpcError, match="baseMVA"):
        parse_mpc("mpc.bus = [1];")
    with pytest.raises(MpcError, match="bus_name"):
        parse_mpc(MINI.replace("'A'; 'B'", "'A'"))

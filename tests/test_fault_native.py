"""Penyelesai gangguan satu titik pada jaringan urutan (engine/fault_native.py), diuji pada `FaultCase` buatan tangan
tanpa pandapower: rumus tertutup tiap jenis gangguan, hukum arus Kirchhoff di titik gangguan, jaringan tanpa jalur
urutan nol, impedansi gangguan sangat besar, sumber arus, geser fasa trafo, dan pemakaian ulang faktor LU."""
import warnings

import numpy as np
import pytest
from scipy import sparse

from nusagrid.engine import fault_native
from nusagrid.engine.fault_case import FaultCase, ISource, SeqBranch, VSource, _series, _shunts
from nusagrid.engine.fault_native import KINDS, solve_fault
from nusagrid.engine.typical import TypicalLog
from nusagrid.engine.unbalanced_native import C

KV = 20.0
BASE = 100.0
ZB = KV**2 / BASE


def make_case(n, branches, vsources, isources=(), fault_bus=0, hidden=(), c=1.1):
    """branches: (f, t, (M0, M1, M2)) cabang bernama; hidden: (f, t, (M0, M1, M2)) cabang tanpa baris Yf/Yt."""
    Y, Yf, Yt = [], [], []
    m = len(branches)
    for s in range(3):
        A = np.zeros((n, n), dtype=complex)
        for v in vsources:
            A[v.at0 if s == 0 else v.at, v.at0 if s == 0 else v.at] += v.y[s]
        F = np.zeros((m, n), dtype=complex)
        T = np.zeros((m, n), dtype=complex)
        for i, (f, t, mats) in enumerate(list(branches) + list(hidden)):
            M = mats[s]
            A[np.ix_([f, t], [f, t])] += M
            if i < m:
                F[i, [f, t]] = M[0]
                T[i, [f, t]] = M[1]
        Ys = sparse.csc_matrix(A)
        Ys.eliminate_zeros()
        Y.append(Ys)
        Yf.append(sparse.csr_matrix(F))
        Yt.append(sparse.csr_matrix(T))
    brs = [SeqBranch("line", f"L{i}", "", 0, f, t) for i, (f, t, _) in enumerate(branches)]
    return FaultCase(
        [f"B{i}" for i in range(n)], [f"B{i}" for i in range(n)], np.full(n, KV), np.full(n, c), tuple(Y), tuple(Yf),
        tuple(Yt), brs, list(vsources), list(isources), BASE, fault_bus, TypicalLog(),
    )


def line(z1, z0, b0=0.0):
    """Saluran: seri z1 (urutan 1 dan 2) dan z0, susceptansi urutan nol b0 dibagi dua di kedua ujung."""
    m1 = _series(z1)
    return (_shunts(0.5j * b0, 0.5j * b0, 1.0 / z0), m1, m1)


def trafo_ynd(z1, shift):
    """Trafo YNd: urutan nol shunt di sisi f (YN), sisi t (D) terbuka; geser fasa +shift / -shift."""
    return (_shunts(1.0 / z1, 0.0), _series(z1, shift), _series(z1, -shift))


def grid(at, zs0, zs1, zs2, gen="G", at0=None):
    return VSource(gen, at, at if at0 is None else at0, (1.0 / zs0, 1.0 / zs1, 1.0 / zs2))


ZS = (0.02 + 0.3j, 0.01 + 0.1j, 0.012 + 0.11j)  # Z0, Z1, Z2 sumber
ZL1, ZL0 = 0.05 + 0.08j, 0.15 + 0.25j


def radial():
    return make_case(2, [(0, 1, line(ZL1, ZL0))], [grid(0, *ZS)], fault_bus=1)


def rel(a, b):
    return np.max(np.abs(np.asarray(a) - np.asarray(b))) / max(np.max(np.abs(np.asarray(b))), 1e-300)


def arriving(case, sol, k):
    """Arus urutan (3,) yang tiba di bus k lewat cabang bernama (arus Yf/Yt masuk cabang dari bus, dibalik tanda)."""
    out = np.zeros(3, dtype=complex)
    for i, br in enumerate(case.branches):
        if br.f == k:
            out -= sol.i_f[:, i]
        if br.t == k:
            out -= sol.i_t[:, i]
    return out


@pytest.mark.parametrize("zf_ohm", [0j, 5 + 2j])
def test_rumus_empat_jenis_gangguan(zf_ohm):
    case = radial()
    z0, z1, z2 = ZS[0] + ZL0, ZS[1] + ZL1, ZS[2] + ZL1
    zf = zf_ohm / ZB
    e = 1.1
    zg = z0 + 3 * zf
    i1 = e / (z1 + z2 * zg / (z2 + zg))
    expected = {
        "3ph": [0, e / (z1 + zf), 0],
        "2ph": [0, e / (z1 + z2 + zf), -e / (z1 + z2 + zf)],
        "2ph_g": [-i1 * z2 / (z2 + zg), i1, -i1 * zg / (z2 + zg)],
        "1ph": [e / (z0 + z1 + z2 + 3 * zf)] * 3,
    }
    for kind in KINDS:
        sol = solve_fault(case, kind, zf_ohm)
        assert rel(sol.i_seq, expected[kind]) < 1e-9, kind
        assert rel(sol.i_abc, C.T @ np.array(expected[kind], dtype=complex)) < 1e-9, kind
        assert not sol.floating0
    s3 = solve_fault(case, "3ph", zf_ohm)
    assert s3.ikss_iec_pu == pytest.approx(abs(e / (z1 + zf)), rel=1e-12)
    s1 = solve_fault(case, "1ph", zf_ohm)
    assert s1.ikss_iec_pu == pytest.approx(3 * abs(e / (z0 + z1 + z2 + 3 * zf)), rel=1e-12)
    s2 = solve_fault(case, "2ph", zf_ohm)
    assert s2.ikss_iec_pu == pytest.approx(np.sqrt(3) * abs(e / (z1 + z2 + zf)), rel=1e-12)
    sg = solve_fault(case, "2ph_g", zf_ohm)
    assert sg.ikss_iec_pu == pytest.approx(np.max(np.abs(sg.i_abc)), rel=1e-12)


def meshed():
    """4 bus model + terminal tersembunyi (bus 4) mesin di bus 1. Jaringan luar di bus 0, mesin di bus 1 (YNd step-up:
    y0 di bus 1, impedansi seri bus 1 - bus 4 sebagai cabang tersembunyi). Saluran dengan C0."""
    lines = [
        (0, 1, line(0.04 + 0.09j, 0.12 + 0.3j, 2e-3)),
        (1, 2, line(0.03 + 0.07j, 0.10 + 0.2j, 1e-3)),
        (2, 3, line(0.05 + 0.10j, 0.15 + 0.3j)),
        (3, 0, line(0.02 + 0.06j, 0.07 + 0.2j, 5e-4)),
        (1, 3, line(0.06 + 0.12j, 0.20 + 0.4j)),
    ]
    zt = 0.01 + 0.12j
    gsu = (np.zeros((2, 2), dtype=complex), _series(zt), _series(zt))
    srcs = [grid(0, *ZS, gen="EG"), VSource("SG", 4, 1, (1.0 / zt, 1.0 / (0.005 + 0.2j), 1.0 / (0.005 + 0.2j)))]
    return lines, srcs, [(1, 4, gsu)]


@pytest.mark.parametrize("kind", KINDS)
def test_kcl_di_titik_gangguan(kind):
    lines, srcs, hidden = meshed()
    for k in (1, 2):
        case = make_case(5, lines, srcs, fault_bus=k, hidden=hidden)
        sol = solve_fault(case, kind, 3 + 1j)
        seq = arriving(case, sol, k)
        if k == 1:  # mesin: urutan 1 dan 2 lewat step-up dari terminal, urutan 0 lewat shunt YN di bus 1
            seq = seq + sol.i_vsrc[:, 1]
        assert rel(C.T @ seq, sol.i_abc) < 1e-6, (kind, k)
        assert np.all(np.isfinite(sol.v_seq)) and sol.v_seq.shape == (3, 5)
        assert sol.i_f.shape == sol.i_t.shape == (3, 5)
        assert sol.i_vsrc.shape == (3, 2)
        # jaringan luar: arus sumber = arus yang masuk cabang-cabangnya di bus 0
        out0 = -arriving(case, sol, 0)
        assert rel(sol.i_vsrc[:, 0], out0) < 1e-6, (kind, k)


def test_tanpa_jalur_urutan_nol():
    zt = 0.01 + 0.1j
    case = make_case(3, [(0, 1, trafo_ynd(zt, 0.0)), (1, 2, line(ZL1, ZL0))], [grid(0, *ZS)], fault_bus=2)
    with warnings.catch_warnings(), np.errstate(all="raise"):
        warnings.simplefilter("error")
        s1 = solve_fault(case, "1ph", 5 + 2j)
        sg = solve_fault(case, "2ph_g", 5 + 2j)
        s2 = solve_fault(case, "2ph", 0j)
    assert s1.floating0 and sg.floating0
    assert np.all(np.abs(s1.i_abc) == 0) and np.all(s1.i_seq == 0)
    assert s1.ikss_iec_pu == 0.0
    assert np.all(np.isfinite(s1.v_seq)) and np.all(np.isfinite(s1.i_f))
    assert rel(sg.i_seq, s2.i_seq) < 1e-12
    assert rel(sg.i_abc, s2.i_abc) < 1e-12


def test_kapasitansi_c0_bukan_mengambang():
    """Ruling F: sisi D dengan kapasitansi C0 saluran punya jalur urutan nol (kapasitif), bukan mengambang."""
    zt = 0.01 + 0.1j
    case = make_case(3, [(0, 1, trafo_ynd(zt, 0.0)), (1, 2, line(ZL1, ZL0, 1e-2))], [grid(0, *ZS)], fault_bus=2)
    sol = solve_fault(case, "1ph")
    assert not sol.floating0
    assert 0 < abs(sol.i_seq[0]) < 0.1


def test_zf_sangat_besar():
    lines, srcs, hidden = meshed()
    case = make_case(5, lines, srcs, fault_bus=2, hidden=hidden)
    for kind in KINDS:
        sol = solve_fault(case, kind, 1e6 + 0j)
        for arr in (sol.i_seq, sol.i_abc, sol.v_seq, sol.i_f, sol.i_t, sol.i_vsrc):
            assert np.all(np.isfinite(arr)), kind
        if kind == "2ph_g":
            # Zf hanya di jalur ke tanah: b-c tetap terhubung langsung, sehingga hasilnya mendekati 2ph dengan Zf = 0
            assert abs(sol.i_seq[0]) < 1e-3
            assert rel(sol.i_abc, solve_fault(case, "2ph").i_abc) < 1e-3
            continue
        assert np.max(np.abs(sol.i_abc)) < 1e-3, kind
        assert np.max(np.abs(sol.i_f)) < 1e-3, kind
        assert np.max(np.abs(sol.i_vsrc)) < 1e-3, kind
        assert sol.ikss_iec_pu < 1e-3, kind


def test_sumber_arus_menambah_arus():
    lines, srcs, hidden = meshed()
    k, j, i_pu = 2, 3, 0.4
    base = make_case(5, lines, srcs, fault_bus=k, hidden=hidden)
    with_inv = make_case(5, lines, srcs, [ISource("PV", j, i_pu)], fault_bus=k, hidden=hidden)
    Z1 = np.linalg.inv(base.Y[1].toarray())
    delta = solve_fault(with_inv, "3ph").ikss_iec_pu - solve_fault(base, "3ph").ikss_iec_pu
    assert delta == pytest.approx(abs(Z1[k, j] / Z1[k, k]) * i_pu, rel=1e-9)
    # fasor: tegangan Thevenin = c + Z1[k, j] (-j i_pu)
    sol = solve_fault(with_inv, "3ph")
    assert sol.i_seq[1] == pytest.approx((1.1 + Z1[k, j] * -1j * i_pu) / Z1[k, k], rel=1e-9)


def test_geser_fasa_tanpa_arus_prafault():
    """Trafo dengan geser fasa: keadaan prafault tanpa arus (tegangan berputar mengikuti geser fasa), sehingga arus
    cabang dan sumber nol bila arus gangguan nol, dan arus sumber sama dengan arus yang masuk trafo."""
    zt = 0.01 + 0.1j
    for shift in (30.0, 150.0, -30.0):
        case = make_case(3, [(0, 1, trafo_ynd(zt, shift)), (1, 2, line(ZL1, ZL0))], [grid(0, *ZS)], fault_bus=2)
        far = solve_fault(case, "3ph", 1e9 + 0j)
        assert np.max(np.abs(far.i_f)) < 1e-6 and np.max(np.abs(far.i_vsrc)) < 1e-6, shift
        sol = solve_fault(case, "2ph")
        assert rel(sol.i_vsrc[:, 0], sol.i_f[:, 0]) < 1e-9, shift
        assert rel(C.T @ arriving(case, sol, 2), sol.i_abc) < 1e-9, shift
        assert abs(sol.i_seq[1]) == pytest.approx(1.1 / abs(ZS[1] + zt + ZL1 + ZS[2] + zt + ZL1), rel=1e-9)


def test_faktor_lu_dipakai_ulang(monkeypatch):
    lines, srcs, hidden = meshed()
    calls = []
    real = fault_native.splu

    def counting(A, *args, **kwargs):
        calls.append(A.shape)
        return real(A, *args, **kwargs)

    monkeypatch.setattr(fault_native, "splu", counting)
    case = make_case(5, lines, srcs, [ISource("PV", 3, 0.2)], fault_bus=1, hidden=hidden)
    solve_fault(case, "1ph")
    n_first = len(calls)
    assert n_first == 3
    other = solve_fault(case, "1ph", 2 + 1j, at=2)
    solve_fault(case, "2ph_g", at=3)
    assert len(calls) == n_first
    fresh = solve_fault(make_case(5, lines, srcs, [ISource("PV", 3, 0.2)], fault_bus=2, hidden=hidden), "1ph", 2 + 1j)
    for name in ("i_seq", "i_abc", "v_seq", "i_f", "i_t", "i_vsrc"):
        assert rel(getattr(other, name), getattr(fresh, name)) < 1e-12, name
    assert other.ikss_iec_pu == pytest.approx(fresh.ikss_iec_pu, rel=1e-12)


def test_jenis_tidak_dikenal_dan_tanpa_sumber_tegangan():
    with pytest.raises(ValueError):
        solve_fault(radial(), "3f")
    case = make_case(2, [(0, 1, line(ZL1, ZL0))], [], [ISource("PV", 0, 0.3)], fault_bus=1)
    with pytest.raises(ValueError, match="sumber arus"):
        solve_fault(case, "3ph")


def test_geser_fasa_tidak_konsisten_tetap_kcl():
    """Loop 0-1 (YNd 30 derajat), 0-2 (YNd 0 derajat), saluran 1-2: geser fasa tidak saling meniadakan. Prafault adalah
    solusi jaringan (arus sirkulasi nyata), KCL tetap berlaku, dan hal itu ditandai."""
    zt = 0.01 + 0.1j
    case = make_case(
        3, [(0, 1, trafo_ynd(zt, 30.0)), (0, 2, trafo_ynd(zt, 0.0)), (1, 2, line(ZL1, ZL0))], [grid(0, *ZS)],
        fault_bus=2,
    )
    with warnings.catch_warnings(), np.errstate(all="raise"):
        warnings.simplefilter("error")
        for kind in KINDS:
            sol = solve_fault(case, kind, 2 + 1j)
            assert sol.shift_inconsistent, kind
            scale = max(np.max(np.abs(sol.i_abc)), np.max(np.abs(sol.i_f)))  # 1ph: bus 2 tanpa jalur urutan nol, I = 0
            assert np.max(np.abs(C.T @ arriving(case, sol, 2) - sol.i_abc)) < 1e-6 * scale, kind
            assert rel(sol.i_vsrc[:, 0], -arriving(case, sol, 0)) < 1e-6, kind
            assert np.all(np.isfinite(sol.v_seq)), kind


def test_geser_fasa_konsisten_tidak_ditandai():
    lines, srcs, hidden = meshed()
    assert not solve_fault(make_case(5, lines, srcs, fault_bus=2, hidden=hidden), "3ph").shift_inconsistent
    zt = 0.01 + 0.1j
    case = make_case(3, [(0, 1, trafo_ynd(zt, 150.0)), (1, 2, line(ZL1, ZL0))], [grid(0, *ZS)], fault_bus=2)
    assert not solve_fault(case, "1ph").shift_inconsistent

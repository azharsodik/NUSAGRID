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


# ------------------------------------------------------------------ inverter mode grid code
def gc_src(at, k=1.2, in_pu=0.3, k_q=2.0, k2=0.0, gen="PV"):
    return ISource(gen, at, k * in_pu, "gridcode", k, in_pu, k_q, k2)


def iq_rumus(v1, v_pre, k=1.2, in_pu=0.3, k_q=2.0):
    return min(k_q * max(0.0, abs(v_pre) - abs(v1)), k) * in_pu


def test_gridcode_current_rumus():
    k, In = 1.2, 0.3
    gc = fault_native.gridcode_current
    with warnings.catch_warnings(), np.errstate(all="raise"):
        warnings.simplefilter("error")
        i1, i2 = gc(0.6 + 0j, 0j, 1 + 0j, k, In, 2.0, 0.0)
        assert abs(i1) == pytest.approx(min(2 * 0.4, k) * In, rel=1e-12)
        assert np.degrees(np.angle(i1)) == pytest.approx(-90.0)
        assert i2 == 0
        # arah tetap pada sudut prafault u, bukan sudut v1
        u = np.exp(-0.5j)
        i1, _ = gc(0.95 * np.exp(0.3j), 0j, u, k, In, 2.0, 0.0)
        assert i1 == pytest.approx(-1j * 0.1 * In * u, rel=1e-9)
        # tegangan nol (gangguan di terminal): Iq = k In
        i1, _ = gc(0j, 0j, u, k, In, 2.0, 0.0)
        assert i1 == pytest.approx(-1j * k * In * u, rel=1e-12)
        # dV terhadap tegangan prafault v_pre (c = 1,1): |v1| = 1,05 -> dV = 0,05
        i1, _ = gc(1.05 + 0j, 0j, 1 + 0j, k, In, 2.0, 0.0, 1.1)
        assert abs(i1) == pytest.approx(0.1 * In, rel=1e-9)
        assert gc(1.1 + 0j, 0j, 1 + 0j, k, In, 2.0, 0.0, 1.1)[0] == 0  # tanpa penurunan: tanpa arus
        assert gc(1.05 + 0j, 0j, 1 + 0j, k, In, 2.0, 0.0)[0] == 0
        # urutan negatif: |I2| = k2 |V2| In, sebagai admitansi induktif (I2 = j k2 In V2)
        i1, i2 = gc(0.9 + 0j, 0.2 + 0j, 1 + 0j, k, In, 2.0, 0.5)
        assert abs(i2) == pytest.approx(0.1 * In, rel=1e-12) and i2 == pytest.approx(1j * 0.5 * In * 0.2)
        # dipotong: |I1| + |I2| <= k In, urutan positif diutamakan
        i1, i2 = gc(0.5 + 0j, 0.8 + 0j, 1 + 0j, k, In, 2.0, 1.0)
        assert abs(i1) == pytest.approx(1.0 * In) and abs(i1) + abs(i2) == pytest.approx(k * In, rel=1e-12)
        assert np.angle(i2) == pytest.approx(np.pi / 2)
        i1, i2 = gc(0.1 + 0j, 0.5 + 0j, 1 + 0j, k, In, 2.0, 1.0)
        assert abs(i1) == pytest.approx(k * In) and i2 == 0
        # vektor
        v = np.array([0.6, 0.95, 0.0], dtype=complex)
        a1, a2 = gc(v, np.zeros(3, dtype=complex), np.ones(3, dtype=complex), np.full(3, k), np.full(3, In), 2.0, 0.0,
                    np.ones(3))
        assert np.allclose(np.abs(a1), [0.8 * In, 0.1 * In, k * In]) and np.all(a2 == 0)


def chain3(isources, fault_bus=2, z2=3.0):
    """Jaringan luar di bus 0 - saluran - bus 1 - saluran (z2 kali) - bus 2."""
    return make_case(3, [(0, 1, line(ZL1, ZL0)), (1, 2, line(z2 * ZL1, z2 * ZL0))], [grid(0, *ZS)], isources,
                     fault_bus=fault_bus)


def check_gc(case, sol, j, src, v_pre=1.1, tol=1e-6):
    """Iq inverter `src` di bus j sesuai rumus pada tegangan hasil solusi; arah -j u (u = 1 tanpa geser fasa)."""
    v = sol.v_seq[1, j]
    iq = iq_rumus(v, v_pre, src.k, src.in_pu, src.k_q)
    i = sol.i_inv[case.isources.index(src)]
    assert abs(i - (-1j * iq)) <= tol * max(1.0, src.k * src.in_pu)


def test_gridcode_tegangan_diketahui_konvergen_20():
    src = gc_src(1)
    case = chain3([src])
    sol = solve_fault(case, "3ph")
    v = sol.v_seq[1, 1]
    assert sol.converged and 1 <= sol.iterations <= 20
    assert 1.1 - 0.6 < abs(v) < 1.1  # tidak jenuh: Iq mengikuti k_q dV
    check_gc(case, sol, 1, src)
    # solusi jaringan konsisten dengan arus inverter: KCL di bus inverter dan di titik gangguan
    assert abs(-arriving(case, sol, 1)[1] - sol.i_inv[0]) < 1e-9
    assert rel(C.T @ arriving(case, sol, 2), sol.i_abc) < 1e-9
    # Ik": solusi fasor (tanpa inverter IEC) = |I1|
    assert sol.ikss_iec_pu == pytest.approx(abs(sol.i_seq[1]), rel=1e-12)
    assert abs(sol.i_inv[0]) < src.k * src.in_pu - 1e-3


@pytest.mark.parametrize("kind", KINDS)
def test_gridcode_gangguan_di_hulu_konvergen(kind):
    """Gangguan di bus hulu inverter radial (tegangan terminal = Z jalur x arus inverter): titik tetap ada karena arah
    arus tetap pada sudut prafault; hasil tidak bergantung pada batas iterasi."""
    for at, fault in ((1, 0), (2, 0), (2, 1)):
        src = gc_src(at, k2=0.5)
        case = chain3([src], fault_bus=fault, z2=1.0)
        for zf in (0j, 1 + 0.5j):
            sol = solve_fault(case, kind, zf)
            assert sol.converged and sol.iterations <= 20, (at, fault, zf, sol.iterations)
            check_gc(case, sol, at, src)
            more = solve_fault(case, kind, zf, _max_iter=200)
            assert abs(more.ikss_iec_pu - sol.ikss_iec_pu) <= 1e-5 * sol.ikss_iec_pu


def test_gridcode_terminal_tegangan_nol():
    """Review Focus 2: gangguan tepat di terminal inverter: V1 = 0, Iq = k In tanpa NaN/peringatan."""
    k, In = 1.2, 0.3
    case = chain3([gc_src(1, k, In, k2=0.5)], fault_bus=1)
    with warnings.catch_warnings(), np.errstate(all="raise"):
        warnings.simplefilter("error")
        for kind in KINDS:
            sol = solve_fault(case, kind)
            assert sol.converged and sol.iterations <= 20, kind
            for arr in (sol.i_seq, sol.v_seq, sol.i_inv, sol.i_inv2, sol.i_f):
                assert np.all(np.isfinite(arr)), kind
    sol = solve_fault(case, "3ph")
    assert abs(sol.v_seq[1, 1]) < 1e-12
    assert sol.i_inv[0] == pytest.approx(-1j * k * In, rel=1e-9) and sol.iterations == 1


IEC_CONST = {  # main 3b443d0: (i_seq, ikss, v_seq[1, 3], v_seq[2, 2], i_f[1, 2], i_vsrc[1, 1])
    "3ph": ([0j, (1.4861909822959938-1.0260814264863354j), 0j], 1.806322689208037,
            (1.0381231395595745-0.12310480782275737j), 0j, (-0.1736988815039533+0.08300812511575018j),
            (0.4558685694284091-0.2923316365281031j)),
    "2ph": ([0j, (1.2060760047605763-1.0532540295906032j), (-1.2060760047605763+1.0532540295906032j)],
            2.74697275264429, (1.0380484401335857-0.09924057312351163j), (0.12285622528277376+0.1069562593389199j),
            (-0.14149943383473307+0.08700001625240539j), (0.36312569982083487-0.2909832244962154j)),
    "2ph_g": ([(-0.2812746418980797+0.16723199937093874j), (0.9452368653963245-5.268911693879385j),
               (-0.6639622234982451+5.101679694508446j)], 9.472292781362375,
              (0.684204617598376-0.04381805655517382j), (0.5233459158442957-0.00376593129341824j),
              (-0.12438508221163902+0.5736503536120203j), (0.1234531425470406-1.6622342248574773j)),
    "1ph": ([(0.4972218766352591-0.34344125465131575j)] * 3, 1.8130348031321362,
            (1.1035912858910741-0.04501885928478472j), (-0.04150064949027589-0.04535188655101658j),
            (-0.05762492452938561+0.007372001575976839j), (0.15691777686014677-0.03255681776965689j)),
}


@pytest.mark.parametrize("kind", KINDS)
def test_gridcode_mode_iec_tidak_berubah(kind):
    lines, srcs, hidden = meshed()
    case = make_case(5, lines, srcs, [ISource("PV", 3, 0.2), ISource("WT", 2, 0.15)], fault_bus=1, hidden=hidden)
    s = solve_fault(case, kind, 2 + 1j, at=1)
    i_seq, ikss, v13, v22, if12, iv11 = IEC_CONST[kind]
    assert [complex(x) for x in s.i_seq] == i_seq
    assert s.ikss_iec_pu == ikss
    assert (complex(s.v_seq[1, 3]), complex(s.v_seq[2, 2]), complex(s.i_f[1, 2]), complex(s.i_vsrc[1, 1])) == (
        v13, v22, if12, iv11)
    assert s.iterations == 0 and s.converged and np.all(s.i_inv2 == 0)
    assert np.allclose(np.abs(s.i_inv), [0.2, 0.15])




def test_gridcode_tidak_konvergen():
    case = chain3([gc_src(1)])
    one = solve_fault(case, "3ph", _max_iter=1)
    assert not one.converged and one.iterations == 1 and one.residual > 1e-3
    # sisa konsisten dengan x yang dikembalikan: x = titik awal (k In), sisa = |f(x0) - x0|
    assert one.i_inv[0] == pytest.approx(-1j * 1.2 * 0.3)
    full = solve_fault(case, "3ph")
    assert full.converged  # parameter privat tidak tersimpan di kasus
    assert one.residual == pytest.approx(abs(abs(full.i_inv[0]) - 0.36), rel=0.5)


@pytest.mark.parametrize("kind", KINDS)
def test_kcl_gridcode(kind):
    lines, srcs, hidden = meshed()
    src = gc_src(3, k2=0.8)
    case = make_case(5, lines, srcs, [src, ISource("WT", 0, 0.1)], fault_bus=2, hidden=hidden)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        sol = solve_fault(case, kind, 1 + 0.5j)
    assert sol.converged and sol.iterations <= 20, kind
    assert rel(C.T @ arriving(case, sol, 2), sol.i_abc) < 1e-6, kind
    # bus inverter: arus yang dikeluarkan ke cabang = injeksi inverter (urutan positif dan negatif)
    out3 = -arriving(case, sol, 3)
    assert rel(out3, [0, sol.i_inv[0], sol.i_inv2[0]]) < 1e-6, kind
    u = fault_native.prefault_profile(case)
    v_pre = 1.1 * fault_native._factors(case).w[3] / u[2]
    iq = iq_rumus(sol.v_seq[1, 3], v_pre, 1.2, 0.3)
    assert abs(sol.i_inv[0] - (-1j * iq * u[3] / u[2] / abs(u[3]))) <= 1e-6, kind
    if kind != "3ph":
        assert abs(sol.i_inv2[0]) > 1e-4, kind
        i2 = 1j * 0.8 * 0.3 * sol.v_seq[2, 3]
        room = max(0.0, 0.36 - iq)
        expect = i2 if abs(i2) <= room else i2 * room / abs(i2)
        assert abs(sol.i_inv2[0] - expect) <= 1e-6, kind
    assert abs(sol.i_inv[1]) == pytest.approx(0.1)  # inverter IEC tetap


def test_gridcode_tanpa_penurunan_tegangan_konvergen_20():
    """Gangguan dengan Zf sangat besar: tegangan terminal hampir sama dengan prafault, Iq -> 0."""
    src = gc_src(1, k2=0.8)
    case = chain3([src])
    for kind in ("3ph", "2ph", "1ph"):  # 2ph_g: Zf hanya di jalur tanah, fasa b-c tetap terhubung langsung
        sol = solve_fault(case, kind, 1e4 + 0j)
        assert sol.converged and sol.iterations <= 20, kind
        assert abs(sol.i_inv[0]) < 1e-3 * 0.36, kind
        check_gc(case, sol, 1, src)


@pytest.mark.parametrize("in_pu", [0.1, 0.5, 0.8, 1.0, 3.0, 10.0])
def test_gridcode_amplop_konvergensi(in_pu):
    """Amplop: In sampai 1 pu basis sistem (k In 1,2 pu), k2 0,5, saluran hilir 3, 5, dan 10 kali (jaringan lemah)
    konvergen dalam 20 iterasi untuk semua jenis dan titik; inverter lebih besar boleh lebih lambat tetapi bila tidak
    konvergen hal itu dilaporkan (converged False)."""
    for z2 in (3.0, 5.0, 10.0):
        for at, fault in ((1, 2), (1, 0), (2, 1), (1, 1), (2, 2)):
            src = gc_src(at, in_pu=in_pu, k2=0.5)
            case = chain3([src], fault_bus=fault, z2=z2)
            for kind in KINDS:
                for zf in (0j, 2 + 1j):
                    sol = solve_fault(case, kind, zf)
                    assert np.all(np.isfinite(sol.v_seq)) and np.all(np.isfinite(sol.i_inv))
                    if in_pu <= 1.0:
                        assert sol.converged and sol.iterations <= 20, (z2, at, fault, kind, zf, sol.iterations)
                    if sol.converged:
                        check_gc(case, sol, at, src)
                    else:
                        assert sol.iterations == fault_native._MAX_ITER and sol.residual > 0


@pytest.mark.parametrize("kind", KINDS)
def test_gridcode_inverter_besar_dan_sebus_konvergen_20(kind):
    """Redaman per inverter (Newton diagonal): inverter besar In 2 pu basis sistem, dan dua inverter di bus yang sama,
    konvergen dalam 20 iterasi (skema redaman sebelumnya: dua inverter sebus sampai 33 iterasi)."""
    for at, fault in ((1, 2), (1, 0), (2, 1), (1, 1), (2, 2)):
        for zf in (0j, 2 + 1j):
            big = chain3([gc_src(at, in_pu=2.0)], fault_bus=fault)
            sol = solve_fault(big, kind, zf)
            assert sol.converged and sol.iterations <= 20, ("besar", at, fault, zf, sol.iterations)
            pair = [gc_src(at, in_pu=0.5, gen="A"), gc_src(at, in_pu=0.9, gen="B", k2=0.3)]
            case = chain3(pair, fault_bus=fault)
            sol = solve_fault(case, kind, zf)
            assert sol.converged and sol.iterations <= 20, ("sebus", at, fault, zf, sol.iterations)

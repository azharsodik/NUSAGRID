"""Mesin hitung: matriks admitansi, solver Newton-Raphson, dan kasus acuan.

Urutan keyakinan: (1) rumus analitik dua bus, (2) penyelesaian independen dengan scipy fsolve pada matriks
admitansi padat, (3) kasus IEEE 9, WSCC 9, IEEE 14 dan 30 bus dibandingkan dengan hasil acuan pandapower
(tests/data, dibuat oleh tools/extract_ieee_cases.py) dan angka terbitan yang lazim dikutip.
Perbandingan langsung dengan pandapower sebagai mesin ada di test_engine_run.py.
"""
import dataclasses
import math

import numpy as np
import pytest
from engine_cases import dense_ybus, five_bus, load_case, load_fixture, replace_g, two_bus
from scipy.optimize import fsolve

from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions, build_plan
from nusagrid.engine.admittance import branch_flows, bus_injection, build_admittance
from nusagrid.engine import native as nv
from nusagrid.engine.native import NativeEngine, solve_newton
from nusagrid.engine.schema import PQ, PV, REF, CaseError, PFCase

BENCHMARKS = ["ieee9", "wscc9", "ieee14", "ieee30"]


# ------------------------------------------------------------------ PFCase: pemeriksaan masukan
def _kw(**over):
    base = dict(
        base_mva=100.0, bus_ids=["a", "b"], base_kv=[100, 100], kind=[REF, PQ], pd=[0, 10], qd=[0, 3], gs=[0, 0], bs=[0, 0],
        vm_set=[1.0, 1.0], pg=[0, 0], f=[0], t=[1], r=[0.01], x=[0.1], b=[0], tap=[1], shift=[0],
    )
    base.update(over)
    return base


@pytest.mark.parametrize(
    "over, fragment",
    [
        (dict(kind=[PQ, PQ]), "tepat satu bus referensi"),
        (dict(kind=[REF, REF]), "tepat satu bus referensi"),
        (dict(kind=[REF, 7]), "REF, PV, atau PQ"),
        (dict(pd=[0]), "pd harus memiliki 2 elemen"),
        (dict(x=[0.1, 0.2]), "x harus memiliki 1 elemen"),
        (dict(pd=[0, float("nan")]), "bukan angka berhingga"),
        (dict(x=[float("inf")]), "bukan angka berhingga"),
        (dict(f=[0], t=[0]), "dirinya sendiri"),
        (dict(t=[5]), "di luar daftar bus"),
        (dict(r=[0.0], x=[0.0]), "impedansi nol"),
        (dict(tap=[0.0]), "Rasio tap"),
        (dict(vm_set=[1.0, -1.0]), "Tegangan bus harus positif"),
        (dict(base_mva=0.0), "Basis daya"),
        (dict(bus_ids=[], base_kv=[], kind=[], pd=[], qd=[], gs=[], bs=[], vm_set=[], pg=[], f=[], t=[], r=[], x=[], b=[], tap=[], shift=[]), "tanpa bus"),
    ],
)
def test_kasus_tidak_valid_ditolak_dengan_pesan_jelas(over, fragment):
    with pytest.raises(CaseError) as err:
        PFCase(**_kw(**over))
    assert fragment in str(err.value)


def test_kasus_valid_dinormalkan_menjadi_larik():
    case = PFCase(**_kw())
    assert case.n == 2 and case.nbr == 1
    assert case.kind.dtype.kind == "i" and case.pd.dtype == float


# ------------------------------------------------------------------ matriks admitansi
def test_ybus_jarang_sama_dengan_rakitan_padat():
    case = five_bus()
    Ybus, Yf, Yt = build_admittance(case)
    assert np.allclose(Ybus.toarray(), dense_ybus(case), atol=1e-12)
    assert Yf.shape == (case.nbr, case.n) and Yt.shape == (case.nbr, case.n)


def test_aliran_cabang_sama_dengan_rumus_pi_model():
    case = five_bus()
    V = np.array([1.02, 1.01, 0.99, 0.98, 0.97]) * np.exp(1j * np.radians([0, -2, -4, -5, -6]))
    sf, st = branch_flows(case, V)
    for k in range(case.nbr):
        f, t = int(case.f[k]), int(case.t[k])
        ys = 1 / complex(case.r[k], case.x[k])
        a = case.tap[k] * np.exp(1j * np.radians(case.shift[k]))
        yc = 1j * case.b[k] / 2
        i_f = (ys + yc) / (a * np.conj(a)) * V[f] - ys / np.conj(a) * V[t]
        i_t = -ys / a * V[f] + (ys + yc) * V[t]
        assert sf[k] == pytest.approx(V[f] * np.conj(i_f) * case.base_mva, abs=1e-9)
        assert st[k] == pytest.approx(V[t] * np.conj(i_t) * case.base_mva, abs=1e-9)


def test_injeksi_bus_sama_dengan_jumlah_aliran_keluar_ditambah_shunt():
    case = five_bus()
    V = np.array([1.02, 1.01, 0.99, 0.98, 0.97]) * np.exp(1j * np.radians([0, -2, -4, -5, -6]))
    sf, st = branch_flows(case, V)
    inj = bus_injection(case, V)
    for i in range(case.n):
        out = sum(sf[k] for k in range(case.nbr) if case.f[k] == i) + sum(st[k] for k in range(case.nbr) if case.t[k] == i)
        shunt = abs(V[i]) ** 2 * complex(case.gs[i], -case.bs[i])
        assert inj[i] == pytest.approx(out + shunt, abs=1e-9)


def test_tanpa_cabang_ybus_hanya_diagonal_shunt():
    case = PFCase(100.0, ["a"], [100], [REF], [0], [0], [0], [5.0], [1.0], [0], [], [], [], [], [], [], [])
    Ybus, Yf, Yt = build_admittance(case)
    assert Ybus.toarray() == pytest.approx(np.array([[5.0j / 100]]))
    assert Yf.shape == (0, 1) and Yt.shape == (0, 1)
    sf, st = branch_flows(case, np.array([1.0 + 0j]))
    assert len(sf) == 0 and len(st) == 0


# ------------------------------------------------------------------ rumus analitik dua bus tanpa rugi
def _analytic_two_bus(p_pu, q_pu, x, v1=1.0):
    """Tegangan bus beban dan sudutnya (derajat) pada saluran reaktif murni. Akar tegangan tinggi."""
    b = v1**2 - 2 * q_pu * x
    disc = b * b - 4 * x * x * (p_pu**2 + q_pu**2)
    v2 = math.sqrt((b + math.sqrt(disc)) / 2)
    delta = math.degrees(math.asin(p_pu * x / (v1 * v2)))
    return v2, -delta


@pytest.mark.parametrize("p, q", [(50.0, 0.0), (100.0, 30.0), (200.0, 80.0), (300.0, -50.0), (0.0, 40.0), (0.0, 0.0)])
def test_dua_bus_tanpa_rugi_cocok_rumus_analitik(p, q):
    case = two_bus(p, q, r=0.0, x=0.1, v1=1.0)
    sol = solve_newton(case)
    assert sol.converged
    v2, ang = _analytic_two_bus(p / 100, q / 100, 0.1)
    assert abs(sol.v[1]) == pytest.approx(v2, abs=1e-7)
    assert math.degrees(np.angle(sol.v[1])) == pytest.approx(ang, abs=1e-6)
    sf, st = branch_flows(case, sol.v)
    assert (sf.real + st.real)[0] == pytest.approx(0.0, abs=1e-6)  # tanpa R, tanpa rugi
    assert sf[0].real == pytest.approx(p, abs=1e-5)


def test_dua_bus_dengan_rugi_memenuhi_keseimbangan_daya():
    case = two_bus(80.0, 20.0, r=0.04, x=0.1)
    sol = solve_newton(case)
    assert sol.converged
    sf, st = branch_flows(case, sol.v)
    i2 = abs(sf[0]) ** 2 / 100**2 / abs(sol.v[0]) ** 2  # |I|^2 pada basis daya
    assert (sf.real + st.real)[0] == pytest.approx(0.04 * i2 * 100, rel=1e-6)
    assert -st[0] == pytest.approx(complex(80.0, 20.0), abs=1e-5)


def test_kemampuan_penyaluran_maksimum_dan_di_luar_batas():
    # Beban faktor daya 1 pada reaktansi 0,1 pu: P maksimum = V1^2 / 2x = 500 MW, tegangan saat itu V1 / akar 2.
    at_nose = solve_newton(two_bus(500.0))
    assert at_nose.converged and abs(at_nose.v[1]) == pytest.approx(1 / math.sqrt(2), abs=2e-4)
    beyond = solve_newton(two_bus(505.0))
    assert not beyond.converged
    assert beyond.suspect == 1  # bus beban dengan galat terbesar
    assert beyond.message
    assert len(beyond.log) == 2 and "langkah penuh" in beyond.log[0] and "langkah teredam" in beyond.log[1]
    assert all("gagal" in line for line in beyond.log)


# ------------------------------------------------------------------ penyelesaian independen (fsolve pada Ybus padat)
def _fsolve_reference(case: PFCase) -> np.ndarray:
    Y = dense_ybus(case)
    kind = case.kind
    pq, pv = np.flatnonzero(kind == PQ), np.flatnonzero(kind == PV)
    ref = int(np.flatnonzero(kind == REF)[0])
    ang_idx = np.r_[pv, pq]
    p_sched = (np.where(kind == PV, case.pg, 0.0) - case.pd) / case.base_mva
    q_sched = -case.qd / case.base_mva

    def voltages(z):
        vm = np.where(kind == PQ, 1.0, case.vm_set)
        va = np.zeros(case.n)
        va[ang_idx] = z[: len(ang_idx)]
        vm[pq] = z[len(ang_idx):]
        return vm * np.exp(1j * va)

    def residual(z):
        V = voltages(z)
        S = V * np.conj(Y @ V)
        return np.r_[S.real[ang_idx] - p_sched[ang_idx], S.imag[pq] - q_sched[pq]]

    z0 = np.r_[np.zeros(len(ang_idx)), np.ones(len(pq))]
    z, info, ier, msg = fsolve(residual, z0, xtol=1e-13, full_output=True)
    assert ier == 1, msg
    assert ref not in ang_idx
    return voltages(z)


def test_lima_bus_dengan_tap_pergeseran_fase_dan_shunt_cocok_fsolve():
    case = five_bus()
    sol = solve_newton(case)
    assert sol.converged
    ref_v = _fsolve_reference(case)
    assert np.abs(sol.v - ref_v).max() < 1e-8
    # bus PV dan slack mempertahankan setpoint tegangan, slack berada pada sudut nol
    assert abs(sol.v[0]) == pytest.approx(1.02, abs=1e-12) and np.angle(sol.v[0]) == pytest.approx(0.0, abs=1e-12)
    assert abs(sol.v[1]) == pytest.approx(1.01, abs=1e-12)


@pytest.mark.parametrize("name", BENCHMARKS)
def test_kasus_acuan_cocok_fsolve_independen(name):
    case = load_case(name)
    sol = solve_newton(case)
    assert sol.converged
    assert np.abs(sol.v - _fsolve_reference(case)).max() < 1e-7


# ------------------------------------------------------------------ kasus acuan dengan hasil pandapower
@pytest.mark.parametrize("name", BENCHMARKS)
def test_kasus_acuan_tegangan_daya_slack_dan_aliran_cabang(name):
    d = load_fixture(name)
    case = load_case(name)
    sol = solve_newton(case)
    assert sol.converged and sol.iterations <= 6 and sol.residual <= 1e-8
    ref = d["ref"]
    assert np.abs(np.abs(sol.v) - ref["vm"]).max() < 1e-7
    assert np.abs(np.degrees(np.angle(sol.v)) - ref["va_deg"]).max() < 1e-5
    sf, st = branch_flows(case, sol.v)
    assert np.abs(sf.real - ref["branch_pf_mw"]).max() < 1e-4
    assert np.abs(sf.imag - ref["branch_qf_mvar"]).max() < 1e-4
    assert np.abs(st.real - ref["branch_pt_mw"]).max() < 1e-4
    assert np.abs(st.imag - ref["branch_qt_mvar"]).max() < 1e-4
    assert (sf.real + st.real).sum() == pytest.approx(ref["loss_mw"], abs=1e-4)
    slack = int(np.flatnonzero(case.kind == REF)[0])
    s = bus_injection(case, sol.v)[slack] + complex(case.pd[slack], case.qd[slack])
    assert s.real == pytest.approx(ref["slack_p_mw"], abs=1e-4)
    assert s.imag == pytest.approx(ref["slack_q_mvar"], abs=1e-4)


@pytest.mark.parametrize("name", BENCHMARKS)
def test_kasus_acuan_keseimbangan_daya_seluruh_sistem(name):
    case = load_case(name)
    sol = solve_newton(case)
    sf, st = branch_flows(case, sol.v)
    inj = bus_injection(case, sol.v)  # sudah memuat shunt
    shunt_p = float(np.sum(case.gs * np.abs(sol.v) ** 2))
    gen = (inj.real + case.pd).sum()
    assert gen - case.pd.sum() - (sf.real + st.real).sum() - shunt_p == pytest.approx(0.0, abs=1e-6)
    pv = case.kind == PV
    assert np.abs(sol.v[pv | (case.kind == REF)]).tolist() == pytest.approx(case.vm_set[pv | (case.kind == REF)].tolist(), abs=1e-12)
    assert inj.real[pv] + case.pd[pv] == pytest.approx(case.pg[pv], abs=1e-5)


def test_ieee9_bawaan_matpower_angka_terbitan():
    # Setpoint generator 1,0 pu. Rugi 4,95 MW, daya slack 71,95 MW, tegangan terendah 0,958 pu pada bus 9 dengan sudut -4,35 derajat.
    case = load_case("ieee9")
    sol = solve_newton(case)
    sf, st = branch_flows(case, sol.v)
    assert (sf.real + st.real).sum() == pytest.approx(4.95, abs=0.005)
    assert (bus_injection(case, sol.v)[0].real + case.pd[0]) == pytest.approx(71.95, abs=0.005)
    assert abs(sol.v[8]) == pytest.approx(0.958, abs=5e-4)
    assert abs(sol.v).argmin() == 8
    assert math.degrees(np.angle(sol.v[8])) == pytest.approx(-4.35, abs=0.005)


def test_wscc9_buku_teks_tegangan_sudut_dan_daya_generator():
    # Angka terbitan sistem WSCC 9 bus (setpoint 1,04 / 1,025 / 1,025 pu), urut menurut penomoran MATPOWER.
    # Pg1 71,64 MW dengan Qg 27,05, 6,65 dan -10,86 Mvar; rugi 4,64 MW. Dicocokkan juga dengan pandapower.
    case = load_case("wscc9")
    sol = solve_newton(case)
    vm = [1.040, 1.025, 1.025, 1.026, 1.013, 1.032, 1.016, 1.026, 0.996]
    va = [0.0, 9.280, 4.665, -2.217, -3.687, 1.967, 0.728, 3.720, -3.989]
    assert np.abs(sol.v).tolist() == pytest.approx(vm, abs=6e-4)
    assert np.degrees(np.angle(sol.v)).tolist() == pytest.approx(va, abs=6e-3)
    gen = bus_injection(case, sol.v)[:3] + (case.pd + 1j * case.qd)[:3]
    assert gen.real[0] == pytest.approx(71.64, abs=0.006)
    assert gen.imag.tolist() == pytest.approx([27.05, 6.65, -10.86], abs=0.006)
    sf, st = branch_flows(case, sol.v)
    assert (sf.real + st.real).sum() == pytest.approx(4.64, abs=0.006)


def test_ieee14_angka_terbitan_rugi_dan_daya_slack():
    case = load_case("ieee14")
    sol = solve_newton(case)
    sf, st = branch_flows(case, sol.v)
    assert (sf.real + st.real).sum() == pytest.approx(13.39, abs=0.005)
    assert (bus_injection(case, sol.v)[0].real + case.pd[0]) == pytest.approx(232.39, abs=0.005)


def test_ieee14_dan_ieee30_memuat_trafo_tap_dan_shunt_yang_diuji():
    c14, c30 = load_case("ieee14"), load_case("ieee30")
    assert (c14.tap != 1.0).sum() == 3 and (c14.bs != 0).any()
    assert (c30.b != 0).any() and (c30.kind == PV).sum() == 5


# ------------------------------------------------------------------ kasus tepi
def test_satu_bus_tanpa_cabang_langsung_konvergen():
    case = PFCase(100.0, ["a"], [150], [REF], [30], [10], [0], [0], [1.01], [0], [], [], [], [], [], [], [])
    sol = solve_newton(case)
    assert sol.converged and sol.iterations == 0
    assert sol.v[0] == pytest.approx(1.01 + 0j)


def test_hanya_bus_pv_tanpa_bus_pq():
    # slack, dua bus PV, tiga cabang: tidak ada bus PQ sehingga blok Jacobian reaktif kosong
    case = PFCase(
        100.0, ["a", "b", "c"], [100] * 3, [REF, PV, PV], [0, 10, 20], [0, 0, 0], [0] * 3, [0] * 3, [1.0, 1.0, 1.0], [0, 50, 40],
        [0, 1, 0], [1, 2, 2], [0.01, 0.02, 0.01], [0.1, 0.12, 0.08], [0] * 3, [1] * 3, [0] * 3,
    )
    sol = solve_newton(case)
    assert sol.converged
    assert np.abs(sol.v).tolist() == pytest.approx([1.0, 1.0, 1.0], abs=1e-12)
    assert np.abs(sol.v - _fsolve_reference(case)).max() < 1e-8


def test_hanya_slack_dan_bus_pq_tanpa_bus_pv():
    case = two_bus(100.0, 30.0, r=0.02, x=0.1)  # kasus dua bus sudah tanpa PV
    assert (case.kind == PV).sum() == 0
    assert solve_newton(case).converged


def test_bus_beban_tanpa_sambungan_membuat_jacobian_singular_dan_dilaporkan():
    case = PFCase(
        100.0, ["a", "b", "c"], [100] * 3, [REF, PQ, PQ], [0, 10, 25], [0, 3, 8], [0] * 3, [0] * 3, [1.0] * 3, [0] * 3,
        [0], [1], [0.01], [0.1], [0], [1], [0],
    )
    sol = solve_newton(case)
    assert not sol.converged
    assert sol.suspect == 2  # bus c tidak tersambung dan galat dayanya terbesar
    assert "singular" in sol.message
    assert all("gagal" in line for line in sol.log)


def test_hasil_deterministik_dan_awal_datar():
    case = load_case("ieee30")
    a, b = solve_newton(case), solve_newton(case)
    assert np.array_equal(a.v, b.v) and a.iterations == b.iterations
    assert "start datar" in a.log[0] and "konvergen" in a.log[0]


def test_beban_nol_memberi_tegangan_setpoint():
    sol = solve_newton(two_bus(0.0, 0.0, r=0.02, x=0.1))
    assert sol.converged and sol.v[1] == pytest.approx(1.0 + 0j, abs=1e-9)


def test_tegangan_awal_pq_satu_dan_pv_setpoint_pada_iterasi_pertama():
    # Perilaku awal datar: bus PV tetap pada setpoint sepanjang iterasi.
    case = five_bus()
    sol = solve_newton(case)
    assert abs(sol.v[1]) == pytest.approx(case.vm_set[1], abs=1e-12)


def test_mesin_native_mengikuti_antarmuka_mesin():
    eng = NativeEngine()
    assert eng.id == "native" and eng.available() and eng.version and eng.solver
    sol = eng.solve(two_bus(50.0), 1e-8, 30)
    assert sol.converged and sol.residual <= 1e-8


# ------------------------------------------------------------------ konvergensi: toleransi, batas iterasi, langkah teredam
def _galat_mandiri(case, v) -> float:
    """Galat daya maksimum (pu) dihitung ulang dari tegangan hasil: P di bus PV dan PQ, Q di bus PQ."""
    spec = (np.where(case.kind == PV, case.pg, 0.0) - case.pd - 1j * case.qd)
    mis = (bus_injection(case, v) - spec) / case.base_mva
    return float(max(np.max(np.abs(mis[case.kind != REF].real)), np.max(np.abs(mis[case.kind == PQ].imag), initial=0.0)))


@pytest.mark.parametrize("name", ["ieee14", "ieee30"])
@pytest.mark.parametrize("max_iter", [1, 2, 3, 4, 5])
def test_status_konvergen_selalu_sejalan_dengan_galat_dan_toleransi(name, max_iter):
    case, tol = load_case(name), 1e-8
    sol = solve_newton(case, tol, max_iter)
    assert sol.converged == (sol.residual <= tol)  # tidak pernah dinyatakan konvergen dengan galat di atas toleransi
    assert sol.residual == pytest.approx(_galat_mandiri(case, sol.v), rel=1e-6, abs=1e-12)


def test_iterasi_habis_dilaporkan_gagal_dengan_dua_strategi_dan_tersangka():
    sol = solve_newton(load_case("ieee14"), 1e-8, max_iter=1)
    assert not sol.converged and sol.residual > 1e-8
    assert len(sol.log) == 2 and all("gagal" in line for line in sol.log) and "teredam" in sol.log[1]
    assert sol.suspect is not None and 0 <= sol.suspect < 14
    assert "tidak konvergen" in sol.message


def test_strategi_teredam_mendapat_batas_iterasi_dua_kali_lipat():
    sol = solve_newton(load_case("ieee14"), 1e-8, max_iter=2)  # langkah penuh butuh 4 iterasi: gagal, lalu berhasil
    assert sol.converged and sol.iterations == 4 and sol.suspect is None
    assert "gagal" in sol.log[0] and "teredam" in sol.log[1] and "konvergen" in sol.log[1]


def test_toleransi_longgar_berhenti_lebih_awal_dan_toleransi_ketat_menambah_iterasi():
    case = load_case("ieee14")
    longgar, ketat = solve_newton(case, 1e-3), solve_newton(case, 1e-10)
    assert longgar.converged and longgar.residual <= 1e-3 and ketat.converged and ketat.residual <= 1e-10
    assert longgar.iterations < ketat.iterations


# Start buruk IEEE 14 bus (besar dan sudut tegangan awal, dalam pu dan radian): langkah penuh Newton menyimpang jauh,
# langkah teredam (pencarian garis) tetap turun dan sampai pada penyelesaian yang sama dengan start datar.
START_BURUK_VM = [1.06, 1.045, 1.01, 0.741, 1.11, 1.07, 0.721, 1.09, 1.092, 1.16, 0.697, 1.093, 1.066, 0.746]
START_BURUK_VA = [0.0, 0.249, 0.426, -0.021, -0.174, 0.068, -0.11, -0.327, 0.021, 0.256, 0.334, 0.409, -0.113, -0.212]


def test_langkah_teredam_menyelamatkan_start_buruk_yang_membuat_langkah_penuh_menyimpang():
    case = load_case("ieee14")
    Y, S = build_admittance(case)[0], nv._sbus_spec(case)
    pv, pq = np.flatnonzero(case.kind == PV), np.flatnonzero(case.kind == PQ)
    V0 = np.array(START_BURUK_VM) * np.exp(1j * np.array(START_BURUK_VA))
    penuh = nv._newton(Y, S, V0, pv, pq, 1e-8, 30, False)
    teredam = nv._newton(Y, S, V0, pv, pq, 1e-8, 60, True)
    assert not penuh[1] and penuh[3] > 1.0  # menyimpang jauh dari penyelesaian
    assert teredam[1] and teredam[2] <= 10 and teredam[3] <= 1e-8
    assert np.max(np.abs(teredam[0] - solve_newton(case, 1e-12).v)) < 1e-8  # penyelesaian yang sama dengan start datar


def test_langkah_teredam_dari_start_datar_sama_dengan_langkah_penuh():
    case = load_case("ieee30")
    Y, S = build_admittance(case)[0], nv._sbus_spec(case)
    pv, pq = np.flatnonzero(case.kind == PV), np.flatnonzero(case.kind == PQ)
    V0 = np.where(case.kind == PQ, 1.0, case.vm_set).astype(complex)
    penuh = nv._newton(Y, S, V0, pv, pq, 1e-10, 30, False)
    teredam = nv._newton(Y, S, V0, pv, pq, 1e-10, 60, True)
    assert penuh[1] and teredam[1] and np.max(np.abs(penuh[0] - teredam[0])) < 1e-9


def test_konduktansi_cabang_masuk_diagonal():
    case = two_bus(10.0, r=0.01)
    Y, _, _ = build_admittance(replace_g(case, [0.02]))
    assert abs(Y[1, 1].real - (1 / (case.r[0] + 1j * case.x[0])).real - 0.01) < 1e-12


def test_bawaan_g_dan_batas_q():
    case = two_bus(10.0)
    assert case.g.tolist() == [0.0] and np.all(np.isinf(case.qmax)) and np.all(np.isneginf(case.qmin))


def test_batas_q_diperiksa():
    case = two_bus(10.0)
    with pytest.raises(CaseError):
        dataclasses.replace(case, qmin=[0.0, 5.0], qmax=[0.0, 1.0])
    with pytest.raises(CaseError):
        dataclasses.replace(case, qmin=[float("nan"), 0.0])
    with pytest.raises(CaseError):
        dataclasses.replace(case, g=[0.0, 0.0])
    ok = dataclasses.replace(case, qmin=[-5.0, -np.inf], qmax=[5.0, np.inf])
    assert ok.qmax[0] == 5.0


def test_ppc_batas_q_dan_tolak_g():
    pytest.importorskip("pandapower")
    from nusagrid.engine.external import case_to_ppc
    from nusagrid.engine.schema import EngineError

    case = dataclasses.replace(two_bus(10.0), kind=[REF, PV], qmin=[-np.inf, -3.0], qmax=[np.inf, 7.0])
    gen = case_to_ppc(case)["gen"]
    assert gen[1, 3] == 7.0 and gen[1, 4] == -3.0 and gen[0, 3] == 99999.0 and gen[0, 4] == -99999.0
    with pytest.raises(EngineError):
        case_to_ppc(replace_g(two_bus(10.0), [0.02]))


# ------------------------------------------------------------------ batas Q dan awal hangat
def test_native_tanpa_batas_q_tidak_berubah():
    net = init_model()
    opt = PowerFlowOptions(enforce_q_limits=False)
    plan = build_plan(net, 2026, opt, run_controls=False)
    ready = [i for i in plan.islands if i.status == "ready"]
    assert ready
    for isl in ready:
        sol = NativeEngine().solve_island(isl, plan.topo.net, plan, opt.tolerance, opt.max_iter)
        ref = solve_newton(isl.case, opt.tolerance, opt.max_iter, enforce_q=False)
        assert np.array_equal(sol.v, ref.v) and sol.log == ref.log and sol.limited == {}
    # batas yang mengikat pun diabaikan bila enforce_q mati
    case = _dua_pv()
    sol = solve_newton(case)
    assert sol.limited == {} and np.abs(sol.v[1:]) == pytest.approx(case.vm_set[1:], abs=1e-12)


def _dua_pv() -> PFCase:
    """Slack - PV "p" (setpoint 1,05) - PV "q" (setpoint 0,98). Tanpa batas, p memasok dan q menyerap Q besar, jadi
    keduanya melewati batas pada putaran pertama. Dengan q hanya menyerap 1 Mvar, 80 Mvar dari p terlalu banyak."""
    return PFCase(**_kw(
        bus_ids=["a", "p", "q"], base_kv=[100] * 3, kind=[REF, PV, PV], pd=[0, 0, 10], qd=[0, 0, 3], gs=[0] * 3,
        bs=[0] * 3, vm_set=[1.0, 1.05, 0.98], pg=[0, 0, 0], f=[0, 1], t=[1, 2], r=[0.01, 0.005], x=[0.1, 0.05],
        b=[0, 0], tap=[1, 1], shift=[0, 0], qmin=[-np.inf, -100.0, -1.0], qmax=[np.inf, 80.0, 100.0],
    ))


def test_bus_dibatasi_kembali_menjadi_pv():
    case = _dua_pv()
    sol = solve_newton(case, enforce_q=True)
    assert sol.converged and sol.limited == {2: "min"}  # p sempat dibatasi di maks, lalu kembali menjadi PV
    q = bus_injection(case, sol.v).imag + case.qd
    assert abs(sol.v[1]) == pytest.approx(1.05, abs=1e-12) and -100.0 <= q[1] <= 80.0 + 1e-4
    assert q[2] == pytest.approx(-1.0, abs=1e-6) and abs(sol.v[2]) > 0.98
    assert "Batas daya reaktif diberlakukan: 1 bus PV dihitung sebagai PQ (q)." in sol.log


def test_batas_q_putaran_dibatasi(monkeypatch):
    monkeypatch.setattr(nv, "Q_MAX_ROUNDS", 1)
    sol = solve_newton(_dua_pv(), enforce_q=True)
    assert sol.converged and sol.limited == {1: "max", 2: "min"}
    assert any("belum tuntas setelah 1 putaran" in line for line in sol.log)
    assert sol.q_unsettled == [1]  # p masih ditahan di maks padahal seharusnya kembali menjadi PV


@pytest.mark.parametrize("name", ["ieee14", "ieee30"])
def test_awal_hangat_sama_hasil(name):
    case = load_case(name)
    cold = solve_newton(case)
    warm = solve_newton(case, v0=cold.v)
    assert warm.converged and warm.iterations <= 1
    assert np.max(np.abs(warm.v - cold.v)) <= 1e-10

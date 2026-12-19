"""Validasi IEEE 14/30/118 bus lewat jalur impor aplikasi (`import_matpower`), tanpa mengubah kode mesin.

Dua bagian (Keputusan 1 rencana tahap 2): validasi ketat terhadap pandapower `from_ppc` pada berkas yang sama,
dan cek kewajaran terhadap solusi VM/VA tercatat di berkas MATPOWER."""
from pathlib import Path

import pytest

from nusagrid.core import matpower as mp
from nusagrid.core.import_mpc import import_matpower, mpc_to_network
from nusagrid.core.matpower import parse_mpc
from nusagrid.engine import PowerFlowOptions, run_power_flow
from nusagrid.engine.shortcircuit import available
from mpc_equations import mismatch, modified, swapped
from pp_oracle import deltas, oracle

DATA = Path(__file__).parent / "data" / "matpower"
CASES = ["case14", "case_ieee30", "case118"]
needs_pp = pytest.mark.skipif(not available(), reason="pandapower tidak terpasang")

STRICT_V, STRICT_A = 1e-6, 1e-4  # pu, derajat
# Batas cek kewajaran per kasus (pu, derajat): hasil ukur, bukan klaim presisi (Keputusan 1)
SANITY = {"case14": (2e-3, 0.05), "case_ieee30": (3e-3, 0.5), "case118": (0.02, 0.35)}
OPTS = dict(enforce_q_limits=False, level=1.0)


def _imported(name):
    res = import_matpower(str(DATA / f"{name}.m"))
    assert res.ok, [i.msg for i in res.errors]
    return res.net


def _case(name):
    return parse_mpc((DATA / f"{name}.m").read_text(encoding="utf-8"), name=name)


def _run(net, engine=None):
    return run_power_flow(net, 2026, PowerFlowOptions(**OPTS), engine=engine) if engine else \
        run_power_flow(net, 2026, PowerFlowOptions(**OPTS))


def _stored(case):
    """Solusi tercatat: (VM, VA relatif slack) per nomor bus dan nomor bus slack."""
    rows = {int(r[mp.BUS_I]): r for r in case.bus}
    slack = next(n for n, r in rows.items() if int(r[mp.BUS_TYPE]) == 3)
    va0 = rows[slack][mp.VA]
    return {n: (r[mp.VM], r[mp.VA] - va0) for n, r in rows.items()}, slack


@needs_pp
@pytest.mark.parametrize("name", CASES)
def test_validasi_ketat(name):
    case = _case(name)
    res = _run(_imported(name))
    assert res.status == "ok" and res.meta["engine"] == "pandapower"
    ref, slack = oracle(case, 138.0)
    dv, da = deltas(case, res, ref, slack)
    print(f"\n[ketat vs pandapower from_ppc] {name}: max|dV|={dv:.3e} pu, max|dtheta|={da:.3e} deg")
    assert dv <= STRICT_V and da <= STRICT_A, (dv, da)


@needs_pp
@pytest.mark.parametrize("name", CASES)
def test_cek_silang_native_lolos(name):
    net = _imported(name)
    res = _run(net)
    assert not [i for i in res.issues if i.rule in ("PF07", "PF15")], [(i.rule, i.msg) for i in res.issues]
    assert res.meta["crosscheck"]["ok"]
    nat = _run(net, engine="native")
    assert nat.status == "ok" and nat.meta["engine"] == "native"
    case = _case(name)
    ref = {n: (res.buses[f"{name}-{n}"].vm_pu, res.buses[f"{name}-{n}"].va_deg) for n, _ in _stored(case)[0].items()}
    _, slack = _stored(case)
    va0 = ref[slack][1]
    ref = {n: (vm, va - va0) for n, (vm, va) in ref.items()}
    dv, da = deltas(case, nat, ref, slack)
    print(f"\n[native vs mesin utama] {name}: max|dV|={dv:.3e} pu, max|dtheta|={da:.3e} deg")
    assert dv <= STRICT_V and da <= STRICT_A, (dv, da)


@pytest.mark.parametrize("name", CASES)
def test_kewajaran_terhadap_solusi_tercatat(name):
    """Keputusan 1: solusi VM/VA tercatat di berkas hanya 3 dan 2 desimal dan tidak konsisten dengan setpoint
    pembangkitnya, jadi tidak ada mesin yang bisa mencapai 1e-4 pu. Batas per kasus hasil ukur, bukan klaim presisi."""
    case = _case(name)
    res = _run(_imported(name), engine="native")
    ref, slack = _stored(case)
    dv, da = deltas(case, res, ref, slack)
    mv, ma = SANITY[name]
    print(f"\n[kewajaran vs solusi tercatat] {name}: max|dV|={dv:.3e} pu, max|dtheta|={da:.3e} deg")
    assert dv <= mv and da <= ma, (dv, da)


def _modified_cases():
    """(id, kasus) case_ieee30 yang diubah di cabang yang tidak dipetakan benar oleh `from_ppc`."""
    base = _case("case_ieee30")
    ln = lambda f, t: next(i for i, b in enumerate(base.branch) if (int(b[mp.F_BUS]), int(b[mp.T_BUS])) == (f, t))  # noqa: E731
    return [
        ("from-LV-tau-shift", modified(base, ln(9, 11), TAP=0.95, SHIFT=3.0)),  # bus 9 (1 kV) -> bus 11 (11 kV)
        ("tukar-LV-HV-shift", modified(swapped(base, ln(6, 9)), ln(6, 9), SHIFT=4.0)),
        ("B-dan-tau", modified(base, ln(6, 9), BR_B=0.05, TAP=0.95)),
    ]


@pytest.mark.parametrize("engine", ["native", "pandapower"])
@pytest.mark.parametrize("label,case", _modified_cases(), ids=[c[0] for c in _modified_cases()])
def test_persamaan_matpower_trafo_khusus(label, case, engine):
    """Otoritas untuk trafo yang `from_ppc` tidak setara MATPOWER: ketidakcocokan daya di semua bus < 1e-6 pu."""
    if engine == "pandapower" and not available():
        pytest.skip("pandapower tidak terpasang")
    net, _ = mpc_to_network(case)
    res = _run(net, engine=engine)
    assert res.status == "ok" and res.meta["engine"] == engine
    err = mismatch(case, res)
    print(f"\n[persamaan MATPOWER] {label} {engine}: maks ketidakcocokan daya = {err:.3e} pu")
    assert err < 1e-6, err


@pytest.mark.parametrize("name", CASES)
def test_tanpa_pandapower_native_tetap_jalan(name):
    """Impor dan aliran daya native tidak butuh pandapower."""
    import sys

    res = import_matpower(str(DATA / f"{name}.m"))
    assert res.ok
    out = _run(res.net, engine="native")
    assert out.status == "ok" and out.meta["engine"] == "native"
    if not available():
        assert "pandapower" not in sys.modules

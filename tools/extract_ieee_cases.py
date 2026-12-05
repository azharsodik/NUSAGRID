"""Membuat data uji aliran daya (tests/data/*.json) dari kasus IEEE yang dibawa pandapower.

Hanya pengembang yang perlu menjalankannya, dan hanya bila data uji harus dibuat ulang:

    python tools/extract_ieee_cases.py

Perlu pandapower (pip install pandapower). Data jaringan berasal dari kasus MATPOWER (lisensi BSD-3-Clause,
hak cipta para penulis MATPOWER) lewat pandapower.networks; hasil acuan (tegangan, rugi, daya slack, aliran
cabang) dihitung oleh pandapower sendiri dengan toleransi ketat, bukan oleh mesin NUSAGRID, sehingga uji
pada tests/test_engine_solver.py membandingkan dua mesin yang bebas satu sama lain.
Pengujian inti tidak memerlukan pandapower karena membaca berkas JSON ini.
"""
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent.parent / "tests" / "data"


def _lst(a) -> list:
    return [float(v) for v in np.asarray(a, dtype=float)]


def case_dict(net, name: str, title: str, note: str) -> dict:
    import pandapower as pp
    from pandapower.converter.pypower.to_ppc import to_ppc
    from pandapower.pypower import idx_brch as ibr
    from pandapower.pypower import idx_bus as ib
    from pandapower.pypower import idx_gen as ig

    pp.runpp(net, algorithm="nr", init="flat", calculate_voltage_angles=True, numba=False, tolerance_mva=1e-12, max_iteration=50)
    ppc = to_ppc(net, init="flat")
    bus, gen, br = np.asarray(ppc["bus"], float), np.asarray(ppc["gen"], float), np.asarray(ppc["branch"], float)
    n = len(bus)
    ids = [int(v) for v in bus[:, ib.BUS_I]]
    pos = {b: i for i, b in enumerate(ids)}
    kind = bus[:, ib.BUS_TYPE].astype(int)
    pd, qd = bus[:, ib.PD].copy(), bus[:, ib.QD].copy()
    vm = np.ones(n)
    pg = np.zeros(n)
    for g in gen:
        if g[ig.GEN_STATUS] <= 0:
            continue
        i = pos[int(g[ig.GEN_BUS])]
        if kind[i] in (2, 3):
            vm[i] = g[ig.VG]
            if kind[i] == 2:
                pg[i] += g[ig.PG]
        else:
            pd[i] -= g[ig.PG]
            qd[i] -= g[ig.QG]
    on = br[:, ibr.BR_STATUS] > 0
    b = br[on]
    f = [pos[int(v)] for v in b[:, ibr.F_BUS]]
    t = [pos[int(v)] for v in b[:, ibr.T_BUS]]
    tap = np.where(b[:, ibr.TAP] == 0, 1.0, b[:, ibr.TAP])

    res_line, res_trafo = net.res_line, net.res_trafo if len(net.trafo) else None
    parts = [(res_line, "p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar")]
    if res_trafo is not None:
        parts.append((res_trafo, "p_hv_mw", "q_hv_mvar", "p_lv_mw", "q_lv_mvar"))
    flows = {k: np.concatenate([p[0][p[i]].to_numpy(float) for p in parts]) for i, k in enumerate(("pf", "qf", "pt", "qt"), start=1)}
    assert len(flows["pf"]) == len(f), "urutan cabang pandapower tidak sama dengan urutan ppc"
    return {
        "name": name,
        "title": title,
        "note": note,
        "source": "MATPOWER (BSD-3-Clause) lewat pandapower.networks; hasil acuan dari pandapower runpp (Newton-Raphson, toleransi 1e-12)",
        "pandapower_version": pp.__version__,
        "base_mva": float(ppc["baseMVA"]),
        "bus_ids": [str(i) for i in ids],
        "kind": [int(k) for k in kind],
        "base_kv": _lst(bus[:, ib.BASE_KV]),
        "pd": _lst(pd), "qd": _lst(qd), "gs": _lst(bus[:, ib.GS]), "bs": _lst(bus[:, ib.BS]),
        "vm_set": _lst(vm), "pg": _lst(pg),
        "f": f, "t": t,
        "r": _lst(b[:, ibr.BR_R]), "x": _lst(b[:, ibr.BR_X]), "b": _lst(b[:, ibr.BR_B]),
        "tap": _lst(tap), "shift": _lst(b[:, ibr.SHIFT]),
        "ref": {
            "vm": _lst(net.res_bus["vm_pu"]),
            "va_deg": _lst(net.res_bus["va_degree"]),
            "slack_p_mw": float(net.res_ext_grid["p_mw"].sum()),
            "slack_q_mvar": float(net.res_ext_grid["q_mvar"].sum()),
            "loss_mw": float(net.res_line["pl_mw"].sum() + (net.res_trafo["pl_mw"].sum() if res_trafo is not None else 0.0)),
            "branch_pf_mw": _lst(flows["pf"]), "branch_qf_mvar": _lst(flows["qf"]),
            "branch_pt_mw": _lst(flows["pt"]), "branch_qt_mvar": _lst(flows["qt"]),
        },
    }


def main() -> int:
    warnings.simplefilter("ignore")
    try:
        import pandapower.networks as pn
    except ImportError:
        print("pandapower belum terpasang: pip install pandapower", file=sys.stderr)
        return 1
    OUT.mkdir(parents=True, exist_ok=True)

    cases = []
    cases.append(case_dict(pn.case9(), "ieee9", "Kasus 9 bus MATPOWER (case9)", "Tegangan setpoint generator 1,0 pu (bawaan MATPOWER); 3 generator, 3 beban, 9 saluran."))
    wscc = pn.case9()
    wscc.ext_grid["vm_pu"] = 1.04
    wscc.gen["vm_pu"] = [1.025, 1.025]
    cases.append(case_dict(wscc, "wscc9", "Sistem WSCC 9 bus, varian buku teks", "Data jaringan sama dengan case9; setpoint tegangan generator 1,04 / 1,025 / 1,025 pu seperti pada penyajian buku teks."))
    cases.append(case_dict(pn.case14(), "ieee14", "Kasus IEEE 14 bus (case14)", "Memuat 3 trafo dengan tap tidak nominal, kapasitor 19 Mvar pada bus 9 (shunt), pengisian saluran, dan 4 tingkat tegangan."))
    cases.append(case_dict(pn.case30(), "ieee30", "Kasus IEEE 30 bus (case30)", "Memuat trafo, shunt, dan pengisian saluran; 5 bus PV."))
    for c in cases:
        path = OUT / f"{c['name']}.json"
        path.write_text(json.dumps(c, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{path.name}: {len(c['bus_ids'])} bus, {len(c['f'])} cabang, rugi acuan {c['ref']['loss_mw']:.4f} MW")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Otoritas pembanding MATPOWER: persamaan cabang MATPOWER sendiri (makeYbus), bukan pandapower `from_ppc`.

`from_ppc` hanya setara MATPOWER untuk trafo dengan bus "from" di sisi tinggi dan tanpa B; di luar itu
(from di sisi rendah dengan tau != 1 atau SHIFT != 0, B != 0 dengan tau != 1) hasilnya berbeda, sehingga
tes memakai ketidakcocokan daya terhadap persamaan ini sebagai otoritas."""
import cmath
import copy
import math

from nusagrid.core import matpower as mp


def modified(case, branch_idx, **cols):
    """Salinan `case` dengan kolom cabang `branch_idx` diganti (kunci: nama kolom mp, mis. TAP=0.95)."""
    new = copy.deepcopy(case)
    for name, val in cols.items():
        new.branch[branch_idx][getattr(mp, name)] = val
    return new


def swapped(case, branch_idx):
    """Salinan `case` dengan ujung from/to cabang `branch_idx` ditukar (R, X, B, TAP, SHIFT tetap)."""
    new = copy.deepcopy(case)
    br = new.branch[branch_idx]
    br[mp.F_BUS], br[mp.T_BUS] = br[mp.T_BUS], br[mp.F_BUS]
    return new


def mismatch(case, res):
    """Ketidakcocokan daya maksimum (pu) hasil `res` terhadap persamaan MATPOWER.

    P di semua bus selain slack, Q di bus PQ; Q bus PV/slack dan P slack bebas (diserap pembangkit)."""
    stem = case.name
    sb = case.base_mva
    rows = {int(r[mp.BUS_I]): r for r in case.bus}
    order = list(rows)
    idx = {n: i for i, n in enumerate(order)}
    nb = len(order)
    Y = [[0j] * nb for _ in range(nb)]
    for n, r in rows.items():
        Y[idx[n]][idx[n]] += complex(r[mp.GS], r[mp.BS]) / sb
    for br in case.branch:
        if br[mp.BR_STATUS] == 0:
            continue
        f, t = idx[int(br[mp.F_BUS])], idx[int(br[mp.T_BUS])]
        ys = 1 / complex(br[mp.BR_R], br[mp.BR_X])
        tau = br[mp.TAP] if br[mp.TAP] != 0 else 1.0
        tap = tau * cmath.exp(1j * math.radians(br[mp.SHIFT]))
        ytt = ys + 1j * br[mp.BR_B] / 2
        Y[f][f] += ytt / (tap * tap.conjugate())
        Y[f][t] += -ys / tap.conjugate()
        Y[t][f] += -ys / tap
        Y[t][t] += ytt
    v = []
    for n in order:
        b = res.buses[f"{stem}-{n}"]
        v.append(cmath.rect(b.vm_pu, math.radians(b.va_deg)))
    sched = {n: complex(-rows[n][mp.PD], -rows[n][mp.QD]) / sb for n in order}
    for g in case.gen:
        if g[mp.GEN_STATUS] > 0:
            sched[int(g[mp.GEN_BUS])] += g[mp.PG] / sb  # Q pembangkit bus PV bebas; di bus PQ tidak dimodelkan
    worst = 0.0
    for n in order:
        tp = int(rows[n][mp.BUS_TYPE])
        i = idx[n]
        s = v[i] * sum(Y[i][j] * v[j] for j in range(nb)).conjugate()
        if tp != 3:
            worst = max(worst, abs(s.real - sched[n].real))
        if tp == 1:
            worst = max(worst, abs(s.imag - sched[n].imag))
    return worst

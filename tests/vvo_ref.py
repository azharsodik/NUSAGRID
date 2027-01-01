"""Acuan uji VVO: jaringan kecil untuk pencarian semua kombinasi, model contoh dengan OLTC dan kapasitor berkendali,
dan rantai case118 untuk kinerja. Model contoh dan pemuatnya tidak diubah; data kendali hanya ditambahkan di sini."""
from __future__ import annotations

from nusagrid.core.model import Bus, Cap, Gen, Line, Load, Network, Trafo
from nusagrid.core.profiles import Profile

YEAR = 2026


def _oltc(**kw) -> dict:
    """Data OLTC 5 posisi (-2..2, langkah 2,5 %) dengan pita bus kendali sisi tegangan rendah 0,97-1,03 pu."""
    base = dict(vkr=0.5, tap_side="hv", tap_pos=0.0, tap_neutral=0.0, tap_min=-2.0, tap_max=2.0, tap_step=2.5,
                oltc=True, ctrl_vmin=0.97, ctrl_vmax=1.03)
    base.update(kw)
    return base


def small_vvo_net() -> Network:
    """Penyulang radial 6 bus: sumber impor 150 kV (slack) -> saluran -> GI 150 kV, lalu dua trafo OLTC 150/20 kV
    (5 posisi) ke dua penyulang 20 kV. Penyulang A: beban di ujung dan kapasitor berkendali 3 tingkat; penyulang B:
    beban dan PLTS 3 MW di bus PQ."""
    return Network(
        buses=[
            Bus("s", "Sumber", 150, "Slack", 2000),
            Bus("m", "GI", 150, "PQ", 2000),
            Bus("a", "GH A", 20, "PQ", 2000),
            Bus("b", "Ujung A", 20, "PQ", 2000),
            Bus("c", "GH B", 20, "PQ", 2000),
            Bus("d", "Ujung B", 20, "PQ", 2000),
        ],
        lines=[
            Line("L-1", "s", "m", 150, 40.0, None, 0.12, 0.42, 300.0, 2000, c=9.0),
            Line("L-A", "a", "b", 20, 5.0, None, 0.25, 0.35, 15.0, 2000),
            Line("L-B", "c", "d", 20, 6.0, None, 0.25, 0.35, 15.0, 2000),
        ],
        trafos=[
            Trafo("T-1", "Trafo A", "m", "a", 30.0, 12.0, 2000, kv_hv=150.0, kv_lv=20.0, **_oltc()),
            Trafo("T-2", "Trafo B", "m", "c", 30.0, 12.0, 2000, kv_hv=150.0, kv_lv=20.0, **_oltc(tap_pos=1.0)),
        ],
        gens=[
            Gen("G-IMP", "Impor", "import", 200.0, 2000, None, "s"),
            Gen("G-PV", "PLTS B", "solar", 5.0, 2000, None, "d", p=3.0),
        ],
        loads=[
            Load("D-A", "Beban A", "b", 6.0, 0.85),
            Load("D-B", "Beban B", "d", 5.0, 0.85),
        ],
        caps=[Cap("K-A", "Kapasitor A", "b", 1.5, 2000, steps=3, step=0, ctrl=True, ctrl_vmin=0.97, ctrl_vmax=1.03)],
    )


def contoh_vvo() -> Network:
    """Model contoh yang layak OPF (`opf_ref.contoh_opf`) dengan OLTC pada kedua trafo 2 belitan dan kapasitor
    berkendali bertingkat (K-01 di GI Stg, K-03 di GI Sgg; K-02 di bus slack Ktp juga ditandai berkendali dan ditolak
    PF21 seperti di aliran daya)."""
    from opf_ref import contoh_opf

    net = contoh_opf()
    t = {x.id: x for x in net.trafos}
    for tr in t.values():
        for k, v in _oltc(tap_min=-4.0, tap_max=4.0, tap_step=1.25).items():
            setattr(tr, k, v)
    c = {x.id: x for x in net.caps}
    for cid, steps in (("K-01", 4), ("K-03", 4), ("K-02", 3)):
        cap = c[cid]
        cap.mvar, cap.steps, cap.step = cap.mvar / steps, steps, steps
        cap.ctrl, cap.ctrl_vmin, cap.ctrl_vmax = True, 0.97, 1.03
    return net


def chain_vvo(n: int = 17) -> Network:
    """`opf_ref.chain118(n)` dengan OLTC (-8..8, langkah 1,25 %; posisi tercatat mendekati rasio impor) pada trafo
    yang langkah tapnya tidak nol, dan kapasitor/reaktor dua tingkat berkendali."""
    from opf_ref import chain118

    net = chain118(n)
    for tr in net.trafos:
        if not tr.tap_step:
            continue
        pos = float(round(float(tr.tap_pos or 0.0) * float(tr.tap_step) / 1.25))
        tr.tap_pos, tr.tap_neutral, tr.tap_min, tr.tap_max, tr.tap_step = pos, 0.0, -8.0, 8.0, 1.25
        tr.oltc, tr.ctrl_vmin, tr.ctrl_vmax = True, 0.97, 1.03
    for cap in net.caps:
        cap.mvar, cap.steps, cap.step = cap.mvar / 2.0, 2, 2
        cap.ctrl, cap.ctrl_vmin, cap.ctrl_vmax = True, 0.97, 1.03
    return net


TS_HOUR = 12  # jam siang (PLTS tipikal tertinggi hari pertama)


def ts_vvo_net() -> Network:
    """Pulau untuk "sebelum" jam profil dengan semua masukan jam deret waktu aktif pada `TS_HOUR`: PLTU kecil di slack
    a, PLTS 100 MW di bus b (surplus siang dibatasi), trafo OLTC b-c tercatat di posisi 2 (kendali otomatis
    memindahkannya), PLTS mode Q "pf" di c, PLTS mode Q(V) di d, dan BESS berjadwal di c (mengisi 10-13, membuang
    18-21)."""
    row = [0.0] * 24
    for h in (10, 11, 12, 13):
        row[h] = -0.5
    for h in (18, 19, 20, 21):
        row[h] = 0.5
    net = Network(
        buses=[Bus("a", "GI A", 150, "Slack", 2000), Bus("b", "GI B", 150, "PQ", 2000),
               Bus("c", "GH C", 20, "PQ", 2000), Bus("d", "Ujung D", 20, "PQ", 2000)],
        lines=[Line("L1", "a", "b", 150, 30.0, None, 0.1, 0.4, 300.0, 2000),
               Line("L2", "c", "d", 20, 5.0, None, 0.25, 0.35, 15.0, 2000)],
        trafos=[Trafo("T1", "Trafo C", "b", "c", 60.0, 12.0, 2000, kv_hv=150.0, kv_lv=20.0, **_oltc(tap_pos=2.0))],
        gens=[Gen("G1", "PLTU A", "coal", 10.0, 2000, None, "a"),
              Gen("PV1", "PLTS B", "solar", 100.0, 2000, None, "b"),
              Gen("PV-PF", "PLTS C", "solar", 4.0, 2000, None, "c", q_mode="pf", pf_g=0.95),
              Gen("PV-QV", "PLTS D", "solar", 4.0, 2000, None, "d", q_mode="qv", qv_v1=0.97, qv_v2=1.03, qv_q=0.3),
              Gen("B1", "BESS C", "bess", 10.0, 2000, None, "c", prof="jadwal-v", bs_mode="jadwal", e_mwh=100.0)],
        loads=[Load("D1", "Beban C", "c", 8.0, 0.9), Load("D2", "Beban D", "d", 5.0, 0.9)],
        caps=[], growth={YEAR: 1.0},
    )
    net.profiles = {"jadwal-v": Profile("jadwal-v", "Jadwal BESS", "bess", day=(tuple(row), tuple(row)))}
    return net

"""Acuan uji OPF periode (tahap 3): jaringan satu bus dengan profil beban harian buatan sendiri, supaya biaya dapat
dihitung tangan. Ketersediaan semua jenis dibuat 1 lewat `FULL` (opsi aliran daya), sehingga batas atas P = MW."""
from __future__ import annotations

from nusagrid.core.model import Bus, Gen, Load, Network
from nusagrid.core.profiles import Profile
from nusagrid.engine.schema import AVAIL_DEFAULT

YEAR = 2026
FULL = {tp: 1.0 for tp in AVAIL_DEFAULT}


def gen(gid: str, tp: str, mw: float, c1: float, **kw) -> Gen:
    """Pembangkit di bus a dengan biaya linear c1 (c0 = c2 = 0)."""
    kw.setdefault("c0", 0.0)
    kw.setdefault("c2", 0.0)
    return Gen(gid, f"Pembangkit {gid}", tp, mw, 2000, None, "a", c1=c1, **kw)


def bus1(gens: list, day: list, load_mw: float) -> Network:
    """Satu bus slack a (20 kV) dengan pembangkit `gens` dan beban D1 `load_mw` MW berprofil harian `day` (24 nilai,
    sama untuk hari kerja dan akhir pekan, puncak 1)."""
    net = Network(buses=[Bus("a", "Bus A", 20.0, "Slack", 2000)], lines=[], trafos=[], gens=list(gens),
                  loads=[Load("D1", "Beban A", "a", load_mw, 1.0)], caps=[], growth={YEAR: 1.0})
    net.profiles = {"harian": Profile("harian", "Profil uji", "beban", day=(tuple(day), tuple(day)))}
    net.load_prof = "harian"
    return net


def bus1_arbitrase(**bess_kw):
    """Murah c1 10 sampai 50 MW, mahal c1 100 sampai 100 MW (keduanya tanpa batas laju efektif), beban 40 MW jam 0-11
    dan 80 MW jam 12-23, BESS 10 MW / 40 MWh, efisiensi 0,81, soc0 0,5, SOC 0-1, keausan c1 0."""
    bess = dict(e_mwh=40.0, eff=0.81, soc0=0.5, soc_min=0.0, soc_max=1.0, c1=0.0)
    bess.update(bess_kw)
    gens = [gen("GM", "gas", 50.0, 10.0, ramp=100.0), gen("GX", "gas", 100.0, 100.0, ramp=100.0),
            Gen("B1", "BESS B1", "bess", 10.0, 2000, None, "a", c0=0.0, c2=0.0, **bess)]
    return bus1(gens, [0.5] * 12 + [1.0] * 12, 80.0), YEAR


def dua_laju(ramp=1.0, gas_mw: float = 200.0, load_mw: float = 100.0, pmin=None, bess=None, coal_day=None):
    """PLTU murah (c1 10) 100 MW laju `ramp` %/menit (1 = 60 MW/jam), gas mahal (c1 100) `gas_mw` MW tanpa batas laju
    efektif, beban `load_mw` x profil: 0,2 pada jam 0 dan 1 pada jam lain (20 -> 100 MW dalam satu jam).
    `bess`: isian BESS B1 10 MW di bus a (mis. e_mwh, eff, soc0), None = tanpa BESS. `coal_day`: profil harian
    pembangkit PLTU (24 nilai), sehingga batas atas P-nya = 100 MW x profil(t); None = tanpa profil."""
    gens = [gen("GC", "coal", 100.0, 10.0, ramp=ramp, pmin=pmin, prof="pltu" if coal_day else None),
            gen("GG", "gas", gas_mw, 100.0, ramp=100.0)]
    if bess is not None:
        gens.append(Gen("B1", "BESS B1", "bess", 10.0, 2000, None, "a", c0=0.0, c2=0.0, **{"c1": 0.0, **bess}))
    net = bus1(gens, [0.2] + [1.0] * 23, load_mw)
    if coal_day:
        net.profiles["pltu"] = Profile("pltu", "Profil PLTU uji", "pembangkit", day=(tuple(coal_day), tuple(coal_day)))
    return net, YEAR


def contoh_bess():
    """`opf_ref.contoh_opf()` (tahun 2026) ditambah 2 BESS beroperasi: B-A 30 MW / 120 MWh di sgk (PLTU dan PLTS) dan
    B-B 20 MW / 80 MWh di pnk (PLTU dan diesel), efisiensi 0,85, soc0 0,5, SOC 0,1-0,9, keausan c1 0."""
    from opf_ref import contoh_opf

    net = contoh_opf()
    for bid, bus, mw, e in (("B-A", "sgk", 30.0, 120.0), ("B-B", "pnk", 20.0, 80.0)):
        net.gens.append(Gen(bid, f"BESS {bid}", "bess", mw, 2000, None, bus, c0=0.0, c1=0.0, c2=0.0, e_mwh=e,
                            eff=0.85, soc0=0.5, soc_min=0.1, soc_max=0.9))
    return net, YEAR


def bus1_voll():
    """GM 50 MW c1 10 tanpa batas laju efektif, beban 60 MW x profil 0,5 kecuali jam 12 (1,0: 60 MW, 10 MW di atas
    kapasitas), BESS 20 MW / 40 MWh, efisiensi 0,81, soc0 0,5, SOC 0-1, keausan c1 0. VOLL = 1.000 per MWh."""
    gens = [gen("GM", "gas", 50.0, 10.0, ramp=100.0),
            Gen("B1", "BESS B1", "bess", 20.0, 2000, None, "a", c0=0.0, c1=0.0, c2=0.0, e_mwh=40.0, eff=0.81,
                soc0=0.5, soc_min=0.0, soc_max=1.0)]
    return bus1(gens, [0.5] * 12 + [1.0] + [0.5] * 11, 60.0), YEAR

"""Tes kinerja model 2.000 bus. Hanya berjalan dengan NUSAGRID_PERF=1."""
import time

import pytest

from nusagrid.core.document import Document
from nusagrid.engine import PowerFlowOptions, run_power_flow
from nusagrid.engine.shortcircuit import available
from test_diagnose import realistic_2000

needs_pp = pytest.mark.skipif(not available(), reason="pandapower tidak terpasang")


@needs_pp
@pytest.mark.slow
def test_pf_2000_bus_dalam_3_detik():
    """Aliran daya model realistis 2.000 bus dengan pandapower (tanpa numba), opsi bawaan."""
    import pandapower  # noqa: F401  impor sekali per proses, di luar yang diukur

    net = realistic_2000()
    t = time.perf_counter()
    res = run_power_flow(net, 2026, PowerFlowOptions())
    dt = time.perf_counter() - t
    print(f"\nPF 2.000 bus: {dt:.2f} s; status={res.status}; mesin={res.meta.get('engine')}")
    assert res.meta["engine"] == "pandapower"
    assert dt <= 3.0, f"{dt:.2f} s"


@pytest.mark.slow
def test_suntingan_dalam_200_ms(qapp_session):
    """Satu suntingan atribut beban lewat Document, termasuk refresh_analysis (dipicu pendengar UiState)."""
    from nusagrid.ui.state import UiState

    net = realistic_2000()
    doc = Document(net, sample=False)
    UiState(doc)
    load = doc.net.loads[0]
    ts = []
    for k in range(5):
        t = time.perf_counter()
        assert doc.edit_field("load", load.id, "mw", "MW", f"{load.mw + 1 + k}", False)
        ts.append(time.perf_counter() - t)
    worst = max(ts)
    print(f"\nsuntingan: {[round(x * 1000, 1) for x in ts]} ms")
    assert worst <= 0.2, f"{worst * 1000:.0f} ms"


@pytest.mark.slow
def test_kanvas_gambar_ulang_dalam_1_detik(qapp_session):
    """Menggambar ulang skematik model 2.000 bus di offscreen."""
    from nusagrid.ui.schematic import SchematicView
    from nusagrid.ui.state import UiState

    doc = Document(realistic_2000(), sample=False)
    view = SchematicView(doc, UiState(doc))
    view.resize(1200, 800)
    ts = []
    for _ in range(3):
        t = time.perf_counter()
        view.rebuild()
        ts.append(time.perf_counter() - t)
    print(f"\nkanvas: {[round(x * 1000) for x in ts]} ms")
    assert min(ts) <= 1.0, f"{min(ts):.2f} s"

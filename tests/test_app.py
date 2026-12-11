"""Titik masuk aplikasi: pemanasan mesin hitung di latar supaya aliran daya pertama tidak membekukan jendela."""
import importlib.util
import sys

import pytest

from nusagrid import app
from nusagrid.engine.shortcircuit import available

needs_pp = pytest.mark.skipif(not available(), reason="pandapower tidak terpasang")


@needs_pp
def test_pemanasan_memuat_pandapower_di_latar():
    th = app.warm_engines()
    assert th is not None and th.daemon
    th.join(timeout=120)
    assert not th.is_alive()
    assert "pandapower" in sys.modules
    from nusagrid.engine import pp_net

    assert pp_net._EMPTY  # cetakan jaringan kosong sudah dibuat


def test_tanpa_pandapower_tidak_ada_pemanasan(monkeypatch):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "pandapower" else real(name, *a))
    assert app.warm_engines() is None

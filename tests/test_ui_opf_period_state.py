"""OPF periode (tahap 3), Task 5: hitungan di proses `spawn` dengan kemajuan, status berlaku/usang, batal,
penolakan AC > 744 jam, headline, pilihan pembanding, dan perkiraan waktu."""
import multiprocessing
import os
import time

import pytest
from PySide6.QtCore import QCoreApplication

import opf_jobs
from conftest import pump
from nusagrid.engine import pp_net
from nusagrid.engine.opf_job import OpfJob
from nusagrid.core.profiles import HOURS
from nusagrid.engine.opf_period import AC_MAX_TEXT, OpfPeriodResult, estimate_period_s
from nusagrid.ui import state as state_mod
from nusagrid.ui.state import opf_headline
from opf_period_ref import contoh_bess

pytestmark = pytest.mark.skipif(not pp_net.available(), reason="pandapower tidak terpasang")


@pytest.fixture
def win(win):
    yield win
    win.state.shutdown_opf()


def load_bess(win, hours: int = 48, mode: str = "dc"):
    net, _year = contoh_bess()
    win.doc.replace_model(net, "Model contoh OPF BESS")
    pump()
    st = win.state
    st.set_opf_option(mode=mode, cond="period", start=0, hours=hours)
    return st


def wait_opf(win, seen=None, limit: float = 120.0) -> None:
    start = time.perf_counter()
    while win.state.opf_running:
        QCoreApplication.processEvents()
        p = win.state.opf_progress()
        if seen is not None and p is not None and p not in seen:
            seen.append(p)
        assert time.perf_counter() - start < limit, "hitungan OPF tidak selesai"
        time.sleep(0.002)
    pump()


def test_opsi_periode_diteruskan(win):
    st = win.state
    assert st.opf_options.compare is True
    st.set_opf_option(cond="period", start=24, hours=72, compare=False)
    run = st.opf_run_options()
    assert (run.cond, run.start, run.hours, run.compare) == ("period", 24, 72, False)
    st.set_opf_option(cond="profile")  # pembanding hanya berarti pada periode
    assert st.opf_run_options().compare is True


def test_compare_tidak_mengusangkan_hasil_satu_jam(win):
    from opf_ref import contoh_opf

    win.doc.replace_model(contoh_opf(), "Model contoh OPF")
    pump()
    st = win.state
    st.set_opf_option(mode="dc")
    st.run_opf_study()
    wait_opf(win)
    assert st.opf_status() == "fresh" and st.opf_can_apply()
    st.set_opf_option(compare=False)
    assert st.opf_status() == "fresh"


def test_pilihan_periode_tidak_mengusangkan_hasil_satu_jam(win):
    """Jam mulai dan panjang periode hanya berarti pada kondisi periode: kembali ke "Jam dari profil" dengan jam yang
    sama, hasil satu jam masih berlaku (dispatch dapat diterapkan). Perubahan jam tetap mengusangkan."""
    from opf_ref import contoh_opf

    win.doc.replace_model(contoh_opf(), "Model contoh OPF")
    pump()
    st = win.state
    st.set_opf_option(mode="dc", hour=14)
    st.run_opf_study()
    wait_opf(win)
    assert st.opf_status() == "fresh" and st.opf_can_apply()
    st.set_opf_option(cond="period")
    assert st.opf_status() == "stale"
    st.set_opf_option(hours=168, start=24 * 30, compare=False)
    st.set_opf_option(cond="profile")
    assert st.opf_status() == "fresh" and st.opf_can_apply()
    st.set_opf_option(hour=15)
    assert st.opf_status() == "stale"


def test_jam_satu_jam_tidak_mengusangkan_hasil_periode(win):
    """Jam kondisi "Jam dari profil" tidak dipakai periode: menyentuhnya tidak mengusangkan hasil periode. Perubahan
    panjang periode tetap mengusangkan."""
    st = load_bess(win, hours=24)
    st.run_opf_study()
    wait_opf(win)
    assert isinstance(st.opf_result, OpfPeriodResult) and st.opf_status() == "fresh"
    st.set_opf_option(cond="profile", hour=10)
    st.set_opf_option(hour=11)
    st.set_opf_option(cond="period")
    assert st.opf_status() == "fresh"
    st.set_opf_option(hours=48)
    assert st.opf_status() == "stale"


def test_state_perkiraan_bus_dan_bess_beroperasi(win):
    """Perkiraan waktu hanya menghitung bus dan BESS yang beroperasi pada tahun varian (COD tercapai, belum
    pensiun)."""
    from dataclasses import replace as dc_replace

    st = load_bess(win, hours=48)
    net, year = win.doc.net, win.doc.year
    n = len(net.buses)
    full = st.opf_period_estimate()
    assert full == pytest.approx(estimate_period_s(n, 48, True, "dc"))
    net.buses[0] = dc_replace(net.buses[0], cod=year + 1)  # bus belum beroperasi
    for g in net.gens:
        if g.tp == "bess":
            g.ret = year  # BESS pensiun: tanpa pembanding
    assert st.opf_period_estimate() == pytest.approx(estimate_period_s(n - 1, 48, False, "dc"))


def test_ac_744_jam_setelah_dipotong_akhir_tahun(win):
    """Penolakan AC > 744 jam memakai jam sesudah dipotong di akhir tahun."""
    st = load_bess(win, hours=8760, mode="ac")
    st.set_opf_option(start=HOURS - 48)
    st.run_opf_study()
    assert st.opf_running
    st.cancel_opf()
    wait_opf(win)


def test_opf_periode_jalan_dan_kemajuan(win):
    st = load_bess(win)
    assert st.opf_progress() is None
    st.run_opf_study()
    assert st.opf_status() == "running" and st.opf_eta_s() is None
    seen: list = []
    wait_opf(win, seen)
    assert any(k < n for k, n in seen), seen
    res = st.opf_result
    assert isinstance(res, OpfPeriodResult) and res.status in ("optimal", "check"), res
    assert st.opf_status() == "fresh" and st.opf_progress() is None and st.opf_eta_s() is None
    assert not st.opf_can_apply()
    assert win.doc.message.startswith("Biaya periode ")
    assert st._opf_canvas_key() is None  # studi yang terpilih bukan OPF: tanpa overlay


def test_halaman_opf_dengan_hasil_periode_tidak_galat(win):
    from nusagrid.ui.opf_page import OpfPage

    st = load_bess(win)
    st.set_study("opf")
    st.set_rtab("pf")
    pump()
    st.run_opf_study()
    wait_opf(win)
    page = win.findChild(OpfPage)
    page.refresh()
    assert page.apply.isHidden() and not page.apply_note.isHidden() and not page.export_row.isHidden()


def test_opf_periode_batal(win):
    st = load_bess(win, hours=8760)
    st.run_opf_study()
    job = st._opf_job
    start = time.perf_counter()
    while (st.opf_progress() or (0, 0))[0] < 1:  # jendela pertama selesai: pasti sedang menghitung
        QCoreApplication.processEvents()
        assert st.opf_running and time.perf_counter() - start < 120.0
        time.sleep(0.002)
    assert st.opf_eta_s() is not None and st.opf_eta_s() >= 0
    t = time.perf_counter()
    st.cancel_opf()
    job._thread.join(5.0)
    took = time.perf_counter() - t
    assert took <= 1.0, f"batal {took:.2f} s"
    assert job.isFinished() and job.proc.exitcode is not None
    assert not st.opf_running and st.opf_result is None and st.opf_progress() is None


def test_opf_periode_usang(win):
    st = load_bess(win)
    st.run_opf_study()
    assert win.doc.edit_field("load", "D-01", "mw", "Beban", "310", False)  # model berubah saat berjalan
    wait_opf(win)
    assert isinstance(st.opf_result, OpfPeriodResult) and st.opf_status() == "stale"
    assert "usang" in win.doc.message


def test_opf_periode_ac_744_ditolak(win):
    st = load_bess(win, hours=745, mode="ac")
    st.run_opf_study()
    assert not st.opf_running and st._opf_job is None
    assert win.doc.message == AC_MAX_TEXT


def test_opf_headline_periode():
    res = OpfPeriodResult("optimal", "dc", 2026, 0, 48, "x", cost=1234.0, value=56.0, currency="USD")
    assert opf_headline(res) == "Biaya periode 1.234 USD · nilai BESS 56 USD."
    res.value = None
    assert opf_headline(res) == "Biaya periode 1.234 USD."
    res.value, res.value_voll = 56.0, True
    assert "(termasuk VOLL)" in opf_headline(res)
    res.status = "check"
    assert opf_headline(res).endswith("perlu diperiksa; lihat temuan.")
    res.status, res.cost, res.value = "failed", None, None
    assert opf_headline(res).endswith("lihat temuan.")


def test_perkiraan_waktu():
    assert estimate_period_s(2000, 8760, True, "dc") == pytest.approx(0.4e-3 * 2000 * 8760)
    assert estimate_period_s(2000, 8760, False, "dc") == pytest.approx(0.2e-3 * 2000 * 8760)
    assert estimate_period_s(60, 100, False, "ac") == pytest.approx(0.5 * 2 * 100)
    assert estimate_period_s(60, 100, True, "ac") == pytest.approx(0.5 * 2 * 100 * 2)


def test_state_perkiraan(win):
    st = load_bess(win, hours=48)
    n = len(win.doc.net.buses)
    assert st.opf_period_estimate() == pytest.approx(estimate_period_s(n, 48, True, "dc"))
    st.set_opf_option(compare=False)
    assert st.opf_period_estimate() == pytest.approx(estimate_period_s(n, 48, False, "dc"))
    st.set_opf_option(start=8736, compare=True)  # dipotong di akhir tahun
    assert st.opf_period_estimate() == pytest.approx(estimate_period_s(n, 24, True, "dc"))
    st.set_opf_option(cond="profile")
    assert st.opf_period_estimate() is None


def test_proses_anak_satu_utas_blas():
    before = {k: os.environ.get(k) for k in opf_jobs.THREAD_KEYS}
    got = []
    job = OpfJob(opf_jobs.opf_utas, None, 2026, None, got.append)
    job.start()
    start = time.perf_counter()
    while not got:
        assert time.perf_counter() - start < 60.0
        time.sleep(0.01)
    job._thread.join(10.0)
    assert got[0] == ("ok", {k: "1" for k in opf_jobs.THREAD_KEYS}), got
    assert {k: os.environ.get(k) for k in opf_jobs.THREAD_KEYS} == before  # lingkungan induk dipulihkan
    assert not multiprocessing.active_children()

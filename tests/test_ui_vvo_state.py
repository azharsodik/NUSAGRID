"""State UI studi VVO: hitungan di proses `spawn` (pola OPF, `OpfJob` dengan kemajuan), status berlaku/usang, batal
tanpa menunggu, kemajuan periode, dan penutupan jendela."""
import time

import pytest
from PySide6.QtCore import QCoreApplication

import opf_jobs
from conftest import pump
from nusagrid.engine import vvo
from nusagrid.ui import state as state_mod
from vvo_ref import contoh_vvo


@pytest.fixture
def win(win):
    """Jendela conftest; proses VVO yang masih berjalan dihentikan juga bila uji gagal di tengah jalan."""
    yield win
    win.state.shutdown_vvo()


def wait_vvo(win, limit: float = 120.0) -> float:
    """Putar peristiwa sampai hitungan VVO selesai; kembalikan selang terbesar antar putaran (detik)."""
    worst, start = 0.0, time.perf_counter()
    last = start
    while win.state.vvo_running:
        QCoreApplication.processEvents()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        assert now - start < limit, "hitungan VVO tidak selesai"
        time.sleep(0.002)
    pump()
    return worst


def wait_until(cond, limit: float = 60.0) -> float:
    worst, start = 0.0, time.perf_counter()
    last = start
    while not cond():
        QCoreApplication.processEvents()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        assert now - start < limit, "kondisi tidak tercapai"
        time.sleep(0.002)
    return worst


def load_contoh(win) -> None:
    win.doc.replace_model(contoh_vvo(), "Model contoh VVO")
    pump()


def test_opsi_bawaan(win):
    st = win.state
    assert st.vvo_options == vvo.VvoOptions() and st.vvo_result is None and not st.vvo_running
    assert st.vvo_status() == "none" and st.vvo_result_state() == "none" and st.vvo_progress() is None
    with pytest.raises(ValueError):
        st.set_vvo_option(scope="xx")
    with pytest.raises(TypeError):
        st.set_vvo_option(bukan_opsi=1)
    assert st.vvo_options == vvo.VvoOptions()


def test_vvo_jalan_selesai(win):
    load_contoh(win)
    st = win.state
    st.set_vvo_option(cond="level")
    t = time.perf_counter()
    st.run_vvo_study()
    start = time.perf_counter() - t
    assert st.vvo_status() == "running" and "VVO" in win.doc.message
    st.run_vvo_study()  # hitungan kedua ditolak selama yang pertama berjalan
    assert "masih dihitung" in win.doc.message
    worst = max(start, wait_vvo(win))
    res = st.vvo_result
    assert isinstance(res, vvo.VvoResult) and res.status in ("ok", "check") and res.scope == "hour"
    assert st.vvo_status() == "fresh" and st.vvo_progress() is None
    assert "VVO" in win.doc.message and "rugi" in win.doc.message
    assert worst <= 0.2, f"selang terbesar {worst * 1000:.0f} ms"
    # Terapkan: satu suntingan, hasil lalu usang; undo membuatnya berlaku lagi
    assert win.doc.apply_vvo(res)
    pump()
    assert st.vvo_status() == "stale"
    win.doc.undo()
    pump()
    assert st.vvo_status() == "fresh"


def test_vvo_batal_periode(win):
    load_contoh(win)
    st = win.state
    st.set_vvo_option(scope="period", start=0, hours=8760)
    st.run_vvo_study()
    job = st._vvo_job
    wait_until(lambda: st.vvo_progress() is not None and st.vvo_progress()[0] >= 1)  # anak sudah menghitung
    proc = job.proc
    assert proc.is_alive()
    t = time.perf_counter()
    st.cancel_vvo()
    took = time.perf_counter() - t
    assert took <= 0.2, f"batal {took:.2f} s"
    assert not st.vvo_running and st.vvo_status() == "none" and st._vvo_job is None and st.vvo_progress() is None
    proc.join(1.0)
    assert proc.exitcode is not None, "proses anak masih hidup 1 s sesudah batal"
    assert time.perf_counter() - t <= 1.0 + 0.2
    assert "dibatalkan" in win.doc.message
    job._thread.join(10.0)
    pump()
    assert st.vvo_result is None


def test_vvo_usang(win):
    load_contoh(win)
    st, doc = win.state, win.doc
    st.set_vvo_option(cond="level")
    st.run_vvo_study()
    assert doc.edit_field("load", "D-01", "mw", "Beban", "310", False)  # model disunting selama hitungan
    wait_vvo(win)
    assert st.vvo_result is not None and st.vvo_status() == "stale" and "usang" in doc.message
    doc.undo()
    pump()
    assert st.vvo_status() == "fresh" and st.vvo_result_state() == "fresh"
    doc.set_year(2030)  # varian lain
    assert st.vvo_status() == "stale"
    doc.set_year(2026)
    assert st.vvo_status() == "fresh"
    st.set_vvo_option(objective="flat")  # opsi studi
    assert st.vvo_status() == "stale"
    st.set_vvo_option(objective="loss")
    assert st.vvo_status() == "fresh"
    st.set_pf_level(0.8)  # level tetap: tingkat beban aliran daya dipakai
    assert st.vvo_status() == "stale"
    st.set_pf_level(1.0)
    assert st.vvo_status() == "fresh"
    st.set_pf_q_limits(not st.pf_q_limits)
    assert st.vvo_status() == "stale"


def test_kemajuan_periode(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_vvo_target", opf_jobs.vvo_pelan)
    load_contoh(win)
    st = win.state
    st.set_vvo_option(scope="period", start=0, hours=6)
    seen = []
    st.run_vvo_study()
    while st.vvo_running:
        QCoreApplication.processEvents()
        p = st.vvo_progress()
        if p is not None and (not seen or seen[-1] != p):
            seen.append(p)
        time.sleep(0.005)
    pump()
    assert len(seen) >= 3, seen
    assert [a for a, _ in seen] == sorted(a for a, _ in seen) and seen[0][0] < seen[-1][0]
    assert all(b == 6 for _, b in seen)
    res = st.vvo_result
    assert res is not None and res.scope == "period" and st.vvo_status() == "fresh"
    assert st.vvo_progress() is None


def test_tutup_saat_berjalan(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_vvo_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_vvo_study()
    job = st._vvo_job
    wait_until(lambda: job.proc is not None)
    win.doc.dirty = False  # tanpa dialog simpan
    win.close()  # closeEvent -> shutdown_vvo
    assert job.proc.exitcode is not None and not st.vvo_running and st._vvo_job is None
    assert job.isFinished()


def test_tutup_sesudah_batal(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_vvo_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_vvo_study()
    job = st._vvo_job
    wait_until(lambda: job.proc is not None)
    st.cancel_vvo()
    st.shutdown_vvo()
    assert job.isFinished() and job.proc.exitcode is not None and not st._vvo_stopping


def test_galat_di_proses(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_vvo_target", opf_jobs.opf_galat)
    st = win.state
    st.run_vvo_study()
    wait_vvo(win, 60.0)
    assert st.vvo_result is None and st.vvo_status() == "none"
    assert "VVO gagal dihitung" in win.doc.message and "galat uji di proses pekerja" in win.doc.message


def test_opfjob_kemajuan_tanpa_qt():
    """`OpfJob` dengan `on_progress`: pesan kemajuan hanya bila target menerima `progress`; `on_done` sekali."""
    import threading

    from nusagrid.engine.opf_job import OpfJob
    from vvo_ref import YEAR, small_vvo_net

    for target, expect in ((opf_jobs.vvo_pelan, True), (opf_jobs.opf_galat, False)):
        prog, done, ev = [], [], threading.Event()

        def on_done(msg, done=done, ev=ev):
            done.append(msg)
            ev.set()

        job = OpfJob(target, small_vvo_net(), YEAR, vvo.VvoOptions(scope="period", hours=3), on_done,
                     on_progress=lambda a, b, prog=prog: prog.append((a, b)))
        job.start()
        assert ev.wait(120.0)
        job._thread.join(10.0)
        assert len(done) == 1
        if expect:
            assert done[0][0] == "ok" and done[0][1].scope == "period"
            assert prog and prog[-1] == (3, 3) and [a for a, _ in prog] == sorted(a for a, _ in prog)
        else:
            assert done[0][0] == "error" and prog == []

"""State UI studi OPF: hitungan di proses `spawn`, status berlaku/usang, batal, dan "Terapkan dispatch" yang bisa
di-undo. Model contoh asli tidak layak OPF pada 2026, jadi uji yang butuh hasil optimal memakai `opf_ref.contoh_opf()`.
"""
import time

import pytest
from PySide6.QtCore import QCoreApplication

import opf_jobs
from conftest import pump
from nusagrid.engine.opf import OpfOptions, OpfResult, opf_is_current
from nusagrid.engine.postprocess import model_hash
from nusagrid.ui import state as state_mod
from opf_ref import contoh_opf


def wait_opf(win, limit: float = 90.0) -> float:
    """Putar peristiwa sampai hitungan OPF selesai; kembalikan selang terbesar antar putaran (detik)."""
    worst, start = 0.0, time.perf_counter()
    last = start
    while win.state.opf_running:
        QCoreApplication.processEvents()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        assert now - start < limit, "hitungan OPF tidak selesai"
        time.sleep(0.002)
    pump()
    return worst


def load_contoh(win) -> None:
    win.doc.replace_model(contoh_opf(), "Model contoh OPF")
    pump()


def run_fresh(win) -> OpfResult:
    load_contoh(win)
    st = win.state
    st.run_opf_study()
    wait_opf(win)
    assert st.opf_result is not None and st.opf_result.status == "optimal", st.opf_result
    assert st.opf_status() == "fresh"
    return st.opf_result


def test_opsi_bawaan(win):
    st = win.state
    assert isinstance(st.opf_options, OpfOptions) and st.opf_options.cond == "profile"
    assert st.opf_result is None and not st.opf_running
    assert st.opf_status() == "none" and st.study_status("opf") == "none" and st.study_result("opf") is None


def test_opf_jalan_dan_segar(win):
    load_contoh(win)
    st = win.state
    before = model_hash(win.doc.net)
    st.run_opf_study()
    assert st.opf_running and st.opf_status() == "running" and st.study_status("opf") == "running"
    assert st._opf_proc is not None and st._opf_proc.is_alive()
    proc = st._opf_proc
    wait_opf(win)
    res = st.opf_result
    assert isinstance(res, OpfResult) and res.status == "optimal" and res.cost is not None
    assert st.opf_status() == "fresh" and st.study_status("opf") == "fresh" and st.study_result("opf") is res
    assert opf_is_current(res, win.doc.net, win.doc.year, st.opf_run_options())
    assert model_hash(win.doc.net) == before  # studi tidak mengubah model
    assert proc.exitcode is not None and st._opf_proc is None  # proses sudah berhenti
    assert win.doc.message.startswith("AC-OPF") and "optimal" in win.doc.message


def test_opf_jalan_dua_kali_ditolak(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_opf_study()
    proc = st._opf_proc
    st.run_opf_study()  # hitungan kedua tidak dimulai selama yang pertama berjalan
    assert st._opf_proc is proc and "masih dihitung" in win.doc.message
    st.cancel_opf()


def test_opf_batal(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_opf_study()
    proc = st._opf_proc
    assert st.opf_status() == "running"
    t = time.perf_counter()
    while time.perf_counter() - t < 1.5:  # proses anak sempat mulai dan masuk ke pekerjaan yang tidur
        QCoreApplication.processEvents()
        time.sleep(0.01)
    assert proc.is_alive()
    t = time.perf_counter()
    st.cancel_opf()
    took = time.perf_counter() - t
    assert took <= 1.0, f"batal {took:.2f} s"
    assert not st.opf_running and st.opf_status() == "none" and st._opf_proc is None
    assert proc.exitcode is not None  # proses sudah mati (terminate)
    assert "dibatalkan" in win.doc.message
    pump()
    assert st.opf_result is None


def test_opf_batal_hasil_lama_tetap(win, monkeypatch):
    res = run_fresh(win)
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_opf_study()
    assert st.opf_status() == "running"
    st.cancel_opf()
    assert st.opf_result is res and st.opf_status() == "fresh"
    assert "Hasil sebelumnya tetap dipakai" in win.doc.message


def test_opf_galat_di_proses(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_galat)
    st = win.state
    st.run_opf_study()
    wait_opf(win, 60.0)
    assert st.opf_result is None and st.opf_status() == "none"
    assert "OPF gagal dihitung" in win.doc.message and "galat uji di proses pekerja" in win.doc.message


def test_opf_usang(win):
    run_fresh(win)
    st, doc = win.state, win.doc
    assert doc.edit_field("load", "D-01", "mw", "Beban", "310", False)
    pump()
    assert st.opf_status() == "stale" and st.opf_result is not None
    doc.undo()
    pump()
    assert st.opf_status() == "fresh"
    st.set_opf_option(mode="dc")  # opsi berubah: usang juga
    assert st.opf_status() == "stale"
    st.set_opf_option(mode="ac")
    assert st.opf_status() == "fresh"
    st.set_opf_option(cond="level")
    assert st.opf_status() == "stale"


def test_opf_usang_bila_model_disunting_saat_hitung(win):
    load_contoh(win)
    st, doc = win.state, win.doc
    st.run_opf_study()
    assert doc.edit_field("load", "D-01", "mw", "Beban", "310", False)  # model berubah selama hitungan
    wait_opf(win)
    assert st.opf_result is not None and st.opf_status() == "stale"
    assert "usang" in doc.message


def test_opsi_tidak_dikenal_ditolak(win):
    st = win.state
    with pytest.raises(ValueError):
        st.set_opf_option(mode="xx")
    with pytest.raises(ValueError):
        st.set_opf_option(cond="xx")
    with pytest.raises(TypeError):
        st.set_opf_option(bukan_opsi=1)
    assert st.opf_options == OpfOptions()


def test_opf_tidak_memblok(win):
    """Pola test_hc_tidak_memblok: antarmuka menanggapi <= 200 ms selama hitungan OPF di proses terpisah."""
    load_contoh(win)
    win.state.run_opf_study()
    worst = wait_opf(win)
    assert win.state.opf_result is not None and win.state.opf_result.status == "optimal"
    assert worst <= 0.2, f"selang terbesar {worst * 1000:.0f} ms"


def test_terapkan_dispatch_undo(win):
    res = run_fresh(win)
    st, doc = win.state, win.doc
    before = model_hash(doc.net)
    n_hist = len(doc.past)
    n = doc.apply_dispatch(res)
    pump()
    assert n > 0 and len(doc.past) == n_hist + 1
    assert doc.past[-1].txt == f"Terapkan dispatch OPF ({res.hour_label})"
    gm = {g.id: g for g in doc.net.gens}
    tp = {b.id: b.tp for b in doc.net.buses}
    vm = {b.id: b.vm for b in res.buses}
    for g in res.gens:
        assert gm[g.id].p == pytest.approx(g.p)
        if tp[g.bus] in ("Slack", "PV"):
            assert gm[g.id].vset == pytest.approx(vm[g.bus])
    assert st.opf_status() == "stale"
    with pytest.raises(ValueError):  # hasil tidak berlaku lagi untuk model yang sudah diubah
        doc.apply_dispatch(res)
    doc.undo()
    pump()
    assert model_hash(doc.net) == before and st.opf_status() == "fresh"


def test_terapkan_dispatch_dc_tanpa_vset(win):
    load_contoh(win)
    st, doc = win.state, win.doc
    st.set_opf_option(mode="dc")
    st.run_opf_study()
    wait_opf(win)
    res = st.opf_result
    assert res.status == "optimal" and res.mode == "dc"
    vset = {g.id: g.vset for g in doc.net.gens}
    assert doc.apply_dispatch(res) > 0
    assert {g.id: g.vset for g in doc.net.gens} == vset  # DC: hanya p


def test_terapkan_dispatch_tolak_tidak_berlaku(win):
    doc = win.doc
    res = OpfResult("infeasible", "ac", doc.year, "uji", model_hash=model_hash(doc.net))
    with pytest.raises(ValueError):
        doc.apply_dispatch(res)
    ok = OpfResult("optimal", "ac", doc.year + 1, "uji", model_hash=model_hash(doc.net))
    with pytest.raises(ValueError):  # varian lain
        doc.apply_dispatch(ok)
    assert not doc.past


def test_tutup_jendela_menghentikan_proses(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_opf_study()
    proc = st._opf_proc
    st.shutdown_opf()
    assert proc.exitcode is not None and not st.opf_running and st._opf_proc is None

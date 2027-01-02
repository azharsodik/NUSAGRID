"""State UI studi OPF: hitungan di proses `spawn`, status berlaku/usang, batal, dan "Terapkan dispatch" yang bisa
di-undo. Model contoh asli tidak layak OPF pada 2026, jadi uji yang butuh hasil optimal memakai `opf_ref.contoh_opf()`.
"""
import dataclasses
import multiprocessing
import pickle
import threading
import time

import pytest
from PySide6.QtCore import QCoreApplication

import opf_jobs
from conftest import pump
from nusagrid.core.model import Gen, Switch
from nusagrid.engine.opf import OpfBus, OpfGen, OpfOptions, OpfResult, opf_is_current, run_opf
from nusagrid.engine.opf_job import OpfJob
from nusagrid.engine.postprocess import model_hash
from nusagrid.ui import state as state_mod
from opf_ref import chain118, contoh_opf


@pytest.fixture
def win(win):
    """Jendela conftest; proses OPF yang masih berjalan dihentikan juga bila uji gagal di tengah jalan."""
    yield win
    win.state.shutdown_opf()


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


def wait_proc(job, limit: float = 30.0) -> float:
    """Putar peristiwa sampai proses OPF sudah dimulai; kembalikan selang terbesar antar putaran (detik)."""
    worst, start = 0.0, time.perf_counter()
    last = start
    while job.proc is None:
        QCoreApplication.processEvents()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        assert now - start < limit, "proses OPF tidak dimulai"
        time.sleep(0.002)
    return worst


def load_contoh(win, net=None) -> None:
    win.doc.replace_model(net or contoh_opf(), "Model contoh OPF")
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
    job = st._opf_job
    wait_proc(job)
    proc = job.proc
    wait_opf(win)
    res = st.opf_result
    assert isinstance(res, OpfResult) and res.status == "optimal" and res.cost is not None
    assert st.opf_status() == "fresh" and st.study_status("opf") == "fresh" and st.study_result("opf") is res
    assert opf_is_current(res, win.doc.net, win.doc.year, st.opf_run_options())
    assert model_hash(win.doc.net) == before  # studi tidak mengubah model
    job._thread.join(30.0)  # hasil diserahkan sebelum proses ditunggu
    assert proc.exitcode == 0 and st._opf_job is None  # proses selesai sendiri sesudah mengirim hasil
    assert win.doc.message.startswith("AC-OPF") and "optimal" in win.doc.message


def test_proses_anak_tanpa_qt():
    """Proses anak OPF tidak memuat PySide6 maupun nusagrid.ui (impor cepat, start() tidak menunggu Qt)."""
    box, done = [], threading.Event()

    def on_done(msg):
        box.append(msg)
        done.set()

    job = OpfJob(opf_jobs.opf_modul, contoh_opf(), 2026, OpfOptions(), on_done)
    job.start()
    assert done.wait(60.0)
    assert box == [("ok", [])]
    job._thread.join(30.0)
    assert job.cancel() and job.proc.exitcode == 0


def test_opf_jalan_dua_kali_ditolak(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_opf_study()
    job = st._opf_job
    st.run_opf_study()  # hitungan kedua tidak dimulai selama yang pertama berjalan
    assert st._opf_job is job and "masih dihitung" in win.doc.message


def test_opf_batal(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_opf_study()
    job = st._opf_job
    assert st.opf_status() == "running"
    wait_proc(job)
    proc = job.proc
    t = time.perf_counter()
    while time.perf_counter() - t < 1.5:  # anak mengimpor atau sudah tidur: terminate berlaku keduanya
        QCoreApplication.processEvents()
        time.sleep(0.01)
    assert proc.is_alive()
    t = time.perf_counter()
    st.cancel_opf()
    took = time.perf_counter() - t
    assert took <= 0.2, f"batal {took:.2f} s"
    assert not st.opf_running and st.opf_status() == "none" and st._opf_job is None
    job._thread.join(10.0)
    assert proc.exitcode is not None  # proses sudah mati (terminate)
    assert "dibatalkan" in win.doc.message
    pump()
    assert st.opf_result is None


def test_opf_batal_saat_mulai(win, monkeypatch):
    """Batal tepat sesudah Hitung (proses mungkin belum dimulai): <= 200 ms dan tidak ada proses yang tertinggal."""
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_opf_study()
    job = st._opf_job
    t = time.perf_counter()
    st.cancel_opf()
    took = time.perf_counter() - t
    assert took <= 0.2, f"batal {took:.2f} s"
    assert not st.opf_running and st.opf_status() == "none"
    job._thread.join(30.0)
    assert not job._thread.is_alive()
    assert job.proc is None or job.proc.exitcode is not None
    pump()
    assert st.opf_result is None


def test_opf_batal_hasil_lama_tetap(win, monkeypatch):
    res = run_fresh(win)
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    st = win.state
    st.run_opf_study()
    job = st._opf_job
    wait_proc(job)
    assert st.opf_status() == "running"
    st.cancel_opf()
    job._thread.join(10.0)
    assert job.proc.exitcode is not None
    assert st.opf_result is res and st.opf_status() == "fresh"
    assert "Hasil sebelumnya tetap dipakai" in win.doc.message


def test_opf_galat_di_proses(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_galat)
    st = win.state
    st.run_opf_study()
    wait_opf(win, 60.0)
    assert st.opf_result is None and st.opf_status() == "none"
    assert "OPF gagal dihitung" in win.doc.message and "galat uji di proses pekerja" in win.doc.message


def test_opf_proses_mati_tanpa_hasil(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_keluar)
    st = win.state
    st.run_opf_study()
    wait_opf(win, 60.0)
    assert st.opf_result is None and st.opf_status() == "none"
    assert "berhenti tanpa hasil (kode keluar 3)" in win.doc.message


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
    doc.set_year(2030)  # varian lain
    assert st.opf_status() == "stale"
    doc.set_year(2026)
    assert st.opf_status() == "fresh"
    st.set_pf_q_limits(not st.pf_q_limits)  # batas Q dipakai verifikasi
    assert st.opf_status() == "stale"
    st.set_pf_q_limits(not st.pf_q_limits)
    st.set_pf_tap_control(not st.pf_tap_control)  # kendali tap selalu mati di OPF: tidak mengusangkan
    st.set_pf_level(0.8)  # jam dari profil: level aliran daya tidak dipakai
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
    """Pola test_hc_tidak_memblok: antarmuka menanggapi <= 200 ms selama hitungan OPF di proses terpisah, termasuk
    panggilan run_opf_study sendiri."""
    load_contoh(win)
    t = time.perf_counter()
    win.state.run_opf_study()
    start = time.perf_counter() - t
    worst = max(start, wait_opf(win))
    assert win.state.opf_result is not None and win.state.opf_result.status == "optimal"
    assert worst <= 0.2, f"selang terbesar {worst * 1000:.0f} ms"


def test_opf_mulai_tidak_memblok_model_besar(win, monkeypatch):
    """Model 2.006 bus (pickle > 1 MB): memulai proses OPF tidak memacetkan antarmuka (start() di utas penunggu)."""
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    load_contoh(win, chain118(17))
    st = win.state
    t = time.perf_counter()
    st.run_opf_study()
    worst = time.perf_counter() - t
    job = st._opf_job
    assert len(job.blob) > 1_000_000
    worst = max(worst, wait_proc(job))
    last = t = time.perf_counter()
    while time.perf_counter() - t < 1.0:  # proses anak membaca masukan dan mengimpor mesin
        QCoreApplication.processEvents()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        time.sleep(0.002)
    assert job.proc.is_alive()
    st.cancel_opf()
    job._thread.join(10.0)
    assert job.proc.exitcode is not None
    assert worst <= 0.2, f"selang terbesar {worst * 1000:.0f} ms"


def test_terapkan_dispatch_undo(win):
    net = contoh_opf()
    net.gens.append(Gen("SP", "PLTS bus PQ", "solar", 30.0, 2020, None, "sg2", q_mode="pf", pf_g=0.95))
    load_contoh(win, net)
    st, doc = win.state, win.doc
    st.run_opf_study()
    wait_opf(win)
    res = st.opf_result
    assert res.status == "optimal"
    before = model_hash(doc.net)
    n_hist = len(doc.past)
    n = doc.apply_dispatch(res)
    pump()
    assert n > 0 and len(doc.past) == n_hist + 1
    assert doc.past[-1].txt == f"Terapkan dispatch OPF ({res.hour_label})"
    gm = {g.id: g for g in doc.net.gens}
    tp = {b.id: b.tp for b in doc.net.buses}
    vm = {b.id: b.vm for b in res.buses}
    pq = [g for g in res.gens if tp[g.bus] not in ("Slack", "PV")]
    assert [g.id for g in pq] == ["SP"]
    for g in res.gens:
        assert gm[g.id].p == pytest.approx(g.p, abs=5e-6) and gm[g.id].p == round(gm[g.id].p, 6)
        assert g.regulating == (tp[g.bus] in ("Slack", "PV"))
        if tp[g.bus] in ("Slack", "PV"):
            assert gm[g.id].vset == pytest.approx(vm[g.bus])
    assert gm["SP"].vset is None  # bus PQ: vset tidak ditulis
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
    job = st._opf_job
    wait_proc(job)
    win.doc.dirty = False  # tanpa dialog simpan
    win.close()  # closeEvent -> shutdown_opf
    assert job.proc.exitcode is not None and not st.opf_running and st._opf_job is None


def _lambat_mulai(monkeypatch, detik: float, masuk: threading.Event = None) -> None:
    """Process.start() diperlambat (seperti model besar): Batal dan tutup datang saat proses belum terdaftar. `masuk`
    di-set saat start() dimasuki (utas penunggu sudah tertahan di start)."""
    asli = multiprocessing.context.SpawnProcess.start

    def start(self):
        if masuk is not None:
            masuk.set()
        time.sleep(detik)
        asli(self)

    monkeypatch.setattr(multiprocessing.context.SpawnProcess, "start", start)


def test_opf_batal_tidak_menunggu_start(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    masuk = threading.Event()
    _lambat_mulai(monkeypatch, 1.5, masuk)
    st = win.state
    st.run_opf_study()
    job = st._opf_job
    assert masuk.wait(10.0), "start() tidak dipanggil"  # Batal pasti datang saat start masih tertahan
    t = time.perf_counter()
    st.cancel_opf()
    took = time.perf_counter() - t  # hanya panggilan Batal itu sendiri
    assert took <= 0.2, f"batal {took:.2f} s"
    assert st._opf_stopping == [job] and not job.isFinished()
    job._thread.join(30.0)
    assert job.isFinished() and (job.proc is None or job.proc.exitcode is not None)


def test_tutup_sesudah_batal_menunggu_utas_penunggu(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    _lambat_mulai(monkeypatch, 0.4)
    st = win.state
    st.run_opf_study()
    job = st._opf_job
    time.sleep(0.05)
    st.cancel_opf()
    st.shutdown_opf()
    assert job.isFinished() and (job.proc is None or job.proc.exitcode is not None) and not st._opf_stopping


def test_tutup_saat_start_lambat_dirujuk_orphans(win, monkeypatch):
    monkeypatch.setattr(state_mod, "_opf_target", opf_jobs.opf_tidur)
    monkeypatch.setattr(state_mod, "_ORPHANS", [])
    _lambat_mulai(monkeypatch, 2.5)
    st = win.state
    st.run_opf_study()
    job = st._opf_job
    time.sleep(0.05)
    t = time.perf_counter()
    st.shutdown_opf()
    assert time.perf_counter() - t <= 1.5  # tunggu berbatas JOIN_S
    assert state_mod._ORPHANS == [(job, None)]
    job._thread.join(30.0)
    assert job.isFinished() and (job.proc is None or job.proc.exitcode is not None)


def test_hasil_diserahkan_sebelum_proses_selesai():
    box, done = [], threading.Event()

    def on_done(msg):
        box.append((msg, job.proc.is_alive()))
        done.set()

    job = OpfJob(opf_jobs.opf_lambat_keluar, contoh_opf(), 2026, OpfOptions(), on_done)
    job.start()
    assert done.wait(60.0)
    assert box == [(("ok", "hasil"), True)]
    job._thread.join(30.0)
    assert job.isFinished() and job.proc.exitcode is not None


def test_batal_tidak_menyerahkan_hasil():
    """Batal sesudah proses berjalan: on_done tidak pernah dipanggil dan proses dihentikan."""
    box = []
    job = OpfJob(opf_jobs.opf_tidur, contoh_opf(), 2026, OpfOptions(), box.append)
    job.start()
    t = time.perf_counter()
    while job.proc is None:
        assert time.perf_counter() - t < 30.0
        time.sleep(0.005)
    job.cancel(timeout=0)
    job._thread.join(30.0)
    assert job.isFinished() and job.proc.exitcode is not None and box == []


@pytest.mark.parametrize("mode", ["ac", "dc"])
def test_terapkan_dijepit_dan_dibulatkan(win, mode):
    """P dijepit ke batas yang dipakai OPF lalu dibulatkan 1e-6; vset hanya untuk pembangkit `regulating` pada AC."""
    doc = win.doc
    load_contoh(win)
    a, b = doc.net.gens[0].id, doc.net.gens[1].id
    bus = doc.net.gens[0].bus
    gens = [OpfGen(a, bus, "coal", 11.9999983, 0.0, 0.0, 0.0, (), False, True, 12.0, 30.0),
            OpfGen(b, bus, "coal", 30.0000004, 0.0, 0.0, 0.0, (), False, False, 0.0, 29.99999996)]
    res = OpfResult("optimal", mode, doc.year, "uji", gens=gens, buses=[OpfBus(bus, 1.0123456789, 0.0, 0.0)],
                    model_hash=model_hash(doc.net))
    vset = doc.net.get("gen", b).vset
    old_a = doc.net.get("gen", a).vset
    assert doc.apply_dispatch(res) == 2
    ga, gb = doc.net.get("gen", a), doc.net.get("gen", b)
    assert (ga.p, gb.p) == (12.0, 30.0) and gb.vset == vset
    assert ga.vset == (1.012346 if mode == "ac" else old_a)


def test_opfgen_bawaan_tidak_mengatur():
    g = OpfGen("G", "a", "coal", 1.0, 0.0, 0.0, 0.0, (), False)
    assert g.regulating is False and g.p_lo is None and g.p_hi is None
    assert pickle.loads(pickle.dumps(dataclasses.replace(g, regulating=True))).regulating is True


def test_terapkan_dispatch_bus_gabungan_saklar(win):
    """Bus PV pembangkit digabung saklar tertutup dengan bus PQ yang lebih dulu di model (wakil bertipe PQ di model):
    vset tetap ditulis karena OPF mengatur tegangan di bus gabungan itu."""
    net = contoh_opf()
    bm = net.bus_map()
    g = next(x for x in net.gens if bm[x.bus].tp == "PV")
    pv = bm[g.bus]
    net.buses.insert(net.buses.index(pv), dataclasses.replace(pv, id="rel2", nm="Rel 2", tp="PQ"))
    net.switches.append(Switch("S-1", "Kopel", "rel2", pv.id, "bb", True, 2020))
    load_contoh(win, net)
    res = run_opf(win.doc.net, win.doc.year, OpfOptions())
    assert res.status == "optimal", res.issues
    got = next(x for x in res.gens if x.id == g.id)
    assert got.bus == "rel2" and got.regulating
    win.doc.apply_dispatch(res)
    vm = {b.id: b.vm for b in res.buses}
    assert win.doc.net.get("gen", g.id).vset == round(vm["rel2"], 6)

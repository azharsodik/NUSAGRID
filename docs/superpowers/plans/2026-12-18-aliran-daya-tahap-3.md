# Aliran daya tahap 3 (Kontrol) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Aliran daya menjalankan kontrol otomatis (OLTC, shunt bertingkat terkendali, slack terdistribusi) dan beban ZIP, dengan pandapower sebagai mesin utama dan mesin native sebagai cek silang.

**Architecture:** Kolom baru masuk model sebagai kunci opsional (sidik model lama tidak berubah). `convert.build_plan` menyusun data kontrol per pulau (`IslandControls`). `pp_pf` memasang pengendali pandapower, menjalankan `runpp(run_control=..., distributed_slack=...)`, lalu membaca keadaan akhir (`ControlState`: posisi tap, langkah shunt, P pembangkit). Dari keadaan itu disusun `PFCase` terkendali yang dipakai cek silang native dan pascaproses. ZIP masuk `PFCase` (larik per bus) dan persamaan native (galat dan Jacobian), sehingga cek silang tetap berlaku.

**Tech Stack:** Python 3.13 (`.venv`), PySide6, numpy/scipy, pandapower 3.5.6 (opsional; `pandapower.control.DiscreteTapControl`, `DiscreteShuntController`).

**Spec:** `docs/superpowers/specs/2026-12-07-aliran-daya-lengkap-design.md` (disetujui). Bagian yang dilaksanakan: §3 (tap, OLTC, shunt bertingkat, ZIP, slack terdistribusi), §8.2–8.4, §9.4 (kolom OLTC), §9.6 (`slack_w`), §9.7, §9.8, §10, §11 (`ShuntResult`, `tap_pos`, PF16, PF17), §12 (grup "Tap", "Kendali"), §14 (tes per fitur), §15 tahap 3.

## Keputusan rencana yang perlu dicek pengguna

1. **OLTC hanya mengatur bus di salah satu ujung trafonya.** `DiscreteTapControl` pandapower hanya mengatur sisi `hv` atau `lv`. Akibatnya `ctrl_bus` harus berupa bus `a` atau `b` trafo itu; kosong berarti sisi tegangan rendah (§9.4). Bus lain memunculkan PF20 dan OLTC trafo itu tidak dijalankan.
2. **`mvar` shunt adalah Q per tingkat.** Q aktif = `mvar` × `step`. Model lama (kolom `steps` kosong) dihitung sebagai 1 tingkat aktif, jadi hasilnya tidak berubah. `step` kosong berarti semua tingkat aktif. Judul kolom Excel "Kapasitas (Mvar)" tetap, supaya berkas lama terbaca.
3. **Pita shunt terkendali dipetakan ke setpoint dan toleransi.** `DiscreteShuntController` memakai `vm_set_pu` = (vmin + vmax)/2 dan `tol` = (vmax − vmin)/2.
4. **Slack terdistribusi hanya diikuti pembangkit pengatur tegangan** (bus Slack dan PV). `slack_w` pada pembangkit di bus PQ diabaikan dengan temuan PF20 (info).
5. **ZIP hanya berlaku pada aliran daya seimbang.** Aliran daya tak seimbang dan hubung singkat tetap memakai daya konstan; hal ini dicatat di asumsi hasil studi itu.
6. **Data kontrol yang tidak lengkap tidak memblokir hitungan.** Contohnya OLTC tanpa `tap_min`/`tap_max`/`tap_step`, atau pita dengan vmin ≥ vmax. Kontrol itu dilewati dengan temuan PF20 (caution), dan hitungan tetap berjalan pada posisi tap atau tingkat yang tercatat.
7. **"Kapasitor" berganti nama menjadi "Shunt"** di antarmuka, lembar Excel, dan nama berkas CSV (§9.8). Lembar dan berkas CSV bernama "Kapasitor" tetap dibaca. `mvar` negatif (reaktor) diterima.

## Global Constraints

- Semua kolom baru opsional dan masuk `OPTIONAL_KEYS`. Model tanpa kolom baru menghasilkan sidik model dan angka hasil yang sama persis dengan sebelumnya (`test_model_hash_model_lama_tetap` dan tes angka model contoh tetap lulus tanpa diubah).
- pandapower tetap opsional. `nusagrid/core` tidak pernah mengimpor pandapower di tingkat modul. Tanpa pandapower, mesin native menghitung dengan ZIP dan langkah shunt/tap yang tercatat, tanpa kontrol otomatis, dan memunculkan PF16 yang menyebut kontrol yang tidak dijalankan (§8.3).
- Cek silang: |ΔV| ≤ 1e-6 pu dan selisih sudut ≤ 1e-4° (`pp_pf.CC_DV_PU`, `CC_DVA_DEG`), dihitung atas kasus terkendali akhir (tap terpilih, langkah shunt terpilih, P hasil slack terdistribusi, batas Q, ZIP tetap ZIP).
- Tes per fitur dibandingkan dengan hitungan pandapower langsung pada jaringan kecil yang sama: |ΔV| ≤ 1e-6 pu, posisi tap dan langkah shunt sama persis.
- Opsi baru di `PowerFlowOptions` dengan nilai bawaan: `tap_control=True`, `shunt_control=True`, `distributed_slack=False`. Semua tercatat di `res.meta["options"]`.
- Kode temuan baru: PF17 (caution, "Kontrol mentok di batas, pita tegangan tidak tercapai"), PF20 (caution/info, "Data kontrol tidak lengkap atau tidak berlaku"). PF16 diperluas ke semua kontrol.
- Pengecualian pandapower ditangkap dan diterjemahkan. Pesan asli hanya masuk log solver (§8.4).
- Teks antarmuka, pesan, dan dokumen dalam bahasa Indonesia; angka desimal memakai koma (`fmt`).
- Trailer commit: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Model lama tanpa kolom baru:** hasil aliran daya model contoh dan model impor IEEE identik dengan sebelum tahap 3, termasuk cek silang. Dipasang di Task 4 (`test_tanpa_kontrol_hasil_sama_dengan_tahap_2`).
2. **Pita tegangan tidak tercapai** (tap atau tingkat mentok di batas): hasil tetap keluar, PF17 menyebut elemen dan tegangan bus kendali, posisi tap di batas. Dipasang di Task 4 dan Task 5.
3. **Pengendali pandapower gagal konvergen atau melempar galat:** pulau dilaporkan tidak konvergen dengan pesan Indonesia tetap (PF07), aplikasi tidak jatuh, dan pesan asli masuk log solver. Dipasang di Task 4 (`test_pengendali_gagal_diterjemahkan`).
4. **Kontrol diminta tetapi mesin native dipakai:** hasil dihitung tanpa kontrol, dan PF16 menyebut setiap kontrol yang tidak dijalankan. Dipasang di Task 7.
5. **Beban ZIP pada tegangan jauh dari 1 pu:** beban bus yang dilaporkan dihitung pada tegangan hasil, sehingga neraca pulau (`balance_error_mw`) tetap ≈ 0. Dipasang di Task 3 (`test_zip_neraca_pada_tegangan_rendah`).

---

### Task 1: Kolom model kontrol, ZIP, dan shunt bertingkat

**Files:**
- Modify: `nusagrid/core/model.py`, `nusagrid/core/excel_io.py`, `nusagrid/core/viewmodel.py`
- Test: `tests/test_model_kontrol.py` (baru), `tests/test_excel_io.py`

**Interfaces:**
- Produces (dipakai semua task berikutnya):
  - `Trafo.oltc: Optional[bool]`, `Trafo.ctrl_bus: Optional[str]`, `Trafo.ctrl_vmin: Optional[float]`, `Trafo.ctrl_vmax: Optional[float]`
  - `Gen.slack_w: Optional[float]`
  - `Load.zp: Optional[float]`, `Load.ip: Optional[float]` (persen)
  - `Cap.steps: Optional[int]`, `Cap.step: Optional[int]`, `Cap.ctrl: Optional[bool]`, `Cap.ctrl_vmin: Optional[float]`, `Cap.ctrl_vmax: Optional[float]`
  - `model.cap_steps(c) -> tuple[int, int]`: (jumlah tingkat, tingkat aktif); kosong → (1, 1); `step` kosong → semua tingkat aktif; tingkat aktif dijepit ke 0..jumlah.
  - `model.cap_mvar(c) -> float`: `num(c.mvar) * cap_steps(c)[1]`.
  - `model.load_zip(d) -> tuple[float, float]`: (zp/100, ip/100), kosong → 0.
  - `excel_io`: tipe kolom `"bool"` (ditulis "ya" atau kosong; dibaca "ya" → True, kosong → None, nilai lain → peringatan dan dikosongkan). Kolom `eq` (Ekuivalen) memakai tipe ini.

- [ ] **Step 1: Tulis tes yang gagal** di `tests/test_model_kontrol.py`:

```python
def test_kolom_baru_opsional_sidik_lama_tetap():
    net = Document().net
    assert all(k not in d for d in net.to_dict()["trafos"] for k in ("oltc", "ctrl_bus", "ctrl_vmin", "ctrl_vmax"))
    assert all(k not in d for d in net.to_dict()["caps"] for k in ("steps", "step", "ctrl", "ctrl_vmin", "ctrl_vmax"))
    assert all(k not in d for d in net.to_dict()["loads"] for k in ("zp", "ip"))
    assert all("slack_w" not in d for d in net.to_dict()["gens"])

def test_cap_steps_dan_mvar():
    c = Cap("K", "K", "b", 10.0, 2026)
    assert cap_steps(c) == (1, 1) and cap_mvar(c) == 10.0
    c.steps = 4
    assert cap_steps(c) == (4, 4) and cap_mvar(c) == 40.0
    c.step = 2
    assert cap_mvar(c) == 20.0
    c.step = 9
    assert cap_steps(c) == (4, 4)
    c.mvar = -5.0  # reaktor
    assert cap_mvar(c) == -20.0

def test_load_zip():
    d = Load("D", "D", "b", 10.0, 0.9)
    assert load_zip(d) == (0.0, 0.0)
    d.zp, d.ip = 30.0, 20.0
    assert load_zip(d) == pytest.approx((0.3, 0.2))

def test_kolom_kontrol_bolak_balik_excel_dan_csv(tmp_path):
    # isi satu nilai untuk setiap kolom baru pada model contoh, export_workbook/import_workbook dan
    # export_csv/import_csv: to_dict() sama persis dengan asli
    ...
```

Tes terakhir mengisi `oltc=True, ctrl_bus=<bus b trafo>, ctrl_vmin=0.98, ctrl_vmax=1.02` pada satu trafo, `slack_w=2.0` pada satu pembangkit, `zp=30, ip=20` pada satu beban, dan `steps=4, step=2, ctrl=True, ctrl_vmin=0.97, ctrl_vmax=1.03` pada satu kapasitor.

- [ ] **Step 2: Jalankan; pastikan gagal** — `.venv/Scripts/python -m pytest tests/test_model_kontrol.py -q` → gagal (atribut atau fungsi belum ada).

- [ ] **Step 3: Implementasi.**
  - Tambahkan field di dataclass (`model.py`, setelah field yang ada) dan masukkan semua kuncinya ke `OPTIONAL_KEYS`.
  - Tambahkan `cap_steps`, `cap_mvar`, `load_zip`.
  - Kolom Excel/CSV (judul persis):
    - Trafo: "OLTC" (bool), "Bus kendali" (str), "Pita bawah (pu)" (float, 3), "Pita atas (pu)" (float, 3);
    - Pembangkit: "Bobot slack" (float, 2);
    - Beban: "Impedansi konstan (%)" (float, 1), "Arus konstan (%)" (float, 1);
    - Kapasitor: "Jumlah tingkat" (int), "Tingkat aktif" (int), "Kendali" (bool), "Pita bawah (pu)", "Pita atas (pu)".
  - `excel_io`: tipe `"bool"` menggantikan penanganan khusus `eq`. Konstanta `EQ_YES` menjadi `YES = "ya"`. Pembacaan nilai tak dikenal memberi peringatan "nilai '<v>' tidak dikenal (isi 'ya' atau kosong). Dikosongkan."
  - `viewmodel.SPEC`:
    - trafo: di bawah kepala "Tap" tambahkan `oltc` (chips Ya/Tidak), `ctrl_bus` (chips: bus a dan b trafo), `ctrl_vmin`, `ctrl_vmax` (num, 3, "pu");
    - gen: `slack_w` (num, 2, "") di grup "Operasi";
    - load: `zp`, `ip` (num, 1, "%") di bawah kepala baru "Model beban";
    - cap: kepala "Kendali" berisi `steps`, `step` (num, 0), `ctrl` (chips Ya/Tidak), `ctrl_vmin`, `ctrl_vmax`.
  - `value_bad`/validasi panel: `zp`, `ip` di 0..100 dan jumlahnya ≤ 100; `steps` ≥ 1; `step` 0..steps; pita 0,8..1,2 pu; `slack_w` ≥ 0.

- [ ] **Step 4: Jalankan tes** — `tests/test_model_kontrol.py tests/test_excel_io.py tests/test_import_mpc.py tests/test_document.py` lulus.

- [ ] **Step 5: Commit** "Kolom model kontrol, ZIP, dan shunt bertingkat (opsional)".

### Task 2: Kapasitor menjadi Shunt

**Files:**
- Modify: `nusagrid/core/constants.py` (`KIND_NAME["cap"] = "Shunt"`), `nusagrid/core/excel_io.py` (`SHEET_NAME["cap"] = "Shunt"`, pembacaan lembar/CSV "Kapasitor"), `nusagrid/core/document.py` (nama elemen baru "Shunt baru N"), `nusagrid/core/validate.py` dan `nusagrid/core/viewmodel.py` (label), `nusagrid/ui/*` (label yang memuat "Kapasitor"), `tests/*` (10 rujukan)
- Test: `tests/test_excel_io.py`, `tests/test_ui.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: `excel_io.SHEET_ALIASES = {"cap": ("Kapasitor",)}`, dipakai `import_workbook` dan `import_csv`.

- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_lembar_kapasitor_lama_tetap_dibaca`: buku kerja dengan lembar "Kapasitor" (judul kolom lama) → `caps` terbaca, tanpa galat.
  - `test_csv_kapasitor_lama_tetap_dibaca`: set CSV dengan `<base>_Kapasitor.csv` terbaca.
  - `test_ekspor_memakai_lembar_shunt`: hasil `export_workbook` punya lembar "Shunt" dan tidak punya "Kapasitor".
  - `test_reaktor_mvar_negatif_diterima`: `mvar = -20` tidak memunculkan temuan validasi dan tidak ditandai merah di panel.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi.** Ganti label pengguna "Kapasitor"/"kapasitor" menjadi "Shunt"/"shunt" di antarmuka dan pesan. Nama elemen contoh di `sample.py` ("Kapasitor GI ...") tetap, karena itu data. Kunci internal `cap` tetap. `mvar` negatif diterima di validasi dan `viewmodel` (keluarkan `mvar` dari kunci positif bila ada). Simbol skematik shunt negatif digambar sebagai reaktor bila simbolnya sudah ada; bila belum, cukup label "Mvar" dengan tanda minus.
- [ ] **Step 4: Jalankan** `tests/test_excel_io.py tests/test_ui.py tests/test_validate*.py tests/test_document.py` → lulus. Ubah tes lama yang memeriksa teks "Kapasitor" hanya pada teks labelnya.
- [ ] **Step 5: Commit** "Kapasitor menjadi Shunt; lembar dan CSV lama tetap dibaca".

### Task 3: Beban ZIP di kedua mesin

**Files:**
- Modify: `nusagrid/engine/schema.py` (`PFCase`), `nusagrid/engine/native.py`, `nusagrid/engine/convert.py`, `nusagrid/engine/pp_pf.py`, `nusagrid/engine/postprocess.py`, `nusagrid/engine/admittance.py` (`bus_injection` bila memakai `pd`)
- Test: `tests/test_zip.py` (baru)

**Interfaces:**
- Consumes: `model.load_zip`.
- Produces:
  - `PFCase.pz, qz, pi, qi: np.ndarray` (MW/Mvar pada 1 pu, bagian impedansi konstan dan arus konstan; bawaan nol; diperiksa berhingga). `pd`/`qd` hanya bagian daya konstan.
  - `schema.load_at(case, vm: np.ndarray) -> np.ndarray`: beban kompleks per bus (MW + jMvar) pada besar tegangan `vm`: `pd + pz·vm² + pi·vm` (dan Q-nya).
  - `native._sbus_spec(case, vm=None)`: `vm` None = 1 pu.

- [ ] **Step 1: Tulis tes yang gagal** di `tests/test_zip.py`:
  - `test_zip_native_cocok_pandapower_langsung`: jaringan 3 bus (slack 150 kV, dua beban dengan zp/ip berbeda, satu di antaranya Q tetap). NUSAGRID native dan pandapower dibandingkan dengan `pp.runpp` atas jaringan pandapower yang dibangun manual (`create_load(..., const_z_p_percent=zp, const_i_p_percent=ip, const_z_q_percent=zp, const_i_q_percent=ip)`). Syarat: |ΔV| ≤ 1e-6 pu.
  - `test_zip_cek_silang_lolos`: `res.meta` cek silang ok, tanpa PF15.
  - `test_zip_neraca_pada_tegangan_rendah`: beban ZIP 100 % impedansi di ujung saluran panjang (V ≈ 0,9 pu). `BusResult.p_load_mw` = P·V² dan |`balance_error_mw`| < 1e-6.
  - `test_tanpa_zip_kasus_sama`: model contoh menghasilkan `pz = pi = 0` dan tegangan identik dengan sebelumnya (bandingkan dengan `PFCase` yang dibangun ulang tanpa kolom ZIP).
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi.**
  - `convert.build_plan` membagi tiap beban: P·(1 − z − i) ke `pd`, P·z ke `pz`, dan P·i ke `pi` (begitu juga Q).
  - Native: `S_spec(V) = (pg − load_at(case,|V|)) / base`. Jacobian menambah `diag((2·Sz·|V| + Si)/base)` ke `dS_dVm`; tanda: galat = S(V) − S_spec(V), dan S_spec turun terhadap |V|.
  - `pp_pf`: `create_loads` dengan keempat kolom persen.
  - `postprocess`: `p_load`/`q_load` per bus dan `p_gen` bus REF memakai `load_at`.
  - `_read` dan `crosscheck` memakai `_sbus_spec(fc, |V|)`.
- [ ] **Step 4: Jalankan** `tests/test_zip.py tests/test_engine*.py tests/test_validation_ieee.py tests/test_import_mpc.py` → lulus.
- [ ] **Step 5: Commit** "Beban ZIP pada mesin native dan pandapower".

### Task 4: OLTC dan keadaan kontrol akhir

**Files:**
- Modify: `nusagrid/engine/schema.py`, `nusagrid/engine/convert.py`, `nusagrid/engine/pp_pf.py`, `nusagrid/engine/manager.py`, `nusagrid/engine/postprocess.py`
- Test: `tests/test_kontrol_oltc.py` (baru)

**Interfaces:**
- Consumes: Task 1 (field trafo), Task 3 (`PFCase` ZIP).
- Produces:
  - `PowerFlowOptions.tap_control: bool = True`, `shunt_control: bool = True`, `distributed_slack: bool = False`.
  - `convert.IslandControls` (dataclass): `taps: list` berisi `TapCtrl(k: int, trafo: Trafo, side: str, vmin: float, vmax: float)` (k = indeks cabang pada `isl.branches`), `shunts: list` (diisi Task 5), `slack_w: dict` (diisi Task 6). `IslandPlan.controls: IslandControls`.
  - PF20 dari `build_plan` untuk OLTC yang datanya tidak lengkap. Syarat lengkap: `tap_min`, `tap_max`, `tap_step` terisi, `tap_min < tap_max`, pita 0 < vmin < vmax, dan `ctrl_bus` kosong atau salah satu ujung trafo.
  - `schema.ControlState` (dataclass): `taps: dict` (k → tap_pos), `steps: dict` (id shunt → step), `gen_p: dict` (id pembangkit → MW), `at_limit: list` berisi `(kind, id, text)`.
  - `RawSolution.state: Optional[ControlState] = None`, `RawSolution.case: Optional[PFCase] = None` (kasus terkendali sebelum batas Q; None = `isl.case`).
  - `convert.controlled_case(isl, net, plan, state) -> PFCase`: cabang trafo dibangun ulang dengan `_trafo_branch` memakai tap_pos dari `state.taps`. Bagian `bs` dan `pg` menyusul di Task 5 dan 6.
- [ ] **Step 1: Tulis tes yang gagal** di `tests/test_kontrol_oltc.py`. Jaringan: slack 150 kV → saluran → trafo 150/20 kV OLTC (tap_side hv, tap −9..9, langkah 1,25 %) → beban 20 kV.
  - `test_oltc_cocok_pandapower_langsung`: posisi tap NUSAGRID (`BranchResult.tap_pos`) = posisi tap pandapower dengan `DiscreteTapControl(net, t, vmin, vmax, side="lv")` dan `runpp(run_control=True)`, dan |ΔV| ≤ 1e-6.
  - `test_oltc_cek_silang_atas_kasus_terkendali`: cek silang ok.
  - `test_oltc_mentok_pf17`: beban berat sampai tap di `tap_max`, sehingga tegangan di bawah pita. PF17 muncul dan menyebut trafo serta tegangan bus kendali, `tap_pos == tap_max`, hasil `ok`/`partial` (tidak `blocked`).
  - `test_oltc_data_tidak_lengkap_pf20`: `oltc=True` tanpa `tap_max` memunculkan PF20, dan tap tetap di `tap_pos` tercatat.
  - `test_oltc_bus_kendali_bukan_ujung_pf20`.
  - `test_tap_control_mati_tap_tetap`: `PowerFlowOptions(tap_control=False)` → tap = tap_pos tercatat.
  - `test_pengendali_gagal_diterjemahkan`: monkeypatch `pandapower.runpp` agar melempar `ControllerNotConverged` → PF07 dengan pesan tetap, dan pesan asli ada di `solver_log`.
  - `test_tanpa_kontrol_hasil_sama_dengan_tahap_2`: model contoh dan `case14` impor memberi tegangan identik (≤ 1e-12) dengan nilai yang direkam sebelum perubahan. Rekam nilainya di awal task, simpan di tes sebagai pembanding hitungan dengan semua opsi kontrol mati.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi.**
  - `pp_pf._build` mengembalikan juga peta trafo pandapower → k.
  - Bila `opt.tap_control` dan `isl.controls.taps` tidak kosong, pasang `DiscreteTapControl(pn, ti, vmin, vmax, side=side)` dan `runpp(..., run_control=True)`.
  - `_read` membaca `pn.trafo.tap_pos` ke `ControlState.taps`, dan tap yang berada di `tap_min`/`tap_max` sementara tegangan bus kendali di luar pita ke `at_limit`.
  - Susun `sol.case = controlled_case(...)`. Admitansi dan galat dihitung dari kasus itu.
  - `manager` dan `crosscheck` memakai `sol.case or isl.case`.
  - `postprocess` memakai `sol.case or isl.case` untuk aliran cabang. `BranchResult.tap_pos` diambil dari `state.taps` bila ada, dan PF17 dibuat dari `state.at_limit`.
  - `ControllerNotConverged` dan galat lain jatuh ke jalur kegagalan `solve_island` yang sudah ada (pesan "pandapower tidak konvergen").
- [ ] **Step 4: Jalankan** `tests/test_kontrol_oltc.py tests/test_engine*.py tests/test_validation_ieee.py tests/test_zip.py` → lulus.
- [ ] **Step 5: Commit** "OLTC dengan pengendali tap pandapower; cek silang atas kasus terkendali".

### Task 5: Shunt bertingkat terkendali dan hasil shunt

**Files:**
- Modify: `nusagrid/engine/convert.py`, `nusagrid/engine/pp_pf.py`, `nusagrid/engine/postprocess.py`, `nusagrid/engine/schema.py`
- Test: `tests/test_kontrol_shunt.py` (baru)

**Interfaces:**
- Consumes: Task 4 (`IslandControls`, `ControlState`, `controlled_case`).
- Produces:
  - `convert.ShuntCtrl(cap: Cap, steps: int, vset: float, tol: float)` di `IslandControls.shunts`.
  - `bs` kasus = `cap_mvar` (tingkat aktif).
  - `schema.ShuntResult(id: str, bus: str, q_mvar: float, step: int, steps: int)` dengan Q pada tegangan hasil = Q aktif·V².
  - `PowerFlowResult.shunts: dict` (id → ShuntResult). `controlled_case` mengisi `bs` dari `state.steps`.
- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_shunt_bertingkat_tanpa_kendali`: steps 4, step 2, mvar 10 → bs 20 Mvar; Q hasil = 20·V².
  - `test_shunt_terkendali_cocok_pandapower_langsung`: langkah terpilih sama dengan `DiscreteShuntController(net, s, vm_set_pu=(vmin+vmax)/2, tol=(vmax-vmin)/2)` + `runpp(run_control=True)`, dan |ΔV| ≤ 1e-6.
  - `test_shunt_mentok_pf17`.
  - `test_shunt_pita_tidak_sah_pf20`.
  - `test_shunt_control_mati`.
  - `test_reaktor_negatif_menurunkan_tegangan`.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi.** pandapower: `create_shunts(q_mvar=-mvar_per_tingkat, step=aktif, max_step=steps)`. Pengendali dipasang bila `opt.shunt_control`. Langkah akhir dibaca dari `pn.shunt.step`. `postprocess` mengisi `res.shunts` untuk semua shunt beroperasi di pulau terhitung.
- [ ] **Step 4: Jalankan** `tests/test_kontrol_shunt.py tests/test_kontrol_oltc.py tests/test_engine*.py` → lulus.
- [ ] **Step 5: Commit** "Shunt bertingkat terkendali dan hasil shunt".

### Task 6: Slack terdistribusi

**Files:**
- Modify: `nusagrid/engine/convert.py`, `nusagrid/engine/pp_pf.py`, `nusagrid/engine/postprocess.py`
- Test: `tests/test_slack_terdistribusi.py` (baru)

**Interfaces:**
- Consumes: Task 4.
- Produces: `IslandControls.slack_w` (id pembangkit → bobot > 0, hanya pembangkit pengatur). `state.gen_p` dari `res_gen.p_mw` dan `res_ext_grid.p_mw`. `controlled_case` mengisi `pg` bus PV dari `gen_p`.
- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_slack_terdistribusi_cocok_pandapower_langsung`: dua pembangkit PV dan satu slack dengan bobot 1:2:1. P tiap pembangkit sama dengan `runpp(distributed_slack=True)` pada jaringan manual dengan `slack_weight` yang sama (selisih ≤ 1e-6 MW), dan |ΔV| ≤ 1e-6.
  - `test_slack_terdistribusi_mati_bawaan`: tanpa opsi, hasil sama dengan slack tunggal.
  - `test_bobot_pada_pembangkit_pq_pf20_info`.
  - `test_semua_bobot_nol_tidak_berpengaruh`: opsi aktif tetapi semua bobot kosong → hasil slack tunggal dan satu baris log.
  - `test_cek_silang_slack_terdistribusi_lolos`.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi.** Bobot `ext_grid` = jumlah `slack_w` pembangkit di bus slack. `GenResult.p_mw` dari `gen_p`; pembangkit di bus slack berbagi P ext_grid seperti sekarang. PF08 dan PF13 memakai P slack hasil.
- [ ] **Step 4: Jalankan** test file ini dan tes mesin → lulus.
- [ ] **Step 5: Commit** "Slack terdistribusi dengan bobot pembangkit".

### Task 7: PF16 semua kontrol, opsi di antarmuka, halaman hasil dan ekspor

**Files:**
- Modify: `nusagrid/engine/manager.py` (`_pf16`), `nusagrid/engine/postprocess.py` (asumsi dan metadata), `nusagrid/engine/present.py` (`is_current`, tabel shunt), `nusagrid/engine/export.py` (lembar Shunt), `nusagrid/ui/state.py`, `nusagrid/ui/right_panel.py`
- Test: `tests/test_engine_run.py`, `tests/test_engine_present.py`, `tests/test_ui_powerflow.py`

**Interfaces:**
- Consumes: Task 4–6.
- Produces:
  - `present.is_current(res, net, year, level, options: Optional[dict] = None)`: membandingkan `enforce_q_limits`, `tap_control`, `shunt_control`, `distributed_slack`. Parameter lama `enforce_q_limits` digantikan. Ubah pemanggilnya.
  - `present.shunt_table(res)`.
  - `UiState.pf_tap_control`, `pf_shunt_control`, `pf_dist_slack` beserta setter-nya.
  - Chip "OLTC", "Shunt", "Slack terdistribusi" di samping chip "Batas Q".
- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_pf16_native_menyebut_semua_kontrol`: model dengan OLTC, shunt terkendali, bobot slack, dan batas Q, dihitung dengan `engine="native"` → satu PF16 yang detailnya menyebut keempat kontrol itu, dan hasil terhitung.
  - `test_opsi_kontrol_masuk_meta`.
  - `test_hasil_usang_bila_opsi_kontrol_berubah`.
  - `test_chip_kontrol_memicu_hitung_ulang` (UI).
  - `test_tabel_shunt_di_halaman_dan_ekspor`.
  - `test_diagnosis_memakai_opsi_kontrol_hasil`: opsi diagnosis diambil dari `res.meta["options"]`.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi.**
  - PF16 tunggal berjudul "Kontrol otomatis tidak dijalankan". Detailnya menyebut kontrol yang diminta dan ada datanya, ditambah saran memilih atau memasang pandapower (pola teks yang ada).
  - Asumsi hasil mencatat status setiap kontrol.
  - Asumsi aliran daya tak seimbang dan hubung singkat menyebut "beban ZIP dihitung sebagai daya konstan".
- [ ] **Step 4: Jalankan** `tests/test_engine_run.py tests/test_engine_present.py tests/test_ui_powerflow.py tests/test_ui_result_export.py` → lulus.
- [ ] **Step 5: Commit** "Opsi kontrol di antarmuka, PF16 semua kontrol, tabel shunt".

### Task 8: Impor kontrol dari pandapower dan dokumentasi

**Files:**
- Modify: `nusagrid/engine/import_pp.py`, `README.md`, `docs/Catatan-Desain.md`
- Test: `tests/test_import_pp.py`

**Interfaces:**
- Consumes: Task 1–6.
- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_impor_zip_pp`: `const_z_p_percent`/`const_i_p_percent` → `zp`/`ip`. Bila persen Q berbeda dari P, dipakai P dan muncul peringatan.
  - `test_impor_shunt_bertingkat_pp`: `step`, `max_step` → `steps`/`step`, dan `mvar` per tingkat.
  - `test_impor_discretetapcontrol_pp`: pengendali → `oltc`, pita, `ctrl_bus` sisi.
  - `test_impor_discreteshuntcontroller_pp`: pengendali → `ctrl`, pita = set ± tol.
  - `test_impor_slack_weight_pp`.
  - `test_pengendali_lain_diperingatkan`: pengendali jenis lain memunculkan peringatan dan tidak diimpor.
  - `test_hasil_impor_terkendali_cocok_runpp`: jaringan pandapower dengan tap dan shunt terkendali diimpor lalu dihitung. Hasilnya sama dengan `runpp(run_control=True)` pada berkas aslinya (|ΔV| ≤ 1e-6).
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi** pemetaan di atas. Peringatan `net.controller` yang lama diganti pemetaan.
- [ ] **Step 4: Dokumentasi.**
  - README: bagian "Kontrol aliran daya", berisi opsi, kolom, dan PF16/PF17/PF20.
  - Catatan-Desain bagian 13: arsitektur `ControlState`/kasus terkendali, Keputusan 1–7, dan batasan.
- [ ] **Step 5: Jalankan seluruh suite** `.venv/Scripts/python -m pytest tests -q` → semua lulus, lalu commit "Impor kontrol pandapower; dokumentasi kontrol aliran daya".

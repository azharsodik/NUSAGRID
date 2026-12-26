# Hubung Singkat Lengkap — Tahap 3 (Inverter dan Isian Data) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pembangkit inverter dapat dihitung dengan mode "Arus reaktif sesuai grid code" (iteratif, native), semua data hubung singkat dapat diisi dari panel properti, dan sisa tindak lanjut tahap 1–2 ditutup.

**Architecture:** Kolom opsional baru pada `Gen` (`k_sc`, `sc_mode`, `k_q`, `k2`, `xr_g`) masuk model, Excel/CSV dan `FaultCase`. Inverter mode `gridcode` diselesaikan dengan iterasi titik tetap teredam di atas faktor LU yang sudah ada: di `fault_native.solve_fault` untuk satu titik, dan tervektor atas semua bus gangguan di `sc_native` untuk semua bus (IEC dan ANSI). Panel properti mendapat kelompok "Hubung singkat" dengan placeholder nilai tipikal.

**Tech Stack:** Python 3.13, PySide6 6.12, numpy/scipy (sudah ada lewat pandapower 3.5.6). Tidak ada dependensi baru.

**Spec:** `docs/superpowers/specs/2026-12-25-hubung-singkat-lengkap-design.md` — §2 Tahap 3, §9, §11 (Tahap 3), §13.4. Tahap 1–2 sudah selesai (main 3b443d0); keputusannya ada di `docs/Catatan-Desain.md` §20.

## Global Constraints

- Python 3.13, PySide6 6.12, pandapower 3.5.6. Tidak ada dependensi baru.
- Tes tanpa internet dan tanpa registry. Undo copy-on-write (`Document._work()`, `net.own`).
- Panel kanan 380 px. Jendela minimum 1280×620. Teks antarmuka bahasa Indonesia.
- Kolom model baru bersifat opsional. Model tanpa kolom baru menghasilkan sidik model dan berkas Excel yang sama persis dengan sebelumnya (kunci baru masuk `OPTIONAL_KEYS`).
- Anti-sasaran: angka yang berubah diam-diam. Model tanpa kolom baru (semua inverter mode `iec`) memberi Ik"/ip/Ith/Ib/idc/ANSI yang sama persis dengan main 3b443d0, kecuali yang disebut di tugas ini.
- Setiap nilai tipikal yang dipakai dilaporkan SC01 (juga untuk data baru). Setiap asumsi tercantum di asumsi hasil.
- Mode `gridcode` (§13.4): titik awal tanpa beban, tegangan prafault 1,0 pu, hanya arus reaktif; tidak bergantung pada hasil aliran daya. Asumsi ini dicantumkan di hasil.
- Rumus `gridcode` (§9): Iq = min(k_q·ΔV, k)·In, ΔV = penurunan tegangan urutan positif di terminal; urutan negatif opsional I2 = k2·V2; total arus dibatasi k·In; iteratif titik tetap dengan redaman; konvergensi dilaporkan. Tes: Iq sesuai rumus dan konvergen dalam ≤ 20 iterasi.
- Bawaan: `k_q` = 2; `k2` = 0 (tanpa urutan negatif); `sc_mode` kosong = `iec`.
- Kinerja (§10): gangguan satu titik 2.000 bus ≤ 0,5 s hitung; hitungan semua bus tidak boleh lebih dari 1,5× waktu main sekarang pada `spread_2000` (IEC 0,86 s, ANSI 1,23 s) bila semua inverter mode `iec`. Tes kinerja hanya bertanda `slow`, dijalankan dengan listrik PLN.
- Kunci API tidak pernah masuk berkas model, ekspor, cache, pesan atau log.
- Commit diakhiri trailer agen yang mengerjakan.

### Ketetapan perencana (keputusan saya atas izin pengguna "pilih yang terbaik")

1. **Satuan dan arah mode gridcode.** In_pu = Sn/base (Sn dari `machine_sn`). ΔV_j = max(0, 1 − |V1_j|). Arus urutan positif yang disuntikkan: I1_j = −j·Iq_j·V1_j/|V1_j| (reaktif tertinggal tegangan terminal); bila |V1_j| < 1e-6 pakai sudut u_j prafault. Urutan negatif: inverter berperilaku seperti admitansi induktif y2 = −j·k2·In_pu, jadi arus yang disuntikkan ke jaringan I2_j = −y2·V2_j (|I2_j| = k2·|V2_j|·In_pu, sesuai I2 = k2·V2 di §9). Batas total: bila |I1_j| + |I2_j| > k·In_pu, urutan positif diutamakan dan |I2_j| dipotong ke k·In_pu − |I1_j| (tidak negatif).
2. **Iterasi.** Mulai dari Iq = k·In (mode IEC). Redaman α = 0,5 pada Iq dan I2: x ← x + α(f(x) − x). Toleransi: max |Δ| ≤ 1e-6·max(1, k·In_pu) pu. Batas 50 iterasi; tidak konvergen → hasil iterasi terakhir dipakai dan temuan baru **SC11 caution "Iterasi inverter grid code tidak konvergen"** (satu per pulau/titik, detail menyebut iterasi dan sisa).
3. **Ik" dengan inverter gridcode.** Penjumlahan besaran ala pandapower hanya untuk inverter mode `iec`. Inverter `gridcode` disumbangkan lewat solusi fasor (arus gangguan hasil superposisi dengan arus iterasi), dicatat di asumsi. ip: sumbangan inverter tetap √2·|I_inv di bus| tanpa DC, sama dengan tahap 2. Ib: μ = 1. idc: inverter tidak menyumbang.
4. **Kasus minimum** tetap tanpa inverter (Ruling K tahap 1), apa pun modenya.
5. **ANSI** memakai arus inverter gridcode hasil iterasi gangguan 3 fasa di bus itu (jaringan X), sebagai sumber jauh (NACD) seperti inverter IEC.
6. **Cek silang pandapower** dilewati untuk pulau yang memuat inverter `gridcode` (pandapower tidak punya mode ini); dicatat di asumsi, bukan SC07.
7. **`xr_g` (X/R mesin sinkron, X"d/Ra)** menggantikan tipikal `Typicals.gen_xr` = 40 untuk jaringan R ANSI dan idc; kosong = tipikal + SC01 (perilaku main). **`k_sc`** menggantikan `Typicals.inverter_k` = 1,2; kosong = tipikal + SC01. `k_q` kosong pada inverter gridcode = 2 dan dilaporkan SC01; `k2` kosong = 0, cukup di asumsi (pilihan, bukan data peralatan).
8. Kolom inverter (`k_sc`, `sc_mode`, `k_q`, `k2`) hanya bermakna untuk jenis `INVERTER_TYPES`; `xr_g` hanya untuk mesin sinkron. Nilai pada jenis lain diabaikan mesin dan disembunyikan di panel.

## Review Focus

1. Model lama tanpa kolom baru: semua angka dan sidik sama persis dengan main — tes digest/golden di Task 1 dan Task 3.
2. Inverter gridcode di bus yang tegangannya hampir 0 (gangguan tepat di terminalnya): tanpa NaN/peringatan, Iq = k·In — tes di Task 2.
3. Pulau hanya berisi inverter gridcode (tanpa sumber tegangan): SC02 seperti sekarang, tidak iterasi tanpa akhir — tes di Task 3.
4. Mengosongkan kolom lewat panel (hapus angka) kembali ke tipikal dan placeholder tampil lagi; undo mengembalikan nilai — tes di Task 4.
5. Nilai tak masuk akal dari Excel/panel (k_sc ≤ 0, k_q < 0, k2 < 0, xr_g ≤ 0, sc_mode lain): ditolak atau ditandai merah, tidak membuat mesin crash — tes di Task 1 dan Task 4.

---

### Task 1: Kolom pembangkit hubung singkat dan pemakaiannya di `FaultCase`

**Files:**
- Modify: `nusagrid/core/model.py`, `nusagrid/core/excel_io.py` (dan CSV bila memakai skema yang sama), `nusagrid/engine/typical.py`, `nusagrid/engine/fault_case.py`, `nusagrid/engine/sc_native.py`
- Test: `tests/test_excel_io.py`, `tests/test_fault_case.py`, `tests/test_sc_native.py`, `tests/test_studi_topologi.py`

**Interfaces:**
- Produces:
  - `Gen.k_sc: Optional[float]`, `Gen.sc_mode: Optional[str]` (`"iec"` | `"gridcode"`), `Gen.k_q: Optional[float]`, `Gen.k2: Optional[float]`, `Gen.xr_g: Optional[float]`; semua di `OPTIONAL_KEYS`.
  - `SC_MODES = ("iec", "gridcode")` dan `SC_MODE_TEXT = {"iec": "IEC 60909 sumber arus", "gridcode": "Arus reaktif sesuai grid code"}` di `core/model.py`.
  - Kolom Excel sheet pembangkit: "k arus hubung singkat" (`k_sc`), "Mode hubung singkat" (`sc_mode`, menerima nilai kunci atau teks `SC_MODE_TEXT`), "k_q grid code" (`k_q`), "k2 urutan negatif" (`k2`), "X/R mesin" (`xr_g`).
  - `ISource` mendapat `mode: str = "iec"`, `k: float` (faktor k), `in_pu: float` (arus pengenal pu), `k_q: float = 2.0`, `k2: float = 0.0`; `i_pu` tetap = k·In_pu.
  - `FaultCase.dc: bool` (dibangun dengan `dc=True`); `sc_native.breaking` memberi ValueError bila kasus rasio idc yang diterimanya tidak `dc` (tindak lanjut tahap 2).
- Consumes: `Typicals.inverter_k`, `Typicals.gen_xr`, `pp_net.machine_sn`.

- [ ] **Step 1: Tulis tes gagal**
  - `test_kolom_pembangkit_sc_bolak_balik` (test_excel_io): tulis-baca Excel dengan kelima kolom terisi, nilai sama; `sc_mode` "Arus reaktif sesuai grid code" terbaca "gridcode".
  - `test_kolom_pembangkit_sc_tidak_sah` (test_excel_io): `k_sc` 0 atau negatif, `k_q` negatif, `k2` negatif, `xr_g` ≤ 0, `sc_mode` "abc" → baris ditandai dengan pesan peringatan yang ada polanya, nilai tidak dipakai (Review Focus 5).
  - `test_model_tanpa_kolom_baru_sidik_sama` (test_studi_topologi): digest `sc` dan sidik model contoh sama persis dengan main (salin nilai yang ada; jangan hitung dari kode baru).
  - `test_k_sc_menggantikan_tipikal` (test_fault_case): inverter dengan `k_sc=1.5` → `ISource.i_pu == 1.5*In_pu` dan tanpa SC01 "k arus hubung singkat"; kosong → 1,2 dan SC01.
  - `test_xr_g_menggantikan_tipikal` (test_fault_case): mesin dengan `xr_g=80` → R jaringan ANSI/idc = X"d/80, tanpa SC01 "X/R mesin".
  - `test_breaking_tolak_kasus_bukan_dc` (test_sc_native): kasus rasio tanpa `dc=True` → ValueError.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan. Ikuti pola kolom opsional `sn`/`xdss`/`sk` (model, `to_dict`, Excel, validasi rentang seperti `RANGE_KEYS`). Mode `gridcode` belum dihitung di tugas ini: `ISource.mode` diisi, mesin masih memakai k·In tetap.
- [ ] **Step 4:** Jalankan file tes di atas dan `tests/test_engine_shortcircuit.py tests/test_sc_ansi.py tests/test_engine_fault.py`; harus lolos.
- [ ] **Step 5:** Commit "Kolom hubung singkat pembangkit: k, mode inverter, k_q, k2, X/R mesin".

### Task 2: Mode gridcode pada gangguan satu titik (iteratif)

**Files:**
- Modify: `nusagrid/engine/fault_native.py`, `nusagrid/engine/fault.py`, `nusagrid/engine/shortcircuit.py` (hanya `RULES`/docstring SC11)
- Test: `tests/test_fault_native.py`, `tests/test_engine_fault.py`

**Interfaces:**
- Consumes: `ISource.mode/k/in_pu/k_q/k2` (Task 1).
- Produces:
  - `solve_fault(...)` tetap bertanda tangan sama; `FaultSolution` mendapat `i_inv: np.ndarray` (arus urutan positif tiap inverter, pu kompleks), `i_inv2: np.ndarray` (urutan negatif), `iterations: int`, `converged: bool`.
  - Fungsi murni `gridcode_current(v1: complex, v2: complex, u_ang: complex, k: float, in_pu: float, k_q: float, k2: float) -> tuple[complex, complex]` di `fault_native.py` (Ketetapan 1).
  - SC11 caution di `RULES` dan di `fault.py` bila `converged` False.
  - Baris asumsi: "Inverter mode grid code: Iq = min(k_q·ΔV, k)·In dari titik awal tanpa beban (tegangan prafault 1,0 pu, hanya arus reaktif), diselesaikan iteratif."

- [ ] **Step 1: Tulis tes gagal**
  - `test_gridcode_current_rumus`: v1 = 0,6∠0 → |I1| = min(2·0,4, k)·In, sudut −90°; v1 = 0,95 → 0,1·In; v1 = 0 → k·In memakai `u_ang` (Review Focus 2, tanpa peringatan dengan `-W error::RuntimeWarning`); k2 = 0,5, v2 = 0,2 → |I2| = 0,1·In dan dipotong bila |I1|+|I2| > k·In.
  - `test_gridcode_tegangan_diketahui_konvergen_20`: sumber + saluran + inverter, gangguan 3F di bus jauh; tegangan terminal hasil solusi memenuhi |I1| = min(k_q·(1−|V1|), k)·In dalam 1e-6, `converged` True, `iterations` ≤ 20 (spec §11).
  - `test_gridcode_mode_iec_tidak_berubah`: semua inverter `iec` → hasil `solve_fault` identik bit dengan sebelum (bandingkan dengan konstanta dari main).
  - `test_gridcode_tidak_konvergen_sc11`: paksa batas iterasi 1 lewat parameter privat → SC11 di hasil `run_fault`.
  - `test_kcl_gridcode`: KCL titik gangguan per fasa ≤ 1e-6 relatif dengan inverter gridcode dan k2 > 0.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan. Arus inverter masuk superposisi lewat `fx.z_inv` (urutan positif) dan kolom Z2 bus inverter untuk urutan negatif (faktorkan dan simpan seperti `z_inv`, hanya bila ada k2 > 0). Ik" mengikuti Ketetapan 3.
- [ ] **Step 4:** Jalankan `tests/test_fault_native.py tests/test_engine_fault.py tests/test_fault_case.py`; harus lolos.
- [ ] **Step 5:** Commit "Inverter mode grid code pada gangguan satu titik (iteratif)".

### Task 3: Mode gridcode pada hitungan semua bus (IEC dan ANSI)

**Files:**
- Modify: `nusagrid/engine/sc_native.py`, `nusagrid/engine/sc_ansi.py`, `nusagrid/engine/shortcircuit.py`
- Test: `tests/test_sc_native.py`, `tests/test_sc_ansi.py`, `tests/test_engine_shortcircuit.py`

**Interfaces:**
- Consumes: `gridcode_current` (Task 2), `ISource` (Task 1).
- Produces: `all_bus` dan `ansi_all_bus` menghitung inverter gridcode tervektor atas semua bus gangguan (iterasi pada array n × n_inv memakai baris Z1/Z2 bus inverter); `AllBus.converged: np.ndarray` (n,) bool; SC11 satu per pulau bila ada bus tidak konvergen; cek silang dilewati untuk pulau dengan inverter gridcode (Ketetapan 6) dengan baris asumsi.

- [ ] **Step 1: Tulis tes gagal**
  - `test_all_bus_gridcode_sama_dengan_satu_titik`: model contoh dengan dua inverter gridcode; Ik" 3F/2F/1F `all_bus` di 5 bus sama dengan `solve_fault` per bus dalam 1e-9 relatif.
  - `test_all_bus_semua_iec_tidak_berubah`: model contoh asli → `run_short_circuit` IEC dan ANSI identik dengan main (golden yang ada tetap lolos tanpa diubah).
  - `test_pulau_hanya_inverter_gridcode_sc02` (Review Focus 3): SC02, tidak ada iterasi.
  - `test_ansi_gridcode_sumber_jauh`: inverter gridcode masuk NACD sebagai sumber jauh; I int ANSI di bus inverter memakai arus iterasi 3F.
  - `test_cek_silang_dilewati_gridcode`: pulau dengan inverter gridcode tidak memanggil pandapower dan asumsinya tercantum.
  - `test_kinerja_gridcode_2000` (`slow`): `spread_2000` dengan semua inverter gridcode, `run_short_circuit` tanpa cek silang ≤ 3 s; semua `iec` ≤ 1,5× angka main (Global Constraints).
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan. Untuk tiap bus gangguan k, tegangan terminal inverter j = prafault + Σ Z[j,m]·I_m − Z[j,k]·If(k); iterasi bersama untuk semua k (vektor), berhenti per kolom yang sudah konvergen. Ib/idc mengikuti Ketetapan 3.
- [ ] **Step 4:** Jalankan `tests/test_sc_native.py tests/test_sc_ansi.py tests/test_engine_shortcircuit.py tests/test_studi_topologi.py`; harus lolos. Tes `slow` dengan `NUSAGRID_PERF=1` hanya bila listrik PLN.
- [ ] **Step 5:** Commit "Inverter mode grid code pada hitungan semua bus IEC dan ANSI".

### Task 4: Isian data hubung singkat di panel properti

**Files:**
- Modify: `nusagrid/core/viewmodel.py`, `nusagrid/ui/right_panel.py`, `nusagrid/core/document.py` (bila validasi edit ada di sana)
- Test: `tests/test_viewmodel.py`, `tests/test_ui.py`

**Interfaces:**
- Consumes: kolom Task 1, `SC_MODE_TEXT`.
- Produces:
  - `FieldRow.hint: str = ""` — teks placeholder nilai tipikal untuk kolom kosong (mis. `"tipikal 0,20"`), dihitung dari `Typicals()` bawaan dan data elemen (X"d per jenis, Sk" per kV, inverter k 1,2, k_q 2, X/R 40, Z0 = 3·Z1 untuk R0/X0 saluran, vector group tipikal).
  - Kelompok `("—", "Hubung singkat", "head", ...)` di `SPEC`:
    - bus: kelompok "Pemutus" yang ada tetap;
    - line: `r0`, `x0` (Ω/km), `c0` (nF/km);
    - trafo: `vg` (chips: vector group yang didukung mesin native + "Kosong"), `vk0` (%), `vkr0` (%) — kelompok "Pentanahan netral" yang ada tetap;
    - trafo3: `vg` (chips), `vk0_hm/hl/ml`, `vkr0_hm/hl/ml`;
    - gen: `sn` (MVA), `xdss` (pu), `xr_g`, `sk` (MVA, hanya jenis impor), `k_sc`, `sc_mode` (chips `SC_MODE_TEXT`), `k_q`, `k2` (tiga terakhir hanya jenis inverter; `k_q`/`k2` hanya bila mode gridcode).
- [ ] **Step 1: Tulis tes gagal**
  - `test_spec_hubung_singkat_per_jenis` (viewmodel): baris dan urutan kunci di atas; pembangkit batubara tidak menampilkan `k_sc`; solar menampilkan `k_sc`, `sc_mode`; `k_q` muncul hanya saat `sc_mode="gridcode"`.
  - `test_placeholder_tipikal` (viewmodel): gen coal kosong → hint X"d "0,20"; saluran 150 kV kosong r0 → hint 3·r.
  - `test_panel_isi_dan_kosongkan` (ui, Review Focus 4): isi `xdss` 0,18 lewat panel → model berubah, undo mengembalikan kosong, hint tampil lagi; hapus teks → kembali None.
  - `test_panel_tolak_nilai_tidak_sah` (ui, Review Focus 5): `k_sc` -1 ditandai merah/ditolak sesuai pola `RANGE_KEYS`.
  - `test_panel_muat_380`: kelompok baru muat 380 px (pola tes lebar yang ada).
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan; ikuti pola kelompok "Pemutus" dan chip `ansi_rating` (tipe "group"). Pastikan `git show --stat` memuat `right_panel.py`.
- [ ] **Step 4:** Jalankan `tests/test_viewmodel.py tests/test_ui.py tests/test_ui_studies.py`; harus lolos.
- [ ] **Step 5:** Commit "Isian data hubung singkat di panel properti dengan placeholder nilai tipikal".

### Task 5: Titik gangguan ikut undo dan posisi ketik tidak terbawa

**Files:**
- Modify: `nusagrid/ui/state.py`, `nusagrid/ui/right_panel.py` (`FaultPointBox`)
- Test: `tests/test_ui_studies.py`

**Interfaces:**
- Produces: titik gangguan (`UiState.fault_point`) dipulihkan saat undo/redo mengembalikan elemen yang dihapus atau perubahan model yang memangkasnya (`_prune_fault_point`); posisi yang diketik di `FaultPointBox` direset ke posisi titik baru saat titik berganti.
- [ ] **Step 1: Tulis tes gagal**
  - `test_undo_hapus_saluran_memulihkan_titik_gangguan`: pilih titik di saluran L, hapus L (titik hilang), undo → titik kembali ke L dengan pos dan sirkuit semula.
  - `test_posisi_ketik_tidak_terbawa`: ketik 30 % tanpa Enter pada titik saluran A, pilih saluran B → kotak menampilkan posisi B (50 % bawaan), bukan 30.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan (simpan titik yang dipangkas beserta versi riwayat; pulihkan bila elemennya ada lagi setelah undo/redo).
- [ ] **Step 4:** Jalankan `tests/test_ui_studies.py tests/test_ui.py`; harus lolos.
- [ ] **Step 5:** Commit "Titik gangguan ikut undo; posisi ketik tidak terbawa ke titik baru".

### Task 6: Hasil, ekspor dan dokumentasi tahap 3

**Files:**
- Modify: `nusagrid/engine/present_study.py`, `nusagrid/engine/export_study.py`, `README.md`, `docs/Catatan-Desain.md`
- Test: `tests/test_engine_present_study.py`, `tests/test_engine_export.py`

**Interfaces:**
- Consumes: Task 1–3.
- Produces:
  - Tooltip bus dan rincian titik gangguan menyebut sumbangan inverter per mode ("grid code, n iterasi"); SC11 tampil di daftar temuan dengan teks dari `RULES`.
  - Ekspor: sheet pembangkit/sumber pada ekspor gangguan dan semua bus memuat mode, k, k_q, k2 yang dipakai (nilai tipikal ditandai seperti kolom tipikal yang ada).
  - README: mode inverter, isian panel, kolom Excel baru.
  - Catatan-Desain bagian baru "21. Hubung singkat lengkap (proyek 3, tahap 3)": rumus dan Ketetapan perencana 1–8, iterasi dan SC11, cek silang dilewati, kasus minimum, ANSI, isian panel, tindak lanjut yang ditutup (kolom X/R mesin menggantikan tipikal 40, `breaking` memeriksa kasus dc, undo titik gangguan), keterbatasan (tanpa arus sebelum gangguan, tanpa arus aktif).
- [ ] **Step 1: Tulis tes gagal**
  - `test_tooltip_inverter_gridcode`: memuat "grid code".
  - `test_ekspor_mode_inverter(tmp_path)`: kolom "Mode hubung singkat" dan "k_q grid code" terisi untuk inverter gridcode.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan `tests/test_engine_present_study.py tests/test_engine_export.py tests/test_ui_studies.py tests/test_ui_result_export.py`; harus lolos.
- [ ] **Step 5:** Commit "Tampilan, ekspor dan dokumentasi inverter grid code dan isian data".

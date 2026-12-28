# Tindak lanjut deret waktu — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Menutup tindak lanjut proyek 4: PF15 palsu pandapower di bus ZIP, impor Excel yang mengosongkan isian salah, target lembah > puncak ditolak, satu urutan BESS per pulau/cabang, arah aliran pangkas cabang, Q(V) native di dalam Newton dengan pembatalan di dalam putaran.

**Architecture:** Perubahan tersebar di modul yang sudah ada: `core/model.py` + `core/excel_io.py` (data), `engine/pp_pf.py` (jaringan pandapower), `engine/native.py` + `engine/gen_q.py` + `engine/manager.py` + `engine/timeseries.py` (Q(V)), `engine/ts_storage.py` + `engine/timeseries.py` (BESS). Tidak ada modul baru.

**Tech Stack:** Python 3.13, numpy/scipy, pandapower 3.5.6, PySide6 6.12, pytest.

**Spec:** docs/superpowers/specs/2026-12-28-deret-waktu-tindak-lanjut-design.md

## Global Constraints

- Uji: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest <files> -q -p no:cacheprovider -W error::RuntimeWarning`.
- Model tanpa data tahap 3 dan tanpa ZIP+sgen sebus memberi hasil identik dengan main: semua uji sidik (`_digest`, sha256) yang ada lolos tanpa diubah.
- Hasil native Q(V) sama dengan putaran luar lama dalam `QV_TOL_MVAR` (0,01 Mvar).
- Selisih tegangan pandapower dan native di bus ZIP dengan sgen ≤ 1e-6 pu.
- Uji tanpa internet dan tanpa menulis registry. Kunci API tidak pernah masuk berkas, log, atau pesan.
- Teks antarmuka dan temuan berbahasa Indonesia; angka dengan `fmt.fm` (koma desimal) seperti kode di sekitarnya.
- Kode temuan baru: hanya `TS12` (info, "Arah aliran cabang target tidak dapat ditentukan").
- Komit diakhiri `Co-Authored-By: <model Anda> <noreply@anthropic.com>`.

## Review Focus

1. Beban bersih bus ZIP bernilai negatif (PLTS > beban) dan tepat nol: pandapower tetap sama dengan native (Task 2 uji `test_zip_sgen_ekspor`).
2. Kurva Q(V) dengan tegangan tepat di V1/V2 (sudut kurva) dan Qmaks = 0: Newton native konvergen dan sama dengan putaran lama (Task 3 uji `test_qv_native_di_sudut_kurva`).
3. Pembatalan saat jam pertama memakai Q(V) yang berayun: `run_time_series` mengembalikan None tanpa menunggu 30 hitungan (Task 3 uji `test_batal_di_dalam_putaran_qv`).
4. BESS pangkas cabang yang aliran cabangnya berbalik sepanjang hari (ekspor siang): mengisi, SOC tidak turun di jam ekspor (Task 4 uji `test_cabang_aliran_balik_mengisi`).
5. Baris Excel dengan beberapa isian tahap 3 salah sekaligus: semua dikosongkan, satu peringatan per kolom, pembangkit tetap masuk (Task 1 uji `test_excel_beberapa_isian_salah`).

---

### Task 1: Data — target lembah, impor Excel ramah, kunci tahap 3

**Files:**
- Modify: `nusagrid/core/model.py` (`gen_data_error`, `GEN_T3_KEYS`, fungsi baru `gen_data_bad_keys`)
- Modify: `nusagrid/core/excel_io.py` (pembacaan baris pembangkit sekitar baris 862–890; pemetaan teks mode)
- Modify: `nusagrid/ui/profile_view.py` (catatan "dipotong" harian, sekitar baris 131)
- Test: `tests/test_excel_io.py` atau berkas uji Excel tahap 3 yang ada (cari `Baris dilewati` di tests), `tests/test_ts_bess.py`

**Interfaces:**
- Produces: `gen_data_bad_keys(g) -> tuple[str, ...]` di `core/model.py`: kunci isian yang menyebabkan pesan `gen_data_error(g)` pertama (kosong bila sah). Pasangan aturan: angka bukan bilangan → kunci itu; mode tak dikenal → kunci mode; `e_mwh` ≤ 0 → `("e_mwh",)`; efisiensi → `("eff",)`; SOC min/maks → isian yang terisi di antara `("soc_min","soc_max")`; SOC awal → `("soc0",)`; faktor daya → `("pf_g",)`; V1 ≥ V2 → isian terisi di antara `("qv_v1","qv_v2")`; Qmaks negatif → `("qv_q",)`; target lembah > target puncak → `("vf_target",)`.
- Produces: aturan baru di `gen_data_error`: bila `ps_target` dan `vf_target` keduanya terisi dan `vf_target > ps_target` → `f"Target lembah ({fm(vf,2)}) tidak boleh lebih besar dari Target puncak ({fm(ps,2)})."` (cek setelah aturan Qmaks).

- [ ] **Step 1: Tulis uji gagal**
  - `test_target_lembah_lebih_besar_ditolak`: `gen_data_error(Gen(..., ps_target=40, vf_target=50))` memuat "Target lembah"; `gen_data_bad_keys` sama dengan `("vf_target",)`; `vf_target=40` sah.
  - `test_gen_data_bad_keys_tiap_aturan`: parametrize atas setiap aturan di atas, harapan tupel kunci persis.
  - `test_excel_isian_salah_dikosongkan`: berkas Excel dengan satu pembangkit `eff=1.5`: pembangkit ada di model, `eff is None`, satu issue `warning` lembar "Pembangkit" yang kolomnya "Efisiensi" dan pesannya memuat "Dikosongkan"; tidak ada "Baris dilewati".
  - `test_excel_beberapa_isian_salah`: `eff=0`, `soc0=2`, `q_mode="xyz"` sekaligus → ketiganya None, tiga peringatan, pembangkit masuk.
  - `test_gen_t3_keys_tetap`: `GEN_T3_KEYS == ("e_mwh","eff","soc_min","soc_max","soc0","bs_mode","ps_target","ps_branch","vf_target","q_mode","pf_g","qv_v1","qv_v2","qv_q")`.
  - Ubah uji lama yang mengharapkan "Baris dilewati" untuk isian tahap 3 agar mengharapkan pengosongan (sebut di laporan uji mana).
- [ ] **Step 2: Jalankan, pastikan gagal karena alasan yang benar.**
- [ ] **Step 3: Implementasi.**
  - `gen_data_bad_keys` dan aturan baru di `model.py`. `GEN_T3_KEYS` diturunkan dari `GEN_T3_NUMBERS` dan dua kunci mode/teks (`bs_mode`, `ps_branch`, `q_mode`) dengan urutan tepat seperti uji.
  - Excel: ulangi paling banyak `len(GEN_T3_KEYS)` kali: `why = gen_data_error(g)`; bila ada, kosongkan `gen_data_bad_keys(g)` dengan `rd.issue("warning", "Pembangkit", r, <judul kolom XCol>, f"pembangkit {g.id}: {why} Dikosongkan.")`, lalu ulang. Judul kolom dari definisi `XCol` yang sama dengan penulisan.
  - Satu fungsi bantu `_mode_code(text, texts) -> Optional[str]` untuk pemetaan teks strategi BESS/mode Q (huruf besar/kecil bebas), dipakai keduanya; bila pola mode SC memakai pemetaan yang sama, pakai juga di sana.
  - `profile_view`: catatan "dipotong ke −1..1" pada tampilan harian hanya bila kurva hari yang ditampilkan (Januari) memang terpotong; tampilan 8.760 jam tetap memakai tanda seluruh tahun.
- [ ] **Step 4: Jalankan uji berkas yang disentuh + `tests/test_ts_bess.py` + uji Excel; semua lolos.**
- [ ] **Step 5: Komit** `Data tahap 3: target lembah ditolak, impor Excel mengosongkan isian salah`.

### Task 2: Pandapower — ZIP berbobot dan bus bantu untuk sgen

**Files:**
- Modify: `nusagrid/engine/pp_pf.py` (`_build`, bagian beban dan sgen; pemetaan hasil bila perlu)
- Test: `tests/test_pp_zip_sgen.py` (baru)

**Interfaces:**
- Consumes: `load_zip(d) -> (z, i)` dari `core/model.py`; `PPNet.bus_of/idx_of`.
- Produces: tidak ada API baru. Bus bantu tidak masuk `ppn.bus_of`, tidak tampil di hasil mana pun (bus, cabang, ekspor, peta).

- [ ] **Step 1: Tulis uji gagal** (jaringan kecil: slack — saluran — bus "c" 20 kV dengan beban ZIP dan PLTS PQ):
  - `test_zip_sgen_sama_native`: beban 10 MW, zp=40, ip=30; PLTS 6 MW → `run_power_flow` native vs pandapower: |ΔV| ≤ 1e-6 pu di semua bus, tidak ada PF15.
  - `test_zip_sgen_ekspor`: PLTS 25 MW (beban bersih negatif) dan PLTS 10 MW (beban bersih nol) → sama ≤ 1e-6 pu.
  - `test_dua_beban_zip_berbeda_sebus`: beban 8 MW zp=100 dan 2 MW zp=0 di bus sama, tanpa PLTS → sama ≤ 1e-6 pu.
  - `test_bus_bantu_tidak_tampil`: hasil pandapower memuat bus id yang sama persis dengan native (himpunan sama).
  - Uji sidik yang ada tetap lolos (model tanpa ZIP+sgen sebus menghasilkan jaringan pandapower yang sama).
- [ ] **Step 2: Jalankan, pastikan tiga uji pertama gagal (selisih ~1e-4..1e-3 pu).**
- [ ] **Step 3: Implementasi di `_build`.**
  - Per bus dengan ≥ 2 beban yang semuanya bertanda sama (P untuk bagian P, Q untuk bagian Q): semua beban di bus itu mendapat persentase berbobot `Σ p_k z_k / Σ p_k` (begitu juga I, dan untuk Q dengan bobot q). Selain itu persentase per beban tetap.
  - Bus "ber-ZIP" = bus yang persentase Z atau I-nya (P atau Q) tidak nol pada beban mana pun. Setiap sgen di bus ber-ZIP ditaruh di bus bantu (`vn_kv` sama, nama `"~" + id bus`) yang tersambung ke bus asal lewat impedansi sangat kecil. Pilih bentuk (elemen `impedance` atau switch bus-bus ber-`z_ohm`) yang memenuhi ≤ 1e-6 pu dan tidak mengganggu konvergensi; tulis alasannya di laporan.
  - Bus tanpa ZIP: sgen tetap di bus asal (jaringan identik dengan sebelumnya).
  - Pastikan pembacaan hasil (bus, cabang, rugi, cek silang `_hour_island` deret waktu) mengabaikan bus bantu dan elemen penyambungnya; rugi elemen penyambung harus ≈ 0 dan tidak dilaporkan.
- [ ] **Step 4: Jalankan `tests/test_pp_zip_sgen.py`, `tests/test_gen_q.py`, `tests/test_ts_bess.py` dan uji aliran daya pandapower yang ada (cari `engine="pandapower"`/`PandapowerEngine` di tests); semua lolos.**
- [ ] **Step 5: Komit** `Pandapower: ZIP berbobot per bus dan sgen di bus bantu (PF15 palsu)`.

### Task 3: Q(V) di dalam Newton native, awal pandapower dari native, pembatalan

**Files:**
- Modify: `nusagrid/engine/schema.py` (field opsional `PFCase`), `nusagrid/engine/native.py` (`_sbus_spec`, `_dspec_dvm`, `_solve`), `nusagrid/engine/gen_q.py`, `nusagrid/engine/manager.py` (`_solve_qv_island`), `nusagrid/engine/timeseries.py` (`_solve_hour`, `run_time_series`)
- Test: `tests/test_gen_q.py`

**Interfaces:**
- Produces: `PFCase` field opsional `qv: Optional[tuple] = None` = `(bus: np.ndarray[int], v1, v2, qmax: np.ndarray[float] Mvar)` sejajar butir Q(V). Bila terisi, injeksi Q bus menjadi `Σ qv_curve(|V_bus|)` dan Jacobian memuat turunannya (0 di luar [V1, V2], `-2 qmax/(V2-V1)` di dalam). `qd` kasus tidak memuat Q butir-butir itu (gunakan `apply_q` dengan q = 0 untuk butir Q(V)).
- Produces: `gen_q.native_qv_case(case: PFCase, isl, items: list) -> PFCase` dan `gen_q.Cancelled(Exception)`; `solve_qv(solve, items, q0, cancel: Optional[Callable[[], bool]] = None)` memeriksa `cancel()` sebelum setiap hitungan kedua dan seterusnya dan melempar `Cancelled`.
- Consumes: `qv_slots`, `item_q`, `with_q`, `apply_q` yang ada.

- [ ] **Step 1: Tulis uji gagal**
  - `test_qv_native_satu_hitungan`: model Q(V) uji yang ada (`test_qv_selesai_dan_sama_pandapower`): hitung native dengan kasus `native_qv_case` → konvergen, `|item_q(items,|V|) - q_hasil| ≤ QV_TOL_MVAR` dan V sama dengan hasil putaran lama ≤ 1e-4 pu; solver dipanggil sekali (hitung panggilan dengan monkeypatch `solve_newton`/penghitung).
  - `test_qv_native_di_sudut_kurva`: V1/V2 diatur supaya tegangan hasil tepat di sekitar V1, dan kasus `qv_q = 0` → konvergen, sama dengan putaran lama.
  - `test_pandapower_mulai_dari_q_native`: aliran daya engine pandapower pada model Q(V): jumlah hitungan pandapower ≤ 3.
  - `test_batal_di_dalam_putaran_qv`: `solve_qv` dengan `_fake` berayun dan `cancel` yang True setelah 2 panggilan → `Cancelled` dilempar dengan ≤ 3 panggilan solve; `run_time_series` dengan model `_lemah()` dan cancel yang True sesudah panggilan pertama → mengembalikan None.
  - Uji `test_qv_berayun_pf26`: bila Newton native kini konvergen untuk mesin native, ubah harapan untuk native (tanpa PF26, q sesuai kurva) dan pertahankan untuk pandapower bila masih berayun; catat di laporan.
- [ ] **Step 2: Jalankan, pastikan gagal.**
- [ ] **Step 3: Implementasi.**
  - native: `_sbus_spec(case, vm)` menambah `+1j * Q_qv(vm) / base_mva` per bus; `_dspec_dvm` menambah `+1j * dQ_qv/dV / base_mva`; `_solve` memakai jalur fungsi-tegangan bila ZIP **atau** `qv` ada. Batas Q, OLTC/shunt (`native_ctrl`) tidak diubah dan memakai kasus yang sama.
  - manager `_solve_qv_island`: mesin native → satu hitungan dengan `native_qv_case`; bila konvergen, `q = item_q(items, |V|)` dan pulau `with_q(isl, q)` untuk pelaporan, selesai True; bila tidak konvergen, jalankan putaran lama (cadangan; PF26 seperti sekarang bila gagal). Mesin pandapower → hitung native dulu untuk q awal (bila konvergen), lalu putaran lama dari q itu.
  - timeseries: jalur Q(V) per jam memakai `native_qv_case` lebih dulu dengan awal hangat; putaran lama hanya cadangan. `cancel` diteruskan ke `solve_qv` dan diperiksa di antara pulau; `Cancelled` ditangkap di `run_time_series` → `return None`.
  - Perbarui docstring modul `gen_q`, `manager`, `timeseries` yang menyebut putaran luar.
- [ ] **Step 4: Jalankan `tests/test_gen_q.py tests/test_ts_bess.py tests/test_ts_curtail.py` dan uji deret waktu lain (`tests/test_timeseries*.py`); semua lolos. Lalu ukur dengan skrip scratch `perf_t3_qv.py` (lihat dispatch) kasus 9×1500 MW 168 jam: catat ms/jam dan jam gagal di laporan (sebelum: 624 ms/jam, 63/168 gagal).**
- [ ] **Step 5: Komit** `Q(V) native di dalam Newton, awal pandapower dari native, batal di dalam putaran`.

### Task 4: BESS — satu urutan per pulau/cabang, arah aliran, TS12, target trafo3

**Files:**
- Modify: `nusagrid/engine/ts_storage.py` (`Battery`, `dispatch`, `make_batteries`), `nusagrid/engine/timeseries.py` (pembacaan `flows` sekitar baris 870; tabel kode temuan sekitar baris 82), `README.md`
- Test: `tests/test_ts_bess.py`

**Interfaces:**
- Produces: `Battery.side: int` (+1 BESS di sisi ujung `t` cabang target, −1 di sisi `f`, 0 = tak dapat ditentukan → pakai besar aliran). `Battery.group` kini kunci urutan: −2 untuk semua BESS pangkas beban pulau, indeks cabang untuk BESS pangkas cabang, −1 untuk jadwal/diam.
- Produces: `dispatch(bats, f, net_load, flows)` — `flows[i]` = P sisi asal cabang **bertanda** (MW, positif dari `f` ke `t`); `dispatch` sendiri mengubahnya menjadi aliran menuju sisi BESS (`side * P`, atau `|P|` bila side 0). Kembalian `(p, short)` dengan `short` = indeks semua BESS pangkas yang sisa akhir urutannya melebihi target BESS itu + `SHORT_TOL_MW`.
- Produces: temuan `TS12` info, judul `f"{nama}: arah aliran cabang target tidak dapat ditentukan"`, rincian menyebut cabang di jaring tertutup dan bahwa besar aliran dipakai.

- [ ] **Step 1: Tulis uji gagal**
  - `test_target_berbeda_satu_urutan`: dua BESS pangkas beban pulau, target 50 dan 45 MW, beban puncak 60 → total buang di jam puncak = 15 MW (bukan 10 + 15), BESS kedua hanya menutup sisa.
  - `test_cabang_aliran_balik_mengisi`: BESS di sisi hilir trafo target; PLTS hilir membuat aliran berbalik melebihi target di siang hari → P BESS < 0 (mengisi) di jam itu dan SOC naik; jam malam dengan aliran maju > target → membuang.
  - `test_cabang_di_jaring_tertutup_ts12`: cabang target dalam loop → satu TS12 (info), perilaku besar aliran seperti sebelumnya.
  - `test_ts09_per_bess`: dua BESS sama target yang tidak cukup → TS09 untuk keduanya.
  - `test_target_trafo3`: BESS dengan `ps_branch="trafo3:T3"` dikenali (tidak TS10) dan memakai aliran belitan HV.
  - `test_dua_bess_cabang_sama_berbagi_target` dan uji pangkas yang ada tetap lolos tanpa diubah harapannya, kecuali yang bergantung pada pengelompokan target berbeda (sebut di laporan).
- [ ] **Step 2: Jalankan, pastikan gagal.**
- [ ] **Step 3: Implementasi.**
  - `make_batteries`: sisi BESS dihitung sekali per BESS cabang: lepas cabang target dari graf cabang pulau (semua cabang beroperasi, termasuk belitan), BFS dari bus BESS; mencapai ujung `t` saja → +1, `f` saja → −1, keduanya → 0 + TS12. Kunci `"trafo3:ID"` dipetakan ke belitan HV trafo3 itu di `isl.branches`.
  - `dispatch`: sisa disimpan per kunci urutan (`group`); permintaan tiap BESS dari sisa urutannya; TS09 per BESS dari sisa akhir.
  - `timeseries`: `flows` memakai P bertanda (hapus `abs`).
  - README: ganti kalimat pengelompokan BESS dengan "BESS pangkas beban pulau diproses berurutan menurut model dalam satu urutan per pulau; BESS pangkas cabang dalam satu urutan per cabang target. Aliran cabang dibaca menurut arahnya terhadap sisi BESS."
  - Pecah dua baris > 120 karakter yang tersisa di `ts_storage.py`/`timeseries.py` (cari dengan `awk 'length > 120'`).
- [ ] **Step 4: Jalankan `tests/test_ts_bess.py tests/test_ts_curtail.py tests/test_gen_q.py` dan uji deret waktu lain; semua lolos.**
- [ ] **Step 5: Komit** `BESS: satu urutan per pulau/cabang, arah aliran cabang, TS12, target trafo3`.

### Task 5: Dokumen

**Files:**
- Modify: `docs/Catatan-Desain.md` (bab §25 baru "Tindak lanjut deret waktu"), `README.md` (bagian temuan: TS12; impor Excel mengosongkan isian tahap 3 salah)

- [ ] **Step 1:** §25 memuat: sebab PF15 palsu dan perbaikannya (ZIP berbobot, bus bantu), Q(V) di dalam Newton (rumus injeksi dan turunan, cadangan putaran luar, awal pandapower), urutan BESS per pulau/cabang dan aturan arah + TS12, impor Excel mengosongkan isian. Angka dengan koma desimal.
- [ ] **Step 2:** Jalankan `tests/test_docs*.py` bila ada (cek kode temuan terdokumentasi), lolos.
- [ ] **Step 3: Komit** `Catatan desain §25 dan README: tindak lanjut deret waktu`.

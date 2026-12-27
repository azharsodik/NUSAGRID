# Deret Waktu — Tahap 2 (Kendali Native, Penggeser Jam, Grafik) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pengguna dapat:
- menjalankan OLTC dan shunt bertingkat di mesin native, baik pada aliran daya biasa maupun per jam pada deret waktu (tap dibawa antarjam, operasinya dihitung);
- menggeser dan memutar jam pada kanvas dan peta;
- melihat grafik tegangan atau pembebanan elemen terpilih dan peta panas setahun;
- melihat profil elemen di panel properti;
- mengekspor deret penuh ke CSV.

**Architecture:**
- Modul baru `engine/native_ctrl.py` meniru aturan `DiscreteTapControl` dan `DiscreteShuntController` pandapower 3.5.6 di atas `solve_newton`. Modul ini dipakai `NativeEngine.solve_island` dan mesin deret waktu.
- Mesin deret waktu menyimpan posisi tap dan tingkat shunt per jam.
- `present_study.TsHourOverlay` memberi overlay satu jam. Kanvas dan peta mendapat jalur `retag` yang memperbarui label hasil di tempat tanpa membangun ulang adegan.
- Halaman "Deret waktu" mendapat penggeser jam, tombol putar, grafik QtCharts, peta panas, dan tabel operasi kendali.

**Tech Stack:** Python 3.13, PySide6 6.12 (QtCharts), numpy/scipy, pandapower 3.5.6 (pembanding). Tidak ada dependensi baru.

**Spec:** `docs/superpowers/specs/2026-12-27-deret-waktu-design.md`, bagian §2 Tahap 2, §4, §5, §8, §10, §11 (butir tahap 2), dan §14. Tahap 1 sudah ada di main 6643dd9 (rencana `docs/superpowers/plans/2026-12-27-deret-waktu-tahap-1.md`, Catatan-Desain §22).

## Global Constraints

- Python 3.13, PySide6 6.12, pandapower 3.5.6. Tidak ada dependensi baru; matplotlib tidak dipakai.
- Tes tanpa internet dan tanpa registry. Undo copy-on-write (`Document._work()`, `net.own`); `NUSAGRID_HISTORY_CHECK=1` di conftest.
- Panel kanan 380 px. Jendela minimum 1280×620. Teks antarmuka bahasa Indonesia; angka memakai `fm` (koma desimal), juga pada label sumbu grafik.
- Model tanpa kolom kendali dan tanpa profil menghasilkan sidik model, berkas, dan angka aliran daya yang sama persis dengan main 6643dd9.
- Aliran daya native biasa pada model tanpa data kendali tidak berubah, dan tidak lebih lambat dari 5 % main (§10).
- Kendali native = aturan pengendali pandapower yang dipakai sekarang (Catatan-Desain §13). Tes kesetaraan: posisi tap dan tingkat akhir sama persis, tegangan ≤ 1e-6 pu (§11).
- Antarmuka overlay sama dengan studi lain (`bus`, `site`, `branch`, `bus_status`, `branch_status`, `Tag`).
- Kinerja (§10, listrik PLN, `NUSAGRID_PERF=1`, tes `slow`):
  - penggeser waktu ≤ 100 ms per perubahan jam pada 2.000 bus, di diagram dan di peta;
  - antarmuka tetap menanggapi (≤ 200 ms) selama hitungan berjalan;
  - `spread_2000_ts` 8.760 jam tanpa kendali tetap ≤ 180 s.
  - Cek daya: `powershell -c "(Get-CimInstance Win32_Battery).BatteryStatus"` = 2. Bila mesin terasa lambat (uji lengkap jauh di atas 9 menit), catat dan bandingkan dengan main pada mesin yang sama, jangan hanya membandingkan dengan angka lama.
- Kode temuan tahap 1 tetap. Tingkat untuk kode baru dan yang berubah:
  - TS05 info: kontrol yang tidak dijalankan deret waktu (sekarang hanya slack terdistribusi);
  - TS07 caution (baru): kendali tidak mencapai keadaan tetap pada jam tertentu.
- Commit diakhiri trailer agen yang mengerjakan.

### Ketetapan perencana (keputusan saya; spesifikasi menyerahkan rinciannya)

1. **Aturan OLTC native**, sama dengan `DiscreteTapControl` pada `side` = sisi bus kendali `TapCtrl.side`:
   - `coeff = (1 if tap_side == "hv" else -1) × (-1 if side == "hv" else 1) × (-1 if tap_step < 0 else 1)`. `tap_side` diambil dari `convert._tap_shift(t)[0]`, sama dengan argumen trafo pandapower.
   - Bila `coeff == 1`:
     - V < vmin dan pos > tap_min → pos − 1;
     - V > vmax dan pos < tap_max → pos + 1.
   - Bila `coeff == -1`, arahnya terbalik:
     - V < vmin dan pos < tap_max → pos + 1;
     - V > vmax dan pos > tap_min → pos − 1.
   - Tercapai bila vmin < V < vmax (ketat), atau tap mentok di batas yang searah kesalahan.
   - OLTC yang bus kendalinya bus REF pulau tidak bekerja (dianggap tercapai), seperti `nothing_to_do` pandapower.
2. **Aturan shunt native**, sama dengan `DiscreteShuntController`. Tanda pandapower `q_mvar = -mvar`, sehingga `sign = -sign(mvar)`.
   - V > vset + tol → step += sign;
   - V ≤ vset − tol → step −= sign;
   - lalu dipotong ke 0..steps.
   - Tercapai bila |V − vset| < tol. Untuk reaktor (`mvar` < 0), juga tercapai bila (V < vset dan step = 0) atau (V > vset dan step = steps). Untuk kapasitor, juga tercapai bila (V < vset dan step = steps) atau (V > vset dan step = 0).
3. **Putaran kendali:**
   - Selesaikan dengan `solve_newton(..., enforce_q=opsi)`.
   - Lalu, selama ada kendali yang belum tercapai, langkahkan semua yang belum tercapai sekaligus, susun ulang kasus, dan selesaikan lagi mulai dari tegangan sebelumnya.
   - Paling banyak `CTRL_MAX_STEPS = 30` langkah, sama dengan `run_control(max_iter=30)`.
   - Bila habis: jaring pengaman yang sama dengan jalur pandapower. Pulau dihitung ulang pada posisi awal, dan setiap OLTC dan shunt terkendali pulau itu dilaporkan PF21 dengan teks yang sama.
   - Teks PF17 (mentok) dan PF21 diambil dari fungsi bersama, sehingga kedua mesin memberi teks identik. Pindahkan pembentuk teks dari `pp_pf._control_state` dan `pp_pf._uncontrolled` ke fungsi yang bisa dipakai kedua jalur.
4. **Slack terdistribusi tetap hanya di pandapower** (§8 hanya menyebut OLTC dan shunt). PF16 native kini hanya menyebut slack terdistribusi, dan TS05 deret waktu hanya untuk slack terdistribusi.
5. **`build_plan(run_controls=...)`** menerima `True` (semua), `False`, atau `frozenset` kunci opsi (`"tap_control"`, `"shunt_control"`, `"distributed_slack"`). Mesin native memakai `frozenset({"tap_control", "shunt_control"})`.
6. **Kendali di deret waktu:**
   - Rencana disusun sekali dengan kendali tap dan shunt bila opsinya aktif.
   - Jam pertama mulai dari posisi tercatat model. Tiap jam berikutnya mulai dari posisi akhir jam konvergen terakhir.
   - Kasus jam = vektor jam itu (`hour_case`) dengan cabang dan `bs` dari keadaan kendali (`controlled_case`).
   - Matriks admitansi disimpan per keadaan (kunci = tuple posisi), paling banyak 64 entri, LRU.
   - Operasi per elemen = Σ |Δ posisi| antarjam konvergen berturutan, dihitung dari posisi tercatat model.
   - Jam yang kendalinya habis putaran dihitung pada posisi awal jam itu dan dicatat untuk TS07 (satu temuan per pulau: jumlah jam dan jam-jamnya, seperti TS03).
   - Jam gagal tidak mengubah keadaan.
7. **Cek silang deret waktu dengan kendali:** pandapower menghitung jam itu pada posisi tap dan tingkat akhir yang tersimpan, tanpa pengendali (`_hour_island` mengganti `tap_pos` trafo dan `step` shunt pada elemen pulau).
8. **Statistik per elemen** memakai semua jam ketika nilai elemen itu terhitung (NaN-aware). Pulau yang gagal tidak lagi menghapus jam itu dari statistik pulau lain. Energi, rugi, dan puncak tetap memakai jam yang semua pulaunya konvergen (`ok`). Ini menutup minor tahap 1 "satu pulau gagal menghapus jam semua pulau" untuk statistik.
9. **Overlay satu jam** (`TsHourOverlay(result, row)`):
   - label bus "0,983 pu";
   - label cabang "87,5 %", tanpa arah (`forward=None`);
   - status dari `status_voltage` dan `status_loading` nilai jam itu;
   - elemen yang NaN pada jam itu memberi None.
10. **Penggeser jam:**
    - `UiState.ts_hour: Optional[int]` = baris hasil; None = kondisi terburuk, bawaannya. Kembali None setiap ada hasil baru.
    - Berpindah antara terburuk dan per jam membangun ulang kanvas sekali. Perpindahan antarjam memakai `retag` di tempat: posisi label tetap dari bangun ulang terakhir; teks, nada, tooltip, warna garis, dan status bus diperbarui; label tanpa nilai disembunyikan.
    - Tombol putar maju 4 jam per detik (QTimer 250 ms), berhenti di jam terakhir, saat penggeser digeser tangan, atau saat hasil berganti.
11. **Grafik** (QtCharts, `QChartView` tinggi 200 px di halaman):
    - Elemennya adalah pilihan dokumen bila bus, saluran, trafo, atau trafo 3 belitan dengan kolom hasil; selain itu bus teratas tabel bus terburuk.
    - Seri |V| pu atau pembebanan %. Garis batas putus-putus: `v_caution_low`/`v_caution_high`, atau `load_alarm`.
    - Bila jam > 2 × lebar piksel, data diringkas min/maks per kelompok (dua titik per kelompok, urut waktu).
    - Garis kursor vertikal di `ts_hour`. Klik pada grafik memilih jam terdekat.
    - Sumbu memakai `QCategoryAxis` dengan label teks `fm` supaya koma desimal:
      - sumbu y: 5 label;
      - sumbu x: jam 00/06/12/18 untuk Hari, nama hari untuk Minggu, nama bulan untuk Tahun.
12. **Peta panas** (hanya periode Tahun) memakai widget lukis sendiri, karena QtCharts tidak punya peta panas.
    - Gambar 365 kolom × 24 baris diskalakan ke lebar panel.
    - Warna dari status per sel (ok, caution, alarm memakai warna tema). Sel NaN memakai `surface-sunken`.
    - Klik memilih jam itu.
13. **Penampil profil** di panel properti Beban dan Pembangkit berprofil memakai widget lukis sendiri setinggi 72 px. Pembaruan panel properti terjadi pada setiap pemilihan, jadi QChartView terlalu berat di sana.
    - Isinya garis 24 jam hari kerja dan akhir pekan (warna berbeda, legenda teks), dan satu baris sumber, mis. "Bawaan: Campuran tipikal (data ilustrasi)".
    - Profil 8.760 jam ditampilkan sebagai rata-rata per jam hari kerja dan akhir pekan tahun varian, dengan catatan "rata-rata".
    - Pembangkit tanpa profil dan BESS tidak punya penampil.
14. **Ekspor CSV deret penuh** `export_ts_csv(res, net, folder, base, title="", variant_name="") -> list`. Nama berkas `result_csv_name(base, res.year, key)` dengan kunci:
    - `DeretJam`: Jam, Waktu (`hour_label`), Konvergen (ya/tidak), Beban (MW), Rugi (MW), Slack/selisih (MW);
    - `DeretTegangan`: Jam, Waktu, lalu satu kolom per id bus, |V| pu 4 desimal;
    - `DeretPembebanan`: per kunci cabang, % 2 desimal;
    - `DeretPembangkit`: per id pembangkit, MW 3 desimal;
    - `DeretKendali`: per kunci kendali, posisi; hanya bila ada kendali.
    - Format: `csv_num`, pemisah titik koma, UTF-8 BOM. NaN ditulis kosong.
    - Ditolak (`StaleResultError`) bila hasil sudah usang, seperti ekspor hasil lain.
15. **Minor tahap 1 yang ditutup:**
    - Tegangan NaN tidak tercetak "inf pu".
    - Label baris energi lembar Ringkasan menyebut "neto" dan "positif".
    - `shutdown_time_series` menunggu paling lama 5 s, lalu mencatat dan melanjutkan.
    - `native._newton` tidak lagi memakai `warnings.catch_warnings` (tidak aman di utas latar). Diganti saringan modul untuk `MatrixRankWarning` dan `SparseEfficiencyWarning` scipy.
    - Sidik `Profile` disimpan di objek tak berubah itu (atribut bukan field, `object.__setattr__`), sehingga `model_hash` tidak menghitung ulang profil 8.760 jam.
    - `Network.from_dict` memeriksa profil dengan aturan baca Excel (jumlah nilai, angka, tidak negatif) dan menolak data rusak dengan `ValueError` berpesan Indonesia.

## Review Focus

1. **Trafo OLTC dengan tap di sisi tinggi dan bus kendali di sisi rendah** (kombinasi tanda yang paling mudah terbalik), juga `tap_step` negatif: arah langkah native harus sama dengan pandapower. Tes di Task 1 (parametrize tap_side × side × tanda langkah).
2. **Deret waktu setahun dengan OLTC yang berayun di jam tertentu:** hitungan tidak macet, TS07 menyebut jamnya, posisi tidak berubah di jam itu, dan jumlah operasi tidak ikut menghitung ayunan. Tes di Task 2.
3. **Menggeser jam ke jam yang gagal di satu pulau:** label elemen pulau itu tersembunyi, pulau lain tetap berlabel, dan tidak ada crash. Tes di Task 4.
4. **Hasil berganti atau model diedit saat tombol putar berjalan:** pemutaran berhenti dan `ts_hour` kembali None, tanpa retag pada adegan yang sudah dibangun ulang. Tes di Task 5.
5. **Profil 8.760 jam berisi nilai di atas 1 pada penampil profil:** grafik dinormalkan seperti mesin (TS06) dan diberi catatan, tidak keluar bingkai. Tes di Task 6.

---

### Task 1: Kendali OLTC dan shunt di mesin native

**Files:**
- Create: `nusagrid/engine/native_ctrl.py`
- Modify:
  - `nusagrid/engine/native.py`: `solve_island`, dan saringan warning pengganti `catch_warnings` (Ketetapan 15);
  - `nusagrid/engine/convert.py`: `run_controls` himpunan, dan pembentuk teks PF17/PF21 bersama;
  - `nusagrid/engine/pp_pf.py`: memakai teks bersama;
  - `nusagrid/engine/manager.py`: kendali per mesin, `_pf16`, `_control_assumption`.
- Test: `tests/test_kontrol_native.py` (baru); tes lama yang mengandaikan native tidak menjalankan OLTC/shunt (`grep -l PF16 tests/*.py`).

**Interfaces:**
- Produces:
  - `native_ctrl.CTRL_MAX_STEPS = 30`
  - `native_ctrl.solve_controlled(isl, cnet, plan, case=None, tol=1e-8, max_iter=30, *, state0: Optional[ControlState] = None, v0=None, adm_cache: Optional[dict] = None) -> RawSolution`
    - `case` None = `isl.case`; deret waktu memberi kasus jam.
    - `state0` None = posisi tercatat model.
    - Hasil memuat `state` (`ControlState`: `taps`, `steps`, `at_limit`, `skipped`), `case` (kasus terkendali akhir), dan log "Kontrol tap OLTC (native): …" / "Kontrol tingkat shunt (native): …".
    - `sol.state.skipped` terisi bila jaring pengaman bekerja.
  - `manager.ENGINE_CONTROLS = {"pandapower": (keempat kunci), "native": ("enforce_q_limits", "tap_control", "shunt_control")}`. `NATIVE_CONTROLS` = nilai native.
  - `build_plan(net, year, opt, *, run_controls: bool | frozenset = True, ...)`

- [ ] **Step 1: Tulis tes gagal** (test_kontrol_native, `needs_pp` untuk pembanding)
  - `test_oltc_native_sama_pandapower`: parametrize `tap_side` ∈ {hv, lv} × `ctrl_bus` sisi hv/lv × tanda `tap_step`, dengan jaringan `_net` dari `tests/test_kontrol_oltc.py` (impor atau salin). `run_power_flow` native vs pandapower dengan `tap_control=True`:
    - posisi tap akhir sama persis;
    - |V| tiap bus ≤ 1e-6 pu;
    - daftar PF17 sama.
  - `test_shunt_native_sama_pandapower`: kapasitor dan reaktor (`_net`, `_reaktor` dari `tests/test_kontrol_shunt.py`). Tingkat akhir sama, V ≤ 1e-6 pu, PF17 sama.
  - `test_oltc_dan_shunt_bersama_native`: satu pulau dengan keduanya; hasil sama dengan pandapower.
  - `test_kendali_berayun_native_pf21`: kasus berayun dari `test_shunt_berayun_dihitung_ulang_pf21`. Native memberi PF21 untuk setiap kendali pulau itu (teks sama dengan pandapower), dan hasilnya dihitung pada posisi tercatat.
  - `test_oltc_bus_kendali_slack_tidak_bekerja`: OLTC dengan bus kendali REF; tap tetap, tanpa PF21.
  - `test_pf16_native_hanya_slack_terdistribusi`: model dengan OLTC, shunt terkendali, dan bobot slack. PF16 native tidak memuat "OLTC" atau "shunt" tetapi memuat "slack terdistribusi". Tanpa bobot slack, tidak ada PF16.
  - `test_native_tanpa_data_kendali_tidak_berubah`: model contoh dan `q_net()` dengan semua chip kendali aktif. V native sama bit demi bit dengan `solve_newton(isl.case, enforce_q=...)` langsung.
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 1–5.
  - Tes lama yang mengandaikan native tidak menjalankan OLTC/shunt (PF16 menyebut OLTC/shunt, asumsi "tidak dijalankan mesin native") diperbarui ke perilaku baru.
  - Setiap tes yang diubah dicatat di laporan beserta alasannya. Golden angka lain tidak boleh berubah.
- [ ] **Step 4:** Jalankan `tests/test_kontrol_native.py tests/test_kontrol_oltc.py tests/test_kontrol_shunt.py` dan seluruh `tests/test_engine_*.py`, `tests/test_pf_topologi.py`, `tests/test_import_pp.py`, `tests/test_ui_powerflow.py`; harus lolos. Dengan listrik PLN, ukur `test_pf_2000_bus_dalam_3_detik` dan aliran daya native `spread_2000` (5 kali, minimum) terhadap main pada mesin yang sama, dan catat di laporan (Global Constraints, ≤ 5 %).
- [ ] **Step 5:** Commit "Mesin native: kendali OLTC dan shunt bertingkat".

### Task 2: Kendali per jam di deret waktu dan perbaikan mesin tahap 1

**Files:**
- Modify: `nusagrid/engine/timeseries.py`, `nusagrid/engine/present_study.py` (baris kendali, teks NaN), `nusagrid/engine/export_study.py` (lembar "Kendali", label energi), `nusagrid/core/profiles.py` (sidik), `nusagrid/core/model.py` (`from_dict`), `nusagrid/engine/postprocess.py` (`model_hash` memakai sidik profil)
- Test: `tests/test_timeseries.py`, `tests/test_engine_present_study.py`, `tests/test_engine_export.py`, `tests/test_profiles.py`, `tests/test_model_fields.py`

**Interfaces:**
- Consumes: `solve_controlled`, `CTRL_MAX_STEPS`, `build_plan(run_controls=frozenset)` (Task 1).
- Produces, pada `TimeSeriesResult` (field baru dengan bawaan, sehingga hasil tanpa kendali tetap terbentuk):
  - `ctrl_keys: list` (`"trafo:<id>"`, `"cap:<id>"`, urutan pulau lalu urutan `IslandControls`);
  - `ctrl_pos: np.ndarray` (float32, jam × kendali; NaN pada jam gagal);
  - `ctrl_ops: dict` (kunci → jumlah operasi);
  - `ctrl_start: dict` (kunci → posisi tercatat model).
- Produces:
  - `RULES["TS07"] = ("caution", "Kendali tidak mencapai keadaan tetap")`;
  - `present_study.ts_ctrl_table(res)`: tabel "Operasi kendali" dengan kolom elemen, operasi, posisi min–maks, dan posisi akhir.
- Produces: `export_ts_workbook` menambah lembar "Kendali" hanya bila `res.ctrl_keys`.

- [ ] **Step 1: Tulis tes gagal**
  - `test_deret_oltc_jam_sama_dengan_aliran_daya`: model dua bus dengan OLTC, profil beban model. Untuk setiap jam t, `vm[t]` dan `ctrl_pos[t]` sama dengan `run_power_flow(engine="native", tap_control=True)` pada level setara dengan tap awal = posisi akhir jam t−1 (1e-6 pu; posisi sama persis).
  - `test_operasi_tap_dihitung`: profil bergantian rendah dan tinggi. `ctrl_ops` = Σ |Δ posisi|, dihitung dari posisi tercatat model.
  - `test_kendali_berayun_ts07` (Review Focus 2): shunt berpita sangat sempit yang berayun pada jam tertentu.
    - TS07 menyebut jam itu;
    - posisi jam itu = posisi jam sebelumnya;
    - operasinya tidak bertambah di jam itu;
    - jam lain normal.
  - `test_ts05_hanya_slack_terdistribusi`: OLTC aktif tidak memberi TS05; bobot slack dengan opsi aktif memberi TS05 yang menyebut slack terdistribusi.
  - `test_cek_silang_dengan_kendali` (`needs_pp`): model kecil dengan OLTC; cek silang lolos pada jam puncak dan lembah.
  - `test_statistik_pulau_gagal_tidak_menghapus_pulau_lain`: dua pulau, satu gagal di jam puncak. `bus_stats` pulau sehat memakai jam itu, sedangkan energi mengeluarkannya.
  - `test_teks_tegangan_nan`: tidak ada "inf" pada label, tabel, atau kartu bila sebuah bus NaN di semua jam.
  - `test_ekspor_lembar_kendali`: dengan kendali, buku kerja memuat "Kendali" (operasi sama dengan `ctrl_ops`); tanpa kendali tetap tujuh lembar. Label Ringkasan memuat "neto" dan "positif".
  - `test_sidik_profil_disimpan` (test_profiles): `model_hash` model dengan 10 profil 8.760 jam, panggilan kedua ≤ 20 % dari panggilan pertama (waktu). Nilainya sama dengan digest main untuk model yang sama (pin digest dari main dengan cara yang dipakai tes tahap 1).
  - `test_from_dict_profil_rusak` (test_model_fields): profil dengan 23 nilai, nilai negatif, atau teks → `ValueError` berpesan Indonesia.
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 6–8 dan 15 (bagian mesin).
- [ ] **Step 4:** Jalankan `tests/test_timeseries.py tests/test_engine_present_study.py tests/test_engine_export.py tests/test_profiles.py tests/test_model_fields.py tests/test_kontrol_native.py`; harus lolos. Dengan listrik PLN, jalankan `test_kinerja_deret_waktu` dan catat waktunya. Tambahkan pengukuran 8.760 jam dengan satu OLTC pada `spread_2000_ts` (cetak saja, tanpa batas), dan catat di laporan.
- [ ] **Step 5:** Commit "Deret waktu: kendali tap dan shunt per jam, operasi kendali, perbaikan statistik".

### Task 3: Overlay satu jam dan ekspor CSV deret penuh

**Files:**
- Modify: `nusagrid/engine/present_study.py` (`TsHourOverlay`), `nusagrid/engine/export_study.py` (`export_ts_csv`)
- Test: `tests/test_engine_present_study.py`, `tests/test_engine_export.py`

**Interfaces:**
- Consumes: `TimeSeriesResult` beserta `ctrl_*` (Task 2), `csv_num`, `result_csv_name`, `StaleResultError` pola ekspor yang ada.
- Produces:
  - `TsHourOverlay(result, row: int)`: antarmuka overlay yang sama. Atribut `result` dan `row` dipakai kanvas untuk mengenali overlay yang sama.
  - `export_ts_csv(res, net, folder, base="NUSAGRID", title="", variant_name="") -> list` (jalur berkas, Ketetapan 14).

- [ ] **Step 1: Tulis tes gagal**
  - `test_overlay_satu_jam`: pada baris r, `bus(b).text` = `fm(vm[r,b], 3) + " pu"`, status = `status_voltage`, cabang memakai `fm(loading, 1) + " %"`, dan `forward is None`. Elemen NaN pada baris itu → None, juga `site` bila semua busnya NaN.
  - `test_overlay_satu_jam_trafo3`: label belitan terberat jam itu.
  - `test_ekspor_csv_deret`:
    - lima berkas dengan kunci Ketetapan 14 (empat tanpa kendali);
    - baris = jam + kepala;
    - NaN kosong, koma desimal, pemisah titik koma, dan BOM;
    - nilai sel sama dengan matriks (dibulatkan sesuai desimal).
  - `test_ekspor_csv_deret_usang_ditolak`: model diedit → `StaleResultError`.
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 9 dan 14. Nilai kolom ditulis tervektor per baris (`csv_num` atas float bawaan Python, bukan numpy float32 mentah) sehingga 2.000 kolom × 8.760 baris tetap wajar.
- [ ] **Step 4:** Jalankan `tests/test_engine_present_study.py tests/test_engine_export.py`; harus lolos. Catat waktu ekspor CSV setahun pada `spread_2000_ts` di laporan (cetak saja).
- [ ] **Step 5:** Commit "Deret waktu: overlay satu jam dan ekspor CSV deret penuh".

### Task 4: Jam terpilih di diagram dan peta (retag di tempat)

**Files:**
- Modify: `nusagrid/ui/state.py` (`ts_hour`), `nusagrid/ui/canvas.py` (`ChipItem.retext`, warna `PolyItem`), `nusagrid/ui/schematic.py`, `nusagrid/ui/geomap.py`, `nusagrid/ui/main_window.py` (rute bagian "ts_hour")
- Test: `tests/test_ui_overlay.py`, `tests/test_perf_pf.py` (slow)

**Interfaces:**
- Consumes: `TsHourOverlay` (Task 3).
- Produces:
  - `UiState.ts_hour: Optional[int]`, `UiState.set_ts_hour(row: Optional[int])`. Memancarkan `changed("ts_hour")` saat berpindah antarjam, dan `changed("study")` saat berpindah antara terburuk dan per jam.
  - `canvas_view()` memberi `TsHourOverlay` bila `study == "ts"` dan `ts_hour` tidak None. Overlay disimpan selama `(result, row)` sama.
  - `SchematicView.retag(ov)` dan `GeoView.retag(ov)`: memperbarui label hasil yang tercatat saat bangun ulang tanpa membangun adegan. Mengembalikan False bila adegan belum punya label hasil untuk studi ini; pemanggil lalu membangun ulang.
  - `MainWindow`: bagian "ts_hour" memanggil `retag` pada tampilan aktif dan memperbarui halaman deret waktu ringan (lihat Task 5), bukan `"canvas"` penuh.

- [ ] **Step 1: Tulis tes gagal** (offscreen)
  - `test_retag_sama_dengan_bangun_ulang`: hasil deret waktu model contoh, lalu `set_ts_hour(5)` (bangun ulang), lalu `set_ts_hour(17)` (retag). Teks, nada, dan tooltip setiap `ChipItem(result=True)` serta warna garis saluran sama dengan bangun ulang penuh pada jam 17. Diuji di diagram dan peta.
  - `test_retag_jam_gagal_sembunyikan` (Review Focus 3): jam dengan satu pulau gagal; chip pulau itu tidak terlihat, chip pulau lain terlihat. Kembali ke jam normal, chip itu terlihat lagi.
  - `test_kembali_ke_terburuk_bangun_ulang`: `set_ts_hour(None)` memancarkan "study" dan label kembali ke `TsOverlay`.
  - `test_ts_hour_reset_hasil_baru`: hasil baru membuat `ts_hour` None.
  - `test_penggeser_jam_100_ms` (test_perf_pf, `slow`): `spread_2000_ts` 24 jam, view skema dan geo. Median dan maksimum 10 perubahan jam berturutan (`set_ts_hour` sampai `processEvents` selesai) ≤ 100 ms, dicetak.
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 9–10.
  - Saat bangun ulang, catat per (jenis, id) chip hasil, item garis, item bus, dan data arah. `retag` memperbarui `ChipItem.retext(text, tone)` dengan lebar dihitung ulang dan posisi kiri atas tetap, lalu `setToolTip`, warna garis, status bus, dan `setVisible`.
  - Peta: label GI tetap pada calon terpilih bangun ulang terakhir.
- [ ] **Step 4:** Jalankan `tests/test_ui_overlay.py tests/test_ui_studies.py tests/test_ui.py tests/test_ui_geomap.py tests/test_ui_map_edit.py`; harus lolos. Tes slow dijalankan dengan listrik PLN, dan waktunya dicatat.
- [ ] **Step 5:** Commit "Deret waktu: jam terpilih di diagram dan peta tanpa bangun ulang".

### Task 5: Halaman deret waktu: penggeser, putar, grafik, peta panas, kendali, CSV

**Files:**
- Create: `nusagrid/ui/ts_charts.py` (`TsChart` berbasis QChartView, `TsHeatmap`)
- Modify: `nusagrid/ui/right_panel.py` (`TimeSeriesPage`), `nusagrid/ui/state.py` (putar, `shutdown_time_series` berbatas waktu), `nusagrid/ui/file_actions.py` (`export_ts_csv_to`), `nusagrid/ui/main_window.py` (baris ekspor CSV pada popup hasil)
- Test: `tests/test_ui_studies.py`, `tests/test_ui_result_export.py`, `tests/test_perf_pf.py` (slow)

**Interfaces:**
- Consumes: `set_ts_hour`, `ts_hour` (Task 4), `ts_ctrl_table` (Task 2), `export_ts_csv` (Task 3), `hour_label`, `Limits`.
- Produces:
  - `TsChart.set_series(res, key: str, row: Optional[int])`, dengan `key` = `"bus:<id>"` atau kunci cabang. Sinyal `hourPicked(int)`. Atribut `points()` untuk tes (jumlah titik yang digambar).
  - `TsHeatmap.set_data(res, key)`, sinyal `hourPicked(int)`.
  - `UiState.ts_playing: bool`, `toggle_ts_play()`. `UiState.ts_chart_key() -> Optional[str]` (Ketetapan 11: pilihan dokumen, atau bus terburuk).
  - `FileActions.export_ts_csv_to(folder: str) -> bool`.
  - `TimeSeriesPage.refresh_hour()`: pembaruan ringan untuk bagian "ts_hour" (label jam, posisi penggeser, kursor grafik), tanpa membangun isi halaman.
- Tata letak hasil di bawah kartu ringkasan, berurutan:
  - baris "Jam": tombol ▶/⏸, `QSlider` mendatar, dan label `hour_label` atau "Terburuk";
  - tombol kecil "Terburuk" yang mengembalikan None;
  - judul elemen grafik, grafik, dan peta panas (Tahun saja);
  - tabel "Operasi kendali" (bila ada);
  - lalu tabel, temuan, dan asumsi seperti sekarang.

- [ ] **Step 1: Tulis tes gagal** (offscreen)
  - `test_penggeser_mengubah_jam`: memindah penggeser ke nilai 7 → `ts_hour == 7`, label berisi `hour_label(year, start+7)`, dan isi halaman tidak dibangun ulang (id widget kartu sama).
  - `test_putar_maju_dan_berhenti`: `toggle_ts_play()` lalu QTimer dipercepat atau dipicu manual. `ts_hour` naik satu per tik, berhenti di jam terakhir, dan `ts_playing` False.
  - `test_putar_berhenti_saat_edit` (Review Focus 4): edit model saat bermain → `ts_playing` False dan `ts_hour` None, tanpa galat.
  - `test_grafik_elemen_terpilih`: memilih saluran di dokumen membuat grafik menampilkan `"line:<id>"`, dengan garis batas pada `load_alarm` dan label sumbu berkoma desimal. Klik di tengah grafik memancarkan jam terdekat.
  - `test_grafik_setahun_diringkas`: hasil setahun buatan (tanpa hitung) → `points() <= 2 * lebar piksel`, dan nilai minimum serta maksimum asli ada dalam titik.
  - `test_peta_panas_tahun_saja`: tampil untuk Tahun, tersembunyi untuk Hari; klik sel (hari 32, jam 10) → `ts_hour` = baris jam ke-(31×24+10) dikurangi `start`.
  - `test_tabel_operasi_kendali`: hasil dengan OLTC menampilkan tabel dengan jumlah operasi.
  - `test_ekspor_csv_deret_dari_ui` (test_ui_result_export): aksi popup menulis berkas lewat `export_ts_csv` (dialog folder di-mock seperti tes ekspor lain); hasil usang → pesan "dibatalkan".
  - `test_halaman_muat_380`: semua baris baru muat di 380 px tanpa gulir mendatar.
  - `test_shutdown_berbatas_waktu`: pekerja yang tidak berhenti → `shutdown_time_series` kembali dalam ≤ 6 s.
  - `test_grafik_setahun_cepat` (test_perf_pf, slow): `set_series` setahun `spread_2000_ts` ≤ 100 ms (minimum dari 3).
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 10–12 dan 15 (bagian utas). Warna grafik mengikuti `theme.p` dan berubah saat tema berganti.
- [ ] **Step 4:** Jalankan `tests/test_ui_studies.py tests/test_ui_result_export.py tests/test_ui.py tests/test_ui_overlay.py`; harus lolos. Tes slow dijalankan dengan listrik PLN.
- [ ] **Step 5:** Commit "Halaman deret waktu: penggeser jam, putar, grafik, peta panas, ekspor CSV".

### Task 6: Penampil profil dan dokumentasi

**Files:**
- Create: `nusagrid/ui/profile_view.py` (`ProfileView`)
- Modify: `nusagrid/ui/right_panel.py` (`PropertiesPage`), `README.md`, `docs/Catatan-Desain.md` (§13.3, §13.5, §22.5, §22.7, dan §23 baru)
- Test: `tests/test_ui.py`, `tests/test_viewmodel.py`

**Interfaces:**
- Consumes: `assigned`, `lookup`, `hourly`, `TYPICAL` (tahap 1).
- Produces: `ProfileView.set_profile(net, kind: str, element, year: int)`. Atribut `curves() -> tuple[list, list]` (24 nilai kerja, 24 nilai libur, setelah normalisasi) dan `source_text() -> str` untuk tes.

- [ ] **Step 1: Tulis tes gagal**
  - `test_penampil_profil_beban`: beban tanpa `prof` menampilkan `tip-campuran`. `curves()` sama dengan baris hari kerja/libur pustaka × faktor bulan Januari tahun varian; sumber "Bawaan: Campuran tipikal (data ilustrasi)".
  - `test_penampil_profil_8760_rata_rata` (Review Focus 5): profil 8.760 jam dengan maksimum 250 → kurva rata-rata hari kerja/libur dinormalkan (maksimum ≤ 1), dan sumber menyebut "rata-rata" serta "dinormalkan".
  - `test_penampil_tidak_ada_untuk_bess_dan_tanpa_profil`: BESS dan PLTU tanpa `prof` tidak punya penampil.
  - `test_pilih_ulang_bawaan` (minor tahap 1): memilih "Rumah tangga" lalu "Bawaan (…)" mengembalikan `prof` None, dan penampil kembali ke `tip-campuran`.
  - `test_ganti_tanggal_hasil_usang` (minor tahap 1): mengubah `ts_date` membuat `ts_status()` "stale".
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 13. Penampil tidak menambah lebih dari 10 ms pada pembaruan panel properti (ukur dan catat).
  - Dokumentasi:
    - README "Deret waktu" mendapat penggeser, grafik, CSV, dan kendali.
    - Catatan-Desain §13 diperbarui: mesin native kini menjalankan OLTC dan shunt, dan PF16 hanya menyebut slack terdistribusi.
    - §22.5 mendapat TS05 baru dan TS07. §22.7 diperbarui.
    - §23 baru memuat Ketetapan 1–15 rencana ini dan hasil ukur kinerja dari laporan Task 1, 2, 4, dan 5.
- [ ] **Step 4:** Jalankan `tests/test_ui.py tests/test_viewmodel.py tests/test_ui_studies.py`; harus lolos.
- [ ] **Step 5:** Commit "Penampil profil di panel properti dan dokumentasi deret waktu tahap 2".

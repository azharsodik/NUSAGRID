# Aliran daya tahap 4 (Topologi) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Model mendukung saklar/PMT dan trafo tiga belitan, digambar di skematik dan peta, dan dihitung aliran daya (pandapower dan native, dengan cek silang).

**Architecture:** Satu modul inti baru, `core/topology.py`, mereduksi model pada satu tahun varian menjadi model hitung. Reduksi itu:
- menggabungkan bus yang dihubungkan saklar bus-bus tertutup;
- mengeluarkan cabang yang saklar bus-cabangnya terbuka;
- memecah setiap trafo tiga belitan menjadi tiga trafo dua belitan ke bus bintang internal, setara dengan model `trafo3w` pandapower.

`convert.build_plan` memakai model hasil reduksi, sehingga mesin pandapower, mesin native, cek silang, dan aliran daya tak seimbang tidak perlu tahu saklar dan trafo tiga belitan. Pascaproses memetakan hasil kembali ke model asli:
- bus anggota mendapat hasil bus wakilnya;
- bus bintang disembunyikan;
- belitan trafo tiga belitan dilaporkan dengan kunci `trafo3:id:hv|mv|lv`.

**Tech Stack:** Python 3.13 (`.venv`), PySide6, numpy/scipy, pandapower 3.5.6 (opsional; `create_transformer3w_from_parameters`, `create_switch`).

**Spec:** `docs/superpowers/specs/2026-12-07-aliran-daya-lengkap-design.md` (disetujui). Bagian yang dilaksanakan:
- §3 (saklar/PMT, trafo tiga belitan);
- §8.2 (native: trafo tiga belitan dan saklar);
- §8.3;
- §9.5 dan §9.9;
- §11 (kunci `trafo3:id:hv`);
- §12 (pustaka elemen, simbol, klik ganda saklar);
- §13 (impor pandapower);
- §14 (tes per fitur);
- §15 tahap 4.

## Keputusan rencana yang perlu dicek pengguna

1. **Saklar diterapkan sebagai reduksi topologi sebelum hitungan.**
   - Bus yang dihubungkan saklar bus-bus tertutup menjadi satu simpul hitung.
   - Bus wakil adalah bus pertama dalam urutan model. Tipenya diambil yang terkuat di antara anggota (Slack > PV > PQ).
   - Hasil bus anggota sama dengan hasil wakilnya. Temuan per bus (PF10, PF11, dan seterusnya) ditulis pada bus wakil, dan detailnya menyebut bus yang tergabung.
2. **Saklar bus-cabang yang terbuka mengeluarkan cabang itu seluruhnya**, tidak hanya memutusnya di satu ujung.
   - Pengisian saluran yang tetap bertegangan dari ujung lain diabaikan.
   - pandapower diberi model hasil reduksi yang sama, sehingga cek silang tetap berlaku.
   - Hal ini dicatat di asumsi hasil bila ada saklar bus-cabang yang terbuka.
3. **Saklar sebelum COD dianggap tidak ada.**
   - Saklar bus-bus diperlakukan seperti terbuka.
   - Saklar bus-cabang tidak berpengaruh.
4. **Trafo tiga belitan dipecah menjadi tiga trafo dua belitan ke bus bintang**, sama dengan model `trafo3w` pandapower. Tes membandingkannya langsung dengan `trafo3w` pandapower (≤ 1e-6 pu).
   - Data trafo tiga belitan di tahap ini tidak mencakup rugi besi dan arus magnetisasi.
   - Tap tetap berada di sisi HV, tanpa OLTC.
   - Rating tegangan belitan sama dengan kV bus di ujungnya.
   - Ada kolom tambahan `shift_mv` dan `shift_lv` (derajat; kosong berarti 0), sejalan dengan kolom `shift` pada trafo dua belitan. `vg` hanya dipakai untuk urutan nol.
5. **Hubung singkat dan aliran daya tak seimbang memakai reduksi yang sama**, jadi saklar ikut didukung. Pulau yang berisi trafo tiga belitan beroperasi tidak dihitung pada kedua studi itu.
   - Hubung singkat memunculkan temuan baru SC06 (alarm).
   - Aliran daya tak seimbang memunculkan temuan baru UB09 (alarm).
   - Model urutan nol belitan menunggu proyek Hubung singkat lengkap.
6. **Alat gambar baru: "Trafo 3 belitan" dan "Saklar".**
   - Trafo 3 belitan: klik bus HV, lalu MV, lalu LV.
   - Saklar: klik dua bus, menghasilkan saklar bus-bus.
   - Saklar bus-cabang dibuat lewat tabel data, Excel, atau impor.
   - Klik ganda pada simbol saklar mengubah statusnya dan tercatat sebagai satu langkah riwayat.
7. **Validasi data.** Data saklar atau trafo tiga belitan yang tidak sah memblokir hitungan dengan PF01 (alarm), seperti data saluran yang tidak sah sekarang. Yang dianggap tidak sah:
   - ujung yang tidak ada;
   - saklar bus-bus yang menghubungkan bus dengan kV berbeda;
   - saklar bus-cabang yang cabangnya tidak menyentuh bus `a`;
   - urutan kV HV ≥ MV ≥ LV yang dilanggar;
   - vk atau MVA kosong;
   - vkr ≥ vk.

## Global Constraints

- **Kompatibilitas model lama.** Elemen dan kolom baru opsional.
  - Model tanpa saklar dan trafo tiga belitan menghasilkan sidik model dan angka hasil yang sama persis dengan sebelumnya. Koleksi kosong tidak ditulis ke kamus model.
  - Berkas `.xlsx`/CSV lama terbuka tanpa peringatan baru.
- **pandapower tetap opsional.** `nusagrid/core` tidak pernah mengimpor pandapower. Tanpa pandapower, mesin native menghitung saklar dan trafo tiga belitan (§8.3).
- **Cek silang:** |ΔV| ≤ 1e-6 pu dan selisih sudut ≤ 1e-4° (`pp_pf.CC_DV_PU`, `CC_DVA_DEG`).
- **Tes per fitur** dibandingkan dengan hitungan pandapower langsung pada jaringan kecil yang sama: |ΔV| ≤ 1e-6 pu, memakai `trafo3w` dan `switch` pandapower asli.
- **Kunci hasil** belitan trafo tiga belitan adalah `trafo3:<id>:hv`, `trafo3:<id>:mv`, dan `trafo3:<id>:lv` (§11).
- **Kode temuan:**
  - Kode yang sudah ada dipakai ulang: PF01 untuk data tidak sah, PF09 untuk elemen dengan bus yang belum beroperasi.
  - Kode baru: SC06 (alarm, "Trafo tiga belitan belum didukung pada hubung singkat") dan UB09 (alarm, "Trafo tiga belitan belum didukung pada aliran daya tak seimbang").
- **Bahasa:** teks antarmuka, pesan, dan dokumen dalam bahasa Indonesia; angka desimal memakai koma (`fmt`).
- **Trailer commit:** `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Model lama tanpa elemen baru:** sidik model, berkas Excel, dan angka aliran daya, hubung singkat, dan tak seimbang identik dengan tahap 3. Dipasang di Task 1 (`test_sidik_model_lama_tetap`) dan Task 4 (`test_tanpa_topologi_hasil_sama`).
2. **Saklar menggabungkan dua bus Slack, atau bus PV dengan setpoint berbeda:** hasil tetap keluar, dengan PF03/PF19 pada bus wakil. Tidak ada galat. Dipasang di Task 4 (`test_saklar_gabung_dua_slack`).
3. **Menghapus bus atau cabang yang dirujuk saklar atau trafo tiga belitan:** elemen yang merujuknya ikut terhapus dalam satu langkah riwayat, dan undo memulihkan semuanya. Dipasang di Task 1 (`test_hapus_bus_ikut_hapus_saklar_dan_trafo3`).
4. **Saklar terbuka memecah jaringan menjadi dua pulau**, salah satunya tanpa slack: PF05 pada pulau itu, pulau lain tetap dihitung. Dipasang di Task 4 (`test_saklar_terbuka_memecah_pulau`).
5. **Salah satu bus trafo tiga belitan belum beroperasi:** trafo itu tidak ikut dihitung (PF09) dan tidak menjatuhkan hitungan. Dipasang di Task 3 (`test_trafo3_bus_belum_cod`).

---

### Task 1: Elemen model Saklar dan Trafo 3 belitan

**Files:**
- Modify: `nusagrid/core/constants.py`, `nusagrid/core/model.py`, `nusagrid/core/validate.py`, `nusagrid/core/document.py`
- Test: `tests/test_model_topologi.py` (baru)

**Interfaces:**
- Produces:
  - `model.Trafo3(id, nm, hv, mv, lv, mva_hv, mva_mv, mva_lv, vk_hm, vk_hl, vk_ml, cod, vkr_hm=None, vkr_hl=None, vkr_ml=None, vg=None, shift_mv=None, shift_lv=None, tap_pos=None, tap_neutral=None, tap_min=None, tap_max=None, tap_step=None)`. Yang sudah ada di `OPTIONAL_KEYS` tetap di sana; tambahkan `vkr_hm`, `vkr_hl`, `vkr_ml`, `shift_mv`, `shift_lv`.
  - `model.Switch(id, nm, a, b, et, closed, cod)`:
    - `et` bernilai `"bb"` (bus-bus, `b` = id bus) atau `"bc"` (bus-cabang, `b` = id saluran atau trafo dua belitan);
    - `closed: bool`.
  - `constants`:
    - `COLL["trafo3"] = "trafo3s"`, `COLL["switch"] = "switches"`;
    - `KIND_NAME["trafo3"] = "Trafo 3 belitan"`, `KIND_NAME["switch"] = "Saklar"`;
    - `KIND_ORDER = ("bus", "line", "trafo", "trafo3", "gen", "load", "cap", "switch")`.
  - `Network.to_dict` tidak menulis `trafo3s` dan `switches` bila kosong, supaya sidik model lama tetap.
  - `Network.links()` juga mengembalikan `("trafo3", e)`. `connections_of` menghitung belitan trafo tiga belitan dan saklar.
  - `validate.components(net, year)` menggabungkan bus lewat:
    - saklar bus-bus tertutup yang beroperasi;
    - belitan trafo tiga belitan yang beroperasi.
    - Saluran atau trafo dengan saklar bus-cabang terbuka yang beroperasi tidak menghubungkan.
  - `Document.create_trafo3(hv, mv, lv) -> str`, `Document.create_switch(a, b) -> str`, `Document.toggle_switch(ident) -> bool`.
  - Penghapusan berantai:
    - menghapus bus ikut menghapus trafo tiga belitan dan saklar yang merujuknya;
    - menghapus saluran atau trafo ikut menghapus saklar bus-cabang yang merujuknya.

- [ ] **Step 1: Tulis tes yang gagal** di `tests/test_model_topologi.py`:
  - `test_sidik_model_lama_tetap`: `model_hash(Document().net)` sama dengan nilai yang dicatat sebelum perubahan (rekam dulu di commit ini). `"trafo3s"` dan `"switches"` tidak ada di `to_dict()`.
  - `test_round_trip_dict_trafo3_dan_saklar`: `Network.from_dict(net.to_dict()).to_dict() == net.to_dict()` untuk model berisi satu trafo tiga belitan dan dua saklar.
  - `test_components_saklar`: bus-bus tertutup menggabungkan dua pulau, terbuka tidak. Saklar bus-cabang terbuka pada satu-satunya saluran memecah pulau. Saklar dengan COD > tahun tidak berpengaruh.
  - `test_components_trafo3`: ketiga bus trafo tiga belitan masuk satu pulau.
  - `test_hapus_bus_ikut_hapus_saklar_dan_trafo3`: setelah undo, ketiga koleksi pulih.
  - `test_toggle_switch_satu_langkah_riwayat`: teks riwayat "Saklar S-01: tertutup → terbuka".
  - `test_validasi_saklar_dan_trafo3_pf01`: tiap kasus di Keputusan 7 memunculkan PF01.
- [ ] **Step 2: Jalankan; pastikan gagal.** `.venv/Scripts/python -m pytest tests/test_model_topologi.py -q`
- [ ] **Step 3: Implementasi.**
  - Id baru `T3-NN` dan `S-NN` dibuat dengan `next_id`.
  - Nilai bawaan `create_trafo3`: mva 100/100/50, vk_hm 12, vk_hl 20, vk_ml 8, nama "Trafo 3 belitan {hv}/{mv}/{lv}".
  - `create_switch` membuat saklar `et="bb"`, `closed=True`, nama "Saklar {a}–{b}".
  - Cek validasi untuk Keputusan 7 masuk `core/validate.py`, mengikuti pola saluran dan trafo yang ada.
- [ ] **Step 4: Jalankan** `tests/test_model_topologi.py tests/test_document.py tests/test_validate.py` → lulus.
- [ ] **Step 5: Commit** "Elemen Saklar dan Trafo 3 belitan di model, validasi, dan riwayat".

### Task 2: Excel, CSV, panel properti, dan tabel data

**Files:**
- Modify: `nusagrid/core/excel_io.py`, `nusagrid/core/viewmodel.py`, `nusagrid/ui/state.py` (`TABLE_KINDS`, `open`), `nusagrid/ui/panes.py`
- Test: `tests/test_excel_io.py`, `tests/test_viewmodel.py` (atau berkas tes viewmodel yang ada)

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - Lembar Excel dan berkas CSV baru: "Trafo 3 belitan" dan "Saklar".
    - Bila lembar tidak ada, dianggap kosong tanpa peringatan. Kedua lembar dikecualikan dari peringatan "lembar tidak ditemukan".
    - Lembar baru hanya ditulis bila koleksinya tidak kosong.
  - Kolom "Saklar":
    - "Kode", "Nama", "Dari", "Ke", "Jenis" (`bus-bus`/`bus-cabang`), "Tertutup" (tipe `"bool"`), "COD".
    - "Tertutup" kosong saat dibaca berarti tertutup.
  - Kolom "Trafo 3 belitan" mengikuti gaya lembar Trafo, satu kolom per field `Trafo3`.
  - `viewmodel.SPEC`:
    - trafo tiga belitan memakai grup "Umum", "Impedansi", "Tap";
    - saklar memakai "Jenis" dan "Status" sebagai chip ("Tertutup"/"Terbuka").

- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_round_trip_xlsx_dan_csv_trafo3_saklar`: `to_dict()` sama setelah tulis lalu baca, untuk xlsx dan CSV.
  - `test_berkas_lama_tanpa_lembar_baru_tanpa_peringatan`: membaca berkas contoh lama tidak menambah peringatan dibanding sebelum perubahan.
  - `test_lembar_kosong_tidak_ditulis`.
  - `test_saklar_bus_cabang_rujukan_tidak_ada_peringatan_impor`: baris dilewati dengan peringatan.
  - `test_spec_trafo3_dan_saklar` di tes viewmodel: grup dan chip tampil, dan chip status mengubah `closed`.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi** mengikuti pola `SHEET_NAME`, `SHEET_ALIASES`, dan `XCol` yang ada. Tab tabel data dan pohon model memuat kedua jenis baru.
- [ ] **Step 4: Jalankan** `tests/test_excel_io.py`, tes viewmodel, dan `tests/test_ui.py -k "tabel or pohon"` → lulus.
- [ ] **Step 5: Commit** "Lembar Excel, panel properti, dan tabel untuk Saklar dan Trafo 3 belitan".

### Task 3: Reduksi topologi

**Files:**
- Create: `nusagrid/core/topology.py`
- Test: `tests/test_topology.py` (baru)

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `topology.Reduced` (dataclass) dengan field:
    - `net: Network`: model hitung tanpa saklar dan trafo tiga belitan;
    - `alias: dict`: id bus anggota → id bus wakil, hanya untuk bus yang digabung;
    - `members: dict`: id bus wakil → daftar id anggota, termasuk wakil sendiri;
    - `stars: set`: id bus bintang internal;
    - `windings: dict`: id trafo sintetis → (id trafo tiga belitan, `"hv"|"mv"|"lv"`);
    - `opened: list`: (jenis, id cabang) yang dikeluarkan saklar terbuka.
  - `topology.reduce(net: Network, year: int) -> Reduced`. Model asli tidak diubah. Bila model tidak punya saklar dan trafo tiga belitan, `reduce(...).net is net`.
  - Id sintetis:
    - bus bintang `"{id}*"`;
    - trafo belitan `"{id}:hv"`, `"{id}:mv"`, `"{id}:lv"`.
  - `topology.trafo3_windings(t: Trafo3, bm: dict) -> tuple[Trafo, Trafo, Trafo]`.

- [ ] **Step 1: Tulis tes yang gagal** di `tests/test_topology.py`:
  - `test_reduce_tanpa_topologi_identitas`.
  - `test_gabung_bus`:
    - beban, pembangkit, shunt, dan ujung cabang di bus anggota dipindah ke wakil;
    - tipe wakil adalah yang terkuat;
    - cabang yang kedua ujungnya tergabung (menjadi loop diri) dikeluarkan.
  - `test_saklar_bc_terbuka_keluarkan_cabang`.
  - `test_trafo3_dipecah`: tiga Trafo dengan bus bintang berkV sama dengan bus HV; tap hanya di belitan HV (`tap_side="hv"`).
  - `test_trafo3_bus_belum_cod`: trafo tidak dipecah bila salah satu busnya belum COD, dan `components` tidak menghubungkannya.
  - `test_trafo3_setara_pandapower` (skip bila pandapower tidak ada): jaringan kecil dengan slack di HV dan beban di MV dan LV.
    - Satu sisi memakai `trafo3w` pandapower asli; sisi lain memakai tiga trafo hasil `trafo3_windings` yang dibuat lewat `pp_pf.trafo_args`.
    - Tegangan bus HV, MV, LV sama (|ΔV| ≤ 1e-6 pu, sudut ≤ 1e-4°) untuk kasus berikut:
      - vk/vkr berbeda per pasangan;
      - MVA belitan berbeda;
      - `shift_lv = 150`;
      - `tap_pos ≠ tap_neutral`.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi.**
  - Konversi parameter belitan meniru `pandapower.build_branch._trafo_df_from_trafo3w` dan `_calculate_sc_voltages_of_equivalent_transformers` di pandapower 3.5.6 yang terpasang (baca sumbernya). Pemetaan kolomnya:
    - `vk_hm` → `vk_hv_percent`;
    - `vk_ml` → `vk_mv_percent`;
    - `vk_hl` → `vk_lv_percent`;
    - hal yang sama berlaku untuk vkr.
  - Tap memakai `tap_at_star_point=False`.
  - Penggabungan bus memakai union-find dengan wakil sesuai urutan model.
  - Modul ini tidak mengimpor pandapower; tes setara mengimpornya sendiri.
- [ ] **Step 4: Jalankan** `tests/test_topology.py` → lulus.
- [ ] **Step 5: Commit** "Reduksi topologi: saklar dan trafo 3 belitan menjadi model hitung".

### Task 4: Aliran daya dengan topologi

**Files:**
- Modify: `nusagrid/engine/convert.py` (`build_plan`, `Plan.topo`), `nusagrid/engine/postprocess.py`, `nusagrid/engine/schema.py` (bila perlu), `nusagrid/engine/manager.py` (asumsi)
- Test: `tests/test_pf_topologi.py` (baru)

**Interfaces:**
- Consumes: Task 3 (`reduce`, `Reduced`).
- Produces:
  - `Plan.topo: Reduced`. `build_plan` memanggil `reduce(net, year)` di awal dan bekerja pada `topo.net`.
  - Hasil aliran daya:
    - `res.buses` memuat setiap bus model yang beroperasi. Bus anggota mendapat salinan hasil wakil (id dan nama sendiri). Bus bintang tidak muncul.
    - `res.branches` memuat kunci `trafo3:<id>:hv|mv|lv`. Pembebanan belitan = |S| di ujung belitan / MVA belitan itu. Kunci `trafo:<id>:hv` sintetis tidak muncul.
  - Bila ada saklar bus-cabang yang terbuka, asumsi hasil mendapat baris "Saklar terbuka: n cabang dikeluarkan dari hitungan seluruhnya".

- [ ] **Step 1: Tulis tes yang gagal** di `tests/test_pf_topologi.py`:
  - `test_tanpa_topologi_hasil_sama`: model contoh dan IEEE 14 memberi angka hasil identik dengan sebelum perubahan, termasuk cek silang.
  - `test_trafo3_cocok_pandapower_langsung`: jaringan dengan trafo tiga belitan dihitung lewat `run_power_flow`.
    - Hasilnya sama dengan `runpp` pada jaringan pandapower asli dengan `trafo3w` (|ΔV| ≤ 1e-6).
    - Cek silang lolos untuk mesin `"pandapower"` dan `"native"`.
    - Kunci `trafo3:T3-01:hv`, `trafo3:T3-01:mv`, `trafo3:T3-01:lv` ada.
  - `test_saklar_cocok_pandapower_langsung`: dua bus digabung saklar bus-bus tertutup, dibandingkan dengan `create_switch(et="b")` pandapower. Kedua bus mendapat tegangan yang sama.
  - `test_saklar_gabung_dua_slack`: PF03 pada bus wakil, hasil dihitung.
  - `test_saklar_terbuka_memecah_pulau`: PF05 pada pulau tanpa slack; pulau lain dihitung.
  - `test_saklar_bc_terbuka_asumsi`.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi.**
  - Pemeriksaan data (`_check_data`) berjalan pada model asli, supaya temuan PF01 dan PF09 menyebut elemen asli. Pembentukan pulau dan kasus berjalan pada `topo.net`.
  - `isl.branches` dan `isl.bus_ids` berisi elemen dan bus model hitung.
  - Ekspansi bus anggota dan penyembunyian bus bintang dilakukan di `postprocess.assemble`.
  - Temuan per bus pada wakil menambahkan "(tergabung oleh saklar: B, C)" di detail.
- [ ] **Step 4: Jalankan** tes ini, `tests/test_kontrol_*.py`, `tests/test_engine*.py`, `tests/test_validation_ieee.py`, dan venv tanpa pandapower pada tes mesin → lulus.
- [ ] **Step 5: Commit** "Aliran daya dengan saklar dan trafo 3 belitan".

### Task 5: Hubung singkat dan aliran daya tak seimbang dengan topologi

**Files:**
- Modify: `nusagrid/engine/shortcircuit.py`, `nusagrid/engine/unbalanced.py`, `nusagrid/engine/unbalanced_native.py` (bila perlu)
- Test: `tests/test_studi_topologi.py` (baru)

**Interfaces:**
- Consumes: Task 3 dan Task 4 (`Plan.topo`).
- Produces:
  - Aturan SC06 (alarm, "Trafo tiga belitan belum didukung pada hubung singkat").
  - Aturan UB09 (alarm, "Trafo tiga belitan belum didukung pada aliran daya tak seimbang").
  - Hasil per bus kedua studi juga memuat bus anggota, dengan salinan hasil wakilnya.

- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_sc_saklar_bus_bus_sama_dengan_bus_digabung`: Ik" kedua bus sama dengan Ik" model yang kedua busnya digabung manual.
  - `test_sc_trafo3_pulau_tidak_dihitung_sc06`: pulau berisi trafo tiga belitan masuk `unsolved_buses` dengan SC06. Pulau lain tetap dihitung.
  - `test_ub_saklar_dan_ub09`: aturan yang sama untuk aliran daya tak seimbang, dengan mesin native dan pandapower.
  - `test_studi_tanpa_topologi_sama`: hasil hubung singkat dan tak seimbang model contoh identik dengan sebelum perubahan.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi.**
  - Hubung singkat memanggil `reduce` dan bekerja pada `topo.net`.
  - Pulau dengan bus bintang (`topo.stars`) dilewati dengan SC06 atau UB09 yang menyebut id trafo tiga belitan.
- [ ] **Step 4: Jalankan** tes ini, `tests/test_shortcircuit*.py`, dan `tests/test_unbalanced*.py` → lulus.
- [ ] **Step 5: Commit** "Hubung singkat dan tak seimbang: saklar didukung, trafo 3 belitan dilaporkan".

### Task 6: Gambar, alat, dan interaksi di kanvas

**Files:**
- Modify: `nusagrid/ui/canvas.py` (item simbol baru), `nusagrid/ui/schematic.py`, `nusagrid/ui/geomap.py`, `nusagrid/ui/state.py` (`TOOLS`, `pick_bus`), `nusagrid/ui/left_panel.py`, `nusagrid/ui/resources.py` (ikon)
- Test: `tests/test_ui.py` (atau tes UI kanvas yang ada)

**Interfaces:**
- Consumes: Task 1 (`create_trafo3`, `create_switch`, `toggle_switch`).
- Produces:
  - `canvas.Trafo3Item(cx, cy, colors: tuple, planned, selected, ident, on_pick)`: tiga lingkaran bertumpuk.
  - `canvas.SwitchItem(cx, cy, closed, planned, selected, ident, on_pick, on_toggle)`: kotak PMT, terisi bila tertutup dan kosong bila terbuka.
  - Alat `Tool("trafo3", "Trafo 3 belitan", "R", "Klik bus HV, lalu MV, lalu LV.", "el_transformer3")` dan `Tool("switch", "Saklar", "S", "Klik dua bus yang dihubungkan saklar.", "el_switch")`. Ikon baru digambar dengan gaya yang sama dengan ikon `el_*` yang ada.

- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_alat_trafo3_tiga_klik`: tiga `pick_bus` membuat satu trafo tiga belitan, dan pesan status memandu tiap klik.
  - `test_alat_saklar_dua_klik`.
  - `test_klik_ganda_saklar_mengubah_status`.
  - `test_skematik_menggambar_trafo3_dan_saklar`: masing-masing ada satu item, dan item terpilih ditandai.
    - Trafo3Item ditempatkan di titik berat ketiga bus dan disambung ke tiap bus.
    - Saklar bus-bus digambar di tengah sambungan kedua bus.
    - Saklar bus-cabang digambar di dekat ujung cabang pada bus `a`.
  - `test_peta_menggambar_trafo3_dan_saklar`: elemen antar-GI digambar sebagai sambungan. Bila semua busnya berada di satu GI, tidak ada garis tambahan.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi** mengikuti pola `TrafoItem`, `SymbolItem`, dan alur `pend` di `UiState.pick_bus` (untuk trafo tiga belitan `pend` menyimpan dua bus). Saklar terbuka dan cabang yang dikeluarkan digambar putus-putus.
- [ ] **Step 4: Jalankan** tes UI terkait dan seluruh `tests/test_ui*.py` → lulus.
- [ ] **Step 5: Commit** "Simbol, alat gambar, dan klik ganda untuk Saklar dan Trafo 3 belitan".

### Task 7: Halaman hasil, label kanvas, dan ekspor

**Files:**
- Modify: `nusagrid/engine/present.py`, `nusagrid/engine/export.py`, `nusagrid/engine/overlay.py`, `nusagrid/ui/schematic.py` (label hasil)
- Test: `tests/test_engine_present.py`, `tests/test_engine_export.py`, `tests/test_ui_powerflow.py`

**Interfaces:**
- Consumes: Task 4 (kunci `trafo3:<id>:<belitan>`).
- Produces:
  - Tabel cabang di halaman hasil dan lembar ekspor memuat satu baris per belitan, berlabel "T3-01 (HV)" dan seterusnya.
  - Label kanvas trafo tiga belitan menampilkan pembebanan belitan terberat.
  - Kolom bus pada hasil menandai bus anggota dengan "tergabung ke X".

- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_tabel_cabang_trafo3_per_belitan`.
  - `test_ekspor_trafo3_per_belitan`.
  - `test_overlay_trafo3_belitan_terberat`.
  - `test_bus_tergabung_ditandai`.
  - `test_ekspor_tanpa_topologi_sama`: jumlah lembar dan isi ekspor model contoh tidak berubah.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi** mengikuti pola `TableRowW` dan tabel cabang yang ada.
- [ ] **Step 4: Jalankan** tes yang tercantum → lulus.
- [ ] **Step 5: Commit** "Hasil per belitan trafo 3 belitan dan bus tergabung di halaman, kanvas, dan ekspor".

### Task 8: Impor pandapower, penataan otomatis, diagnosis, dan dokumentasi

**Files:**
- Modify: `nusagrid/engine/import_pp.py`, `nusagrid/core/layout.py`, `nusagrid/core/diagnose.py`, `README.md`, `docs/Catatan-Desain.md`
- Test: `tests/test_import_pp.py`, `tests/test_layout.py` (atau tes layout yang ada), `tests/test_diagnose.py` (atau tes diagnosis yang ada)

**Interfaces:**
- Consumes: Task 1–4.

- [ ] **Step 1: Tulis tes yang gagal:**
  - `test_impor_trafo3w_pp`: `trafo3w` diimpor menjadi Trafo3 dengan pemetaan vk/vkr seperti di Task 3, `shift_mv_degree`/`shift_lv_degree` menjadi `shift_mv`/`shift_lv`, dan tap HV.
    - Bila ada `pfe_kw` atau `i0_percent` ≠ 0, nilai itu diabaikan dengan peringatan impor.
    - Bila tap ada di sisi lain atau `tap_at_star_point=True`, trafo tetap diimpor dengan tap netral dan peringatan.
  - `test_impor_switch_pp`:
    - `et="b"` menjadi saklar bus-bus;
    - `et="l"`/`"t"` menjadi saklar bus-cabang;
    - `et="t3"` memunculkan peringatan dan tidak diimpor;
    - `closed` disalin.
  - `test_hasil_impor_topologi_cocok_runpp`: jaringan pandapower dengan `trafo3w` dan saklar diimpor lalu dihitung, dan hasilnya sama dengan `runpp` berkas aslinya (|ΔV| ≤ 1e-6).
  - `test_layout_memakai_saklar_dan_trafo3`: penataan berlapis menempatkan bus yang hanya terhubung lewat saklar atau trafo tiga belitan.
  - `test_diagnosis_tidak_menganggap_bus_tersambung_saklar_terisolasi`.
- [ ] **Step 2: Jalankan; pastikan gagal.**
- [ ] **Step 3: Implementasi pemetaan dan dokumentasi.**
  - README mendapat bagian "Saklar dan trafo tiga belitan".
  - Catatan-Desain bagian 14 memuat reduksi topologi, Keputusan 1–7, dan batasannya.
- [ ] **Step 4: Jalankan seluruh suite** `.venv/Scripts/python -m pytest tests -q` → semua lulus.
- [ ] **Step 5: Commit** "Impor topologi pandapower, penataan, diagnosis, dan dokumentasi topologi".

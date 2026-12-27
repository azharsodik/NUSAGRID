# Deret Waktu Tahap 3 (BESS dan Pembatasan Daya) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** BESS dengan keadaan muatan (SOC) dan dua strategi, pembatasan daya PLTS/PLTB, dan mode Q (faktor daya tetap atau Q(V)) di deret waktu; mode Q juga di aliran daya biasa.

**Architecture:** Data baru adalah kolom opsional `Gen` (tanpa mengubah sidik model lama) dan jenis profil baru "bess".
- Mode Q dipasang di konverter sebagai `GenSlot.q`, sehingga kedua mesin memakainya. Q(V) diselesaikan dengan putaran luar bersama di modul baru `engine/gen_q.py`.
- BESS dan pembatasan daya hanya di deret waktu (`engine/timeseries.py` dan modul baru `engine/ts_storage.py`). Keduanya disusun per jam, kausal, tanpa melihat ke depan.
- Antarmuka mendapat kolom properti, tabel BESS dan pembatasan, grafik SOC, dan ekspor.
- `TimeSeriesPage` dipindah ke modul sendiri sebelum ditambah.

**Tech Stack:** Python 3.13, PySide6 6.12 (QtCharts), numpy/scipy, pandapower 3.5.6 (pembanding).

**Spec:** `docs/superpowers/specs/2026-12-27-deret-waktu-design.md` §2 Tahap 3, §9, §13 butir 4–5 (dan §4, §5, §10, §11 yang berlaku untuk semua tahap).

## Global Constraints

- Python 3.13, PySide6 6.12, pandapower 3.5.6, numpy/scipy. Tidak ada dependensi baru. matplotlib tidak dipakai.
- Tes tanpa internet dan tanpa registry. Undo copy-on-write (`Document._work()`, `net.own`). `NUSAGRID_HISTORY_CHECK=1` di conftest.
- Panel kanan 380 px. Jendela minimum 1280×620. Teks antarmuka bahasa Indonesia. Angka lewat `fm` (koma desimal), termasuk label sumbu grafik.
- **Kolom baru opsional** (`OPTIONAL_KEYS`). Model tanpa data tahap 3 harus menghasilkan sidik model, berkas Excel/CSV, dan angka aliran daya serta deret waktu yang sama persis dengan main 5760b05.
- Aliran daya biasa tidak melambat lebih dari 5 %. Deret waktu 8.760 jam pada model tanpa data tahap 3 tidak melambat lebih dari 5 % terhadap main pada saat yang sama (bandingkan berdampingan; mesin ini kadang lambat).
- Kinerja (listrik PLN, `NUSAGRID_PERF=1`, slow): penggeser ≤ 100 ms per jam pada 2.000 bus; antarmuka ≤ 200 ms selama hitungan; `spread_2000_ts` 8.760 jam tanpa kendali ≤ 180 s. Cek listrik: `powershell -c "(Get-CimInstance Win32_Battery).BatteryStatus"` = 2.
- Antarmuka overlay sama dengan studi lain (`bus`, `site`, `branch`, `bus_status`, `branch_status`, `Tag`).
- Jam gagal tidak boleh disembunyikan. Nilai tipikal yang dipakai selalu dilaporkan (temuan atau asumsi).

### Ketetapan perencana (keputusan saya; spesifikasi menyerahkan rinciannya)

1. **Kolom `Gen` baru**, semua opsional, kosong = tidak dipakai:

   | Kolom | Arti | Excel | Bawaan |
   |---|---|---|---|
   | `e_mwh` | kapasitas energi BESS | "Energi (MWh)" | 2 jam × `mw` (tipikal, TS11) |
   | `eff` | efisiensi bolak-balik | "Efisiensi" | 0,90 |
   | `soc_min` | batas bawah SOC | "SOC min" | 0,10 |
   | `soc_max` | batas atas SOC | "SOC maks" | 0,90 |
   | `soc0` | SOC awal periode | "SOC awal" | 0,50 |
   | `bs_mode` | strategi BESS: "jadwal" \| "pangkas" | "Strategi BESS" | kosong = BESS seperti tahap 1 |
   | `ps_target` | target pangkas puncak | "Target puncak (MW)" | — (wajib untuk "pangkas") |
   | `ps_branch` | kunci cabang target, mis. "line:L-01" atau "trafo:T-02" | "Cabang target" | kosong = beban pulau |
   | `vf_target` | target isi lembah | "Target lembah (MW)" | kosong = `ps_target` |
   | `q_mode` | mode Q PLTS/PLTB: "pf" \| "qv" | "Mode Q" | kosong = Q 0 di bus PQ (seperti sekarang) |
   | `pf_g` | faktor daya tetap, bertanda: + memberi Q, − menyerap Q | "Faktor daya" | 1,0 |
   | `qv_v1`, `qv_v2` | titik kurva Q(V) | "Q(V) V1", "Q(V) V2" | 0,97 dan 1,03 pu |
   | `qv_q` | Q maksimum kurva, pecahan kapasitas | "Q(V) Qmaks" | 0,33 |

   - Rentang sah:
     - 0 < `eff` ≤ 1;
     - 0 ≤ `soc_min` < `soc_max` ≤ 1;
     - `soc_min` ≤ `soc0` ≤ `soc_max`;
     - 0 < |`pf_g`| ≤ 1;
     - `qv_v1` < `qv_v2`;
     - `qv_q` ≥ 0.
   - Nilai di luar rentang ditolak saat baca berkas (`ValueError` berpesan Indonesia, seperti validasi profil) dan oleh panel properti.
   - Isian BESS hanya tampil untuk `tp == "bess"`. Isian mode Q hanya tampil untuk "solar" dan "wind". `prof` tampil untuk BESS bila `bs_mode == "jadwal"`.
2. **Profil jenis "bess"** (`PROFILE_KINDS` menjadi ("beban", "pembangkit", "bess"); di Excel kolom Jenis "BESS").
   - Nilainya −1..1, dengan + berarti buang ke jaringan.
   - Nilai di luar −1..1 dipotong ke batas dengan TS06 (spesifikasi §13 butir 4).
   - Nilai negatif hanya sah pada jenis "bess".
   - `assigned(net, "gen", g)` untuk BESS: bila `bs_mode == "jadwal"` dan `prof` menunjuk profil "bess", hasilnya (pid, "elemen"); bila tidak dikenal, (None, "tidak-dikenal"); selain itu (None, "tanpa").
   - Tidak ada profil BESS tipikal.
   - `profile_from_row` menolak baris bukan dict dengan `ValueError` (minor tahap 2).
3. **Mode Q** hanya berlaku untuk pembangkit "solar"/"wind" yang tidak mengatur tegangan (bus PQ di pulau, `GenSlot.regulating` False).
   - Di bus PV/REF mode Q diabaikan dengan **PF25** (info): "Mode Q diabaikan: pembangkit mengatur tegangan bus".
   - `GenSlot` mendapat:
     - `q: float = 0.0` (Mvar, injeksi);
     - `qmode: Optional[str] = None`;
     - `pf_g: float = 1.0`;
     - `qv: Optional[tuple] = None` (v1, v2, qmax_mvar).
   - Konverter mengurangkan `q` dari `qd` bus PQ seperti P mengurangi `pd`. pandapower membuat sgen dengan `q_mvar = s.q`.
   - "pf": `q = sign(pf_g) × p × tan(acos(|pf_g|))`.
   - "qv": kurva dua titik:
     - Q = +qmax bila V ≤ v1;
     - Q = −qmax bila V ≥ v2;
     - linear di antaranya;
     - qmax = `qv_q × mw`.
4. **Putaran Q(V)** `solve_qv(solve, slots, case_bus)` di `engine/gen_q.py`, dipakai aliran daya biasa (kedua mesin, lewat manager) dan deret waktu:
   - mulai q = Q kurva pada V = 1,0 pu (deret waktu: q akhir jam konvergen sebelumnya);
   - q ← q + 0,5 × (Q kurva(V) − q);
   - selesai bila max |Q kurva(V) − q| ≤ `QV_TOL_MVAR = 0.01`;
   - paling banyak `QV_MAX_ITER = 30`;
   - bila tidak selesai: hasil putaran terakhir dipakai dan dilaporkan **PF26** (caution) "Q(V) tidak mencapai keadaan tetap"; di deret waktu dihitung per jam dan dilaporkan sekali per pulau, dengan jam-jamnya.
   - Pulau tanpa pembangkit "qv" tidak memakai putaran ini, sehingga tidak ada biaya tambahan.
5. **BESS di deret waktu** (`bs_mode` terisi; kalau tidak, perilaku tahap 1 tetap):
   - **SOC:** P > 0 membuang. Efisiensi satu arah η = √`eff`.
     - Buang: SOC ← SOC − P/(η·E).
     - Isi: SOC ← SOC + |P|·η/E.
     - Daya diminta dipotong ke ±`mw` lalu ke ruang SOC: buang ≤ (SOC − soc_min)·E·η, isi ≤ (soc_max − SOC)·E/η.
     - SOC dicatat sesudah jam itu. Jam gagal tidak mengubah SOC dan P BESS jam itu NaN.
   - **"jadwal":** P diminta = profil(t) × `mw`.
   - **"pangkas", tanpa `ps_branch`:**
     - L(t) = beban pulau jam itu (P beban pada 1 pu) − P PLTS/PLTB berprofil pulau itu (beban neto, sebelum pembatasan).
     - Bila L > `ps_target`: buang L − ps_target.
     - Bila L < vf (`vf_target`, kosong = `ps_target`): isi vf − L.
     - Beberapa BESS "pangkas" pada pulau yang sama dengan target yang sama melayani sisa secara berurutan, urut model. BESS pertama mengambil sebanyak dayanya; sisanya diteruskan.
   - **"pangkas" dengan `ps_branch`:**
     - Jam dihitung sekali dengan P BESS itu 0.
     - F = |P sisi asal cabang| (MW). Diminta F − ps_target bila positif; bila F < vf: −(vf − F).
     - Jam dihitung ulang dengan P itu, dan yang dilaporkan hasil hitungan kedua. Kepekaan dianggap 1, dicatat di asumsi.
     - Cabang harus di pulau yang sama dan beroperasi; bila tidak, **TS10** dan BESS diam.
   - **Injeksi:** BESS memakai jalur pembangkit berprofil, yaitu P tetap jam itu: bus PQ mengurangi `pd`, bus PV menambah `pg`, bus slack mengurangi injeksi slack. P BESS masuk `gen_p` (bertanda).
   - **Temuan:**
     - **TS09** (caution): target pangkas tidak tercapai pada N jam karena SOC atau daya kurang, dengan jam-jamnya.
     - **TS10** (caution): data BESS tidak sah atau tidak lengkap, mis. strategi "pangkas" tanpa `ps_target`, "jadwal" tanpa profil BESS, atau cabang target tidak dikenal; BESS diam 0 MW.
     - **TS11** (info): kapasitas energi tipikal 2 jam × daya dipakai.
6. **Pembatasan daya** (opsi `TimeSeriesOptions.curtail: bool = True`; chip "Batasi PLTS/PLTB" di halaman). Berlaku untuk PLTS/PLTB berprofil yang tidak tetap (tanpa kolom P), per pulau per jam:
   - **Surplus:** bila P slack sisa < −kapasitas slack (kondisi TS04), kekurangan serap D = −kapasitas slack − P sisa dibagi pro rata P jam itu ke PLTS/PLTB berprofil pulau, dibatasi P masing-masing. Jam dihitung ulang, paling banyak 3 kali sampai syarat TS04 hilang. TS04 hanya tersisa bila tidak ada lagi yang bisa dibatasi atau opsi mati, dan rinciannya menyebut itu.
   - **Tegangan:** PLTS/PLTB di bus PQ dengan |V| bus > `v_caution_high` + 1e-6 dibatasi dengan metode sekan per pembangkit:
     - hitungan 1 pada P penuh;
     - hitungan 2 pada 75 %;
     - berikutnya interpolasi linear ke V = `v_caution_high`, dipotong 0..P penuh;
     - paling banyak 4 hitungan per jam; selesai bila V ≤ batas + 1e-3 pu.
   - Surplus diperiksa dulu, lalu tegangan.
   - Hasil:
     - `curt_mw` (float32, jam × pembangkit, MW dibatasi, 0 bila tidak, NaN pada jam gagal);
     - energi dibatasi per pembangkit di `EnergySummary.curt_mwh`;
     - **TS08** (info): "PLTS/PLTB dibatasi", dengan MWh, jumlah jam, dan alasan (surplus/tegangan) per pembangkit, paling banyak `LIST_MAX`.
   - Energi terbarukan memakai P sesudah pembatasan.
7. **Struktur hasil baru** di `TimeSeriesResult`:
   - `bess_ids: list` (BESS dengan strategi);
   - `soc: np.ndarray` (float32, jam × len(bess_ids), 0..1);
   - `curt_mw: np.ndarray` (float32, jam × len(gen_ids); nol-kolom bila tidak ada pembatasan sama sekali);
   - `EnergySummary.curt_mwh: dict`;
   - `EnergySummary.bess_mwh: dict` (id → (MWh buang, MWh isi));
   - `meta["options"]["curtail"]`.
   - Neraca energi tetap: pembangkitan (BESS bertanda) + slack/selisih = beban + rugi, toleransi 1e-6 relatif.
8. **Antarmuka:**
   - `TimeSeriesPage` pindah ke `nusagrid/ui/ts_page.py` tanpa perubahan perilaku (minor tahap 2: `right_panel.py` ±2.400 baris). Langkah pertama Task 5, dengan commit terpisah.
   - Halaman mendapat:
     - chip "Batasi PLTS/PLTB";
     - tabel "BESS": id, strategi, E (MWh), SOC min–maks periode, MWh buang/isi, jam target tak tercapai;
     - tabel "Pembatasan": id, MWh, jam, alasan.
   - Grafik:
     - bila pilihan dokumen adalah BESS berstrategi: seri SOC (0..1, garis batas putus-putus `soc_min`/`soc_max`);
     - bila PLTS/PLTB: seri P dan P dibatasi.
   - Overlay jam: tooltip pembangkit menyebut SOC dan pembatasan jam itu. Label tetap seperti tahap 2.
   - Ekspor:
     - Excel: lembar "BESS" dan "Pembatasan", hanya bila ada isi;
     - CSV: kunci `DeretSOC` (SOC 4 desimal) dan `DeretPembatasan` (MW 3 desimal), hanya bila ada isi; `.part` seperti tahap 2.
   - Minor tahap 2 yang ditutup di Task 5:
     - visibilitas peta panas dari `res.hours`, bukan pilihan periode;
     - judul grafik memakai `code()` juga untuk cabang;
     - pesan `do_export` saat studi bukan deret waktu: "Pilih studi Deret waktu dulu.";
     - pembantu tunggu bersama `wait_ts` di tes ekspor.
9. **Minor tahap 2 di mesin** (Task 3): `y_ref` disimpan bersama admitansi per keadaan kendali; `engine/overlay.MARK` memakai `ui/canvas.MARK` yang sama, dipindah ke `engine/overlay.py` dan diimpor `canvas`.

## Review Focus

1. **BESS yang SOC-nya habis di tengah puncak:** daya dipotong ke ruang SOC, SOC tidak pernah di bawah `soc_min` atau di atas `soc_max` (toleransi 1e-9), dan TS09 menyebut jamnya. Tes di Task 3.
2. **Model tahap 1–2 tanpa data baru:** sidik, berkas, aliran daya, dan deret waktu identik dengan main (`np.array_equal` pada matriks). Tes di Task 1 (berkas/sidik) dan Task 3 (deret waktu, termasuk opsi `curtail` aktif tanpa surplus).
3. **Pembatasan tegangan di bus yang tegangannya tidak turun dengan P** (mis. dikendalikan bus lain): putaran sekan berhenti di 4 hitungan, P tidak negatif, dan tidak ada galat. Tes di Task 4.
4. **Q(V) yang berayun pada jaringan lemah:** putaran berhenti di 30, PF26 muncul, dan hasil tetap dilaporkan. Tes di Task 2.
5. **BESS "pangkas" dengan cabang target di pulau lain atau sudah pensiun pada tahun varian:** TS10, BESS diam, hitungan lain jalan. Tes di Task 3.

---

### Task 1: Data model, profil BESS, berkas, dan panel properti

**Files:**
- Modify: `nusagrid/core/model.py` (`Gen`, `OPTIONAL_KEYS`), `nusagrid/core/profiles.py`, `nusagrid/core/excel_io.py`, `nusagrid/core/viewmodel.py`, `nusagrid/core/validate.py` (bila validasi data elemen ada di sana)
- Test: `tests/test_profiles.py`, `tests/test_model_fields.py`, `tests/test_excel_io.py`, `tests/test_viewmodel.py`

**Interfaces:**
- Produces:
  - kolom `Gen` Ketetapan 1;
  - `PROFILE_KINDS` dengan "bess";
  - `assigned()` Ketetapan 2;
  - konstanta `BESS_DEFAULTS = {"eff": 0.90, "soc_min": 0.10, "soc_max": 0.90, "soc0": 0.50}`, `BESS_HOURS_TYPICAL = 2.0`, `QV_DEFAULTS = {"qv_v1": 0.97, "qv_v2": 1.03, "qv_q": 0.33}`, `BS_MODES = ("jadwal", "pangkas")`, `Q_MODES = ("pf", "qv")` di `core/constants.py`;
  - `gen_data_error(g) -> Optional[str]` (pesan Indonesia untuk rentang tidak sah, atau None) di `core/model.py`.

- [ ] **Step 1: Tulis tes gagal**
  - `test_kolom_tahap3_opsional`: Gen tanpa isian baru → `to_dict` sama dengan sebelumnya. `model_hash` model contoh sama dengan nilai yang dipatok sebelum perubahan (ambil dari main, tulis sebagai konstanta tes).
  - `test_pulang_pergi_bess_dan_mode_q` (Excel dan CSV): BESS dengan semua kolom Ketetapan 1, PLTS dengan `q_mode="qv"`, dan profil "bess" berisi −0,5..0,8 → dibaca kembali sama.
  - `test_profil_bess_negatif_sah_dan_dipotong`: profil "bess" dengan nilai −1,2 → dipotong −1 saat dipakai (Task 3 memakai `hourly`; di sini cukup bahwa baca berkas menerimanya). Profil "beban" dengan nilai negatif tetap ditolak.
  - `test_profile_from_row_bukan_kamus`: `profile_from_row("x", [1, 2])` → `ValueError` berpesan "bukan".
  - `test_rentang_bess_ditolak`: `soc_min=0,9, soc_max=0,1` → `gen_data_error` memberi pesan, dan baca Excel menolak dengan pesan yang menyebut id pembangkit.
  - `test_isian_bess_tampil_hanya_untuk_bess` dan `test_isian_mode_q_hanya_pv_angin` (viewmodel `_shown`).
  - `test_profil_bess_tampil_bila_jadwal`: `prof` tampil untuk BESS hanya bila `bs_mode == "jadwal"`, dan daftar pilihannya hanya profil "bess".
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan Ketetapan 1 dan 2.
  - Chip `bs_mode` dan `q_mode` di panel properti memakai jenis "group" seperti `sc_mode`, dengan pilihan "Tanpa" (None), "Jadwal", "Pangkas puncak" dan "Tanpa", "Faktor daya", "Q(V)".
  - Edit lewat `Document._work()`.
- [ ] **Step 4:** Jalankan `tests/test_profiles.py tests/test_model_fields.py tests/test_excel_io.py tests/test_viewmodel.py tests/test_ui.py -k "properti or profil"`; harus lolos.
- [ ] **Step 5:** Commit "Data BESS, mode Q, dan profil BESS: kolom opsional, berkas, panel properti".

### Task 2: Mode Q di konverter dan putaran Q(V) di aliran daya biasa

**Files:**
- Create: `nusagrid/engine/gen_q.py`
- Modify: `nusagrid/engine/convert.py` (`GenSlot`, isi `q`, PF25), `nusagrid/engine/pp_pf.py` (sgen `q_mvar`), `nusagrid/engine/manager.py` (putaran Q(V) per pulau, PF26)
- Test: `tests/test_gen_q.py`

**Interfaces:**
- Consumes: kolom Task 1.
- Produces:
  - `QV_TOL_MVAR = 0.01`, `QV_MAX_ITER = 30`, `QV_DAMP = 0.5`;
  - `pf_q(p: float, pf_g: float) -> float`;
  - `qv_curve(v: float | np.ndarray, v1: float, v2: float, qmax: float) -> float | np.ndarray`;
  - `qv_slots(isl: IslandPlan) -> list[tuple[int, int, tuple]]`: (indeks di `isl.gens`, indeks bus kasus, (v1, v2, qmax));
  - `apply_q(case: PFCase, isl: IslandPlan, q: np.ndarray) -> PFCase` (mengganti `qd` dengan Q pembangkit bus PQ = q);
  - `solve_qv(solve: Callable[[np.ndarray], RawSolution], items: list, q0: np.ndarray) -> tuple[RawSolution, np.ndarray, bool]` (solusi, q akhir, selesai).

- [ ] **Step 1: Tulis tes gagal**
  - `test_pf_q`: `pf_q(10, 0.9) ≈ 4.8432` dan `pf_q(10, -0.9) ≈ -4.8432`.
  - `test_kurva_qv`: v1=0,97, v2=1,03, qmax=3,3 → Q(0,96)=3,3; Q(1,00)=0; Q(1,03)=−3,3; Q(1,015)=−1,65.
  - `test_mode_pf_sama_kedua_mesin`: model contoh dengan satu PLTS di bus PQ, `q_mode="pf"`, `pf_g=0,95` → native dan pandapower sama (V ≤ 1e-6 pu), dan Q sgen pandapower = `pf_q(p, 0.95)`.
  - `test_qv_selesai_dan_sama_pandapower`: PLTS "qv" pada bus PQ → putaran selesai; Q akhir = kurva(V akhir) ± `QV_TOL_MVAR`; native vs pandapower V ≤ 1e-5 pu.
  - `test_qv_berayun_pf26` (Review Focus 4): kurva sangat curam (v1=0,999, v2=1,001, qv_q=5) pada jaringan lemah → `PF26`, hasil tetap ada, dan putaran berhenti pada `QV_MAX_ITER`.
  - `test_mode_q_di_bus_pv_pf25`: PLTS di bus PV dengan `q_mode` → PF25, dan hasil sama dengan tanpa `q_mode`.
  - `test_tanpa_mode_q_tidak_berubah`: model contoh tanpa `q_mode` → `PowerFlowResult` sama persis dengan sebelum perubahan (V, P, Q per bus, daftar temuan).
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan Ketetapan 3 dan 4.
  - Manager membungkus pemanggilan per pulau: bila `qv_slots(isl)` kosong, jalur lama dipanggil apa adanya.
  - Untuk pandapower, `solve` menyusun pulau dengan `GenSlot.q` baru tiap putaran (`dataclasses.replace`).
  - Asumsi hasil mencatat pembangkit bermode Q.
- [ ] **Step 4:** Jalankan `tests/test_gen_q.py tests/test_engine_run.py tests/test_engine_convert.py tests/test_kontrol_native.py tests/test_engine_pp_pf.py`; harus lolos. Ukur aliran daya `spread_2000` sebelum/sesudah (berdampingan, catat di laporan; ≤ 5 %).
- [ ] **Step 5:** Commit "Mode Q PLTS/PLTB: faktor daya tetap dan Q(V) di kedua mesin".

### Task 3: BESS ber-SOC di deret waktu

**Files:**
- Create: `nusagrid/engine/ts_storage.py`
- Modify: `nusagrid/engine/timeseries.py`
- Test: `tests/test_ts_bess.py`, `tests/test_timeseries.py`

**Interfaces:**
- Consumes: Task 1 (`assigned`, konstanta), Task 2 (`apply_q`, `solve_qv`, `pf_q`; mode Q per jam memakai P jam itu).
- Produces:
  - `Battery` (dataclass: gen id, kolom di `isl.gens`, mw, e_mwh, eta, soc_min, soc_max, soc, mode, prof_col, target, vf, branch_col);
  - `request(b: Battery, f: np.ndarray, net_load: float, flow: Optional[float]) -> float` (MW diminta sebelum batas SOC);
  - `limit(b: Battery, p: float) -> float` (dipotong ke ±mw dan ruang SOC);
  - `advance(b: Battery, p: float) -> None` (SOC sesudah jam);
  - `TimeSeriesResult.bess_ids`, `soc`;
  - `EnergySummary.bess_mwh`;
  - kode TS09, TS10, TS11 di `RULES`.

- [ ] **Step 1: Tulis tes gagal**
  - `test_soc_buang_isi_efisiensi`: E=10 MWh, eff=0,81 (η=0,9), SOC 0,5. Buang 4 MW satu jam → SOC 0,5 − 4/(0,9×10) = 0,05556, dipotong ke soc_min 0,1. Daya sebenarnya = (0,5−0,1)×10×0,9 = 3,6 MW.
  - `test_jadwal_mengikuti_profil`: profil "bess" 24 jam (+0,5 pada 18–21, −0,5 pada 10–13) → `gen_p` BESS = ±0,5 × mw di jam itu (selama SOC cukup), dan SOC naik pada jam isi.
  - `test_pangkas_beban_pulau`: ps_target di bawah puncak → beban neto yang dilihat slack pada jam puncak berkurang sebesar daya BESS. Jumlah P pembangkit + slack = beban + rugi (1e-6 relatif).
  - `test_soc_habis_ts09` (Review Focus 1): E kecil → SOC ∈ [soc_min, soc_max] semua jam (1e-9), dan TS09 menyebut jam yang tak tercapai.
  - `test_dua_bess_pangkas_berurutan`: dua BESS satu pulau, target sama → BESS kedua hanya melayani sisa.
  - `test_pangkas_cabang`: `ps_branch` = trafo pulau itu → aliran trafo pada jam puncak ≈ ps_target ± 2 % (kepekaan dianggap 1). Asumsi menyebut dua hitungan.
  - `test_cabang_target_tidak_sah_ts10` (Review Focus 5): cabang pulau lain, dan cabang pensiun → TS10, BESS 0 MW, jam lain tetap konvergen.
  - `test_e_mwh_tipikal_ts11`: tanpa `e_mwh` → E = 2 × mw dan TS11.
  - `test_jam_gagal_soc_tetap`: jam yang dipaksa gagal → SOC sama dengan jam sebelumnya, `gen_p` BESS NaN.
  - `test_tanpa_data_tahap3_identik` (Review Focus 2): model contoh tahap 2 → semua matriks `TimeSeriesResult` `np.array_equal` dengan hasil yang dihitung di main (simpan sidik hash larik sebagai konstanta tes, dibuat dari main 5760b05 sebelum perubahan).
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan Ketetapan 5 dan 7 (bagian BESS) serta minor Ketetapan 9 (`y_ref` per keadaan, `MARK`).
  - Mode Q per jam di `hour_case`: "pf" dari P jam itu; "qv" lewat `solve_qv` dengan awal q jam sebelumnya.
  - BESS berstrategi tidak lagi memakai aturan tahap 1 "0 MW di slack".
  - Teks asumsi diperbarui.
- [ ] **Step 4:** Jalankan `tests/test_ts_bess.py tests/test_timeseries.py tests/test_engine_export.py`; harus lolos. Ukur `spread_2000_ts` 24 jam dan 168 jam sebelum/sesudah (berdampingan dengan main; catat).
- [ ] **Step 5:** Commit "Deret waktu: BESS ber-SOC dengan strategi jadwal dan pangkas puncak".

### Task 4: Pembatasan daya PLTS/PLTB

**Files:**
- Modify: `nusagrid/engine/timeseries.py`, `nusagrid/engine/ts_storage.py` (bila pembantu bersama cocok di sana; kalau tidak, buat `nusagrid/engine/ts_curtail.py`)
- Test: `tests/test_ts_curtail.py`

**Interfaces:**
- Consumes: Task 3 (alur per jam, `gen_p`).
- Produces:
  - `TimeSeriesOptions.curtail: bool = True`;
  - `TimeSeriesResult.curt_mw`;
  - `EnergySummary.curt_mwh`;
  - TS08;
  - `CURT_SURPLUS_PASSES = 3`, `CURT_V_PASSES = 4`, `CURT_V_TOL_PU = 1e-3`.

- [ ] **Step 1: Tulis tes gagal**
  - `test_surplus_dibatasi`: model contoh dengan PLTS besar dan beban siang kecil, sehingga TS04 muncul tanpa pembatasan:
    - dengan `curtail=True`: TS04 hilang, TS08 muncul, `curt_mw` > 0 pada jam siang;
    - P slack sisa ≥ −kapasitas slack − 1e-6;
    - neraca energi (1e-6 relatif).
  - `test_surplus_tanpa_opsi`: `curtail=False` → hasil sama dengan tahap 2 (TS04 tetap, `curt_mw` nol-kolom).
  - `test_tegangan_dibatasi_sekan`: PLTS di ujung saluran panjang → V bus ≤ v_caution_high + 1e-3 pada jam siang, dan P dibatasi ≥ 0.
  - `test_tegangan_tidak_peka` (Review Focus 3): bus yang tegangannya tidak turun dengan P (PLTS di bus yang tegangannya ditentukan trafo ke bus PV) → berhenti di 4 hitungan, tanpa galat, P ≥ 0, dan TS08 menyebut alasan tegangan.
  - `test_energi_terbarukan_sesudah_pembatasan`: porsi terbarukan memakai P sesudah pembatasan.
  - `test_curtail_aktif_tanpa_surplus_identik`: model contoh tahap 2 dengan `curtail=True` → matriks sama dengan `curtail=False` (tidak ada jam terbatas).
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan Ketetapan 6 dan 7 (bagian pembatasan).
  - `ts_is_current` membandingkan `curtail` juga (opsi berubah → hasil usang).
  - Rincian TS04 menyebut bahwa pembatasan sudah dicoba bila opsinya aktif.
- [ ] **Step 4:** Jalankan `tests/test_ts_curtail.py tests/test_ts_bess.py tests/test_timeseries.py`; harus lolos. Ukur `spread_2000_ts` 168 jam dengan `curtail=True` tanpa surplus (berdampingan dengan main; ≤ 5 %).
- [ ] **Step 5:** Commit "Deret waktu: pembatasan daya PLTS/PLTB saat surplus dan tegangan tinggi".

### Task 5: Halaman, overlay, grafik, dan ekspor

**Files:**
- Create: `nusagrid/ui/ts_page.py` (pindahan `TimeSeriesPage`)
- Modify: `nusagrid/ui/right_panel.py`, `nusagrid/ui/ts_charts.py`, `nusagrid/engine/present_study.py`, `nusagrid/engine/export_study.py`, `nusagrid/ui/file_actions.py`, `nusagrid/ui/state.py` (opsi `ts_curtail`)
- Test: `tests/test_ui_studies.py`, `tests/test_ui_result_export.py`, `tests/test_engine_export.py`, `tests/test_engine_present_study.py`

**Interfaces:**
- Consumes: Task 3 dan Task 4 (struktur hasil).
- Produces:
  - `ts_bess_table(res, net) -> list`;
  - `ts_curt_table(res, net) -> list`;
  - lembar Excel "BESS" dan "Pembatasan";
  - kunci CSV `DeretSOC` dan `DeretPembatasan`;
  - `UiState.ts_curtail: bool = True`.

- [ ] **Step 1:** Pindahkan `TimeSeriesPage` dan pembantunya ke `ui/ts_page.py` tanpa perubahan perilaku. `right_panel.py` mengimpornya. Jalankan `tests/test_ui_studies.py tests/test_ui_result_export.py` (harus lolos tanpa perubahan tes, kecuali impor). Commit "Halaman deret waktu dipindah ke modulnya sendiri".
- [ ] **Step 2: Tulis tes gagal**
  - `test_tabel_bess_dan_pembatasan`: hasil dengan BESS dan pembatasan → kedua tabel tampil dengan nilai `fm`. Tanpa keduanya → tabel tidak tampil.
  - `test_grafik_soc_bess_terpilih`: memilih BESS berstrategi → seri SOC 0..1 dengan garis `soc_min`/`soc_max`.
  - `test_grafik_pembatasan_pltS`: memilih PLTS terbatas → dua seri (P, P dibatasi).
  - `test_tooltip_jam_bess`: overlay jam menyebut "SOC 45 %" (contoh) pada tooltip BESS.
  - `test_ekspor_excel_bess_pembatasan` dan `test_ekspor_csv_soc_pembatasan`: lembar dan berkas hanya ada bila terisi; angka sesuai Ketetapan 8; tidak ada `.part` tersisa.
  - `test_chip_batasi_membuat_usang`: mengubah chip "Batasi PLTS/PLTB" → `ts_status()` "stale".
  - Minor tahap 2: `test_peta_panas_dari_hasil` (hasil setahun tetap menampilkan peta panas walau chip periode diganti ke Hari), `test_judul_grafik_cabang_code`, `test_pesan_ekspor_bukan_deret`.
- [ ] **Step 3:** Jalankan; tes harus gagal.
- [ ] **Step 4:** Implementasikan Ketetapan 8. Tabel ditempatkan di bawah tabel "Operasi kendali", dalam batas lebar 380 px.
- [ ] **Step 5:** Jalankan keempat berkas tes di atas secara penuh, dan `tests/test_ui.py -k "deret or ts_"`; harus lolos. Jalankan `test_penggeser_jam_100_ms` (listrik PLN) dan catat median.
- [ ] **Step 6:** Commit "Halaman deret waktu: BESS, pembatasan, grafik SOC, ekspor".

### Task 6: Dokumentasi

**Files:**
- Modify: `README.md`, `docs/Catatan-Desain.md` (§22.5 kode TS08–TS11 dan PF25–PF26, §22.7, §24 baru untuk tahap 3)
- Test: tidak ada (dokumen)

- [ ] **Step 1:** Dokumentasi:
  - README "Deret waktu" mendapat BESS, pembatasan, dan mode Q.
  - §24 baru memuat Ketetapan 1–9 rencana ini, rumus SOC dan Q(V), urutan pembatasan, dan hasil ukur kinerja dari laporan Task 2–5.
  - Tabel kode temuan mendapat TS08–TS11, PF25, dan PF26.
- [ ] **Step 2:** Periksa setiap angka kinerja yang dikutip terhadap laporan task (tulis sumbernya di laporan).
- [ ] **Step 3:** Commit "Catatan desain dan README: deret waktu tahap 3".

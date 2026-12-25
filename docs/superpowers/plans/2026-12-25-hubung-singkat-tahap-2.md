# Hubung Singkat Tahap 2 (mesin semua bus native, Ib, ANSI) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Hitungan hubung singkat semua bus memakai mesin native urutan 0/1/2 (pandapower menjadi cek silang). Hasil IEC dilengkapi Ib, idc dan Ib asimetris. Ditambah hasil ANSI/IEEE C37 dengan rumus pendekatan, kolom data pemutus, dan pemeriksaan tugas pemutus dengan pilihan Standar IEC | ANSI.

**Architecture:**
- `engine/fault_case.py` (tahap 1) tetap menyusun jaringan urutan. Mendapat dua varian kasus:
  - jaringan metode C (frekuensi ekuivalen fc/f, dengan R fiktif mesin) untuk κ dan idc;
  - jaringan ANSI (hanya R atau hanya X, tanpa faktor c dan K).
- Modul baru `engine/sc_native.py` menghitung diagonal Zbus dan baris Zbus di terminal sumber untuk semua bus satu pulau sekaligus. Keluarannya Ik", ip, Ith, Ib, idc, dan arus kontribusi sumber.
- Modul baru `engine/sc_ansi.py` memakai jaringan R dan X terpisah.
- `engine/shortcircuit.py` `run_short_circuit` beralih ke mesin native untuk semua pulau. pandapower `calc_sc` menjadi pembanding pada pulau ≤ 300 bus (SC07).

**Tech Stack:** Python 3.13, numpy, scipy.sparse (`splu`, termasuk `solve(trans="T")`), PySide6 6.12, pandapower 3.5.6 (pembanding saja).

**Spec:** `docs/superpowers/specs/2026-12-25-hubung-singkat-lengkap-design.md`: §2 Tahap 2, §4, §5, §8, §10, §11, §13 butir 5.

## Global Constraints

- Tidak ada dependensi baru. Python 3.13, PySide6 6.12, pandapower 3.5.6.
- **Tes:**
  - tidak memakai internet dan tidak menulis registry (QSettings ke INI lewat conftest);
  - perintah: `.venv/Scripts/python.exe -m pytest <files> -q -p no:cacheprovider`; tes Qt memakai `QT_QPA_PLATFORM=offscreen`;
  - tes kinerja diberi tanda `slow` dan hanya dijalankan dengan listrik PLN.
- **Undo:** riwayat undo copy-on-write. Perintah hanya mengubah model lewat `Document._work()`, setelah `net.own(kind, id)`. `NUSAGRID_HISTORY_CHECK=1` aktif di conftest.
- **Kolom model baru opsional:**
  - masuk `core/model.OPTIONAL_KEYS`;
  - model yang membiarkannya kosong menghasilkan kamus, `model_hash` dan file Excel yang sama seperti sebelumnya (spec §5, Ruling B tahap 1: kolom Excel baru yang kosong boleh ada).
- **Tidak ada perubahan diam-diam (spec §4, §8):**
  - Ik" semua bus pada model contoh, IEEE 14/30, dan model 2000 bus sama dengan pandapower dalam 0,5 %. Targetnya 0,1 % untuk 3F/2F, dan ip serta Ith dalam 0,5 %.
  - Setiap selisih tetap dicatat di Catatan-Desain.
  - Status bus pada model tanpa kolom pemutus baru sama dengan sebelumnya.
- **Angka tanpa dasar dilarang (spec §4):**
  - setiap nilai tipikal dilaporkan SC01;
  - setiap rumus Ib, idc dan ANSI, beserta pilihannya (tmin, siklus pisah kontak, X/R uji), tercantum di asumsi hasil;
  - hasil ANSI berlabel "pendekatan, bukan tabel C37.010/C37.13".
- **Bahasa:** teks UI, temuan dan dokumen berbahasa Indonesia, dengan desimal koma via `fmt.fm`. Identifier kode berbahasa Inggris, atau memakai nama Indonesia yang sudah ada.
- **Panel kanan:** lebar 380 px. Jendela minimum 1280×620. Tabel hasil menggambar paling banyak 80 baris.
- **Antarmuka overlay** tetap `bus`, `site`, `branch`, `bus_status`, `branch_status` → `engine.overlay.Tag`. Skematik dan peta tetap tidak tahu jenis studi.
- **Model tidak pernah diubah oleh studi.**
- **Commit:** pesan diakhiri trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (trailer Sonnet diterima, Ruling D tahap 1). Jangan pernah push.
- **Konstanta acuan** (dikutip di kode beserta sumbernya):
  - **IEC 60909-0:2016**
    - fc/f = 0,4 untuk κ metode C (20 Hz/50 Hz, 24 Hz/60 Hz);
    - κ = 1,02 + 0,98·e^(−3R/X);
    - m untuk Ith seperti pandapower `_calc_ith`, dengan n = 1;
    - μ: tmin 0,02 → 0,84 + 0,26·e^(−0,26x); 0,05 → 0,71 + 0,51·e^(−0,30x); 0,10 → 0,62 + 0,72·e^(−0,32x); ≥ 0,25 → 0,56 + 0,94·e^(−0,38x); dengan x = I"kG/IrG, μ = 1 bila x ≤ 2, μ ≤ 1, interpolasi linear di antara tmin, tmin < 0,02 memakai kurva 0,02;
    - fc/f untuk idc menurut f·tmin: < 1 → 0,27; < 2,5 → 0,15; < 5 → 0,092; selebihnya → 0,055.
  - **ANSI (pendekatan, spec §13.5)**
    - E = 1,0 pu;
    - faktor asimetri rms = √(1 + 2·e^(−4πτ/(X/R))), τ dalam siklus, first-cycle τ = 0,5;
    - puncak = √2·Isym·(1,02 + 0,98·e^(−3/(X/R)));
    - MF > 1 kV, pemutus "sym" = max(1, √(1 + 2e^(−4πt/(X/R))) / √(1 + 2e^(−4πt/17)));
    - MF > 1 kV, pemutus "total" = √(1 + 2e^(−4πt/(X/R)));
    - MF ≤ 1 kV (C37.13, power circuit breaker tanpa sekring, X/R uji 6,6) = max(1, (1 + e^(−π/(X/R))) / (1 + e^(−π/6,6))).
  - Bawaan studi: tmin 0,1 s; pisah kontak ANSI 3 siklus.
- **Kode temuan:** tidak ada kode baru.
  - SC03/SC04 menyebut tugas mana yang terlampaui.
  - SC07 dipakai per pulau untuk selisih native vs pandapower > 1 %, satu temuan per pulau yang menyebut jumlah bus dan bus terburuk.

## Ketetapan perencana (dicatat di Catatan-Desain oleh Task 7)

1. **Mesin generator pada jaringan ANSI.** Interrupting memakai X"d, sama dengan first-cycle (C37.010, faktor 1,0 untuk generator turbin dan hidro beramortisseur). Tidak ada kolom X'd baru. Model tidak punya motor, jadi kedua jaringan ANSI hanya berbeda pada faktor pengali.
2. **ANSI hanya untuk gangguan 3 fasa.** Dicatat di asumsi. Pemeriksaan tugas ANSI 1 fasa ke tanah adalah pengembangan berikutnya.
3. **MF lokal = MF jauh** (pendekatan konservatif: tanpa kredit peluruhan AC). NACD tetap dihitung dan dilaporkan. Sumber "jauh" = jaringan luar dan inverter; sumber "lokal" = mesin sinkron.
4. **Tugas IEC** tetap Ik" terbesar terhadap `ib`. Ini konservatif (Ib ≤ Ik") dan menjaga status lama. ip dibandingkan dengan `ib_peak` bila diisi. Ib dan Ib asimetris ditampilkan sebagai informasi.
5. **Inverter.** Pada Ib, μ = 1. Pada ANSI, arus k·In ikut dijumlah sebagai besaran, dengan rumus yang sama seperti Ik" IEC. Jaringan luar: μ = 1.

## Review Focus

1. **Pulau yang sumbernya hanya inverter** (tanpa sumber tegangan) pada hitungan semua bus native. Harapan: SC02 caution dengan teks "pulau hanya berisi sumber arus (inverter)", bukan SC05, dan tanpa exception. Tes di Task 3.
2. **R ≈ 0 di titik gangguan** (saluran ekuivalen atau trafo tanpa vkr, sehingga X/R → ∞). Harapan: κ ≤ 2, m = 0 seperti pandapower, MF dan faktor puncak ANSI hingga batasnya, tanpa pembagian dengan nol dan tanpa NaN. Tes di Task 2 dan Task 5.
3. **Bus yang digabung saklar dengan data pemutus berbeda.** Harapan: arus bus wakil, tetapi tugas dinilai dengan rating dan `t_open` bus model itu sendiri. Tes di Task 6.
4. **`t_open` yang kosong, nol, negatif, atau sangat besar** (mis. 5 s). Harapan:
   - kosong atau ≤ 0 memakai bawaan studi dan dicatat;
   - > 0,25 s memakai kurva μ 0,25;
   - f·t ≥ 12,5 memakai fc/f = 0,055;
   - idc mendekati 0 tanpa underflow warning.
   Tes di Task 4.
5. **Bus < 1 kV pada ANSI.** Harapan: memakai MF C37.13, dan c min 0,9 / c maks 1,1 tidak ikut di ANSI (E = 1,0). Tes di Task 5.

---

### Task 1: Kolom data pemutus pada bus

**Files:**
- Modify: `nusagrid/core/model.py`, Excel I/O (bus sheet, ikuti pola kolom `ib`), `nusagrid/ui/right_panel.py` (panel properti bus) dan modul viewmodel/validasi yang memuat `ib`
- Test: `tests/test_model.py` (atau berkas yang menguji `OPTIONAL_KEYS`), `tests/test_excel*.py`, `tests/test_ui_properties*.py` (temukan nama sebenarnya)

**Interfaces:**
- Produces, pada `Bus`:
  - `ib_peak: Optional[float] = None`: rating puncak/making atau closing-latching crest (kA);
  - `t_open: Optional[float] = None`: waktu buka minimum atau pisah kontak (s);
  - `ansi_rating: Optional[str] = None`: "sym" | "total".
  - Ketiganya masuk `OPTIONAL_KEYS`.
- **Excel:** kolom "Rating puncak (kA)", "Waktu buka (s)" dan "Rating ANSI" pada sheet bus, sesudah kolom `ib`.
- **Panel properti bus:** grup "Pemutus" berisi `ib` (yang sudah ada dipindah ke sini) dan tiga kolom baru.
  - Nilai negatif ditolak.
  - "Rating ANSI" berupa pilihan "Simetris" / "Total" / kosong.

- [ ] **Step 1: Tulis tes gagal**
  - `test_model_tanpa_pemutus_baru_kamusnya_tetap`: `init_model()` → `to_dict()` dan `model_hash` sama dengan sebelum perubahan (pola tes tahap 1 untuk kolom netral).
  - `test_pemutus_bertahan_di_excel(tmp_path)`: bus dengan `ib_peak=63.0`, `t_open=0.05`, `ansi_rating="total"` tetap sama setelah simpan dan muat Excel.
  - `test_panel_pemutus_menolak_negatif`: memasukkan −1 di "Waktu buka (s)" tidak mengubah model.
  - `test_ansi_rating_tidak_dikenal_diabaikan`: membaca Excel dengan "Rating ANSI" = "abc" menghasilkan `None` dan sebuah catatan impor, mengikuti pola nilai tak sah yang sudah ada.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan berkas tes model, Excel, dan UI properti; harus lolos.
- [ ] **Step 5:** Commit "Kolom data pemutus pada bus".

### Task 2: Mesin semua bus native (Ik", ip, Ith)

**Files:**
- Create: `nusagrid/engine/sc_native.py`
- Modify: `nusagrid/engine/fault_case.py` (parameter kasus metode C)
- Test: `tests/test_sc_native.py`

**Interfaces:**
- Consumes: `build_fault_case`, `FaultCase`, `VSource`, `ISource` (tahap 1); `fault_native._factors` (pakai ulang LU kasus normal).
- **`build_fault_case(..., method_c: Optional[float] = None)`:**
  - Bila diisi (fc/f), Y1 disusun dengan semua reaktansi seri dan shunt dikali fc/f (susceptansi kapasitif dikali fc/f juga).
  - Resistansi mesin memakai R"Gf fiktif seperti pandapower `ppc_conversion` (GS_P/BS_P): baca `_add_gen_sc_z_kg_ks` dan `kappa._kappa_method_c`, lalu tiru.
  - Hanya Y1 yang berlaku pada kasus metode C.
- **Produces:**
  - `@dataclass class AllBus`:
    - `ikss_pu: dict` (jenis gangguan → (n,) float, Ik" IEC pu seperti `fault_native._ikss_iec`);
    - `ikss1_pu: np.ndarray` (n,) bagian sumber tegangan 3F;
    - `ikss2_pu: np.ndarray` (n,) bagian sumber arus 3F;
    - `z1: np.ndarray` (n,) Z1[k,k] kompleks pu;
    - `rx_c: np.ndarray` (n,) R/X metode C (sudah dikali fc/f);
    - `kappa`, `ip_pu`, `ith_pu`: masing-masing (n,);
    - `i_src: np.ndarray` (n, len(vsources)) kompleks: arus urutan positif tiap sumber tegangan untuk gangguan 3F tanpa Zf di bus k (pu, arah ke jaringan);
    - `shift_inconsistent: bool`.
  - `all_bus(case: FaultCase, case_c: Optional[FaultCase], faults: tuple, tk_s: float, f_hz: float) -> AllBus`:
    - Diagonal Zbus per urutan dihitung lewat `splu.solve` blok kolom identitas (mis. 256 kolom per blok). Simpan hanya diagonal, jangan matriks penuh.
    - Baris Z1 di terminal sumber lewat `solve(..., trans="T")`.
    - Bus mengambang urutan nol: 1F = 0.
    - Bila `case_c` None, κ/ip/Ith tidak dihitung (None).
    - ip = √2·(κ·Ik"1 + Ik"2); Ith = (Ik"1 + Ik"2)·√(m + n), seperti pandapower.

- [ ] **Step 1: Tulis tes gagal** (fixture: `init_model()`, IEEE 14 `tests/data/matpower/case14.m`, IEEE 30, dan `t3_net` dari `test_engine_shortcircuit.py`)
  - `test_sama_dengan_solve_fault_per_bus`: untuk 10 bus acak, `ikss_pu[f][k]` sama dengan `solve_fault(case, f, at=k).ikss_iec_pu` dalam 1e-9 relatif (f ∈ 3ph, 2ph, 1ph).
  - `test_sama_dengan_pandapower` [model contoh 2026/2030 max dan min; IEEE 14; IEEE 30]:
    - Ik" 3F dan 2F dalam 1e-3 relatif terhadap `_pandapower_island`, 1F dalam 1e-2;
    - ip dan Ith dalam 5e-3.
  - `test_kontribusi_sumber_jumlahnya_arus_gangguan`: Σ `i_src[k]` + kontribusi inverter = arus gangguan fasor 3F di bus k, dalam 1e-6.
  - `test_r_nol_tidak_nan` (Review Focus 2): saluran `eq=True` dengan r = 0 dan jaringan luar R/X = 0. Hasil: κ ≤ 2, `ith` hingga, tidak ada `RuntimeWarning` (`pytest.warns` tidak menangkap apa pun; pakai `warnings.simplefilter("error")`).
  - `test_kinerja_2000_bus` (`slow`): pada `spread_2000()`, `all_bus` untuk 3 jenis gangguan dengan ip/Ith tidak lebih dari 1,5× waktu `_pandapower_island` pada pulau yang sama. Ambil median dari 3 kali; cetak keduanya.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan `method_c` dan `all_bus`.
- [ ] **Step 4:** Jalankan `tests/test_sc_native.py tests/test_fault_case.py tests/test_fault_native.py`; harus lolos.
- [ ] **Step 5:** Commit "Mesin hubung singkat semua bus native".

### Task 3: `run_short_circuit` memakai mesin native, pandapower sebagai pembanding

**Files:**
- Modify: `nusagrid/engine/shortcircuit.py`
- Test: `tests/test_engine_shortcircuit.py`

**Interfaces:**
- Consumes: `all_bus` (Task 2).
- **Produces:**
  - `ShortCircuitOptions` mendapat:
    - `cross_check: bool = True`;
    - `standard: str = "iec"` ("iec" | "ansi", dipakai di Task 5 dan 6);
    - `tmin_s: float = 0.1`;
    - `ansi_cycles: float = 3.0`.
  - `run_short_circuit`:
    - Satu `build_fault_case` per pulau (plus kasus metode C bila `ip` atau `ith`), lalu `all_bus`, untuk semua pulau.
    - `_native_island` dan cabang `sc_unsupported` diganti.
    - Tidak lagi memerlukan pandapower. Tanpa pandapower, cek silang dilewati dengan asumsi "Cek silang pandapower dilewati: pandapower tidak terpasang."
  - **Cek silang:**
    - Pada pulau ≤ `fault.CHECK_MAX_BUSES` bus yang dapat dinyatakan di pandapower (`sc_unsupported` kosong), `_pandapower_island` dijalankan.
    - Selisih Ik" > 1 % pada jenis apa pun memberi satu SC07 per pulau: "Ik\" mesin native dan pandapower berselisih lebih dari 1 % di N bus", dengan detail bus terburuk, jenis gangguan, dan kedua nilai.
    - Pulau yang dilewati diringkas dalam satu baris asumsi.
  - **`_meta`:**
    - `engine` = "Mesin native NUSAGRID (jaringan urutan 0/1/2)" + "; cek silang pandapower <versi>" bila dipakai;
    - `method` = "IEC 60909-0, metode sumber tegangan ekuivalen di titik gangguan; κ metode C (fc/f = 0,4)";
    - asumsi "ip dan Ith ... rumus gangguan jauh dari generator" diganti teks yang benar untuk metode C.
  - **SC02 untuk pulau hanya inverter:** tidak ada `VSource`, maka SC02 caution "Pulau hanya berisi sumber arus (inverter): ...". Bukan SC05.

- [ ] **Step 1: Tulis atau ubah tes gagal**
  - `test_hasil_lama_tidak_berubah` (sudah ada, GOLDEN) diubah ke toleransi relatif: Ik" 1e-3, ip dan Ith 5e-3. Tetap memeriksa status "ok". Asumsi tidak lagi menyebut "mesin native" sebagai cadangan.
  - `test_tanpa_pandapower_tetap_jalan(monkeypatch)`: `available()` dipaksa False. Hasil "ok" dengan nilai sama, dan asumsi menyebut cek silang dilewati.
  - `test_selisih_pandapower_sc07(monkeypatch)`: `_pandapower_island` dipalsukan +5 %. Tepat satu SC07 per pulau, menyebut jumlah bus.
  - `test_pulau_inverter_saja_sc02` (Review Focus 1).
  - `test_trafo3_dan_netral_tanpa_cadangan`: model `t3_net` dan YNyn dengan netral memberi ip dan Ith terisi, bukan None.
  - `test_meta_mesin_native`: `meta["engine"]` dimulai "Mesin native NUSAGRID".
  - Sesuaikan `test_fallback_native` (cadangan tidak ada lagi). Hapus tes yang hanya menguji cadangan dan ganti dengan pemeriksaan bahwa pulau `sc_unsupported` dilewati cek silangnya.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan `tests/test_engine_shortcircuit.py tests/test_engine_fault.py tests/test_engine_present_study.py tests/test_engine_export.py tests/test_ui_studies.py`; harus lolos. Tes lain yang menyandi angka hubung singkat semua bus tepat sampai digit terakhir boleh diubah ke toleransi 1e-3 relatif. Daftarkan di laporan.
- [ ] **Step 5:** Commit "Hubung singkat semua bus memakai mesin native, pandapower sebagai pembanding".

### Task 4: IEC Ib, idc, dan Ib asimetris

**Files:**
- Modify: `nusagrid/engine/sc_native.py`, `nusagrid/engine/shortcircuit.py`
- Test: `tests/test_sc_native.py`, `tests/test_engine_shortcircuit.py`

**Interfaces:**
- Consumes: `AllBus.i_src`, `VSource`, kasus metode C dengan fc/f lain (`build_fault_case(method_c=...)`).
- **Produces:**
  - `breaking(case, case_c_by_ratio: dict, ab: AllBus, tmin: np.ndarray, f_hz: float, sn_pu: np.ndarray, sync: np.ndarray) -> tuple[ib_pu, idc_pu, ib_asym_pu]`, masing-masing (n,).
  - **μ:** untuk sumber j, μ dihitung dari x = |i_src[k, j]| / sn_pu[j] dan tmin[k] (konstanta di Global Constraints). μ = 1 untuk sumber yang bukan mesin sinkron (`sync[j]` False).
  - **Ib** = |I"k − Σ_j (|ΔU"Gj| / c_k)·(1 − μ_j)·I"kGj|, dengan ΔU"Gj = I"kGj / y1_j dan I"k fasor 3F di bus k (IEC 60909-0:2016 pers. (75)). Ditambah bagian inverter tanpa reduksi.
  - **idc** = √2·Ik"·e^(−2π·f·tmin·(R/X)), dengan R/X metode C pada fc/f menurut f·tmin. Cache satu kasus metode C per rasio.
  - **Ib asimetris** = √(Ib² + idc²).
  - **q** = 1, karena model tidak punya motor asinkron. Dicatat di asumsi.
- **`SCBusResult`** mendapat field opsional di akhir (bawaan None): `ib_sym_ka`, `idc_ka`, `ib_asym_ka`, `tmin_s`.
  - tmin per bus = `Bus.t_open` bila > 0; kosong atau ≤ 0 memakai `opt.tmin_s`.
  - Asumsi hasil menyebut rumus, tabel fc/f, μ dan bawaan tmin.
  - Bila ada `t_open` ≤ 0, satu baris asumsi: "Waktu buka ≤ 0 diabaikan pada bus ...".

- [ ] **Step 1: Tulis tes gagal**
  - `test_jauh_dari_generator_ib_sama_ik`: jaringan luar + saluran. Ib = Ik" dalam 1e-9.
  - `test_mu_hitung_tangan`: satu mesin sinkron langsung di bus, x = 5, tmin 0,1 → μ = 0,62 + 0,72·e^(−1,6). Ib = Ik"·(1 − (|ΔU|/c)(1 − μ)), dibandingkan dengan hitungan tangan dalam 1e-6.
  - `test_interpolasi_mu`: tmin 0,075 memberi μ di tengah kurva 0,05 dan 0,10 (linear) dalam 1e-12.
  - `test_idc_rumus`: jaringan luar R/X = 0,1, saluran tanpa R (f·t = 5 → fc/f = 0,055). idc sama dengan √2·Ik"·exp(−2π·50·0,1·rx) dengan rx dari Z1 metode C, dalam 1e-6.
  - `test_t_open_aneh` (Review Focus 4): t_open = −1 → memakai 0,1 dan muncul asumsi; t_open = 5 → μ kurva 0,25 dan idc ≈ 0 tanpa warning.
  - `test_kolom_baru_kosong_pada_hasil_lama`: model contoh tanpa `t_open`; `tmin_s` = 0,1 di semua bus dan Ib ≤ Ik".
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan `tests/test_sc_native.py tests/test_engine_shortcircuit.py`; harus lolos.
- [ ] **Step 5:** Commit "Arus pemutusan Ib, komponen DC, dan Ib asimetris IEC 60909".

### Task 5: Hasil ANSI/IEEE C37 (pendekatan)

**Files:**
- Create: `nusagrid/engine/sc_ansi.py`
- Modify: `nusagrid/engine/fault_case.py` (parameter jaringan ANSI), `nusagrid/engine/shortcircuit.py`
- Test: `tests/test_sc_ansi.py`, `tests/test_engine_shortcircuit.py`

**Interfaces:**
- **`build_fault_case(..., ansi: Optional[str] = None)`:**
  - "x" = hanya reaktansi (R = 0), "r" = hanya resistansi (X = 0);
  - tanpa faktor c (`case.c` = 1,0) dan tanpa KT/KS;
  - kasus selalu maksimum;
  - hanya Y1 yang berlaku.
- **Produces:**
  - `@dataclass class AnsiBus`:
    - `x_ohm`, `r_ohm`, `xr: float` (inf bila R = 0), `i_sym_ka` (E/X);
    - `i_fc_asym_ka` (τ = 0,5), `i_peak_ka`;
    - `cycles`, `mf`, `i_int_ka` (MF·E/X, atau MF C37.13 pada first-cycle untuk ≤ 1 kV);
    - `nacd: float`;
    - `lv: bool`;
    - `rating: str` ("sym" | "total").
  - `ansi_all_bus(case_x, case_r, kv, cycles: np.ndarray, rating: list, remote: np.ndarray) -> list[AnsiBus]`. Arus inverter dijumlah sebagai besaran seperti `_ikss_iec` pada jaringan X.
  - NACD = Σ |arus sumber jauh| / Σ |arus semua sumber| (jauh = jaringan luar dan inverter; Ketetapan 3).
  - **Siklus pisah kontak** = `Bus.t_open`·f bila > 0, bila tidak `opt.ansi_cycles`.
  - **Rating:** `Bus.ansi_rating` atau "sym".
  - `SCBusResult.ansi: Optional[AnsiBus] = None`, diisi bila `opt.standard == "ansi"`.
  - **Asumsi hasil ANSI:**
    - "Hasil ANSI: pendekatan rumus tertutup, bukan tabel C37.010/C37.13";
    - E = 1,0 pu;
    - tanpa motor;
    - hanya 3 fasa;
    - MF lokal = MF jauh;
    - rumus MF dan X/R uji 17 dan 6,6, dengan acuan.

- [ ] **Step 1: Tulis tes gagal**
  - `test_jaringan_x_dan_r_terpisah_hitung_tangan`: jaringan luar (X/R tertentu) dan saluran. X dan R di bus ujung sama dengan jumlah X dan jumlah R tangan, dalam 1e-9.
  - `test_faktor_hitung_tangan`:
    - X/R = 15, siklus 3: MF sym = √(1 + 2e^(−4π·3/15)) / √(1 + 2e^(−4π·3/17)) dibulatkan ke bawah ke 1 bila < 1;
    - MF total sesuai rumus;
    - puncak = √2·Isym·(1,02 + 0,98e^(−3/15)).
  - `test_tegangan_rendah_c37_13` (Review Focus 5): bus 0,4 kV memakai MF (1 + e^(−π/(X/R))) / (1 + e^(−π/6,6)), dan `lv=True`.
  - `test_xr_tak_hingga` (Review Focus 2): R = 0 menghasilkan `xr == inf`, MF hingga, dan tanpa warning.
  - `test_konsisten_dengan_iec_jauh_dari_generator`: jaringan luar saja dan pemutus "sym". `i_sym_ka`·1,1 berada dalam 1 % dari Ik" IEC maks (selisih faktor c dan E/X vs E/Z), dengan X/R ≥ 10.
  - `test_nacd`: satu jaringan luar dan satu mesin sinkron memberi NACD = |I jaringan luar| / (|I luar| + |I mesin|) dalam 1e-9.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan `tests/test_sc_ansi.py tests/test_engine_shortcircuit.py tests/test_fault_case.py`; harus lolos.
- [ ] **Step 5:** Commit "Hasil hubung singkat ANSI/IEEE C37 dengan rumus pendekatan".

### Task 6: Pemeriksaan tugas pemutus per standar

**Files:**
- Modify: `nusagrid/engine/shortcircuit.py`
- Test: `tests/test_engine_shortcircuit.py`

**Interfaces:**
- **Produces:** `SCBusResult.duties: dict = field(default_factory=dict)`, berisi nama tugas → persen.
  - **IEC:**
    - "pemutusan" = Ik" terbesar / `ib`;
    - "puncak" = ip / `ib_peak`.
  - **ANSI > 1 kV:**
    - "interrupting" = `i_int_ka` / `ib`;
    - "first-cycle" = `i_peak_ka` / `ib_peak`.
  - **ANSI ≤ 1 kV:** "first-cycle" = `i_int_ka` / `ib`.
  - Tugas tanpa rating tidak masuk.
  - `duty_pct` = persen terbesar. `status` mengikuti ambang yang ada (`_bus_status` dengan `caution_ratio`).
  - **SC03/SC04:**
    - judul "Bus X: tugas <nama> <persen> % dari rating";
    - detail menyebut arus, rating, standar dan kasus;
    - satu temuan per bus untuk tugas terburuk;
    - tugas lain yang juga melampaui ambang disebut di detail.
  - Bus yang digabung saklar memakai arus bus wakil dengan rating dan `t_open` busnya sendiri.

- [ ] **Step 1: Tulis tes gagal**
  - `test_status_lama_sama`: model contoh tanpa kolom pemutus baru. Status, `duty_pct`, dan SC03/SC04 yang ada (kode, bus, persen dibulatkan) sama dengan sebelum perubahan. Bandingkan dengan nilai yang dihitung dulu dari HEAD sebelum tugas ini.
  - `test_tugas_puncak_iec`: `ib_peak` kecil memberi SC03 dengan judul memuat "tugas puncak".
  - `test_tugas_ansi_interrupting_dan_first_cycle`: `standard="ansi"`, `ib` dan `ib_peak` diisi, lalu kedua tugas ada di `duties`.
  - `test_bus_digabung_saklar_rating_sendiri` (Review Focus 3): dua bus digabung saklar tertutup dengan `ib` berbeda. Arus sama, `duty_pct` berbeda sesuai rating masing-masing.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan `tests/test_engine_shortcircuit.py`; harus lolos.
- [ ] **Step 5:** Commit "Pemeriksaan tugas pemutus IEC dan ANSI".

### Task 7: Tampilan, ekspor, pilihan Standar, dokumentasi

**Files:**
- Modify: `nusagrid/engine/present_study.py`, `nusagrid/engine/export_study.py`, `nusagrid/ui/state.py`, `nusagrid/ui/right_panel.py`, `README.md`, `docs/Catatan-Desain.md`
- Test: `tests/test_engine_present_study.py`, `tests/test_engine_export.py`, `tests/test_ui_studies.py`

**Interfaces:**
- Consumes: Task 3–6.
- **Produces:**
  - **`UiState`:** `sc_standard: str = "iec"`, `set_sc_standard(std)`. Staleness hasil semua bus ikut membandingkan standar (pola `sc_is_current`).
  - **`ShortCircuitPage`, mode "Semua bus":** baris chip "IEC" | "ANSI" di bawah chip mode.
  - **`sc_table(res)`:**
    - IEC: kolom Ik" 3F/2F/1F, ip, Ib;
    - ANSI: Isym, X/R, Ipuncak, I interrupting (MF·E/X).
    - Muat 380 px.
    - Tooltip baris memuat semua nilai (idc, Ib asimetris, tmin, NACD, MF, siklus).
  - **Kartu ANSI:** "Isym terbesar", "X/R pada bus itu", "Tugas terburuk".
  - **`ScOverlay`:** label bus mengikuti standar (IEC Ik" terbesar; ANSI I interrupting).
  - **Ekspor semua bus:**
    - sheet IEC mendapat kolom Ib, idc, Ib asimetris, tmin, rating puncak dan tugas;
    - mode ANSI menulis sheet "ANSI" dengan semua field `AnsiBus` dan tugas;
    - asumsi dan dasar perhitungan ikut.
  - **Penyusunan ulang `ShortCircuitPage`** (minor tertunda dari tahap 1): isian titik gangguan dipindah ke widget sendiri `FaultPointBox`, tanpa perubahan perilaku.
  - **Dokumen:**
    - README: Standar, Ib/idc, ANSI, kolom pemutus, tugas.
    - Catatan-Desain: bagian baru "20. Hubung singkat lengkap (proyek 3, tahap 2)" berisi:
      - mesin semua bus native;
      - metode C;
      - selisih dengan hasil lama, dengan angka dari Task 3;
      - Ib/μ/idc;
      - ANSI beserta Ketetapan perencana 1–5 dan acuan rumusnya;
      - pemeriksaan tugas;
      - keterbatasan.
    - Perbarui §19 bila menyebut cadangan native atau pandapower sebagai mesin semua bus.

- [ ] **Step 1: Tulis tes gagal**
  - `test_chip_standar_ansi_alur`: pilih "ANSI" dan hitung. Tabel memuat kolom "X/R", hasil segar, dan mengganti standar membuat hasil usang.
  - `test_tabel_ansi_muat_380`: pola tes lebar tahap 1.
  - `test_ekspor_ansi(tmp_path)`: sheet "ANSI" ada, dan baris bus contoh memuat MF dan siklus.
  - `test_ekspor_iec_kolom_ib(tmp_path)`: kolom "Ib (kA)" dan "idc (kA)" ada dan terisi.
  - `test_overlay_label_ansi`: label bus pada mode ANSI berisi I interrupting.
- [ ] **Step 2:** Jalankan; harus gagal.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan `tests/test_engine_present_study.py tests/test_engine_export.py tests/test_ui_studies.py tests/test_ui_result_export.py tests/test_ui.py`; harus lolos.
- [ ] **Step 5:** Commit "Pilihan Standar IEC | ANSI, tampilan dan ekspor Ib dan ANSI, dokumentasi".

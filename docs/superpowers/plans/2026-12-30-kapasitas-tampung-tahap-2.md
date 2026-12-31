# Kapasitas Tampung Tahap 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Melengkapi studi kapasitas tampung dengan empat hal:
- warna MW di skema dan peta;
- kriteria hubung singkat (opsional);
- "Periksa setahun" untuk satu bus;
- "Tambahkan ke model" dengan satu klik.

**Architecture:**
- Kriteria hubung singkat dihitung dalam bentuk tertutup per bus. Rumusnya memakai superposisi IEC 60909 yang sama dengan `sc_native.all_bus`: inverter tambahan diperlakukan sebagai sumber arus k × In. Hasilnya menjadi batas atas pencarian aliran daya.
- Warna kanvas memakai antarmuka overlay yang sudah ada (`bus`, `site`, `branch`, `bus_status`, `branch_status`). Kelas MW dipetakan ke tiga nada status yang ada, dan legenda MW tampil di halaman.
- "Periksa setahun" menjalankan `run_time_series` 8.760 jam pada salinan model yang diberi elemen tambahan. Elemen itu dibuat oleh fungsi yang sama dengan yang dipakai "Tambahkan ke model", sehingga keduanya konsisten.

**Tech Stack:** Python 3.13, PySide6 6.12, numpy/scipy, pandapower 3.5.6 (tanpa dependensi baru).

**Spec:** `docs/superpowers/specs/2026-12-28-kapasitas-tampung-design.md`. Bagian yang relevan: §2 tahap 2, §8 (rincian tahap 2 ditetapkan di rencana ini), serta §4, §5, §9, dan §12, yang tetap berlaku.

## Keputusan perancang untuk tahap 2 (§8 menyerahkan rinciannya ke rencana ini)

1. **Warna MW.** Bus dihitung masuk ke salah satu dari tiga kelas, menurut jenis yang ditampilkan (PLTS atau beban):
   - "kecil" < A, nada `alarm`;
   - A ≤ "sedang" < B, nada `caution`;
   - "besar" ≥ B, nada `ok`.

   A dan B adalah kuantil 1/3 dan 2/3 hasil `ok` pada jenis itu, dibulatkan ke 2 angka bermakna. Status `zero` = kelas kecil, `upper` = kelas besar. Bus dilewati dan bus tanpa hasil tidak mendapat label (None). Label bus berbunyi "12,3 MW" (teks dan ringkas sama). Tooltip memuat jenis, MW, kriteria, elemen pembatas, jam, dan nilai. Cabang tidak mendapat label (`branch` → None, `branch_status` → None). Bila A == B (semua hasil sama), hanya ada satu kelas "besar".
2. **Kriteria hubung singkat** (opsi `sc`, bawaan mati; hanya untuk PLTS):
   - **Arus inverter tambahan:** sumber arus k × In di bus tambahan, dengan In = P / (√3 × kV bus) dan k = `Typicals().inverter_k`.
   - **Batas per bus k di pulau:**
     - Ik"₃(k) ≤ (1 + `sc_rise_pct`/100) × Ik"₃,dasar(k), dengan bawaan `sc_rise_pct` = 10;
     - Ik"₃(k) ≤ `Bus.ib` bila `ib` terisi.
   - **Kasus dasar:** `run_short_circuit` dengan kasus max, standar IEC, gangguan 3 fasa, tanpa cek silang.
   - **Sudah melanggar:** bus yang di kasus dasar sudah melebihi `ib` dinilai dengan aturan "tidak memburuk lebih dari 1 %". Bus itu muncul di HC02.
   - **Hasil P_sc:** P terbesar yang memenuhi semua batas. Untuk tiap bus k, Ik"₃ sebagai fungsi P = |a_k + b_k·P| / |z_kk| + Ik"₁(k), mengikuti rumus `all_bus` untuk 3 fasa. Batas itu diselesaikan sebagai persamaan kuadrat dalam P, lalu diambil yang terkecil atas semua k.
   - **Pencarian:** P_sc menjadi batas atas pencarian aliran daya (min dengan `p_upper`).
   - **Bila P_sc yang membatasi:** hasil `KindResult(mw=P_sc, status="ok", crit="sc", element=<id bus k>, value=<Ik" kA di k>, row=-1, hour_label="—")`.
   - **HC06 (caution):** bila hubung singkat pulau tidak dapat dihitung (misalnya status `blocked`, atau bus tanpa hasil SC), kriteria itu dilewati untuk bus pulau tersebut dan disebut di HC06 "Kriteria hubung singkat tidak dinilai". Tidak boleh diam-diam optimis (§4).
3. **"Periksa setahun"** dijalankan untuk satu bus dan satu jenis, dengan MW = hasil studi atau isian pengguna.
   - **Cara hitung:** dua `run_time_series` 8.760 jam, satu tanpa dan satu dengan tambahan, dengan opsi deret waktu bawaan (pembatasan produksi aktif) dan opsi aliran daya dari opsi studi. Hitungan tanpa tambahan memakai ulang hasil deret waktu yang masih berlaku bila diberikan.
   - **Jam melanggar:** jam `ok` yang punya bus (seluruh jaringan) di luar [v_min, v_max] atau cabang dengan pembebanan > batas termal, ditambah jam yang tidak `ok`. Batas yang dipakai sama dengan studi (`_limits`).
   - **Hasil:**
     - jam melanggar dengan dan tanpa tambahan, serta jam baru (melanggar dengan tambahan, tidak melanggar tanpa tambahan);
     - jumlah per kriteria: tegangan tinggi, tegangan rendah, termal, tidak konvergen;
     - elemen yang paling sering melanggar;
     - untuk PLTS: energi tersedia, energi dibatasi (MWh), dan persentase dibatasi.
4. **"Tambahkan ke model"** adalah satu suntingan yang bisa di-undo.
   - **PLTS:** Gen `tp="solar"`, `mw` = hasil, `cod` = varian aktif, `ret` = `cod` + 30. Bila `pf_pv` ≠ 1: `q_mode="pf"`, `pf_g=pf_pv`.
   - **Beban:** Load `mw` = hasil, `pf` = |pf_load|, `q` = Q bertanda dari faktor daya yang sama dengan `_added` (positif = induktif).
   - **Nama:** "PLTS tampung <bus>" atau "Beban tampung <bus>".
   - **Teks riwayat:** "Tambahkan PLTS 12,3 MW pada <bus> (kapasitas tampung)".

## Global Constraints

- Python 3.13, PySide6 6.12, numpy/scipy, pandapower 3.5.6. Tidak ada dependensi baru.
- Tes tanpa internet dan tanpa registry. Kunci API tidak pernah masuk berkas, log, atau pesan.
- Panel kanan 380 px. Teks antarmuka bahasa Indonesia, angka `fmt.fm` (koma desimal).
- Opsi studi disimpan di state UI, bukan di model. Satu-satunya perubahan model adalah "Tambahkan ke model", sebagai suntingan biasa.
- Kode temuan baru berawalan `HC`. Kode baru tahap ini: HC06.
- Tes kinerja hanya saat listrik PLN (`NUSAGRID_PERF=1`). Periksa `powershell -c "(Get-CimInstance Win32_Battery).BatteryStatus"` dengan hasil 2.
- Aliran daya biasa dan deret waktu tidak boleh melambat atau berubah hasil. Uji sidik yang ada tetap lolos tanpa diubah.
- Antarmuka tidak macet lebih dari ~200 ms selama hitungan apa pun.
- Pesan komit diakhiri `Co-Authored-By: <model> <noreply@anthropic.com>`.
- Perintah uji: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest <berkas> -q -p no:cacheprovider -W error::RuntimeWarning`.

## Review Focus

1. **Pulau yang hubung singkatnya gagal dihitung** (trafo tiga belitan tak lengkap, data SC salah). Kriteria SC dilewati untuk pulau itu dengan HC06, sedangkan aliran daya tetap membatasi. Diuji di Task 1 `test_sc_pulau_gagal_hc06`.
2. **Bus yang Ik"-nya di kasus dasar sudah melebihi `ib`.** Hasil bus lain tidak 0, dan HC02 menyebut bus itu. Diuji di Task 1 `test_sc_sudah_melebihi_rating`.
3. **"Tambahkan ke model" lalu undo.** Model kembali identik (sidik sama), dan hasil studi kembali "fresh" setelah undo. Diuji di Task 3 `test_tambah_lalu_undo`.
4. **Semua hasil sama atau hanya satu bus dihitung.** Legenda dan warna tidak galat, dan hanya satu kelas yang tampil. Diuji di Task 2 `test_overlay_satu_kelas`.
5. **Batal "Periksa setahun" di tengah, atau model disunting saat berjalan.** Fungsi mengembalikan None, antarmuka siap lagi, dan hasil periksa yang usang tidak ditampilkan sebagai berlaku. Diuji di Task 5 `test_periksa_setahun_batal` dan `test_periksa_setahun_usang`.

---

### Task 1: Kriteria hubung singkat

**Files:**
- Create: `nusagrid/engine/hosting_sc.py`
- Modify: `nusagrid/engine/hosting.py` (opsi, integrasi, HC06, asumsi, `CRIT_TEXT["sc"]`), `nusagrid/engine/export_study.py` (teks kriteria "sc" dan satuan kA pada kolom Nilai)
- Test: `tests/test_hosting_sc.py`

**Interfaces:**
- Consumes: `run_short_circuit`, `ShortCircuitOptions` (engine/shortcircuit.py); `build_fault_case`, `reduce`, dan faktor `sc_native` (`_factors` atau padanan publik yang ditambahkan bila perlu); `HostingOptions`, `KindResult`, `run_hosting_capacity`.
- Produces:
  - `HostingOptions.sc: bool = False` dan `HostingOptions.sc_rise_pct: float = 10.0`.
  - `CRIT_TEXT["sc"] = "Arus hubung singkat"`, dan "sc" ditambahkan di akhir `ORDER`.
  - `RULES["HC06"] = ("caution", "Kriteria hubung singkat tidak dinilai")`.
  - Di `engine/hosting_sc.py`:
    - `ScBase`: dataclass per pulau, berisi indeks bus, Ik"₃ dasar (kA), batas (kA), dan data kolom Z yang diperlukan;
    - `sc_base(net, year, opt) -> tuple[dict, list]`, yang memetakan id bus model ke `ScBase`, dan daftar Issue (HC06, HC02 untuk SC);
    - `sc_limit(base: ScBase, bus_id: str, opt) -> tuple[float, str, float]`, yang mengembalikan (P_sc MW, id bus pembatas, Ik" kA pada P_sc); `math.inf` bila tidak ada batas.

- [ ] **Step 1: Write the failing tests:**
  - `test_sc_cocok_dengan_hubung_singkat`: model contoh, bus PV mana pun dengan `sc=True`, lalu ambil `(p, k, ik) = sc_limit(...)`. Salin model dan tambahkan Gen solar `mw=p` di bus itu. `run_short_circuit` (max, IEC, 3ph) memberi Ik" di bus k = `ik` dalam 0,5 %, dan dengan `mw=1,02·p` batasnya terlampaui.
  - `test_sc_membatasi_hasil`: model kecil dengan `ib` rendah di satu bus. `run_hosting_capacity(..., HostingOptions(sc=True))` memberi `crit == "sc"`, `element` = bus itu, `status == "ok"`, dan `mw` ≤ hasil dengan `sc=False`.
  - `test_sc_mati_tidak_berubah`: `sc=False` memberi hasil identik dengan sebelum tugas ini (bandingkan dengan `sc` yang tidak diset).
  - `test_sc_sudah_melebihi_rating`: satu bus dengan Ik" dasar > `ib`. Bus lain punya hasil > 0, ada HC02 yang menyebut bus itu, dan bus itu boleh naik ≤ 1 %.
  - `test_sc_pulau_gagal_hc06`: pulau dengan data SC yang tidak dapat dihitung. Ada HC06, dan hasil bus di pulau itu tetap dari kriteria aliran daya.
  - `test_sc_hanya_pv`: dengan `kinds=("load",)` dan `sc=True`, kriteria itu tidak dipakai dan tidak ada HC06.
- [ ] **Step 2: Jalankan.** Expected: FAIL (`hosting_sc` belum ada).
- [ ] **Step 3: Implementasikan.** Rumus 3 fasa harus sama dengan `all_bus`. Inverter lama ikut sebagai a_k, dan inverter baru sebagai b_k·P, dengan sudut dan pembagi |u| yang sama. Bila pulau memakai inverter grid code, kriteria dilewati dengan HC06 (alasan: "inverter grid code"). `sc_base` dihitung sekali per studi di `_setup`. Di `search`, P_sc dipakai sebagai `p_max` per bus. Bila hasil pencarian = P_sc, crit menjadi "sc". Kolom "Nilai" di ekspor bersatuan kA untuk kriteria "sc".
- [ ] **Step 4:** Jalankan `tests/test_hosting_sc.py`, `tests/test_hosting.py -k "not ieee"`, dan `tests/test_hosting_export.py`. Expected: PASS.
- [ ] **Step 5: Komit** `Kapasitas tampung: kriteria hubung singkat`

### Task 2: Warna MW di skema dan peta

**Files:**
- Modify: `nusagrid/engine/present_study.py` (`HcOverlay`), `nusagrid/ui/state.py` (`canvas_view` untuk "hc", `hc_view`), `nusagrid/ui/hc_page.py` (pilihan tampilan dan legenda)
- Test: `tests/test_hc_overlay.py`, `tests/test_ui_hc.py`

**Interfaces:**
- Consumes: `HostingResult`, `element_text`, `CRIT_TEXT`; antarmuka overlay (`bus`, `site`, `branch`, `bus_status`, `branch_status`); `Tag`.
- Produces:
  - `HcOverlay(result, kind)` dengan `kind` "pv" atau "load". Atributnya `bins: tuple[float, float]` (A, B), dan ada metode `legend() -> list[tuple[str, str]]` yang mengembalikan pasangan (nada, teks), misalnya `("al", "< 5,0 MW")`.
  - `UiState.hc_view: str` (bawaan "pv"; menjadi "load" bila hanya beban yang dihitung) dan `UiState.set_hc_view(kind)`, yang memancarkan "study".
  - `canvas_view()` untuk "hc" mengembalikan `HcOverlay` bila hasil "fresh", selain itu None.

- [ ] **Step 1: Write the failing tests:**
  - `test_overlay_kelas`: hasil buatan dengan MW 1, 2, …, 9. `bus_status` memberi alarm untuk 1–3, caution untuk 4–6, dan ok untuk 7–9. `bins` dibulatkan ke 2 angka bermakna. `bus(id).text == "1 MW"` dengan format `fm`.
  - `test_overlay_zero_upper_skip`: zero memberi alarm, upper memberi ok, dan bus dilewati memberi None pada `bus` dan `bus_status`.
  - `test_overlay_satu_kelas`: semua MW sama memberi semua bus ok, dan `legend()` hanya punya satu entri.
  - `test_overlay_tanpa_cabang`: `branch` dan `branch_status` memberi None.
  - `test_hc_kanvas_berwarna` (UI): jalankan studi pada model contoh, pilih studi "hc". `state.canvas_view()` adalah `HcOverlay`, dan setelah suntingan menjadi None.
  - `test_hc_pilihan_tampilan`: `set_hc_view("load")` mengganti `kind` overlay, dan legenda di halaman berubah.
- [ ] **Step 2: Jalankan.** Expected: FAIL.
- [ ] **Step 3: Implementasikan** dengan pola `UbOverlay`. Bagian "hc" dari state ("hc" state part dari tahap 1) yang memperbarui kanvas hanya dipakai bila overlay berubah, yaitu saat hasil baru, tampilan, atau keterkinian berubah. Ini menjaga ≤ 200 ms. Pilihan tampilan (chip PLTS/Beban) dan legenda ada di bagian hasil halaman, muat dalam 380 px.
- [ ] **Step 4:** Jalankan `tests/test_hc_overlay.py` dan `tests/test_ui_hc.py`. Expected: PASS.
- [ ] **Step 5: Komit** `Kapasitas tampung: warna MW di skema dan peta`

### Task 3: Tambahkan ke model

**Files:**
- Create: `nusagrid/core/additions.py`
- Modify: `nusagrid/core/document.py` (`add_hosting`), `nusagrid/ui/hc_page.py` (tombol pada baris terpilih)
- Test: `tests/test_additions.py`, `tests/test_ui_hc.py`

**Interfaces:**
- Consumes: `Gen`, `Load`, `next_id`; `pf_q` (fungsi faktor daya yang dipakai `_added` di hosting.py).
- Produces:
  - `hosting_element(net, year: int, bus_id: str, kind: str, mw: float, pf: float) -> Gen | Load`, yang membuat elemen sesuai Keputusan 4 tanpa menambahkannya ke model.
  - `Document.add_hosting(bus_id: str, kind: str, mw: float, pf: float) -> tuple[str, str]`, yang mengembalikan (jenis, id). Ini satu commit dengan teks riwayat menurut Keputusan 4, dan elemen baru menjadi terpilih.
  - `HostingPage`: tombol "Tambahkan ke model" yang aktif bila satu baris terpilih, hasilnya "fresh", dan MW > 0.

- [ ] **Step 1: Write the failing tests:**
  - `test_elemen_pv`: pf 1 memberi Gen solar tanpa `q_mode`. pf 0,95 memberi `q_mode == "pf"` dan `pf_g == 0.95`. `cod` = year dan `ret` = year + 30.
  - `test_elemen_beban_q`: Load `q` sama dengan Q yang dipakai mesin kapasitas tampung untuk pf 0,95, dan untuk pf −0,95 tandanya terbalik.
  - `test_tambah_konsisten_aliran_daya`: mode level, model contoh. Tambahkan PLTS sebesar hasil dengan `hosting_element`, lalu jalankan `run_power_flow(engine="native")` pada level itu. Tidak ada pelanggaran pada kriteria studi. Dengan hasil + 2 × resolusi ada pelanggaran (§9).
  - `test_tambah_lalu_undo` (UI): `add_hosting`, lalu hasil "stale". Undo membuat sidik model sama dengan sebelumnya, dan `hc_status() == "fresh"`.
  - `test_tombol_tambah`: tombol mati tanpa baris terpilih, dan aktif pada baris dengan MW > 0.
- [ ] **Step 2: Jalankan.** Expected: FAIL.
- [ ] **Step 3: Implementasikan.** `core/additions.py` tidak mengimpor `engine` (core tidak bergantung ke engine). `pf_q` dipindah atau disalin ke `core` hanya bila perlu, dan hosting.py tetap memakai fungsi yang sama.
- [ ] **Step 4:** Jalankan berkas uji di atas dan `tests/test_document*.py`. Expected: PASS.
- [ ] **Step 5: Komit** `Kapasitas tampung: tambahkan ke model`

### Task 4: Mesin "Periksa setahun"

**Files:**
- Create: `nusagrid/engine/hosting_year.py`
- Test: `tests/test_hosting_year.py`

**Interfaces:**
- Consumes: `hosting_element` (Task 3); `run_time_series`, `TimeSeriesOptions`, `TimeSeriesResult`, `ts_is_current`; `HostingOptions`, `_limits`.
- Produces:
  - `YearCheck`, sebuah dataclass dengan field:
    - `bus`, `kind`, `mw`, `year`, `hours`;
    - `viol_base`, `viol_with`, `viol_new` (int);
    - `by_crit: dict` ("v_high", "v_low", "thermal", "fail") untuk hasil dengan tambahan;
    - `worst: Optional[tuple]` (kunci elemen, jumlah jam);
    - `avail_mwh`, `curt_mwh`, `curt_pct` (None untuk beban);
    - `model_hash`, `options` (asdict HostingOptions);
    - `issues: list`.
  - `check_year(net, year: int, bus_id: str, kind: str, mw: float, opt: HostingOptions, base: Optional[TimeSeriesResult] = None, progress=None, cancel=None) -> Optional[YearCheck]`. Mengembalikan None bila dibatalkan. `base` dipakai hanya bila `ts_is_current(base, net, year, 0, 8760, ...)`. Progres dilaporkan sebagai (jam selesai, jam total) atas kedua hitungan.
  - `year_check_is_current(chk, net, year, opt) -> bool`.

- [ ] **Step 1: Write the failing tests:**
  - `test_periksa_jumlah_jam`: model contoh, `mw` = hasil studi. `0 ≤ viol_new ≤ viol_with ≤ 8760`, `hours == 8760`, dan `viol_with ≥ viol_base − viol_new` (jam lama boleh hilang karena pembatasan).
  - `test_periksa_pembatasan`: PLTS besar di bus beban rendah memberi `curt_mwh > 0`, dan `0 < curt_pct ≤ 100`. `avail_mwh` = jumlah (P sesudah pembatasan + pembatasan) kolom pembangkit baru.
  - `test_periksa_beban_tanpa_energi`: untuk `kind="load"`, `curt_mwh is None`.
  - `test_periksa_pakai_ulang_dasar`: `base` yang berlaku membuat `run_time_series` dipanggil satu kali (hitung lewat monkeypatch). `base` usang membuat panggilan dua kali.
  - `test_periksa_batal`: `cancel` yang diset di tengah membuat fungsi mengembalikan None.
  - `test_model_tidak_berubah`: sidik model sama sebelum dan sesudah.
- [ ] **Step 2: Jalankan.** Expected: FAIL.
- [ ] **Step 3: Implementasikan.** Salin model dengan `net.clone()`, lalu tambahkan elemen dari `hosting_element`. Pakai `TimeSeriesOptions(start=0, hours=8760, pf=opt.pf, curtail=True)`. Jam melanggar dihitung menurut Keputusan 3, dengan larik vektor (`res.vm`, `res.loading`, `res.ok`), tanpa loop Python per jam.
- [ ] **Step 4:** Jalankan `tests/test_hosting_year.py`. Expected: PASS.
- [ ] **Step 5: Komit** `Kapasitas tampung: mesin periksa setahun`

### Task 5: "Periksa setahun" di halaman

**Files:**
- Modify: `nusagrid/ui/state.py` (`_HcYearWorker`, `run_year_check`, `cancel_year_check`, dan shutdown ikut `shutdown_hosting_capacity`), `nusagrid/ui/hc_page.py`
- Test: `tests/test_ui_hc.py`

**Interfaces:**
- Consumes: `check_year`, `year_check_is_current`, dan `YearCheck` (Task 4); pola `_HcWorker` dan `ProgressBar`.
- Produces:
  - `UiState.year_check: Optional[YearCheck]`.
  - `UiState.run_year_check(bus_id, kind, mw)`, yang meneruskan `ts_result` sebagai `base` bila masih berlaku.
  - `UiState.cancel_year_check()`.
  - `UiState.year_check_status() -> str` ("none" | "running" | "fresh" | "stale").
  - Di halaman: tombol "Periksa setahun" untuk baris terpilih, isian MW (bawaan = hasil), progres "jam n dari N" dengan tombol Batal, dan ringkasan hasil:
    - jam melanggar dengan dan tanpa tambahan, dan jam baru;
    - per kriteria;
    - elemen tersering (`element_text`);
    - untuk PLTS: energi dibatasi "x MWh (y %)".

- [ ] **Step 1: Write the failing tests:**
  - `test_periksa_setahun_jalan`: model contoh, pilih baris, Periksa, lalu `waitUntil` selesai. Ringkasan tampil dan status "fresh".
  - `test_periksa_setahun_batal`: Batal membuat status kembali "none", utas berhenti, dan hasil None.
  - `test_periksa_setahun_usang`: suntingan setelah selesai membuat status "stale" dan ringkasan ditandai usang.
  - `test_periksa_tidak_memblok`: selama berjalan, jeda event loop terbesar ≤ 200 ms (pola `test_hc_tidak_memblok`).
  - `test_periksa_isian_mw`: isian 0 atau negatif menolak menjalankan dengan pesan, dan isian yang sah dipakai.
- [ ] **Step 2: Jalankan.** Expected: FAIL.
- [ ] **Step 3: Implementasikan** dengan pola `_HcWorker`. Saat studi kapasitas tampung dijalankan ulang, periksa setahun yang sedang berjalan dibatalkan, dan sebaliknya. Halaman tetap muat 380 px; letakkan ringkasan dalam bagian lipat "Periksa setahun".
- [ ] **Step 4:** Jalankan `tests/test_ui_hc.py` dan `tests/test_ui_studies.py`. Expected: PASS.
- [ ] **Step 5: Komit** `Kapasitas tampung: periksa setahun di halaman`

### Task 6: Dokumen dan kinerja

**Files:**
- Modify: `docs/Catatan-Desain.md` (§26 menjadi "tahap 1–2", dengan subbab baru untuk keempat fitur dan HC06), `README.md`, `tests/test_perf_pf.py`
- Test: `tests/test_perf_pf.py::test_kinerja_kapasitas_tampung_tahap2` (`@pytest.mark.slow`, perlu `NUSAGRID_PERF`)

- [ ] **Step 1: Uji kinerja:**
  - model contoh dengan `sc=True`, semua bus, PLTS: ≤ 1,2 × waktu tanpa `sc` ditambah 0,5 s;
  - `check_year` pada model contoh: ≤ 2,2 × satu `run_time_series` 8.760 jam model yang sama;
  - overlay `spread_2000` semua bus (bangun dan `bus_status` untuk semua bus): ≤ 50 ms.

  Cetak semua angka sebelum assert.
- [ ] **Step 2: Dokumen:**
  - rumus kriteria SC dan aturan sudah melanggar;
  - kelas warna dan legenda;
  - definisi jam melanggar dan jam baru;
  - elemen yang dibuat "Tambahkan ke model";
  - HC06;
  - keterbatasan: SC hanya IEC dan 3 fasa, inverter grid code dilewati, periksa setahun menghitung seluruh jaringan, dan hasil periksa setahun tidak diekspor.

  Angka kinerja diisi pengendali.
- [ ] **Step 3:** Jalankan `tests -k "doc or readme"`. Expected: PASS.
- [ ] **Step 4: Komit** `Catatan desain §26 dan README: kapasitas tampung tahap 2`

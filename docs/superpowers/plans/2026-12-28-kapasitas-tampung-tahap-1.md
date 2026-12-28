# Kapasitas Tampung Tahap 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Studi "Kapasitas tampung": untuk setiap bus terpilih, MW PLTS dan MW beban terbesar yang bisa ditambahkan tanpa melanggar kriteria. Hasilnya berupa tabel, temuan HC01–HC05, dan ekspor Excel/CSV, dijalankan di latar belakang dari tab Analisis.

**Architecture:**
- `engine/hosting.py` memakai ulang persiapan pulau deret waktu, setelah persiapan itu dipisah dari `run_time_series` menjadi `prepare_period`. Akibatnya jam t identik dengan deret waktu.
- Tambahan di bus b masuk ke `hour_case` lewat parameter `add`, sehingga ikut neraca pro rata pembangkit pengatur.
- Pencarian per bus:
  1. perkiraan linear dari Jacobian kasus dasar (opsional);
  2. aliran daya native penuh: sekan lalu bagi dua;
  3. cek monoton 8 titik;
  4. verifikasi di semua jam kandidat.
- Antarmuka: `ui/hc_page.py` (subkelas `StudyPage`) dan pekerja `QThread` di `ui/state.py`, mengikuti pola deret waktu.

**Tech Stack:** Python 3.13, numpy/scipy (sparse LU), PySide6 6.12, openpyxl lewat modul ekspor yang ada.

**Spec:** `docs/superpowers/specs/2026-12-28-kapasitas-tampung-design.md` (§2 tahap 1, §7, §9, §10, §12)

## Global Constraints

- **Uji:**
  - perintah: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest <files> -q -p no:cacheprovider -W error::RuntimeWarning`;
  - kinerja: `NUSAGRID_PERF=1 ... -m slow -s`, hanya saat listrik PLN.
- **Lingkungan:** tidak ada dependensi baru. Tes tanpa internet dan tanpa menulis registry. Kunci API tidak pernah masuk berkas, log, atau pesan.
- **Model tidak berubah:** studi tidak mengubah model (`model_hash` sama sebelum dan sesudah). Tidak ada kolom model baru.
- **Tidak ada regresi:**
  - aliran daya biasa dan deret waktu tidak berubah hasil maupun kecepatannya (> 5 %);
  - semua uji deret waktu dan uji sidik yang ada lolos tanpa diubah.
- **Teks:** antarmuka, temuan, dan asumsi berbahasa Indonesia. Angka di teks memakai `fmt.fm` (koma desimal). Panel kanan 380 px.
- **Kode temuan baru hanya HC01–HC05:**

  | Kode | Tingkat | Teks |
  |---|---|---|
  | HC01 | info | "Profil tipikal dipakai untuk memilih jam kandidat" |
  | HC02 | caution | "Elemen sudah melanggar di kasus dasar" |
  | HC03 | caution | "Jam kandidat tidak konvergen di kasus dasar" |
  | HC04 | info | "Kapasitas tampung mencapai batas atas pencarian" |
  | HC05 | info | "Bus dilewati" |

- **Bawaan:**

  | Nilai | Bawaan |
  |---|---|
  | Jumlah jam kandidat K | 6 |
  | Faktor daya PLTS | 1,0 |
  | Faktor daya beban | 0,95 induktif |
  | Level tetap PLTS / beban | 0,3 / 1,0 |
  | Batas tegangan | `Limits.v_caution_low` / `v_caution_high` (0,95 / 1,05 pu) |
  | Batas termal | `Limits.load_alarm` (100 %) |
  | Perubahan tegangan saat lepas | 3 % |
  | Batas atas pencarian | 2 × jumlah rating MVA cabang tersambung, atau 1.000 MW bila tanpa rating |
  | Resolusi | max(0,1 MW, 1 % hasil) |
  | Cek monoton | 8 titik |
  | Toleransi "sudah melanggar" | 0,005 pu / 1 poin persen |

- **Kinerja:**
  - model contoh, semua bus, kedua jenis: ≤ 5 s;
  - `spread_2000`, semua bus, PLTS, mode profil, K = 6: ≤ 5 menit;
  - satu bus ≤ 2 s;
  - antarmuka menanggapi ≤ 200 ms.
- **Komit** diakhiri `Co-Authored-By: <model Anda> <noreply@anthropic.com>`.

## Review Focus

1. **Bus yang sudah melanggar tegangan di kasus dasar** (misalnya 1,06 pu siang). Kapasitas tampung bus lain tidak boleh 0; HC02 menyebut bus itu. Diuji di Task 3 `test_sudah_melanggar_tidak_nol`.
2. **Aliran balik yang membuat pembebanan turun lalu naik.** Hasil harus titik pelanggaran pertama, bukan nilai lolos sesudah lembah. Diuji di Task 3 `test_tidak_monoton_ambil_pelanggaran_pertama`.
3. **Pulau ganda.** Tambahan di pulau A tidak menilai bus pulau B; bus pulau tak siap dilewati dengan HC05. Diuji di Task 3 `test_pulau_ganda`.
4. **Perkiraan linear meleset**, misalnya di dekat batas Q atau saat OLTC melangkah. Hasil dengan dan tanpa penyaringan sama dalam resolusi. Diuji di Task 4 `test_penyaringan_tidak_mengubah_hasil` (model dengan OLTC aktif dan pembangkit menyentuh batas Q).
5. **Batal di tengah bus yang lambat.** Fungsi mengembalikan None tanpa menunggu bus selesai, dan antarmuka kembali siap. Diuji di Task 3 `test_batal_di_tengah_bus` dan Task 6 `test_batal_hc_dari_halaman`.

---

### Task 1: `prepare_period` dan tambahan di `hour_case`

**Files:**
- Modify: `nusagrid/engine/timeseries.py`
- Test: `tests/test_timeseries.py` (tambah uji; uji yang ada tidak diubah)

**Interfaces:**
- Produces:
  - `@dataclass class Period` dengan field:
    - `plan`, `topo`, `cnet`, `pf: PowerFlowOptions`, `start: int`, `hours: int`;
    - `preps: list[_Isl]`, `P: np.ndarray (hours, ncol)`, `issues: list[Issue]`;
    - `used_typical: dict`, `res: TimeSeriesResult` (kerangka kosong seperti sekarang), `bess_notes: list`.
  - `prepare_period(net, year, opt: TimeSeriesOptions) -> Period` berisi semua kode `run_time_series` dari validasi `start` sampai `_prepare_controls` dan TS01/TS05. Urutan temuan tetap sama.
  - `run_time_series` memanggil `prepare_period`, lalu menjalankan putaran jamnya seperti sekarang.
  - `hour_case(pr, f, pb=None, qv=None, cut=None, add: Optional[tuple] = None)`:
    - `add = (bus: int, p_mw: float, q_mvar: float)`. `bus` adalah indeks bus kasus pulau. Nilai positif berarti injeksi (PLTS); untuk beban, P dan Q negatif.
    - `p_mw` mengurangi `demand` sebelum pembagian pro rata pembangkit pengatur.
    - `pd[bus] -= p_mw`, `qd[bus] -= q_mvar` (juga pada cabang bermode Q).
    - `add=None` memberi hasil yang identik bit demi bit dengan sekarang.

- [ ] **Step 1: Write the failing tests**
  - `test_prepare_period_sama_dengan_run`: untuk model contoh 24 jam, `prepare_period` menghasilkan `P` dan jumlah `preps` yang sama dengan yang dipakai `run_time_series`. Daftar kode temuan `Period.issues` sama dengan temuan non-jam hasil `run_time_series`.
  - `test_hour_case_add_nol_identik`: `hour_case(pr, f, add=(b, 0.0, 0.0))` sama dengan `add=None`. Bandingkan `np.array_equal` pada `pd`, `qd`, `pg`, dan `p`.
  - `test_hour_case_add_pro_rata`: pada pulau dengan pembangkit pengatur yang tidak jenuh, `add=(b, 5.0, 0.0)` menurunkan jumlah P pembangkit pengatur (`p[pr.gfree].sum()`) tepat 5,0 MW (1e-9). `case.pd[b]` turun 5,0.
- [ ] **Step 2:** Jalankan. Expected: FAIL (`prepare_period` belum ada, `add` tidak dikenal).
- [ ] **Step 3:** Implementasikan dengan memindahkan kode, tanpa mengubah logika. `prof_col` menjadi fungsi dalam `prepare_period`.
- [ ] **Step 4:** Jalankan `tests/test_timeseries.py tests/test_ts_bess.py tests/test_ts_curtail.py` dan semua uji sidik (`-k digest` serta `tests/test_perf_pf.py` tanpa `NUSAGRID_PERF`). Expected: semua PASS tanpa mengubah uji lama.
- [ ] **Step 5: Komit** `Deret waktu: prepare_period dan tambahan di hour_case`

### Task 2: Kerangka `engine/hosting.py`, jam kandidat, dan evaluasi satu titik

**Files:**
- Create: `nusagrid/engine/hosting.py`
- Test: `tests/test_hosting.py`

**Interfaces:**
- Consumes: `prepare_period`, `hour_case(..., add=)`, `_Isl`, `solve_newton`, `solve_controlled`, `branch_flows`, `branch_loading`, `native.final_case` / `q_at_limit` dari Task 1 dan kode yang ada.
- Produces:
  - Konstanta: `RULES` (HC01–HC05 sesuai Global Constraints), `K_HOURS = 6`, `RES_MW = 0.1`, `RES_REL = 0.01`, `MONO_POINTS = 8`, `BASE_TOL_V = 0.005`, `BASE_TOL_LOAD = 1.0`, `P_MAX_FACTOR = 2.0`, `P_MAX_NO_RATING = 1000.0`, `STEP_PCT = 3.0`.
  - Kode kriteria `V_HIGH = "v_high"`, `V_LOW = "v_low"`, `THERMAL = "thermal"`, `STEP = "step"`, `DIVERGE = "diverge"`. Labelnya `CRIT_TEXT = {"v_high": "Tegangan tinggi", "v_low": "Tegangan rendah", "thermal": "Pembebanan", "step": "Perubahan tegangan saat lepas", "diverge": "Tidak konvergen"}`.
  - `@dataclass HostingOptions`:
    - `kinds: tuple = ("pv",)` (anggota `"pv"`, `"load"`);
    - `mode: str = "profile"` (`"profile"` atau `"level"`), `k_hours: int = 6`, `level_pv: float = 0.3`, `level_load: float = 1.0`;
    - `buses: Optional[tuple] = None` (id bus; None = semua), `kv: Optional[float] = None`;
    - `pf_pv: float = 1.0`, `pf_load: float = 0.95`;
    - `v_min: Optional[float] = None`, `v_max: Optional[float] = None`, `thermal: Optional[float] = None` (None = dari `pf.limits`);
    - `use_v: bool = True`, `use_thermal: bool = True`, `use_step: bool = True`, `step_pct: float = 3.0`;
    - `p_max: Optional[float] = None`, `screen: bool = True`;
    - `pf: PowerFlowOptions = field(default_factory=PowerFlowOptions)`.
  - `@dataclass Candidate`: `row: int` (baris `Period.P`, atau -1 untuk level tetap), `label: str` (`hour_label` atau "Level tetap"), `f: np.ndarray`, `base: Optional[RawSolution]`, `base_case`, `base_v: np.ndarray`, `base_load: np.ndarray` (pembebanan % per cabang pulau), `state` (keadaan kendali hasil dasar, atau None).
  - `candidates(period, pr, kind, opt) -> list[Candidate]`:
    - **Mode profil, PLTS:** baris dengan profil PLTS tambahan ≥ 0,5 × maksimumnya. Di antaranya ambil K baris dengan `_net_load` pulau terendah, ditambah baris produksi PLTS maksimum.
    - **Mode profil, beban:** K baris `_net_load` tertinggi, ditambah baris beban puncak.
    - Duplikat dibuang dan urutan menurut baris.
    - **Mode level:** satu kandidat. `f` berisi `level_*` di kolom beban dan `pf.availability[jenis]` di kolom pembangkit berprofil. PLTS tambahan memakai faktor 1.
    - Kasus dasar setiap kandidat diselesaikan. Kandidat yang dasarnya tidak konvergen dibuang dan dicatat untuk HC03.
  - `pv_column(period, net) -> np.ndarray`: nilai per jam profil PLTS bawaan untuk pembangkit PLTS baru tanpa `prof`, memakai aturan `GEN_DEFAULT["solar"]` / `lookup` yang sama dengan `_prepare`. Ditambah `load_column(...)`, profil beban bawaan model.
  - `@dataclass Check`: `ok: bool`, `crit: Optional[str]`, `element: Optional[str]`, `value: Optional[float]`, `v: Optional[np.ndarray]`.
  - `evaluate(pr, cand, bus: int, kind: str, mw: float, opt, lims) -> Check`:
    - aliran daya penuh dengan `add`, berawal hangat dari `cand.base_v`;
    - kendali mulai dari `cand.state` (spec §12.3);
    - BESS: jadwal mengikuti profil jadwalnya dibatasi daya, pangkas = 0 MW (spec §12.6), lewat `bess_p(pr, f) -> np.ndarray` sejajar `pr.bats`;
    - kriteria dan aturan "sudah melanggar" mengikuti spec §7.3;
    - kasus lepas (PLTS saja, bila `use_step`): pakai `final_case(case_with, sol.limited, q_at_limit(...))` dengan tap dan shunt pada keadaan `sol.state` dan P pembangkit lain dari kasus dengan PLTS, lalu `pd[bus] += mw`, `qd` dikembalikan, dan `solve_newton(enforce_q=False)`. Slack menanggung selisih. Batasnya |ΔV|/V_tanpa ≤ `step_pct`/100 di setiap bus model pulau;
    - kriteria pertama yang dilanggar dilaporkan dengan urutan `DIVERGE, V_HIGH, V_LOW, THERMAL, STEP`; dalam satu kriteria, elemen dengan pelanggaran terbesar.
  - `@dataclass KindResult`: `mw: Optional[float]`, `status: str` (`"ok"`, `"upper"`, `"zero"`), `crit`, `element`, `row: int`, `hour_label: str`, `value: Optional[float]`.
  - `@dataclass HostingBus`: `id`, `name`, `kv`, `island: int`, `pv: Optional[KindResult]`, `load: Optional[KindResult]`, `skip: Optional[str]` ("bus slack" / "tak berenergi" / "pulau tak siap").
  - `@dataclass HostingResult`: `year`, `options`, `buses: list[HostingBus]`, `issues: list[Issue]`, `assumptions: list[str]`, `meta: dict` (options asdict, model_hash, engine "native", elapsed), `summary: dict`.

- [ ] **Step 1: Write the failing tests** (model kecil buatan uji: radial 3 bus 20 kV, slack, saluran ber-rating, satu beban; ditambah versi berprofil):
  - `test_kandidat_pv_siang_beban_rendah`: semua baris kandidat PLTS punya profil PLTS ≥ 0,5 × maks. Jumlahnya ≤ K + 1.
  - `test_kandidat_beban_puncak`: baris beban puncak termasuk kandidat beban.
  - `test_evaluate_nol_lolos`: `evaluate(..., mw=0.0).ok is True` pada model sehat.
  - `test_evaluate_tegangan_tinggi`: PLTS besar di ujung radial memberi `crit == "v_high"` dan `element` = id bus ujung.
  - `test_evaluate_termal`: dengan batas tegangan dimatikan (`use_v=False`), pelanggaran pertama adalah `"thermal"` pada id saluran.
  - `test_evaluate_lepas`: kasus dengan perubahan tegangan saat lepas > 3 % tetapi tegangan masih dalam batas memberi `crit == "step"`.
  - `test_evaluate_beban_tegangan_rendah`: tambahan beban besar memberi `"v_low"`.
- [ ] **Step 2:** Jalankan. Expected: FAIL (`hosting` belum ada).
- [ ] **Step 3:** Implementasikan sesuai Interfaces.
- [ ] **Step 4:** Jalankan `tests/test_hosting.py`. Expected: PASS.
- [ ] **Step 5: Komit** `Kapasitas tampung: jam kandidat dan evaluasi satu titik`

### Task 3: Pencarian dan `run_hosting_capacity`

**Files:**
- Modify: `nusagrid/engine/hosting.py`
- Test: `tests/test_hosting.py`

**Interfaces:**
- Consumes: Task 2.
- Produces:
  - `p_upper(pr, bus, opt) -> float` mengikuti aturan batas atas di Global Constraints. Rating diambil dari cabang pulau yang ujungnya `bus` (MVA saluran = √3·kV·I, trafo = Sn).
  - `search(pr, cands, bus, kind, opt, lims, start: Optional[tuple] = None, cancel=None) -> KindResult`. `start = (mw, row)` adalah perkiraan awal dari Task 4; None berarti bagi dua dari [0, p_upper]. Algoritma:
    1. Cek 0 + resolusi di semua kandidat. Bila ada yang melanggar, hasilnya `zero`.
    2. Di kandidat pembatas, cari dengan sekan dari `start` bila ada, lalu bagi dua sampai lebar ≤ resolusi. Hasilnya batas lolos terbesar `lo`.
    3. Cek monoton di kandidat pembatas pada `lo·j/8`, j = 1..7. Pada pelanggaran pertama j, set `hi = lo·j/8`, ulangi bagi dua di [`lo·(j−1)/8`, hi].
    4. Verifikasi `lo` di semua kandidat. Bila ada yang melanggar, kandidat itu menjadi pembatas, `hi = lo`, lalu ulangi dari langkah 2. Setiap kandidat diulang paling banyak sekali.
    5. Bila `lo ≥ p_upper`, hasilnya `upper`.
    - `crit`, `element`, dan `value` diambil dari evaluasi di `hi` (pelanggaran pertama).
    - `cancel()` diperiksa sebelum setiap evaluasi; bila batal, melempar `gen_q.Cancelled`.
  - `run_hosting_capacity(net, year, options: Optional[HostingOptions] = None, *, progress: Optional[Callable[[int, int], None]] = None, cancel: Optional[Callable[[], bool]] = None, now=None) -> Optional[HostingResult]`:
    - Memakai `prepare_period(net, year, TimeSeriesOptions(start=0, hours=8760, pf=opt.pf, curtail=False))`.
    - Pilihan bus: `options.buses`, atau semua bus model dengan `kv` (bila diisi).
    - Lewati bus slack, bus tak berenergi, dan bus pulau tak siap, dengan HC05 berisi daftar per alasan (paling banyak 10 id disebut).
    - HC01 bila profil PLTS/beban tambahan atau profil model yang dipakai memilih jam adalah tipikal.
    - HC02: satu temuan per jenis, menyebut elemen yang sudah melanggar.
    - HC03: menyebut jam yang dibuang.
    - HC04: menyebut bus yang mencapai batas atas.
    - `progress(i, n)` dipanggil per bus. Bila dibatalkan, mengembalikan None.
    - Asumsi memuat:
      - kondisi, K, faktor daya, kriteria aktif dan batasnya;
      - pembatasan produksi tidak dipakai;
      - BESS jadwal/pangkas (§12.6);
      - hasil per bus berlaku untuk satu bus saja;
      - cek monoton hanya di jam pembatas.
    - `summary`: jumlah bus dihitung dan dilewati, median, terkecil, terbesar per jenis.

- [ ] **Step 1: Write the failing tests:**
  - `test_cocok_dengan_sapuan`:
    - model 3 bus dan IEEE 14 (fixture yang ada, bila ada; bila tidak, model 5 bus buatan);
    - untuk setiap kriteria (tegangan, termal, lepas), hasil `search` dibandingkan dengan sapuan `evaluate` langkah 0,05 MW dari 0;
    - `|hasil − pelanggaran_pertama_sapuan| ≤ resolusi`.
  - `test_tidak_monoton_ambil_pelanggaran_pertama`: model dengan beban besar di bus PLTS sehingga aliran saluran turun lalu naik lagi melewati batas. Ada juga lembah tegangan buatan: batas termal dilanggar dulu, lalu lolos di nilai lebih besar. Hasilnya = pelanggaran pertama.
  - `test_kesetaraan_deret_waktu`:
    - mode profil, model tanpa BESS;
    - tambahkan pembangkit PLTS baru tanpa `prof` sebesar hasil di salinan model;
    - `run_time_series(start=row, hours=1, curtail=False)` tidak melanggar kriteria;
    - dengan hasil + 2 × resolusi, kriteria dan elemen yang sama melanggar.
  - `test_sudah_melanggar_tidak_nol`: bus lain bertegangan dasar 1,06 pu. Kapasitas tampung bus uji > 0. Ada HC02 yang menyebut bus itu.
  - `test_pulau_ganda`:
    - dua pulau, satu tak siap;
    - kriteria hanya dinilai di pulau busnya;
    - bus pulau tak siap mendapat `skip == "pulau tak siap"` dan HC05.
  - `test_slack_dilewati`: `skip == "bus slack"`.
  - `test_batas_atas`: model sangat kuat menghasilkan `status == "upper"` dan HC04.
  - `test_jam_dasar_gagal_hc03`: satu kandidat dibuat tidak konvergen di dasar (beban ekstrem pada jam itu lewat profil model). Hasilnya HC03 dan bus tetap dihitung dari kandidat lain.
  - `test_model_tidak_berubah`: `model_hash` sebelum dan sesudah sama.
  - `test_batal_di_tengah_bus`: `cancel` menjadi True setelah evaluasi ke-3. Fungsi mengembalikan None dan jumlah evaluasi ≤ 4 (dihitung dengan monkeypatch `evaluate`).
  - `test_oltc_dan_zip`: model dengan OLTC aktif, beban ZIP, dan satu PLTS bermode Q(V) yang sudah ada selesai tanpa galat. Hasilnya cocok dengan sapuan (seperti `test_cocok_dengan_sapuan`).
- [ ] **Step 2:** Jalankan. Expected: FAIL.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan `tests/test_hosting.py`. Expected: PASS.
- [ ] **Step 5: Komit** `Kapasitas tampung: pencarian per bus dan run_hosting_capacity`

### Task 4: Penyaringan linear dan uji kinerja

**Files:**
- Modify: `nusagrid/engine/hosting.py` (dan `nusagrid/engine/native.py` hanya bila perlu fungsi pembantu Jacobian publik; `_jacobian` dipakai ulang)
- Test: `tests/test_hosting.py`, `tests/test_perf_pf.py`

**Interfaces:**
- Consumes: Task 3.
- Produces: `screen(pr, cands, buses: list[int], kind, opt, lims) -> dict[int, tuple[float, int]]`, yang memetakan bus kasus ke (perkiraan MW, indeks kandidat pembatas). Algoritma:
  - Per kandidat, faktorkan Jacobian dasar sekali (`scipy.sparse.linalg.splu`).
  - Untuk setiap bus, selesaikan injeksi satuan P (+Q sesuai faktor daya) untuk mendapatkan dV/dP semua bus. Aliran cabang dihitung dari dθ, dV lewat Yf/Yt yang dilinearkan, atau beda hingga kecil.
  - Perkiraan per kriteria = jarak ke batas / kepekaan. Hanya kepekaan yang menuju batas yang dipakai; bila tidak ada, perkiraannya `p_upper`.
  - Perubahan tegangan saat lepas ≈ |dV/dP|·P/V.
  - Ambil yang terkecil di semua kandidat.
  - `run_hosting_capacity` memanggil `screen` bila `opt.screen` dan meneruskan hasilnya sebagai `start` ke `search`. Hasil akhir tetap dari `search`.

- [ ] **Step 1: Write the failing tests:**
  - `test_penyaringan_tidak_mengubah_hasil`: model 14 bus dengan OLTC aktif dan satu pembangkit menyentuh batas Q. Untuk semua bus, kedua jenis, `screen=True` dan `screen=False` memberi MW yang sama dalam resolusi, serta kriteria yang sama.
  - `test_penyaringan_lebih_sedikit_hitungan`: jumlah `evaluate` dengan `screen=True` lebih kecil daripada tanpa penyaringan pada model 14 bus.
  - `test_kinerja_kapasitas_tampung` (`@pytest.mark.slow`, perlu `NUSAGRID_PERF`):
    - model contoh, semua bus, kedua jenis, ≤ 5 s;
    - `spread_2000`, semua bus, PLTS, mode profil: ≤ 300 s;
    - satu bus ≤ 2 s;
    - cetak ms per bus.
- [ ] **Step 2:** Jalankan. Expected: FAIL (`screen` belum ada).
- [ ] **Step 3:** Implementasikan. Bila target 300 s tidak tercapai di jalur tunggal, pembangun boleh menambah proses ganda (spec §11) dengan syarat hasilnya identik dengan jalur tunggal (tambahkan uji kesamaan).
- [ ] **Step 4:** Jalankan uji non-slow. Expected: PASS. Uji kinerja dijalankan pengendali saat listrik PLN.
- [ ] **Step 5: Komit** `Kapasitas tampung: penyaringan linear dan uji kinerja`

### Task 5: Ekspor Excel/CSV dan pendaftaran studi

**Files:**
- Modify: `nusagrid/engine/export_study.py`, `nusagrid/engine/present_study.py`
- Test: `tests/test_hosting_export.py`

**Interfaces:**
- Consumes: `HostingResult` (Task 3).
- Produces:
  - `STUDIES` mendapat entri `("hc", "Kapasitas tampung")` di akhir.
  - `hc_tables(res, net) -> list`, berisi tabel "Per bus" dengan kolom:
    - Bus, Nama, kV, Pulau;
    - PLTS (MW), Pembatas PLTS, Elemen PLTS, Jam PLTS;
    - Beban (MW), Pembatas beban, Elemen beban, Jam beban;
    - Keterangan.
  - Bila hanya satu jenis dihitung, kolom jenis lain tidak ada.
  - `hc_summary(res, title="", variant_name="") -> list`.
  - `export_hc_workbook(res, net, path, title="", variant_name="") -> None` dengan lembar Ringkasan, Per bus, dan Asumsi. Pola dan gayanya sama dengan `export_ts_workbook`.
  - `export_hc_csv(res, net, folder, base="NUSAGRID", title="", variant_name="") -> list[str]`, berisi satu CSV per bus, mengikuti pola `export_ts_csv`.
  - Status `upper` ditulis "≥ <MW>". Status `zero` ditulis 0 dengan pembatasnya. Bus dilewati menulis alasan di Keterangan.

- [ ] **Step 1: Write the failing tests:**
  - `test_ekspor_lembar_dan_kolom`: workbook berisi tiga lembar dengan judul kolom di atas.
  - `test_ekspor_hanya_pv`: kolom beban tidak ada.
  - `test_ekspor_csv_angka`: CSV dapat dibaca ulang dan MW-nya sama dengan hasil.
  - `test_studies_hc`: `STUDY_NAME["hc"] == "Kapasitas tampung"`.
- [ ] **Step 2:** Jalankan. Expected: FAIL.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan `tests/test_hosting_export.py` dan uji ekspor yang ada (`-k export`). Expected: PASS.
- [ ] **Step 5: Komit** `Kapasitas tampung: ekspor Excel/CSV`

### Task 6: Halaman studi dan pekerja latar

**Files:**
- Create: `nusagrid/ui/hc_page.py`
- Modify:
  - `nusagrid/ui/state.py`: `_HcWorker`, `run_hosting_capacity`, `cancel_hosting_capacity`, `shutdown_hosting_capacity`, status "hc", dan keterkinian hasil;
  - `nusagrid/ui/right_panel.py`: daftarkan `self.hc` di `_studies` dan lencana;
  - `nusagrid/ui/file_actions.py`: ekspor hc;
  - `nusagrid/ui/main_window.py`: penutupan memanggil `shutdown_hosting_capacity`, bila perlu.
- Test: `tests/test_ui_hc.py`

**Interfaces:**
- Consumes:
  - `run_hosting_capacity`, `HostingOptions`, `RULES` (Task 3);
  - `export_hc_workbook` dan `export_hc_csv` (Task 5);
  - kerangka `StudyPage` dan pola `TimeSeriesPage` / `_TsWorker`.
- Produces:
  - `UiState.hc_options: HostingOptions`, disimpan seperti opsi studi lain di state UI, bukan di model.
  - `UiState.run_hosting_capacity()`. Pekerja memakai `net.clone()`, `progress`, dan `cancel` (`threading.Event`), dengan batas tunggu penutupan sama dengan `TS_SHUTDOWN_MS`.
  - `hc_is_current(res, net, year, options) -> bool` di `engine/hosting.py`: hasil usang bila model, varian, atau opsi berubah.
  - `HostingPage(StudyPage)`:
    - **Chip:** jenis (PLTS / Beban / Keduanya). Pilihan lain lewat baris kecil: kondisi (Profil / Level tetap) dan bus (Semua / Terpilih / per kV, daftar kV dari model).
    - **Bagian lipat "Lanjutan":** K jam, faktor daya, kriteria aktif, batas tegangan, batas perubahan tegangan, batas atas MW.
    - **Progres:** `ProgressBar` dari `ts_page` dengan teks "bus n dari N", dan tombol Batal.
    - **Hasil:**
      - ringkasan;
      - tabel per bus (paling banyak `TABLE_CAP` baris, terurut MW naik), dengan kolom Bus, PLTS MW, Pembatas, Beban MW, Pembatas;
      - temuan dan asumsi dengan komponen yang ada;
      - tombol Ekspor (Excel/CSV).
    - **Memilih baris tabel** memilih dan menyorot bus di kanvas/peta, lewat mekanisme seleksi yang dipakai halaman studi lain.
    - Lebar halaman muat di 380 px.

- [ ] **Step 1: Write the failing tests:**
  - `test_hc_tercatat_di_pemilih_studi`: memilih "Kapasitas tampung" menampilkan `HostingPage`.
  - `test_hc_jalan_dan_hasil`: model contoh, jalankan, lalu tunggu selesai lewat `qtbot.waitUntil`. Tabel terisi, temuan tampil, dan status "fresh".
  - `test_hc_usang_setelah_edit`: setelah suntingan beban, status menjadi "stale" dan hasil tetap terlihat.
  - `test_batal_hc_dari_halaman`: Batal saat berjalan. Status kembali siap, hasil None, dan utas berhenti.
  - `test_hc_bus_terpilih`: dengan dua bus terpilih, hanya dua baris dihitung.
  - `test_hc_klik_baris_memilih_bus`: setelah klik baris, `state.selection` berisi bus itu.
  - `test_hc_lebar_380`: `sizeHint().width() ≤ 380`.
- [ ] **Step 2:** Jalankan. Expected: FAIL.
- [ ] **Step 3:** Implementasikan.
- [ ] **Step 4:** Jalankan `tests/test_ui_hc.py` dan uji UI studi yang ada (`tests/test_ui_ts*.py`, `tests/test_right_panel*.py` bila ada). Expected: PASS.
- [ ] **Step 5: Komit** `Kapasitas tampung: halaman studi dan pekerja latar`

### Task 7: Dokumen

**Files:**
- Modify: `docs/Catatan-Desain.md` (bab baru §26 "Kapasitas tampung"), `README.md` (studi baru dan kode HC01–HC05)

- [ ] **Step 1: §26 memuat:**
  - definisi kapasitas tampung (pelanggaran pertama);
  - jam kandidat;
  - kriteria dan aturan "sudah melanggar";
  - penyeimbang daya dan kasus lepas;
  - pencarian (penyaringan, sekan/bagi dua, cek monoton 8 titik di jam pembatas, verifikasi);
  - BESS dan pembatasan produksi;
  - kode HC01–HC05;
  - keterbatasan: satu bus sekaligus, tanpa SC, tanpa kualitas daya;
  - angka kinerja yang diukur (diisi pengendali setelah uji kinerja).
  - Tambahkan baris HC di tabel kode temuan bila ada.
- [ ] **Step 2: README:** bagian studi, temuan, dan ekspor.
- [ ] **Step 3: Komit** `Catatan desain §26 dan README: kapasitas tampung`

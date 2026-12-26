# Deret Waktu — Tahap 1 (Profil, Mesin, Ringkasan) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pengguna dapat menghitung aliran daya per jam selama satu hari, satu minggu, atau satu tahun memakai profil tipikal bawaan atau profil impor. Hasilnya: ringkasan pelanggaran, energi, dan rugi, kondisi terburuk di kanvas dan peta, serta ekspor Excel.

**Architecture:**
- Mesin native mendapat pembatasan Q pembangkit (pengalihan PV→PQ). Ini juga dipakai aliran daya native biasa.
- Modul baru `core/profiles.py` berisi pustaka profil tipikal, kalender 8.760 jam, dan resolusi profil per elemen. Model mendapat `Network.profiles`, `Network.load_prof`, `Load.prof`, dan `Gen.prof`, semuanya opsional.
- Modul baru `engine/timeseries.py` memanggil `build_plan` sekali. Per jam modul ini hanya menyusun ulang vektor beban dan pembangkit, lalu memanggil Newton native dari tegangan jam sebelumnya.
- Halaman studi baru "Deret waktu" menjalankan mesin di utas latar.

**Tech Stack:** Python 3.13, PySide6 6.12, numpy/scipy, pandapower 3.5.6 (hanya cek silang). Tidak ada dependensi baru.

**Spec:** `docs/superpowers/specs/2026-12-27-deret-waktu-design.md`, bagian §2 Tahap 1, §4, §5, §7, §10, §11, dan §13 butir 1–4.

## Global Constraints

- Python 3.13, PySide6 6.12, pandapower 3.5.6. Tidak ada dependensi baru; matplotlib tidak dipakai.
- Tes tanpa internet dan tanpa registry. Undo copy-on-write (`Document._work()`, `net.own`); `NUSAGRID_HISTORY_CHECK=1` di conftest.
- Panel kanan 380 px. Jendela minimum 1280×620. Teks antarmuka bahasa Indonesia; angka memakai `fm` (koma desimal).
- Kolom model baru opsional (`OPTIONAL_KEYS`). Model tanpa profil harus menghasilkan sidik model (`model_hash`), `to_dict`, dan berkas Excel/CSV yang sama persis dengan main fbf4021. Lembar "Profil" dan "Profil 8760" hanya ditulis bila model punya profil.
- Anti-sasaran (§4):
  - aliran daya biasa tidak berubah diam-diam;
  - profil tipikal yang dipakai selalu dilaporkan (TS01);
  - jam gagal tidak disembunyikan (TS03);
  - antarmuka tidak macet lebih dari ~200 ms selama hitungan;
  - satu jam deret waktu sama dengan aliran daya biasa yang setara.
- Satuan profil (§7.1):
  - beban dalam pu beban puncak, maksimum setahun 1,0;
  - PLTS/PLTB dalam pu kapasitas terpasang, 0–1.
- Kalender (§7.1): jam 0 = 1 Januari 00:00 tahun varian. Satu tahun = 8.760 jam; 29 Februari dilewati. Hari kerja = Senin–Jumat, akhir pekan = Sabtu–Minggu.
- Id profil bawaan berawalan `tip-`: `tip-campuran`, `tip-rumah`, `tip-komersial`, `tip-industri`, `tip-pv`, `tip-angin`. Id profil model tidak boleh berawalan `tip-`.
- Kode temuan, dengan tingkat persis:
  - TS01 info: profil tipikal bawaan dipakai;
  - TS02 warning: id profil tidak dikenal atau jenis tidak cocok, profil bawaan dipakai;
  - TS03 caution: jam tidak konvergen dikeluarkan dari statistik;
  - TS04 caution: pembangkitan berlebih di slack;
  - TS05 info: kendali tap/shunt ditahan pada nilai model;
  - TS06 warning: profil bernilai di atas 1 dinormalkan, dengan faktor pembagi disebut.
- Kinerja (§10, diukur dengan listrik PLN):
  - model contoh 24 jam ≤ 1 s;
  - `spread_2000` 8.760 jam ≤ 180 s;
  - aliran daya native biasa tidak lebih lambat dari 5 % main.
  - Tes kinerja bertanda `slow` dan memakai `NUSAGRID_PERF=1`.
- Commit diakhiri trailer agen yang mengerjakan.

### Ketetapan perencana (keputusan saya; spesifikasi menyerahkan rinciannya)

1. **Algoritme batas Q native** (§13 butir 1):
   - Selesaikan Newton seperti sekarang. Bus PV yang Q-nya melewati `qmax + 1e-4` atau `qmin − 1e-4` Mvar dialihkan menjadi PQ dengan Q di batasnya, semua sekaligus per putaran.
   - Bus yang dibatasi kembali menjadi PV bila |V| sudah di sisi setpoint: di batas maks bila |V| > vset + 1e-6, di batas min bila |V| < vset − 1e-6.
   - Paling banyak 10 putaran; setiap putaran dimulai dari tegangan putaran sebelumnya.
   - Pakai ulang `pp_pf.final_case` dan `q_at_limit`. Pindahkan keduanya ke `engine/native.py` (atau modul bersama) dan biarkan `pp_pf` mengimpor ulang.
   - `RawSolution.limited` diisi dengan bentuk yang sama seperti pandapower, sehingga PF14 dan GenResult `at_q_limit` muncul lewat pascaproses yang ada.
2. **Normalisasi TS06 dilakukan oleh mesin, bukan saat dibaca.** Berkas menyimpan nilai apa adanya, sehingga pulang-pergi Excel persis. Mesin membagi profil beban atau pembangkit yang maksimumnya > 1 dengan maksimumnya. Satu TS06 per profil, dan faktor pembaginya disebut dengan `fm`.
3. **Periode:**
   - "Hari": 24 jam mulai tanggal terpilih.
   - "Minggu": 168 jam mulai tanggal terpilih. Bila melewati 31 Desember, berhenti di jam 8.759 dan dicatat di asumsi.
   - "Tahun": selalu jam 0–8.759.
   - Tanggal 29 Februari tidak dapat dipilih.
4. **Elemen berprofil:**
   - setiap beban (profilnya sendiri, atau `load_prof` model, atau `tip-campuran`);
   - pembangkit dengan `prof` terisi (jenis apa pun selain BESS);
   - pembangkit `solar` atau `wind` tanpa `prof` (`tip-pv`, `tip-angin`).
   - Pembangkit lain tidak berprofil (pengatur). BESS tanpa profil tetap 0 MW (ketersediaan 0); `prof` pada BESS diabaikan di tahap 1 dengan TS02.
5. **Satu jam (§7.3, §13 butir 2–3):**
   - opsi rencana = `replace(opt.pf, level=1.0, dispatch=None, engine="native")` dengan `run_controls=False`;
   - beban P dan Q dikalikan profil(t), dan pembagian ZIP tetap;
   - pembangkit berprofil yang tidak memakai kolom `p`: P = `mw` × profil(t), tetap;
   - pembangkit pengatur tanpa `p` di luar bus slack dibagi pro rata kapasitas tersedia terhadap sisa beban: `u = min(1, sisa/Σavail)`, sama dengan `build_plan`;
   - pembangkit berprofil di bus slack mengurangi injeksi bus REF (`pd[ref] -= P`);
   - P slack hasil dibagi pro rata (`slack_shares`) hanya ke pembangkit tanpa profil di bus slack. Bila tidak ada, P itu dicatat sebagai energi "slack/selisih".
6. **TS04:** P slack sisa < −(Σ kapasitas tersedia pembangkit tanpa profil di bus slack) − 1e-6 MW. Satu temuan per pulau, menyebut jumlah jam dan jam pertama.
7. **Jam gagal:**
   - setelah gagal dengan awal hangat, ulang dari awal datar;
   - bila tetap gagal, baris `vm`/`loading` berisi NaN dan `ok[t] = False`;
   - jam berikutnya mulai dari tegangan konvergen terakhir.
8. **Pembebanan cabang** memakai rumus yang sama persis dengan `postprocess._solved_island` (maks |S| kedua ujung, belitan trafo 3 belitan di terminal, dibagi rating). Rumus itu diekstrak ke fungsi bersama `postprocess.branch_loading(isl, case, sf, st) -> np.ndarray` (NaN tanpa rating) supaya dua jalur tidak bisa berbeda.
9. **Bus:**
   - bus anggota saklar mendapat |V| wakilnya (`topo.alias`);
   - bus bintang trafo 3 belitan tidak dicatat;
   - bus yang belum beroperasi pada tahun varian atau berada di pulau yang tidak dihitung bernilai NaN.
10. **Energi** = Σ P × 1 jam atas jam `ok` saja. Porsi terbarukan = energi jenis `solar`, `wind`, `hydro`, `bio` dibagi total energi pembangkitan, termasuk slack/selisih.
11. **Cek silang** (bila `opt.pf.crosscheck` aktif dan pandapower terpasang): jam beban total tertinggi dan terendah. Untuk tiap pulau ≤ 300 bus dipanggil `pp_pf.crosscheck(case_jam, sol, tol, max_iter)`. Bila tidak lolos, muncul PF15 dengan jam di detailnya (pakai ulang `postprocess._crosscheck_issue`). Ringkasannya di `meta["crosscheck"]`.
12. **Penyimpanan:** matriks float32 di memori, tanpa memmap. `vm` berukuran jam × bus model; `loading` berukuran jam × cabang model, mengikuti urutan `net.links()` lalu belitan trafo3 dengan kunci `"trafo3:<id>:<side>"` seperti hasil aliran daya.
13. **Utas:** `QThread` dengan objek pekerja.
    - Hitungan memakai `net.clone()` yang diambil saat tombol ditekan.
    - Progres dikirim lewat sinyal berantrean paling sering setiap 1 % atau 200 ms.
    - Batal dicek setiap jam. Hasil yang dibatalkan dibuang dan hasil lama tetap ada.
    - Selama hitungan, menekan Hitung lagi tidak memulai hitungan kedua.

## Review Focus

1. **Model tanpa PLTS/PLTB dan tanpa profil apa pun** (model contoh): semua beban memakai `tip-campuran`, TS01 menyebut jumlah elemen, dan tidak ada galat. Tes di Task 4.
2. **Pulau yang tidak bisa dihitung** (tanpa pembangkit, PF06) atau rencana terblokir: hasil berstatus galat dengan temuan rencana, tanpa crash pada matriks. Pulau lain tetap dihitung. Tes di Task 4.
3. **Tahun varian kabisat (2028) dengan profil 8.760 jam:** 29 Februari dilewati, 1 Maret 2028 adalah hari Rabu (hari kerja), dan jam 1.416 = 1 Maret 00:00. Tes di Task 2.
4. **PLTS sangat besar siang hari** melebihi beban pulau: slack negatif, TS04, hitungan tetap konvergen, dan energi tetap seimbang. Tes di Task 4.
5. **Model diubah atau dibatalkan saat hitungan berjalan:** batal membuang hasil tanpa mengganti hasil lama; edit selama hitungan membuat hasil yang datang ditandai usang. Tes di Task 6.

---

### Task 1: Batas Q pembangkit di mesin native

**Files:**
- Modify: `nusagrid/engine/native.py`, `nusagrid/engine/pp_pf.py` (impor ulang `final_case`/`q_at_limit`), `nusagrid/engine/manager.py` (`CONTROLS`, `_pf16`), `nusagrid/engine/postprocess.py` (ekstrak `branch_loading`)
- Test: `tests/test_engine_solver.py`, `tests/test_engine_pp_pf.py`, `tests/test_engine_convert.py`

**Interfaces:**
- Produces:
  - `native.solve_newton(case, tol=1e-8, max_iter=30, adm=None, *, v0: Optional[np.ndarray] = None, enforce_q: bool = False) -> RawSolution`. `v0` = tegangan awal kompleks; None berarti awal datar seperti sekarang.
  - `NativeEngine.solve_island(isl, cnet, plan, tol, max_iter) -> RawSolution` memakai `plan.options.enforce_q_limits`.
  - `postprocess.branch_loading(isl, case, sf, st) -> np.ndarray` (persen, NaN tanpa rating), dipakai `_solved_island`.
  - `CONTROLS` di manager tidak lagi menyebut batas Q untuk mesin native.

- [ ] **Step 1: Tulis tes gagal**
  - `test_native_batas_q_sama_dengan_pandapower` (test_engine_pp_pf, `needs_pp`): untuk `q_net()`, `mini(qmin=-1.0, qmax=50.0, vset=0.98)` dari `test_batas_q_minimum`, dan model `test_semua_pv_mentok_tetap_tersusun`, `run_power_flow(..., engine="native")` dibanding `engine="pandapower"`:
    - |V| tiap bus berbeda ≤ 1e-6 pu;
    - Q tiap pembangkit berbeda ≤ 1e-4 Mvar;
    - `at_q_limit` sama;
    - daftar PF14 sama.
  - `test_native_tanpa_batas_q_tidak_berubah` (test_engine_solver): dengan `enforce_q_limits=False`, hasil native pada model contoh sama bit demi bit dengan `solve_newton` lama (bandingkan V dari `enforce_q=False`).
  - `test_pf16_native_tanpa_batas_q` (test_engine_convert): mesin native dengan opsi bawaan dan model berdata OLTC. PF16 tidak memuat "batas daya reaktif", tetapi masih memuat "OLTC".
  - `test_awal_hangat_sama_hasil` (test_engine_solver): `solve_newton(case, v0=hasil.v)` konvergen dalam ≤ 1 iterasi, dengan V yang sama (1e-10).
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 1.
- [ ] **Step 4:** Jalankan file tes di atas dan seluruh `tests/test_engine_*.py`. Semua harus lolos. Dengan listrik PLN, jalankan juga `NUSAGRID_PERF=1 … tests/test_perf_pf.py -m slow`. Bandingkan waktu aliran daya native `spread_2000` dengan main: naiknya harus ≤ 5 % (Global Constraints), dan angkanya dicatat di laporan. Jika ada golden native yang berubah karena batas Q sekarang mengikat, jangan perbarui diam-diam: laporkan nama tes dan selisihnya.
- [ ] **Step 5:** Commit "Mesin native: batas Q pembangkit (PV ke PQ) dan awal hangat".

### Task 2: Profil di model dan pustaka tipikal

**Files:**
- Create: `nusagrid/core/profiles.py`
- Modify: `nusagrid/core/model.py`, `nusagrid/core/document.py` (`_fingerprint`)
- Test: `tests/test_profiles.py` (baru), `tests/test_model_fields.py`

**Interfaces:**
- Produces (`core/profiles.py`):
  - `@dataclass(frozen=True) class Profile`: `id: str`, `nm: str`, `kind: str` (`"beban"` | `"pembangkit"`), `day: Optional[tuple] = None` (dua tuple 24 nilai: kerja, libur), `month: Optional[tuple] = None` (12 nilai), `hours: Optional[tuple] = None` (8.760 nilai). Tepat salah satu dari `day` atau `hours` terisi.
  - `HOURS = 8760`, `TYPICAL: dict[str, Profile]` (enam id di Global Constraints), `DEFAULT_LOAD = "tip-campuran"`, `GEN_DEFAULT = {"solar": "tip-pv", "wind": "tip-angin"}`.
  - `hourly(p: Profile, year: int) -> np.ndarray` (float64, panjang 8.760; untuk `day`: nilai = day[jenis hari][jam] × month[bulan], dengan month kosong = 1).
  - `hour_index(year: int, month: int, day: int) -> int` (ValueError untuk 29 Februari).
  - `hour_label(year: int, h: int) -> str`, misalnya `"Rab 1 Mar 00:00"`.
  - `lookup(net, pid: str) -> Optional[Profile]` (model dulu, lalu `TYPICAL`).
  - `assigned(net, kind: str, e) -> tuple[Optional[str], str]`. Mengembalikan (id profil atau None, sumber). Sumber berisi `"elemen"`, `"model"` (load_prof), `"tipikal"`, `"tanpa"`, atau `"tidak-dikenal"` (id tak dikenal atau jenis tidak cocok; id yang dikembalikan adalah pengganti bawaannya).
- Produces (`core/model.py`): `Load.prof: Optional[str]`, `Gen.prof: Optional[str]` (masuk `OPTIONAL_KEYS`), `Network.profiles: Optional[dict] = None` ({id: Profile}), dan `Network.load_prof: Optional[str] = None`.
  - Keduanya masuk `to_dict`/`from_dict` hanya bila bukan None. Kunci `"profiles"` berisi `{id: {"nm", "kind", "day"|"hours", "month"?}}` sebagai list.
  - Disalin di `clone`/`fork` (dict baru; Profile tak berubah boleh dipakai bersama).
  - Ikut `_fingerprint`.

- [ ] **Step 1: Tulis tes gagal** (test_profiles)
  - `test_pustaka_tipikal_faktor`:
    - setiap profil `TYPICAL` di `hourly(p, 2030)` bernilai 0..1, dengan maksimum beban = 1,0;
    - faktor beban (rata-rata/maks): `tip-campuran` 0,65–0,75, `tip-rumah` 0,55–0,70, `tip-komersial` 0,50–0,70, `tip-industri` 0,80–0,92;
    - faktor kapasitas `tip-pv` 0,15–0,19 dan `tip-angin` 0,27–0,33;
    - `tip-pv` bernilai 0 pada jam 00–05 dan 19–23, dengan puncak harian pada jam 12;
    - `tip-campuran` punya puncak harian pada 18–20 dan lembah 0,50–0,60 pada 03–05.
  - `test_kalender_kabisat` (Review Focus 3): `hour_index(2028, 3, 1) == 1416`; `hour_label(2028, 1416)` dimulai "Rab 1 Mar"; `hour_index(2028, 2, 29)` → ValueError; `hourly` pada 2028 dan 2030 panjangnya 8.760.
  - `test_jenis_hari`: 4 Januari 2030 (Jumat) memakai baris kerja, 5 Januari 2030 (Sabtu) memakai baris libur. Uji dengan profil uji yang barisnya berbeda.
  - `test_assigned_bawaan`: beban tanpa `prof` → (`tip-campuran`, "tipikal"); dengan `net.load_prof="P1"` (profil model) → ("P1", "model"); PLTS → `tip-pv`; batu bara → (None, "tanpa"); `prof="X"` tak dikenal pada beban → (`tip-campuran`, "tidak-dikenal"); profil "pembangkit" pada beban → "tidak-dikenal".
  - `test_model_tanpa_profil_sidik_sama` (test_model_fields): `to_dict` dan `model_hash` model contoh sama dengan nilai main (salin nilai yang sudah ada; jangan dihitung dengan kode baru); `Network.from_dict(to_dict())` pulang-pergi untuk model berprofil (`day`+`month` dan `hours`) sama.
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan. Angka bentuk profil ditetapkan pembangun dan ditulis di docstring modul, dengan label "data ilustrasi tropis".
- [ ] **Step 4:** Jalankan `tests/test_profiles.py tests/test_model_fields.py tests/test_document.py tests/test_excel_io.py`; harus lolos.
- [ ] **Step 5:** Commit "Profil beban dan pembangkit: pustaka tipikal, kalender, kolom model".

### Task 3: Profil di Excel, CSV, dan panel properti

**Files:**
- Modify: `nusagrid/core/excel_io.py`, `nusagrid/core/viewmodel.py`, `nusagrid/ui/right_panel.py` (widget isian pilihan), `nusagrid/core/document.py` (validasi isian `prof`)
- Test: `tests/test_excel_io.py`, `tests/test_viewmodel.py`, `tests/test_ui.py`

**Interfaces:**
- Consumes: `Profile`, `TYPICAL`, `lookup`, `assigned` (Task 2).
- Produces:
  - **Lembar "Profil":** kolom `ID, Nama, Jenis, Hari, H00 … H23`. Per profil harian ada baris `Hari` = `kerja` dan `libur`, ditambah opsional `bulan` (12 nilai pertama di H00–H11). `Jenis` = `beban` | `pembangkit`.
  - **Lembar "Profil 8760":** kolom `Jam` (0–8.759) lalu satu kolom per id profil jam-jaman.
  - **Kolom "Profil"** pada lembar Beban dan Pembangkit, dan baris "Profil beban bawaan" di tempat "Frekuensi (Hz)" ditulis.
  - **CSV:** `<base>_Profil.csv` dan `<base>_Profil8760.csv` dengan kolom yang sama, dan baris "Profil beban bawaan" di `<base>_Model.csv`.
  - **Panel properti** Beban dan Pembangkit: isian `prof` jenis baru `FieldRow.kind = "pick"` (daftar pilihan; dirender sebagai QComboBox selebar panel). Pilihan pertama "Bawaan (<nama profil bawaan>)" berarti kosong; sesudahnya profil model, lalu profil tipikal yang jenisnya cocok. Untuk pembangkit, isian ini hanya tampil pada jenis selain BESS.

- [ ] **Step 1: Tulis tes gagal**
  - `test_profil_bolak_balik_excel` dan `test_profil_bolak_balik_csv`: model dengan satu profil harian (dengan bulan), satu profil 8.760 jam, `load_prof`, dan `prof` pada satu beban dan satu PLTS. Setelah tulis-baca, `Network` sama, termasuk nilai di atas 1 yang disimpan apa adanya.
  - `test_profil_tidak_sah`: nilai negatif, bukan angka, jumlah kolom atau baris kurang, id ganda, id berawalan `tip-`, dan `Jenis` lain. Baris atau profil ditolak dengan peringatan impor yang menyebut lembar dan baris, dan model tetap terbaca.
  - `test_berkas_tanpa_profil_sama`: model contoh menghasilkan nama lembar, isi lembar, dan CSV yang sama dengan main (tanpa lembar Profil).
  - `test_panel_pilihan_profil` (test_viewmodel): beban memiliki baris `prof` jenis `pick`. Pilihan pertama berbunyi "Bawaan (Campuran tipikal)", dan profil pembangkit tidak ada di daftar beban. BESS tidak punya baris `prof`.
  - `test_ui_pilih_profil_undo` (test_ui): memilih "Rumah tangga" pada beban mengisi `prof="tip-rumah"`, undo mengembalikan None, dan isian tetap muat di 380 px.
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan dengan pola lembar "Pertumbuhan" dan kolom opsional yang ada.
- [ ] **Step 4:** Jalankan `tests/test_excel_io.py tests/test_viewmodel.py tests/test_ui.py tests/test_document.py`; harus lolos.
- [ ] **Step 5:** Commit "Profil di Excel, CSV, dan panel properti".

### Task 4: Mesin deret waktu

**Files:**
- Create: `nusagrid/engine/timeseries.py`
- Test: `tests/test_timeseries.py` (baru), `tests/test_perf_pf.py` (tes slow)

**Interfaces:**
- Consumes: `solve_newton(..., v0=, enforce_q=)`, `branch_loading` (Task 1); `hourly`, `assigned`, `lookup`, `HOURS` (Task 2); `build_plan`, `slack_shares`, `load_zip`, `load_q`.
- Produces:
  - `PERIODS = (("day", "Hari", 24), ("week", "Minggu", 168), ("year", "Tahun", 8760))`
  - `@dataclass class TimeSeriesOptions`: `start: int = 0`, `hours: int = 24`, `pf: PowerFlowOptions = field(default_factory=PowerFlowOptions)`
  - `run_time_series(net, year, options=None, *, progress: Optional[Callable[[int, int], None]] = None, cancel: Optional[Callable[[], bool]] = None, now=None) -> Optional[TimeSeriesResult]`. Mengembalikan None bila dibatalkan.
  - `@dataclass class TimeSeriesResult`, dengan field:
    - `year`, `start`, `hours`;
    - `bus_ids: list`, `branch_keys: list`, `gen_ids: list`;
    - `vm: np.ndarray` (float32, jam × bus), `loading: np.ndarray` (float32, jam × cabang), `gen_p: np.ndarray` (float64, jam × pembangkit);
    - `load_mw`, `loss_mw`, `rest_mw` (slack/selisih) sebagai `np.ndarray` per jam, dan `ok: np.ndarray` (bool);
    - `profiles: dict` (`"load:<id>"` atau `"gen:<id>"` → (id profil, sumber));
    - `issues: list`, `assumptions: list`, `meta: dict` (`model_hash`, `engine` = "native", `elapsed_s`, `options`);
    - `status: str` ("ok" | "warning" | "error").
  - `ts_is_current(res, net, year, start, hours) -> bool`.

- [ ] **Step 1: Tulis tes gagal**
  - `test_satu_jam_sama_dengan_aliran_daya`: model dua pulau, satu beban ZIP, satu PLTS di bus PV non-slack, semua beban memakai satu profil model. Untuk jam t pada siang hari:
    - `vm[t]` dan `loading[t]` sama dengan `run_power_flow(net, year, PowerFlowOptions(level=prof[t], dispatch={pv: mw*pv[t]}, engine="native"))` dengan toleransi 1e-6 pu dan 1e-4 %;
    - `gen_p[t]` sama dengan P hasil aliran daya (1e-6 MW).
  - `test_awal_hangat_tidak_mengubah_hasil`: jam t dalam deret 24 jam sama dengan deret 1 jam yang dimulai di t (1e-6 pu).
  - `test_neraca_energi`: Σ energi pembangkit + rest = energi beban + rugi, per jam (1e-6 relatif) dan total.
  - `test_pv_di_bus_slack`: PLTS berprofil di bus slack bersama PLTU tanpa profil. Energi PLTS = mw × Σprofil, dan P PLTU = P slack − P PLTS. Tanpa PLTU, sisanya masuk `rest_mw`.
  - `test_model_contoh_tanpa_profil` (Review Focus 1): model contoh 24 jam berstatus bukan "error", tanpa NaN pada bus beroperasi, dan TS01 menyebut jumlah beban.
  - `test_pulau_tanpa_pembangkit` (Review Focus 2): PF06 ikut di `issues`, bus pulau itu NaN, dan pulau lain tetap terhitung.
  - `test_pv_berlebih_ts04` (Review Focus 4): PLTS 5× beban. TS04 muncul dengan jumlah jam > 0, semua jam `ok`, dan neraca energi tetap berlaku.
  - `test_jam_gagal_ts03`: beban diskalakan sangat tinggi hanya pada jam puncak profil model. TS03 menyebut jam itu, `ok` False di jam itu, dan jam lain `ok`.
  - `test_ts06_normalisasi`: profil model dengan maksimum 250 → hasil sama dengan profil /250, dan TS06 menyebut "250".
  - `test_dispatch_diabaikan_dicatat`: `opt.pf.dispatch` terisi → hasil tidak berubah, dan ada baris asumsi yang menyebut dispatch diabaikan. TS05 muncul bila model punya OLTC aktif.
  - `test_batal`: `cancel` bernilai True setelah 3 panggilan `progress` → None.
  - `test_kinerja_deret_waktu` (test_perf_pf, `slow`): `spread_2000` 8.760 jam ≤ 180 s; model contoh 24 jam ≤ 1 s.
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 4–7, 9, 10, dan 12. Statistik, cek silang, dan overlay dikerjakan di Task 5.
- [ ] **Step 4:** Jalankan `tests/test_timeseries.py` dan `tests/test_engine_run.py`; harus lolos. Jalankan tes slow hanya dengan listrik PLN (`powershell -c "(Get-CimInstance Win32_Battery).BatteryStatus"` = 2) dan catat waktunya di laporan.
- [ ] **Step 5:** Commit "Mesin deret waktu native per jam".

### Task 5: Statistik, cek silang, overlay, dan ekspor

**Files:**
- Modify: `nusagrid/engine/timeseries.py`, `nusagrid/engine/present_study.py`, `nusagrid/engine/export_study.py`
- Test: `tests/test_timeseries.py`, `tests/test_engine_present_study.py`, `tests/test_engine_export.py`

**Interfaces:**
- Consumes: `TimeSeriesResult` (Task 4), `status_voltage`, `status_loading`, `Limits`, `pp_pf.crosscheck`, `postprocess._crosscheck_issue`.
- Produces:
  - `TimeSeriesResult.bus_stats: dict[str, BusStat]`. `BusStat` berisi `vmin`, `vmin_h`, `vmax`, `vmax_h`, `h_low` (jam < `v_caution_low`), dan `h_high` (jam > `v_caution_high`).
  - `TimeSeriesResult.branch_stats: dict[str, BranchStat]`. `BranchStat` berisi `max_pct`, `max_h`, dan `h_over` (jam ≥ `load_alarm`).
  - `TimeSeriesResult.energy: EnergySummary` dengan field:
    - `load_mwh`, `loss_mwh`, `loss_pct`;
    - `gen_mwh: dict`, `type_mwh: dict`, `rest_mwh`;
    - `renewable_share`, `peak_mw`, `peak_h`, `failed_hours`.
  - `present_study.STUDIES` menjadi `(("pf", …), ("sc", …), ("ub", …), ("ts", "Deret waktu"))`.
  - `TsOverlay(result)`: antarmuka overlay yang sama dengan `UbOverlay` (`bus`, `site`, `branch`, `bus_status`, `branch_status`).
    - Status bus = yang terburuk dari `status_voltage(vmin)` dan `status_voltage(vmax)`. Status cabang = `status_loading(max_pct)`.
    - Label bus memuat tegangan terburuk dan jumlah jam di luar batas; label cabang memuat pembebanan maksimum.
  - `ts_headline(res) -> str`.
  - `export_ts_workbook(res, net, path, title="", variant_name="") -> None`, dengan lembar Ringkasan, Bus, Cabang, Energi pembangkit, Profil dipakai, Temuan, dan Asumsi.

- [ ] **Step 1: Tulis tes gagal**
  - `test_statistik_bus_cabang`: deret buatan dengan profil yang diketahui. Vmin, jamnya, `h_low` (dihitung manual dari matriks), `max_pct`, dan `h_over` cocok, dan jam gagal tidak ikut dihitung.
  - `test_ringkasan_energi`: `loss_pct` = rugi/beban×100, `peak_h` = argmax `load_mw`, dan `renewable_share` mengikuti Ketetapan 10.
  - `test_cek_silang_jam_puncak_dan_lembah` (`needs_pp`): `meta["crosscheck"]` memuat dua jam itu dan lolos pada model contoh. Selisih yang dipaksa (memalsukan V) memberi PF15 dengan jam di detail.
  - `test_overlay_deret_waktu`: `TsOverlay` pada hasil dengan bus Vmin 0,93 memberi status "caution". Label memakai koma desimal, dan bus tanpa hasil memberi None.
  - `test_ekspor_deret_waktu`: berkas punya tujuh lembar dengan nama di atas, angka energi sama dengan `EnergySummary`, dan baris TS01 ada di Temuan.
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 8 dan 11. Statistik dihitung tervektor dengan numpy (nanmin/nanargmin atas baris `ok`).
- [ ] **Step 4:** Jalankan `tests/test_timeseries.py tests/test_engine_present_study.py tests/test_engine_export.py`; harus lolos.
- [ ] **Step 5:** Commit "Deret waktu: statistik, cek silang, overlay, ekspor".

### Task 6: Halaman studi "Deret waktu", utas latar, dan dokumentasi

**Files:**
- Modify: `nusagrid/ui/state.py`, `nusagrid/ui/right_panel.py` (`TimeSeriesPage(StudyPage)`, `StudyBar`), `nusagrid/ui/main_window.py` (ekspor hasil bila diperlukan), `README.md`, `docs/Catatan-Desain.md` (§22 baru)
- Test: `tests/test_ui_studies.py`, `tests/test_ui_result_export.py`

**Interfaces:**
- Consumes: `run_time_series`, `TimeSeriesOptions`, `PERIODS`, `ts_is_current`, `TsOverlay`, `ts_headline`, `export_ts_workbook`, `hour_index`, `hour_label`.
- Produces (UiState):
  - field `ts_result`, `ts_period` (`"day"` | `"week"` | `"year"`, bawaan "day"), `ts_date: tuple` (bulan, hari; bawaan (1, 15)), dan `ts_running: bool`;
  - metode `run_time_series()`, `cancel_time_series()`, dan `ts_status() -> str`;
  - `study_status`, `study_result`, `canvas_view`, dan `run_study` mengenal `"ts"`.

- [ ] **Step 1: Tulis tes gagal** (offscreen)
  - `test_halaman_deret_waktu_hitung`:
    - memilih chip "Deret waktu", periode Hari, lalu Hitung;
    - menunggu sinyal selesai (`qtbot`-less: putar `QCoreApplication.processEvents` sampai `ts_running` False, batas 10 s);
    - kartu ringkasan menampilkan energi dengan koma desimal, dan overlay kanvas aktif.
  - `test_deret_waktu_tidak_memblok`: selama hitungan Minggu pada model contoh, setiap `processEvents` kembali dalam ≤ 200 ms (catat selang terbesar).
  - `test_batal_dan_edit_saat_hitung` (Review Focus 5):
    - batal saat berjalan → `ts_result` tetap hasil lama dan ada pesan "dibatalkan";
    - mengedit beban saat berjalan → hasil yang datang ber-`ts_status()` "stale";
    - menekan Hitung dua kali tidak memulai dua utas.
  - `test_bar_studi_muat_380`: empat chip studi muat di lebar panel 380 px, tanpa terpotong dan tanpa gulir horizontal.
  - `test_ekspor_hasil_deret_waktu` (test_ui_result_export): aksi ekspor pada halaman ts menulis berkas lewat `export_ts_workbook` (dialog berkas di-mock seperti tes ekspor lain).
- [ ] **Step 2:** Jalankan; tes harus gagal.
- [ ] **Step 3:** Implementasikan sesuai Ketetapan 3 dan 13.
  - Tata letak halaman: pilihan periode (chip Hari/Minggu/Tahun), tanggal mulai (dua kotak bulan/hari, nonaktif untuk Tahun), Hitung/Batal, dan bilah progres.
  - Kartu ringkasan: energi beban, rugi (MWh, %), porsi terbarukan, puncak beserta jamnya (`hour_label`), dan jam gagal ditandai bila > 0.
  - Tabel 10 bus terburuk (jam di luar batas, lalu Vmin) dan 10 cabang terburuk (jam di atas batas, lalu maks %).
  - Lalu temuan dan asumsi.
  - Dokumentasi: README mendapat bagian "Deret waktu" (cara memakai dan lembar Profil). Catatan-Desain §22 memuat angka profil tipikal beserta faktor beban dan faktor kapasitasnya, Ketetapan 1–13 rencana ini, dan hasil ukur kinerja dari laporan Task 4.
- [ ] **Step 4:** Jalankan `tests/test_ui_studies.py tests/test_ui_result_export.py tests/test_ui.py tests/test_ui_overlay.py`; harus lolos.
- [ ] **Step 5:** Commit "Halaman studi Deret waktu dengan hitungan latar dan dokumentasi".

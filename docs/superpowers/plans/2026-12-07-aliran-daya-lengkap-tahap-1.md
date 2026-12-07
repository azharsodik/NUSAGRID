# Aliran daya lengkap, tahap 1 (data dan mesin utama): rencana implementasi

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Aliran daya memakai data peralatan lengkap dan menghitung dengan pandapower sebagai mesin
utama. Data yang dipakai: kapasitansi saluran, R dan magnetisasi trafo, tap tetap dan rating belitan,
setpoint dan batas Q pembangkit, kV desimal, 50/60 Hz. Mesin native tetap ada sebagai cek silang dan
cadangan.

**Architecture:**
- `convert.build_plan` tetap menyusun pulau, pembagian beban, dan `PFCase`. `PFCase` sekarang memuat
  `b` dan `g` cabang, tap, pergeseran fasa, `vm_set` per bus, serta batas Q per bus.
- Mesin pandapower baru (`engine/pp_pf.py`) membangun jaringan pandapower **per elemen** dari
  `IslandPlan`, lalu menjalankan `runpp` dengan batas Q.
- Keadaan akhirnya (bus PV yang mentok di batas Q menjadi PQ) dihitung ulang dengan native NR sebagai
  cek silang.
- `postprocess.assemble` tetap satu-satunya jalur penyusun hasil.

**Tech Stack:** Python 3.13 (`.venv\Scripts\python`), numpy/scipy, pandapower 3.5.6 (opsional),
PySide6, openpyxl, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-aliran-daya-lengkap-design.md`. Rencana ini mencakup
bagian 15 butir 1, ditambah ketetapan bagian 18.

## Global Constraints

- Semua tes yang ada tetap lulus, dengan perintah `.venv\Scripts\python -m pytest -q`. Tes yang
  memeriksa angka hasil model contoh boleh diperbarui **hanya** karena R trafo tipikal 0,3 % atau
  batas Q. Alasannya ditulis sebagai komentar di tes (spec §18.2).
- Kolom model baru bersifat opsional, dan kosong berarti perilaku lama atau nilai tipikal yang
  dicatat. Kunci baru masuk `OPTIONAL_KEYS`, sehingga `model_hash` model lama **tidak berubah**.
- `f_hz` hanya ditulis ke `to_dict()` bila tidak sama dengan 50.
- File `.xlsx` yang dibuat versi sekarang tetap terbuka tanpa galat.
- pandapower tetap opsional. Tanpa pandapower, aliran daya berjalan dengan mesin native; tes yang
  butuh pandapower memakai `pytest.mark.skipif(not available())`.
- Pesan pandapower tidak pernah tampil mentah di kartu atau banner. Pesan aslinya masuk log solver.
- Teks antarmuka dan temuan berbahasa Indonesia, mengikuti gaya yang ada.
- Batas lolos cek silang: |ΔV| ≤ 1e-6 pu dan selisih sudut ≤ 1e-4°.
- Nilai tipikal batas Q:
  - mesin sinkron: Qmax = Sn·sin(acos 0,85), Qmin = −0,3·Sn;
  - inverter (`solar`, `wind`, `bess`): ±0,33·Sn;
  - impor: tanpa batas.
  - Sn diambil dari `pp_net.machine_sn`.
- R trafo kosong diisi `Typicals.trafo_vkr` = 0,3 % (dibatasi `≤ 0,5·vk`). Pemakaiannya dicatat.
- pandapower dijalankan dengan `trafo_model="pi"`, `calculate_voltage_angles=True`, `numba=False`,
  dan `init="flat"`.
- Ujung `f` cabang trafo di `PFCase` adalah sisi tap.
- Kode temuan baru:

  | Kode | Tingkat | Arti |
  |---|---|---|
  | PF14 | info | Pembangkit pada batas Q |
  | PF15 | caution | Cek silang tidak cocok |
  | PF16 | caution | Batas Q tidak diberlakukan karena tanpa pandapower |
  | PF18 | info | Nilai tipikal dipakai, sama dengan SC01/UB03 |
  | PF19 | caution | `vset` berbeda di satu bus |
  | PF20 | caution | `p` pembangkit melebihi kapasitas |

  PF17 dicadangkan untuk tahap 3.
- Commit diakhiri `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Rulings saat menyusun rencana

- **PF18 bertingkat `info`, bukan `caution` seperti tabel spec §11.**
  - Alasan: setara dengan SC01/UB03, dan model contoh tidak punya `vkr` maupun batas Q. Dengan
    `caution`, setiap hitungan memunculkan belasan peringatan yang menenggelamkan temuan nyata.
  - Bila keliru: pengguna kurang melihat bahwa nilai tipikal dipakai. Mudah dinaikkan nanti.
- **Magnetisasi trafo masuk sebagai `g` dan `b` cabang (larik baru `PFCase.g`), bukan sebagai shunt bus.**
  - Alasan: pandapower memperlakukan magnetisasi sisi `f` dibagi tap². Hanya model cabang yang bisa
    sama persis.
- **Batas tegangan per bus (`vmin`/`vmax`, spec §9.2) tidak masuk tahap 1.** Butir itu tidak ada di
  daftar tahap 1 pada §15.

## Review Focus

1. **Model lama tanpa kolom baru.** Hasilnya harus berbeda hanya karena R trafo tipikal dan batas Q.
   Tidak boleh ada perubahan lain, misalnya tap 1,0 yang menjadi 0, atau shift yang menjadi NaN.
   Dikunci di Task 4.
2. **Trafo dengan `kv_hv`/`kv_lv` terbalik terhadap bus ujungnya.** Pemilihan sisi tinggi mengikuti
   rating. Bila `kv_hv` < `kv_lv`, muncul PF01, dan tidak boleh ada crash atau rasio negatif.
   Dikunci di Task 4.
3. **Pulau dengan semua pembangkit PV mentok di batas Q, atau bus slack tanpa pembangkit PV lain.**
   Hasil tetap tersusun, dan PF14 muncul per pembangkit. Dikunci di Task 6.
4. **pandapower gagal atau tidak konvergen di satu pulau.** Pulau lain tetap dihitung, dan pesannya
   diterjemahkan (PF07, dengan pesan asli di log). Dikunci di Task 6.
5. **kV desimal (0,4; 13,8; 34,5) di tampilan.** Teks tidak boleh dibulatkan menjadi "14 kV", dan
   warna kanvas mengikuti kelas terdekat. Dikunci di Task 2.

---

### Task 1: Model data dan Excel: kolom baru, kV desimal, frekuensi

**Files:**
- Modify: `nusagrid/core/model.py`: `Bus.kv`, `Trafo`, `Gen`, `Network`, `OPTIONAL_KEYS`,
  `to_dict`, `from_dict`, `clone`
- Modify: `nusagrid/core/excel_io.py`: `TABLE_COLS`, `_build` (cek enum kV di baris 444 dan 472),
  `_write_info`, `import_workbook`
- Modify: `nusagrid/core/constants.py`: `KVS` menjadi daftar saran
- Test: `tests/test_excel_io.py`, `tests/test_model_fields.py` (baru)

**Interfaces:**
- Produces:
  - `Bus.kv: float`
  - `Trafo` mendapat field opsional (`Optional[float]`, kecuali disebut lain), bawaan `None`:
    - `kv_hv`, `kv_lv`
    - `pfe` (kW), `i0` (%)
    - `tap_side: Optional[str]` (`"hv"`/`"lv"`)
    - `tap_pos`, `tap_neutral`, `tap_min`, `tap_max`, `tap_step` (%), `shift` (°)
  - `Gen` mendapat field opsional: `p` (MW), `vset` (pu), `qmin`, `qmax` (Mvar)
  - `Network.f_hz: float = 50.0`, ditulis ke `to_dict()` sebagai kunci `"f_hz"` hanya bila ≠ 50 dan
    dibaca oleh `from_dict`
  - `KVS = (500, 275, 150, 70, 20)`, hanya sebagai saran

- [ ] **Step 1: Write the failing tests** in `tests/test_model_fields.py`:

```python
def test_kolom_baru_kosong_tidak_mengubah_sidik_model():
    net = sample_network()
    before = model_hash(net)
    net2 = Network.from_dict(net.to_dict())
    assert model_hash(net2) == before and "f_hz" not in net.to_dict()

def test_frekuensi_60_masuk_kamus_dan_sidik():
    net = sample_network(); h50 = model_hash(net)
    net.f_hz = 60.0
    assert net.to_dict()["f_hz"] == 60.0 and model_hash(net) != h50
    assert Network.from_dict(net.to_dict()).f_hz == 60.0

def test_kv_desimal_dan_field_trafo_pembangkit_bolak_balik():
    net = sample_network()
    net.buses[0].kv = 13.8
    t = net.trafos[0]; t.kv_hv, t.kv_lv, t.tap_side, t.tap_pos, t.tap_step = 154.0, 20.0, "hv", 2, 1.25
    g = net.gens[0]; g.p, g.vset, g.qmin, g.qmax = 40.0, 1.02, -10.0, 25.0
    back = Network.from_dict(net.to_dict())
    assert back.buses[0].kv == 13.8 and back.trafos[0].tap_side == "hv" and back.gens[0].qmax == 25.0
```

  Pakai helper model contoh yang sudah dipakai tes lain (`nusagrid.core.sample`). `model_hash` berasal
  dari `nusagrid.engine.postprocess`.

  Di `tests/test_excel_io.py`, tambahkan tes berikut:
  - `test_excel_bolak_balik_kolom_baru`: simpan model dengan `kv` 13,8, `f_hz` 60, dan field trafo
    serta pembangkit terisi, lalu buka lagi. Semua nilainya sama.
  - `test_excel_kv_di_luar_daftar_diterima`: bus 33 kV terbaca tanpa issue `error`.
  - `test_excel_lama_tanpa_kolom_baru_terbuka`: berkas yang ditulis tanpa kolom baru terbaca, dan
    semua field baru bernilai `None`.

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_model_fields.py tests/test_excel_io.py -q`.
  Expected: FAIL (field atau atribut tidak ada).

- [ ] **Step 3: Implement.**
  - Tambahkan field di `model.py` dan semua kunci baru ke `OPTIONAL_KEYS`. `f_hz` ditangani terpisah
    di `to_dict`/`from_dict`.
  - Di `excel_io`:
    - kolom kV bertipe `"float"`, dengan `enum` tetap dari `KVS` sebagai daftar isian Excel;
    - hapus penolakan "tidak didukung", ganti dengan issue `error` hanya bila kV ≤ 0;
    - tambah kolom baru, dengan judul Indonesia yang mengikuti gaya, misalnya "Rating sisi tinggi (kV)",
      "Sisi tap", "Posisi tap", "Langkah tap (%)", "P terjadwal (MW)", "Setpoint tegangan (pu)",
      "Q min (Mvar)", "Q maks (Mvar)", "Pfe (kW)", "i0 (%)", "Geser fasa (°)";
    - `tap_side` memakai enum `("hv", "lv")`;
    - Info mendapat baris `("Frekuensi (Hz)", net.f_hz)`, dan `import_workbook` membacanya. Kosong
      berarti 50.

- [ ] **Step 4: Run** perintah yang sama, lalu seluruh suite. Expected: PASS.

- [ ] **Step 5: Commit** `git commit -m "Model: kV desimal, frekuensi, data tap dan operasi pembangkit"`.

### Task 2: kV desimal di seluruh tampilan dan validasi

**Files:**
- Modify: `nusagrid/fmt.py` (fungsi baru), `nusagrid/ui/canvas.py:29-33`
- Modify: `nusagrid/core/viewmodel.py`: chip kV (baris 303), teks kV (baris 94, 103, 120, 319, 323,
  351, 372-391, 413)
- Modify: `nusagrid/core/validate.py:134,162` dan `nusagrid/engine/convert.py:164`: perbandingan kV
- Modify: teks `fm(..kv, 0)` di `engine/overlay.py:140`, `engine/postprocess.py:166`,
  `engine/present_study.py:135,152,325,330,469`, `engine/export.py:129`
- Test: `tests/test_fmt.py`, `tests/test_viewmodel.py`, `tests/test_validate.py`

**Interfaces:**
- Produces:
  - `fmt.kv_text(kv) -> str`: tanpa desimal bila bulat, selain itu sampai 2 desimal tanpa nol di
    belakang. Contoh: `150` → `"150"`, `13.8` → `"13,8"`, `0.4` → `"0,4"`.
  - `fmt.same_kv(a, b) -> bool`: `abs(a - b) <= 1e-6 * max(abs(a), abs(b), 1)`.
  - `canvas.kv_color(kv: float)`: memakai token kelas terdekat dari `KV_TOKEN` (jarak relatif
    `|log(kv / k)|`). kV < 1 memakai `"kv-lv"`.
  - Chip kV di panel properti tetap menawarkan `KVS`, ditambah kV bus saat ini bila tidak ada di
    daftar. Bila kontrol chip tidak bisa diketik bebas, ubah field kV menjadi `"num"` dengan satuan
    `"kV"`. Pilihannya diserahkan ke pembangun.

- [ ] **Step 1: Write the failing tests:**
  - `test_kv_text`, dengan asersi untuk 150, 13.8, 0.4, dan 34.5 (`"34,5"`);
  - `test_kv_color_kelas_terdekat`: 138 → warna `kv-150`; 0,4 → `kv-lv`;
  - `test_validasi_kv_desimal_sama_tidak_temuan`: saluran dan bus 13,8 kV tanpa temuan V03 atau PF02;
  - `test_deskripsi_bus_kv_desimal`: subjudul memuat `"13,8 kV"`.
- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_fmt.py tests/test_viewmodel.py tests/test_validate.py -q`.
  Expected: FAIL.
- [ ] **Step 3: Implement.** Semua teks kV memakai `kv_text`, dan semua perbandingan kV memakai
  `same_kv`.
- [ ] **Step 4: Run** perintah yang sama, lalu seluruh suite. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Tampilan dan validasi untuk kV desimal"`.

### Task 3: PFCase dan admitansi: konduktansi cabang dan batas Q per bus

**Files:**
- Modify: `nusagrid/engine/schema.py` (`PFCase`), `nusagrid/engine/admittance.py`,
  `nusagrid/engine/external.py` (`case_to_ppc`)
- Modify: `tests/engine_cases.py` (`load_case`, `two_bus`, dan pembuat kasus lain)
- Test: `tests/test_engine_solver.py`

**Interfaces:**
- Produces:
  - `PFCase` mendapat tiga field **dengan bawaan**, sehingga semua pemanggil posisional tetap berjalan:
    - `g: np.ndarray`: konduktansi shunt total cabang (pu); `None` berarti nol;
    - `qmin`, `qmax: np.ndarray`: batas Q per bus (MVA); `None` berarti ±inf.
  - `__post_init__` mengisi bawaan dan memeriksa dimensinya.
  - `build_admittance`: `ytt = ys + (g + 1j*b)/2`, dan `yff = ytt/|a|²`. Rumus lain tidak berubah.
  - `case_to_ppc`: `QMAX` dan `QMIN` dari batas per bus. Bila ada `g`, adapter ppc melempar
    `EngineError("konduktansi cabang tidak didukung adapter ppc")`. Adapter ppc hanya dipakai untuk
    kasus uji lama.

- [ ] **Step 1: Write the failing tests** in `tests/test_engine_solver.py`:

```python
def test_konduktansi_cabang_masuk_diagonal():
    case = two_bus(10.0)  # lalu ganti larik g menjadi [0.02]
    Y, _, _ = build_admittance(replace_g(case, [0.02]))
    assert abs(Y[1, 1].real - (1/(case.r[0]+1j*case.x[0])).real - 0.01) < 1e-12

def test_bawaan_g_dan_batas_q():
    case = two_bus(10.0)
    assert case.g.tolist() == [0.0] and np.all(np.isinf(case.qmax))
```

  `replace_g` adalah helper kecil di `engine_cases.py` yang membuat `PFCase` baru dengan `g` diganti.

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_engine_solver.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Field baru diletakkan setelah `shift`, dengan `field(default=None)`.
- [ ] **Step 4: Run** seluruh suite. Expected: PASS, dan hasil lama tidak berubah.
- [ ] **Step 5: Commit** `git commit -m "PFCase: konduktansi cabang dan batas Q per bus"`.

### Task 4: Konverter: C saluran, R/tap/magnetisasi trafo, P/Vset/Q pembangkit

**Files:**
- Modify: `nusagrid/engine/convert.py`: `RULES`, `_assumptions`, `_check_data`, `build_plan`
  (bagian dispatch, tipe bus, larik bus, dan cabang), `GenSlot`, `IslandPlan`
- Modify: `nusagrid/engine/typical.py` (fungsi batas Q tipikal), `nusagrid/engine/schema.py`
  (`PowerFlowOptions`)
- Test: `tests/test_engine_convert.py`

**Interfaces:**
- Consumes: field Task 1, `PFCase.g`/`qmin`/`qmax` dari Task 3, `pp_net.machine_sn`,
  `typical.Typicals`, `TypicalLog`.
- Produces:
  - `Typicals.q_limits(g, typ, log) -> tuple[float, float]` (Mvar), dengan nilai dari Global
    Constraints. Impor mengembalikan `(-inf, inf)`.
  - `PowerFlowOptions`:
    - `enforce_q_limits: bool = True`
    - `crosscheck: bool = True`
    - `engine: Optional[str] = None` (`None` berarti pandapower bila tersedia)
  - `GenSlot` mendapat `vset: float`, `qmin: float`, `qmax: float`, `regulating: bool` (pembangkit
    di bus REF atau PV).
  - `IslandPlan` mendapat:
    - `typicals: TypicalLog`;
    - `trafo_meta: list`: per cabang trafo `(hv_is_f: bool, tap_pos: Optional[float])`, sejajar
      dengan `branches`; saluran bernilai `None`.
  - `Plan.f_hz: float`.
  - Rumus (basis `opt.base_mva`, `zb = kv_bus_f² / base`):
    - **Saluran**:
      - `b = 2π·f·c·1e-9·len·ckt·zb`;
      - `c` kosong berarti 0, dan jumlah saluran tanpa C dicatat di asumsi.
    - **Trafo**:
      - Sisi tinggi: bus yang kV-nya cocok dengan `kv_hv`, atau bus dengan kV terbesar bila kosong.
      - `kv_hv`/`kv_lv` kosong berarti kV bus. `kv_hv < kv_lv` berarti PF01 ("rating belitan terbalik").
      - Ujung `f` = sisi tap (`tap_side` kosong berarti `"hv"`).
      - Impedansi dirujuk ke sisi rendah dengan rating `kv_lv` terhadap kV bus sisi rendah:
        `z = (vkr + j·√(vk² − vkr²))/100 · (kv_lv/kv_bus_lv)² · base/mva`.
      - Rasio: `n = (kv_hv·(1 + s_hv)/kv_bus_hv) / (kv_lv·(1 + s_lv)/kv_bus_lv)`, dengan
        `s = tap_step/100·(tap_pos − tap_neutral)` pada sisi tap dan 0 di sisi lain. Kosong berarti 0.
      - `tap` di `PFCase` = n bila `f` di sisi tinggi, atau 1/n bila `f` di sisi rendah.
      - `shift` = `shift` trafo (kosong berarti 0).
      - Magnetisasi, basis trafo lalu dikali `mva/base`: `gm = pfe/1000/mva`,
        `bm = −√(max(0, (i0/100)² − gm²))`, masuk `g` dan `b` cabang.
      - Rumus rasio dan penempatan magnetisasi **harus sama dengan pandapower**. Tes Task 6
        (`test_trafo_off_nominal_cocok_pandapower`, kedua sisi tap) adalah hakimnya. Bila rumus di atas
        berbeda dari pandapower, sesuaikan rumus sampai tes itu lulus, dan tulis rumus final di
        docstring.
    - **Pembangkit**:
      - `p` terisi berarti tetap (sama dengan mekanisme `opt.dispatch` yang sudah ada, dengan
        `opt.dispatch` tetap menang bila keduanya ada); PF20 bila `p > mw`.
      - `vset` bus = `vset` pembangkit regulasi dengan `mw` terbesar (kosong berarti
        `opt.vm_setpoint`); PF19 bila ada `vset` berbeda.
      - `qmin`/`qmax` bus = jumlah dari pembangkit regulasi di bus PV. Bus REF tanpa batas.
      - `qmin`/`qmax` kosong diisi dari `Typicals.q_limits` dan dicatat.
  - Asumsi lama tentang "pengisian saluran diabaikan", "R diabaikan; rasio nominal", dan "batas daya
    reaktif tidak diberlakukan" diganti dengan teks yang menjelaskan perilaku baru, termasuk jumlah
    elemen yang memakai nilai tipikal.

- [ ] **Step 1: Write the failing tests** in `tests/test_engine_convert.py`:

```python
def test_kapasitansi_saluran_jadi_b():          # C 10 nF/km, 100 km, 150 kV, 1 sirkuit, 50 Hz -> b 0.0706858 pu
def test_kapasitansi_60hz():                    # sama, f_hz 60 -> b 0.0848230 pu
def test_r_trafo_dari_vkr_dan_tipikal():        # vk 12, vkr 0.3, 60 MVA -> r 0.005, x 0.1999375; vkr kosong -> r 0.3/100*100/60 dan typicals mencatat Vkr
def test_tap_hv_rasio():                        # tap_side hv, step 1.25, pos 2, neutral 0 -> tap 1.025
def test_rating_belitan_off_nominal():          # kv_hv 154 pada bus 150 -> tap 154/150
def test_rating_belitan_terbalik_pf01():        # kv_hv 20, kv_lv 150 -> PF01, plan.blocked
def test_magnetisasi_masuk_g_dan_b_cabang():    # pfe 60 kW, i0 0.5 %, 60 MVA, basis 100 -> g 0.0006, b -0.0029394 (= -sqrt(0.005**2-0.001**2)*0.6)
def test_p_terjadwal_dari_model():              # p 30 pada pembangkit non-slack -> GenSlot.p 30, fixed True
def test_p_melebihi_kapasitas_pf20():
def test_vset_konflik_pf19_pakai_terbesar():
def test_batas_q_tipikal_dan_dijumlah_per_bus(): # sinkron 85 MW -> Sn 100, Qmax 52.68, Qmin -30
def test_model_lama_hanya_berubah_r_trafo():     # sample: semua tap 1.0, shift 0, g 0, b saluran 0 (sample tanpa C); r trafo = tipikal
```

  Setiap baris di atas ditulis sebagai tes lengkap, dengan asersi toleransi `1e-9` pada angka yang
  disebut.

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_engine_convert.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** sesuai Interfaces. Pertahankan urutan cabang yang sama dengan
  `Network.links()`.
- [ ] **Step 4: Run** seluruh suite. Tes angka model contoh yang berubah karena R trafo diperbarui,
  dengan komentar `# R trafo tipikal 0,3 % (spec §18.2)`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Konverter: kapasitansi, R dan tap trafo, setpoint dan batas Q pembangkit"`.

### Task 5: Hasil: data pembangkit, tap, cek silang, temuan baru

**Files:**
- Modify: `nusagrid/engine/schema.py`: `GenResult`, `BranchResult`, `RawSolution`
- Modify: `nusagrid/engine/postprocess.py`: `_solved_island`, `assemble`
- Test: `tests/test_engine_run.py`

**Interfaces:**
- Consumes: `IslandPlan.typicals`, `trafo_meta`, dan `GenSlot.qmin`/`qmax`/`vset` dari Task 4.
- Produces:
  - `GenResult` mendapat:
    - `q_min: float`, `q_max: float`;
    - `at_q_limit: str = ""` (`"max"`, `"min"`, atau `""`);
    - `vset: Optional[float] = None`.
  - `BranchResult` mendapat `tap_pos: Optional[float] = None`.
  - `RawSolution` mendapat:
    - `limited: dict = {}`: indeks bus → `"max"`/`"min"`, untuk bus PV yang dihitung sebagai PQ
      karena batas Q;
    - `crosscheck: Optional[dict] = None`: `{"dv_pu", "dva_deg", "bus", "ok", "engine"}`.
  - `assemble`:
    - menulis PF14 per pembangkit di bus yang `limited`;
    - menulis PF15 bila `crosscheck["ok"]` salah, dengan menyebut bus dan selisihnya;
    - menulis PF18 per elemen di `typicals` (pola sama dengan SC01);
    - mengisi `meta["engine"]`, `meta["crosscheck"]`, dan `meta["options"]` (memuat
      `enforce_q_limits`, `f_hz`).
  - Q per pembangkit di bus regulasi dibagi pro rata kapasitas, seperti sekarang.

- [ ] **Step 1: Write the failing tests:**
  - `test_hasil_pembangkit_memuat_batas_q`: model contoh dengan native → setiap `GenResult` punya
    `q_min < q_max`;
  - `test_pf14_dari_raw_limited`: buat `RawSolution` dengan `limited={i: "max"}` lewat mesin palsu
    yang dipasang ke `run_power_flow(engine=obj)` → PF14 muncul dan `at_q_limit == "max"`;
  - `test_pf15_saat_cek_silang_gagal`: mesin palsu mengembalikan `crosscheck` dengan `ok=False` →
    PF15 berisi kode bus;
  - `test_pf18_nilai_tipikal`: trafo tanpa `vkr` → PF18 tingkat info.
- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_engine_run.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** seluruh suite. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Hasil aliran daya: batas Q, tap, cek silang, dan temuan PF14-PF20"`.

### Task 6: Mesin pandapower per elemen, cek silang native, mesin bawaan

**Files:**
- Create: `nusagrid/engine/pp_pf.py`
- Modify: `nusagrid/engine/pp_net.py`:
  - `empty(base_mva, f_hz=50.0)`;
  - `add_line` (`c` sudah dipakai);
  - `add_trafo` (tap, `kv_hv`/`kv_lv`, `pfe`, `i0`, `shift`; argumen baru dengan bawaan supaya hubung
    singkat dan tak seimbang tidak berubah)
- Modify: `nusagrid/engine/external.py`: `PandapowerEngine` memakai `pp_pf`
- Modify: `nusagrid/engine/manager.py`: mesin bawaan dan panggilan per pulau
- Test: `tests/test_engine_pp_pf.py` (baru)

**Interfaces:**
- Consumes: `IslandPlan` (Task 4), `RawSolution.limited`/`crosscheck` (Task 5),
  `native.solve_newton(case, tol, max_iter)`.
- Produces:
  - `pp_pf.build_island_net(isl: IslandPlan, net: Network, plan: Plan) -> PPNet`:
    - bus model;
    - saluran;
    - trafo (`pp_net.add_trafo` dengan data lengkap);
    - beban (`create_load`, P/Q dari `isl.loads`);
    - shunt kapasitor (`create_shunt`, `q_mvar = −mvar`);
    - satu `create_ext_grid` di bus slack (`vm_pu` = vset bus);
    - satu `create_gen` per bus PV (P total, `vm_pu`, `min_q_mvar`, `max_q_mvar`);
    - `create_sgen` untuk pembangkit di bus PQ.
  - `pp_pf.solve_island(isl, net, plan, tol, max_iter) -> RawSolution`:
    - menjalankan `runpp(..., enforce_q_lims=plan.options.enforce_q_limits, trafo_model="pi",
      init="flat", calculate_voltage_angles=True, numba=False, tolerance_mva=tol,
      max_iteration=max_iter)` di dalam `pp_net.quiet()`;
    - mengembalikan `v` dalam urutan `isl.case.bus_ids`;
    - `limited`: bus PV dengan |q − batas| ≤ 1e-6 Mvar.
    - Kegagalan dan tidak konvergen menghasilkan `RawSolution(False, …, message="pandapower tidak
      konvergen")`, dengan pesan asli di `log`.
  - `pp_pf.final_case(case: PFCase, limited: dict, q_at: dict) -> PFCase`: bus `limited` menjadi PQ
    dengan `qd -= q_at[i]`.
  - `pp_pf.crosscheck(case, raw: RawSolution, tol, max_iter) -> dict`: `solve_newton(final_case(...))`
    lalu bandingkan.
  - `manager.run_power_flow`:
    - `engine=None` berarti `opt.engine`, atau `"pandapower"` bila tersedia, atau `"native"` bila tidak;
    - bila mesin punya `solve_island`, mesin dipanggil per pulau dengan `(isl, net, plan, tol, max_iter)`;
    - setelah pulau yang `limited` diselesaikan, `isl.case` diganti `final_case` sebelum `assemble`,
      sehingga aliran dihitung dari tipe bus akhir;
    - `opt.crosscheck` dijalankan untuk mesin non-native.
  - Mesin native dengan `enforce_q_limits=True` menambah PF16 sekali per hitungan, dengan teks yang
    menyebut cara memasang pandapower.

- [ ] **Step 1: Write the failing tests** in `tests/test_engine_pp_pf.py` (semuanya `needs_pp`, kecuali
  yang terakhir):

```python
def test_model_contoh_pandapower_cocok_native():           # enforce_q_limits False: |dV| <= 1e-6 terhadap engine="native"
def test_kapasitansi_saluran_cocok_native():               # model kecil 2 bus 150 kV, C terisi
def test_trafo_off_nominal_cocok_pandapower():             # parametrize tap_side hv/lv, kv_hv 154, tap_pos 2, step 1.25, pfe, i0, shift 30: cek silang ok
def test_batas_q_menjadikan_pq_dan_pf14():                 # pembangkit PV dengan qmax 5 Mvar pada beban reaktif besar -> limited, PF14, cross-check ok
def test_semua_pv_mentok_tetap_tersusun():                 # Review Focus 3
def test_satu_pulau_gagal_pulau_lain_tetap():              # Review Focus 4: pulau beban sangat besar tidak konvergen -> PF07 pesan Indonesia, pulau lain solved
def test_frekuensi_60_ke_pandapower():                     # net.f_hz 60 -> hasil sama dengan native (b 60 Hz)
def test_mesin_bawaan_pandapower_bila_ada(): ...
def test_tanpa_pandapower_native_dan_pf16(monkeypatch):    # PandapowerEngine.available -> False; hasil ada, PF16 muncul sekali
```

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_engine_pp_pf.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** Bila `test_trafo_off_nominal_cocok_pandapower` gagal karena konvensi
  rasio atau magnetisasi, sesuaikan rumus di `convert.py` (Task 4), bukan toleransinya.
- [ ] **Step 4: Run** seluruh suite (termasuk `test_engine_shortcircuit.py` dan
  `test_engine_unbalanced.py`, yang memakai `add_trafo`). Tes UI yang menghitung angka model contoh
  dan berubah karena batas Q diperbarui, dengan komentar `# batas Q aktif (spec §18.2)`.
  Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "pandapower per elemen sebagai mesin utama aliran daya, dengan cek silang native"`.

### Task 7: Panel properti: data baru dan kelompoknya

**Files:**
- Modify: `nusagrid/core/viewmodel.py` (`SPEC`, `describe`), panel properti di
  `nusagrid/ui/right_panel.py`
- Test: `tests/test_viewmodel.py`, `tests/test_ui.py`

**Interfaces:**
- Produces: `SPEC` mendapat field baru:
  - saluran: `c` ("C", nF/km);
  - trafo:
    - `kv_hv`/`kv_lv` ("Rating sisi tinggi" dan "Rating sisi rendah", kV);
    - `vkr` (%);
    - `pfe` (kW), `i0` (%);
    - `tap_side` (chips hv/lv), `tap_pos`, `tap_min`, `tap_max`, `tap_neutral`, `tap_step` (%);
    - `shift` (°);
  - pembangkit: `p` (MW), `vset` (pu), `qmin`, `qmax` (Mvar).
- Field yang berurutan dikelompokkan dengan judul "Tap" (trafo) dan "Operasi" (pembangkit). Bentuknya:
  baris SPEC khusus `("—", "Tap", "head", 0, "")` yang digambar sebagai judul overline, atau cara lain
  yang setara. Pilihannya diserahkan ke pembangun.

- Frekuensi proyek (50/60 Hz) dapat diubah dari antarmuka sebagai perintah undo:
  `Document.set_frequency(f_hz: float) -> bool`. Kontrolnya berupa dua chip "50 Hz" dan "60 Hz".
  Letaknya di panel properti saat tidak ada elemen terpilih, atau di tempat setara yang sudah
  menampilkan info model. Pilihannya diserahkan ke pembangun.

- [ ] **Step 1: Write the failing tests:**
  - `test_frekuensi_dari_antarmuka_dan_undo`: chip 60 Hz diklik, `doc.net.f_hz == 60.0`; setelah
    `doc.undo()`, nilainya 50,0;
  - `test_spec_trafo_memuat_tap_dan_rating`: `describe` trafo memuat field `tap_pos` dan `kv_hv`;
  - `test_ui_ubah_qmax_pembangkit`: pola sama dengan
    `test_kapasitas_pemutus_dari_panel_properti_menghasilkan_temuan` di `tests/test_ui_studies.py`;
    isi 25 lalu Enter, maka `doc.net.gen(...).qmax == 25.0`.
- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_viewmodel.py tests/test_ui.py -q`.
  Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** seluruh suite. Lalu ambil tangkapan layar offscreen panel properti trafo di kedua
  tema, dan pastikan tidak ada teks terpotong pada lebar `RIGHT_W`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Panel properti: tap trafo dan operasi pembangkit"`.

### Task 8: Halaman hasil dan ekspor: tabel Pembangkit, kolom tap, cek silang, opsi batas Q

**Files:**
- Modify: `nusagrid/engine/present.py` (data tabel dan baris dasar perhitungan),
  `nusagrid/ui/right_panel.py` (`PowerFlowPage`), `nusagrid/ui/state.py` (opsi `enforce_q_limits`)
- Modify: `nusagrid/engine/export.py` (lembar Pembangkit, kolom tap, ringkasan cek silang)
- Test: `tests/test_engine_present.py`, `tests/test_engine_export.py`, `tests/test_ui_powerflow.py`

**Interfaces:**
- Consumes: `GenResult` dan `BranchResult.tap_pos`, `meta["crosscheck"]`, `meta["engine"]` (Task 5/6).
- Produces:
  - `present.gen_table(res) -> Table`, memakai `Column`/`Cell`/`TableRow` dari `present_study`:
    - kolom: Pembangkit, P (MW), Q (Mvar), Q min, Q maks, Batas;
    - sel Batas berisi "Q maks" atau "Q min" dengan status `caution`.
  - Baris dasar perhitungan:
    - "Mesin": nama dan versi;
    - "Cek silang": "cocok (|ΔV| maks. 3,2e-9 pu)", "tidak cocok di {bus}", atau "tidak dijalankan".
  - `UiState.pf_q_limits: bool = True` dan `set_pf_q_limits(on)`. Hasil menjadi usang bila opsi
    berubah, sama seperti tingkat beban. Chip "Batas Q" ditambahkan di baris opsi `PowerFlowPage`.
  - Ekspor:
    - lembar "Pembangkit": Kode, Nama, Bus, P (MW), Q (Mvar), Q min, Q maks, Batas, Temuan;
    - kolom "Posisi tap" di lembar cabang;
    - baris ringkasan "Mesin" dan "Cek silang".

- [ ] **Step 1: Write the failing tests:**
  - `test_gen_table_menandai_batas`;
  - `test_baris_dasar_cek_silang`;
  - `test_ekspor_lembar_pembangkit_dan_tap`;
  - `test_ui_chip_batas_q_menandai_usang`: klik chip, maka `pf_status() == "stale"`;
  - `test_ui_tabel_pembangkit_tampil`: hitung, lalu ada `TableRowW` dengan id pembangkit.
- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_engine_present.py tests/test_engine_export.py tests/test_ui_powerflow.py -q`.
  Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** seluruh suite, lalu ambil tangkapan layar offscreen halaman hasil di kedua tema.
  Expected: PASS, dan tabel muat dalam `RIGHT_W`.
- [ ] **Step 5: Commit** `git commit -m "Hasil aliran daya: tabel pembangkit, tap, cek silang, dan opsi batas Q"`.

### Task 9: Dokumentasi dan pemeriksaan akhir

**Files:**
- Modify: `README.md` (jumlah tes, bagian aliran daya), `docs/Catatan-Desain.md` (bagian 4: asumsi
  baru, PF14–PF20, mesin utama, dan cek silang)
- Test: seluruh suite

- [ ] **Step 1:** Perbarui kedua dokumen. Asumsi yang berubah ditulis sebagai daftar "berubah sejak
  v0.1".
- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest -q`. Expected: semua PASS.
- [ ] **Step 3:** Jalankan suite tanpa pandapower: buat venv sementara di scratchpad dengan
  `pip install -r requirements.txt` (tanpa pandapower), lalu jalankan pytest. Expected: tes `needs_pp`
  dilewati dan sisanya PASS.
- [ ] **Step 4: Commit** `git commit -m "Dokumentasi aliran daya lengkap tahap 1"`.

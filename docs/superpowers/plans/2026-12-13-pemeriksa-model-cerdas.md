# Pemeriksa model cerdas: rencana implementasi

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Aplikasi mendeteksi kesalahan input yang lazim (DG01–DG10) dan penyebab aliran daya tidak konvergen
(DG11). Setiap temuan membawa bukti, tingkat keyakinan, dan usulan perbaikan yang diterapkan hanya atas
persetujuan engineer dan bisa di-undo.

**Architecture:**
- Detektor data murni Python tanpa Qt ada di `core/diagnose.py` dan memakai tabel rujukan di
  `core/plausible.py`. Detektor menghasilkan `Issue` yang diperluas dengan bukti, keyakinan, `Patch`, dan
  "juga menjelaskan".
- `UiState.refresh_analysis` menggabungkan temuan validasi lama dengan temuan detektor, lalu menyaring yang
  diabaikan.
- `Document.apply_patches` menerapkan satu atau banyak `Patch` sebagai satu perintah undo.
- Diagnosis tidak konvergen ada di `engine/diagnose_pf.py` dan dijalankan di latar oleh antarmuka.

**Tech Stack:** Python 3.13 (`.venv\Scripts\python`), PySide6, numpy, openpyxl, pandapower 3.5.6 (opsional), pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-pemeriksa-model-cerdas-design.md`, termasuk ketetapan bagian 13.

## Global Constraints

- Detektor tidak pernah mengubah model. Perubahan hanya lewat `Document.apply_patches`, yang:
  - membuat satu perintah undo per panggilan;
  - memeriksa nilai lama setiap operasi terhadap model;
  - menolak seluruh patch (mengembalikan `False`, model tidak berubah) bila ada nilai lama yang sudah berbeda.
- Kode temuan `DG01` sampai `DG11`.
- Keyakinan ditulis dengan kata Indonesia `"tinggi"`, `"sedang"`, `"rendah"`.
- Tingkat temuan: keyakinan tinggi dan sedang → `"caution"`; rendah → `"info"`.
- "Perbaiki semua" hanya mengambil temuan berkeyakinan tinggi.
- Gerbang temuan palsu: model contoh (`nusagrid.core.sample.init_model`) pada varian 2026, 2030, dan 2035
  tidak boleh menghasilkan temuan DG berkeyakinan sedang atau tinggi.
- Kinerja: pemeriksaan penuh `diagnose()` pada model 2.000 bus ≤ 150 ms.
- DG11 dibatasi waktu ≤ 10 detik pada 2.000 bus, berjalan di latar, dan bisa dibatalkan. Langkah yang tidak
  sempat dikerjakan dilaporkan sebagai "tidak sempat diperiksa".
- Ambang angka disimpan di satu dataclass `Thresholds` (`core/diagnose.py`), dengan nilai bawaan:

  | Parameter | Nilai | Detektor |
  |---|---|---|
  | `param_dev` | 0,25 | DG05 |
  | `param_match` | 0,05 | DG05 |
  | `len_min_ratio` | 0,95 | DG07 |
  | `len_max_ratio` | 2,5 | DG07 |
  | `len_suggest` | 1,15 | DG07 |
  | `rate_ratio` | 2,0 | DG08 |
  | `vk_min` | 4,0 | DG10 |
  | `vk_max` | 20,0 | DG10 |
  | `kv_rating_tol` | 0,10 | DG09 |
  | `scale_factors` | (1e3, 1e-3, 1e2, 1e-2) | DG06 |

- Kunci "Abaikan" berbentuk `f"{rule}|{kind}|{id}|{field}={value}"`, dengan `field` dan `value` dari kolom
  yang diperiksa detektor pada elemen itu (spec §13.2).
  - Disimpan di `Network.ignored: tuple`.
  - Ditulis ke `to_dict()` sebagai `"ignored"` hanya bila tidak kosong.
  - Dikeluarkan dari `electrical_dict`, sehingga `model_hash` tidak berubah dan hasil studi tidak menjadi usang.
- Lembar Excel opsional "Pengecualian" dengan satu kolom "Kunci". File lama tanpa lembar ini tetap terbuka.
- Teks V03 tidak berubah. Perbaikannya (`kvToBus`, `toTrafo`) memakai logika DG02/DG03 (spec §13.6).
- Pustaka konduktor dan kisaran wajar bersifat global. Setiap baris mencatat sumbernya di kolom `source`.
  Tabel ini ditinjau pengguna sebelum digabung (spec §13.4). Entri lama `hawk`, `dove`, `zebra`, dan `xlpe`
  tetap ada dengan R, X, dan MVA yang sama persis.
- Teks antarmuka dan temuan berbahasa Indonesia. Commit diakhiri
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Seluruh suite tetap lulus. Suite penuh sekitar 5 menit; jalankan per bagian di latar depan dengan batas waktu
  ≤ 10 menit per perintah.

## Rulings saat menyusun rencana

- **Deteksi trafo pembangkit "menghadap terbalik" (spec §6 DG09, kalimat terakhir) tidak dibuat.** Model tidak
  menyimpan arah hadap trafo pembangkit, sehingga tidak ada bukti yang bisa diperiksa. DG09 hanya memeriksa
  rating belitan.
- **Pustaka konduktor diperluas di modul baru `core/plausible.py`, bukan dengan menambah `CONDUCTORS`.** Chip
  konduktor di panel properti tetap empat pilihan lama, supaya barisnya tidak meluap.

## Review Focus

1. **Bus terisolasi atau elemen tanpa tetangga.** Tidak boleh crash dan tidak boleh ada temuan berkeyakinan
   tinggi dari satu sumber bukti. Dikunci di Task 3.
2. **Satu kesalahan memicu banyak detektor**, misalnya bus salah kV membuat semua salurannya terlihat salah.
   Yang tampil hanya temuan akar, dengan "Juga menjelaskan". Dikunci di Task 3.
3. **Patch diterapkan setelah model berubah**, misalnya pengguna menyunting setelah temuan muncul. Patch
   ditolak dan temuan dihitung ulang. Dikunci di Task 2.
4. **Nilai kosong (None) pada kolom yang diperiksa.** Detektor melewatinya tanpa temuan dan tanpa galat.
   Dikunci di Task 4 dan Task 5.
5. **Diagnosis DG11 dibatalkan atau melewati batas waktu.** Antarmuka tetap responsif dan menampilkan langkah
   yang selesai. Dikunci di Task 8 dan Task 9.

---

### Task 1: Pustaka konduktor dan kisaran wajar

**Files:**
- Create: `nusagrid/core/plausible.py`
- Test: `tests/test_plausible.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class LibConductor`, dengan field:
    - `id: str`, `name: str`, `kind: str` (`"ACSR"`, `"AAAC"`, `"XLPE"`);
    - `r: float`, `x: float` (Ω/km), `c: Optional[float]` (nF/km);
    - `amp: float` (A per sirkuit);
    - `kv_min: float`, `kv_max: float`;
    - `source: str`.
  - `LIBRARY: tuple[LibConductor, ...]`
    - Wajib memuat `hawk`, `dove`, `zebra`, `xlpe`, dengan R, X, dan `mva_at(kv)` di kV sampel yang sesuai
      dengan `constants.CONDUCTORS`.
    - Cakupan kelas tegangan seperti spec §11: 0,4 / 11 / 13,8 / 20 / 33 / 34,5 / 66 / 69 / 110 / 132 / 138 /
      150 / 220 / 230 / 275 / 345 / 380 / 400 / 500 kV, dengan jenis ACSR, AAAC, dan XLPE.
  - `lib_conductor(cid: Optional[str]) -> Optional[LibConductor]`
  - `conductors_for_kv(kv: float) -> list[LibConductor]`: entri dengan `kv_min ≤ kv ≤ kv_max`.
  - `mva_at(c: LibConductor, kv: float) -> float`: `√3 · kv · amp / 1000`.
  - `@dataclass(frozen=True) class Range`, dengan field `lo: float`, `hi: float`, `source: str`.
  - `RANGES: dict`, dengan kunci `(kind, field, kv_class)` ke `Range`. Field minimal:
    - saluran: `r`, `x`, `c` per km;
    - beban: `mw` per kelas tegangan bus;
    - beban: `pf` (0,5–1,0);
    - trafo: `vk` (%), menurut kelas tegangan sisi tinggi;
    - bus: `kv` (0,2–800).
  - `range_for(kind: str, field: str, kv: float) -> Optional[Range]`: kelas tegangan terdekat (jarak log).

- [ ] **Step 1: Write the failing tests** in `tests/test_plausible.py`:

```python
def test_entri_lama_sama_dengan_constants():
    for c in CONDUCTORS:
        lc = lib_conductor(c.id)
        assert lc is not None and (lc.r, lc.x) == (c.r, c.x)

def test_setiap_baris_bersumber_dan_rentang_sah():
    for lc in LIBRARY:
        assert lc.source and lc.kv_min <= lc.kv_max and lc.amp > 0 and lc.r > 0 and lc.x > 0

def test_kelas_tegangan_global_tercakup():
    for kv in (0.4, 11, 13.8, 20, 33, 34.5, 66, 69, 110, 132, 138, 150, 220, 230, 275, 345, 380, 400, 500):
        assert conductors_for_kv(kv), kv

def test_kisaran_wajar_ditemukan_dan_bersumber():
    r = range_for("line", "r", 150)
    assert r is not None and r.lo < 0.119 < r.hi and r.source
    assert range_for("load", "pf", 20).lo == 0.5
```

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_plausible.py -q`. Expected: FAIL (modul tidak ada).
- [ ] **Step 3: Implement** `core/plausible.py`. Isi angka dari sumber yang bisa dirujuk, misalnya katalog
  pabrikan, IEC 61089, IEC 60840, SPLN, atau buku teks. Tulis sumber per baris.
- [ ] **Step 4: Run** test yang sama. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Pustaka konduktor global dan kisaran nilai wajar"`.

### Task 2: Temuan yang diperluas, patch, dan pengecualian

**Files:**
- Modify: `nusagrid/core/validate.py` (`Issue`)
- Modify: `nusagrid/core/model.py` (`Network.ignored`, `to_dict`/`from_dict`)
- Modify: `nusagrid/engine/postprocess.py` (`electrical_dict` membuang `"ignored"`)
- Modify: `nusagrid/core/document.py` (`apply_patches`, `ignore_issue`, `restore_ignored`)
- Modify: `nusagrid/core/excel_io.py` (lembar "Pengecualian")
- Create: `nusagrid/core/patch.py`
- Test: `tests/test_patch.py`, `tests/test_excel_io.py`

**Interfaces:**
- Produces:
  - Di `core/patch.py`:
    - `@dataclass(frozen=True) class Op`, dengan field:
      - `action: str` (`"set"`, `"add"`, `"del"`);
      - `kind: str`, `id: str`;
      - `field: str = ""`, `old: object = None`, `new: object = None`;
      - `element: Optional[dict] = None`, berisi kamus elemen untuk `"add"` (bentuk `asdict`) dan salinan
        elemen untuk `"del"` supaya bisa ditampilkan.
    - `@dataclass(frozen=True) class Patch`, dengan field `label: str` dan `ops: tuple`.
    - `describe_op(op: Op) -> str`: kalimat Indonesia, contoh `"Bus SGG: Tegangan 150 → 20 kV"`.
  - `Issue` mendapat field opsional (semua berbawaan):
    - `confidence: str = ""`;
    - `evidence: tuple = ()`, berupa kalimat;
    - `patch: Optional[Patch] = None`;
    - `explains: tuple = ()`, berupa id elemen;
    - `ignore_key: str = ""`.
  - `Network.ignored: tuple = ()`
  - `Document.apply_patches(patches: list, text: str) -> bool`: satu `_commit`. Nilai lama dicek dulu. Bila
    ada yang tidak cocok, model tidak diubah, `self.message` diisi "Model berubah sejak temuan dihitung;
    periksa ulang.", dan hasilnya `False`.
  - `Document.ignore_issue(issue: Issue) -> bool`: perintah undo yang menambah `issue.ignore_key` ke
    `net.ignored`. Bila kunci kosong atau sudah ada, hasilnya `False`.
  - `Document.restore_ignored(key: str) -> bool`

- [ ] **Step 1: Write the failing tests** in `tests/test_patch.py`:
  - `test_patch_set_add_del_satu_undo`: patch yang mengubah kV bus, menambah trafo, dan menghapus saluran.
    Setelah `apply_patches`, model berubah. Satu `undo()` mengembalikan `to_dict()` persis.
  - `test_patch_ditolak_bila_nilai_lama_berubah`: ubah kV bus lewat `edit_field` setelah patch dibuat.
    `apply_patches` mengembalikan `False`, model tidak berubah, dan `len(doc.past)` tidak bertambah.
  - `test_abaikan_tidak_mengubah_sidik_model_dan_bisa_undo`: `ignore_issue` menambah kunci. `model_hash` sama
    seperti sebelumnya. `undo()` mengosongkan kunci.
  - `test_issue_lama_tetap_berjalan`: `Issue("alarm","V01","m","d","bus","x")` tanpa field baru tetap bisa
    dibuat, dengan `confidence == ""`.

  Di `tests/test_excel_io.py`:
  - `test_excel_pengecualian_bolak_balik`: kunci tersimpan lalu terbaca kembali.
  - `test_excel_tanpa_lembar_pengecualian_terbuka`

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_patch.py tests/test_excel_io.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** `Op.old`/`Op.new` dibandingkan dengan nilai field dan toleransi `1e-12` untuk
  angka. `"add"` membuat elemen lewat `KIND_CLASS[kind](**element)`.
- [ ] **Step 4: Run** test yang sama, lalu `tests/test_document.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Patch perbaikan satu undo dan pengecualian temuan"`.

### Task 3: Kerangka detektor dan detektor tegangan (DG01, DG02, DG03)

**Files:**
- Create: `nusagrid/core/diagnose.py`
- Modify: `nusagrid/core/document.py` (`apply_fix` untuk `kvToBus` dan `toTrafo` memakai patch dari diagnose)
- Test: `tests/test_diagnose.py`

**Interfaces:**
- Consumes: `Issue`, `Patch`, `Op` (Task 2); `plausible` (Task 1); `fmt.same_kv`, `fmt.kv_text`, `fmt.code`.
- Produces:
  - `Thresholds` (nilai bawaan di Global Constraints).
  - `diagnose(net: Network, year: int, th: Optional[Thresholds] = None) -> list[Issue]`
    - Elemen yang belum beroperasi pada `year` dilewati.
    - Urutan detektor: DG01 dan DG09 lebih dulu (akar), lalu DG02, DG03, DG04, DG05, DG06, DG07, DG08, DG10.
    - Temuan turunan yang elemennya ada di `explains` temuan akar dibuang.
  - `kv_votes(net, bus_id, year) -> dict[float, list[str]]`: setiap nilai kV yang diusulkan, dengan daftar
    kalimat buktinya.
  - `line_kv_patch(net, line, year) -> Optional[Patch]` dan `line_to_trafo_patch(net, line, year) -> Patch`.
    Keduanya dipakai `apply_fix` lama (V03).
- Aturan:
  - **DG01.** Bukti untuk bus B:
    - kV setiap saluran di B;
    - kV bus di ujung lain setiap saluran itu;
    - rating belitan trafo di B (`kv_hv`/`kv_lv`) yang pasangannya cocok dengan bus ujung lain.

    Bila nilai mayoritas M ≠ B.kv dan M punya ≥ 2 suara:
    - keyakinan **tinggi** bila tidak ada suara untuk B.kv;
    - keyakinan **sedang** bila suara M lebih banyak dari suara B.kv;
    - kalau tidak, tidak ada temuan.

    Hanya satu suara berarti keyakinan **rendah**. `patch` = `set bus.kv = M`. `explains` = saluran di B yang
    kV-nya M. `ignore_key` field `kv`.
  - **DG02.** Saluran yang kV-nya tidak sama dengan kedua ujung, sementara kedua ujung sama satu sama lain dan
    tidak ditandai DG01. `patch` = `set line.kv`. Keyakinan **tinggi** bila kedua ujung didukung tetangganya
    (`kv_votes` mayoritasnya kV bus itu sendiri), selain itu **sedang**.
  - **DG03.** Saluran yang menghubungkan dua bus berbeda kV, dan kedua bus didukung tetangganya. `patch` =
    `del line` lalu `add trafo`:
    - MVA dan Vk diambil dari trafo lain di model dengan pasangan kV yang sama (keyakinan **sedang**);
    - bila tidak ada, dipakai MVA = rating saluran atau 60, dan Vk 12,5 % (keyakinan **rendah**), lalu
      buktinya menyebut "nilai tipikal".
    - id trafo baru dari `next_id("T-", net.trafos)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_diagnose.py`. Gunakan `init_model()` dan fungsi
  penyisip kesalahan di tes:

```python
def dg(issues, rule): return [i for i in issues if i.rule == rule]

def test_model_contoh_tanpa_temuan_palsu():
    for year in (2026, 2030, 2035):
        bad = [i for i in diagnose(init_model(), year) if i.confidence in ("tinggi", "sedang")]
        assert bad == [], [(i.rule, i.id, i.msg) for i in bad]

def test_dg01_bus_salah_kv_ditunjuk_dan_patch_mengembalikan():
    # pilih bus 20 kV dengan >= 2 saluran 20 kV dan tanpa trafo; ganti kV-nya menjadi 150
    ...
    (i,) = dg(diagnose(net, 2026), "DG01")
    assert i.id == bus_id and i.confidence == "tinggi" and i.patch.ops[0].new == 20
    assert dg(diagnose(net, 2026), "DG02") == []  # dijelaskan oleh DG01, tidak tampil terpisah
    assert set(i.explains) >= {saluran-saluran bus itu}

def test_dg01_satu_sumber_bukti_berkeyakinan_rendah(): ...  # bus dengan satu saluran (Review Focus 1)
def test_bus_terisolasi_tidak_galat(): ...                   # tambah bus tanpa cabang: tanpa temuan DG, tanpa exception
def test_dg02_kv_saluran_salah(): ...
def test_dg03_saluran_seharusnya_trafo_memakai_trafo_model(): ...  # MVA/Vk sama dengan trafo lain berpasangan kV sama
def test_v03_perbaikan_memakai_logika_baru(): ...            # apply_fix(V03 kvToBus) mengubah pihak minoritas, bukan selalu ujung a
```

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest tests/test_diagnose.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** sesuai aturan di atas.
- [ ] **Step 4: Run** `tests/test_diagnose.py tests/test_validate.py tests/test_document.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Pemeriksa model: kerangka dan detektor tegangan DG01-DG03"`.

### Task 4: Detektor konduktor (DG04, DG05, DG08)

**Files:**
- Modify: `nusagrid/core/diagnose.py`
- Test: `tests/test_diagnose.py`

**Interfaces:**
- Consumes: `LIBRARY`, `lib_conductor`, `conductors_for_kv`, `mva_at` (Task 1); kerangka Task 3.
- Aturan:
  - **DG04.** `line.cond` ada di pustaka tetapi `line.kv` di luar `[kv_min, kv_max]`. `patch` = `set cond`,
    `r`, `x`, dan `c` bila ada, ke konduktor yang paling sering dipakai saluran lain di kV yang sama dan sah
    (keyakinan **sedang**). Bila tidak ada, dipakai entri pustaka pertama untuk kV itu (keyakinan **rendah**).
  - **DG05.** R, X, atau C menyimpang lebih dari `param_dev` dari nilai pustaka konduktor yang dipilih:
    - bila ada konduktor lain di pustaka yang cocok dalam `param_match` untuk R dan X, `patch` = `set cond`
      ke konduktor itu (keyakinan **sedang**);
    - kalau tidak, `patch` = isi R, X, dan C dari pustaka (keyakinan **sedang**).

    `cond` kosong atau tidak dikenal: dilewati.
  - **DG08.** `line.rate` dibanding `mva_at(cond, kv)`: perbandingannya > `rate_ratio` atau < 1/`rate_ratio`.
    `patch` = `set rate` ke `mva_at` dibulatkan (keyakinan **sedang**). Bila `rate` atau `cond` kosong:
    dilewati.
- Kunci abaikan: DG04 `cond`, DG05 `r` (atau field pertama yang menyimpang), DG08 `rate`.

- [ ] **Step 1: Write the failing tests:**
  - `test_dg04_kabel_20kv_di_saluran_150kv`
  - `test_dg05_parameter_tidak_cocok_ganti_ke_konduktor_yang_cocok`: R dan X disetel ke nilai dove pada
    saluran ber-cond hawk, maka patch `cond == "dove"`.
  - `test_dg05_cond_kosong_dilewati` (Review Focus 4)
  - `test_dg08_rating_tidak_cocok`
  - `test_model_contoh_tanpa_temuan_palsu` tetap lulus.
- [ ] **Step 2: Run** `tests/test_diagnose.py`. Expected: FAIL pada tes baru.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_diagnose.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Pemeriksa model: detektor konduktor DG04, DG05, DG08"`.

### Task 5: Detektor skala, panjang, dan trafo (DG06, DG07, DG09, DG10)

**Files:**
- Modify: `nusagrid/core/diagnose.py`
- Test: `tests/test_diagnose.py`

**Interfaces:**
- Consumes: `range_for` (Task 1); kerangka Task 3.
- Aturan:
  - **DG06.** Untuk setiap field berkisaran di `RANGES`:
    - saluran: `r`, `x`, `len` (km);
    - beban: `mw`, `pf`;
    - trafo: `vk`;
    - bus: `kv`.

    Bila nilai v di luar kisaran dan tepat satu faktor di `scale_factors` membawa v·f ke dalam kisaran,
    `patch` = `set field = v·f` (keyakinan **tinggi**). Bila lebih dari satu faktor cocok, keyakinan
    **rendah** tanpa patch. Contoh: kV 150000 → 150; MW 25000 → 25; Vk 0,125 → 12,5; faktor daya 90 → 0,9;
    panjang 12000 → 12.
  - **DG07.** Kedua bus punya `lat`/`lon`. Hitung jarak garis lurus d (haversine, km):
    - `len < len_min_ratio·d` atau `len > len_max_ratio·d` → temuan;
    - `patch` = `set len = round(len_suggest·d, 1)`, keyakinan **rendah**.
  - **DG09.** `kv_hv`/`kv_lv` terisi:
    - `kv_hv < kv_lv` → `patch` = tukar keduanya (keyakinan **tinggi**);
    - pasangan rating tidak cocok dengan pasangan kV bus di kedua ujung dalam `kv_rating_tol` → temuan
      keyakinan **rendah** tanpa patch.
  - **DG10.** `vk` di luar `[vk_min, vk_max]`, atau `vkr ≥ vk`. Bila polanya skala, serahkan ke DG06 (jangan
    tampilkan ganda). Selain itu keyakinan **rendah** tanpa patch.

- [ ] **Step 1: Write the failing tests:**
  - `test_dg06_salah_skala` (parametrize kV 150000, beban MW ×1000, Vk 0,125, faktor daya 90, panjang ×1000):
    patch mengembalikan nilai asli, keyakinan tinggi.
  - `test_dg07_panjang_mustahil`: koordinat diisi dan panjang 0,5 × jarak.
  - `test_dg09_rating_tertukar`
  - `test_dg10_vk_aneh_tanpa_ganda_dengan_dg06`
  - `test_nilai_kosong_dilewati`: field None tidak menghasilkan temuan atau galat (Review Focus 4).
  - `test_model_contoh_tanpa_temuan_palsu` tetap lulus.
- [ ] **Step 2: Run** `tests/test_diagnose.py`. Expected: FAIL pada tes baru.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_diagnose.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Pemeriksa model: detektor skala, panjang, dan trafo DG06, DG07, DG09, DG10"`.

### Task 6: Integrasi ke analisis, pengecualian, dan kinerja

**Files:**
- Modify: `nusagrid/ui/state.py` (`refresh_analysis`, `ignored_issues`)
- Test: `tests/test_diagnose.py` (kinerja), `tests/test_ui.py`

**Interfaces:**
- Consumes: `diagnose` (Task 3–5); `Network.ignored` (Task 2).
- Produces:
  - `UiState.refresh_analysis()`:
    - `self.issues = validate(...) + [i for i in diagnose(...) if i.ignore_key not in net.ignored]`;
    - `self.ignored_issues = [i for i in diagnose(...) if i.ignore_key in net.ignored]`;
    - `diagnose` dipanggil sekali per refresh.
  - `UiState.high_confidence() -> list[Issue]`: temuan DG berkeyakinan tinggi yang punya patch.
  - Pemeriksaan tetap sinkron. Bila rata-rata lebih dari 150 ms, laporkan; jangan pindah ke latar tanpa
    keputusan.

- [ ] **Step 1: Write the failing tests:**
  - `test_diagnose_2000_bus_dalam_150_ms`: model buatan 2.000 bus (pola yang sama dengan uji waktu aliran
    daya), median 5 kali ≤ 0,15 s. Ditandai `slow` dan berjalan bila `NUSAGRID_PERF=1`, sama dengan uji waktu
    yang sudah ada.
  - `test_temuan_dg_tampil_di_panel_temuan` (UI): bus salah kV, maka `win.state.issues` memuat DG01 dan
    halaman Temuan punya baris DG01.
  - `test_abaikan_menyembunyikan_dan_bertahan`: `doc.ignore_issue(i)` menyingkirkan temuan dari
    `state.issues` dan memindahkannya ke `state.ignored_issues`. Setelah nilai bus diubah, temuan muncul lagi.
- [ ] **Step 2: Run** `tests/test_diagnose.py tests/test_ui.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_diagnose.py tests/test_ui.py tests/test_ui_overlay.py`, dan seluruh tes
  dengan `NUSAGRID_PERF=1` untuk uji kinerja. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Pemeriksa model ikut analisis otomatis, dengan pengecualian"`.

### Task 7: Antarmuka temuan: bukti, keyakinan, abaikan, perbaiki semua, ringkasan impor

**Files:**
- Modify: `nusagrid/ui/right_panel.py` (`IssueRow`, `ValidationPage`)
- Modify: `nusagrid/ui/file_actions.py` (ringkasan impor)
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: `Issue.confidence`, `evidence`, `patch`, `explains`; `Document.apply_patches`/`ignore_issue`/
  `restore_ignored`; `UiState.high_confidence`, `ignored_issues`; `patch.describe_op`.
- Produces:
  - `IssueRow` untuk temuan DG menampilkan:
    - tag keyakinan ("Keyakinan tinggi/sedang/rendah");
    - tombol lipat "▸ Bukti (n)" yang membuka kalimat bukti;
    - baris "Juga menjelaskan: …" bila `explains` terisi;
    - tombol "Abaikan";
    - tombol perbaikan berlabel `patch.label`, misalnya "Ubah ke 20 kV".

    Temuan lama tetap tampil seperti sekarang.
  - `ValidationPage`:
    - pil filter kelima "Diabaikan";
    - di filter itu, setiap baris punya tombol "Pulihkan";
    - tombol kepala "Perbaiki semua yang berkeyakinan tinggi (n)", dinonaktifkan bila n = 0.

    Tombol kepala membuka dialog konfirmasi. Dialog itu mendaftar semua `describe_op` dan menerapkan seluruh
    perubahan dengan satu `apply_patches(..., "Perbaiki semua yang berkeyakinan tinggi (n temuan)")`.
  - Setelah impor Excel atau CSV, dialog hasil impor menyebut jumlah temuan DG per keyakinan, dengan tombol
    "Buka Temuan".
- Tampilan sketsa: lihat spec §9.

- [ ] **Step 1: Write the failing tests** di `tests/test_ui.py`, dengan pola klik nyata seperti tes UI lain:
  - `test_baris_dg_bukti_dan_perbaiki`: klik "▸ Bukti" memperlihatkan bukti; klik tombol patch mengubah model;
    satu undo mengembalikannya.
  - `test_perbaiki_semua_dengan_konfirmasi`: dua kesalahan berkeyakinan tinggi; dialog dikonfirmasi lewat
    monkeypatch; keduanya diperbaiki; satu undo mengembalikan keduanya. Temuan rendah tidak ikut.
  - `test_abaikan_dan_pulihkan_dari_filter`
  - `test_ringkasan_impor_menyebut_temuan_dg`
  - Tangkapan layar offscreen panel Temuan di kedua tema; pastikan muat di `RIGHT_W`.
- [ ] **Step 2: Run** `tests/test_ui.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_ui.py tests/test_ui_overlay.py tests/test_ui_studies.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Panel Temuan: bukti, keyakinan, abaikan, dan perbaiki semua"`.

### Task 8: Diagnosis tidak konvergen (DG11), mesin

**Files:**
- Create: `nusagrid/engine/diagnose_pf.py`
- Test: `tests/test_diagnose_pf.py`

**Interfaces:**
- Consumes: `run_power_flow`, `PowerFlowOptions` (`level`, `enforce_q_limits`), `PowerFlowResult` (PF07,
  `islands`, `RawSolution.suspect` lewat temuan PF07); `core.diagnose.diagnose`.
- Produces:
  - `@dataclass class Cause`, dengan field:
    - `rank: int`;
    - `title: str`;
    - `evidence: tuple`;
    - `kind: str`, `id: str`: elemen tautan, boleh kosong.
  - `diagnose_failure(net, year, options, result, budget_s: float = 10.0, cancel: Optional[threading.Event] = None) -> tuple[list[Cause], list[str]]`
    - Mengembalikan `(penyebab urut, langkah yang tidak sempat diperiksa)`.
    - Langkahnya berurutan sesuai spec §7:
      1. detektor data pada pulau yang gagal (keyakinan tinggi dulu);
      2. uji beban bertahap 75/50/25 % dari tingkat beban asli, dengan "tingkat tertinggi yang masih
         konvergen" dan bus tegangan terendah di tingkat itu;
      3. uji tanpa batas Q;
      4. elemen ekstrem dalam dua langkah topologi dari bus tersangka: impedansi < 1e-4 pu atau > 10 pu,
         tap di ujung rentang, beban > rating cabang pemasok.
    - Setiap langkah memeriksa `cancel` dan batas waktu sebelum mulai.
  - `causes_to_issues(causes) -> list[Issue]`: rule `DG11`, sev `"alarm"` untuk peringkat 1 dan `"caution"`
    untuk sisanya.
  - Tidak ada patch.

- [ ] **Step 1: Write the failing tests:**
  - `test_beban_berlebih_menunjuk_runtuh_tegangan`: model contoh dengan level 4,0 tidak konvergen. Penyebab
    pertama menyebut "beban melampaui kemampuan jaringan" dan memuat tingkat tertinggi yang konvergen (angka
    persen).
  - `test_impedansi_nyaris_nol_menunjuk_cabang`: X saluran 1e-9, maka salah satu penyebab menunjuk saluran itu.
  - `test_dibatalkan_melaporkan_langkah_tersisa`: `cancel.set()` sebelum mulai, maka semua langkah ada di
    daftar "tidak sempat diperiksa".
  - `test_batas_waktu`: `budget_s=0.0`, maka hasilnya kosong dengan langkah tersisa.
- [ ] **Step 2: Run** `tests/test_diagnose_pf.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** test yang sama dan `tests/test_engine_run.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Diagnosis aliran daya tidak konvergen (DG11)"`.

### Task 9: Diagnosis tidak konvergen, antarmuka di latar

**Files:**
- Modify: `nusagrid/ui/state.py` (`run_diagnosis`, `cancel_diagnosis`, `diag_causes`, `diag_pending`)
- Modify: `nusagrid/ui/right_panel.py` (`PowerFlowPage`)
- Test: `tests/test_ui_powerflow.py`

**Interfaces:**
- Consumes: `diagnose_failure`, `causes_to_issues` (Task 8).
- Produces:
  - `UiState.run_diagnosis()`:
    - jalan bila hasil aliran daya memuat PF07;
    - menjalankan `diagnose_failure` di `threading.Thread` daemon;
    - hasil dikirim kembali ke utas Qt lewat sinyal antre (queued) atau `QTimer.singleShot(0, ...)`;
    - lalu `changed.emit("diag")`.
  - `UiState.cancel_diagnosis()` mengatur `Event`.
  - Hasil diagnosis ikut usang bersama hasil aliran daya.
  - `PowerFlowPage`: bila hasil memuat PF07, banner menampilkan tombol "Cari penyebab". Selama berjalan,
    tombol berganti menjadi "Batalkan" dengan teks "Mencari penyebab…". Setelah selesai, bagian "Penyebab yang
    paling mungkin" menampilkan baris temuan DG11 (`IssueRow`) dan catatan langkah yang tidak sempat diperiksa.

- [ ] **Step 1: Write the failing tests:**
  - `test_cari_penyebab_di_latar_dan_tampil`: model contoh level 4,0, hitung, klik "Cari penyebab". Tunggu
    dengan `pump()` sampai `state.diag_pending` False, dengan batas 30 detik. Ada baris DG11.
  - `test_batalkan_diagnosis`: klik lalu langsung klik "Batalkan". Antarmuka tidak macet dan catatan "tidak
    sempat diperiksa" muncul.
- [ ] **Step 2: Run** `tests/test_ui_powerflow.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_ui_powerflow.py tests/test_ui_studies.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Cari penyebab aliran daya tidak konvergen di latar"`.

### Task 10: Dokumentasi dan pemeriksaan akhir

**Files:**
- Modify: `README.md`, `docs/Catatan-Desain.md` (bagian baru "Pemeriksa model": daftar DG, aturan keyakinan,
  pengecualian, sumber tabel)

- [ ] **Step 1:** Perbarui dokumen, termasuk jumlah tes yang sebenarnya.
- [ ] **Step 2:** Jalankan seluruh suite per bagian, di latar depan dengan batas waktu ≤ 10 menit:
  `tests/test_ui.py tests/test_ui_overlay.py`, lalu `tests/test_ui_powerflow.py tests/test_ui_result_export.py tests/test_ui_studies.py`,
  lalu sisanya. Jalankan juga tes non-UI dengan venv tanpa pandapower
  (`C:\Users\azhar.sodik\AppData\Local\Temp\claude\s\892807832839\scratchpad\venv-nopp`).
  Expected: semua PASS, dan tes pandapower dilewati.
- [ ] **Step 3: Commit** `git commit -m "Dokumentasi pemeriksa model cerdas"`.

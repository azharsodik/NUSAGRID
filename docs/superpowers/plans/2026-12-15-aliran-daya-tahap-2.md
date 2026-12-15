# Aliran daya lengkap, tahap 2 (impor dan validasi): rencana implementasi

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Kasus MATPOWER (`.m`) dan jaringan pandapower (`.json`) bisa diimpor sebagai model NUSAGRID,
ditata otomatis di diagram, dan hasil aliran dayanya terbukti sama dengan pandapower pada kasus IEEE 14,
30, dan 118 bus.

**Architecture:**
- Pembaca MATPOWER murni Python (`core/matpower.py`), sehingga impor `.m` tidak butuh pandapower maupun
  paket tambahan.
- Pemetaan ke model ada di `core/import_mpc.py` (MATPOWER) dan `engine/import_pp.py` (pandapower,
  butuh pandapower). Keduanya mengembalikan `excel_io.ImportResult`, jadi jalur dialog, konfirmasi, dan
  ringkasan impor yang ada tetap dipakai.
- Penataan otomatis berlapis di `core/layout.py`, dengan perintah "Tata ulang diagram" yang bisa di-undo.
- Validasi IEEE membandingkan model hasil impor (mesin utama dan native) dengan pandapower yang membaca
  berkas yang sama lewat jalur independen (`from_ppc`).

**Tech Stack:** Python 3.13 (`.venv\Scripts\python`), numpy, pandapower 3.5.6 (opsional), PySide6,
openpyxl, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-aliran-daya-lengkap-design.md`. Rencana ini mencakup bagian
15 butir 2, bagian 13, 14, dan 16 (faktor pertumbuhan), serta ketetapan 18.3 dan 18.6.

**Cabang:** buat `fitur/aliran-daya-tahap-2` dari `fitur/pemeriksa-model` (commit `d41937d`).

## Keputusan rencana yang perlu dicek pengguna

1. **Toleransi validasi IEEE (mengubah spec §14).** Solusi VM/VA di berkas MATPOWER hanya 3 desimal (VM)
   dan 2 desimal (VA). Selain itu, solusi case_ieee30 dan case118 tidak konsisten dengan setpoint
   pembangkitnya sendiri: |VG − VM| sampai 0,009 pu di 5 bus case118. Pandapower murni (`from_ppc`, tanpa
   batas Q) meleset dari solusi tercatat sejauh:

   | Kasus | Selisih V terbesar | Selisih sudut terbesar |
   |---|---|---|
   | case14 | 0,0013 pu | 0,017° |
   | case_ieee30 | 0,002 pu | 0,43° |
   | case118 | 0,017 pu | 0,30° |

   Karena itu toleransi |ΔV| ≤ 1e-4 pu terhadap solusi tercatat tidak bisa dicapai oleh mesin mana pun.
   Validasi dibagi dua:
   - **Validasi ketat:** hasil model impor ≈ pandapower `from_ppc` pada berkas yang sama, dengan
     |ΔV| ≤ 1e-6 pu dan |Δθ| ≤ 1e-4°. Ini batas yang sama dengan cek silang tahap 1.
   - **Cek kewajaran:** hasil model impor terhadap solusi tercatat, dengan batas di tabel Global
     Constraints. Batas ini hasil ukur, bukan klaim presisi.
2. **"30 bus" memakai `case_ieee30.m`, bukan `case30.m`.** `case30.m` di MATPOWER adalah varian
   Alsac–Stott yang VM-nya semua 1,0 dan VA-nya 0, jadi tidak punya solusi tercatat.
3. **Impor `.m` tanpa konverter pandapower.** Spec §13 menyebut "melalui konverter pandapower". Konverter
   itu butuh paket `matpowercaseframes` yang tidak terpasang. Pembaca sendiri membuat impor `.m` tetap jalan
   tanpa pandapower, sesuai §6. Konverter pandapower tetap dipakai sebagai pembanding di tes.
4. **Beban dengan Q tetap.** case14 punya beban dengan Qd negatif, yang tidak bisa dinyatakan dengan
   faktor daya. Beban mendapat kolom opsional `q` (Mvar). Bila terisi, `q` menggantikan Q dari faktor
   daya dan ikut faktor beban yang sama dengan P.
5. **V02 dilonggarkan.** Saluran dengan R = 0 dan X > 0 tidak lagi galat. Ini ada di case14 dan case118.

## Global Constraints

- Semua tes yang ada tetap lulus (`.venv\Scripts\python -m pytest -q`; tes UI dijalankan terpisah per
  berkas bila perlu karena lambat).
- Kolom dan data model baru bersifat opsional. Kunci baru masuk `OPTIONAL_KEYS`, sehingga `model_hash`
  model lama **tidak berubah**. `.xlsx` lama tetap terbuka.
- pandapower tetap opsional:
  - impor MATPOWER dan penataan otomatis berjalan tanpa pandapower;
  - impor `.json` pandapower tanpa pandapower menghasilkan `ImportResult` gagal dengan pesan
    "Impor jaringan pandapower memerlukan pandapower. Pasang dengan: pip install pandapower";
  - tes yang butuh pandapower memakai `pytest.mark.skipif(not available())`.
- Tidak ada data yang diam-diam dibuang. Setiap elemen yang dilewati, nilai yang diganti, atau asumsi
  impor dicatat sebagai `ImportIssue(level="warning", ...)` dengan alasan.
- Elemen hasil impor mendapat COD = 2026 (tahun varian terkecil di `VARIANTS`) dan tanpa tahun pensiun.
- Model hasil impor memakai faktor pertumbuhan 1,0 di semua varian (`Network.growth`).
- Pembulatan tidak boleh mengubah impedansi. Nilai float disimpan apa adanya.
- Batas validasi ketat: |ΔV| ≤ 1e-6 pu dan |Δθ| ≤ 1e-4°.
- Batas cek kewajaran terhadap solusi tercatat (tanpa batas Q, sudut relatif terhadap bus slack):

  | Kasus | ΔV maks (pu) | Δθ maks (°) |
  |---|---|---|
  | case14 | 2e-3 | 0,05 |
  | case_ieee30 | 3e-3 | 0,5 |
  | case118 | 0,02 | 0,35 |

- Validasi IEEE menjalankan `enforce_q_limits=False` (spec §18.3).
- Teks antarmuka, temuan, dan pesan impor berbahasa Indonesia, mengikuti gaya yang ada.
- Tes kinerja ditandai `@pytest.mark.slow` (jalan hanya bila `NUSAGRID_PERF=1`), dengan batas:
  - aliran daya model 2.000 bus ≤ 3 s dengan pandapower tanpa numba;
  - satu suntingan model ≤ 200 ms;
  - kanvas menggambar ulang ≤ 1 s.
- Commit diakhiri `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Berkas `.m` dari sumber lain** (komentar `%` di tengah baris, `...`, `mpc.bus_name`, `mpc.gencost`,
   kolom tambahan hasil OPF, baris tanpa `;` terakhir). Yang diharapkan: data tetap terbaca, kolom
   tambahan diabaikan. Tes: `test_parse_variasi_format` (Task 2).
2. **Berkas rusak atau bukan MATPOWER** (`mpc.bus` hilang, baris kolomnya kurang, angka tidak sah).
   Yang diharapkan: impor gagal dengan pesan jelas, tidak ada traceback. Tes: `test_parse_berkas_rusak`
   (Task 2), `test_impor_gagal_tampil_sebagai_peringatan` (Task 6).
3. **Elemen tak aktif atau tak didukung** (bus tipe 4, cabang atau pembangkit berstatus 0, GS ≠ 0, bus
   PV tanpa pembangkit aktif). Yang diharapkan: dilewati atau diubah dengan peringatan, dan model tetap
   bisa dihitung. Tes: `test_elemen_tak_aktif_dilewati_dengan_peringatan` (Task 3).
4. **Impor ke dokumen yang sedang disunting.** Yang diharapkan: model lama diganti sebagai satu langkah
   undo, dan Undo mengembalikannya. Tes: `test_impor_matpower_bisa_diundo` (Task 6).
5. **Model 118 bus di kanvas.** Yang diharapkan: tidak ada batang bus atau label yang bertumpuk, dan
   penataan ulang tidak memindahkan bus yang sudah ditata kecuali diminta. Tes:
   `test_tata_118_tanpa_tumpuk` dan `test_tata_hanya_bus_tanpa_posisi` (Task 5).

---

### Task 1: Data model untuk model hasil impor

**Files:**
- Modify: `nusagrid/core/model.py`, `nusagrid/core/constants.py`, `nusagrid/core/excel_io.py`,
  `nusagrid/core/validate.py`, `nusagrid/engine/convert.py`, `nusagrid/engine/pp_pf.py`,
  `nusagrid/engine/schema.py` (`AVAIL_DEFAULT`), `nusagrid/ui/theme.py` (token warna), panel properti
  beban di `nusagrid/ui/right_panel.py`
- Test: `tests/test_model_fields.py`, `tests/test_excel_io.py`, `tests/test_engine_convert.py`,
  `tests/test_engine_pp_pf.py`, `tests/test_validate.py`

**Interfaces:**
- Produces:
  - `Load.q: Optional[float] = None`: Q tetap (Mvar); bila terisi menggantikan Q dari `pf`. Q yang
    dipakai mesin = `q * gf`, dengan `gf` faktor beban yang sama dengan P.
  - `Network.growth: Optional[dict] = None`: {tahun: faktor}; `None` = tabel `GROW`. Ditulis ke
    `to_dict()` hanya bila bukan `None`.
  - `Network.growth_factor(year: int) -> float`: dipakai `convert.build_plan` menggantikan
    `model.growth(year)`. Tahun di luar tabel = 1,0.
  - `GEN_TYPES["other"] = {"n": "Lainnya", "l": "L", "tok": "gen-other"}`, ditambahkan di akhir
    `GEN_ORDER`; `AVAIL_DEFAULT["other"] = 1.0`.
  - Excel: kolom beban "Q (Mvar)" opsional; lembar baru "Pertumbuhan" dengan kolom "Tahun" dan "Faktor".
    Lembar ini hanya ditulis bila `growth` terisi; lembar kosong atau tidak ada berarti `None`.
  - V02 saluran: galat hanya bila X kosong atau ≤ 0, atau R kosong atau < 0. R = 0 dengan X > 0 sah.

- [ ] **Step 1: Tulis tes yang gagal.**
  - `test_load_q_menggantikan_pf`: beban 10 MW, pf 0,9, q −5 → Q di `PFCase` dan di jaringan pandapower
    = −5·gf.
  - `test_growth_model_menggantikan_grow`: `growth={2026: 1.0, 2030: 1.0, 2035: 1.0}` → beban 2035 tidak
    dikali 1,578. `growth=None` → perilaku lama.
  - `test_model_hash_model_lama_tetap`: model contoh tanpa field baru → `model_hash` sama dengan sebelum
    perubahan (bandingkan dengan nilai yang dihitung di commit dasar).
  - `test_excel_roundtrip_q_dan_pertumbuhan`.
  - `test_v02_saluran_r_nol_sah` dan `test_v02_saluran_x_nol_galat`.
  - `test_gen_other_ketersediaan_satu`.
- [ ] **Step 2: Jalankan tes; semua gagal karena field atau perilaku belum ada.**
- [ ] **Step 3: Implementasi.**
  - `q_mvar` tetap untuk jalur `pf`. Tambah fungsi `load_q(d, gf) -> float` di `model.py` yang memilih
    `q` bila terisi, dan pakai fungsi itu di `convert.py` (baris yang sekarang memanggil `q_mvar`) dan
    di `pp_pf`.
  - Pemeriksaan pf di `convert.py` (sekitar baris 359) tidak berlaku bila `q` terisi.
  - Label panel properti beban: "Q tetap (Mvar)", dengan keterangan "kosong = dari faktor daya".
  - Token warna `gen-other` di tema, abu netral yang sudah ada.
- [ ] **Step 4: Jalankan tes yang disentuh, lalu seluruh tes non-UI. Semua lulus.**
- [ ] **Step 5: Commit** "Model: Q tetap beban, faktor pertumbuhan per model, jenis pembangkit Lainnya".

### Task 2: Pembaca berkas MATPOWER

**Files:**
- Create: `nusagrid/core/matpower.py`
- Create: `tests/data/matpower/case14.m`, `case_ieee30.m`, `case118.m`, `README.md`
- Test: `tests/test_matpower.py`

**Interfaces:**
- Produces:
  - `@dataclass MpcCase`: `name: str`, `base_mva: float`, `bus: list[list[float]]`,
    `gen: list[list[float]]`, `branch: list[list[float]]`, `bus_name: Optional[list[str]]`.
  - `parse_mpc(text: str, name: str = "") -> MpcCase`. Melempar `MpcError(ValueError)` berpesan
    Indonesia bila berkas tidak terbaca.
  - Konstanta indeks kolom MATPOWER versi 2 (mis. `BUS_I, BUS_TYPE, PD, QD, GS, BS, VM, VA, BASE_KV`;
    `GEN_BUS, PG, QG, QMAX, QMIN, VG, GEN_STATUS, PMAX`; `F_BUS, T_BUS, BR_R, BR_X, BR_B, RATE_A, TAP,
    SHIFT, BR_STATUS`).

- [ ] **Step 1: Salin fixture.**
  - Berkas sudah diunduh ke `C:\Users\azhar.sodik\AppData\Local\Temp\claude\s\892807832839\scratchpad\mpc\`.
    Bila folder itu sudah terhapus, unduh dari
    `https://raw.githubusercontent.com/MATPOWER/matpower/master/data/<nama>.m`.
  - `README.md` mencatat sumber, tanggal unduh (2026-12-15), lisensi BSD-3-Clause MATPOWER, dan
    alasan memakai case_ieee30 (Keputusan 2).
- [ ] **Step 2: Tulis tes yang gagal.**
  - `test_parse_case14`: 14 bus, 5 pembangkit, 20 cabang, `base_mva == 100`, baris bus 1 tipe 3,
    VM 1,06.
  - `test_parse_case118`: 118 bus, 54 pembangkit, 186 cabang.
  - `test_parse_variasi_format`: teks kecil buatan tes, dengan komentar di akhir baris, baris lanjutan
    `...`, `mpc.bus_name = {'A'; 'B'};`, blok `mpc.gencost`, 4 kolom tambahan di `mpc.bus`, baris
    terakhir tanpa `;`, dan notasi `1e-3` → terbaca benar; `bus_name == ["A", "B"]`.
  - `test_parse_berkas_rusak`: tanpa `mpc.bus`, kolom kurang dari 13 di `mpc.bus`, dan teks "abc" di
    matriks. Masing-masing melempar `MpcError` yang pesannya menyebut bagian yang rusak.
- [ ] **Step 3: Jalankan; gagal karena modul belum ada.**
- [ ] **Step 4: Implementasi.** Buang komentar `%` (di luar string), gabungkan baris `...`, lalu ambil
  blok `mpc.<nama> = [ ... ];` dengan regex non-serakah. Baris dipisah oleh `;` atau baris baru. Kolom
  sesudah kolom standar diabaikan. `mpc.version` selain `'2'` → `MpcError`.
- [ ] **Step 5: Jalankan; lulus. Commit** "Pembaca berkas kasus MATPOWER".

### Task 3: Pemetaan MATPOWER ke model NUSAGRID

**Files:**
- Create: `nusagrid/core/import_mpc.py`
- Test: `tests/test_import_mpc.py`

**Interfaces:**
- Consumes: `parse_mpc`, `MpcCase` (Task 2); `Load.q`, `Network.growth`, `GEN_TYPES["other"]` (Task 1).
- Produces:
  - `import_matpower(path: str, base_kv: float = 138.0) -> ImportResult`. `base_kv` dipakai untuk bus
    yang BASE_KV-nya 0.
  - `needs_base_kv(path: str) -> bool`: True bila ada bus dengan BASE_KV 0. Dipakai dialog di Task 6.
  - `mpc_to_network(case: MpcCase, base_kv: float = 138.0) -> tuple[Network, list[ImportIssue]]`.
    Dipakai tes validasi.

Pemetaan (spec §13 dan §18.6). Simbol: `Sb = base_mva`, `Zb = kV² / Sb`, dan `f = 60` Hz
(`net.f_hz = 60`, dicatat sebagai asumsi; hasil tidak bergantung pada f karena C dihitung balik dengan f
yang sama).

| MATPOWER | NUSAGRID |
|---|---|
| bus | `Bus(id=f"{stem}-{n}", nm=bus_name atau f"Bus {n}", kv=BASE_KV atau base_kv, tp={3:"Slack",2:"PV",1:"PQ"}, cod=2026)`, posisi kosong |
| bus PD/QD | `Load(id=f"D{n}", mw=PD, q=QD, pf=PD/√(PD²+QD²) atau 1,0 bila S = 0)`, dibuat bila PD ≠ 0 atau QD ≠ 0 |
| bus BS | `Cap(id=f"K{n}", mvar=BS)` bila BS ≠ 0 |
| bus GS ≠ 0 | dilewati, dengan peringatan "GS {x} MW di bus {n} tidak dimodelkan" |
| cabang TAP = 0, SHIFT = 0, kV kedua ujung sama | `Line(len=1.0, r=R·Zb, x=X·Zb, c=B/Zb/(2πf)·1e9 nF/km, rate=RATE_A atau None, cond=None, ckt=1)` |
| cabang lain | `Trafo` (rincian di Step 3) |
| gen | `Gen(tp="other", mw=PMAX, p=PG, vset=VG, qmin=QMIN, qmax=QMAX)` |

Aturan:
- Elemen dengan status 0 dan bus tipe 4 beserta elemen yang terhubung dilewati, dengan peringatan.
- Bus PV tanpa pembangkit aktif menjadi PQ, dengan peringatan.
- PMAX ≤ 0 → `mw = max(PG, 1.0)`, dengan peringatan.
- `net.growth = {y: 1.0 for y, _ in VARIANTS}`.
- `title` = nama berkas tanpa ekstensi.
- Peringatan asumsi: "Tegangan dasar {base_kv} kV dipakai untuk {k} bus tanpa BASE_KV" dan
  "Frekuensi 60 Hz".

- [ ] **Step 1: Tulis tes yang gagal.**
  - `test_case14_jumlah_elemen`: 14 bus, 17 saluran, 3 trafo, 5 pembangkit, 11 beban, 1 kapasitor 19 Mvar
    di bus 9.
  - `test_impedansi_saluran_tepat`: R, X, C pada saluran 1–2 case14 sama dengan R·Zb dll. dalam 1e-12
    relatif.
  - `test_trafo_case14_vk_vkr`: cabang 4–7 (TAP 0,978) → `mva == 100`, `vkr == 0`,
    `vk == |z|·100` (z = 0,20912j), dan tap menghasilkan rasio 0,978 di sisi bus 4.
  - `test_elemen_tak_aktif_dilewati_dengan_peringatan`: kasus kecil buatan tes dengan bus tipe 4, cabang
    status 0, gen status 0, GS ≠ 0, dan bus PV tanpa gen → elemen terkait tidak ada di model, satu
    peringatan per hal, dan model hasilnya bisa dihitung `run_power_flow` tanpa PF07.
  - `test_model_impor_tanpa_galat_validasi`: `validate(net, 2026)` pada ketiga kasus tidak punya isu
    `alarm`.
  - `test_cocok_dengan_pandapower_from_ppc` (skipif tanpa pandapower), berparameter ketiga kasus:
    `run_power_flow(net, 2026, PowerFlowOptions(enforce_q_limits=False, level=1.0))` vs pandapower
    `from_ppc` pada larik yang sama (`runpp(enforce_q_lims=False, tolerance_mva=1e-10)`). |ΔV| ≤ 1e-6 dan
    |Δθ| ≤ 1e-4°, dengan sudut dibandingkan relatif terhadap bus slack. **Ini tes penentu benar-tidaknya
    pemetaan.**
- [ ] **Step 2: Jalankan; gagal karena modul belum ada.**
- [ ] **Step 3: Implementasi trafo.**
  - τ = TAP bila ≠ 0, selain itu 1,0; θ = SHIFT.
  - `mva` = RATE_A bila > 0, selain itu Sb.
  - `vkr = R·100·mva/Sb` dan `vk = |R + jX|·100·mva/Sb`.
  - `kv_hv` dan `kv_lv` dari kV kedua bus (sama besar bila sama).
  - Ujung `a` = bus "from" (sisi tap, ketetapan 18.1). Tap tetap: `tap_side` = sisi tempat bus "from"
    berada, `tap_neutral = 0`, `tap_pos = 1`, `tap_step = (τ − 1)·100`, `shift = θ`.
  - B cabang trafo ≠ 0 (2 cabang di case118): bagi dua ke kedua bus sebagai `Cap` dengan
    `mvar = B·Sb/2` per bus, digabung dengan BS bus bila ada. Ini rangkaian pi yang sama dengan MATPOWER.
  - Konvensi letak impedansi MATPOWER (rasio ideal di sisi from, impedansi di sisi to) bisa berbeda dengan
    trafo pandapower. Bila `test_cocok_dengan_pandapower_from_ppc` gagal di trafo, cocokkan
    `tap_side`, `kv_hv/kv_lv`, dan `vk` dengan cara `pandapower.converter.pypower.from_ppc` membangun
    trafonya. Jangan melonggarkan toleransi.
- [ ] **Step 4: Jalankan tes; lulus. Cek silang native ikut lulus: hasil tidak punya PF15.**
- [ ] **Step 5: Commit** "Impor kasus MATPOWER ke model NUSAGRID".

### Task 4: Impor jaringan pandapower (.json)

**Files:**
- Create: `nusagrid/engine/import_pp.py`
- Test: `tests/test_import_pp.py`

**Interfaces:**
- Consumes: `ImportResult`, `ImportIssue` (`excel_io`); field Task 1.
- Produces:
  - `import_pandapower(path: str) -> ImportResult` (membaca dengan `pandapower.from_json`).
  - `pp_to_network(ppnet) -> tuple[Network, list[ImportIssue]]`.

Pemetaan:

| pandapower | NUSAGRID |
|---|---|
| `bus` (`in_service`) | `Bus(id=f"B{idx}", nm=name atau f"Bus {idx}", kv=vn_kv, tp="PQ")`. `geo` titik GeoJSON → `lat`, `lon` |
| `ext_grid` | bus menjadi Slack, ditambah `Gen(tp="import", mw=max_p_mw atau 1,5 × total P beban jaringan, vset=vm_pu)`. Peringatan bila `max_p_mw` kosong |
| `gen` | `Gen(tp="other", mw=max_p_mw atau p_mw, p=p_mw, vset=vm_pu, qmin, qmax)`. Bus menjadi PV, kecuali Slack |
| `sgen` | Beban negatif `Load(mw=−p_mw·scaling, q=−q_mvar·scaling)`, dengan peringatan. Model belum punya pembangkit tanpa pengatur tegangan, dan beban negatif menghasilkan injeksi P/Q yang sama |
| `load` | `Load(mw=p_mw·scaling, q=q_mvar·scaling)` |
| `shunt` | `Cap(mvar=−q_mvar·step)`. `p_mw ≠ 0` → peringatan |
| `line` | `Line(len=length_km, r=r_ohm_per_km, x=x_ohm_per_km, c=c_nf_per_km, rate=√3·kV·max_i_ka·parallel atau None, ckt=parallel)` |
| `trafo` | `Trafo(mva=sn_mva, vk=vk_percent, vkr=vkr_percent, kv_hv=vn_hv_kv, kv_lv=vn_lv_kv, pfe=pfe_kw, i0=i0_percent, shift=shift_degree, tap_*)`, a = hv_bus |
| `switch` bus–bus tertutup | kedua bus digabung (union-find; id bus terkecil dipertahankan) |
| `switch` saluran/trafo terbuka | elemen itu dilewati |
| `trafo3w`, `impedance`, `ward`, `xward`, `dcline`, `storage`, dan lainnya yang tidak kosong | dilewati, dengan satu peringatan per jenis: "{n} {jenis} tidak didukung NUSAGRID dan tidak diimpor" |

`in_service=False` dilewati, dengan peringatan. `net.f_hz` = `ppnet.f_hz`, dan `growth` = 1,0 seperti
Task 3.

- [ ] **Step 1: Tulis tes yang gagal** (semua skipif tanpa pandapower, kecuali yang terakhir).
  - `test_case14_bawaan_cocok_runpp`: `pandapower.networks.case14()` → `to_json` ke tmp → `import_pandapower` →
    `run_power_flow(..., enforce_q_limits=False)` vs `runpp` pada jaringan asli. Batas validasi ketat.
  - Uji yang sama untuk `case118()`.
  - `test_jaringan_kecil_lengkap`: jaringan buatan tes dengan ext_grid, gen, sgen, shunt, switch bus–bus
    tertutup, switch saluran terbuka, saluran tak aktif, trafo bertap, dan satu `trafo3w` → hasil cocok
    dengan runpp pada jaringan yang sama tanpa trafo3w; ada peringatan untuk trafo3w, sgen, dan saluran
    tak aktif.
  - `test_impor_pp_tanpa_pandapower_gagal_jelas`: dengan `pp_net.available` di-monkeypatch False →
    `ImportResult.ok` False dan pesannya sesuai Global Constraints.
- [ ] **Step 2: Jalankan; gagal.**
- [ ] **Step 3: Implementasi** sesuai tabel. Impor pandapower dilakukan di dalam fungsi, bukan di tingkat
  modul.
- [ ] **Step 4: Jalankan; lulus.**
- [ ] **Step 5: Commit** "Impor jaringan pandapower (.json)".

### Task 5: Penataan otomatis berlapis dan perintah tata ulang

**Files:**
- Modify: `nusagrid/core/layout.py`, `nusagrid/core/document.py`
- Test: `tests/test_layout.py` (baru), `tests/test_document.py`

**Interfaces:**
- Produces:
  - `layered_layout(net: Network, only_unplaced: bool = True) -> int`: menempatkan bus dan
    mengembalikan jumlah bus yang ditempatkan. `auto_layout` lama dipertahankan sebagai nama alias yang
    memanggil `layered_layout(net, True)`, karena dipakai `excel_io`.
  - `Document.relayout(all_buses: bool) -> int`: satu langkah undo berteks "Tata ulang diagram"; 0 bus
    = tidak ada langkah.
  - `count_crossings(net: Network) -> int`: jumlah pasangan cabang yang garisnya bersilangan, untuk tes.

Algoritma:
- Lapisan dari BFS mulai bus Slack, satu komponen per blok horizontal.
- Dalam satu lapisan, bus dikelompokkan per kV, tegangan tertinggi di kiri.
- Urutan dalam lapisan diperbaiki dengan barycenter (rata-rata posisi tetangga di lapisan sebelumnya
  dan sesudahnya), 4 sapuan bolak-balik.
- Jarak antarbatang: lebar batang `w` + 40 px. Jarak antarlapisan: 125 px.
- Lebar batang `w` dipilih agar label nama tidak bertumpuk: minimal 7 px per karakter nama, minimal
  100.
- Kanvas tidak dibatasi `DIAGRAM_W`. Pastikan pemandangan (scene) kanvas mengikuti batas bus.

- [ ] **Step 1: Tulis tes yang gagal.**
  - `test_tata_118_tanpa_tumpuk`: case118 hasil `import_matpower` → setiap pasangan persegi batang bus
    (x..x+w, y..y+BAR_H+16 untuk label) tidak beririsan.
  - `test_tata_118_silang_lebih_sedikit`: `count_crossings` hasil `layered_layout` lebih kecil dari hasil
    `auto_layout` lama di commit dasar (simpan angka lama di tes sebagai konstanta beserta komentar).
  - `test_tata_hanya_bus_tanpa_posisi`: model contoh dengan dua bus baru tanpa posisi → hanya dua bus
    itu yang berubah.
  - `test_relayout_satu_langkah_undo`: `relayout(True)` lalu `undo()` → semua posisi kembali.
- [ ] **Step 2: Jalankan; gagal.**
- [ ] **Step 3: Implementasi.**
- [ ] **Step 4: Jalankan; lulus, termasuk `tests/test_excel_io.py` (impor CSV memakai `auto_layout`).**
- [ ] **Step 5: Commit** "Penataan otomatis berlapis dan perintah tata ulang".

### Task 6: Menu impor dan perintah tata ulang di antarmuka

**Files:**
- Modify: `nusagrid/ui/file_actions.py`, `nusagrid/ui/main_window.py` (dan toolbar diagram, di tempat
  perintah tata letak lain berada)
- Test: `tests/test_ui.py`

**Interfaces:**
- Consumes: `import_matpower`, `needs_base_kv` (Task 3); `import_pandapower` (Task 4);
  `Document.relayout` (Task 5).
- Produces:
  - Dua baris baru di `IMPORT_ROWS` sesudah baris Excel:
    - `("Kasus MATPOWER", ".m versi 2, mis. case14 sampai case118", True)`;
    - `("Jaringan pandapower", ".json dari pandapower.to_json", True)`.
  - `FileActions.ask_base_kv() -> Optional[float]`: dialog angka, bawaan 138, minimal 0,1. Bisa diganti
    saat uji, seperti `show_import_summary`.
  - `import_paths` mengenali `.m` dan `.json`. Bila `.m` butuh tegangan dasar, panggil `ask_base_kv`;
    batal berarti impor dibatalkan.
  - Perintah "Tata ulang diagram" dengan dua pilihan: "Hanya bus tanpa posisi" dan "Semua bus".

- [ ] **Step 1: Tulis tes yang gagal.**
  - `test_impor_matpower_bisa_diundo`: impor `tests/data/matpower/case14.m` (dengan `ask_base_kv`
    diganti agar mengembalikan 138) → 14 bus, semua punya posisi, judul "case14". Undo → model contoh
    kembali.
  - `test_impor_gagal_tampil_sebagai_peringatan`: berkas `.m` rusak → `warn` dipanggil sekali, model
    tidak berubah.
  - `test_menu_impor_baris_baru_aktif`.
  - `test_tata_ulang_dari_antarmuka`.
- [ ] **Step 2: Jalankan; gagal.**
- [ ] **Step 3: Implementasi.** Indeks `do_import` bergeser: periksa semua pemakai `IMPORT_ROWS` dan
  indeksnya (`main_window.py:216`).
- [ ] **Step 4: Jalankan `tests/test_ui.py`; lulus.**
- [ ] **Step 5: Commit** "Menu impor MATPOWER dan pandapower, perintah tata ulang diagram".

### Task 7: Tes validasi IEEE dan tes kinerja

**Files:**
- Create: `tests/test_validation_ieee.py`, `tests/test_perf_pf.py`
- Modify: `README.md`, `docs/Catatan-Desain.md` (bagian baru "Impor dan validasi")

**Interfaces:**
- Consumes: semua task sebelumnya.

- [ ] **Step 1: Tulis tes validasi** (berparameter case14, case_ieee30, case118; skipif tanpa
  pandapower untuk bagian pandapower).
  - `test_validasi_ketat`: lewat jalur impor aplikasi (`import_matpower`), mesin utama, dan
    `enforce_q_limits=False` vs pandapower `from_ppc`. Batas validasi ketat.
  - `test_cek_silang_native_lolos`: hasil yang sama tidak punya PF15. `engine="native"` juga konvergen
    dan cocok dengan mesin utama dalam batas ketat.
  - `test_kewajaran_terhadap_solusi_tercatat`: dengan batas per kasus dari Global Constraints. Komentar
    tes merujuk Keputusan 1.
  - `test_tanpa_pandapower_native_tetap_jalan`: impor dan aliran daya native berjalan pada ketiga kasus.
- [ ] **Step 2: Tulis tes kinerja** (`@pytest.mark.slow`).
  - `test_pf_2000_bus_dalam_3_detik`: model 2.000 bus buatan (pakai pembuat model realistis di
    `tests/test_diagnose.py`, `realistic_2000`), `run_power_flow` dengan pandapower.
  - `test_suntingan_dalam_200_ms`: satu `Document` edit atribut beban pada model itu, termasuk
    `refresh_analysis`.
  - `test_kanvas_gambar_ulang_dalam_1_detik`: menggambar ulang skematik model itu di `offscreen`.
- [ ] **Step 3: Jalankan.**
  - Tes validasi harus lulus tanpa perubahan kode; bila ada yang gagal, perbaiki di Task 3 (jalur
    impor), bukan di tes.
  - Bila tes kinerja melewati batas, catat angkanya dan lapor sebagai DONE_WITH_CONCERNS. Jangan
    menaikkan batas.
- [ ] **Step 4: Dokumentasi.**
  - README: impor MATPOWER dan pandapower, serta tabel validasi berisi selisih terbesar hasil ukur.
  - Catatan-Desain: pemetaan, Keputusan 1–5, dan keterbatasan (sgen menjadi beban negatif; trafo3w,
    impedance, ward, dan dcline tidak diimpor; GS tidak dimodelkan).
- [ ] **Step 5: Commit** "Validasi IEEE 14/30/118 dan tes kinerja; dokumentasi impor".

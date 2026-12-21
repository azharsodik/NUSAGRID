# Peta geografis tahap 2: menyunting GI dan rute saluran — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pengguna dapat menyeret GI dan membentuk rute saluran langsung di peta, menyimpannya di Excel/CSV, dan diberi tahu bila panjang saluran berbeda dari panjang rutenya.

**Architecture:**
- `Line.route` menyimpan titik belok sebagai tuple tak berubah. Kolom ini data tata letak, jadi tidak mengubah sidik model.
- `core/route.py` (inti murni) adalah satu-satunya sumber titik dan panjang rute. Peta, panel, DG12, dan GeoJSON memakainya.
- Penyuntingan di peta hidup di `ui/map_edit.py`. Selama menyeret, pratinjau digambar di lapisan depan tanpa membangun ulang adegan. Melepas tombol menjalankan satu perintah `Document`.

**Tech Stack:** Python 3.13, PySide6 6.12, openpyxl. Tidak ada dependensi baru.

**Spec:** `docs/superpowers/specs/2026-12-20-peta-geografis-design.md` §7.1, §8, §10, §11, §14.2, §14.4 (kalimat terakhir). Tahap berikut: (3) lapisan ubin dan cache, (4) KML/GeoJSON.

## Keputusan rencana yang perlu dicek pengguna

1. **DG12 hanya menilai saluran yang punya titik belok.** Panjang bawaan saluran baru adalah jarak lurus × 1,2. Bila garis lurus ikut dinilai, hampir semua saluran tanpa rute memberi temuan palsu.
2. **DG07 tidak menilai saluran yang punya rute.** DG12 lebih teliti untuk saluran itu, dan dua temuan untuk kolom yang sama membingungkan.
3. **DG12 menawarkan perbaikan "Ubah panjang saluran menjadi panjang rute"** dengan keyakinan sedang, jadi tidak ikut tombol "Perbaiki semua yang berkeyakinan tinggi". Selisih dihitung terhadap panjang rute: |len − rute| / rute > 0,10.
4. **Panel saluran:** "Panjang rute" bila ada titik belok, "Jarak lurus GI" bila tidak ada. Tanpa koordinat: "–".
5. **Saluran sejajar:** jarak antarsirkuit 5 px di layar, dikelompokkan menurut pasangan GI dan rute yang sama (arah a–b atau b–a dianggap sama).
6. **Bus baru pada GI yang ada:** 150 kV (bawaan alat Bus), koordinat dan `site` GI itu. Di diagram diletakkan di bawah bus terbawah GI itu, turun per 80 px sampai kosong.
7. **Ekspor GeoJSON mengikuti rute sekarang**, bukan menunggu tahap 4, supaya berkas ekspor tidak berbeda dari peta.
8. **`Esc` selama menyeret membatalkan** tanpa langkah riwayat.

## Global Constraints

- **Dependensi:** PySide6, openpyxl, dan pustaka standar yang sudah dipakai. Tidak ada dependensi baru.
- **Inti tanpa Qt:** `nusagrid/core` tidak mengimpor Qt maupun pandapower.
- **Kompatibilitas:** membuka model lama tidak mengubah sidik model atau angka hasil. `route` masuk `LAYOUT_KEYS` dan `OPTIONAL_KEYS`, dan tidak ditulis bila kosong.
- **Rute tidak mengubah perhitungan apa pun.** Panjang saluran (`len`) hanya berubah bila pengguna menyuntingnya atau menerapkan perbaikan DG12.
- **Riwayat:** setiap aksi sunting tepat satu langkah dan dapat diurungkan. Aksi tanpa perubahan tidak menambah langkah.
- **Koordinat:** dibulatkan 6 desimal, lintang dipotong ke ±85,0511°, bujur dinormalkan ke [−180, 180).
- **Kinerja (2.000 GI, laptop tersambung listrik):** geser, zoom, dan seret ≤ 50 ms per bingkai; bangun ulang ≤ 300 ms.
- **Tes tidak memakai internet** dan tidak menulis registri.
- **Bahasa:** teks antarmuka berbahasa Indonesia; angka desimal memakai koma (`fmt`).
- **Trailer commit:** `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Klik biasa pada GI (tangan sedikit bergeser < 5 px)** memilih GI dan tidak memindahkannya. Task 4, `test_klik_gi_tidak_memindahkan`.
2. **Adegan dibangun ulang di tengah seretan** (klik memilih GI, dan pilihan memicu bangun ulang): seretan tetap berjalan. Task 4, `test_seret_gi_bertahan_saat_bangun_ulang`.
3. **Undo setelah menyunting rute** mengembalikan rute lama; snapshot riwayat tidak ikut berubah. Task 2, `test_rute_undo_redo`.
4. **Lembar Rute yang diacak, berisi urutan ganda, atau ID salah** dibaca sebisanya dengan peringatan, tanpa menggagalkan impor. Task 3, `test_rute_baris_salah_dilewati`.
5. **GI sebagian busnya tanpa koordinat:** setelah diseret, semua busnya berkoordinat sama. Task 2, `test_pindah_gi_semua_bus`.

---

### Task 1: Pisahkan peta dasar dari `geomap.py`

`geomap.py` sudah 1.708 baris dan tahap ini menambah penyuntingan. Task ini hanya memindahkan kode.

**Files:**
- Create: `nusagrid/ui/basemap_item.py`
- Modify: `nusagrid/ui/geomap.py`, `tests/test_ui_geomap.py`, `tests/test_perf_pf.py` (hanya sasaran impor dan monkeypatch)

**Interfaces:**
- Produces: `nusagrid.ui.basemap_item` berisi `_BasemapLoader`, `_freeze_basemap`, `_LOADER`, `basemap_loader`, `path_zoom`, `BasemapPaths`, `BasemapItem`, beserta pembantu dan konstanta yang hanya dipakai kelas itu. `geomap.py` mengimpor yang dibutuhkannya dan tidak diimpor balik.

- [ ] **Step 1:** Pindahkan kode tanpa mengubah isinya. Monkeypatch tes diarahkan ke modul tempat nama itu dibaca.
- [ ] **Step 2:** Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_geomap.py tests/test_ui_overlay.py tests/test_basemap.py -q`
  Expected: PASS dengan jumlah tes sama seperti sebelum pemindahan.
- [ ] **Step 3:** Run: `git diff --color-moved=dimmed-zebra --stat`, dan periksa bahwa tidak ada badan fungsi yang berubah.
- [ ] **Step 4:** Commit: `git commit -m "Pindahkan peta dasar dari geomap.py ke basemap_item.py"`

### Task 2: Data rute, geometri rute, dan perintah dokumen

**Files:**
- Create: `nusagrid/core/route.py`, `tests/test_route.py`
- Modify: `nusagrid/core/model.py`, `nusagrid/core/document.py`, `nusagrid/engine/postprocess.py` (`LAYOUT_KEYS`), `tests/test_document.py` (penjaga `clone`)

**Interfaces:**
- Produces di `model.py`: `Line.route: Optional[tuple] = None`, kolom terakhir. `Line.__post_init__` menormalkan daftar apa pun menjadi tuple berisi tuple `(float, float)`; kosong menjadi `None`.
- Produces di `core/route.py`:
  - `site_coords(net) -> dict[str, tuple[float, float]]`: koordinat bus pertama yang berkoordinat di tiap GI.
  - `line_points(line, bus_map: dict, coords: dict) -> Optional[tuple]`: GI a, titik belok, GI b sebagai (lat, lon). `None` bila salah satu GI tanpa koordinat, bus tidak ada, atau kedua ujung di GI yang sama.
  - `line_route_km(line, bus_map, coords) -> Optional[float]`.
- Produces di `Document` (semua mengembalikan `False` tanpa langkah riwayat bila tidak ada yang berubah):
  - `move_site(site: str, lat: float, lon: float) -> bool`
  - `insert_bend(line_id: str, index: int, lat: float, lon: float) -> bool`
  - `move_bend(line_id: str, index: int, lat: float, lon: float) -> bool`
  - `delete_bend(line_id: str, index: int) -> bool`
  - `add_bus_to_site(bus_id: str) -> str`: id bus baru di GI milik `bus_id`.

- [ ] **Step 1: Write the failing tests**
  - `tests/test_route.py`:
    - `test_titik_dan_panjang_rute`: GI (0, 0) dan (0, 2) dengan belok (1, 1). `line_points` = `((0,0),(1,1),(0,2))`, dan `line_route_km` = `polyline_km` titik itu. Tanpa rute hasilnya `haversine_km(0,0,0,2)`.
    - `test_rute_tanpa_koordinat_atau_satu_gi`: keduanya `None`.
    - `test_rute_kamus_bolak_balik`: `Network.from_dict(json.loads(json.dumps(net.to_dict())))` memberi `route` yang sama; tanpa rute, kunci `"route"` tidak ada di kamus.
    - `test_rute_tidak_mengubah_sidik`: `model_hash` sama sebelum dan sesudah rute ditambah.
  - `tests/test_document.py`:
    - `test_pindah_gi_semua_bus`: GI berisi tiga bus, satu tanpa koordinat. `move_site(site, 1.23456789, 110.5)` memberi ketiganya (1.234568, 110.5) dalam satu langkah; undo mengembalikan `None`; memanggil lagi dengan nilai sama mengembalikan `False`.
    - `test_rute_undo_redo`: sisip dua titik, geser satu, hapus satu. Panjang `past` bertambah 4. Empat kali undo mengembalikan `route is None`, dan redo memulihkannya.
    - `test_indeks_belok_di_luar_rentang`: `move_bend`/`delete_bend` pada indeks yang tidak ada mengembalikan `False`.
    - `test_tambah_bus_ke_gi`: `site`, `lat`, `lon` sama dengan GI; kV 150; kotaknya di diagram tidak bertumpuk dengan bus lain.
    - Penjaga `test_field_elemen_model_bernilai_tunggal` mengecualikan tepat `("line", "route")` dan menegaskan isinya tuple.
- [ ] **Step 2:** Run: `.venv/Scripts/python.exe -m pytest tests/test_route.py tests/test_document.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.** Teks riwayat: `Pindah GI <KODE>`, `Tambah titik belok <id saluran>`, `Geser titik belok <id saluran>`, `Hapus titik belok <id saluran>`, `Tambah bus <KODE> di GI <KODE GI>`. Pembulatan dan pemotongan koordinat ada di satu pembantu yang juga dipakai `UiState.canvas_click_map`.
- [ ] **Step 4:** Run perintah Step 2, ditambah `tests/test_engine_present.py tests/test_model_fields.py` — Expected: PASS.
- [ ] **Step 5:** Commit: `git commit -m "Rute saluran: data, geometri, dan perintah sunting"`

### Task 3: Excel, CSV, GeoJSON, panel, dan DG12

**Files:**
- Modify: `nusagrid/core/excel_io.py`, `nusagrid/core/diagnose.py`, `nusagrid/core/viewmodel.py`
- Test: `tests/test_excel_io.py`, `tests/test_diagnose.py`, `tests/test_viewmodel.py`

**Interfaces:**
- Consumes: `core/route.py` dan `Line.route` dari Task 2.
- Produces: lembar `Rute` dan `<base>_Rute.csv` dengan judul `["ID saluran", "Urutan", "Lintang", "Bujur"]`; `Thresholds.route_dev: float = 0.10`; aturan `DG12`.

- [ ] **Step 1: Write the failing tests**
  - `test_rute_excel_bolak_balik` dan `test_rute_csv_bolak_balik`: dua saluran berute kembali persis sama.
  - `test_tanpa_rute_tanpa_lembar`: model contoh tidak menghasilkan lembar atau CSV Rute, dan impornya tidak memberi peringatan tentang Rute.
  - `test_rute_baris_salah_dilewati`: satu lembar berisi ID tak dikenal, lintang 95, bujur "abc", urutan kosong, baris teracak, dan urutan ganda. Empat baris pertama dilewati, masing-masing dengan satu `ImportIssue` level `warning` pada tabel "Rute" dan nomor baris yang benar. Sisanya diurutkan menurut Urutan, dan urutan ganda mempertahankan urutan baris.
  - `test_geojson_memakai_rute`: koordinat LineString = GI a, titik belok, GI b sebagai [bujur, lintang].
  - `test_dg12_muncul_dan_hilang`: rute 100 km. Panjang 111 memberi DG12 `caution`, dan 109 tidak. Setelah `apply_patches`, temuan hilang dan `len` = panjang rute dibulatkan 1 desimal.
  - `test_dg12_tidak_menilai`: saluran tanpa rute, `eq=True`, tanpa koordinat ujung, dan panjang kosong tidak memberi DG12.
  - `test_dg07_diam_bila_ada_rute`.
  - `test_panel_panjang_rute`: baris baca saja menurut Keputusan 4.
- [ ] **Step 2:** Run: `.venv/Scripts/python.exe -m pytest tests/test_excel_io.py tests/test_diagnose.py tests/test_viewmodel.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement**
  - Rentang sah impor: lintang ±90, bujur ±180.
  - CSV Rute dikenali dari judulnya, seperti `_Model.csv`, dan dibaca setelah `_build`.
  - DG12: judul "Panjang saluran berbeda dari panjang rute di peta", dengan ID saluran dan kedua angka di rincian. `_sev(MEDIUM)`, `ignore_key("DG12", "line", l.id, "len", l.len)`. Saluran yang `len`-nya sudah dilaporkan DG06 dilewati.
- [ ] **Step 4:** Run perintah Step 2, ditambah `tests/test_diagnose_fuzz.py` — Expected: PASS.
- [ ] **Step 5:** Commit: `git commit -m "Rute di Excel, CSV, GeoJSON, dan panel; pemeriksaan DG12"`

### Task 4: Menyeret GI dan menambah bus ke GI

**Files:**
- Create: `nusagrid/ui/map_edit.py`, `tests/test_ui_map_edit.py`
- Modify: `nusagrid/ui/geomap.py`, `nusagrid/ui/state.py`

**Interfaces:**
- Consumes: `Document.move_site`, `Document.add_bus_to_site`.
- Produces:
  - `map_edit.MapEditor(view: GeoView)` dengan `press(e) -> bool`, `move(e) -> bool`, `release(e) -> bool`, `cancel() -> bool`, `paint(p)`, dan `active: bool`. `True` berarti peristiwa sudah ditangani. `GeoView` memanggilnya sebelum logika gesernya sendiri, dan `paint` dari `drawForeground`.
  - `UiState.pick_site(bus_id: str)`: alat Bus memanggil `add_bus_to_site`, alat lain meneruskan ke `pick_bus`. Dipakai titik dan label GI di peta. Skematik tetap memakai `pick_bus`.

- [ ] **Step 1: Write the failing tests** (peristiwa tetikus sungguhan lewat `QTest`/`QMouseEvent`)
  - `test_seret_gi_satu_langkah`: seret 80 px. `lat`/`lon` semua bus GI itu sama dengan `geo_at` titik lepas (toleransi 1 px, tanpa melompat sejauh selisih titik tekan dari pusat titik); satu langkah riwayat; undo memulihkan.
  - `test_klik_gi_tidak_memindahkan`: gerak 3 px memilih GI tanpa langkah riwayat.
  - `test_seret_gi_bertahan_saat_bangun_ulang`: panggil `rebuild()` di antara dua gerakan; hasil akhirnya tetap benar.
  - `test_esc_membatalkan_seret`: koordinat dan riwayat tidak berubah, dan alat serta pilihan tetap.
  - `test_seret_tidak_membangun_ulang`: `rebuild` tidak dipanggil oleh gerakan seret.
  - `test_seret_gi_hanya_alat_pilih`: dengan alat Saluran, menyeret GI tidak memindahkannya.
  - `test_alat_bus_pada_gi`: klik titik GI dengan alat Bus menambah satu bus ke GI itu; klik ruang kosong tetap membuat GI baru.
- [ ] **Step 2:** Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_map_edit.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.** Keadaan seret menyimpan `site`, bukan butir adegan, karena adegan dapat dibangun ulang. Pratinjau: titik bayangan di kursor dan garis putus-putus ke titik tetangga tiap saluran yang tersambung (titik belok terdekat, atau GI lawan). Seret dimulai setelah `DRAG_START_PX`.
- [ ] **Step 4:** Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_map_edit.py tests/test_ui_geomap.py tests/test_ui.py -q` — Expected: PASS.
- [ ] **Step 5:** Commit: `git commit -m "Seret GI di peta dan tambah bus ke GI yang ada"`

### Task 5: Menggambar rute, saluran sejajar, dan label di sepanjang rute

**Files:**
- Create: `nusagrid/ui/polyline.py` (geometri layar murni, tanpa widget), `tests/test_polyline.py`
- Modify: `nusagrid/ui/geomap.py`, `tests/test_ui_geomap.py`, `tests/test_ui_overlay.py`

**Interfaces:**
- Consumes: `route.site_coords`, `route.line_points`.
- Produces di `polyline.py` (titik = `(x, y)`):
  - `length(pts) -> float`
  - `point_at(pts, t: float) -> tuple[tuple, tuple]`: titik dan normal satuan pada pecahan panjang `t`.
  - `offset(pts, d: float) -> list`: geser sejajar sejauh `d` px, sudut disambung miter dengan batas 2 × |d|.
  - `clip(pts, rect: QRectF) -> list[list]`: potongan bersambung di dalam `rect`.
  - `nearest_segment(pts, p) -> int`: indeks ruas terdekat.
- Produces di `GeoView`: `line_path(line_id: str) -> tuple`, titik adegan saluran yang tergambar.

- [ ] **Step 1: Write the failing tests**
  - `tests/test_polyline.py`: tiap fungsi pada garis lurus, garis L `(0,0),(10,0),(10,10)`, dan garis dengan ruas nol. `point_at(L, 0.5)` = (10, 0); `offset(L, 2)` berjarak 2 dari kedua ruas; `clip` garis yang keluar lalu masuk lagi memberi dua potongan.
  - `test_rute_tergambar`: `line_path` melewati proyeksi titik belok, dan klik pada ruas yang jauh dari garis lurus memilih saluran itu.
  - `test_saluran_sejajar`: tiga sirkuit di antara GI yang sama, satu di antaranya berarah b–a, berjarak 5 px satu sama lain pada zoom 6 dan 10, dan masing-masing dapat diklik.
  - `test_label_di_tengah_rute`: pada rute siku, pusat chip kode berjarak ≤ 1 px dari `point_at(path, 0.5)`. Chip saluran sejajar tidak saling beririsan.
  - `test_label_hasil_pada_rute`: pusat label hasil berjarak paling jauh 40 px dari rute, bukan dari garis lurus.
  - `test_pola_putus_menyambung_di_belokan`: saluran rencana dengan banyak titik belok berjarak 3 px pada zoom besar tetap punya celah.
- [ ] **Step 2:** Run: `.venv/Scripts/python.exe -m pytest tests/test_polyline.py tests/test_ui_geomap.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.** `LINE_LABEL_MIN_PX` memakai panjang seluruh rute. `LineBatch._clip` menyambung ruas yang berurutan dalam satu subpath dan menghitung fase pola dari panjang kumulatif. Label hasil memakai potongan terlihat yang terpanjang, dengan calon posisi dari `point_at`.
- [ ] **Step 4:** Run: `.venv/Scripts/python.exe -m pytest tests/test_polyline.py tests/test_ui_geomap.py tests/test_ui_overlay.py -q` — Expected: PASS.
- [ ] **Step 5:** Commit: `git commit -m "Gambar rute saluran, sirkuit sejajar, dan label di sepanjang rute"`

### Task 6: Menyunting titik belok, kinerja, dan dokumentasi

**Files:**
- Modify: `nusagrid/ui/map_edit.py`, `nusagrid/ui/geomap.py`, `tests/test_ui_map_edit.py`, `tests/test_perf_pf.py`, `README.md`, `docs/Catatan-Desain.md`

**Interfaces:**
- Consumes: `Document.insert_bend/move_bend/delete_bend`, `polyline.nearest_segment`, `MapEditor`.
- Produces: `map_edit.BendHandle(PickItem)` dengan `line_id` dan `index`; `MapEditor.double_click(e) -> bool`; `MapEditor.bend_menu(line_id, index) -> QMenu` dengan aksi "Hapus titik belok".

- [ ] **Step 1: Write the failing tests**
  - `test_pegangan_hanya_saluran_terpilih`: jumlah `BendHandle` = jumlah titik belok saluran terpilih, dan 0 setelah pilihan dilepas.
  - `test_klik_ganda_menambah_belok`: klik ganda pada ruas kedua rute menyisipkan titik di indeks yang benar pada posisi kursor; satu langkah; saluran tetap terpilih. Klik ganda pada GI atau ruang kosong tidak mengubah apa pun.
  - `test_seret_pegangan`: satu langkah riwayat, posisi = titik lepas; `Esc` membatalkan.
  - `test_klik_kanan_hapus_belok`: aksi menu menghapus titik yang benar, satu langkah. Menghapus titik terakhir memberi `route is None`.
  - `test_belok_tetap_saat_gi_pindah`.
  - `test_kinerja_rute` (`slow`): model `spread_2000` dengan 3 titik belok per saluran. Geser dan seret GI ≤ 50 ms per bingkai, bangun ulang ≤ 300 ms (minimum dari 3).
- [ ] **Step 2:** Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_map_edit.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.** Pegangan berupa persegi 8 px dengan area klik 14 px, di atas garis dan di bawah titik GI. Klik ganda pada chip label saluran berlaku sama dengan klik ganda pada garis di bawahnya.
- [ ] **Step 4: Dokumentasi**
  - README "Peta jaringan": menyeret GI, rute, sirkuit sejajar, bus ke GI yang ada, lembar Rute, DG12. Perbarui daftar batasan.
  - Catatan-Desain: bagian baru "## 16. Peta geografis (proyek 2, tahap 2)" berisi Keputusan rencana di atas, dan baris DG12 pada tabel aturan.
- [ ] **Step 5:** Run: perintah Step 2, lalu `NUSAGRID_PERF=1 .venv/Scripts/python.exe -m pytest -m slow -q` (laptop tersambung listrik), lalu seluruh suite sekali — Expected: PASS.
- [ ] **Step 6:** Commit: `git commit -m "Sunting titik belok di peta, tes kinerja rute, dan dokumentasi tahap 2"`

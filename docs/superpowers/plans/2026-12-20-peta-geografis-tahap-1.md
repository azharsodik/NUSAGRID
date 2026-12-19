# Peta geografis tahap 1: Web Mercator dan peta dasar bawaan — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Peta jaringan memakai proyeksi Web Mercator yang bisa digeser dan diperbesar di mana saja di dunia (zoom 1–19), di atas peta dasar vektor Natural Earth bawaan yang selalu tampil offline, dengan hasil studi tetap tergambar.

**Architecture:**
- `core/geo.py` (inti murni) memegang proyeksi, jarak, dan pencocokan tampilan.
- `core/basemap.py` memuat aset Natural Earth ringkas yang dibuat sekali oleh `tools/build_basemap.py`.
- `ui/geomap.GeoView` menggambar adegan dalam piksel dunia Web Mercator pada zoom tampilan saat ini. Akibatnya titik, label, dan chip tetap berukuran sama di layar, dan penempatan label anti-tumpang yang ada tetap berlaku.
- Menggeser hanya menggulir, tanpa membangun ulang.
- Zoom memberi umpan balik instan lewat skala transform, lalu membangun ulang pada zoom baru setelah 150 ms tanpa gerakan roda.

**Tech Stack:** Python 3.13, PySide6 6.12, pustaka standar (`gzip`, `json`, `math`). Tidak ada dependensi baru.

**Spec:** `docs/superpowers/specs/2026-12-20-peta-geografis-design.md` (§7.1–7.3, §10, §11, §14.1, §14.3). Tahap berikut: (2) menyunting GI dan rute plus Excel dan DG12, (3) lapisan ubin dan cache, (4) KML/GeoJSON.

## Keputusan rencana yang perlu dicek pengguna

1. **Koordinat adegan:** piksel dunia Web Mercator pada zoom tampilan, dengan ukuran dunia = 256 × 2^zoom piksel. Zoom pecahan diperbolehkan. Rentang zoom 1–19. Tombol perbesar dan perkecil mengubah zoom ±1. Zoom peta terpisah dari zoom diagram (`UiState.zoom` 50–200 % tetap untuk diagram).
2. **Aset peta dasar:** satu berkas `nusagrid/assets/basemap/ne.json.gz` berisi JSON gzip dengan koordinat dibulatkan ke 1e-4° (sekitar 11 m). Lapisan dan sumbernya:

   | Lapisan | Sumber | Dipakai pada zoom |
   |---|---|---|
   | daratan | `ne_110m_land`, `ne_50m_land`, `ne_10m_land` | 110m pada zoom < 4, 50m pada 4 ≤ zoom < 6, 10m pada zoom ≥ 6 |
   | danau | `ne_50m_lakes`, `ne_10m_lakes` | 50m pada 4 ≤ zoom < 6, 10m pada zoom ≥ 6 |
   | sungai | `ne_50m_rivers_lake_centerlines`, `ne_10m_rivers_lake_centerlines` | 50m pada zoom 5, 10m pada zoom ≥ 6 |
   | batas negara | `ne_110m_admin_0_boundary_lines_land`, `ne_50m_admin_0_boundary_lines_land`, `ne_10m_admin_0_boundary_lines_land` | ikut daratan |
   | batas provinsi | `ne_10m_admin_1_states_provinces_lines`, disederhanakan Douglas–Peucker 0,01° | zoom ≥ 5 |
   | kota | `ne_10m_populated_places_simple` | ambang zoom per `scalerank`: tampil bila zoom ≥ `scalerank` / 2 + 2 |

   Ukuran total ≤ 15 MB. Bila lapisan 10m membuat ukuran melewati batas, skrip menyederhanakan daratan, batas negara, danau, dan sungai 10m dengan Douglas–Peucker (mulai 0,001°, naik bertahap sampai 0,005°) sampai muat; toleransi yang dipakai dicetak dan dicatat di `LICENSE.txt`. Alasan memakai 10m: zoom 6 ke atas adalah tingkat kerja insinyur transmisi, dan peta bawaan adalah satu-satunya peta bagi pengguna tanpa kunci ubin. Sumbernya GeoJSON dari `https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/<nama>.geojson` (domain publik).
3. **Titik tampilan awal:**
   - Model dengan GI berkoordinat dipaskan ke semua GI, dengan margin 48 px dan zoom paling besar 14.
   - Satu GI saja: zoom 10 di titik itu.
   - Tanpa koordinat: peta dunia (pusat 0°, 0°, zoom 1,5) dengan pesan dari spec §7.2.
4. **Penyimpanan tampilan:**
   - Kunci `QSettings("NUSAGRID", "App")`: `mapView/<sha1 path absolut, 12 hex>` berisi `"lat,lon,zoom"`.
   - Disimpan saat model ditutup, saat model lain dibuka, dan saat aplikasi keluar.
   - Model tanpa path tidak disimpan.
5. **Bus baru dari alat Bus di peta** ditempatkan di diagram satu garis di tepi kanan: x = (x maksimum semua bus) + 160, y = y bus terakhir. Menempatkan bus di GI yang sudah ada adalah tahap 2 (spec §14.2).
6. **Label pada zoom rendah:**
   - Chip label saluran disembunyikan bila panjang saluran di layar < 60 px.
   - Label GI disembunyikan bila GI lain berjarak < 24 px di layar; GI dengan status alarm atau waspada didahulukan.
   - Titik dan warna status selalu tampil.

## Global Constraints

- **Dependensi:** PySide6 dan pustaka standar Python saja. Tidak memakai QtWebEngine atau QtLocation. Tidak ada dependensi baru di `requirements.txt`.
- **Inti tanpa Qt:** `nusagrid/core` tidak mengimpor Qt maupun pandapower. `core/geo.py` dan `core/basemap.py` bisa dites tanpa Qt.
- **Aset:** data Natural Earth dikemas di `nusagrid/assets/` dengan ukuran total paling besar 15 MB. Skrip pembuatnya disimpan di `tools/` dan tidak dijalankan saat aplikasi berjalan.
- **Tanpa internet:** tes tidak memakai internet. Aplikasi di tahap ini tidak membuat permintaan jaringan apa pun.
- **Kompatibilitas model lama:** membuka model lama tidak mengubah sidik model atau angka hasil. `lat`/`lon` tetap data tata letak (`LAYOUT_KEYS`).
- **Proyeksi:** Web Mercator (EPSG:3857), batas lintang ±85,0511°. Jarak memakai haversine dengan jari-jari bumi 6.371,0088 km.
- **Kinerja (model 2.000 bus, peta dasar bawaan):** geser dan perbesar ≤ 50 ms per bingkai; membangun ulang peta setelah suntingan ≤ 300 ms.
- **Atribusi:** teks atribusi sumber peta ("Natural Earth") selalu tampil di pojok kanan bawah peta.
- **Bahasa:** teks antarmuka berbahasa Indonesia; angka desimal memakai koma (`fmt`).
- **Trailer commit:** `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Model di belahan bumi lain** (misalnya Eropa, Amerika Selatan, garis tanggal 180°): GI tergambar di tempat yang benar, "Sesuaikan" memaskan semuanya, dan tidak ada yang jatuh ke Kalimantan. Dipasang di Task 3 (`test_peta_model_eropa_dan_amerika`).
2. **Model tanpa koordinat sama sekali, atau hanya satu GI berkoordinat:** peta dunia atau zoom 10 tanpa galat (tidak ada pembagian nol saat memaskan). Dipasang di Task 1 (`test_fit_satu_titik_dan_kosong`) dan Task 5 (`test_peta_model_tanpa_koordinat`).
3. **Koordinat ekstrem:** lintang ±89° dan bujur di luar ±180 dari berkas pengguna dipotong ke batas proyeksi, bukan galat. Dipasang di Task 1 (`test_proyeksi_dipotong_di_kutub`).
4. **Ganti tema terang/gelap saat peta terbuka:** peta dasar ikut berganti warna. Dipasang di Task 4 (`test_peta_dasar_ikut_tema`).
5. **Roda tetikus cepat berulang-ulang:** hanya satu bangun ulang setelah diam 150 ms, dan titik di bawah kursor tetap di bawah kursor. Dipasang di Task 3 (`test_zoom_roda_ke_kursor_dan_debounce`).

---

### Task 1: Modul geodesi `core/geo.py`

**Files:**
- Create: `nusagrid/core/geo.py`
- Test: `tests/test_geo.py`

**Interfaces:**
- Produces:
  - `MAX_LAT = 85.0511287798`
  - `EARTH_R_KM = 6371.0088`
  - `TILE = 256`
  - `world_px(zoom: float) -> float`: 256 × 2^zoom.
  - `project(lat: float, lon: float, zoom: float) -> tuple[float, float]`: piksel dunia (x, y); asal di pojok kiri atas (180° B, 85,05° LU). Lintang dipotong ke ±MAX_LAT; bujur dinormalkan ke [-180, 180).
  - `unproject(x: float, y: float, zoom: float) -> tuple[float, float]`: (lat, lon).
  - `haversine_km(lat1, lon1, lat2, lon2) -> float`.
  - `polyline_km(pts: list[tuple[float, float]]) -> float`: titik (lat, lon).
  - `fit_view(points: list[tuple[float, float]], width_px: float, height_px: float, margin_px: float = 48, max_zoom: float = 14) -> tuple[float, float, float]`: (lat pusat, lon pusat, zoom).
  - `metres_per_px(lat: float, zoom: float) -> float`.

- [ ] **Step 1: Write the failing tests** in `tests/test_geo.py`:
  - `test_proyeksi_bolak_balik`: untuk (lat, lon, zoom) di {(0,0,1), (-0.03,109.3,8.5), (51.5,-0.12,12), (-33.9,151.2,17)}, `unproject(*project(lat, lon, z), z)` kembali dalam 1e-9.
  - `test_proyeksi_titik_acuan`: `project(0, 0, 0) == (128.0, 128.0)`; `project(MAX_LAT, -180, 0)` mendekati (0, 0) dalam 1e-6.
  - `test_proyeksi_dipotong_di_kutub`: `project(89, 10, 3)[1] == project(MAX_LAT, 10, 3)[1]`; `project(0, 190, 2) == project(0, -170, 2)`.
  - `test_haversine_acuan`: Jakarta (-6.2, 106.8) ke Pontianak (-0.03, 109.33) = 741,3 ± 0,5 km; nol untuk titik yang sama.
  - `test_panjang_polyline`: tiga titik pada ekuator 0°, 1°, 2° BT = 2 × 111,195 km ± 0,01.
  - `test_fit_memuat_semua_titik`: titik-titik model contoh (lat/lon bus berkoordinat dari `core.sample`) pada 800×600 menghasilkan zoom di mana semua titik masuk area dalam margin 48 px, dan zoom + 0,25 tidak lagi memuat semuanya.
  - `test_fit_satu_titik_dan_kosong`: satu titik memberi zoom 10 di titik itu; daftar kosong memberi (0, 0, 1.5).

- [ ] **Step 2: Run tests to verify they fail**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_geo.py -q`
  Expected: FAIL (`ModuleNotFoundError: nusagrid.core.geo`).

- [ ] **Step 3: Implement `nusagrid/core/geo.py`** with the signatures above. `fit_view` memakai kotak batas titik dalam piksel dunia zoom 0, lalu zoom = log2 dari rasio area yang tersedia, dibatasi ke [1, max_zoom].

- [ ] **Step 4: Run tests to verify they pass**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_geo.py -q`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git add nusagrid/core/geo.py tests/test_geo.py`, lalu `git commit -m "Modul geodesi: Web Mercator, jarak haversine, memaskan tampilan"`.

### Task 2: Aset peta dasar Natural Earth dan pemuatnya

**Files:**
- Create:
  - `tools/build_basemap.py`
  - `nusagrid/assets/basemap/ne.json.gz` (keluaran skrip, di-commit)
  - `nusagrid/assets/basemap/LICENSE.txt` (pernyataan domain publik Natural Earth dan daftar berkas sumber)
  - `nusagrid/core/basemap.py`
- Modify: `README.md` (satu baris di bagian lisensi pihak ketiga, atau bagian baru "Data peta")
- Test: `tests/test_basemap.py`

**Interfaces:**
- Consumes: tidak ada.
- Produces:
  - `Feature(kind: str, lod: str, geom: str, coords: list, name: str = "", rank: int = 0, bbox: tuple[float, float, float, float])`:
    - `geom` adalah "polygon" | "line" | "point";
    - `coords` adalah cincin atau garis berisi (lat, lon) (untuk poligon: daftar cincin);
    - `bbox` adalah (lat_min, lon_min, lat_max, lon_max).
  - `load() -> Basemap`: memuat sekali lalu menyimpannya dalam cache modul.
  - `Basemap.features(kind: str, zoom: float) -> list[Feature]`: memilih LOD dan ambang zoom sesuai tabel di "Keputusan rencana" butir 2.
  - `Basemap.query(kind: str, zoom: float, bbox: tuple) -> list[Feature]`: hanya fitur yang kotaknya beririsan dengan `bbox`.
  - `KINDS = ("land", "lake", "river", "border", "province", "city")`.
  - `ATTRIBUTION = "Peta dasar: Natural Earth"`.

- [ ] **Step 1: Write `tools/build_basemap.py`.**
  - Mengunduh GeoJSON sumber dari tabel di Keputusan 2 ke folder sementara (`--cache DIR`); untuk `populated_places_simple` atribut yang disimpan `name` dan `scalerank`.
  - Menyederhanakan batas provinsi (Douglas–Peucker 0,01°).
  - Membulatkan koordinat ke 1e-4°, membuang cincin dan garis yang menjadi kurang dari 3 titik atau 2 titik, lalu menulis `ne.json.gz`.
  - Atribut yang disimpan hanya `NAME` dan `SCALERANK` untuk kota.
  - Mencetak ukuran per lapisan.
  - Gagal dengan pesan jelas bila keluaran > 15 MB.

- [ ] **Step 2: Run the script once and commit the asset**
  Run: `.venv/Scripts/python.exe tools/build_basemap.py --out nusagrid/assets/basemap/ne.json.gz`
  Expected: ukuran total dicetak dan ≤ 15 MB.

- [ ] **Step 3: Write the failing tests** in `tests/test_basemap.py`:
  - `test_aset_ada_dan_kecil`: berkas ada; ukurannya ≤ 15 × 1024 × 1024.
  - `test_muat_cepat_dan_sekali`: `load()` pertama ≤ 2 s; panggilan kedua mengembalikan objek yang sama.
  - `test_lapisan_lengkap`: setiap jenis di `KINDS` punya fitur pada zoom 6.
  - `test_lod_daratan`: jumlah titik daratan pada zoom 3 < pada zoom 5.
  - `test_kota_ikut_zoom`: kota pada zoom 2 adalah subhimpunan kota pada zoom 8, dan jumlahnya lebih sedikit; "Jakarta" ada pada zoom 6.
  - `test_query_kotak`: `query("land", 6, (-3, 108, 2, 114))` tidak kosong, lebih kecil dari `features("land", 6)`, dan setiap kotak fiturnya beririsan.
  - `test_titik_daratan_dan_laut`: memakai fungsi tes kecil point-in-polygon; Pontianak (-0.03, 109.33) di daratan, (-3.0, 108.0) (Laut Jawa) bukan daratan, (48.85, 2.35) di daratan.

- [ ] **Step 4: Run tests to verify they fail, implement `nusagrid/core/basemap.py`, run again**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_basemap.py -q`
  Expected: FAIL sebelum implementasi, PASS sesudahnya.

- [ ] **Step 5: Commit**
  `git add tools/build_basemap.py nusagrid/assets/basemap nusagrid/core/basemap.py tests/test_basemap.py README.md`, lalu `git commit -m "Aset peta dasar Natural Earth dan pemuatnya"`.

### Task 3: GeoView di atas Web Mercator dan navigasi

**Files:**
- Modify:
  - `nusagrid/ui/geomap.py`: hapus `px`, `py`, `MAP_W`, `MAP_H`, `COAST`, `LAND`, `GL`, dan latar Kalbar.
  - `nusagrid/ui/canvas.py`: hanya bila `CanvasView` perlu kait untuk seret-geser dan roda pada peta.
  - `nusagrid/ui/panes.py`: `MapPane` mendapat tombol perkecil, "Sesuaikan", dan perbesar.
  - `nusagrid/ui/state.py`: keadaan tampilan peta.
- Test: `tests/test_ui_geomap.py` (baru); sesuaikan tes peta yang ada di `tests/test_ui.py`, `tests/test_ui_overlay.py`, dan `tests/crowd_cases.py`.

**Interfaces:**
- Consumes: `core.geo.project`, `unproject`, `fit_view`, `world_px`.
- Produces:
  - `UiState.map_view: tuple[float, float, float]` (lat, lon, zoom).
  - `UiState.set_map_view(lat, lon, zoom)` memotong zoom ke [1, 19] dan memancarkan `changed("map")`.
  - `UiState.map_zoom_in()` dan `map_zoom_out()` (zoom ±1).
  - `UiState.map_fit()`: memaskan ke semua GI berkoordinat memakai ukuran viewport terakhir yang dilaporkan `GeoView`.
  - `GeoView.site_xy(site) -> Optional[tuple[float, float]]`: posisi adegan GI pada zoom saat ini.
  - `GeoView.geo_at(pos: QPointF) -> tuple[float, float]`: lat/lon di titik viewport.

- [ ] **Step 1: Write the failing tests** in `tests/test_ui_geomap.py`:
  - `test_peta_model_contoh_di_kalbar`: setelah `map_fit`, setiap `SiteNode` berada di dalam viewport, dan `geo_at` pada pusat `SiteNode` GI Pontianak kembali ke lat/lon bus itu dalam 1e-5.
  - `test_peta_model_eropa_dan_amerika`: model contoh dengan koordinat digeser ke Eropa (lat + 50, lon − 108) lalu ke Amerika Selatan (lat − 20, lon − 170): semua GI berada di viewport setelah `map_fit`.
  - `test_geser_tanpa_bangun_ulang`: seret di ruang kosong dengan alat Pilih memindahkan pusat tampilan. `rebuild` dipatch dengan penghitung, dan penghitungnya tidak bertambah.
  - `test_zoom_roda_ke_kursor_dan_debounce`: lima peristiwa roda dalam 50 ms menaikkan zoom ≤ 5 langkah; titik geo di bawah kursor tetap di bawah kursor dalam 2 px; hanya satu `rebuild` terjadi setelah 150 ms (pakai `QTest.qWait`).
  - `test_tombol_zoom_peta_terpisah_dari_diagram`: `map_zoom_in` tidak mengubah `UiState.zoom`, dan `zoom_in` tidak mengubah `map_view`.
  - `test_ukuran_titik_tetap_di_layar`: lebar `SiteNode` dalam piksel viewport sama pada zoom 6 dan 12.

- [ ] **Step 2: Run tests to verify they fail**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_geomap.py -q`
  Expected: FAIL.

- [ ] **Step 3: Implement**
  - **Adegan dan posisi:**
    - Adegan selebar `world_px(zoom)` persegi.
    - `GeoView.rebuild` memproyeksikan GI, saluran, trafo3, dan saklar dengan `project(..., zoom)`.
    - Penempatan label hasil memakai kotak viewport yang terlihat (bukan `MAP_W`/`MAP_H`) sebagai batas.
  - **Navigasi:**
    - Seret tombol kiri di ruang kosong dengan alat Pilih, atau seret tombol tengah, menggulir tampilan.
    - Roda tetikus menskalakan transform secara langsung ke arah kursor dan menjadwalkan bangun ulang tunggal (QTimer 150 ms, satu jadwal aktif), lalu mengatur ulang transform ke identitas pada zoom baru.
  - **Latar:** sementara hanya air plus garis lintang-bujur adaptif, yaitu jarak garis dengan 1, 2, 5, atau 10 × 10^n derajat sehingga berjarak ≥ 80 px. Peta dasar menyusul di Task 4.
  - **Tes yang ada:** sesuaikan `crowded_geo` dan tes peta yang ada agar memakai zoom tampilan, bukan 136 px per derajat; maknanya tetap, yaitu jarak beberapa puluh piksel di layar.

- [ ] **Step 4: Run focused tests, then the UI suites**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_geomap.py tests/test_ui.py tests/test_ui_overlay.py -q`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "Peta di atas Web Mercator: geser, perbesar ke kursor, sesuaikan"`.

### Task 4: Peta dasar, penunjuk utara, skala, dan atribusi di GeoView

**Files:**
- Modify: `nusagrid/ui/geomap.py`: kelas `BasemapItem` dan lapisan depan (`drawForeground`) untuk penunjuk utara, skala, dan atribusi.
- Test: `tests/test_ui_geomap.py`

**Interfaces:**
- Consumes:
  - `core.basemap.load`, `Basemap.query`, `ATTRIBUTION`;
  - `core.geo.project`, `metres_per_px`;
  - `GeoView` dari Task 3.
- Produces: `BasemapItem(zoom: float)`, dengan `paint()` yang hanya menggambar fitur yang beririsan dengan `option.exposedRect`.

- [ ] **Step 1: Write the failing tests:**
  - `test_peta_dasar_tergambar`: setelah membuka model contoh, ada tepat satu `BasemapItem`. Gambar viewport ke `QImage` 800×600 offscreen, lalu bandingkan dua piksel: piksel di proyeksi (-0.03, 109.33) (daratan) berbeda warna dengan piksel di (-3.0, 108.0) (laut).
  - `test_peta_dasar_ikut_tema`: warna piksel daratan berubah setelah `theme.toggle()`.
  - `test_atribusi_dan_skala_selalu_tampil`: render viewport mengandung teks atribusi. Fungsi `scale_bar(lat, zoom, max_px=120) -> tuple[float, str]` mengembalikan panjang piksel dan label yang dibulatkan ke 1, 2, atau 5 × 10^n meter atau kilometer, misalnya `scale_bar(0, 10, 120)` → label "2 km" atau "5 km" dengan panjang ≤ 120.
  - `test_kota_mengikuti_zoom`: label kota yang tergambar pada zoom 4 lebih sedikit daripada pada zoom 8 (hitung melalui `BasemapItem.city_count()`).

- [ ] **Step 2: Run tests to verify they fail**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_geomap.py -q -k "dasar or atribusi or kota"`
  Expected: FAIL.

- [ ] **Step 3: Implement.**
  - **Warna:** pakai token tema yang ada:
    - daratan = `surface-raised`;
    - garis pantai dan batas negara = `line-strong`;
    - batas provinsi = `line` putus-putus;
    - danau = warna air latar;
    - sungai = `line`;
    - nama kota = `ink-muted` dengan `sans(10)`.
  - **Cache path:** `QPainterPath` per (jenis, zoom bulat ke 0,25) disimpan dalam cache dan dikosongkan saat tema atau zoom berubah.
  - **Lapisan depan:** penunjuk utara di kiri atas (gaya penunjuk yang sudah ada) dan skala di kiri bawah. Atribusi `ATTRIBUTION` di kanan bawah dengan latar `surface` 80 %.

- [ ] **Step 4: Run tests**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_geomap.py tests/test_ui.py -q`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "Peta dasar Natural Earth, penunjuk utara, skala, dan atribusi"`.

### Task 5: Bus baru, tampilan tersimpan, dan model tanpa koordinat

**Files:**
- Modify:
  - `nusagrid/ui/state.py`: hapus `sld_to_geo`, `geo_to_sld`, `map_to_geo`.
  - `nusagrid/core/document.py`: `add_bus` menerima lat/lon `None`.
  - `nusagrid/ui/file_actions.py`: simpan dan pulihkan tampilan.
  - `nusagrid/ui/geomap.py`
  - `nusagrid/ui/panes.py`
- Test: `tests/test_ui_geomap.py`, `tests/test_document.py`

**Interfaces:**
- Consumes:
  - `UiState.map_view` dan `set_map_view`, `map_fit` (Task 3);
  - `GeoView.geo_at` (Task 3).
- Produces:
  - `Document.add_bus(x: float, y: float, lat: Optional[float] = None, lon: Optional[float] = None) -> str`;
  - `FileActions.save_map_view()` dan `FileActions.restore_map_view() -> bool`.

- [ ] **Step 1: Write the failing tests:**
  - `test_bus_dari_diagram_tanpa_koordinat`: klik alat Bus di diagram membuat bus dengan `lat is None` dan `lon is None`.
  - `test_bus_dari_peta_di_mana_saja`:
    - klik alat Bus di peta pada titik geo (48.85, 2.35) membuat bus dengan lat/lon itu (6 desimal);
    - posisi diagramnya x = maks x bus lain + 160, y = y bus terakhir;
    - satu langkah riwayat.
  - `test_peta_model_tanpa_koordinat`: model tanpa koordinat membuka peta dunia (zoom 1,5), dan pesan bilah petunjuk persis "Belum ada GI berkoordinat. Pilih alat Bus lalu klik peta, atau isi Lintang dan Bujur di tabel."
  - `test_tampilan_peta_tersimpan_per_berkas`:
    - simpan model ke `tmp_path/a.xlsx`, geser dan perbesar, tutup, lalu buka lagi: `map_view` sama dalam 1e-6;
    - berkas lain `b.xlsx` membuka dengan "Sesuaikan";
    - berkas model tidak berubah, dan `doc.dirty` tetap False setelah menggeser.
  - `test_sidik_model_tetap`: sidik model contoh sama seperti sebelum tahap ini (`model_hash` tetap).

- [ ] **Step 2: Run tests to verify they fail**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_geomap.py tests/test_document.py -q -k "bus_dari or tanpa_koordinat or tersimpan or sidik"`
  Expected: FAIL.

- [ ] **Step 3: Implement**
  - Lakukan sesuai Keputusan rencana 3–5.
  - Isolasi `QSettings` di tes memakai `QSettings.setPath` atau organisasi uji, mengikuti pola tes `lastDir` yang ada.

- [ ] **Step 4: Run tests**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_geomap.py tests/test_document.py tests/test_ui.py -q`
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "Bus baru di peta dan diagram tanpa koordinat Kalbar; tampilan peta tersimpan per berkas"`.

### Task 6: Label pada zoom rendah, kinerja, dan dokumentasi

**Files:**
- Modify:
  - `nusagrid/ui/geomap.py`
  - `README.md` (bagian "Peta jaringan")
  - `docs/Catatan-Desain.md` (bagian baru "## 15. Peta geografis (proyek 2, tahap 1)")
- Test:
  - `tests/test_ui_geomap.py`
  - `tests/test_ui_overlay.py`
  - `tests/test_perf_pf.py` (tes kinerja peta baru dengan penanda `slow` seperti yang lain)

**Interfaces:**
- Consumes: semua yang dihasilkan Task 3–5.
- Produces: `GeoView.visible_labels() -> set[tuple[str, str]]` berisi (jenis, id) label yang tergambar. Dipakai tes ini dan tahap berikutnya.

- [ ] **Step 1: Write the failing tests:**
  - `test_label_saluran_hilang_saat_jauh`: dengan hasil aliran daya model contoh, chip label saluran tidak ada di `visible_labels()` pada zoom 4 tetapi ada pada zoom 9; titik GI ada pada kedua zoom.
  - `test_label_gi_tidak_menimpa`: pada zoom 4, 6, dan 8, tidak ada dua label GI yang terlihat dengan kotak saling beririsan. GI beralarm (buat beban berlebih) tetap berlabel ketika tetangganya disembunyikan.
  - `test_peta_geser_dan_zoom_cepat` (perf, `realistic_2000`):
    - 20 langkah gulir masing-masing ≤ 50 ms, diukur dengan `viewport().repaint()`;
    - satu langkah skala roda ≤ 50 ms;
    - `rebuild` ≤ 300 ms (minimum dari 3 kali).

- [ ] **Step 2: Run tests to verify they fail**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_geomap.py -q -k label`
  Expected: FAIL.

- [ ] **Step 3: Implement**
  - Lakukan sesuai Keputusan rencana 6.
  - Dokumentasikan:
    - navigasi;
    - peta dasar dan lisensinya;
    - penyimpanan tampilan;
    - perubahan perilaku bus baru (§14.1);
    - batasan tahap 1: belum ada rute, penyeretan GI, lapisan ubin, atau KML.

- [ ] **Step 4: Run tests, then the full suite once**
  Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_geomap.py tests/test_ui_overlay.py -q`, lalu `NUSAGRID_PERF=1 .venv/Scripts/python.exe -m pytest tests/test_perf_pf.py -q -k peta`, lalu seluruh suite.
  Expected: PASS.

- [ ] **Step 5: Commit**
  `git commit -m "Label peta menurut zoom, tes kinerja peta, dan dokumentasi tahap 1"`.

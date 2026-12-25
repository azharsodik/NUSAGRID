# Peta geografis tahap 4: impor KML/GeoJSON dan ekspor KML — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pengguna dapat mengimpor lokasi GI dan rute saluran dari berkas KML, KMZ, atau GeoJSON ke model yang sudah ada, dengan pencocokan nama dan ringkasan sebelum diterapkan. Pengguna juga dapat mengekspor jaringan ke KML; ekspor GeoJSON dan KML memuat hasil studi bila hasilnya sah.

**Architecture:**
- **Pembaca berkas (inti murni):** `core/geo_files.py` membaca KML, KMZ, dan GeoJSON menjadi daftar `GeoFeature` (Point atau LineString, dengan nama dan properti). Modul yang sama menulis KML.
- **Pencocokan (inti murni):** `core/geo_match.py` mencocokkan fitur dengan GI dan saluran model, lalu menyusun `GeoImportPlan`. Rencana itu berisi perubahan koordinat GI, rute saluran, dan ringkasan. Belum ada yang diubah.
- **Penerapan:** `Document.apply_geo_import(plan)` menerapkan rencana sebagai satu langkah riwayat.
- **Antarmuka:**
  - baris impor baru di popover Impor;
  - dialog ringkasan `ui/geo_import_dialog.py`;
  - baris ekspor "KML (Google Earth)".

**Tech Stack:** Python 3.13, `xml.etree.ElementTree`, `zipfile`, `json`, PySide6 6.12. Tidak ada dependensi baru.

**Spec:** `docs/superpowers/specs/2026-12-20-peta-geografis-design.md`, yaitu §2.6, §5, §9.1, §9.2, §12 (KML/GeoJSON), §14.4, §14.5 dan §14.6. Ini tahap terakhir proyek 2.

## Keputusan rencana yang perlu dicek pengguna

1. **Letak menu.** Aplikasi tidak punya menu bar Berkas, jadi impor ditaruh di popover Impor. Baris "GeoJSON jaringan (GIS)" yang selama ini nonaktif diganti dengan baris aktif:
   - judul: "Lokasi dan rute (KML/GeoJSON)";
   - keterangan: ".kml, .kmz, .geojson: lokasi GI dan rute saluran ke model ini".

   Impor ini tidak mengganti model. Isinya diterapkan ke model yang sedang terbuka.
2. **Pasangan GI untuk LineString diambil dari dua sumber.** Bila ID saluran tidak cocok, pasangan nama GI ujung dicari dengan urutan berikut:
   - (a) properti `dari`/`ke` atau `from`/`to`, seperti yang ditulis ekspor GeoJSON NUSAGRID;
   - (b) bila (a) tidak ada, nama fitur yang dipisah oleh " - ", " – ", " — ", " ke ", atau " to ". Pemisah harus berspasi, supaya nama yang memakai tanda hubung tidak terpotong.
3. **Fitur ganda dan bentrok tidak diterapkan.** Kasus yang dimaksud:
   - dua Point dengan koordinat berbeda yang cocok ke GI yang sama;
   - dua LineString yang cocok ke saluran yang sama.

   Keduanya masuk ringkasan sebagai "ganda". Point yang cocok dengan lebih dari satu GI masuk sebagai "ambigu" (§14.5).
4. **"Ditimpa"** berarti GI yang sudah berkoordinat mendapat koordinat lain (selisih lebih dari 1 m), atau saluran yang sudah punya titik belok mendapat rute lain. Koordinat yang sama tidak dihitung, sehingga mengimpor ulang berkas ekspor sendiri menghasilkan "0 ditimpa".
5. **Batas berkas.**
   - Berkas lebih dari 50 MB ditolak. Untuk KMZ, batas itu berlaku pada ukuran KML setelah diekstrak.
   - KML yang memuat `<!DOCTYPE` atau `<!ENTITY` ditolak dengan pesan "Berkas KML memuat deklarasi DOCTYPE yang tidak didukung." Ini untuk mencegah serangan entitas XML.
   - KMZ harus berisi tepat satu berkas `.kml`.
6. **Hasil studi di ekspor.** Bila studi terpilih punya hasil yang sah (`UiState.canvas_view()` tidak None), properti GI diisi label lokasi (`site`) dan properti saluran diisi label cabang (`branch("line", id)`). Labelnya sama dengan yang tampil di peta. Propertinya:
   - `hasil` berisi teks label;
   - `status_hasil` bernilai `ok`, `caution`, atau `alarm`.

   Bila hasilnya tidak sah, kedua properti itu tidak ditulis. Ini berlaku untuk aliran daya, hubung singkat, dan tak seimbang.
7. **Warna KML.** Warna KML mengikuti kelas tegangan terdekat, sama dengan aturan `ui/canvas.kv_color`. Nilainya diambil dari `tokens.LIGHT` (bukan tema aktif) dan ditulis dalam format KML `aabbggrr`.

## Global Constraints

- **Dependensi:** pustaka standar dan PySide6 saja: `xml.etree` untuk KML, `zipfile` untuk KMZ, `json` untuk GeoJSON. `nusagrid/core` tidak mengimpor Qt maupun pandapower.
- **Bahasa:** teks antarmuka berbahasa Indonesia, dan angka desimal memakai koma (`fm`).
- **Pencocokan Point (§9.1, §14.5):**
  - nama dinormalkan menjadi huruf kecil dengan spasi ganda diringkas;
  - awalan "GI", "GITET", atau "Gardu Induk" (sebagai kata utuh) dibuang;
  - akhiran tegangan seperti "150 kV" dibuang;
  - hasilnya dibandingkan dengan kode GI, nama GI di `SITE`, dan nama setiap bus di GI itu.
- **Pencocokan LineString (§9.1):** pertama lewat ID saluran, tanpa membedakan huruf besar-kecil. Bila tidak cocok, lewat pasangan nama GI ujung.
- **Beberapa sirkuit (§14.4):** pasangan GI yang memiliki beberapa saluran memberi rute yang sama ke semua saluran itu. Ringkasan menyebut jumlah sirkuitnya.
- **Ujung rute (§9.1):**
  - titik awal dan akhir dibuang bila jaraknya kurang dari 50 m dari GI ujungnya;
  - sisanya menjadi titik belok;
  - LineString yang arahnya terbalik dibalik.
- **GI ujung tanpa koordinat (§14.6):**
  - Point diterapkan lebih dulu;
  - bila GI ujung masih belum berkoordinat, koordinatnya diambil dari titik ujung LineString;
  - ringkasan menyebutnya dengan teks "koordinat GI diisi dari ujung rute".
- **Ringkasan sebelum diterapkan (§9.1):** dialog menampilkan jumlah GI dan saluran yang cocok, daftar yang tidak cocok, dan jumlah yang akan ditimpa. Penerapan adalah satu langkah riwayat.
- **KML:** Placemark dengan Point dan LineString, termasuk yang ada di dalam Folder dan MultiGeometry. KMZ hanya didukung bila berisi satu berkas KML.
- **Koordinat:** koordinat yang disimpan melewati `core.geo.normalize_geo`. Koordinat di luar lintang ±90 atau bujur ±180 dilewati dan dicatat di ringkasan sebagai "koordinat tidak sah".
- **Tes:** tidak pernah memakai internet dan tidak menulis registri. Berkas uji dibuat di `tmp_path`.
- **Perintah tes:** `.venv/Scripts/python.exe -m pytest <berkas> -q -p no:cacheprovider`. Suite penuh berjalan sekitar 7 menit.
- **Trailer commit:** `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Berkas KML dari Google Earth atau QGIS.**
   - Kasusnya: namespace `http://www.opengis.net/kml/2.2` atau `http://earth.google.com/kml/2.x`; koordinat tiga dimensi `lon,lat,alt` yang dipisah spasi atau baris baru; Placemark bersarang di Document/Folder.
   - Harapan: terbaca seperti KML sederhana. Tes `test_kml_google_earth_namespace_dan_ketinggian` di Task 1.
2. **Berkas besar atau berbahaya.**
   - Kasusnya: KML dengan DOCTYPE, KMZ dengan dua berkas KML, berkas lebih dari 50 MB, JSON rusak, berkas `.json` yang bukan GeoJSON.
   - Harapan: pesan yang jelas dan model tidak berubah. Tes di Task 1 (`test_berkas_ditolak_dengan_pesan`) dan Task 3 (`test_impor_berkas_rusak_tidak_mengubah_model`).
3. **Nama GI yang hampir sama.**
   - Kasusnya: "GI Pontianak 150 kV" dan "Pontianak" cocok ke GI yang sama, sedangkan "Sungai Raya" yang cocok ke dua GI dinyatakan ambigu.
   - Harapan: tidak ada yang diterapkan diam-diam ke GI yang salah. Tes `test_point_ambigu_tidak_diterapkan` di Task 2.
4. **Undo setelah impor.**
   - Harapan: satu kali undo mengembalikan semua koordinat dan rute, dan model yang bukan contoh ditandai berubah. Tes `test_terapkan_satu_langkah_riwayat` di Task 2.
5. **Ekspor lalu impor kembali.**
   - Harapan: berkas KML atau GeoJSON yang diekspor dari model sendiri, bila diimpor ke model itu, menghasilkan semua GI dan saluran berute cocok, 0 ditimpa, dan 0 tidak cocok. Tes `test_ekspor_impor_bolak_balik` di Task 4.

---

### Task 1: Membaca KML, KMZ, dan GeoJSON

**Files:**
- Create: `nusagrid/core/geo_files.py`
- Test: `tests/test_geo_files.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class GeoFeature` dengan medan:
    - `kind: str`, yaitu `"point"` atau `"line"`;
    - `name: str`, berisi string kosong bila tidak ada nama;
    - `props: dict`, berisi properti GeoJSON atau `ExtendedData` KML (`Data`/`SimpleData`) sebagai `{nama: teks}`;
    - `coords: tuple`, berisi pasangan `(lat, lon)` float dengan ketinggian dibuang. Point punya satu pasangan, LineString paling sedikit dua.
  - `class GeoFileError(Exception)`: pesannya siap ditampilkan.
  - `MAX_BYTES = 50 * 1024 * 1024`.
  - `read_geo_file(path: str) -> tuple[list[GeoFeature], list[str]]`:
    - mengembalikan fitur dan peringatan;
    - jenis berkas ditentukan dari ekstensinya: `.kml`, `.kmz`, `.geojson`, `.json`;
    - galat berkas dilemparkan sebagai `GeoFileError`.
  - Aturan per format:
    - **KML:** MultiGeometry dipecah menjadi satu fitur per geometri dengan nama yang sama. Polygon dan geometri lain dilewati, dengan satu peringatan per jenis, misalnya "3 Polygon dilewati.".
    - **GeoJSON:** `Point`, `MultiPoint`, `LineString`, dan `MultiLineString` dipecah per bagian. `Feature` di dalam `FeatureCollection` dan geometri tunggal diterima.
    - **Nama GeoJSON:** diambil dari properti pertama yang ada di antara `nama`, `name`, `Name`, `kode`, `id`.
    - **Koordinat GeoJSON:** `[lon, lat(, alt)]`.
    - **Koordinat tidak sah:** di luar ±90/±180 atau bukan angka. Fiturnya dilewati dengan peringatan "<nama>: koordinat tidak sah, dilewati.".

- [ ] **Step 1: Write the failing tests** in `tests/test_geo_files.py`. Each test writes its own file in `tmp_path`.

```python
KML_GE = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Folder><name>GI</name>
<Placemark><name>GI Pontianak 150 kV</name><Point><coordinates>109.34,-0.03,0</coordinates></Point></Placemark>
<Placemark><name>Pontianak - Singkawang</name><MultiGeometry>
 <LineString><coordinates>109.34,-0.03,0
   109.2,0.4,0 108.99,0.91,0</coordinates></LineString>
 <Polygon><outerBoundaryIs><LinearRing><coordinates>1,1 2,2 3,1 1,1</coordinates></LinearRing></outerBoundaryIs></Polygon>
</MultiGeometry></Placemark></Folder></Document></kml>"""


def test_kml_google_earth_namespace_dan_ketinggian(tmp_path):
    p = tmp_path / "a.kml"; p.write_text(KML_GE, encoding="utf-8")
    feats, warns = read_geo_file(str(p))
    assert [f.kind for f in feats] == ["point", "line"]
    assert feats[0].name == "GI Pontianak 150 kV" and feats[0].coords == ((-0.03, 109.34),)
    assert feats[1].coords == ((-0.03, 109.34), (0.4, 109.2), (0.91, 108.99))
    assert warns == ["1 Polygon dilewati."]


def test_kml_namespace_lama_dan_extended_data(tmp_path):
    # xmlns="http://earth.google.com/kml/2.1"; <ExtendedData><Data name="kode"><value>L1</value></Data>
    # -> props == {"kode": "L1"}


def test_kmz_satu_kml(tmp_path):
    # zip dengan doc.kml berisi KML_GE -> sama dengan test pertama


def test_geojson_feature_collection_dan_multi(tmp_path):
    # FeatureCollection: Point (properties nama), MultiLineString 2 bagian (properties kode, dari, ke)
    # -> 3 fitur; garis memakai nama dari "kode"; props memuat "dari"/"ke"; berkas dengan BOM utf-8 terbaca


def test_koordinat_tidak_sah_dilewati(tmp_path):
    # Point [200, 10] -> dilewati, peringatan "<nama>: koordinat tidak sah, dilewati."


@pytest.mark.parametrize("name,content,msg", [
    ("x.kml", '<?xml version="1.0"?><!DOCTYPE kml [<!ENTITY a "b">]><kml/>',
     "Berkas KML memuat deklarasi DOCTYPE yang tidak didukung."),
    ("x.kml", "<kml><Document>", "Berkas KML tidak dapat dibaca:"),          # awalan pesan
    ("x.geojson", "{bukan json", "Berkas GeoJSON tidak dapat dibaca:"),       # awalan pesan
    ("x.json", '{"buses": []}', "Berkas JSON ini bukan GeoJSON."),
    ("x.txt", "apa saja", "Jenis berkas tidak didukung. Pilih .kml, .kmz, atau .geojson."),
])
def test_berkas_ditolak_dengan_pesan(tmp_path, name, content, msg):
    p = tmp_path / name; p.write_text(content, encoding="utf-8")
    with pytest.raises(GeoFileError) as e:
        read_geo_file(str(p))
    assert str(e.value).startswith(msg)


def test_kmz_dua_kml_dan_berkas_besar_ditolak(tmp_path, monkeypatch):
    # KMZ berisi a.kml dan b.kml -> "Berkas KMZ harus berisi tepat satu berkas KML."
    # monkeypatch MAX_BYTES = 100; berkas 200 byte -> "Berkas lebih besar dari 50 MB." (teks tetap, bukan dari MAX_BYTES)
```

- [ ] **Step 2: Run the tests to verify they fail.** Run `.venv/Scripts/python.exe -m pytest tests/test_geo_files.py -q -p no:cacheprovider`. Expected: FAIL with `ModuleNotFoundError: nusagrid.core.geo_files`.
- [ ] **Step 3: Implement `read_geo_file` in `nusagrid/core/geo_files.py`.**
  - KML: tag dicocokkan dengan nama lokal saja (bagian setelah `}`), sehingga namespace apa pun diterima.
  - DOCTYPE/ENTITY diperiksa pada byte mentah sebelum di-parse.
  - Ukuran berkas diperiksa lewat `os.path.getsize`. Untuk KMZ, ukuran yang diperiksa adalah `ZipInfo.file_size` KML-nya sebelum diekstrak.
- [ ] **Step 4: Run the tests to verify they pass.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add nusagrid/core/geo_files.py tests/test_geo_files.py
git commit -m "Pembaca KML, KMZ, dan GeoJSON untuk impor lokasi dan rute"
```

---

### Task 2: Pencocokan, rencana impor, dan penerapan satu langkah riwayat

**Files:**
- Create: `nusagrid/core/geo_match.py`
- Modify: `nusagrid/core/document.py` (tambah `apply_geo_import`)
- Test: `tests/test_geo_match.py`

**Interfaces:**
- Consumes: `GeoFeature` dari Task 1; `core.route.site_coords`; `core.geo.haversine_km`, `normalize_geo`; `constants.SITE`; `fmt.code`.
- Produces (`core/geo_match.py`):
  - `ENDPOINT_M = 50.0`.
  - `norm_name(s: str) -> str`. Hasil yang diharapkan:
    - "GI Pontianak 150 kV" → "pontianak";
    - "GITET  Sambas" → "sambas";
    - "Gardu Induk Ketapang 70kV" → "ketapang";
    - "Giri Mulya" → "giri mulya", karena "gi" hanya dibuang bila berdiri sebagai kata utuh.
  - `@dataclass class GeoImportPlan` dengan medan:
    - `sites: dict[str, tuple[float, float]]`: koordinat baru per GI, termasuk yang diisi dari ujung rute;
    - `routes: dict[str, tuple]`: titik belok baru per ID saluran. Tuple kosong berarti garis lurus;
    - `site_matches: int`;
    - `line_matches: int`, yaitu jumlah LineString yang diterapkan;
    - `circuits: int`, yaitu jumlah saluran yang mendapat rute;
    - `overwritten_sites: list[str]` dan `overwritten_lines: list[str]`;
    - `filled_from_route: list[str]`: kode GI;
    - `unmatched: list[str]`, `ambiguous: list[str]`, `duplicates: list[str]`: nama fitur;
    - `warnings: list[str]`: peringatan dari Task 1 ditambah peringatan pencocokan;
    - `is_empty() -> bool`: True bila `sites` dan `routes` kosong;
    - `summary_lines() -> list[str]`: teks ringkasan untuk dialog. Isinya:
      - "<n> GI cocok, <m> akan ditimpa.";
      - "<n> rute cocok untuk <k> saluran." (k = `circuits`);
      - "Koordinat GI diisi dari ujung rute: <kode, ...>." (hanya bila ada);
      - "Tidak cocok (<n>): <nama, ...>." (paling banyak 20 nama, lalu "dan <sisa> lainnya");
      - "Ambigu (<n>): ...";
      - "Ganda (<n>): ...".
      - Baris yang jumlahnya 0 tidak ditulis, kecuali dua baris pertama.
  - `build_import_plan(net: Network, feats: list[GeoFeature], warnings: list[str] = ()) -> GeoImportPlan`. Fungsi ini murni dan tidak mengubah `net`.
- Produces (`Document`): `apply_geo_import(plan: GeoImportPlan, source: str) -> bool`.
  - Bila `plan.is_empty()`, hasilnya False dan riwayat tidak berubah.
  - Selain itu, perubahan diterapkan dalam satu `_work()`/`_commit` dengan teks riwayat `"Impor lokasi dan rute <source>"`. `source` adalah nama berkas.
  - Semua bus di GI mendapat koordinat GI itu, sama seperti `move_site`.
  - Elemen diambil lewat `net.own`.

- [ ] **Step 1: Write the failing tests** in `tests/test_geo_match.py`. Pakai `init_model()` (contoh Kalbar). Helper `pt(name, lat, lon, **props)` dan `ln(name, coords, **props)` membuat `GeoFeature`.

```python
def test_norm_name(): ...  # empat contoh di Interfaces


def test_point_cocok_lewat_nama_kode_dan_bus():
    net = init_model()
    plan = build_import_plan(net, [pt("GI Pontianak 150 kV", -0.05, 109.30), pt("SGK", 0.92, 109.0)])
    assert plan.sites["pnk"] == (-0.05, 109.30) and "sgk" in plan.sites and plan.site_matches == 2
    assert plan.overwritten_sites == ["PNK", "SGK"]   # contoh sudah berkoordinat, selisih > 1 m


def test_point_ambigu_tidak_diterapkan():
    # buat dua GI di model yang punya bus bernama "Sungai Raya" (ubah nm dua bus di GI berbeda pada net hasil clone)
    # Point "Sungai Raya" -> tidak ada di plan.sites, plan.ambiguous == ["Sungai Raya"]


def test_point_ganda_berbeda_koordinat_tidak_diterapkan():
    # dua Point "Pontianak" dengan koordinat berbeda -> pnk tidak di plan.sites, duplicates == ["Pontianak"]
    # dua Point "Pontianak" dengan koordinat sama -> diterapkan satu kali, tanpa ganda


def test_linestring_lewat_id_dibalik_dan_ujung_dibuang():
    net = init_model()
    l = net.lines[0]  # ambil GI ujung a dan b dari model
    A, B = site coords of l.a and l.b
    mid = (A[0] + B[0]) / 2 + 0.1, (A[1] + B[1]) / 2
    # titik ujung 10 m dari GI (dibuang), arah B -> A (dibalik)
    feats = [ln(l.id.lower(), (near(B, 10), mid, near(A, 10)))]
    plan = build_import_plan(net, feats)
    assert plan.routes[l.id] == (mid,) and plan.line_matches == 1 and plan.circuits == 1


def test_ujung_jauh_menjadi_titik_belok():
    # ujung 200 m dari GI a -> tetap menjadi titik belok pertama


def test_pasangan_gi_beberapa_sirkuit():
    # tambahkan saluran kedua antara GI yang sama (clone + append Line baru), LineString bernama "Pontianak - Singkawang"
    # tanpa ID cocok -> kedua saluran mendapat rute; circuits == 2; summary memuat "1 rute cocok untuk 2 saluran."
    # LineString dengan props {"dari": "PNK", "ke": "SGK"} -> hasil yang sama


def test_gi_tanpa_koordinat_diisi_dari_ujung_rute():
    # kosongkan lat/lon semua bus GI ujung b; LineString lewat ID -> plan.sites[site_b] == ujung terakhir (dinormalkan),
    # filled_from_route == [code(site_b)], titik ujung itu tidak menjadi titik belok


def test_tidak_cocok_dan_ringkasan():
    # Point "Antah Berantah", LineString "X - Y" -> unmatched berisi keduanya
    # summary_lines()[0] == "0 GI cocok, 0 akan ditimpa." ; ada baris "Tidak cocok (2): Antah Berantah, X - Y."


def test_terapkan_satu_langkah_riwayat():
    doc = Document(init_model())  # pakai cara pembuatan Document seperti di tests/test_document.py
    plan = build_import_plan(doc.net, [pt("Pontianak", -0.05, 109.30), ln(<id>, ...)])
    n = len(doc.past)
    assert doc.apply_geo_import(plan, "jalur.kml")
    assert len(doc.past) == n + 1 and doc.past[-1].txt == "Impor lokasi dan rute jalur.kml"
    assert all((b.lat, b.lon) == (-0.05, 109.30) for b in doc.net.buses if b.site == "pnk")
    doc.undo()
    # koordinat dan rute kembali seperti semula
    assert not doc.apply_geo_import(build_import_plan(doc.net, []), "kosong.kml")
```

- [ ] **Step 2: Run the tests to verify they fail.** Run `.venv/Scripts/python.exe -m pytest tests/test_geo_match.py -q -p no:cacheprovider`. Expected: FAIL with `ModuleNotFoundError: nusagrid.core.geo_match`.
- [ ] **Step 3: Implement `geo_match.py` and `Document.apply_geo_import`.** Langkahnya berurutan:
  1. Bangun indeks nama ternormalkan → himpunan GI, dari tiga sumber:
     - `norm_name(code(site))` dan `norm_name(site)`;
     - `norm_name(SITE[site]["n"])`;
     - `norm_name(b.nm)` untuk setiap bus GI itu.
  2. Proses Point:
     - cocok ke tepat satu GI: diterapkan;
     - cocok ke lebih dari satu GI: ambigu;
     - beberapa Point ke GI yang sama dengan koordinat berbeda lebih dari 1 m: ganda, tidak diterapkan.
  3. Gabungkan koordinat dari model dengan koordinat Point yang diterapkan.
  4. Proses LineString:
     - cocokkan ID secara case-insensitive terhadap `name`, `props["kode"]`, dan `props["id"]`;
     - bila tidak cocok, pakai pasangan GI (Keputusan 2) yang menghasilkan semua saluran di antara dua GI itu, ke arah mana pun;
     - beberapa LineString ke saluran yang sama: ganda.
  5. Untuk setiap saluran yang cocok:
     - isi koordinat GI ujung yang masih kosong dari ujung LineString yang terdekat secara orientasi;
     - balik LineString bila ujung awalnya lebih dekat ke GI b daripada ke GI a;
     - buang titik ujung yang berjarak kurang dari `ENDPOINT_M`;
     - normalkan titik sisanya dengan `normalize_geo`.
- [ ] **Step 4: Run the tests to verify they pass.** Run `tests/test_geo_match.py` and `tests/test_document.py`. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add nusagrid/core/geo_match.py nusagrid/core/document.py tests/test_geo_match.py
git commit -m "Pencocokan lokasi dan rute impor dengan GI dan saluran, diterapkan satu langkah riwayat"
```

---

### Task 3: Baris impor dan dialog ringkasan

**Files:**
- Create: `nusagrid/ui/geo_import_dialog.py`
- Modify: `nusagrid/ui/file_actions.py`
- Test: `tests/test_ui_geo_import.py`

**Interfaces:**
- Consumes: `read_geo_file`, `GeoFileError` (Task 1); `build_import_plan`, `GeoImportPlan`, `Document.apply_geo_import` (Task 2).
- Produces:
  - Di `IMPORT_ROWS`, baris indeks 7 menjadi `("Lokasi dan rute (KML/GeoJSON)", ".kml, .kmz, .geojson: lokasi GI dan rute saluran ke model ini", True)`. Tambahkan `IMPORT_FILTERS[7] = "Lokasi dan rute (*.kml *.kmz *.geojson *.json);;Semua berkas (*)"`.
  - `FileActions.do_import(7)` membuka dialog berkas dan memanggil `import_geo_to(path)`.
  - `FileActions.import_geo_to(path: str) -> bool`:
    - `GeoFileError` → `warn("Impor lokasi dan rute gagal", str(e))` dan pesan status "Impor lokasi dan rute gagal: <nama berkas>". Hasilnya False.
    - Rencana kosong → kotak informasi "Tidak ada GI atau saluran yang cocok." dengan detail `summary_lines()`, lalu pesan status yang sama. Hasilnya False.
    - Selain itu `confirm_geo_import(plan)` dipanggil. Bila diterima, `doc.apply_geo_import(plan, basename)` dijalankan, lalu pesan status "Impor lokasi dan rute selesai: <n> GI, <k> saluran." Bila ditolak, pesan "Impor dibatalkan." dan hasilnya False.
  - `FileActions.confirm_geo_import(plan) -> bool`: membuka `GeoImportDialog`. Bisa diganti saat tes, sama seperti `confirm_import`.
  - `class GeoImportDialog(QDialog)`:
    - judul "Impor lokasi dan rute";
    - isi: `summary_lines()` di `QLabel` dengan word wrap, dan `warnings` di area yang dapat digulir bila ada;
    - tombol "Terapkan" dan "Batal".

- [ ] **Step 1: Write the failing tests** in `tests/test_ui_geo_import.py`. Gunakan fixture `win` dan `pump` dari conftest. Berkas KML dibuat di `tmp_path` dari GI dan saluran model contoh.

```python
def test_baris_impor_aktif():
    assert IMPORT_ROWS[7][0] == "Lokasi dan rute (KML/GeoJSON)" and IMPORT_ROWS[7][2] is True


def test_impor_kml_diterapkan_dan_bisa_diundo(win, tmp_path, monkeypatch):
    path = write_kml(tmp_path, pontianak=(-0.05, 109.30))   # helper tes: satu Point
    monkeypatch.setattr(win.files, "confirm_geo_import", lambda plan: True)
    n = len(win.doc.past)
    assert win.files.import_geo_to(path)
    assert len(win.doc.past) == n + 1 and "Impor lokasi dan rute selesai: 1 GI, 0 saluran." == win.doc.message
    win.doc.undo()


def test_impor_dibatalkan_tidak_mengubah_model(win, tmp_path, monkeypatch):
    # confirm -> False: riwayat tetap, pesan "Impor dibatalkan."


def test_impor_berkas_rusak_tidak_mengubah_model(win, tmp_path, monkeypatch):
    # KML dengan DOCTYPE; warn diganti untuk merekam (title, text); riwayat tetap;
    # text == "Berkas KML memuat deklarasi DOCTYPE yang tidak didukung."


def test_dialog_ringkasan(qapp_session):
    plan = GeoImportPlan(...)   # 2 GI cocok, 1 tidak cocok
    d = GeoImportDialog(plan)
    assert d.windowTitle() == "Impor lokasi dan rute" and "2 GI cocok, 0 akan ditimpa." in d.summary.text()
    assert d.apply_btn.text() == "Terapkan"
```

- [ ] **Step 2: Run the tests to verify they fail.** Run `.venv/Scripts/python.exe -m pytest tests/test_ui_geo_import.py -q -p no:cacheprovider`. Expected: FAIL with an import error.
- [ ] **Step 3: Implement the dialog and the `FileActions` changes.** Ikuti gaya `confirm_import` dan `show_import_summary` yang sudah ada.
- [ ] **Step 4: Run the tests to verify they pass.** Run `tests/test_ui_geo_import.py` and the existing tests that touch `IMPORT_ROWS` (cari dengan `grep -rn IMPORT_ROWS tests`). Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add nusagrid/ui/geo_import_dialog.py nusagrid/ui/file_actions.py tests/test_ui_geo_import.py
git commit -m "Impor lokasi dan rute dari KML/GeoJSON dengan dialog ringkasan"
```

---

### Task 4: Ekspor KML, hasil studi di ekspor, dan dokumentasi

**Files:**
- Modify: `nusagrid/core/geo_files.py` (`to_kml`, `export_kml`, `kml_color`)
- Modify: `nusagrid/core/excel_io.py` (`to_geojson` dan `export_geojson` menerima `view`)
- Modify: `nusagrid/ui/file_actions.py` (baris ekspor KML, view diteruskan)
- Modify: `README.md`, `docs/Catatan-Desain.md` (bagian baru "## 18. Peta geografis (proyek 2, tahap 4)")
- Test: `tests/test_geo_files.py`, `tests/test_excel_io.py`, `tests/test_ui_geo_import.py`

**Interfaces:**
- Consumes: `read_geo_file` (Task 1), `build_import_plan` (Task 2). `view` adalah objek dengan `site(bus_ids) -> Optional[Tag]` dan `branch(kind, ident) -> Optional[Tag]` (`engine.overlay.Overlay`, `ScOverlay`, `UbOverlay`; diakses dengan duck typing, inti tidak mengimpor engine).
- Produces:
  - `to_geojson(net, year, view=None) -> dict` dan `export_geojson(net, path, year, view=None)`. Bila `view` diberikan dan label ada, properti GI dan saluran mendapat `hasil` (`Tag.text`) dan `status_hasil` (`Tag.status`).
  - `kml_color(kv: float) -> str`: warna KML `ff` + `bbggrr`, dihitung dari `tokens.LIGHT` dengan aturan kelas terdekat yang sama seperti `ui/canvas.kv_color`. Contohnya, `kml_color(150)` adalah `"ffb07f0b"` (dari `#0B7FB0`).
  - `to_kml(net, year, view=None) -> str` dan `export_kml(net, path, year, view=None)`. Isinya:
    - `Document` dengan nama `"NUSAGRID jaringan <tahun>"`;
    - Folder "Gardu induk": Point per GI dengan `name` = nama GI (sama seperti `to_geojson`) dan `ExtendedData` berisi `kode`, `bus`, `tegangan_kv`, `status`, serta `hasil`/`status_hasil` bila ada;
    - Folder "Saluran": LineString per saluran dengan `name` = ID saluran, `ExtendedData` berisi `kode`, `dari`, `ke`, `tegangan_kv`, `panjang_km`, `status`, serta `hasil`/`status_hasil` bila ada, dan `Style` `LineStyle` dengan warna `kml_color(kv)` dan lebar 3;
    - titik yang sama dengan `to_geojson` (rute bila ada);
    - teks di-escape lewat ElementTree.
  - Di `EXPORT_ROWS`, baris baru indeks 4 adalah `("KML (Google Earth)", "Titik GI dan rute saluran, dengan hasil studi bila sah", True)`, dan keterangan baris GeoJSON berubah menjadi "Titik GI dan rute saluran, dengan hasil studi bila sah". Indeks berikutnya bergeser 1, jadi `RESULT_EXPORT_ROWS = (7, 8)`, `STUDY_EXPORT_ROW = 9`, dan setiap `elif index == …` di `do_export` disesuaikan.
  - `FileActions.export_kml_to(path) -> bool`. Bersama `export_geojson_to`, keduanya meneruskan `self.state.canvas_view()`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_geo_files.py
def test_kml_color():
    assert kml_color(150) == "ffb07f0b" and kml_color(0.4) == "ff827667"   # kv-lv #677682


def test_ekspor_impor_bolak_balik(tmp_path):
    net = model_berute()   # contoh + rute pada satu saluran (pakai helper seperti _model_berute di test_excel_io)
    for name, write in (("j.kml", export_kml), ("j.geojson", export_geojson)):
        p = str(tmp_path / name); write(net, p, 2026)
        feats, warns = read_geo_file(p)
        plan = build_import_plan(net, feats, warns)
        assert plan.overwritten_sites == [] and plan.overwritten_lines == [] and plan.unmatched == []
        assert plan.site_matches == number of GI with coordinates


def test_kml_hasil_studi_bila_ada_view():
    # view palsu: site -> Tag("1,000 pu", "1,000 pu", "ok", ""), branch -> Tag("40 MW · 55 %", ..., "caution", "")
    # to_kml(net, 2026, view) memuat <Data name="hasil"><value>1,000 pu</value> dan status_hasil caution
    # tanpa view: tidak ada "hasil"


# tests/test_excel_io.py
def test_geojson_hasil_studi_bila_ada_view(): ...   # properti hasil / status_hasil; tanpa view tidak ada


# tests/test_ui_geo_import.py
def test_ekspor_kml_dengan_hasil_aliran_daya(win, tmp_path):
    # jalankan aliran daya seperti tes UI aliran daya yang ada (cari helper di tests/test_ui_*.py), lalu
    # win.files.export_kml_to(path); berkas memuat "status_hasil"; EXPORT_ROWS[4][0] == "KML (Google Earth)"
```

- [ ] **Step 2: Run the tests to verify they fail.** Expected: FAIL with an import error (`kml_color`, `to_kml`).
- [ ] **Step 3: Implement the export, the view parameter, the row changes, and the documentation.**
  - README "Peta jaringan": cara mengimpor lokasi dan rute, aturan pencocokan nama, apa yang ditimpa, dan ekspor KML serta hasil studi.
  - Catatan-Desain §18: Keputusan 1–7 dan modul barunya. Juga perbarui kalimat lama di baris 433 ("Impor … GeoJSON … belum tersedia") supaya sesuai dengan keadaan sekarang.
- [ ] **Step 4: Run the tests to verify they pass.**
  - Run `tests/test_geo_files.py tests/test_geo_match.py tests/test_excel_io.py tests/test_ui_geo_import.py`, plus the tests that touch `EXPORT_ROWS`, `RESULT_EXPORT_ROWS`, and `STUDY_EXPORT_ROW` (temukan dengan grep).
  - Lalu jalankan suite penuh. Expected: semua lulus.
- [ ] **Step 5: Commit**

```bash
git add nusagrid/core/geo_files.py nusagrid/core/excel_io.py nusagrid/ui/file_actions.py tests/test_geo_files.py tests/test_excel_io.py tests/test_ui_geo_import.py README.md docs/Catatan-Desain.md
git commit -m "Ekspor KML, hasil studi di ekspor GeoJSON/KML, dan dokumentasi tahap 4"
```

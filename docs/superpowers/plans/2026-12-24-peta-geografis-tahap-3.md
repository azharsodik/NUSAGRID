# Peta geografis tahap 3: lapisan ubin dan cache — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pengguna dapat menampilkan lapisan ubin miliknya sendiri di bawah jaringan, baik dari server XYZ dengan kunci API maupun dari berkas MBTiles lokal. Ubin disimpan di cache disk untuk dipakai offline, dan peta dasar bawaan tetap tergambar di bawahnya.

**Architecture:**
- **Inti murni:** `core/tiles.py` memeriksa templat URL, menolak OSM publik, membangun URL ubin, dan menghitung ubin yang terlihat. `core/tile_store.py` berisi cache disk LRU (sqlite) dan pembaca MBTiles (sqlite). Keduanya tanpa Qt.
- **Pengunduh:** `ui/tile_fetch.py` mengunduh ubin di latar lewat `QNetworkAccessManager`, dengan antrean dan paling banyak 6 permintaan sekaligus.
- **Gambar:** `ui/tile_layer.py` menggambar ubin yang terlihat di atas peta dasar. Ubin yang belum tiba diminta dari `paint()`, sama seperti petak peta dasar.
- **Pengaturan:** `ui/tile_settings.py` menyimpan pengaturan di QSettings dan menyediakan dialog "Lapisan peta".

**Tech Stack:** Python 3.13, PySide6 6.12 (QtNetwork), sqlite3, http.server (tes). Tidak ada dependensi baru.

**Spec:** `docs/superpowers/specs/2026-12-20-peta-geografis-design.md` §2.3, §4 (anti-sasaran OSM, peta kosong, kunci API), §5, §7.4, §11, §12 (Ubin). Tahap berikut: (4) KML/GeoJSON.

## Keputusan rencana yang perlu dicek pengguna

1. **"Lapisan peta" dibuka dari tombol di bilah judul peta, bukan dari menu Tampilan.** Aplikasi tidak punya menu bar. Tombolnya ditaruh di sebelah "Rencana"/"Hasil", bertuliskan "Lapisan", dan membuka dialog.
2. **Cache disk berupa satu berkas sqlite** `tiles.sqlite` di `QStandardPaths.CacheLocation`. Kuncinya (sumber, z, x, y), sumber = 12 karakter awal sha1 templat URL. Kunci API tidak ikut dihitung, jadi mengganti kunci tidak membuang cache, dan kunci tidak pernah tersimpan di cache.
3. **Pembuangan LRU:** bila total ukuran melebihi batas, ubin yang paling lama tidak dipakai dihapus sampai total ≤ 90 % batas. Batas bawaan 500 MB, bisa diatur 50–5.000 MB.
4. **Kunci API di-percent-encode** sebelum menggantikan `{key}`. Pesan galat dan teks status tidak pernah memuat kunci; URL yang ditampilkan memakai `{key}`.
5. **Zoom ubin** = zoom efektif dibulatkan, dibatasi ke [minzoom, maxzoom]. Di atas maxzoom, ubin maxzoom diperbesar. Selama ubin belum tiba, ubin induk (sampai 3 tingkat di atasnya) yang sudah ada di memori diperbesar sebagai pengganti. Bila tidak ada, peta dasar yang terlihat.
6. **Opasitas bawaan 100 %**, bisa diatur 30–100 %.
7. **Pesan status lapisan:** bila 6 permintaan berturut-turut gagal tanpa satu pun berhasil di sesi itu, tampil "Ubin tidak dapat dimuat (<alasan>). Peta dasar bawaan tetap tampil." di tengah atas peta, di tempat pesan peta dasar.
8. **MBTiles vektor (format `pbf`) ditolak** dengan pesan "Berkas MBTiles berisi ubin vektor (pbf) yang belum didukung. Pakai MBTiles raster (png atau jpg)."

## Global Constraints

- **Dependensi:** PySide6 dan pustaka standar. `QNetworkAccessManager` untuk ubin, `sqlite3` untuk MBTiles dan cache. Tidak memakai QtWebEngine atau QtLocation.
- **Inti tanpa Qt:** `nusagrid/core` tidak mengimpor Qt maupun pandapower.
- **OSM publik:** host `tile.openstreetmap.org` atau `*.tile.openstreetmap.org` (huruf besar/kecil diabaikan) ditolak dengan pesan persis: "Server ubin publik OpenStreetMap tidak boleh dipakai aplikasi komersial. Pakai penyedia ubin dengan kunci API atau berkas MBTiles."
- **Unduhan:** tidak memblokir antarmuka; paling banyak 6 permintaan sekaligus; User-Agent `NUSAGRID/<__version__>`; ubin yang gagal dicoba paling banyak 2 kali lagi per sesi.
- **Kunci API** hanya disimpan di QSettings dan hanya dikirim ke server ubin yang diatur pengguna. Tidak pernah masuk berkas model, ekspor, cache, pesan, atau log.
- **Peta dasar bawaan selalu tergambar** di bawah lapisan ubin. Tanpa internet atau kunci, peta tidak boleh kosong.
- **Atribusi** selalu tampil di pojok kanan bawah: atribusi lapisan ubin (bila aktif) lalu atribusi Natural Earth.
- **Model tidak berubah:** pengaturan lapisan tidak menandai model berubah, tidak masuk riwayat, dan tidak ditulis ke berkas model.
- **Kinerja (2.000 GI, laptop tersambung listrik):** geser dan zoom ≤ 50 ms per bingkai, bangun ulang ≤ 300 ms, juga dengan lapisan ubin aktif.
- **Tes tidak memakai internet** dan tidak menulis registri. Server HTTP lokal di dalam tes, MBTiles kecil dibuat di tes, folder cache di `tmp_path`.
- **Bahasa:** teks antarmuka berbahasa Indonesia; angka desimal memakai koma (`fmt`).
- **Trailer commit:** `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Server membalas 200 dengan isi bukan gambar** (halaman galat HTML dari penyedia) diperlakukan sebagai gagal: tidak disimpan di cache dan tidak digambar. Task 2, `test_balasan_bukan_gambar_tidak_disimpan`.
2. **Folder cache tidak bisa ditulis atau berkas cache rusak:** lapisan tetap jalan tanpa cache disk, tanpa galat. Task 1, `test_cache_rusak_dibuat_ulang` dan Task 2, `test_tanpa_cache_disk_tetap_mengunduh`.
3. **Mengganti penyedia:** ubin penyedia lama tidak tampil untuk penyedia baru, karena cache dipisah per sumber. Task 1, `test_cache_per_sumber`.
4. **Templat salah** (tanpa `{z}`/`{x}`/`{y}`, skema `file:` atau `ftp:`, host kosong) ditolak dengan pesan yang menyebut apa yang kurang. Task 1, `test_templat_tidak_sah`.
5. **Kunci API berisi karakter khusus** (`&`, `+`, `/`, spasi) tidak merusak URL. Task 1, `test_kunci_api_di_encode`.

---

### Task 1: Inti ubin: templat URL, matematika ubin, cache disk, dan MBTiles

**Files:**
- Create: `nusagrid/core/tiles.py`
- Create: `nusagrid/core/tile_store.py`
- Test: `tests/test_tiles.py`

**Interfaces:**
- Produces (`core/tiles.py`):
  - `OSM_REJECT: str`, pesan persis dari Global Constraints.
  - `check_template(url: str) -> Optional[str]`: None bila sah, atau pesan galat berbahasa Indonesia. Syarat sah:
    - skema `http` atau `https`;
    - host tidak kosong dan bukan OSM publik;
    - memuat `{z}`, `{x}`, dan `{y}`.
  - `tile_url(template: str, z: int, x: int, y: int, key: str = "") -> str`: `{key}` diganti `urllib.parse.quote(key, safe="-._~")`.
  - `source_id(template: str) -> str`: `hashlib.sha1(template.strip().encode()).hexdigest()[:12]`.
  - `tile_zoom(zoom: float, minzoom: int, maxzoom: int) -> int`: `round(zoom)` dibatasi ke [minzoom, maxzoom].
  - `visible_tiles(x0: float, y0: float, x1: float, y1: float, scene_zoom: float, z: int) -> list[tuple[int, int, int]]`: ubin (z, x, y) yang menyentuh persegi adegan.
    - Koordinat adegan adalah piksel dunia Web Mercator pada `scene_zoom`, sama dengan `core.geo.project`.
    - x dan y dibatasi ke [0, 2^z).
    - Urutan dari tengah persegi keluar, supaya ubin tengah diminta lebih dulu.
  - `tile_rect(z: int, x: int, y: int, scene_zoom: float) -> tuple[float, float, float]`: (kiri, atas, sisi) ubin dalam koordinat adegan.
- Produces (`core/tile_store.py`):
  - `class TileCache`:
    - `__init__(path: str, limit_bytes: int)`;
    - `get(source: str, z: int, x: int, y: int) -> Optional[bytes]`: memperbarui `last_used`;
    - `put(source: str, z: int, x: int, y: int, data: bytes) -> None`: memangkas bila melebihi batas;
    - `total_bytes() -> int`;
    - `clear() -> None`;
    - `set_limit(limit_bytes: int) -> None`;
    - `close() -> None`.
    - Tabel `tiles(source TEXT, z INT, x INT, y INT, data BLOB, size INT, last_used REAL, PRIMARY KEY(source, z, x, y))`.
    - Kesalahan sqlite saat membuka berkas: berkas rusak dipindah ke `<path>.rusak` lalu dibuat baru. Bila tetap gagal, `ok` bernilai False, dan semua metode jadi no-op (`get` → None).
  - `class MBTiles`:
    - `__init__(path: str)`;
    - `info() -> MBTilesInfo`;
    - `get(z: int, x: int, y: int) -> Optional[bytes]`, dengan y XYZ diubah ke TMS: `2**z - 1 - y`;
    - `close() -> None`.
  - `MBTilesInfo(NamedTuple)`: `minzoom: int`, `maxzoom: int`, `attribution: str`, `fmt: str`.
  - `open_mbtiles(path: str) -> tuple[Optional[MBTiles], Optional[str]]`: (pembaca, None) atau (None, pesan).
    - Format `pbf` ditolak dengan pesan dari Keputusan 8.
    - Berkas bukan MBTiles ditolak dengan "Berkas ini bukan MBTiles yang sah."
    - Tag HTML di atribusi dibuang.
    - Bila minzoom/maxzoom tidak ada di metadata, nilainya dihitung dari tabel `tiles`.
  - `DEFAULT_CACHE_MB = 500`, `CACHE_MB_RANGE = (50, 5000)`.

- [ ] **Step 1: Write the failing tests** di `tests/test_tiles.py`:

```python
from nusagrid.core.tiles import OSM_REJECT, check_template, source_id, tile_url, tile_zoom, visible_tiles, tile_rect
from nusagrid.core.tile_store import TileCache, open_mbtiles


def test_osm_publik_ditolak():
    for url in ("https://tile.openstreetmap.org/{z}/{x}/{y}.png", "https://A.Tile.OpenStreetMap.org/{z}/{x}/{y}.png",
                "http://c.tile.openstreetmap.org/{z}/{x}/{y}.png"):
        assert check_template(url) == OSM_REJECT
    assert check_template("https://tiles.example.com/{z}/{x}/{y}.png?key={key}") is None
    assert check_template("https://tile.openstreetmap.fr/{z}/{x}/{y}.png") is None  # bukan host OSM publik


def test_templat_tidak_sah():
    assert "{z}" in check_template("https://t.example.com/{x}/{y}.png")
    assert "{y}" in check_template("https://t.example.com/{z}/{x}.png")
    assert "http" in check_template("file:///c:/ubin/{z}/{x}/{y}.png")
    assert "http" in check_template("ftp://t.example.com/{z}/{x}/{y}.png")
    assert check_template("https:///{z}/{x}/{y}.png") is not None
    assert check_template("") is not None


def test_kunci_api_di_encode():
    u = tile_url("https://t.example.com/{z}/{x}/{y}.png?k={key}", 3, 4, 5, "a&b+c/d e")
    assert u == "https://t.example.com/3/4/5.png?k=a%26b%2Bc%2Fd%20e"
    assert tile_url("https://t.example.com/{z}/{x}/{y}.png", 1, 0, 1, "rahasia") == "https://t.example.com/1/0/1.png"


def test_sumber_tidak_bergantung_kunci():
    t = "https://t.example.com/{z}/{x}/{y}.png?k={key}"
    assert source_id(t) == source_id(t + " ") and len(source_id(t)) == 12
    assert source_id(t) != source_id("https://u.example.com/{z}/{x}/{y}.png")


def test_matematika_ubin():
    assert tile_zoom(7.4, 0, 19) == 7 and tile_zoom(7.6, 0, 19) == 8 and tile_zoom(21.0, 0, 18) == 18
    assert tile_zoom(1.2, 3, 18) == 3
    # zoom adegan 2 = dunia 1024 px; ubin z=2 bersisi 256 px pada adegan itu
    assert tile_rect(2, 1, 3, 2.0) == (256.0, 768.0, 256.0)
    tiles = visible_tiles(300, 300, 700, 500, 2.0, 2)
    assert set(tiles) == {(2, 1, 1), (2, 2, 1)}
    assert set(visible_tiles(-50, -50, 2000, 2000, 2.0, 2)) == {(2, x, y) for x in range(4) for y in range(4)}
    assert visible_tiles(100, 100, 900, 900, 2.0, 2)[0] in {(2, 1, 1), (2, 2, 1), (2, 1, 2), (2, 2, 2)}  # tengah dulu


def test_cache_lru_dan_batas(tmp_path):
    c = TileCache(str(tmp_path / "tiles.sqlite"), 10_000)
    for i in range(5):
        c.put("s", 5, i, 0, bytes(3000))
    assert c.total_bytes() <= 9000  # dipangkas sampai <= 90 % batas
    assert c.get("s", 5, 0, 0) is None and c.get("s", 5, 4, 0) == bytes(3000)  # yang tertua hilang lebih dulu
    c.put("s", 5, 1, 1, bytes(10))
    c.get("s", 5, 4, 0)  # dipakai: tidak dibuang berikutnya
    c.set_limit(3500)
    assert c.get("s", 5, 4, 0) is not None
    c.clear()
    assert c.total_bytes() == 0


def test_cache_per_sumber(tmp_path):
    c = TileCache(str(tmp_path / "tiles.sqlite"), 10**7)
    c.put("aaa", 1, 0, 0, b"lama")
    assert c.get("bbb", 1, 0, 0) is None and c.get("aaa", 1, 0, 0) == b"lama"


def test_cache_rusak_dibuat_ulang(tmp_path):
    p = tmp_path / "tiles.sqlite"
    p.write_bytes(b"bukan sqlite" * 100)
    c = TileCache(str(p), 10**7)
    assert c.ok and c.get("s", 0, 0, 0) is None
    c.put("s", 0, 0, 0, b"x")
    assert c.get("s", 0, 0, 0) == b"x" and (tmp_path / "tiles.sqlite.rusak").exists()
    bad = TileCache(str(tmp_path / "tidak-ada" / "\0" / "tiles.sqlite"), 10**7)
    assert not bad.ok and bad.get("s", 0, 0, 0) is None
    bad.put("s", 0, 0, 0, b"x")  # tidak galat


def _mbtiles(path, fmt="png", meta=True):
    import sqlite3
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    db.execute("CREATE TABLE tiles (zoom_level INT, tile_column INT, tile_row INT, tile_data BLOB)")
    rows = [("format", fmt), ("attribution", '<a href="x">© Peta Saya</a>')]
    if meta:
        rows += [("minzoom", "2"), ("maxzoom", "3")]
    db.executemany("INSERT INTO metadata VALUES (?, ?)", rows)
    db.execute("INSERT INTO tiles VALUES (3, 4, 2, ?)", (b"ubin",))  # TMS baris 2 pada z=3 = XYZ y 5
    db.execute("INSERT INTO tiles VALUES (2, 1, 1, ?)", (b"induk",))
    db.commit()
    db.close()


def test_mbtiles_terbaca(tmp_path):
    p = str(tmp_path / "a.mbtiles")
    _mbtiles(p)
    mb, err = open_mbtiles(p)
    assert err is None and mb.info() == (2, 3, "© Peta Saya", "png")
    assert mb.get(3, 4, 5) == b"ubin" and mb.get(3, 4, 2) is None
    q = str(tmp_path / "b.mbtiles")
    _mbtiles(q, meta=False)
    mb2, _ = open_mbtiles(q)
    assert (mb2.info().minzoom, mb2.info().maxzoom) == (2, 3)  # dari tabel tiles


def test_mbtiles_vektor_dan_bukan_mbtiles_ditolak(tmp_path):
    p = str(tmp_path / "v.mbtiles")
    _mbtiles(p, fmt="pbf")
    assert open_mbtiles(p)[1].startswith("Berkas MBTiles berisi ubin vektor (pbf)")
    junk = tmp_path / "x.mbtiles"
    junk.write_bytes(b"bukan")
    assert open_mbtiles(str(junk)) == (None, "Berkas ini bukan MBTiles yang sah.")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/Scripts/python.exe -m pytest tests/test_tiles.py -q -p no:cacheprovider`
Expected: FAIL with `ModuleNotFoundError: nusagrid.core.tiles`

- [ ] **Step 3: Implement `core/tiles.py` and `core/tile_store.py`** sesuai Interfaces.
  - Host OSM diperiksa dengan `urllib.parse.urlsplit(url).hostname`.
  - Cache memakai satu koneksi sqlite dengan `check_same_thread=False`, karena pengunduh memanggilnya dari utas Qt.
  - `put` memakai `INSERT OR REPLACE` lalu memangkas dengan `DELETE ... ORDER BY last_used LIMIT ?` sampai total ≤ 90 % batas.
  - `last_used = time.time()`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_tiles.py -q -p no:cacheprovider`
Expected: PASS. Juga pastikan `grep -n "PySide6" nusagrid/core/tiles.py nusagrid/core/tile_store.py` kosong.

- [ ] **Step 5: Commit**

```bash
git add nusagrid/core/tiles.py nusagrid/core/tile_store.py tests/test_tiles.py
git commit -m "Inti lapisan ubin: templat URL, tolak OSM publik, cache disk LRU, dan MBTiles"
```

---

### Task 2: Pengunduh ubin dan pengaturan lapisan

**Files:**
- Create: `nusagrid/ui/tile_fetch.py`
- Create: `nusagrid/ui/tile_settings.py` (bagian pengaturan saja; dialognya di Task 4)
- Test: `tests/test_tile_fetch.py`

**Interfaces:**
- Consumes: `core.tiles.tile_url`, `source_id`, `check_template`; `core.tile_store.TileCache`, `open_mbtiles`.
- Produces (`ui/tile_settings.py`):
  - `TileSettings` (dataclass):
    - `mode: str = "none"`, salah satu dari "none", "xyz", "mbtiles";
    - `url: str = ""`, `key: str = ""`, `attribution: str = ""`;
    - `maxzoom: int = 19`, `mbtiles: str = ""`;
    - `opacity: int = 100`, `offline: bool = False`, `cache_mb: int = 500`.
  - `load_tile_settings(s: QSettings) -> TileSettings`: kunci `tiles/mode`, `tiles/url`, `tiles/key`, `tiles/attribution`, `tiles/maxzoom`, `tiles/mbtiles`, `tiles/opacity`, `tiles/offline`, `tiles/cacheMB`. Nilai di luar rentang dikembalikan ke bawaan:
    - opacity di luar 30–100;
    - cache_mb di luar `CACHE_MB_RANGE`;
    - maxzoom di luar 0–22;
    - mode tidak dikenal.
  - `save_tile_settings(s: QSettings, t: TileSettings) -> None`.
  - `cache_path() -> str`: `QStandardPaths.writableLocation(CacheLocation)/tiles.sqlite`. Variabel lingkungan `NUSAGRID_TILE_CACHE` (path berkas) menggantinya. Tes memakainya.
- Produces (`ui/tile_fetch.py`):
  - `USER_AGENT = f"NUSAGRID/{__version__}"`, `MAX_PARALLEL = 6`, `MAX_RETRIES = 2`.
  - `class TileFetcher(QObject)`:
    - `__init__(settings: TileSettings, cache: Optional[TileCache], parent=None)`;
    - sinyal `ready = Signal(int, int, int, QImage)`;
    - sinyal `status_changed = Signal(str)`;
    - `request(z: int, x: int, y: int) -> Optional[QImage]`: ubin dari memori atau cache diberikan langsung. Ubin yang belum ada diantrekan dan dikirim lewat `ready` saat tiba. Ubin yang sudah gagal `1 + MAX_RETRIES` kali di sesi itu tidak diminta lagi (None);
    - `cancel_pending() -> None`: mengosongkan antrean, misalnya saat zoom berganti; permintaan yang sedang berjalan dibiarkan selesai;
    - `status: str`: pesan Keputusan 7, atau "";
    - `attribution() -> str`: atribusi lapisan (XYZ dari pengaturan, MBTiles dari metadata);
    - `zoom_range() -> tuple[int, int]`;
    - `error: Optional[str]`: templat atau MBTiles tidak sah. Bila diisi, tidak ada permintaan sama sekali.
  - Perilaku XYZ:
    - cache disk dibaca lebih dulu;
    - mode offline tidak pernah membuat permintaan jaringan;
    - permintaan memakai User-Agent dan `setTransferTimeout(15000)`;
    - balasan dianggap berhasil hanya bila HTTP 200 dan `QImage.loadFromData` berhasil. Hanya balasan berhasil yang disimpan ke cache, dengan sumber `source_id(url)`.
  - Perilaku MBTiles: dibaca langsung dari berkas, tanpa jaringan dan tanpa cache.
  - Memori: paling banyak 512 `QImage` terakhir (LRU dalam memori).

- [ ] **Step 1: Write the failing tests** di `tests/test_tile_fetch.py`.
  - Server HTTP lokal: fixture `tile_server` memakai `http.server.ThreadingHTTPServer` di `127.0.0.1:0` dalam utas daemon. Server ini:
    - mencatat path, header User-Agent, dan jumlah permintaan bersamaan maksimum;
    - membalas PNG 256×256 (dibuat sekali dengan `QImage.save` ke `QBuffer`) untuk path `/ok/...`;
    - membalas HTML dengan status 200 untuk `/html/...`;
    - membalas 500 untuk `/rusak/...`;
    - membalas `/lambat/...` setelah 0,3 s.
  - Helper `wait_until(cond, timeout=5.0)` memompa `QApplication.processEvents()`.
  - Semua tes memakai fixture `qapp_session` dan `monkeypatch.setenv("NUSAGRID_TILE_CACHE", str(tmp_path / "tiles.sqlite"))`.

```python
def test_unduh_dengan_user_agent_dan_simpan_ke_cache(qapp_session, tile_server, tmp_path):
    t = TileSettings(mode="xyz", url=tile_server.url + "/ok/{z}/{x}/{y}.png?k={key}", key="rahasia")
    cache = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    f = TileFetcher(t, cache)
    got = []
    f.ready.connect(lambda z, x, y, img: got.append((z, x, y, img.width())))
    assert f.request(3, 1, 2) is None
    wait_until(lambda: got)
    assert got == [(3, 1, 2, 256)]
    assert tile_server.agents == {f"NUSAGRID/{__version__}"}
    assert tile_server.paths == ["/ok/3/1/2.png?k=rahasia"]
    assert cache.get(source_id(t.url), 3, 1, 2) is not None
    raw = (tmp_path / "tiles.sqlite").read_bytes()
    assert b"rahasia" not in raw


def test_paling_banyak_enam_sekaligus(qapp_session, tile_server, tmp_path):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/lambat/{z}/{x}/{y}.png"), None)
    got = []
    f.ready.connect(lambda *a: got.append(a[:3]))
    for x in range(16):
        f.request(4, x, 0)
    wait_until(lambda: len(got) == 16, timeout=10)
    assert tile_server.max_parallel <= 6


def test_mode_offline_hanya_cache(qapp_session, tile_server, tmp_path):
    url = tile_server.url + "/ok/{z}/{x}/{y}.png"
    cache = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    online = TileFetcher(TileSettings(mode="xyz", url=url), cache)
    online.request(2, 1, 1)
    wait_until(lambda: cache.get(source_id(url), 2, 1, 1) is not None)
    n = len(tile_server.paths)
    off = TileFetcher(TileSettings(mode="xyz", url=url, offline=True), cache)
    assert off.request(2, 1, 1) is not None  # dari cache, langsung
    assert off.request(2, 0, 0) is None
    pump_for(0.5)
    assert len(tile_server.paths) == n  # tidak ada permintaan jaringan


def test_gagal_dicoba_paling_banyak_dua_kali_lagi(qapp_session, tile_server):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/rusak/{z}/{x}/{y}.png", key="rahasia"), None)
    for _ in range(10):
        f.request(1, 0, 0)
        pump_for(0.2)
    assert tile_server.paths.count("/rusak/1/0/0.png") == 3


def test_balasan_bukan_gambar_tidak_disimpan(qapp_session, tile_server, tmp_path):
    url = tile_server.url + "/html/{z}/{x}/{y}.png"
    cache = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    f = TileFetcher(TileSettings(mode="xyz", url=url), cache)
    got = []
    f.ready.connect(lambda *a: got.append(a))
    f.request(1, 0, 0)
    pump_for(0.5)
    assert got == [] and cache.get(source_id(url), 1, 0, 0) is None


def test_status_setelah_enam_gagal_tanpa_kunci(qapp_session, tile_server):
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/rusak/{z}/{x}/{y}.png?k={key}", key="rahasia"), None)
    for x in range(6):
        f.request(3, x, 0)
    wait_until(lambda: f.status != "")
    assert f.status.startswith("Ubin tidak dapat dimuat (") and f.status.endswith("Peta dasar bawaan tetap tampil.")
    assert "rahasia" not in f.status


def test_tanpa_cache_disk_tetap_mengunduh(qapp_session, tile_server, tmp_path):
    bad = TileCache(str(tmp_path / "x" / "\0" / "tiles.sqlite"), 10**8)
    f = TileFetcher(TileSettings(mode="xyz", url=tile_server.url + "/ok/{z}/{x}/{y}.png"), bad)
    got = []
    f.ready.connect(lambda *a: got.append(a))
    f.request(1, 1, 1)
    wait_until(lambda: got)


def test_templat_osm_tidak_pernah_diminta(qapp_session):
    f = TileFetcher(TileSettings(mode="xyz", url="https://tile.openstreetmap.org/{z}/{x}/{y}.png"), None)
    assert f.error == OSM_REJECT and f.request(1, 0, 0) is None


def test_mbtiles_tanpa_jaringan(qapp_session, tmp_path):
    path = make_mbtiles(tmp_path / "u.mbtiles", zooms=(1,), attribution="© Uji")  # PNG 256x256 di semua ubin z=1
    f = TileFetcher(TileSettings(mode="mbtiles", mbtiles=path), None)
    assert f.request(1, 0, 0).width() == 256 and f.attribution() == "© Uji" and f.zoom_range() == (1, 1)


def test_pengaturan_bolak_balik_dan_nilai_salah(qapp_session, tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    t = TileSettings(mode="xyz", url="https://t.example.com/{z}/{x}/{y}.png", key="k", attribution="© X",
                     maxzoom=18, opacity=60, offline=True, cache_mb=800)
    save_tile_settings(s, t)
    assert load_tile_settings(s) == t
    s.setValue("tiles/opacity", 5)
    s.setValue("tiles/cacheMB", 10)
    s.setValue("tiles/mode", "aneh")
    got = load_tile_settings(s)
    assert (got.opacity, got.cache_mb, got.mode) == (100, 500, "none")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/Scripts/python.exe -m pytest tests/test_tile_fetch.py -q -p no:cacheprovider`
Expected: FAIL with `ModuleNotFoundError: nusagrid.ui.tile_fetch`

- [ ] **Step 3: Implement `ui/tile_settings.py` (pengaturan saja) and `ui/tile_fetch.py`** sesuai Interfaces.
  - Status gagal memakai alasan singkat: "HTTP <kode>" untuk balasan HTTP, "bukan gambar" untuk isi yang bukan gambar, dan `QNetworkReply.errorString()` untuk galat jaringan. URL tidak pernah dimuat dalam alasan.
  - Hitungan gagal beruntun direset oleh satu keberhasilan.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_tile_fetch.py tests/test_tiles.py -q -p no:cacheprovider`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add nusagrid/ui/tile_fetch.py nusagrid/ui/tile_settings.py tests/test_tile_fetch.py
git commit -m "Pengunduh ubin latar (6 sekaligus, User-Agent, coba ulang 2 kali, offline) dan pengaturan lapisan"
```

---

### Task 3: Menggambar lapisan ubin di peta

**Files:**
- Create: `nusagrid/ui/tile_layer.py`
- Modify: `nusagrid/ui/geomap.py`: tambah butir lapisan saat bangun ulang, gabungkan atribusi dan pesan status, dan sediakan `GeoView.set_tile_settings`.
- Test: `tests/test_ui_tiles.py`

**Interfaces:**
- Consumes: `TileFetcher`, `TileSettings`, `load_tile_settings`, `cache_path` (Task 2); `core.tiles.visible_tiles`, `tile_rect`, `tile_zoom` (Task 1); `ui.file_actions.user_settings`.
- Produces:
  - `TILE_Z = BASEMAP_Z + 1` (= −9.0): di atas peta dasar, di bawah semua butir jaringan.
  - `class TileLayerItem(QGraphicsItem)`:
    - `__init__(fetcher: TileFetcher, scene_zoom: float, view_zoom: Callable[[], float], opacity: float)`;
    - `boundingRect()` = seluruh dunia pada `scene_zoom`;
    - `paint` hanya menggambar ubin yang menyentuh `option.exposedRect`, memakai `tile_zoom(view_zoom(), *fetcher.zoom_range())`;
    - pengganti ubin yang belum tiba adalah induknya, sampai 3 tingkat, dari memori fetcher;
    - sinyal `ready` memanggil `update(tile_rect)`;
    - `setOpacity(opacity / 100)`.
  - `GeoView`:
    - `tile_fetcher: Optional[TileFetcher]`;
    - `set_tile_settings(t: TileSettings) -> None`: membuat ulang fetcher dan cache, lalu meminta bangun ulang. Mode "none" berarti tanpa butir lapisan dan tanpa fetcher;
    - saat dibuat, GeoView memuat pengaturan dari `user_settings()`.
  - `overlay_text("attribution")`: `"<atribusi lapisan> · <basemap.ATTRIBUTION>"` bila lapisan aktif dan atribusinya tidak kosong; selain itu `basemap.ATTRIBUTION`.
  - `overlay_text("status")`: pesan peta dasar gagal didahulukan. Bila tidak ada, `fetcher.error` atau `fetcher.status`.

- [ ] **Step 1: Write the failing tests** di `tests/test_ui_tiles.py`.
  - Semua tes memakai `win` dan MBTiles kecil yang dibuat di tes. Helper `make_mbtiles(path, zooms, maxzoom=None, attribution="© Uji", color="red") -> str` mengisi semua ubin pada `zooms` dengan PNG 256×256 berwarna polos. Fixture `red_mbtiles` = `make_mbtiles(tmp_path / "r.mbtiles", zooms=(0, 1, 2, 3))`. Keduanya ditaruh di `tests/test_tile_fetch.py` dan diimpor oleh tes UI.
  - Server HTTP lokal dari Task 2 diimpor dari `test_tile_fetch`.

```python
def test_lapisan_mbtiles_tergambar_di_atas_peta_dasar(win, red_mbtiles):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles, opacity=100))
    pump()
    render_ready(view)
    items = [i for i in view.scene().items() if isinstance(i, TileLayerItem)]
    assert len(items) == 1 and items[0].zValue() == TILE_Z
    img = render_ready(view)  # gambar viewport (helper di test_ui_geomap)
    c = QColor(img.pixel(img.width() // 2, img.height() // 3))  # titik tanpa butir jaringan
    assert c.red() > 200 and c.green() < 60


def test_opasitas_meredupkan(win, red_mbtiles):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles, opacity=30))
    pump()
    item = next(i for i in view.scene().items() if isinstance(i, TileLayerItem))
    assert item.opacity() == pytest.approx(0.3)


def test_tanpa_lapisan_tidak_ada_butir_dan_atribusi_bawaan(win):
    view = show_map(win)
    view.set_tile_settings(TileSettings())
    pump()
    assert not any(isinstance(i, TileLayerItem) for i in view.scene().items())
    assert view.overlay_text("attribution") == basemap.ATTRIBUTION


def test_atribusi_lapisan_di_depan_natural_earth(win, red_mbtiles):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles))
    pump()
    assert view.overlay_text("attribution") == "© Uji · " + basemap.ATTRIBUTION
    assert view.overlay_rects()["attribution"].width() > QFontMetricsF(sans(10)).horizontalAdvance(basemap.ATTRIBUTION)


def test_ubin_induk_dipakai_sambil_menunggu(win, tmp_path):
    # MBTiles hanya berisi z=2 merah; maxzoom metadata 3, jadi ubin z=3 diminta dan tidak pernah ada.
    path = make_mbtiles(tmp_path / "p.mbtiles", zooms=(2,), maxzoom=3, color="red")
    view = show_map(win)
    win.state.set_map_view(0.0, 110.0, 3.0)
    view.set_tile_settings(TileSettings(mode="mbtiles", mbtiles=path))
    pump()
    item = next(i for i in view.scene().items() if isinstance(i, TileLayerItem))
    view.tile_fetcher.request(2, 6, 3)  # induk masuk memori (MBTiles: langsung)
    img = render_ready(view)
    c = QColor(img.pixel(img.width() // 2, img.height() // 3))
    assert c.red() > 200 and c.green() < 60  # induk diperbesar menutup area ubin z=3 yang kosong


def test_status_galat_tampil_dan_peta_dasar_tetap(win, tile_server):
    view = show_map(win)
    view.set_tile_settings(TileSettings(mode="xyz", url=tile_server.url + "/rusak/{z}/{x}/{y}.png"))
    wait_until(lambda: view.overlay_text("status") != "", timeout=10)
    assert "Peta dasar bawaan tetap tampil." in view.overlay_text("status")
    assert view._basemap is not None


def test_pengaturan_lapisan_tidak_mengubah_model(win, red_mbtiles):
    n, dirty = len(win.doc.past), win.doc.dirty
    show_map(win).set_tile_settings(TileSettings(mode="mbtiles", mbtiles=red_mbtiles))
    pump()
    assert len(win.doc.past) == n and win.doc.dirty == dirty
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_tiles.py -q -p no:cacheprovider`
Expected: FAIL with `ModuleNotFoundError: nusagrid.ui.tile_layer`

- [ ] **Step 3: Implement `ui/tile_layer.py` and the `geomap.py` changes.**
  - Saat zoom ubin berganti, `TileLayerItem` memanggil `fetcher.cancel_pending()`.
  - `paint` menggambar `QImage` dengan `drawImage(QRectF, img)`; pixmap tidak disimpan per bingkai.
  - Ubin yang diperbesar di atas maxzoom memakai sub-persegi sumber dari ubin maxzoom.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_tiles.py tests/test_ui_geomap.py -q -p no:cacheprovider`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add nusagrid/ui/tile_layer.py nusagrid/ui/geomap.py tests/test_ui_tiles.py
git commit -m "Lapisan ubin di peta: di atas peta dasar, ubin induk sambil menunggu, opasitas, atribusi, dan pesan status"
```

---

### Task 4: Dialog "Lapisan peta", kinerja, dan dokumentasi

**Files:**
- Modify: `nusagrid/ui/tile_settings.py` (tambah dialog)
- Modify: `nusagrid/ui/panes.py` (tombol "Lapisan" di bilah judul peta)
- Modify: `tests/test_perf_pf.py` (tes kinerja dengan lapisan ubin)
- Modify: `README.md` ("Peta jaringan"), `docs/Catatan-Desain.md` (bagian baru "## 17. Peta geografis (proyek 2, tahap 3)")
- Test: `tests/test_ui_tiles.py`

**Interfaces:**
- Consumes: `TileSettings`, `load_tile_settings`, `save_tile_settings`, `cache_path` (Task 2); `GeoView.set_tile_settings` (Task 3); `core.tiles.check_template`; `core.tile_store.open_mbtiles`, `TileCache`.
- Produces:
  - `class TileDialog(QDialog)`:
    - `__init__(settings: TileSettings, cache: Optional[TileCache], parent=None)`;
    - `result_settings() -> TileSettings`;
    - judul "Lapisan peta".
  - Isi dialog:
    - tiga pilihan radio: "Tanpa lapisan", "Server XYZ", "Berkas MBTiles";
    - isian XYZ: "Templat URL", "Kunci API" (mode sandi), "Atribusi", "Zoom maksimum" (0–22);
    - MBTiles: tombol "Pilih berkas…" dan label path;
    - "Opasitas" (penggeser 30–100 %, label angka);
    - "Mode offline (hanya cache)";
    - "Batas cache (MB)" dan tombol "Kosongkan cache", disertai label isi cache "Terpakai <fm(x, 1)> MB".
  - Tombol "Terapkan" dinonaktifkan selama isian tidak sah, dan pesan galatnya tampil di bawah isian:
    - untuk XYZ, pesan dari `check_template`;
    - untuk MBTiles, pesan dari `open_mbtiles`.
  - `MapPane.tiles_btn`: `TextButton("Lapisan", None, "secondary", small=True)` dengan tooltip "Lapisan ubin di bawah jaringan: server XYZ atau berkas MBTiles". Saat diklik:
    1. dialog dibuka;
    2. bila diterima, `save_tile_settings(user_settings(), t)` lalu `view.set_tile_settings(t)`.
  - `MapPane.open_tile_dialog() -> Optional[TileSettings]` dapat diganti saat tes, sama seperti `confirm_fix_all`.

- [ ] **Step 1: Write the failing tests** di `tests/test_ui_tiles.py`:

```python
def test_dialog_menolak_osm_dan_templat_salah(qapp_session):
    d = TileDialog(TileSettings(), None)
    d.mode_xyz.setChecked(True)
    d.url.setText("https://tile.openstreetmap.org/{z}/{x}/{y}.png")
    assert not d.apply_btn.isEnabled() and d.error.text() == OSM_REJECT
    d.url.setText("https://t.example.com/{z}/{x}/{y}.png?k={key}")
    d.key.setText("abc")
    assert d.apply_btn.isEnabled() and d.key.echoMode() == QLineEdit.EchoMode.Password
    t = d.result_settings()
    assert (t.mode, t.url, t.key) == ("xyz", "https://t.example.com/{z}/{x}/{y}.png?k={key}", "abc")


def test_dialog_kosongkan_cache(qapp_session, tmp_path):
    c = TileCache(str(tmp_path / "tiles.sqlite"), 10**8)
    c.put("s", 1, 0, 0, bytes(2_000_000))
    d = TileDialog(TileSettings(mode="xyz", url="https://t.example.com/{z}/{x}/{y}.png"), c)
    assert "1,9" in d.cache_label.text() or "2,0" in d.cache_label.text()
    d.clear_btn.click()
    assert c.total_bytes() == 0 and d.cache_label.text() == "Terpakai 0,0 MB"


def test_tombol_lapisan_menerapkan_dan_menyimpan(win, red_mbtiles, monkeypatch):
    pane = win.map  # MapPane dari jendela utama (main_window.py: self.map)
    t = TileSettings(mode="mbtiles", mbtiles=red_mbtiles, opacity=70)
    monkeypatch.setattr(pane, "open_tile_dialog", lambda: t)
    pane.tiles_btn.click()
    pump()
    assert load_tile_settings(user_settings()) == t
    assert pane.view.tile_fetcher is not None


def test_kunci_api_tidak_masuk_berkas_model(win, tmp_path):
    t = TileSettings(mode="xyz", url="https://t.example.com/{z}/{x}/{y}.png?k={key}", key="KUNCI-RAHASIA-123")
    save_tile_settings(user_settings(), t)
    win.map.view.set_tile_settings(t)
    xlsx, gj = tmp_path / "m.xlsx", tmp_path / "m.geojson"
    excel_io.export_workbook(win.doc.net, str(xlsx), win.doc.year)
    excel_io.export_geojson(win.doc.net, str(gj), win.doc.year)
    for f in (xlsx, gj):
        assert b"KUNCI-RAHASIA-123" not in f.read_bytes()
```

  Di `tests/test_perf_pf.py`, `test_kinerja_lapisan_ubin` (slow) mengukur peta 2.000 GI dengan MBTiles lokal z=0–8 berisi PNG kecil (satu ubin dipakai untuk semua koordinat lewat tabel yang sama). Syarat lulusnya: 20 langkah gulir masing-masing ≤ 50 ms, dan bangun ulang ≤ 300 ms (minimum dari 3), pada tampilan "Sesuaikan" dan Jawa z8.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_tiles.py -q -p no:cacheprovider`
Expected: FAIL with `ImportError: TileDialog`

- [ ] **Step 3: Implement the dialog, the button, the perf test, and the docs.**
  - README "Peta jaringan": cara memasang lapisan XYZ/MBTiles, alasan OSM publik ditolak, letak cache dan mode offline, dan bahwa kunci API hanya disimpan di pengaturan pengguna.
  - Catatan-Desain §17: Keputusan 1–8 dari rencana ini, dan angka kinerja yang terukur.

- [ ] **Step 4: Run the tests to verify they pass**
  - Run: `.venv/Scripts/python.exe -m pytest tests/test_ui_tiles.py -q -p no:cacheprovider`. Expected: PASS.
  - Lalu, dengan laptop tersambung listrik (`powershell -c "(Get-CimInstance Win32_Battery).BatteryStatus"` = 2), run `NUSAGRID_PERF=1 .venv/Scripts/python.exe -m pytest -m slow -q -p no:cacheprovider`. Expected: semua lulus.
  - Terakhir, seluruh tes. Expected: semua lulus.

- [ ] **Step 5: Commit**

```bash
git add nusagrid/ui/tile_settings.py nusagrid/ui/panes.py tests/test_ui_tiles.py tests/test_perf_pf.py README.md docs/Catatan-Desain.md
git commit -m "Dialog Lapisan peta, tes kinerja lapisan ubin, dan dokumentasi tahap 3"
```

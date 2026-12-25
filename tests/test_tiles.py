import os
import time

from nusagrid.core.tiles import OSM_REJECT, check_template, source_id, tile_url, tile_zoom, visible_tiles, tile_rect, layer_zoom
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
    assert c.total_bytes() <= 3150  # set_limit langsung memangkas sampai <= 90 % batas
    assert c.get("s", 5, 2, 0) is None
    assert c.get("s", 5, 4, 0) is not None
    c.clear()
    assert c.total_bytes() == 0


def test_cache_get_memperbarui_urutan_lru(tmp_path):
    c = TileCache(str(tmp_path / "tiles.sqlite"), 7000)
    c.put("s", 5, 0, 0, bytes(3000))  # A
    c.put("s", 5, 1, 0, bytes(3000))  # B
    c.get("s", 5, 0, 0)  # A dipakai, jadi B yang paling lama
    c.put("s", 5, 2, 0, bytes(3000))  # C: melebihi batas
    assert c.get("s", 5, 1, 0) is None and c.get("s", 5, 0, 0) is not None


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


def test_templat_osm_dengan_titik_di_ujung_dan_url_cacat():
    assert check_template("https://tile.openstreetmap.org./{z}/{x}/{y}.png") == OSM_REJECT
    assert check_template("https://[rusak/{z}/{x}/{y}.png") is not None


def test_cache_folder_dibuat_dan_galat_tulis_diabaikan(tmp_path):
    p = str(tmp_path / "belum" / "ada" / "tiles.sqlite")
    c = TileCache(p, 10**7)
    assert c.ok
    c.put("s", 0, 0, 0, b"x")
    c._db.execute("PRAGMA query_only=ON")  # meniru cache yang tidak bisa ditulis
    c.put("s", 1, 0, 0, b"y")
    c.clear()
    c.set_limit(0)
    assert c.get("s", 0, 0, 0) == b"x" and c.get("s", 1, 0, 0) is None
    c.close()
    assert c.get("s", 0, 0, 0) is None and c.total_bytes() == 0


def test_cache_terkunci_tidak_dianggap_rusak(tmp_path):
    import sqlite3
    p = tmp_path / "tiles.sqlite"
    TileCache(str(p), 10**7).close()
    other = sqlite3.connect(p)
    other.execute("BEGIN EXCLUSIVE")
    c = TileCache(str(p), 10**7)
    other.close()
    assert not c.ok and not (tmp_path / "tiles.sqlite.rusak").exists()


def test_mbtiles_tidak_ada_tidak_dibuat(tmp_path):
    p = tmp_path / "tidak-ada.mbtiles"
    assert open_mbtiles(str(p)) == (None, "Berkas ini bukan MBTiles yang sah.")
    assert not p.exists()


def test_cache_tidak_bisa_dibuka_tidak_dipindah(tmp_path):
    p = tmp_path / "tiles.sqlite"
    p.mkdir()  # bukan berkas rusak: jangan diganti nama
    c = TileCache(str(p), 10**7)
    assert not c.ok and p.is_dir() and not (tmp_path / "tiles.sqlite.rusak").exists()


def test_layer_zoom_tidak_menggambar_jauh_di_bawah_minzoom():
    # Di bawah minzoom - 1 lapisan tidak menggambar apa pun: ubin minzoom akan menutup layar dengan ribuan ubin.
    assert layer_zoom(3.0, 6, 10) is None and layer_zoom(4.4, 6, 10) is None
    assert layer_zoom(4.6, 6, 10) == 6 and layer_zoom(5.0, 6, 10) == 6  # minzoom - 1: ubin minzoom tetap tergambar
    assert layer_zoom(7.4, 6, 10) == 7 and layer_zoom(13.0, 6, 10) == 10
    assert layer_zoom(0.0, 0, 19) == 0 and layer_zoom(3.2, 0, 19) == 3  # XYZ (minzoom 0) tidak terpengaruh


def _mbtiles_teks(path, meta=(), data="bukan gambar"):
    """MBTiles kecil dengan satu ubin ``data``; bawaan cacat: tanpa metadata format dan tile_data TEXT, bukan BLOB."""
    import sqlite3
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    db.execute("CREATE TABLE tiles (zoom_level INT, tile_column INT, tile_row INT, tile_data TEXT)")
    db.executemany("INSERT INTO metadata VALUES (?, ?)", list(meta))
    db.execute("INSERT INTO tiles VALUES (3, 4, 2, ?)", (data,))
    db.commit()
    db.close()


def test_mbtiles_data_teks_tanpa_format_memberi_pesan_bukan_galat(tmp_path):
    p = tmp_path / "teks.mbtiles"
    _mbtiles_teks(str(p))
    assert open_mbtiles(str(p)) == (None, "Berkas ini bukan MBTiles yang sah.")
    os.replace(p, tmp_path / "pindah.mbtiles")  # Windows: koneksi tidak dibiarkan terbuka setelah galat


def test_mbtiles_zoom_metadata_dibatasi_dan_ditukar(tmp_path):
    p = str(tmp_path / "a.mbtiles")
    _mbtiles_teks(p, meta=[("format", "png"), ("minzoom", "-3"), ("maxzoom", "40")], data=b"ubin")
    mb, err = open_mbtiles(p)
    assert err is None and (mb.info().minzoom, mb.info().maxzoom) == (0, 22)
    mb.close()
    q = str(tmp_path / "b.mbtiles")
    _mbtiles_teks(q, meta=[("format", "png"), ("minzoom", "9"), ("maxzoom", "4")], data=b"ubin")
    mb, err = open_mbtiles(q)
    assert err is None and (mb.info().minzoom, mb.info().maxzoom) == (4, 9)
    mb.close()


def test_cache_get_tanpa_kunci_tulis(tmp_path):
    """get() di jalur paint tidak menulis: proses lain yang sedang menulis tidak membuatnya menunggu, dan waktu
    pakai dicatat bersama-sama pada put() berikut sehingga urutan LRU tetap benar."""
    import sqlite3
    p = tmp_path / "tiles.sqlite"
    c = TileCache(str(p), 10**7)
    c.put("s", 5, 0, 0, b"a")
    other = sqlite3.connect(p, timeout=0)
    other.execute("BEGIN IMMEDIATE")  # proses lain memegang kunci tulis (RESERVED)
    t = time.perf_counter()
    for _ in range(20):
        assert c.get("s", 5, 0, 0) == b"a"
    assert time.perf_counter() - t < 0.2  # dulu tiap get menunggu kunci tulis sampai 0,5 s
    other.rollback()
    other.close()
    c.close()


def test_cache_sentuhan_tertunda_ditulis_saat_ditutup_dan_bila_menumpuk(tmp_path):
    import sqlite3
    from nusagrid.core import tile_store
    p = tmp_path / "tiles.sqlite"
    c = TileCache(str(p), 10**7)
    c.put("s", 5, 0, 0, b"a")
    c.put("s", 5, 1, 0, b"b")
    used = lambda: dict(sqlite3.connect(p).execute("SELECT x, last_used FROM tiles").fetchall())  # noqa: E731
    before = used()
    time.sleep(0.02)
    c.get("s", 5, 0, 0)
    assert used() == before  # belum ditulis
    c.close()
    after = used()
    assert after[0] > before[0] and after[1] == before[1]
    c = TileCache(str(p), 10**7)
    c._touch_flush = 2  # batas kecil untuk tes (bawaan tile_store.TOUCH_FLUSH)
    assert tile_store.TOUCH_FLUSH == 256
    time.sleep(0.02)
    c.get("s", 5, 1, 0)
    assert used()[1] == after[1]
    c.get("s", 5, 0, 0)  # dua ubin tertunda: ditulis tanpa menunggu put()
    now = used()
    assert now[1] > after[1] and now[0] > after[0]
    c.close()


def test_cache_rusak_jurnal_sisa_ikut_dipindah(tmp_path, monkeypatch):
    import sqlite3
    p = tmp_path / "tiles.sqlite"
    p.write_bytes(b"bukan sqlite" * 100)
    (tmp_path / "tiles.sqlite-journal").write_bytes(b"jurnal sisa" * 100)
    # sqlite sendiri menghapus jurnal yang tidak sah saat membaca; jurnal yang sah tetapi tertinggal (berkas utama
    # rusak sesudah tulisan terputus) bertahan. Pembukaan pertama ditiru gagal tanpa menyentuh jurnal.
    real_open, calls = TileCache._open, []

    def fake_open(path):
        calls.append(path)
        if len(calls) == 1:
            raise sqlite3.DatabaseError("file is not a database")
        return real_open(path)

    monkeypatch.setattr(TileCache, "_open", staticmethod(fake_open))
    c = TileCache(str(p), 10**7)
    assert c.ok
    c.put("s", 0, 0, 0, b"x")
    assert c.get("s", 0, 0, 0) == b"x"
    c.close()
    assert (tmp_path / "tiles.sqlite.rusak-journal").read_bytes() == b"jurnal sisa" * 100
    assert not (tmp_path / "tiles.sqlite-journal").exists()  # tidak diterapkan ke berkas baru

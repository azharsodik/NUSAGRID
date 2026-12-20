# Desain: Tampilan geografis dengan peta dunia

Proyek 2 dari 9 pada peta jalan studi NUSAGRID. Proyek 1 (aliran daya lengkap, tahap 1–4) sudah selesai.

## 1. Maksud dan alasan

NUSAGRID dipakai kampus dan industri di negara mana pun, setara dengan PowerFactory atau ETAP. Pengguna perlu melihat
dan menyunting jaringannya di atas peta nyata: letak gardu induk (GI), jalur saluran yang mengikuti rute sebenarnya,
dan hasil studi di atasnya. Peta harus tetap bisa dipakai tanpa internet.

Peta sekarang (`ui/geomap.py`) hanya garis pantai Kalimantan Barat yang digambar tangan dengan proyeksi linear yang
dikunci ke wilayah itu (`px`/`py`, `map_to_geo`, `geo_to_sld`). Model di luar wilayah itu jatuh di luar peta, saluran
selalu lurus dari GI ke GI, dan tidak ada data rute.

## 2. Sasaran

1. Peta Web Mercator yang bisa digeser dan diperbesar dari tingkat dunia (zoom 1) sampai tingkat jalan (zoom 19),
   untuk lokasi mana pun di dunia.
2. Peta dasar vektor bawaan (Natural Earth, domain publik) yang selalu ada dan sepenuhnya offline.
3. Lapisan ubin opsional yang diatur pengguna: URL XYZ (dengan kunci API sendiri) atau berkas MBTiles lokal, dengan
   cache di disk untuk dipakai offline.
4. Penempatan GI dengan menyeret titiknya di peta; lintang dan bujur semua bus di GI itu terisi otomatis.
5. Rute saluran: titik belok yang bisa ditambah, digeser, dan dihapus di peta; panjang rute dibandingkan dengan
   panjang saluran di data.
6. Impor rute dan lokasi GI dari KML dan GeoJSON; ekspor GeoJSON dan KML berisi GI, rute saluran, dan (bila ada) hasil
   studi.
7. Hasil aliran daya, hubung singkat, dan tak seimbang tetap tampil di peta seperti sekarang.

## 3. Bukan sasaran proyek ini

- Peta ubin vektor (MVT) dan gaya peta yang bisa diatur.
- Pencarian alamat (geocoding) dan rute otomatis mengikuti jalan.
- Jaringan distribusi per tiang dan GIS penuh (atribut aset, kepemilikan lahan).
- Proyeksi selain Web Mercator; sistem koordinat selain WGS84.
- Perubahan pada perhitungan apa pun. Rute tidak mengubah impedansi saluran.

## 4. Anti-sasaran (gagal walau secara teknis jalan)

- Aplikasi bawaan mengambil ubin dari server publik OpenStreetMap (`tile.openstreetmap.org`). Kebijakan pemakaiannya
  tidak mengizinkan produk komersial. URL itu ditolak dengan pesan yang menjelaskan alasannya.
- Peta kosong atau abu-abu ketika tidak ada internet atau kunci API. Peta dasar bawaan selalu tergambar.
- Membuka model lama mengubah sidik model atau angka hasil.
- Menggeser atau memperbesar peta terasa patah-patah pada model 2.000 bus.
- Kunci API pengguna tersimpan di berkas model atau terkirim ke mana pun selain server ubin yang diatur pengguna.

## 5. Batasan

- PySide6 dan pustaka standar Python saja: `QNetworkAccessManager` untuk ubin, `sqlite3` untuk MBTiles,
  `xml.etree` untuk KML. Tidak ada dependensi baru; tidak memakai QtWebEngine atau QtLocation.
- `nusagrid/core` tidak mengimpor Qt jaringan maupun pandapower. Perhitungan geodesi (jarak, proyeksi) ada di modul
  inti murni dan bisa dites tanpa Qt.
- Data Natural Earth dikemas di `nusagrid/assets/` dalam format ringkas. Ukuran total paling besar 15 MB. Skrip
  pembuatnya (dari unduhan Natural Earth asli) disimpan di `tools/` dan tidak dijalankan saat aplikasi berjalan.
- Tes tidak pernah memakai internet. Ubin dites dengan server HTTP lokal di dalam tes dan berkas MBTiles kecil.
- Teks antarmuka berbahasa Indonesia, angka desimal memakai koma (`fmt`), sama seperti sekarang.
- Atribusi sumber peta selalu tampil di pojok kanan bawah peta.

## 6. Pendekatan yang dipertimbangkan

| Pendekatan | Kelebihan | Kekurangan |
|---|---|---|
| A. Peta vektor bawaan saja (Natural Earth) | Offline, bebas lisensi, langsung jalan | Tanpa jalan dan citra; kurang untuk menelusuri rute |
| B. Server ubin yang diatur pengguna saja (XYZ/MBTiles + cache) | Detail sampai jalan dan satelit | Butuh akun atau server; tanpa itu peta kosong |
| **C. Gabungan: A selalu ada, B lapisan opsional** | Jalan di mana saja; industri bisa memasang peta detail sendiri | Dua jalur gambar yang harus selaras |

Pengguna memilih **C** (2026-12-20).

## 7. Peta

### 7.1 Proyeksi dan koordinat adegan

- Web Mercator (EPSG:3857) dengan batas lintang ±85,0511°. Fungsi proyeksi dan kebalikannya ada di modul inti baru
  `core/geo.py`, bersama jarak geodesi (rumus haversine, jari-jari bumi 6.371,0088 km) dan panjang polyline.
- Koordinat adegan Qt memakai piksel dunia Web Mercator pada satu zoom acuan tetap. Pembesaran memakai transform
  tampilan. Titik GI, label, dan chip hasil berukuran tetap di layar (tidak ikut membesar).
- `px`/`py`, `map_to_geo`, dan `geo_to_sld` yang terkunci ke Kalbar diganti. Bus baru yang dibuat di peta ditempatkan
  di diagram satu garis di posisi kosong dekat bus lain di GI yang sama, atau di tepi kanan diagram bila GI-nya baru.

### 7.2 Navigasi

- Geser dengan seret tombol kiri di ruang kosong (alat Pilih) atau tombol tengah; perbesar dengan roda tetikus ke arah
  kursor; tombol "Sesuaikan" memperbesar agar semua GI terlihat.
- Saat model dibuka, peta menyesuaikan ke semua GI berkoordinat. Model tanpa koordinat sama sekali membuka peta dunia
  dengan pesan "Belum ada GI berkoordinat. Pilih alat Bus lalu klik peta, atau isi Lintang dan Bujur di tabel."
- Posisi dan zoom tampilan disimpan per model sebagai data tata letak (tidak mengubah sidik model).

### 7.3 Peta dasar bawaan

- Lapisan: daratan dan laut, garis pantai, batas negara, batas provinsi/negara bagian, danau, sungai utama, dan nama
  kota besar. Detail mengikuti zoom (skala 1:110m pada zoom rendah, 1:10m atau 1:50m pada zoom tinggi). Pilihan
  set data dan skala yang muat dalam 15 MB diserahkan ke pembangun.
- Warna mengikuti tema aplikasi (terang dan gelap), memakai token yang sudah ada.
- Garis lintang-bujur, penunjuk utara, dan skala jarak (dalam km atau m sesuai zoom) tetap ada.

### 7.4 Lapisan ubin (opsional)

- Pengaturan "Lapisan peta" (di menu Tampilan) dengan pilihan:
  1. Tanpa lapisan (bawaan).
  2. Server XYZ: templat URL dengan `{z}`, `{x}`, `{y}` dan opsional `{key}`; kunci API; teks atribusi; zoom maksimum.
  3. Berkas MBTiles: zoom dan atribusi dibaca dari metadata berkas.
- Pengaturan dan kunci API disimpan di pengaturan pengguna (`QSettings`), tidak di berkas model.
- URL dengan host `tile.openstreetmap.org` atau `*.tile.openstreetmap.org` ditolak dengan pesan "Server ubin publik
  OpenStreetMap tidak boleh dipakai aplikasi komersial. Pakai penyedia ubin dengan kunci API atau berkas MBTiles."
- Ubin diunduh tanpa memblokir antarmuka, paling banyak 6 permintaan sekaligus, dengan User-Agent `NUSAGRID/<versi>`.
  Ubin yang gagal tidak dicoba ulang lebih dari 2 kali per sesi; peta dasar bawaan tetap terlihat di bawahnya.
- Cache di disk (folder data pengguna) dengan batas ukuran yang bisa diatur, bawaan 500 MB; yang paling lama tidak
  dipakai dihapus lebih dulu. Mode "Offline" memakai cache saja tanpa permintaan jaringan.
- Lapisan ubin bisa diredupkan (opasitas 30–100 %) agar jaringan tetap terbaca.

## 8. Menyunting di peta

### 8.1 GI

- Titik GI diseret dengan alat Pilih. Lepas tombol mengisi `lat`/`lon` semua bus dengan `site` yang sama, dibulatkan
  6 desimal, dalam satu langkah riwayat.
- Alat Bus yang diklik di peta membuat bus baru berkoordinat titik itu (seperti sekarang, tetapi berlaku di mana saja).
- GI yang busnya punya koordinat berbeda-beda tetap memakai koordinat bus pertama (seperti sekarang); menyeretnya
  menyamakan semua.

### 8.2 Rute saluran

- Elemen Saluran mendapat kolom opsional `route`: daftar titik belok `[lintang, bujur]` di antara GI ujung `a` dan `b`.
  Kosong berarti garis lurus. Kolom ini data tata letak (masuk `LAYOUT_KEYS`), tidak mengubah sidik model, dan tidak
  ditulis bila kosong.
- Saat saluran dipilih, titik beloknya tampil sebagai pegangan. Klik ganda pada garis menambah titik belok di posisi
  itu; seret pegangan memindahkannya; klik kanan pegangan memberi menu "Hapus titik belok". Setiap aksi satu langkah
  riwayat.
- Bila GI ujung pindah, titik belok tidak ikut pindah.
- Saluran ganda (sirkuit berbeda) di antara GI yang sama dan tanpa rute digambar sejajar dengan jarak tetap di layar,
  agar tidak menumpuk.
- Panel properti saluran menampilkan "Panjang rute" (km, dari `core/geo.py`). Bila panjang saluran di data terisi dan
  selisihnya lebih dari 10 %, pemeriksa model memberi temuan baru DG12 (waspada): "Panjang saluran berbeda dari
  panjang rute di peta" dengan kedua angka. Saluran tanpa koordinat di salah satu ujung tidak dinilai. Saluran
  ekuivalen (`eq`) juga tidak dinilai.
- Trafo, trafo tiga belitan, dan saklar bus-bus antar-GI tetap digambar lurus, tanpa rute.

### 8.3 Excel dan CSV

- Lembar baru "Rute" dengan kolom: ID saluran, Urutan, Lintang, Bujur. Satu baris per titik belok. Lembar ini hanya
  ditulis bila ada saluran yang punya rute. Berkas lama terbuka tanpa peringatan baru.
- Baris yang merujuk saluran yang tidak ada atau koordinat di luar rentang diberi peringatan dan dilewati.

## 9. Impor dan ekspor

### 9.1 Impor KML/GeoJSON

- Menu Berkas → "Impor lokasi dan rute (KML/GeoJSON)…".
- Point dicocokkan ke GI lewat nama atau kode GI (tanpa membedakan huruf besar-kecil dan spasi); LineString dicocokkan
  ke saluran lewat ID saluran, atau lewat pasangan nama GI ujung bila ID tidak cocok.
- Sebelum diterapkan, dialog menampilkan ringkasan: berapa GI dan saluran yang cocok, yang tidak cocok (dengan
  daftar), dan yang akan ditimpa. Penerapan adalah satu langkah riwayat.
- Titik awal dan akhir LineString dibuang bila berjarak kurang dari 50 m dari GI ujungnya; sisanya menjadi titik belok.
  LineString yang arahnya terbalik dibalik.
- KML: Placemark dengan Point dan LineString, termasuk di dalam Folder dan MultiGeometry. KMZ didukung bila hanya
  berisi satu `doc.kml`.

### 9.2 Ekspor

- Ekspor GeoJSON yang sudah ada (`excel_io.to_geojson`) memakai rute bila ada.
- Ekspor KML baru dengan isi yang sama: GI sebagai Point, saluran sebagai LineString dengan warna menurut tegangan.
- Bila hasil studi terpilih sah, properti GI dan saluran ditambah hasilnya (tegangan, pembebanan, status).

## 10. Hasil di peta

- Label hasil, warna status, dan penempatan label anti-tumpang tetap seperti sekarang, mengikuti posisi baru.
- Pada zoom rendah (GI saling berdekatan di layar), chip label saluran disembunyikan lebih dulu, lalu label GI; titik
  dan warna status selalu tampil. Ambang persisnya diserahkan ke pembangun, dengan syarat tidak ada label yang saling
  menimpa.
- Label hasil saluran ditempatkan di tengah panjang rute, bukan di tengah garis lurus.

## 11. Kinerja

- Pada model 2.000 bus dengan peta dasar bawaan: geser dan perbesar ≤ 50 ms per bingkai; membangun ulang peta setelah
  suntingan ≤ 300 ms. Diukur dengan tes kinerja seperti tes skematik yang sudah ada.
- Peta dasar bawaan dibagi per petak dan per tingkat detail supaya hanya bagian yang terlihat yang digambar.

## 12. Tes

- `core/geo.py`: proyeksi bolak-balik, jarak haversine terhadap nilai acuan, panjang polyline.
- Peta dasar: berkas aset terbaca, ukuran ≤ 15 MB, tergambar untuk beberapa wilayah dunia.
- Ubin: server HTTP lokal di dalam tes; cache dipakai saat mode Offline; batas ukuran cache; URL OSM publik ditolak;
  MBTiles kecil terbaca.
- Menyunting: seret GI satu langkah riwayat dan undo; tambah, geser, hapus titik belok; DG12 muncul dan hilang.
- Excel: lembar Rute bolak-balik; model lama tanpa lembar Rute terbuka tanpa peringatan; sidik model lama sama.
- KML/GeoJSON: impor dengan pencocokan nama, arah terbalik, titik ujung dibuang, ringkasan; ekspor bolak-balik.
- Contoh model (Kalbar) tetap tergambar di tempat yang sama secara geografis.

## 13. Diserahkan ke pembangun

- Pilihan set data dan skala Natural Earth serta format ringkasnya, dalam batas 15 MB.
- Zoom acuan koordinat adegan dan cara menjaga ukuran tetap item di layar.
- Ambang zoom untuk menyembunyikan label.
- Letak folder cache dan nama kunci `QSettings`.
- Pembagian tahap: disarankan
  (lihat juga §14) (1) proyeksi dan peta dasar bawaan, (2) menyunting GI dan rute plus Excel, (3) lapisan
  ubin dan cache, (4) KML/GeoJSON dan DG12.

## 14. Ketetapan tambahan (hasil tinjauan pembangun; keputusan perancang, perlu dicek pengguna)

1. **Bus yang dibuat di diagram satu garis** tidak lagi diberi koordinat dari `sld_to_geo` (yang juga terkunci ke
   Kalbar dan dihapus). Lintang dan bujurnya kosong sampai ditempatkan di peta atau diisi di tabel.
2. **Bus baru di GI yang sudah ada:** alat Bus yang diklik pada titik GI di peta menambah bus ke GI itu (`site` dan
   koordinat sama), dengan tegangan bawaan yang bisa diubah di panel. Bus itu ditempatkan di diagram satu garis di
   posisi kosong dekat bus lain di GI yang sama. Klik di ruang kosong membuat GI baru seperti biasa.
3. **Posisi dan zoom tampilan peta** disimpan di pengaturan pengguna (`QSettings`), dengan kunci path berkas model.
   Tidak ditulis ke berkas model, tidak menandai model berubah, dan tidak masuk riwayat. Model yang belum disimpan
   memakai "Sesuaikan" saat dibuka.
4. **Impor dengan pasangan GI dan beberapa sirkuit:** bila LineString dicocokkan lewat pasangan GI dan ada beberapa
   saluran di antara pasangan itu, rutenya diberikan ke semua saluran tersebut (satu jalur tower). Ringkasan menyebut
   jumlah sirkuitnya. Saluran yang berbagi rute digambar sejajar dengan jarak tetap di layar di sepanjang rute.
5. **Nama GI untuk pencocokan:** sebuah Point cocok dengan GI bila namanya (dinormalkan: huruf kecil, tanpa spasi
   ganda, tanpa awalan "GI"/"GITET"/"Gardu Induk", tanpa akhiran tegangan seperti "150 kV") sama dengan kode GI,
   nama GI di `SITE`, atau nama salah satu bus di GI itu. Point yang cocok dengan lebih dari satu GI tidak diterapkan
   dan dicantumkan sebagai "ambigu" di ringkasan.
6. **LineString dengan GI ujung tanpa koordinat:** Point diterapkan lebih dulu. Bila setelah itu GI ujung masih tanpa
   koordinat, koordinatnya diisi dari titik ujung LineString yang bersangkutan, dan ringkasan menyebutnya ("koordinat
   GI diisi dari ujung rute").

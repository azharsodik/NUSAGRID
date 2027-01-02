# NUSAGRID: fondasi aplikasi

Fondasi aplikasi desktop NUSAGRID (Network Utility Simulation and Analysis) dengan modul Network yang sudah dapat dipakai: menggambar dan menyunting model jaringan transmisi, memvalidasinya, membandingkan varian tahun, menghitung aliran daya AC, dan bertukar data lewat Excel atau CSV. Dibangun dengan Python dan PySide6 (Qt 6), mengikuti rancangan `NUSAGRID-Desain-Workspace-8-Modul`.

Versi 0.1.0. Jaringan contoh (Kalimantan Barat: 10 bus, 8 saluran, 2 trafo, 24 pembangkit, 7 beban, 5 kapasitor) bersifat ilustrasi dan bukan data resmi. Hasil apa pun wajib direview engineer berwenang sebelum dipakai untuk keputusan.

## Status

| Bagian | Keadaan |
|---|---|
| Modul Network | Selesai pada tingkat fondasi, termasuk aliran daya dan hasilnya per elemen pada skematik, peta, tabel, dan panel properti, serta ekspor hasil ke Excel dan CSV: lihat bagian "Yang sudah ada" |
| Modul Planning, Hybrid, Analysis, Distribution, Isolated, Feasibility, Monitoring | Belum dibangun. Tab di header sudah ada; mengkliknya hanya menampilkan pesan di bilah status |
| Mesin hitung | Aliran daya AC sudah ada (pandapower sebagai mesin utama, per elemen, dengan Newton-Raphson native sebagai cek silang dan cadangan) dan terhubung ke studi Aliran daya pada tab Analisis serta ke label, kolom, dan rincian hasil per elemen. Hubung singkat IEC 60909 (semua bus: 3 fasa, 2 fasa, 1 fasa ke tanah, dengan Ib dan idc, pilihan Standar IEC atau ANSI dan pemeriksaan tugas pemutus; satu titik gangguan, juga 2 fasa ke tanah dan impedansi gangguan) dan aliran daya tiga fasa tak seimbang punya halaman sendiri pada tab Analisis, label hasil pada skematik dan peta, dan ekspor Excel; lihat bagian "Hubung singkat dan aliran daya tak seimbang" di bawah dan `docs/Catatan-Desain.md` bagian 4.8 sampai 4.10, 19, 20, dan 21. Deret waktu (aliran daya per jam: hari, minggu, atau tahun, dengan BESS ber-SOC dan pembatasan PLTS/PLTB) punya halaman sendiri pada tab Analisis; lihat bagian "Deret waktu". Kapasitas tampung (MW PLTS atau beban per bus) juga punya halaman sendiri; lihat bagian "Kapasitas tampung". Aliran daya optimal (OPF: dispatch termurah satu jam atau satu periode dengan BESS dan batas laju) punya halaman sendiri; lihat bagian "OPF". Pengaturan tegangan dan daya reaktif (VVO: tap, kapasitor, tegangan setelan, Q inverter; satu jam atau periode) juga punya halaman sendiri; lihat bagian "VVO". Kontingensi N-1 dan studi lain belum ada |

Hubung singkat semua bus dan gangguan satu titik memakai mesin native (jaringan urutan 0/1/2); pandapower 3.5.6 hanya pembanding Ik" (pulau sampai 300 bus, temuan SC07) dan tidak wajib terpasang. Aliran daya tak seimbang memakai mesin native sendiri: Newton-Raphson pada ketiga jaringan urutan sekaligus, tanpa pandapower. Mesin ini konvergen pada kasus yang gagal di pandapower `runpp_3ph`, dan bila titik operasi memang tidak punya penyelesaian (tegangan fasa runtuh), ia melaporkan seberapa besar ketidakseimbangan yang masih dapat dilayani. pandapower tetap tersedia sebagai mesin pembanding. Data yang dibutuhkan kedua studi (kapasitas pemutus, data urutan nol saluran dan trafo, X"d dan daya pengenal pembangkit, Sk" jaringan luar, pembagian beban per fasa) adalah kolom opsional baru pada templat Excel. Kolom yang kosong diisi nilai tipikal dan setiap pemakaiannya dilaporkan sebagai temuan (SC01, UB03), jadi angka pada model contoh, yang belum punya data itu, bergantung sepenuhnya pada nilai tipikal.

Pengujian ditambah 58 tes untuk kedua mesin baru dan 35 tes untuk tampilannya, sehingga sebelum aliran daya lengkap tahap 1 ada 572 tes otomatis. Sesudah tahap itu, termasuk perbaikan sudut awal geser fasa, pemanasan pandapower, dan model urutan nol tak seimbang, jumlahnya 676 tes (dijalankan di Windows dengan Python 3.13 dan pandapower 3.5.6: 675 lolos, 1 uji waktu dilewati kecuali `NUSAGRID_PERF=1`). Tes mesin hitung tanpa pandapower: 326 lolos dan 65 dilewati (tes yang memerlukan pandapower), tanpa kegagalan. Sesudah pemeriksa model cerdas (detektor DG01 sampai DG11, pustaka konduktor, panel Temuan, dan diagnosis tidak konvergen) jumlahnya 763 tes (Windows, Python 3.13, pandapower 3.5.6, PySide6; dijalankan per bagian: 177 + 51 + 533 lolos dan 2 dilewati, uji waktu `tests/test_diagnose.py` dengan `NUSAGRID_PERF=1` lolos semua). Tanpa pandapower: 450 tes non-UI lolos dan 66 dilewati, ditambah 24 tes `test_ui_powerflow.py` lolos, tanpa kegagalan. Sesudah perbaikan tinjauan akhir pemeriksa model (tes acak berbenih untuk "Perbaiki semua", feeder distribusi 300 bus, elemen rencana) jumlahnya 778 tes: 178 + 51 + 546 lolos dan 3 dilewati; dengan `NUSAGRID_PERF=1` uji waktu dan uji acak lengkap lolos. Tanpa pandapower: 463 tes non-UI lolos dan 67 dilewati, ditambah 24 tes `test_ui_powerflow.py` lolos. Angka lingkungan uji berikut berasal dari versi sebelumnya dan belum diulang. Sebelumnya: 479 tes otomatis, dijalankan tanpa layar (offscreen) di Linux dengan Python 3.13, PySide6 6.12.1, openpyxl 3.1.5, numpy 2.4.6, scipy 1.18.1, dan pandapower 3.5.6 (opsional). Inti dan mesin hitung (286 tes, tanpa antarmuka) juga dijalankan tanpa PySide6 dan tanpa pandapower pada Python 3.12 dengan numpy 1.26.4 dan scipy 1.11.4 (batas bawah) serta pada Python 3.11 dengan numpy 2.4.6 dan scipy 1.17.1: 277 lolos dan 9 pembanding silang pandapower dilewati. Python 3.10 belum dicoba. Aplikasi belum pernah dijalankan di Windows. Tampilan dicocokkan dengan pratinjau rancangan lewat render offscreen, bukan dengan layar sungguhan.

## Menjalankan di Windows

Kebutuhan: Python 3.10 sampai 3.14 (persyaratan PySide6 6.12) dari python.org, dengan opsi "py launcher" aktif. `requirements.txt` memasang PySide6, openpyxl, numpy, dan scipy.

```bat
cd /d "E:\Azhar\Nusa Grid Project 1.0\NUSAGRID-App-Fondasi"
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python run_nusagrid.py
```

Langkah kedua dan ketiga cukup dijalankan sekali. Menjalankan lewat `.venv\Scripts\python` secara langsung tidak memerlukan pengaktifan lingkungan dan tidak terpengaruh kebijakan eksekusi PowerShell. Cara lain yang setara: `python -m nusagrid`.

Di Visual Studio: buka folder ini (File, Open, Folder), pilih interpreter `.venv` pada jendela Python Environments, lalu jadikan `run_nusagrid.py` sebagai berkas awal.

Menjalankan tes:

```bat
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest tests -q
.venv\Scripts\python -m pyflakes nusagrid tests tools run_nusagrid.py
```

pandapower 3.5.6 kini terpasang lewat `requirements.txt` dan menjadi mesin utama aliran daya. Tanpa pandapower, aliran daya berjalan dengan mesin native. Tes yang memerlukannya (pembanding silang aliran daya, 20 tes hubung singkat, dan 8 tes pembanding aliran daya tak seimbang) dilewati bila pandapower tidak terpasang; mesin tak seimbang native tetap teruji tanpa pandapower. Bagian yang tidak memerlukan Qt dapat dijalankan tanpa PySide6 dengan `python -m pytest tests -q --ignore=tests/test_ui.py --ignore=tests/test_ui_powerflow.py --ignore=tests/test_ui_overlay.py --ignore=tests/test_ui_result_export.py --ignore=tests/test_ui_studies.py`.

Alat pengembang, dijalankan dari folder proyek (keterangan lengkap ada di kepala tiap berkas): `python tools/mutation_overlay.py` (169 mutasi pada logika hasil per elemen dan ekspornya, dijalankan pada salinan sementara; `--list` mendaftar mutasi), `python tools/probe_label_overlap.py` (tabrakan label hasil tanpa toleransi pada tiga varian), dan `python tools/measure_large_model.py 15` (waktu hitung dan gambar pada model sintetis 225 bus).

## Yang sudah ada (modul Network)

- Satu model, tiga tampilan: Skematik (diagram satu garis), Geografik (peta dunia Web Mercator di atas peta dasar Natural Earth bawaan, tanpa ubin peta daring; lihat bagian "Peta jaringan"), dan Tabel data (satu tabel per jenis elemen).
- Alat gambar dengan pintasan: Pilih `V`, Bus `B`, Saluran `L`, Trafo `T`, Trafo 3 belitan `R`, Pembangkit `G`, Beban `D`, BESS `E`, Shunt `K`, Saklar `S`. Bus dapat digeser; zoom 50 sampai 200 persen.
- Panel properti dengan penyuntingan langsung, tombol pilihan (tegangan, konduktor, tipe bus, jenis pembangkit), daftar elemen terhubung, dan, sesudah aliran daya dihitung, bagian Hasil aliran daya untuk elemen yang dipilih. Sel tabel juga dapat disunting langsung.
- Varian tahun: 2026 Eksisting, 2030 RUPTL, 2035 RUPTL. Varian menyaring elemen menurut COD dan tahun pensiun; elemen yang belum beroperasi digambar putus-putus. Beban dikalikan faktor pertumbuhan varian (nilai ilustrasi: 1,000; 1,225; 1,578).
- Validasi V01 sampai V12: bus tidak terhubung, impedansi atau kapasitas kosong, tegangan tidak sesuai, panjang atau rating kosong, nama bus ganda, pembangkit beroperasi sebelum bus atau pensiun sebelum COD, faktor daya di bawah 0,85, pulau jaringan (terpisah, tanpa pembangkit, tanpa slack), dan elemen berstatus rencana. Sembilan jenis perbaikan cepat tersedia: hapus bus, tambah akhiran nama, isi impedansi atau rating dari konduktor, ganti saluran dengan trafo, samakan tegangan saluran dengan bus, samakan COD dengan bus, setel faktor daya 0,90, dan jadikan sebuah bus slack.
- Aliran daya AC (Newton-Raphson) pada tab Analisis di panel kanan, dan hasilnya per elemen: tegangan tiap bus serta aliran dan pembebanan tiap saluran dan trafo pada skematik dan peta (lapisan "Hasil"), ditambah kolom hasil pada tabel data dan rincian elemen terpilih pada panel properti; hasil dapat diekspor ke Excel atau CSV. Lihat tiga bagian berikut.
- Hubung singkat IEC 60909 dan aliran daya tiga fasa tak seimbang pada tab yang sama, dengan label hasil pada kanvas dan ekspor Excel. Lihat bagian "Hubung singkat dan aliran daya tak seimbang".
- Riwayat perubahan 40 langkah dengan urungkan dan ulangi.
- Tema terang dan gelap.
- Pohon model dengan pencarian di panel kiri.

Pintasan lain: `Ctrl+Z` urungkan, `Ctrl+Y` atau `Ctrl+Shift+Z` ulangi, `Ctrl+S` simpan, `F5` hitung studi yang dipilih pada tab Analisis (aliran daya, hubung singkat, atau tak seimbang), `Delete` atau `Backspace` hapus elemen terpilih, `Esc` tutup popup, batalkan alat, lalu lepas pilihan. Pintasan huruf tidak aktif ketika kursor berada di kolom isian.

### Peta jaringan

Tampilan Geografik menggambar GI pada lintang dan bujurnya di atas peta dunia berproyeksi Web Mercator (EPSG:3857, lintang dibatasi ±85,0511°), dari zoom 1 (seluruh dunia) sampai 19. Model di belahan bumi mana pun tergambar di tempatnya; peta tidak lagi terkunci ke Kalimantan Barat.

- **Navigasi.** Seret tombol kiri di ruang kosong (alat Pilih) atau seret tombol tengah untuk menggeser. Roda tetikus memperbesar atau memperkecil setengah tingkat per takik ke arah kursor. Tombol perbesar dan perkecil di bilah judul peta mengubah zoom satu tingkat, dan "Sesuaikan" memaskan semua GI berkoordinat (tepi 48 px, paling dekat zoom 14; satu GI saja: zoom 10 di titik itu). Zoom peta terpisah dari zoom diagram (50 sampai 200 persen).
- **Model tanpa koordinat.** Peta dunia terbuka dengan pesan "Belum ada GI berkoordinat. Pilih alat Bus lalu klik peta, atau isi Lintang dan Bujur di tabel."
- **Peta dasar bawaan.** Daratan, danau, sungai, batas negara, batas provinsi, dan nama kota dari Natural Earth (domain publik), dikemas dalam `nusagrid/assets/basemap/ne.json.gz` (sekitar 4 MB) dan selalu tersedia tanpa internet. Detailnya mengikuti zoom: skala 1:110m di bawah zoom 4, 1:50m sampai zoom 6, lalu 1:10m. Warnanya mengikuti tema terang atau gelap. Garis lintang-bujur, penunjuk utara, skala jarak, dan atribusi "Natural Earth" di pojok kanan bawah selalu tampil. Peta dasar dimuat dan digambar di utas latar; jaringan tampil lebih dulu dan peta dasar menyusul. Bila asetnya gagal dimuat, peta menampilkan pesan "Peta dasar tidak dapat dimuat. Jaringan tetap tampil tanpa peta dasar." Lisensi dan pengolahan data ada di `nusagrid/assets/basemap/LICENSE.txt`.
- **Label menurut zoom.** Titik GI, label, dan chip hasil berukuran tetap di layar. Saluran yang panjangnya di layar kurang dari 60 px digambar tanpa label (label kode maupun label hasil). Label GI, bersama label hasilnya, disembunyikan bila GI itu kurang dari 24 px dari GI lain yang sudah berlabel atau labelnya akan menimpa label GI lain; GI beralarm, lalu waspada, lalu yang bertegangan tertinggi didahulukan. Titik dan warna status selalu tampil.
- **Tampilan tersimpan per berkas.** Pusat dan zoom peta disimpan di pengaturan pengguna (`QSettings`, kunci `mapView/<12 huruf awal sha1 path berkas>`), bukan di berkas model, jadi menggeser peta tidak mengubah model dan tidak masuk riwayat. Kuncinya berkas tempat model terakhir disimpan atau diimpor. Tampilan disimpan saat model ditutup, saat model lain dibuka, dan saat aplikasi keluar, lalu dipulihkan saat berkas itu dibuka lagi. Model tanpa berkas (model contoh, gabungan beberapa CSV) dan berkas yang belum pernah dilihat memakai "Sesuaikan".
- **Bus baru.** Alat Bus di peta membuat bus pada lintang dan bujur titik klik, dan menempatkannya di diagram satu garis di tepi kanan (x = x terbesar + 160, y = y bus terakhir). Bus yang dibuat di diagram satu garis kini tanpa koordinat (dulu diberi koordinat yang dihitung dari letaknya di diagram, terkunci ke Kalimantan Barat): bus itu tidak tampil di peta sampai Lintang dan Bujurnya diisi di tabel data.
- **Bus ke GI yang ada.** Alat Bus yang diklik pada titik atau label GI menambah bus 150 kV ke GI itu: koordinat dan GI-nya sama, dan di diagram satu garis bus diletakkan di bawah bus terbawah GI itu, turun per 80 px sampai tidak bertumpuk. Bus baru terpilih.
- **Menyeret GI.** Dengan alat Pilih, seret titik GI untuk memindahkannya; semua bus GI itu mendapat lintang dan bujur baru (dibulatkan 6 desimal), juga bus yang tadinya tanpa koordinat. Selama menyeret, titik bayangan dan garis putus-putus ke tetangganya mengikuti kursor; peta baru berubah saat tombol dilepas, sebagai satu langkah riwayat. Klik biasa (bergeser kurang dari 5 px) hanya memilih GI. `Esc`, melepas di luar peta, atau melepas di tempat asal membatalkan tanpa langkah riwayat.
- **Rute saluran.** Saluran dapat berbelok lewat titik belok. Pilih saluran: tiap titik beloknya tampil sebagai pegangan persegi. Klik ganda pada garis saluran (atau pada label kodenya) menyisipkan titik belok di posisi kursor, pada ruas terdekat. Seret pegangan untuk memindahkan titik belok (`Esc` membatalkan), dan klik kanan padanya lalu "Hapus titik belok" untuk menghapusnya. Setiap aksi satu langkah riwayat. Menggeser GI tidak memindahkan titik belok. Rute hanya data tata letak: tidak mengubah panjang saluran, hasil hitung, maupun sidik model.
- **Sirkuit sejajar.** Saluran di antara pasangan GI yang sama dengan rute yang sama (arah a–b atau b–a) digambar berdampingan berjarak 5 px di layar, masing-masing dapat diklik dan berlabel sendiri. Pegangan titik belok tetap di rute bersamanya.
- **Panel saluran.** Baris "Panjang rute" (saluran berute) atau "Jarak lurus GI" (tanpa titik belok) dalam km; "–" bila salah satu ujung tanpa koordinat.
- **Lembar Rute.** Titik belok disimpan di lembar Excel "Rute" (CSV: `<nama>_Rute.csv`) berkolom ID saluran, Urutan, Lintang, Bujur, satu baris per titik. Lembar itu hanya ditulis bila ada saluran berute, jadi berkas lama tidak berubah. Saat impor, baris yang salah (ID saluran tidak ada, nilai di luar rentang, kolom kosong) dilewati dengan peringatan, dan titik diurutkan menurut Urutan. Ekspor GeoJSON mengikuti rute.
- **DG12.** Pemeriksa model menandai saluran berute yang panjangnya berselisih lebih dari 10 persen dari panjang rute di peta, dengan perbaikan "Ubah panjang saluran menjadi panjang rute" (keyakinan sedang, jadi tidak ikut "Perbaiki semua yang berkeyakinan tinggi"). Saluran tanpa titik belok tetap diperiksa DG07 terhadap jarak garis lurus.
- **Lapisan ubin.** Tombol "Lapisan" di bilah judul peta membuka dialog "Lapisan peta". Lapisan ubin milik pengguna digambar di atas peta dasar bawaan dan di bawah jaringan; peta dasar tetap tergambar di bawahnya, jadi tanpa internet atau tanpa kunci peta tidak pernah kosong. Pilihannya:
  - **Server XYZ.** Isi "Templat URL" dengan `{z}`, `{x}`, dan `{y}`, dan `{key}` bila penyedianya memakai kunci API, misalnya `https://ubin.penyedia.contoh/{z}/{x}/{y}.png?key={key}`. Isi "Kunci API", "Atribusi" (tampil di pojok kanan bawah di depan atribusi Natural Earth), dan "Zoom maksimum" (0–22; di atasnya ubin zoom maksimum diperbesar). Templat tanpa `{z}`/`{x}`/`{y}`, berskema selain `http`/`https`, atau tanpa nama server ditolak dengan pesan yang menyebut apa yang kurang, dan "Terapkan" nonaktif selama templatnya salah.
  - **Berkas MBTiles.** "Pilih berkas…" lalu pilih MBTiles raster (png atau jpg). MBTiles vektor (pbf) ditolak: "Berkas MBTiles berisi ubin vektor (pbf) yang belum didukung. Pakai MBTiles raster (png atau jpg)." Atribusi dan rentang zoom dibaca dari metadata berkas.
  - **Opasitas** 30–100 persen (bawaan 100).
  - Selama ubin belum tiba, ubin induk yang sudah ada di memori diperbesar sebagai pengganti. Bila 6 permintaan berturut-turut gagal, di tengah atas peta tampil "Ubin tidak dapat dimuat (<alasan>). Peta dasar bawaan tetap tampil."; satu ubin yang berhasil menghapus pesan itu dan memulai hitungan dari awal. Bila lapisan sama sekali tidak dapat dipasang (misalnya pengaturan tersimpan yang rusak), peta tampil tanpa lapisan dengan pesan "Lapisan ubin tidak dapat dipasang. Peta dasar bawaan tetap tampil."
- **OSM publik ditolak.** Server ubin publik OpenStreetMap (`tile.openstreetmap.org` dan subdomainnya) tidak boleh dipakai aplikasi komersial menurut kebijakan pemakaian ubinnya, jadi templat dengan host itu ditolak: "Server ubin publik OpenStreetMap tidak boleh dipakai aplikasi komersial. Pakai penyedia ubin dengan kunci API atau berkas MBTiles."
- **Cache dan mode offline.** Ubin XYZ yang sudah diunduh disimpan di satu berkas sqlite, `tiles.sqlite` di folder cache pengguna (di Windows `%LOCALAPPDATA%\NUSAGRID\NUSAGRID\cache\tiles.sqlite`; variabel lingkungan `NUSAGRID_TILE_CACHE` menggantinya dengan path berkas lain). Cache dipisah per templat URL, jadi ubin penyedia lama tidak tampil untuk penyedia baru. Bila melebihi "Batas cache (MB)" (bawaan 500, 50–5.000), ubin yang paling lama tidak dipakai dibuang sampai isinya paling banyak 90 persen batas. Dialog menampilkan isi cache ("Terpakai … MB") dan tombol "Kosongkan cache". "Mode offline (hanya cache)" tidak mengunduh apa pun dan hanya menggambar ubin dari cache. MBTiles sudah lokal dan tidak memakai cache. Unduhan berjalan di latar, paling banyak 6 sekaligus, dengan User-Agent `NUSAGRID/<versi>`; ubin yang gagal dicoba paling banyak 2 kali lagi. Ubin yang baru terlihat diunduh lebih dulu, dan ubin yang sudah dilewati geseran panjang dibuang dari antrean (paling banyak 256 menunggu), jadi tidak menghabiskan kuota API.
- **Kunci API.** Pengaturan lapisan, termasuk kunci API, hanya disimpan di pengaturan pengguna (`QSettings`, grup `tiles`), tidak di berkas model. Kunci hanya dikirim ke server ubin yang diatur dan tidak pernah masuk berkas model, ekspor, cache, pesan galat, atau log; di layar hanya tampil sebagai titik-titik di isian "Kunci API". Mengganti lapisan tidak mengubah model dan tidak masuk riwayat.
- **Kinerja.** Pada model 2.000 GI yang tersebar di Indonesia, setiap bingkai geser, roda, dan seret GI di bawah 50 ms dan bangun ulang peta di bawah 300 ms, juga dengan 3 titik belok per saluran dan dengan lapisan ubin aktif dari MBTiles atau cache XYZ (`NUSAGRID_PERF=1 pytest tests/test_perf_pf.py -k "peta or rute or lapisan"`). Lapisan ubin membaca dan mendekode paling lama 15 ms per bingkai; ubin sisanya menyusul pada bingkai berikut. Pada peta yang dimaksimalkan (viewport 1600 × 900) bingkai peta 2.000 GI bisa melewati 50 ms, dengan atau tanpa lapisan.

- **Impor lokasi dan rute.** Menu Impor, baris "Lokasi dan rute (KML/GeoJSON)", membaca berkas `.kml`, `.kmz`, `.geojson`, atau `.json` (misalnya dari Google Earth, QGIS, atau ekspor GeoJSON/KML NUSAGRID sendiri) lalu mengisi koordinat GI dan rute saluran **model yang sedang terbuka**; model tidak diganti. Placemark Point dan LineString dibaca, juga yang ada di dalam Folder dan MultiGeometry; Polygon dan geometri lain dilewati dan disebut di peringatan. Koordinat ketinggian diabaikan, dan koordinat di luar lintang ±90 atau bujur ±180 dilewati sebagai "koordinat tidak sah". Sebelum apa pun berubah, dialog ringkasan menampilkan jumlah GI dan rute yang cocok, berapa yang akan ditimpa, dan daftar yang tidak cocok, ambigu, atau ganda (paling banyak 20 nama per baris, lalu "dan N lainnya"; ringkasan panjang dapat digulir). "Terapkan" menerapkan semuanya sebagai satu langkah riwayat (`Ctrl+Z` mengembalikan semuanya); bila berkas tidak mengubah apa pun, tampil "Tidak ada perubahan: lokasi dan rute di berkas sudah sama dengan model."
  - **Pencocokan GI (Point).** Nama fitur dinormalkan: huruf kecil, spasi ganda diringkas, awalan "GI", "GITET", atau "Gardu Induk" (juga "GI.") dibuang, dan tegangan di depan atau di belakang nama diabaikan ("150 kV", "500kV", "150/20 kV", "(150 kV)"). Nama yang hanya berisi tegangan tidak dikosongkan. Hasilnya dibandingkan dengan kode GI, nama GI, nama dan kode setiap bus di GI itu, jadi "GI Pontianak 150 kV", "GI 150 kV Pontianak", "PONTIANAK (150 kV)", "Pontianak", dan "PNK" cocok ke GI yang sama. Nama yang cocok ke lebih dari satu GI dinyatakan ambigu dan tidak diterapkan.
  - **Pencocokan saluran (LineString).** Pertama lewat ID saluran (nama fitur, atau properti `kode`/`id`; huruf besar-kecil tidak dibedakan). Bila tidak cocok, lewat pasangan GI ujung: properti `dari`/`ke` atau `from`/`to`, atau nama fitur yang dipisah " - ", " – ", " — ", " ke ", atau " to " (berspasi, jadi nama bertanda hubung tidak terpotong), misalnya "Pontianak - Singkawang" atau "SUTT 150 kV Pontianak - Singkawang" (awalan SUTT, SUTET, SKTT, SKTM dibuang). Pasangan GI dengan beberapa sirkuit memberi rute yang sama ke semua saluran itu. Titik awal dan akhir yang kurang dari 50 m dari GI ujungnya dibuang, sisanya menjadi titik belok, dan garis yang arahnya terbalik dibalik. Bila kedua GI ujung belum berkoordinat, arah garis diambil dari urutan pasangan GI (nama fitur atau `dari`/`ke`); tanpa urutan itu garis dianggap dari ujung pertama saluran. GI ujung yang belum berkoordinat diisi dari ujung garis ("koordinat GI diisi dari ujung rute"); Point diterapkan lebih dulu.
  - **Yang ditimpa.** GI yang sudah berkoordinat dan mendapat koordinat lain (selisih lebih dari 1 m), serta saluran berute yang mendapat rute lain. Koordinat dan rute yang sama tidak dihitung, jadi mengimpor ulang berkas ekspor sendiri tidak mengubah apa pun. Dua Point berbeda untuk GI yang sama, atau dua garis berbeda untuk saluran yang sama, dinyatakan ganda dan tidak diterapkan; garis yang persis sama diterapkan sekali.
  - **Berkas yang ditolak** dengan pesan, tanpa mengubah model: lebih dari 50 MB (KMZ: KML-nya setelah diekstrak; ukuran yang dinyatakan arsip tidak dipercaya), KMZ yang memakai kompresi selain Deflate atau tanpa kompresi, KML yang memuat deklarasi DOCTYPE (perlindungan serangan entitas XML), KMZ yang tidak berisi tepat satu berkas `.kml` (berkas bayangan macOS `__MACOSX/` dan `._*` diabaikan), serta JSON rusak atau JSON yang bukan GeoJSON.
- **Ekspor KML dan GeoJSON.** Menu Ekspor, baris "KML (Google Earth)" dan "GeoJSON (GIS)", menulis titik GI dan saluran (mengikuti rutenya). KML berisi folder "Gardu induk" (nama GI, dengan kode, bus, tegangan, dan status) dan "Saluran" (ID saluran, dengan kode, dari, ke, tegangan, panjang, dan status). Warna garis KML mengikuti kelas tegangan seperti di peta (warna tema terang), lebar 3. Bila studi terpilih pada tab Analisis (aliran daya, hubung singkat, atau tak seimbang) punya hasil yang sah, setiap GI dan saluran yang beroperasi mendapat properti `hasil` (label yang sama dengan di peta, mis. "40 MW · 55 %") dan `status_hasil` (`ok`, `caution`, atau `alarm`); bila hasil belum ada atau usang, kedua properti itu tidak ditulis. Berkas ekspor dapat diimpor kembali lewat "Lokasi dan rute (KML/GeoJSON)".

Batasan peta:

- Impor lokasi dan rute hanya mengisi koordinat GI dan titik belok; GI atau saluran baru tidak dibuat dari berkas, dan fitur yang tidak cocok hanya dicantumkan di ringkasan. Belum ada cara memasangkan fitur secara manual.
- Lapisan ubin hanya raster (XYZ atau MBTiles png/jpg); ubin vektor belum didukung.
- Model yang melintasi garis tanggal 180° belum didukung: "Sesuaikan" memaskannya sebagai rentang hampir selebar dunia, bukan melintasi garis itu.
- Bus yang berbagi satu GI digambar sebagai satu titik pada koordinat bus pertamanya yang berkoordinat. Menyeret GI menyamakan koordinat semua busnya.
- Titik belok hanya dapat disunting di peta (atau di lembar Rute), tidak di panel properti maupun tabel data.

### Aliran daya

Tab Analisis (di antara Validasi dan Riwayat) memuat tiga studi yang dipilih dengan tombol di puncaknya: Aliran daya, Hubung singkat, dan Tak seimbang. Studi Aliran daya menghitung aliran daya AC untuk varian tahun yang aktif. Pilih tingkat beban (100, 80, atau 60 persen dari beban puncak varian), lalu tekan "Hitung aliran daya" atau `F5`. Hasil dihitung atas permintaan, tidak otomatis. Bila model, varian, atau tingkat beban berubah sesudahnya, hasil ditandai usang (tetap terlihat) sampai dihitung ulang; urungkan yang mengembalikan model ke keadaan semula juga memulihkan status segar.

Isi tab:

- Spanduk keadaan bila hasil usang, sebagian, atau tidak dijalankan karena data belum lengkap.
- Empat kartu: rugi sistem, tegangan minimum, pembebanan maksimum, dan jumlah pelanggaran. Batas bawaan: tegangan waspada di luar 0,95 sampai 1,05 pu dan galat di luar 0,90 sampai 1,10 pu; pembebanan waspada pada 80 persen dan galat pada 100 persen rating.
- Neraca daya (beban, pembangkitan, rugi; aktif dan reaktif) dan, bila perlu, daftar pulau jaringan. Pulau yang terpisah dihitung sendiri-sendiri. Pulau tanpa bus slack atau tanpa pembangkit tidak dihitung dan bebannya dilaporkan sebagai tidak terlayani.
- Temuan perhitungan dengan kode PF01 sampai PF13, terparah lebih dulu. Klik temuan untuk membuka elemennya; beberapa temuan menawarkan perbaikan satu klik yang dapat diurungkan. Arti tiap kode ada di `docs/Catatan-Desain.md`, bagian 4.4.
- Dasar perhitungan dan asumsi: mesin dan versinya, metode, toleransi, basis daya, varian dan tingkat beban, waktu, sidik model, dan daftar asumsi, supaya setiap hasil dapat ditelusuri dan diulang.

Asumsi pemodelan yang paling berpengaruh pada angka: beban berdaya konstan; pembangkit dibagi pro rata terhadap kapasitas tersedia (kapasitas dikali faktor ketersediaan jenis, nilai ilustrasi) kecuali `p` terjadwal diisi, dan bus slack menyerap rugi-rugi serta selisih; tegangan bus slack dan PV mengikuti setpoint pembangkit (bawaan 1,01 pu); batas daya reaktif pembangkit diberlakukan. Nilai yang dikosongkan diganti nilai tipikal yang dicatat sebagai asumsi (temuan PF18). Daftar lengkapnya ada di `docs/Catatan-Desain.md`, bagian 4.2.

Aliran daya lengkap tahap 1 (berubah sejak v0.1):

- kV bus, saluran, dan trafo kini desimal (misalnya 0,4; 13,8; 34,5; 150), dan tampilan tidak membulatkannya. Frekuensi 50 atau 60 Hz diisi pada lembar Info atau dengan kapsul pada ringkasan model; model berfrekuensi 50 Hz tidak menulis kolomnya.
- Kapasitansi saluran (C) dipakai bila terisi: pengisian saluran masuk ke model pi. Sebelumnya diabaikan.
- Trafo: R dihitung dari Vkr; bila kosong dipakai nilai tipikal 0,3 % (sebelumnya R = 0). Magnetisasi (Pfe, i0), tap tetap (sisi, posisi, langkah, netral), rating belitan `kv_hv` dan `kv_lv`, serta pergeseran fase kini dipakai. Rasio sebelumnya selalu nominal; kini mengikuti tap dan rating. Tap kosong berarti netral.
- Pembangkit: `p` terjadwal, setpoint tegangan, serta Q min dan Q maks dipakai. Batas Q kosong diganti nilai tipikal: mesin sinkron Qmax = Sn x sin(acos 0,85) dan Qmin = -0,3 x Sn; inverter (surya, angin, BESS) +-0,33 x Sn; impor tanpa batas. Batas Q sebelumnya tidak diberlakukan; kini diberlakukan bawaan, dan dapat dimatikan dengan kapsul "Batas Q" pada halaman hasil.
- pandapower kini mesin utama (`engine/pp_pf.py`, dibangun per elemen). Mesin native tetap berjalan sebagai cek silang (lulus bila selisih tegangan <= 1e-6 pu dan selisih sudut <= 1e-4 derajat) dan sebagai cadangan bila pandapower tidak terpasang; batas Q juga diberlakukan mesin native (bus PV dialihkan ke PQ dan kembali); mesin native juga menjalankan OLTC dan kendali shunt; slack terdistribusi hanya dijalankan pandapower (PF16).
- Halaman hasil memuat tabel Pembangkit, kolom tap pada tabel trafo, dan baris "Cek silang" pada dasar perhitungan. Ekspor memuat kolom yang sama.
- Temuan baru PF14 sampai PF20 (tahap 1), lalu PF21 sampai PF23 (tahap 3); PF17 kini berarti kontrol mentok di batas. Lihat `docs/Catatan-Desain.md`, bagian 4.4, dan temuan kontrol pada bagian "Kontrol aliran daya".
- Model contoh bertambah tiga kapasitor ilustrasi: K-03 di GI Sanggau 120 Mvar (COD 2020), K-04 di GI Ketapang 2 40 Mvar (COD 2030), dan K-05 di GI Putussibau 80 Mvar (COD 2032). Tanpanya model contoh tak layak (tidak konvergen) begitu batas Q diberlakukan. Angka model contoh berubah karena R trafo tipikal dan batas Q (bagian 4.6 pada catatan desain).

### Kontrol aliran daya

Aliran daya dapat menjalankan kontrol otomatis: tap OLTC dan kendali tingkat shunt bertingkat (kedua mesin), serta slack terdistribusi (hanya pandapower). Beban ZIP selalu dihitung pada aliran daya seimbang (mesin apa pun). Model tanpa kolom baru menghasilkan sidik model dan angka yang sama dengan sebelumnya. Rincian dan alasannya ada di `docs/Catatan-Desain.md`, bagian 13.

Opsi (`PowerFlowOptions`, tercatat di `res.meta["options"]`) dan chip pada baris "Kontrol" di halaman Aliran daya:

| Chip | Opsi | Bawaan | Arti |
|---|---|---|---|
| Batas Q | `enforce_q_limits` | aktif | Batas daya reaktif pembangkit diberlakukan |
| OLTC | `tap_control` | aktif | Tap trafo berdata OLTC diatur supaya tegangan bus kendali berada di dalam pita |
| Shunt | `shunt_control` | aktif | Tingkat aktif shunt terkendali diatur supaya tegangan bus shunt berada di dalam pita |
| Slack terdistribusi | `distributed_slack` | mati | Selisih daya pulau dibagi ke pembangkit pengatur tegangan menurut bobot slack. P bus slack juga mengikuti bobotnya: bila hanya pembangkit PV yang berbobot, pembangkit di bus slack turun ke sekitar 0 MW dan bus slack tinggal menjadi acuan sudut |

Mengubah chip menandai hasil usang; hitungan tidak berjalan otomatis (tekan "Hitung aliran daya" atau `F5`). Pilihan chip tidak disimpan ke berkas model.

Kolom baru (semua opsional; kosong berarti perilaku lama):

| Lembar | Kolom | Arti |
|---|---|---|
| Trafo | OLTC, Bus kendali, Pita bawah (pu), Pita atas (pu) | Tap otomatis. Bus kendali harus salah satu ujung trafo; kosong berarti sisi tegangan rendah. Pita paling sedikit dua langkah tap. Tap min, tap maks, dan langkah tap harus terisi |
| Pembangkit | Bobot slack | Bobot slack terdistribusi; kosong atau 0 berarti tidak ikut. Hanya pembangkit di bus Slack dan PV yang ikut |
| Beban | Impedansi konstan (%), Arus konstan (%) | Model beban ZIP untuk P dan Q; sisanya daya konstan. Keduanya tidak negatif dengan jumlah paling besar 100 % (selain itu PF23) |
| Shunt | Jumlah tingkat, Tingkat aktif, Kendali, Pita bawah (pu), Pita atas (pu) | Kolom "Kapasitas (Mvar)" kini Mvar per tingkat (negatif = reaktor). Q aktif = Mvar x tingkat aktif; tingkat aktif kosong berarti semua tingkat |

Lembar dan berkas CSV "Kapasitor" kini bernama "Shunt"; nama lama tetap dibaca.

Temuan kontrol:

| Kode | Arti |
|---|---|
| PF16 | Kontrol otomatis tidak dijalankan: slack terdistribusi diminta dan datanya ada, tetapi mesin native yang dipakai (pilihan pengguna atau pandapower tidak terpasang) |
| PF17 | Kontrol mentok di batas: tap atau tingkat shunt sudah di batasnya sementara tegangan bus kendali masih di luar pita |
| PF21 | Data kontrol tidak lengkap atau tidak berlaku (mis. OLTC tanpa tap min/maks/langkah, pita lebih sempit dari dua langkah tap, shunt terkendali di bus slack, bobot slack negatif), atau pengendali tidak mencapai keadaan tetap dan pulau dihitung ulang tanpa pengendali. Kontrol itu dilewati dan hitungan tetap berjalan |
| PF22 | Daya aktif pembangkit melebihi kapasitas setelah slack terdistribusi (pandapower tidak membatasi P pembangkit); hanya untuk pembangkit yang ikut (di bus slack atau berbobot) |
| PF23 | Persentase beban ZIP tidak berlaku (impedansi atau arus konstan negatif, atau jumlah keduanya lebih dari 100 %); beban itu dihitung sebagai daya konstan pada mesin apa pun. Impor Excel/CSV juga memberi peringatan |
| PF24 | Batas Q pembangkit tidak tuntas diberlakukan: putaran pengalihan PV ke PQ mesin native habis sebelum semua batas terpenuhi |
| PF25 | Mode Q diabaikan: PLTS/PLTB bermode Q berada di bus Slack atau PV |
| PF26 | Q(V) tidak mencapai keadaan tetap: putaran Q(V) habis setelah 30 hitungan, atau satu hitungan di tengah putaran tidak konvergen; hasil konvergen terakhir dilaporkan |

Impor jaringan pandapower ikut membawa kontrolnya: `DiscreteTapControl` menjadi OLTC (sisi hv/lv menjadi bus kendali, `vm_lower_pu`/`vm_upper_pu` menjadi pita), `DiscreteShuntController` menjadi shunt terkendali (pita = `vm_set_pu` +- `tol`), `slack_weight` menjadi bobot slack, `max_step`/`step` menjadi jumlah dan tingkat aktif shunt, dan persen impedansi dan arus konstan beban menjadi kolom ZIP. Pengendali jenis lain atau yang tidak aktif diperingatkan dan tidak diimpor.

Keterbatasan: ZIP hanya berlaku pada aliran daya seimbang (hubung singkat dan tak seimbang menghitung beban ZIP sebagai daya konstan dan mencatatnya di asumsi). OLTC hanya mengatur bus di ujung trafonya sendiri. Bila pengendali suatu pulau tidak mencapai keadaan tetap, semua OLTC dan shunt terkendali di pulau itu dimatikan (PF21).

### Mode Q PLTS dan PLTB

PLTS dan PLTB di bus PQ dapat diberi **Mode Q** pada properti elemen (bagian "Daya reaktif") atau pada kolom lembar Pembangkit. Mode Q berlaku pada aliran daya (kedua mesin) dan deret waktu. Tanpa mode Q, Q-nya 0 seperti sebelumnya.

| Mode | Kolom | Perilaku |
|---|---|---|
| Faktor daya (`pf`) | Faktor daya (bawaan 1,0) | Q = P x tan(acos abs(fd)), bertanda: nilai positif memberi Q, negatif menyerap Q |
| Q(V) (`qv`) | Q(V) V1, V2, Qmaks (bawaan 0,97 pu, 1,03 pu, 0,33) | +Qmaks pada V ≤ V1, −Qmaks pada V ≥ V2, linear di antaranya; Qmaks = nilai kolom x kapasitas (MW) |

Mesin native menyelesaikan Q(V) di dalam Newton dalam satu hitungan. Bila itu tidak konvergen, dan pada pandapower (mulai dari Q hasil native), dipakai putaran teredam (paling banyak 30 hitungan, toleransi 0,01 Mvar); bila tidak tenang dilaporkan `PF26`. Di bus Slack atau PV mode Q diabaikan (`PF25`). Q mode ini tidak dipotong ke Q min dan Q maks pembangkit, dan tidak dipakai studi hubung singkat maupun tak seimbang.

### Saklar dan trafo tiga belitan

Model dapat memuat saklar/PMT dan trafo tiga belitan. Keduanya elemen opsional: model tanpa keduanya menghasilkan sidik model, berkas Excel, dan angka aliran daya, hubung singkat, dan tak seimbang yang sama persis dengan sebelumnya. Rincian dan alasannya ada di `docs/Catatan-Desain.md`, bagian 14.

- **Menggambar.** Alat "Trafo 3 belitan" (`R`): klik bus HV, lalu MV, lalu LV. Alat "Saklar" (`S`): klik dua bus, menghasilkan saklar bus-bus. Saklar bus-cabang (PMT di ujung saluran atau trafo) dibuat lewat Excel, CSV, atau impor, atau dari saklar bus-bus di panel properti: chip "Jenis" mengubahnya menjadi bus-cabang dan langsung memilih saluran atau trafo pada bus pertamanya, lalu chip "Ujung kedua" memilih cabang lain (atau bus lain untuk saklar bus-bus). Klik ganda pada simbol saklar membuka atau menutupnya sebagai satu langkah riwayat. Menghapus bus atau cabang ikut menghapus saklar dan trafo tiga belitan yang merujuknya, juga dalam satu langkah.
- **Data.** Lembar Excel "Trafo 3 belitan" (bus HV, MV, LV; MVA per belitan; Vk dan Vkr per pasangan HV-MV, HV-LV, MV-LV; geser fasa MV dan LV; tap di sisi HV) dan "Saklar" (jenis bus-bus atau bus-cabang, ujung, status tertutup). Lembar hanya ditulis bila model memilikinya. Rating tegangan belitan sama dengan kV bus di ujungnya. Data yang tidak sah memblokir hitungan dengan PF01, seperti data saluran yang tidak sah: ujung yang tidak ada, saklar bus-bus antara kV berbeda, saklar bus-cabang yang cabangnya tidak menyentuh busnya, urutan kV HV ≥ MV ≥ LV dilanggar, Vk atau MVA kosong, atau Vkr ≥ Vk.
- **Hitungan.** Sebelum dihitung, model direduksi (`core/topology.py`): bus yang dihubungkan saklar bus-bus tertutup menjadi satu simpul, cabang yang saklar bus-cabangnya terbuka dikeluarkan seluruhnya, dan setiap trafo tiga belitan dipecah menjadi tiga trafo dua belitan ke bus bintang internal (setara `trafo3w` pandapower). Mesin pandapower, mesin native, dan cek silang memakai model hasil reduksi yang sama, jadi semuanya berjalan juga tanpa pandapower. Saklar dan trafo tiga belitan yang belum mencapai COD dianggap tidak ada (trafo dengan bus yang belum beroperasi mendapat PF09).
- **Hasil.** Bus yang tergabung mendapat hasil bus wakilnya (bus pertama dalam urutan model, dengan tipe terkuat Slack > PV > PQ) dan ditandai "tergabung ke"; temuan per bus ditulis pada bus wakil dan menyebut bus yang tergabung. Bus bintang tidak ditampilkan. Belitan dilaporkan per sisi dengan kunci `trafo3:<id>:hv`, `trafo3:<id>:mv`, dan `trafo3:<id>:lv` (aliran di terminal belitan, pembebanan terhadap MVA belitan) pada halaman, kanvas, dan ekspor. Bila ada saklar bus-cabang terbuka, asumsi hasil mencatat cabang yang dikeluarkan.
- **Hubung singkat dan tak seimbang** memakai reduksi yang sama, jadi saklar didukung. Trafo tiga belitan dihitung pada hubung singkat (lihat bagian "Hubung singkat dan aliran daya tak seimbang"), tetapi pulau yang memuatnya belum dihitung pada aliran daya tak seimbang:

| Kode | Tingkat | Arti |
|---|---|---|
| SC06 | alarm | Data trafo tiga belitan tidak lengkap; pulau pada belitannya tidak dihitung pada hubung singkat |
| UB09 | alarm | Trafo tiga belitan belum didukung pada aliran daya tak seimbang; pulau yang memuatnya tidak dihitung |

- **Impor pandapower.** `trafo3w` menjadi trafo tiga belitan (`vk_hv_percent` → Vk HV-MV, `vk_mv_percent` → Vk MV-LV, `vk_lv_percent` → Vk HV-LV, sama untuk Vkr; `shift_mv_degree`/`shift_lv_degree` → geser fasa MV/LV; tap rasio di sisi HV disalin). Pfe dan i0 diabaikan, dan tap di sisi MV/LV, di titik bintang, atau bersudut menjadi tap netral; keduanya dengan peringatan impor. `switch` menjadi saklar: `et="b"` bus-bus, `et="l"`/`"t"` bus-cabang, status `closed` disalin; `et="t3"` diperingatkan dan tidak diimpor. Bus tidak lagi digabung saat impor dan saluran di balik switch terbuka tidak lagi dibuang: keduanya kini ditangani reduksi topologi saat hitungan.
- **Penataan otomatis dan pemeriksa model** ikut memakai saklar dan trafo tiga belitan: bus yang hanya tersambung lewat saklar atau trafo tiga belitan ditata di blok jaringannya, dan saklar bus-bus memberi bukti kV pada pemeriksa model (DG01, DG06), sehingga bus di balik kopel tidak dianggap terisolasi. Diagnosis tidak konvergen (DG11) memetakan pulau hitung kembali ke bus model dan melaporkan belitan sebagai trafo tiga belitannya.

Keterbatasan: trafo tiga belitan tanpa rugi besi dan arus magnetisasi, tap hanya di sisi HV tanpa OLTC, dan belum didukung pada aliran daya tak seimbang (UB09). Saklar tidak berimpedansi. Saklar bus-cabang yang terbuka mengeluarkan cabangnya seluruhnya, jadi pengisian saluran atau magnetisasi trafo dari ujung yang tetap terhubung diabaikan.

### Hasil per elemen

Sesudah aliran daya dihitung, hasilnya juga tampil pada elemen yang bersangkutan, selama hasil itu masih sah (model, varian, dan tingkat beban belum berubah):

- Skematik: tiap bus yang terhitung mendapat label tegangan, misalnya `1,010 pu`; tiap saluran dan trafo yang beroperasi mendapat label arah dan besar aliran beserta pembebanan, misalnya `← 116 MW · 53 %`. Panah menunjukkan arah daya terhadap arah gambar (→ ← ↑ ↓). Saluran tanpa rating hanya menulis alirannya.
- Peta: satu label tegangan di dekat tiap lokasi GI dan satu label pembebanan pada tiap saluran, misalnya `L-08 · 53 %`. Pada lokasi dengan dua bus, label menyebut kode bus yang ditampilkan (misalnya `SGK 1,010 pu`): bus berstatus terparah, lalu yang tegangannya paling jauh dari 1 pu. Pada garis yang terlalu pendek untuk label penuh, label memendek menjadi `44 %` (kodenya tetap ada pada tooltip). Trafo tidak digambar pada peta.
- Tabel data: kolom `V pu` dan `Sudut °` (Bus), `P MW` dan `Muat %` (Saluran dan Trafo), serta `P MW` dan `Q Mvar` (Pembangkit), disisipkan sebelum kolom Status. Kolom itu tidak dapat disunting, dapat diurutkan menurut angkanya, dan di atas tabel ada catatan asalnya (misalnya beban 100 persen).
- Tanda status selalu menyertai warna: `▲` untuk waspada dan `✖` untuk galat. Status label adalah yang terparah antara batas nilai (tegangan dan pembebanan, lihat di atas) dan temuan PFxx pada elemen itu, sehingga bus bertegangan wajar yang berdiri sendiri tanpa cadangan pembangkit (PF08) tetap tampil galat. Sel tabel hanya ditandai menurut batas nilainya sendiri.
- Klik label memilih elemennya. Tooltip merinci angka, arah daya aktif dan reaktif (daya reaktif tidak selalu searah daya aktif; pada L-08 aktif mengalir SE1 ke SGG sedangkan reaktif SGG ke SE1), rugi, dan temuan.
- Kapsul "Hasil" pada bilah judul skematik dan peta menyalakan atau mematikan label di kedua kanvas. Kolom tabel tidak ikut: tabel mengikuti keabsahan hasil saja.
- Panel properti: bagian Hasil aliran daya di bawah isian elemen yang dipilih (bus, saluran, trafo, atau pembangkit; beban dan kapasitor tidak punya hasil). Isinya dua kartu bacaan, baris rincian, dan temuan perhitungan elemen itu. Bus: Tegangan (pu, kV, status) dan Sudut, lalu tipe yang dipakai perhitungan, pulau jaringan (bila ada lebih dari satu), serta pembangkitan dan beban. Saluran dan trafo: Aliran daya aktif (ujung pengirim, dari dan ke) dan Pembebanan, lalu daya reaktif beserta arahnya, daya ujung terima, rugi aktif dan reaktif, dan daya semu puncak. Pembangkit: Daya aktif dan Daya reaktif, lalu faktor muat dan daya tersedia. Kartu menilai angkanya sendiri; temuan PFxx ditulis terpisah pada "Temuan perhitungan" (barisnya tidak dapat diklik karena elemennya sudah terpilih). Elemen tanpa hasil (rencana, sudah pensiun, pada pulau yang tidak terhitung, atau perhitungan diblokir) mendapat spanduk yang menyebut sebabnya dan tidak mendapat angka.
- Bila hasil usang, label dan kolom hasil disembunyikan, bukan dibiarkan, karena angka dari model lain pada diagram yang sudah berubah menyesatkan. Bilah peringatan di atas kanvas menyebutnya dan menawarkan "Hitung ulang" (`F5`); catatan di atas tabel juga menyebutnya, dan bagian hasil pada panel properti diganti pesan yang sama. Panel properti, seperti tabel, mengikuti keabsahan hasil dan bukan kapsul "Hasil". Menggeser bus atau mengubah koordinat tidak membuat hasil usang karena sidik model mengabaikan tata letak; mengganti nama atau mengubah nilai listrik membuatnya usang.

Keterbatasan: simbol pembangkit serta beban pada skematik tetap menampilkan nilai model, bukan hasil dispatch. Hasil tidak ikut tersimpan pada berkas model (Simpan, Ekspor Excel, CSV, SVG, atau laporan PDF); Ekspor GeoJSON dan KML hanya memuat label hasil per GI dan saluran (lihat "Peta jaringan"). Untuk menyimpan angkanya gunakan ekspor hasil pada bagian berikut. Perhitungan berjalan di utas antarmuka; waktunya pada model sintetis 49, 100, dan 225 bus ada di `docs/Catatan-Desain.md`, bagian 8. Pada lebar jendela minimum 1280 px, tabel yang memuat kolom hasil menggulir mendatar, dan pada tinggi minimum 620 px bagian hasil pada panel properti berada di bawah lipatan sehingga perlu digulir. Penempatan label bersifat heuristik: pada tata letak yang sangat rapat sebagian label dapat saling menimpa (dipilih yang tumpang tindihnya paling kecil), dan pada garis pendek di peta label memendek.

### Ekspor hasil aliran daya

Menu Ekspor memuat dua baris tambahan: "Hasil aliran daya (.xlsx)" dan "Hasil aliran daya, CSV per tabel". Keduanya hanya dapat dipakai bila ada hasil yang sah; sebelum dihitung atau saat hasil usang barisnya redup dan menyebut `F5`. Nama berkas bawaan menyebut varian dan tingkat beban, misalnya `...-hasil-aliran-daya-2026-beban-100.xlsx`.

| Lembar atau berkas | Isi |
|---|---|
| Ringkasan | Proyek, varian, tingkat beban, status hasil, kalimat hasil, empat kartu tab Aliran daya, neraca daya, dasar perhitungan (mesin, metode, toleransi, waktu, sidik model), asumsi pemodelan, konvensi tanda, dan catatan bahwa data ilustrasi |
| Bus | Kode, nama, kV nominal, tipe yang dipakai perhitungan, pulau, V (pu dan kV), sudut, pembangkitan dan beban aktif dan reaktif, status, temuan, keterangan |
| Saluran, Trafo | P dan Q pada kedua ujung, arah dan besar daya aktif (kirim dan terima), arah dan besar daya reaktif, rugi aktif dan reaktif, daya semu puncak, rating, pembebanan, status, temuan, keterangan |
| Pembangkit | Jenis, bus, kapasitas, daya tersedia, P, Q, faktor muat, apakah pada bus slack, temuan, keterangan |
| Pulau | Bus anggota, slack, status, iterasi dan galat akhir, beban, pembangkitan, rugi, selisih neraca |
| Temuan | Semua temuan PF01 sampai PF13 dengan tingkat, elemen, pesan, dan rincian |

Setiap elemen pada model mendapat satu baris, termasuk elemen rencana, yang sudah pensiun, atau yang berada pada pulau tidak terhitung: baris itu tanpa angka hasil dan kolom Keterangan menyebut sebabnya dengan kalimat yang sama seperti panel properti. Angka pada Excel adalah bilangan (dapat dijumlah dan disaring), dibulatkan sesuai kolom (tegangan 4 desimal, daya 2, rugi 3); CSV memakai pemisah titik koma dan koma desimal, UTF-8 dengan BOM, seperti ekspor CSV model, dengan satu berkas per lembar ditambah berkas Ringkasan. Kolom Status menilai angka elemen itu sendiri terhadap batas, sama dengan tabel data; temuan PFxx ada pada kolom Temuan. Lembar tabel dicetak mendatar selebar satu halaman A4 dengan judul kolom berulang.

Pemeriksaan keabsahan diulang saat menulis: hasil yang sidik modelnya tidak lagi sama dengan model ditolak dan tidak ada berkas yang dibuat. Berkas hasil hanya untuk dibaca dan dilampirkan; Impor tidak membacanya kembali.

### Hubung singkat dan aliran daya tak seimbang

Pilih "Hubung singkat" atau "Tak seimbang" di puncak tab Analisis, lalu tekan tombol hitung atau `F5`. Seperti aliran daya, hasil dihitung atas permintaan, ditandai usang bila model, varian, atau pilihan berubah, dan tetap terlihat sampai dihitung ulang. Label hasil pada skematik dan peta mengikuti studi yang dipilih: memilih studi lain mengganti labelnya, dan bilah "Hitung ulang" di atas kanvas menghitung studi itu. Tabel data dan bagian hasil pada panel properti tetap menampilkan hasil aliran daya. Lencana tab menjumlahkan galat dan peringatan dari hasil ketiga studi yang masih sah.

Hubung singkat semua bus (mesin native; pandapower hanya pembanding, tidak wajib terpasang):

- Pilihan kasus maksimum (c = 1,1, untuk rating peralatan) atau minimum (c = 1,0, untuk setelan proteksi), dan pilihan **Standar** IEC atau ANSI di bawah pilihan mode. Mengganti standar membuat hasil usang. Hasil IEC selalu dihitung; ANSI menambahkan hasil ANSI/IEEE C37 dan menilai tugas pemutus menurut ANSI.
- **IEC 60909.** Ik" 3 fasa, 2 fasa, 1 fasa ke tanah; arus puncak ip (κ metode C, fc/f = 0,4); arus termal Ith; dan pada gangguan 3 fasa arus pemutusan simetris Ib (IEC 60909-0 pers. (75), μ menurut tmin), komponen DC idc, dan Ib asimetris = √(Ib² + idc²). idc memakai R stator nyata mesin sinkron (kolom X/R mesin; kosong memakai tipikal 40, SC01), bukan R"Gf fiktif yang hanya untuk ip. tmin per bus = Waktu buka pemutus; kosong atau ≤ 0 memakai bawaan studi 0,1 s.
- **ANSI/IEEE C37 (pendekatan rumus tertutup, bukan tabel C37.010/C37.13), gangguan 3 fasa, kasus maksimum.** E = 1,0 pu; Isym = E/X dari jaringan X, X/R dari jaringan R terpisah (mesin sinkron dengan kolom X/R mesin; kosong memakai tipikal 40, SC01); arus first-cycle asimetris dan puncak; I interrupting = MF × E/X dengan MF pemutus berbasis simetris ("sym", X/R uji 17) atau total ("total"), dan untuk bus ≤ 1 kV MF C37.13 (X/R uji 6,6). Siklus pisah kontak = Waktu buka × f, kosong memakai 3 siklus. NACD dilaporkan. Semua rumus dan pilihan tercantum di asumsi hasil.
- **Kolom pemutus bus** (opsional, pada templat Excel dan panel properti): Kapasitas pemutus (kA), Rating puncak (kA), Waktu buka (s), dan Rating ANSI (Simetris atau Total).
- **Tugas pemutus** menurut standar terpilih. IEC: "pemutusan" = Ik" terbesar terhadap Kapasitas pemutus, "puncak" = ip terhadap Rating puncak. ANSI > 1 kV: "interrupting" = I interrupting terhadap Kapasitas pemutus, "first-cycle" = puncak first-cycle terhadap Rating puncak; ANSI ≤ 1 kV: "first-cycle" = I first-cycle simetris × MF terhadap Kapasitas pemutus. Tugas terburuk menentukan status bus (SC03 melampaui, SC04 di atas 90 %); rating yang kosong tidak dinilai.
- Kartu IEC: Ik" 3 fasa dan 1 fasa terbesar beserta busnya, Sk" terbesar, dan beban pemutus terbesar (tugas penentu, arus, dan rating). Kartu ANSI: Isym terbesar, X/R pada bus itu, dan tugas terburuk. Bila tidak ada tugas yang dinilai, kartu terakhir menyebut "Belum dinilai" beserta sebabnya.
- Tabel per bus, tegangan tertinggi lebih dulu lalu arus terbesar. IEC: Ik" 3F, 2F, 1F, ip, dan Ib (kA). ANSI: Isym, X/R, Ipuncak, dan I int (kA). Sel arus tugas penentu status diberi tanda. Tooltip baris merinci semua nilai (Ith, Sk", idc, Ib asimetris, tmin, MF, siklus, NACD, dan persen tiap tugas). Klik baris memilih busnya.
- Label kanvas pada setiap bus: IEC arus terbesar dan jenis gangguannya, misalnya `12,9 kA 1F`; ANSI I interrupting, misalnya `11,3 kA int`. Cabang tidak diberi label.
- Temuan SC01 sampai SC07, SC10, dan SC11 serta dasar perhitungan (mesin, standar, metode, kasus dan faktor c, waktu, sidik model, asumsi). SC05 juga berupa peringatan bila sebagian hasil tidak dapat dinilai (Ib/idc atau ANSI gagal pada sebuah pulau, atau tugas puncak tanpa ip).
- Trafo tiga belitan ikut dihitung, dengan data urutan nol per pasangan belitan (lembar "Trafo 3 belitan") dan impedansi pentanahan netral Rn + jXn per belitan bintang bertanah (juga pada trafo dua belitan; kosong berarti ditanahkan langsung). Pulau yang tidak dapat dinyatakan sama di pandapower tetap dihitung lengkap; hanya cek silangnya dilewati dan sebabnya dicatat di asumsi.

**Satu titik.** Di bawah pemilih studi ada pilihan "Semua bus" dan "Satu titik". Mode Satu titik menghitung satu gangguan di sebuah bus, atau di sebuah saluran pada posisi p persen dari ujung a dan satu sirkuit: 3 fasa, 2 fasa, 2 fasa ke tanah, atau 1 fasa ke tanah, dengan impedansi gangguan Rf + jXf, kasus maksimum atau minimum. Pilih bus atau saluran pada diagram, peta, atau tabel, lalu tekan "Jadikan titik gangguan" (ada di halaman itu dan di panel properti bus dan saluran). Hasilnya: arus gangguan per fasa, arus fasa A, B, C dan 3I0 di setiap ujung cabang, kontribusi tiap sumber, dan tegangan fasa sisa di setiap bus. Skematik dan peta menandai titiknya dengan simbol petir (pada saluran, di posisi p; di peta mengikuti rute), menampilkan tegangan fasa terendah di bus dan arus di cabang yang mengalirkan sedikitnya 1 % Ik" (3I0 pada gangguan tanah), dan panah pada skematik menunjukkan arah menuju gangguan. Mesinnya native (tanpa pandapower); gangguan di bus tanpa impedansi gangguan (3 fasa, 2 fasa, 1 fasa) juga dibandingkan dengan pandapower bila tersedia. Titik gangguan tidak disimpan pada berkas model. Kopling bersama antarsirkuit paralel, busur api, dan sumbangan motor belum dimodelkan.

| Kode | Tingkat | Arti |
|---|---|---|
| SC07 | waspada | Ik" mesin native dan pandapower di titik gangguan berselisih lebih dari 1 % |
| SC08 | alarm | Titik gangguan tidak dapat dihitung (tidak beroperasi pada varian ini, atau pulau tanpa sumber tegangan, mis. hanya inverter) |
| SC09 | info | Arus gangguan sangat kecil (< 0,1 kA), biasanya karena pentanahan terbuka atau Zf besar |
| SC10 | waspada | Geser fasa trafo dalam loop tidak konsisten; ada arus sirkulasi sebelum gangguan |
| SC11 | waspada | Iterasi inverter grid code tidak konvergen; hasil iterasi terakhir dipakai |

Aliran daya tak seimbang (mesin native, tanpa pandapower):

- Pilihan tingkat beban 100, 80, atau 60 persen, terpisah dari tingkat beban studi aliran daya.
- Empat kartu: ketidakseimbangan tegangan (VUF) terbesar terhadap batas 2 persen, tegangan fasa terendah beserta fasa dan busnya, pembebanan fasa terbesar, dan jumlah pelanggaran (UB05 sampai UB07).
- Beban per fasa dan simpangan fasa terbesar; daftar pulau dengan jumlah iterasi Newton atau sebab kegagalan (UB04 menyebut seberapa besar ketidakseimbangan yang masih dapat dilayani).
- Tabel tegangan fasa per bus (Va, Vb, Vc, VUF) dan tabel pembebanan fasa per cabang (A, B, C, arus netral). Sel yang melewati batas diberi latar warna status dan barisnya diberi glif status, sehingga status tidak bergantung pada warna saja.
- Label kanvas: bus `A 0,878 pu · 3,2 %` (fasa dan tegangan terendah, lalu VUF), cabang `A 45 %` (fasa dan pembebanan terbesar, tanpa panah arah). Cabang tanpa rating menulis arus fasa terbesar dalam kA.

Data kedua studi dapat diisi dari panel properti: Kapasitas pemutus (kA), Rating puncak (kA), Waktu buka (s), dan Rating ANSI pada bus, serta Fasa A, B, dan C (%) pada beban (ketiganya kosong berarti seimbang). Impedansi pentanahan netral (Rn, Xn) juga diisi pada panel properti trafo dan trafo tiga belitan.

**Kelompok "Hubung singkat" pada panel properti** memuat data hubung singkat tiap elemen, sehingga templat Excel tidak lagi wajib untuk mengisinya:

- Saluran: data urutan nol (R0, X0, C0). Trafo dan trafo tiga belitan: vector group (chip) serta Vk0 dan Vkr0 (per pasangan belitan pada trafo tiga belitan); impedansi netral ada di kelompok "Pentanahan netral".
- Pembangkit, hanya isian yang berlaku untuk jenisnya: daya pengenal (Sn), X"d dan X/R mesin (mesin sinkron), Sk" (jaringan luar), k arus hubung singkat dan Mode hubung singkat (inverter), k_q dan k2 (hanya inverter mode grid code).
- Isian kosong menampilkan nilai yang akan dipakai mesin sebagai placeholder ("tipikal 1,2"; C0 dan k2 "bawaan 0"), dan pilihan vector group "Kosong (tipikal YNyn)" menyebut tipikalnya. Mengosongkan isian mengembalikan nilai tipikal; urungkan mengembalikan nilai lama.
- Nilai tidak sah ditolak saat disunting, atau ditandai merah bila berasal dari berkas (juga Vkr0 yang tidak lebih kecil dari Vk0). Baris baca-saja dikumpulkan di kelompok "Ringkasan".

**Mode hubung singkat inverter** (PLTS, PLTB, BESS):

- Kosong atau "IEC 60909 sumber arus" (bawaan): sumber arus reaktif k × In, hasilnya sama seperti sebelumnya.
- "Arus reaktif sesuai grid code": Iq = min(k_q·ΔV, k)·In menurut penurunan tegangan di terminalnya (k_q kosong = 2), dengan arus urutan negatif opsional I2 = k2·V2 (kosong = 0), diselesaikan iteratif. Hanya arus reaktif, tanpa arus beban sebelum gangguan. Bila iterasi tidak konvergen, hasil terakhir dipakai dan muncul SC11. Tooltip bus dan titik gangguan menyebut mode dan jumlah iterasinya. pandapower tidak mempunyai mode ini, jadi pulau yang memuatnya tidak dibandingkan.

Kolom pembangkit baru pada lembar "Pembangkit" (semua opsional):

| Kolom | Arti |
|---|---|
| k arus hubung singkat | Arus hubung singkat inverter, kali arus pengenal; kosong = 1,2 tipikal |
| Mode hubung singkat | `iec` atau `gridcode` (teks panel juga diterima); kosong = `iec` |
| k_q grid code | Faktor arus reaktif mode grid code; kosong = 2 |
| k2 urutan negatif | Faktor arus urutan negatif mode grid code; kosong = 0 |
| X/R mesin | X"d/Ra mesin sinkron untuk idc dan ANSI; kosong = 40 tipikal |

Kolom itu hanya ditulis ke Excel/CSV bila ada pembangkit yang mengisinya, sehingga berkas lama tetap sama persis. Untuk mengisinya lewat Excel, tambahkan judul kolomnya sendiri, atau isi lewat panel properti.

Menu Ekspor memuat baris "Hasil studi lain (.xlsx)" yang mengekspor hasil studi yang dipilih pada tab Analisis bila hasilnya sah. Hubung singkat semua bus: lembar Ringkasan (termasuk standar, dasar perhitungan, dan asumsi), Bus (Ik" per jenis gangguan, Sk", ip, Ith, Ib, idc, Ib asimetris, tmin, kapasitas dan rating puncak pemutus, tugas penentu dan bebannya), pada Standar ANSI juga lembar ANSI (X, R, X/R, Isym, first-cycle asimetris dan puncak, siklus, rating, MF, I interrupting, NACD, persen tugas interrupting dan first-cycle), lalu Temuan. Satu titik: Ringkasan, Arus gangguan, Cabang, Sumber, Tegangan, Temuan, Dasar perhitungan. Bila ada inverter yang dihitung, ekspor semua bus juga memuat lembar Sumber; lembar Sumber kedua ekspor menulis mode, k, k_q, dan k2 yang dipakai, dan kolom "Nilai tipikal" menyebut data yang diisi nilai tipikal. Tak seimbang: Ringkasan, Bus (tegangan dan sudut per fasa, VUF), Cabang (arus, pembebanan per fasa, arus netral, rugi), Pulau, Temuan. Aturan isi dan penolakan hasil usang sama dengan ekspor hasil aliran daya.

### Deret waktu

Pilih "Deret waktu" di puncak tab Analisis, pilih periode **Hari** (24 jam), **Minggu** (168 jam), atau **Tahun** (8.760 jam) dan tanggal mulai, lalu tekan **Hitung deret waktu** atau `F5`. Hitungan berjalan di latar dengan bilah kemajuan; model tetap dapat disunting (hasil yang datang sesudah model berubah ditandai usang) dan **Batalkan** membuang hitungan tanpa mengganti hasil lama.

Hasil: energi beban, rugi, porsi terbarukan, beban puncak beserta jamnya, jam yang gagal bila ada, 10 bus dan 10 cabang terburuk, tabel operasi kendali bila ada OLTC atau shunt terkendali, tabel BESS dan Pembatasan bila ada isinya, temuan `TS01` sampai `TS12`, dan asumsi. Label pada skematik dan peta menunjukkan kondisi terburuk selama periode, atau satu jam bila dipilih dengan penggeser. Ekspor lewat menu Ekspor, "Hasil studi lain (.xlsx)": Ringkasan, Bus, Cabang, Energi pembangkit, Profil dipakai, Temuan, dan Asumsi, ditambah Kendali, BESS, dan Pembatasan bila ada isinya. Kalender: 29 Februari dilewati.

**Penggeser jam.** Penggeser di halaman menampilkan nilai jam terpilih pada skematik dan peta (label bus dalam pu, cabang dalam %); tombol putar maju 4 jam per detik, dan tombol **Terburuk** kembali ke kondisi terburuk.

**Grafik.** Tegangan bus atau pembebanan cabang terpilih (tanpa pilihan: bus terburuk) sepanjang periode, dengan garis batas. Bila yang dipilih BESS berstrategi, grafik menampilkan SOC dengan batas SOC min dan maks; bila PLTS atau PLTB, daya P dan P yang dibatasi. Periode Tahun juga menampilkan peta panas (kolom = hari, baris = jam) untuk bus atau cabang. Klik grafik atau peta panas memilih jam itu.

**Kendali.** Bila chip "OLTC" dan "Shunt" pada halaman Aliran daya aktif, tap dan tingkat shunt diatur setiap jam dengan aturan yang sama dengan aliran daya biasa; posisinya dibawa ke jam berikutnya dan jumlah operasinya dihitung. Jam yang kendalinya berayun dihitung pada posisi awal jam itu (`TS07`). Slack terdistribusi tidak dijalankan (`TS05`).

**BESS.** Kolom "Strategi BESS" menjadikan BESS berkeadaan muatan (SOC) di deret waktu; kosong berarti BESS seperti sebelumnya (kolom P di luar bus slack). Aliran daya biasa tidak terpengaruh.

- **Jadwal**: P = profil jenis BESS x daya (MW); nilai profil −1 sampai 1, positif membuang ke jaringan.
- **Pangkas puncak**: membuang bila beban di atas "Target puncak (MW)" dan mengisi bila di bawah "Target lembah (MW)" (kosong = target puncak). Bebannya adalah beban pulau dikurangi PLTS/PLTB berprofil, atau aliran "Cabang target" bila diisi.
- Kapasitas energi, efisiensi bolak-balik, SOC min, SOC maks, dan SOC awal dapat diisi; bawaannya 2 jam x daya (`TS11`), 0,90, 0,10, 0,90, dan 0,50.
- Hitungan berjalan jam demi jam tanpa melihat ke depan. Daya dipotong ke daya BESS dan ruang SOC yang tersisa; jam target puncak tidak tercapai dilaporkan `TS09`, dan data yang tidak lengkap membuat BESS diam (`TS10`).
- BESS pangkas beban pulau diproses berurutan menurut model dalam satu urutan per pulau; BESS pangkas cabang dalam satu urutan per cabang target. Aliran cabang dibaca menurut arahnya terhadap sisi BESS. Bila cabang target berada di jaring tertutup (ada jalur lain lewat bus lain; cabang paralel saja tidak termasuk) sehingga arahnya tidak dapat ditentukan, besar aliran dipakai (`TS12`). Pengaruh BESS terhadap aliran cabang dianggap 1 banding 1. Cabang target trafo tiga belitan memakai aliran belitan HV.
- **Pasang BESS pangkas cabang di sisi beban cabang targetnya.** BESS di sisi pasokan membaca aliran normal sebagai negatif (berbalik), sehingga mengisi.
- BESS dalam satu urutan dengan target atau target lembah berbeda dapat saling melawan (satu membuang sementara yang lain mengisi). `TS09` lalu dapat menyebut BESS yang targetnya terlampaui karena BESS lain.
- Target lembah yang lebih besar dari target puncak ditolak. Saat impor Excel/CSV, isian BESS atau mode Q yang melanggar aturan dikosongkan dengan satu peringatan per kolom, dan pembangkitnya tetap masuk; teks bukan angka di kolom itu juga dikosongkan, satu peringatan per sel, dan pembangkitnya tetap masuk. Hanya nilai salah di kolom wajib yang membuat barisnya dilewati.

**Pembatasan PLTS/PLTB.** Chip "Batasi PLTS/PLTB" (bawaan aktif) membatasi PLTS dan PLTB berprofil (tanpa kolom P): pertama bila surplus tidak dapat diserap slack (dibagi pro rata), lalu bila tegangan bus PQ-nya di atas batas perhatian atas (bawaan 1,05 pu), dengan satu pecahan bersama per pulau. Pembangkit yang tegangan busnya tidak turun dengan pembatasan dibiarkan penuh. Energi yang dibatasi tampil pada tabel "Pembatasan" dan `TS08`; energi dan porsi terbarukan memakai daya sesudah pembatasan. Mengubah chip menandai hasil usang.

**CSV per jam.** Menu Ekspor, "Deret waktu, CSV per jam": `DeretJam`, `DeretTegangan`, `DeretPembebanan`, `DeretPembangkit`, `DeretKendali` (bila ada kendali), `DeretSOC` (bila ada BESS berstrategi), dan `DeretPembatasan` (bila ada yang dibatasi), pemisah titik koma dan koma desimal. Setahun pada model 2.000 bus sekitar 220 MB dan ditulis di latar sekitar satu menit; jangan tutup aplikasi sebelum selesai.

**Profil.** Setiap beban dan pembangkit dapat diberi profil pada properti elemen (kolom "Profil" pada lembar Beban dan Pembangkit). Tanpa profil, beban memakai profil beban bawaan model (baris "Profil beban bawaan" pada lembar Info; CSV `_Model.csv`) atau `tip-campuran`, PLTS memakai `tip-pv`, dan PLTB `tip-angin`. Profil tipikal adalah data ilustrasi. BESS hanya berprofil pada strategi Jadwal, dengan profil jenis BESS milik model (tidak ada profil BESS tipikal). Panel properti menampilkan profil yang dipakai elemen: garis 24 jam hari kerja dan akhir pekan beserta sumbernya.

Profil milik model ditulis pada dua lembar opsional (hanya ada bila model punya profil):

- **Profil**: kolom `ID`, `Nama`, `Jenis` (`beban`, `pembangkit`, atau `BESS`), `Hari`, lalu `H00` sampai `H23`. Profil harian: satu baris `Hari` = `kerja`, satu `libur`, dan opsional satu `bulan` (12 faktor pada `H00` sampai `H11`). Profil 8.760 jam: satu baris `Hari` = `8760` berisi nama dan jenisnya, kolom `H` dikosongkan.
- **Profil 8760**: kolom `Jam` (0 sampai 8759) lalu satu kolom per profil 8.760 jam, berjudul id-nya.

Untuk CSV, berkasnya `<nama>_Profil.csv` dan `<nama>_Profil8760.csv`. Impor menolak nilai bukan angka, nilai negatif (kecuali profil BESS), dan id berawalan `tip-` (khusus profil bawaan). Nilai di atas 1 disimpan apa adanya, lalu dinormalkan saat dihitung (dibagi maksimumnya) dan dilaporkan sebagai `TS06`; profil BESS tidak dinormalkan, nilai di luar −1 sampai 1 dipotong (juga `TS06`).

Kolom BESS dan mode Q pada lembar Pembangkit ("Energi (MWh)" sampai "Q(V) Qmaks") hanya ditulis bila ada pembangkit yang mengisinya, sehingga berkas model lama tetap sama.

### Kapasitas tampung

Pilih "Kapasitas tampung" di puncak tab Analisis untuk menghitung MW PLTS (MWp) atau MW beban puncak terbesar yang masih dapat ditambahkan di setiap bus tanpa melanggar kriteria. Hasilnya pelanggaran pertama: semua nilai dari 0 sampai angka itu lolos, kecuali pada jendela sempit yang disebut di bawah.

1. Pilih **jenis** (PLTS, Beban, Keduanya), **kondisi** (**Profil**: jam terberat dari profil tahun varian; **Level tetap**: beban model x 0,3 untuk PLTS dan x 1,0 untuk beban; kedua level dapat diubah di bagian Lanjutan, dan beban tambahan juga dikali level beban), dan **bus** (Semua, Terpilih, Per kV). Untuk Terpilih, klik bus pada diagram, peta, atau tabel lalu **Tambah bus terpilih**.
2. Bagian **Lanjutan** (dapat dilipat): jam kandidat K (bawaan 6), faktor daya PLTS 1 dan beban 0,95 induktif, kriteria aktif, batas tegangan (0,95 sampai 1,05 pu), perubahan tegangan saat PLTS lepas (3 %), dan batas atas pencarian; pada Level tetap juga level beban untuk PLTS (0 sampai 2) dan untuk beban (di atas 0 sampai 2). Batas pembebanan 100 %.
3. Tekan **Hitung kapasitas tampung** atau `F5`. Hitungan berjalan di latar; **Batal** menghentikannya (bila ditekan saat persiapan, berlaku sesudah persiapan selesai).

Hasil: ringkasan, tabel per bus (MW dan kriteria pembatas, diurutkan dari yang terkecil; arahkan penunjuk untuk elemen dan jam pembatas; klik baris memilih bus), temuan, dan asumsi. Bus slack, tak berenergi, dan pulau tak siap dilewati. Elemen yang sudah melanggar di kasus dasar tidak membuat kapasitas tampung bus menjadi 0: elemen itu hanya dinilai bila memburuk. Studi tidak mengubah model (kecuali bila Anda menekan **Tambahkan ke model**).

**Warna kanvas.** Selama hasil masih berlaku, bus pada skema dan peta diwarnai dan diberi label MW untuk PLTS atau Beban: kecil (< A), sedang, dan besar (≥ B), dengan A dan B kuantil 1/3 dan 2/3 hasil, dibulatkan ke 2 angka bermakna. Legenda ada di halaman. Satu kelas saja bila semua hasil sama; dua kelas bila A = B karena seri.

**Hubung singkat (opsional).** Centang "Hubung singkat (hanya PLTS)" di Lanjutan: Ik" 3 fasa tiap bus pulau tidak boleh naik lebih dari "Kenaikan Ik" maks" (bawaan 10 %) dan tidak boleh melebihi kapasitas pemutus bus (`ib`). PLTS dianggap sumber arus 1,2 x In (IEC 60909, hanya 3 fasa). Bus yang sudah melebihi `ib` di kasus dasar boleh naik paling banyak 1 % (`HC02`). Pulau dengan inverter grid code, atau yang hubung singkatnya tidak dapat dihitung, dilewati (`HC06`). Nilai pembatas ditulis dalam kA.

**Periksa setahun.** Klik satu baris hasil, buka **Periksa setahun**, ubah MW bila perlu, lalu jalankan. Deret waktu 8.760 jam dihitung dengan dan tanpa tambahan (hanya sekali bila hasil deret waktu setahun yang masih berlaku sudah ada dan opsinya sama); ini makan waktu beberapa menit. **Jam melanggar baru** adalah angka utamanya: jam yang melanggar hanya karena tambahan. Jam melanggar dihitung atas seluruh jaringan; tegangan dan pembebanan selalu dihitung walau kriterianya dimatikan di studi, dan jam tidak konvergen dihitung melanggar. Deret waktu setahun memakai pembatasan produksi (PLTS/PLTB dipotong pada batas tegangan waspada), jadi tegangan lebih akibat tambahan PLTS sebagian besar tampak sebagai MWh dibatasi, bukan jam melanggar; selama ada energi dibatasi, kartu Jam melanggar baru berstatus Waspada. Dengan jenis "Keduanya", **Periksa setahun** dan **Tambahkan ke model** memakai jenis yang dipilih pada chip "Warna kanvas". Model contoh sendiri sudah melanggar pada sebagian besar jam. Hasil menjadi usang bila model, tahun, atau opsi studi berubah, dan tidak diekspor.

**Tambahkan ke model.** Memasang hasil baris terpilih sebagai satu suntingan yang dapat diurungkan (`Ctrl+Z`): pembangkit "PLTS tampung <bus>" (beroperasi mulai tahun varian aktif, pensiun 30 tahun kemudian) atau beban "Beban tampung <bus>". Beban disimpan sebesar hasil dibagi faktor pertumbuhan tahun itu, sehingga pada tahun studi nilainya sebesar hasil; beban tidak punya tahun operasi, jadi ada di semua varian dan tahun. PLTS tambahan tidak diberi daya tetap: aliran daya biasa membagi permintaan pro rata di antara pembangkit tanpa daya tetap, termasuk PLTS baru, sedangkan studi kapasitas tampung menetapkan sendiri produksinya: pada mode Profil MW x nilai profil PLTS pada jam kandidat, pada Level tetap MW penuh. Dengan jenis "Keduanya", tombol ini memakai jenis yang dipilih pada chip "Warna kanvas".

**Temuan.** `HC01` profil tipikal dipakai untuk memilih jam kandidat; `HC02` elemen sudah melanggar di kasus dasar; `HC03` jam kandidat tidak konvergen dan dikeluarkan; `HC04` mencapai batas atas pencarian (ditulis "≥"); `HC05` bus dilewati; `HC06` kriteria hubung singkat tidak dinilai. Temuan PF dan TS dari persiapan ikut tampil.

**Ekspor.** Tombol **Excel** menulis lembar Ringkasan (termasuk temuan), Per bus, dan Asumsi; **CSV** menulis satu berkas per tabel (tabel per bus). Tabel per bus memuat MW, pembatas, elemen, nilai pada pelanggaran pertama (pu atau %; kA untuk hubung singkat, dengan judul kolom PLTS "(pu/%/kA)" hanya bila kriteria itu aktif), dan jam. Kolom kV ditulis dengan desimal seperlunya (0,4; 13,8). Hanya hasil yang masih sah yang dapat diekspor.

**Jaringan besar.** Semua bus pada model 2.000 bus memakan sekitar 30 sampai 40 menit atau lebih (8 proses, dipakai otomatis mulai 64 bus). Pilih bus Terpilih atau Per kV, atau pakai Level tetap.

**Batasan.** Hasil berlaku untuk tambahan di satu bus saja, tanpa kualitas daya atau proteksi. Hubung singkat hanya dinilai bila dicentang (PLTS saja, IEC 60909 gangguan 3 fasa). Studi hanya memeriksa jam kandidat; **Periksa setahun** memeriksa 8.760 jam untuk satu bus dan satu jenis. Cek monoton 8 titik hanya pada jam pembatas. Pada bus yang terpengaruh langkah tap OLTC, hasil dapat jatuh di sisi mana pun dari jendela sempit nilai yang gagal lalu lolos lagi. Rincian ada di `docs/Catatan-Desain.md`, bagian 26.

### OPF

Pilih "OPF" di puncak tab Analisis untuk mencari **dispatch pembangkit termurah** untuk satu jam yang memenuhi batas tegangan, pembebanan cabang, serta P dan Q pembangkit, dengan **LMP** (biaya tambahan 1 MW) tiap bus dan kendala yang mengikat. Kondisi **Periode** menghitung 24 sampai 8.760 jam sekaligus dengan BESS dan batas laju (lihat "OPF periode" di bawah).

1. Isi biaya pembangkit pada tab Properti ("Biaya c0", "c1", "c2", dan "P minimum") atau pada lembar Pembangkit berkas Excel; mata uangnya diisi pada "Mata uang biaya" (hanya label, tanpa konversi). Field kosong memakai biaya tipikal per jenis (c1 per MWh: coal 40, gas 70, diesel 200, hydro 5, bio 60, solar dan wind 0, jaringan luar 100, lainnya 80; `OPF03`). **Biaya tipikal hanya ilustrasi, bukan data pasar.**
2. Pilih mode **AC** (bawaan) atau **DC** (cepat, tanpa tegangan, Q, dan rugi), dan kondisi: **Jam dari profil** (bawaan **Jam puncak**) atau **Level tetap** (tingkat beban halaman Aliran daya).
3. Batas bawaan: tegangan 0,95 sampai 1,05 pu dan pembebanan 100 %; dapat diubah.
4. Tekan **Hitung OPF** atau `F5`. Hitungan berjalan di proses terpisah; **Batal** menghentikannya dalam satu detik.

**Yang dioptimalkan.** P semua pembangkit beroperasi (batas atas MW × ketersediaan; PLTS/PLTB berprofil MW × profil jam itu, dapat dikurangi sampai 0). Q dan V hanya pada pembangkit di bus slack dan PV. Tap OLTC dan langkah shunt ditahan pada nilai model, beban ZIP dihitung sebagai daya konstan, BESS ditahan 0 MW.

**Hasil.** Biaya per jam dan selisihnya terhadap dispatch model pada kondisi yang sama, pembangkitan, rugi, tabel pembangkit, bus (LMP), dan kendala mengikat, temuan, dan asumsi. Skema dan peta menampilkan LMP tiap bus dan pembebanan cabang; **warna LMP adalah kelas harga (merah = tertinggi), bukan pelanggaran**. Setiap hasil diverifikasi dengan aliran daya NUSAGRID; bila melanggar, statusnya "Perlu diperiksa" dan tidak dapat diterapkan.

**Terapkan dispatch ke model.** Satu suntingan yang dapat diurungkan: menulis P (dan tegangan setelan pada AC) pembangkit. Bila beberapa pembangkit berada di bus slack, aliran daya membagi ulang P mereka pro rata; jumlah P slack, tegangan, dan aliran cabang tetap sama.

**Tidak layak.** `OPF01` menjelaskan penyebabnya (mis. beban melebihi kapasitas tersedia). **Model contoh bawaan tidak layak OPF pada 2026**: beban pulau KTP dan PTB melebihi kapasitas pembangkitnya (aliran daya tetap bisa dihitung karena slack tidak berbatas P). Untuk membandingkan kasus IEEE yang diimpor dengan hasil MATPOWER, setel tegangan minimum 0,94 dan maksimum 1,06 pu (batas kasus itu; bawaan 0,95 sampai 1,05 pu) dan, untuk case118, "Batas pembebanan" 1000 % (impor memberi rating trafo 100 MVA). Pakai kondisi "Level tetap" dengan tingkat beban 100 %, atau "Jam puncak". Ketersediaan tidak perlu diubah: pembangkit impor berjenis lainnya, yang ketersediaannya sudah 1. Dengan tegangan bawaan dan batas pembebanan 1000 %, biaya AC case14, case_ieee30, dan case118 adalah 8.088,71, 8.915,47, dan 129.718,98.

**Temuan.** `OPF01` tidak layak; `OPF02` pulau dilewati; `OPF03` biaya tipikal; `OPF04` batas Q tipikal atau saluran tanpa rating; `OPF05` BESS diabaikan; `OPF06` beban ZIP sebagai daya konstan; `OPF07` verifikasi gagal; `OPF08` tidak konvergen; `OPF09` biaya tidak cembung (c2 negatif). Temuan periode: `OPF10` sampai `OPF14` (di bawah).

**Ekspor.** Tombol **Excel** (Ringkasan, Pembangkit, Bus, Kendala, Asumsi) atau **CSV** (satu berkas per tabel), hanya untuk hasil yang masih berlaku.

**Batasan (satu jam).** Tanpa unit commitment dan N-1; BESS ditahan 0 MW (dioptimalkan pada Periode); optimasi tap dan shunt ada di studi VVO. Rincian di `docs/Catatan-Desain.md`, bagian 27.

#### OPF periode

Pilih kondisi **Periode**: Hari, Minggu, Bulan (744 jam), Tahun, atau isi Panjang 24 sampai 8.760 jam, dengan tanggal mulai. Injeksi tiap jam sama dengan "Jam dari profil" jam itu. Seluruh periode diselesaikan bersama, sehingga BESS mengisi saat murah dan membuang saat mahal (SOC akhir ≥ SOC awal).

- **Nilai BESS** = biaya periode tanpa BESS − biaya dengan BESS, dengan batas laju yang sama. Centang "Bandingkan tanpa BESS" (bawaan aktif) dapat dimatikan untuk memangkas waktu sekitar separuh; nilai BESS lalu tidak dihitung. Bila salah satu hitungan (dengan atau tanpa BESS) memakai kelonggaran, nilainya termasuk VOLL (biaya beban dilepas atau kelebihan dibuang).
- **Laju naik/turun** diisi pada tab Properti atau kolom Excel "Laju naik/turun (%/menit)". Kosong = tipikal per jenis (coal 1, gas 5, diesel 10, hydro 20, bio 2, lainnya 5; `OPF10`); PLTS, PLTB, BESS, dan jaringan luar tanpa batas.
- **DC** sampai 8.760 jam. **AC** paling banyak **744 jam** (sesudah dipotong di akhir tahun): jadwal BESS diputuskan tanpa rugi-rugi oleh hitungan DC, lalu AC-OPF per jam. Jam yang di DC memakai kelonggaran tidak dihitung AC, dan jam AC yang gagal memakai hasil DC (`OPF14`, juga pada pembanding; status Perlu diperiksa). Toleransi nilai BESS negatif pada AC 1e-3 relatif.
- **Waktu.** Sebelum Hitung halaman menampilkan perkiraan (DC sekitar 0,4 ms per bus·jam dengan pembanding, separuhnya tanpa); selama berjalan, sisa waktu. Model contoh setahun DC sekitar 5 s; jaringan 2.000 bus dengan 10 BESS setahun sekitar 2 jam (1,96 jam terukur).
- **Hasil:** biaya periode, nilai BESS, energi, siklus, jam laju mengikat dan tidak layak; grafik biaya per jam, SOC, dan LMP; tabel jam, pembangkit, dan BESS; Excel atau CSV. Hasil periode **tidak dapat diterapkan ke model**. Kanvas diberi warna LMP rata-rata hanya untuk periode ≤ 168 jam.
- **Temuan:** `OPF10` laju tipikal; `OPF11` batas laju dilepas pada jam tertentu; `OPF12` jam tidak layak; `OPF13` pemeriksaan ulang gagal atau nilai BESS negatif; `OPF14` jam AC gagal.
- **Batasan:** tanpa unit commitment, cadangan, dan N-1. Rincian di `docs/Catatan-Desain.md`, bagian 29.

### VVO

Pilih "VVO" di puncak tab Analisis untuk **mengatur tegangan dan daya reaktif**: tap OLTC, tingkat kapasitor/reaktor, tegangan setelan pembangkit, dan Q PLTS/PLTB diatur supaya rugi-rugi minimum atau tegangan rata, tanpa melanggar batas.

1. Pilih tujuan: **Rugi minimum** (bawaan) atau **Tegangan rata**. Pelanggaran tegangan dan pembebanan selalu diperbaiki lebih dulu, walau rugi naik.
2. Pilih lingkup: **Satu jam** (kondisi "Jam dari profil", bawaan jam puncak, atau "Level tetap") atau **Periode** (hari, minggu, tahun, seperti deret waktu).
3. Centang tuas yang boleh diatur. **Hanya OLTC dan kapasitor yang berkendali di aliran daya** yang diatur; yang ditolak aliran daya (PF21) bukan tuas, dan trafo tiga belitan bukan tuas. "Tegangan jaringan luar" bawaannya mati.
4. Batas bawaan: tegangan 0,95 sampai 1,05 pu, pembebanan 100 %, faktor daya inverter paling kecil 0,9. Q PLTS/PLTB dibatasi oleh P jam itu, jadi malam hari tidak ada ruang Q.
5. Tekan **Hitung VVO** atau `F5`. Hitungan berjalan di proses terpisah; **Batal** menghentikannya.

**Hasil satu jam.** Rugi, tujuan, dan pelanggaran sebelum dan sesudah, tabel tuas (sebelum → sesudah), dan tegangan bus terendah dan tertinggi. Skema dan peta menampilkan tegangan sesudah VVO; ◆ menandai bus dengan tuas yang berubah dan trafo berlabel "tap a → b". "Sebelum" adalah jam deret waktu biasa itu (Jam dari profil) atau aliran daya dari posisi tersimpan (Level tetap), dengan kendali otomatis menyala.

**Hasil periode.** VVO tiap jam dibandingkan dengan deret waktu biasa: rugi MWh, jam melanggar, operasi tap dan kapasitor, grafik rugi per jam, dan posisi tersering tiap perangkat. Langkah baru diambil hanya bila memperbaiki lebih dari 0,1 % rugi jam itu (atau mengurangi pelanggaran).

**Terapkan VVO** (hanya satu jam). Satu suntingan yang dapat diurungkan: menulis posisi tap dan tingkat kapasitor, tegangan setelan pembangkit, dan Q PLTS/PLTB sebagai mode faktor daya, hanya yang benar-benar berubah (tegangan setelan kosong berarti setelan aliran daya); tanpa perubahan tidak ada langkah riwayat. Pada "Level tetap", aliran daya dengan kendali OLTC/shunt mati mengulang hasilnya. Pada "Jam dari profil", faktor daya itu mengulang Q hanya pada P jam itu.

**Temuan.** `VVO01` tidak ada tuas; `VVO02` pulau dilewati; `VVO03` pelanggaran tetap ada; `VVO04` aliran daya tidak konvergen; `VVO05` batas pencarian tercapai; `VVO07` Q inverter tidak diatur (P = 0). Asumsinya (`VVO06`) tercantum di bawah hasil.

**Ekspor.** Tombol **Excel** atau **CSV** (tuas dan tegangan, atau ringkasan periode, rugi per jam, dan operasi), hanya untuk hasil yang berlaku.

**Batasan.** Hasilnya optimum lokal yang terverifikasi, bukan optimum global. Tidak ada mode STATCOM malam hari, biaya keausan tap, atau batas operasi tap per hari; P dan pembatasan PLTS/PLTB tidak dihitung ulang. Pada jaringan 2.000 bus, periode setahun memakan sekitar 6,5 menit (3,4 × deret waktu biasa; sasaran ≤ 5 ×). Untuk itu, periode tidak mencoba langkah baru pada jam yang keadaannya hampir sama dengan jam sebelumnya yang menolak semua langkah; penghematan MWh bisa lebih kecil daripada pencarian penuh tiap jam (jaringan 2.010 bus, setahun: 991 lawan 1.085 MWh, −8,6 %). Rincian dan angka kinerja di `docs/Catatan-Desain.md`, bagian 28.

### Pemeriksa model

Pemeriksa model mencari kesalahan data yang tidak tertangkap validasi, misalnya kV bus yang tidak cocok dengan saluran dan trafo di sekitarnya, saluran yang seharusnya trafo, konduktor yang tidak cocok dengan kelas tegangan, nilai yang salah satuan (meter diisi sebagai kilometer, kW sebagai MW), panjang saluran yang tidak masuk akal terhadap koordinat, serta data trafo di luar kisaran. Pemeriksa berjalan otomatis pada setiap perubahan model (model 2.000 bus sekitar 30 sampai 80 ms dari keadaan dingin) dan temuannya (kode `DG01` sampai `DG10`, dan `DG12` untuk panjang saluran lawan rutenya di peta) tampil pada panel Temuan.

- Setiap temuan memuat bukti (dapat dilipat), tag keyakinan (tinggi, sedang, rendah), usulan perbaikan, dan baris "Juga menjelaskan" untuk elemen lain yang ikut dijelaskan oleh kesalahan yang sama. Keyakinan tinggi dan sedang berstatus peringatan, keyakinan rendah berstatus info dan tidak pernah membawa perbaikan otomatis.
- Perbaikan diterapkan lewat satu langkah undo. Bila model sudah berubah sejak temuan dihitung, seluruh perbaikan ditolak dan temuan dihitung ulang. Perbaikan yang mengubah lebih dari satu kolom (misalnya konduktor beserta R, X, dan C) menampilkan semua perubahannya sebelum diterapkan.
- Pemeriksaan satu elemen (kisaran, konduktor, rating, data trafo) juga berjalan pada elemen rencana yang belum beroperasi pada tahun yang dilihat; pemeriksaan tegangan antar-tetangga dan panjang terhadap koordinat hanya pada elemen yang beroperasi. Beban kecil dan gawang pendek di bawah kisaran tidak dilaporkan.
- "Abaikan" menyimpan pengecualian pada model (lembar Excel "Pengecualian"); "Pulihkan" dan filter "Diabaikan" mengembalikannya. Pengecualian tidak mengubah sidik model, jadi hasil studi tidak menjadi usang.
- "Perbaiki semua yang berkeyakinan tinggi (n)" menampilkan daftar konfirmasi lebih dulu. Setelah impor, ringkasan temuan aktif ditampilkan; temuan yang sudah diabaikan disebut terpisah.
- Pada halaman Aliran daya, tombol "Cari penyebab" menjalankan diagnosis pada hasil yang tidak konvergen. Diagnosis (`DG11`) berjalan di latar, dapat dibatalkan, dan dibatasi 10 detik.
- Pustaka konduktor global (`nusagrid/core/plausible.py`, 15 baris: ACSR, AAAC, XLPE, 0,4 sampai 500 kV) dan kisaran nilai wajar memakai data tipikal sementara; sesuaikan dengan katalog atau data lapangan bila tersedia (lembar `docs/Tinjauan-Data-Pemeriksa.md`). Lihat `docs/Catatan-Desain.md`, bagian 11.

### Berkas

Berkas model adalah templat Excel NUSAGRID. Menu Simpan menulis berkas `.xlsx` dan Impor membukanya kembali; tidak ada format proyek lain.

| Operasi | Format |
|---|---|
| Simpan, Ekspor Excel | `.xlsx`: lembar Info, Bus, Saluran, Trafo, Pembangkit, Beban, Shunt (dulu Kapasitor), ditambah kolom status varian aktif; lembar Rute bila ada saluran berute; lembar Profil dan Profil 8760 bila model punya profil (lihat "Deret waktu") |
| Impor | `.xlsx` satu berkas, atau beberapa `.csv` sekaligus (jenis tabel dikenali dari judul kolom); kasus MATPOWER `.m` dan jaringan pandapower `.json` (bagian berikut) |
| Impor lokasi dan rute | `.kml`, `.kmz`, `.geojson`, `.json` (GeoJSON): koordinat GI dan rute saluran ke model yang sedang terbuka (lihat "Peta jaringan") |
| Ekspor CSV | satu berkas per tabel, pemisah titik koma, angka berformat Indonesia (koma desimal), UTF-8 dengan BOM agar terbuka benar di Excel |
| Ekspor GeoJSON | titik GI dan garis saluran (mengikuti rutenya) untuk GIS, dengan label hasil studi bila sah |
| Ekspor KML | `.kml` untuk Google Earth: titik GI dan saluran berwarna kelas tegangan, dengan label hasil studi bila sah |
| Ekspor gambar | `.svg`, diagram satu garis pada zoom saat ini |
| Ekspor laporan | `.pdf`, daftar galat, peringatan, dan info validasi (temuan V01 sampai V12; temuan aliran daya tidak termasuk) |
| Ekspor hasil aliran daya | `.xlsx` satu buku tujuh lembar, atau tujuh `.csv`; lihat bagian sebelumnya |
| Ekspor hasil studi lain | `.xlsx` hasil hubung singkat, tak seimbang, deret waktu, kapasitas tampung, OPF, atau VVO, sesuai studi terpilih |
| OPF, CSV | tabel Pembangkit, Bus, dan Kendala (periode: Jam, Pembangkit, dan BESS); tombol CSV pada halaman studi |
| VVO, CSV | tabel Tuas dan Tegangan (satu jam) atau RingkasanPeriode, RugiPerJam, dan Operasi (periode); tombol CSV pada halaman studi |
| Kapasitas tampung, CSV | tabel per bus; tombol CSV pada halaman studi |
| Deret waktu, CSV per jam | tegangan, pembebanan, pembangkit, kendali, SOC BESS, dan pembatasan setiap jam; lihat "Deret waktu" |

Judul kolom dipakai saat impor, jadi jangan diubah atau dihapus. Kolom status pada lembar hasil ekspor hanya informasi dan diabaikan saat impor. Kolom posisi diagram (X, Y, lebar) boleh dikosongkan; tata letak awal dibuat otomatis. Baris yang bermasalah dilewati. Bila ada, jendela konfirmasi mencantumkannya sebelum model diganti. Impor mengganti seluruh model aktif sebagai satu langkah riwayat, sehingga dapat diurungkan dengan `Ctrl+Z`.

### Impor MATPOWER dan pandapower

Menu Impor membuka kasus MATPOWER (`.m` versi 2, mis. `case14`, `case118`) dan jaringan pandapower (`.json`). Impor mengganti model aktif sebagai satu langkah riwayat (dapat diurungkan dengan `Ctrl+Z`), memakai jendela konfirmasi dan ringkasan yang sama dengan impor Excel. Bus ditata otomatis berlapis di diagram; tombol "Tata ulang diagram" di bilah judul diagram menawarkan "Hanya bus tanpa posisi" atau "Semua bus" (satu langkah riwayat).

- Impor `.m` memakai pembaca Python sendiri, jadi tidak memerlukan pandapower. Berkas yang BASE_KV-nya 0 menanyakan tegangan dasar (bawaan 138 kV).
- Impor `.json` pandapower memerlukan pandapower; tanpa paket itu impor gagal dengan pesan cara memasangnya.
- Vkr trafo 0 kini diperlakukan sebagai data (lossless), bukan "tidak diketahui".
- Tidak ada data yang dibuang diam-diam: setiap elemen yang dilewati, nilai yang diganti, dan asumsi dicatat sebagai peringatan pada ringkasan impor. Elemen hasil impor ber-COD 2026, tanpa tahun pensiun, dengan faktor pertumbuhan 1,0.
- Kontrol pandapower (OLTC, shunt terkendali, bobot slack, ZIP) ikut diimpor; lihat bagian "Kontrol aliran daya".
- Trafo 3 belitan (`trafo3w`) dan switch ikut diimpor; lihat bagian "Saklar dan trafo tiga belitan".
- Keterbatasan (rincian di `docs/Catatan-Desain.md`, bagian 12 sampai 14): sgen menjadi beban negatif; impedance, ward, dan dcline tidak diimpor; konduktansi shunt (GS) tidak dimodelkan.

Validasi IEEE 14, 30, dan 118 bus (`tests/test_validation_ieee.py`) menjalankan berkas yang sama lewat jalur impor aplikasi, tanpa batas Q (spec 18.3): kolom (a) dengan mesin utama dan kolom (b) dengan mesin native (keduanya sama sampai sekitar 1e-15). Selisih terbesar hasil ukur:

| Kasus | (a) terhadap pandapower `from_ppc`: maks abs(dV) / abs(d theta) | (b) terhadap solusi tercatat di berkas: maks abs(dV) / abs(d theta) |
|---|---|---|
| case14 | 4,4e-16 pu / 2,0e-14 derajat | 1,33e-3 pu / 0,017 derajat |
| case_ieee30 | 2,2e-16 pu / 3,6e-15 derajat | 2,00e-3 pu / 0,431 derajat |
| case118 | 9,5e-15 pu / 9,3e-13 derajat | 1,73e-2 pu / 0,303 derajat |

Kolom (a) adalah validasi ketat (batas 1e-6 pu dan 1e-4 derajat) dan kolom (b) adalah cek kewajaran. Solusi tercatat di berkas MATPOWER hanya 3 desimal (VM) dan 2 desimal (VA) dan pada case_ieee30 dan case118 tidak konsisten dengan setpoint pembangkitnya sendiri, sehingga pandapower murni pun meleset sebesar kolom (b); batas 1e-4 pu terhadap solusi tercatat tidak dapat dicapai mesin mana pun (Keputusan 1, `docs/Catatan-Desain.md` bagian 12). Mesin native juga dicocokkan dengan mesin utama pada ketiga kasus (selisih paling besar 2,2e-15 pu dan 8,5e-14 derajat) dan impor serta aliran daya native berjalan tanpa pandapower. Tes kinerja model 2.000 bus (`tests/test_perf_pf.py`, `NUSAGRID_PERF=1`) mengukur aliran daya, satu suntingan, dan gambar ulang kanvas; angkanya di bagian 12.5 catatan desain.

### Belum tersedia

Menu Impor dan Ekspor memuat beberapa baris yang masih berupa penanda dan hanya menampilkan pesan "belum tersedia": impor PSS/E RAW, DIgSILENT PowerFactory, ETAP, dan CIM/CGMES; serta ekspor PSS/E RAW. Selain itu belum ada penyimpanan format proyek sendiri, seret-lepas berkas, ekspor CSV hasil hubung singkat dan tak seimbang, isian data urutan nol pada panel properti, serta studi lain (kontingensi N-1).

Ukuran jendela minimum 1280 x 620 px logis (layar 1920 px dengan penskalaan Windows 150 persen sama dengan 1280 px). Layar yang lebih sempit, misalnya 1920 px dengan penskalaan 175 persen (1097 px), belum didukung: rel ikon dan laci untuk panel samping dari Panduan UI belum dibuat. Alasan angka itu ada di `docs/Catatan-Desain.md`, bagian 6.

Folder terakhir yang dipakai pada dialog berkas disimpan lewat QSettings (di Windows pada registri, `HKEY_CURRENT_USER\Software\NUSAGRID\App`). Pengaturan lain yang disimpan di sana: tampilan peta per berkas (`mapView/…`) dan lapisan ubin (`tiles/…`, termasuk kunci API; lihat "Peta jaringan").

## Struktur proyek

```
run_nusagrid.py            titik masuk
nusagrid/
  core/                    inti tanpa Qt, seluruhnya dapat diuji tanpa antarmuka
    model.py               Bus, Line, Trafo, Gen, Load, Cap, Network
    document.py            Document: perintah, urungkan/ulangi, pemilihan, varian, pengamat
    validate.py            aturan V01 sampai V12 dan deteksi pulau jaringan
    viewmodel.py           kolom tabel, isi panel properti, pohon model, kartu ringkasan
    layout.py              tata letak awal diagram
    topology.py            reduksi topologi: saklar dan trafo tiga belitan menjadi model hitung
    additions.py           elemen tambahan kapasitas tampung (periksa setahun, Tambahkan ke model)
    excel_io.py            Excel, CSV, GeoJSON
    geo_files.py           membaca KML, KMZ, dan GeoJSON; menulis KML
    geo_match.py           pencocokan impor lokasi dan rute dengan GI dan saluran (rencana impor)
    sample.py, constants.py
  engine/                  mesin hitung tanpa Qt: aliran daya AC, hubung singkat, aliran daya tak seimbang
    schema.py              kasus netral (PFCase), opsi, batas, dan struktur hasil
    convert.py             model Network dan varian menjadi kasus per pulau, asumsi, temuan PF01 sampai PF06 dan PF09
    admittance.py          matriks admitansi dan aliran cabang
    native.py              solver Newton-Raphson
    external.py            adapter pandapower (opsional, pembanding silang)
    postprocess.py         hasil terstruktur, temuan PF07, PF08, PF10 sampai PF13, metadata
    manager.py             daftar mesin dan run_power_flow
    present.py             teks dan angka hasil untuk studi aliran daya pada tab Analisis
    present_study.py       teks, tabel, dan label kanvas hasil hubung singkat dan tak seimbang
    overlay.py             hasil per elemen: label bus, saluran, dan trafo, kolom hasil tabel, catatan tabel, rincian untuk panel properti
    export.py              ekspor hasil aliran daya ke Excel dan CSV
    export_study.py        ekspor hasil studi lain (hubung singkat, tak seimbang, deret waktu, kapasitas tampung, OPF, VVO)
    hosting.py             kapasitas tampung per bus; temuan HC01 sampai HC06
    hosting_sc.py          kriteria hubung singkat kapasitas tampung PLTS
    hosting_year.py        periksa setahun kapasitas tampung (8.760 jam)
    opf.py                 aliran daya optimal satu jam; temuan OPF01 sampai OPF09
    opf_period.py          OPF periode dengan BESS dan batas laju; temuan OPF10 sampai OPF14
    opf_job.py             hitungan OPF dan VVO di proses terpisah
    vvo.py                 pengaturan tegangan dan daya reaktif (VVO) satu jam; temuan VVO01 sampai VVO07
    vvo_period.py          VVO sepanjang periode deret waktu
    typical.py             nilai tipikal untuk data yang kosong dan pencatat pemakaiannya
    pp_net.py              penerjemah model ke jaringan pandapower per elemen (urutan nol, sumber hubung singkat)
    shortcircuit.py        hubung singkat semua bus (IEC 60909, ANSI pendekatan, tugas pemutus); temuan SC01 sampai SC11
    sc_native.py           mesin native semua bus: diagonal Zbus, Ik", ip, Ith, Ib, idc
    sc_ansi.py             hasil ANSI/IEEE C37 pendekatan dari jaringan X dan R terpisah
    fault_case.py          jaringan urutan nol, positif, negatif satu pulau untuk gangguan satu titik
    fault_native.py        penyelesai gangguan satu titik (Zbus, Fortescue)
    fault.py               studi gangguan satu titik: hasil per cabang, sumber, dan bus
    unbalanced.py          aliran daya tiga fasa tak seimbang (kasus, hasil, temuan UB01 sampai UB09; mesin native atau pandapower)
    unbalanced_native.py   solver tak seimbang native: Newton-Raphson ketiga urutan dan kontinuasi
  ui/                      antarmuka PySide6; hanya menggambar hasil viewmodel dan present
    main_window.py, state.py, chrome.py, left_panel.py, right_panel.py
    canvas.py, schematic.py, geomap.py, datatable.py, file_actions.py
    theme.py, widgets.py, resources.py
  assets/                  font, ikon, logo
  tokens.py                token desain (warna, jarak) dari rancangan
tests/                     pytest; tests/golden memuat keluaran acuan dari model prototipe;
                           tests/data memuat kasus acuan IEEE untuk mesin hitung
tools/extract_ieee_cases.py  membuat ulang tests/data (butuh pandapower; hanya untuk pengembang)
tools/mutation_overlay.py    uji mutasi untuk logika hasil per elemen (pada salinan sementara)
tools/probe_label_overlap.py periksa tabrakan label hasil tanpa toleransi, tiga varian
tools/measure_large_model.py ukur waktu hitung dan gambar pada model sintetis besar
tools/build_basemap.py     membuat ulang peta dasar bawaan nusagrid/assets/basemap (butuh internet; hanya untuk pengembang)
docs/Catatan-Desain.md     keputusan desain, mesin hitung, penyimpangan dari prototipe, panduan menambah modul
```

Font Plus Jakarta Sans dan JetBrains Mono disertakan dengan lisensi SIL OFL 1.1 (berkas lisensi ada di `nusagrid/assets/fonts`). Data jaringan IEEE pada `tests/data` berasal dari kasus MATPOWER (lisensi BSD-3-Clause) lewat pandapower; lihat `docs/Catatan-Desain.md`, bagian 4.6. Peta dasar bawaan pada `nusagrid/assets/basemap` berasal dari Natural Earth (domain publik); daftar berkas sumber dan pengolahannya ada di `nusagrid/assets/basemap/LICENSE.txt`.

# Catatan desain NUSAGRID (fondasi, versi 0.1.0)

Dokumen ini untuk orang yang akan melanjutkan pengembangan: bagaimana kode disusun, apa yang dijaga oleh pengujian, di mana hasilnya sengaja berbeda dari prototipe rancangan, dan apa yang belum ada. Cara menjalankan dan fitur yang tersedia ada di `README.md`. Sumber kebenaran rancangan adalah paket `NUSAGRID-Desain-Workspace-8-Modul`, terutama `docs/04-Serah-Terima-Pengembangan.md`.

## 1. Tiga lapis

| Lapis | Isi | Keadaan |
|---|---|---|
| Antarmuka | `nusagrid/ui/`: menggambar dan menerima masukan. Tidak berisi rumus atau aturan bisnis | Modul Network selesai tingkat fondasi, termasuk tab Analisis (aliran daya, hubung singkat, tak seimbang) dan hasilnya per elemen pada skematik, peta, dan tabel |
| Aplikasi | `nusagrid/core/document.py`, `viewmodel.py`, `excel_io.py`, `validate.py`: perintah, urungkan/ulangi, validasi, isi tabel dan panel properti | Selesai untuk Network |
| Mesin hitung | `nusagrid/engine/`: aliran daya AC (Newton-Raphson) dengan pembanding silang opsional ke pandapower | Aliran daya selesai dan terhubung ke antarmuka. Hubung singkat, kontingensi N-1, optimasi, dan sebagainya belum dibangun |

Seluruh `nusagrid/core` dan `nusagrid/engine` bebas dari Qt. Akibatnya semua aturan dan perhitungan dapat diuji tanpa jendela, dan mesin hitung dapat dipanggil dari antarmuka, dari skrip, atau dari pengujian dengan cara yang sama (`run_power_flow`). Kebebasan itu diperiksa dengan menjalankan pengujian keduanya pada lingkungan tanpa PySide6 (bagian 5). Antarmuka hanya menggambar apa yang dikembalikan `viewmodel` (kolom tabel, baris panel properti, pohon model, kartu ringkasan) dan `engine.present` (kartu hasil, neraca, baris pulau) serta `engine.overlay` (label, kolom, dan rincian hasil per elemen); bila sebuah angka atau teks perlu diubah, ubahlah di sana, bukan di widget.

## 2. Model, dokumen, dan varian

`core/model.py` mendefinisikan `Bus`, `Line`, `Trafo`, `Gen`, `Load`, `Cap`, dan `Network` (satu koleksi per jenis, dapat diubah ke dan dari kamus untuk berkas dan pengujian).

`Document` memegang `net` (jaringan aktif), pemilihan, tahun varian, judul, dan riwayat. Aturan yang berlaku:

- Setiap perubahan lewat satu metode `Document` (`add_bus`, `create_link`, `attach`, `move_bus`, `edit_field`, `set_chip`, `delete_selected`, `apply_fix`, `replace_model`). Metode itu memeriksa masukan, membangun jaringan baru, lalu memanggil `_commit(teks, jaringan_baru)`.
- `_commit` menyimpan potret jaringan sebelumnya pada `past` (paling banyak 40 langkah, `HISTORY_LIMIT`, sama dengan prototipe) dan mengosongkan `future`. Urungkan dan ulangi menukar potret. Nilai tidak valid tidak mengubah apa pun dan tidak menambah riwayat.
- Impor (`replace_model`) mengganti seluruh model sebagai satu langkah riwayat sehingga dapat diurungkan.
- Pengamat mendaftar dengan `subscribe(fn)` dan menerima salah satu dari `EV_MODEL`, `EV_SELECTION`, `EV_YEAR`, `EV_MESSAGE`, `EV_SAVED`.
- Simpan menulis templat Excel (`export_workbook`). `saved_at` kosong sampai penyimpanan pertama, dan status bar menampilkan "Belum disimpan" selama itu.

Varian hanyalah saringan tahun atas satu model: `in_service(e, y) = cod <= y dan (pensiun kosong atau y < pensiun)`. Elemen yang belum beroperasi pada tahun itu berstatus rencana dan digambar putus-putus. Beban dikalikan faktor pertumbuhan `{2026: 1,000; 2030: 1,225; 2035: 1,578}`; angka ini ilustrasi, bukan hasil prakiraan.

## 3. Antarmuka

- `UiState` (`ui/state.py`) adalah satu-satunya tempat keadaan tampilan: tampilan aktif, alat, zoom, lapisan, tabel aktif beserta urutannya, tab panel kanan, popup, hasil validasi, dan hasil aliran daya terakhir. Ia memberi sinyal `changed(bagian)`.
- `MainWindow` tidak menggambar ulang tiap kali ada peristiwa. `_mark(bagian...)` hanya mencatat bagian yang kotor, dan `_flush` dijalankan sekali pada putaran event berikutnya (`QTimer.singleShot(0)`). Sepuluh perubahan beruntun menghasilkan satu kali penggambaran per bagian.
- Kanvas diagram dan peta memakai `QGraphicsScene`. Tata letak awal diagram dibuat otomatis (`core/layout.py`) bila berkas tidak membawa posisi.
- Seluruh warna, jarak, dan font berasal dari `tokens.py` dan `ui/theme.py` (token rancangan, tema terang dan gelap). Font Plus Jakarta Sans dan JetBrains Mono dimuat dari `assets/fonts` dengan `PreferNoHinting` agar lebar teks linear terhadap ukuran huruf, sehingga hasil tata letak sama pada penskalaan layar yang berbeda.
- Widget bersama yang dapat dipakai modul lain: `Surface`, `Card`, `Label` (peran teks), `TextButton`, `IconButton`, `Segmented`, `TabStrip`, `LineInput`, `LayerPill`, `VSep`, dan lencana status.

Studi Aliran daya pada tab Analisis (`PowerFlowPage` di `ui/right_panel.py`; tab ini di antara Validasi dan Riwayat, dulu bernama Aliran daya, lihat bagian 4.10):

- Hasil dihitung atas permintaan, bukan otomatis: tombol "Hitung aliran daya" (menjadi "Hitung ulang" sesudah ada hasil) atau `F5`. `UiState.run_power_flow()` memanggil mesin secara sinkron di utas antarmuka dengan kursor tunggu; galat tak terduga ditampilkan di status bar dan tidak menjatuhkan aplikasi. Tingkat beban dipilih pada tab (`PF_LEVELS`: 100, 80, 60 persen dari beban puncak varian).
- Hasil yang tersimpan (`UiState.pf_result`) tetap terlihat tetapi ditandai usang bila model, varian, atau tingkat beban berubah. Keusangan dinilai oleh `engine.present.is_current`, yang membandingkan tahun, tingkat beban, dan `model_hash(net)`; karena yang dibandingkan adalah isi model, urungkan yang mengembalikan model ke keadaan semula juga memulihkan status segar.
- Isi tab dari atas: spanduk keadaan (usang, sebagian, atau tidak dijalankan), empat kartu (Rugi sistem, Tegangan minimum, Pembebanan maks., Pelanggaran), Neraca daya, Pulau jaringan (hanya bila ada lebih dari satu pulau atau ada yang tidak terhitung), Temuan perhitungan (paling banyak 40 baris, terparah lebih dulu), Dasar perhitungan, dan Asumsi. Teks dan angkanya disusun oleh `engine/present.py`; widget hanya menggambar.
- Klik baris pulau memilih bus slack-nya dan membuka tab Properti; klik temuan membuka elemen sasarannya. Temuan yang membawa perbaikan satu klik (`fillZ`, `toTrafo`, `kvToBus`, `pf90`, `mkSlack`) memakai `Document.apply_fix`, sehingga perbaikan menjadi satu langkah riwayat dan dapat diurungkan, sama seperti perbaikan validasi.
- Lencana pada tab menghitung temuan tingkat galat dan peringatan (info tidak dihitung) dan menghilang selama hasil usang.
- Hasil tidak ikut disimpan pada berkas model (Excel, CSV, atau laporan PDF); hasil dihitung ulang dari model, dan angkanya dapat diekspor tersendiri (subbagian "Ekspor hasil" di bawah). Nilai per bus dan per cabang ada pada `PowerFlowResult.buses` dan `branches`; penampilannya per elemen diuraikan pada dua subbagian berikut.

Hasil per elemen pada kanvas dan tabel:

- Model tampilannya `engine/overlay.py` (tanpa Qt), sejalan dengan `present.py`: antarmuka hanya menggambar. `Overlay(hasil)` menjawab `bus(id)`, `site(daftar bus)`, dan `branch(jenis, id)` dengan `Tag(text, short, status, tip, forward)`. `text` adalah isi label tanpa tanda status (`116 MW · 53 %`), `short` bentuk pendek untuk peta (`53 %`), `forward` menyatakan daya mengalir dari ujung a ke ujung b (panah digambar kanvas), dan `tip` isi tooltip. Aliran yang ditulis adalah ujung pengirim, yaitu yang terbesar antara `p_from` dan `p_to`; selisihnya adalah rugi. Label lokasi pada peta memakai bus terparah di lokasi itu (seri: tegangan terjauh dari 1 pu) dan menyebut kode busnya bila lokasi memuat lebih dari satu bus.
- Status label adalah yang terparah antara batas nilai (`Limits`) dan temuan PFxx pada elemen itu (`worst`, `RANK`), sehingga bus bertegangan wajar yang berdiri sendiri tanpa cadangan pembangkit (PF08) tetap tampil galat. Tanda `▲` (waspada) dan `✖` (galat) selalu menyertai warna (`MARK`, `TONE`). Sel tabel hanya ditandai menurut batas nilainya sendiri.
- Sumber hasilnya `UiState.pf_view()`, yang mengembalikan `Overlay` hanya bila `pf_status()` bernilai `fresh`; hasil usang tidak pernah tergambar. Kapsul "Hasil" (`UiState.ly_result`, bawaan hidup) hanya mengatur kanvas, sedangkan kolom tabel mengikuti keabsahan hasil saja. Bila usang, `ResultBar` di atas kanvas menawarkan "Hitung ulang" dan catatan di atas tabel (`table_note`) menyebutnya.
- Keusangan dinilai dari `model_hash` yang tidak peka tata letak (bagian 4.5): menggeser bus atau mengubah koordinat peta tidak membuang hasil, mengganti nama atau nilai listrik membuangnya, dan urungkan yang memulihkan model memulihkan hasil.
- Kolom tabel: `overlay.table_cols(jenis, kolom_dasar, overlay)` menyisipkan `RESULT_COLS` sebelum kolom Status. Sel hasil tidak dapat disunting dan dapat diurutkan menurut angkanya; sel kosong dibaca 0 oleh `cell_sort_key`, sehingga elemen tanpa hasil (rencana) berada di awal urutan menaik.
- Bilah judul kanvas (`_title_strip` di `ui/panes.py`) memakai `Elided` untuk keterangannya: dipotong dengan elipsis pada peta dan dihilangkan pada skematik bila tidak muat (tooltip memuat teks lengkap bila terpotong), supaya kapsul lapisan tidak terdorong keluar pada lebar 1280 px.
- Penempatan label: `Occupancy` (`ui/canvas.py`) mencari tempat bebas pada kanvas yang sudah digambar. Butir yang punya `occupied_rect()` (simbol, teks, label) dicatat sebagai persegi; saluran dan kaki simbol (`PolyItem`, `SegmentItem`) sebagai goresan selebar garis ditambah 2 x 3 px; indeks kisi 64 px menjaga pencarian tetap cepat. `penalty(persegi)` menjumlahkan luas tumpang tindih dengan tiap persegi (jarak aman 2 px, paling sedikit 1 px persegi per butir yang tersentuh) dan denda 200 untuk tiap garis yang dilintasi; nol berarti bebas dan berjarak aman. `search(calon, w, h, batas)` memilih calon pertama yang bebas, bila tidak ada yang bebas yang dendanya terkecil (seri: yang ditulis lebih dulu, jadi calon utama ditulis lebih dulu), setelah menggeser calon yang keluar dari kanvas ke dalam; `place` menambahkan pencatatan ruang label terpilih.
- Urutan dan calon: pada peta lokasi ditempatkan lebih dulu, baru saluran; pada skematik bus lebih dulu, baru saluran dan trafo. Peta memakai delapan calon lingkar pertama dan dua belas lingkar kedua untuk label lokasi, dan 13 titik sepanjang garis pada beberapa jarak untuk label saluran, label penuh (`L-08 · 53 %`) lebih dulu dan label pendek (`44 %`) hanya bila benar-benar lebih baik. Skematik memakai calon tiap 6 px di atas dan di bawah bus, ditambah calon yang menonjol melewati ujung bilah, dan pergeseran mendatar untuk label saluran.
- Dua percepatan yang tidak mengubah hasil, dijaga tes pembanding terhadap hitungan brute force tanpa indeks (`test_penalty_sama_dengan_hitungan_bruto...`, `test_search_sama_dengan_pencarian_bruto...`): `penalty(..., limit)` berhenti begitu jumlahnya mencapai denda terbaik sejauh ini, dan kotak goresan diperiksa lebih dulu sebelum goresannya. Kotak itu digembungkan `BOX_PAD` = 0,001 px karena `QPainterPath.intersects` menganggap sentuhan tepat sebagai bersinggungan sedangkan `QRectF.intersects` tidak; tanpa gembung, posisi label berubah pada 6 dari 34 skenario uji.
- Ingatan penempatan: kanvas dibangun ulang pada setiap pilihan, tema, atau lapisan, padahal butir dasarnya tidak berubah. `Occupancy._memo` karena itu menyimpan hasil `search` menurut sidik keadaan (jumlah sidik semua butir ditambah label yang sudah dicatat, bergulir) dan permintaannya (calon, ukuran, batas). Keadaan dan permintaan yang sama pasti menghasilkan jawaban yang sama, jadi tidak dihitung ulang. Butir sementara tidak boleh ikut dihitung: sorot pilihan saluran (`SegmentItem(halo=True)`) diabaikan, sehingga mengklik saluran tidak menggeser label dan tetap memakai ingatan. Batasnya `MEMO_MAX` (20000 jawaban; dikosongkan seluruhnya bila penuh), dan 0 mematikan ingatan. Butir sementara baru yang kelak ditambahkan ke kanvas harus diberi perlakuan yang sama.

Hasil per elemen pada panel properti:

- `Overlay.detail(jenis, elemen)` menyusun rincian untuk bus, saluran, trafo, dan pembangkit. Untuk beban dan kapasitor (tidak ada pada `DETAIL_KINDS`) hasilnya None dan panel tidak menambah apa pun. Hasilnya `Detail`, dataclass beku yang dapat dibandingkan: `note` (varian dan tingkat beban), `banner` (nada dan teks bila elemen tanpa hasil), `cards` (dua kartu bacaan berbentuk sama dengan `present.cards`), `rows` (baris label, nilai, satuan), dan `findings` (temuan PFxx pada elemen itu, semua tingkat, urutan sama dengan daftar temuan hasil).
- Isinya. Bus: kartu Tegangan (pu, kV, status menurut batas nilainya sendiri) dan Sudut, lalu baris tipe yang dipakai perhitungan, pulau jaringan (`2 dari 3`, hanya bila pulaunya lebih dari satu), serta pembangkitan dan beban aktif dan reaktif (bagian yang nol dilewati). Saluran dan trafo: kartu Aliran daya aktif (ujung pengirim, dari dan ke) dan Pembebanan (`Tanpa rating` bila rating kosong), lalu daya reaktif beserta arahnya, daya aktif ujung terima, rugi aktif dan reaktif, dan daya semu puncak. Pembangkit: kartu Daya aktif (petunjuk: pada bus slack mengikuti kebutuhan pulau, atau dari kapasitas) dan Daya reaktif, lalu faktor muat (hanya bila kapasitas lebih dari nol) dan daya tersedia. Tes membandingkan angka L-08 dengan labelnya, dan selisih ujung kirim dengan ujung terima dengan rugi.
- Kartu menilai angkanya sendiri, sedangkan temuan PFxx ditulis terpisah pada "Temuan perhitungan (n)" supaya pembaca melihat sebabnya (bus KTP bertegangan wajar tetapi PF08 galat). Ini berbeda dengan label kanvas, yang memakai status terparah. Barisnya memakai `IssueRow(link=False)`: tanpa tautan dan tanpa sorotan saat melayang karena elemennya sudah terpilih. Pada tab Aliran daya klik baris temuan tetap membuka elemennya.
- Elemen tanpa hasil mendapat spanduk, bukan angka. `Overlay._missing` memilih sebab yang paling dekat: perhitungan diblokir (galat), belum beroperasi pada varian itu (offline), sudah pensiun (offline), berada pada pulau yang tidak terhitung (galat; untuk bus ditambah bahwa bebannya tidak terlayani), atau lainnya (waspada, mengarahkan ke tab Validasi). Batas tahunnya sama dengan `core.model.in_service` (`cod <= tahun < ret`) dan dijaga tes yang menyetarakan keduanya. Temuan pada elemen itu tetap ikut, misalnya PF01 pada saluran saat perhitungan diblokir dan PF07 pada bus di pulau yang gagal.
- Arah daya reaktif ditulis sendiri oleh `_q_flow`. Pada konvensi MATPOWER, P dan Q cabang bernilai "masuk ke cabang" pada tiap ujung. Ujung pengirim aktif adalah ujung dengan P terbesar, tetapi Q di ujung itu dapat negatif, artinya reaktif mengalir berlawanan dengan aktif: pada L-08 aktif 116 MW mengalir dari SE1 ke SGG sedangkan reaktif 14,3 Mvar mengalir dari SGG ke SE1. Tooltip saluran versi sebelumnya menulis |Q| searah aktif; kekeliruan itu ditemukan saat rincian ditulis dan sudah diperbaiki pada tooltip dan pada baris rincian. Nilai yang bulat ke nol pada satu desimal ditulis searah daya aktif.
- `PropertiesPage._sync_result` menggambar bagian ini pada widget tersendiri di antara isian dan "Terhubung ke", sehingga isian di atasnya tidak dibangun ulang dan ketikan yang belum disimpan tidak hilang saat hasil berganti. Isi yang tergambar dicatat sebagai kunci `(mode, detail)` dengan `mode` salah satu `none`, `fresh`, atau `stale` (dari `UiState.pf_status()`; jenis tanpa hasil selalu `none`), dan bagian itu digambar ulang hanya bila kuncinya berubah. `_build_selected` mereset kunci karena widget induknya baru. Hasil usang mengganti bagian itu dengan satu pesan (`DETAIL_STALE_TEXT`), hasil yang belum pernah dihitung tidak menampilkan apa pun, dan, seperti tabel, bagian ini mengikuti keabsahan hasil, bukan kapsul "Hasil". `detail` ikut menjadi kunci karena hasil baru dapat tiba tanpa panel sempat melihat keadaan usang (tingkat beban diganti lalu dihitung dalam satu putaran).
- Letaknya di bawah isian, sehingga pada tinggi minimum jendela (620 px) bagian ini berada di bawah lipatan dan perlu digulir. Urutan isian, hasil, lalu elemen terhubung dipertahankan karena menyunting adalah tugas utama panel ini; letak itu belum dinilai pengguna sungguhan.

Ekspor hasil:

- `engine/export.py` (tanpa Qt) menyusun tabel sebagai data lebih dulu: `result_tables(hasil, net)` mengembalikan `RTable` Bus, Saluran, Trafo, Pembangkit, Pulau, dan Temuan, masing-masing dengan `RCol(judul, desimal, lebar)` dan baris nilai mentah yang sudah dibulatkan. `summary_rows` menyusun lembar Ringkasan dari `present` (kartu, neraca, dasar perhitungan, asumsi), sehingga isinya sama dengan tab Aliran daya. `export_result_workbook` dan `export_result_csv` hanya menulis tabel itu, sehingga Excel dan CSV pasti memuat angka yang sama; tes membandingkan isi berkas dengan tabelnya sel demi sel.
- Arah dan besar aliran memakai `_q_flow` dan aturan ujung kirim yang sama dengan panel properti; tes memeriksa angka L-08 terhadap `Overlay.detail`, P kirim dikurangi P terima terhadap rugi, dan jumlah beban, pembangkitan, serta rugi per pulau terhadap lembar Pulau. Kolom P dan Q kedua ujung ditulis mentah (konvensi daya masuk ke cabang) supaya angka dapat ditelusuri ke `BranchResult`.
- Elemen tanpa hasil tetap mendapat baris, dengan kolom Keterangan dari `Overlay.detail(...).banner`, dan rating saluran rencana dihitung dari model (rating dikali sirkuit) supaya daftar rencana tetap lengkap.
- `check_current` menolak hasil yang `model_hash`-nya berbeda dari model (`StaleResultError`) sebelum berkas apa pun dibuat. Pemeriksaan ini sengaja diulang di engine walau antarmuka sudah meredupkan barisnya, karena berkas hasil harus selalu dapat ditelusuri ke model yang menghasilkannya. Tata letak tidak ikut sidik, jadi menggeser bus tidak menghalangi ekspor. Excel ditulis ke berkas sementara lalu diganti, sama seperti Simpan.
- Antarmuka: `EXPORT_ROWS` mendapat dua baris di akhir (indeks lama tidak bergeser), `export_rows(pf_status)` meredupkan keduanya dengan petunjuk `F5` bila hasil belum ada atau usang, dan bagian `popup` ikut ditandai kotor pada perubahan hasil dan model supaya popover yang sedang terbuka ikut berubah. `do_export` hanya membuka dialog bila hasil sah; `FileActions._result_guard` menangkap `StaleResultError` sebagai pesan di bilah status. Popover delapan baris setinggi 412 px dan muat pada tinggi jendela minimum (tes memeriksanya).
- Galat akhir iterasi pulau dibulatkan ke tiga angka penting dan ditulis dengan notasi ilmiah (`0.0E+00` pada Excel, `1,2e-12` pada CSV); tanpa pembulatan, bit terakhirnya bergeser saat bolak-balik lewat Excel.

## 4. Mesin hitung aliran daya

`nusagrid/engine/` menghitung aliran daya AC dari model `Network` pada satu varian tahun. Paket ini hanya bergantung pada numpy dan scipy (pandapower opsional); hasilnya berupa dataclass yang dapat diubah menjadi JSON (`dataclasses.asdict`). Antarmuka cukup memanggil `run_power_flow(net, year, PowerFlowOptions(...))`.

### 4.1 Jalur dan modul

```
Network + tahun varian + PowerFlowOptions
  -> convert.build_plan     asumsi, pembagian beban, pemilihan slack, satu kasus (PFCase) per pulau jaringan
  -> mesin.solve(PFCase)    native (Newton-Raphson) atau eksternal (pandapower): tegangan kompleks per bus
  -> postprocess.assemble   aliran cabang, rugi, pembebanan, penilaian, temuan, metadata -> PowerFlowResult
  -> present                kartu, neraca, baris pulau, spanduk, dasar perhitungan (teks untuk antarmuka)
  -> overlay                label bus, lokasi, saluran, dan trafo, kolom hasil tabel, dan rincian elemen (teks dan status untuk kanvas, tabel, dan panel properti)
  -> export                 tabel hasil per elemen untuk berkas Excel dan CSV
```

| Modul | Tugas |
|---|---|
| `schema.py` | `PFCase` (kasus netral: larik per bus dan per cabang dalam per-unit), `PowerFlowOptions`, `Limits`, `RawSolution`, struktur hasil (`PowerFlowResult` dan turunannya), `CaseError`, `EngineError` |
| `convert.py` | Seluruh asumsi pemodelan diterapkan di sini dan dicatat pada `Plan.assumptions`; menghasilkan temuan PF01 sampai PF06, PF09, PF18, PF19, PF20, PF21, dan PF23 |
| `admittance.py` | Matriks admitansi jarang dan aliran cabang (model pi, rumus yang sama dengan MATPOWER); dipakai bersama oleh solver dan pascaproses |
| `native.py` | `NativeEngine`: Newton-Raphson |
| `external.py` | `PandapowerEngine`: mesin utama bila pandapower terpasang |
| `pp_pf.py` | Pembangun jaringan pandapower per elemen dari `PFCase`, penyelesaian dengan batas Q, dan cek silang terhadap native |
| `postprocess.py` | Besaran turunan, penilaian terhadap batas, temuan PF07, PF08, PF10 sampai PF16, metadata, `model_hash` dan `electrical_dict` (isi listrik model tanpa tata letak) |
| `manager.py` | `ENGINES` (daftar mesin), `run_power_flow`, `engine_info`, `get_engine` |
| `present.py` | Model tampilan hasil untuk studi Aliran daya pada tab Analisis (tanpa Qt) |
| `overlay.py` | Model tampilan hasil per elemen untuk kanvas, tabel, dan panel properti (tanpa Qt): `Overlay`, `Tag`, `Detail`, `RESULT_COLS`, `table_cols`, `table_note` |
| `export.py` | Ekspor hasil (tanpa Qt): `result_tables`, `summary_rows`, `export_result_workbook`, `export_result_csv`, `StaleResultError` |

Prinsip Blueprint yang diterapkan: Engine Independence (solver hanya mengenal `PFCase`, sehingga mesin lain dapat dipasang tanpa menyentuh model atau antarmuka), Unified Data (satu model Network untuk validasi dan perhitungan), Reproducible Engineering (metadata pada 4.5), dan Validation First (data diperiksa sebelum dihitung; satu galat data memblokir seluruh perhitungan).

### 4.2 Asumsi pemodelan

Semuanya ditulis pada `Plan.assumptions`, disalin ke metadata hasil, dan ditampilkan pada tab Aliran daya. Kolom model yang baru bersifat opsional: kosong berarti perilaku lama atau nilai tipikal yang dicatat (PF18).

- Basis daya 100 MVA; basis tegangan tiap bus sama dengan tegangan nominalnya (kV desimal); solver bekerja dalam per-unit. Frekuensi 50 atau 60 Hz (`Network.f_hz`) dipakai untuk reaktansi kapasitansi saluran; nilai 50 tidak ditulis ke `to_dict()`.
- Saluran: R dan X per km dikali panjang lalu dibagi jumlah sirkuit; rating dikali jumlah sirkuit. Kapasitansi C (nF/km) dipakai bila terisi, sebagai pengisian saluran pada model pi (b); kosong berarti b = 0.
- Trafo: X = Vk % x basis daya / MVA trafo. R dari Vkr %; bila kosong dipakai `Typicals.trafo_vkr` = 0,3 % (dibatasi <= 0,5 x vk) dan pemakaiannya dicatat (PF18). Magnetisasi (Pfe, i0) masuk sebagai g dan b cabang (`PFCase.g`), bukan shunt bus, karena pandapower membagi magnetisasi sisi f dengan tap kuadrat. Rating belitan `kv_hv` dan `kv_lv` menentukan rasio; sisi tinggi mengikuti rating, dan bila `kv_hv` lebih kecil dari `kv_lv` muncul PF01. Tap tetap (sisi, posisi, langkah, netral) dan pergeseran fase dipakai; tap kosong berarti netral (rasio nominal). Ujung f cabang trafo pada `PFCase` adalah sisi tap.
- Beban berdaya konstan: P = P dasar x pertumbuhan varian x tingkat beban; Q dari faktor daya. Kapasitor menjadi shunt reaktif tetap pada busnya.
- Pembangkit: kapasitas tersedia = kapasitas x faktor ketersediaan jenis (`AVAIL_DEFAULT`: batubara 0,90; gas 0,90; diesel 0,85; hidro 0,80; biomassa 0,85; surya 0,60; angin 0,35; BESS 0,00; impor 1,00). Nilai ini ilustrasi, sama dengan rancangan workspace Analysis, dan dapat diubah lewat `PowerFlowOptions.availability`.
- Pembagian beban: keluaran tiap pembangkit = kapasitas tersedia x u, dengan u = min(1; beban pulau / jumlah kapasitas tersedia). `p` terjadwal pada pembangkit atau `PowerFlowOptions.dispatch` (`{id pembangkit: MW}`) menimpa pembagian itu untuk pembangkit di luar bus slack. `p` yang melebihi kapasitas memunculkan PF20.
- Satu bus slack per pulau jaringan: dipilih dari bus bertipe Slack pada pulau itu yang kapasitas tersedianya terbesar (seri: urutan model). Bus Slack lainnya dihitung sebagai PV bila ada pembangkit, atau PQ bila tidak (PF03). Slack menyerap rugi-rugi dan selisih daya.
- Bus PV memegang setpoint tegangan pembangkit (`vset`, bawaan `vm_setpoint` 1,01 pu); bila beberapa pembangkit pada satu bus berbeda `vset`, dipakai satu nilai dan muncul PF19. Bus PV tanpa pembangkit beroperasi dihitung sebagai PQ (PF04).
- Batas daya reaktif pembangkit (Q min dan Q maks) diberlakukan bawaan (`PowerFlowOptions.enforce_q_limits`, kapsul "Batas Q" pada halaman hasil). Bila kosong: mesin sinkron Qmax = Sn x sin(acos 0,85) dan Qmin = -0,3 x Sn; inverter (`solar`, `wind`, `bess`) +-0,33 x Sn; impor tanpa batas; Sn dari `pp_net.machine_sn`. Bus PV yang mentok pada batas menjadi PQ pada batas itu dan pembangkitnya dilaporkan lewat PF14. Batas Q diberlakukan oleh pandapower dan juga oleh mesin native (pengalihan PV ke PQ dengan pengembalian ke PV, paling banyak 10 putaran; bila tidak tuntas muncul PF24, bagian 22). Batas Q hanya berlaku untuk pembangkit pengatur di bus PV: pembangkit di bus slack atau bus beban tidak diberi batas (tabel pembangkit menulis "–"), tidak memakai daya pengenal tipikal untuk itu, dan tidak dicatat pada PF18 maupun asumsi. Tabel pembangkit mengurutkan pembangkit pada batas Q paling atas.
- Pembangkit pada bus PQ (misalnya PLTS) dihitung sebagai beban negatif pada faktor daya 1.
- Pulau jaringan adalah komponen terhubung dari elemen yang beroperasi pada varian itu (`core.validate.components`). Tiap pulau dihitung sendiri-sendiri, sehingga sistem yang terbelah tetap menghasilkan hasil sebagian.
- Batas penilaian (`Limits`, sama dengan rancangan Analysis): tegangan waspada di luar 0,95 sampai 1,05 pu dan galat di luar 0,90 sampai 1,10 pu; pembebanan waspada pada 80 persen rating dan galat pada 100 persen. Pada daftar temuan, tingkat waspada tampil sebagai peringatan. Batas tegangan per bus belum ada (rencana tahap berikutnya).

**Berubah sejak v0.1** (angka model contoh bergeser karena dua yang pertama; lihat 4.6):

- R trafo semula 0, kini tipikal 0,3 % bila Vkr kosong.
- Batas Q pembangkit semula tidak diberlakukan, kini diberlakukan bawaan.
- Pengisian saluran semula diabaikan, kini dipakai bila C terisi.
- Rasio trafo semula selalu nominal, kini mengikuti tap dan rating belitan; magnetisasi dan pergeseran fase juga dipakai.
- `p` terjadwal, setpoint tegangan, dan kV desimal kini dipakai.
- Model contoh bertambah kapasitor ilustrasi K-03 (GI Sanggau, 120 Mvar, COD 2020), K-04 (GI Ketapang 2, 40 Mvar, COD 2030), dan K-05 (GI Putussibau, 80 Mvar, COD 2032); tanpanya model contoh tak layak begitu batas Q diberlakukan.

### 4.2a Mesin utama dan cek silang

pandapower adalah mesin utama bila terpasang. `engine/pp_pf.py` membangun jaringan pandapower per elemen (bus, saluran, trafo, pembangkit, beban, shunt) dari `PFCase`, dengan `trafo_model="pi"`, `calculate_voltage_angles=True`, `numba=False`, dan `init="flat"`. Batas Q dan tap diberlakukan oleh pandapower. Pesan galat pandapower tidak pernah tampil mentah di kartu atau banner: antarmuka menerima PF07 yang diterjemahkan, dan pesan aslinya masuk log solver.

Mesin native (Newton-Raphson, bagian 4.3) berjalan sesudahnya sebagai cek silang pada kasus yang sama, dan menjadi mesin cadangan bila pandapower tidak terpasang. Cek silang lulus bila selisih tegangan |dV| <= 1e-6 pu dan selisih sudut <= 1e-4 derajat. Bila tidak cocok muncul PF15; bila cek silang tidak dapat dijalankan, rinciannya masuk log solver dan tidak pernah melempar galat. Baris "Cek silang" pada dasar perhitungan memuat hasilnya. Cek silang menyelesaikan kasus dengan tipe bus akhir pandapower (bus yang mentok menjadi PQ pada batas Q-nya), sehingga perbedaan logika pengalihan batas Q tidak dihitung sebagai selisih; bila native tidak konvergen, cek silang dilaporkan tidak cocok.

### 4.3 Solver native

- Persamaan: S = V conj(Ybus V); galat F = [Re(S - S_jadwal) di bus PV dan PQ; Im(S - S_jadwal) di bus PQ]. Koordinat polar, Jacobian analitik berbentuk matriks jarang, faktorisasi LU jarang (`scipy.sparse.linalg.splu`).
- Start datar: tegangan 1,0 pu pada bus PQ, setpoint pada bus PV dan referensi, sudut 0. Hasilnya deterministik.
- Toleransi bawaan 1e-8 pu (galat daya maksimum), 30 iterasi per strategi. Keduanya tercatat pada metadata dan dapat diubah lewat `PowerFlowOptions`.
- Strategi 1 memakai langkah Newton penuh. Bila tidak konvergen, strategi 2 mengulang dari start yang sama dengan langkah teredam (pencarian garis: langkah dibagi dua sampai galat turun secukupnya atau sampai 1/64) dan jatah iterasi dua kali lipat. Tiap strategi yang dicoba dicatat pada `solver_log`.
- Vonis konvergen adalah galat akhir <= toleransi, bukan sekadar berhentinya iterasi.
- Solver tidak melempar galat numerik. Jacobian singular (misalnya bus beban tanpa sambungan), langkah tak berhingga, dan keruntuhan tegangan dilaporkan sebagai kegagalan dengan alasannya; antarmuka menerimanya sebagai PF07 dengan bus tersangka (galat terbesar) dan hasil sebagian.

### 4.4 Status hasil dan kode temuan

`PowerFlowResult.status`:

| Status | Arti |
|---|---|
| `ok` | Setiap pulau yang punya beban atau pembangkit terhitung. Temuan atas hasil (PF08 dan PF10 sampai PF16) tidak mengubah status, jadi hasil `ok` tetap dapat memuat galat seperti defisit pada slack |
| `partial` | Sebagian pulau tidak terhitung (PF05, PF06, atau PF07). Angka ringkasan hanya untuk pulau terhitung; beban pulau lain dicatat pada `unserved_mw` dan busnya pada `unsolved_buses` |
| `blocked` | Ada galat data (PF01 atau PF02) atau tidak ada bus beroperasi; tidak ada yang dihitung |

Temuan memakai bentuk yang sama dengan temuan validasi (`core.validate.Issue` dan `Fix`), diurutkan dari yang terparah.

| Kode | Tingkat | Arti | Perbaikan satu klik |
|---|---|---|---|
| PF01 | galat | Data elemen belum lengkap atau tidak valid: impedansi, panjang, sirkuit, kapasitas, Vk %, faktor daya, atau acuan bus yang tidak dikenal; juga model tanpa bus beroperasi. Memblokir | `fillZ` (isi R dan X dari konduktor), `pf90` (faktor daya 0,90) |
| PF02 | galat | Tegangan saluran tidak sama dengan tegangan bus di ujungnya (basis per-unit tidak konsisten). Memblokir | `toTrafo` bila kedua bus berbeda tegangan, `kvToBus` bila tidak |
| PF03 | info | Bus bertipe Slack tambahan dihitung sebagai PV atau PQ | |
| PF04 | peringatan | Bus PV tanpa pembangkit beroperasi dihitung sebagai PQ | |
| PF05 | peringatan | Pulau yang punya pembangkit tetapi tanpa bus bertipe Slack tidak dihitung | `mkSlack` (jadikan bus dengan kapasitas tersedia terbesar sebagai slack) |
| PF06 | galat | Pulau berbeban tanpa pembangkit tidak dihitung | |
| PF07 | galat | Perhitungan tidak konvergen; menyebut bus dengan galat terbesar dan galat terakhir | |
| PF08 | galat | Defisit: bus slack harus menyuplai lebih dari kapasitas tersedianya (selisih lebih dari 0,5 MW) | |
| PF09 | peringatan | Elemen tidak ikut dihitung karena busnya baru beroperasi sesudah varian | |
| PF10 | peringatan atau galat | Tegangan bus di bawah batas | |
| PF11 | peringatan atau galat | Tegangan bus di atas batas | |
| PF12 | peringatan atau galat | Pembebanan saluran atau trafo mencapai 80 persen (peringatan) atau 100 persen rating (galat) | |
| PF13 | peringatan | Bus slack menyerap daya (selisih lebih dari 0,5 MW): jadwal pembangkit lain melebihi kebutuhan pulau | |
| PF14 | info | Pembangkit berada pada batas daya reaktif (Q min atau Q maks); bus PV-nya bertahan pada batas itu | |
| PF15 | peringatan | Cek silang antarmesin tidak cocok (di luar |dV| 1e-6 pu atau sudut 1e-4 derajat), atau tidak dapat dijalankan | |
| PF16 | peringatan | Kontrol otomatis tidak dijalankan: mesin native dipakai (pilihan pengguna atau pandapower tidak terpasang) sementara slack terdistribusi diminta dan datanya ada (OLTC dan shunt dijalankan mesin native) | |
| PF17 | peringatan | Kontrol mentok di batas, pita tegangan tidak tercapai: tap OLTC di tap min atau tap maks sementara tegangan bus kendali masih di luar pita, atau shunt terkendali di tingkat 0 atau tingkat penuh sementara tegangan bus shunt masih di luar pita (menyebut posisi tap atau tingkat, bus, dan tegangannya) | |
| PF18 | info | Nilai tipikal dipakai untuk data yang kosong (R trafo 0,3 %, batas Q), setara SC01 dan UB03. Bertingkat info, bukan peringatan, supaya model contoh tidak menimbulkan belasan peringatan yang menenggelamkan temuan nyata | |
| PF19 | peringatan | Pembangkit pada satu bus memiliki `vset` berbeda; satu nilai dipakai | |
| PF20 | peringatan | `p` terjadwal pembangkit melebihi kapasitasnya | |
| PF21 | peringatan | Data kontrol tidak lengkap atau tidak berlaku (mis. OLTC tanpa tap min/maks/langkah, pita tegangan terbalik, bus kendali bukan ujung trafo); kontrol itu dilewati dan hitungan memakai posisi tercatat. Hanya diperiksa untuk kontrol yang dijalankan (opsinya aktif dan mesinnya menjalankan kontrol itu: OLTC dan shunt di kedua mesin, slack terdistribusi hanya pandapower) | |
| PF22 | peringatan | Daya aktif pembangkit melebihi kapasitas setelah slack terdistribusi: P hasil lebih dari kapasitas (toleransi 1e-6 MW), termasuk pembangkit di bus slack; hanya bila slack terdistribusi benar-benar dijalankan dan hanya untuk pembangkit yang ikut (bus slack atau berbobot; P terjadwal pembangkit lain dilaporkan PF20) (menyebut P hasil, kapasitas, dan kelebihannya) | |
| PF23 | peringatan | Persentase beban ZIP tidak berlaku: impedansi atau arus konstan negatif, atau jumlah keduanya lebih dari 100 % (toleransi 1e-9). Beban itu dihitung sebagai daya konstan pada kedua mesin, sehingga native dan pandapower tetap sama; tidak bergantung pada opsi kontrol maupun mesin (menyebut kedua persentase) | |
| PF24 | peringatan | Batas Q pembangkit tidak tuntas diberlakukan: 10 putaran pengalihan PV ke PQ mesin native habis sementara masih ada bus yang melewati batas atau masih ditahan; satu temuan per pulau, menyebut bus dan jumlah putaran |
| PF25 | info | Mode Q diabaikan: PLTS/PLTB bermode Q (faktor daya atau Q(V)) berada di bus Slack atau PV dan mengikuti pengaturan tegangan |
| PF26 | peringatan | Q(V) tidak mencapai keadaan tetap: putaran Q(V) teredam (redaman 0,5, toleransi 0,01 Mvar) habis setelah 30 hitungan, atau satu hitungan di tengah putaran tidak konvergen; hasil konvergen terakhir dilaporkan, satu temuan per pulau |

PF14 sampai PF26 tidak termasuk pelanggaran. PF10 sampai PF12 disebut pelanggaran (`PowerFlowResult.violations()`); jumlahnya muncul pada kartu Pelanggaran. Pada model contoh varian 2026, PF08 muncul untuk dua pulau kecil (satu bus masing-masing) dan PF10 untuk GI Sintang; keduanya berasal dari data contoh yang ilustrasi, bukan dari kesalahan mesin.

### 4.5 Keterlacakan: metadata hasil

`PowerFlowResult.meta` mencatat apa yang diperlukan untuk menelusuri dan mengulang studi: `engine`, `engine_name`, `engine_version`, `solver`, `tolerance_pu`, `max_iter`, `base_mva`, `year`, `level`, `growth`, `options` (setpoint, ketersediaan, dispatch, batas), `assumptions`, `model_hash`, `timestamp` (UTC), `input_check` (jumlah temuan galat, peringatan, dan info pada data masukan), dan `engine_validation`.

`model_hash` adalah 12 karakter pertama SHA-256 dari JSON kanonik isi listrik model (`electrical_dict`): model yang sama menghasilkan sidik yang sama, dan sidik inilah yang dipakai antarmuka untuk menilai keusangan. Tata letak tidak ikut disidik (`LAYOUT_KEYS`: `x`, `y`, `w`, `site`, `lat`, `lon` pada bus; `ax`, `bx` pada saluran dan trafo), sehingga menggeser bus tidak membuat hasil usang; id, nama, dan semua nilai listrik tetap ikut. `engine_validation` (`ENGINE_VALIDATION` di `postprocess.py`) hanya boleh menyebut pengujian yang benar-benar ada; ubah bersama pengujiannya.

### 4.6 Bukti validasi

Kebenaran angka dijaga dari beberapa arah yang saling bebas, bukan hanya dari mesin itu sendiri:

- Rumus analitik: dua bus tanpa rugi (enam pasangan P dan Q), dua bus berrugi (keseimbangan daya), dan batas kemampuan penyaluran, termasuk pelaporan tidak konvergen di luar batas.
- Penyelesaian independen: persamaan aliran daya yang sama diselesaikan dengan `scipy.optimize.fsolve` untuk kasus lima bus dengan tap, pergeseran fase, dan shunt serta untuk keempat kasus acuan.
- Kasus acuan IEEE 9 bus (MATPOWER case9), WSCC 9 bus (setpoint buku teks), IEEE 14 bus, dan IEEE 30 bus, pada `tests/data/*.json`. Hasil acuannya (tegangan, daya slack, aliran cabang) dihitung oleh pandapower 3.5.6 dengan Newton-Raphson dan toleransi 1e-12, bukan oleh mesin NUSAGRID; tes membandingkan tegangan, daya slack, aliran cabang, dan keseimbangan daya sistem. Ditambah angka terbitan: IEEE 9 (rugi, daya slack, tegangan terendah), WSCC 9 (tegangan, sudut, dan daya generator versi buku teks), dan IEEE 14 (rugi dan daya slack). IEEE 14 dan 30 memuat trafo ber-tap, shunt, dan pengisian saluran, sehingga bagian solver itu teruji meski model Network belum memakainya.
- Pembanding silang langsung: pandapower adalah mesin utama dan native pembandingnya. Bila pandapower terpasang, tes membandingkan keduanya (tegangan dan sudut dalam batas cek silang) pada model contoh (tiga tahun), keempat kasus acuan, dan kasus lima bus, ditambah tes bahwa mesin melaporkan ketidakkonvergenan tanpa melempar galat (`tests/test_engine_run.py`, `tests/test_engine_pp_pf.py`); tes ini dilewati bila pandapower tidak ada, dan jumlahnya tidak dicatat di sini agar tidak usang. Pascaprosesnya sama, sehingga selisih hanya dapat berasal dari solver.
- Angka regresi model contoh (bawaan, mesin utama), hanya untuk mendeteksi perubahan tak sengaja (kebenarannya dijamin butir-butir di atas):

| Varian | Rugi (MW) | Tegangan minimum | Pembebanan maksimum | Pembangkitan (MW) |
|---|---|---|---|---|
| 2026 | 21,95 | 0,904 pu (GI Sintang) | 53,1 % (L-08) | 779,5 |
| 2030 | 21,61 | 0,898 pu (GI Sintang) | 47,6 % (L-08) | 949,6 |
| 2035 | 33,94 | 0,915 pu (GI Sintang) | 74,9 % (L-05) | 1229,3 |

Angka ini memakai R trafo tipikal 0,3 %. Dengan Vkr 0 (perilaku v0.1) angkanya 21,76; 21,46; dan 33,75 MW rugi, dan tes regresi masih mengulangnya lewat data model. Tiga kapasitor ilustrasi baru (K-03 sampai K-05) menjaga model contoh tetap layak setelah batas Q diberlakukan.

- Uji mutasi dilakukan sekali selama pengembangan dengan alat sementara yang tidak disimpan di repositori: 28 perubahan kecil yang sengaja dimasukkan ke mesin (misalnya rumus admitansi, vonis konvergensi, satuan sudut) seluruhnya membuat sedikitnya satu tes gagal. Dua di antaranya semula lolos (vonis konvergensi dan satuan sudut) dan menjadi alasan penambahan tes sifat dan tes sudut dalam derajat. Pada lapisan antarmuka 23 dari 24 perubahan terdeteksi; satu yang bertahan setara secara perilaku (pemetaan bagian `pf` pada `MainWindow._on_state` tidak diperlukan karena bagian yang tidak dikenal jatuh ke penggambaran penuh).
- Hasil per elemen (tampilan hasil, rincian untuk panel properti, ekspor hasil, sidik model, penentu hasil usang, dan penempat label) dijaga dengan alat yang disimpan di repositori, `tools/mutation_overlay.py`, bukan bagian dari rangkaian tes. Alat ini memuat 169 mutasi (77 pada `engine/overlay.py`, 10 pada sidik model dan penentu hasil usang, 54 pada antarmuka: 38 pada kanvas dan penempat label, 16 pada bagian hasil di panel properti, serta 28 pada ekspor hasil: 22 pada `engine/export.py` dan 6 pada menu Ekspor), masing-masing dijalankan pada salinan sementara proyek dengan tes yang relevan; mutasi panel properti hanya menjalankan tes bagian itu. Pada jalan terakhir atas kode akhir, 168 mutasi mati dan seluruh kegagalannya berupa kegagalan pernyataan, bukan galat sintaks atau impor (satu di antaranya `pytest.raises` yang tidak terpicu); satu mutasi (`U21`, calon letak label bus skematik yang menonjol keluar) lolos dan tercatat pada `EXPECTED_SURVIVORS` karena pengaruhnya hanya 1 sampai 7 px persegi, di bawah toleransi 12 px persegi pada tes. Dari 70 mutasi yang ditambahkan untuk rincian per elemen, 13 semula lolos dan menjadi alasan menambah atau memperkuat tes: nilai kartu daya reaktif pembangkit dan baris pembangkitan bus, bus yang hanya memiliki daya reaktif, batas tahun beroperasi dan pensiun, temuan yang melekat pada elemen tanpa hasil, tiga bagian logika sinkronisasi panel (bagian 10), pelepasan widget oleh `clear_layout`, posisi dua kartu, dan atribut tembus-tetikus pada baris temuan. Dari 28 mutasi ekspor, 2 semula lolos karena model contoh tidak memiliki kasusnya (saluran tanpa rating dan saluran rencana dua sirkuit) dan kini dijaga tes tersendiri. Kode keluar 0 bila setiap mutasi mati atau lolos tetapi tercatat, 1 bila ada yang lolos tanpa catatan, dan 2 bila potongan kode yang dimutasi tidak lagi ditemukan; satu jalan penuh memakan sekitar 16 menit (`--list` menampilkan daftar, dan kode mutasi dapat disebut satu per satu).

Membuat ulang data uji (hanya bila kasus acuan perlu diganti; butuh pandapower):

```bat
pip install pandapower==3.5.6
python tools\extract_ieee_cases.py
```

Data jaringan pada `tests/data` berasal dari kasus MATPOWER (lisensi BSD-3-Clause, hak cipta para penulis MATPOWER) yang dibawa `pandapower.networks`. Bila repositori ini didistribusikan, sertakan teks lisensi BSD-3-Clause itu bersama data uji.

### 4.7 Mesin lain

Mesin didaftarkan pada `ENGINES` dan harus memenuhi antarmuka kecil: atribut `id`, `name`, `version`, `solver`, serta `available()` dan `solve(case, tol, max_iter)` yang mengembalikan `RawSolution`. Pembangunan kasus dan pascaproses tetap dilakukan oleh kode bersama, sehingga mesin mana pun menghasilkan hasil berbentuk sama dan dicatat pada metadata. `engine_info()` mendaftar mesin beserta ketersediaannya pada komputer itu. Galat yang dilempar mesin dilaporkan sebagai PF07, tidak diteruskan ke antarmuka.

### 4.8 Hubung singkat (IEC 60909)

`engine/shortcircuit.py` menghitung arus hubung singkat awal Ik" untuk gangguan 3 fasa, 2 fasa, dan 1 fasa ke tanah di setiap bus, ditambah arus puncak ip dan arus termal Ith (durasi `tk_s`, bawaan 1 detik), kasus maksimum (c = 1,10) atau minimum. Sejak tahap 2 proyek 3, hitungan semua bus memakai mesin native (`engine/sc_native.py`); `pandapower.shortcircuit.calc_sc` hanya pembanding Ik" (bagian 20). Hasil IEC dilengkapi Ib, idc, dan Ib asimetris, dan pilihan Standar ANSI menambahkan hasil ANSI/IEEE C37 pendekatan (bagian 20). `PFCase` tidak dipakai karena hubung singkat memerlukan data per elemen (urutan nol, vector group, X"d).

Jalur: `convert._check_data` (data wajib; PF01 dan sejenisnya memblokir) → reduksi topologi `core.topology.reduce` (saklar) → komponen terhubung dari `validate.components` → per pulau `fault_case.build_fault_case` menyusun jaringan urutan 0/1/2 (ditambah jaringan metode C untuk κ dan idc, serta jaringan X dan R bila standar ANSI) → `sc_native.all_bus` dan `sc_native.breaking` (dan `sc_ansi.ansi_all_bus`) → `SCBusResult` per bus beserta temuan dan metadata (mesin, metode, kasus, standar, sidik model, asumsi). pandapower (`pp_net`, `calc_sc`) hanya cek silang Ik" per pulau (bagian 20.1).

Sumber arus hubung singkat menurut jenis pembangkit:

| Jenis | Model |
|---|---|
| `import` | Jaringan luar dengan Sk" maksimum dari kolom `Sk" jaringan luar (MVA)`, minimum 0,8 x maksimum, R/X 0,1, X0/X 1,0 |
| `solar`, `wind`, `bess` | Sumber arus k x arus pengenal (k = 1,2), tanpa kontribusi urutan nol |
| lainnya (mesin sinkron) | Power station unit IEC 60909: mesin dengan X"d pada bus terminal tersembunyi, ditambah trafo step-up tipikal YNd (Vk 12 %) yang ditanahkan di sisi jaringan. Trafo ini tidak ada pada model; tanpa trafo itu gangguan 1 fasa di 150 kV tidak punya jalur urutan nol dan hasilnya 0 kA |

Mesin native tidak memerlukan bus acuan: metode sumber tegangan ekuivalen IEC 60909 bekerja sama dengan atau tanpa jaringan luar. Hanya jaringan pandapower untuk cek silang yang memerlukan acuan; bila pulau tidak punya jaringan luar, mesin sinkron terbesar dijadikan acuan (`slack`) di sana, tanpa mengubah arus hubung singkat. Pulau tanpa sumber dilaporkan SC02 dan busnya tidak terhitung.

**Nilai tipikal.** Data yang dibutuhkan hubung singkat tetapi sering belum tersedia (X"d, daya pengenal mesin, Sk" jaringan luar, R0 dan X0 saluran, Vkr, Vk0, vector group trafo) boleh kosong. Data kosong diisi nilai tipikal dari `engine/typical.py` (`Typicals`, dapat diubah per studi). Setiap pemakaian dicatat per elemen (`TypicalLog`) dan dilaporkan sebagai temuan info SC01 yang menyebut data mana yang diisi, supaya engineer tahu angka mana yang harus diganti data pabrikan sebelum hasilnya dipakai. Daftar nilai tipikal juga masuk daftar asumsi hasil.

Kode temuan:

| Kode | Tingkat | Arti |
|---|---|---|
| SC01 | info | Elemen memakai nilai tipikal |
| SC02 | waspada | Pulau tanpa sumber arus hubung singkat; busnya tidak dihitung |
| SC03 | galat | Tugas pemutus bus melampaui rating (tugas IEC atau ANSI menurut standar terpilih; bagian 20.6) |
| SC04 | waspada | Tugas pemutus bus mendekati rating: 90 % atau lebih |
| SC05 | galat / waspada | Perhitungan gagal pada sebuah pulau (galat), atau sebagian tidak dapat dinilai: Ib/idc atau ANSI gagal pada pulau itu, atau tugas puncak tanpa ip (waspada; bagian 20.8) |
| SC06 | alarm | Data trafo tiga belitan tidak lengkap: pulau pada belitannya tidak dihitung (pengaman; PF01 sudah memblokir). Trafo tiga belitan berdata lengkap dihitung (bagian 19) |
| SC07 | waspada | Ik" native dan pandapower berselisih lebih dari 1 %: gangguan satu titik, dan hitungan semua bus (satu temuan per pulau, bagian 20.1) |
| SC08 | alarm | Gangguan satu titik: titik tidak dapat dihitung |
| SC09 | info | Gangguan satu titik: arus gangguan di bawah 0,1 kA |
| SC10 | waspada | Geser fasa trafo dalam loop tidak konsisten: gangguan satu titik, dan hitungan semua bus (satu temuan per pulau) |

Rasio Ik"2 / Ik"3 bernilai √3/2 = 0,866 bila semua sumber adalah sumber tegangan. Di bus dengan banyak inverter rasionya naik sampai sekitar 0,93 karena sumber arus menyumbang arus penuh juga pada gangguan 2 fasa, dan faktor koreksi mesin KG/KS menggeser rasio di dekat pembangkit. Itu perilaku standar, bukan galat.

ip dan Ith dihitung mesin native (bagian 20.2): ip dengan κ metode C (fc/f = 0,4) per titik gangguan, Ith = Ik"·√(m + n) dengan n = 1 (rumus gangguan jauh dari generator) dan m pada frekuensi sistem. Di dekat pembangkit Ith perkiraan; hal ini tercatat pada asumsi hasil.

### 4.9 Aliran daya tiga fasa tak seimbang

`engine/unbalanced.py` menghitung tegangan tiap fasa, ketidakseimbangan tegangan (VUF = |V2| / |V1|), arus fasa dan netral saluran, serta pembebanan per fasa. Rencana hitungnya sama dengan aliran daya seimbang (`convert.build_plan`): pulau, slack, tipe bus, pembagian beban pembangkit, pertumbuhan, dan tingkat beban. Bedanya hanya pada beban, yang dibagi per fasa menurut kolom `Fasa A (%)`, `Fasa B (%)`, `Fasa C (%)`; ketiganya kosong berarti seimbang. Karena itu, pada beban seimbang tegangan fasa A sama dengan hasil mesin native (selisih di bawah 1e-6 pu dan 1e-3 derajat pada ketiga varian, diuji).

Kode temuan: UB01 (galat, pembagian fasa tidak valid, perhitungan diblokir), UB02 (waspada, jumlah pembagian bukan 100 % dan dinormalkan), UB03 (info, nilai tipikal), UB04 (galat, tidak konvergen atau tidak ada penyelesaian pada sebuah pulau), UB05 (waspada, VUF di atas batas, bawaan 2 %), UB06 (tegangan fasa di luar batas), UB07 (pembebanan fasa), UB08 (info, jaringan urutan nol tanpa pentanahan; mesin native), UB09 (alarm, trafo tiga belitan belum didukung pada aliran daya tak seimbang: pulau yang memuatnya tidak dihitung; bagian 14).

Ada dua mesin: `run_unbalanced(..., engine="native")` (bawaan) dan `engine="pandapower"` (pembanding).

**Mesin native** (`engine/unbalanced_native.py`, tanpa pandapower):

- Newton-Raphson pada jaringan urutan positif, negatif, dan nol sekaligus. Yang dicari adalah tegangan kompleks ketiga urutan di setiap bus (koordinat kartesius). Persamaannya adalah KCL tiap bus dan tiap urutan; pengecualiannya urutan positif bus slack (V1 tetap) dan bus PV (P dan |V1| ditetapkan).
- Beban berdaya konstan per fasa (bintang ditanahkan) mengopel ketiga urutan: arus fasa i_p = conj(s_p / v_p).
- Jacobian analitik dengan turunan Wirtinger: dF/dV = Ybus tiap urutan, dan dF/dconj(V) berasal dari beban dan pembangkit bus PQ.
- Per-unit memakai basis tiga fasa dan tegangan fasa-netral, sehingga daya tiga fasa = V0 I0* + V1 I1* + V2 I2*.
- Iterasi dimulai dari penyelesaian aliran daya seimbang dan biasanya konvergen dalam 2 sampai 4 iterasi (sekitar 20 ms pada model contoh; pandapower 500 sampai 1800 ms).

Pemodelan jaringan urutan pada mesin native:

| Elemen | Urutan positif dan negatif | Urutan nol |
|---|---|---|
| Saluran, trafo | Ybus aliran daya seimbang (`PFCase`). Urutan negatif sama, kecuali geser fasa trafo berlawanan tanda (Dyn11: urutan positif −30°, urutan negatif +30°) | Saluran: R0, X0 dari data atau 3 x Z1. Trafo: model T urutan nol yang sama dengan pandapower dan hubung singkat, yaitu Zk0 (Vk0, Vkr0) dibagi `si0_hv_partial` (0,9) ke sisi HV dan sisanya ke LV, dengan magnetisasi urutan nol Zm0 = `mag0` (100 %) x \|Zk0\| ke tanah di titik tengah. YNyn: T diubah ke pi; YNd: dari HV terlihat Z_hv + (Z_lv // Zm0); Dyn: dari LV terlihat Z_lv + (Z_hv // Zm0); lainnya terbuka |
| Mesin sinkron | Bus slack atau PV memegang V1; jalur urutan negatif X2 = X"d + Vk trafo step-up tipikal | Trafo step-up YNd tipikal: Z0 = Vk trafo step-up |
| Jaringan luar | Jalur urutan negatif \|Z1\| = 1,1 x Un² / Sk", R/X 0,1 | X0 = X1, R0 = 0,1 X0 |
| Inverter (PLTS, PLTB, BESS) | Arus urutan positif conj(S / V1) saja | Tidak ada |
| Kapasitor | Shunt pada kedua urutan | Bintang tak ditanahkan: tidak ada |

Bagian jaringan urutan nol yang tidak punya jalur ke tanah (misalnya di belakang belitan delta) diberi V0 = 0. Beban di sana dihitung sebagai bintang tak ditanahkan (tanpa arus urutan nol, daya total tetap) dan dilaporkan dengan UB08.

**Kontinuasi dan batas runtuh tegangan.** Bila Newton langsung gagal, beban ditulis s(λ) = s_seimbang + λ (s − s_seimbang), lalu λ dinaikkan dari 0 dengan langkah adaptif. Mencapai λ = 1 berarti penyelesaiannya sah. Berhenti di λ < 1 berarti titik yang diminta tidak mempunyai penyelesaian: fasa terberat melewati titik runtuh tegangannya. Temuan UB04 lalu menyebut λ terbesar dan tegangan fasa terendah pada batas itu.

Kesimpulan ini diperiksa pada model contoh 2026, beban 80 %, beban stg 45/30/25 %. Kepekaan tegangan terhadap λ naik tanpa batas (dari 0,21 di λ = 0 sampai 9,7 di λ = 0,905) dan fasa A stg turun ke 0,63 pu. Itu bentuk kurva hidung, jadi titik itu memang tidak punya penyelesaian; tidak ada solver yang dapat menemukannya.

Kasus yang ditolak pandapower tetapi diselesaikan mesin native, semuanya pada model contoh 2026:

| Beban | Pembagian fasa |
|---|---|
| sgg 100 % | 45/30/25 |
| pnk 100 % | 45/30/25 dan 60/25/15 |
| sgg 80 % | 60/25/15 |

**Pembebanan fasa** berbasis arus: arus fasa terbesar dari kedua ujung dibagi arus pengenal pada tegangan nominal (rating MVA / (√3 kV)). Aliran daya seimbang memakai |S| / rating, jadi kedua angka berbeda sebesar faktor tegangan bus (sekitar 1 % pada 1,01 pu). Untuk batas termal per fasa, arus adalah ukuran yang benar.

**Pengujian mesin native** (`tests/test_engine_unbalanced.py`):

1. Beban seimbang sama dengan mesin native: tegangan, sudut, rugi, dan pembebanan.
2. Hukum Kirchhoff per fasa. Matriks impedansi fasa dibangun di tes dengan Zs = (Z0 + 2 Z1)/3 dan Zm = (Z0 − Z1)/3, terpisah dari kode urutan mesin. KCL diperiksa di setiap bus dan fasa beserta syarat slack, PV, inverter, dan jalur sumber; galat di bawah 1e-7 pu.
3. Sama dengan pandapower `runpp_3ph` pada jaringan yang dimodelkan sama persis (jaringan luar, saluran, beban tak seimbang): tegangan dalam 1e-6 pu, arus fasa dan netral, serta rugi.

Uji mutasi pada 14 mutan memastikan tes menangkap kesalahan pada urutan Fortescue, faktor c, X2 mesin, Z0 trafo, sisi pentanahan YNd, injeksi inverter, skala daya beban, Jacobian, dan pembebanan. Dua mutan yang lolos tidak mengubah hasil (setara).

**Mesin pandapower** (pembanding). Perilaku pandapower 3.5.6 yang ditangani, masing-masing dijaga tes:

| Perilaku `runpp_3ph` | Penanganan |
|---|---|
| Beban pada bus jaringan luar (slack) atau bus generator (PV): beban asimetris diabaikan, beban simetris terhitung berlipat | Beban dan shunt pada bus itu dipasang di bus bantu yang terhubung lewat impedansi 1e-5 pu (`AUX_Z_PU`); galat tegangannya berorde 1e-5 pu |
| `sgen` biasa diabaikan | Pembangkit bus PQ memakai `asymmetric_sgen` dengan daya dibagi rata tiga fasa |
| Hanya jaringan luar yang punya impedansi urutan negatif; generator pada bus PV tidak, sehingga semua arus tak seimbang kembali ke slack, VUF di dekat pembangkit terlalu besar, dan iterasi mudah divergen | Mesin sinkron pada bus PV diberi reaktor shunt sebesar Sk" mesin (X2 = X"d + Vk trafo step-up, `X2_SHUNT`). Pada urutan positif daya reaktifnya dipasok generator yang memegang tegangan bus, jadi hasil seimbang tidak berubah; pada urutan negatif reaktor itu menjadi X2 mesin. Inverter tidak diberi jalur karena menginjeksi arus seimbang |
| Dapat menandai `converged` padahal semua tegangan NaN, atau konvergen ke titik tak fisik (pada model contoh dengan vset 1,035 di SGK, bus SE1 sekitar 0 pu sementara mesin native konvergen ke 0,90 pu) | Tegangan fasa yang tidak berhingga atau di luar 0,5 sampai 1,5 pu (`PLAUSIBLE_VM_PU`) pada bus model diperlakukan sebagai tidak konvergen (UB04, "hasil tidak wajar"). Pesan asli pandapower hanya masuk log pulau, tidak ke temuan |
| Pulau satu bus tanpa cabang gagal ("zero-size array") | Pulau seperti itu diberi hasil langsung: tegangan setpoint, VUF 0 |

Iterasi luar urutan positif, negatif, dan nol pandapower tetap dapat divergen pada titik operasi yang tertekan walaupun penyelesaiannya ada (lihat tabel kasus di atas). Itulah alasan mesin native menjadi bawaan. Pada jaringan dengan satu sumber (jaringan luar) kedua mesin sama sampai sekitar 1e-8 pu, termasuk trafo Dyn dan YNyn dan trafo bergeser fasa dengan beban tak seimbang (diuji). Sebelumnya mesin native mengabaikan magnetisasi urutan nol trafo dan memakai geser fasa yang sama pada urutan negatif; selisihnya sampai 7e-2 pu pada YNyn. Pada model contoh hasil kedua mesin masih berbeda sedikit (VUF sekitar 1 sampai 2 % relatif) karena pemodelan sumbernya tidak sama: pandapower memakai sgen per fasa, reaktor `X2_SHUNT`, dan sumber ekuivalen di slack, sedangkan native memakai arus urutan positif inverter dan jalur sumber per pembangkit.

### 4.10 Tampilan hubung singkat dan tak seimbang

**Tempat.** Panel kanan selebar 380 px sudah penuh oleh empat tab, jadi tab ketiga diganti nama dari "Aliran daya" menjadi "Analisis" dan memuat pemilih studi (tiga kapsul: Aliran daya, Hubung singkat, Tak seimbang). Kunci tab tetap `pf` supaya `rtab` dan kode yang memanggilnya tidak berubah; studi yang tampil disimpan di `UiState.study`. Setiap studi punya halaman sendiri (`PowerFlowPage`, `ShortCircuitPage`, `UnbalancedPage`) dengan pemilih studi di puncaknya, satu baris pilihan (tingkat beban atau kasus), isi bergulir, dan tombol hitung di kaki. `ShortCircuitPage` dan `UnbalancedPage` turunan `StudyPage`.

**Keadaan dan keusangan.** `UiState` menyimpan `sc_result` dan `ub_result` di samping `pf_result`, masing-masing dengan pilihannya sendiri (`sc_case`, `ub_level`; tingkat beban tak seimbang sengaja terpisah dari aliran daya agar mencoba satu studi tidak membuat studi lain usang). `sc_status()` dan `ub_status()` memakai aturan yang sama dengan `pf_status()`: segar bila varian, pilihan, dan `model_hash` sama. `F5` dan tombol "Hitung ulang" pada bilah kanvas memanggil `run_study()`, yang menghitung studi terpilih.

**Kanvas.** `UiState.canvas_view()` mengembalikan indeks hasil studi terpilih yang masih sah. `ScOverlay` dan `UbOverlay` (`engine/present_study.py`) punya antarmuka yang sama dengan `Overlay` aliran daya (`bus`, `site`, `branch`, `bus_status`, `branch_status`), sehingga skematik dan peta tidak perlu tahu studi mana yang digambar. Label tanpa arah (`Tag.forward` None) digambar tanpa panah. Tabel data dan bagian hasil pada panel properti tetap memakai hasil aliran daya (`pf_view`), karena kolom dan rinciannya dirancang untuk besaran aliran daya.

| Studi | Label bus | Label cabang |
|---|---|---|
| Hubung singkat, semua bus | IEC: arus terbesar dan jenis gangguannya, `12,9 kA 1F`; ANSI: I interrupting, `11,3 kA int`; status menurut tugas pemutus terburuk | tidak ada |
| Hubung singkat, satu titik | tegangan fasa terendah, `V min 0,38 pu` | arus fasa terbesar, `2,15 kA`; gangguan tanah `3I0 1,20 kA` (bagian 19) |
| Tak seimbang | fasa dan tegangan terendah lalu VUF, `A 0,878 pu · 3,2 %` | fasa dan pembebanan terbesar, `A 45 %`; tanpa rating: arus fasa terbesar dalam kA |

**Tabel hasil.** Hasil per bus dan per cabang ditampilkan sebagai tabel ringkas (`TableHead`, `TableRowW`) yang isinya disusun `present_study` sebagai `Table` (kolom, baris, sel bertatus). Lebar kolom angka tetap (42 sampai 58 px) dan kolom nama mengisi sisa, supaya muat pada panel 380 px. Baris bermasalah diberi glif status di depan nama dan sel penyebabnya diberi latar status; glif digambar, bukan karakter ✖ atau ▲, karena fon sans tidak memuat karakter itu pada semua sistem. Status sel tegangan fasa diambil dari temuan UB06 bus itu, bukan dari status bus, supaya bus yang hanya melanggar VUF tidak menandai sel tegangannya. Tabel dibatasi 80 baris yang digambar.

**Data dari panel properti.** Kapasitas pemutus bus (`ib`) dan pembagian fasa beban (`pa`, `pb`, `pc`) ditambahkan ke `viewmodel.SPEC`, sehingga dapat diisi tanpa Excel. Data urutan nol, vector group, dan X"d belum, karena jumlahnya banyak dan nilai tipikalnya sudah dilaporkan.

**Ekspor.** `engine/export_study.py` menyusun tabel dengan `RCol` dan `RTable` dari `engine/export.py` dan menulisnya dengan `write_workbook`, penulis yang sama dengan ekspor hasil aliran daya (dipisahkan dari `export_result_workbook` untuk keperluan ini). Popover Ekspor hanya mendapat satu baris baru, "Hasil studi lain (.xlsx)", yang mengikuti studi terpilih: sepuluh baris tidak muat pada tinggi jendela minimum. (Proyek 2 tahap 4 menambah baris kesepuluh, "KML (Google Earth)", dan membuat baris popover dapat digulir bila tidak muat; bagian 18.)

## 5. Yang dijaga pengujian

Pengujian dijalankan tanpa layar (`QT_QPA_PLATFORM=offscreen`, ditetapkan di `tests/conftest.py`). Jumlahnya tertera di `README.md`.

| Berkas | Yang dijamin |
|---|---|
| `test_fmt.py` | Format angka Indonesia (`fm`) dan pembacaan angka (`parse_num`) sama dengan prototipe, kecuali tiga masukan di `DEVIASI_PARSE` |
| `test_validate.py` | Model contoh, semua kasus uji, dan ketiga tahun menghasilkan temuan dan komponen yang sama dengan prototipe; semua aturan V01 sampai V12 tercakup; hitungan model contoh tidak berubah: 2026 `{V08: 1, V09: 2, V12: 1}`, 2030 `{V08: 1, V09: 1, V12: 1}`, 2035 `{V08: 1}`; lencana toolbar pada 2026 adalah satu peringatan |
| `test_document.py` | Tambah bus dan saluran, urungkan dan ulangi dengan batas 40, nilai tidak valid tidak mengubah apa pun, sembilan perbaikan cepat benar-benar menghilangkan temuan |
| `test_excel_io.py` | Excel dan CSV bolak-balik tanpa kehilangan data, kolom dikenali dari judul, baris bermasalah dicatat dan dilewati, berkas bukan templat ditolak |
| `test_viewmodel.py` | Ringkasan, urutan tabel, deskripsi properti, dan pohon model sama dengan pratinjau rancangan |
| `test_engine_solver.py` | Validasi `PFCase`; Ybus jarang sama dengan rakitan padat; rumus analitik dua bus dan batas penyaluran; penyelesaian independen `fsolve`; kasus acuan IEEE 9, WSCC 9, IEEE 14, dan IEEE 30 terhadap hasil pandapower; bentuk khusus (satu bus, tanpa PV, tanpa PQ, Jacobian singular); determinisme; vonis konvergensi sejalan dengan galat dan toleransi; strategi teredam |
| `test_engine_convert.py` | Impedansi per-unit sama dengan nilai tampilan, sirkuit paralel, tipe bus dan setpoint, beban, kapasitor, pembagian pro rata, dispatch pengguna, pemilihan slack, PF01 sampai PF06 dan PF09 beserta perbaikan satu klik, elemen rencana dan pensiun |
| `test_engine_run.py` | Seluruh jalur pada model contoh tiga tahun (neraca, angka regresi, sudut dalam derajat), metadata dan `model_hash`, PF07, PF08, PF10 sampai PF13 beserta ambangnya, daftar dan pemilihan mesin, mesin kustom, pembanding silang pandapower (dilewati bila tidak terpasang) |
| `test_engine_shortcircuit.py` | Hubung singkat terhadap rumus IEC 60909 yang dihitung tangan (jaringan luar sendiri; lewat saluran untuk 3, 2, dan 1 fasa; data urutan nol saluran); power station unit memberi arus 1 fasa; sumbangan inverter; model contoh tiga varian (semua bus terhitung, rasio 2 fasa, ip dan Ith, model tidak berubah); SC01 sesuai daftar nilai tipikal; kasus minimum lebih kecil; SC02 sampai SC04; data kurang memblokir; pilihan tidak valid; kolom baru tidak mengubah kamus model; kolom baru bertahan bolak-balik Excel. Dilewati bila pandapower tidak terpasang |
| `test_fault_case.py`, `test_fault_native.py`, `test_engine_fault.py` | Gangguan satu titik: impedansi jaringan urutan sama dengan pandapower (termasuk C0, netral, trafo tiga belitan), rumus empat jenis gangguan dan KCL di titik gangguan, jaringan tanpa jalur urutan nol, sumber arus, geser fasa konsisten dan tidak, pecahan saluran dan sirkuit, kecocokan dengan pandapower pada model contoh, pulau hanya inverter, titik tidak beroperasi, bus tergabung saklar, arah cabang, model tidak berubah, kinerja 2.000 bus (lambat) |
| `test_engine_unbalanced.py` | Kedua mesin: beban seimbang sama dengan aliran daya seimbang native (tegangan, sudut, rugi, pembebanan); mesin native: hukum Kirchhoff per fasa dengan matriks impedansi fasa yang dibangun di tes, sama dengan pandapower pada jaringan yang dimodelkan sama, kasus yang gagal di pandapower, arah fisis beban tak seimbang, mesin sinkron meredam dan inverter tidak, batas runtuh tegangan lewat kontinuasi (UB04 dengan λ dan tegangan fasa), vector group dan pentanahan urutan nol (UB08), pembebanan trafo YNd dari kedua sisi, UB01 dan UB02, pulau satu bus; dua perilaku pandapower yang menjadi alasan workaround. Tes pandapower dilewati bila tidak terpasang |
| `test_engine_present.py` | Kartu, neraca, baris pulau, spanduk, kalimat status, keusangan, dan dasar perhitungan |
| `test_engine_present_study.py` | Hubung singkat dan tak seimbang tanpa layar: kartu (termasuk beban pemutus yang belum dinilai), urutan dan tanda sel tabel, label kanvas dan lokasi, pulau tanpa sumber, kalimat status, spanduk, dasar perhitungan, keusangan; cabang tanpa rating tanpa persen palsu; pulau gagal dan pembagian fasa tidak valid; ekspor Excel (satu baris per bus dan cabang, ringkasan, penolakan hasil usang). Bagian hubung singkat dilewati bila pandapower tidak terpasang |
| `test_engine_overlay.py` | Label bus, lokasi, saluran, dan trafo (teks, arah, status, tooltip); status terparah antara batas dan temuan PFxx; elemen tanpa hasil tidak berlabel; kolom hasil tabel dan nilai urutnya; catatan tabel; rincian hasil untuk panel properti (kartu, baris, spanduk elemen tanpa hasil, temuan, batas tahun beroperasi dan pensiun, arah daya reaktif); sidik model tidak peka tata letak tetapi peka nama dan nilai listrik |
| `test_engine_export.py` | Ekspor hasil: satu baris per elemen termasuk yang tanpa hasil (keterangan sama dengan panel properti), angka L-08 sama dengan panel, arah aktif dan reaktif, P kirim dikurangi P terima sama dengan rugi, neraca per pulau, pulau gagal dan hasil diblokir, saluran tanpa rating dan rencana dua sirkuit, hasil usang ditolak tanpa berkas, ringkasan, angka CSV, isi Excel dan CSV sama dengan tabel |
| `test_ui.py` | Klik dan ketikan sungguhan dikirim ke widget dan hasilnya dibaca dari model; juga geometri tabel, ukuran minimum jendela, dan perilaku pada lebar sempit |
| `test_ui_powerflow.py` | Studi Aliran daya pada tab Analisis: tombol dan `F5`, kartu dan neraca, lencana, keusangan saat model, varian, atau tingkat beban berubah dan pulih lewat urungkan, blokir dan perbaikan satu klik, klik baris pulau dan temuan, batas baris temuan, kedua tema |
| `test_ui_overlay.py` | Label hasil pada skematik dan peta (jumlah, teks, nada, klik memilih elemen, tooltip), kapsul "Hasil", keusangan dan bilah peringatan, kolom hasil tabel dan urutannya, bilah judul kanvas dan `Elided`, penempat label (`Occupancy`: denda, calon, batas, ingatan, pembanding brute force), tidak ada label yang saling menimpa pada tiga varian, dan anggaran tabrakan pada tata letak padat yang dibangkitkan `crowd_cases.py`; bagian Hasil aliran daya pada panel properti (kartu, baris, dan temuan menurut jenis elemen, spanduk elemen tanpa hasil, pesan usang dan pemulihannya, isian yang tidak dibangun ulang, gambar ulang hanya bila isi berubah, tema gelap) |
| `test_ui_studies.py` | Tab Analisis: pemilih studi dan halaman yang tampil, tombol hitung dan `F5` untuk studi terpilih, kartu dan baris tabel, klik baris memilih elemen, keusangan saat kasus atau tingkat beban berubah beserta bilah kanvas, label hasil kanvas menurut studi, lencana tab, isian kapasitas pemutus dan fasa beban dari panel properti, blokir pembagian fasa tidak valid, tanpa pandapower, baris ekspor dan berkasnya, kedua tema |
| `test_ui_result_export.py` | Baris ekspor hasil pada popover mengikuti keabsahan hasil (juga saat popover terbuka), muat pada ukuran minimum, dialog hanya dibuka bila hasil sah, nama berkas bawaan, berkas Excel dan CSV dari menu, batal, penolakan hasil usang, jalur gagal, geser bus tidak menghalangi |

Bagian yang tidak memerlukan Qt dapat dijalankan sendiri, misalnya pada lingkungan tanpa PySide6:

```bat
python -m pytest tests -q --ignore=tests/test_ui.py --ignore=tests/test_ui_powerflow.py --ignore=tests/test_ui_overlay.py --ignore=tests/test_ui_result_export.py --ignore=tests/test_ui_studies.py
```

Acuan prototipe disimpan sebagai `tests/golden/network_golden.json`, dihasilkan dari kode prototipe sendiri (`tests/golden/prototype_model.js`), bukan ditulis tangan. Untuk membuatnya ulang (hanya perlu bila model prototipe berubah; butuh Node.js):

```bat
cd tests\golden
node gen_golden.js > network_golden.json
```

Pengujian negatif sebaiknya dilakukan setiap kali menambah pengujian regresi: matikan perbaikannya sebentar dan pastikan pengujiannya benar-benar gagal. Hapus semua folder `__pycache__` setiap kali berkas diubah lalu dipulihkan, karena Python mencocokkan `.pyc` dengan ukuran dan waktu ubah (dalam detik), dan dua penyuntingan berukuran sama dalam detik yang sama dapat meninggalkan `.pyc` basi yang membuat pengujian tampak gagal atau lolos secara keliru.

## 6. Ukuran jendela

Rancangan hanya menggambar 1440 x 900 px; untuk layar lain Panduan UI hanya memberi rekomendasi (rel ikon 48 px dan laci untuk panel kanan; panel tengah tidak boleh di bawah 640 px). Rel dan laci belum dibuat, sehingga aplikasi menetapkan batas bawah:

- Minimum jendela 1280 x 620 px (`MIN_W`, `MIN_H` di `ui/main_window.py`). Dengan panel samping 248 dan 380 px, panel tengah 652 px, di atas batas 640 px.
- Header membutuhkan sekitar 1216 px dengan teks konteks contoh. Toolbar membutuhkan 1264 px (lencana "Valid"), dan sekitar 1310 sampai 1320 px bila lencana penuh seperti "1 peringatan" atau "12 peringatan". Di bawah lebar penuh itu lencana validasi diringkas menjadi angkanya saja (warna tetap, teks lengkap menjadi tooltip), sehingga toolbar turun ke 1237 sampai 1244 px.
- Konteks header berasal dari judul dokumen yang diimpor (data pengguna). Judul panjang dipotong dengan elipsis dan tidak pernah menimpa daftar modul.
- Ukuran awal 1440 x 900 px, dikecilkan agar muat di area layar yang tersedia (`fit_to_screen` di `app.py`, hanya dipanggil dari `main`, tidak dari konstruktor jendela, supaya pengujian tetap memakai ukuran baku).
- Pada 1280 px tabel tanpa kolom hasil tidak menggulir: kolom tetap menyusut sampai batas minimum yang diukur dari isinya, dan angka yang masih tidak muat dikecilkan hurufnya sebelum dipotong. Nama yang terpotong dapat dibaca lengkap lewat tooltip.
- Sesudah aliran daya dihitung, dua kolom hasil membuat jumlah lebar minimum kolom melebihi lebar tabel pada 1280 px, sehingga tabel menggulir mendatar: Bus 3 px, Pembangkit 25 px, Trafo 85 px, dan Saluran 140 px (diukur pada viewport 618 px, Pembangkit 606 px). Kolom hasil tidak dapat dipangkas lagi tanpa memotong angka. Layar 1920 px dengan penskalaan 150 persen setara 1280 px. Pada 1440 px tidak ada yang menggulir.

Layar yang lebih sempit dari 1280 px logis (misalnya 1920 px dengan penskalaan Windows 175 persen, yang setara 1097 px) belum didukung: jendela akan lebih lebar daripada layar. Rel ikon dan laci dari Panduan UI diperlukan untuk itu.

## 7. Penyimpangan yang disengaja dari prototipe

| Hal | Prototipe | Aplikasi | Alasan |
|---|---|---|---|
| Pembacaan `0.119`, `0.001`, `00.123` | Dibaca 119, 1, 123 (dianggap pemisah ribuan) | Dibaca 0,119; 0,001; 0,123 | Angka berawalan nol dengan titik hampir pasti desimal (mis. impedansi saluran dari Excel berlokal AS). Tercatat di `DEVIASI_PARSE` |
| Lebar kolom Saluran, Trafo, Pembangkit | Lebar tetap rancangan | Enam kolom dilebarkan, dengan penyusutan adaptif dan huruf angka yang mengecil | Angka seperti "133,8" terpotong menjadi "13..." pada lebar rancangan; memotong angka menyesatkan |
| Lencana toolbar saat sempit | Tidak digambar | Hanya angka, teks lengkap pada tooltip | Lihat bagian 6 |
| Legenda saat sempit | Dipotong (`overflow: hidden`), "Rencana" menjadi "R" | Butir turun ke baris kedua, tinggi legenda bertambah | Tidak ada butir yang boleh hilang. Pada 1440 px tetap satu baris 35 px |
| Status bar | "Disimpan <jam tetap>" sejak awal | "Belum disimpan" sampai penyimpanan pertama; sesudahnya "Disimpan hh:mm" dan "(ada perubahan)" seperti prototipe | Aplikasi nyata belum punya berkas sebelum disimpan |
| Bus berstatus rencana yang juga galat atau peringatan | Kedua kelas dipasang: latar galat atau peringatan (CSS terakhir menang) ditambah cincin abu-abu tipis dari gaya rencana | Hanya gaya galat atau peringatan, tanpa cincin rencana | Satu keadaan per bus pada kanvas; temuan validasi tidak boleh tersamar. Pada data contoh kasus ini tidak muncul |
| Peta | Dipotong tanpa bilah gulir | Toleransi 12 px (`overflow_tolerance`) sebelum bilah gulir muncul | Elemen yang menjorok sedikit tidak memunculkan bilah gulir |

Pratinjau gambar rancangan dibuat dengan font cadangan, sehingga pencocokan piksel dengan aplikasi (yang memakai Plus Jakarta Sans sungguhan) memiliki toleransi sekitar 1 px.

## 8. Keterbatasan yang diketahui

- Hanya modul Network. Tujuh modul lain ada pada tab header tetapi hanya menampilkan pesan di status bar.
- Mesin hitung mencakup aliran daya AC, hubung singkat IEC 60909 (bagian 4.8), dan aliran daya tiga fasa tak seimbang (bagian 4.9). Keduanya punya halaman pada tab Analisis, label hasil kanvas, dan ekspor Excel (bagian 4.10); belum ada ekspor CSV-nya, dan tabel data serta panel properti hanya menampilkan hasil aliran daya. Deret waktu (aliran daya per jam) dibahas di bagian 22 sampai 24. Kapasitas tampung dibahas di bagian 26. Kontingensi N-1, aliran daya optimal, dan studi lain belum ada.
- Hubung singkat dan aliran daya tak seimbang memakai nilai tipikal bila data peralatan kosong (ditandai SC01 dan UB03). Model contoh belum punya data itu, jadi semua angkanya bergantung pada nilai tipikal. Aliran daya tak seimbang memakai geser fasa trafo dan kapasitansi saluran pada urutan positif dan negatif, tetapi belum memodelkan beban terhubung delta; beban selalu bintang berdaya konstan (bagian 4.9).
- Pemodelan aliran daya (bagian 4.2) memakai kapasitansi saluran, R dan magnetisasi trafo, tap tetap, rating belitan, geser fasa, setpoint tegangan, dan batas Q pembangkit. Beban ZIP, OLTC, shunt terkendali, dan slack terdistribusi (bagian 13) serta saklar dan trafo tiga belitan (bagian 14) menyusul pada tahap 3 dan 4. Trafo tiga belitan dihitung pada aliran daya dan hubung singkat (bagian 19), belum pada aliran daya tak seimbang (UB09). Model contoh belum punya data kapasitansi, R trafo, maupun batas Q, jadi angkanya memakai nilai tipikal (PF18).
- Hubung singkat: tanpa kopling bersama antarsirkuit paralel, busur api, dan sumbangan motor; pulau yang hanya berisi inverter tidak dapat dihitung; ip dan Ith tidak ada pada pulau yang dihitung mesin native (bagian 19).
- Faktor ketersediaan, setpoint 1,01 pu, serta batas tegangan dan pembebanan adalah nilai ilustrasi. Antarmuka baru mengizinkan memilih tingkat beban (100, 80, 60 persen); nilai lain hanya dapat diubah lewat `PowerFlowOptions` dari kode.
- Perhitungan dan penggambaran hasil berjalan di utas antarmuka, jadi selama itu jendela tidak menanggapi. Waktu muat pandapower (2 sampai 5 detik) tidak lagi jatuh pada hitungan pertama: `app.warm_engines` memuatnya di utas latar saat aplikasi dibuka; aliran daya 2.000 bus sekitar 0,4 detik setelah itu. Waktunya diukur dengan `tools/measure_large_model.py` pada model sintetis berbentuk kisi n x n bus 150 kV yang sengaja dirapatkan sehingga penempatan label berada pada keadaan terburuk. Angkanya dari komputer pengembangan tanpa layar (offscreen) dan selisih antarjalan sekitar 10 sampai 20 persen, jadi pakai untuk membandingkan, bukan sebagai janji:

| Model | Mesin hitung | Tekan "Hitung" (hitung dan gambar peta) | Peta dengan hasil, pertama kali | Peta, ganti pilihan | Skematik dengan hasil, pertama kali | Skematik, ganti pilihan | Tabel dengan kolom hasil (Bus, Saluran) |
|---|---|---|---|---|---|---|---|
| 49 bus, 84 saluran | 12 sampai 14 ms | 410 sampai 520 ms | 360 sampai 450 ms | 70 sampai 75 ms | 75 sampai 90 ms | 60 sampai 70 ms | 23 sampai 26 ms, 43 sampai 46 ms |
| 100 bus, 180 saluran | 14 ms | 990 sampai 1190 ms | 860 sampai 970 ms | 115 sampai 150 ms | 120 sampai 140 ms | 100 ms | 27 sampai 29 ms, 50 ms |
| 225 bus, 420 saluran | 20 sampai 23 ms | 2330 sampai 2720 ms | 2360 sampai 2590 ms | 240 ms | 250 sampai 290 ms | 160 sampai 185 ms | 41 sampai 45 ms, 66 sampai 72 ms |

  Mesin hitung bukan penyebab waktu itu. Yang terbesar adalah penempatan label peta, yang mencari tempat bagi tiap label (sekitar seribu pencarian pada 225 bus). Biayanya hanya dibayar pada penggambaran pertama sesudah hasil dihitung atau tata letak berubah; sesudahnya ingatan penempatan (bagian 3) menjawab pilihan, tema, dan lapisan dari ingatan, sehingga klik memilih elemen pada peta 100 bus sekitar 0,1 detik (tanpa ingatan sekitar 1,3 detik). Tata letak nyata yang lebih renggang lebih cepat karena calon pertama sering sudah bebas. Bila model nyata sebesar ini dan jeda saat menekan "Hitung" mengganggu, pindahkan perhitungan ke utas kerja; penggambarannya tetap di utas antarmuka.
- Hasil aliran daya tampil pada tab Aliran daya, pada skematik, peta, dan tabel, serta pada panel properti untuk bus, saluran, trafo, dan pembangkit (bagian 3). Simbol pembangkit dan beban pada skematik tetap menampilkan nilai model, bukan hasil dispatch. Hasil tidak ikut disimpan pada berkas model dan dihitung ulang dari model; angkanya dapat diekspor ke Excel atau CSV, tetapi berkas itu tidak dapat diimpor kembali dan tidak masuk SVG atau laporan PDF. Ekspor GeoJSON dan KML hanya memuat label hasil studi terpilih per GI dan saluran, bila hasilnya sah (bagian 18).
- Penempatan label hasil bersifat heuristik. Pada tata letak yang sangat rapat sebagian label tetap saling menimpa (dipilih yang tumpang tindihnya paling kecil; anggarannya dijaga tes pada 12 tata letak padat), dan pada garis pendek di peta label memendek menjadi `44 %`. Tabrakan label dengan butir lain pada tiga varian contoh diperiksa tanpa toleransi oleh `tools/probe_label_overlap.py`. Lebar teks bergantung pada font yang disertakan, dan tes memberi toleransi 12 px persegi untuk irisan dengan butir selain label; satu penyempurnaan yang tersembunyi di bawah toleransi itu dicatat pada `EXPECTED_SURVIVORS` (`U21`) di `tools/mutation_overlay.py`.
- Pada lebar 1280 px tabel yang memuat kolom hasil menggulir mendatar (bagian 6), dan pada tinggi 620 px bagian Hasil aliran daya pada panel properti berada di bawah lipatan dan perlu digulir.
- Peta memakai garis pantai bergaya tanpa ubin peta dasar.
- Impor PSS/E RAW, DIgSILENT PowerFactory, ETAP, dan CIM/CGMES serta ekspor PSS/E RAW belum tersedia (barisnya ada di menu dan menampilkan pesan). Impor lokasi dan rute dari KML, KMZ, atau GeoJSON ke model yang terbuka, serta ekspor KML, tersedia sejak proyek 2 tahap 4 (bagian 18).
- Belum dijalankan di Windows. Seluruh pengujian dan pemeriksaan tampilan dilakukan tanpa layar di Linux (Python 3.13, PySide6 6.12.1). Inti dan mesin hitung juga diuji tanpa PySide6 pada Python 3.11 dan 3.12; Python 3.10 belum dicoba. Perilaku fon dan penskalaan layar Windows belum teramati langsung.
- Data contoh bersifat ilustrasi dan bukan data resmi; hasil aliran daya atas data itu hanya untuk memperlihatkan cara kerja.
- Layar yang lebih sempit dari 1280 px logis belum didukung (bagian 6).

## 9. Menambah modul berikutnya

`MainWindow` sekarang khusus Network. Langkah yang disarankan:

1. Pisahkan `MainWindow` menjadi cangkang (header, status bar, popover, pengganti modul memakai `QStackedWidget`) dan `NetworkWorkspace` (toolbar, panel kiri, tengah, dan kanan). Header sudah memancarkan `moduleClicked`; saat ini penanganannya hanya menampilkan pesan.
2. Untuk modul baru, mulai dari `core`: model data dan aturan tanpa Qt, lalu `viewmodel` yang menghasilkan isi tabel dan panel. Bila rumusnya sudah ada di `source/<modul>` prototipe, bangkitkan acuan uji dari kode prototipe itu seperti pada `tests/golden/gen_golden.js`, jangan menuliskan angka acuan dengan tangan.
3. Buat pola `Document` yang sama: setiap perubahan lewat satu metode, potret untuk urungkan, peristiwa untuk pengamat.
4. Antarmuka memakai ulang widget bersama dan token; tidak ada rumus di dalamnya.
5. Tambahkan pengujian antarmuka dengan fixture `win` (`tests/conftest.py`) dan, bila perlu, pembantu `click` dan `key` di `tests/test_ui.py`.

Perhitungan baru (hubung singkat, kontingensi N-1, dan seterusnya) mengikuti pola `nusagrid/engine/`: pengubah dari `Network` ke kasus netral berupa larik angka, solver yang hanya mengenal kasus itu, pascaproses yang menyusun hasil beserta metadata, dan `present.py` untuk teks antarmuka. Uji solver terhadap rumus analitik dan terhadap kasus acuan yang hasilnya dihitung program lain (seperti `tools/extract_ieee_cases.py`) sebelum dihubungkan ke antarmuka. Untuk antarmukanya, turunkan `StudyPage` (lihat `ShortCircuitPage`) dan tambahkan studinya ke `present_study.STUDIES`: hasil dihitung atas permintaan, ditandai usang lewat `model_hash`, dan setiap temuan dapat diklik ke elemennya.

## 10. Jebakan teknis yang pernah ditemukan

- Qt menganggap widget yang baru ditambahkan pada induk yang sudah tampil sebagai tersembunyi sampai putaran event berikutnya, sehingga `sizeHint()` sesaat setelah `addWidget` salah. Panggil `child.show()` dan `layout.activate()` sebelum mengukur. Gejalanya pernah berupa popup Ekspor yang menciut menjadi 44 px dan barisnya bertumpuk saat berpindah dari popup Impor; pengujian regresinya ada di `test_ui.py`.
- `QToolTip.hideText()` menyembunyikan tooltip dengan tunda 300 ms, bukan seketika; pengujian harus menunggu.
- Tata letak Qt menyempitkan kelompok widget berukuran tetap di bawah lebar minimumnya tanpa peringatan, dan ujungnya terpotong. Karena itu pengujian ukuran minimum memeriksa `layout().minimumSize()` terhadap lebar sebenarnya, bukan hanya memeriksa tangkapan layar.
- Pada pengaturan Windows, `QSettings` menyimpan folder terakhir di registri (`HKEY_CURRENT_USER\Software\NUSAGRID\App`). Pengujian mengalihkan lokasi pengaturan ke folder sementara agar tidak menyentuh pengaturan pengguna.
- `TextButton.set_text` harus ikut memperbarui nama aksesibel. Tanpa itu, tombol yang berganti teks ("Hitung aliran daya" menjadi "Hitung ulang") tetap memberi nama lama pada pembaca layar dan pada pengujian yang mencarinya lewat nama.
- Tes yang hanya memeriksa kasus berhasil tidak menangkap perubahan pada vonis konvergensi atau satuan sudut: keduanya lolos uji mutasi sampai ditambah tes sifat (`converged` sama dengan `residual <= tol` untuk beberapa `max_iter`) dan tes sudut dalam derajat terhadap penyelesaian mandiri.
- Pada pengujian antarmuka yang membaca butir kanvas atau sel tabel: panel tabel hanya disegarkan saat tampilan Tabel dibuka, jadi buka dulu sebelum membaca kolom; kanvas dibangun ulang setelah setiap klik, jadi label harus dicari ulang sesudahnya (butir lama sudah dihapus); `LayerPill.text()` kosong dan namanya ada pada `accessibleName()`; model tabel tidak mengimplementasikan `headerData` (kepala digambar sendiri), jadi judul dibaca dari `model.cols[].header`.
- `QToolTip.hideText()` menyembunyikan dengan tunda, jadi `QToolTip.isVisible()` tidak dapat dipakai untuk memastikan tooltip sudah hilang. Tes `Elided` mengganti `QToolTip` dengan tiruan (`FakeToolTip`) lewat `monkeypatch` pada `nusagrid.ui.widgets`.
- `QPainterPath.intersects` menganggap sentuhan tepat pada tepi persegi sebagai bersinggungan, sedangkan `QRectF.intersects` tidak. Pra-pemeriksaan kotak yang memakai yang kedua mengubah hasil penempatan pada koordinat bulat (skematik) kecuali kotaknya digembungkan (`Occupancy.BOX_PAD`).
- Ingatan penempatan hanya terpakai selama sidik keadaan dan permintaannya sama. Butir kanvas yang bersifat sementara (sorot pilihan) harus dikeluarkan dari `Occupancy` (`halo=True`); bila tidak, setiap klik membuat keadaan baru dan ingatan tidak pernah terpakai. Akibatnya hanya lambat, bukan salah, sehingga tes `test_memilih_elemen_tidak_menggeser_label_dan_tidak_menghitung_ulang_penempatan` menghitung pemanggilan `penalty`.
- Pada pengujian panel properti, `compute(win)` memanggil `UiState.run_power_flow()` yang berpindah ke tab Aliran daya, sehingga halaman Properti tidak disegarkan dan hilangnya fokus pada isian dapat menyimpan ketikan. Untuk menguji hasil yang berganti saat tab Properti tetap terbuka, tes memakai `hitung_diam`, yang mengisi `pf_result` langsung dan memancarkan `changed("pf")`.
- `deleteLater()` baru bekerja pada putaran event berikutnya; widget yang sudah diambil dari tata letak tetap menjadi anak induknya sampai saat itu. `clear_layout` karena itu juga memanggil `setParent(None)`, dan tesnya memeriksa tanpa `pump()`.
- Tiga bagian logika sinkronisasi panel tampak berlebih dan hanya terbukti perlu oleh uji mutasi: `detail` pada kunci gambar ulang (hasil baru tanpa melewati keadaan usang), `mode` pada kunci (hasil dibuang saat usang), dan reset kunci saat halaman dibangun ulang (elemen yang sama dipilih kembali setelah pilihan dikosongkan). Ketiganya semula lolos uji mutasi dan kini dijaga tes tersendiri.
- Uji mutasi yang menyebut bidang atau nama yang tidak ada setara dengan kode asli (periksa dengan `dataclasses.fields`), dan `.pyc` basi dapat membuat mutan tampak mati atau hidup secara keliru: `tools/mutation_overlay.py` memakai `PYTHONPYCACHEPREFIX` baru pada setiap jalan.
- Kolom data baru pada model (kapasitas pemutus, data urutan nol, X"d, pembagian fasa, dan seterusnya) bernilai `None` bila kosong dan tidak ditulis ke `to_dict()` (`OPTIONAL_KEYS`). Bila ditulis, acuan prototipe pada `test_validate.py` dan sidik model semua berkas lama berubah walaupun nilai listriknya sama.
- Sebuah jaringan uji kecil untuk `runpp_3ph` dengan generator (setpoint 1,0 pu, `max_iteration` bawaan) memberi semua tegangan NaN dengan `converged` benar. Jaringan yang sama dengan pengaturan mesin (setpoint 1,01 pu, `max_iteration` 30) normal; penyebab pastinya belum dipisahkan. Jangan menyimpulkan perilaku pandapower dari jaringan uji tanpa memeriksa bahwa hasilnya berhingga; mesin sendiri memeriksanya (UB04).
- Pada uji mutasi, pola penggantian yang tidak cocok dengan kode (misalnya `/ 2` padahal kodenya `/ 2.0`) dapat menghasilkan berkas yang gagal dibaca; tes tampak "menangkap" mutan padahal hanya terjadi galat sintaks. Periksa bahwa kode bermutasi masih dapat diimpor dan kegagalannya berupa kegagalan pernyataan (assertion).

## 11. Pemeriksa model

Pemeriksa model (`core/diagnose.py`, `core/patch.py`, `core/plausible.py`, `engine/diagnose_pf.py`) mencari kesalahan data yang tidak dapat ditangkap validasi. Rancangannya ada pada `docs/superpowers/specs/2026-12-07-pemeriksa-model-cerdas-design.md`. Detektor tidak pernah mengubah model; perubahan hanya lewat `Document.apply_patches`.

### 11.1 Detektor

| Kode | Memeriksa | Aturan keyakinan dan usulan |
|---|---|---|
| DG01 | kV bus yang tidak sama dengan kV tetangganya | Suara dihitung per cabang berbeda (saluran masuk, bus di ujung lain, belitan trafo), bukan per baris. Tinggi: nilai mayoritas didukung minimal 2 cabang dan tidak ada yang mendukung nilai sekarang. Sedang: nilai sekarang punya pendukung, tetapi cabang pendukung mayoritas lebih dari 2 kali cabang pendukung nilai sekarang. Bila nilai sekarang punya pendukung dan aturan 2 kali itu tidak terpenuhi, tidak ada temuan. Rendah: tidak ada yang mendukung nilai sekarang, tetapi bukti mayoritas hanya dari satu cabang atau ada dua kemungkinan sama kuat. Usul: ubah kV bus ke mayoritas |
| DG02 | kV saluran yang tidak cocok dengan kedua bus ujungnya | Mengubah pihak minoritas (saluran, atau bus bila DG01 menandainya). Menggantikan `kvToBus` pada V03 |
| DG03 | Saluran antara dua bus berbeda tegangan, yang seharusnya trafo | Kedua kV bus didukung tetangganya masing-masing. Usul: ganti dengan trafo (MVA dan Vk dari trafo lain pasangan tegangan sama, atau nilai tipikal yang ditandai). Menggantikan `toTrafo` |
| DG04 | Konduktor yang tidak sah untuk kelas kV saluran | Dari pustaka konduktor. Urutan usulan: konduktor yang sah pada kV saluran dan R serta X-nya cocok dengan saluran dalam 5 persen (sedang); lalu konduktor yang paling sering dipakai pada kV itu (sedang); lalu konduktor pustaka pertama yang sah (rendah) |
| DG05 | R, X, atau C menyimpang lebih dari 25 persen dari konduktornya | Usul mengisi dari pustaka, atau mengganti konduktor yang cocok dalam 5 persen |
| DG06 | Nilai di luar kisaran wajar (saluran r, x, c, panjang; beban MW dan faktor daya; trafo Vk; kV bus) | Kurang dari 10 kali di luar kisaran: rendah, tanpa usulan. 10 kali atau lebih: usul memakai selip satuan yang lazim untuk kolom itu (m ke km, kW ke MW, V ke kV, pecahan ke persen, persen ke pecahan). Tinggi bila itu satu-satunya calon atau dikuatkan (panjang dengan koordinat); selain itu sedang. Sisi bawah yang dekat (batas bawah/10 sampai batas bawah) tidak dilaporkan untuk MW beban dan panjang saluran, karena beban trafo distribusi dan gawang pendek memang kecil; sisi atas tetap dilaporkan. Kelas kisaran MW beban dan Vk trafo tanpa rating diambil dari kV bus hanya bila kV bus itu tidak dipersoalkan DG06 atau DG01 |
| DG07 | Panjang saluran terhadap jarak garis lurus kedua bus | Kurang dari 0,95 kali jarak (mustahil) atau lebih dari 2,5 kali (mencurigakan). Usul 1,15 kali jarak, rendah. Saluran berute dinilai DG12, bukan DG07 |
| DG08 | Rating MVA terhadap kemampuan hantar konduktor | Menyimpang lebih dari 2 kali. Usul mengisi dari konduktor |
| DG09 | Rating belitan trafo | Hanya memeriksa rating belitan (`kv_hv` dan `kv_lv` terhadap bus ujungnya, serta `kv_hv` kurang dari `kv_lv`) dengan toleransi 10 persen. Usul menukar sisi atau rating |
| DG10 | Data trafo di luar kisaran: Vk di luar 4 sampai 20 persen, atau Vkr tidak kurang dari Vk | Pola skala diserahkan ke DG06 |
| DG11 | Diagnosis aliran daya tidak konvergen | Lihat 11.4 |
| DG12 | Panjang saluran berute terhadap panjang rutenya di peta (haversine per ruas, `core/route.py`) | Hanya saluran yang punya titik belok dan kedua ujungnya berkoordinat. Selisih \|len − rute\| / rute > 0,10 (`Thresholds.route_dev`). Usul "Ubah panjang saluran menjadi panjang rute" (dibulatkan 0,1 km), sedang; tanpa usulan bila rute terbulat ke 0 km. Lihat 16.1 |

Tingkat temuan: keyakinan tinggi dan sedang berstatus peringatan (`caution`), rendah berstatus info. "Perbaiki semua" hanya mengambil yang berkeyakinan tinggi. Ambang angka ada pada satu dataclass `Thresholds`.

Urutan dan keterkaitan: temuan kV (DG01, DG02, DG03, dan DG06 pada kV) dijalankan lebih dulu sebagai akar. Detektor konduktor (DG04, DG05, DG08) melewati saluran yang kV-nya atau kolomnya sedang dipersoalkan, supaya satu kesalahan tidak menimbulkan banyak temuan. Elemen yang ikut dijelaskan oleh temuan akar ditampilkan pada "Juga menjelaskan". DG06 rendah pada kV bus yang juga ditandai DG01 dibuang, karena DG01 sudah melaporkan kolom yang sama dengan usulan. Nilai kosong (None) dilewati tanpa temuan dan tanpa galat; bus terisolasi atau elemen tanpa tetangga tidak pernah menghasilkan temuan berkeyakinan tinggi dari satu sumber bukti.

Tahun varian: detektor topologi dan suara (DG01, DG02, DG03, DG07, DG12, dan DG09 yang membandingkan rating dengan kV bus) hanya melihat elemen yang beroperasi pada tahun varian. Pemeriksaan lokal satu elemen berjalan pada semua elemen, termasuk yang baru beroperasi kemudian: DG04, DG05, DG06 (kolom saluran, beban, trafo, dan kV bus), DG08, DG09 rating tertukar, dan DG10. Jadi saluran rencana 2032 yang panjangnya ditulis dalam meter sudah ditandai saat melihat 2026. Bila pemeriksaan lokal butuh kV bus (kelas kisaran MW beban), dipakai kV bus itu sendiri walau bus itu juga rencana. Saluran rencana yang kV-nya berbeda dengan kV salah satu bus ujungnya tidak diperiksa kisaran dan konduktornya, karena DG02/DG03 baru menilainya pada tahun operasinya.

### 11.2 Patch dan pengecualian

- `core/patch.py` mendefinisikan `Op` dan `Patch`. `Document.apply_patches` memeriksa nilai lama setiap operasi terhadap model, lalu menerapkan seluruhnya sebagai satu perintah undo. Bila ada nilai lama yang sudah berbeda, seluruh patch ditolak (mengembalikan `False`, model tidak berubah) dan temuan dihitung ulang. Dua operasi set pada kolom yang sama (jenis, id, kolom) dalam satu panggilan juga ditolak dengan pesan "Dua perbaikan mengubah kolom yang sama; terapkan satu per satu." Tes acak berbenih (`tests/test_diagnose_fuzz.py`) menyuntikkan kesalahan tunggal dan pasangan ke model contoh dan feeder 20 kV, lalu memastikan setiap patch tinggi mengembalikan nilai asli dan tidak ada dua patch tinggi pada kolom yang sama.
- Tombol perbaikan per temuan yang patch-nya berisi lebih dari satu perubahan (misalnya ganti konduktor beserta R, X, dan C) menampilkan semua perubahan di bawah bukti ("Perbaikan ini mengubah:") dan pada tooltip tombol.
- Kunci "Abaikan" berbentuk `aturan|jenis|id|kolom=nilai` dan disimpan di `Network.ignored`. Pada Excel disimpan di lembar opsional "Pengecualian" (satu kolom "Kunci"); berkas lama tanpa lembar ini tetap terbuka. Kunci dikeluarkan dari `electrical_dict`, sehingga `model_hash` tidak berubah. Karena kunci memuat nilai, temuan yang sama muncul lagi bila nilainya berubah.
- Pemeriksa berjalan otomatis pada setiap perubahan model (lihat 11.5). Model 2.000 bus yang wajar memerlukan sekitar 30 sampai 80 ms dari keadaan dingin, tergantung mesin (batas 150 ms); kasus terburuk dengan 2.000 temuan sekitar 80 sampai 130 ms. Angka itu diukur oleh tes waktu (`NUSAGRID_PERF=1`), bukan dijamin.

### 11.3 Sumber tabel (data tipikal sementara)

`core/plausible.py` memuat pustaka konduktor global dan kisaran nilai wajar. Pustaka berisi 15 baris (ACSR, AAAC, dan XLPE, 0,4 sampai 500 kV), masing-masing dengan kolom `source`. Kisaran wajar mencakup r, x, c, dan panjang saluran, MW dan faktor daya beban, Vk trafo, serta kV bus. Entri lama `hawk`, `dove`, `zebra`, dan `xlpe` pada `CONDUCTORS` tidak diubah (chip konduktor di panel properti tetap empat pilihan).

**Status: diterima sebagai data tipikal sementara (2026-12-15), untuk disesuaikan bila ada data katalog atau lapangan.** Lembar tinjauannya ada di `docs/Tinjauan-Data-Pemeriksa.md`. Sumber tiap baris ada pada kolom `source` dan perlu diperiksa ulang; salah satu baris atau kisaran yang keliru langsung berubah menjadi temuan palsu atau temuan yang terlewat. Model contoh (varian 2026, 2030, 2035) dijaga tes agar tidak menghasilkan temuan berkeyakinan sedang atau tinggi, tetapi itu bukan bukti tabelnya benar.

### 11.4 Diagnosis tidak konvergen (DG11)

`engine/diagnose_pf.py` berjalan setelah PF07, dengan langkah berurutan: detektor data, beban diturunkan bertahap (75, 50, 25 persen), tanpa batas Q, lalu elemen ekstrem di sekitar bus tersangka. Anggaran waktu 10 detik diperiksa sebelum setiap pemanggilan aliran daya, sehingga kelebihan paling banyak satu putaran; langkah yang tidak sempat dikerjakan dilaporkan sebagai "tidak sempat diperiksa". Penyebab pembebanan melebihi kapasitas digabung menjadi satu penyebab dan dihilangkan bila keruntuhan tegangan ditemukan. Pada antarmuka, tombol "Cari penyebab" berjalan di latar, dapat dibatalkan, hanya bekerja pada hasil yang masih segar, dan dibatalkan bila tingkat beban, batas Q, atau model berubah. `pp_net.quiet()` kini aman utas (kunci dan penghitung kedalaman), dan V03 tidak lagi galat bila kV saluran kosong.

### 11.5 Keterbatasan yang diketahui

- Deteksi trafo pembangkit yang menghadap terbalik tidak dibuat, karena model tidak menyimpan arah hadap trafo pembangkit. DG09 hanya memeriksa rating belitan.
- Pustaka konduktor dan kisaran wajar memakai data tipikal sementara (11.3).
- Keyakinan adalah heuristik berbasis jumlah cabang yang saling menguatkan, bukan probabilitas. Model yang kecil atau jarang tetangganya menghasilkan keyakinan rendah atau tidak ada temuan.
- Sistem yang kV-nya salah di banyak bus sekaligus dapat menyesatkan suara mayoritas; karena itu "Perbaiki semua" meminta konfirmasi lewat daftar.
- Pemeriksa hanya menilai kemasukakalan data, bukan kebenarannya. Nilai yang wajar tetapi salah tidak terdeteksi.
- Pemeriksa berjalan sinkron pada setiap commit (tanpa debounce 300 ms); pada model 2.000 bus sekitar 30 sampai 80 ms, masih dapat diterima. Bila model jauh lebih besar, debounce perlu ditambahkan.
- Ringkasan impor hanya menghitung temuan aktif; temuan yang sudah diabaikan (lembar Pengecualian) disebut terpisah sebagai "(n diabaikan)". Langkah data DG11 juga melewati temuan yang diabaikan.

## 12. Impor dan validasi

### 12.1 Pemetaan

- MATPOWER (`core/matpower.py` pembaca, `core/import_mpc.py` pemetaan): bus tipe 1 dan 2 menjadi bus; beban dari PD/QD (beban ber-Q tetap memakai kolom opsional `q`); pembangkit dengan `Pg`, setpoint `Vg`, dan batas Q; cabang dengan rasio 0 menjadi saluran, selainnya trafo (Vk dari X, Vkr dari R, tap dan geser fasa dari TAP dan SHIFT). Muatan B trafo dibagi menurut model pi MATPOWER. Bus tipe 3 menjadi referensi.
- pandapower (`engine/import_pp.py`): bus, saluran, trafo 2 belitan, load, gen, sgen, ext_grid, shunt, serta pengendali tap dan shunt, bobot slack, dan ZIP (bagian 13.4). Peringkat saluran = akar 3 x kV x max_i_ka x df per sirkuit. Trafo dibandingkan dengan `runpp(trafo_model="pi")`, model NUSAGRID (spec 18.1); sumber yang memakai model T bawaan berbeda sedikit bila trafo punya magnetisasi (case118: 2,4e-5 pu) dan importer memperingatkan.
- Vkr trafo 0 kini diperlakukan sebagai data (tanpa rugi tembaga, lossless), bukan "tidak diketahui"; nilai tipikal 0,3 persen hanya dipakai bila kolomnya kosong.
- Beberapa pembangkit pada satu bus: NUSAGRID memakai setpoint unit terbesar (spec 18.5), berbeda dengan `from_ppc` yang memakai unit pertama.
- Saluran hasil impor memakai kolom opsional `eq` (impedansi ekuivalen, tanpa konduktor; tidak ditulis bila kosong sehingga sidik model lama tidak berubah). Pemeriksa DG06 melewati R, X, dan panjang per km saluran itu, dan V06 (tanpa rating, karena RATE_A berkas memang 0) tidak menawarkan "Isi dari konduktor" untuk saluran tanpa konduktor. Ringkasan impor memuat catatan info tentang hal ini. Excel dan CSV menyimpannya di kolom opsional "Ekuivalen" (isi "ya" atau kosong), sehingga simpan lalu buka lagi tidak memunculkan kembali temuan DG06. Pada impor pandapower, hanya saluran berpola turunan MATPOWER (panjang 1 km tanpa tipe standar) yang ditandai; saluran dengan tipe standar atau panjang nyata membawa R/X per km asli dan tetap dinilai. Legenda menampilkan jenis pembangkit "Lainnya" hanya bila model memilikinya, sehingga legenda model biasa tetap satu baris pada 1440 px.
- Batas geser bus di diagram mengikuti luas model (`core/document.py: move_limits`: 4000 px atau bus terjauh ditambah 400 px), supaya model hasil penataan otomatis yang lebih lebar dari 4000 px dapat digeser tanpa terpental.
- Ekspor CSV menulis `<nama>_Model.csv` (Parameter;Nilai: frekuensi dan tabel pertumbuhan beban) hanya bila nilainya bukan bawaan; set CSV lama tanpa berkas itu tetap terbaca dengan nilai bawaan.
- Sejak tahap 4, switch pandapower diimpor sebagai saklar dan `trafo3w` sebagai trafo tiga belitan (bagian 14.5). Sebelumnya bus di balik switch bus-bus tertutup digabung saat impor dan saluran atau trafo di balik switch terbuka dibuang.

### 12.2 Keputusan rencana tahap 2

1. Toleransi validasi IEEE (mengubah spec 14). Solusi VM/VA berkas MATPOWER hanya 3 dan 2 desimal dan tidak konsisten dengan setpoint pembangkitnya (|VG - VM| sampai 0,009 pu di 5 bus case118), sehingga 1e-4 pu terhadap solusi tercatat tidak bisa dicapai mesin mana pun. Validasi dibagi: ketat terhadap pandapower `from_ppc` (1e-6 pu, 1e-4 derajat) dan cek kewajaran terhadap solusi tercatat dengan batas per kasus (case14 2e-3 pu dan 0,05 derajat; case_ieee30 3e-3 dan 0,5; case118 0,02 dan 0,35). Batas itu hasil ukur, bukan klaim presisi.
2. "30 bus" memakai `case_ieee30.m`, bukan `case30.m` (varian Alsac-Stott dengan VM 1,0 dan VA 0, tanpa solusi tercatat).
3. Impor `.m` tanpa konverter pandapower. Konverter itu butuh `matpowercaseframes` yang tidak terpasang; pembaca sendiri menjaga impor tetap jalan tanpa pandapower (spec 6). Konverter pandapower tetap dipakai sebagai pembanding di tes.
4. Beban dengan Q tetap: kolom opsional `q` (Mvar) menggantikan Q dari faktor daya dan ikut faktor beban yang sama dengan P (case14 punya Qd negatif).
5. V02 dilonggarkan: saluran dengan R = 0 dan X > 0 tidak lagi galat (ada di case14 dan case118).

### 12.3 Keterbatasan

- sgen menjadi beban negatif (tanpa batas Q dan tanpa kontrol tegangan).
- Impedance, ward, dan dcline tidak diimpor (dicatat sebagai peringatan). Trafo 3 belitan diimpor sejak tahap 4 (bagian 14.5).
- Konduktansi shunt bus (GS) tidak dimodelkan; GS bukan nol dicatat sebagai peringatan. Elemen berstatus 0 dan bus tipe 4 dilewati dengan peringatan.
- Penataan otomatis tidak menjamin tanpa persilangan garis pada jaringan yang sangat berjala; ia menjamin batang bus dan label tidak bertumpuk (tes 118 bus).

### 12.4 Cara validasi

`tests/test_validation_ieee.py` mengimpor berkas lewat `import_matpower` dan menjalankan `run_power_flow` dengan `enforce_q_limits=False`: (a) mesin utama terhadap pandapower `from_ppc` (pembanding bersama `tests/pp_oracle.py`, dipakai juga oleh `tests/test_import_mpc.py`), (b) native terhadap mesin utama tanpa PF07 dan PF15, (c) kewajaran terhadap solusi tercatat (dengan mesin native), (d) impor dan native tanpa pandapower. Selisih terbesar terukur: lihat tabel di README (ketat sampai 9,5e-15 pu dan 9,3e-13 derajat; kewajaran 1,33e-3 sampai 1,73e-2 pu).

#### Pembanding MATPOWER sebagai otoritas

pandapower `from_ppc` sah sebagai pembanding hanya untuk trafo yang bus "from"-nya di sisi tinggi dan tanpa B. Untuk trafo dengan bus "from" di sisi rendah dan tau != 1 atau SHIFT != 0, serta B != 0 dengan tau != 1, hasilnya berbeda dari MATPOWER (diukur pada case_ieee30 yang diubah: cabang 9-11 dengan tau 0,95, geser fasa 3 derajat, dan B 0,05 menyimpang 0,040 pu; cabang 6-9 yang ditukar dengan geser fasa 4 derajat menyimpang 0,0125 pu). Untuk kasus itu otoritasnya adalah `tests/mpc_equations.py`, yang membangun model admitansi cabang MATPOWER sendiri (`makeYbus`: y = 1/(r + jx), t = tau e^(j SHIFT), Ytt = y + jB/2, Yff = Ytt/(t t*), Yft = -y/t*, Ytf = -y/t, shunt bus (GS + jBS)/baseMVA) dan memeriksa ketidakcocokan daya di setiap bus terhadap PG - PD dan QG - QD terjadwal. `test_persamaan_matpower_trafo_khusus` di `tests/test_validation_ieee.py` menjalankannya untuk tiga kasus ubahan, pada mesin native dan pandapower; ketidakcocokan terukur sekitar 1e-14 pu (batas 1e-6).

### 12.5 Kinerja model 2.000 bus

`tests/test_perf_pf.py` (`NUSAGRID_PERF=1`), model `realistic_2000`, mesin pengembang yang lambat, tanpa numba:

| Ukuran | Batas | Terukur |
|---|---|---|
| Aliran daya pandapower, opsi bawaan | 3 s | 2,4 s (naik sampai 4,4 s saat mesin sibuk) |
| Satu suntingan beban, termasuk `refresh_analysis` | 200 ms | 88 sampai 200 ms (terburuk dari 5, tiga kali ulang) |
| Gambar ulang kanvas skematik | 1 s | 0,63 sampai 0,94 s (terbaik dari 3) |

Semula suntingan butuh 298 sampai 520 ms karena `Network.clone` memakai `copy.deepcopy` (sekitar 72 ms pada model 2.000 bus, ditambah banyak alokasi). Kini `clone` menyalin tiap elemen secara dangkal (sekitar 11 ms). Itu aman karena setiap field elemen bernilai tunggal, dan `tests/test_document.py` menjaga syarat ini. Sisa waktu suntingan: `diagnose` sekitar 42 ms dan `validate` sekitar 28 ms. Lonjakan sesekali (sampai sekitar 200 ms) berasal dari pengumpulan sampah Python generasi 2 atas riwayat undo (40 salinan model). Bila batas ini goyah, langkah berikutnya adalah salinan copy-on-write: riwayat berbagi elemen yang tidak diubah. Langkah ini mengubah 13 titik penyuntingan di `Document`.

## 13. Kontrol aliran daya (tahap 3)

Tahap 3 menambah kontrol otomatis (OLTC, shunt bertingkat terkendali, slack terdistribusi) dan beban ZIP. pandapower adalah mesin utama; mesin native tetap cek silang dan cadangan, dan sejak deret waktu tahap 2 juga menjalankan OLTC dan shunt bertingkat (`engine/native_ctrl.py`, bagian 23) tetapi tidak slack terdistribusi. Kolom baru opsional dan masuk `OPTIONAL_KEYS`, jadi model tanpa kolom itu menghasilkan sidik model dan angka yang sama persis dengan tahap 2 (`test_model_hash_model_lama_tetap`, `test_tanpa_kontrol_hasil_sama_dengan_tahap_2`).

### 13.1 Arsitektur: keadaan kontrol dan kasus terkendali

- `convert.build_plan` menyusun data kontrol per pulau pada `IslandPlan.controls` (`IslandControls`: `TapCtrl`, `ShuntCtrl`, bobot slack). Data diperiksa hanya untuk kontrol yang akan dijalankan (opsinya aktif dan mesinnya menjalankan kontrol itu). Data yang tidak lengkap atau tidak berlaku dilewati dengan PF21, dan elemennya dihitung pada posisi tercatat.
- `pp_pf.solve_island` memasang `DiscreteTapControl` (sisi `hv`/`lv`, pita `vm_lower_pu`..`vm_upper_pu`) dan `DiscreteShuntController` (`vm_set_pu` = (vmin + vmax)/2, `tol` = (vmax - vmin)/2). Lalu ia menjalankan `runpp(run_control=..., distributed_slack=...)` dan membaca keadaan akhir sebagai `schema.ControlState`: `taps` (indeks cabang -> posisi tap akhir), `steps` (id shunt -> tingkat akhir), `gen_p` (id pembangkit -> P akhir setelah slack terdistribusi), `at_limit` (bahan PF17), dan `skipped` (kontrol yang tidak dapat dijalankan, bahan PF21).
- `convert.controlled_case` menyusun `PFCase` terkendali dari keadaan itu. Cabang trafo terkendali dibangun ulang pada tap akhir, shunt per bus disusun dari tingkat akhir, dan P bus PV diambil dari P akhir. `RawSolution.state` dan `RawSolution.case` membawa keadaan dan kasus itu. Cek silang native dan pascaproses memakai kasus terkendali akhir, sehingga batas |dV| <= 1e-6 pu dan 1e-4 derajat tetap berlaku dengan kontrol aktif.
- Mesin native menjalankan OLTC dan shunt dengan aturan yang sama di `native_ctrl.run_control`, dan mengisi `ControlState` serta kasus terkendali yang sama (bagian 23.2).
- ZIP masuk `PFCase` sebagai larik per bus (`pz`, `qz`, `pi`, `qi`) dan ke persamaan native (galat dan Jacobian). Beban bus yang dilaporkan dihitung pada tegangan hasil, sehingga neraca pulau tetap sekitar 0 (`test_zip_neraca_pada_tegangan_rendah`).

### 13.2 Keputusan rencana tahap 3

1. OLTC hanya mengatur bus di salah satu ujung trafonya, karena `DiscreteTapControl` hanya mengatur sisi `hv` atau `lv`. `ctrl_bus` harus bus `a` atau `b`; kosong berarti sisi tegangan rendah. Bus lain memunculkan PF21, dan OLTC trafo itu tidak dijalankan.
2. `mvar` shunt adalah Q per tingkat, dan Q aktif = `mvar` x `step`. Model lama (kolom `steps` kosong) dihitung sebagai satu tingkat aktif, jadi hasilnya tidak berubah. `step` kosong berarti semua tingkat aktif. Judul kolom Excel "Kapasitas (Mvar)" tetap, supaya berkas lama terbaca.
3. Pita shunt terkendali dipetakan ke setpoint dan toleransi `DiscreteShuntController`: `vm_set_pu` = (vmin + vmax)/2 dan `tol` = (vmax - vmin)/2.
4. Slack terdistribusi hanya diikuti pembangkit pengatur tegangan (bus Slack dan PV). `slack_w` pada pembangkit di bus PQ diabaikan dengan PF21 (info), dan bobot negatif dianggap 0 dengan PF21 (peringatan). P bus slack juga mengikuti bobotnya: bila hanya pembangkit PV yang berbobot, pembangkit di bus slack turun ke sekitar 0 MW dan bus slack tinggal menjadi acuan sudut.
5. ZIP hanya berlaku pada aliran daya seimbang. Aliran daya tak seimbang dan hubung singkat menghitung beban ZIP sebagai daya konstan dan mencatatnya di asumsi hasil (`schema.ZIP_CONSTANT_NOTE`).
6. Data kontrol yang tidak lengkap tidak memblokir hitungan. Contohnya OLTC tanpa `tap_min`/`tap_max`/`tap_step` atau pita dengan vmin >= vmax. Kontrol itu dilewati dengan PF21 (peringatan), dan hitungan tetap berjalan pada posisi tap atau tingkat yang tercatat.
7. "Kapasitor" berganti nama menjadi "Shunt" di antarmuka, lembar Excel, dan nama berkas CSV. Lembar dan berkas CSV bernama "Kapasitor" tetap dibaca, dan `mvar` negatif (reaktor) diterima.

### 13.3 Aturan tambahan

- Pita OLTC paling sedikit dua langkah tap: vmax - vmin >= 2 x |tap_step| / 100 pu (`convert.BAND_STEPS`). Dengan satu langkah, tap di sisi tinggi dapat berayun. Rasio berubah 1/(1 + s), sehingga satu langkah dapat menggeser tegangan bus kendali lebih dari lebar pita. Pita yang lebih sempit dilewati dengan PF21.
- Posisi tap, tap min, dan tap maks harus bilangan bulat, dan posisi tercatat harus di antara batasnya. Pengendali pandapower melangkah satu posisi dan membandingkan posisi dengan batas secara persis.
- Shunt tidak diberi lebar pita minimum, karena perubahan tegangan per tingkat bergantung pada kekuatan jaringan dan tidak dapat dihitung dari data shunt saja. Ayunan ditangkap jaring pengaman di bawah.
- PF21 juga muncul untuk shunt terkendali di bus slack (tegangannya tetap), shunt terkendali dengan Mvar per tingkat kosong atau 0, dan jumlah atau tingkat aktif yang bukan bilangan bulat atau di luar rentang.
- Jaring pengaman: bila pandapower melempar `ControllerNotConverged`, pulau dihitung ulang sekali tanpa pengendali OLTC dan shunt, pada posisi tap dan tingkat tercatat. Slack terdistribusi bukan pengendali, jadi tetap dijalankan. Setiap OLTC dan shunt terkendali di pulau itu dilaporkan dengan PF21, dan pesan asli pengendali masuk log solver. Bila hitungan ulang juga gagal, pulau dilaporkan tidak konvergen (PF07). Mesin native punya jaring pengaman yang setara bila 30 langkah kendali habis (bagian 23.2 butir 3).
- PF22 hanya muncul bila slack terdistribusi benar-benar dijalankan (opsi aktif, mesin pandapower, dan ada bobot positif), dan hanya untuk pembangkit yang ikut (di bus slack atau berbobot). P terjadwal pembangkit lain yang melebihi kapasitas sudah dilaporkan PF20.
- PF23: persentase ZIP beban yang tidak berlaku (`zp` atau `ip` negatif, atau `zp` + `ip` > 100 dengan toleransi 1e-9) dihitung sebagai daya konstan oleh `core.model.load_zip`, yang dipakai konverter, pembangun jaringan pandapower, dan pascaproses. Kedua mesin karenanya sama, dan pandapower tidak menolak persentase itu (dulu menjadi PF07). Impor Excel/CSV memberi peringatan untuk kondisi yang sama, juga untuk jumlah tingkat shunt negatif, tingkat aktif di luar 0 sampai jumlah tingkat, dan bobot slack negatif; berkasnya tetap diterima.
- Baris asumsi "Kontrol otomatis" menghitung OLTC dan shunt yang benar-benar dijalankan dari hasil mesin: yang dilewati jaring pengaman tercatat "(n dilewati, lihat PF21)".
- PF16 ("Kontrol otomatis tidak dijalankan") muncul sekali per hitungan bila mesin native dipakai sementara slack terdistribusi diminta dan datanya ada. OLTC, kendali tingkat shunt, dan batas Q tidak termasuk karena mesin native menjalankannya (bagian 22 dan 23).
- Antarmuka: chip "Batas Q", "OLTC", "Shunt", dan "Slack terdistribusi" ada pada baris "Kontrol" halaman Aliran daya. Mengubah chip menandai hasil usang dan tidak menghitung ulang otomatis. Pilihan chip tidak disimpan ke berkas model.

### 13.4 Impor kontrol dari pandapower

`engine/import_pp.py` memetakan:

| pandapower | NUSAGRID |
|---|---|
| `DiscreteTapControl` pada trafo 2 belitan | `oltc` = ya; `ctrl_bus` = bus sisi `hv` atau `lv` trafo; `ctrl_vmin`/`ctrl_vmax` = `vm_lower_pu`/`vm_upper_pu` (mode `vm_set_pu` juga, karena pandapower menurunkan batas dari setpoint) |
| `DiscreteShuntController` | `ctrl` = ya; pita = `vm_set_pu` +- `tol` |
| `shunt.q_mvar`, `max_step`, `step` | `mvar` = -`q_mvar` per tingkat (dikali (kV bus / `vn_kv`)^2); `steps`/`step` ditulis hanya bila bukan 1 dari 1 |
| `gen.slack_weight`, `ext_grid.slack_weight` | `slack_w` pada pembangkit (untuk ext_grid: pembangkit impor `X{i}` yang dibuat untuknya) |
| `load.const_z_p_percent`, `const_i_p_percent` | `zp`, `ip` (0 berarti kolom kosong) |

- Angka hasil hitung model hasil impor berkas lama tidak berubah. Shunt 1 dari 1 tidak menulis `steps`/`step`. Bobot slack hanya ditulis bila ada pembangkit (tabel gen) berbobot tidak nol, karena bobot bawaan ext_grid (1) tidak bermakna tanpa itu. Persen ZIP 0 tidak ditulis. Namun impor ulang berkas yang sama dapat menghasilkan sidik model yang berbeda dari impor sebelum tahap 3, pada kasus berikut:
  - shunt pandapower dengan `step` = 0 dan `max_step` = 1, yang kini ditulis sebagai `steps` = 1, `step` = 0;
  - jaringan pandapower yang membawa ZIP atau `slack_weight` pembangkit (disengaja: datanya kini ikut diimpor);
  - kasus MATPOWER dengan shunt, karena nama shunt berubah dari "Kapasitor n" menjadi "Shunt n".
- Pita OLTC yang lebih sempit dari dua langkah tap tetap diimpor dengan peringatan. Aliran daya lalu melewatinya dengan PF21 sampai pitanya dilebarkan.
- Persen ZIP daya reaktif yang berbeda dari daya aktif: dipakai persen P, dengan peringatan, karena model NUSAGRID memakai satu pembagian untuk P dan Q.
- Shunt dengan tingkat aktif bukan bilangan bulat atau lebih dari `max_step` diimpor sebagai satu tingkat sebesar Q x langkah, seperti sebelumnya. Pengendali shunt pada shunt itu tidak diimpor.
- Tidak diimpor, dengan peringatan: pengendali jenis lain (mis. `ContinuousTapControl`, `ConstControl`), pengendali yang tidak aktif, `DiscreteTapControl` pada trafo 3 belitan (OLTC trafo 3 belitan belum didukung) atau pada trafo yang tidak diimpor atau tanpa tap rasio berbatas, `DiscreteShuntController` dengan bus kendali selain bus shunt atau kenaikan selain 1 tingkat, dan pengendali kedua pada elemen yang sama.
- `test_hasil_impor_terkendali_cocok_runpp` membandingkan hasil impor dengan `runpp(run_control=True)` pada jaringan asli. Selisih tegangan paling besar 1e-6 pu, dan posisi tap serta tingkat shunt sama persis.

### 13.5 Keterbatasan

- pandapower tidak membatasi P pembangkit pada slack terdistribusi. P hasil dapat melebihi kapasitas; PF22 melaporkannya, tetapi hasil tidak dikoreksi.
- Bila jaring pengaman bekerja, semua OLTC dan shunt terkendali di pulau itu dimatikan, karena kedua mesin tidak menentukan pengendali mana yang berayun, sehingga semuanya dilaporkan.
- OLTC hanya mengatur bus di ujung trafonya sendiri; kendali bus jauh belum didukung.
- Tanpa pandapower (atau dengan mesin native), slack terdistribusi tidak dijalankan dan PF16 menyebutnya. OLTC, shunt terkendali, dan ZIP tetap dihitung.

## 14. Topologi: saklar dan trafo tiga belitan (tahap 4)

Tahap 4 menambah dua elemen opsional: saklar/PMT (`Switch`: `et` "bb" bus-bus atau "bc" bus-cabang, `closed`, `cod`) dan trafo tiga belitan (`Trafo3`: bus HV, MV, LV; MVA per belitan; Vk dan Vkr per pasangan `hm` = HV-MV, `hl` = HV-LV, `ml` = MV-LV; `vg`; `shift_mv`, `shift_lv`; tap HV). Koleksi kosong tidak ditulis ke kamus model, jadi model tanpa keduanya menghasilkan sidik model, berkas Excel, dan angka aliran daya, hubung singkat, dan tak seimbang yang sama persis dengan tahap 3 (`test_sidik_model_lama_tetap`, `test_tanpa_topologi_hasil_sama`). `Network.links()` tetap hanya saluran dan trafo; keterhubungan dengan saklar dan trafo tiga belitan dihitung `validate.components` dan pembantu topologi di `core/validate.py`.

### 14.1 Reduksi topologi

`core/topology.py: reduce(net, year)` mengubah model pada satu tahun varian menjadi model hitung tanpa saklar dan trafo tiga belitan, lalu mengembalikan `Reduced(net, alias, members, stars, windings, opened, excluded)`. `excluded` mencatat setiap cabang beroperasi yang dikeluarkan topologi beserta sebabnya yang menyebut saklarnya (saklar bus-cabang terbuka, atau kedua ujung tergabung saklar bus-bus tertutup); `PowerFlowResult.excluded` membawanya ke panel properti dan kolom Keterangan ekspor (`test_keterangan_cabang_dikeluarkan_saklar`). Modul ini tidak mengimpor pandapower.

- Bus yang dihubungkan saklar bus-bus tertutup digabung (union-find). Wakilnya bus pertama dalam urutan model, dengan tipe terkuat di antara anggota (Slack > PV > PQ). Beban, pembangkit, shunt, ujung cabang, dan bus kendali OLTC di bus anggota dipindah ke wakil; cabang yang kedua ujungnya tergabung (loop diri) dikeluarkan.
- Cabang yang saklar bus-cabangnya terbuka dikeluarkan seluruhnya (`opened`).
- Setiap trafo tiga belitan dipecah menjadi tiga trafo dua belitan (`Winding`) ke bus bintang internal `"<id>*"` berkV sama dengan bus HV, meniru pandapower 3.5.6 `_calculate_sc_voltages_of_equivalent_transformers`: impedansi pasangan dirujuk ke MVA HV, vkr dan vki diubah ke bintang masing-masing, dan vk belitan boleh negatif (reaktansi bertanda). Belitan HV memegang tap (`tap_side="hv"`, tap di terminal); geser fasa MV dan LV pada belitannya.
- Model tanpa saklar dan trafo tiga belitan dikembalikan apa adanya (`reduce(net, y).net is net`).

`convert.build_plan` memakai model hasil reduksi dan menyimpannya di `Plan.topo`, sehingga mesin pandapower, mesin native, cek silang, hubung singkat, dan aliran daya tak seimbang tidak perlu tahu saklar dan trafo tiga belitan. Pascaproses memetakan hasil kembali ke model asli: bus anggota mendapat hasil bus wakilnya (`PowerFlowResult.merged`, anggota -> wakil), bus bintang disembunyikan, belitan dilaporkan dengan kunci `trafo3:<id>:hv|mv|lv`, dan `IslandResult.bus_ids` memuat bus model (`convert.model_buses`), bukan bus model hitung. Pemeriksaan data (PF01, PF09) tetap pada model asli.

### 14.2 Keputusan rencana tahap 4

1. **Saklar diterapkan sebagai reduksi topologi sebelum hitungan.** Bus yang dihubungkan saklar bus-bus tertutup menjadi satu simpul hitung, dengan wakil dan tipe seperti pada 14.1. Hasil bus anggota sama dengan hasil wakilnya. Temuan per bus (PF03, PF10, PF11, PF19, dan seterusnya) ditulis pada bus wakil, dan rinciannya menyebut bus yang tergabung (`test_saklar_gabung_dua_slack`: dua bus Slack yang digabung tetap dihitung, dengan PF03 dan PF19 pada wakil).
2. **Saklar bus-cabang yang terbuka mengeluarkan cabang itu seluruhnya**, tidak hanya memutusnya di satu ujung. Pengisian saluran (atau magnetisasi trafo) yang tetap bertegangan dari ujung lain diabaikan. pandapower diberi model hasil reduksi yang sama, jadi cek silang tetap berlaku. Asumsi hasil mencatatnya bila ada saklar bus-cabang terbuka ("Saklar terbuka: n cabang dikeluarkan dari hitungan seluruhnya"). Saklar terbuka dapat memecah jaringan menjadi pulau; pulau tanpa slack mendapat PF05 dan pulau lain tetap dihitung (`test_saklar_terbuka_memecah_pulau`).
3. **Saklar sebelum COD dianggap tidak ada.** Saklar bus-bus diperlakukan seperti terbuka; saklar bus-cabang tidak berpengaruh.
4. **Trafo tiga belitan dipecah menjadi tiga trafo dua belitan ke bus bintang**, sama dengan model `trafo3w` pandapower. Tes membandingkannya langsung dengan `trafo3w` pandapower (|dV| <= 1e-6 pu, `test_trafo3_cocok_pandapower_langsung`, termasuk belitan MV bervk negatif, geser fasa, dan tap). Data tahap ini tidak mencakup rugi besi dan arus magnetisasi; tap tetap di sisi HV tanpa OLTC; rating tegangan belitan sama dengan kV bus di ujungnya. `shift_mv` dan `shift_lv` (derajat, kosong = 0) sejalan dengan kolom `shift` trafo dua belitan; `vg` hanya untuk urutan nol. Trafo yang salah satu busnya belum beroperasi tidak dihitung (PF09) dan tidak menjatuhkan hitungan (`test_trafo3_bus_belum_cod_pf09`).
5. **Hubung singkat dan aliran daya tak seimbang memakai reduksi yang sama**, jadi saklar ikut didukung. (Sejak proyek 3 tahap 1, hubung singkat juga menghitung trafo tiga belitan; bagian 19. Kalimat berikut mencatat keadaan tahap 4.) Pulau yang berisi trafo tiga belitan beroperasi tidak dihitung pada kedua studi itu: SC06 (alarm, "Trafo tiga belitan belum didukung pada hubung singkat") dan UB09 (alarm, "Trafo tiga belitan belum didukung pada aliran daya tak seimbang"). Model urutan nol belitan menunggu proyek Hubung singkat lengkap.
6. **Alat gambar baru: "Trafo 3 belitan" (`R`) dan "Saklar" (`S`).** Trafo 3 belitan: klik bus HV, lalu MV, lalu LV. Saklar: klik dua bus, menghasilkan saklar bus-bus. Saklar bus-cabang dibuat lewat Excel, CSV, atau impor, atau di panel properti: chip "Jenis" mengubah bus-bus menjadi bus-cabang dan sekaligus memilih cabang yang sah (saluran atau trafo yang menghubungkan kedua bus lama, selain itu cabang pertama pada bus `a`) dalam satu langkah riwayat, dan chip "Ujung kedua" memilih cabang lain pada bus `a` (bus-cabang) atau bus lain ber-kV sama (bus-bus). Bila bus `a` tidak punya cabang, perubahan ke bus-cabang ditolak dengan pesan (`test_saklar_bus_cabang_diatur_di_aplikasi`). Saklar bus-cabang dari Excel yang cabangnya salah (PF01) diperbaiki dengan chip yang sama. Klik ganda pada simbol saklar mengubah statusnya dan tercatat sebagai satu langkah riwayat. Menghapus bus atau cabang yang dirujuk saklar atau trafo tiga belitan ikut menghapus elemen itu dalam satu langkah, dan undo memulihkan semuanya (`test_hapus_bus_ikut_hapus_saklar_dan_trafo3`).
7. **Validasi data.** Data saklar atau trafo tiga belitan yang tidak sah memblokir hitungan dengan PF01 (alarm), seperti data saluran yang tidak sah: ujung yang tidak ada; saklar bus-bus yang menghubungkan bus dengan kV berbeda; saklar bus-cabang yang cabangnya tidak menyentuh bus `a`; urutan kV HV >= MV >= LV dilanggar; vk atau MVA kosong; vkr >= vk; juga bus belitan berulang dan belitan yang reaktansinya nol setelah diubah ke bintang (pandapower menolak trafo setara seperti itu).

### 14.3 Penataan otomatis dan pemeriksa model

- `core/layout.py`: ketetanggaan penataan berlapis memuat saklar bus-bus (terbuka atau tertutup) dan trafo tiga belitan (HV ke MV dan HV ke LV), selain saluran dan trafo. Bus yang hanya tersambung lewat saklar atau trafo tiga belitan karenanya ditata pada blok dan lapisan jaringannya, bukan sebagai komponen lepas (`test_layout_memakai_saklar_dan_trafo3`). Penghitung persilangan tetap hanya memakai saluran dan trafo.
- `core/diagnose.py`: saklar bus-bus beroperasi (terbuka atau tertutup; kedua busnya harus setegangan) memberi satu suara kV, seperti bus di ujung lain saluran: "Bus X di seberang saklar S bertegangan ... kV". Bus di balik kopel tidak lagi dianggap tanpa dukungan cabang, jadi usulan skala MW bebannya tetap berkeyakinan tinggi bila bus seberangnya mendukung (`test_diagnosis_tidak_menganggap_bus_tersambung_saklar_terisolasi`). Trafo tiga belitan tidak memberi suara, karena rating belitannya sama dengan kV bus menurut definisi.
- `engine/diagnose_pf.py` (DG11): pulau hasil memuat bus model, sedangkan pulau rencana hitung memuat bus model hitung (wakil dan bus bintang). Langkah "elemen di sekitar bus tersangka" mencocokkan keduanya lewat `convert.model_buses(isl.bus_ids, plan.topo)`, dan belitan (`Winding`) dilaporkan sebagai trafo tiga belitan asalnya (jenis `trafo3`, judul "T3 belitan HV"). Sebelumnya langkah itu tidak pernah menemukan pulau pada model dengan saklar atau trafo tiga belitan (`test_sekitar_bus_tersangka_pada_model_dengan_saklar_dan_trafo3`).

### 14.4 Hasil dan tampilan

Bus yang tergabung ditandai "tergabung ke <wakil>" pada panel properti dan halaman hasil; bus wakil menyebut anggota simpul gabungannya. Kartu pembebanan maksimum, tabel trafo, label kanvas, dan ekspor memakai baris per belitan dengan label sisinya. Bus bintang tidak muncul di mana pun.

### 14.5 Impor dari pandapower

| pandapower | NUSAGRID |
|---|---|
| `trafo3w` | `Trafo3` `T3W{i}`: `sn_hv/mv/lv_mva` -> MVA belitan; `vk_hv_percent` -> `vk_hm`, `vk_mv_percent` -> `vk_ml`, `vk_lv_percent` -> `vk_hl` (sama untuk vkr); `shift_mv_degree`/`shift_lv_degree` -> `shift_mv`/`shift_lv` (0 tidak ditulis); tap rasio (Ratio/Symmetrical, tanpa langkah sudut) di sisi `hv` dengan `tap_at_star_point=False` -> `tap_pos`, `tap_neutral`, `tap_min`, `tap_max`, `tap_step` |
| `switch` `et="b"` | `Switch` `S{i}` bus-bus; `closed` disalin |
| `switch` `et="l"`/`"t"` | `Switch` `S{i}` bus-cabang ke `L{element}`/`T{element}`; `closed` disalin |
| `switch` `et="t3"` | tidak diimpor, dengan peringatan (trafo tetap terhubung) |

- Dengan peringatan impor: Pfe dan i0 trafo3w bukan nol diabaikan; tap di sisi MV/LV, di titik bintang, bersudut, atau bertabel karakteristik menjadi tap netral (kolom tap kosong); rating belitan yang berbeda dengan kV bus diganti kV bus; Vkr di luar 0 sampai Vk menjadi Vkr tipikal; trafo3w dengan dua belitan pada bus yang sama, MVA atau Vk tidak positif, atau kV bus tidak berurutan HV >= MV >= LV dilewati. Switch bus-bus antara kV berbeda, atau bus-cabang yang tidak berada di ujung cabangnya, tidak diimpor; switch bus-bus tertutup berimpedansi dianggap tanpa impedansi; cabang dengan switch terbuka diimpor dan peringatannya menyebut bahwa pengisian atau magnetisasi dari ujung yang tetap terhubung tidak dihitung.
- Perubahan perilaku: sebelum tahap 4 importer menggabungkan bus di balik switch bus-bus tertutup dan membuang cabang di balik switch terbuka. Kini bus dan cabang diimpor apa adanya beserta saklarnya, dan reduksi topologi yang menggabungkan atau mengeluarkannya saat hitungan; angka aliran dayanya sama. Sidik model hasil impor jaringan pandapower yang punya switch atau trafo3w karenanya berbeda dari impor sebelum tahap 4. Setpoint jaringan luar dan pembangkit tetap diselaraskan per kelompok bus yang disatukan switch bus-bus tertutup, dan peringatan "lebih dari satu slack per pulau" menghitung kelompok seperti itu sebagai satu simpul.
- `test_hasil_impor_topologi_cocok_runpp` mengimpor jaringan dengan `trafo3w` (bertap), switch bus-bus tertutup, dan switch saluran terbuka dan tertutup, lalu membandingkannya dengan `runpp` berkas asli: |dV| <= 1e-6 pu dan cek silang lulus. Pembanding `runpp(init="flat")` tidak konvergen bila trafo3w bergeser fasa 30°/150°, jadi geser fasa diuji lewat pemetaan kolomnya dan lewat `test_trafo3_cocok_pandapower_langsung`.

### 14.6 Keterbatasan

- Trafo tiga belitan: tanpa rugi besi dan arus magnetisasi, tap hanya di sisi HV tanpa OLTC, tanpa tap bersudut; rating belitan selalu kV bus.
- Aliran daya tak seimbang tidak menghitung pulau yang memuat trafo tiga belitan beroperasi (UB09). Hubung singkat sudah menghitungnya (bagian 19).
- Saklar tidak berimpedansi. Saklar bus-cabang terbuka mengeluarkan cabangnya seluruhnya (Keputusan 2). Switch pandapower pada trafo3w tidak diimpor.
- Bus yang digabung saklar mendapat salinan hasil wakilnya; aliran daya yang melewati saklar itu sendiri tidak dilaporkan.

## 15. Peta geografis (proyek 2, tahap 1)

Tahap 1 mengganti peta Kalimantan Barat bergaya dengan peta dunia Web Mercator di atas peta dasar Natural Earth bawaan. Spec: `docs/superpowers/specs/2026-12-20-peta-geografis-design.md` (§7.1 sampai 7.3, §10, §11, §14.1, §14.3). Tahap berikut: (2) menyunting GI dan rute plus Excel dan DG12 (bagian 16), (3) lapisan ubin dan cache (bagian 17), (4) KML/GeoJSON (bagian 18).

### 15.1 Susunan

- `core/geo.py` (tanpa Qt): `project`/`unproject` Web Mercator (EPSG:3857, lintang dipotong ke ±85,0511°, bujur dinormalkan ke [-180, 180), jadi bujur di luar ±180 berputar ke sisi lain dunia; `canvas_click_map` menormalkan bujur klik dengan cara yang sama), `world_px(zoom)` = 256 x 2^zoom, jarak haversine (jari-jari 6.371,0088 km), `polyline_km`, `fit_view` (tepi 48 px, zoom paling besar 14; satu titik: zoom 10; kosong: peta dunia 0°, 0°, zoom 1,5), dan `metres_per_px`.
- `core/basemap.py` (tanpa Qt): memuat `nusagrid/assets/basemap/ne.json.gz` (JSON gzip, koordinat selisih bilangan bulat berskala 1e-4°). Lapisan diterjemahkan per jenis dan tingkat detail saat pertama diminta, dengan indeks kisi 10°. Asetnya dibuat sekali oleh `tools/build_basemap.py` (butuh internet, hanya pengembang) dari GeoJSON Natural Earth; daftar sumber dan penyederhanaannya ada di `LICENSE.txt` di folder yang sama.
- `ui/basemap_item.py`: `BasemapItem` dan `BasemapPaths` (peta dasar) serta `_BasemapLoader` (pemuat latar bersama).
- `ui/geomap.py`: `GeoView` (tampilan), `LineBatch` (semua saluran sebagai satu butir gambar), `SiteNode` (titik GI), dan `declutter_sites` (aturan label GI).

### 15.2 Koordinat adegan dan navigasi

- Adegan memakai piksel dunia Web Mercator pada zoom adegan (zoom pecahan boleh, 1 sampai 19). Karena adegan dibangun ulang pada setiap zoom, titik, label, dan chip berukuran tetap di layar, dan penempat label skematik (`Occupancy`) berlaku tanpa perubahan.
- Menggeser (seret kiri di ruang kosong dengan alat Pilih, atau seret tengah) hanya menggulir, tanpa membangun ulang. Setelah geseran selesai (tombol dilepas, atau gulir diam 200 ms) adegan dibangun ulang sekali supaya label hasil mengikuti bagian yang kini terlihat.
- Roda menskalakan transform seketika ke arah kursor (0,5 tingkat per takik); adegan dibangun ulang sekali pada zoom baru setelah roda diam 150 ms, dan titik di bawah kursor tetap di bawah kursor.
- Tampilan (lat, lon, zoom) dipegang `UiState.map_view`, terpisah dari zoom diagram `UiState.zoom` (50 sampai 200 %). Tombol perbesar dan perkecil peta mengubah zoom ±1; "Sesuaikan" memakai `fit_view`.
- Model yang melintasi garis tanggal 180° belum didukung: `fit_view` memakai bujur terkecil dan terbesar, jadi GI di 179° BT dan 179° BB dipaskan sebagai rentang hampir selebar dunia, bukan sebagai rentang sempit yang melintasi garis tanggal. Peta juga tidak berulang ke kiri dan kanan.

### 15.3 Peta dasar

- Lapisan dan tingkat detail: daratan 110m di bawah zoom 4, 50m sampai di bawah zoom 6, 10m mulai zoom 6; danau 50m/10m mulai zoom 4; sungai mulai zoom 5; batas negara ikut daratan; batas provinsi (Douglas-Peucker 0,01°) mulai zoom 5; kota tampil bila zoom >= scalerank / 2 + 2. Aset sekitar 4 MB (batas 15 MB).
- Pemuat latar (`_BasemapLoader`) memuat aset dan menerjemahkan lapisan zoom yang diminta di utas latar; utas Qt tidak pernah menunggu. Jaringan tampil lebih dulu dan `BasemapItem` ditambahkan begitu lapisannya siap. Setiap pekerjaan yang menerjemahkan lapisan baru diakhiri `gc.collect()` lalu `gc.freeze()`, supaya jutaan objek peta dasar tidak ditelusuri lagi oleh koleksi generasi 2 (sekitar 250 ms setelah aset dimuat dan 30 sampai 50 ms lagi setelah lapisan 10m, terukur) dan sampah tidak ikut dibekukan. Pekerjaan yang hanya meminta lapisan yang sudah ada tidak membekukan apa pun.
- Bila aset gagal dimuat (hilang atau rusak), peta tetap berjalan tanpa peta dasar dan menampilkan pesan di tengah atas: "Peta dasar tidak dapat dimuat. Jaringan tetap tampil tanpa peta dasar." (`test_peta_dasar_gagal_dimuat_memberi_pesan`).
- `BasemapPaths` membangun ubin 256 x 256 px (zoom adegan, tema, rasio piksel) di utas latar dari path yang diproyeksikan sekali per zoom path (zoom dibulatkan ke 0,25) dan digabung per sel; poligon besar dibelah dengan pohon empat. Bingkai hanya menempel ubin yang siap; ubin zoom sebelumnya mengisi sementara. Selama bingkai digambar atau adegan dibangun, pekerja berhenti di titik jeda berikutnya (`hold`), karena keduanya berbagi GIL.
- Memori ubin dibatasi 192 MB (`BasemapPaths.BYTES_MAX`), termasuk ubin zoom sebelumnya. Satu ubin berisi memakan 256 KB x rasio piksel² (dpr 2: 1 MB); ubin kosong (laut) tidak memakan memori. Prefetch membangun layar ditambah setengah layar ke tiap sisi: viewport 1920 x 1080 sekitar 170 ubin, yaitu sekitar 43 MB pada dpr 1 dan 170 MB pada dpr 2. Ubin zoom sebelumnya mengisi sementara bagian layar yang belum siap setelah zoom berganti, lalu dilepas begitu semua ubin layar pada zoom baru siap. Bila memori lewat batas, ubin zoom sebelumnya yang tidak dibutuhkan layar dilepas lebih dulu, lalu ubin zoom ini yang terjauh dari pusat (jarak dinormalkan dengan ukuran cincin) sampai tinggal satu cincin. Ubin layar dan ubin zoom sebelumnya yang menutupi bagian layar yang belum siap tidak pernah dilepas, jadi peta dasar tidak pernah berlubang karena batas ini (`test_batas_memori_ubin_termasuk_zoom_sebelumnya`, `test_ubin_zoom_lama_dilepas_setelah_layar_lengkap`).
- Warna mengikuti tema; ganti tema membangun ulang ubin. Atribusi "Natural Earth", skala, penunjuk utara, dan label lintang-bujur digambar di lapisan depan dalam koordinat viewport.

### 15.4 Label menurut zoom

Keputusan rencana 6, sesuai spec §10 (tidak ada label yang saling menimpa):

- Saluran yang panjangnya di layar kurang dari 60 px (`LINE_LABEL_MIN_PX`) tanpa label: label kode maupun label hasil.
- Label GI dipilih rakus menurut urutan alarm, waspada, tegangan bus teratas tertinggi, lalu urutan model. Sebuah GI tanpa label bila titiknya kurang dari 24 px (`SITE_LABEL_GAP_PX`) dari GI yang sudah berlabel, atau kotak labelnya menimpa label GI yang sudah ada. Syarat kedua perlu karena label GI selebar 80 sampai 130 px di kanan atas titiknya, sehingga dua GI yang berjarak lebih dari 24 px pun dapat bertumpuk labelnya (zoom 6 di Kalbar). GI tanpa label juga tanpa label hasil, bar bauran, dan teks MW.
- Titik dan warna status selalu tampil. `GeoView.visible_labels()` mengembalikan (jenis, id) label yang tergambar: ("line", id saluran) dan ("bus", bus teratas GI).
- Label hasil hanya dibuat untuk GI dan saluran yang terlihat (ditambah tepi 4 px); setelah geseran selesai adegan dibangun ulang supaya label mengikuti bagian yang baru terlihat (15.2).
- Akibatnya pada tata letak padat `tests/crowd_cases.py` (gugus 14 sampai 33 px pada `KALBAR_VIEW`) tiap benih tinggal satu label hasil, dan anggaran tabrakan peta di `test_peta_padat_menjaga_anggaran_tabrakan_label` turun dari 73 (terukur 63) menjadi 0. Penempat label peta pada tata letak padat kini praktis hanya teruji lewat skematik dan model contoh.

### 15.5 Tampilan tersimpan

Pusat dan zoom disimpan di `QSettings("NUSAGRID", "App")` dengan kunci `mapView/<12 huruf awal sha1 path absolut berkas>` dan nilai `"lat,lon,zoom"`, bukan di berkas model: menggeser tidak menandai model berubah, tidak masuk riwayat, dan tidak mengubah sidik model. Kuncinya berkas tempat model terakhir disimpan atau diimpor (`FileActions.model_path`). Disimpan saat model ditutup, saat model lain dibuka, dan saat aplikasi keluar; model tanpa berkas tidak disimpan. Berkas tanpa tampilan tersimpan memakai "Sesuaikan" saat peta tampil.

### 15.6 Bus baru (perubahan perilaku, spec §14.1)

- Bus yang dibuat di diagram satu garis tidak lagi diberi koordinat dari letaknya di diagram (`sld_to_geo`, yang terkunci ke Kalbar, dihapus). Lintang dan bujurnya kosong, dan bus itu tidak tampil di peta sampai koordinatnya diisi di tabel.
- Bus yang dibuat dengan alat Bus di peta mendapat lintang dan bujur titik klik (dibulatkan 6 desimal) di mana pun di dunia, dan ditempatkan di diagram satu garis di tepi kanan: x = x terbesar + 160, y = y bus terakhir. Menambah bus ke GI yang sudah ada dengan mengklik titiknya adalah tahap 2 (spec §14.2).

### 15.7 Kinerja

Batas spec §11 pada model 2.000 bus: geser dan perbesar <= 50 ms per bingkai, bangun ulang <= 300 ms. `test_peta_geser_dan_zoom_cepat` (`NUSAGRID_PERF=1`) memakai `spread_2000`: 2.000 GI di kisi berjitter 50 x 40 dari 95° sampai 141° BT dan 10° LS sampai 6° LU, dirangkai saluran berkelok (`realistic_2000` menaruh semua bus di satu GI, jadi tidak menguji geografi). Terukur di Windows (offscreen), tampilan "Sesuaikan" (zoom 4,9, 2.000 titik terlihat) dan zoom 8,5 di Jawa: gulir paling lama 30 sampai 40 ms, roda 15 sampai 35 ms, bangun ulang termasuk bingkai pertama 125 sampai 250 ms, dan bangun ulang setelah geseran 140 sampai 240 ms. Yang membuatnya muat:

- Saluran digambar `LineBatch`: satu path per gaya, sedangkan butir tiap saluran tetap ada untuk klik, tooltip, dan penempat label tetapi bertanda `ItemHasNoContents`. Menggambar 2.000 saluran satu per satu dari Python memakan sekitar 20 ms per bingkai.
- `SiteNode` memakai `DeviceCoordinateCache`: tiap titik digambar sekali ke pixmap, bingkai geser hanya menempelnya (sebelumnya sekitar 40 ms per bingkai untuk 2.000 titik). Saluran sengaja tidak memakai cache yang sama: pada percobaan, 2.000 pixmap saluran yang bertumpuk membuat bingkai geser dua kali lebih lambat.
- Pembangkit per GI dicari lewat indeks bus, bukan dengan memindai semua pembangkit untuk tiap GI (sekitar 90 ms per bangun ulang pada 2.000 GI).

### 15.8 Keterbatasan tahap 1

- Belum ada rute saluran (saluran lurus antar-GI), menyeret GI, lapisan ubin peta daring, maupun impor atau ekspor KML/GeoJSON. Semuanya ditambahkan pada tahap 2 sampai 4 (bagian 16 sampai 18).
- Model yang melintasi garis tanggal 180° belum didukung (15.2).
- Bus yang berbagi GI digambar pada koordinat bus pertamanya yang berkoordinat; koordinat bus lain di GI itu diabaikan di peta.
- Tampilan tersimpan mengikuti path berkas: memindahkan atau mengganti nama berkas kehilangan tampilannya, dan dua salinan berkas yang sama punya tampilan sendiri-sendiri.

## 16. Peta geografis (proyek 2, tahap 2)

Tahap 2 membuat GI dan rute saluran dapat disunting langsung di peta, menyimpan rute di Excel dan CSV, dan memberi tahu bila panjang saluran berbeda dari panjang rutenya. Spec: `docs/superpowers/specs/2026-12-20-peta-geografis-design.md` (§7.1, §8, §10, §11, §14.2, §14.4 kalimat terakhir). Tahap berikut: (3) lapisan ubin dan cache (bagian 17), (4) KML/GeoJSON (bagian 18).

### 16.1 Keputusan rencana

1. **DG12 hanya menilai saluran yang punya titik belok.** Panjang bawaan saluran baru adalah jarak lurus × 1,2. Bila garis lurus ikut dinilai, hampir semua saluran tanpa rute memberi temuan palsu.
2. **DG07 tidak menilai saluran yang punya rute.** DG12 lebih teliti untuk saluran itu, dan dua temuan untuk kolom yang sama membingungkan.
3. **DG12 menawarkan perbaikan "Ubah panjang saluran menjadi panjang rute"** dengan keyakinan sedang, jadi tidak ikut tombol "Perbaiki semua yang berkeyakinan tinggi". Selisih dihitung terhadap panjang rute: |len − rute| / rute > 0,10.
4. **Panel saluran:** "Panjang rute" bila ada titik belok, "Jarak lurus GI" bila tidak ada. Tanpa koordinat: "–".
5. **Saluran sejajar:** jarak antarsirkuit 5 px di layar, dikelompokkan menurut pasangan GI dan rute yang sama (arah a–b atau b–a dianggap sama).
6. **Bus baru pada GI yang ada:** 150 kV (bawaan alat Bus), koordinat dan `site` GI itu. Di diagram diletakkan di bawah bus terbawah GI itu, turun per 80 px sampai kosong.
7. **Ekspor GeoJSON mengikuti rute sekarang**, bukan menunggu tahap 4, supaya berkas ekspor tidak berbeda dari peta.
8. **`Esc` selama menyeret membatalkan** tanpa langkah riwayat.

### 16.2 Susunan

- `Line.route`: tuple tak berubah berisi (lintang, bujur) titik belok, atau None. Kolom ini data tata letak: masuk `LAYOUT_KEYS` dan `OPTIONAL_KEYS`, tidak mengubah sidik model, dan tidak ditulis bila kosong. Koordinat lewat `geo.normalize_geo` (6 desimal, lintang dipotong, bujur dinormalkan).
- `core/route.py` (tanpa Qt) satu-satunya sumber geometri rute: `site_coords`, `line_points`, `line_route_km`. Peta, panel, DG12, dan ekspor GeoJSON memakainya.
- `Document.move_site`, `insert_bend`, `move_bend`, `delete_bend`, `add_bus_to_site`: masing-masing satu langkah riwayat; aksi tanpa perubahan tidak menambah langkah. Menghapus titik belok terakhir membuat `route` None.
- `ui/map_edit.py`: `MapEditor` menerima peristiwa tetikus `GeoView` lebih dulu. Selama menyeret (GI atau pegangan titik belok), model dan adegan tidak berubah: bayangan dan garis ke tetangganya digambar di lapisan depan (`drawForeground`), dan melepas tombol menjalankan satu perintah `Document`. Keadaan seretan tidak menyimpan butir adegan, karena adegan dapat dibangun ulang kapan saja (menekan GI memilihnya, dan pilihan memicu bangun ulang).
- `BendHandle(PickItem)`: pegangan titik belok saluran terpilih, persegi 8 px dengan area klik 14 px, z 3,5: di atas garis, titik GI, dan label (z 3). Rencana semula menaruhnya di bawah titik GI, tetapi label kode saluran tunggal berada di tengah garisnya, dan klik ganda di tengah garis (atau pada labelnya) menaruh titik baru tepat di sana; setelah bangun ulang label tergambar lagi di atas titik itu, sehingga pegangan yang lebih rendah tidak terlihat dan tidak dapat diseret. Karena itu pegangan digambar di atas label, dan `MapEditor.press` serta `GeoView.contextMenuEvent` mendahulukan pegangan di bawah kursor (`GeoView.bend_handle_at`) daripada butir lain di titik itu, termasuk titik GI. Pegangan hanya ada pada saluran terpilih, jadi yang tertutup olehnya sedikit (`test_belok_baru_di_bawah_label_dapat_diseret_dan_dihapus`). Letaknya pada rute yang disunting, bukan pada garis sirkuit sejajar yang digeser 5 px. Pegangan tidak punya `occupied_rect`, jadi memilih saluran tidak menggeser label hasil.
- Klik ganda dengan alat Pilih pada garis saluran atau label kodenya (`MapEditor.double_click`) menyisipkan titik di posisi kursor pada ruas terdekat (`polyline.nearest_segment` atas titik rute di adegan) dan memilih saluran itu. Klik ganda pada GI atau pegangan memulai seretan seperti tekanan biasa (klik lalu langsung seret); di ruang kosong tidak berbuat apa-apa.
- Klik kanan pada pegangan membuka `MapEditor.bend_menu` dengan satu aksi, "Hapus titik belok". Klik kanan di tempat lain diteruskan seperti sebelumnya.

### 16.3 Kinerja

`test_kinerja_rute` (`NUSAGRID_PERF=1`) memakai `spread_2000` dengan 3 titik belok per saluran (8.000 ruas): 20 bingkai gulir dan 20 bingkai seret GI masing-masing <= 50 ms, bangun ulang (minimum dari 3, termasuk bingkai pertama) <= 300 ms, pada tampilan "Sesuaikan" dan di Jawa zoom 8. Terukur di Windows (offscreen, laptop tersambung listrik, sekitar 10 kali): "Sesuaikan" gulir paling lama 32 sampai 49,3 ms (median 17 sampai 28 ms), seret paling lama 21 sampai 37 ms, bangun ulang (minimum dari 3) 160 sampai 215 ms; Jawa zoom 8 gulir paling lama 21 sampai 31 ms, seret 19 sampai 24 ms, bangun ulang (minimum dari 3) 205 sampai 276 ms. Dua angka paling dekat dengan batasnya: gulir paling lama pada "Sesuaikan" (median-nya hampir sama dengan model tanpa rute, jadi yang lebih lama adalah bingkai sesekali: ubin peta dasar, GC) dan bangun ulang di Jawa (ribuan label kode GI dan saluran untuk seluruh model).

- Saluran bersiku tetap digambar `LineBatch` sebagai ruas lepas (`polyline.strokes`) dengan pola putus-putus yang dibuat sendiri: satu subpath bersiku saja membuat Qt menggambar seluruh path lewat jalur lambat.
- Seret GI hanya menggambar ulang lapisan depan; menekan GI memilihnya dan memicu satu bangun ulang, yang diukur sebagai bangun ulang, bukan sebagai bingkai seret.

### 16.4 Keterbatasan tahap 2

- Titik belok hanya dapat disunting di peta atau lewat lembar Rute, tidak di panel properti maupun tabel data.
- Sirkuit sejajar berbagi rute hanya bila titik beloknya sama persis. Menyunting rute satu sirkuit memisahkannya dari kelompoknya; tidak ada perintah untuk menyunting rute semua sirkuit sekaligus.
- Lapisan ubin peta daring, KML, dan impor GeoJSON belum ada pada tahap ini (ditambahkan pada tahap 3 dan 4, bagian 17 dan 18). Garis tanggal 180° tetap belum didukung (15.2).

## 17. Peta geografis (proyek 2, tahap 3)

Tahap 3 menambah lapisan ubin milik pengguna di bawah jaringan, dari server XYZ dengan kunci API atau dari berkas MBTiles lokal, dengan cache disk untuk dipakai offline. Peta dasar bawaan tetap tergambar di bawahnya. Spec: `docs/superpowers/specs/2026-12-20-peta-geografis-design.md` (§2.3, §4, §5, §7.4, §11, §12). Tahap berikut: (4) KML/GeoJSON (bagian 18).

### 17.1 Keputusan rencana

1. **"Lapisan peta" dibuka dari tombol "Lapisan" di bilah judul peta**, di sebelah "Rencana"/"Hasil", bukan dari menu Tampilan: aplikasi tidak punya menu bar.
2. **Cache disk berupa satu berkas sqlite** `tiles.sqlite` di `QStandardPaths.CacheLocation` (variabel lingkungan `NUSAGRID_TILE_CACHE` menggantinya, dipakai tes). Kuncinya (sumber, z, x, y), sumber = 12 karakter awal sha1 templat URL. Kunci API tidak ikut dihitung, jadi mengganti kunci tidak membuang cache, dan kunci tidak pernah tersimpan di cache.
3. **Pembuangan LRU:** bila total ukuran melebihi batas, ubin yang paling lama tidak dipakai dihapus sampai total <= 90 % batas. Batas bawaan 500 MB, bisa diatur 50–5.000 MB. `set_limit` memakai aturan yang sama: dialog yang menurunkan batas langsung memangkas cache, tidak menunggu unduhan berikut.
4. **Kunci API di-percent-encode** sebelum menggantikan `{key}`. Pesan galat dan teks status tidak pernah memuat kunci; URL yang ditampilkan memakai `{key}`.
5. **Zoom ubin** = zoom efektif dibulatkan, dibatasi ke [minzoom, maxzoom]. Di atas maxzoom, ubin maxzoom diperbesar. Selama ubin belum tiba, ubin induk (sampai 3 tingkat di atasnya) yang sudah ada di memori diperbesar sebagai pengganti; bila tidak ada, peta dasar yang terlihat.
6. **Opasitas bawaan 100 %**, bisa diatur 30–100 %.
7. **Pesan status lapisan:** bila 6 permintaan berturut-turut gagal (satu yang berhasil memulai hitungan dari awal dan menghapus pesannya), tampil "Ubin tidak dapat dimuat (<alasan>). Peta dasar bawaan tetap tampil." di tengah atas peta, di tempat pesan peta dasar.
8. **MBTiles vektor (format `pbf`) ditolak** dengan pesan "Berkas MBTiles berisi ubin vektor (pbf) yang belum didukung. Pakai MBTiles raster (png atau jpg)."

### 17.2 Susunan

- `core/tiles.py` (tanpa Qt): `check_template` (skema `http`/`https`, nama server, `{z}`/`{x}`/`{y}`, dan penolakan `tile.openstreetmap.org` beserta subdomainnya, huruf besar/kecil diabaikan, dengan pesan `OSM_REJECT`), `tile_url`, `source_id`, `layer_zoom`, `tile_rect`, `visible_tiles`.
- `core/tile_store.py` (tanpa Qt): `TileCache` dan `MBTiles`/`open_mbtiles`. Cache boleh hilang kapan saja: berkas yang tidak bisa dibuka membuat `ok=False` dan semua metode tidak berbuat apa-apa; berkas rusak dipindah ke `<path>.rusak` (beserta `-journal`/`-wal`/`-shm` sisanya) lalu dibuat ulang sekali. `get()` tidak menulis: waktu pakai dikumpulkan di memori dan ditulis dalam satu transaksi pada `put()`, `set_limit()`, `close()`, atau bila 256 ubin menunggu; yang tertunda ditulis sebelum memangkas. Baca memakai busy timeout 20 ms, tulis 500 ms. MBTiles dibaca hanya-baca, baris memakai urutan TMS; tabel `tiles` boleh berupa view (skema `map`/`images` yang berbagi gambar). Berkas yang tidak terbaca, apa pun galatnya, memberi pesan "Berkas ini bukan MBTiles yang sah."; zoom metadata dibatasi ke 0–22 dan ditukar bila terbalik.
- `ui/tile_fetch.py`: `TileFetcher` mengunduh lewat `QNetworkAccessManager`, paling banyak 6 sekaligus; antrean melayani permintaan terbaru lebih dulu (ubin yang sudah mengantre dan diminta lagi maju ke depan), paling panjang 256 dengan yang tertua dibuang, dan `paint()` meminta lewat `batch()` sehingga dalam satu bingkai ubin tengah layar diunduh lebih dulu; User-Agent `NUSAGRID/<__version__>`, coba ulang paling banyak 2 kali per sesi pengaturan. Ubin dari memori (512 ubin), MBTiles, atau cache diberikan langsung dari `paint()`; ubin lain tiba lewat sinyal `ready`. Mode offline hanya membaca cache.
- `ui/tile_layer.py`: `TileLayerItem` (z `TILE_Z`, di atas peta dasar dan di bawah jaringan) meminta ubin yang terlihat dari `paint()`, sama seperti petak peta dasar. Baca disk/MBTiles dan dekode sinkron dibatasi `DECODE_BUDGET_MS` = 15 ms per `paint()`; ubin sisanya diminta lewat `TileFetcher.request_later`, yang membacanya pada putaran peristiwa berikut (paling lama 15 ms per putaran) lalu mengirimnya lewat `ready`. Ubin induk menutup celahnya.
- `ui/tile_settings.py`: `TileSettings` (`__repr__` menyamarkan kunci), `load_tile_settings`/`save_tile_settings` (grup `tiles` di `QSettings` pengguna; nilai salah atau di luar rentang diganti bawaan), `cache_path`, dan `TileDialog`.
- `GeoView.set_tile_settings` mengganti pengunduh dan cache lalu membangun ulang adegan; tidak menyimpan pengaturan. Pemasangan lapisan, saat `GeoView` dibuat maupun dari tombol, lewat `_install_tiles`: galat tak terduga membuat lapisan kembali tanpa lapisan dengan pesan "Lapisan ubin tidak dapat dipasang. Peta dasar bawaan tetap tampil.", jadi pengaturan tersimpan yang aneh tidak pernah menggagalkan jendela. Tombol "Lapisan" (`MapPane.tiles_btn`) membuka `MapPane.open_tile_dialog` (dapat diganti saat uji, seperti `confirm_fix_all`), lalu bila diterima menyimpan dengan `save_tile_settings(user_settings(), t)` dan menerapkannya. Pengaturan lapisan tidak menandai model berubah dan tidak masuk riwayat.
- `TileDialog`: "Terapkan" nonaktif selama isian tidak sah, dengan pesan dari `check_template` (XYZ) atau `open_mbtiles` (MBTiles) di bawah isian. Berkas MBTiles dibuka sekali untuk diperiksa lalu langsung ditutup. Dialog menerima cache milik pengunduh yang aktif (`GeoView.tile_cache()`, lapisan XYZ); tanpa itu dialog membuka `TileCache(cache_path())` sendiri untuk label "Terpakai … MB" dan tombol "Kosongkan cache", dan menutupnya di `done()`, karena di Windows berkas sqlite yang masih terbuka terkunci. Batas cache yang diubah diterapkan ke cache (`set_limit`) saat dialog diterima.

### 17.3 Keputusan selama pelaksanaan

- **Ubin induk dihitung, tidak ditulis tetap.** Tes ubin induk memuat induk dari ubin yang terlihat menurut tampilan (lintang 0, bujur 110, zoom 3: ubin (3, 6, 4), induknya (2, 3, 2)), bukan angka di rencana yang salah hitung.
- **Berhasil = HTTP 200, tanpa galat jaringan, dan dapat didekode.** Balasan 200 yang terputus di tengah jalan (`reply.error()` bukan `NoError`) atau berisi halaman HTML penyedia dihitung gagal: tidak disimpan di cache dan tidak digambar.
- **Pengunduh ditutup saat diganti.** `TileFetcher.close()` menghentikan unduhannya dan menutup pembaca MBTiles; `GeoView` memanggilnya setiap kali pengaturan diganti, dan menutup cache lama. Di Windows berkas yang masih terbuka tidak bisa diganti atau dihapus.
- **Di bawah minzoom − 1 lapisan tidak menggambar apa pun.** Bila zoom tampilan dibulatkan < minzoom − 1, lapisan tidak menggambar dan tidak meminta ubin, dan peta dasar yang terlihat; pada minzoom − 1 ubin minzoom masih digambar (diperkecil). Pembatasan ke [minzoom, maxzoom] di Keputusan 5 dimaksudkan untuk overzoom: tanpa aturan ini MBTiles bermula zoom tinggi meminta ribuan ubin per bingkai saat peta diperkecil.
- **Gelombang perbaikan tinjauan akhir.** MBTiles cacat (tile_data TEXT tanpa metadata format) dulu melempar `TypeError` dari `GeoView.__init__` pada setiap peluncuran; kini memberi pesan, dan pemasangan lapisan dijaga. Antrean FIFO diganti terbaru-dulu dengan batas 256. Bingkai dingin pada viewport besar dulu 75–140 ms (sentuhan `last_used` per ubin sekitar 0,6 ms, dekode PNG 15 KB sekitar 0,5–0,8 ms, semuanya sinkron); kini bagian lapisan dibatasi anggaran 15 ms. Atribusi yang tidak muat dipotong dari kanan, jadi atribusi penyedia tetap terbaca.
- **Tes tanpa internet.** Server ubin lokal (`http.server`) dan MBTiles kecil dibuat di tes, cache di `tmp_path`. Tes kunci API memakai `offline=True`, jadi server di templatnya tidak pernah dihubungi; tes itu juga memastikan kunci tidak ada di berkas Excel, GeoJSON, cache, teks status dan atribusi, maupun `repr` pengaturan. Tes yang menyentuh grup `tiles` di pengaturan pengguna menghapusnya sebelum dan sesudahnya.

### 17.4 Kinerja

`test_kinerja_lapisan_ubin` (`NUSAGRID_PERF=1`) memakai `spread_2000` dengan ubin berisik 10–20 KB yang berbeda-beda (96 PNG dibuat sekali per tes, dekode sekitar 0,5 ms) dari dua sumber: MBTiles lokal z=0–8 (tabel `map`/`images`) dan cache disk XYZ yang sudah terisi, dibaca dengan `offline=True` tanpa jaringan. Tiga tampilan ("Sesuaikan", Jawa zoom 8, Jawa zoom 7,6 dengan ubin z=8 diperkecil) dan dua ukuran viewport peta (bawaan tes 778 × 666 dan 1600 × 900). Untuk tiap kombinasi diukur:

- menyalakan lapisan (bangun ulang + bingkai pertama) <= 300 ms;
- satu bingkai gulir dengan memori pengunduh dikosongkan (semua ubin terlihat dingin, seperti sesudah zoom ubin berganti) dan 20 bingkai gulir;
- bangun ulang (minimum dari 3, termasuk bingkai pertama) <= 300 ms;
- bagian lapisan di setiap bingkai itu, termasuk bingkai menyalakan dan bingkai dingin, <= 25 ms (anggaran 15 ms + 10).

Setiap bingkai utuh <= 50 ms diperiksa pada ukuran bawaan. Pada 1600 × 900 peta 2.000 GI tanpa lapisan pun sudah melewati 50 ms (gulir paling lama tanpa lapisan 36–61 ms, terukur pada tampilan yang sama; jaringan dan peta dasar, sudah ada sebelum tahap 3), jadi di sana yang diperiksa bagian lapisannya, dan bingkai tanpa lapisan dicetak sebagai pembanding. Bingkai pertama sesudah bangun ulang 2.000 GI sudah 70–100 ms tanpa lapisan, jadi bingkai pertama sesudah lapisan dinyalakan diukur dengan batas bangun ulang.

Sebelum perbaikan (tes yang sama, 1600 × 900, tanpa anggaran dan dengan tulisan `last_used` per ubin): bagian lapisan saat menyalakan 20–91 ms (cache XYZ 54–91 ms), bingkai dingin 74–138 ms. Sesudahnya terukur di Windows (offscreen, laptop tersambung listrik, 2 kali): bagian lapisan paling lama 19,8 ms di semua bingkai dan kombinasi; ukuran bawaan: bingkai dingin 24,9–39,8 ms, gulir paling lama 14,2–37,9 ms, menyalakan 160–239 ms, bangun ulang (minimum dari 3) 101–188 ms; 1600 × 900: bingkai dingin 29,3–65,4 ms, gulir paling lama 34,7–55,3 ms (tanpa lapisan 35,8–60,9 ms), menyalakan 185–273 ms, bangun ulang (minimum dari 3) 114–211 ms.

### 17.5 Keterbatasan tahap 3

- Hanya ubin raster; MBTiles vektor ditolak.
- Penghitung gagal dan coba ulang berlaku per pengunduh, yaitu per sesi pengaturan: menerapkan pengaturan lagi mencoba ulang ubin yang tadinya gagal.
- Templat XYZ yang salah tetap membuka berkas cache (tanpa dipakai) sampai pengaturan diganti.
- Bingkai utuh peta 2.000 GI pada viewport 1600 × 900 bisa melewati 50 ms, dengan atau tanpa lapisan (jaringan dan peta dasar); bagian lapisan sendiri dibatasi 15 ms baca dan dekode.
- `TileCache.get` yang tertahan kunci proses lain lebih dari 20 ms dianggap tidak ada: daring ubinnya diunduh lagi, offline ubinnya dianggap tidak ada sampai pengaturan diterapkan lagi.

## 18. Peta geografis (proyek 2, tahap 4)

Tahap 4 mengimpor lokasi GI dan rute saluran dari berkas KML, KMZ, atau GeoJSON ke model yang sedang terbuka, dengan pencocokan nama dan ringkasan sebelum diterapkan, dan menambah ekspor KML. Ekspor GeoJSON dan KML memuat label hasil studi bila hasilnya sah. Spec: `docs/superpowers/specs/2026-12-20-peta-geografis-design.md` (§2.6, §5, §9.1, §9.2, §12, §14.4, §14.5, §14.6). Rencana: `docs/superpowers/plans/2026-12-25-peta-geografis-tahap-4.md`. Ini tahap terakhir proyek 2.

### 18.1 Keputusan rencana

1. **Impor ditaruh di popover Impor**, karena aplikasi tidak punya menu bar Berkas. Baris "GeoJSON jaringan (GIS)" yang selama ini nonaktif diganti dengan baris aktif "Lokasi dan rute (KML/GeoJSON)", keterangan ".kml, .kmz, .geojson: lokasi GI dan rute saluran ke model ini". Impor ini tidak mengganti model; isinya diterapkan ke model yang sedang terbuka.
2. **Pasangan GI untuk LineString diambil dari dua sumber.** Bila ID saluran tidak cocok, pasangan nama GI ujung dicari dari (a) properti `dari`/`ke` atau `from`/`to`, seperti yang ditulis ekspor NUSAGRID, lalu (b) nama fitur yang dipisah " - ", " – ", " — ", " ke ", atau " to ". Pemisah harus berspasi, supaya nama bertanda hubung tidak terpotong.
3. **Fitur ganda dan bentrok tidak diterapkan.** Dua Point berkoordinat berbeda untuk GI yang sama, atau dua LineString berbeda untuk saluran yang sama, masuk ringkasan sebagai "ganda". Point yang cocok dengan lebih dari satu GI masuk sebagai "ambigu" (§14.5).
4. **"Ditimpa"** berarti GI yang sudah berkoordinat mendapat koordinat lain (selisih lebih dari 1 m), atau saluran yang sudah punya titik belok mendapat rute lain. Koordinat yang sama tidak dihitung, sehingga mengimpor ulang berkas ekspor sendiri memberi 0 ditimpa.
5. **Batas berkas.** Lebih dari 50 MB ditolak (KMZ: ukuran KML setelah diekstrak). KML yang memuat DOCTYPE ditolak dengan pesan "Berkas KML memuat deklarasi DOCTYPE yang tidak didukung.", untuk mencegah serangan entitas XML. KMZ harus berisi tepat satu berkas `.kml`.
6. **Hasil studi di ekspor.** Bila studi terpilih punya hasil yang sah (`UiState.canvas_view()` tidak None), GI mendapat label lokasi (`site`) dan saluran label cabang (`branch("line", id)`), sama dengan yang tampil di peta: `hasil` berisi teksnya dan `status_hasil` bernilai `ok`, `caution`, atau `alarm`. Bila hasilnya tidak sah, kedua properti tidak ditulis. Berlaku untuk aliran daya, hubung singkat, dan tak seimbang.
7. **Warna KML** mengikuti kelas tegangan terdekat, aturan yang sama dengan `ui/canvas.kv_color`, dari `tokens.LIGHT` (bukan tema aktif), dalam format KML `aabbggrr`; mis. 150 kV `#0B7FB0` menjadi `ffb07f0b`.

### 18.2 Susunan

- `core/geo_files.py` (tanpa Qt): `read_geo_file(path) -> (fitur, peringatan)` membaca `.kml`, `.kmz`, `.geojson`, dan `.json` menjadi `GeoFeature` (jenis `point` atau `line`, nama, properti, koordinat (lat, lon) tanpa ketinggian); galat berkas berupa `GeoFileError` yang pesannya siap ditampilkan. KML dibaca dengan `xml.etree` tanpa memandang namespace (KML 2.2 dan `earth.google.com/kml/2.x`), termasuk Placemark di dalam Folder dan MultiGeometry bersarang (tumpukan sendiri, bukan rekursi). Polygon dan geometri lain dihitung di peringatan. Modul yang sama menulis KML: `kml_color`, `to_kml`, `export_kml`. `to_kml` memakai fitur `excel_io.to_geojson`, jadi titik, rute, properti, dan label hasilnya sama persis dengan GeoJSON: Document "NUSAGRID jaringan <tahun>", folder "Gardu induk" dan "Saluran", ExtendedData, LineStyle selebar 3. Teks di-escape oleh ElementTree, koordinat ditulis dengan presisi penuh (`repr` float), dan dokumen tidak memuat DOCTYPE, jadi berkasnya terbaca lagi oleh pembaca yang sama.
- `core/geo_match.py` (tanpa Qt): `norm_name` dan `build_import_plan(net, fitur, peringatan) -> GeoImportPlan`. `norm_name` memakai bentuk Unicode NFKC, huruf kecil, membuang awalan GI/GITET/Gardu Induk (juga "GI."), dan mengabaikan tegangan di depan atau di belakang nama ("150 kV", "500kV", "150/20 kV", "(150 kV)"); nama yang hanya berisi tegangan tidak dikosongkan. Nama dicocokkan dengan kode bus, kode GI, nama GI, dan nama bus. Untuk pasangan dari nama fitur, awalan SUTT/SUTET/SKTT/SKTM dan tegangannya dibuang dulu. Pasangan saluran dicari lewat indeks `{frozenset(GI a, GI b): [saluran]}` yang dibuat sekali per pencocokan. Rencana berisi koordinat GI baru (`sites`) dan rute baru (`routes`), penghitung cocok, daftar ditimpa, diisi dari ujung rute, tidak cocok, ambigu, ganda, dan peringatan, serta `summary_lines()` untuk dialog. Model tidak diubah.
- `Document.apply_geo_import(plan, source)` (`source`: nama berkas sumber) menerapkan rencana sebagai satu langkah riwayat; satu kali urungkan mengembalikan semua koordinat dan rute.
- `ui/geo_import_dialog.py`: `GeoImportDialog` menampilkan ringkasan (dapat digulir, teks polos sehingga nama dari berkas tidak ditafsirkan sebagai HTML) dan peringatan di area tersendiri, dengan tombol "Batal" dan "Terapkan". `FileActions.import_geo_to(path)` adalah lapis tanpa dialog berkas; `confirm_geo_import` dan `show_geo_info` dapat diganti saat uji.
- `excel_io.to_geojson(net, year, view=None)`, `export_geojson(..., view=None)`, `to_kml`/`export_kml(..., view=None)`: `view` diakses dengan duck typing (`site(bus_ids)`, `branch(kind, id)`), jadi inti tidak mengimpor engine. GI dan saluran rencana (belum beroperasi pada tahun model) tidak diberi label, sama seperti di peta. `FileActions.export_geojson_to` dan `export_kml_to` meneruskan `state.canvas_view()`.

### 18.3 Keputusan selama pelaksanaan

- **Penolak DOCTYPE memakai pengurai XML**, bukan pencarian teks: pra-lintasan expat dengan `StartDoctypeDeclHandler` berhenti begitu elemen akar tercapai. Pengodean berkas, komentar, dan CDATA yang memuat teks `<!DOCTYPE` atau `<!ENTITY` ditangani dengan benar (yang di dalam komentar atau CDATA tidak ditolak). Pengodean yang tidak didukung memberi "Berkas KML tidak dapat dibaca: …", bukan galat mentah.
- **KMZ dari macOS.** Entri `__MACOSX/` dan berkas bayangan `._*` diabaikan saat menghitung berkas `.kml`, jadi arsip buatan Finder tidak ditolak sebagai "dua berkas KML".
- **Rencana hanya memuat perubahan nyata.** `sites`, `routes`, `overwritten_sites`, dan `overwritten_lines` hanya berisi yang benar-benar berubah, sedangkan penghitung cocok tetap menghitung semua yang cocok. Rencana yang kosong (`is_empty()`) tidak membuka dialog konfirmasi: bila ada yang cocok tampil "Tidak ada perubahan: lokasi dan rute di berkas sudah sama dengan model.", bila tidak ada "Tidak ada GI atau saluran yang cocok.", dan model tidak ditandai berubah.
- **Arah LineString bila kedua GI ujung belum berkoordinat** diambil dari urutan pasangan GI (nama fitur atau `dari`/`ke`/`from`/`to`): "SGK - PNK" yang digambar dari Singkawang ke Pontianak, diterapkan ke saluran pnk→sgk, tidak menukar kedua GI. Bila urutan tidak diketahui (cocok lewat ID tanpa `dari`/`ke`), LineString dianggap dari ujung a ke ujung b. Bila salah satu GI berkoordinat, arah tetap ditentukan dari jaraknya.
- **KMZ dibaca terbatas.** Ukuran di header zip tidak dipercaya: KML di dalamnya dibaca paling banyak 50 MB + 1 byte, dan kompresi selain Stored dan Deflate ditolak dengan "Berkas KMZ memakai kompresi yang tidak didukung. Simpan ulang dengan kompresi biasa (Deflate).", sehingga bom zip tidak diekstrak seluruhnya.
- **LineString ganda yang identik diterapkan sekali.** Dua fitur dengan geometri sama untuk saluran yang sama (mis. sekali lewat ID dan sekali lewat pasangan GI) tidak dianggap ganda; setiap saluran diberi rute sekali. Ringkasan mendapat baris tambahan "Rute yang akan ditimpa (N): …", karena "ditimpa" pada Keputusan 4 juga berlaku untuk rute.
- **Ringkasan panjang dapat digulir**, dan setiap daftar nama dibatasi 20 nama, lalu "dan N lainnya". Daftar GI yang koordinatnya diisi dari ujung rute dibatasi dengan cara yang sama.
- **Baris KML ditambahkan di akhir `EXPORT_ROWS`** (indeks 9), bukan di indeks 4 seperti rencana, supaya indeks baris lama tidak bergeser (`RESULT_EXPORT_ROWS` tetap (6, 7), `STUDY_EXPORT_ROW` tetap 8; konvensi yang dijaga `tests/test_ui_result_export.py`). Keterangan baris GeoJSON dan KML: "Titik GI dan rute saluran, dengan hasil studi bila sah".
- **Popover dapat digulir.** Sepuluh baris (44 px judul + 10 × 46 px) tidak muat pada tinggi jendela minimum 620 px (bagian 4.10). `Popover` kini menaruh baris di dalam `VScroll` dan tingginya dibatasi ruang kolom tengah (`CenterColumn.place_popover` memanggil `set_max_height`, jarak bawah 12 px); judul tetap di atas. Pada ukuran jendela yang cukup semua baris tampil tanpa gulir seperti sebelumnya.
- **Angka di ExtendedData KML** berformat Indonesia (koma desimal, nol di belakang dibuang) dan daftar dipisah titik koma, mis. tegangan GI Singkawang "275; 150". GeoJSON tetap memakai angka dan daftar JSON.
- **Ekspor lalu impor kembali** dijaga `test_ekspor_impor_bolak_balik`: berkas KML dan GeoJSON dari model contoh berute, diimpor ke model yang sama, memberi semua GI berkoordinat cocok, rute cocok, 0 ditimpa, 0 tidak cocok, dan rencana kosong. Karena rute dibandingkan persis, kedua ekspor menulis titik belok dengan presisi `normalize_geo` penuh (6 desimal).

### 18.4 Keterbatasan tahap 4

- Impor hanya mengisi koordinat GI dan titik belok saluran yang sudah ada; GI dan saluran baru tidak dibuat dari berkas, dan belum ada cara memasangkan fitur yang tidak cocok secara manual.
- KMZ hanya didukung bila berisi satu berkas KML; gambar dan gaya di dalamnya diabaikan. Gaya KML (warna, ikon) dari berkas impor tidak dibaca.
- Warna KML selalu dari tema terang, apa pun tema aktif.
- Label hasil di ekspor adalah teks label peta (`Tag.text`), bukan angka terpisah per kolom; untuk angka lengkap tetap gunakan ekspor hasil Excel atau CSV.
- Garis tanggal 180° tetap belum didukung (15.2).

## 19. Hubung singkat lengkap (proyek 3, tahap 1)

Tahap ini menambah studi gangguan satu titik (mode "Satu titik" pada halaman Hubung singkat), pentanahan netral Rn + jXn, data urutan nol trafo tiga belitan, dan membuat hitungan semua bus menerima trafo tiga belitan. Model tidak pernah diubah oleh studi. Kolom baru bersifat opsional (`core/model.OPTIONAL_KEYS`), jadi model tanpa data itu menghasilkan sidik model, berkas Excel, dan angka semua bus yang sama dengan sebelumnya. Spesifikasi: `docs/superpowers/specs/2026-12-25-hubung-singkat-lengkap-design.md`.

### 19.1 Modul

| Modul | Isi |
|---|---|
| `engine/fault_case.py` | Model hasil reduksi topologi menjadi matriks admitansi urutan Y0, Y1, Y2 satu pulau. Impedansi elemen meniru pandapower 3.5.6 `calc_sc`: KT trafo, KS power station unit, faktor c, urutan nol menurut vector group (termasuk mag0 dan si0), C0 saluran di Y0, dan geser fasa trafo +shift di Y1, -shift di Y2 |
| `engine/fault_native.py` | Penyelesai: kolom Zbus lewat `splu` (faktor LU disimpan per `FaultCase`) dan rumus Fortescue. Tidak mengenal `Network` |
| `engine/fault.py` | `run_fault`: pemeriksaan data, pulau titik gangguan, hasil per cabang, sumber, dan bus model, temuan, cek silang, metadata |
| `engine/present_study.py`, `engine/export_study.py` | Kartu, tabel, label kanvas (`FaultOverlay`), dan lembar Excel |

Antarmuka: `UiState` menyimpan mode (`sc_mode`), titik (`fault_point`), jenis, Rf, Xf, dan `fault_result`; titik tidak masuk berkas model dan dikosongkan bila elemennya dihapus. Penanda petir (`FaultMarkerItem`) digambar skematik dan peta dari `getattr(view, "fault_marker", None)` = (jenis, id, p), sehingga kedua kanvas tetap tidak mengenal studi: pada batang bus atau titik GI, atau pada p % panjang garis saluran yang tergambar (di peta, rute dari `core.route.line_points`). Penanda berada di atas label, di bawah pegangan titik belok, tidak menerima klik, dan dihindari penempat label.

### 19.2 Rumus

Metode sumber tegangan ekuivalen IEC 60909: EMF tiap sumber tegangan bernilai c Un/akar 3 (faktor c bus gangguan, sudut mengikuti geser fasa trafo), dan Vth, tegangan prafault di bus gangguan k, diperoleh dari solusi jaringan dengan EMF itu ditambah injeksi inverter. Vth sama dengan c Un/akar 3 hanya bila tidak ada injeksi inverter dan geser fasa trafo konsisten. Zf dijadikan pu pada basis bus k. Dengan Z0, Z1, Z2 elemen diagonal Zbus di k dan Vth tegangan prafault di k:

| Gangguan | Arus urutan di titik |
|---|---|
| 3 fasa | I1 = Vth / (Z1 + Zf) |
| 2 fasa | I1 = Vth / (Z1 + Z2 + Zf), I2 = -I1 |
| 2 fasa ke tanah | Zg = Z0 + 3 Zf; I1 = Vth / (Z1 + Z2 Zg / (Z2 + Zg)); I2 = -I1 Zg / (Z2 + Zg); I0 = -I1 Z2 / (Z2 + Zg) |
| 1 fasa ke tanah | I0 = I1 = I2 = Vth / (Z0 + Z1 + Z2 + 3 Zf) |

Tegangan urutan bus selama gangguan adalah tegangan prafault dikurangi kolom Zbus k kali arus urutan; arus cabang dari matriks admitansi ujung cabang. Komponen urutan nol tanpa shunt ke tanah dianggap mengambang (Z0 tak hingga): arus 1 fasa nol, dan 2 fasa ke tanah sama dengan 2 fasa tanpa impedansi gangguan (Zf berada pada jalur tanah yang tidak dialiri arus, jadi tidak dipakai).

### 19.3 Inverter: jumlah besaran IEC dan solusi fasor

Inverter adalah sumber arus yang menginjeksikan arus reaktif k x In pada urutan positif saja. Kasus minimum tidak mengikutsertakannya (IEC 60909-0:2016, sama dengan pandapower). Ada dua angka yang berbeda dan keduanya disengaja:

- **Ik" (angka utama)** mengikuti IEC 60909 seperti pandapower: Ik" sumber tegangan ditambah besaran sumbangan sumber arus. Ini yang dipakai untuk rating peralatan dan cek silang.
- **Arus fasa di titik, cabang, sumber, dan tegangan bus** berasal dari satu solusi fasor jaringan, sehingga memenuhi hukum Kirchhoff. Karena besaran dijumlah secara fasor, arus fasanya dapat sedikit lebih kecil daripada Ik".

Untuk 2 fasa ke tanah (tidak dihitung pandapower) Ik" adalah arus fasa terbesar dari solusi fasor.

### 19.4 Arah arus cabang

Cabang searah gangguan (`Tag.forward` benar, dari ujung a ke ujung b) bila Re((I1 ujung a / rot) x konjugat(I1 gangguan)) > 0, dengan rot = u[ujung a] / u[bus gangguan] yang membatalkan geser fasa trafo. Bila arus urutan positif cabang nol (mis. jalur netral trafo pada gangguan tanah), urutan nol dipakai dengan cara yang sama tanpa rot. Tanpa keduanya, cabang tidak berarah. Pengecualian: baris sirkuit terganggu yang memuat belahan a dan b sekaligus (titik di tengah saluran) sengaja tidak berarah, karena arus masuk ke titik gangguan dari kedua ujung dan angka labelnya bisa berasal dari ujung b; penanda petir menandai titiknya dan tooltip memuat kedua ujung. Sirkuit sehat dan cabang lain tetap berarah. Posisi dalam 1e-6 % dari ujung saluran dianggap tepat di ujung.

### 19.5 Saluran pada posisi p dan sirkuit

Saluran hanya dibelah pada salinan hitung, dengan bus bantu pada p %; p = 0 atau 100 sama dengan gangguan di bus ujungnya. Bila `ckt` > 1, hanya sirkuit terpilih yang terganggu; sirkuit sehat digabung menjadi satu baris paralel dengan nomor sirkuit 0 (pada tabel dan ekspor ditandai sehat), dan belahan a dan b sirkuit terganggu menjadi satu baris. Kopling bersama urutan nol antarsirkuit paralel bukan sasaran proyek ini dan dicatat di asumsi.

### 19.6 Pentanahan netral

Tiap belitan YN trafo dan trafo tiga belitan boleh diberi Rn + jXn ohm. Di urutan nol ditambahkan 3 Zn pada jalur belitan itu, sesudah koreksi KT, dirujuk ke kV bus belitan. Kosong berarti ditanahkan langsung; nilai yang tidak sah dianggap kosong dan dilaporkan SC01. Kolomnya ada pada Excel dan panel properti. Trafo step-up tersembunyi milik mesin sinkron tetap ditanahkan langsung.

### 19.7 Trafo tiga belitan

Tiga belitan bintang ke bus bintang (bagian 14.1). Z1 dari Vk/Vkr per pasangan dengan KT per pasangan sebelum diubah ke bintang; Z0 dari Vk0/Vkr0 per pasangan. Vk0 kosong berarti Z0 = Z1 dan vector group kosong berarti YNyn0d5, keduanya dicatat sebagai nilai tipikal (SC01). Tiap baris belitan ditulis dalam kA pada kV bus luar belitan itu. Belitan D dapat menunjukkan arus sirkulasi di ujung bintang (bukan arus saluran); tabel menandainya "bintang*", dan label kanvas hanya memakai ujung bus luar.

### 19.8 Hitungan semua bus dan cadangan native

Pada tahap 1 hitungan semua bus memakai `calc_sc`, yang menerima trafo tiga belitan sebagai `trafo3w`. Pandapower tidak dapat menyatakan hal berikut sama dengan mesin native: trafo YNyn dengan impedansi netral, trafo tiga belitan dengan impedansi netral, dan vector group trafo tiga belitan di luar yang didukungnya. Pulau yang memuatnya dihitung per bus oleh mesin native sebagai cadangan, tanpa ip dan Ith. **Sejak tahap 2 (bagian 20) mesin semua bus adalah mesin native untuk semua pulau, dengan ip dan Ith; pandapower hanya pembanding Ik", dan susunan di atas hanya membuat cek silangnya dilewati.** SC06 tinggal untuk data trafo tiga belitan yang tidak lengkap.

### 19.9 Cek silang dan temuan

Gangguan di bus tanpa Zf (3 fasa, 2 fasa, 1 fasa) pada pulau sampai 300 bus dibandingkan dengan pandapower `calc_sc(bus=...)`; selisih lebih dari 1 % memberi SC07 dengan kedua angka. Cek silang dilewati, dengan sebabnya di asumsi, untuk titik di saluran, Zf bukan nol, 2 fasa ke tanah, pandapower tidak terpasang, pulau lebih dari 300 bus, SC10, dan susunan yang tidak didukung pandapower (bagian 19.8). Temuan lain: SC08 (alarm) titik tidak dapat dihitung, SC09 (info) arus di bawah 0,1 kA, SC10 (waspada) geser fasa trafo dalam loop tidak konsisten.

### 19.10 Keterbatasan

- Tanpa kopling bersama antarsirkuit atau antarsaluran.
- Pulau yang hanya berisi inverter memberi SC08: IEC 60909 memerlukan sumber tegangan.
- Studi satu titik hanya memberi arus awal (ip dan Ith pada pulau yang dihitung mesin native ada sejak tahap 2, bagian 20).
- Busur api dan sumbangan motor belum dimodelkan.

## 20. Hubung singkat lengkap (proyek 3, tahap 2)

Tahap ini memindahkan hitungan semua bus ke mesin native, menambah arus pemutusan Ib, komponen DC idc, dan Ib asimetris IEC 60909, hasil ANSI/IEEE C37 dengan rumus pendekatan, kolom data pemutus bus, dan pemeriksaan tugas pemutus dengan pilihan Standar IEC atau ANSI. Model tidak pernah diubah oleh studi, dan kolom pemutus baru (`ib_peak`, `t_open`, `ansi_rating`) opsional (`core/model.OPTIONAL_KEYS`): model yang membiarkannya kosong menghasilkan kamus, sidik model, dan status bus yang sama dengan sebelumnya. Spesifikasi: `docs/superpowers/specs/2026-12-25-hubung-singkat-lengkap-design.md` §2 Tahap 2.

### 20.1 Mesin semua bus native

| Modul | Isi |
|---|---|
| `engine/sc_native.py` | Diagonal Zbus semua bus satu pulau sekaligus (`splu`, termasuk `solve(trans="T")`) dan baris Zbus di terminal sumber: Ik" 3F/2F/1F, ip, Ith, Ib, idc, dan arus kontribusi sumber |
| `engine/sc_ansi.py` | Hasil ANSI per bus dari jaringan X dan jaringan R terpisah (`AnsiBus`) |
| `engine/fault_case.py` | Tetap menyusun jaringan urutan; mendapat varian metode C (`method_c` = fc/f) dan varian ANSI (`ansi="x"` atau `"r"`) |
| `engine/shortcircuit.py` | `run_short_circuit` memakai mesin native untuk semua pulau; tugas pemutus (`SCBusResult.duties`); pandapower `calc_sc` hanya pembanding |

pandapower kini hanya cek silang Ik" per pulau sampai 300 bus yang dapat dinyatakan sama di pandapower; selisih lebih dari 1 % memberi satu SC07 per pulau yang menyebut jumlah bus dan bus terburuk. ip dan Ith tidak dibandingkan (bagian 20.3). pandapower tidak wajib terpasang.

Kinerja (model `spread_2000`, 2.000 bus, tes `slow`): mesin native 0,54 s, pandapower `calc_sc` 255 s.

Selisih dengan hasil lama: pada model contoh (nilai GOLDEN) perubahan terburuk Ik" dan ip terhadap hasil pandapower lama adalah 3,3e-7 relatif, jauh di bawah toleransi tes 1e-3 untuk Ik" dan 5e-3 untuk ip dan Ith. Pada model IEEE 60 Hz, Ith berselisih sekitar 0,6 % karena disengaja (bagian 20.3). Model 2.000 bus hanya dibandingkan untuk kecepatan. Selisih yang memang ada dicatat di 20.3.

### 20.2 Metode C untuk κ

ip memakai κ = 1,02 + 0,98·e^(−3R/X) dengan R/X metode C IEC 60909-0:2016: jaringan dihitung pada frekuensi ekuivalen fc/f = 0,4 (20 Hz/50 Hz, 24 Hz/60 Hz), dengan R fiktif mesin. Ith = Ik"·√(m + n), n = 1, m seperti pandapower `_calc_ith` tetapi pada frekuensi sistem.

### 20.3 Selisih yang disengaja terhadap pandapower

- **Ith pada sistem 60 Hz.** Faktor m memakai `f_hz` sistem (IEC 60909-0); pandapower selalu memakai 50 Hz. Model IEEE 60 Hz berselisih sekitar 0,6 % pada Ith (0,57 % dan 0,65 %).
- **Metode C mengalikan semua reaktansi, termasuk shunt sumber**, dengan fc/f (benar menurut IEC). pandapower berbeda bila R/X jaringan luar = 0 atau `rg_ratio` = 0: ip berselisih 7,4 sampai 8 % (contoh 9,06 kA native lawan 9,79 kA pandapower). Nilai tipikal R/X 0,1 dan 0,07 tidak terpengaruh.
- Karena dua hal di atas, cek silang hanya membandingkan Ik".

### 20.4 Ib, μ, dan idc

- **Ib** menurut IEC 60909-0:2016 pers. (75): Ib = |I"k − Σ (ΔU"G / (c·Un/√3))·(1 − μ)·I"kG|, ΔU"G = I"kG × X"dK dengan X"dK = imag(1/y1) sumber (reaktansi subtransien termasuk KS). μ menurut pers. (70): tmin 0,02 → 0,84 + 0,26·e^(−0,26x); 0,05 → 0,71 + 0,51·e^(−0,30x); 0,10 → 0,62 + 0,72·e^(−0,32x); ≥ 0,25 → 0,56 + 0,94·e^(−0,38x); x = I"kG/IrG, μ = 1 bila x ≤ 2, μ ≤ 1, interpolasi linear di antara tmin, tmin < 0,02 memakai kurva 0,02 dan > 0,25 memakai kurva 0,25. q = 1 (tanpa motor asinkron). Inverter dan jaringan luar μ = 1 (Ketetapan perencana 5). Ib dibatasi ≤ Ik".
- **idc** = √2·Ik"1·e^(−2π·f·tmin·R/X), dengan R/X metode C pada fc/f menurut f·tmin: < 1 → 0,27; < 2,5 → 0,15; < 5 → 0,092; selebihnya → 0,055 (termasuk f·tmin ≥ 12,5). Hanya bagian sumber tegangan Ik"1 yang dipakai; inverter tidak memberi komponen DC. Satu jaringan metode C dibangun per rasio fc/f yang dibutuhkan pulau (`build_fault_case(..., method_c=r, dc=True)`). idc yang sangat kecil tidak memicu peringatan underflow.
- **R mesin sinkron pada idc = R stator nyata**, bukan R"Gf fiktif. IEC 60909-0 §6.6.1: R"Gf (0,05/0,07/0,15·X"d) hanya untuk arus puncak ip; komponen DC memakai resistansi stator sebenarnya. Model belum punya kolom R atau X/R pembangkit, jadi Ra = X"d / (X/R mesin) dengan X/R mesin tipikal 40 (`Typicals.gen_xr`), dilaporkan SC01 ("X/R mesin (X"d/Ra)") dan di asumsi. ip, κ, Ik", dan Ith tetap memakai R"Gf (nilai GOLDEN tidak berubah). Contoh (unit 120 MVA, X"d 0,2, bus 20 kV, tmin 0,05 s): idc 8,93 kA dengan R"Gf menjadi 11,41 kA dengan X/R 40; Ib asimetris 14,27 kA menjadi 15,95 kA. R"Gf meremehkan idc di dekat pembangkit.
- **Ib asimetris** = √(Ib² + idc²).
- **tmin** per bus = Waktu buka pemutus bus bila > 0; kosong atau ≤ 0 memakai bawaan studi 0,1 s dan dicatat di asumsi.
- Galat Ib/idc pada sebuah pulau tidak membuang Ik", ip, Ith: kolom Ib/idc kosong dan SC05 waspada. Ib pendekatan pada pulau yang memicu SC10 (geser fasa trafo dalam loop tidak konsisten), karena reduksi dihitung pada fasor bagian sumber tegangan lalu diskalakan ke Ik"1.

### 20.5 ANSI/IEEE C37 (pendekatan)

Hasil ANSI memakai rumus tertutup, bukan tabel kurva C37.010/C37.13 (keputusan pengguna 2026-12-25). Spec §8 "tabel faktor sebagai data" digantikan rumus tertutup ini. Hasil berlabel "pendekatan, bukan tabel C37.010/C37.13" di tabel, dasar perhitungan, dan asumsi.

| Besaran | Rumus |
|---|---|
| Tegangan | E = 1,0 pu, tanpa faktor c, KT, KS |
| Isym | E / X, X dari jaringan X (R = 0); X/R dengan R dari jaringan R (X = 0) terpisah |
| First-cycle asimetris rms | Isym·√(1 + 2·e^(−4πτ/(X/R))), τ = 0,5 siklus |
| Puncak first-cycle | √2·Isym·(1,02 + 0,98·e^(−3/(X/R))) |
| MF > 1 kV, pemutus "sym" | max(1, √(1 + 2e^(−4πt/(X/R))) / √(1 + 2e^(−4πt/17))), X/R uji 17 (C37.04/C37.010) |
| MF > 1 kV, pemutus "total" | √(1 + 2e^(−4πt/(X/R))) |
| MF ≤ 1 kV (C37.13, power circuit breaker tanpa sekring) | max(1, (1 + e^(−π/(X/R))) / (1 + e^(−π/6,6))), X/R uji 6,6, pada arus first-cycle |
| I interrupting | MF × E/X + bagian inverter |

t = siklus pisah kontak per bus = Waktu buka × f bila > 0, selain itu `ansi_cycles` (bawaan 3 siklus). Rating ANSI kosong dianggap "sym". R = 0 memberi X/R tak hingga; faktor mencapai batasnya tanpa pembagian dengan nol.

Ketetapan perencana:

1. **Mesin sinkron memakai X"d pada kedua jaringan ANSI** (C37.010, faktor 1,0 untuk generator turbin dan hidro beramortisseur). Tidak ada kolom X'd baru. Model tidak punya motor, jadi jaringan first-cycle dan interrupting hanya berbeda pada faktor pengali.
2. **ANSI hanya gangguan 3 fasa**, dicatat di asumsi. Pemeriksaan tugas ANSI 1 fasa ke tanah adalah pengembangan berikutnya.
3. **MF lokal = MF jauh** (konservatif, tanpa kredit peluruhan AC). NACD = Σ|I sumber jauh| / Σ|I semua sumber| tetap dihitung dan dilaporkan; sumber jauh = jaringan luar dan inverter, lokal = mesin sinkron.
4. **Tugas IEC** = Ik" terbesar terhadap Kapasitas pemutus (konservatif, karena Ib ≤ Ik", dan menjaga status lama), ditambah ip terhadap Rating puncak bila diisi. Ib dan Ib asimetris hanya informasi.
5. **Inverter dan jaringan luar μ = 1** pada Ib. Pada ANSI, arus inverter k·In dijumlah sebagai besaran pada jaringan X, dengan rumus yang sama seperti Ik" IEC, tanpa faktor asimetri dan MF.

Keputusan selama pelaksanaan:

- **Impedansi jaringan luar ANSI tetap |Zq| = c maks·Un²/Sk"** (IEC 60909-0 pers. (6)), karena Sk" model didefinisikan menurut IEC; hanya E yang menjadi 1,0. Bila impedansinya ikut dihitung dengan c = 1, Isym di bus jaringan luar meleset sekitar 10,5 %.
- **R generator ANSI = R stator nyata** (C37.010 memakai X/R mesin, umumnya 40 sampai 120), bukan R"Gf fiktif IEC. Model belum punya kolom R atau X/R pembangkit, jadi X/R mesin tipikal 40 (`Typicals.gen_xr`), dilaporkan SC01 dan di asumsi; kolom X/R pembangkit adalah pengembangan berikutnya. Contoh (unit 120 MVA, X"d 0,2, bus 20 kV, waktu buka 0,05 s, pemutus "sym"): dengan R"Gf 0,07·X"d X/R 18,8, MF 1,023, I interrupting 11,08 kA; dengan X/R mesin 40 X/R 40,0, MF 1,206, I interrupting 13,05 kA; X/R nyata 46 sampai 64 memberi 13,4 sampai 14,1 kA. R"Gf meremehkan I interrupting 17 sampai 21 %. Puncak first-cycle ikut naik (28,41 kA menjadi 29,54 kA).
- **ANSI selalu kasus maksimum** (rating peralatan), juga pada studi minimum. Kasus minimum IEC tidak mengikutsertakan inverter, jadi angkanya berbeda: pada model contoh Isym ANSI 5,59 kA lawan Ik" IEC minimum 4,89 kA.
- **ANSI mengabaikan geser fasa trafo.** Tepat untuk loop yang konsisten; bila SC10 muncul, ANSI tidak memuat arus sirkulasi yang masih dihitung IEC.
- **E/X sangat melebihkan arus di bus ber-X/R sangat rendah** (mis. bus kabel yang didominasi R). Ini praktik konservatif C37.010; pilihan E/Z adalah pengembangan yang mungkin.
- Galat ANSI pada sebuah pulau hanya mengosongkan kolom ANSI pulau itu (SC05 waspada); hasil IEC tetap.

### 20.6 Pemeriksaan tugas pemutus

Tugas dinilai per bus model menurut standar terpilih dan disimpan di `SCBusResult.duties` (nama tugas → persen dari rating). Rating yang kosong tidak dinilai.

| Standar | Tugas | Arus | Rating |
|---|---|---|---|
| IEC | pemutusan | Ik" terbesar dari semua jenis gangguan | Kapasitas pemutus (`ib`) |
| IEC | puncak | ip gangguan 3 fasa | Rating puncak (`ib_peak`) |
| ANSI > 1 kV | interrupting | I interrupting | Kapasitas pemutus |
| ANSI > 1 kV | first-cycle | puncak first-cycle | Rating puncak |
| ANSI ≤ 1 kV | first-cycle | I first-cycle simetris × MF (C37.13) | Kapasitas pemutus |

Tugas terburuk menentukan `duty_pct` dan status bus: SC03 bila melampaui rating, SC04 bila 90 % atau lebih; temuannya menyebut tugas, arus, rating, jenis gangguan, standar, dan kasus, serta tugas lain yang juga melampaui ambang. Rating puncak yang diisi tanpa ip memberi SC05 waspada. Pada ANSI, nilai IEC hanya dilaporkan, dan bus tanpa hasil ANSI tidak dinilai; bila ratingnya terisi, statusnya waspada (bukan normal) di tabel, kanvas, dan ekspor. Rating "terisi" mengikuti set rating standar itu (`SCBusResult.rated`): IEC dan ANSI > 1 kV memakai Kapasitas pemutus dan Rating puncak, ANSI ≤ 1 kV hanya Kapasitas pemutus. Sebab "tidak dinilai" memakai satu fungsi (`present_study.no_duty_text`) untuk tooltip dan ekspor. Bus yang digabung saklar memakai arus bus wakilnya dengan rating dan Waktu buka miliknya sendiri. Kasus minimum IEC tidak mengikutsertakan inverter, jadi hasil IEC tidak memberi SC01 untuk inverter pada kasus itu; jaringan ANSI selalu kasus maksimum, jadi pada standar ANSI inverter tanpa data tetap dilaporkan SC01.

### 20.7 Tampilan, ekspor, dan pilihan Standar

- `UiState.sc_standard` ("iec" | "ansi", `set_sc_standard`) dipilih lewat baris chip "Standar" di bawah chip mode, hanya pada mode Semua bus. Hasil mencatat standarnya di `meta["standard"]`, dan `present_study.sc_is_current` ikut membandingkannya, jadi mengganti standar membuat hasil usang.
- Tabel per bus muat panel 380 px. Sel bus berisi kode dan kV tanpa satuan ("PNK · 150", judul kolom "Bus · kV") agar tidak terpotong, juga pada baris bertanda glif status. IEC: Ik" 3F/2F/1F, ip, Ib. ANSI: Isym, X/R, Ipuncak, I int (MF·E/X). Kolom PMT (persen) tahap 1 dihapus karena tidak muat; sel arus tugas penentu status diberi tanda, dan persen tiap tugas ada di tooltip dan kartu. Tooltip memuat semua nilai (Ith, Sk", idc, Ib asimetris, tmin, NACD, MF, siklus).
- Kartu IEC tetap empat; kartu "Beban pemutus maks." menyebut tugas penentu, arus, dan rating (rating diturunkan dari arus dan persen tugas). Kartu ANSI: "Isym terbesar", "X/R pada bus itu", "Tugas terburuk". Bila ANSI gagal, kartu dan tooltip menyebut SC05, bukan "belum diisi".
- Label kanvas mengikuti standar: IEC Ik" terbesar (`12,9 kA 1F`), ANSI I interrupting (`11,3 kA int`).
- Ekspor: lembar Bus mendapat Ib, idc, Ib asimetris, tmin, Rating puncak, dan Tugas penentu; Keterangan "Kapasitas pemutus belum diisi" hanya bila tidak ada rating yang diisi menurut set rating standar (teks sama dengan tooltip). Kartu tugas menyebut "belum diisi" hanya bila tidak satu bus pun berating. Standar ANSI menambah lembar "ANSI" dengan semua field `AnsiBus`, rating, dan persen tugas. Standar, dasar perhitungan, dan asumsi ada di Ringkasan.
- Isian titik gangguan mode Satu titik dipindah ke widget sendiri `FaultPointBox` tanpa perubahan perilaku.

### 20.8 Temuan

Tidak ada kode baru. SC03/SC04 menyebut tugas yang terlampaui. SC05 kini berarti "perhitungan hubung singkat gagal (alarm) atau sebagian tidak dapat dinilai (waspada)": galat bila pulau tidak dihitung, waspada bila Ib/idc atau ANSI gagal pada pulau itu atau tugas puncak tidak dinilai. SC07 dipakai per pulau untuk selisih native lawan pandapower > 1 %. SC10 juga muncul pada hitungan semua bus, satu per pulau.

### 20.9 Keterbatasan

- ANSI hanya gangguan 3 fasa dan memakai rumus pendekatan, bukan tabel kurva C37.010/C37.13; tanpa kredit peluruhan AC (MF lokal = MF jauh).
- Model tanpa motor: q = 1 pada Ib, dan jaringan first-cycle sama dengan interrupting.
- Ib pendekatan pada pulau dengan SC10; ANSI mengabaikan geser fasa trafo.
- E/X melebihkan arus di bus ber-X/R sangat rendah.
- Kolom persen tugas tidak tampil di tabel panel (hanya tooltip, kartu, dan ekspor).

## 21. Hubung singkat lengkap (proyek 3, tahap 3)

Tahap ini menambah mode inverter "Arus reaktif sesuai grid code", isian semua data hubung singkat lewat panel properti, dan menutup tindak lanjut tahap 1 dan 2. Spesifikasi: `docs/superpowers/specs/2026-12-25-hubung-singkat-lengkap-design.md` §2 Tahap 3, §9, §13.4. Model tanpa kolom baru (semua inverter mode `iec`) memberi angka yang sama dengan sebelumnya.

### 21.1 Kolom baru

`Gen.k_sc`, `sc_mode`, `k_q`, `k2`, dan `xr_g` opsional (`core/model.OPTIONAL_KEYS`): bila tidak dipakai, sidik model dan berkas Excel tidak berubah.

- `xr_g` (X"d/Ra mesin sinkron) menggantikan tipikal X/R 40 pada jaringan R ANSI dan pada idc.
- `k_sc` menggantikan tipikal k 1,2, juga pada cek silang pandapower.
- `k_q` kosong pada inverter mode grid code = 2 dan dilaporkan SC01.
- `k2` kosong = 0; ini pilihan, bukan data peralatan, jadi hanya disebut di asumsi.
- Nilai pada jenis pembangkit yang tidak sesuai diabaikan.

### 21.2 Aturan grid code

- Iq = min(k_q·ΔV, k)·In, In = Sn/base.
- ΔV = max(0, |V1pre| − |V1|), dengan V1pre tegangan terminal prafault jaringan (c·Un, tanpa beban, tanpa injeksi inverter), bukan 1,0 pu. Sumber ekuivalen IEC memakai c = 1,1, sehingga acuan 1,0 pu meremehkan penurunan tegangan sebesar 0,1 pu.
- Arah I1 tetap pada sudut tegangan prafault terminal: I1 = −j·Iq·u/|u|. Arah yang mengikuti tegangan terminal tidak mempunyai titik tetap untuk inverter radial dengan gangguan 3 fasa di hulunya (R ≠ 0 memutar fasor pada setiap iterasi).
- Urutan negatif berperilaku sebagai admitansi induktif y2 = −j·k2·In, jadi I2 = −y2·V2 (|I2| = k2·|V2|·In).
- Batas total k·In: urutan positif diutamakan, I2 dipotong ke sisanya.
- Mode ini tidak bergantung pada hasil aliran daya (§13.4): titik awal tanpa beban, hanya arus reaktif. Asumsi itu dicantumkan di hasil.

### 21.3 Iterasi dan SC11

Titik tetap teredam: mulai dari f(x0) dengan x0 = k·In (mode IEC); α mulai 1, dibagi dua bila sisa total membesar atau, per bagian (urutan positif dan negatif), bila langkah berbalik arah; selain itu dikali 1,6 sampai 1; paling kecil 0,125. Langkah tiap inverter diskalakan dengan kepekaan tegangan terminalnya. Toleransi 1e-6·max(1, k·In) pu, paling banyak 50 iterasi. Tidak konvergen: hasil iterasi terakhir dipakai dan muncul SC11 waspada "Iterasi inverter grid code tidak konvergen", satu per pulau atau titik.

Iterasi terukur: ≤ 16 untuk In ≤ 1 pu (termasuk k2 0,5 pada jaringan lemah), ≤ 29 pada In 3 pu, dan ≤ 42 pada In 10 pu.

Satu iterasi tervektor (`fault_native.iterate_rows`) dipakai gangguan satu titik, semua bus, dan ANSI. Semua bus sama dengan satu titik sampai sekitar 1e-15 (juga dengan geser fasa, Y asimetris, dan trafo tiga belitan).

### 21.4 Besaran arus

- **Ik".** Inverter mode `iec` dijumlahkan sebagai besaran (cara pandapower); inverter grid code lewat solusi fasor.
- **ip** = sumbangan √2·|I inverter di bus| tanpa komponen DC.
- **Ith dan batas Ib** memakai Ik" fasor 3 fasa (3 fasa selalu diiterasi).
- **Ib:** μ = 1. **idc:** inverter tidak menyumbang.
- **Kasus minimum IEC** tetap tanpa inverter, apa pun modenya.
- **ANSI** memakai arus iterasi gangguan 3 fasa (jaringan X) sebagai sumber jauh (NACD), dan tetap beriterasi pada studi minimum karena ANSI selalu kasus maksimum.

### 21.5 Cek silang dan pulau inverter

pandapower tidak mempunyai mode ini, jadi cek silang dilewati untuk pulau yang memuat inverter grid code; sebabnya dicatat di asumsi, bukan SC07. Pulau yang hanya berisi inverter tetap SC02 tanpa iterasi.

### 21.6 Kinerja

Model `spread_2000` tanpa cek silang: semua inverter mode `iec` IEC 0,94 s dan ANSI 1,32 s; 50 inverter grid code IEC 1,47 s dan ANSI 2,26 s. Biaya tiap iterasi sebanding n·g² (n bus gangguan, g inverter grid code), sehingga berat untuk ratusan inverter grid code.

### 21.7 Panel, tampilan, dan ekspor

- Kelompok "Hubung singkat" pada panel properti. Placeholder dihitung dengan fungsi mesin yang sama, jadi tidak dapat berbeda dari nilai yang dipakai. Chip vector group "Kosong (tipikal …)". Baris baca-saja di kelompok "Ringkasan".
- Nilai tidak sah ditolak saat disunting, atau ditandai merah bila berasal dari berkas. Vkr0 ≥ Vk0 ditandai merah; mesin memakai min(Vkr, 0,5·Vk0).
- Tooltip bus dan titik gangguan menyebut mode inverter dan jumlah iterasi (`meta["inverters"]`, `meta["inverter_iterations"]`, `SCBusResult.inv_modes` dan `gc_iter`).
- Lembar "Sumber" pada ekspor gangguan dan semua bus memuat mode, k, k_q, k2 yang dipakai dan kolom "Nilai tipikal".

### 21.8 Tindak lanjut yang ditutup

- Kolom X/R mesin menggantikan tipikal 40 (baris asumsi "tipikal" hilang bila semua mesin mengisinya).
- `sc_native.breaking` menolak kasus yang bukan kasus dc (`FaultCase.dc`).
- Titik gangguan dipulihkan oleh urungkan dan ulangi (dikunci pada identitas objek jaringan, dibatasi jumlahnya); posisi yang diketik tidak terbawa ke titik baru.

### 21.9 Keterbatasan

- Tanpa arus beban sebelum gangguan, dan hanya arus reaktif (tanpa arus aktif).
- SC11 nyaris semu pada setelan ekstrem (k_q 6, k2 0,8, In ≥ 0,8 pu, jaringan sangat lemah, gangguan 2 fasa di bus inverter): sisa 1,3 sampai 7,5e-6 terhadap toleransi 1,2e-6.
- Osilasi dua langkah hanya pada SCR sekitar 0,1 sampai 0,3, dan selalu ditandai SC11.

## 22. Deret waktu (proyek 4, tahap 1)

Aliran daya per jam selama satu hari, satu minggu, atau satu tahun. Spesifikasi: `docs/superpowers/specs/2026-12-27-deret-waktu-design.md`.

### 22.1 Susunan

| Modul | Isi |
|---|---|
| `core/profiles.py` | Profil tipikal, kalender 8.760 jam, penugasan profil per elemen |
| `engine/native.py` | Pembatasan Q pembangkit (PV ke PQ dan kembali), juga dipakai aliran daya native biasa |
| `engine/timeseries.py` | `build_plan` sekali, lalu Newton native per jam; statistik, energi, cek silang |
| `engine/present_study.py`, `engine/export_study.py` | Kartu, tabel, label kanvas, dan buku kerja hasil |
| `ui/ts_page.py` (`TimeSeriesPage`; sebelum tahap 3 di `ui/right_panel.py`), `ui/state.py` | Halaman studi dan utas latar |

### 22.2 Profil tipikal

Satuan: profil beban dalam pu beban puncak (maksimum setahun 1,0); PLTS dan PLTB dalam pu kapasitas terpasang (0 sampai 1). Tiap profil berupa 24 nilai hari kerja (Senin sampai Jumat), 24 nilai akhir pekan, dan 12 faktor bulanan (nilai lengkapnya di `core/profiles.py`). Bentuknya data ilustrasi tropis, bukan pengukuran.

| Id | Nama | Faktor beban (2030) atau faktor kapasitas |
|---|---|---|
| `tip-campuran` | Campuran (bawaan semua beban) | 0,70 |
| `tip-rumah` | Rumah tangga | 0,60 |
| `tip-komersial` | Komersial | 0,63 |
| `tip-industri` | Industri | 0,85 |
| `tip-pv` | PLTS (bawaan `solar`) | 0,17 |
| `tip-angin` | PLTB (bawaan `wind`) | 0,31 |

Faktor bulanan beban: 0,95 0,95 0,97 0,98 0,99 0,96 0,95 0,96 0,98 1,00 0,99 0,97 (puncak Oktober). PLTS: 0,86 0,87 0,91 0,93 0,94 0,93 0,97 1,00 1,00 0,98 0,90 0,86. PLTB: 0,90 0,85 0,65 0,45 0,50 0,70 0,90 1,00 0,90 0,60 0,45 0,75.

Kalender: jam 0 = 1 Januari 00:00 tahun varian, satu tahun = 8.760 jam, 29 Februari dilewati. Hari libur nasional tidak dibedakan.

### 22.3 Ketetapan rencana

1. **Batas Q native.** Newton diselesaikan seperti biasa; bus PV yang Q-nya melewati `qmax + 1e-4` atau `qmin - 1e-4` Mvar dialihkan menjadi PQ di batasnya, semua sekaligus per putaran. Bus yang dibatasi kembali menjadi PV bila |V| sudah di sisi setpoint (di batas maksimum bila |V| > vset + 1e-6, di batas minimum bila |V| < vset - 1e-6). Paling banyak 10 putaran, tiap putaran mulai dari tegangan sebelumnya. `final_case` dan `q_at_limit` dipakai bersama dengan jalur pandapower.
2. **Normalisasi TS06 oleh mesin**, bukan saat dibaca: berkas menyimpan nilai apa adanya sehingga pulang-pergi Excel persis. Profil beban atau pembangkit yang maksimumnya di atas 1 dibagi maksimumnya, satu temuan per profil beserta faktor pembaginya.
3. **Periode.** Hari: 24 jam mulai tanggal terpilih. Minggu: 168 jam; bila melewati 31 Desember berhenti di jam 8.759 dan dicatat pada asumsi. Tahun: jam 0 sampai 8.759. 29 Februari tidak dapat dipilih.
4. **Elemen berprofil:** setiap beban (profil sendiri, `load_prof` model, atau `tip-campuran`); pembangkit dengan `prof` (selain BESS); `solar` dan `wind` tanpa `prof`. Pembangkit lain adalah pengatur. BESS tanpa profil pada tahap ini; `prof` pada BESS diabaikan dengan TS02 (tahap 3 menambah BESS berstrategi, bagian 24).
5. **Satu jam.** Opsi rencana = `replace(opt.pf, level=1.0, dispatch=None, engine="native")`; di tahap 1 tanpa kontrol otomatis (tahap 2 menambah OLTC dan shunt, bagian 23). Beban P dan Q dikali profil(t), pembagian ZIP tetap. Pembangkit berprofil tanpa kolom P: kapasitas x profil(t). Pembangkit pengatur tanpa kolom P di luar slack dibagi pro rata terhadap sisa beban. Pembangkit berprofil di bus slack mengurangi injeksi bus slack. P slack dibagi ke pembangkit tanpa profil di bus slack; bila tidak ada, dicatat sebagai "slack/selisih".
6. **TS04** bila P slack sisa di bawah minus kapasitas tersedia pembangkit tanpa profil di bus slack (toleransi 1e-6 MW); satu temuan per pulau dengan jumlah jam dan jam pertama.
7. **Jam gagal** diulang dari start datar; bila tetap gagal barisnya NaN dan `ok` False. Jam berikutnya mulai dari tegangan konvergen terakhir.
8. **Pembebanan cabang** memakai `postprocess.branch_loading`, fungsi yang sama dengan aliran daya biasa.
9. **Bus.** Anggota saklar memakai |V| wakilnya; bus bintang trafo tiga belitan tidak dicatat; bus yang belum beroperasi atau pulau yang tidak dihitung NaN.
10. **Energi** = jumlah P x 1 jam atas jam `ok`. Porsi terbarukan = energi `solar`, `wind`, `hydro`, `bio` dibagi total energi pembangkitan.
11. **Cek silang** (bila aktif dan pandapower ada) pada jam beban total tertinggi dan terendah, pulau paling banyak 300 bus; tidak lolos menghasilkan PF15.
12. **Penyimpanan** matriks float32 di memori (`vm` jam x bus, `loading` jam x cabang).
13. **Utas:** `QThread` dengan objek pekerja atas `net.clone()` yang diambil saat tombol ditekan. Progres lewat sinyal antre paling sering tiap 1 % atau 200 ms. Batal diperiksa tiap jam; hasil yang dibatalkan dibuang dan hasil lama tetap. Selama hitungan tidak ada hitungan kedua.

### 22.4 Keputusan selama pelaksanaan

- **Batas Q native** mengembalikan bus PQ ke PV (spesifikasi bagian 13.1), sedangkan pandapower tidak pernah melepasnya. Pada kasus yang jarang hasil keduanya dapat berbeda tanpa PF15, karena cek silang memakai tipe bus akhir pandapower. Putaran yang habis menghasilkan PF24 (peringatan) per pulau.
- **TS02 dan TS06** bertingkat caution: aplikasi hanya mengenal alarm, caution, dan info, dan kata antarmuka untuk caution adalah "Peringatan".
- **BESS** tanpa kolom P, atau di bus slack, 0 MW; BESS berkolom P di luar slack tetap memakai P itu, seperti aliran daya biasa.
- **Porsi terbarukan dan kolom Porsi** memakai energi pembangkitan positif saja (per jam); surplus yang diserap slack ditulis pada baris berlabel tanpa porsi.
- **Cek silang** menghitung jam itu dengan pandapower lalu membandingkannya dengan hasil per jam yang tersimpan.
- **Sidik model** memuat seluruh nilai profil (sekitar 7 ms per profil 8.760 jam), sehingga antarmuka mengingat keabsahan hasil deret waktu sampai model, varian, periode, opsi aliran daya, atau opsi Batasi PLTS/PLTB berubah.
- **Opsi kontrol** halaman Aliran daya (chip "Batas Q", "OLTC", "Shunt", "Slack terdistribusi") dibaca saat Hitung ditekan: Batas Q, OLTC, dan shunt diberlakukan sesuai chip (OLTC dan shunt sejak tahap 2); slack terdistribusi hanya menentukan TS05. Mengubah chip menandai hasil usang, begitu juga chip "Batasi PLTS/PLTB" di halaman Deret waktu (tahap 3).

### 22.5 Temuan

| Kode | Tingkat | Arti |
|---|---|---|
| TS01 | info | Profil tipikal bawaan dipakai |
| TS02 | caution | Id profil tidak dikenal atau jenisnya tidak cocok; juga `prof` pada BESS yang tidak memakainya (tanpa strategi, atau strategi pangkas puncak) |
| TS03 | caution | Jam tidak konvergen dikeluarkan dari statistik |
| TS04 | caution | Pembangkitan berlebih di slack |
| TS05 | info | Kontrol yang diminta tetapi tidak dijalankan deret waktu (kini hanya slack terdistribusi) |
| TS06 | caution | Profil bernilai di atas 1 dinormalkan; profil BESS di luar −1 sampai 1 dipotong |
| TS07 | caution | Kendali tidak mencapai keadaan tetap pada jam tertentu; jam itu dihitung pada posisi awalnya |
| TS08 | info | PLTS/PLTB dibatasi (MWh, jam, alasan surplus atau tegangan tinggi); juga pembangkit yang dibiarkan penuh karena tegangannya tidak turun, dan hitungan ulang pembatasan tegangan yang tidak konvergen |
| TS09 | caution | Target pangkas puncak BESS tidak tercapai karena SOC atau daya kurang |
| TS10 | caution | Data BESS tidak sah atau tidak lengkap; BESS diam 0 MW |
| TS11 | info | Kapasitas energi BESS tipikal (2 jam x daya) dipakai |
| TS12 | info | Arah aliran cabang target tidak dapat ditentukan (jaring tertutup); besar aliran dipakai (bagian 25.3) |

Deret waktu juga dapat memuat temuan aliran daya, antara lain PF24, PF25 (mode Q diabaikan), dan PF26 (Q(V) tidak tenang; di deret waktu satu temuan per pulau dengan jam-jamnya). Artinya ada di bagian 4.4.

### 22.6 Kinerja

Diukur dengan listrik PLN. Model contoh 24 jam: 190 sampai 222 ms untuk mesin saja dan 396 sampai 457 ms sesudah statistik dan cek silang ditambahkan, dengan pandapower sudah diimpor (aplikasi mengimpornya di latar saat mulai); hitungan pertama pada proses baru sekitar 1,9 s karena impor itu. Target 1 s. Model 2.000 bus 8.760 jam: 91,2 s (10,4 ms per jam) untuk mesin saja dan 79,3 s pada pengukuran sesudah statistik ditambahkan; target 180 s. Model ujinya `spread_2000` dengan panjang saluran dan beban dikali 0,02, karena `spread_2000` asli tidak konvergen dengan mesin native pada jam mana pun.

### 22.7 Keterbatasan

- Belum ada slack terdistribusi per jam (TS05). Kontrol tap dan shunt per jam ada sejak tahap 2; BESS ber-SOC, pembatasan daya PLTS/PLTB, dan mode Q sejak tahap 3 (bagian 24).
- Hasil tidak disimpan ke berkas model; ekspor hasil berupa Excel (ringkasan) dan CSV (deret penuh, tahap 2).
- Cek silang hanya dua jam dan pulau sampai 300 bus.
- `load_prof` model hanya diatur lewat berkas (baris "Profil beban bawaan"), tidak lewat panel.
- Ekspor CSV menulis berkas `.part` lebih dulu dan baru memberinya nama akhir bila sudah lengkap.

## 23. Deret waktu (proyek 4, tahap 2): kendali native, penggeser jam, grafik

Rencana: `docs/superpowers/plans/2026-12-27-deret-waktu-tahap-2.md`. Spesifikasi sama dengan tahap 1 (bagian 22).

### 23.1 Susunan

| Modul | Isi |
|---|---|
| `engine/native_ctrl.py` | Aturan OLTC dan shunt bertingkat di atas `solve_newton`; dipakai `NativeEngine.solve_island` dan deret waktu |
| `engine/timeseries.py` | Keadaan tap dan tingkat per jam, operasi kendali, TS07, statistik per elemen |
| `engine/present_study.py` | `TsHourOverlay` (overlay satu jam) dan tabel "Operasi kendali" |
| `engine/export_study.py` | `export_ts_csv`: deret penuh |
| `ui/canvas.py`, `ui/schematic.py`, `ui/geomap.py` | `retag`: label, nada, warna, dan status diperbarui di tempat tanpa membangun ulang adegan |
| `ui/ts_charts.py` | Grafik QtCharts satu elemen dan peta panas setahun |
| `ui/profile_view.py` | Penampil profil di panel properti |

### 23.2 Ketetapan rencana

1. **Aturan OLTC native** sama dengan `DiscreteTapControl` pada sisi bus kendali (`TapCtrl.side`): `coeff` = (1 bila sisi tap `hv`, selain itu -1) x (-1 bila bus kendali di sisi `hv`) x (-1 bila `tap_step` negatif). `coeff` = 1: V < vmin menurunkan tap, V > vmax menaikkannya; `coeff` = -1 sebaliknya; selalu di dalam `tap_min`..`tap_max`. Tercapai bila vmin < V < vmax (ketat) atau tap mentok di batas yang searah kesalahan. OLTC yang bus kendalinya bus REF pulau tidak bekerja.
2. **Aturan shunt native** sama dengan `DiscreteShuntController` (Q pandapower = -Mvar, sign = -tanda(Mvar)): V > vset + tol menambah `step` sebesar sign, V <= vset - tol menguranginya, lalu dipotong ke 0..jumlah tingkat. Tercapai bila |V - vset| < tol, atau tingkat sudah di ujung yang tidak dapat membantu lagi.
3. **Putaran kendali:** selesaikan, lalu selama ada kendali yang belum tercapai, langkahkan semuanya sekaligus dan selesaikan lagi dari tegangan sebelumnya; paling banyak 30 langkah (`CTRL_MAX_STEPS`, sama dengan `run_control(max_iter=30)`). Bila habis, jaring pengaman yang sama dengan jalur pandapower: pulau dihitung pada posisi awal dan setiap OLTC dan shunt terkendali dilaporkan PF21. Teks PF17 dan PF21 dibentuk fungsi bersama, jadi identik di kedua mesin.
4. **Slack terdistribusi tetap hanya di pandapower.** PF16 native dan TS05 kini hanya menyebutnya.
5. **`build_plan(run_controls=...)`** menerima `True`, `False`, atau himpunan kunci opsi; mesin native memakai `tap_control` dan `shunt_control`.
6. **Kendali di deret waktu:** jam pertama mulai dari posisi tercatat model, jam berikutnya dari posisi akhir jam konvergen terakhir. Admitansi disimpan per keadaan posisi (LRU, 64 entri). Operasi = jumlah |perubahan posisi| antarjam konvergen berturutan, dihitung dari posisi tercatat. Jam yang kendalinya habis putaran dihitung pada posisi awal jam itu dan dilaporkan TS07 (satu temuan per pulau); jam gagal tidak mengubah keadaan.
7. **Cek silang dengan kendali:** pandapower menghitung jam itu pada posisi tap dan tingkat akhir yang tersimpan, tanpa pengendali.
8. **Statistik per elemen** memakai semua jam ketika nilai elemen itu terhitung, jadi pulau yang gagal tidak menghapus jam dari statistik pulau lain. Energi, rugi, dan puncak tetap memakai jam yang semua pulaunya konvergen.
9. **Overlay satu jam** (`TsHourOverlay(result, row)`): label bus "0,983 pu", label cabang "87,5 %" tanpa arah, status dari nilai jam itu saja (temuan periode tidak menaikkan status; catatannya tetap di tooltip); elemen tanpa nilai pada jam itu tidak berlabel.
10. **Penggeser jam:** `UiState.ts_hour` = baris hasil, atau None untuk kondisi terburuk (bawaan, dan kembali setiap ada hasil baru). Berpindah antara terburuk dan per jam membangun ulang kanvas sekali; antarjam memakai `retag`. Tombol putar maju 4 jam per detik dan berhenti di jam terakhir, saat penggeser digeser tangan, atau saat hasil berganti atau usang.
11. **Grafik** (tinggi 200 px): elemen terpilih, atau bus teratas tabel terburuk; seri |V| atau pembebanan dengan garis batas putus-putus; data panjang diringkas min/maks per kelompok; klik memilih jam. Label sumbu memakai `QCategoryAxis` dengan teks `fm` supaya koma desimal.
12. **Peta panas** (periode Tahun): widget lukis sendiri, 365 kolom x 24 baris, warna status dengan aturan pembulatan yang sama dengan label kanvas; klik memilih jam.
13. **Penampil profil** (Beban dan Pembangkit berprofil): widget lukis sendiri 72 px berisi garis hari kerja dan akhir pekan, ditambah baris sumber. Profil harian ditampilkan dengan faktor bulan Januari; profil 8.760 jam sebagai rata-rata per jam hari kerja dan akhir pekan tahun varian. Maksimum di atas 1 dinormalkan seperti mesin (TS06). BESS dan pembangkit tanpa profil tidak punya penampil (tahap 3 menambah penampil untuk BESS berjadwal, bagian 24).
14. **CSV deret penuh:** `DeretJam`, `DeretTegangan`, `DeretPembebanan`, `DeretPembangkit`, dan `DeretKendali` (hanya bila ada kendali); titik koma, UTF-8 dengan BOM, koma desimal, NaN kosong; hasil usang ditolak. Ditulis di utas latar.
15. **Minor tahap 1 yang ditutup:** tegangan NaN tidak tercetak "inf pu"; label energi Ringkasan menyebut "neto" dan "positif"; `shutdown_time_series` menunggu paling lama 5 s, mencatat, lalu melanjutkan; mesin native memakai saringan peringatan tingkat modul (bukan `warnings.catch_warnings`, yang tidak aman di utas latar); JSON kanonik profil disimpan di objek profil sehingga `model_hash` tidak menyusun ulang profil 8.760 jam; `Network.from_dict` memeriksa profil dan menolak data rusak dengan pesan bahasa Indonesia.

### 23.3 Kinerja

Diukur dengan listrik PLN pada model 2.000 bus kecuali disebut lain.

| Ukuran | Hasil | Batas |
|---|---|---|
| Aliran daya native 2.000 bus tanpa data kendali | 0,78 s (main 0,80 s) | tidak lebih lambat dari 5 % |
| `spread_2000_ts` 8.760 jam tanpa kendali | 82,2 s (main 80,0 s) | 180 s |
| Sama, dengan satu OLTC | 112,2 s (sekitar 1,8 ms per jam untuk kendali) | tidak ada |
| Ekspor CSV setahun | sekitar 56 s, sekitar 220 MB (karena itu di utas latar) | tidak ada |
| Ganti jam di skematik (jalur lengkap; retag) | median 87,4 ms; 43,3 ms | 100 ms |
| Ganti jam di peta (jalur lengkap; retag) | median 66,2 ms; 14,0 ms | 100 ms |
| Grafik setahun; peta panas | 22 sampai 25 ms sesudah panggilan pertama (sampai 39 ms); sekitar 1,5 ms | tidak ada |
| Tambahan penampil profil pada pembaruan panel properti (model contoh) | 4,9 ms (harian), 6,3 ms (8.760 jam) | 10 ms |

Cadangan penggeser di skematik tipis (sekitar 10 %; sisanya gambar ulang seluruh viewport), dan median di peta berubah-ubah antarpengukuran (27 sampai 110 ms).

### 23.4 Keterbatasan

- Belum ada slack terdistribusi per jam (TS05); BESS dan pembatasan daya menyusul pada tahap 3 (bagian 24).
- Hasil tidak disimpan ke berkas model.
- Saat aplikasi ditutup, ekspor CSV yang masih berjalan ditunggu paling lama 5 s. Sesudah itu penutupan berlanjut: berkas yang belum lengkap tertinggal sebagai `.part`, dan berkas deret sesudahnya tidak ditulis.
- Penampil profil harian memakai faktor bulan Januari; faktor bulan lain tidak ditampilkan.

## 24. Deret waktu (proyek 4, tahap 3): BESS, pembatasan daya, dan mode Q

Rencana: `docs/superpowers/plans/2026-12-27-deret-waktu-tahap-3.md`. Spesifikasi sama dengan tahap 1 (bagian 22). Bagian ini mencatat perilaku yang dibangun; di tempat ia berbeda dari rencana, perbedaannya disebut.

### 24.1 Susunan

| Modul | Isi |
|---|---|
| `engine/gen_q.py` | Q faktor daya, kurva Q(V), dan putaran `solve_qv` |
| `engine/ts_storage.py` | Data baterai per pulau, permintaan daya per strategi, batas daya dan SOC, TS10 sampai TS12 |
| `engine/ts_curtail.py` | Pembatasan PLTS/PLTB satu jam satu pulau; hitungan aliran dayanya diberikan pemanggil |
| `engine/convert.py` | Mode Q pada `GenSlot` (`q`, `qmode`, `pf_g`, `qv`) dan PF25; dipakai kedua mesin |
| `engine/manager.py` | Putaran Q(V) aliran daya biasa dan PF26 |
| `engine/timeseries.py` | Urutan hitungan per jam, hasil, TS08, TS09, dan TS12, asumsi, cek silang |
| `engine/present_study.py`, `engine/export_study.py` | Tabel BESS dan Pembatasan, tooltip jam, lembar dan CSV |
| `ui/ts_page.py`, `ui/ts_charts.py` | Halaman (dipindah dari `right_panel.py`), chip pembatasan, grafik SOC dan P |

### 24.2 Data

Kolom `Gen` baru semuanya opsional (`OPTIONAL_KEYS`): model tanpa data itu menghasilkan sidik model, berkas Excel/CSV, dan angka yang sama dengan main 5760b05. Satu pengecualian pada deret waktu: opsi pembatasan (24.5) aktif secara bawaan, jadi model dengan PLTS/PLTB berprofil yang mengalami surplus atau tegangan tinggi menghasilkan angka yang berbeda dari sebelumnya; matikan opsinya untuk P penuh.

| Kolom | Excel | Kosong berarti |
|---|---|---|
| `e_mwh` | "Energi (MWh)" | 2 jam x `mw` (TS11); bila diisi harus > 0 |
| `eff` | "Efisiensi" (bolak-balik) | 0,90 |
| `soc_min`, `soc_max`, `soc0` | "SOC min", "SOC maks", "SOC awal" | 0,10; 0,90; 0,50 |
| `bs_mode` | "Strategi BESS" (`jadwal`, `pangkas`) | BESS seperti tahap 1 |
| `ps_target`, `vf_target` | "Target puncak (MW)", "Target lembah (MW)" | target puncak wajib untuk `pangkas`; target lembah = target puncak |
| `ps_branch` | "Cabang target" (mis. `line:L-01`) | beban pulau |
| `q_mode` | "Mode Q" (`pf`, `qv`) | Q 0 di bus PQ |
| `pf_g` | "Faktor daya" | 1,0 |
| `qv_v1`, `qv_v2`, `qv_q` | "Q(V) V1", "Q(V) V2", "Q(V) Qmaks" | 0,97; 1,03 pu; 0,33 |

Rentang sah: 0 < `eff` ≤ 1; 0 ≤ `soc_min` < `soc_max` ≤ 1; `soc0` yang diisi di antara keduanya; 0 < abs(`pf_g`) ≤ 1; `qv_v1` < `qv_v2`; `qv_q` ≥ 0. Panel properti menolak nilai di luar rentang; impor Excel/CSV mengosongkan isian yang salah (bagian 25.4), dan `Network.from_dict` melempar `ValueError`. `soc0` kosong yang di luar batas pengguna (mis. `soc_min` 0,6) dipotong ke batas dan disebut pada asumsi.

Panel properti hanya menampilkan isian yang dipakai: isian BESS hanya pada BESS, Mode Q hanya pada PLTS/PLTB, dan Profil pada BESS hanya untuk strategi "jadwal".

Profil mendapat jenis `bess` (Excel "BESS"), bernilai −1 sampai 1 dengan positif = membuang; hanya jenis ini yang boleh negatif. Nilai di luar rentang dipotong (bukan dinormalkan), baik saat dihitung (TS06) maupun di penampil profil. Tidak ada profil BESS tipikal.

### 24.3 Mode Q

Berlaku untuk `solar` dan `wind` yang tidak mengatur tegangan (bus PQ). Di bus Slack atau PV diabaikan dengan PF25. Q diperlakukan sebagai injeksi yang mengurangi `qd` bus (native) dan `q_mvar` sgen (pandapower). Q ini tidak dipotong ke Q min dan Q maks pembangkit.

- **Faktor daya:** Q = tanda(`pf_g`) x P x tan(acos abs(`pf_g`)).
- **Q(V):** Qmaks = `qv_q` x `mw`. Q = +Qmaks bila V ≤ V1; −Qmaks bila V ≥ V2; di antaranya Qmaks x (V1 + V2 − 2V) / (V2 − V1).

Sejak tindak lanjut tahap 3, mesin native menyelesaikan Q(V) di dalam Newton (bagian 25.2); putaran berikut menjadi cadangan dan dipakai pandapower.

Putaran Q(V): q ← q + 0,5 x (Q kurva(V) − q), selesai bila max abs(Q kurva(V) − q) ≤ 0,01 Mvar, paling banyak 30 hitungan. Pada putaran cadangan mesin native (bagian 25.2), aliran daya mulai dari kurva pada V = 1 pu; deret waktu mulai dari q akhir jam konvergen sebelumnya. Putaran ini adalah putaran luar: batas Q, OLTC, dan shunt berjalan di dalam setiap hitungan. Bila habis, hasil terakhir dipakai dengan PF26. Bila satu hitungan di tengah putaran tidak konvergen, hasil konvergen terakhir dipakai dengan PF26 (bukan PF07). Pulau tanpa pembangkit Q(V) tidak memakai putaran ini. Studi hubung singkat dan tak seimbang tidak memakai Q mode ini.

### 24.4 BESS di deret waktu

Hanya BESS dengan `bs_mode`. P > 0 membuang, η = akar `eff`, E = energi (MWh), satu langkah = 1 jam.

- Buang: SOC ← SOC − P / (η E). Isi: SOC ← SOC + abs(P) η / E.
- Daya diminta dipotong ke ±`mw`, lalu ke ruang SOC: buang ≤ (SOC − `soc_min`) E η; isi ≤ (`soc_max` − SOC) E / η.
- SOC dicatat sesudah jam itu. Jam gagal tidak mengubah SOC, dan P BESS jam itu NaN.
- **Jadwal:** P = profil(t) x `mw`.
- **Pangkas puncak beban pulau:** L = beban pulau jam itu (P pada 1 pu) − P PLTS/PLTB berprofil pulau (sebelum pembatasan). Buang L − target bila L > target; isi vf − L bila L < vf. Semua BESS pangkas beban pulau satu pulau melayani sisanya berurutan (urutan model), masing-masing menurut targetnya (bagian 25.3).
- **Pangkas puncak cabang:** jam dihitung sekali dengan BESS cabang 0 MW, F = aliran cabang menuju sisi BESS (bagian 25.3); buang F − target, atau isi vf − F. Jam dihitung ulang dengan P itu (kepekaan dianggap 1). BESS dengan cabang target yang sama melayani sisa F berurutan (urutan model), seperti urutan beban pulau. Cabang harus di pulau yang sama dan beroperasi (saluran, trafo dua belitan, atau trafo tiga belitan dengan aliran belitan HV).
- P BESS memakai jalur pembangkit berprofil (bus PQ mengurangi `pd`, PV menambah `pg`, slack mengurangi injeksi slack). Kolom P tidak dipakai.

TS09 hanya menghitung sisi puncak (target lembah yang tidak tercapai karena baterai penuh tidak dilaporkan); dicatat per BESS (bagian 25.3). TS10: strategi jadwal tanpa profil BESS, pangkas tanpa target, cabang tidak dikenal atau tidak di pulau itu, daya nol, atau data tidak sah.

### 24.5 Pembatasan daya PLTS/PLTB

Opsi `TimeSeriesOptions.curtail` (chip "Batasi PLTS/PLTB", bawaan aktif; masuk `meta["options"]`, jadi mengubahnya membuat hasil usang). Berlaku untuk `solar` dan `wind` berprofil tanpa kolom P, per pulau per jam. Urutan satu jam: P BESS (termasuk hitungan pendahuluan cabang), hitungan jam, surplus, lalu tegangan.

1. **Surplus** (P slack sisa < −kapasitas slack, kondisi TS04): kekurangan serap D dibagi pro rata P jam itu, paling banyak 3 hitungan ulang. Mulai hitungan ulang kedua, D dibagi kenaikan P slack per MW dibatasi yang teramati (dipakai bila 0,5 sampai 2) supaya perubahan rugi ikut terhitung; rencana tidak menyebut koreksi ini. TS04 yang tersisa menyebut alasannya: tidak ada lagi yang dapat dibatasi, hitungan ulang habis, hitungan ulang tidak konvergen, atau opsi mati.
2. **Tegangan** (PLTS/PLTB di bus PQ dengan abs(V) > `v_caution_high` + 0,001 pu): satu pecahan bersama x per pulau, P = x x P penuh (P sesudah langkah surplus), paling banyak 4 hitungan termasuk hitungan penuh.
   - Hitungan kedua pada x = 0,75. Pembangkit yang tegangan busnya turun kurang dari 0,0001 pu dikembalikan ke P penuh, keluar dari x, dan disebut TS08 ("tegangan tidak turun dengan pembatasan; P dibiarkan penuh").
   - Berikutnya metode sekan pada x terhadap galat e = maks(V bus − batas); x dipotong 0 sampai 1 dan boleh naik kembali. Selesai bila abs(e) ≤ 0,001, atau e ≤ 0,001 pada x = 1.
   - Jam memakai hitungan dengan x terbesar yang e ≤ 0,001; bila tidak ada, hitungan konvergen terakhir. Bila kemiringannya nyata tetapi tidak cukup, x dapat sampai 0 dengan tegangan tetap di atas batas (disebut pada TS08).

Perbedaan dari rencana: rencana memakai sekan per pembangkit dan selesai begitu V ≤ batas. Sekan per pembangkit tidak andal pada bus yang berdekatan, dan selesai sepihak dapat membatasi berlebihan. Pecahan bersama membatasi pembangkit lain yang busnya juga di atas batas, walau jauh dari bus terburuk, sebesar pecahan yang sama.

Hasil: `curt_mw` (float32, jam x pembangkit; nol kolom bila tidak ada pembatasan; NaN pada jam gagal), `curt_why` (alasan per pembangkit), dan `EnergySummary.curt_mwh`. `gen_p`, energi, porsi terbarukan, Q faktor daya, dan cek silang memakai P sesudah pembatasan.

### 24.6 Hasil, antarmuka, dan ekspor

- `TimeSeriesResult` baru: `bess_ids`, `soc` (float32, jam x BESS), `curt_mw`, `curt_why`, `bess_lim` (energi dan batas SOC yang dipakai), `bess_short` (jumlah jam TS09). `EnergySummary` baru: `bess_mwh` (buang, isi) dan `curt_mwh`. Neraca energi tetap: pembangkitan (BESS bertanda) + slack/selisih = beban + rugi.
- Halaman: chip pembatasan, tabel "BESS" (strategi, E, SOC min sampai maks periode, MWh buang dan isi, jam target tak tercapai) dan "Pembatasan" (MWh, jam, alasan). Grafik BESS berstrategi menampilkan SOC dengan batasnya; PLTS/PLTB menampilkan P dan P dibatasi. Tooltip bus pada satu jam menyebut SOC dan pembatasan. Peta panas tampil menurut hasil (setahun), bukan pilihan periode, dan hanya untuk bus atau cabang.
- Ekspor: lembar "BESS" dan "Pembatasan" serta CSV `DeretSOC` (4 desimal) dan `DeretPembatasan` (MW, 3 desimal), hanya bila ada isinya.
- Minor tahap 2 yang ditutup: baris Ybus bus slack disimpan bersama admitansi per keadaan kendali; `MARK` dipakai bersama dari `engine/overlay.py`.

### 24.7 Kinerja

Diukur pelaksana tiap task dengan listrik PLN, berdampingan dengan versi pembanding. Mesin pengembang berayun sampai sekitar 3 kali antarjalan, jadi angka kecil di bawah ini sebaiknya dibaca sebagai "tidak ada perlambatan yang terukur".

| Ukuran (model `spread_2000` / `spread_2000_ts`) | Pembanding | Sesudah |
|---|---|---|
| Aliran daya native tanpa mode Q (5 pasang; rentang) | 2d279ae: 0,42 sampai 0,51 s | 0,36 sampai 0,45 s |
| Aliran daya pandapower tanpa mode Q (terbaik) | 2d279ae: 3,196 s | 3,193 s |
| Deret waktu 24 jam tanpa data tahap 3 (median) | main 5760b05: 0,414 s | 0,439 s (minimum 0,410 lawan 0,394 s) |
| Deret waktu 168 jam tanpa data tahap 3 (median) | main 5760b05: 2,514 s | 2,349 s |
| 168 jam dengan opsi pembatasan aktif, tanpa PLTS/PLTB (minimum) | 70e1f7b: 1,96 s | 1,93 s |
| 168 jam dengan OLTC dan 5 PLTS, tanpa jam yang dibatasi (minimum) | 70e1f7b: 2,48 s | 2,27 s; langkah pembatasan 0,010 s dari 5,60 s pada profil cProfile |
| 168 jam dengan 2 BESS berstrategi (satu cabang) | tidak ada | 3,0 s (7,1 s tanpa awal hangat hitungan kedua) |
| Ganti jam (jalur lengkap, median): skematik; peta | batas 100 ms | 20,5 ms; 13,6 ms |

Belum diukur: deret 8.760 jam dengan data tahap 3, dan waktu hitungan ulang ketika banyak jam dibatasi atau banyak pulau memakai Q(V) (normalnya satu penyelesaian Newton per jam per pulau, bagian 25.2; batas 30 hitungan hanya berlaku untuk putaran cadangan. Ditambah 3 hitungan surplus dan 3 hitungan tegangan yang masing-masing menyelesaikan Q(V) lagi, dan satu hitungan pendahuluan bila ada BESS pangkas cabang).

### 24.8 Keterbatasan

- BESS dan pembatasan hanya ada di deret waktu, kausal tanpa melihat ke depan. BESS diputuskan lebih dulu, jadi tidak mengisi tambahan untuk menyerap surplus yang akan dibatasi.
- Pembatasan tegangan hanya menangani batas atas dan hanya memakai P, bukan Q; surplus tidak diperiksa ulang sesudah langkah tegangan.
- Pada jendela minimum, kolom id tabel BESS sempit (id panjang dipotong; tooltip memuat lengkapnya).

## 25. Tindak lanjut deret waktu

Rencana: `docs/superpowers/plans/2026-12-28-deret-waktu-tindak-lanjut.md`. Spesifikasi: `docs/superpowers/specs/2026-12-28-deret-waktu-tindak-lanjut-design.md`. Bagian ini menggantikan perilaku bagian 24 di tempat keduanya berbeda.

### 25.1 PF15 palsu di bus ZIP

Sebab: pandapower 3.5.6 menyimpan satu persentase ZIP per bus, yaitu rata-rata **tanpa bobot** atas beban di bus itu, lalu mengalikannya dengan P dan Q bersih bus (`PD`, `QD`). `PD` itu sudah dikurangi injeksi sgen, dan pada penegakan batas Q juga keluaran generator PV yang mentok, sehingga injeksi tersebut ikut bergantung tegangan. Selisih terhadap native teramati sampai sekitar 6e-4 pu.

Perbaikan di `engine/pp_pf.py` (mesin native tidak berubah):

- **ZIP berbobot** (`_zip_percent`): pada bus dengan beban ber-ZIP yang persentasenya berbeda-beda, semua beban bus itu diberi persentase berbobot P (bagian P) dan Q (bagian Q), sehingga rata-rata tanpa bobot sama dengan nilai berbobot. Bila tanda bebannya campuran atau totalnya nol, persentase per beban dipertahankan.
- **Bus bantu** (`_add_aux_buses`): pada bus ber-ZIP yang juga punya sgen atau generator PV, **beban** bus itu dipindah ke bus bantu "~<id>" yang tersambung lewat impedansi r = 0, x = 1e-7 pu pada basis sistem. Sgen, generator, pengaturan tegangan, dan shunt tetap di bus asal. Bus bantu tidak tampil di hasil mana pun.

Selisih tegangan maksimum yang terukur sesudahnya 3,3e-9 pu (batas 1e-6 pu). Yang dibangun sama seperti sebelumnya hanya bus tanpa beban ber-ZIP, dan bus ber-ZIP yang bebannya satu atau berpersentase ZIP seragam serta tanpa injeksi (sgen atau generator PV). Bus yang persentase ZIP bebannya berbeda-beda (termasuk beban ber-ZIP bersama beban tanpa ZIP) kini memakai pembobotan walau tanpa injeksi, sehingga hasil pandapower-nya berbeda dari sebelumnya, kecuali bagian (P atau Q) yang bebannya bertanda campuran atau berjumlah nol. Keterbatasan: bus dengan beban bertanda campuran dan ZIP yang berbeda tetap dirata-ratakan tanpa bobot oleh pandapower.

### 25.2 Q(V) di dalam Newton

`PFCase.qv` memuat (bus, V1, V2, Qmaks) per pembangkit Q(V) di bus PQ; `qd` bus itu tidak memuat Q mereka. Di `engine/native.py`, injeksi Q bus adalah jumlah kurva terpotong pada |V| bus:

- Q(V) = Qmaks x (V1 + V2 − 2V) / (V2 − V1), dipotong ke −Qmaks sampai +Qmaks;
- turunan dQ/d|V| = −2 Qmaks / (V2 − V1) untuk V1 ≤ V ≤ V2, nol di luarnya (tanpa penghalusan di sudut kurva).

Keduanya masuk ke S_spec dan turunannya seperti beban ZIP, sehingga satu hitungan per pulau, dengan kontrol otomatis di dalamnya. Dengan OLTC atau shunt terkendali, keadaan diskret akhir (tap, tingkat shunt) dapat berbeda dari putaran luar lama karena bergantung pada titik awal; pandapower, yang putarannya mulai dari q hasil native, kini berakhir pada keadaan yang sama dengan native. Deret waktu memakai awal hangat dari jam konvergen sebelumnya, lalu start datar.

- **Cadangan:** bila hitungan itu tidak konvergen, dipakai putaran luar teredam `solve_qv` (bagian 24.3); `PF26` hanya dapat muncul dari putaran ini.
- **pandapower** (aliran daya biasa): q hasil native menjadi awal putaran luar, sehingga biasanya selesai dalam satu sampai tiga hitungan.
- **Pembatalan** deret waktu diperiksa juga di antara pulau dan di dalam putaran cadangan.

Terukur (168 jam dengan 9 PLTS, listrik PLN, mesin yang sama): PLTS 1.500 MW turun dari 982 menjadi sekitar 469 ms per jam (jam berhasil 105 menjadi 110, PF26 hilang); PLTS 30 MW dari 21,1 menjadi 13,5 ms per jam. Jam yang gagal mencoba kedua jalur, jadi percobaan Newton-nya kira-kira dua kali lipat.

### 25.3 Urutan BESS dan arah aliran cabang

- **Satu urutan.** Semua BESS pangkas beban pulau satu pulau membentuk satu urutan (urutan model), apa pun targetnya; BESS pangkas cabang membentuk satu urutan per cabang target. Setiap BESS melayani sisa beban atau aliran sesudah BESS sebelumnya, menurut target dan target lembahnya sendiri.
- **TS09** dicatat per BESS: jam ketika sisa akhir urutannya masih di atas target BESS itu.
- **Arah aliran.** Sisi BESS ditentukan dengan menelusuri pulau dari bus BESS tanpa cabang target dan tanpa cabang yang paralel dengannya (pasangan ujung sama). Bila hanya satu ujung cabang tercapai, x = sisi x P sisi asal (sisi = +1 untuk ujung tujuan, −1 untuk ujung asal), yaitu aliran menuju sisi BESS. x di atas target membuat BESS membuang; x yang berbalik (negatif) membuat BESS mengisi.
- **TS12** (info): bila kedua ujung tetap tercapai (jaring tertutup lewat bus lain; cabang paralel saja tidak termasuk) atau tidak satu pun, sisi = 0 dan besar aliran abs(P) dipakai.
- **Trafo tiga belitan:** target `trafo3:ID` memakai aliran belitan HV.

Dua akibat yang perlu diperhatikan:

- BESS di sisi pasokan cabang targetnya membaca aliran normal sebagai negatif, sehingga mengisi. BESS pangkas puncak cabang harus dipasang di sisi beban.
- Dalam satu urutan, BESS dengan target atau target lembah berbeda dapat saling melawan (satu membuang sementara yang lain mengisi). `TS09` lalu dapat menyebut BESS yang targetnya terlampaui karena BESS lain.

### 25.4 Impor dan data tahap 3

- Target lembah yang lebih besar dari target puncak kini data tidak sah (sebelumnya menimbulkan `TS09` palsu).
- Impor Excel/CSV tidak lagi membuang baris pembangkit karena data BESS atau mode Q yang tidak sah: isian penyebabnya dikosongkan (nilai bawaan dipakai), satu peringatan per kolom berakhiran "Dikosongkan.", dan pembangkit tetap masuk. Untuk target lembah di atas target puncak, yang dikosongkan adalah target lembah.
- Teks bukan angka di kolom BESS atau mode Q juga dikosongkan oleh pembaca sel umum, satu peringatan per sel, dan pembangkit tetap masuk. Hanya nilai salah di kolom wajib yang membuat barisnya dilewati.
- `Network.from_dict` tetap menolak data tidak sah dengan `ValueError`.

## 26. Kapasitas tampung (proyek 5, tahap 1–2)

MW PLTS dan MW beban terbesar yang masih dapat ditambahkan di satu bus tanpa melanggar kriteria. Spesifikasi: `docs/superpowers/specs/2026-12-28-kapasitas-tampung-design.md`. Rencana: `docs/superpowers/plans/2026-12-28-kapasitas-tampung-tahap-1.md` (tahap 1) dan `docs/superpowers/plans/2026-12-30-kapasitas-tampung-tahap-2.md` (tahap 2: warna MW, kriteria hubung singkat, periksa setahun, tambahkan ke model; 26.11 sampai 26.14).

### 26.1 Susunan

| Modul | Isi |
|---|---|
| `engine/hosting.py` | Jam kandidat, evaluasi satu titik, penyaringan linear, pencarian per bus, `run_hosting_capacity`, proses ganda, temuan HC01 sampai HC06, asumsi |
| `engine/hosting_sc.py` | Kriteria hubung singkat PLTS (26.11) |
| `engine/hosting_year.py` | Periksa setahun (26.13) |
| `core/additions.py` | `hosting_element` (elemen tambahan) dan `pf_q`, dipakai periksa setahun dan Tambahkan ke model |
| `engine/timeseries.py` | `prepare_period` (dipisah dari `run_time_series`) dan tambahan pada `hour_case`, sehingga jam t identik dengan deret waktu |
| `engine/present_study.py`, `engine/export_study.py` | Kartu, tabel, spanduk, dasar perhitungan, buku kerja dan CSV |
| `ui/hc_page.py` (`HostingPage`), `ui/state.py` | Halaman studi dan utas latar |

Studi tidak mengubah model (satu-satunya perubahan model adalah **Tambahkan ke model**, 26.14) dan pencarian aliran dayanya hanya memakai mesin native. Opsi studi disimpan di keadaan antarmuka, bukan di berkas model; hasilnya juga tidak disimpan.

### 26.2 Definisi

- **Kapasitas tampung** = P terbesar sehingga semua nilai dari 0 sampai P lolos (pelanggaran pertama), bukan P terbesar yang kebetulan lolos. Di atas lembah (mis. aliran balik yang menurunkan pembebanan sebelum menaikkannya lagi) nilai yang lolos kembali tidak dihitung. Keterbatasan pencariannya ada di 26.6.
- **PLTS** = injeksi P berfaktor daya 1 (bawaan), dalam MW puncak (MWp). Pada satu jam produksinya kapasitas x profil PLTS bawaan model (tipikal `tip-pv` bila model tidak punya).
- **Beban** = beban daya konstan berfaktor daya 0,95 induktif (bawaan), dalam MW beban puncak. Pada satu jam nilainya kapasitas x profil beban bawaan model.
- Satu bus sekaligus. Hasil beberapa bus tidak dapat dijumlahkan.

### 26.3 Jam kandidat

- **Mode Profil** (bawaan): dari 8.760 jam tahun varian aktif, dipilih per pulau dan per jenis, K = 6 (bawaan).
  - PLTS: di antara jam dengan profil PLTS ≥ 0,5 x maksimumnya, K jam dengan beban bersih pulau terendah (beban dikurangi PLTS/PLTB berprofil yang ada), ditambah jam produksi PLTS maksimum.
  - Beban: K jam dengan beban bersih tertinggi, ditambah jam beban puncak pulau.
- **Mode Level tetap:** satu keadaan. Beban model x level PLTS (bawaan 0,3) untuk PLTS dan x level beban (bawaan 1,0) untuk beban tambahan; PLTS tambahan menghasilkan kapasitas penuh, PLTS dan PLTB yang ada kapasitas x faktor ketersediaan; beban tambahan juga dikali level beban, sehingga MW hasilnya MW beban puncak. Kedua level diisi di bagian Lanjutan (tampil pada Level tetap): level PLTS 0 sampai 2, level beban lebih dari 0 sampai 2.
- Setiap jam kandidat punya kasus dasar (tanpa tambahan), dihitung dari posisi tap dan shunt model dengan start datar. Evaluasi di jam itu mulai dari keadaan kendali dan tegangan hasil dasarnya, sehingga hasil tidak bergantung pada urutan bus. Jam yang kasus dasarnya tidak konvergen dibuang (HC03); bila semua gagal, bus pulau itu tidak dihitung untuk jenis tersebut.
- OLTC, shunt terkendali, dan batas Q mengikuti chip pada halaman Aliran daya. Tingkat beban halaman Aliran daya tidak dipakai, dan slack terdistribusi tidak dijalankan.

### 26.4 Kriteria, penyeimbang daya, dan kasus lepas

| Kriteria | Aturan | Bawaan |
|---|---|---|
| Tegangan | Setiap bus model di pulau itu di dalam [v_min, v_max] | 0,95 sampai 1,05 pu |
| Pembebanan | Setiap saluran, trafo, dan belitan yang punya rating ≤ batas | 100 % |
| Lepas PLTS | abs(V dengan PLTS − V tanpa) / V tanpa di setiap bus pulau (PLTS saja) | ≤ 3 % |
| Konvergensi | Tidak konvergen dinilai melanggar; tidak dapat dimatikan | |

Tiga kriteria pertama dapat dimatikan di bagian Lanjutan. Batas pembebanan tidak punya isian di halaman. Kriteria hubung singkat (opsional, bawaan mati) dijelaskan di 26.11.

- **Sudah melanggar di dasar.** Elemen yang sudah di luar batas pada kasus dasar jam itu dinilai melanggar hanya bila memburuk lebih dari 0,005 pu (tegangan) atau 1 poin persen (pembebanan) dari dasarnya. Elemen itu disebut pada HC02, dan tidak membuat kapasitas tampung 0.
- **Penyeimbang daya.** Tambahan masuk ke neraca pulau seperti elemen berprofil: pembangkit pengatur (tanpa profil) dibagi pro rata ulang, sama dengan aliran daya dan deret waktu.
- **Kasus lepas.** Dihitung hanya bila tidak ada pelanggaran dengan PLTS. Tap, tingkat shunt, dispatch pembangkit lain, dan status Q pembangkit (termasuk Q(V)) ditahan pada keadaan dengan PLTS; bus slack menanggung seluruh selisih. Kasus lepas yang tidak konvergen dilaporkan sebagai pelanggaran lepas tanpa elemen.

### 26.5 BESS dan pembatasan produksi

BESS strategi jadwal mengikuti nilai profil jadwalnya pada jam kandidat, dibatasi daya, tanpa SOC (tidak ada riwayat antarjam). Strategi pangkas puncak dianggap diam (0 MW). Pada mode Level tetap BESS jadwal juga 0 MW karena tidak ada jam yang dibaca. Pembatasan produksi PLTS/PLTB deret waktu tidak dipakai. Mode Q pembangkit yang ada tetap berlaku.

### 26.6 Pencarian

Per bus dan jenis, dengan resolusi max(0,1 MW, 1 % hasil):

1. **Batas atas:** 2 x jumlah rating MVA cabang yang tersambung ke bus (saluran: rating x jumlah sirkuit), atau 1.000 MW bila tanpa rating; dapat diganti lewat "Batas atas pencarian".
2. **Penyaringan linear:** per jam kandidat, Jacobian kasus dasar difaktorkan sekali. Kepekaan tegangan dan aliran cabang memberi perkiraan MW dan jam pembatas, termasuk titik saat pembangkit mencapai batas Q. Perkiraan hanya titik awal; hasil selalu dari aliran daya penuh.
3. **Cek nol:** tambahan 0,1 MW diuji di semua jam kandidat; bila melanggar, hasilnya 0. Di sini, dan hanya di sini, kandidat selain pembatas yang perkiraan linearnya ≥ 3 x titik uji dilewati. Sebelum hasil 0 dilaporkan, kandidat yang dilewati diuji ulang menurut urutan kandidat.
4. **Sekan lalu bagi dua** di jam pembatas, mulai dari perkiraan. Tanpa penyaringan (`screen=False`, hanya dari kode) dipakai bagi dua penuh.
5. **Cek monoton** di jam pembatas pada hasil x j/8, j = 1 sampai 7. Bila ada yang melanggar, bagi dua diulang di bawahnya.
6. **Verifikasi** hasil di **semua** jam kandidat, tanpa ada yang dilewati (spesifikasi bagian 7). Jam yang melanggar menjadi pembatas baru dan pencarian diulang di bawah nilai itu.

Status per bus: `ok`, `zero` (0 MW), atau `upper` (mencapai batas atas, ditulis "≥", HC04). Kriteria, elemen, dan nilai yang dilaporkan berasal dari titik pelanggaran pertama di atas hasil.

**Keterbatasan yang diketahui: jendela tidak monoton yang sempit.** Di bus yang terpengaruh langkah tap OLTC, kumpulan nilai lolos dan gagal dapat punya jendela sempit yang tidak tertangkap cek 8 titik. Contoh: IEEE 14, beban di bus 11, gagal pada 60,8 sampai 61,2 MW, lolos lagi pada 61,4 sampai 61,6 MW, lalu gagal lagi. Jalur penyaringan memakai pengaman titik tengah (bila kenaikan terakhir lebih dari 2 x resolusi, titik tengah lompatan itu diuji) agar tidak kurang konservatif daripada bagi dua biasa; pada contoh ini hasilnya pelanggaran pertama. Pengaman itu hanya menguji satu titik, bukan bukti: **hasil dapat jatuh di sisi mana pun dari jendela sempit seperti itu**. Pada bus ber-OLTC, periksa angka yang penting dengan aliran daya atau deret waktu di sekitar nilai tersebut.

Cek monoton 8 titik hanya berjalan di jam yang menjadi pembatas; jam kandidat lain hanya diverifikasi pada hasil akhir. Acuan tanpa penyaringan (`screen=False`) juga bisa jatuh di seberang jendela sempit seperti itu (bagi dua biasa tidak punya pengaman titik tengah).

### 26.7 Bus dilewati dan temuan

Dilewati: bus slack pulau, bus tak berenergi (tidak beroperasi, atau di pulau tanpa pembangkit dan beban), dan bus pulau tak siap. Bila model terhalang galat data, HC05 menyebut temuan penghalangnya.

| Kode | Tingkat | Arti |
|---|---|---|
| HC01 | info | Profil tipikal dipakai untuk memilih jam kandidat (hanya mode Profil) |
| HC02 | caution | Elemen sudah melanggar di kasus dasar |
| HC03 | caution | Jam kandidat tidak konvergen di kasus dasar, dikeluarkan |
| HC04 | info | Kapasitas tampung mencapai batas atas pencarian |
| HC05 | info | Bus dilewati |
| HC06 | caution | Kriteria hubung singkat tidak dinilai untuk sebagian bus (26.11) |

Temuan persiapan (PF dan TS) ikut ditampilkan; pada mode Level tetap TS01 dan TS06 tidak, karena nilai profil tidak dipakai.

### 26.8 Proses ganda, antarmuka, dan ekspor

- **Proses ganda** dipakai hanya bila bus yang dihitung 64 atau lebih: `multiprocessing.Pool` bermode spawn, paling banyak 8 proses (jumlah inti dikurangi satu), satu utas BLAS per proses. Hasilnya identik dengan satu proses (evaluasi tidak bergantung urutan). Batal menghentikan pool. `run_nusagrid.py` memanggil `multiprocessing.freeze_support()` untuk build beku.
- **Halaman:** chip jenis (PLTS, Beban, Keduanya), kondisi (Profil, Level tetap), dan bus (Semua, Terpilih, Per kV). Daftar "Terpilih" disusun dengan **Tambah bus terpilih** (satu bus yang sedang dipilih pada diagram, peta, atau tabel) dan **Kosongkan**. Bagian Lanjutan: K, faktor daya, kriteria, batas tegangan, batas perubahan tegangan, batas atas, serta pada Level tetap level beban untuk PLTS dan untuk beban. Batas tegangan yang dikosongkan berarti bawaan, dan isian lain tetap dicek terhadap bawaan itu.
- Hitungan berjalan di utas latar atas salinan model, dengan kemajuan "Bus n dari N" (pada proses ganda naik per 8 bus) dan **Batal**. Batal yang ditekan selama persiapan mesin baru berlaku sesudah persiapan selesai. Hasil yang dibatalkan dibuang dan hasil lama tetap.
- Tabel diurutkan menurut kapasitas tampung terkecil; klik baris memilih bus. Hasil menjadi usang bila model, varian, opsi aliran daya, atau opsi studi berubah. Warna MW pada kanvas: 26.12.
- **Ekspor** (hanya untuk hasil yang sah): buku kerja Excel dengan tiga lembar, **Ringkasan** (termasuk temuan), **Per bus**, dan **Asumsi** (termasuk jam kandidat per pulau dan jenis); dan satu CSV per tabel, yaitu tabel "Per bus". Tabel itu memuat per jenis MW, pembatas, elemen, **Nilai** pada pelanggaran pertama (tegangan dalam pu; pembebanan dan perubahan tegangan dalam %), dan jam. Bila kriteria hubung singkat aktif, judul kolom nilai PLTS menjadi "(pu/%/kA)"; tanpa kriteria itu tetap "(pu/%)". Hasil periksa setahun tidak diekspor. Kolom kV di semua ekspor hasil studi ditulis dengan desimal seperlunya (0,4; 13,8; 150).

### 26.9 Kinerja

Target spesifikasi "`spread_2000` semua bus ≤ 300 s" tidak dapat dicapai tanpa mengubah metode yang ditetapkan spesifikasi (cek monoton, K = 6, verifikasi semua kandidat). Target yang berlaku: model contoh ≤ 5 s; satu bus pada jaringan 2.000 bus ≤ 3 s; ≤ 1,2 s per bus dengan 8 proses, yaitu sekitar 30 sampai 40 menit untuk 2.000 bus. **Pada jaringan besar, pilih bus (Terpilih atau Per kV) atau pakai mode Level tetap.**

Angka terukur (model besar: `spread_2000_ts`; semua diukur dengan listrik PLN):

<!-- TABEL KINERJA HC: perbarui di sini setelah uji kinerja akhir -->

| Ukuran (kode akhir, listrik PLN, 29-12-2026) | Hasil | Target |
|---|---|---|
| Model contoh, semua bus, PLTS dan beban | 2,80 s (401 ms per bus) | ≤ 5 s |
| `spread_2000`, satu bus, PLTS | 1,59 s | ≤ 3 s |
| `spread_2000`, 199 bus tersebar merata, PLTS, 8 proses | 92,0 s (462 ms per bus) | ≤ 1,2 s per bus |
| `spread_2000`, semua 1.999 bus, PLTS, 8 proses (ekstrapolasi) | sekitar 925 s (15 menit) | — |

Diukur dengan `NUSAGRID_PERF=1 ... tests/test_perf_pf.py::test_kinerja_kapasitas_tampung -m slow`. Laptop pengukur (Intel Core Ultra 7 255U) membatasi kecepatan CPU dengan berat: satu loop Python tetap berjalan 0,11 s saat dingin dan 0,22 sampai 0,30 s di bawah beban, sehingga pengukuran lain pada sesi yang sama berkisar sampai dua kali lebih lambat (model contoh 5,1 sampai 7,0 s; satu bus 4,3 sampai 4,8 s; 1,35 sampai 1,6 s per bus). Target awal "semua bus `spread_2000` ≤ 300 s" tidak tercapai dengan metode yang ditetapkan rancangan (putusan R4-d); untuk jaringan besar pilih bus (Terpilih / per kV) atau mode level.

**Tahap 2** (listrik PLN, 30-12-2026), `tests/test_perf_pf.py::test_kinerja_kapasitas_tampung_tahap2`:

| Ukuran | Hasil | Target |
|---|---|---|
| Model contoh, semua bus (7), PLTS, tanpa / dengan kriteria hubung singkat | 1,93 / 1,74 s | dengan ≤ 1,2 x tanpa + 0,5 s (2,81 s) |
| Model contoh, periksa setahun PLTS 49,8 MW di `smb` (dua deret waktu 8.760 jam) | 167 s; satu deret waktu 84,5 s (rasio 1,97) | ≤ 2,2 x satu deret waktu |
| Overlay warna `spread_2000`, 2.000 bus (bangun dan status semua bus, hasil buatan) | 0,9 ms | ≤ 50 ms |

Waktu mutlak periksa setahun sangat bergantung pada pembatasan kecepatan CPU laptop; yang dinilai adalah rasionya.

### 26.10 Keterbatasan

- Satu tambahan terpusat per bus; tidak ada beberapa bus sekaligus atau analisis stokastik.
- Kriteria hubung singkat hanya untuk PLTS, hanya IEC 60909 gangguan 3 fasa; pulau dengan inverter mode grid code dilewati (HC06).
- Tanpa kualitas daya (harmonik, flicker) dan proteksi, seimbang tiga fasa saja, tanpa stabilitas.
- Jendela tidak monoton yang sempit (26.6).
- Studi hanya memeriksa jam kandidat, bukan 8.760 jam. **Periksa setahun** (26.13) memeriksa satu bus dan satu jenis; hitungannya atas seluruh jaringan dan hasilnya tidak diekspor.
- Batas pembebanan belum dapat diisi dari halaman.

### 26.11 Kriteria hubung singkat (tahap 2)

Opsional, bawaan mati, **hanya untuk PLTS**: kotak centang "Hubung singkat (hanya PLTS)" dan isian "Kenaikan Ik\" maks" (bawaan 10 %, harus lebih dari 0) di bagian Lanjutan. Cakupannya hanya IEC 60909 gangguan **3 fasa** dan hanya inverter PLTS.

- **Kasus dasar:** `run_short_circuit` kasus maksimum, standar IEC, 3 fasa, tanpa cek silang.
- **PLTS tambahan** P MW di bus j adalah sumber arus k x In, dengan In = P / (√3 x kV bus) dan k = `Typicals().inverter_k` = 1,2 (faktor daya tidak berpengaruh pada arus ini).
- **Arus di bus gangguan k** (rumus `sc_native.all_bus` untuk 3 fasa, dalam pu lalu dikali arus dasar):

  Ik\"₃(k, P) = c_k / abs(Z[k,k]) + abs(a_k + b_k P) / (abs(u_k) abs(Z[k,k]))

  a_k = sumbangan inverter IEC yang sudah ada, b_k = Z[k,j] (k_inv / Sbase) e^(−j sudut Z[j,j]) u_j, u = profil prafault.
- **Batas tiap bus k pulau:** Ik\"₃(k, P) ≤ (1 + kenaikan/100) x Ik\"₃,dasar(k), dan ≤ kapasitas pemutus `Bus.ib` bila terisi. Tiap batas adalah pertidaksamaan kuadrat dalam P; P_sc = akar positif terkecil atas semua k.
- **Bus yang sudah melebihi `ib` di kasus dasar** boleh naik paling banyak 1 % dan disebut pada HC02; ia tidak membuat kapasitas tampung bus lain menjadi 0.
- **Pemakaian:** P_sc menjadi batas atas pencarian aliran daya (min dengan batas atas biasa). Bila P_sc yang membatasi, kriteria = "Arus hubung singkat", elemen = bus pembatas, nilai = Ik\" di bus itu dalam **kA**, tanpa jam. P_sc di bawah 0,1 MW memberi hasil 0.
- **HC06:** bila hubung singkat pulau tidak dapat dihitung (terhalang data, bus tanpa hasil, galat) atau pulau memuat inverter mode grid code, kriteria dilewati untuk bus pulau itu dan bus-busnya disebut di HC06. Hasil PLTS bus itu hanya dibatasi aliran daya.

### 26.12 Warna MW pada skema dan peta (tahap 2)

Bila hasil masih berlaku, bus diwarnai menurut satu jenis (chip PLTS atau Beban) dan halaman menampilkan legendanya. Label bus "12,3 MW" (hasil batas atas "≥ 12,3 MW"); tooltip memuat jenis, MW, kriteria, elemen pembatas, nilai, dan jam. Cabang tidak diberi label; di peta, satu GI menampilkan bus dengan kelas terkecil.

- **A dan B** = kuantil 1/3 dan 2/3 dari hasil berstatus `ok` pada jenis itu, dibulatkan ke 2 angka bermakna.
- **Kelas:** kecil (< A, merah), sedang (A sampai di bawah B, kuning), besar (≥ B, netral, tanpa warna status). Hasil 0 masuk kelas kecil, hasil batas atas masuk kelas besar. Bus dilewati dan bus tanpa hasil tidak berlabel.
- **Satu kelas** ("besar") hanya bila semua hasil `ok` sama (nilai minimum = maksimum). Bila A = B karena seri atau pembulatan tetapi hasilnya berbeda, ada **dua kelas**: < A dan ≥ A.
- Tanpa hasil `ok` sama sekali, legenda hanya memuat kelas yang ada (0 MW, batas atas).

### 26.13 Periksa setahun (tahap 2)

Untuk satu bus dan satu jenis (baris terpilih pada hasil yang masih berlaku), dengan MW = hasil studi atau isian pengguna (lebih dari 0). Tambahannya adalah elemen yang sama dengan **Tambahkan ke model** (26.14), dipasang pada salinan model.

- **Hitungan:** dua deret waktu 8.760 jam, tanpa dan dengan tambahan, dengan pembatasan produksi aktif dan opsi aliran daya halaman Aliran daya. Hanya **satu** bila hasil deret waktu setahun penuh yang masih berlaku dan cocok dengan opsi aliran daya sudah ada (dipakai sebagai hitungan tanpa tambahan).
- **Pembatasan produksi:** Deret waktu setahun memakai pembatasan produksi (PLTS/PLTB dipotong pada batas tegangan waspada), jadi tegangan lebih akibat tambahan PLTS sebagian besar tampak sebagai MWh dibatasi, bukan jam melanggar; selama ada energi dibatasi, kartu Jam melanggar baru berstatus Waspada.
- Periksa setahun selalu memakai profil, juga bila hasil studinya dari mode Level tetap.
- Dengan jenis "Keduanya", periksa setahun memakai jenis yang dipilih pada chip "Warna kanvas".
- **Jam melanggar** mencakup **seluruh jaringan**: jam yang punya bus di luar [v_min, v_max] atau cabang dengan pembebanan di atas batas termal, ditambah jam yang tidak konvergen ("Tidak konvergen"). Batasnya sama dengan studi, tetapi **tegangan dan pembebanan selalu dihitung, juga bila kriteria itu dimatikan pada studi**. Kriteria lepas PLTS dan hubung singkat tidak dinilai.
- **Jam melanggar baru** (angka utama) = jam yang melanggar dengan tambahan tetapi tidak melanggar tanpa tambahan. Ditampilkan juga jumlah jam melanggar tanpa dan dengan tambahan, jumlah per kriteria (satu jam bisa masuk beberapa), elemen tersering melanggar, dan untuk PLTS energi yang dibatasi (MWh dan %).
- Model contoh sudah melanggar pada sebagian besar jam tanpa tambahan, jadi jumlah jam melanggar total tidak berarti tambahan itu buruk; baca jam melanggar **baru**.
- Hasil menjadi usang bila model, tahun varian, atau opsi studi apa pun berubah. Hasil ini tidak diekspor. Berjalan di latar dengan kemajuan "Jam n dari N" dan **Batal**; memulainya membatalkan hitungan kapasitas tampung yang sedang berjalan, dan sebaliknya menjalankan studi kapasitas tampung membatalkan periksa setahun yang sedang berjalan.

### 26.14 Tambahkan ke model (tahap 2)

Satu suntingan yang dapat diurungkan, untuk baris terpilih pada hasil yang masih berlaku dengan MW lebih dari 0. Elemen dibuat oleh `core/additions.hosting_element`. Dengan jenis "Keduanya", tombol ini memakai jenis yang dipilih pada chip "Warna kanvas".

- **PLTS:** pembangkit `solar`, MW = hasil, `cod` = tahun varian aktif, `ret` = `cod` + 30, nama "PLTS tampung <bus>". Bila nilai mutlak faktor daya studi di bawah 1: `q_mode="pf"`, `pf_g` = faktor daya itu.
- **Beban:** beban dengan `pf` = abs(faktor daya) dan `q` bertanda (positif = induktif), nama "Beban tampung <bus>". MW yang disimpan = hasil / faktor pertumbuhan tahun varian, sehingga pada tahun studi nilainya tepat sebesar hasil. Beban tidak punya `cod`, jadi **ada di semua varian dan tahun** (dikali pertumbuhan tahun itu).
- Riwayat: "Tambahkan PLTS 12,3 MW pada <bus> (kapasitas tampung)" atau "Tambahkan beban ...".
- **PLTS tambahan tidak diberi `p` tetap.** Aliran daya biasa membagi permintaan secara pro rata di antara pembangkit tanpa `p`, termasuk PLTS baru, sehingga produksinya di situ dapat lebih kecil daripada MW terpasang. Studi kapasitas tampung menetapkan sendiri produksinya: pada mode Profil MW x nilai profil PLTS pada jam kandidat (26.3), pada Level tetap MW penuh.

## 27. Aliran daya optimal (OPF, proyek 6, tahap 1)

### 27.1 Tujuan dan susunan

Dispatch pembangkit termurah untuk **satu jam** yang memenuhi batas tegangan, pembebanan cabang, serta P dan Q pembangkit, beserta LMP tiap bus dan kendala yang mengikat. Spesifikasi: `docs/superpowers/specs/2026-12-31-opf-vvo-design.md` (ketetapan §12 mengikat). Rencana: `docs/superpowers/plans/2027-01-01-opf-tahap-1.md`.

| Modul | Isi |
|---|---|
| `engine/opf.py` | Kondisi jam, pemetaan per pembangkit ke pandapower, pemecah (`runopp`/`rundcopp`), verifikasi, petunjuk tidak layak, biaya dispatch model, temuan, asumsi |
| `engine/opf_job.py` | Satu hitungan di proses `spawn` terpisah yang dipantau utas penunggu; tanpa Qt |
| `engine/typical.py` | Biaya tipikal per jenis (`COST_TYPICAL`, `gen_cost`) |
| `engine/present_study.py`, `engine/export_study.py` | Kartu, tabel, overlay LMP, spanduk, buku kerja dan CSV |
| `ui/opf_page.py`, `ui/state.py` | Halaman studi, opsi studi, dan pengelolaan proses |
| `core/document.py` (`apply_dispatch`) | Terapkan dispatch ke model |

Studi tidak mengubah model; satu-satunya perubahan model adalah **Terapkan dispatch ke model** (27.8). Opsi studi disimpan di keadaan antarmuka, bukan di berkas model, dan hasilnya tidak disimpan. Pemecahnya interior point pandapower (PIPS, algoritma yang sama dengan MATPOWER); tidak ada dependensi baru. Pembatas arus daya semu pandapower memakai `.H` yang tidak ada lagi di scipy 1.18, sehingga fungsi turunan itu diganti sementara selama pemecah berjalan lalu dikembalikan.

### 27.2 Data

- Per pembangkit: `c2` (biaya/MW²h), `c1` (biaya/MWh), `c0` (biaya/jam), dan `pmin` (MW, P minimum saat menyala; kosong = 0). Biaya per jam = c2 P² + c1 P + c0.
- `currency` (bawaan "USD") **hanya label**: tidak ada konversi mata uang. Diisi pada "Mata uang biaya" di panel kanan (saat tidak ada elemen terpilih).
- Field biaya ada di panel Properti (kelompok Biaya; tidak tampil untuk BESS) dan pada lembar Pembangkit berkas Excel (kolom "Biaya c0", "Biaya c1", "Biaya c2", "P min (MW)", "Laju naik/turun (%/menit)"; hanya ditulis bila ada yang mengisinya; `ramp` dipakai OPF periode, bagian 29). Field kosong tidak mengubah sidik model lama.
- **Impor MATPOWER:** `mpc.gencost` model 2 (polinomial sampai orde dua) disalin; model 1 (piecewise) dan polinomial berorde lebih tinggi didekati garis lurus lewat titik ujung, dengan peringatan. PMIN > 0 masuk ke `pmin`. Biaya reaktif tidak dimodelkan. **Impor pandapower:** `poly_cost` dan `pwl_cost` daya aktif milik `ext_grid` dan `gen`.

**Biaya tipikal** dipakai untuk setiap field biaya yang kosong, per field (dilaporkan OPF03). Nilainya **ilustratif, bukan data pasar**; isi data sendiri untuk hasil yang dapat dipakai.

| Jenis | c1 (per MWh) | c2 | c0 |
|---|---|---|---|
| coal | 40 | 0 | 0 |
| gas | 70 | 0 | 0 |
| diesel | 200 | 0 | 0 |
| hydro | 5 | 0 | 0 |
| bio | 60 | 0 | 0 |
| solar, wind, bess | 0 | 0 | 0 |
| import (jaringan luar) | 100 | 0 | 0 |
| other | 80 | 0 | 0 |

### 27.3 Mode dan kondisi

- **Mode:** AC (bawaan) atau DC (cepat; tanpa tegangan, daya reaktif, dan rugi; pembebanan dari daya aktif).
- **Jam dari profil** (bawaan): satu jam pada tahun varian aktif, dipilih lewat tanggal dan jam, atau **Jam puncak** (bawaan): jam dengan beban total tertinggi. Beban = MW × pertumbuhan tahun × profil, sama dengan deret waktu jam itu.
- **Level tetap:** beban × tingkat beban halaman Aliran daya, ketersediaan seperti aliran daya.

Hanya pembangkit yang beroperasi pada tahun itu (COD dan pensiun) yang ikut. Pembangkit dianggap menyala: tidak ada keputusan nyala/mati.

### 27.4 Variabel dan kendala (ketetapan §12.1–12.5)

1. **Q dan V hanya dioptimalkan pada pembangkit di bus slack dan PV** (§12.1). Pembangkit di bus PQ memakai Q yang sama dengan aliran daya (0, atau dari `q_mode`); P-nya tetap dioptimalkan. PLTS/PLTB bermode Q "pf" (di bus PQ) mengikuti P hasil (OPF diulang sampai Q tetap, paling banyak 5 kali); mode "qv" ditahan pada keadaan model.
2. **Batas atas P** = MW × ketersediaan per jenis, sama dengan aliran daya (§12.2); pada "Jam dari profil", PLTS/PLTB berprofil = MW × profil(t). Batas bawah = `pmin` (dipotong ke batas atas), kecuali PLTS/PLTB yang dapat dikurangi sampai 0. BESS ditahan 0 MW (OPF05).
3. **Biaya dispatch model dihitung studi itu sendiri** (§12.3): aliran daya native atas dispatch model saat ini pada kondisi yang sama (pro rata atau kolom P, P slack dibagi seperti aliran daya), lalu biayanya. Hasil aliran daya yang tersimpan tidak dipakai. Selisih biaya pada kartu dibandingkan dengan angka ini.
4. **Tap OLTC dan langkah shunt ditahan** pada nilai tersimpan model, kendali otomatis dimatikan, dan **beban ZIP dihitung sebagai daya konstan** (§12.4, OPF06). Verifikasi memakai aturan yang sama.
5. **Inisialisasi pemecah AC** (§12.5): mulai dari hasil aliran daya (`pf`); bila tidak konvergen diulang dengan `flat`, lalu `dc`. Baru sesudah ketiganya gagal, OPF08.

**Kendala:** tegangan setiap bus dalam [v_min, v_max] (bawaan 0,95 sampai 1,05 pu); pembebanan saluran dan trafo ≤ batas (bawaan 100 %, daya semu; saluran tanpa rating tidak dibatasi, OPF04); P dalam batas di atas; Q dalam [qmin, qmax], dengan nilai tipikal dari daya pengenal bila kosong (OPF04). Ketiga batas dapat diubah di halaman.

Pulau tanpa slack, tanpa pembangkit, atau dengan bus slack tanpa pembangkit dilewati (OPF02) dan pulau lain tetap dioptimalkan. **Biaya tidak cembung** (c2 negatif) menghentikan studi dengan OPF09.

### 27.5 Status, verifikasi, dan temuan

| Status | Arti |
|---|---|
| Optimal | Pemecah konvergen dan verifikasi lolos. Satu-satunya status yang dapat diterapkan dari halaman |
| Perlu diperiksa | Verifikasi aliran daya melanggar batas (OPF07) |
| Tidak layak | Penyebab pasti ditemukan (OPF01) |
| Gagal | Pemecah tidak konvergen tanpa penyebab pasti (OPF08, disertai petunjuk umum OPF01), biaya tidak cembung (OPF09), atau model terhalang galat data |

**Verifikasi.** Dispatch hasil dihitung ulang dengan Newton native: pelanggaran tegangan > 0,001 pu, pembebanan > 0,5 poin persen, atau P/Q pembangkit pengatur di luar batas memberi OPF07. DC-OPF hanya diverifikasi untuk pembebanan daya aktif (pendekatan DC).

**Tidak layak.** Beban pulau yang melebihi jumlah batas atas P diperiksa **sebelum** pemecah dijalankan karena pasti tidak layak. Penyebab lain (v_min tidak di bawah v_max; cabang tanpa jalur lain yang pada dispatch mana pun melampaui batas) dicari hanya bila pemecah gagal atau hasil melanggar.

| Kode | Tingkat | Arti |
|---|---|---|
| OPF01 | galat | Tidak layak, dengan petunjuk penyebab |
| OPF02 | peringatan | Pulau dilewati |
| OPF03 | peringatan | Biaya tipikal dipakai, dengan daftar pembangkit |
| OPF04 | info | Batas Q tipikal atau saluran tanpa rating |
| OPF05 | info | BESS ditahan 0 MW |
| OPF06 | info | Beban ZIP dihitung sebagai daya konstan |
| OPF07 | peringatan | Verifikasi aliran daya gagal |
| OPF08 | galat | Pemecah tidak konvergen |
| OPF09 | galat | Biaya tidak cembung (c2 negatif) |

OPF01 juga dapat menyertai status "Perlu diperiksa" bila verifikasi gagal dan penyebabnya dikenali. Temuan persiapan (aliran daya atau deret waktu) ikut ditampilkan.

**Model contoh tidak layak OPF pada 2026.** Pulau KTP (beban 98,5 MW, kapasitas tersedia 51 MW) dan PTB (37,9 MW, 16 MW) hanya terlayani pada aliran daya karena slack tidak berbatas P, sedangkan OPF membatasi P di MW × ketersediaan. OPF01 menjelaskannya. Model contoh tidak diubah; tes dan pengukuran memakai salinan dengan kapasitas G-04 dan G-05 diperbesar (`tests/opf_ref.contoh_opf`). Angka di atas adalah beban puncak tanpa profil; pada "Jam dari profil" angkanya mengikuti jam yang dipilih.

### 27.6 LMP, kendala mengikat, dan warna

- **LMP** = biaya memasok 1 MW tambahan di bus itu (biaya/MWh), dari pengali keseimbangan daya pemecah.
- **Kendala mengikat**: tegangan maksimum/minimum, termal, dan batas P/Q pembangkit yang ditempel, dengan pengali (biaya bayangan; per pu tegangan, MVA pembebanan, atau MW/Mvar), diurutkan dari nilai mutlak terbesar.
- **Warna kanvas**: selama hasil berlaku, bus berlabel LMP dan cabang berlabel pembebanan hasil OPF. **Warna LMP adalah kelas harga, bukan pelanggaran.** Kelas dibatasi kuantil 1/3 dan 2/3 (2 angka bermakna); kelas tertinggi memakai warna galat (merah), sedang warna kuning. LMP seragam (selisih < 0,05) satu kelas netral. Warna pembebanan cabang mengikuti batas perhatian aliran daya.

### 27.7 Antarmuka, proses, dan ekspor

Halaman memuat chip mode AC/DC, kondisi, tanggal dan jam, tiga batas, kartu (biaya, pembangkitan, rugi, selisih terhadap dispatch model, status), legenda LMP, tabel pembangkit, bus (LMP tertinggi dulu), dan kendala mengikat, temuan, asumsi, serta ekspor. Hasil menjadi usang bila model, varian, opsi studi, batas Q aliran daya, atau (pada Level tetap) tingkat beban berubah. Chip OLTC, shunt, dan slack terdistribusi tidak mempengaruhi OPF. F5 menjalankan studi.

Hitungan berjalan di **proses terpisah** yang dipantau utas penunggu, sehingga antarmuka tidak menunggu dan **Batal** menghentikan proses dalam ≤ 1 s. Model disalin saat Hitung ditekan; suntingan sesudahnya membuat hasilnya usang.

**Ekspor** (hanya hasil yang masih berlaku): Excel dengan lembar Ringkasan (termasuk temuan), Pembangkit, Bus, Kendala, dan Asumsi; atau satu CSV per tabel (Pembangkit, Bus, Kendala).

### 27.8 Terapkan dispatch

Satu suntingan yang dapat diurungkan ("Terapkan dispatch OPF (<jam>)"): menulis `p` untuk semua pembangkit yang dioptimalkan (dijepit ke batas P, dibulatkan 1e-6 MW) dan `vset` (AC saja, dibulatkan 1e-6 pu) untuk pembangkit di bus slack dan PV rencana hitung. P BESS diset 0 (BESS tidak dioptimalkan di tahap 1).

**Pembagian di bus slack.** Bila beberapa pembangkit berada di bus slack, aliran daya tidak memakai `p` mereka dan membagi P slack pro rata. Sesudah "Terapkan", P **per pembangkit** di bus slack dapat berbeda dari hasil OPF; jumlah P slack, tegangan, dan aliran cabang tetap sama. Karena biaya per pembangkit bisa berbeda, biaya dispatch model dapat sedikit berbeda dari biaya OPF pada bus slack berisi beberapa pembangkit berbiaya tidak sama.

Untuk AC-OPF, aliran daya biasa mengulang hasil OPF pada kondisi Level tetap dengan tingkat beban yang sama, bila kendali tap/shunt dimatikan dan model tidak memuat beban ZIP. Dispatch DC mengabaikan rugi dan tidak menulis `vset`, jadi aliran daya AC sesudahnya berbeda dan dapat melanggar batas tegangan atau termal.

### 27.9 Nilai acuan IEEE (§12.6)

Batas tegangan 0,94 sampai 1,06 pu, ketersediaan 1, biaya dari `mpc.gencost` (USD/jam):

| Kasus | AC | DC |
|---|---|---|
| case14 | 8.081,53 | 7.642,59 |
| case_ieee30 | 8.906,14 | 8.343,40 |
| case118 | 129.660,69 (MATPOWER) | 125.947,88 (pandapower) |

Toleransi relatif 1e-4 (`tests/test_opf.py`). Kasus ini tidak punya RATE_A, jadi tes berjalan **tanpa batas termal**. **Perhatian saat mengulang di aplikasi:** impor MATPOWER mengisi rating trafo tanpa RATE_A dengan 100 MVA (perilaku lama), sehingga dengan batas pembebanan bawaan 100 % case118 memberi 132.674 (AC) dan 129.900 (DC). Untuk memperoleh nilai acuan di aplikasi: setel tegangan minimum 0,94 dan maksimum 1,06 pu, isi "Batas pembebanan" 1000 % (diperlukan case118; case14 dan case_ieee30 tidak terpengaruh), dan pakai "Level tetap" dengan tingkat beban 100 % atau "Jam puncak". Ketersediaan tidak perlu diubah, karena pembangkit impor berjenis lainnya (ketersediaan 1). Dengan tegangan bawaan 0,95 sampai 1,05 pu dan batas pembebanan 1000 %, biaya AC menjadi 8.088,71 (case14), 8.915,47 (case_ieee30), dan 129.718,98 (case118).

### 27.10 Kinerja

Diukur pada 01-01-2027 dengan listrik PLN (`NUSAGRID_PERF=1 ... tests/test_perf_pf.py::test_kinerja_opf`), satu `run_opf` dalam satu proses, tanpa waktu memulai proses pekerja:

| Ukuran | Hasil | Target |
|---|---|---|
| Model contoh layak OPF (`contoh_opf`), AC, jam puncak | 0,69 s | ≤ 2 s |
| IEEE 118, AC | 0,53 s | ≤ 5 s |
| 2.006 bus, 918 pembangkit (`chain118(17)`), DC | 3,45 s | ≤ 10 s |
| 2.006 bus, 918 pembangkit (`chain118(17)`), AC | 35,8 s | ≤ 120 s |

Baris IEEE 118 dan 2.006 bus diukur **tanpa batas termal**, dengan tegangan 0,94 sampai 1,06 pu, ketersediaan 1, dan "Level tetap" (beban 100 %). Baris model contoh memakai opsi bawaan. Waktu AC pada jaringan besar dengan batas termal yang mengikat **belum diukur**.

Tolok ukur 2.000 bus memakai 17 salinan case118 yang disambung, bukan `spread_2000` pada spesifikasi §10: beban `spread_2000` jauh di atas kapasitas pembangkitnya sehingga tidak layak OPF. Jaringan rantai ini kurang mirip jaringan distribusi.

### 27.11 Keterbatasan

- Tanpa unit commitment (semua pembangkit beroperasi dianggap menyala) dan tanpa N-1 (proyek 7).
- Pada OPF satu jam BESS ditahan 0 MW; BESS dioptimalkan dengan SOC antar jam di OPF periode (bagian 29).
- Tap OLTC dan langkah shunt ditahan; mengoptimalkannya adalah **tahap 2** (VVO).
- OPF satu jam: satu jam per hitungan (periode di bagian 29). Beban daya konstan, jaringan seimbang; tanpa pasar listrik dan konversi mata uang.
- Pembangkit yang diimpor pandapower sebagai `sgen` menjadi beban negatif, jadi tidak ikut dioptimalkan.
- Pada jaringan besar, kanvas dibangun ulang saat hasil datang (sekitar 0,6 s pada 2.006 bus).

## 28. Pengaturan tegangan dan daya reaktif (VVO, proyek 6, tahap 2)

### 28.1 Tujuan dan susunan

Mengatur tuas tegangan/var yang sudah terpasang (tap OLTC, tingkat kapasitor/reaktor, setelan tegangan pembangkit, Q PLTS/PLTB) supaya rugi-rugi minimum atau tegangan rata tanpa melanggar batas, untuk **satu jam** (hasilnya dapat diterapkan ke model) atau sepanjang **periode** deret waktu (dibandingkan dengan tanpa VVO). P pembangkit dan BESS tidak diubah. Spesifikasi: `docs/superpowers/specs/2027-01-01-vvo-design.md` (ketetapan §13 mengikat) dan batasan §5 `2026-12-31-opf-vvo-design.md`. Rencana: `docs/superpowers/plans/2027-01-01-vvo-tahap-2.md`.

| Modul | Isi |
|---|---|
| `engine/vvo.py` | Tuas per pulau, penilaian keadaan, pencarian bertahap dan taksiran kepekaan, studi satu jam, temuan, asumsi |
| `engine/vvo_period.py` | Periode: kait per jam pada deret waktu, pembandingan, operasi tap dan kapasitor |
| `engine/timeseries.py` | Kait `hour_hook` dan `hour_inputs` (tanpa kait, hasil deret waktu tidak berubah) |
| `engine/opf_job.py` | Proses `spawn` yang sama dengan OPF, ditambah pesan kemajuan |
| `engine/present_study.py`, `engine/export_study.py` | Kartu, tabel, overlay tegangan, spanduk, buku kerja dan CSV |
| `ui/vvo_page.py`, `ui/state.py` | Halaman studi, opsi studi, dan pengelolaan proses |
| `core/document.py` (`apply_vvo`) | Terapkan VVO ke model |

Studi tidak mengubah model; satu-satunya perubahan model adalah **Terapkan VVO** (28.8). Opsi studi disimpan di keadaan antarmuka, dan hasilnya tidak disimpan. Tidak ada dependensi baru. VVO selalu memakai aliran daya native. Optimasi gabungan P dan Q adalah OPF (§27), bukan VVO.

### 28.2 Tuas dan kelayakannya

| Tuas | Yang boleh diatur | Posisi |
|---|---|---|
| Tap OLTC | Trafo 2 belitan yang OLTC-nya lolos pemeriksaan kendali aliran daya (`convert._oltc`) | Bulat, `tap_min` sampai `tap_max` |
| Tingkat kapasitor/reaktor | Shunt berkendali yang lolos `convert._shunt` (tidak di bus slack, dan lain-lain) | Bulat, 0 sampai jumlah tingkat |
| Tegangan setelan pembangkit | Bus slack/PV yang punya pembangkit pengatur | Kontinu di antara batas tegangan studi, langkah 0,005 pu |
| Tegangan jaringan luar | Sama, untuk bus yang pembangkit pengaturnya sumber jaringan luar (impor) | Kelompok tersendiri, **bawaan mati** (§13.5) |
| Q PLTS/PLTB | Bus PQ, mode Q kosong atau "pf", P jam itu > 0 | \|Q\| ≤ P_jam × tan(acos PF_min), langkah 5 % dari batas |

**Kelayakan** (§13.7): perangkat yang ditolak aliran daya (PF21) bukan tuas, dan perangkat tanpa kendali (OLTC mati, kapasitor tanpa `ctrl`) tetap pada posisi tersimpan. Trafo 3 belitan tidak punya OLTC di model, jadi bukan tuas (§13.3). PLTS/PLTB bermode Q(V) tetap memakai kurvanya. Lima kelompok tuas dapat dimatikan di halaman; perangkat berkendali dalam kelompok yang dimatikan ditahan pada posisi "sebelum" (hasil kendali otomatis, §13.6).

**Batas Q mengikuti P jam itu** (§13.1), bukan MW terpasang, supaya hasil bisa ditulis sebagai mode Q "pf" dan diulang aliran daya. PF_min bawaan 0,9 (opsi halaman). Pada P = 0 (malam) tidak ada tuas Q; pada satu jam ini dicatat VVO07. Q malam hari (mode STATCOM) butuh mode Q baru di model dan ditunda.

### 28.3 Tujuan dan urutan perbandingan

- **Rugi minimum** (bawaan): jumlah rugi P seluruh pulau yang dihitung.
- **Tegangan rata**: Σ (V − 1,0)² semua bus AC berenergi (tanpa bus bintang trafo 3 belitan).

**Pelanggaran didahulukan** (§2.1). Dua keadaan dibandingkan secara leksikografis: (besar total pelanggaran, lalu tujuan). Besar pelanggaran = Σ pu di luar batas tegangan + Σ (pembebanan − batas)/100 cabang berrating (§13.2), sehingga bus yang naik dari 0,90 ke 0,92 pu dianggap membaik walau jumlah bus melanggar sama. Akibatnya menghapus pelanggaran boleh menaikkan rugi. Selisih pelanggaran di bawah 1e-9 dianggap sama. Batas bawaan sama dengan aliran daya: 0,95 sampai 1,05 pu dan pembebanan 100 % (daya semu), dapat diubah di halaman.

### 28.4 Algoritma

Per pulau berenergi yang punya slack (pulau lain VVO02):

1. Keadaan awal = posisi hasil aliran daya "sebelum", yaitu sesudah kendali otomatis OLTC/shunt bekerja; kendali itu mati selama pencarian dan posisinya menjadi tuas.
2. Newton native menghitung tujuan dan pelanggaran. Pulau sampai 100 bus memakai Newton padat lokal VVO (iterasi sama dengan mesin native, diuji sama).
3. **Kepekaan** (metode adjoint): dari satu faktorisasi Jacobian, ditaksir akibat satu langkah naik dan turun setiap tuas.
4. **Calon pertama tiap putaran adalah langkah gabungan** (§13.8): semua tuas yang taksirannya membaik digeser satu langkah sekaligus. Bila ditolak dan tuas yang membaik lebih dari tiga, dicoba ½, ¼, lalu ⅛ teratas (paling sedikit 2 tuas), baru langkah tunggal urut taksiran terbaik. Paling banyak **K = 5** calon per putaran; yang pertama lebih baik diterima. Setiap calon diverifikasi aliran daya penuh, jadi keadaan tidak pernah memburuk.
5. Ulangi dari langkah 3. Bila tidak ada calon diterima, langkah tuas kontinu dihaluskan setengah, paling banyak dua kali, lalu selesai. Paling banyak **200 aliran daya** per jam per pulau (VVO05).
6. **Satu jam:** keadaan akhir yang berbeda dari "sebelum" diselesaikan ulang dari **start datar** seperti aliran daya biasa, dan itulah "sesudah" (§13.9; satu dari 200 aliran daya disisihkan). Bila tidak konvergen atau lebih buruk dari "sebelum", posisi "sebelum" dipakai.

Satu langkah per aliran daya tidak cukup pada jaringan besar (§13.8): sebelum langkah gabungan, satu jam pada jaringan 2.006 bus mencapai batas 200 aliran daya (44,6 s, diukur dengan baterai).

**Bukan optimum global.** Hasilnya optimum lokal yang terverifikasi. Pada jaringan kecil (dua OLTC 5 posisi dan satu kapasitor 3 tingkat, 100 kombinasi) rugi VVO diuji ≤ 1,01 × optimum semua kombinasi.

### 28.5 Satu jam dan periode

**Kondisi satu jam.** "Jam dari profil" (bawaan jam puncak): "sebelum" adalah jam deret waktu biasa itu, sehingga P, BESS, pembatasan, Q mode Q, dan posisi kendali sama persis. "Level tetap": "sebelum" adalah aliran daya native pada tingkat beban halaman Aliran daya. Batas Q pembangkit mengikuti pilihan aliran daya.

**Periode** (hari, minggu, atau tahun). Deret waktu biasa dijalankan satu kali, dan VVO dipanggil sesudah tiap jam konvergen (kait `hour_hook`), jadi "tanpa VVO" adalah jam biasa itu sendiri dan P, BESS, serta pembatasan ditahan dari sana (§13.4). Hasil deret waktu tersimpan tidak dipakai ulang.

- Jam pertama mulai dari posisi jam biasa; jam berikutnya dari posisi akhir VVO jam sebelumnya (Q dijepit ke batas jam itu), dengan awal hangat tegangan jam sebelumnya.
- **Ambang:** langkah baru diambil hanya bila memperbaiki tujuan lebih dari 0,1 % rugi jam itu (untuk "Tegangan rata" dalam proporsi yang sama), atau mengurangi pelanggaran. Ini mencegah tap naik-turun pada profil datar.
- Hanya calon yang taksirannya melewati ambang yang dicoba; langkah kontinu dihaluskan hanya bila jam itu ada langkah tap/tingkat yang diterima; **tanpa pemeriksaan start datar** (§13.9: hasil periode tidak diterapkan).
- **Memo penolakan** (T6-a): bila pencarian penuh terakhir pulau itu, paling lama 2 jam sebelumnya, menolak semua calon pada posisi awal yang sama dengan jam ini, jam ini tidak mencoba calon selama "sebelum" tanpa pelanggaran dan taksiran perbaikan putaran pertama (langkah gabungan penuh atau langkah tunggal terbaik) paling besar 1,5 × taksiran jam penolakan itu. Jam ketiga dicari penuh lagi. "Sebelum" jam itu tetap dinilai dengan aliran daya penuh. Paling banyak 100 percobaan ditolak per pulau-jam (jaring pengaman; pada model uji paling banyak 82 percobaan).
- Newton pulau besar (> 100 bus) memakai Jacobian **berpola tetap** lokal VVO: peta entri Ybus ke Jacobian dihitung sekali per pulau dan himpunan bus PV/PQ, tiap iterasi hanya mengisi nilai. Iterasinya sama dengan mesin native (diuji sama sampai 1e-9 pu); `native.py` tidak diubah. Satu jam tetap memakai `native.solve_newton`.
- Bila hasil VVO lebih buruk dari jam biasa, jam biasa dipakai (dihitung di `fallback_hours`).
- **VVO04:** bila posisi jam sebelumnya tidak konvergen, jam itu memakai keadaan jam biasa; bila jam biasa pulau itu sendiri tidak konvergen, posisi VVO jam sebelumnya dipertahankan dan jam itu tidak masuk MWh.
- **Operasi** tap/kapasitor = Σ |Δposisi| antarjam mulai dari posisi tersimpan, dengan dan tanpa VVO.

Hasil periode: MWh rugi, jam melanggar, operasi tap dan kapasitor (tanpa dan dengan VVO), grafik rugi per jam, dan per perangkat operasi serta posisi tersering.

### 28.6 Asumsi

Ditampilkan di bawah hasil (VVO06 hanya muncul di daftar asumsi, bukan sebagai temuan):

- Beban ZIP dan BESS dihitung seperti deret waktu (atau aliran daya pada Level tetap); jaringan seimbang.
- P pembangkit dan pembatasan PLTS/PLTB ditahan dan **tidak dihitung ulang** terhadap tegangan hasil VVO.
- PLTS/PLTB bermode Q(V) ditahan pada Q "sebelum" (periode: Q jam biasa).
- "Sebelum" memakai kendali otomatis OLTC/shunt yang menyala: pada jam dari profil (dan periode) itu jam deret waktu biasa, pada Level tetap aliran daya native dari posisi tersimpan. Teks asumsi yang ditampilkan mengikuti kondisi itu.

### 28.7 Temuan

| Kode | Tingkat | Arti |
|---|---|---|
| VVO01 | info | Tidak ada tuas; tidak ada yang berubah dan Terapkan tidak aktif |
| VVO02 | peringatan | Pulau dilewati (tanpa slack atau tanpa pembangkit); pulau lain tetap dioptimalkan |
| VVO03 | peringatan | Pelanggaran tetap ada sesudah VVO, dengan daftar bus/cabang (periode: daftar jam) |
| VVO04 | galat | Aliran daya tidak konvergen (satu jam: pulau tidak dioptimalkan dan tidak masuk jumlah; periode: lihat 28.5) |
| VVO05 | peringatan | Batas 200 aliran daya tercapai |
| VVO06 | info | Asumsi (28.6) |
| VVO07 | info | PLTS/PLTB tanpa P jam itu, jadi tanpa ruang Q (satu jam saja) |

Temuan persiapan (aliran daya atau deret waktu) ikut ditampilkan. Status hasil: **Selesai**, **Pelanggaran tersisa** (VVO03), atau **Tidak dapat dihitung** (tidak ada pulau yang bisa dihitung).

### 28.8 Antarmuka, proses, Terapkan, dan ekspor

Halaman "VVO" pada tab Analisis: tujuan, lingkup (satu jam/periode), kondisi dan tanggal-jam atau periode dan tanggal mulai, lima kotak centang tuas, faktor daya minimum, tiga batas, Hitung/Batal dengan bilah kemajuan (per pulau atau per jam), kartu, tabel tuas dan tegangan (satu jam) atau ringkasan, grafik, dan operasi (periode), temuan, asumsi, dan ekspor. F5 menjalankan studi. Hitungan berjalan di proses terpisah seperti OPF; **Batal** menghentikannya. Hasil menjadi usang bila model, varian, opsi studi, batas Q aliran daya, atau (pada Level tetap) tingkat beban berubah.

**Kanvas** (hanya satu jam): tegangan bus sesudah VVO dengan kelas warna tegangan; bus dengan tuas berubah diberi tanda ◆ (tuas setelan tegangan: di bus model pembangkitnya, juga bila bus-bus itu digabung saklar kopel), dan trafo yang tapnya berubah diberi label "tap a → b". Pesan status periode memakai MWh yang sama dengan kartu (jam `ok`).

**Terapkan VVO** (hanya hasil satu jam yang berlaku dan punya tuas) adalah satu suntingan yang dapat diurungkan ("Terapkan VVO (<jam>)"). Yang ditulis, hanya bila berbeda dari nilai tersimpan:

- `tap_pos` trafo dan `step` kapasitor, untuk posisi akhir tuas **dan** untuk perangkat berkendali yang kelompoknya dimatikan tetapi dipindah kendali otomatis (§13.6), supaya aliran daya dengan kendali mati mengulang hasil;
- `vset` (dibulatkan 1e-6 pu) pembangkit di bus tuas tegangan, hanya bila setelan efektifnya berbeda (vset kosong berarti setelan opsi aliran daya). Terapkan tanpa perubahan nyata tidak membuat langkah riwayat dan tidak mengubah digest model, jadi hasil studi lain tidak menjadi usang;
- untuk Q PLTS/PLTB yang berubah dan ber-P > 0: `q_mode="pf"` dan `pf_g` = P/√(P²+Q²) bertanda (+ memberi Q). P = 0 tidak ditulis.

Pada Level tetap, aliran daya dengan kendali OLTC/shunt mati mengulang tegangan dan rugi hasil VVO (diuji sampai 1e-4 pu dan 1e-3 MW). **Pada jam dari profil, faktor daya yang ditulis mengulang Q hanya pada P jam itu**: aliran daya dengan P lain memberi Q lain, dan P BESS serta P pembangkit tidak ditulis karena berasal dari deret waktu. Hasil periode tidak dapat diterapkan.

**Ekspor** (hanya hasil yang berlaku): Excel (Ringkasan dengan temuan, lalu Tuas dan Tegangan, atau RingkasanPeriode, RugiPerJam, dan Operasi; lalu Asumsi) atau satu CSV per tabel.

### 28.9 Keputusan selama pelaksanaan

- Calon gabungan dengan paruhan ½, ¼, ⅛ (§13.8) dan pemeriksaan start datar (§13.9) ditambahkan sesudah tinjauan.
- Periode: rencana tuas disusun sekali per pulau, konteks pulau dipakai antarjam, dan Newton padat dipakai pada pulau kecil; `native.py` tidak diubah.
- Perbaikan sesudah tinjauan akhir: Terapkan membandingkan setelan tegangan efektif (I1); periode memakai memo penolakan, batas 100 percobaan ditolak, dan Newton berpola tetap (T6-a, 28.5 dan 28.10). Ambang taksiran yang lebih tinggi (1,5 sampai 3 × ambang) dan batas tuas kontinu dalam langkah gabungan (2 sampai 8) diukur dan tidak dipakai, karena penghematan periode jaringan 2.010 bus turun sampai sekitar 80 %: pada langkah setelan tegangan, manfaat datang dari langkah gabungan banyak pembangkit yang masing-masing di bawah ambang.
- Acuan kinerja 2.006 bus memakai batas 0,94 sampai 1,06 pu dan termal tak terbatas (seperti IEEE 118): pada 0,95 sampai 1,05 pu kasus itu mulai dengan pelanggaran besar (135 pu), sehingga yang diukur bukan pencarian rugi.

### 28.10 Kinerja

Diukur pada 02-01-2027 dengan listrik PLN (`NUSAGRID_PERF=1 ... tests/test_perf_pf.py::test_kinerja_vvo`), satu kali jalan per baris, dalam satu proses (tanpa waktu memulai proses pekerja), sesudah perbaikan T6-a. Seluruh pengukuran 12,5 menit; deret waktu 2.000 bus diulang sesudah VVO dan hasilnya hampir sama (115,1 dan 116,2 s), jadi perlambatan CPU tidak tampak berarti. Kolom "sebelum T6-a" dari pengukuran pertama pada hari yang sama.

| Ukuran | Hasil | Sebelum T6-a | Target |
|---|---|---|---|
| Satu jam, model contoh dengan OLTC dan kapasitor (`contoh_vvo`, 9 tuas) | 0,10 s | 0,08 s | < 2 s |
| Satu jam, 2.006 bus (`chain_vvo(17)`, 1.377 tuas, 47 aliran daya) | 3,6 s | 3,7 s | < 20 s |
| 8.760 jam, model contoh | 128 s (52.970 aliran daya) | 136 s (59.965) | < 180 s |
| 8.760 jam, 2.010 bus: deret waktu biasa | 115 s | 117 s | (pembanding) |
| 8.760 jam, 2.010 bus: VVO | 385 s (23.054 aliran daya) | 959 s (52.588) | ≤ 5 × pembanding |
| Rasio VVO / deret waktu, 2.010 bus | **3,35 ×** | 8,2 × | ≤ 5 × |

Satu jam tidak berubah (hasil sama persis; T6-a hanya periode). **Sasaran 5 × tercapai** tanpa melonggarkan target.

**Model biaya periode per jam** (T6-a, tinjauan akhir M4): (1) jam deret waktu biasa; (2) satu aliran daya "sebelum" pada posisi VVO jam sebelumnya. Aliran daya ini hampir selalu perlu, karena posisi itu jarang sama dengan posisi jam biasa: pada 168 jam 2.010 bus, 166 dari 168 jam; (3) kepekaan (satu faktorisasi Jacobian); (4) aliran daya percobaan. Sebelum T6-a, sekitar 80 % aliran daya adalah percobaan yang semuanya ditolak (40 dari 48 jam: satu "sebelum" dan lima percobaan ditolak).

**Pembagian waktu.** Pengukuran lama menyebut Newton native sekitar 70 % waktu (21 dari 30 s). Angka itu termasuk aliran daya jam deret waktu biasa, jadi bukan biaya VVO saja. Profil sesudah T6-a (168 jam 2.010 bus dari jam 0, dengan cProfile, 15,6 s): jam deret waktu biasa 4,4 s (28 %); VVO 10,9 s, yaitu aliran daya VVO (166 "sebelum" dan 334 percobaan) 7,2 s termasuk penilaian rugi dan pembebanan 1,9 s, kepekaan sekitar 1,9 s, dan penilaian jam biasa 0,8 s. Memo penolakan melewati percobaan pada 106 dari 168 pulau-jam.

**Perubahan T6-a dan dampaknya:**

- Memo penolakan (28.5) memangkas aliran daya periode 2.010 bus lebih dari separuh (168 jam: 1.036 → 500).
- Newton berpola tetap: pengisian Jacobian 2.010 bus 1,9 → 0,16 ms; hasilnya sama.
- Batas 100 percobaan ditolak per pulau-jam tidak mengubah hasil yang diukur.

**Harga mutu hasil:**

| Periode | Penghematan sebelum T6-a | Sesudah T6-a |
|---|---|---|
| `contoh_vvo`, 168 jam dari jam 0 | 137,42 MWh | 137,39 MWh |
| `contoh_vvo`, 168 jam dari jam 4.000 | 140,15 MWh | 140,15 MWh |
| `contoh_vvo`, 8.760 jam | 7.487,1 MWh | 7.481,8 MWh |
| 2.010 bus, 168 jam dari jam 0 / 3.000 / 6.000 | 17,03 / 20,28 / 19,76 MWh | 16,42 / 20,06 / 19,09 MWh |
| 2.010 bus, 8.760 jam | 1.084,5 MWh | 991,2 MWh (−8,6 %) |

**Diukur dan tidak dipakai:**

- *Ambang taksiran lebih tinggi* (usulan tinjauan: calon dicoba hanya bila taksirannya ≥ 1,5 sampai 3 × ambang). Pada 2.010 bus (168 jam, dengan memo) penghematan turun dari 16,2 ke 2,6 MWh.
- *Batas tuas kontinu dalam langkah gabungan.* Dengan 2 tuas, penghematan turun 17,0 → 3,7 MWh; dengan 8 tuas, 19,1 → 11,1 MWh (dari jam 6.000).
- Penyebab keduanya: tuas setelan tegangan masing-masing di bawah ambang, jadi manfaatnya hanya datang dari langkah gabungan banyak pembangkit.
- *Batas percobaan ditolak yang ketat* (2 atau 3 berturut-turut per putaran). Memotong rantai langkah yang diterima: pada model contoh penghematan 168 jam turun 137 → 82 sampai 109 MWh. Batas 16 per jam juga mengubah hasil model contoh berprofil datar, jadi dipakai 100.

Baris 2.006 bus satu jam diukur dengan tegangan 0,94 sampai 1,06 pu dan termal tak terbatas; baris lain memakai opsi bawaan.

Jaringan periode 2.000 bus adalah `spread_2000_ts` (acuan deret waktu) ditambah 10 GD 150/20 kV yang tersebar, masing-masing dengan trafo OLTC, beban 30 MW, dan kapasitor berkendali 4 tingkat; tuasnya 10 tap, 10 kapasitor, dan 100 setelan tegangan. `chain_vvo(17)` tidak dipakai untuk periode karena deret waktu berprofil pada jaringan itu tidak konvergen pada satu jam pun (0 dari 24 jam yang dicoba). Pada model contoh, operasi tap naik dari 0 ke 1.264 per tahun (sebelum T6-a 1.226); pada jaringan 2.010 bus turun dari 2.100 ke 10.

### 28.11 Keterbatasan

- **Optimum lokal**, bukan optimum global.
- Tidak ada mode STATCOM: PLTS/PLTB tidak memberi Q pada P = 0 (malam).
- Trafo 3 belitan bukan tuas karena model tidak punya OLTC untuknya.
- Tanpa biaya keausan tap, batas jumlah operasi per hari, atau penjadwalan terkoordinasi; operasi hanya dilaporkan.
- P dan pembatasan PLTS/PLTB tidak dihitung ulang terhadap tegangan hasil VVO.
- Hasil periode tidak dapat diterapkan, dan jamnya tidak diverifikasi ulang dari start datar.
- Pulau yang tidak konvergen pada satu jam tidak masuk jumlah rugi dan pelanggaran (dicatat VVO04).
- Kanvas periode tidak diwarnai; pada satu jam, cabang selain trafo yang tapnya berubah tidak berlabel.

## 29. OPF periode (proyek 6, tahap 3)

### 29.1 Tujuan dan susunan

Dispatch termurah untuk **24 sampai 8.760 jam sekaligus**, dengan BESS ber-SOC dan batas laju naik/turun pembangkit, beserta **nilai BESS** (penurunan biaya dibanding tanpa BESS). Ini pilihan kondisi ketiga di halaman OPF, "Periode", bukan studi baru. Spesifikasi: `docs/superpowers/specs/2027-01-02-opf-periode-design.md` (ketetapan §13 mengikat). Rencana: `docs/superpowers/plans/2027-01-02-opf-tahap-3.md`.

| Modul | Isi |
|---|---|
| `engine/opf_period.py` | Persiapan per jam, LP DC berjendela, mode AC per jam, pembanding tanpa BESS, pemeriksaan ulang, temuan OPF10 sampai OPF14, asumsi, perkiraan lama |
| `engine/typical.py` (`ramp_limit`) | Laju tipikal per jenis |
| `engine/opf_job.py` | Proses terpisah dengan kemajuan; BLAS satu utas di proses pekerja (`engine/_threads.py`) |
| `engine/present_study.py`, `engine/export_study.py` | Kartu, ringkasan, tabel, overlay LMP rata-rata, buku kerja dan CSV |
| `ui/opf_page.py`, `ui/state.py`, `ui/ts_charts.py` | Pemilih periode, perkiraan dan sisa waktu, grafik biaya per jam, SOC BESS, dan LMP |

Injeksi tiap jam sama dengan OPF tahap 1 "Jam dari profil" jam itu: beban = MW × pertumbuhan tahun × profil(t); PLTS/PLTB berprofil sampai MW × profil(t); pembangkit lain sampai MW × ketersediaan. Periode yang melewati akhir tahun dipotong seperti deret waktu (disebut di asumsi). Studi tidak mengubah model dan hasilnya **tidak dapat diterapkan**.

### 29.2 Program linear DC

Satu LP per pulau (HiGHS lewat `scipy.optimize.linprog`, metode "highs"; tanpa dependensi baru), formulasi **PTDF** tanpa rugi-rugi. Variabel per jam t: P pembangkit g, buang d dan isi c tiap BESS (d, c ≥ 0), SOC akhir jam, beban dilepas per bus, dan kelebihan dibuang per bus.

```
min  Σ_t [ Σ_g biaya_g(P_g,t) + Σ_b c1_b d_b,t + VOLL × Σ_bus (dilepas + dibuang) ]
s.t. Σ P + Σ (d − c) + Σ dilepas − Σ dibuang = beban_t + gs                  (keseimbangan pulau)
     −batas ≤ PTDF × (injeksi − Pbusinj) + Pfinj ≤ batas                      (cabang berating)
     P_min,g,t ≤ P_g,t ≤ P_maks,g,t
     |P_g,t − P_g,t−1| ≤ ramp_g × 60 × MW_g / 100                             (laju, MW per jam)
```

- **Biaya:** c1 P + c0 apa adanya. c2 > 0 didekati **10 potongan garis** sama lebar antara batas P bawah dan atas; biaya yang dilaporkan selalu dihitung ulang dengan polinomial asli pada P hasil, ditambah keausan BESS, tanpa VOLL (§13.2).
- **Batas cabang** = rating × batas pembebanan (daya aktif); cabang tanpa rating bebas. Kendala cabang ditambahkan **bertahap** (yang dilanggar, lalu LP diulang) sampai semua batas terpenuhi. Kolom kelonggaran per bus pada pulau ≥ 200 bus juga ditambahkan bertahap menurut biaya tereduksinya; keduanya tidak mengubah optimum.
- **LMP** bus = dual keseimbangan pulau + Σ dual cabang aktif × PTDF. Disimpan min, rata-rata tertimbang beban, dan maks per jam; LMP penuh per bus hanya untuk periode ≤ 168 jam (overlay LMP rata-rata di kanvas).
- **VOLL** = 10 × biaya marginal tertinggi pulau itu, minimal 1.000 per MWh. Jam dengan kelonggaran > 1e-6 MW **tidak layak** (OPF12, dengan jenis: beban melebihi kapasitas, pmin melebihi beban, kemacetan cabang, atau batas laju); jam lain tetap optimal.

### 29.3 BESS

P dalam [−MW, +MW], + membuang. η = akar efisiensi bolak-balik; SOC(t) = SOC(t−1) − d/(η E) + c η/E, dalam [SOC min, SOC maks] pada akhir tiap jam. SOC awal adalah keadaan **sebelum** jam pertama (§13.3), dan SOC akhir periode ≥ SOC awal. Nilai kosong memakai bawaan deret waktu (E = 2 jam × MW, efisiensi 0,90, SOC 0,10 sampai 0,90, awal 0,50). Strategi deret waktu (jadwal, pangkas puncak) diabaikan. Biaya keausan = c1 BESS × MWh dibuang (kosong = 0; c0 dan c2 BESS diabaikan). BESS dengan data tidak sah ditahan 0 MW (OPF05); BESS yang belum COD atau sudah pensiun tidak ikut.

LP dapat mengisi dan membuang bersamaan untuk "membakar" kelebihan. Jam seperti itu dikunci ke arah bersihnya lalu LP diulang; bila masih ada kelonggaran, jendela diselesaikan dengan MILP berbiner arah (batas 30 s). Bila MILP gagal atau lewat waktu, hasil LP dipakai dan ditandai "arah BESS heuristik".

### 29.4 Laju naik/turun

Kolom pembangkit `ramp` ("Laju naik/turun (%/menit)", di panel Properti, Excel, dan impor MATPOWER `RAMP_30`). Kosong = tipikal (OPF10): coal 1, gas 5, diesel 10, hydro 20, bio 2, lainnya 5 %/menit. solar, wind, bess, dan import tanpa batas. 0 berarti P tidak boleh berubah antar jam; isi nilai besar bila batas laju tidak diinginkan. Jam pertama periode tidak dibatasi terhadap jam sebelumnya. Bila batas P jam itu bergerak lebih cepat daripada laju (ketersediaan atau profil), batas laju pembangkit itu dilepas pada jam itu (OPF11), supaya laju tidak membuat LP tidak layak. "Jam laju mengikat" dihitung bila pembangkit bergerak sebesar batas lajunya.

### 29.5 Jendela

Periode ≤ 168 jam: satu LP per pulau. Lebih panjang: jendela 168 jam ditambah 24 jam pandangan ke depan; jendela berikutnya mulai dari SOC dan P jam ke-168. **SOC ≥ SOC awal berlaku di ujung LP setiap jendela**, bukan hanya di akhir periode; tanpa itu jendela tengah mengosongkan BESS karena energinya dianggap gratis dan jendela terakhir membayarnya, sehingga nilai BESS bisa negatif. Batas itu diturunkan ke SOC yang dapat dicapai bila jendela terlalu pendek untuk mengisi (disebut di asumsi). Akibatnya hasil berjendela sedikit lebih mahal daripada satu LP penuh; pada model contoh dengan 2 BESS, 336 jam, selisihnya di bawah 0,001 %.

### 29.6 Mode AC

Paling banyak **744 jam** sesudah dipotong di akhir tahun (lebih dari itu ditolak dengan saran DC). Urutannya: LP DC di atas, lalu per jam berurutan AC-OPF tahap 1 dengan P BESS ditahan pada jadwal LP DC dan batas P pembangkit dipersempit ke [P(t−1) − laju, P(t−1) + laju]. Yang perlu diketahui:

- **Jadwal BESS diputuskan tanpa rugi-rugi**, tegangan, dan daya reaktif. Rugi-rugi hanya ada pada hasil AC per jam, sehingga nilai BESS mode AC bukan nilai optimum AC.
- **Jam yang LP DC-nya memakai kelonggaran (OPF12) tidak dihitung AC**; hasil DC jam itu yang ditampilkan.
- AC-OPF yang gagal dengan batas laju diulang tanpa batas laju jam itu (OPF11). Bila tetap gagal, **jam itu memakai hasil DC** (status "Gagal", OPF14).
- Tiap jam AC diverifikasi aliran daya native (OPF07), dan P BESS hasil pemecah diperiksa terhadap jadwal.

### 29.7 Nilai BESS dan pembanding

Pembanding = periode, mode, dan batas laju yang sama dengan semua BESS ditahan 0 MW. **Nilai BESS = biaya tanpa BESS − biaya dengan BESS**, masing-masing ditambah VOLL × (MWh dilepas + dibuang) (§13.1). Bila salah satu hitungan punya kelonggaran, nilainya diberi keterangan "termasuk VOLL" dan ringkasan memuat energi tak terlayani yang dihindari BESS. Nilai negatif memberi OPF13, hanya bila kedua hitungan tanpa kelonggaran dan tanpa jam AC gagal; toleransinya relatif terhadap biaya tanpa BESS: 1e-6 pada DC dan **1e-3 pada AC** (rugi-rugi tidak dipertimbangkan jadwal).

Pilihan **"Bandingkan tanpa BESS"** (bawaan aktif) dapat dimatikan untuk memangkas waktu sekitar separuh; nilai BESS lalu tidak dihitung dan asumsi menyebutnya. Model tanpa BESS beroperasi tidak punya pembanding.

### 29.8 Pemeriksaan ulang dan temuan

Setiap hasil diperiksa ulang jam demi jam dengan rumus terpisah dari LP: SOC, daya BESS, batas P, laju, keseimbangan, dan termal (toleransi 1e-6). Status periode: **Optimal**, **Perlu diperiksa** (jam tidak layak, pemeriksaan ulang gagal, nilai BESS negatif, jam AC gagal OPF14, atau verifikasi AC OPF07; OPF14 dan OPF07 juga bila hanya terjadi pada pembanding tanpa BESS, karena nilai BESS ikut memakai hasil pembanding itu), atau **Gagal**.

| Kode | Tingkat | Arti |
|---|---|---|
| OPF10 | peringatan | Laju tipikal dipakai, dengan daftar pembangkit |
| OPF11 | peringatan | Batas laju dilepas pada jam tertentu |
| OPF12 | galat | Jam tidak layak (jam, jenis, petunjuk) |
| OPF13 | peringatan | Pemeriksaan ulang periode gagal, atau nilai BESS negatif |
| OPF14 | galat | Jam AC gagal dan memakai hasil DC (juga pada pembanding tanpa BESS) |

OPF02 sampai OPF04, OPF06 sampai OPF09 tetap seperti bagian 27.5.

### 29.9 Antarmuka dan ekspor

Periode: chip Hari (24), Minggu (168), Bulan (744), Tahun (8.760), tanggal mulai, dan isian Panjang (24 sampai 8.760 jam). Di bawahnya **perkiraan waktu** sebelum Hitung: DC sekitar **0,4 ms per bus·jam dengan pembanding, separuhnya tanpa** (dikalibrasi pada jaringan 2.000 bus dengan 10 BESS); untuk AC kasar saja (sekitar 0,5 s per jam per 30 bus, dua kali dengan pembanding). Jaringan lain bisa jauh berbeda. Selama berjalan halaman menampilkan kemajuan per jendela (AC juga per jam) dan **sisa waktu** dari laju kemajuan; Batal menghentikan proses dalam ≤ 1 s. Hasil: kartu, ringkasan, tiga grafik, tabel jam (80 jam pertama di halaman, semua di ekspor), pembangkit, dan BESS, temuan, asumsi. Ekspor: Excel (Ringkasan, Jam, Pembangkit, BESS, Asumsi) atau CSV per tabel (Jam, Pembangkit, BESS).

### 29.10 Kinerja

Diukur pada 02-01-2027 dengan listrik PLN (`NUSAGRID_PERF=1`, `tests/test_perf_pf.py`), satu `run_opf_period` dalam satu proses, tanpa waktu memulai proses pekerja, dengan jumlah utas BLAS bawaan. Di aplikasi proses pekerja OPF memakai satu utas BLAS (`engine/_threads.py`); OPF satu jam dan VVO juga; hasilnya dapat berbeda hanya pada digit terakhir. Tes 2.000 bus hanya berjalan dengan `NUSAGRID_PERF_LONG=1`.

| Ukuran | Hasil | Sasaran |
|---|---|---|
| Model contoh (`contoh_opf`), DC 24 jam | 0,04 s | < 2 s |
| Model contoh, DC 8.760 jam | 4,8 s | < 60 s |
| Model contoh, AC 24 jam | 11,1 s | < 60 s |
| Model contoh + 2 BESS (`contoh_bess`), AC 24 jam, dengan pembanding | 23,4 s | < 60 s |
| `spread_2000_ts_bess` (2.000 bus, 10 BESS), DC 8.760 jam, dengan pembanding | 7.051 s (1,96 jam); status Optimal, tanpa jam tidak layak, nilai BESS 0 (biaya semua pembangkit sama) | < 2,5 jam |

Baris contoh tanpa BESS tidak menjalankan pembanding. Baris DC 24 jam diukur sesudah scipy diimpor.

Sasaran awal baris terakhir adalah < 15 menit dan **tidak tercapai** (sekitar 116 menit pada pengukuran sebelumnya, sesudah percepatan; sebelum percepatan setahun tidak dapat diselesaikan karena memori). Pengguna memilih menerima waktu panjang (2027-01-02) dengan perkiraan dan sisa waktu di halaman. Jaringan ini juga kasus yang berat: rantai radial dengan biaya semua pembangkit sama, sehingga LP sangat degenerat. Satu pengukuran terdahulu bertambah sekitar 2 jam karena komputer masuk Modern Standby; tes ini mencegah tidur karena diam selama berjalan.

### 29.11 Keterbatasan

- Tanpa unit commitment: pmin berlaku pada setiap jam; tanpa cadangan berputar, N-1, dan pasar.
- AC bukan optimasi banyak jam: jadwal BESS dari DC tanpa rugi-rugi, dan AC paling banyak 744 jam.
- Jendela berpandangan ke depan membatasi pemindahan energi antarminggu (SOC ≥ SOC awal di ujung tiap jendela).
- Degradasi BESS hanya sebagai biaya per MWh dibuang.
- Penguncian arah isi/buang BESS dapat lebih mahal daripada MILP penuh pada kasus laju ketat yang jarang.
- Hasil periode tidak dapat diterapkan ke model; overlay kanvas hanya untuk periode ≤ 168 jam.
- Jaringan besar memakan waktu lama (bagian 29.10).

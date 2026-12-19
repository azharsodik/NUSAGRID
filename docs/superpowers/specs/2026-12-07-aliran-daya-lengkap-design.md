# Desain: Aliran daya lengkap

Tanggal: 7 Desember 2026. Status: menunggu persetujuan.
Proyek 1 dari 9 pada peta jalan studi (lihat bagian "Konteks").

## 1. Maksud dan alasan

NUSAGRID diarahkan menjadi produk global untuk kampus dan industri. Ukuran berhasilnya: pengguna mau
memakainya sebagai pengganti alat yang sekarang mereka pakai (PowerFactory, ETAP, PSS/E, PowerWorld),
bukan sekadar pelengkap. Arah ini menggantikan saran dokumen Rekomendasi dan Analisis Kompetitor untuk
tidak bersaing langsung dengan DIgSILENT dan ETAP.

Aliran daya dikerjakan pertama karena hampir semua studi berikutnya bertumpu padanya: time series, hosting
capacity, OPF dan VVO, N-1, serta titik awal analisis dinamik. Engineer industri dan dosen menilai sebuah
alat pertama-tama dari aliran dayanya. Hasilnya harus cocok dengan rujukan yang mereka kenal, dan fitur
kontrolnya harus setara dengan yang mereka pakai sehari-hari.

Kondisi sekarang:
- Solver Newton-Raphson native (`engine/native.py`) dan matriks admitansi (`engine/admittance.py`) sudah
  mendukung pengisian saluran, tap, pergeseran fasa, dan shunt.
- Konverter (`engine/convert.py`) membuang sebagian data itu:
  - Kapasitansi saluran diabaikan.
  - R trafo diabaikan, dan rasio trafo selalu nominal.
  - Semua bus PV memakai satu setpoint 1,01 pu.
  - Batas Q pembangkit tidak diberlakukan.
- Pembebanan pembangkit bergaya perencanaan: kapasitas dikali faktor ketersediaan, lalu dibagi pro rata.
  Opsi `dispatch` dapat menimpa pembagian ini per pembangkit, tetapi tidak disimpan di model.
- Tegangan bus berupa bilangan bulat dari daftar tetap (275, 150, 70, 20 kV). Frekuensi dipatok 50 Hz di
  `pp_net.empty`.
- pandapower dipakai sebagai pembanding lewat format ppc (`engine/external.py`). Hubung singkat dan
  aliran daya tak seimbang sudah memakai penerjemah per elemen (`engine/pp_net.py`).

## 2. Konteks

Urutan proyek yang disepakati:
1. Aliran daya lengkap (dokumen ini)
2. Tampilan geografik dengan peta dunia
3. Hubung singkat lengkap
4. Time series
5. Hosting capacity
6. OPF, lalu VVO
7. Reliability
8. Koordinasi relay
9. Analisis dinamik

Ukuran jaringan sasaran: satu sistem provinsi, yaitu transmisi sampai sisi 20 kV GI, dengan beberapa ratus
sampai sekitar 2.000 bus. Uji pada model buatan berisi 2.000 bus dan 2.000 saluran:
- menyalin model untuk undo: sekitar 60 ms;
- sidik model: sekitar 35 ms;
- aliran daya native: sekitar 0,4 detik.

Dengan angka itu, cara penyimpanan dan undo tidak perlu dirombak. Penyulang sampai tegangan rendah
dimodelkan sebagai model terpisah per GI.

## 3. Sasaran

1. Hasil aliran daya cocok dengan solusi rujukan kasus IEEE 14, 30, dan 118 bus, dan kecocokan itu diuji
   otomatis.
2. Data dan kontrol yang setara dengan alat industri untuk studi transmisi:
   - kapasitansi saluran dan R trafo;
   - tap trafo, OLTC otomatis, dan trafo tiga belitan;
   - shunt (kapasitor dan reaktor), termasuk shunt bertingkat terkendali;
   - saklar/PMT;
   - beban ZIP;
   - setpoint tegangan dan batas Q per pembangkit;
   - slack terdistribusi.
3. Model dapat dipakai di luar Indonesia: tegangan nominal desimal dan frekuensi 50 atau 60 Hz.
4. Model dari alat lain dapat dibawa masuk: impor kasus MATPOWER dan pandapower, lalu ditata otomatis di
   skematik.
5. Jaringan 2.000 bus tetap lancar, dikunci dengan tes kinerja.
6. Setiap hasil tetap dapat dilacak, seperti sekarang:
   - asumsi tercatat;
   - nilai tipikal yang dipakai ditandai per elemen;
   - hasil mesin utama dicek silang secara independen.

## 4. Bukan sasaran proyek ini

- Antarmuka berbahasa Inggris dan pilihan bahasa. Itu proyek lintas-modul tersendiri, dan urutannya belum
  disepakati. Teks baru tetap berbahasa Indonesia seperti teks yang ada.
- Peta dunia dan jalur saluran (proyek 2), N-1 (proyek 7), dan OPF (proyek 6).
- Impor PSS/E RAW dan CIM/CGMES. Format ini menyusul setelah impor MATPOWER dan pandapower terbukti.
- Penyulang tegangan rendah dan jaringan ribuan bus di atas 2.000.
- Tampilan langkah iterasi Newton untuk keperluan kuliah.
- File proyek `.ngrid` (SQLite). Model tetap disimpan sebagai `.xlsx`.

## 5. Anti-sasaran

Hasil berikut dianggap gagal meskipun fiturnya jalan:
- File `.xlsx` lama tidak bisa dibuka, atau hasil aliran daya model lama berubah tanpa penjelasan. Asumsi
  lama yang sekarang diganti harus tercatat sebagai perubahan yang terlihat oleh pengguna.
- Hasil yang tidak cocok dengan rujukan IEEE tetap lolos tanpa terdeteksi.
- Pesan galat pandapower yang mentah (bahasa Inggris, istilah internal) tampil ke pengguna.
- Aplikasi tidak bisa menghitung aliran daya sama sekali ketika pandapower tidak terpasang.
- Nilai tipikal dipakai diam-diam tanpa ditandai.

## 6. Batasan

- Stack tetap: PySide6, Python 3.13 di `.venv`, model `.xlsx`, dan mesin tanpa Qt di `nusagrid/engine`.
- pandapower tetap dependensi opsional saat aplikasi berjalan. Tanpa pandapower, aliran daya jatuh kembali
  ke mesin native dengan fitur yang didukungnya. Fitur yang tidak didukung dilaporkan sebagai temuan, dan
  hitungannya tidak diam-diam diabaikan.
- Semua tes yang ada (572) tetap lulus. Tes yang memeriksa angka hasil model contoh boleh diperbarui hanya
  bila perubahannya berasal dari asumsi yang sengaja diganti (bagian 9), dan alasannya ditulis di tes.
- Pola yang ada tetap dipakai:
  - temuan berkode PFxx dengan bentuk `core.validate.Issue`;
  - `TypicalLog` untuk nilai tipikal;
  - sidik model untuk menandai hasil usang;
  - halaman hasil dan ekspor berbasis `present.py` dan `export.py`.

## 7. Pendekatan yang dipertimbangkan

**A. Mesin native jadi mesin utama dan dilengkapi semua fitur.**
- Kelebihan: kendali penuh, tanpa dependensi.
- Kekurangan: paling banyak pekerjaan, setiap fitur kontrol harus divalidasi sendiri, dan kredibilitas
  solver buatan sendiri dibangun dari nol.

**B. pandapower jadi mesin utama; native tetap ada sebagai pembanding dan cadangan.** (dipilih)
- Semua fitur di sasaran 2 sudah tersedia dan teruji di pandapower:
  - `enforce_q_lims`;
  - pengendali tap diskret;
  - `trafo3w`;
  - saklar;
  - beban ZIP;
  - `distributed_slack`.
- Penerjemah per elemen sudah ada dan dipakai hubung singkat serta tak seimbang, jadi tinggal diperluas.
- Proyek berikutnya (time series, hosting capacity, OPF) juga tersedia di pandapower.
- Kekurangan: pesan dan perilaku pandapower perlu diterjemahkan, dan aplikasi bergantung pada versi
  pandapower.

**C. Kedua mesin dilengkapi semua fitur dan hasilnya selalu dibandingkan.**
- Kredibilitas paling kuat, tetapi kira-kira dua kali pekerjaan A.

Pengguna memilih B karena paling cepat dan mempercepat proyek-proyek berikutnya.

## 8. Arsitektur mesin

### 8.1 Alur

```
Network + tahun + opsi
   │
   ├─► convert.build_plan      (tetap: pulau, data lengkap?, pembagian beban pembangkit, temuan PF01–PF09)
   │
   ├─► pp_net.build_pf_net     (baru: jaringan pandapower per elemen, satu jaringan untuk semua pulau)
   │        └─► pandapower runpp (+ pengendali tap dan shunt bila diaktifkan)
   │
   ├─► keadaan akhir           (tap terpilih, langkah shunt, bus PV yang berpindah ke PQ, P slack)
   │
   ├─► cek silang native       (PFCase dari keadaan akhir → native NR → bandingkan tegangan)
   │
   └─► postprocess.assemble    (tetap satu jalur: aliran cabang dan rugi dihitung dari tegangan dengan admitansi
                                NUSAGRID, temuan PF07, PF08, dan PF10 dan seterusnya)
```

- `run_power_flow(net, year, options, engine=...)` tetap menjadi satu-satunya pintu masuk.
- Mesin bawaan menjadi `"pandapower"` bila terpasang, dan `"native"` bila tidak.
- Pilihan mesin tetap ada di opsi studi.

### 8.2 Cek silang

Keadaan akhir dari pandapower diubah menjadi `PFCase` biasa, tanpa kontrol:
- tap tetap pada posisi terpilih;
- shunt tetap pada langkah terpilih;
- bus PV yang menyentuh batas Q menjadi PQ dengan Q pada batasnya;
- P semua pembangkit tetap pada nilai hasil, dengan satu slack per pulau;
- beban ZIP tetap dalam bentuk ZIP.

Native NR menyelesaikan kasus itu dari start datar. Hasil dibandingkan dengan dua ukuran:
- galat daya tegangan pandapower terhadap persamaan NUSAGRID. Ukuran ini sudah ada di `external.py`.
- selisih tegangan maksimum |ΔV| antara kedua mesin.

Batas lolos: |ΔV| ≤ 1e-6 pu dan selisih sudut ≤ 1e-4°. Bila tidak lolos, muncul temuan baru PF15
(peringatan) yang memuat bus dengan selisih terbesar.

Untuk itu native perlu tiga tambahan:
- beban ZIP pada persamaan galat dan Jacobian;
- trafo tiga belitan sebagai tiga cabang ke bus bintang internal;
- saklar yang menggabungkan bus.

Ketiganya masuk ke `convert.py` dan `admittance.py`.

### 8.3 Tanpa pandapower

Mesin native menghitung kasus dengan data lengkap: kapasitansi, R trafo, tap tetap, trafo tiga belitan,
shunt tetap, saklar, dan ZIP. Kontrol otomatis tidak dijalankan: OLTC, shunt terkendali, batas Q, dan
slack terdistribusi.

Bila model meminta kontrol itu, hasil tetap dihitung tanpa kontrol. Temuan PF16 (peringatan) menyebut
kontrol yang tidak dijalankan dan cara memasang pandapower.

Pilihan ini (kontrol tidak dibuat di native) adalah keputusan saya, bukan keputusan pengguna. Batas Q
sederhana di native dapat ditambahkan kemudian bila dibutuhkan.

### 8.4 Pesan

Semua pengecualian dari pandapower ditangkap dan diterjemahkan ke temuan berbahasa Indonesia. Pesan asli
disimpan di log solver pada metadata hasil, tidak ditampilkan di kartu atau banner.

## 9. Perubahan model data

Semua kolom baru bersifat opsional. Kosong berarti perilaku lama atau nilai tipikal yang dicatat. Kunci
baru masuk `OPTIONAL_KEYS`, sehingga sidik model lama tidak berubah selama kolom baru kosong.

### 9.1 Proyek

| Data | Letak | Nilai bawaan |
|---|---|---|
| Frekuensi (50/60 Hz) | Lembar Info pada `.xlsx`, atribut baru pada `Network` | 50 Hz |

Frekuensi masuk sidik model.

### 9.2 Bus

- `kv` menjadi bilangan desimal bebas, dengan daftar isian sebagai saran dan bukan batasan.
- Tambahan `vmin`/`vmax`: batas penilaian tegangan per bus. Kosong berarti batas global dari `Limits`.

### 9.3 Saluran

Kapasitansi `c` (nF/km) sudah ada di model dan sekarang dipakai aliran daya:
- B = 2πf · C · panjang · sirkuit.
- Kosong berarti nol, seperti sekarang, dan dicatat di asumsi.

Asumsi "pengisian saluran diabaikan" diganti menjadi "pengisian saluran dari C; saluran tanpa C dihitung
tanpa pengisian (n saluran)".

### 9.4 Trafo dua belitan

`vkr` sudah ada. Kosong berarti nilai tipikal 0,3 % (sama dengan hubung singkat) dan ditandai. Ini
perubahan perilaku: sekarang R trafo dianggap nol.

Kolom baru:

| Kolom | Arti |
|---|---|
| `kv_hv`, `kv_lv` | Rating tegangan belitan sisi tinggi dan sisi rendah. Kosong berarti tegangan nominal bus di kedua ujung (perilaku sekarang). Bila terisi, sisi tinggi trafo ditentukan oleh rating ini, bukan oleh bus dengan kV terbesar. Rasio yang tidak sama dengan rasio tegangan bus dihitung sebagai rasio off-nominal. Rating yang tidak cocok dengan bus di ujungnya memunculkan temuan, supaya trafo terbalik tidak "diperbaiki" diam-diam. |
| `pfe` (kW), `i0` (%) | Rugi inti dan arus magnetisasi. Kosong berarti nol. |
| `tap_side` | `hv` atau `lv` |
| `tap_pos`, `tap_min`, `tap_max`, `tap_neutral` | Posisi tap |
| `tap_step` (%) | Besar satu langkah tap |
| `shift` (°) | Pergeseran fasa tetap |
| `oltc` | Ya/tidak |
| `ctrl_bus` | Bus yang dikendalikan. Kosong berarti sisi tegangan rendah. |
| `ctrl_vmin`, `ctrl_vmax` (pu) | Pita tegangan untuk OLTC |

### 9.5 Trafo tiga belitan (elemen baru `trafo3`)

| Kolom | Arti |
|---|---|
| `id`, `nm`, `cod` | Kode, nama, COD |
| `hv`, `mv`, `lv` | Bus sisi tinggi, menengah, rendah |
| `mva_hv`, `mva_mv`, `mva_lv` | Kapasitas per belitan |
| `vk_hm`, `vk_hl`, `vk_ml` | Tegangan hubung singkat antar-belitan |
| `vkr_hm`, `vkr_hl`, `vkr_ml` | Komponen resistifnya |
| `vg` | Vector group |
| kolom tap | Pada sisi HV, sama seperti trafo dua belitan |

### 9.6 Pembangkit

| Kolom | Arti |
|---|---|
| `p` (MW) | Keluaran terjadwal. Kosong berarti ikut pembagian pro rata seperti sekarang. Mekanisme `opsi.dispatch` dipindah ke model, jadi model hasil impor IEEE, yang semua `p`-nya terisi, langsung memakai keluaran yang ditetapkan. |
| `vset` (pu) | Setpoint tegangan. Kosong berarti `opsi.vm_setpoint` seperti sekarang. |
| `qmin`, `qmax` (Mvar) | Batas daya reaktif. Kosong berarti nilai tipikal dari daya pengenal (lihat di bawah), ditandai. |
| `slack_w` | Bobot partisipasi slack terdistribusi. Kosong berarti nol. |

Nilai tipikal batas Q:
- mesin sinkron: Qmax = Sn·sin(acos 0,85), Qmin = −0,3·Sn;
- inverter: ±0,33·Sn;
- impor: tanpa batas.

### 9.7 Beban

| Kolom | Arti |
|---|---|
| `zp`, `ip` (%) | Porsi impedansi konstan dan arus konstan, berlaku untuk P dan Q. Sisanya daya konstan. Kosong berarti 0, yaitu daya konstan seperti sekarang. |

### 9.8 Kapasitor menjadi Shunt

Elemen `cap` diperluas menjadi shunt umum:
- `mvar` negatif berarti reaktor;
- `steps` dan `step`: jumlah tingkat dan tingkat aktif;
- `ctrl`: ya/tidak;
- `ctrl_vmin`, `ctrl_vmax`: pita tegangan untuk pengendali bertingkat.

Nama lembar Excel dan label antarmuka berubah dari "Kapasitor" menjadi "Shunt". Lembar bernama "Kapasitor"
tetap dibaca saat impor.

### 9.9 Saklar (elemen baru `switch`)

| Kolom | Arti |
|---|---|
| `id` | Kode |
| `a`, `b` | Bus atau elemen yang dihubungkan |
| `et` | Jenis: bus-bus atau bus-cabang |
| `closed` | Tertutup atau terbuka |
| `nm` | Nama |
| `cod` | COD |

- Saklar bus-bus tertutup menggabungkan dua bus menjadi satu simpul hitung.
- Saklar bus-cabang terbuka memutus cabang di sisi itu.
- Pulau jaringan (`components`) dihitung dengan memperhitungkan saklar.

## 10. Opsi studi baru

Opsi baru di `PowerFlowOptions`, semuanya tercatat di metadata hasil:
- `engine` (bawaan: pandapower bila ada);
- `enforce_q_limits` (bawaan: ya);
- `tap_control` (bawaan: ya);
- `shunt_control` (bawaan: ya);
- `distributed_slack` (bawaan: tidak; berlaku bila ada `slack_w` terisi).

Di halaman Aliran daya, opsi ini masuk baris pilihan seperti chip tingkat beban.

## 11. Hasil

`PowerFlowResult` tetap dipakai, dengan tambahan:

| Bagian | Tambahan |
|---|---|
| `GenResult` | `q_min`, `q_max`, `at_q_limit` (`"max"`, `"min"`, atau kosong), `vset` |
| `BranchResult` | `tap_pos` (trafo, sesudah kontrol). Trafo tiga belitan dilaporkan per belitan dengan kunci `trafo3:id:hv` dan seterusnya. |
| `ShuntResult` (baru) | `q_mvar` pada tegangan hasil, `step` |
| Metadata | Mesin utama dan versinya, hasil cek silang (\|ΔV\| maks., bus), dan opsi kontrol |

Temuan baru:

| Kode | Tingkat | Arti |
|---|---|---|
| PF14 | info | Pembangkit pada batas Q, dihitung sebagai PQ |
| PF15 | caution | Cek silang mesin tidak cocok |
| PF16 | caution | Kontrol diminta tetapi tidak dijalankan (tanpa pandapower) |
| PF17 | caution | Tap OLTC atau shunt terkendali mentok di batas, pita tegangan tidak tercapai |
| PF18 | caution | Nilai tipikal dipakai untuk R trafo atau batas Q |

Penomoran akhir diserahkan ke pembangun, asalkan tidak bertabrakan dengan kode yang ada.

## 12. Antarmuka

Panel properti (`viewmodel.SPEC`) mendapat kolom baru di bagian 9, dikelompokkan supaya tidak
membanjiri pengguna:
- Pembangkit: grup "Operasi" berisi P, Vset, Qmin, dan Qmax.
- Trafo: grup "Tap".
- Shunt: grup "Kendali".

Pustaka elemen di panel kiri mendapat dua elemen baru:
- Trafo 3 belitan: simbol tiga lingkaran dengan tiga ujung sambung.
- Saklar: simbol PMT kotak, terisi bila tertutup dan kosong bila terbuka. Klik ganda mengubah statusnya.

Kedua elemen itu digambar di skematik dan di peta yang sekarang.

Halaman hasil Aliran daya mendapat:
- tabel Pembangkit: P, Q, batas Q, dan penanda batas;
- kolom tap pada baris trafo;
- satu baris "Cek silang" di bagian dasar perhitungan.

Label kanvas tetap seperti sekarang.

Ekspor hasil `.xlsx` mendapat lembar Pembangkit dan Shunt, kolom tap, dan baris cek silang di ringkasan.

## 13. Impor dan penataan otomatis

Menu Impor mendapat dua entri:
- **Kasus MATPOWER**: berkas `.m`, melalui konverter pandapower.
- **Jaringan pandapower**: berkas `.json`.

Pemetaan elemen:

| Dari | Menjadi |
|---|---|
| Bus | Bus. Tipe Slack/PV/PQ dari tipe bus. Nama berkas dan nomor bus menjadi kode. |
| Cabang tanpa tap | Saluran. Panjang 1 km; R dan X dalam ohm dari per-unit dan tegangan dasar; C dari B. |
| Cabang ber-tap atau beda tegangan | Trafo. Tap dan pergeseran fasa sebagai tap tetap. |
| Pembangkit | Pembangkit, dengan `p`, `vset`, `qmin`, dan `qmax` terisi. Jenisnya "Lainnya" (perlu jenis baru di `GEN_TYPES`, tanpa faktor ketersediaan). |
| Beban | Beban dengan P dan faktor daya |
| Shunt bus | Shunt |

Aturan tambahan:
- Kasus dengan tegangan dasar 0 (misalnya case14) memakai tegangan yang diminta pada dialog impor,
  dengan bawaan 138 kV. Pilihan itu dicatat sebagai asumsi.
- Semua elemen hasil impor mendapat COD = tahun varian terkecil, sehingga beroperasi di semua varian.
- Laju pertumbuhan beban tidak dikenakan pada model hasil impor. Faktor pertumbuhan menjadi data model
  (lihat bagian 16, butir 3).
- Setelah impor, bus tanpa posisi ditata otomatis oleh `core/layout.py` yang diperluas. Penataan ini
  berlapis menurut topologi dari bus slack, mengelompokkan bus per tegangan, dan meminimalkan saluran
  yang bersilangan secukupnya. Untuk 118 bus, hasilnya harus terbaca tanpa label bertumpuk.
- Penataan ulang juga tersedia sebagai perintah, sehingga bisa di-undo.

## 14. Validasi dan tes

Tes validasi berada di `tests/test_validation_ieee.py`:
- Kasus 14, 30, dan 118 bus diimpor lewat jalur impor aplikasi, bukan langsung ke pandapower, lalu
  dihitung dengan mesin utama.
- Hasilnya dibandingkan dengan VM/VA hasil solusi yang tercatat pada berkas kasus MATPOWER.
- Toleransi: |ΔV| ≤ 1e-4 pu dan |Δθ| ≤ 0,01°. Toleransi ini menyesuaikan pembulatan pada berkas kasus.
- Rujukan disimpan sebagai fixture beserta sumbernya.
- Cek silang native juga harus lolos pada ketiga kasus.

Tes tambahan:
- Tes kinerja: model buatan 2.000 bus.
  - Aliran daya ≤ 3 detik dengan pandapower tanpa numba.
  - Satu suntingan model ≤ 200 ms.
  - Kanvas menggambar ulang ≤ 1 detik.
  - Batas waktu dibuat longgar supaya tidak goyah di komputer lambat. Tes ini ditandai sehingga dapat
    dilewati.
- Tes per fitur: kontrol (batas Q, OLTC, shunt bertingkat, slack terdistribusi), trafo tiga belitan,
  saklar, dan ZIP. Masing-masing dibandingkan dengan hitungan pandapower langsung pada jaringan kecil,
  dan dengan native untuk keadaan akhir.
- Kompatibilitas: `.xlsx` contoh yang dibuat versi sekarang tetap terbuka. Satu tes mencatat perubahan
  angka hasil model contoh akibat R trafo tipikal.
- Tanpa pandapower: aliran daya native berjalan, PF16 muncul bila kontrol diminta, dan tes yang
  membutuhkan pandapower dilewati.

## 15. Tahapan

Setiap tahap dapat digabung dan dirilis sendiri:

1. **Data dan mesin utama**:
   - kV desimal dan frekuensi;
   - C saluran;
   - R trafo, pfe, dan i0;
   - tap tetap dan pergeseran fasa;
   - `p`, `vset`, `qmin`, dan `qmax` pembangkit, serta batas Q;
   - pandapower sebagai mesin utama per elemen;
   - cek silang native;
   - temuan baru;
   - tabel Pembangkit di halaman hasil dan ekspor.
2. **Impor dan validasi**: impor MATPOWER dan pandapower, penataan otomatis, tes IEEE 14/30/118, dan tes
   kinerja.
3. **Kontrol**: OLTC, shunt bertingkat terkendali, slack terdistribusi, dan beban ZIP.
4. **Topologi**: saklar dan trafo tiga belitan, termasuk simbol dan penggambarannya.

Tahap 2 bergantung pada tahap 1. Tahap 3 dan 4 bergantung pada tahap 1 dan dapat ditukar urutannya.

## 16. Diserahkan ke pembangun

- Nama kolom Excel dan label panel properti untuk data baru, mengikuti gaya yang ada.
- Bentuk persis tabel dan baris baru di halaman hasil, mengikuti pola `TableRowW` dan `Readout`.
- Algoritma penataan otomatis, asalkan hasil 118 bus terbaca dan penataan dapat di-undo.
- Tempat penyimpanan faktor pertumbuhan beban (`GROW`) sebagai data model, supaya model non-Indonesia
  tidak memakai tabel pertumbuhan Indonesia. Usulan saya: lembar Info atau lembar baru "Pertumbuhan".
  Kosong berarti tabel `GROW` yang ada.
- Penomoran temuan akhir (bagian 11).
- Pembagian modul baru, misalnya `engine/pp_pf.py` untuk penerjemah aliran daya, asalkan `pp_net.py`
  tetap dipakai bersama hubung singkat dan tak seimbang.

## 17. Keputusan yang saya ambil sendiri (perlu dicek pengguna)

- Kontrol otomatis tidak dibuat di native. Tanpa pandapower, kontrol tidak dijalankan dan dilaporkan
  (bagian 8.3).
- R trafo kosong diisi nilai tipikal 0,3 %, bukan nol. Angka hasil model lama berubah sedikit dan
  perubahannya dicatat.
- "Kapasitor" diganti nama menjadi "Shunt".
- `p` pembangkit yang kosong tetap ikut pembagian pro rata, sehingga tidak perlu dua mode terpisah.
- Antarmuka bahasa Inggris tidak masuk proyek ini.

## 18. Ketetapan tambahan (hasil tinjauan pembangun)

1. **Cabang magnetisasi trafo.**
   - pandapower dijalankan dengan `trafo_model="pi"`: admitansi magnetisasi dari `pfe` dan `i0` dibagi dua
     di kedua ujung.
   - `convert.py` dan `admittance.py` memakai rangkaian ekuivalen yang sama. Untuk itu `PFCase` mendapat
     larik shunt per cabang (g dan b sisi f/t), atau magnetisasi ditambahkan ke shunt bus.
   - Ujung `f` sebuah trafo selalu sisi tap, sehingga rasio tap NUSAGRID dan pandapower sama arah.
   - Ini masuk tahap 1, karena pascaproses menghitung aliran dengan admitansi NUSAGRID dan kedua model
     harus sama.
2. **Perubahan hasil model lama.**
   - Batas Q (aktif bawaan) dan R trafo tipikal 0,3 % adalah asumsi yang sengaja diganti.
   - Tidak ada mode lama. Angka tes model contoh dihitung ulang satu kali, dengan alasan tertulis di tes.
   - Daftar asumsi pada hasil menyebut kedua perubahan, sehingga pengguna melihat sebabnya.
3. **Validasi IEEE.**
   - Solusi yang tersimpan di berkas MATPOWER dihasilkan tanpa batas Q, jadi tes validasi menjalankan
     `enforce_q_limits=False` (dan kontrol lain mati).
   - Batas Q diuji di tes terpisah, dengan membandingkannya ke pandapower langsung.
4. **`p` pembangkit.**
   - Pembangkit yang belum COD atau sudah pensiun tidak dihitung, berapa pun `p`-nya.
   - `p` yang terisi bernilai tetap. Nilai ini tidak ikut faktor pertumbuhan dan tidak dibatasi faktor
     ketersediaan, tetapi muncul temuan bila `p` melebihi kapasitas.
   - Sisa beban pulau dibagi pro rata di antara pembangkit yang `p`-nya kosong. Ini sama dengan perilaku
     `opsi.dispatch` sekarang.
   - Bus slack menyerap rugi-rugi dan selisih.
5. **Beberapa pembangkit di satu bus.**
   - Bila `vset` berbeda, yang dipakai adalah `vset` pembangkit dengan kapasitas terbesar.
   - Muncul temuan (peringatan) yang menyebut pembangkit dengan `vset` berbeda.
   - Batas Q bus = jumlah batas Q pembangkit yang mengatur tegangan.
6. **Pemetaan impor MATPOWER.**
   - Cabang menjadi trafo bila TAP ≠ 0, SHIFT ≠ 0, atau tegangan dasar kedua ujung berbeda.
   - Nilai trafo:
     - `mva` = RATE_A bila terisi, selain itu baseMVA;
     - `vk` dan `vkr` dihitung dari r dan x per-unit, dikonversi ke basis `mva` itu;
     - `vkr` = r·100·`mva`/baseMVA, dan `vk` = |z|·100·`mva`/baseMVA.
   - Rating saluran = RATE_A, atau kosong bila nol.
   - Pembulatan tidak boleh mengubah impedansi, supaya kecocokan 1e-4 pu terjaga.
7. **kV desimal.** Pembangun memeriksa semua tempat yang memakai kV sebagai kunci, misalnya `KVS`,
   pustaka konduktor, warna tegangan di kanvas, dan cek enum `excel_io`. Tegangan di luar daftar
   mendapat warna dari kelas tegangan terdekat.
8. **Cek silang gagal.**
   - Yang dilaporkan tetap hasil mesin utama, disertai temuan PF15.
   - Toleransinya sama untuk semua ukuran jaringan.
   - Cek silang boleh dimatikan di opsi studi bila memperlambat jaringan besar. Saat mati, hal itu
     tercatat di metadata hasil.

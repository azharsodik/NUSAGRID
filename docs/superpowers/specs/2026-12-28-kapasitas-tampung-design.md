# Desain: Kapasitas tampung (proyek 5)

Status: disetujui pengguna ("ok lanjut, pakai rancangan kamu"), 2026-12-28. Rincian di bawah adalah keputusan perancang yang dibangun dari usulan itu.

## 1. Maksud dan alasan

Perencana jaringan di kampus dan industri perlu tahu **berapa MW PLTS (atau beban baru) yang masih bisa disambung di setiap bus tanpa melanggar batas**, dan **apa yang membatasinya**: tegangan, termal cabang/trafo, atau perubahan tegangan saat PLTS lepas. PowerFactory (Hosting Capacity Analysis), ETAP, dan OpenDSS/EPRI DRIVE menyediakan studi ini. NUSAGRID harus setara supaya pengguna mau pindah (roadmap global, proyek 5).

Bahan sudah tersedia:
- Aliran daya native cepat dengan Ybus tetap dan awal hangat, termasuk kendali OLTC/shunt, batas Q, dan mode Q (proyek 1 dan 4).
- Profil per jam tipikal atau milik model (proyek 4). Dari profil itu dipilih jam terberat, tanpa menghitung 8.760 jam untuk setiap calon kapasitas.
- Batas penilaian yang sudah ada (`Limits`: tegangan 0,95/1,05 dan 0,90/1,10 pu; pembebanan 80/100 %).
- Hubung singkat lengkap (proyek 3) untuk kriteria arus gangguan di tahap 2.

Usulan perancang yang disetujui: setiap bus terpilih atau semua bus dihitung kapasitas tampungnya untuk PLTS dan untuk beban baru. Batasnya dicari dengan bagi dua memakai aliran daya native, pada jam terberat dari profil. Hasilnya berupa tabel per bus dengan kriteria pembatas, warna di skema/peta, dan ekspor. Tombol "Periksa setahun" menjalankan deret waktu 8.760 jam untuk satu bus. Pengerjaan dibagi dua tahap.

## 2. Sasaran

### Tahap 1: mesin, halaman studi, tabel, ekspor

1. **Studi baru "Kapasitas tampung"** di tab Analisis (pemilih studi, kunci `hc`), mengikuti kerangka `StudyPage` seperti deret waktu.
2. **Dua jenis tambahan:**
   - **PLTS:** injeksi P di bus, faktor daya 1 (bawaan; opsi faktor daya induktif/kapasitif). Nilainya dalam MW puncak (MWp). Pada jam t, produksinya = kapasitas × profil PLTS tipikal (t).
   - **Beban:** beban daya konstan di bus, faktor daya 0,95 induktif (bawaan, bisa diubah). Pada jam t, bebannya = kapasitas × profil beban bawaan model (t).
3. **Pilihan bus:** semua bus, bus terpilih di kanvas/peta, atau bus pada tingkat tegangan tertentu (daftar pilihan kV yang ada di model). Bus yang tidak boleh dipakai dilewati dengan alasan: bus slack, bus pulau tak siap, atau bus tak berenergi. (Titik bintang trafo tiga belitan bukan bus model, jadi tidak pernah muncul.)
4. **Kondisi hitung** (§7.2):
   - **"Jam terberat dari profil" (bawaan):** jam kandidat dipilih dari profil tahun varian aktif.
   - **"Level tetap":** satu keadaan, beban × level yang diisi pengguna (bawaan PLTS 0,3; beban 1,0), PLTS yang ada pada kapasitas penuh × faktor ketersediaan. Ini untuk pengguna yang ingin cara klasik "beban minimum / beban puncak".
5. **Kriteria** (§7.3), masing-masing bisa dimatikan:
   - Tegangan di semua bus pulau dalam [v_min, v_max]. Bawaan diambil dari `Limits`: batas perhatian 0,95–1,05 pu.
   - Pembebanan cabang dan trafo ≤ `load_alarm` (100 %).
   - Perubahan tegangan saat PLTS tambahan lepas ≤ 3 % (hanya untuk PLTS; tap dan shunt ditahan).
   - Konvergensi: hitungan yang tidak konvergen dianggap melanggar.
6. **Pencarian** (§7.4): batas atas bawaan dihitung dari rating cabang yang tersambung ke bus. Resolusi 0,1 MW atau 1 % dari hasil, mana yang lebih besar. Ada penyaringan linear supaya semua bus cepat.
7. **Hasil:** tabel per bus berisi kapasitas tampung PLTS dan beban (MW), kriteria pembatas, elemen pembatas, dan jam pembatas, diurutkan dari yang terkecil. Ada juga ringkasan (jumlah bus dihitung, median, terkecil), temuan HCxx, dan asumsi (profil tipikal yang dipakai, kondisi, kriteria, opsi aliran daya).
8. **Hitungan di latar belakang** dengan progres (bus ke-n dari N) dan tombol batal, sama seperti deret waktu.
9. **Ekspor** Excel (lembar Ringkasan, Per bus, Asumsi) dan CSV per bus.

### Tahap 2: tampilan, hubung singkat, periksa setahun

1. **Warna di skema dan peta** lewat antarmuka overlay yang ada (`bus_status`, `Tag`). Ada legenda MW, dan pilihan tampilan PLTS atau beban.
2. **Kriteria hubung singkat (opsional):** kenaikan arus hubung singkat 3 fasa di bus akibat kontribusi inverter (faktor arus inverter dari proyek 3) tidak boleh membuat arus melebihi rating pemutus bus (bila ada) atau naik lebih dari X % (bawaan 10 %).
3. **"Periksa setahun"** untuk satu bus: deret waktu 8.760 jam dengan PLTS atau beban tambahan sebesar hasil (atau isian pengguna), memakai mesin proyek 4 termasuk pembatasan produksi. Hasilnya jumlah jam melanggar dan energi PLTS yang dibatasi (MWh, %).
4. **Tambahkan ke model:** satu klik membuat pembangkit PLTS atau beban baru di bus itu sebesar kapasitas hasil, sebagai suntingan biasa yang bisa di-undo.

## 3. Bukan sasaran proyek ini

- **Kapasitas tampung stokastik** (Monte Carlo lokasi/ukuran PLTS atap tersebar seperti EPRI DRIVE). Yang dihitung adalah satu tambahan terpusat per bus.
- **Kriteria kualitas daya** (harmonik, flicker) dan **proteksi** (blinding, sympathetic trip). Itu proyek 8 (koordinasi relay).
- **Kapasitas tampung tak seimbang per fasa.** Aliran daya tak seimbang ada, tetapi studi ini seimbang.
- **Stabilitas** (proyek 9) dan **OPF/biaya** (proyek 6).
- **Beberapa bus sekaligus** (tambahan serempak di banyak bus). Hasil per bus berlaku untuk satu bus saja, dan ini dicatat di asumsi.

## 4. Anti-sasaran (gagal walau secara teknis jalan)

- **Angka optimis diam-diam.** Contohnya jam terberat terlewat karena kandidat jam terlalu sedikit, atau penyaringan linear dipercaya tanpa diverifikasi aliran daya penuh. Setiap hasil akhir harus lolos aliran daya penuh di semua jam kandidat, dan pada nilai hasil + resolusi harus ada pelanggaran nyata (atau batas atas tercapai dan dilaporkan).
- **Bus yang sudah melanggar dasar dilaporkan 0 tanpa penjelasan.** Lihat aturan §7.3 (elemen yang sudah melanggar di kasus dasar dinilai "tidak memburuk").
- **Model diubah.** Studi tidak menyentuh model; sidik model sama sebelum dan sesudah.
- **Antarmuka macet** lebih dari ~200 ms selama hitungan.
- **Terlalu lambat untuk dipakai** (target §10).
- **Hasil tidak cocok dengan aliran daya biasa:** menambahkan PLTS sebesar hasil secara manual lalu menjalankan aliran daya pada jam/level pembatas harus memberi pelanggaran tepat di batas.

## 5. Batasan

- Python 3.13, PySide6 6.12, numpy/scipy, pandapower 3.5.6. Tidak ada dependensi baru.
- Tes tanpa internet dan tanpa registry. Kunci API tidak pernah masuk berkas, log, atau pesan.
- Panel kanan 380 px. Teks antarmuka bahasa Indonesia, angka `fmt.fm` (koma desimal).
- Tidak ada kolom model baru di tahap 1. Opsi studi disimpan seperti opsi studi lain (state UI), bukan di model.
- Kode temuan baru berawalan `HC`.
- Tes kinerja hanya saat listrik PLN (`NUSAGRID_PERF=1`).
- Aliran daya biasa dan deret waktu tidak boleh melambat atau berubah hasil (uji sidik yang ada tetap lolos tanpa diubah).

## 6. Pendekatan yang dipertimbangkan

| | Cara | Untung | Rugi |
|---|---|---|---|
| A | `pandapower` contoh hosting capacity (acak, `runpp` berulang) | Sedikit kode | Satu `runpp` 2.000 bus ratusan ms. Semua bus × kandidat jam × langkah bagi dua bisa berjam-jam. Acak, tidak sesuai anti-sasaran. |
| B | Bagi dua penuh: aliran daya native penuh di setiap langkah, setiap bus, setiap jam kandidat | Paling sederhana dan paling tepat | 2.000 bus × 2 jenis × ~6 jam × ~12 langkah ≈ 290 ribu hitungan. Pada ~5–10 ms itu 25–50 menit. |
| **C (dipilih)** | Penyaringan linear lalu verifikasi penuh. Per jam kandidat, Jacobian di titik dasar difaktorkan sekali. Kepekaan dV/dP dan aliran cabang terhadap injeksi di setiap bus memberi perkiraan kapasitas tampung per kriteria dan jam pembatas. Lalu beberapa langkah aliran daya native penuh (sekan/bagi dua berawal hangat) di sekitar perkiraan pada jam pembatas, dan verifikasi di semua jam kandidat pada nilai akhir. | Cepat untuk semua bus. Hasil akhir tetap dari aliran daya penuh, sehingga tepat. | Lebih banyak kode. Kepekaan linear bisa meleset jauh di dekat batas Q atau kendali diskrit; karena itu hanya dipakai sebagai titik awal, dan pencarian penuh menjamin hasil. |

## 7. Tahap 1 secara rinci

### 7.1 Mesin (`engine/hosting.py`, nama boleh diganti pembangun)

`run_hosting_capacity(net, year, options, progress=None, cancel=None) -> HostingResult`. Model tidak diubah.

- **Persiapan:** memakai rencana dan persiapan pulau deret waktu (`build_plan`, `_prepare`) agar jam t identik dengan deret waktu dan aliran daya native. Tambahan di bus b dimodelkan sebagai perubahan vektor `pg`/`pd`/`qd` pulau bus itu. Ybus tidak berubah.
- **Kendali:** OLTC/shunt dan batas Q mengikuti opsi aliran daya (sama seperti deret waktu). Mode Q pembangkit yang ada tetap berlaku. PLTS tambahan memakai faktor daya tetap (§2).
- **Pembatasan produksi deret waktu (curtailment)** tidak dipakai di tahap 1. Kapasitas tampung dihitung tanpa pembatasan, dan ini dicatat di asumsi.
- **Pulau:** tambahan hanya memengaruhi pulau busnya. Kriteria dinilai di pulau itu.

### 7.2 Jam kandidat

- **Mode profil:** dari 8.760 jam tahun varian aktif.
  - **PLTS:** jam dengan profil PLTS tipikal ≥ 0,5 × maksimumnya. Di antaranya dipilih K jam dengan beban bersih pulau terendah (beban − produksi berprofil yang ada), plus jam dengan produksi PLTS maksimum.
  - **Beban:** K jam dengan beban bersih tertinggi, plus jam beban puncak.
  - K bawaan 6. Pilihannya disimpan di metadata hasil.
  - Pemilihan per pulau: jam kandidat dihitung per pulau, bukan untuk seluruh jaringan.
- **Mode level tetap:** satu keadaan (§2.4).
- **Kasus dasar** dihitung per jam kandidat dengan aliran daya native (tanpa tambahan). Jam yang dasarnya tidak konvergen dikeluarkan, dengan temuan HC03. Bila semua jam pulau gagal, bus pulau itu tidak dihitung.

### 7.3 Kriteria dan aturan "sudah melanggar"

- **Tegangan:** setiap bus model di pulau itu dalam [v_min, v_max] (titik bintang internal tidak dinilai).
- **Termal:** pembebanan setiap cabang/trafo/belitan ≤ batas termal.
- **Perubahan tegangan saat lepas (PLTS):** |V(dengan PLTS) − V(tanpa PLTS)| / V(tanpa PLTS) ≤ 3 % di setiap bus pulau. Untuk kasus "tanpa PLTS", tap, tingkat shunt, dan status Q pembangkit ditahan pada keadaan "dengan PLTS".
- **Konvergensi:** gagal konvergen = melanggar dengan kriteria "tidak konvergen".
- **Sudah melanggar di dasar:** elemen yang sudah di luar batas pada kasus dasar jam itu tidak membuat kapasitas tampung 0. Elemen itu dinilai melanggar bila memburuk lebih dari 0,005 pu (tegangan) atau 1 poin persen (pembebanan) dibanding dasarnya. Bus/cabang seperti itu disebut di temuan HC02.

### 7.4 Pencarian

- **Batas atas bawaan:** 2 × jumlah rating termal (MVA) cabang/trafo yang tersambung ke bus. Bila tidak ada rating, dipakai 1.000 MW. Bisa diganti pengguna (isian MW maksimum).
- **Penyaringan linear:** per jam kandidat, faktorisasi Jacobian di titik dasar sekali. Kepekaan tegangan dan aliran cabang terhadap P (dan Q dengan faktor daya tambahan) di bus b → perkiraan P* per kriteria = jarak ke batas / kepekaan. Perkiraan terkecil di semua jam menentukan jam dan kriteria awal.
- **Pencarian penuh:** aliran daya native penuh berawal hangat di jam awal itu, mencari P terbesar tanpa pelanggaran. Sekan dari perkiraan, lalu bagi dua sampai resolusi. Kemudian verifikasi di semua jam kandidat pada nilai itu. Bila ada jam lain yang melanggar, pencarian diulang di jam itu dengan batas atas = nilai sekarang.
- **Resolusi:** max(0,1 MW, 1 % hasil).
- **Hasil 0:** bila tambahan sekecil resolusi pun melanggar.
- **Batas atas tercapai:** hasil "≥ batas atas", dengan temuan HC04.
- **Pembatalan:** diperiksa per bus dan di dalam pencarian. Bila dibatalkan, hasil None (seperti deret waktu).

### 7.5 Hasil (`HostingResult`)

- **Per bus (`HostingBus`):** id, nama, kV, pulau, kapasitas tampung PLTS dan beban (MW atau None bila tidak dihitung), status (`ok`, `batas_atas`, `nol`, `dilewati` dengan alasan), kriteria pembatas, elemen pembatas (id), jam pembatas (indeks jam dan label jam, atau "level tetap"), dan nilai pada pelanggaran pertama (pu atau %).
- **Ringkasan:** jumlah bus dihitung/dilewati, median, terkecil, dan terbesar per jenis.
- **Temuan, asumsi, metadata:** opsi, tahun, sidik model, mesin, waktu hitung. Hasil menjadi usang bila model, varian, atau opsi berubah (sama seperti studi lain).

### 7.6 Kode temuan baru

| Kode | Tingkat | Arti |
|---|---|---|
| HC01 | info | Profil tipikal dipakai untuk memilih jam kandidat |
| HC02 | caution | Elemen sudah melanggar di kasus dasar; dinilai "tidak memburuk" |
| HC03 | caution | Jam kandidat tidak konvergen di kasus dasar, dikeluarkan |
| HC04 | info | Kapasitas tampung mencapai batas atas pencarian |
| HC05 | info | Bus dilewati (slack, tak berenergi, pulau tak siap) |

### 7.7 Halaman studi

- Baris pilihan: jenis (PLTS / Beban / Keduanya), kondisi (Profil / Level tetap), pilihan bus (Semua / Terpilih / Tingkat kV).
- Isian lanjutan dapat dilipat: K jam, faktor daya, kriteria aktif, batas tegangan, batas perubahan tegangan, batas atas MW.
- Tabel per bus dengan pengurutan. Memilih baris menyorot bus di kanvas/peta.
- Temuan dan asumsi memakai komponen yang sudah ada. Ada tombol Ekspor.

## 8. Tahap 2 secara rinci

Sesuai §2 tahap 2. Rinciannya ditetapkan di rencana tahap 2 setelah tahap 1 selesai.

## 9. Tes dan validasi

- **Kebenaran pencarian:** pada model kecil (3–5 bus dan IEEE 14), hasil = P terbesar dari penyapuan aliran daya penuh dengan langkah halus (selisih ≤ resolusi). Itu dicek per kriteria: tegangan, termal, perubahan tegangan saat lepas.
- **Kesetaraan dengan aliran daya biasa:** pembangkit PLTS sebesar hasil ditambahkan ke salinan model. Pada mode level tetap dijalankan `run_power_flow(engine="native")` dengan level itu; pada mode profil dijalankan `run_time_series` satu jam (jam pembatas, pembatasan produksi mati). Tidak boleh ada pelanggaran. Dengan hasil + 2 × resolusi harus ada pelanggaran pada kriteria dan elemen yang sama.
- **Penyaringan linear tidak mengubah hasil:** dengan penyaringan dimatikan (bagi dua penuh), hasilnya sama dalam resolusi.
- **Sudah melanggar:** bus dengan tegangan dasar 1,06 pu tidak membuat kapasitas tampung 0 untuk bus lain. HC02 muncul.
- **Pulau ganda, ZIP, OLTC/shunt aktif, mode Q(V) di pembangkit yang ada.**
- **Dilewati:** slack, pulau tak siap, bus tak berenergi → HC05.
- **Pembatalan** di tengah bus → None tanpa menunggu bus selesai.
- **Model tidak berubah:** sidik sama sebelum dan sesudah.
- **Ekspor:** lembar dan kolom Excel/CSV, angka dengan koma desimal di teks.
- **Antarmuka:** hasil usang setelah edit, pilihan bus terpilih, dan progres.

## 10. Kinerja (diukur saat memakai listrik PLN)

- Model contoh, semua bus, kedua jenis: ≤ 5 s.
- `spread_2000`, semua bus, PLTS saja, mode profil K = 6: ≤ 5 menit. Satu bus ≤ 2 s.
- Antarmuka tetap menanggapi (≤ 200 ms) selama hitungan.
- Aliran daya biasa dan deret waktu tidak melambat lebih dari 5 %.

> **Amandemen (ketetapan pengendali R4-d, saat pembangunan):** target menjadi model contoh ≤ 5 s, satu bus pada `spread_2000` ≤ 3 s, dan ≤ 1,2 s per bus dengan 8 proses. Target awal "semua bus ≤ 5 menit" tidak dapat dicapai dengan metode yang ditetapkan spesifikasi ini (cek monoton, K = 6, verifikasi semua kandidat).

## 11. Diserahkan ke pembangun

- Nama modul dan kelas, tata letak halaman dalam 380 px.
- Cara faktorisasi Jacobian untuk kepekaan (memakai ulang `native.py` bila bisa).
- Rumus batas atas bila rating tidak ada, asalkan dilaporkan.
- Paralelisme (proses ganda) bila target §10 tidak tercapai tanpa itu; bila dipakai, hasil harus identik dengan jalur tunggal.

## 12. Ketetapan tambahan (hasil tinjauan pembangun; keputusan perancang)

1. **Penyeimbang daya tambahan.** Tambahan PLTS atau beban masuk ke neraca seperti pembangkit/beban berprofil: pembangkit pengatur (tanpa profil) dibagi pro rata ulang terhadap `beban − pembangkit tetap − tambahan`, sama seperti `hour_case` deret waktu. Alasannya, ini aturan yang sama dengan aliran daya dan deret waktu NUSAGRID, dan sama dengan hasil "Tambahkan ke model".
   - **Kasus lepas (perubahan tegangan):** sesaat setelah PLTS lepas, dispatch pembangkit lain, tap, tingkat shunt, dan status Q pembangkit ditahan; bus slack menanggung seluruh selisih.
2. **Kelayakan tidak monoton.** Kapasitas tampung = P terbesar sehingga **semua** nilai di [0, P] lolos (definisi klasik "pelanggaran pertama"), bukan P terbesar yang kebetulan lolos. Setelah bagi dua, mesin memeriksa 8 titik merata di (0, P). Bila ada yang melanggar, P diturunkan ke titik lolos terakhir sebelum pelanggaran itu dan bagi dua diulang di bawahnya. Kepekaan linear bertanda "menjauhi batas" berarti kriteria itu tidak membatasi menurut perkiraan (tetap diverifikasi penuh).
3. **Keadaan awal kendali.** Setiap evaluasi di jam t mulai dari keadaan kendali (tap, tingkat shunt) hasil kasus dasar jam t. Kasus dasar itu sendiri mulai dari posisi model. Dengan begitu hasil tidak bergantung pada urutan bus dan bisa diulang.
4. **Profil PLTS tambahan.** Sama dengan profil yang akan dipakai pembangkit PLTS baru tanpa isian `prof` (profil PLTS bawaan model, saat ini tipikal `GEN_DEFAULT["solar"]`). Hasilnya konsisten dengan "Tambahkan ke model". HC01 muncul bila profil itu tipikal.
5. **Mode level tetap.** Untuk PLTS dan beban, keadaannya terpisah (level 0,3 dan 1,0 bawaan). PLTS tambahan menghasilkan MWp penuh (faktor 1, tanpa faktor ketersediaan; konservatif). PLTS yang sudah ada memakai kapasitas × faktor ketersediaan seperti aliran daya biasa.
6. **BESS pada jam kandidat.** Tidak ada riwayat SOC. BESS strategi jadwal mengikuti nilai profil jadwalnya pada jam itu (dibatasi daya, tanpa SOC). BESS strategi pangkas dianggap diam (0 MW), karena itu konservatif. Semuanya dicatat di asumsi.
7. **Pemakaian ulang persiapan deret waktu.** `timeseries.py` boleh direfaktor (misalnya memisahkan `_prepare` dan `prof_col` dari `TimeSeriesResult`) asalkan perilakunya tetap. Semua uji deret waktu dan uji sidik yang ada harus lolos tanpa diubah.

## 13. Urutan pengerjaan

Tahap 1, lalu tahap 2. Masing-masing punya rencana sendiri, eksekusi SDD, dan PR terpisah.

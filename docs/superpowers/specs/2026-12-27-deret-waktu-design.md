# Desain: Deret waktu (proyek 4)

Status: rancangan, menunggu persetujuan pengguna. Tanggal 2026-12-27.

## 1. Maksud dan alasan

Aliran daya NUSAGRID sekarang menghitung satu keadaan: beban puncak dikali level dan faktor pertumbuhan tahun varian. Pembangkit dibagi pro rata terhadap kapasitas tersedia per jenis (Catatan-Desain §4). Itu cukup untuk memeriksa kondisi puncak. Pertanyaan perencanaan yang dijawab engineer kampus dan industri dengan PowerFactory (Quasi-Dynamic Simulation), ETAP, atau OpenDSS butuh deret waktu:

- **Berapa lama dan kapan batas dilanggar.** Misalnya tegangan rendah pada jam puncak malam, atau tegangan naik siang hari karena PLTS.
- **Rugi energi (MWh per tahun).** Ini bukan rugi daya sesaat.
- **Energi per pembangkit dan per jenis**, serta porsi energi terbarukan.
- **Dasar proyek 5 (kapasitas tampung).** Kapasitas tampung PLTS dan PLTB hanya bermakna bila beban dan produksi dihitung per jam.

Pengguna tidak punya data profil sungguhan ("tidak punya, pakai profil tipikal saja"). Karena itu aplikasi menyediakan **pustaka profil tipikal bawaan**, dan setiap pemakaiannya dilaporkan, sama seperti nilai tipikal lainnya. Impor profil dari Excel/CSV tetap disediakan untuk pengguna yang punya data.

Pengguna menyetujui usulan perancang: profil tipikal, periode hari/minggu/tahun dengan resolusi 1 jam, hitungan di latar belakang, ringkasan pelanggaran dan energi, grafik dan penggeser waktu, kendali OLTC/shunt di mesin native, lalu strategi BESS dan pembatasan daya. Semuanya dalam tiga tahap.

## 2. Sasaran

### Tahap 1: profil, mesin deret waktu, ringkasan

1. **Pustaka profil tipikal bawaan** (§7.1). Profil beban: rumah tangga, komersial, industri, campuran. Profil pembangkit: PLTS dan PLTB. Profil bawaan hanya bisa dibaca.
2. **Profil model.** Profil milik model diimpor dari lembar Excel "Profil" atau CSV. Bentuknya 24 jam per jenis hari, atau 8760 jam.
3. **Pemasangan profil.**
   - Kolom opsional baru `prof` pada Beban dan Pembangkit, diisi id profil.
   - Beban tanpa `prof` memakai profil beban bawaan model. Defaultnya "campuran tipikal".
   - Pembangkit PLTS dan PLTB tanpa `prof` memakai profil tipikal jenisnya.
   - Pembangkit lain tanpa `prof` tidak berprofil dan menjadi pembangkit pengatur yang dibagi pro rata.
   - Isian `prof` di panel properti berupa daftar pilihan.
4. **Mesin deret waktu native** (§7.3). Periode: satu hari (tanggal dipilih), satu minggu, atau satu tahun. Resolusi 1 jam, pada tahun varian yang aktif. Hitungan berjalan di latar belakang dengan progres dan tombol batal.
5. **Hasil ringkasan** (§7.4):
   - per bus: tegangan minimum dan maksimum beserta jamnya, dan jumlah jam di luar batas;
   - per cabang: pembebanan maksimum beserta jamnya, dan jumlah jam di atas batas;
   - energi beban, energi per pembangkit dan per jenis, rugi energi (MWh dan %), porsi energi terbarukan;
   - beban puncak dan jamnya, dan jumlah jam yang gagal dihitung.
6. **Kanvas dan peta** menampilkan kondisi terburuk per elemen (tegangan terjauh dari batas, pembebanan maksimum) lewat antarmuka overlay yang sudah ada.
7. **Ekspor Excel** hasil ringkasan, profil yang dipakai, dan asumsi.

### Tahap 2: grafik, penggeser waktu, kendali native

1. **Grafik** tegangan bus atau pembebanan cabang terhadap waktu untuk elemen terpilih, memakai QtCharts. Peta panas jam × hari untuk satu elemen bila periodenya setahun.
2. **Penggeser waktu.** Overlay kanvas dan peta menampilkan keadaan pada jam terpilih, dengan tombol putar.
3. **Kendali OLTC dan shunt bertingkat di mesin native**, berlaku juga untuk aliran daya biasa. Keadaan tap dan tingkat dibawa dari jam ke jam. Hasil mencatat jumlah operasi tap per trafo, karena itu ukuran keausan.
4. **Penampil profil.** Grafik kecil profil terpilih di panel properti.
5. **Ekspor deret penuh** (tegangan per bus dan pembebanan per cabang per jam) ke CSV.

### Tahap 3: BESS dan pembatasan daya

1. **BESS dengan keadaan muatan (SOC).** Kolom opsional kapasitas energi (MWh), efisiensi bolak-balik, dan batas SOC. Ada dua strategi:
   - mengikuti profil jadwal;
   - memangkas puncak / mengisi lembah terhadap beban pulau atau aliran pada satu cabang.
2. **Pembatasan daya PLTS/PLTB.** Berlaku saat pembangkitan berlebih (slack menyerap daya negatif melampaui batas) atau saat tegangan bus pembangkit melebihi batas. Hasil mencatat energi yang dibatasi (MWh).
3. **Faktor daya PLTS/PLTB tetap atau Q(V) sederhana**, opsional per pembangkit.

## 3. Bukan sasaran proyek ini

- **Stabilitas atau dinamika.** Deret waktu adalah rangkaian aliran daya statis (kuasi-statis), bukan simulasi domain waktu. Dinamika ada di proyek 9.
- **Unit commitment, dispatch ekonomis berbiaya, dan OPF** (proyek 6). Pembangkit pengatur tetap dibagi pro rata seperti aliran daya biasa.
- **Resolusi di bawah 1 jam** (15 menit) dan periode lebih dari satu tahun. Lintas tahun ditangani lewat varian tahun yang sudah ada.
- **Hari libur nasional dan kalender lokal.** Jenis hari hanya hari kerja (Senin–Jumat) dan akhir pekan.
- **Prakiraan cuaca dan profil acak (Monte Carlo).** Profil tipikal bersifat deterministik.
- **Deret waktu aliran daya tak seimbang dan hubung singkat per jam.**
- **Kapasitas tampung.** Itu proyek 5, yang memakai mesin ini.

## 4. Anti-sasaran (gagal walau secara teknis jalan)

- **Angka yang berubah diam-diam.** Aliran daya biasa pada model tanpa profil berubah hasilnya, atau sidik model dan berkas Excel berubah pada model yang tidak memakai profil.
- **Profil tipikal dipakai tanpa dilaporkan.** Setiap beban atau pembangkit yang memakai profil bawaan tercatat di asumsi hasil, seperti aturan nilai tipikal SC01.
- **Jam gagal yang disembunyikan.** Jam yang tidak konvergen tidak boleh diam-diam dilewati. Jam itu dihitung, dilaporkan, dan dikeluarkan dari statistik dengan catatan.
- **Antarmuka macet.** Jendela tidak menanggapi lebih dari ~200 ms selama hitungan berjalan.
- **Hitungan setahun yang terlalu lama untuk dipakai.** Lihat target di §10.
- **Satu jam deret waktu berbeda dari aliran daya biasa** dengan masukan yang sama.

## 5. Batasan

- Python 3.13, PySide6 6.12 (QtCharts tersedia), pandapower 3.5.6, numpy/scipy. Tidak ada dependensi baru. matplotlib tidak dipakai.
- Tes tanpa internet dan tanpa registry. Undo copy-on-write (`Document._work()`, `net.own`). `NUSAGRID_HISTORY_CHECK=1` di conftest.
- Panel kanan 380 px. Jendela minimum 1280×620. Teks antarmuka bahasa Indonesia, angka berformat Indonesia (`fm`).
- Kolom model baru bersifat opsional (`OPTIONAL_KEYS`). Model tanpa profil menghasilkan sidik model dan berkas Excel yang sama persis dengan sebelumnya. Lembar "Profil" hanya ditulis bila model punya profil.
- Antarmuka overlay sama dengan studi lain (`bus`, `site`, `branch`, `bus_status`, `branch_status`, `Tag`).
- Tes kinerja hanya dijalankan saat laptop memakai listrik PLN (`NUSAGRID_PERF=1`).

## 6. Pendekatan yang dipertimbangkan

| | Cara | Untung | Rugi |
|---|---|---|---|
| A | Modul `timeseries` pandapower (`run_timeseries` dengan ConstControl dan kontroler bawaan) | Kendali OLTC sudah ada | Satu `runpp` pada 2.000 bus butuh ratusan ms ditambah overhead per langkah. Setahun bisa berjam-jam. Kode pandapower jadi inti studi, padahal aplikasi bergerak ke mesin native. |
| B | Memanggil `run_power_flow` biasa sekali per jam | Paling sedikit kode baru | Sekitar 0,21 s per jam pada 2.000 bus (diukur 2026-12-27), jadi setahun ±30 menit. Rencana, pulau, dan matriks Y disusun ulang 8.760 kali. |
| **C (dipilih)** | Runner deret waktu native. Rencana (`build_plan`) dan Ybus disusun sekali per periode. Per jam hanya vektor beban dan pembangkit (`pd`, `qd`, `pg`, bagian ZIP) yang diganti, dan Newton dimulai dari tegangan jam sebelumnya. pandapower menjadi pembanding silang pada beberapa jam saja (puncak dan beban terendah). | Cepat. Satu jam identik dengan aliran daya native biasa. Kendali native (tahap 2) dipakai juga oleh aliran daya biasa. | Kendali OLTC/shunt harus dibuat di mesin native (tahap 2). Tahap 1 menahan tap dan tingkat pada nilai model, dan ini dilaporkan. Batas Q native ditambahkan di tahap 1 (§13). |

## 7. Tahap 1 secara rinci

### 7.1 Pustaka profil tipikal (`core/profiles.py`, nama boleh diganti pembangun)

- **Satuan.** Profil beban dalam per-unit beban puncak (0–1). Profil PLTS/PLTB dalam per-unit kapasitas terpasang (0–1).
- **Bentuk bawaan:** 24 nilai per jenis hari (hari kerja, akhir pekan) ditambah 12 faktor bulanan. Nilai jam ke-t dalam setahun = bentuk harian[jenis hari, jam] × faktor bulan. Hasilnya dinormalkan agar maksimum setahun = 1,0 untuk beban.
- **Isi pustaka bawaan:**
  - **"Campuran tipikal":** puncak malam ±19:00, lembah ±04:00 sekitar 0,55, faktor beban tahunan ±0,70.
  - **"Rumah tangga":** puncak malam tajam, siang rendah.
  - **"Komersial":** puncak siang 10:00–15:00, akhir pekan rendah.
  - **"Industri":** datar ±0,85–1,0, akhir pekan ±0,7.
  - **"PLTS tipikal":** lonceng 06:00–18:00 dengan puncak 12:00, faktor kapasitas tahunan ±0,17.
  - **"PLTB tipikal":** pola harian lemah dengan faktor bulanan musiman, faktor kapasitas ±0,30.
- **Data ilustrasi.** Semua angka pustaka adalah data ilustrasi tropis, diberi label demikian seperti `GROW`. Angkanya ditetapkan pembangun dan dicantumkan di Catatan-Desain beserta faktor beban dan faktor kapasitas yang dihasilkannya.
- **Kalender.** Tahun varian (mis. 2030) menentukan hari dalam minggu untuk tiap tanggal. Tahun kabisat tetap 8.760 jam; 29 Februari dilewati.
- **Id.** Profil bawaan memakai id tetap berawalan `tip-`, misalnya `tip-campuran` dan `tip-pv`. Id profil model tidak boleh berawalan `tip-`.

### 7.2 Profil model dan berkas

- **Struktur di model:** `Network.profiles` (opsional, None = tidak ada), berisi `{id: Profile}`. `Profile` punya `nm`, `kind` ("beban" | "pembangkit"), dan salah satu dari dua bentuk:
  - `day` (2×24 nilai) dan opsional `month` (12 nilai);
  - `hours` (8.760 nilai).
- **Default beban model:** `Network.load_prof` (opsional, None = `tip-campuran`).
- **Excel:**
  - Lembar "Profil" dengan kolom: ID, Nama, Jenis, Hari (kerja/libur), H00–H23. Ditambah baris "Bulan" dengan 12 faktor bulanan.
  - Lembar "Profil 8760" dengan satu kolom per id profil berjam-jam dan 8.760 baris.
  - Kolom "Profil" pada lembar Beban dan Pembangkit.
  - Semua hanya ditulis bila terisi.
- **CSV** mengikuti skema kolom yang sama, seperti lembar lain.
- **Validasi** saat dibaca: nilai negatif ditolak (kecuali BESS, di tahap 3), nilai di atas 1 dinormalkan dengan TS06 (§13 butir 4), jumlah nilai yang salah ditolak, dan id yang tidak dikenal pada `prof` memberi peringatan. Elemen dengan id yang tidak dikenal kembali ke profil bawaan dengan temuan TS02.
- **Undo:** semua perubahan profil dan `prof` lewat `Document._work()`.

### 7.3 Mesin (`engine/timeseries.py`)

- **Masukan:** model, tahun varian, opsi aliran daya (batas, toleransi, mesin hitung harus native), dan periode `(mulai, jumlah jam)`.
- **Persiapan sekali per periode:** `build_plan` pada level 1,0. Per pulau disusun indeks beban dan pembangkit dengan profilnya, dan Ybus disusun sekali.
- **Per jam t:**
  - Beban: P = P dasar × faktor pertumbuhan tahun × profil(t). Q mengikuti faktor daya, atau `q` dikali faktor yang sama. Bagian ZIP diskalakan dengan cara yang sama.
  - PLTS/PLTB berprofil: P = kapasitas × profil(t) sebagai injeksi tetap. Energi terbarukan diutamakan; faktor ketersediaan jenis tidak dipakai untuk pembangkit berprofil.
  - Pembangkit tanpa profil dibagi pro rata terhadap sisa beban, dengan aturan yang sama seperti `build_plan`. Bus slack menyerap rugi dan selisih.
  - Kolom P pembangkit (`p`, terjadwal) tetap menang atas profil, sama seperti aliran daya biasa.
- **Solver:** Newton native dimulai dari tegangan jam sebelumnya. Jam pertama memakai awal datar seperti aliran daya biasa.
  - Bila tidak konvergen, dicoba ulang dari awal datar. Bila tetap gagal, jam itu ditandai gagal (TS03) dan hitungan lanjut.
  - Batas Q pembangkit diberlakukan dengan pengalihan PV→PQ native yang baru (§13 butir 1).
- **Kendali:** tap OLTC dan tingkat shunt ditahan pada nilai model. Bila model punya kendali aktif, ada catatan asumsi (setara PF16).
- **Pembangkitan berlebih:** bila P slack negatif melampaui −(kapasitas slack), temuan TS04 mencatat jumlah jamnya. Pembatasan daya baru ada di tahap 3.
- **Cek silang:** bila opsi cek silang aktif, jam beban tertinggi dan terendah dihitung ulang dengan pandapower (`pp_pf.crosscheck`) pada pulau ≤ 300 bus. Selisihnya dilaporkan seperti aliran daya biasa.
- **Penyimpanan:**
  - tegangan bus (|V| pu) dan pembebanan cabang (%) per jam sebagai matriks float32 (jam × elemen);
  - P per pembangkit, P slack, dan rugi per pulau per jam sebagai float64;
  - pada 2.000 bus × 8.760 jam ±70 MB untuk tegangan. Pembangun boleh memakai memmap di folder sementara bila perlu.
- **Utas:** hitungan berjalan di utas latar (QThread atau `threading`) atas salinan model (`net.fork()` atau `clone()`). Progres dilaporkan per ±1 % dan bisa dibatalkan di antara jam. Hasil ditandai usang bila model berubah, sama seperti studi lain.

### 7.4 Hasil

- **Struktur:** `TimeSeriesResult` berisi metadata (sidik model, tahun, periode, mesin, waktu hitung, profil per elemen), matriks per jam, statistik per bus/cabang/pembangkit, temuan TS, dan asumsi.
- **Statistik:**
  - tegangan min/maks beserta jamnya, dan jam di bawah/atas batas (memakai `Limits` yang sama);
  - pembebanan maksimum beserta jamnya, dan jam di atas batas;
  - energi (MWh = jumlah P per jam × 1 h): beban, per pembangkit, per jenis, slack, dan rugi.
- **Jam gagal** dikeluarkan dari statistik dan energi. Jumlahnya ditampilkan dengan menonjol.
- **Halaman studi "Deret waktu"** (chip baru di `STUDIES`):
  - pilihan periode (Hari/Minggu/Tahun) dan tanggal mulai;
  - tombol Hitung/Batal dan progres;
  - kartu ringkasan: energi, rugi, porsi terbarukan, puncak, jam gagal;
  - tabel bus dan cabang terburuk (jam pelanggaran terbanyak);
  - temuan dan asumsi.
- **Overlay kanvas/peta:** kondisi terburuk per elemen.
- **Ekspor Excel:** lembar Ringkasan, Bus, Cabang, Energi pembangkit, Profil dipakai, Temuan, dan Asumsi.

### 7.5 Kode temuan baru

| Kode | Tingkat | Arti |
|---|---|---|
| TS01 | info | Profil tipikal bawaan dipakai, dengan daftar elemen (asumsi). |
| TS02 | peringatan | Id profil tidak dikenal atau jenis tidak cocok (profil pembangkit pada beban); profil bawaan dipakai. |
| TS03 | perhatian | Jam tidak konvergen; jam itu dikeluarkan dari statistik. |
| TS04 | perhatian | Pembangkitan berlebih: slack menyerap daya negatif melampaui kapasitasnya. |
| TS05 | info | Kendali tap/shunt ditahan pada nilai model (tahap 1). |
| TS06 | peringatan | Profil impor bernilai di atas 1 dinormalkan; faktor pembaginya disebut (§13 butir 4). |

Pembangun boleh menambah kode, dengan alasan yang dicatat.

## 8. Tahap 2 secara rinci

- **Grafik QtCharts** di halaman studi untuk elemen terpilih (klik di kanvas atau tabel). Garis batas ditampilkan. Untuk setahun, data diringkas agar tetap lancar (min/maks per piksel).
- **Peta panas** 24 jam × 365 hari untuk satu elemen.
- **Penggeser waktu** di halaman studi mengganti overlay ke jam terpilih dalam ≤ 100 ms pada 2.000 bus. Tombol putar menjalankan beberapa jam per detik.
- **Kendali native:**
  - OLTC: pita tegangan bus kendali, langkah tap per iterasi luar, batas tap;
  - shunt bertingkat: pita tegangan.
  - Aturannya setara kontroler pandapower yang dipakai sekarang (Catatan-Desain §12), lalu dicek silang terhadap pandapower pada kasus kontrol yang ada.
  - Aliran daya native biasa ikut memakai kendali ini, jadi PF16 untuk OLTC/shunt hilang.
  - Di deret waktu, keadaan tap dan tingkat dibawa antarjam. Jumlah operasi tap dan shunt per elemen dicatat.
- **Penampil profil** di panel properti Beban dan Pembangkit (grafik 24 jam untuk hari kerja dan akhir pekan).
- **Ekspor CSV deret penuh.**

## 9. Tahap 3 secara rinci

- **Kolom BESS opsional:** `e_mwh` (kapasitas energi), `eff` (efisiensi bolak-balik, bawaan 0,90), `soc_min`/`soc_max` (bawaan 0,1/0,9), `soc0` (bawaan 0,5).
- **Strategi per BESS:**
  - "Jadwal": profil bernilai −1..1, dengan + berarti buang;
  - "Pangkas puncak": target P pulau atau aliran pada cabang tertentu.
  - SOC dibatasi; daya dipotong bila SOC mencapai batas. Hasil mencatat SOC per jam.
- **Pembatasan daya PLTS/PLTB** saat pembangkitan berlebih (TS04 berubah menjadi pembatasan) atau saat tegangan bus pembangkit > Vmaks. Energi yang dibatasi dilaporkan per pembangkit.
- **Mode Q per PLTS/PLTB:** faktor daya tetap, atau Q(V) dengan kurva dua titik.

## 10. Kinerja (diukur saat memakai listrik PLN)

- Model contoh, 24 jam: ≤ 1 s.
- `spread_2000`, 8.760 jam, tahap 1 tanpa kendali: ≤ 180 s. Satu aliran daya native penuh sekarang 0,21 s; dengan Ybus tetap dan awal hangat targetnya ≤ 20 ms per jam.
- Antarmuka tetap menanggapi (≤ 200 ms) selama hitungan berjalan.
- Penggeser waktu ≤ 100 ms per perubahan jam pada 2.000 bus (tahap 2).
- Aliran daya biasa tidak boleh melambat lebih dari 5 % karena perubahan apa pun di proyek ini.

## 11. Tes dan validasi

- **Kesetaraan satu jam:** jam t pada deret waktu sama dengan `run_power_flow(engine="native")` dengan level dan dispatch yang setara (toleransi 1e-8 pu), termasuk pulau ganda dan ZIP.
- **Awal hangat tidak mengubah hasil:** menghitung jam t sendiri dari awal datar memberi hasil yang sama (1e-6 pu).
- **Profil:**
  - jumlah nilai, normalisasi, kalender (hari dalam minggu tahun varian, kabisat), dan nilai faktor beban/kapasitas pustaka;
  - pemetaan default (beban → campuran, PLTS → tip-pv, PLTB → tip-angin, jenis lain tanpa profil).
- **Energi:** energi pembangkit = energi beban + rugi (per jam dan total, toleransi 1e-6 relatif).
- **Berkas:** Excel dan CSV pulang-pergi untuk profil 24 jam dan 8.760 jam. Sidik model dan berkas tidak berubah pada model tanpa profil.
- **Jam gagal:** model yang sengaja tidak konvergen pada jam puncak menghasilkan TS03 dan statistik tanpa jam itu.
- **Antarmuka:** batal di tengah, hasil usang setelah edit, dan undo pemasangan profil.
- **Kinerja** (`NUSAGRID_PERF=1`, slow): target §10.
- **Tahap 2:** kendali native sama dengan pandapower pada kasus kontrol yang sudah ada (tap akhir sama, tegangan 1e-6 pu).

## 12. Diserahkan ke pembangun

- Angka persis bentuk profil tipikal, asalkan faktor beban/kapasitas mendekati §7.1 dan tercatat di Catatan-Desain.
- Nama modul, kelas, dan tata letak halaman studi dalam batas 380 px.
- Penyimpanan matriks (memori atau memmap).
- Cara utas latar berkomunikasi dengan antarmuka (sinyal Qt).
- Kode temuan tambahan.

## 13. Ketetapan tambahan (hasil tinjauan pembangun; keputusan perancang, perlu dicek pengguna)

1. **Batas Q pembangkit di mesin native (tahap 1).** Mesin native sekarang tidak memberlakukan batas Q; PF16 menyebutnya. Tanpa batas Q, jam pelanggaran tegangan bisa terlalu optimis. Karena itu tahap 1 menambah pengalihan PV→PQ (dan kembali PQ→PV bila tegangan kembali ke sisi setpoint) di Newton native, setara `enforce_q_limits` pandapower. Aturan ini berlaku juga untuk aliran daya native biasa saat opsi `enforce_q_limits` aktif.
   - Hasil native berubah hanya bila ada pembangkit yang menyentuh batas Q. Itu perbaikan menuju pandapower, bukan perubahan diam-diam: PF16 tidak lagi menyebut batas Q, dan asumsi hasil mencatat bus yang dialihkan.
   - Kesetaraan satu jam (§11) tetap berlaku karena kedua jalur memakai aturan yang sama.
   - Tes: hasil native sama dengan pandapower (tegangan 1e-6 pu, Q pembangkit 1e-4 Mvar) pada kasus batas Q yang ada.
   - Slack terdistribusi, OLTC, dan shunt tetap di tahap 2.
2. **PLTS/PLTB berprofil di bus slack.** Profilnya tetap dihormati: P-nya = kapasitas × profil(t). Pembangkit tanpa profil di bus slack berbagi sisanya pro rata. Bila tidak ada, sisanya dicatat sebagai energi "slack/selisih", bukan energi PLTS/PLTB.
   - Kapasitas slack untuk TS04 = kapasitas tersedia pembangkit tanpa profil di bus slack. Bila nol, TS04 muncul setiap kali P slack sisa negatif.
3. **Opsi aliran daya di deret waktu.** Yang dipakai: batas, toleransi, iterasi maksimum, setpoint tegangan, faktor ketersediaan (hanya untuk pembangkit tanpa profil), batas Q, dan cek silang.
   - `level` diganti oleh profil.
   - `dispatch` pengguna (isian MW "bagaimana jika") tidak dipakai, karena berlaku untuk satu keadaan. Asumsi hasil mencatat bila dispatch aktif tetapi diabaikan.
   - Kolom `p` di model tetap menang atas profil (sudah di §7.3).
4. **Profil impor bernilai di atas 1.**
   - **Profil beban dan PLTS/PLTB:** bila nilai maksimumnya > 1, profil dinormalkan menjadi maksimum = 1, dengan temuan TS06 (peringatan) yang menyebut faktor pembaginya. Alasannya, data sungguhan biasanya ditempel dalam MW; beban di atas puncak dimodelkan lewat kolom MW atau faktor pertumbuhan.
   - **Profil jadwal BESS (tahap 3):** dibatasi ke −1..1 dengan peringatan yang sama.
   - **Nilai negatif:** tetap ditolak, kecuali profil BESS.
5. **Target pangkas puncak BESS (tahap 3).** Pengguna mengisi target MW per BESS (`ps_target`) dan opsional id cabang (`ps_branch`), plus level isi lembah (`vf_target`, opsional). Algoritmanya kausal, jam demi jam, tanpa melihat ke depan. Rincian kolom ditetapkan di rencana tahap 3.

## 14. Urutan pengerjaan

Tahap 1 → tahap 2 → tahap 3, masing-masing dengan rencana sendiri, eksekusi SDD, dan PR terpisah. Tahap 2 boleh dimulai dari kendali native bila itu lebih aman bagi rencananya.

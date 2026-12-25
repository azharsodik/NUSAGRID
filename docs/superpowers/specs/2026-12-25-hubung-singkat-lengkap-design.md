# Desain: Hubung singkat lengkap (proyek 3)

Status: rancangan, menunggu persetujuan pengguna. Tanggal 2026-12-25.

## 1. Maksud dan alasan

NUSAGRID sudah punya hubung singkat IEC 60909 lewat pandapower. Fitur itu menghitung Ik" 3 fasa, 2 fasa, dan 1 fasa ke tanah per bus, ip, Ith, kasus maks/min, dan memeriksa kapasitas pemutus (Catatan-Desain §4.8, §4.10). Itu cukup untuk memeriksa kasar rating bus. Itu belum cukup untuk dua pekerjaan yang dilakukan engineer kampus dan industri dengan ETAP atau PowerFactory:

- **Proteksi:** arus yang dilihat tiap relay (arus fasa dan 3I0 di setiap ujung cabang), gangguan di sepanjang saluran, gangguan berimpedansi, gangguan 2 fasa ke tanah, dan tegangan sisa saat gangguan. Ini juga fondasi proyek 8 (koordinasi relay).
- **Rating peralatan:** arus pemutusan Ib dan komponen DC (IEC), serta tugas pemutus ANSI/IEEE C37 (momentary dan interrupting). Pengguna di Amerika dan banyak industri memakai ANSI.

Di samping itu, pembangkit inverter kini dimodelkan kasar (sumber arus 1,2 x arus pengenal untuk semua). Grid code baru (IEEE 2800, VDE-AR-N 4120, IEC 60909-0:2016) meminta model yang lebih teliti.

Roadmap global (proyek 3: "ANSI/IEEE, kontribusi inverter, arus cabang") sudah disepakati. Pengguna menyerahkan urutan dan cara kepada perancang ("lanjutkan yang menurut kamu terbaik"), dengan usulan: proteksi dulu, lalu mesin sendiri dengan ANSI dan Ib, lalu inverter.

## 2. Sasaran

### Tahap 1: gangguan satu titik untuk proteksi

1. Pengguna memilih **satu titik gangguan**: sebuah bus, atau sebuah saluran pada posisi 0–100 % dari ujung `a`.
2. **Jenis gangguan:** 3 fasa, 2 fasa, 2 fasa ke tanah, dan 1 fasa ke tanah.
3. **Impedansi gangguan** Rf + jXf (ohm). Untuk 2 fasa ke tanah, impedansinya adalah impedansi ke tanah.
4. **Kasus** maksimum atau minimum IEC 60909, dengan faktor c dan faktor koreksi impedansi yang sama dengan hitungan semua bus.
5. **Hasil:**
   - arus gangguan per fasa (A, B, C) dan per urutan (0, 1, 2), besar dan sudut;
   - per ujung cabang (saluran, trafo, belitan trafo 3 belitan): arus fasa A/B/C, 3I0, dan arah menuju atau menjauhi gangguan;
   - kontribusi per sumber (pembangkit, jaringan luar);
   - tegangan fasa sisa di setiap bus saat gangguan.
6. **Kanvas dan peta:** penanda titik gangguan, dan panah arus di setiap cabang berlabel kA. Untuk 3F dan 2F labelnya arus fasa terbesar; untuk gangguan ke tanah labelnya 3I0, dan arus fasa ada di tooltip.
7. **Tabel di tab Analisis** dan **ekspor Excel**: arus gangguan, cabang, sumber, dan tegangan bus.
8. **Trafo 3 belitan ikut dihitung**, baik pada gangguan satu titik maupun pada hitungan semua bus. SC06 dihapus untuk trafo 3 belitan yang datanya lengkap.

### Tahap 2: mesin hubung singkat sendiri, Ib, dan ANSI

1. Mesin native urutan 0/1/2 (dibangun di tahap 1) juga menghitung semua bus untuk IEC 60909. pandapower menjadi pembanding silang, seperti pada aliran daya.
2. IEC 60909 dilengkapi:
   - arus pemutusan simetris Ib (faktor μ dan q, waktu buka minimum per pemutus atau bawaan studi);
   - komponen DC idc dan arus pemutusan asimetris;
   - perhitungannya mengikuti IEC 60909-0:2016.
3. **ANSI/IEEE C37.010 (pemutus > 1 kV) dan C37.13 (pemutus ≤ 1 kV):**
   - jaringan reaktansi dan resistansi terpisah untuk X/R;
   - tugas first-cycle (momentary) dan interrupting, dengan faktor pengali dari X/R serta kontribusi lokal dan jauh (NACD);
   - waktu pisah kontak 2/3/5/8 siklus.
4. **Pemeriksaan tugas pemutus:** kolom opsional rating pemutus baru (momentary/peak kA, waktu buka) di samping `ib` yang sudah ada. Halaman Hubung singkat mendapat pilihan **Standar: IEC | ANSI**.

### Tahap 3: inverter dan isian data

1. **Per pembangkit inverter:**
   - faktor k (batas arus gangguan / arus pengenal);
   - mode kontribusi:
     - **"IEC 60909 sumber arus"**: perilaku sekarang, urutan positif saja;
     - **"Arus reaktif sesuai grid code"**: Iq = K·ΔV dibatasi k, dengan K bawaan 2; urutan negatif opsional dengan faktor k2, mengikuti IEEE 2800 dan VDE-AR-N 4120.
   - Karena arus bergantung tegangan, mode grid code dihitung iteratif di mesin native.
2. **Panel properti dapat mengisi data hubung singkat** tanpa Excel:
   - X"d, daya pengenal, Sk" jaringan luar, k, dan mode inverter;
   - R0/X0 saluran, vector group, Vk0, dan Vkr0 trafo.

## 3. Bukan sasaran proyek ini

- Busur api (arc flash, IEEE 1584), hubung singkat DC, IEC 61363 (kapal), atau simulasi transien domain waktu.
- Elemen motor induksi atau sinkron. Model tidak punya elemen motor; beban tetap statis dan diabaikan, sesuai IEC 60909. Ketiadaan kontribusi motor dicatat sebagai asumsi pada hasil ANSI.
- Koordinasi relay dan kurva TCC (proyek 8). Tahap 1 hanya menyediakan arus yang nanti dipakai relay.
- Gangguan seri (konduktor putus) dan gangguan simultan di dua titik.
- Mencocokkan angka ETAP atau PowerFactory sampai digit terakhir. Yang dijanjikan adalah kesesuaian dengan standar dan dengan pandapower, dalam toleransi yang dinyatakan (§11).

## 4. Anti-sasaran (gagal walau secara teknis jalan)

- **Angka yang berubah diam-diam.** Hasil hitungan semua bus IEC pada model yang tidak memakai fitur baru berbeda dari sebelumnya tanpa penjelasan. Termasuk sidik model yang berubah pada model tanpa kolom baru.
- **Angka tanpa dasar.** Nilai tipikal dipakai tanpa dilaporkan (aturan SC01 berlaku juga untuk data baru), atau Ib/ANSI dihitung dengan asumsi yang tidak tercantum di asumsi hasil.
- **Selisih dengan pandapower yang tidak dilaporkan.** Bila mesin native dan pandapower berbeda melebihi toleransi, hasil tetap tampil tetapi diberi temuan, tidak disembunyikan.
- **Antarmuka macet.** Gangguan satu titik pada model 2.000 bus membuat jendela tidak menanggapi lebih dari ~1 detik.
- **Arah panah yang menyesatkan.** Panah arus harus menunjuk ke arah aliran arus gangguan menuju titik gangguan.

## 5. Batasan

- Python 3.13, PySide6 6.12, pandapower 3.5.6. Tidak ada dependensi baru. numpy/scipy sudah tersedia lewat pandapower.
- Tes tanpa internet dan tanpa registry. Undo copy-on-write (`Document._work()`, `net.own`).
- Panel kanan 380 px. Jendela minimum 1280×620.
- Teks antarmuka bahasa Indonesia, mengikuti aplikasi sekarang.
- Kolom model baru bersifat opsional. Model tanpa kolom baru menghasilkan sidik model dan berkas Excel yang sama persis dengan sebelumnya. Pola ini sudah dipakai pada saklar dan trafo 3 belitan (Catatan §14).
- Gangguan di tengah saluran tidak mengubah model. Saluran dipecah hanya di salinan hitung.
- Antarmuka hasil sama dengan overlay yang ada (`bus`, `site`, `branch`, `bus_status`, `branch_status`, `Tag`), supaya skematik dan peta tidak perlu tahu studi mana yang digambar.

## 6. Pendekatan yang dipertimbangkan

| | Cara | Untung | Rugi |
|---|---|---|---|
| A | pandapower saja: `calc_sc(bus=…, branch_results=True, r_fault_ohm…)` | cepat dibuat | Tidak ada gangguan 2 fasa ke tanah. Arus cabang gangguan 1 fasa hanya urutan positif, tanpa arus fasa dan tanpa 3I0, padahal relay tanah memerlukannya. Tidak ada ANSI. Gangguan di tengah saluran harus diakali. |
| B | Mesin native sekaligus untuk semua, pandapower dibuang | satu mesin | Merombak hitungan semua bus yang sudah teruji sebelum mesin baru terbukti. Risiko angka berubah. |
| **C (dipilih)** | Mesin native urutan 0/1/2 untuk gangguan satu titik di tahap 1, dengan koreksi IEC 60909 yang sama dan pandapower sebagai pembanding Ik" bus. Hitungan semua bus tetap pandapower di tahap 1. Di tahap 2 mesin native juga menghitung semua bus, ANSI, dan Ib, dan pandapower menjadi pembanding. | Memenuhi kebutuhan proteksi sepenuhnya (fasa, 3I0, LLG). Mesin yang sama dipakai ulang untuk ANSI. Hitungan lama tidak terganggu sampai mesin native terbukti. | Ada dua mesin yang harus dijaga sama. Diatasi dengan cek silang otomatis. |

Catatan untuk pengguna: dalam usulan awal tahap 1 disebut "masih bisa memakai pandapower". Setelah diperiksa, pandapower tidak memberi arus fasa dan 3I0 di cabang untuk gangguan tanah, dan tidak punya gangguan 2 fasa ke tanah. Karena itu tahap 1 memakai mesin native untuk gangguan satu titik. Pendekatan ini sama dengan aliran daya tak seimbang, yang juga memakai mesin native dengan pandapower sebagai pembanding.

## 7. Tahap 1 secara rinci

### 7.1 Mesin gangguan satu titik (`engine/fault_native.py`, nama boleh diganti pembangun)

- **Jaringan urutan 0, 1, 2:** dari model hasil `core.topology.reduce` (saklar dan trafo 3 belitan sudah direduksi), dengan aturan elemen yang sama seperti `pp_net` untuk hubung singkat:
  - saluran R/X/R0/X0, tanpa kapasitansi (IEC 60909);
  - trafo dengan vector group (jalur urutan nol menurut YN/Y/D) dan faktor koreksi KT;
  - power station unit tersembunyi untuk mesin sinkron, dengan KS/KG seperti di pandapower;
  - jaringan luar dengan Sk", R/X, X0/X;
  - inverter sebagai sumber arus k x In, urutan positif saja (perilaku tahap 3 belum).
- **Nilai tipikal:** pakai `Typicals` dan `TypicalLog` yang ada. Setiap pemakaian dilaporkan SC01.
- **Metode:** sumber tegangan ekuivalen c·Un/√3 di titik gangguan. Kolom Zbus untuk titik gangguan didapat dengan menyelesaikan Y·z = e_k (sparse LU) di tiap jaringan urutan. Arus gangguan urutan dihitung dari rumus Fortescue tiap jenis gangguan dengan Zf. Tegangan perubahan di semua bus dihitung dari kolom Zbus, lalu arus cabang dari selisih tegangan dan admitansi cabang. Inverter (sumber arus) ditambahkan secara superposisi, seperti IEC 60909-0:2016 §4.
- **Gangguan di saluran pada posisi p:** salinan hitung memecah saluran menjadi dua bagian (p dan 1−p) dengan bus bantu. p = 0 atau 1 sama dengan gangguan di bus ujung. Hasil cabang dilaporkan untuk saluran asli, di kedua ujungnya.
- **Kasus min:** faktor c min dan Sk" min jaringan luar, sama dengan hitungan semua bus.
- **Cek silang:** untuk gangguan di bus dengan Zf = 0 dan jenis 3F/2F/1F, Ik" native dibandingkan dengan pandapower `calc_sc(bus=…)` pada pulau yang sama.
  - Selisih > 1 % memberi temuan **SC07** (caution), dengan kedua angka.
  - Bila pandapower tidak tersedia, cek silang dilewati dan hal itu dicatat di asumsi. Mesin native tidak memerlukan pandapower.
- Pulau tanpa sumber, data wajib kosong, atau titik gangguan di bus yang tidak beroperasi memberi status hasil dan temuan yang jelas (SC02, PF01 dan sejenisnya). Mesin tidak boleh jatuh.

### 7.2 Hasil

- Struktur hasil (`FaultResult`) memuat:
  - titik (bus atau saluran + p), jenis, Zf, kasus, dan varian;
  - arus gangguan fasa dan urutan (kompleks, kA);
  - per cabang dan per ujung: arus fasa A/B/C, 3I0 (kompleks), dan arah;
  - per sumber: kontribusi arus fasa dan urutan;
  - per bus: tegangan fasa (pu dan kV);
  - temuan dan metadata (mesin, metode, kasus, faktor c, sidik model, asumsi, validasi). Pola metadata sama dengan `_meta` sekarang.
- **Arah:** positif bila arus mengalir dari ujung cabang ke arah gangguan. Panah di kanvas mengikuti arah itu.
- Status keusangan dihitung dengan aturan yang sama dengan `sc_status()`: varian, pilihan (titik, jenis, Zf, kasus), dan `model_hash`.

### 7.3 Antarmuka

- **Halaman Hubung singkat** mendapat pilihan mode di bawah pemilih studi: **"Semua bus" | "Satu titik"**. "Semua bus" sama dengan sekarang.
- **"Satu titik" menampilkan:**
  - titik gangguan terpilih, dengan nama bus atau saluran;
  - jenis gangguan (4 kapsul);
  - posisi % (hanya untuk saluran);
  - Rf dan Xf (ohm);
  - kasus maks/min.
- **Memilih titik:** pilih bus atau saluran di skematik, peta, atau tabel, lalu tekan "Jadikan titik gangguan" di halaman itu. Tombol yang sama juga ada di panel properti bus dan saluran. Titik tetap tersimpan selama sesi dan tidak masuk berkas model. Bila elemennya dihapus, titik dikosongkan.
- **Kanvas dan peta:**
  - penanda titik gangguan (simbol petir) di bus atau di posisi p pada saluran (mengikuti rute di peta);
  - panah dan label kA di setiap cabang yang dialiri arus ≥ 1 % arus gangguan, agar diagram tidak ramai;
  - label bus menunjukkan tegangan sisa terendah;
  - tooltip cabang menunjukkan arus A/B/C dan 3I0.
- **Tabel di tab Analisis**, memakai komponen tabel yang ada, maksimum 80 baris digambar, diurutkan dari arus terbesar:
  - ringkasan arus gangguan;
  - "Cabang" (nama, ujung, I fasa terbesar, 3I0);
  - "Sumber";
  - "Tegangan bus".
- **Ekspor:** baris "Hasil studi lain (.xlsx)" yang ada mengikuti mode. Untuk satu titik, ditulis lembar Ringkasan, Cabang, Sumber, Tegangan, Temuan, dan Dasar perhitungan. Tidak ada baris popover baru.

### 7.4 Trafo 3 belitan pada hitungan semua bus

- `reduce` sudah mengubah trafo 3 belitan menjadi tiga trafo 2 belitan dengan bus bintang. Hubung singkat perlu jalur urutan nol tiap belitan menurut vector group trafo 3 belitan (`Trafo3.vg`, contoh YNyn0d5). Belitan delta memutus urutan nol ke sisi luar dan menutupnya ke bintang.
- Pada hitungan semua bus (pandapower), belitan hasil reduksi diberi vector group dan Vk0 per belitan supaya pandapower menghitungnya. Bila itu tidak bisa dibuat setara, pulau tersebut dihitung oleh mesin native, dan hal itu dicatat di asumsi.
- SC06 hanya tersisa untuk data trafo 3 belitan yang tidak lengkap.

### 7.5 Kode temuan baru

| Kode | Tingkat | Arti |
|---|---|---|
| SC07 | caution | Ik" native dan pandapower berselisih > 1 % di titik gangguan |
| SC08 | alarm | Titik gangguan tidak dapat dihitung (bus atau saluran tidak beroperasi pada varian ini, atau pulau tanpa sumber) |
| SC09 | info | Arus gangguan sangat kecil (< 0,1 kA), biasanya karena pentanahan terbuka atau Zf besar; periksa vector group dan pentanahan |

Pembangun boleh menyesuaikan teks; kode dan tingkat tetap.

## 8. Tahap 2 secara rinci

- **Hitungan semua bus** memakai mesin native. Untuk tiap bus, faktorisasi sekali per jaringan urutan, lalu ambil diagonal Zbus (solve per kolom atau invers selektif).
  - pandapower dijalankan sebagai pembanding bila tersedia. Selisih > 1 % memberi SC07 per bus, dirangkum bila banyak.
  - Hasil "Semua bus" yang sudah ada harus sama dengan sebelumnya dalam 0,5 % pada model contoh dan kasus validasi. Bila ada perbedaan yang memang benar (misalnya perbaikan), perbedaan itu dicatat di Catatan-Desain.
- **IEC tambahan:**
  - Ib = μ·q·Ik" untuk mesin dekat, dengan tmin per pemutus atau bawaan studi 0,1 s;
  - idc = √2·Ik"·e^(−2πf·tmin·R/X) dengan R/X metode C;
  - Ib asimetris = √(Ib² + idc²).
  - Rumus dan pilihan metode dicantumkan di asumsi.
- **ANSI:**
  - jaringan X dan jaringan R terpisah untuk X/R di titik gangguan;
  - first-cycle: E/X dengan reaktansi subtransien, dan arus puncak/asimetris dengan faktor dari X/R;
  - interrupting: faktor pengali menurut kurva C37.010 untuk kontribusi lokal atau jauh. Rasio NACD dihitung dari kontribusi sumber, sudah tersedia dari mesin satu titik;
  - pemutus ≤ 1 kV menurut C37.13 dengan faktor koreksi X/R uji;
  - tabel faktor pengali disimpan sebagai data yang dikutip dari standar, dengan acuan.
  - Data mesin yang diperlukan ANSI (X'd untuk interrupting) adalah kolom opsional baru dengan nilai tipikal yang dilaporkan.
- **Pemeriksaan tugas:** kolom pemutus opsional baru pada bus:
  - rating momentary/peak (kA);
  - waktu buka (siklus atau detik);
  - jenis rating ANSI (simetris/total).
  - Status bus memakai rasio tugas terbesar. SC03/SC04 diperluas untuk menyebut tugas mana yang terlampaui.

## 9. Tahap 3 secara rinci

- **Kolom pembangkit baru (opsional):**
  - `k_sc` (batas arus gangguan / arus pengenal);
  - `sc_mode` (`iec` | `gridcode`);
  - `k_q` (gradien arus reaktif, bawaan 2);
  - `k2` (faktor urutan negatif, bawaan 0 = tanpa urutan negatif).
- **Mode `gridcode`:** arus urutan positif reaktif Iq = min(k_q·ΔV, k)·In, dengan ΔV adalah penurunan tegangan urutan positif di terminal. Urutan negatif opsional I2 = k2·V2. Total arus dibatasi k·In. Diselesaikan iteratif (titik tetap, dengan redaman), dan konvergensinya dilaporkan.
- **Panel properti** mendapat bagian "Hubung singkat" untuk bus (sudah ada `ib`), saluran, trafo, trafo 3 belitan, dan pembangkit, berisi kolom hubung singkat di §2. Kolom kosong menampilkan nilai tipikal sebagai placeholder.
- Excel dan CSV mendapat kolom yang sama, opsional.

## 10. Kinerja

- Gangguan satu titik pada model 2.000 bus: ≤ 0,5 detik untuk hitungan, ≤ 1 detik termasuk menggambar, di laptop pengembang dengan listrik PLN.
- Hitungan semua bus native di tahap 2: tidak lebih lambat dari 1,5× hitungan pandapower sekarang pada model 2.000 bus.
- Tes kinerja hanya dijalankan bertanda `slow`, mengikuti kebiasaan proyek.

## 11. Tes dan validasi

- **Rumus analitik:**
  - sumber + saluran untuk keempat jenis gangguan, dengan dan tanpa Zf;
  - gangguan di tengah saluran dibandingkan dengan dua saluran terpisah di model.
- **Hukum arus Kirchhoff:** jumlah arus cabang yang masuk ke titik gangguan sama dengan arus gangguan (toleransi 1e-6 relatif), per fasa.
- **pandapower:** Ik" bus 3F/2F/1F dengan Zf = 0 pada model contoh, IEEE 14/30, dan model sintetis 2.000 bus, sama dalam 1 %. Untuk 3F dan 2F target selisihnya 0,1 %.
- **Trafo 3 belitan:**
  - jalur urutan nol YNyn0d5 dan YNd;
  - gangguan tanah di sisi delta memberi 3I0 = 0 di sisi itu.
- **Arah:** gangguan di ujung saluran radial memberi panah menuju titik gangguan di semua cabang hulu.
- **Hasil lama:** hitungan semua bus pada model tanpa trafo 3 belitan sama persis dengan sebelum proyek 3, sampai tahap 2 menggantinya dengan toleransi 0,5 %.
- **Tahap 2:**
  - contoh soal IEC TR 60909-4 (yang relevan dengan elemen yang ada);
  - contoh soal ANSI dari buku acuan, yang dikutip di tes beserta sumbernya.
- **Tahap 3:** inverter mode gridcode dengan tegangan terminal yang diketahui memberi Iq sesuai rumus dan konvergen dalam ≤ 20 iterasi.

## 12. Diserahkan ke pembangun

- Nama modul dan kelas, pembagian tugas per tahap, dan susunan tabel di panel 380 px, dalam batas §7.3.
- Cara memecah saluran di salinan hitung dan cara melapor hasilnya ke saluran asli.
- Metode numerik (sparse LU, invers selektif), selama memenuhi toleransi §11 dan kinerja §10.
- Ambang 1 % untuk menyembunyikan panah kecil boleh disetel, asalkan diagram tetap terbaca pada model contoh.
- Teks temuan dan label.

## 13. Ketetapan tambahan (hasil tinjauan pembangun; keputusan perancang, perlu dicek pengguna)

1. **Pentanahan netral masuk tahap 1.** Belitan YN trafo dan trafo 3 belitan mendapat kolom opsional impedansi pentanahan netral Rn + jXn (ohm, di sisi belitan itu). Kosong berarti ditanahkan langsung, sama dengan perilaku sekarang, sehingga hasil lama dan sidik model tidak berubah.
   - Di jaringan urutan nol, impedansi ini menambah 3Zn pada jalur belitan tersebut.
   - Alasan: tanpa kolom ini, arus 1F/2F-T dan 3I0 pada jaringan 20 kV yang ditanahkan lewat tahanan (umum di Indonesia dan banyak negara) bisa salah berkali lipat, padahal angka itulah yang dipakai relay.
   - Kolomnya diisi lewat Excel, dan juga lewat panel properti trafo. Bagian ini dimajukan dari tahap 3, hanya untuk kolom pentanahan.
   - Cek silang pandapower memakai fitur impedansi netral pandapower bila tersedia. Bila tidak, cek silang dilewati untuk pulau itu dan dicatat di asumsi.
   - Trafo step-up tersembunyi milik mesin sinkron tetap ditanahkan langsung, sesuai nilai tipikal yang dilaporkan.
2. **Gangguan pada saluran dengan `ckt` > 1** mengenai satu sirkuit saja, sedangkan sirkuit lain tetap beroperasi sehat.
   - Salinan hitung memisahkan sirkuit yang terganggu menjadi saluran sendiri, lalu memecahnya pada posisi p.
   - Hasil cabang dilaporkan terpisah untuk sirkuit terganggu dan sirkuit sehat. Panah di kanvas tetap satu per saluran, dengan tooltip yang merinci per sirkuit.
   - Gangguan di bus tetap sama seperti sebelumnya.
   - Kopling bersama urutan nol antarsirkuit paralel **bukan sasaran** proyek ini dan dicatat di asumsi hasil, karena memengaruhi 3I0.
3. **Data urutan nol trafo 3 belitan.** Kolom opsional `vk0` dan `vkr0` per pasangan belitan (HV-MV, HV-LV, MV-LV) ditambahkan. Bila kosong, Z0 = Z1 per pasangan dipakai dan dilaporkan sebagai nilai tipikal (SC01).
   - `vg` yang kosong memakai nilai tipikal YNyn0d5 dan dilaporkan SC01.
   - Validasinya kuantitatif: rangkaian bintang urutan nol dihitung tangan di tes untuk YNyn0d5 dan YNd5 (gangguan tanah di sisi HV dan MV), lalu dibandingkan dengan pandapower `trafo3w` sejauh pandapower mendukung gangguan 1 fasa pada trafo tiga belitan.
4. **Mode inverter `gridcode` (tahap 3)** memakai titik awal tanpa beban: tegangan sebelum gangguan 1,0 pu dan hanya arus reaktif. Asumsi ini dicantumkan di hasil. Dengan begitu hubung singkat tidak bergantung pada hasil aliran daya. Perilaku berbasis arus sebelum gangguan dicatat sebagai pengembangan berikutnya.
5. **Acuan ANSI dan IEC TR 60909-4 (tahap 2), keputusan pengguna 2026-12-25:** dokumen standar tidak tersedia, jadi dipakai rumus pendekatan. Faktor pengali ANSI dihitung dari rumus tertutup yang terbit dan dapat dikutip (misalnya faktor asimetri dari X/R: √(1 + 2·e^(−4πτ/(X/R))) untuk arus total, dengan τ waktu dalam siklus; faktor puncak 1,02 + 0,98·e^(−3/(X/R))), bukan kurva standar. Setiap rumus diberi acuan sumbernya di kode dan di asumsi hasil. Hasil ANSI diberi label jelas "pendekatan, bukan tabel C37.010/C37.13". Validasi memakai hitungan tangan dari rumus yang sama dan konsistensi dengan IEC pada kasus jauh dari generator, bukan contoh soal standar.

## 14. Urutan pengerjaan

Tiap tahap direncanakan dan dikerjakan terpisah (rencana, SDD, tinjauan akhir, PR), seperti proyek 2:

1. gangguan satu titik dan trafo 3 belitan;
2. mesin semua bus native, Ib, dan ANSI;
3. inverter dan isian data.

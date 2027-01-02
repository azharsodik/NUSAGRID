# Desain: VVO (proyek 6, tahap 2)

Status: cara kerja dan rancangan disetujui pengguna ("lanjut"), 2027-01-01. Dokumen ini merinci tahap 2 dari `2026-12-31-opf-vvo-design.md` (§2 tahap 2, §8). Batasan §5 dokumen itu tetap berlaku.

## 1. Maksud dan alasan

Perencana distribusi dan transmisi perlu tahu cara mengatur tuas tegangan/var yang sudah terpasang supaya rugi-rugi sekecil mungkin atau tegangan serata mungkin, tanpa melanggar batas. Tuas itu adalah tap OLTC, tingkat kapasitor/reaktor, setelan tegangan pembangkit, dan Q inverter.

Pertanyaannya ada dua:
- **Satu jam:** "posisi apa yang terbaik sekarang?"
- **Satu periode:** "berapa MWh rugi dan jam melanggar yang bisa dihemat setahun bila VVO dijalankan, dan berapa operasi tap yang dibutuhkan?"

Aplikasi sejenis (PowerFactory, ETAP, CYME, Synergi) menyediakan ini. Tahap 1 sudah memberi OPF ekonomi, pemilih kondisi jam, dan pola proses terpisah. Tahap 2 memakainya ulang.

## 2. Sasaran

1. **Tujuan** (dipilih pengguna):
   - "Rugi minimum" (bawaan): jumlah rugi-rugi P seluruh jaringan.
   - "Tegangan rata": Σ (V − 1,0)² semua bus AC yang berenergi.

   Pelanggaran selalu didahulukan. Urutan perbandingan dua keadaan adalah leksikografis: (besar total pelanggaran, lalu tujuan). Besar total pelanggaran = Σ pu di luar batas tegangan + Σ (pembebanan − batas)/100 cabang; jadi langkah yang mengangkat bus dari 0,90 ke 0,92 pu diterima walau jumlah bus melanggar tetap (§13.2). Batas tegangan dan termal sama dengan tahap 1 (bawaan `pf.limits`, dapat diubah di halaman).
2. **Tuas:**
   - **Tap trafo 2 belitan yang OLTC-nya dikendalikan di aliran daya** (lolos pemeriksaan kendali yang sama dengan aliran daya, `convert._oltc`; yang ditolak dengan PF21 bukan tuas). Posisi bulat di antara `tap_min` dan `tap_max`. Trafo 3 belitan tidak punya OLTC di model, jadi bukan tuas (§13.3).
   - **Kapasitor/reaktor yang berkendali** (lolos `convert._shunt`, aturan yang sama dengan aliran daya). Tingkat bulat 0..`steps`.
   - **Setelan tegangan pembangkit di bus slack/PV** (`vset`), kontinu di antara batas tegangan studi, dengan langkah pencarian 0,005 pu. Sumber jaringan luar (jenis `GRID_TYPES`, yaitu "import") punya kotak centang sendiri, **bawaan mati**, karena tegangan hulu biasanya tidak dikendalikan perencana (§13.5).
   - **Q PLTS/PLTB** (jenis `Q_TYPES`) dengan mode Q kosong atau "pf". Batasnya per jam |Q| ≤ P_jam × tan(acos PF_min), dengan PF_min bawaan 0,9 (opsi halaman), kontinu, dengan langkah pencarian 5 % dari batas itu. Batas ini mengikuti P, jadi hasilnya bisa ditulis sebagai faktor daya dan diulang aliran daya; pada P = 0 (malam) tuas itu tidak aktif jam itu (§13.1).
   - PLTS/PLTB bermode Q(V) tetap memakai kurvanya, karena Q(V) adalah kendali lokal yang disengaja.

   **Perangkat tanpa kendali** (OLTC mati, kapasitor tanpa `ctrl`) tetap pada posisi tersimpan. Ini aturan yang mudah dipahami pengguna: yang boleh diatur otomatis di aliran daya adalah yang diatur VVO. Setiap kelompok tuas bisa dimatikan di halaman (lima kotak centang: tap, kapasitor, tegangan pembangkit, tegangan jaringan luar, Q inverter; semuanya bawaan menyala kecuali tegangan jaringan luar). Perangkat berkendali dalam kelompok yang dimatikan ditahan pada posisi "sebelum" (hasil kendali otomatis jam itu) selama pencarian (§13.6).
3. **Satu jam.** Pemilih kondisinya sama dengan OPF tahap 1: "Jam dari profil" (bawaan jam puncak) atau "Level tetap". Hasilnya:
   - status;
   - rugi dan tujuan sebelum dan sesudah;
   - pelanggaran sebelum dan sesudah;
   - tabel tuas (sebelum → sesudah);
   - tabel tegangan bus terendah dan tertinggi.

   "Sebelum" adalah aliran daya native pada kondisi yang sama dengan posisi tersimpan dan kendali otomatis menyala, seperti yang dilihat pengguna di aliran daya.
4. **Periode.** Memakai periode deret waktu (hari, minggu, atau tahun; opsi yang sama dengan halaman deret waktu). VVO dijalankan tiap jam, dan hasilnya dibandingkan dengan deret waktu biasa pada periode yang sama (tanpa VVO):
   - MWh rugi;
   - jam melanggar tegangan dan termal;
   - jumlah operasi tap dan operasi kapasitor.

   Grafik per jam menampilkan rugi dengan dan tanpa VVO. Tabel per tuas berisi jumlah operasi dan posisi yang paling sering dipakai.
5. **Terapkan VVO** untuk hasil satu jam. Dilakukan dalam satu suntingan biasa yang bisa di-undo. Yang ditulis:
   - `tap_pos` tuas tap;
   - `step` kapasitor;
   - `vset` pembangkit slack/PV;
   - `q_mode="pf"` dengan `pf_g` bertanda untuk PLTS/PLTB yang Q-nya berubah (PF = P/√(P²+Q²) pada P jam itu; + memberi Q).

   Posisi ditulis untuk setiap perangkat berkendali yang posisi akhirnya berbeda dari nilai tersimpan, termasuk yang dipindah kendali otomatis pada "sebelum", supaya aliran daya dengan kendali mati mengulang hasil VVO (§8). Tidak ada yang lain yang berubah. Hasil periode tidak bisa diterapkan; posisi berubah tiap jam.
6. **Temuan** berawalan `VVO`:
   - VVO01: tidak ada tuas;
   - VVO02: pulau tanpa slack dilewati;
   - VVO03: pelanggaran tetap ada setelah VVO, dengan daftar bus/cabang;
   - VVO04: aliran daya tidak konvergen pada jam tertentu; jam itu memakai posisi jam sebelumnya dan dicatat;
   - VVO05: batas iterasi pencarian tercapai;
   - VVO06: asumsi (beban ZIP dan BESS seperti deret waktu; Q(V) tetap);
   - VVO07 (info, satu jam): PLTS/PLTB tanpa kemampuan Q jam itu karena P jam itu 0 (§13.1).

## 3. Bukan sasaran

- Optimasi gabungan P dan Q (itu OPF tahap 1 dan 3). P pembangkit dan BESS mengikuti aliran daya/deret waktu.
- Kendali terkoordinasi waktu-nyata, penjadwalan tap harian dengan batas operasi per hari, dan biaya keausan tap. Jumlah operasi hanya dilaporkan.
- Optimum global terjamin. Hasilnya optimum lokal yang terverifikasi.
- Mengatur tuas yang tidak berkendali di model, atau mengubah mode Q(V).

## 4. Anti-sasaran

- **Hasil lebih buruk dari tanpa VVO.** Pada satu jam, hasil VVO tidak boleh lebih buruk dari "sebelum" menurut urutan leksikografis §2.1; pencarian mulai dari posisi "sebelum". Pada periode, setiap jam juga dibandingkan dengan jam deret waktu biasa, dan bila lebih buruk, hasil biasa dipakai dan dicatat.
- **Posisi yang tidak nyata.** Tap dan tingkat selalu bulat dan dalam batas. Setiap keadaan akhir diverifikasi dengan aliran daya penuh.
- **Tap naik-turun tiap jam tanpa alasan.** Pada periode, langkah baru diambil hanya bila memperbaiki tujuan lebih dari ambang (bawaan 0,1 % dari rugi jam itu, atau ada pelanggaran yang berkurang).
- **Model berubah oleh studi.** Hanya "Terapkan VVO" yang mengubah model.
- **Antarmuka macet** lebih dari ~200 ms. Batal berlaku ≤ 1 s.

## 5. Pendekatan

| | Cara | Untung | Rugi |
|---|---|---|---|
| **A (dipilih)** | Pencarian bertahap berpanduan kepekaan di atas aliran daya native: hitung kepekaan tujuan terhadap tiap tuas dari Jacobian, coba langkah tuas terbaik, verifikasi dengan aliran daya, ulangi sampai tidak membaik. Periode: tiap jam mulai dari posisi jam sebelumnya. | Posisi selalu nyata dan terverifikasi; beberapa aliran daya per jam; tanpa dependensi baru | Optimum lokal |
| B | OPF pandapower dengan tap/tingkat kontinu, lalu dibulatkan dan diperbaiki | Memakai mesin tahap 1 | Pemecah OPF pandapower tidak mendukung tap; pembulatan bisa melanggar; lambat untuk periode |
| C | Semua kombinasi posisi | Optimum global | Tidak mungkin pada jaringan nyata |

Cara A dipilih pengguna. Cara C dipakai hanya di tes untuk jaringan kecil (§8).

## 6. Algoritma (cara A)

Per pulau berenergi yang punya slack, tanpa memisahkan pulau lain:

1. Bangun kasus jam dengan cara yang sama seperti deret waktu (`timeseries.prepare_period`/`_hour_island`) atau aliran daya ("Level tetap").
   - Kendali OLTC/shunt otomatis mati selama pencarian. Posisinya adalah tuas.
   - Keadaan awal adalah posisi hasil aliran daya "sebelum", yaitu setelah kendali otomatis bekerja. Ini menjamin VVO tidak lebih buruk dari yang dilihat pengguna.
2. Selesaikan dengan Newton native. Hitung tujuan dan pelanggaran.
3. **Kepekaan.** Untuk tiap tuas, taksir perubahan tujuan (dan pelanggaran) untuk satu langkah naik dan satu langkah turun, dari linearisasi di titik kerja: turunan persamaan daya terhadap tuas ditambah Jacobian (metode adjoint atau turunan langsung; diserahkan ke pembangun). Urutkan calon langkah dari taksiran terbaik.
4. Calon pertama tiap putaran adalah **langkah gabungan**: semua tuas yang taksirannya membaik digeser satu langkah sekaligus, lalu diverifikasi dengan satu aliran daya penuh. Bila tidak diterima, coba setengah, seperempat, lalu seperdelapan bagian teratas langkah gabungan itu, baru langkah tunggal dari taksiran teratas. Terima calon bila keadaan membaik (leksikografis) lebih dari ambang; paling banyak K = 5 calon per putaran (langkah gabungan dihitung satu). Bila tak ada yang diterima, selesai. (Ketetapan §13.8.)
5. Ulangi dari langkah 3. Paling banyak 200 aliran daya per jam; bila tercapai, VVO05.
6. Tuas kontinu (vset, Q) dilangkahkan dengan langkah §2.2. Setelah tidak ada langkah diskrit yang diterima, langkah kontinu boleh dihaluskan setengah, paling banyak dua kali.

Pada periode, jam t mulai dari posisi akhir jam t−1. Jam pertama mulai dari posisi jam deret waktu biasa itu (hasil kendali otomatis), sama dengan "sebelum" satu jam. Bila posisi jam t−1 tidak konvergen pada jam t, jam itu memakai keadaan jam deret waktu biasa dan dicatat VVO04; bila jam deret waktu biasa sendiri gagal, posisi jam t−1 ditahan. Jumlah operasi adalah jumlah |Δposisi| tap dan tingkat antarjam. Periode memakai memo penolakan, batas percobaan ditolak, dan Newton jarang berpola tetap (Ketetapan §13.8, tambahan T6-a).

### 6.1 Injeksi P pada jam dari profil dan periode

P pembangkit, BESS, dan pembatasan PLTS/PLTB diambil dari jalannya deret waktu biasa pada jam yang sama, lalu ditahan selama pencarian (§13.4). Dengan begitu perbandingan "dengan/tanpa VVO" hanya mengukur efek tuas tegangan/var. "Sebelum" untuk satu jam dari profil adalah jam deret waktu biasa itu. Untuk periode, jam deret waktu biasa dan VVO dihitung dalam satu jalan (kait per jam di `run_time_series`), jadi hasil deret waktu tersimpan tidak dipakai ulang; biayanya sama dengan satu jalan deret waktu.

## 7. Antarmuka

- Studi baru "VVO" di bar studi. Halamannya berpola halaman OPF, lebar 380 px:
  - tujuan;
  - kondisi (satu jam / periode);
  - tuas (lima kotak centang);
  - batas PF inverter;
  - batas tegangan/termal;
  - tombol Hitung/Batal;
  - ringkasan;
  - tabel;
  - Terapkan VVO;
  - ekspor Excel/CSV.
- Overlay kanvas satu jam: tegangan bus sesudah VVO dengan kelas warna tegangan yang sudah ada. Tuas yang berubah ditandai.
- Proses terpisah `spawn` dengan pola `engine/opf_job.py`. Periode melaporkan kemajuan per jam.
- Hasil menjadi usang bila model, tahun, varian, atau opsi berubah, dengan aturan yang sama seperti OPF.

## 8. Tes dan validasi

- **Jaringan kecil** (misalnya 2 OLTC × 5 posisi × 1 kapasitor 3 tingkat): hasil VVO diverifikasi dengan pencarian semua kombinasi. Rugi VVO ≤ optimum global + 1 % atau sama dengan optimum.
- **Tidak lebih buruk.** Pada model contoh (diperbesar bila perlu) dan IEEE 14/30, pelanggaran sesudah ≤ sebelum; bila sebelum tanpa pelanggaran, rugi sesudah ≤ sebelum. (Pelanggaran didahulukan, §2.1: memperbaiki pelanggaran boleh menaikkan rugi. IEEE 14/30 melanggar 1,06 pu sebelum VVO, jadi uji rugi memakai batas 0,90–1,10.)
- **Verifikasi terapan.** "Terapkan VVO" lalu aliran daya dengan kendali otomatis mati mengulang tegangan dan rugi hasil VVO (toleransi 1e-4 pu, 1e-3 MW).
- **Periode.** 24 jam pada model contoh: operasi tap dihitung benar, MWh rugi dengan VVO ≤ tanpa VVO, dan ambang mencegah naik-turun pada profil datar.
- **Batas dan kasus tepi:**
  - Q PLTS/PLTB tidak melewati batas PF 0,9;
  - tuas tanpa kendali tidak berubah;
  - pulau tanpa slack menghasilkan VVO02;
  - model tanpa tuas menghasilkan VVO01;
  - batal;
  - usang;
  - undo Terapkan;
  - mata uang tidak relevan.
- Sidik model lama dan hasil aliran daya, deret waktu, kapasitas tampung, dan OPF tidak berubah.

## 9. Kinerja (listrik PLN, `NUSAGRID_PERF=1`)

- Satu jam, model contoh: < 2 s.
- Satu jam, jaringan 2.006 bus (`chain118(17)`; dengan OLTC dan kapasitor berkendali ditambahkan di fixture; batas tegangan 0,94–1,06 pu dan termal tak terbatas seperti acuan IEEE 118): < 20 s.
- 8.760 jam model contoh: < 3 menit.
- 8.760 jam 2.000 bus: diukur dan dilaporkan. Sasarannya ≤ 5 × waktu deret waktu biasa pada jaringan yang sama.

## 10. Diserahkan ke pembangun

- Rumus kepekaan (adjoint atau turunan langsung), selama hasil diverifikasi aliran daya.
- Tata letak halaman dan teks temuan.
- Struktur modul (misalnya `engine/vvo.py` dan `engine/vvo_job.py`, atau `opf_job` yang digeneralisasi).
- Bentuk grafik periode.

## 13. Ketetapan perancang (hasil tinjauan pembangun)

1. **Batas Q inverter mengikuti P jam itu** (|Q| ≤ P·tan(acos PF_min)), bukan MW terpasang. Alasan: hasil harus bisa ditulis sebagai mode Q "pf" yang sudah ada dan diulang aliran daya; Q malam hari (mode STATCOM) butuh mode Q baru di model dan ditunda.
2. **Pelanggaran diukur dengan besarnya**, bukan jumlahnya, supaya pelanggaran berat bisa diperbaiki bertahap.
3. **Trafo 3 belitan bukan tuas**: model tidak punya OLTC untuknya.
4. **P dan pembatasan ditahan dari deret waktu biasa** pada jam yang sama; VVO hanya mengubah tuas tegangan/var. Pembatasan yang mungkin berubah karena tegangan VVO tidak dihitung ulang (dicatat di asumsi VVO06).
5. **Tegangan sumber jaringan luar** adalah tuas terpisah, bawaan mati.
6. **Kelompok tuas yang dimatikan** ditahan pada posisi "sebelum". "Terapkan" menulis semua posisi berkendali yang berbeda dari nilai tersimpan.
7. **Kelayakan tuas** = lolos pemeriksaan kendali aliran daya (`convert._oltc`, `convert._shunt`). Perangkat yang ditolak di sana (PF21) juga bukan tuas VVO.
8. **Langkah gabungan** (hasil tinjauan Task 1): satu langkah per aliran daya tidak cukup untuk jaringan 2.000 bus dengan ribuan calon (batas 200 aliran daya tercapai, 44,6 s untuk satu jam). Langkah gabungan tetap diverifikasi aliran daya penuh dan tidak pernah memperburuk keadaan, jadi anti-sasaran §4 tetap terjaga. **Tambahan T6-a (hanya periode; hasil satu jam tidak berubah):** (a) *memo penolakan*: bila pencarian penuh terakhir pulau itu, paling lama 2 jam sebelumnya, menolak semua calon pada posisi awal yang sama, jam ini tidak mencoba calon selama "sebelum" tanpa pelanggaran dan taksiran perbaikan putaran pertama (langkah gabungan penuh atau langkah tunggal terbaik) paling besar 1,5 × taksiran jam penolakan itu; jam ketiga dicari penuh lagi. "Sebelum" tetap dinilai dengan aliran daya penuh, jadi hasilnya tetap terverifikasi dan tidak lebih buruk dari jam biasa. (b) Paling banyak 100 percobaan ditolak per pulau-jam. (c) Newton pulau besar memakai Jacobian berpola tetap lokal VVO (iterasi sama dengan mesin native, `native.py` tidak diubah). Ambang taksiran yang lebih tinggi dan batas tuas kontinu dalam langkah gabungan diukur dan tidak dipakai: masing-masing memotong penghematan periode jaringan 2.010 bus sekitar 80 % (Catatan-Desain §28.10).
9. **Pemeriksaan akhir start datar** (hasil tinjauan Task 1): keadaan akhir diselesaikan ulang seperti aliran daya biasa (start datar), dan hasil itulah yang menjadi "sesudah". Alasan: awal hangat bisa membawa Newton ke solusi lain; "Terapkan" lalu aliran daya harus mengulang hasil. Biayanya satu aliran daya, dicadangkan dalam batas 200. Hanya untuk hasil satu jam: hasil periode tidak bisa diterapkan, jadi periode memakai hasil awal hangat (kinerja §9).

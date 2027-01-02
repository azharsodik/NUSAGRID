# Desain: OPF periode dengan BESS dan laju naik/turun (proyek 6, tahap 3)

Status: pendekatan A dan rancangan disetujui pengguna ("lanjut"), 2027-01-02. Induk:
`docs/superpowers/specs/2026-12-31-opf-vvo-design.md` §2 tahap 3. Rincian di bawah adalah keputusan perancang.

## 1. Maksud dan alasan

OPF tahap 1 menjawab dispatch termurah untuk satu jam, dengan BESS ditahan 0 MW (OPF05). Perencana yang menilai BESS
perlu tiga jawaban yang butuh banyak jam sekaligus:

1. Berapa **nilai ekonomi BESS**, yaitu penurunan biaya pembangkitan sepanjang periode dibanding tanpa BESS.
2. **Kapan BESS mengisi dan membuang**, dan bagaimana SOC-nya bergerak.
3. Bagaimana **biaya dan LMP per jam** berubah bila pembangkit dibatasi laju naik/turunnya.

PowerFactory (Quasi-Dynamic OPF), PLEXOS, dan MATPOWER MOST menyediakan OPF banyak periode dengan penyimpanan. NUSAGRID
harus setara untuk kasus perencanaan (tanpa unit commitment).

## 2. Sasaran

1. **Mode kondisi baru "Periode"** di halaman OPF, di samping "Jam dari profil" dan "Level tetap". Pemilih periodenya
   sama dengan VVO periode: tanggal/jam mulai dan panjang (hari, minggu, bulan, tahun, atau jumlah jam 24–8.760).
   Bukan studi baru.
2. **Injeksi per jam** sama dengan OPF tahap 1 "Jam dari profil" pada jam yang sama: beban = MW × pertumbuhan tahun ×
   profil(t); PLTS/PLTB tersedia sampai MW × profil(t); pembangkit lain sampai `mw × ketersediaan`.
3. **Variabel keputusan per jam:** P semua pembangkit yang dioptimalkan tahap 1, dan P setiap BESS yang beroperasi
   pada tahun itu (tp "bess", COD/ret). P BESS dalam [−mw, +mw], dengan + membuang ke jaringan.
4. **SOC BESS** mengikuti aturan deret waktu (`engine/ts_storage.py`): efisiensi satu arah η = √(efisiensi
   bolak-balik); buang P: SOC turun P/(η E); isi |P|: SOC naik |P| η / E. Nilai kosong memakai `BESS_DEFAULTS` dan
   E = `BESS_HOURS_TYPICAL` × mw.
   - SOC dalam [soc_min, soc_max] pada setiap akhir jam.
   - soc0 adalah SOC sebelum jam pertama, sehingga BESS boleh bekerja pada jam pertama (§13.3).
   - **SOC akhir periode ≥ soc0**, supaya BESS tidak "menghabiskan" isinya.
   - Strategi deret waktu (`bs_mode` "jadwal"/"pangkas", target) diabaikan, karena OPF yang memutuskan; dicatat di
     asumsi.
5. **Biaya keausan BESS:** c1 BESS (biaya/MWh) dikenakan pada MWh yang dibuang; kosong = tipikal `bess` (0, dicatat di
   OPF03 seperti biaya tipikal lain). c0 dan c2 BESS diabaikan. Biaya keausan termasuk biaya periode dan biaya per jam,
   dan ditampilkan terpisah di ringkasan (§13.2).
6. **Laju naik/turun:** kolom pembangkit baru `ramp` (%/menit dari `mw`) di model, Excel, panel Properti, dan impor.
   - Batas per jam: |P(t) − P(t−1)| ≤ ramp × 60 × mw / 100.
   - Kosong = tipikal per jenis: PLTU (coal) 1, gas 5, diesel 10, air 20, bio 2, lainnya 5. PLTS, PLTB, BESS, dan
     jaringan luar (import) tanpa batas. Pemakaian nilai tipikal dicatat sebagai temuan OPF10.
   - Jam pertama periode tidak dibatasi terhadap jam sebelumnya.
   - Pengguna yang tidak butuh batas laju bisa mengisi nilai besar. Isian 0 berarti tidak boleh berubah dari jam ke
     jam.
7. **Dua mode** seperti tahap 1:
   - **DC:** seluruh periode diselesaikan sebagai LP (§6).
   - **AC:** jadwal BESS dari LP DC, lalu AC-OPF per jam (§6.2). Panjang periode AC paling banyak 744 jam; lebih
     dari itu, tombol Hitung menolak dengan pesan yang menyarankan DC.
8. **Pembanding tanpa BESS:** periode yang sama dengan BESS ditahan 0 MW, dengan mode dan batas laju yang sama.
   **Nilai BESS = biaya tanpa BESS − biaya dengan BESS** (aturan kelonggaran dan jam gagal di §13.1). Bila model tidak punya BESS, pembanding dilewati dan nilai BESS
   tidak ditampilkan.
   Pilihan "Bandingkan tanpa BESS" (`OpfOptions.compare`, bawaan aktif) dapat dimatikan untuk memangkas waktu sekitar
   separuh; pembanding dilewati, nilai BESS tidak ada (None), dan asumsi menyebutnya (keputusan pengguna 2027-01-02).
9. **Hasil:**
   - Ringkasan: total biaya periode, biaya tanpa BESS dan nilai BESS, MWh pembangkitan/beban, MWh BESS diisi dan
     dibuang, siklus setara (MWh dibuang / E), jumlah jam dengan laju mengikat, jam tidak layak, dan status.
   - Grafik per jam: biaya per jam (dengan dan tanpa BESS), SOC per BESS, dan LMP min/rata-rata/maks.
   - Tabel pembangkit: MWh, biaya, faktor kapasitas, jam menempel pmin/pmax, jam laju mengikat.
   - Tabel BESS: MWh diisi/dibuang, siklus, SOC min/maks, nilai rata-rata LMP saat mengisi dan membuang.
   - Tabel jam: biaya, pembangkitan, beban, P BESS total, LMP min/rata-rata/maks, dan status jam.
   - Temuan OPF dan asumsi.
10. **"Terapkan dispatch ke model" tidak tersedia** untuk hasil periode, sama seperti VVO periode.
11. **Ekspor** Excel (Ringkasan, Jam, Pembangkit, BESS, Asumsi) dan CSV per tabel.
12. **Latar belakang dan batal** memakai `engine/opf_job.OpfJob`, dengan kemajuan per jam atau per jendela. Batal
    berlaku ≤ 1 s.
13. **Hasil satu jam tahap 1 tidak berubah**, kecuali BESS: OPF05 tetap berlaku untuk mode satu jam.

## 3. Bukan sasaran

- Unit commitment (nyala/mati, biaya start, waktu minimum). pmin berlaku pada semua jam, seperti tahap 1.
- OPF banyak periode AC dalam satu optimasi.
- Cadangan berputar, SCOPF/N-1, dan pasar.
- Terapkan hasil periode ke model, dan menulis jadwal BESS sebagai profil.
- Degradasi BESS selain biaya per MWh.

## 4. Anti-sasaran

- **Nilai BESS yang salah tanda atau tidak masuk akal.** Dengan BESS, biaya tidak boleh lebih tinggi daripada tanpa
  BESS lebih dari toleransi pemecah (AC: toleransi verifikasi). Bila terjadi, status "perlu diperiksa" (OPF13).
- **Jadwal BESS yang melanggar SOC atau daya.** Setiap hasil diperiksa ulang jam demi jam dengan rumus SOC §2.4 (1e-6).
- **Periode "tidak layak" tanpa jam dan penyebab.** Jam yang tidak bisa dilayani dilaporkan dengan jam dan jenisnya
  (OPF12), bukan satu kata "tidak layak" untuk seluruh periode.
- **Model diubah oleh studi.**
- **Antarmuka macet** > ~200 ms; batal > 1 s.

## 5. Pendekatan

| | Cara | Untung | Rugi |
|---|---|---|---|
| **A (dipilih)** | LP DC banyak jam dengan HiGHS (`scipy.optimize.linprog`, metode "highs"), lalu pada mode AC, AC-OPF tahap 1 per jam dengan P BESS tetap dan batas laju dari jam sebelumnya | Memakai ulang mesin tahap 1; DC setahun cepat; LMP dari dual LP | AC per jam lambat, sehingga AC dibatasi 744 jam |
| B | AC-OPF berurutan per jam dengan aturan BESS sederhana | Kode paling sedikit | Tidak optimal antar jam, sehingga nilai BESS salah |
| C | Satu NLP AC untuk semua jam | Paling tepat | Perlu pemecah nonlinier besar baru; tidak tersedia tanpa dependensi |

## 6. Algoritma (cara A)

### 6.1 LP DC

- **Rencana per pulau** seperti OPF tahap 1: pulau tanpa sumber dilewati (OPF02).
- **Model DC:** B-theta atau PTDF, lossless, dengan batas termal cabang berating (MW = rating × cos φ-nya tahap 1 DC).
  Cabang tanpa rating tidak dibatasi (OPF04). Pembangun memilih formulasi dan boleh memakai pembangkitan kendala
  bertahap (tambah batas cabang yang dilanggar, ulangi) selama hasil akhirnya memenuhi semua batas.
- **Biaya:** linear c1 P + c0 apa adanya. c2 > 0 didekati dengan 10 potongan garis sama lebar antara batas P bawah
  dan atas. Biaya yang dilaporkan selalu dihitung ulang dengan polinomial asli pada P hasil, bukan nilai objektif LP.
- **Kelonggaran:** pelepasan beban per pulau-jam (biaya VOLL = 10 × c1 efektif tertinggi pulau itu, minimal 1.000 per
  MWh) dan pembuangan kelebihan per pulau-jam (biaya yang sama).
  - Jam dengan kelonggaran > 1e-6 MW menjadi "tidak layak" (OPF12, dengan jenis: beban melebihi kapasitas, pmin
    melebihi beban, atau kemacetan cabang).
  - Biaya periode dilaporkan tanpa biaya kelonggaran, dan status periode "perlu diperiksa".
  - Petunjuk OPF01 tahap 1 (`_hint`, `_bridge_overloads`) dipakai untuk menjelaskan jam itu.
- **LMP per bus per jam:** dual kendala keseimbangan daya (DC) dalam biaya/MWh. Yang disimpan per jam hanya min,
  rata-rata tertimbang beban, dan maks. LMP penuh per bus disimpan hanya untuk periode ≤ 168 jam (untuk overlay jam
  terpilih).
- **Jendela:**
  - Periode ≤ 168 jam diselesaikan dalam satu LP per pulau.
  - Lebih dari itu: jendela 168 jam ditambah 24 jam pandangan ke depan. Jendela berikutnya mulai dari SOC dan P akhir
    168 jam pertama. Kendala SOC ≥ soc0 berlaku di ujung LP setiap jendela (ujung pandangan ke depan, dan akhir
    periode pada jendela terakhir), supaya energi BESS tidak dianggap gratis di ujung pandangan ke depan (ketetapan
    T3-a). Bila SOC serah terima jam ke-168 di bawah soc0 dan tidak dapat dinaikkan kembali dalam jendela itu dengan
    daya penuh, batasnya diturunkan ke SOC yang dapat dicapai, dan asumsi mencatatnya bila periode berakhir di bawah
    soc0.
  - Selisih biaya jendela berpandangan ke depan terhadap satu LP penuh diukur di tes (§8) dan dicatat di asumsi.
- **Pemeriksaan ulang:** SOC, batas daya, laju, dan keseimbangan diperiksa ulang pada P hasil; pelanggaran > 1e-6
  memberi OPF13.

### 6.2 AC per jam

- Jadwal P BESS diambil dari LP DC.
- Tiap jam, berurutan, AC-OPF tahap 1 (`run_opf` atau inti per pulaunya):
  - BESS ditahan pada P jadwal.
  - Batas P pembangkit dipersempit ke [P_AC(t−1) − R, P_AC(t−1) + R] ∩ [p_lo, p_hi].
- Bila jam itu tidak layak karena batas laju, ulangi tanpa batas laju jam itu (OPF11, jam dicatat). Bila tetap gagal,
  jam itu memakai hasil DC dengan status jam "gagal" (OPF14).
- Setiap jam diverifikasi aliran daya native seperti tahap 1 (OPF07).
- Pembanding tanpa BESS mode AC menjalankan urutan yang sama dengan BESS 0.
- Rugi-rugi jaringan hanya ada di mode AC. Ini dicatat di asumsi, karena jadwal BESS diputuskan tanpa rugi.

### 6.3 Temuan baru

- OPF10 laju tipikal dipakai (daftar pembangkit).
- OPF11 batas laju dilepas pada jam AC tertentu.
- OPF12 jam tidak layak (jam, jenis, dan petunjuk).
- OPF13 pemeriksaan ulang periode gagal (SOC/laju/keseimbangan, atau nilai BESS negatif).
- OPF14 jam AC gagal dan memakai hasil DC.
- Pembangun boleh menambah kode dengan nomor berikutnya.

## 7. Antarmuka

- Halaman OPF mendapat pilihan kondisi ketiga, "Periode", dengan pemilih periode VVO. Pada mode ini bagian hasil
  memakai tata letak periode (ringkasan, grafik, tabel), tombol Terapkan disembunyikan dengan keterangan, dan
  ekspornya sesuai §2.11.
- Grafik memakai pola `ui/ts_charts.py` yang sudah ada.
- Overlay kanvas periode: LMP rata-rata per bus (tiga kelas kuantil seperti tahap 1) untuk periode ≤ 168 jam; lebih
  panjang tanpa overlay.
- Hasil menjadi usang dengan aturan OPF yang sama (model, tahun, varian, opsi).
- Kolom `ramp` di panel Properti pembangkit dengan label "Laju naik/turun (%/menit)", dan di Excel. Isian kosong tidak
  mengubah sidik model lama.

## 8. Tes dan validasi

- **Satu jam setara tahap 1.** Periode 1 jam, DC, tanpa BESS, pada model contoh dan IEEE 30 memberi biaya dan P sama
  dengan `run_opf` DC jam itu (relatif 1e-3 pada biaya linear; dengan c2 > 0, batas galat pendekatan 10 potongan garis, terukur 1,39e-3 pada IEEE 30), serta LMP sama (1e-2 relatif) pada
  kasus berbiaya linear.
- **Arbitrase tangan.** Jaringan 1 bus:
  - pembangkit murah 10/MWh sampai 50 MW dan mahal 100/MWh;
  - beban 40 MW pada jam 1–12 dan 80 MW pada jam 13–24;
  - BESS 10 MW / 40 MWh, efisiensi 0,81, soc0 0,5, soc 0–1.

  BESS mengisi saat murah dan membuang saat mahal. Nilai BESS sama dengan hitungan tangan (1e-6 relatif), dan SOC
  akhir ≥ soc0.
- **Laju.** Dua pembangkit dengan beban melonjak: batas laju membuat pembangkit mahal menyala, biaya naik, dan jam laju
  mengikat terhitung. Laju kosong memakai tipikal (OPF10).
- **Tidak layak per jam.** Satu jam beban > kapasitas memberi OPF12 pada jam itu saja; jam lain tetap optimal.
- **Jendela.** 336 jam model contoh: biaya jendela berpandangan ke depan ≤ satu LP penuh + 1 %.
- **AC.** 24 jam model contoh: tiap jam terverifikasi aliran daya, BESS mengikuti jadwal DC, dan nilai BESS ≥ 0.
- **Periode AC > 744 jam** ditolak dengan pesan.
- **Model tidak berubah.** Sidik model lama tetap sama, dan hasil aliran daya, deret waktu, kapasitas tampung, OPF satu
  jam, dan VVO tidak berubah.
- **Antarmuka:** tidak memblok, batal, usang, ekspor, dan Terapkan tersembunyi.

## 9. Kinerja (listrik PLN, `NUSAGRID_PERF=1`)

- 24 jam DC, model contoh: < 2 s.
- 8.760 jam DC, model contoh: < 60 s.
- 24 jam AC, model contoh: < 60 s.
- 8.760 jam DC, `spread_2000_ts` dengan 10 BESS, dengan pembanding: < 2,5 jam. Sasaran awal < 15 menit tidak
  tercapai (terukur sekitar 116 menit setelah percepatan); pengguna memilih menerima waktu panjang (2027-01-02).
  Sebagai gantinya halaman menampilkan perkiraan waktu sebelum Hitung (sekitar 0,4 ms per bus·jam dengan pembanding,
  separuhnya tanpa pembanding, dikalibrasi pada model ini) dan sisa waktu dari kemajuan per jendela selama berjalan.

## 10. Diserahkan ke pembangun

- Formulasi LP (B-theta atau PTDF, kendala bertahap, susunan matriks sparse).
- Struktur modul (misalnya `engine/opf_period.py`).
- Tata letak halaman dan grafik, teks temuan dan asumsi.
- Cara menyusun injeksi per jam dari mesin deret waktu, selama sama dengan tahap 1 "Jam dari profil" (§8 tes pertama).

## 13. Ketetapan perancang

1. **Nilai BESS bila ada jam tidak layak atau gagal** (hasil tinjauan pembangun).
   - Biaya pembanding untuk nilai BESS = biaya pembangkitan + keausan BESS + VOLL × (MWh beban dilepas + MWh kelebihan
     dibuang), dihitung sama pada kedua hitungan.
   - Bila salah satu hitungan punya kelonggaran, ringkasan juga menampilkan "energi tak terlayani yang dihindari BESS"
     (MWh, selisih kedua hitungan). Nilai BESS diberi keterangan "termasuk VOLL".
   - OPF13 untuk nilai BESS negatif hanya berlaku bila kedua hitungan tanpa kelonggaran dan tanpa jam AC gagal (OPF14).
     Pada keadaan lain nilai BESS ditampilkan dengan keterangan, tanpa OPF13.
   - "Biaya periode" di ringkasan tetap tanpa VOLL (§6.1).
2. **Keausan BESS adalah biaya.** Biaya periode dan biaya per jam = biaya polinomial pembangkit pada P hasil + c1 BESS
   × MWh dibuang. Dengan begitu nilai BESS cocok dengan pertimbangan pemecah.
3. **soc0 adalah keadaan sebelum jam pertama**, sama dengan `ts_storage` (P jam t diterapkan pada SOC awal jam t).
   Batas SOC berlaku pada akhir setiap jam. Jendela berikutnya mulai dari SOC akhir jam ke-168 jendela sebelumnya, dan
   P(t−1) untuk laju adalah P jam ke-168.

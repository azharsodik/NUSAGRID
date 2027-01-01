# Desain: OPF dan VVO (proyek 6)

Status: urutan dan isi tiga tahap disetujui pengguna ("lanjut"), 2026-12-31. Rincian di bawah adalah keputusan perancang yang dibangun dari usulan itu.

## 1. Maksud dan alasan

Perencana di kampus dan industri perlu dua jawaban yang tidak bisa diberikan aliran daya biasa:

1. **Dispatch termurah yang aman.** Pembangkit mana yang dinyalakan dan berapa MW-nya, supaya biaya pembangkitan minimum tanpa melanggar batas tegangan, termal, dan P/Q pembangkit. Juga berapa **harga marginal per bus (LMP)**, yaitu biaya memasok 1 MW tambahan di bus itu, dan batas mana yang "mengikat" (membuat dispatch lebih mahal).
2. **Pengaturan tegangan/var terbaik (VVO).** Posisi tap OLTC, langkah shunt, dan Q inverter yang menekan rugi-rugi atau menjaga tegangan, per jam dan sepanjang tahun.

PowerFactory (OPF), ETAP (OPF), PSS/E (OPF), dan MATPOWER (kampus) menyediakan ini. NUSAGRID harus setara (roadmap global, proyek 6: "OPF, lalu VVO").

Bahan yang sudah ada:
- Model lengkap dengan batas Q pembangkit (`qmin`/`qmax`), rating cabang, OLTC, shunt bertingkat, mode Q inverter, BESS (proyek 1 dan 4).
- Pemetaan model ke pandapower (`engine/pp_net`) dan impor MATPOWER/pandapower dengan kasus uji IEEE 14/30/118 (`tests/data/matpower`, berisi `mpc.gencost`).
- Profil per jam dan mesin deret waktu 8.760 jam (proyek 4).

Yang belum ada: data biaya pembangkit dan P minimum. Impor MATPOWER/pandapower saat ini mengabaikan data biaya.

## 2. Sasaran

### Tahap 1: OPF ekonomi satu jam

1. **Studi baru "OPF"** di tab Analisis (kunci `opf`), mengikuti kerangka `StudyPage` seperti kapasitas tampung.
2. **Kolom pembangkit baru** (model, Excel, panel Properti, impor):
   - `c2` (biaya/MW²h), `c1` (biaya/MWh), `c0` (biaya/jam): biaya polinomial orde 2.
   - `pmin` (MW): P minimum saat menyala. Kosong = 0.
   - Kosong = nilai tipikal per jenis (§7.2). Setiap pemakaian nilai tipikal dicatat sebagai temuan (OPF03), dengan daftar pembangkit yang terkena.
3. **Mata uang:** kolom model `currency` (teks, bawaan "USD"). Hanya label; tidak ada konversi.
4. **Dua mode:** AC-OPF (bawaan) dan DC-OPF (cepat, tanpa tegangan/Q/rugi).
5. **Kondisi hitung:**
   - **"Jam dari profil" (bawaan):** tanggal dan jam seperti pemilih deret waktu. Bawaannya jam beban puncak tahun varian aktif. Beban = MW × pertumbuhan tahun × profil; PLTS/PLTB tersedia sampai MW × profil (t).
   - **"Level tetap":** beban × level, PLTS/PLTB tersedia sampai MW × faktor yang diisi.
6. **Variabel keputusan:** P (dan pada AC juga Q dan V) semua pembangkit yang beroperasi pada tahun itu (COD/ret), termasuk jaringan luar/slack. PLTS/PLTB berbiaya 0 dan dapat dikurangi sampai 0 (pembatasan alami bila jaringan tidak mampu). Tap OLTC, langkah shunt, dan pembangkit dengan mode Q `pf`/`qv` ditahan pada keadaan model (VVO adalah tahap 2). BESS tidak ikut (P = 0, temuan OPF05; tahap 3).
7. **Kendala:**
   - Tegangan setiap bus dalam [v_min, v_max]. Bawaan 0,95–1,05 pu dari `Limits`, dapat diubah di halaman.
   - Pembebanan cabang dan trafo ≤ batas (bawaan 100 %). Cabang tanpa rating tidak dibatasi (OPF04).
   - P dalam [pmin, mw] (PLTS/PLTB: [0, tersedia]). Q dalam [qmin, qmax]; batas Q kosong = tipikal dari `sn`/faktor daya 0,85 (OPF04).
8. **Hasil:**
   - Ringkasan: total biaya per jam, total pembangkitan, rugi-rugi, status (optimal / tidak layak / tidak konvergen). Bila hasil aliran daya model masih berlaku, juga biaya dispatch model saat ini dan selisihnya.
   - Tabel pembangkit: P, Q, biaya, biaya marginal, apakah menempel di batas (pmin/pmax/qmin/qmax).
   - Tabel bus: V, LMP (biaya/MWh), diurutkan dari LMP tertinggi.
   - Daftar kendala mengikat: elemen, jenis (V max, V min, termal, P, Q), nilai pengali (biaya bayangan).
   - Temuan OPFxx dan asumsi (kondisi, mode, batas, nilai tipikal yang dipakai).
9. **Warna di skema dan peta:** overlay LMP per bus (tiga kelas kuantil seperti kapasitas tampung) dan pembebanan cabang hasil OPF.
10. **"Terapkan dispatch ke model":** satu klik mengisi `p` (dan `vset` pada AC) pembangkit yang dioptimalkan. Ini suntingan biasa yang bisa di-undo, dengan teks riwayat "Terapkan dispatch OPF (<tanggal jam>)".
11. **Hitungan di latar belakang** dengan tombol batal. Batal harus berlaku dalam ≤ 1 s, jadi pemecah dijalankan di proses terpisah.
12. **Impor biaya:**
    - MATPOWER `mpc.gencost` model 2 (polinomial, n ≤ 3) dipetakan ke c2/c1/c0. Model 1 (piecewise) didekati garis lurus melalui titik ujung, dengan peringatan. Kolom PMIN masuk ke `pmin`.
    - pandapower `poly_cost` dipetakan ke c2/c1/c0; `pwl_cost` diperlakukan sama dengan model 1.
    - Excel mendapat kolom baru untuk field baru.
13. **Ekspor** Excel (Ringkasan, Pembangkit, Bus, Kendala, Asumsi) dan CSV per tabel.

### Tahap 2: VVO

1. **Tujuan:** pilih salah satu, yaitu rugi-rugi minimum (bawaan) atau simpangan tegangan minimum dari 1,0 pu. Keduanya dengan kendala tegangan dan termal seperti tahap 1.
2. **Tuas:** tap OLTC, langkah shunt bertingkat, dan Q inverter/pembangkit dalam batasnya. Tap dan langkah selalu dibulatkan ke posisi nyata, lalu diverifikasi dengan aliran daya penuh.
3. **Satu jam** (sama dengan pemilih kondisi tahap 1) atau **sepanjang periode deret waktu** (hari/minggu/tahun). Hasilnya dibandingkan dengan tanpa VVO: MWh rugi, jam melanggar, dan jumlah operasi tap.
4. **Terapkan ke model** untuk hasil satu jam (tap, langkah, setpoint Q).

### Tahap 3: OPF berurutan per jam

OPF untuk 24 jam sampai satu tahun dengan BESS sebagai variabel (SOC antar jam) dan batas laju naik/turun pembangkit. Rinciannya dirancang di awal tahap 3.

## 3. Bukan sasaran proyek ini

- **Unit commitment** (keputusan nyala/mati dengan biaya start dan waktu minimum). Pembangkit yang beroperasi pada tahun itu dianggap menyala.
- **OPF dengan kontingensi (SCOPF, N-1).** N-1 adalah proyek 7.
- **Pasar listrik** (penawaran, pembayaran, kontrak) dan konversi mata uang.
- **OPF tak seimbang** per fasa.

## 4. Anti-sasaran (gagal walau secara teknis jalan)

- **Hasil "optimal" yang melanggar batas.** Setiap hasil AC-OPF diverifikasi dengan aliran daya native NUSAGRID pada dispatch hasil. Pelanggaran > 1e-3 pu atau > 0,5 % pembebanan dilaporkan (OPF07) dan status menjadi "perlu diperiksa", bukan "optimal".
- **"Tidak layak" tanpa penjelasan.** Studi yang tidak layak harus memberi petunjuk: beban melebihi total kapasitas, pulau tanpa pembangkit, batas tegangan terlalu sempit, atau cabang tanpa jalur lain yang membebani lebih dari 100 % bahkan pada dispatch terbaik (OPF01).
- **Model diubah oleh studi.** Hanya "Terapkan dispatch" yang mengubah model.
- **Antarmuka macet** lebih dari ~200 ms.
- **Tidak cocok dengan MATPOWER** pada kasus IEEE (§9).

## 5. Batasan

- Python 3.13, PySide6 6.12, numpy/scipy 1.18, pandapower 3.5.6. Tidak ada dependensi baru.
- Tes tanpa internet dan tanpa registry.
- Panel kanan 380 px. Teks antarmuka bahasa Indonesia, angka `fmt.fm`.
- Kode temuan baru berawalan `OPF` (tahap 2: `VVO`).
- Tes kinerja hanya saat listrik PLN (`NUSAGRID_PERF=1`).
- Aliran daya, deret waktu, dan kapasitas tampung tidak boleh berubah hasil. Field baru yang kosong tidak mengubah sidik model lama (uji sidik yang ada tetap lolos tanpa diubah).

## 6. Pendekatan yang dipertimbangkan (tahap 1)

| | Cara | Untung | Rugi |
|---|---|---|---|
| **A (dipilih)** | Pemecah OPF pandapower (`runopp`/`rundcopp`, interior point PIPS, algoritma yang sama dengan MATPOWER) lewat pemetaan `pp_net` yang ada, ditambah verifikasi dengan aliran daya native | Hasil setara MATPOWER; LMP dan pengali kendala tersedia; kode sedikit | Lebih lambat daripada pemecah native; 2.000 bus AC perlu diukur (§10) |
| B | Pemecah interior point native (numpy/scipy sparse) di atas Jacobian native | Paling cepat dan bisa dikendalikan penuh | Ribuan baris kode numerik baru dan risiko konvergensi; validasi lama |
| C | DC-OPF native (LP/QP scipy) saja | Sangat cepat | Tidak ada tegangan dan Q, padahal itu justru inti untuk pengguna distribusi |

Tahap 2 (VVO) memakai aliran daya native, karena tap dan langkah diskrit tidak didukung pemecah OPF pandapower. Metodenya dirancang di rencana tahap 2.

## 7. Tahap 1 secara rinci

### 7.1 Pemetaan

- Pembangkit (`gen`/`sgen`/`ext_grid` di pandapower) mendapat `controllable=True`, batas P/Q, dan `poly_cost`. Pembangkit mode Q `pf`/`qv`: Q ditetapkan dari keadaan model, P tetap dioptimalkan.
- Beban ZIP dipetakan sebagai daya konstan pada tegangan 1,0 pu (OPF06, dicatat).
- Pulau tanpa slack/jaringan luar atau tanpa pembangkit dilewati (OPF02).
- Batas tegangan per bus diambil dari opsi studi (seragam).

### 7.2 Biaya tipikal

Nilai ilustratif, bukan data pasar. Dicatat begitu di asumsi dan di Catatan-Desain. Pengguna dianjurkan mengisi data sendiri.

| Jenis | c1 (USD/MWh) | c2 | c0 |
|---|---|---|---|
| coal | 40 | 0 | 0 |
| gas | 70 | 0 | 0 |
| diesel | 200 | 0 | 0 |
| hydro | 5 | 0 | 0 |
| bio | 60 | 0 | 0 |
| solar, wind | 0 | 0 | 0 |
| import (jaringan luar) | 100 | 0 | 0 |
| other | 80 | 0 | 0 |

### 7.3 Verifikasi

- Dispatch hasil (P semua pembangkit, V setpoint pada AC) dijalankan dengan aliran daya native (slack menyerap selisih rugi).
- Tegangan, pembebanan, dan Q dibandingkan dengan batas (toleransi §4).
- DC-OPF hanya diverifikasi untuk pembebanan aktif (pendekatan DC), dan ini dicatat di asumsi.

### 7.4 Temuan

- OPF01 tidak layak, dengan petunjuk.
- OPF02 pulau dilewati.
- OPF03 biaya tipikal dipakai.
- OPF04 batas tipikal atau tidak ada rating.
- OPF05 BESS diabaikan.
- OPF06 penyederhanaan beban ZIP.
- OPF07 verifikasi gagal.
- OPF08 tidak konvergen.

Pembangun boleh menambah kode bila perlu, dengan nomor berikutnya.

## 8. Tahap 2 dan 3

Hanya garis besar (§2). Rinciannya dirancang di awal tahap masing-masing, berdasarkan apa yang dipelajari di tahap 1.

## 9. Tes dan validasi

- **IEEE 14:** biaya AC-OPF = 8.081,53 USD/jam dan DC-OPF = 7.642,59 (hasil MATPOWER yang dipublikasikan), toleransi relatif 1e-4.
- **IEEE 30 dan 118:** biaya, P pembangkit, dan LMP NUSAGRID (impor → model → OPF) sama dengan `runopp` pandapower pada jaringan hasil `from_mpc` berkas yang sama, toleransi relatif 1e-4. Ini menguji pemetaan dan impor biaya.
- **Konsistensi:** terapkan dispatch lalu jalankan aliran daya biasa; tidak ada pelanggaran di luar toleransi §4, dan biaya dispatch model sama dengan biaya OPF.
- **Tidak layak:** beban > total kapasitas memberi OPF01 dengan petunjuk itu. Batas tegangan 1,00–1,00 memberi OPF01, bukan hasil palsu.
- **Model tidak berubah:** sidik model sama sebelum dan sesudah studi.
- **Impor:** gencost model 1 dan 2, PMIN, pandapower poly/pwl cost. Ekspor-impor Excel bolak-balik mempertahankan field baru.
- **Antarmuka:** tidak memblok (selang ≤ 200 ms), batal ≤ 1 s, hasil usang saat model atau opsi berubah, undo "Terapkan dispatch".

## 10. Kinerja (diukur saat memakai listrik PLN)

- Model contoh, AC: ≤ 2 s.
- IEEE 118, AC: ≤ 5 s.
- spread_2000, DC: ≤ 10 s.
- spread_2000, AC: ≤ 120 s. Diukur di tugas pertama. Bila tidak tercapai, perancang memutuskan (pengguna diberi tahu) sebelum tugas antarmuka.

## 11. Diserahkan ke pembangun

- Tata letak halaman OPF di panel 380 px, mengikuti halaman kapasitas tampung.
- Cara menjalankan proses terpisah untuk batal (pola `spawn` yang sudah dipakai kapasitas tampung).
- Pengali kendala mana yang ditampilkan bila sangat banyak (bawaan: 50 teratas menurut nilai absolut).
- Teks temuan dan asumsi.

## 12. Ketetapan tambahan (hasil tinjauan pembangun; keputusan perancang)

1. **Q dan V hanya dioptimalkan pada pembangkit di bus slack dan bus PV** (yang di aliran daya menjadi `ext_grid`/`gen`). Pembangkit di bus PQ (`sgen`) memakai Q yang sama dengan aliran daya: Q = 0, atau Q dari `q_mode`. P-nya tetap dioptimalkan. "Terapkan dispatch" menulis `p` untuk semua pembangkit yang dioptimalkan, dan `vset` hanya untuk pembangkit bus slack/PV. Alasan: aliran daya biasa harus bisa mengulang hasil OPF.
2. **Batas atas P sama dengan aliran daya:** `mw × ketersediaan`, memakai faktor ketersediaan model (`AVAIL_DEFAULT` atau isian model). Pada "Jam dari profil", PLTS/PLTB memakai `mw × profil(t)`, sama dengan deret waktu. "Level tetap" memakai level dan ketersediaan yang sama dengan aliran daya; tidak ada isian baru.
3. **Perbandingan biaya dengan dispatch model** dihitung studi itu sendiri: aliran daya native dispatch model saat ini pada kondisi OPF yang sama, lalu biayanya dihitung. Hasil aliran daya yang tersimpan tidak dipakai.
4. **Keadaan tuas tetap:** tap OLTC dan langkah shunt diambil dari nilai tersimpan di model (`tap_pos`/langkah), dengan kendali tap/shunt dimatikan. Beban ZIP dihitung sebagai daya konstan. Verifikasi §7.3 memakai aturan yang sama. Uji konsistensi §9 berjalan di "Level tetap" pada level aliran daya, dengan kendali tap/shunt dimatikan. Asumsi halaman menyebut hal ini.
5. **Inisialisasi pemecah AC:** mulai dari hasil aliran daya (`init="pf"`). Bila tidak konvergen, ulangi dengan `flat`, lalu `dc`. Baru setelah ketiganya gagal, OPF08.
6. **Acuan uji IEEE:**
   - `from_mpc` pandapower butuh paket yang tidak terpasang. Acuannya dibangun dari `parse_mpc` NUSAGRID (diperluas untuk membaca `mpc.gencost`) lalu `pandapower.converter.pypower.from_ppc`, dengan BASE_KV = 0 diganti 138 kV seperti importer.
   - Ketiga kasus memakai batas tegangan 0,94/1,06, jadi uji IEEE menyetel batas studi 0,94–1,06.
   - Nilai acuan (USD/jam): case14 AC 8.081,53 / DC 7.642,59; case_ieee30 AC 8.906,14 / DC 8.343,40; case118 AC 129.660,69 (MATPOWER) / DC 125.947,88 (pandapower). Nilai AC 129.693,38 sebelumnya berasal dari acuan pandapower dengan slack tidak berkendali (tegangan slack ditahan 1,035 pu).
   - Kasus IEEE tidak punya RATE_A maupun PMIN. Impor `pmin` dan kendala termal diuji dengan fixture kecil sendiri.

## 13. Urutan pengerjaan

Tahap 1 → tahap 2 → tahap 3. Setiap tahap punya rencana dan cabang sendiri, dan digabung oleh pengguna lewat GitHub Desktop.

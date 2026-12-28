# Tindak lanjut proyek 4 (deret waktu) — rancangan

Disetujui pengguna 2026-12-28 ("ok lanjut, kerjakan semua tanpa tanya"). Dasar: daftar tindak lanjut di pesan akhir
tahap 3 (main 8ef4566).

## Maksud

Membersihkan hasil deret waktu dan aliran daya sebelum proyek 5 (kapasitas penampungan), yang akan banyak
menempatkan PLTS besar di bus berbeban ZIP dan memakai BESS. Tidak ada fitur baru bagi pengguna selain perilaku
yang lebih benar, satu temuan informasi baru (TS12), dan impor Excel yang lebih ramah.

## Sasaran

1. **PF15 palsu dari pandapower.** Pandapower menyimpan satu persentase ZIP per bus (rata-rata tanpa bobot atas
   beban di bus) dan mengalikannya ke beban bersih bus, yang sudah dikurangi injeksi sgen. Perbaikan di pembangunan
   jaringan pandapower (`engine/pp_pf._build`):
   - persentase ZIP semua beban di satu bus diganti persentase berbobot daya (P untuk bagian P, Q untuk bagian Q),
     sehingga rata-rata tanpa bobot sama dengan nilai berbobot; berlaku bila semua beban di bus itu bertanda sama,
     selain itu tetap seperti sekarang;
   - di bus yang punya bagian ZIP tidak nol, setiap sgen ditaruh di bus bantu bertegangan nominal sama yang
     tersambung lewat impedansi sangat kecil, sehingga ZIP hanya mengenai beban. Bus bantu tidak pernah tampil di
     hasil. Selisih tegangan pandapower dan native di bus seperti itu harus ≤ 1e-6 pu.
   Mesin native tidak berubah.
2. **Impor Excel kosongkan isian tahap 3 yang salah.** Baris pembangkit tidak lagi dibuang; isian yang membuat data
   BESS/mode Q tidak sah dikosongkan dengan peringatan yang menyebut kolomnya, lalu pembangkit masuk model.
3. **Target lembah > target puncak ditolak** sebagai data tidak sah (panel dan impor), sehingga TS09 palsu hilang.
4. **Satu urutan BESS per pulau.** BESS pangkas beban pulau diproses berurutan menurut model dalam satu urutan per
   pulau, apa pun targetnya; BESS pangkas cabang dalam satu urutan per cabang target. Setiap BESS melihat sisa beban
   atau aliran sesudah BESS sebelumnya. TS09 dicatat per BESS: jam ketika sisa akhir urutan melebihi target BESS itu.
5. **Arah aliran pada pangkas cabang.** Sisi BESS terhadap cabang target ditentukan dari topologi pulau (cabang
   dilepas, cari sisi yang terhubung ke bus BESS). Aliran diukur bertanda menuju sisi BESS: melebihi target → BESS
   membuang daya; berbalik (menjauhi sisi BESS) → BESS mengisi. Bila cabang di jaring tertutup (kedua ujung tetap
   terhubung tanpa cabang itu) dipakai besar aliran seperti sekarang dan muncul temuan info TS12. Target cabang
   trafo tiga belitan ("trafo3:ID") dikenali dan memakai aliran belitan HV.
6. **Q(V) lebih cepat dan dapat dibatalkan.**
   - Mesin native memasukkan kurva Q(V) langsung ke persamaan Newton (injeksi Q bergantung |V|, dengan turunannya
     di Jacobian), seperti beban ZIP, sehingga satu hitungan per pulau. Bila itu tidak konvergen, putaran luar lama
     dipakai sebagai cadangan.
   - Mesin pandapower tetap memakai putaran luar, tetapi mulai dari q hasil native, sehingga biasanya selesai dalam
     satu sampai tiga hitungan.
   - Pembatalan diperiksa di dalam putaran Q(V) dan di antara pulau, bukan hanya di antara jam.
7. **Catatan kecil yang murah:** kalimat README tentang pengelompokan BESS (kini urutan per pulau/cabang), dua baris
   kode terlalu panjang, `GEN_T3_KEYS` diturunkan dari daftar asalnya, pemetaan teks strategi BESS/mode Q di impor
   Excel memakai satu fungsi bantu, catatan "dipotong" profil harian hanya bila kurva hari itu terpotong.

## Bukan sasaran

Penyeimbangan SOC antar-BESS, optimasi dispatch, kapasitas penampungan, perubahan antarmuka selain teks temuan.

## Batasan

- Model tanpa data tahap 3 dan tanpa ZIP+sgen sebus memberi hasil identik dengan main (sidik uji yang ada tetap).
- Hasil native untuk Q(V) sama dengan putaran luar lama dalam toleransi `QV_TOL_MVAR` (0,01 Mvar).
- Kecepatan 8.760 jam tanpa data tahap 3 tidak melambat dibanding main; uji kecepatan dijalankan dengan listrik PLN.
- Uji tanpa internet dan tanpa registry.

## Pendekatan

- PF15: (A) bus bantu + ZIP berbobot [dipilih: tepat untuk semua tanda beban bersih]; (B) bagian Z sebagai shunt
  dan bagian I lewat penyesuaian persentase [ditolak: tidak mungkin bila 0 < beban bersih < bagian I]; (C) melewati
  cek silang di bus seperti itu [ditolak: pandapower juga mesin hitung].
- Q(V): (A) di dalam Newton native + putaran luar sebagai cadangan [dipilih]; (B) hanya redaman adaptif pada putaran
  luar [ditolak: tetap banyak hitungan per jam].

## Diserahkan ke pembangun

Bentuk impedansi bus bantu di pandapower (elemen impedance atau switch ber-z_ohm) asalkan syarat 1e-6 pu terpenuhi;
susunan field kasus untuk Q(V) native; nama fungsi bantu.

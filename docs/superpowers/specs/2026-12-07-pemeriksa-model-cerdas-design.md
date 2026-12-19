# Desain: Pemeriksa model cerdas (deteksi dan usulan perbaikan kesalahan input)

Tanggal: 7 Desember 2026. Status: menunggu persetujuan.
Dikerjakan sesudah tahap 1 proyek Aliran daya lengkap
(`2026-12-07-aliran-daya-lengkap-design.md`) dan sebelum tahap 2 (impor).

## 1. Maksud dan alasan

Data jaringan diisi manusia, jadi kesalahan input lazim terjadi. Contoh yang disebut pengguna:
- tegangan nominal salah;
- jenis kabel atau konduktor salah;
- trafo terpasang terbalik.

Kesalahan seperti ini membuat simulasi gagal atau, lebih berbahaya, membuat hasilnya salah tanpa ada yang
sadar.

Pengguna ingin aplikasi menemukan kesalahan itu dan memperbaikinya. Versi pertama yang dipilih pengguna
adalah **detektor cerdas di dalam aplikasi** dengan sifat berikut:
- bekerja offline dan gratis;
- hasilnya selalu sama;
- aman untuk data pelanggan.

Asisten percakapan berbasis Claude menyusul kemudian dan akan memakai detektor yang sama.

Ketiga contoh pengguna punya pola yang sama: satu data bertentangan dengan data lain yang tersambung
dengannya. Karena itu detektor mengumpulkan bukti dari tetangga untuk memutuskan data mana yang paling
mungkin salah, bukan sekadar melaporkan bahwa ada yang tidak cocok.

## 2. Kondisi sekarang

- `core/validate.py` punya aturan V01 sampai V12. `engine/convert.py` dan `postprocess.py` punya PF01
  sampai PF13 (bersama tambahan proyek 1). Keduanya memakai `Issue(sev, rule, msg, det, k, id, fix)`.
- Panel Temuan (`ui/right_panel.IssueRow`) menampilkan temuan dengan tombol perbaikan satu klik.
  `Document.apply_fix` menjalankannya sebagai satu perintah yang bisa di-undo.
- Beberapa perbaikan yang ada masih naif:
  - `kvToBus` selalu menyamakan tegangan saluran dengan bus di ujung `a`;
  - `toTrafo` membuat trafo 100 MVA dengan Vk 12,5 % tanpa bukti apa pun.
- Pustaka konduktor (`core/constants.CONDUCTORS`) baru berisi 4 jenis, tanpa kelas tegangan dan tanpa
  kapasitansi.
- Setelah proyek 1 tahap 1, trafo punya rating tegangan belitan (`kv_hv`, `kv_lv`) dan saluran memakai C.
  Keduanya dibutuhkan detektor.

## 3. Sasaran

1. Mendeteksi kesalahan input yang lazim, dimulai dari daftar di bagian 6. Setiap temuan menunjuk elemen
   yang paling mungkin salah.
2. Setiap temuan memuat:
   - **bukti**: data tetangga yang dipakai, dalam kalimat;
   - **tingkat keyakinan**: tinggi, sedang, atau rendah;
   - **usulan perbaikan** beserta dampaknya: nilai lama → baru, dan elemen lain yang ikut berubah.
3. Saat aliran daya tidak konvergen, memberi daftar penyebab yang paling mungkin, berurutan dari yang
   paling kuat.
4. Perbaikan selalu atas persetujuan engineer:
   - per temuan; atau
   - sekaligus lewat "Perbaiki semua yang berkeyakinan tinggi".

   Keduanya berupa satu perintah yang bisa di-undo dan tercatat di riwayat.
5. Temuan yang memang disengaja dapat diabaikan, dan pilihan itu tersimpan di model.

## 4. Bukan sasaran

- Asisten percakapan atau model bahasa (Claude). Itu proyek terpisah sesudah ini.
- Model machine learning yang dilatih dari data. Belum ada kumpulan data kesalahan, dan hasilnya sulit
  dijelaskan.
- Perbaikan otomatis tanpa persetujuan.
- Pemeriksaan data hubung singkat, proteksi, dan dinamik. Masing-masing ditambahkan oleh proyeknya
  sendiri, memakai kerangka yang sama.

## 5. Anti-sasaran

Hasil berikut dianggap gagal meskipun fiturnya jalan:
- **Banjir temuan palsu.** Model contoh dan kasus IEEE yang benar tidak boleh memunculkan temuan
  berkeyakinan sedang atau tinggi. Pengguna yang dibanjiri peringatan akan berhenti membacanya.
- **Perbaikan yang mengubah data tanpa terlihat.** Ini termasuk perbaikan "massal" yang tidak
  menampilkan daftar perubahannya.
- **Usulan yang salah tetapi berkeyakinan tinggi.** Lebih baik keyakinan rendah daripada yakin tetapi
  keliru.
- **Pemeriksaan yang membuat penyuntingan terasa lambat.** Batasnya: model 2.000 bus ≤ 150 ms per
  pemeriksaan penuh.

## 6. Detektor versi pertama

Kode temuan baru berawalan `DG`. Batas angka di bawah adalah nilai awal dan disimpan di satu tempat
(`Thresholds`) supaya mudah disetel.

| Kode | Kesalahan | Bukti yang dipakai | Usulan perbaikan |
|---|---|---|---|
| DG01 | Tegangan nominal bus salah | Tegangan saluran yang masuk ke bus, tegangan bus di ujung lain saluran itu, dan rating belitan trafo yang tersambung. Setiap sumber memberi satu suara. Bus dianggap salah bila mayoritas jelas tidak sama dengan kV bus. | Ubah kV bus ke nilai mayoritas |
| DG02 | Tegangan saluran salah | kV kedua bus ujung dan saluran sejajar di jalur yang sama. Menggantikan perbaikan naif `kvToBus`: yang diubah adalah pihak minoritas, bisa saluran atau salah satu bus. | Ubah kV saluran, atau tunjuk ke DG01 bila busnya yang salah |
| DG03 | Saluran seharusnya trafo | Dua bus berbeda tegangan tersambung oleh saluran, dan kedua kV bus didukung tetangganya masing-masing. Menggantikan `toTrafo`: MVA dan Vk diusulkan dari trafo lain dengan pasangan tegangan yang sama di model, atau dari nilai tipikal yang ditandai. | Ganti dengan trafo |
| DG04 | Konduktor tidak cocok dengan kelas tegangan | Pustaka konduktor yang diperluas mencatat rentang tegangan setiap jenis. Contoh: kabel 20 kV dipasang di saluran 150 kV. | Usulkan konduktor yang paling sering dipakai di model pada kV itu, atau yang lazim dari pustaka |
| DG05 | Parameter tidak cocok dengan konduktornya | R, X, atau C menyimpang lebih dari ±25 % dari nilai pustaka konduktor yang dipilih. | Isi dari pustaka, atau ganti konduktor yang parameternya cocok (bila ada yang cocok ≤ 5 %) |
| DG06 | Salah satuan atau salah skala | Nilai tepat sekitar 10³, 10⁻³, 10², atau 10⁻² kali dari kisaran wajar untuk jenis dan kelas tegangannya. Contoh: R total saluran diisi sebagai R per km; MW diisi kW; panjang dalam meter; Vk 0,125 padahal 12,5 %; faktor daya 90. | Kalikan atau bagi dengan faktor skalanya |
| DG07 | Panjang saluran tidak masuk akal | Bila kedua bus punya koordinat: panjang < 0,95 × jarak garis lurus (mustahil), atau > 2,5 × jarak (mencurigakan). | Usulkan panjang = 1,15 × jarak, keyakinan rendah |
| DG08 | Rating tidak cocok dengan konduktor | Rating MVA dibandingkan dengan kemampuan hantar arus konduktor × kV × √3 × sirkuit. Menyimpang lebih dari 2 kali. | Isi dari konduktor |
| DG09 | Trafo terbalik | `kv_hv` cocok dengan bus di ujung "ke", dan `kv_lv` cocok dengan bus di ujung "dari", padahal model menyatakan sebaliknya. Atau `kv_hv` lebih kecil dari `kv_lv`. Juga trafo pembangkit yang sisi tingginya menghadap ke pembangkit. | Tukar sisi atau tukar rating |
| DG10 | Data trafo di luar kisaran | Vk di luar 4–20 % untuk kelas MVA-nya, atau Vkr ≥ Vk. | Lihat DG06 bila polanya skala |
| DG11 | Diagnosis tidak konvergen | Hanya berjalan setelah PF07. Lihat bagian 7. | Daftar penyebab dengan tautan ke elemen |

Kisaran wajar per jenis dan kelas tegangan disimpan sebagai data (`core/plausible.py` atau berkas data),
bersama sumbernya. Rentang di pustaka konduktor dan kisaran wajar bersifat global, mencakup kelas tegangan
umum IEC dan ANSI, bukan hanya kelas PLN.

### Tingkat keyakinan

- **Tinggi**: bukti saling menguatkan dan tidak ada bukti yang bertentangan. Contoh: semua 3 saluran dan
  kedua bus tetangga menunjuk 20 kV.
- **Sedang**: mayoritas jelas, tetapi ada bukti yang bertentangan atau buktinya sedikit.
- **Rendah**: hanya satu sumber bukti, atau ada dua kemungkinan yang sama kuat. Temuan berkeyakinan
  rendah tidak ikut "Perbaiki semua".

Aturan pemberian keyakinan per detektor ditulis bersama detektornya dan diuji (bagian 10).

### Saling terkait

Bila satu bus salah kV, saluran-salurannya juga akan memunculkan DG02. Detektor dijalankan berurutan:
akar masalah lebih dulu (DG01, DG09), lalu turunannya. Temuan turunan yang dijelaskan oleh akar masalah
digabung ke temuan akarnya ("juga menjelaskan: L-03, L-07"), tidak ditampilkan terpisah.

## 7. Diagnosis saat tidak konvergen (DG11)

Setelah perhitungan gagal, pemeriksa melakukan langkah berikut, dalam batas waktu ≤ 10 detik untuk
model 2.000 bus:

1. Menjalankan semua detektor data pada pulau yang gagal. Temuan berkeyakinan tinggi di pulau itu
   ditampilkan sebagai penyebab pertama.
2. **Uji beban bertahap.** Menghitung pada 75, 50, dan 25 % tingkat beban.
   - Bila berhasil pada tingkat yang lebih rendah, penyebabnya beban melampaui kemampuan jaringan
     (tegangan runtuh). Pemeriksa melaporkan tingkat tertinggi yang masih konvergen dan bus dengan
     tegangan terendah di tingkat itu.
   - Bila gagal bahkan pada 25 %, penyebabnya lebih mungkin data atau topologi.
3. **Uji tanpa kontrol.** Menghitung ulang tanpa batas Q, OLTC, dan shunt terkendali. Bila berhasil,
   penyebabnya kontrol, misalnya batas Q terlalu sempit atau pita OLTC terlalu sempit.
4. **Bus tersangka.** Bus dengan galat terbesar (sudah tersedia dari solver) beserta elemen di sekitarnya
   dalam dua langkah topologi diperiksa terhadap nilai ekstrem:
   - impedansi nyaris nol atau sangat besar;
   - tap di ujung rentang;
   - beban sangat besar dibanding rating cabang yang memasoknya.

Hasilnya adalah daftar penyebab, masing-masing dengan bukti dan tautan ke elemennya. Tidak ada perbaikan
otomatis untuk diagnosis ini, kecuali yang berasal dari detektor data.

## 8. Kapan pemeriksa berjalan

| Saat | Detektor | Catatan |
|---|---|---|
| Setiap model berubah | DG01–DG10 | Tertunda 300 ms setelah suntingan terakhir, di utas yang sama. Bila waktunya melampaui batas, dipindah ke latar (keputusan pembangun). |
| Setelah impor | DG01–DG10 | Ringkasan di dialog hasil impor: jumlah temuan per keyakinan, dengan tombol untuk membuka panel Temuan. |
| Setelah aliran daya gagal | DG11 | Muncul di halaman hasil dan banner. |

## 9. Antarmuka

Baris temuan (`IssueRow`) diperluas:

```
┌──────────────────────────────────────────────────────┐
│ ▲ Bus GI Sanggau tercatat 150 kV, tetangganya 20 kV   │
│   Keyakinan tinggi                                    │
│   ▸ Bukti (4)                                          │
│     · 3 saluran ke bus ini bertegangan 20 kV           │
│     · Bus di ujung lainnya (SGG-1, SGG-2, SGG-3) 20 kV │
│     · Tidak ada trafo di bus ini                       │
│   Juga menjelaskan: L-12, L-13, L-14                    │
│ [DG01] [SGG]        [Abaikan]  [Ubah ke 20 kV]          │
└──────────────────────────────────────────────────────┘
```

Elemen baru di baris temuan:
- Bagian bukti terlipat secara bawaan.
- Tombol perbaikan menyebut nilai barunya.
- "Abaikan" menyimpan pengecualian, berupa kode temuan dan id elemen, di model (lembar Info atau lembar
  baru "Pengecualian" pada `.xlsx`). Temuan yang diabaikan bisa dilihat dan dipulihkan lewat filter
  "Diabaikan" di panel Temuan.

Kepala panel Temuan mendapat tombol "Perbaiki semua yang berkeyakinan tinggi (n)". Tombol ini membuka
dialog konfirmasi berisi daftar semua perubahan (elemen, kolom, nilai lama → baru). Semua perubahan
diterapkan sebagai satu perintah undo.

Tanda di kanvas tetap memakai sistem tanda temuan yang ada (✖/▲). Tidak ada tanda baru.

## 10. Tes

1. **Korpus kesalahan sisipan.** Model contoh dan kasus IEEE (setelah tahap 2 proyek 1 tersedia) diberi
   kesalahan secara terprogram, satu jenis per kasus:
   - kV bus diganti;
   - kV saluran diganti;
   - konduktor ditukar;
   - R dikali 1.000;
   - panjang dalam meter;
   - trafo ditukar ujungnya;
   - Vk 0,125;
   - dan seterusnya.

   Setiap kasus harus terdeteksi oleh detektor yang benar, menunjuk elemen yang benar, dan perbaikan yang
   diusulkan harus mengembalikan nilai aslinya.
2. **Gerbang temuan palsu.** Model contoh dan kasus IEEE yang benar tidak memunculkan temuan DG
   berkeyakinan sedang atau tinggi.
3. **Keyakinan.** Kasus dengan bukti yang bertentangan menghasilkan keyakinan rendah, bukan tinggi.
4. **Perbaikan massal.** Satu perintah undo mengembalikan semuanya. Temuan berkeyakinan rendah tidak ikut.
5. **Abaikan.** Pengecualian bertahan setelah simpan dan buka ulang. Temuan muncul lagi bila datanya
   berubah, sehingga pengecualian berlaku untuk nilai yang diabaikan saja.
6. **Diagnosis tidak konvergen.** Kasus beban berlebih menghasilkan penyebab "beban melampaui kemampuan
   jaringan" beserta tingkat beban tertinggi yang masih konvergen. Kasus impedansi nyaris nol menunjuk
   cabangnya.
7. **Kinerja.** Pemeriksaan penuh pada model 2.000 bus ≤ 150 ms.

## 11. Diserahkan ke pembangun

- Isi pustaka konduktor yang diperluas dan tabel kisaran wajar, dengan sumber tertulis. Minimal mencakup
  kelas 0,4 / 11 / 13,8 / 20 / 33 / 34,5 / 66 / 69 / 110 / 132 / 138 / 150 / 220 / 230 / 275 / 345 /
  380 / 400 / 500 kV, dan jenis ACSR, AAAC, serta kabel XLPE yang lazim.
- Struktur kode: modul detektor (misalnya `core/diagnose.py`) dengan satu fungsi per detektor yang
  mengembalikan temuan beserta bukti. Pembangun boleh memilih bentuknya.
- Cara `Issue` diperluas untuk bukti, keyakinan, perbaikan dengan nilai, dan "juga menjelaskan", tanpa
  merusak pemakai `Issue` yang ada (misalnya kolom opsional).
- Bentuk persis dialog konfirmasi perbaikan massal.
- Apakah aturan V lama yang tumpang tindih (V03 dan perbaikannya) dihapus atau dialihkan ke DG02/DG03.
  Usul saya: dialihkan, sehingga kode V03 tetap muncul tetapi perbaikannya memakai logika baru.

## 12. Keputusan yang saya ambil sendiri (perlu dicek pengguna)

- Pengecualian "Abaikan" disimpan di dalam model, sehingga berlaku untuk semua orang yang membuka model
  itu.
- Temuan berkeyakinan rendah tetap ditampilkan, tetapi tidak ikut perbaikan massal.
- Diagnosis tidak konvergen tidak memperbaiki apa pun secara otomatis. Ia hanya menunjuk penyebab.
- Pustaka konduktor dan kisaran wajar dibuat global, bukan hanya kelas tegangan PLN.

## 13. Ketetapan tambahan (hasil tinjauan pembangun)

1. **Bentuk perbaikan.**
   - Perbaikan baru berupa daftar perubahan yang bisa diserialisasi, bukan fungsi tertutup (closure):
     - `(kind, id, kolom, nilai lama, nilai baru)` untuk mengubah satu nilai;
     - tambah elemen;
     - hapus elemen.
   - `Document` mendapat satu cara umum untuk menerapkan daftar itu sebagai satu perintah undo.
   - Sebelum diterapkan, setiap nilai lama dicocokkan dengan model. Bila model sudah berubah, perbaikan
     ditolak dan temuan dihitung ulang.
   - `Fix(key, label)` yang lama tetap berjalan untuk aturan V dan PF yang ada.
2. **Identitas "Abaikan".**
   - Kuncinya: kode temuan + id elemen + nilai kolom yang diperiksa pada elemen itu saat diabaikan.
   - Kunci ini tidak memakai bukti tetangga. Jadi temuan baru muncul lagi bila data elemen itu sendiri
     berubah, bukan karena tetangganya berubah.
3. **Gerbang temuan palsu.**
   - Untuk penyerahan ini, gerbang wajib lulus pada model contoh. Batas angka disetel sampai lulus,
     tanpa mengorbankan tes korpus kesalahan.
   - Kasus IEEE ditambahkan ke gerbang begitu tahap 2 proyek 1 selesai. Bila ada yang gagal, angkanya
     disetel ulang di sana.
4. **Data.**
   - Koordinat bus bersifat opsional. DG07 hanya berjalan bila kedua bus punya koordinat.
   - Pustaka konduktor dan kisaran wajar dibuat pembangun sebaik mungkin, dengan sumber tertulis per baris.
   - Tabelnya ditinjau pengguna, seorang engineer sistem tenaga, sebelum digabung.
5. **Excel.**
   - Lembar baru "Pengecualian" dan kolom pustaka konduktor bersifat opsional. File lama tanpa lembar
     itu tetap terbuka, dan tes bolak-balik simpan/buka diperluas.
   - `kv_hv` dan `kv_lv` berasal dari proyek 1 tahap 1. Karena itu proyek ini memang dimulai sesudah
     tahap tersebut.
6. **V03.** Kode dan teks pesan V03 tetap sama. Hanya perbaikannya yang memakai logika DG02/DG03.
   Perbaikan `toTrafo` di V03 juga dialihkan dengan cara yang sama.
7. **Masukan DG11.**
   - Hasil aliran daya sudah membawa bus tersangka (`RawSolution.suspect`).
   - Uji beban bertahap dan uji tanpa kontrol memanggil `run_power_flow` dengan opsi `level` dan opsi
     kontrol dari proyek 1.
   - Diagnosis berjalan di latar dengan tombol batal. Bila batas 10 detik habis, langkah yang belum
     selesai dilaporkan sebagai "tidak sempat diperiksa".

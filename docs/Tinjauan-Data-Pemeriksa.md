# Lembar tinjauan data pemeriksa model

**Status (2026-12-15): diterima sebagai data tipikal sementara.** Atas keputusan pengguna, angka di
`nusagrid/core/plausible.py` dipakai sebagai data tipikal dulu dan disesuaikan bila ada data katalog atau lapangan.
Syarat spesifikasi §13.4 dipenuhi dengan keputusan ini. Angka disusun dari katalog dan buku teks tipikal. Centang baris
yang sudah Anda cocokkan dengan sumber, atau tulis angka pengganti di kolom catatan.

Tanda ⚠ = baris yang menurut pemeriksaan ulang saya paling mungkin keliru.

## 1. Pustaka konduktor (`LIBRARY`)

Dampak: DG04/DG05 mencocokkan R dan X saluran dengan baris ini; DG08 membandingkan rating saluran dengan
`√3 · kV · amp`. Ambang DG08 adalah 2×, jadi kesalahan arus di bawah ±50 % tidak memicu temuan palsu.

| ✓ | id | R (Ω/km) | X (Ω/km) | C (nF/km) | Arus (A) | kV | Catatan |
|---|---|---|---|---|---|---|---|
| ☐ | hawk | 0,119 | 0,397 | 9,0 | 800 | 66–170 | Arus 800 A dianggap pada 100 °C; katalog pada 75 °C sekitar 660 A |
| ☐ | dove ⚠ | 0,19 | 0,41 | 8,5 | 520 | 20–150 | ACSR Dove asli berukuran 556,5 kcmil (±282 mm² Al) dengan R sekitar 0,10 Ω/km; angka 0,19 setara 150/25 mm². **Sudah dikerjakan:** nama ditampilkan "ACSR 150/25 (kode dove)", kode `dove` tetap supaya berkas lama terbaca. Bila Anda ingin baris Dove asli, kirimkan R/X/C/arusnya untuk ditambahkan dengan kode baru |
| ☐ | zebra ⚠ | 0,033 | 0,32 | 11,5 | 1250 | 220–275 | Berkas 2 (label di aplikasi dibetulkan dari "4x" menjadi "2x", sesuai R). Arus 1250 A dipertahankan karena terkunci ke rating 500 MVA model contoh; tipikal 2 × ±900 A = 1800 A |
| ☐ | xlpe | 0,027 | 0,13 | 180 | 850 | 110–170 | IEC 60228 Al 1000 mm²: R20 0,0291 |
| ☐ | xlpe-lv-150 | 0,206 | 0,08 | – | 270 | 0,2–1 | |
| ☐ | aaac-lv-150 | 0,219 | 0,33 | – | 380 | 0,2–1 | |
| ☐ | aaac-150 | 0,219 | 0,35 | 9,5 | 400 | 6–36 | |
| ☐ | aaac-240 | 0,137 | 0,34 | 10,0 | 530 | 6–36 | |
| ☐ | xlpe-mv-240 | 0,125 | 0,10 | 300 | 360 | 6–24 | |
| ☐ | xlpe-mv-300 | 0,100 | 0,11 | 270 | 400 | 24–36 | |
| ☐ | xlpe-66-630 | 0,0469 | 0,12 | 190 | 650 | 36–72,5 | |
| ☐ | xlpe-220-1600 | 0,0113 | 0,11 | 200 | 1100 | 170–300 | |
| ☐ | acsr-zebra-3b | 0,0225 | 0,29 | 12,5 | 2700 | 300–420 | Disesuaikan ke tipikal 3 × ±900 A (sebelumnya 2400) |
| ☐ | acsr-zebra-4b | 0,0168 | 0,265 | 13,5 | 3600 | 420–550 | Disesuaikan ke tipikal 4 × ±900 A (sebelumnya 2900) |
| ☐ | xlpe-500-2500 | 0,0072 | 0,10 | 170 | 1300 | 300–550 | |

R pada 20 °C untuk kabel (IEC 60228) dan AAAC (resistivitas 6201) sudah saya cocokkan ulang dan konsisten.

## 2. Kisaran wajar per kelas tegangan

Dampak: DG06 melaporkan nilai di luar kisaran. Bila nilainya 10 kali atau lebih di luar kisaran, DG06 juga
mengusulkan faktor salah satuan. Kisaran yang terlalu sempit menimbulkan catatan palsu. Kisaran yang terlalu lebar
membuat salah ketik lolos.

| Kelas (kV) | Beban MW | Panjang saluran (km) | Vk trafo (%) | R (Ω/km) | X (Ω/km) |
|---|---|---|---|---|---|
| 0,4 | 0,0005–1 | 0,01–5 | 2–8 | 0,04–2,0 | 0,05–0,5 |
| 11 | 0,01–30 | 0,05–50 | 3–10 | 0,05–1,5 | 0,07–0,5 |
| 20 | 0,05–60 | 0,05–80 | 3–10 | 0,04–1,2 | 0,07–0,5 |
| 33 | 0,1–100 | 0,1–100 | 4–12 | 0,03–1,0 | 0,07–0,5 |
| 66 | 0,5–200 | 0,1–150 | 5–16 | 0,02–0,8 | 0,08–0,5 |
| 110 | 1–400 | 0,5–250 | 6–20 | 0,015–0,6 | 0,08–0,5 |
| 150 | 1–800 | 0,5–300 | 6–20 | 0,01–0,5 | 0,08–0,5 |
| 220 | 5–1500 | 1–400 | 8–25 | 0,008–0,3 | 0,08–0,5 |
| 275 | 5–1500 | 1–500 | 8–25 | 0,005–0,25 | 0,08–0,5 |
| 400 | 20–3000 | 5–700 | 8–25 | 0,004–0,15 | 0,07–0,4 |
| 500 | 20–3000 | 5–800 | 8–25 | 0,003–0,1 | 0,07–0,4 |

Pertanyaan yang perlu Anda jawab:
- **Beban MW 20 kV, batas atas 60 MW.** Apakah wajar untuk satu bus GH atau penyulang di sistem Anda?
- **Panjang saluran 20 kV, batas atas 80 km.** Penyulang pedesaan di luar Jawa bisa lebih panjang bila dimodelkan
  sebagai satu saluran.
- **Kisaran yang sama untuk semua kelas:** faktor daya 0,5–1,0, kV bus 0,2–800 kV (IEC 60038), dan C 5 nF/km sampai
  batas atas per kelas.

Batas bawah beban MW dan panjang saluran sengaja tidak dilaporkan bila nilainya hanya sedikit di bawah batas
(beban kecil dan gawang pendek itu biasa).

## 3. Cara mengubah

Ubah angka di `nusagrid/core/plausible.py`, lalu jalankan:

```
.venv\Scripts\python -m pytest tests\test_plausible.py tests\test_diagnose.py tests\test_diagnose_fuzz.py -q
```

Tes yang gagal setelah perubahan kisaran biasanya menandai temuan yang memang ikut berubah. Kirimkan angka
pengganti ke saya bila ingin saya yang memperbarui tabel dan tesnya.

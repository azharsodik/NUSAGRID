"""Uji mutasi untuk logika hasil per elemen (alat pengembang).

Tiap mutasi mengubah satu potong kode pada SALINAN proyek di folder sementara (proyek asli tidak disentuh), menjalankan
tes yang relevan, lalu mencatat apakah ada tes yang gagal ("killed") atau semuanya tetap lolos ("survived"). Mutasi
yang lolos berarti tes belum menjaga perilaku itu, atau mutasinya setara dengan kode asli. Daftar mutasi memuat
logika yang paling mudah salah tanpa terlihat: urutan status, arah panah, pemilihan bus terparah pada lokasi, letak
kolom hasil, sidik model yang tidak peka tata letak, penentu hasil usang, penempat label, serta rincian hasil pada
panel properti (arah daya reaktif, batas tahun beroperasi dan pensiun, spanduk elemen tanpa hasil, dan kunci
penggambaran ulang), dan ekspor hasil ke Excel dan CSV. Mutasi panel properti hanya menjalankan tes bagian itu
(UI_RES), supaya tiap jalan singkat.

Pemakaian, dari folder proyek:

    python tools/mutation_overlay.py              semua mutasi (sekitar 16 menit)
    python tools/mutation_overlay.py E04 U21      hanya yang disebut
    python tools/mutation_overlay.py --list       daftar kode dan keterangan

Kode keluar 0 bila setiap mutasi mati atau lolos tetapi sudah tercatat setara (EXPECTED_SURVIVORS); 1 bila ada yang
lolos tanpa catatan; 2 bila potongan kode yang dimutasi tidak ditemukan (kode berubah, perbarui daftar ini).

Dua jebakan yang sudah pernah terjadi dan ditangani di sini:
  - Bytecode lama: dua mutasi berukuran sama pada berkas yang sama dalam detik yang sama dapat memakai .pyc milik
    mutasi sebelumnya, sehingga tes tampak gagal atau lolos secara keliru. Tiap jalan memakai PYTHONPYCACHEPREFIX baru.
  - Mutasi yang menyebut bidang atau nama yang tidak ada setara dengan kode asli. Periksa nama pada model
    (`dataclasses.fields`) sebelum menulis mutasi baru.
Kolom terakhir keluaran adalah jenis galat tes pertama yang gagal. Selain AssertionError, periksa bahwa mutan masih dapat
diimpor dan tidak sekadar membuat galat sintaks atau nama.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _tests_after(path: str, marker: str) -> list:
    """Simpul uji `berkas::nama` untuk fungsi tes yang ditulis setelah baris penanda (`# ---- ...`) pada berkas tes.

    Mutasi pada bagian panel properti cukup dijaga tes bagian itu; menjalankan seluruh berkas antarmuka hanya
    memperlambat tiap mutasi. Gagal dengan jelas bila penanda hilang atau kosong, bukan diam-diam menjalankan nol tes.
    """
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    start = next((n for n, line in enumerate(lines) if line.startswith("# ---") and marker in line), None)
    if start is None:
        raise SystemExit(f"penanda tidak ditemukan pada {path}: {marker}")
    names = [m.group(1) for line in lines[start:] if (m := re.match(r"def (test_\w+)\(", line))]
    if not names:
        raise SystemExit(f"tidak ada tes setelah penanda pada {path}: {marker}")
    return [f"{path}::{n}" for n in names]


ENG = ["tests/test_engine_overlay.py"]
UI = ["tests/test_ui_overlay.py"]
UI_RES = _tests_after("tests/test_ui_overlay.py", "bagian Hasil aliran daya pada panel properti")
EXP = ["tests/test_engine_export.py"]
UI_EXP = ["tests/test_ui_result_export.py", "tests/test_ui.py::test_popover_switch_import_to_export_keeps_full_height"]
X = "nusagrid/engine/export.py"
FA = "nusagrid/ui/file_actions.py"
MW = "nusagrid/ui/main_window.py"

# Mutasi yang lolos dan sudah diperiksa: kode bermutasi tidak mengubah apa pun yang dapat diamati pada tiga varian
# contoh maupun pada 30 tata letak padat, atau hasilnya lebih baik. Disimpan bersama alasannya.
EXPECTED_SURVIVORS = {
    "U21": "calon label bus yang menonjol hanya menghapus irisan 1 sampai 7 px persegi pada STG dan G-14 (alat tools/probe_label_overlap.py "
    "menunjukkannya); tes memberi toleransi 12 px persegi untuk butir selain label, jadi tidak terlihat oleh tes",
}


@dataclass(frozen=True)
class Mutation:
    code: str
    text: str
    path: str  # relatif terhadap folder proyek
    old: str  # harus muncul tepat satu kali
    new: str
    tests: list


MUTATIONS = [
    Mutation('E01', 'worst memakai min', 'nusagrid/engine/overlay.py',
             'return max(statuses, key=lambda s: RANK.get(s, 0), default="ok")',
             'return min(statuses, key=lambda s: RANK.get(s, 0), default="ok")', ENG),
    Mutation('E02', 'RANK caution/alarm tertukar', 'nusagrid/engine/overlay.py',
             'RANK = {"ok": 0, "caution": 1, "alarm": 2}',
             'RANK = {"ok": 0, "caution": 2, "alarm": 1}', ENG),
    Mutation('E03', 'status bus mengabaikan temuan', 'nusagrid/engine/overlay.py',
             'return worst(b.status, self.level("bus", bus_id))',
             'return b.status', ENG),
    Mutation('E04', 'status cabang mengabaikan temuan', 'nusagrid/engine/overlay.py',
             'return None if br is None else worst(br.status, self.level(kind, ident))',
             'return None if br is None else br.status', ENG),
    Mutation('E05', 'arah daya terbalik', 'nusagrid/engine/overlay.py',
             'fwd = br.p_from_mw >= br.p_to_mw\n        flow',
             'fwd = br.p_from_mw < br.p_to_mw\n        flow', ENG),
    Mutation('E06', 'daya kirim memakai min', 'nusagrid/engine/overlay.py',
             'send = max(br.p_from_mw, br.p_to_mw)  #',
             'send = min(br.p_from_mw, br.p_to_mw)  #', ENG),
    Mutation('E07', 'lokasi memilih bus teringan', 'nusagrid/engine/overlay.py',
             'bid, t = max(tags, key=severity)',
             'bid, t = min(tags, key=severity)', ENG),
    Mutation('E08', 'lokasi tanpa kode bus', 'nusagrid/engine/overlay.py',
             'prefix = f"{code(bid)} " if len(bus_ids) > 1 else ""',
             'prefix = ""', ENG),
    Mutation('E09', 'kolom hasil di ujung tabel', 'nusagrid/engine/overlay.py',
             'return base[:-1] + extra + base[-1:]',
             'return base + extra', ENG),
    Mutation('E10', 'kolom hasil muncul tanpa hasil', 'nusagrid/engine/overlay.py',
             'if overlay is None or not extra:',
             'if not extra:', ENG + UI),
    Mutation('E11', 'sel tegangan tanpa tanda status', 'nusagrid/engine/overlay.py',
             'else _marked(b.status, fm(b.vm_pu, 3))',
             'else fm(b.vm_pu, 3)', ENG),
    Mutation('E12', 'daya selalu tanpa desimal', 'nusagrid/engine/overlay.py',
             'return fm(abs(v), 0 if abs(v) >= 10 else 1)',
             'return fm(abs(v), 0)', ENG),
    Mutation('E13', 'nada caution/alarm tertukar', 'nusagrid/engine/overlay.py',
             'TONE = {"ok": "", "caution": "ca", "alarm": "al"}',
             'TONE = {"ok": "", "caution": "al", "alarm": "ca"}', ENG),
    Mutation('E14', 'catatan tabel salah skala beban', 'nusagrid/engine/overlay.py',
             'fm(level * 100, 0)',
             'fm(level, 0)', ENG),
    Mutation('E15', 'temuan menimpa tingkat', 'nusagrid/engine/overlay.py',
             'self.levels[key] = worst(self.levels.get(key, "ok"), i.sev)',
             'self.levels[key] = i.sev', ENG),
    Mutation('E16', 'temuan waspada diabaikan', 'nusagrid/engine/overlay.py',
             'if i.sev in ("alarm", "caution"):',
             'if i.sev in ("alarm",):', ENG),
    Mutation('E17', 'bus tak terhitung tanpa status', 'nusagrid/engine/overlay.py',
             'return "alarm" if bus_id in self.result.unsolved_buses else None',
             'return None', ENG),
    Mutation('E18', 'label ringkas peta memakai aliran', 'nusagrid/engine/overlay.py',
             'short = f"{fm(br.loading_pct, 0)} %"',
             'short = flow', ENG + UI),
    Mutation('E19', 'sel muat satu desimal jadi nol', 'nusagrid/engine/overlay.py',
             'return _marked(br.status, fm(br.loading_pct, 1))',
             'return _marked(br.status, fm(br.loading_pct, 0))', ENG),
    Mutation('E20', 'sel P pembangkit tanpa desimal', 'nusagrid/engine/overlay.py',
             'else fm(_gen_res(c, e).p_mw, 1)',
             'else fm(_gen_res(c, e).p_mw, 0)', ENG),
    Mutation('E21', 'nada sel muat dihapus', 'nusagrid/engine/overlay.py',
             'sort=_num_sort(get, "loading_pct"), tone=_tone(get)),',
             'sort=_num_sort(get, "loading_pct")),', ENG),
    Mutation('E22', 'urut P saluran memakai teks', 'nusagrid/engine/overlay.py',
             'sort=lambda e, c: (lambda br: None if br is None else abs(_send(br)))(get(c, e))),',
             'sort=lambda e, c: (lambda br: None if br is None else str(round(_send(br), 1)))(get(c, e))),', ENG + UI),
    Mutation('E23', 'catatan stale hilang', 'nusagrid/engine/overlay.py',
             'if status == "stale":\n        return "Kolom hasil aliran daya disembunyikan',
             'if status == "none":\n        return "Kolom hasil aliran daya disembunyikan', ENG),
    # ---- rincian hasil per elemen (Overlay.detail) dan arah daya reaktif
    Mutation('E24', 'reaktif selalu dari ujung pertama', 'nusagrid/engine/overlay.py',
             'q = br.q_from_mvar if fwd else br.q_to_mvar',
             'q = br.q_from_mvar', ENG),
    Mutation('E25', 'reaktif negatif tidak membalik arah', 'nusagrid/engine/overlay.py',
             'if q < -0.05:\n        a, b = b, a',
             'if False:\n        a, b = b, a', ENG),
    Mutation('E26', 'reaktif nol sedikit negatif ikut membalik', 'nusagrid/engine/overlay.py',
             'if q < -0.05:',
             'if q < 0:', ENG),
    Mutation('E27', 'ambang pembalikan reaktif terlalu besar', 'nusagrid/engine/overlay.py',
             'if q < -0.05:',
             'if q < -0.5:', ENG),
    Mutation('E28', 'reaktif positif yang membalik arah', 'nusagrid/engine/overlay.py',
             'if q < -0.05:',
             'if q > 0.05:', ENG),
    Mutation('E29', 'besar reaktif bertanda', 'nusagrid/engine/overlay.py',
             'return abs(q), a, b',
             'return q, a, b', ENG),
    Mutation('E30', 'arah reaktif memakai arah aktif terbalik', 'nusagrid/engine/overlay.py',
             'fwd = br.p_from_mw >= br.p_to_mw\n    q = br.q_from_mvar',
             'fwd = br.p_from_mw < br.p_to_mw\n    q = br.q_from_mvar', ENG),
    Mutation('E31', 'tooltip reaktif searah daya aktif', 'nusagrid/engine/overlay.py',
             'Mvar, dari {code(qa)} ke {code(qb)}"',
             'Mvar, dari {code(a)} ke {code(b)}"', ENG),
    Mutation('E32', 'beban dan kapasitor mendapat rincian', 'nusagrid/engine/overlay.py',
             'if kind not in DETAIL_KINDS:\n            return None',
             'if False:\n            return None', ENG),
    Mutation('E33', 'catatan rincian salah skala beban', 'nusagrid/engine/overlay.py',
             'beban {fm(res.level * 100, 0)} %."',
             'beban {fm(res.level, 0)} %."', ENG),
    Mutation('E34', 'temuan rincian tanpa saringan elemen', 'nusagrid/engine/overlay.py',
             'if i.k == kind and i.id == e.id)',
             'if i.k == kind)', ENG),
    Mutation('E35', 'temuan rincian tanpa saringan jenis', 'nusagrid/engine/overlay.py',
             'if i.k == kind and i.id == e.id)',
             'if i.id == e.id)', ENG),
    Mutation('E36', 'elemen berhasil tanpa temuan pada rincian', 'nusagrid/engine/overlay.py',
             'return Detail(note, None, built[0], built[1], findings)',
             'return Detail(note, None, built[0], built[1])', ENG),
    Mutation('E37', 'elemen tanpa hasil kehilangan temuannya', 'nusagrid/engine/overlay.py',
             'return Detail(note, self._missing(kind, e), findings=findings)',
             'return Detail(note, self._missing(kind, e))', ENG),
    Mutation('E38', 'kartu tegangan memakai status gabungan temuan', 'nusagrid/engine/overlay.py',
             '"pu", b.status, STATUS_WORD[b.status],',
             '"pu", self.bus_status(bus_id), STATUS_WORD[self.bus_status(bus_id)],', ENG),
    Mutation('E39', 'kartu tegangan tanpa kata status', 'nusagrid/engine/overlay.py',
             'STATUS_WORD[b.status], f"{fm(b.vm_kv, 1)} kV"',
             '"", f"{fm(b.vm_kv, 1)} kV"', ENG),
    Mutation('E40', 'baris pulau pada jaringan satu pulau', 'nusagrid/engine/overlay.py',
             'if len(islands) > 1:',
             'if len(islands) > 0:', ENG),
    Mutation('E41', 'nomor pulau dimulai dari nol', 'nusagrid/engine/overlay.py',
             'for n, isl in enumerate(islands, 1) if isl.index == b.island',
             'for n, isl in enumerate(islands, 0) if isl.index == b.island', ENG),
    Mutation('E42', 'baris pembangkitan bus selalu ada', 'nusagrid/engine/overlay.py',
             'if b.p_gen_mw or b.q_gen_mvar:\n            rows +=',
             'if True:\n            rows +=', ENG),
    Mutation('E43', 'baris pembangkitan bus hanya menilai aktif', 'nusagrid/engine/overlay.py',
             'if b.p_gen_mw or b.q_gen_mvar:\n            rows +=',
             'if b.p_gen_mw:\n            rows +=', ENG),
    Mutation('E44', 'baris beban bus selalu ada', 'nusagrid/engine/overlay.py',
             'if b.p_load_mw or b.q_load_mvar:\n            rows +=',
             'if True:\n            rows +=', ENG),
    Mutation('E45', 'baris beban bus hanya menilai aktif', 'nusagrid/engine/overlay.py',
             'if b.p_load_mw or b.q_load_mvar:\n            rows +=',
             'if b.p_load_mw:\n            rows +=', ENG),
    Mutation('E46', 'arah aktif rincian terbalik', 'nusagrid/engine/overlay.py',
             'fwd = br.p_from_mw >= br.p_to_mw\n        send, recv',
             'fwd = br.p_from_mw < br.p_to_mw\n        send, recv', ENG),
    Mutation('E47', 'ujung terima memakai daya terbesar', 'nusagrid/engine/overlay.py',
             'send, recv = max(br.p_from_mw, br.p_to_mw), min(br.p_from_mw, br.p_to_mw)',
             'send, recv = max(br.p_from_mw, br.p_to_mw), max(br.p_from_mw, br.p_to_mw)', ENG),
    Mutation('E48', 'kartu aliran memakai ujung terima', 'nusagrid/engine/overlay.py',
             'fm(abs(send), 1), "MW", "", "", f"dari',
             'fm(abs(recv), 1), "MW", "", "", f"dari', ENG),
    Mutation('E49', 'rugi reaktif memakai rugi aktif', 'nusagrid/engine/overlay.py',
             '("Rugi reaktif", fm(br.loss_mvar, 2), "Mvar")',
             '("Rugi reaktif", fm(br.loss_mw, 2), "Mvar")', ENG),
    Mutation('E50', 'daya semu puncak memakai daya aktif', 'nusagrid/engine/overlay.py',
             '("Daya semu puncak", fm(br.s_max_mva, 1), "MVA")',
             '("Daya semu puncak", fm(abs(send), 1), "MVA")', ENG),
    Mutation('E51', 'saluran tanpa rating dinilai baik', 'nusagrid/engine/overlay.py',
             '"offline", "Tanpa rating"',
             '"ok", "Tanpa rating"', ENG),
    Mutation('E52', 'kartu pembebanan tanpa status', 'nusagrid/engine/overlay.py',
             '"%", br.status, word, f"dari',
             '"%", "", "", f"dari', ENG),
    Mutation('E53', 'petunjuk slack pembangkit terbalik', 'nusagrid/engine/overlay.py',
             'if g.slack else f"dari kapasitas',
             'if not g.slack else f"dari kapasitas', ENG),
    Mutation('E54', 'faktor muat tanpa skala persen', 'nusagrid/engine/overlay.py',
             'fm(g.p_mw / g.cap_mw * 100, 0)',
             'fm(g.p_mw / g.cap_mw, 0)', ENG),
    Mutation('E55', 'faktor muat hilang pada kapasitas ada', 'nusagrid/engine/overlay.py',
             'if g.cap_mw > 0:',
             'if g.cap_mw < 0:', ENG),
    Mutation('E56', 'daya tersedia memakai kapasitas', 'nusagrid/engine/overlay.py',
             '("Daya tersedia", fm(g.avail_mw, 1), "MW")',
             '("Daya tersedia", fm(g.cap_mw, 1), "MW")', ENG),
    Mutation('E57', 'perhitungan diblokir tidak menjadi spanduk', 'nusagrid/engine/overlay.py',
             'if res.status == "blocked":',
             'if False:', ENG),
    Mutation('E58', 'batas tahun beroperasi memakai sama dengan', 'nusagrid/engine/overlay.py',
             'if cod is not None and cod > res.year:',
             'if cod is not None and cod >= res.year:', ENG),
    Mutation('E59', 'batas tahun pensiun memakai kurang dari', 'nusagrid/engine/overlay.py',
             'if ret is not None and ret <= res.year:',
             'if ret is not None and ret < res.year:', ENG),
    Mutation('E60', 'keterangan beban pulau gagal untuk semua jenis', 'nusagrid/engine/overlay.py',
             'tail = " Beban pada pulau itu tidak terlayani." if kind == "bus" else ""',
             'tail = " Beban pada pulau itu tidak terlayani."', ENG),
    Mutation('E61', 'pembangkit diperiksa dengan id sendiri pada pulau gagal', 'nusagrid/engine/overlay.py',
             '"gen": (getattr(e, "bus", None),)',
             '"gen": (getattr(e, "id", None),)', ENG),
    Mutation('E62', 'spanduk cadangan bernada galat', 'nusagrid/engine/overlay.py',
             'return ("caution", f"{name} ini tidak termasuk',
             'return ("alarm", f"{name} ini tidak termasuk', ENG),
    Mutation('E63', 'spanduk pulau gagal bernada waspada', 'nusagrid/engine/overlay.py',
             'return ("alarm", f"{name} ini berada pada pulau',
             'return ("caution", f"{name} ini berada pada pulau', ENG),
    Mutation('E64', 'teks usang rincian tanpa pintasan', 'nusagrid/engine/overlay.py',
             'rincian hasil elemen disembunyikan. Tekan F5 untuk menghitung ulang."',
             'rincian hasil elemen disembunyikan."', ENG),
    Mutation('E65', 'tooltip bus hanya menilai pembangkitan aktif', 'nusagrid/engine/overlay.py',
             'if b.p_gen_mw or b.q_gen_mvar:\n            lines.append',
             'if b.p_gen_mw:\n            lines.append', ENG),
    Mutation('E66', 'tooltip bus hanya menilai beban aktif', 'nusagrid/engine/overlay.py',
             'if b.p_load_mw or b.q_load_mvar:\n            lines.append',
             'if b.p_load_mw:\n            lines.append', ENG),
    Mutation('E67', 'kartu sudut bus memakai tegangan', 'nusagrid/engine/overlay.py',
             '("Sudut", fm(b.va_deg, 1), "°"',
             '("Sudut", fm(b.vm_pu, 1), "°"', ENG),
    Mutation('E68', 'tipe bus pada rincian dikosongkan', 'nusagrid/engine/overlay.py',
             'rows = [("Tipe dipakai perhitungan", b.kind, "")]',
             'rows = [("Tipe dipakai perhitungan", "", "")]', ENG),
    Mutation('E69', 'petunjuk arah kartu aliran terbalik', 'nusagrid/engine/overlay.py',
             'f"dari {code(a)} ke {code(b)}"), load)',
             'f"dari {code(b)} ke {code(a)}"), load)', ENG),
    Mutation('E70', 'petunjuk rating memakai arus puncak', 'nusagrid/engine/overlay.py',
             'br.status, word, f"dari {fm(br.rating_mva, 0)} MVA")',
             'br.status, word, f"dari {fm(br.s_max_mva, 0)} MVA")', ENG),
    Mutation('E71', 'catatan rincian menyebut varian berikutnya', 'nusagrid/engine/overlay.py',
             'note = f"Varian {res.year}, beban',
             'note = f"Varian {res.year + 1}, beban', ENG),
    Mutation('E72', 'daya aktif pembangkit memakai kapasitas', 'nusagrid/engine/overlay.py',
             '("Daya aktif", fm(g.p_mw, 1), "MW", "", "", hint)',
             '("Daya aktif", fm(g.cap_mw, 1), "MW", "", "", hint)', ENG),
    Mutation('E73', 'daya reaktif pembangkit memakai daya aktif', 'nusagrid/engine/overlay.py',
             '("Daya reaktif", fm(g.q_mvar, 1), "Mvar", "", "", f"pada bus',
             '("Daya reaktif", fm(g.p_mw, 1), "Mvar", "", "", f"pada bus', ENG),
    Mutation('E74', 'petunjuk bus pembangkit tanpa kode', 'nusagrid/engine/overlay.py',
             'f"pada bus {code(g.bus)}")',
             'f"pada bus {g.bus}")', ENG),
    Mutation('E75', 'baris pembangkitan bus memakai beban', 'nusagrid/engine/overlay.py',
             'rows += [("Pembangkitan", fm(b.p_gen_mw, 1), "MW")',
             'rows += [("Pembangkitan", fm(b.p_load_mw, 1), "MW")', ENG),
    Mutation('E76', 'baris beban bus memakai pembangkitan', 'nusagrid/engine/overlay.py',
             'rows += [("Beban", fm(b.p_load_mw, 1), "MW")',
             'rows += [("Beban", fm(b.p_gen_mw, 1), "MW")', ENG),
    Mutation('E77', 'daya reaktif saluran memakai rugi reaktif', 'nusagrid/engine/overlay.py',
             'ke {code(qb)}", fm(q, 1), "Mvar"),',
             'ke {code(qb)}", fm(br.loss_mvar, 1), "Mvar"),', ENG),
    Mutation('P01', 'sidik jari menghitung x bus', 'nusagrid/engine/postprocess.py',
             '"buses": ("x", "y", "w", "site", "lat", "lon")',
             '"buses": ("y", "w", "site", "lat", "lon")', ENG),
    Mutation('P02', 'sidik jari menghitung lat bus', 'nusagrid/engine/postprocess.py',
             '"buses": ("x", "y", "w", "site", "lat", "lon")',
             '"buses": ("x", "y", "w", "site", "lon")', ENG),
    Mutation('P03', 'sidik jari menghitung ax saluran', 'nusagrid/engine/postprocess.py',
             '"lines": ("ax", "bx")',
             '"lines": ("bx",)', ENG),
    Mutation('P04', 'sidik jari mengabaikan kv bus', 'nusagrid/engine/postprocess.py',
             '"buses": ("x", "y", "w", "site", "lat", "lon")',
             '"buses": ("x", "y", "w", "site", "lat", "lon", "kv")', ENG),
    Mutation('P05', 'sidik jari mengabaikan panjang saluran', 'nusagrid/engine/postprocess.py',
             '"lines": ("ax", "bx")',
             '"lines": ("ax", "bx", "len")', ENG),
    Mutation('P09', 'sidik jari mengabaikan kapasitas trafo', 'nusagrid/engine/postprocess.py',
             '"trafos": ("ax", "bx")}',
             '"trafos": ("ax", "bx", "mva")}', ENG),
    Mutation('P10', 'sidik jari mengabaikan reaktansi saluran', 'nusagrid/engine/postprocess.py',
             '"lines": ("ax", "bx")',
             '"lines": ("ax", "bx", "x")', ENG),
    Mutation('P06', 'hasil sah tanpa cek sidik jari', 'nusagrid/engine/present.py',
             ' and res.meta.get("model_hash") == model_hash(net)',
             '', ENG + UI),
    Mutation('P07', 'hasil sah tanpa cek varian', 'nusagrid/engine/present.py',
             'return res.year == year and abs',
             'return abs', ENG + UI),
    Mutation('P08', 'hasil sah tanpa cek tingkat beban', 'nusagrid/engine/present.py',
             'and abs(res.level - level) < 1e-9',
             '', ENG + UI),
    Mutation('U01', 'hasil usang tetap digambar', 'nusagrid/ui/state.py',
             'if self.pf_result is None or self.pf_status() != "fresh":',
             'if self.pf_result is None:', UI),
    Mutation('U02', 'bilah usang tampil walau lapisan mati', 'nusagrid/ui/panes.py',
             'self.setVisible(self.state.ly_result and self.state.pf_status() == "stale")',
             'self.setVisible(self.state.pf_status() == "stale")', UI),
    Mutation('U03', 'bilah usang tampil sebelum dihitung', 'nusagrid/ui/panes.py',
             'self.state.pf_status() == "stale")',
             'self.state.pf_status() != "fresh")', UI),
    Mutation('U04', 'kapsul Hasil tidak menyegarkan kanvas', 'nusagrid/ui/state.py',
             'self.ly_result = not self.ly_result\n        self.changed.emit("layers")',
             'self.ly_result = not self.ly_result', UI),
    Mutation('U05', 'skematik mengabaikan lapisan Hasil', 'nusagrid/ui/schematic.py',
             'ov = st.pf_view() if st.ly_result else None',
             'ov = st.pf_view()', UI),
    Mutation('U06', 'peta mengabaikan lapisan Hasil', 'nusagrid/ui/geomap.py',
             'ov = st.pf_view() if st.ly_result else None',
             'ov = st.pf_view()', UI),
    Mutation('U07', 'label peta tanpa bentuk ringkas', 'nusagrid/ui/geomap.py',
             'if pen1 < pen:',
             'if False:', UI),
    Mutation('U08', 'label peta tanpa batas', 'nusagrid/ui/geomap.py',
             'x0, y0 = occ.place(cands, w, h, bounds)',
             'x0, y0 = occ.place(cands, w, h, None)', UI),
    Mutation('U09', 'penempat tanpa denda garis', 'nusagrid/ui/canvas.py',
             'WIRE_COST = 200.0',
             'WIRE_COST = 0.0', UI),
    Mutation('U10', 'penempat tanpa jarak aman', 'nusagrid/ui/canvas.py',
             'MARGIN = 2.0',
             'MARGIN = 0.0', UI),
    Mutation('U11', 'penempat tanpa luas minimum', 'nusagrid/ui/canvas.py',
             'total += max(i.width() * i.height(), 1.0)',
             'total += i.width() * i.height()', UI),
    Mutation('U12', 'penempat seri memilih calon belakangan', 'nusagrid/ui/canvas.py',
             'if best is None or pen < best_p:',
             'if best is None or pen <= best_p:', UI),
    Mutation('U13', 'penempat tanpa geser ke dalam batas', 'nusagrid/ui/canvas.py',
             'x = max(bounds.left(), min(x, bounds.right() - w))',
             'x = x', UI),
    Mutation('U14', 'penempat menghindari butir tak bertepi', 'nusagrid/ui/canvas.py',
             'elif wires and path.intersects(r):\n                    total += self.WIRE_COST',
             'elif path.intersects(r):\n                    total += self.WIRE_COST', UI),
    Mutation('U15', 'arah panah skematik terbalik', 'nusagrid/ui/schematic.py',
             'along_positive = ((dx if horizontal else dy) >= 0) == tag.forward',
             'along_positive = ((dx if horizontal else dy) >= 0) != tag.forward', UI),
    Mutation('U16', 'Elided tidak menyembunyikan saat drop', 'nusagrid/ui/widgets.py',
             'if self._drop and self.is_cut():',
             'if self._drop and False:', UI),
    Mutation('U17', 'Elided tooltip walau utuh', 'nusagrid/ui/widgets.py',
             'if self._text and self.is_cut():',
             'if self._text:', UI),
    Mutation('U18', 'Elided tooltip menimpa tooltip sendiri', 'nusagrid/ui/widgets.py',
             'if e.type() == QEvent.Type.ToolTip and not self.toolTip():',
             'if e.type() == QEvent.Type.ToolTip:', UI),
    Mutation('U19', 'kolom tabel ikut lapisan Hasil kanvas', 'nusagrid/ui/state.py',
             'return Ctx(self.doc.net, self.doc.year, self.sev, self.pf_view())',
             'return Ctx(self.doc.net, self.doc.year, self.sev, self.pf_view() if self.ly_result else None)', UI),
    Mutation('U20', 'penempat selalu memakai calon pertama', 'nusagrid/ui/canvas.py',
             'if pen == 0.0:\n                break',
             'break', UI),
    Mutation('U21', 'bus skematik tanpa calon menonjol', 'nusagrid/ui/schematic.py',
             'cands += [(x, above, True) for x in ext] + [(x, below, True) for x in ext]',
             'pass', UI),
    Mutation('U22', 'saluran skematik tanpa geser mendatar', 'nusagrid/ui/schematic.py',
             'for dx in (-24, 24, -48, 48, -12, 12, -36, 36, -60, 60):',
             'for dx in ():', UI),
    Mutation('U23', 'peta tanpa lingkar kedua untuk lokasi', 'nusagrid/ui/geomap.py',
             '                # lingkar kedua, bila lingkar pertama penuh\n                (lx, ly + 2 * row, True),\n                (lx, ly - 2 * row, True),\n                (lx + lw + 4, ly + row, True),\n                (lx + lw + 4, ly - row, True),\n                (lx - w - 4, ly + row, True),\n                (lx - w - 4, ly - row, True),\n                (pt[0] - w / 2, pt[1] + 18 + row, True),\n                (pt[0] - w / 2, pt[1] - 18 - h - row, True),\n                (pt[0] + 16, pt[1] + 4, True),\n                (pt[0] + 16, pt[1] - h - 4, True),\n                (pt[0] - 16 - w, pt[1] + 4, True),\n                (pt[0] - 16 - w, pt[1] - h - 4, True),\n',
             '', UI),
    Mutation('U24', 'saluran peta hanya di garis', 'nusagrid/ui/geomap.py',
             'for ks in ((1.0, -1.0), (0.45, -0.45, 0.8, -0.8), (1.7, -1.7)):',
             'for ks in ():', UI),
    Mutation('U25', 'ingatan tidak peka pada label yang sudah dicatat', 'nusagrid/ui/canvas.py',
             'self._state = hash((self._state, rect.x(), rect.y(), rect.width(), rect.height()))',
             'pass', UI),
    Mutation('U26', 'ingatan tidak peka pada letak persegi', 'nusagrid/ui/canvas.py',
             'sig += hash((r.x(), r.y(), r.width(), r.height()))',
             'sig += 0', UI),
    Mutation('U27', 'ingatan tidak peka pada bentuk garis', 'nusagrid/ui/canvas.py',
             'sig += hash((it.width, it.pts))',
             'sig += hash((it.width,))', UI),
    Mutation('U28', 'ingatan mengabaikan daftar calon', 'nusagrid/ui/canvas.py',
             'key = hash((self._state, cands, w, h, box))',
             'key = hash((self._state, w, h, box))', UI),
    Mutation('U29', 'ingatan mengabaikan batas kanvas', 'nusagrid/ui/canvas.py',
             'box = None if bounds is None else (bounds.left(), bounds.top(), bounds.right(), bounds.bottom())',
             'box = None', UI),
    Mutation('U30', 'ingatan mengabaikan ukuran label', 'nusagrid/ui/canvas.py',
             'key = hash((self._state, cands, w, h, box))',
             'key = hash((self._state, cands, box))', UI),
    Mutation('U31', 'ingatan tidak dibatasi jumlahnya', 'nusagrid/ui/canvas.py',
             'if len(self._memo) >= self.MEMO_MAX:\n                self._memo.clear()',
             'if False:\n                self._memo.clear()', UI),
    Mutation('U32', 'ingatan tidak dapat dimatikan', 'nusagrid/ui/canvas.py',
             'if self.MEMO_MAX > 0:',
             'if True:', UI),
    Mutation('U33', 'sorot pilihan ikut dihitung sebagai garis', 'nusagrid/ui/canvas.py',
             ' and not getattr(it, "halo", False):',
             ':', UI),
    Mutation('U34', 'sorot saluran skematik tanpa tanda halo', 'nusagrid/ui/schematic.py',
             'self.add(SegmentItem([pts[i], pts[i + 1]], 9, pal["selection"], halo=True), 0.5)',
             'self.add(SegmentItem([pts[i], pts[i + 1]], 9, pal["selection"]), 0.5)', UI),
    Mutation('U35', 'sorot saluran peta tanpa tanda halo', 'nusagrid/ui/geomap.py',
             'self.add(SegmentItem([p, r], 9, pal["selection"], halo=True), 0.5)',
             'self.add(SegmentItem([p, r], 9, pal["selection"]), 0.5)', UI),
    Mutation('U36', 'pemotongan awal memakai ambang salah', 'nusagrid/ui/canvas.py',
             'if total >= limit:',
             'if total > limit * 0.5:', UI),
    Mutation('U37', 'kotak goresan tanpa gembung sentuhan', 'nusagrid/ui/canvas.py',
             'BOX_PAD = 1e-3',
             'BOX_PAD = 0.0', UI),
    Mutation('U38', 'search tidak meneruskan denda terbaik sebagai batas', 'nusagrid/ui/canvas.py',
             'best_p if best is not None else float("inf"))',
             'float("inf"))', UI),
    # ---- bagian Hasil aliran daya pada panel properti (hanya tes bagian itu yang dijalankan)
    Mutation('U39', 'panel properti tidak menyinkronkan hasil', 'nusagrid/ui/right_panel.py',
             '        self._sync_result(kind, e)\n',
             '        pass\n', UI_RES),
    Mutation('U40', 'pesan usang tidak muncul pada panel properti', 'nusagrid/ui/right_panel.py',
             'if mode == "stale":\n            lay.addWidget(_section("Hasil aliran daya"',
             'if mode == "tidak-ada":\n            lay.addWidget(_section("Hasil aliran daya"', UI_RES),
    Mutation('U41', 'pesan usang memakai teks kolom tabel', 'nusagrid/ui/right_panel.py',
             'Banner("caution", ov.DETAIL_STALE_TEXT)',
             'Banner("caution", ov.STALE_TEXT)', UI_RES),
    Mutation('U42', 'beban dan kapasitor ikut kesegaran hasil', 'nusagrid/ui/right_panel.py',
             'mode = st.pf_status() if kind in ov.DETAIL_KINDS else "none"',
             'mode = st.pf_status()', UI_RES),
    Mutation('U43', 'kunci gambar ulang mengabaikan isi rincian', 'nusagrid/ui/right_panel.py',
             'key = (mode, detail)',
             'key = (mode,)', UI_RES),
    Mutation('U44', 'kunci gambar ulang mengabaikan kesegaran', 'nusagrid/ui/right_panel.py',
             'key = (mode, detail)',
             'key = (detail,)', UI_RES),
    Mutation('U45', 'kunci tidak direset saat halaman dibangun ulang', 'nusagrid/ui/right_panel.py',
             'lay.addWidget(host)\n        self._res_key = None',
             'lay.addWidget(host)', UI_RES),
    Mutation('U46', 'isi lama tidak dibersihkan sebelum digambar ulang', 'nusagrid/ui/right_panel.py',
             'clear_layout(lay)\n        if mode == "stale":',
             'if mode == "stale":', UI_RES),
    Mutation('U47', 'widget lama tidak dilepas dari induknya', 'nusagrid/ui/widgets.py',
             '        if w is not None:\n            w.setParent(None)\n            w.deleteLater()',
             '        if w is not None:\n            w.deleteLater()', UI_RES),
    Mutation('U48', 'spanduk elemen tanpa hasil tidak digambar', 'nusagrid/ui/right_panel.py',
             'if d.banner:',
             'if False:', UI_RES),
    Mutation('U49', 'kartu bacaan ditumpuk menurun', 'nusagrid/ui/right_panel.py',
             'grid.addWidget(Readout(*card), 0, i)',
             'grid.addWidget(Readout(*card), i, 0)', UI_RES),
    Mutation('U50', 'bagian temuan muncul tanpa temuan', 'nusagrid/ui/right_panel.py',
             'if d.findings:',
             'if True:', UI_RES),
    Mutation('U51', 'temuan pada panel menuju elemen lain', 'nusagrid/ui/right_panel.py',
             'IssueRow(issue, self.doc, self.state, link=False)',
             'IssueRow(issue, self.doc, self.state)', UI_RES),
    Mutation('U52', 'baris temuan panel tembus sorotan dan klik', 'nusagrid/ui/right_panel.py',
             'head.setAttribute(TRANSPARENT, True)',
             'pass', UI_RES),
    Mutation('U53', 'kepala temuan panel tanpa nama aksesibel', 'nusagrid/ui/right_panel.py',
             'head.setAccessibleName(issue.msg)',
             'pass', UI_RES),
    Mutation('U54', 'baris temuan tanpa tautan tetap dapat diklik', 'nusagrid/ui/right_panel.py',
             'target = link and bool(issue.id) and',
             'target = bool(issue.id) and', UI_RES),
    # ---- ekspor hasil aliran daya (engine/export.py dan menu Ekspor)
    Mutation('X01', 'ekspor menerima hasil usang', X,
             'if res.meta.get("model_hash") != model_hash(net):',
             'if False:', EXP + UI_EXP),
    Mutation('X02', 'status bus memakai status gabungan temuan', X,
             'STATUS_WORD[b.status], f, ""',
             'STATUS_WORD[ov.bus_status(e.id)], f, ""', EXP),
    Mutation('X03', 'kolom temuan tanpa saringan elemen', X,
             'if i.k == kind and i.id == ident)',
             'if i.k == kind)', EXP),
    Mutation('X04', 'P kirim dan P terima tertukar', X,
             '_r(abs(send), 2), _r(abs(recv), 2),',
             '_r(abs(recv), 2), _r(abs(send), 2),', EXP),
    Mutation('X05', 'arah aktif ekspor terbalik', X,
             'a, b = (br.a, br.b) if fwd else (br.b, br.a)\n        send',
             'a, b = (br.b, br.a) if fwd else (br.a, br.b)\n        send', EXP),
    Mutation('X06', 'arah reaktif ekspor searah aktif', X,
             'f"{code(qa)} ke {code(qb)}", _r(q, 2)',
             'f"{code(a)} ke {code(b)}", _r(q, 2)', EXP),
    Mutation('X07', 'rating tanpa hasil mengabaikan sirkuit', X,
             'e.rate * (e.ckt or 1)',
             'e.rate', EXP),
    Mutation('X08', 'nomor pulau bus dimulai dari nol', X,
             'island_no = {isl.index: n for n, isl in enumerate(res.islands, 1)}',
             'island_no = {isl.index: n for n, isl in enumerate(res.islands)}', EXP),
    Mutation('X09', 'keterangan elemen tanpa hasil kosong', X,
             'return d.banner[1] if d is not None and d.banner else ""',
             'return ""', EXP),
    Mutation('X10', 'saluran tanpa rating berstatus normal', X,
             'else "Tanpa rating"',
             'else "Normal"', EXP),
    Mutation('X11', 'kolom slack tertukar', X,
             '"Ya" if g.slack else "Tidak"',
             '"Tidak" if g.slack else "Ya"', EXP),
    Mutation('X12', 'iterasi pulau gagal tetap ditulis', X,
             'isl.iterations if solved else None',
             'isl.iterations', EXP),
    Mutation('X13', 'CSV menulis -0,00', X,
             'return text[1:] if text.startswith("-") and not text.strip("-0,") else text',
             'return text', EXP),
    Mutation('X14', 'CSV galat iterasi tanpa notasi ilmiah', X,
             'return sci(float(v))',
             'return str(v)', EXP),
    Mutation('X15', 'CSV menulis baris pemisah kosong', X,
             'if label or value:',
             'if True:', EXP),
    Mutation('X16', 'Excel tanpa format desimal', X,
             'cell.number_format = "0" if col.nd == 0 else "0." + "0" * col.nd',
             'pass', EXP),
    Mutation('X17', 'Excel tanpa warna status', X,
             'fill = _TONE_FILL.get(row[status_ix - 1])',
             'fill = None', EXP),
    Mutation('X18', 'Excel membekukan baris tanpa kolom pertama', X,
             'sh.freeze_panes = "B2"',
             'sh.freeze_panes = "A2"', EXP),
    Mutation('X19', 'cetak tidak selebar satu halaman', X,
             'ws.page_setup.fitToWidth = 1',
             'ws.page_setup.fitToWidth = 0', EXP),
    Mutation('X20', 'kartu informasi ditulis dengan kata status', X,
             'if word == "Informasi" else',
             'if False else', EXP),
    Mutation('X21', 'ringkasan tingkat beban salah skala', X,
             'fm(res.level * 100, 0)} % dari beban puncak',
             'fm(res.level, 0)} % dari beban puncak', EXP + UI_EXP),
    Mutation('X22', 'galat iterasi tidak dibulatkan', X,
             'float(f"{isl.residual_pu:.2e}") if solved else None',
             'float(isl.residual_pu) if solved else None', EXP),
    Mutation('X23', 'baris menu hasil selalu aktif', FA,
             'elif i in RESULT_EXPORT_ROWS and pf_status != "fresh":',
             'elif False:', UI_EXP),
    Mutation('X24', 'menu hasil membuka dialog walau tanpa hasil', FA,
             'if status != "fresh":  # pesan saja',
             'if False:  # pesan saja', UI_EXP),
    Mutation('X25', 'popover tidak disegarkan saat hasil berubah', MW,
             '"pf": ("right", "canvas", "table", "table_model", "popup"),',
             '"pf": ("right", "canvas", "table", "table_model"),', UI_EXP),
    Mutation('X26', 'popover tidak disegarkan saat model berubah', MW,
             '"table_model", "right", "toolbar", "status", "header", "popup")',
             '"table_model", "right", "toolbar", "status", "header")', UI_EXP),
    Mutation('X27', 'nama bawaan salah skala beban', FA,
             'beban-{round(res.level * 100)}.xlsx',
             'beban-{round(res.level)}.xlsx', UI_EXP),
    Mutation('X28', 'popover memakai daftar baris tetap', MW,
             'export_rows(self.state.pf_status())',
             'export_rows("fresh")', UI_EXP),
]


def run_tests(proj: Path, tests: list) -> tuple:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPYCACHEPREFIX=tempfile.mkdtemp(prefix="nusagrid-pyc-"))
    t0 = time.time()
    r = subprocess.run(
        [sys.executable, "-m", "pytest", *tests, "-x", "-q", "-p", "no:cacheprovider", "--tb=line"],
        cwd=proj, env=env, capture_output=True, text=True, timeout=900,
    )
    kind = ""
    for line in r.stdout.splitlines():
        m = re.match(r"^\S.*?:\d+: (\w+)", line)  # --tb=line: "berkas:baris: JenisGalat: pesan"
        if m:
            kind = m.group(1)
            break
    summary = (r.stdout.strip().splitlines() or [""])[-1]
    shutil.rmtree(env["PYTHONPYCACHEPREFIX"], ignore_errors=True)
    return r.returncode, time.time() - t0, summary, kind


def main(argv: list) -> int:
    if "--list" in argv:
        for m in MUTATIONS:
            print(f"{m.code}  {m.text}  ({m.path})")
        return 0
    wanted = {a.upper() for a in argv}
    unknown = wanted - {m.code for m in MUTATIONS}
    if unknown:
        print("kode tidak dikenal:", ", ".join(sorted(unknown)))
        return 2
    work = Path(tempfile.mkdtemp(prefix="nusagrid-mutasi-"))
    proj = work / "proyek"
    shutil.copytree(ROOT, proj, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", ".venv", ".git"))
    killed, expected, unexpected, nomatch = [], [], [], []
    try:
        for m in MUTATIONS:
            if wanted and m.code not in wanted:
                continue
            target = proj / m.path
            original = target.read_text(encoding="utf-8")
            if original.count(m.old) != 1:
                print(f"{m.code} {m.text}: TIDAK COCOK ({original.count(m.old)} kali)", flush=True)
                nomatch.append(m.code)
                continue
            target.write_text(original.replace(m.old, m.new), encoding="utf-8")
            try:
                code, dt, summary, kind = run_tests(proj, m.tests)
            finally:
                target.write_text(original, encoding="utf-8")
            if code != 0:
                killed.append(m.code)
                print(f"{m.code} {m.text}: mati ({dt:.0f} dtk) {summary}  [{kind or 'tanpa baris galat'}]", flush=True)
            elif m.code in EXPECTED_SURVIVORS:
                expected.append(m.code)
                print(f"{m.code} {m.text}: lolos, tercatat setara ({dt:.0f} dtk)", flush=True)
            else:
                unexpected.append(m.code)
                print(f"{m.code} {m.text}: LOLOS ({dt:.0f} dtk) {summary}", flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"\nRINGKAS: {len(killed)} mati, {len(expected)} lolos tercatat, {len(unexpected)} lolos tanpa catatan, {len(nomatch)} tidak cocok")
    if nomatch:
        return 2
    return 1 if unexpected else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

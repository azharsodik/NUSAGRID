"""Jaringan urutan IEC 60909 untuk gangguan satu titik: model hasil reduksi topologi menjadi matriks admitansi
urutan nol, positif, dan negatif satu pulau (`FaultCase`). Modul ini hanya menyusun kasus; penyelesaiannya di
`engine/fault_native.py`.

Impedansi elemen sama dengan pandapower 3.5.6 `calc_sc` untuk data dan kasus yang sama (jaringan pandapower disusun
oleh `pp_net` untuk hitungan semua bus):

- Saluran: R, X, R0, X0 per sirkuit; kapasitansi urutan positif diabaikan (IEC 60909), kapasitansi urutan nol C0
  ikut sebagai shunt pi di Y0 seperti pandapower (`pd2ppc_zero._add_line_sc_impedance_zero`). Kasus minimum: R dan
  R0 dikali 1 + 0,004 (suhu akhir - 20) (`build_branch._end_temperature_correction_factor`).
- Trafo dua belitan: sisi tinggi = bus dengan kV terbesar (seri: ujung a), rasio pengenal = kV bus, tanpa tap. Z1 dan
  Z0 dikali KT = 0,95 c maks / (1 + 0,6 xT) pada kasus maksimum (`_transformer_correction_factor`). Urutan nol menurut
  vector group, model pi pandapower (`pd2ppc_zero._add_trafo_sc_impedance_zero`): YNyn model T dengan pembagian si0
  dan Zm0 = mag0 x Zk0 ke tanah, YNd/Dyn shunt Zk0 di sisi YN, YNy/Yyn shunt Zk0 + Zm0, sisanya terbuka. Impedansi
  netral 3 Zn ditambahkan setelah KT, dirujuk ke kV bus belitan yang ditanahkan. Geser fasa: +shift pada urutan
  positif, -shift pada urutan negatif (sama dengan `unbalanced_native.sequence_networks`).
- Trafo tiga belitan: tiga belitan bintang ke bus bintang (`topology.reduce`). Z1 dari pasangan dengan KT per
  pasangan sebelum diubah ke bintang (`build_branch._calculate_sc_voltages_of_equivalent_transformers`); Z0 dari
  pasangan Vk0/Vkr0 dengan KT pasangan urutan positif (`..._zero_sequence`). Huruf belitan pada vector group: YN
  tersambung lewat 3 Zn, Y terbuka, D shunt dari bus bintang ke tanah dan terbuka ke bus luar
  (`pd2ppc_zero._add_trafo3w_sc_impedance_zero`).
- Mesin sinkron: power station unit dengan trafo step-up tersembunyi seperti `pp_net.add_sc_source`. Impedansi mesin
  dan trafo step-up dikali KS = c maks / (1 + x"d sin phi) (`ppc_conversion._add_gen_sc_z_kg_ks`,
  `_create_k_updated_ppci`); Z0 step-up = Zk0 x KS (`z0_k_psu`), tanpa KT.
- Jaringan luar: |Z1| = c Un^2 / Sk" (Sk" minimum = rasio x Sk" pada kasus minimum), R/X, X0/X, R0/X0
  (`build_bus._add_ext_grid_sc_impedance`, `pd2ppc_zero._add_ext_grid_sc_impedance_zero`).
- Inverter: sumber arus k x In, urutan positif saja; tidak masuk matriks. Kasus minimum: inverter tidak ikut
  (IEC 60909-0:2016, sama dengan pandapower `_current_source_current`).

Jaringan metode C (`method_c` = fc/f, untuk kappa ip dan Ith; IEC 60909-0:2016 §8.1.3.3 c) seperti pandapower
`kappa._kappa_method_c`): hanya urutan positif yang bermakna (Y2 disusun sama dengan Y1, Y0 tidak berubah). Semua
reaktansi seri (saluran, trafo, belitan trafo tiga belitan, trafo step-up) dikali fc/f, resistansi tetap. Shunt sumber:
jaringan luar R + j X fc/f; mesin sinkron memakai R"Gf fiktif (`ppc_conversion._add_gen_sc_z_kg_ks`, GS_P/BS_P:
0,05 X"d untuk UrG > 1 kV dan SrG >= 100 MVA, 0,07 X"d untuk UrG > 1 kV dan SrG < 100 MVA, 0,15 X"d untuk UrG <= 1 kV)
dengan KS yang sama, Z = KS (R"Gf + j X"d fc/f). Model urutan positif tidak punya susceptansi shunt (kapasitansi
saluran diabaikan), jadi tidak ada susceptansi yang diubah. Beda dengan pandapower: pandapower hanya mengalikan X
shunt sumber yang konduktansinya tidak nol (R = 0 dibiarkan); di sini semua reaktansi dikali fc/f sesuai IEC. Selisih
hanya muncul bila R/X jaringan luar = 0 atau R"G = 0, dan bisa besar: jaringan luar 150 kV Sk" 2000 MVA R/X 0 dengan
saluran 30 km (0,119 + j0,397 ohm/km) memberi ip di ujung saluran 9,06 kA native vs 9,79 kA pandapower (pandapower
8 % lebih besar; `test_sc_native.test_metode_c_sumber_tanpa_konduktansi_sesuai_iec`).

Jaringan metode C komponen DC (`dc` = True bersama `method_c`, untuk idc pada fc/f menurut f tmin): sama dengan
jaringan metode C, tetapi mesin sinkron memakai R stator nyata Ra = X"d / (X/R mesin) dengan KS yang sama, karena
R"Gf fiktif hanya untuk arus puncak ip (IEC 60909-0 §6.6.1). X/R mesin = `Gen.xr_g`; bila kosong nilai tipikal
`Typicals.gen_xr` (40) yang dicatat di log (SC01).

Jaringan ANSI (`ansi` = "x" atau "r", untuk `engine/sc_ansi.py`, pendekatan ANSI/IEEE C37 spec §13.5): hanya urutan
positif yang bermakna (Y2 = Y1, Y0 tidak dipakai). "x" = hanya reaktansi semua impedansi seri dan shunt sumber
(R = 0), "r" = hanya resistansi (X = 0). Tanpa faktor c pada tegangan (E = 1,0 pu: `c` = 1), tanpa
KT dan KS (impedansi jaringan luar tetap impedansi fisik |Zq| = c maks Un^2 / Sk", IEC 60909-0 pers. (6)), selalu kasus maksimum (tanpa koreksi suhu), dan geser fasa trafo diabaikan (besaran gangguan 3 fasa sama
bila geser fasa dalam loop konsisten). Elemen yang komponennya nol pada jaringan itu (mis. jaringan luar R/X = 0,
trafo Vkr = 0, saluran R = 0 pada jaringan R) adalah hubung pendek: tidak dimasukkan ke matriks dan dicatat di
`FaultCase.shorts` sebagai (f, t), t = -1 untuk hubung pendek ke tanah (shunt sumber); `sc_ansi` menggabungkan bus
yang dihubung pendek. Mesin sinkron memakai X"d (C37.010: faktor 1,0 untuk generator turbin dan hidro
beramortisseur, sama pada first-cycle dan interrupting) dan R stator nyata Ra = X"d / (X/R mesin), X/R mesin =
`Gen.xr_g`, bila kosong tipikal `Typicals.gen_xr` = 40 (C37.010: 40 sampai 120) yang dicatat di log (SC01); bukan
R"Gf fiktif IEC.

Faktor c per bus: maks 1,1; min 1,0, atau 0,9 di bawah 1 kV (`build_bus._add_c_to_ppc`, toleransi 10 %).
Per-unit memakai basis daya sistem dan kV nominal bus.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Optional

import numpy as np
from scipy import sparse

from ..core.model import Network, Trafo, Trafo3, in_service, pos, r_ok
from ..core.topology import Reduced, reduce, winding_vk
from .convert import trafo_vkr
from .pp_net import (
    TRAFO3_PAIRS, grid_sk, inverter_k, line_zero, machine_sn, machine_xdss, neutral_ohm, trafo3_letters, trafo3_vkr, trafo3_zero,
    trafo_zero, vector_group,
)
from .typical import GRID_TYPES, INVERTER_TYPES, K_Q_DEFAULT, TypicalLog, Typicals

C_MAX = 1.1  # c maks semua tingkat tegangan (pandapower lv_tol_percent = 10)
LINE_ALPHA = 4e-3  # koefisien suhu resistansi IEC 60909 untuk kasus minimum
_VG2 = ("ynyn", "ynd", "dyn", "yny", "yyn", "yy", "yd", "dy", "dd")

END_SNAP_PCT = 1e-6  # posisi gangguan sedekat ini (persen) ke ujung saluran dianggap di ujung


@dataclass(frozen=True)
class FaultPoint:
    kind: str  # "bus" | "line"
    id: str  # id bus model atau id saluran
    pos: float = 0.0  # khusus saluran: % dari ujung a, 0..100
    circuit: int = 1  # khusus saluran: 1..ckt


@dataclass
class SeqBranch:
    kind: str  # "line" | "trafo" | "trafo3"
    id: str  # id elemen model
    part: str  # "" | "a" | "b" (belahan sirkuit terganggu) | "hv" | "mv" | "lv" (belitan trafo 3 belitan)
    circuit: int  # 0 = semua sirkuit saluran digabung; k >= 1 = sirkuit k dipisah
    f: int  # indeks bus ujung a (saluran/trafo) atau bus luar belitan (trafo 3 belitan)
    t: int  # indeks bus ujung b, atau bus bintang trafo 3 belitan


@dataclass
class VSource:
    """Sumber tegangan: jaringan luar, atau mesin sinkron di terminal tersembunyinya (impedansi seri trafo step-up ada di matriks).

    Urutan positif dan negatif: shunt y1, y2 di `at`. Urutan nol: shunt y0 di `at0`. Jaringan luar: at0 = at.
    Mesin sinkron: at = terminal tersembunyi, at0 = bus model tempat trafo step-up YNd ditanahkan, y0 = admitansi
    shunt urutan nol trafo step-up di sisi itu (arus netralnya = kontribusi 3I0 pembangkit)."""

    gen: str
    at: int  # indeks bus shunt urutan positif dan negatif
    at0: int  # indeks bus shunt urutan nol
    y: tuple  # (y0, y1, y2) admitansi shunt, pu


@dataclass
class ISource:
    """Inverter: sumber arus urutan positif saja."""

    gen: str
    at: int
    i_pu: float  # k x In, pu basis sistem
    mode: str = "iec"  # "iec" | "gridcode" (gridcode belum dihitung penyelesai)
    k: float = 0.0  # batas arus, kali arus pengenal
    in_pu: float = 0.0  # arus pengenal, pu basis sistem
    k_q: float = K_Q_DEFAULT
    k2: float = 0.0


def inverter_data(case: "FaultCase") -> dict:
    """id pembangkit inverter pada kasus -> data yang dipakai mesin: mode, k, k_q, k2 (k_q dan k2 None pada mode IEC)
    dan `typical` = nama isian inverter yang memakai nilai tipikal. Untuk tampilan dan ekspor."""
    typical = {u.id: u.fields for u in case.log.items() if u.kind == "gen"}
    return {
        s.gen: {
            "mode": s.mode,
            "k": s.k,
            "k_q": s.k_q if s.mode == "gridcode" else None,
            "k2": s.k2 if s.mode == "gridcode" else None,
            "typical": tuple(f for f in typical.get(s.gen, ()) if f in ("k arus hubung singkat", "k_q grid code")),
        }
        for s in case.isources
    }


@dataclass
class FaultCase:
    """Satu pulau siap dihitung. Bukan dataclass beku: penyelesai boleh menyimpan faktor LU sebagai atribut tambahan."""

    buses: list  # id bus hitung; bus tersembunyi/bantu: "<gen>:terminal", "<saluran>@<pos>"
    model_bus: list  # id bus model per indeks, "" untuk bus tersembunyi, bantu, dan bintang
    kv: np.ndarray  # (n,) kV nominal
    c: np.ndarray  # (n,) faktor tegangan IEC untuk kasus ini
    Y: tuple  # (Y0, Y1, Y2) csc (n, n), pu, termasuk shunt VSource
    Yf: tuple  # (Y0f, Y1f, Y2f) (m, n): arus masuk cabang i di ujung f = Yf[i] @ V
    Yt: tuple  # (Y0t, Y1t, Y2t) (m, n): arus masuk cabang i di ujung t
    branches: list  # [SeqBranch], baris i Yf/Yt
    vsources: list  # [VSource]
    isources: list  # [ISource]
    base_mva: float
    fault_bus: int  # indeks bus gangguan (bus bantu untuk titik di saluran)
    log: TypicalLog
    method_c: Optional[float] = None  # fc/f bila jaringan metode C (hanya Y1 berlaku), None = jaringan biasa
    ansi: Optional[str] = None  # "x" | "r" jaringan ANSI (hanya Y1 berlaku), None = jaringan biasa
    shorts: tuple = ()  # jaringan ANSI: hubung pendek (f, t) yang tidak masuk matriks, t = -1 = ke tanah
    dc: bool = False  # jaringan metode C komponen DC idc


# ------------------------------------------------------------------ rumus elemen
def _z(vk: float, vkr: float, sn: float, base: float) -> complex:
    """Impedansi trafo pu basis sistem (rasio pengenal = kV bus): (vkr + j tanda(vk) akar(vk^2 - vkr^2)) / 100
    x basis / Sn (`build_branch._calc_r_x_from_dataframe`)."""
    x = math.copysign(math.sqrt(max(0.0, vk * vk - vkr * vkr)), vk)
    return complex(vkr, x) / 100.0 * base / sn


def _kt(vk: float, vkr: float, case: str) -> float:
    """KT IEC 60909-0:2016 §6.3.3, hanya kasus maksimum (`build_branch._transformer_correction_factor`)."""
    if case != "max":
        return 1.0
    return 0.95 * C_MAX / (1.0 + 0.6 * math.sqrt(max(0.0, vk * vk - vkr * vkr)) / 100.0)


def _series(z: complex, shift_deg: float = 0.0) -> np.ndarray:
    """Matriks 2x2 [[yff, yft], [ytf, ytt]] impedansi seri dengan geser fasa murni di ujung f."""
    ys = 1.0 / z
    a = np.exp(1j * math.radians(shift_deg))
    return np.array([[ys, -ys / np.conj(a)], [-ys / a, ys]], dtype=complex)


def _shunts(y_f: complex, y_t: complex, y_series: complex = 0.0) -> np.ndarray:
    return np.array([[y_series + y_f, -y_series], [-y_series, y_series + y_t]], dtype=complex)


def _zero_2w(vg: str, z0k: complex, zmag: complex, zn_hv: complex, zn_lv: complex, si0: float) -> tuple:
    """(y seri, y shunt HV, y shunt LV) urutan nol trafo dua belitan, model pi pandapower
    (`pd2ppc_zero._add_trafo_sc_impedance_zero`, trafo_model "pi"). z0k sudah termasuk KT atau KS; zn = 3 Zn pu.

    YNyn: model T (HV si0 x Zk0 + 3 Zn HV, LV (1 - si0) x Zk0 + 3 Zn LV, Zm0 ke tanah di tengah) diubah ke pi.
    pandapower menjumlahkan satu Zn ke Zk0 sebelum dibagi si0; di sini netral tiap belitan masuk ke kakinya sendiri.
    """
    if vg == "ynyn":
        z1, z2 = si0 * z0k + zn_hv, (1.0 - si0) * z0k + zn_lv
        s = z1 * z2 + z2 * zmag + z1 * zmag
        return zmag / s, z2 / s, z1 / s
    if vg == "ynd":
        return 0.0, 1.0 / (z0k + zn_hv), 0.0
    if vg == "dyn":
        return 0.0, 0.0, 1.0 / (z0k + zn_lv)
    if vg == "yny":
        return 0.0, 1.0 / (zmag + z0k + zn_hv), 0.0
    if vg == "yyn":
        return 0.0, 0.0, 1.0 / (zmag + z0k + zn_lv)
    return 0.0, 0.0, 0.0  # Yy, Yd, Dy, Dd: terbuka


def _neutral(e, side: str, kv: float, base: float, log: TypicalLog, kind: str, label: str) -> complex:
    """3 Zn pu (basis kV bus belitan) dari rn_<side> + j xn_<side> ohm (`pp_net.neutral_ohm`: kosong = ditanahkan
    langsung; nilai negatif atau tak hingga diperlakukan kosong dan dicatat sebagai nilai tipikal)."""
    return 3.0 * neutral_ohm(e, side, log, kind, label) / (kv * kv / base)


def c_factor(kv: float, case: str) -> float:
    """Faktor tegangan IEC 60909 per bus seperti pandapower (`build_bus._add_c_to_ppc`, toleransi tegangan rendah 10 %)."""
    if case == "max":
        return C_MAX
    return 0.9 if kv < 1.0 else 1.0


# ------------------------------------------------------------------ penyusun
class _Builder:
    def __init__(self, case: str, typ: Typicals, base: float, log: TypicalLog, f_hz: float = 50.0,
                 method_c: Optional[float] = None, ansi: Optional[str] = None, dc: bool = False) -> None:
        self.case, self.typ, self.base, self.log, self.f_hz = case, typ, base, log, f_hz
        self.method_c = method_c  # fc/f jaringan metode C, None = jaringan biasa
        self.ansi = ansi  # "x" | "r" jaringan ANSI, None = jaringan biasa
        self.dc = dc  # jaringan metode C komponen DC idc: mesin sinkron dengan R stator nyata
        self.shorts: list = []  # jaringan ANSI: (f, t) hubung pendek, t = -1 ke tanah
        self.buses: list = []
        self.model_bus: list = []
        self.kv: list = []
        self.index: dict = {}
        self.branches: list = []
        self.stamps: list = []  # (SeqBranch atau None, f, t, (M0, M1, M2)); None = trafo step-up tersembunyi
        self.vsources: list = []
        self.isources: list = []

    def xc(self, z: complex) -> complex:
        """Impedansi urutan positif jaringan metode C: X x fc/f, R tetap (`kappa._kappa_method_c`: BR_X x fc/f).
        Jaringan ANSI: hanya X ("x") atau hanya R ("r"). Jaringan biasa: z apa adanya."""
        if self.ansi == "x":
            return complex(0.0, z.imag)
        if self.ansi == "r":
            return complex(z.real, 0.0)
        if self.method_c is None:
            return z
        return complex(z.real, z.imag * self.method_c)

    def kt(self, vk: float, vkr: float) -> float:
        """KT kasus ini; jaringan ANSI tanpa KT."""
        return 1.0 if self.ansi else _kt(vk, vkr, self.case)

    def pos_neg(self, z: complex, f: int, t: int, shift: Optional[float] = None) -> tuple:
        """(M1, M2) impedansi seri urutan positif dan negatif (z sebelum `xc`); `shift` = geser fasa trafo (+ urutan
        positif, - urutan negatif), None = cabang tanpa geser fasa (M2 = M1). Jaringan ANSI: tanpa geser fasa, dan
        komponen nol = hubung pendek (dicatat di `shorts`, matriks nol)."""
        z = self.xc(z)
        if self.ansi:
            if z == 0:
                self.shorts.append((f, t))
                m = np.zeros((2, 2), dtype=complex)
                return m, m
            m = _series(z)
            return m, m
        if shift is None:
            m = _series(z)
            return m, m
        return _series(z, shift), _series(z, -shift)

    def shunt1(self, z: complex, at: int) -> complex:
        """Admitansi shunt sumber urutan positif 1 / xc(z); jaringan ANSI dengan komponen nol: hubung pendek ke tanah
        (dicatat, admitansi 0 di matriks)."""
        z = self.xc(z)
        if self.ansi and z == 0:
            self.shorts.append((at, -1))
            return 0j
        return 1.0 / z

    def bus(self, ident: str, kv: float, model: str) -> int:
        i = len(self.buses)
        self.buses.append(ident)
        self.model_bus.append(model)
        self.kv.append(float(kv))
        self.index[ident] = i
        return i

    def branch(self, br: Optional[SeqBranch], f: int, t: int, mats: tuple) -> None:
        if br is not None:
            self.branches.append(br)
        self.stamps.append((br, f, t, mats))

    # ---------------------------------------------------------- saluran
    def line(self, l, point: FaultPoint) -> Optional[int]:
        """Saluran sebagai cabang; sirkuit terganggu dipisah dan dibelah. Kembalikan indeks bus gangguan bila titik
        ada di saluran ini."""
        r0, x0 = line_zero(l, self.typ, self.log)
        a, b = self.index[l.a], self.index[l.b]
        zb = self.kv[a] ** 2 / self.base
        tc = 1.0 + LINE_ALPHA * (self.typ.line_endtemp_c - 20.0) if self.case == "min" else 1.0
        length = float(l.len)
        z1 = complex(float(l.r) * tc, float(l.x)) * length / zb  # satu sirkuit
        z0 = complex(r0 * tc, x0) * length / zb
        b0 = 2.0 * math.pi * self.f_hz * float(l.c0 or 0.0) * 1e-9 * zb * length  # susceptansi C0 satu sirkuit, pu
        ckt = int(l.ckt or 1)

        def add(part: str, circuit: int, f: int, t: int, n: int = 1, frac: float = 1.0) -> None:
            """n sirkuit paralel, masing-masing sepanjang frac dari saluran: impedansi x frac / n, susceptansi
            C0 x frac x n (pandapower: BR_B x parallel), dibagi dua di kedua ujung (model pi)."""
            m1, m2 = self.pos_neg(z1 * frac / n, f, t)
            yc = 0.5j * b0 * frac * n
            m0 = _shunts(yc, yc, n / (z0 * frac))
            self.branch(SeqBranch("line", l.id, part, circuit, f, t), f, t, (m0, m1, m2))

        if point.kind != "line" or point.id != l.id:
            add("", 0, a, b, n=ckt)
            return None
        k, p = int(point.circuit), float(point.pos)
        if ckt > 1:
            add("", 0, a, b, n=ckt - 1)
        if p <= END_SNAP_PCT:  # posisi nyaris di ujung: belahan hampir nol merusak kondisi matriks
            add("b", k, a, b)
            return a
        if p >= 100.0 - END_SNAP_PCT:
            add("a", k, a, b)
            return b
        aux = self.bus(f"{l.id}@{p:g}", self.kv[a], "")
        add("a", k, a, aux, frac=p / 100.0)
        add("b", k, aux, b, frac=1.0 - p / 100.0)
        return aux

    # ---------------------------------------------------------- trafo dua belitan
    def trafo(self, t: Trafo) -> None:
        typ, base, log = self.typ, self.base, self.log
        label = f"Trafo {t.id}"
        a, b = self.index[t.a], self.index[t.b]
        hv_is_a = self.kv[a] >= self.kv[b]  # sama dengan pp_net.add_trafo
        hv, lv = (a, b) if hv_is_a else (b, a)
        sn, vk = float(t.mva), float(t.vk)
        vkr, typical = trafo_vkr(t, typ)
        if typical:
            log.add("trafo", t.id, label, "Vkr")
        kt = self.kt(vk, vkr)
        vg, vk0, vkr0 = trafo_zero(t, vkr, typ, log)
        vg = self._vg2(vg, "trafo", t.id, label)
        zn_hv = _neutral(t, "hv", self.kv[hv], base, log, "trafo", label)
        zn_lv = _neutral(t, "lv", self.kv[lv], base, log, "trafo", label)
        z1 = _z(vk, vkr, sn, base) * kt
        z0k = _z(vk0, vkr0, sn, base) * kt
        ys, y_hv, y_lv = _zero_2w(vg, z0k, self._zmag(vk0, sn), zn_hv, zn_lv, typ.trafo_si0_hv_partial)
        m0 = _shunts(y_hv, y_lv, ys) if hv_is_a else _shunts(y_lv, y_hv, ys)
        shift = float(t.shift) if isinstance(t.shift, (int, float)) and math.isfinite(t.shift) else 0.0
        shift = shift if hv_is_a else -shift  # geser fasa pada sisi tinggi
        self.branch(SeqBranch("trafo", t.id, "", 0, a, b), a, b, (m0, *self.pos_neg(z1, a, b, shift)))

    def _vg2(self, vg: str, kind: str, ident: str, label: str) -> str:
        """Vector group trafo dua belitan dalam huruf kecil; yang tidak dimodelkan memakai nilai tipikal."""
        if vg.lower() in _VG2:
            return vg.lower()
        self.log.add(kind, ident, label, "vector group")
        return vector_group(self.typ.trafo_vector_group, self.typ).lower()

    def _zmag(self, vk0: float, sn: float) -> complex:
        """Zm0 = mag0 x |Zk0| reaktif (pp_net memberi mag0_rx = 0)."""
        return 1j * vk0 / 100.0 * self.base / sn * self.typ.trafo_mag0_percent / 100.0

    # ---------------------------------------------------------- trafo tiga belitan
    def trafo3(self, t3: Trafo3, outer: dict, star: int) -> None:
        """Tiga belitan bintang. outer: sisi -> indeks bus luar (setelah penggabungan saklar)."""
        typ, base, log = self.typ, self.base, self.log
        label = f"Trafo 3 belitan {t3.id}"
        keys = TRAFO3_PAIRS  # urutan pasangan topology.winding_vk
        vk = {k: float(getattr(t3, f"vk_{k}")) for k in keys}
        vkr = trafo3_vkr(t3, typ, log)  # aturan nilai tipikal yang sama dengan trafo3w pandapower (pp_net)
        kt = {k: self.kt(vk[k], vkr[k]) for k in keys}
        vk0, vkr0 = trafo3_zero(t3, vkr, log)

        def star_z(v: dict, r: dict) -> list:
            scaled = {f"vk_{k}": v[k] * kt[k] for k in keys} | {f"vkr_{k}": r[k] * kt[k] for k in keys}
            _, vkr_w, vki_w = winding_vk(replace(t3, **scaled))
            sn = (float(t3.mva_hv), float(t3.mva_mv), float(t3.mva_lv))
            return [complex(r_, x_) / 100.0 * base / s for r_, x_, s in zip(vkr_w, vki_w, sn)]

        z1, z0 = star_z(vk, vkr), star_z(vk0, vkr0)
        letters = trafo3_letters(t3, typ, log)
        shift = {"hv": 0.0, "mv": t3.shift_mv, "lv": t3.shift_lv}
        for k, side in enumerate(("hv", "mv", "lv")):
            f = outer[side]
            # belitan dari bus luar ke bintang: geser fasa pandapower (bintang -> luar) dibalik tandanya
            sh = -float(shift[side]) if isinstance(shift[side], (int, float)) and math.isfinite(shift[side]) else 0.0
            if letters[k] == "yn":
                zn = _neutral(t3, side, self.kv[f], base, log, "trafo3", label)
                m0 = _series(z0[k] + zn)
            elif letters[k] == "d":
                m0 = _shunts(0.0, 1.0 / z0[k])
            else:
                m0 = np.zeros((2, 2), dtype=complex)
            # bintang dari pasangan linear dengan koefisien riil: X x fc/f (atau hanya X / hanya R) setelah diubah sama saja
            self.branch(SeqBranch("trafo3", t3.id, side, 0, f, star), f, star, (m0, *self.pos_neg(z1[k], f, star, sh)))

    # ---------------------------------------------------------- sumber
    def source(self, g, at: int) -> None:
        typ, base, log, case = self.typ, self.base, self.log, self.case
        kv = self.kv[at]
        if g.tp in GRID_TYPES:
            sk = grid_sk(g, kv, typ, log) * (1.0 if case == "max" else typ.grid_sk_min_ratio)
            # |Zq| = c Un^2 / Sk" adalah impedansi fisik jaringan luar (IEC 60909-0 pers. (6)); ANSI memakai impedansi
            # yang sama (kasus maksimum) dengan E = 1,0 pu
            x1 = c_factor(kv, case) * base / sk / math.sqrt(1.0 + typ.grid_rx**2)
            x0 = typ.grid_x0x * x1
            y1 = self.shunt1(complex(typ.grid_rx * x1, x1), at)
            self.vsources.append(VSource(g.id, at, at, (1.0 / complex(typ.grid_r0x0 * x0, x0), y1, y1)))
            return
        if g.tp in INVERTER_TYPES and case == "min":
            return  # kasus minimum: sumber arus tidak ikut
        sn = machine_sn(g, typ, log)
        if g.tp in INVERTER_TYPES:
            k = inverter_k(g, typ, log)
            mode = "gridcode" if g.sc_mode == "gridcode" else "iec"
            k_q = K_Q_DEFAULT
            if r_ok(g.k_q):
                k_q = float(g.k_q)
            elif mode == "gridcode":
                log.add("gen", g.id, g.nm, "k_q grid code")
            k2 = float(g.k2) if r_ok(g.k2) else 0.0
            self.isources.append(ISource(g.id, at, k * sn / base, mode, k, sn / base, k_q, k2))
            return
        # power station unit: mesin di terminal tersembunyi + trafo step-up tipikal, keduanya dikali KS
        xdss = machine_xdss(g, typ, log)
        log.add("gen", g.id, g.nm, "trafo step-up")
        term = self.bus(f"{g.id}:terminal", typ.terminal_kv(sn), "")
        ks = 1.0 if self.ansi else C_MAX / (1.0 + xdss * math.sqrt(max(0.0, 1.0 - typ.cos_phi**2)))  # ANSI tanpa KS
        z_gen = complex(typ.rg_ratio * xdss, xdss) * base / sn * ks
        z_tr = _z(typ.gsu_vk, typ.gsu_vkr, sn, base) * ks
        vg = self._vg2(vector_group(typ.gsu_vector_group, typ), "gen", g.id, g.nm)
        ys, y_hv, y_lv = _zero_2w(vg, z_tr, self._zmag(typ.gsu_vk, sn), 0.0, 0.0, typ.trafo_si0_hv_partial)
        m1, m2 = self.pos_neg(z_tr, at, term)
        # shunt urutan nol sisi HV (YNd: satu-satunya jalur) menjadi y0 sumber di bus model; sisanya cabang tersembunyi
        self.branch(None, at, term, (_shunts(0.0, y_lv, ys), m1, m2))
        if self.ansi or self.dc:
            # R stator nyata Ra = X"d / (X/R mesin): R"Gf fiktif hanya untuk ip (IEC 60909-0 §6.6.1), C37.010 memakai
            # X/R mesin: data pembangkit (xr_g), bila kosong nilai tipikal dan dicatat (SC01)
            if pos(g.xr_g):
                xr = float(g.xr_g)
            else:
                log.add("gen", g.id, g.nm, 'X/R mesin (X"d/Ra)')
                xr = typ.gen_xr
            z_gen = complex(xdss / xr, xdss) * base / sn * ks
        elif self.method_c is not None:
            # R"Gf fiktif untuk arus puncak (`ppc_conversion._add_gen_sc_z_kg_ks`: GS_P/BS_P, dibagi KS di
            # `_create_k_updated_ppci`), lalu X x fc/f (`kappa._kappa_method_c`)
            ukv = self.kv[term]
            rf = 0.15 if ukv <= 1.0 else (0.07 if sn < 100.0 else 0.05)
            z_gen = complex(rf * xdss, xdss) * base / sn * ks
        y1 = self.shunt1(z_gen, term)
        self.vsources.append(VSource(g.id, term, at, (y_hv, y1, y1)))

    # ---------------------------------------------------------- matriks
    def matrices(self) -> tuple:
        n, m = len(self.buses), len(self.branches)
        Y, Yf, Yt = [], [], []
        for s in range(3):
            diag = np.zeros(n, dtype=complex)
            for v in self.vsources:
                diag[v.at0 if s == 0 else v.at] += v.y[s]
            rows, cols, vals = list(range(n)), list(range(n)), list(diag)
            fr, fc, fv, tr, tc, tv = [], [], [], [], [], []
            i = 0
            for br, f, t, mats in self.stamps:
                M = mats[s]
                rows += [f, f, t, t]
                cols += [f, t, f, t]
                vals += [M[0, 0], M[0, 1], M[1, 0], M[1, 1]]
                if br is not None:
                    fr += [i, i]
                    fc += [f, t]
                    fv += [M[0, 0], M[0, 1]]
                    tr += [i, i]
                    tc += [f, t]
                    tv += [M[1, 0], M[1, 1]]
                    i += 1
            Ys = sparse.csc_matrix((vals, (rows, cols)), shape=(n, n), dtype=complex)
            Ys.eliminate_zeros()
            Y.append(Ys)
            Yf.append(sparse.csr_matrix((fv, (fr, fc)), shape=(m, n), dtype=complex))
            Yt.append(sparse.csr_matrix((tv, (tr, tc)), shape=(m, n), dtype=complex))
        return tuple(Y), tuple(Yf), tuple(Yt)


# ------------------------------------------------------------------ titik gangguan
def _check_point(net: Network, topo: Reduced, year: int, island: set, point: FaultPoint):
    """Saluran titik gangguan (None untuk titik di bus). ValueError bila titik tidak ada pada pulau."""
    if point.kind == "bus":
        bm = net.bus_map()
        rep = topo.alias.get(point.id, point.id)
        if point.id not in bm or bm[point.id].cod > year or rep not in island:
            raise ValueError(f"Bus {point.id} tidak berada pada pulau yang dihitung atau belum beroperasi.")
        return None
    if point.kind != "line":
        raise ValueError(f"Jenis titik gangguan tidak dikenal: {point.kind}.")
    line = next((l for l in topo.net.lines if l.id == point.id), None)
    if line is None or line.cod > year or line.a not in island or line.b not in island:
        raise ValueError(
            f"Saluran {point.id} tidak berada pada pulau yang dihitung (belum beroperasi, dihapus, atau dibuka saklar)."
        )
    ckt = int(line.ckt or 1)
    if not 1 <= int(point.circuit) <= ckt:
        raise ValueError(f"Saluran {point.id} hanya memiliki {ckt} sirkuit; sirkuit {point.circuit} tidak ada.")
    if not 0.0 <= float(point.pos) <= 100.0:
        raise ValueError(f"Posisi gangguan pada saluran {point.id} harus 0 sampai 100 %.")
    return line


def build_fault_case(
    net: Network, year: int, island_bus_ids: list, point: FaultPoint, case: str, typ: Typicals, base_mva: float = 100.0,
    method_c: Optional[float] = None, topo: Optional[Reduced] = None, ansi: Optional[str] = None, dc: bool = False,
) -> FaultCase:
    """Jaringan urutan satu pulau model hitung (`island_bus_ids`: id bus hasil `topology.reduce`, termasuk bus
    bintang) dengan titik gangguan `point`. Data elemen diandaikan sudah diperiksa (sama dengan hitungan semua bus).
    `method_c` = fc/f menyusun jaringan metode C untuk kappa (lihat docstring modul; hanya Y1 yang berlaku); urutan
    bus sama dengan kasus biasa. `dc` = True (hanya bersama `method_c`): jaringan metode C komponen DC idc, mesin
    sinkron memakai R stator nyata X"d / X/R mesin (`xr_g`,
    kosong = tipikal), bukan R"Gf. `ansi` = "x" | "r" menyusun jaringan ANSI hanya
    reaktansi atau hanya resistansi (lihat docstring modul; kasus harus "max", tidak bersama `method_c`).
    `topo` = hasil `reduce(net, year)` yang sudah ada (hanya dibaca), agar tidak direduksi ulang.

    ValueError (pesan Indonesia) bila titik tidak ada pada pulau."""
    if case not in ("max", "min"):
        raise ValueError("Kasus harus 'max' atau 'min'.")
    if dc and method_c is None:
        raise ValueError("Jaringan komponen DC memerlukan metode C.")
    if ansi is not None:
        if ansi not in ("x", "r"):
            raise ValueError("Jaringan ANSI harus 'x' atau 'r'.")
        if case != "max" or method_c is not None:
            raise ValueError("Jaringan ANSI selalu kasus maksimum dan tidak bersama metode C.")
    if topo is None:
        topo = reduce(net, year)
    cnet = topo.net
    island = set(island_bus_ids)
    _check_point(net, topo, year, island, point)
    log = TypicalLog()
    bld = _Builder(case, typ, float(base_mva), log, float(net.f_hz), None if method_c is None else float(method_c), ansi,
                   bool(dc))
    bm = cnet.bus_map()
    for b in island_bus_ids:
        bld.bus(b, float(bm[b].kv), "" if b in topo.stars else b)

    fault_bus = bld.index[topo.alias.get(point.id, point.id)] if point.kind == "bus" else None
    for l in cnet.lines:
        if l.cod <= year and l.a in island and l.b in island:
            at = bld.line(l, point)
            if at is not None:
                fault_bus = at
    t3_by_id = {t.id: t for t in net.trafo3s}
    windings: dict = {}
    for t in cnet.trafos:
        if t.cod > year or t.a not in island or t.b not in island:
            continue
        if t.id in topo.windings:
            t3, side = topo.windings[t.id]
            windings.setdefault(t3, {})[side] = bld.index[t.a if side == "hv" else t.b]
        else:
            bld.trafo(t)
    for t3, outer in windings.items():
        bld.trafo3(t3_by_id[t3], outer, bld.index[f"{t3}*"])
    for g in cnet.gens:
        if in_service(g, year) and g.bus in island:
            bld.source(g, bld.index[g.bus])

    Y, Yf, Yt = bld.matrices()
    kv = np.array(bld.kv, dtype=float)
    c = np.ones(kv.size) if ansi else np.array([c_factor(v, case) for v in kv], dtype=float)
    return FaultCase(
        bld.buses, bld.model_bus, kv, c, Y, Yf, Yt, bld.branches, bld.vsources, bld.isources, float(base_mva),
        int(fault_bus), log, bld.method_c, ansi, tuple(bld.shorts), bld.dc,
    )

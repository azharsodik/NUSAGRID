"""Pengaturan lapisan ubin: disimpan di QSettings pengguna, tidak pernah di berkas model, dan dialog "Lapisan peta".

Kunci API hanya disimpan di sini dan hanya dikirim ke server ubin yang diatur pengguna. Di layar kunci hanya tampil
di isian bermode sandi.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, replace
from typing import Optional

from PySide6.QtCore import QSettings, QStandardPaths, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QRadioButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
)

from nusagrid.core.tile_store import CACHE_MB_RANGE, DEFAULT_CACHE_MB, TileCache, open_mbtiles
from nusagrid.core.tiles import check_template
from nusagrid.fmt import fm

from .widgets import Label, LineInput, TextButton

MODES = ("none", "xyz", "mbtiles")
OPACITY_RANGE = (30, 100)
MAXZOOM_RANGE = (0, 22)
CACHE_ENV = "NUSAGRID_TILE_CACHE"


@dataclass
class TileSettings:
    mode: str = "none"  # "none", "xyz" atau "mbtiles"
    url: str = ""
    key: str = ""
    attribution: str = ""
    maxzoom: int = 19
    mbtiles: str = ""
    opacity: int = 100
    offline: bool = False
    cache_mb: int = DEFAULT_CACHE_MB

    def __repr__(self) -> str:  # kunci API tidak boleh muncul di log atau pesan galat
        return (f"TileSettings(mode={self.mode!r}, url={self.url!r}, key={'***' if self.key else ''!r}, "
                f"attribution={self.attribution!r}, maxzoom={self.maxzoom}, mbtiles={self.mbtiles!r}, "
                f"opacity={self.opacity}, offline={self.offline}, cache_mb={self.cache_mb})")


def _str(s: QSettings, key: str, default: str = "") -> str:
    v = s.value(key, default)
    return default if v is None else str(v)


def _int(s: QSettings, key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(s.value(key, default))
    except (TypeError, ValueError):
        return default
    return v if lo <= v <= hi else default


def _bool(s: QSettings, key: str, default: bool) -> bool:
    v = s.value(key, default)
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes")
    try:
        return bool(int(v))
    except (TypeError, ValueError):
        return default


def load_tile_settings(s: QSettings) -> TileSettings:
    """Pengaturan dari QSettings. Nilai yang salah atau di luar rentang diganti nilai bawaan."""
    d = TileSettings()
    mode = _str(s, "tiles/mode", d.mode)
    return TileSettings(
        mode=mode if mode in MODES else d.mode,
        url=_str(s, "tiles/url"),
        key=_str(s, "tiles/key"),
        attribution=_str(s, "tiles/attribution"),
        maxzoom=_int(s, "tiles/maxzoom", d.maxzoom, *MAXZOOM_RANGE),
        mbtiles=_str(s, "tiles/mbtiles"),
        opacity=_int(s, "tiles/opacity", d.opacity, *OPACITY_RANGE),
        offline=_bool(s, "tiles/offline", d.offline),
        cache_mb=_int(s, "tiles/cacheMB", d.cache_mb, *CACHE_MB_RANGE),
    )


def save_tile_settings(s: QSettings, t: TileSettings) -> None:
    s.setValue("tiles/mode", t.mode)
    s.setValue("tiles/url", t.url)
    s.setValue("tiles/key", t.key)
    s.setValue("tiles/attribution", t.attribution)
    s.setValue("tiles/maxzoom", int(t.maxzoom))
    s.setValue("tiles/mbtiles", t.mbtiles)
    s.setValue("tiles/opacity", int(t.opacity))
    s.setValue("tiles/offline", bool(t.offline))
    s.setValue("tiles/cacheMB", int(t.cache_mb))


def cache_path() -> str:
    """Berkas cache ubin. ``NUSAGRID_TILE_CACHE`` (path berkas) menggantikan lokasi bawaan."""
    env = os.environ.get(CACHE_ENV, "").strip()
    if env:
        return env
    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
    return os.path.join(folder or os.path.join(tempfile.gettempdir(), "NUSAGRID"), "tiles.sqlite")


# ------------------------------------------------------------------ dialog "Lapisan peta"
MB = 1024 * 1024


class TileDialog(QDialog):
    """Dialog "Lapisan peta": tanpa lapisan, server XYZ, atau berkas MBTiles, ditambah opasitas, mode offline, dan
    cache disk. "Terapkan" nonaktif selama isian tidak sah; pesan galatnya tampil di bawah isian.

    ``cache`` adalah cache milik pengunduh yang sedang aktif (lapisan XYZ), atau None. Tanpa cache aktif, dialog
    membuka berkas cache sendiri untuk label isi dan tombol "Kosongkan cache", lalu menutupnya saat dialog selesai
    (di Windows berkas sqlite yang masih terbuka terkunci). Bila batas cache diubah, batas baru langsung diterapkan
    ke cache saat dialog diterima.
    """

    def __init__(self, settings: TileSettings, cache: Optional[TileCache], parent=None):
        super().__init__(parent)
        self._initial = settings
        self._own_cache = cache is None
        self._cache = cache if cache is not None else TileCache(cache_path(), int(settings.cache_mb) * MB)
        self._mbtiles_path = settings.mbtiles
        self._mbtiles_error: Optional[str] = None
        self.setWindowTitle("Lapisan peta")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        def section(text: str) -> None:
            lay.addWidget(Label(text, "overline"))

        def field(text: str):
            return Label(text, "field")

        # sumber lapisan
        section("Sumber")
        self.mode_none = QRadioButton("Tanpa lapisan")
        self.mode_xyz = QRadioButton("Server XYZ")
        self.mode_mbtiles = QRadioButton("Berkas MBTiles")
        self._modes = QButtonGroup(self)
        row = QHBoxLayout()
        row.setSpacing(16)
        for b in (self.mode_none, self.mode_xyz, self.mode_mbtiles):
            self._modes.addButton(b)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

        # server XYZ
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        self.url = LineInput(settings.url, "tx")
        self.url.setPlaceholderText("https://server.contoh/{z}/{x}/{y}.png?key={key}")
        self.key = LineInput(settings.key, "tx")
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setToolTip("Hanya disimpan di pengaturan pengguna dan hanya dikirim ke server ubin di atas")
        self.attribution = LineInput(settings.attribution, "tx")
        self.attribution.setPlaceholderText("© Penyedia ubin")
        self.maxzoom = QSpinBox()
        self.maxzoom.setRange(*MAXZOOM_RANGE)
        self.maxzoom.setValue(int(settings.maxzoom))
        self.maxzoom.setFixedWidth(96)
        self._xyz_widgets = [self.url, self.key, self.attribution, self.maxzoom]
        for r, (text, w) in enumerate((("Templat URL", self.url), ("Kunci API", self.key),
                                       ("Atribusi", self.attribution), ("Zoom maksimum", self.maxzoom))):
            lb = field(text)
            grid.addWidget(lb, r, 0)
            grid.addWidget(w, r, 1, alignment=Qt.AlignmentFlag.AlignLeft if w is self.maxzoom else Qt.AlignmentFlag(0))
            self._xyz_widgets.append(lb)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)

        # berkas MBTiles
        row = QHBoxLayout()
        row.setSpacing(10)
        self.pick_btn = TextButton("Pilih berkas…", None, "secondary", small=True)
        self.pick_btn.clicked.connect(self._pick)
        self.path_label = Label(settings.mbtiles, "note")
        self.path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.pick_btn)
        row.addWidget(self.path_label, 1)
        lay.addLayout(row)
        self._mbtiles_widgets = [self.pick_btn, self.path_label]

        self.error = Label("", "caution-text", wrap=True)
        self.error.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        lay.addWidget(self.error)

        # tampilan
        section("Tampilan")
        row = QHBoxLayout()
        row.setSpacing(10)
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(*OPACITY_RANGE)
        self.opacity.setValue(int(settings.opacity))
        self.opacity_label = Label("", "field-value")
        self.opacity_label.setMinimumWidth(48)
        self.opacity.valueChanged.connect(self._opacity_changed)
        row.addWidget(field("Opasitas"))
        row.addWidget(self.opacity, 1)
        row.addWidget(self.opacity_label)
        lay.addLayout(row)
        self.offline = QCheckBox("Mode offline (hanya cache)")
        self.offline.setChecked(bool(settings.offline))
        self.offline.setToolTip("Ubin hanya diambil dari cache disk; tidak ada unduhan")
        lay.addWidget(self.offline)

        # cache disk
        section("Cache disk")
        row = QHBoxLayout()
        row.setSpacing(10)
        self.cache_mb = QSpinBox()
        self.cache_mb.setRange(*CACHE_MB_RANGE)
        self.cache_mb.setSingleStep(50)
        self.cache_mb.setValue(int(settings.cache_mb))
        self.cache_mb.setFixedWidth(96)
        self.cache_label = Label("", "note")
        self.clear_btn = TextButton("Kosongkan cache", None, "secondary", small=True)
        self.clear_btn.clicked.connect(self._clear_cache)
        row.addWidget(field("Batas cache (MB)"))
        row.addWidget(self.cache_mb)
        row.addWidget(self.cache_label, 1)
        row.addWidget(self.clear_btn)
        lay.addLayout(row)

        row = QHBoxLayout()
        row.addStretch(1)
        no = TextButton("Batal", None, "secondary")
        self.apply_btn = TextButton("Terapkan", None, "primary")
        no.clicked.connect(self.reject)
        self.apply_btn.clicked.connect(self.accept)
        row.addWidget(no)
        row.addWidget(self.apply_btn)
        lay.addLayout(row)

        {"xyz": self.mode_xyz, "mbtiles": self.mode_mbtiles}.get(settings.mode, self.mode_none).setChecked(True)
        self._check_mbtiles()
        for b in (self.mode_none, self.mode_xyz, self.mode_mbtiles):
            b.toggled.connect(self._validate)
        self.url.textChanged.connect(self._validate)
        self._opacity_changed(self.opacity.value())
        self._show_cache()
        self._validate()

    # ------------------------------------------------------------ hasil
    def mode(self) -> str:
        if self.mode_xyz.isChecked():
            return "xyz"
        return "mbtiles" if self.mode_mbtiles.isChecked() else "none"

    def result_settings(self) -> TileSettings:
        return replace(self._initial, mode=self.mode(), url=self.url.text().strip(), key=self.key.text(),
                       attribution=self.attribution.text().strip(), maxzoom=self.maxzoom.value(),
                       mbtiles=self._mbtiles_path, opacity=self.opacity.value(), offline=self.offline.isChecked(),
                       cache_mb=self.cache_mb.value())

    # ------------------------------------------------------------ MBTiles
    def choose_mbtiles(self) -> str:
        """Path berkas MBTiles yang dipilih pengguna, atau "" bila dibatalkan (dapat diganti saat uji)."""
        start = os.path.dirname(self._mbtiles_path) if self._mbtiles_path else ""
        path, _ = QFileDialog.getOpenFileName(self, "Pilih berkas MBTiles", start, "MBTiles (*.mbtiles);;Semua berkas (*)")
        return path

    def set_mbtiles_path(self, path: str) -> None:
        self._mbtiles_path = path
        self.path_label.setText(path)
        self.path_label.setToolTip(path)
        self._check_mbtiles()
        self._validate()

    def _pick(self) -> None:
        path = self.choose_mbtiles()
        if path:
            self.set_mbtiles_path(path)

    def _check_mbtiles(self) -> None:
        """Berkas dibuka sekali untuk diperiksa lalu langsung ditutup (Windows: berkas terbuka terkunci)."""
        if not self._mbtiles_path:
            self._mbtiles_error = "Pilih berkas MBTiles."
            return
        mb, self._mbtiles_error = open_mbtiles(self._mbtiles_path)
        if mb is not None:
            mb.close()

    # ------------------------------------------------------------ isian
    def _validate(self, *_args) -> None:
        mode = self.mode()
        for w in self._xyz_widgets:
            w.setEnabled(mode == "xyz")
        for w in self._mbtiles_widgets:
            w.setEnabled(mode == "mbtiles")
        self.offline.setEnabled(mode == "xyz")
        err = check_template(self.url.text()) if mode == "xyz" else self._mbtiles_error if mode == "mbtiles" else None
        self.url.set_bad(mode == "xyz" and err is not None)
        self.error.setText(err or "")
        self.error.setVisible(bool(err))
        self.apply_btn.setEnabled(err is None)

    def _opacity_changed(self, v: int) -> None:
        self.opacity_label.setText(f"{v} %")

    # ------------------------------------------------------------ cache
    def _show_cache(self) -> None:
        self.cache_label.setText(f"Terpakai {fm(self._cache.total_bytes() / MB, 1)} MB")
        self.clear_btn.setEnabled(self._cache.ok)

    def _clear_cache(self) -> None:
        self._cache.clear()
        self._show_cache()

    def accept(self) -> None:
        if not self.apply_btn.isEnabled():
            return
        if self.cache_mb.value() != int(self._initial.cache_mb):
            self._cache.set_limit(self.cache_mb.value() * MB)  # LRU memangkas cache sekarang, bukan saat unduhan berikut
        super().accept()

    def done(self, r: int) -> None:  # noqa: D401 (accept, reject, dan tombol tutup jendela lewat sini)
        if self._own_cache:
            self._cache.close()
        super().done(r)

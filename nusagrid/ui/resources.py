"""Sumber daya antarmuka: lokasi aset, pendaftaran font, ikon SVG berwarna, dan pembuat QFont.

Ikon NUSAGRID memakai currentColor; di sini warnanya diganti saat dirender sehingga satu berkas SVG
bisa tampil di tema terang maupun gelap.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ASSETS = Path(__file__).resolve().parent.parent / "assets"
ICON_DIR = ASSETS / "icons"
LOGO_DIR = ASSETS / "logo"
FONT_DIR = ASSETS / "fonts"

SANS = "Plus Jakarta Sans"
MONO = "JetBrains Mono"

_fonts_ok: dict = {}


def register_fonts() -> dict:
    """Daftarkan font yang dibundel. Mengembalikan {nama berkas: [keluarga]} untuk diagnosis."""
    if _fonts_ok:
        return _fonts_ok
    for f in sorted(FONT_DIR.glob("*.ttf")):
        ident = QFontDatabase.addApplicationFont(str(f))
        _fonts_ok[f.name] = QFontDatabase.applicationFontFamilies(ident) if ident >= 0 else []
    return _fonts_ok


def fonts_available() -> bool:
    fams = set(QFontDatabase.families())
    return SANS in fams and MONO in fams


def _dpi() -> float:
    scr = QGuiApplication.primaryScreen()
    d = scr.logicalDotsPerInch() if scr is not None else 96.0
    return d if d and d > 0 else 96.0


_WEIGHT = {
    300: QFont.Weight.Light,
    400: QFont.Weight.Normal,
    500: QFont.Weight.Medium,
    600: QFont.Weight.DemiBold,
    700: QFont.Weight.Bold,
    800: QFont.Weight.ExtraBold,
}


def qfont(family: str, px: float, weight: int = 400, italic: bool = False, spacing_em: float = 0.0) -> QFont:
    """QFont dengan ukuran dalam piksel CSS (boleh pecahan, mis. 12,5) dan bobot numerik."""
    f = QFont(family)
    f.setPointSizeF(px * 72.0 / _dpi())
    f.setWeight(_WEIGHT.get(weight, QFont.Weight.Normal))
    f.setItalic(italic)
    if spacing_em:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing_em * px)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def sans(px: float, weight: int = 400, italic: bool = False, spacing_em: float = 0.0) -> QFont:
    return qfont(SANS, px, weight, italic, spacing_em)


def mono(px: float, weight: int = 500, italic: bool = False) -> QFont:
    return qfont(MONO, px, weight, italic)


# ------------------------------------------------------------------ ikon
@lru_cache(maxsize=None)
def _svg_text(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def icon_file(name: str) -> Path:
    return ICON_DIR / f"{name}.svg"


def _dpr() -> float:
    scr = QGuiApplication.primaryScreen()
    return float(scr.devicePixelRatio()) if scr is not None else 1.0


@lru_cache(maxsize=1024)
def _pixmap(name: str, size: int, color: str, dpr: float) -> QPixmap:
    svg = _svg_text(str(icon_file(name))).replace("currentColor", color)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    px = max(1, int(round(size * dpr)))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(p, QRectF(0, 0, px, px))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def pixmap(name: str, size: int, color) -> QPixmap:
    """Ikon `name` pada ukuran `size` (px logis) berwarna `color` (QColor atau '#RRGGBB')."""
    c = color.name(QColor.NameFormat.HexRgb) if isinstance(color, QColor) else str(color)
    return _pixmap(name, size, c, _dpr())


def icon(name: str, color, size: int = 16) -> QIcon:
    return QIcon(pixmap(name, size, color))


def logo_path(variant: str = "horizontal-reversed") -> Path:
    return LOGO_DIR / f"nusagrid-logo-{variant}.svg"


def app_icon() -> QIcon:
    ic = QIcon()
    for s in (32, 64, 256):
        f = LOGO_DIR / f"nusagrid-app-{s}.png"
        if f.exists():
            ic.addFile(str(f), QSize(s, s))
    return ic

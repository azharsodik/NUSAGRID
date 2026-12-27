"""Tema terang dan gelap dari token desain.

Satu objek `theme` dipakai bersama. Widget buatan sendiri membaca `theme.p` saat menggambar; widget
standar (isian, bilah gulir, tooltip) diberi gaya lewat QSS yang dibangkitkan dari token yang sama.
"""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from ..tokens import DARK, LIGHT

# Warna kepala jendela tetap sama di kedua tema (sesuai rancangan).
HEADER = {
    "bg": "#12304A",
    "ink": "#F4F7F9",
    "muted": "#B8CAD8",
    "line": "#5A7893",
    "accent": "#22A6B3",
}


@lru_cache(maxsize=None)
def _qcolor(hexstr: str) -> QColor:
    return QColor(hexstr)


class Theme(QObject):
    changed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.name = "light"
        self.p: dict = dict(LIGHT)

    @property
    def dark(self) -> bool:
        return self.name == "dark"

    def set(self, name: str) -> None:
        if name not in ("light", "dark") or name == self.name:
            return
        self.name = name
        self.p = dict(DARK if name == "dark" else LIGHT)
        apply_to_app()
        self.changed.emit(name)

    def toggle(self) -> None:
        self.set("light" if self.dark else "dark")

    def c(self, key: str) -> QColor:
        """QColor untuk kunci token (dengan cache)."""
        return QColor(_qcolor(self.p[key]))

    def rgba(self, key: str, alpha: float) -> QColor:
        col = self.c(key)
        col.setAlphaF(max(0.0, min(1.0, alpha)))
        return col


theme = Theme()

_QSS = """
QToolTip {
    background: @surface-raised@; color: @ink-strong@;
    border: 1px solid @line-strong@; padding: 4px 8px;
}
QLineEdit {
    background: @surface-raised@; color: @ink-strong@;
    border: 1px solid @line-strong@; border-radius: 4px; padding: 0 8px;
    selection-background-color: @selection@; selection-color: @ink-strong@;
}
QLineEdit:focus { border: 2px solid @focus-ring@; padding: 0 7px; }
QLineEdit[bad="true"] { border: 1px solid @alarm-fill@; background: @alarm-bg@; }
QLineEdit[bad="true"]:focus { border: 2px solid @alarm-fill@; padding: 0 7px; }
QLineEdit:disabled { background: @offline-bg@; color: @offline-ink@; }
QComboBox {
    background: @surface-raised@; color: @ink-strong@;
    border: 1px solid @line-strong@; border-radius: 4px; padding: 0 8px;
}
QComboBox::drop-down { border: 0; width: 22px; }
QComboBox:focus { border: 2px solid @focus-ring@; padding: 0 7px; }
QComboBox[bad="true"] { border: 1px solid @alarm-fill@; background: @alarm-bg@; }
QComboBox QAbstractItemView {
    background: @surface-raised@; color: @ink@; border: 1px solid @line-strong@;
    selection-background-color: @selection@; selection-color: @ink-strong@;
}
QScrollArea { border: 0; background: transparent; }
QAbstractScrollArea { background: transparent; }
QScrollBar:vertical { background: transparent; width: 12px; margin: 0; }
QScrollBar::handle:vertical { background: @line-strong@; border-radius: 3px; min-height: 28px; margin: 2px 3px 2px 3px; }
QScrollBar::handle:vertical:hover { background: @ink-muted@; }
QScrollBar:horizontal { background: transparent; height: 12px; margin: 0; }
QScrollBar::handle:horizontal { background: @line-strong@; border-radius: 3px; min-width: 28px; margin: 3px 2px 3px 2px; }
QScrollBar::handle:horizontal:hover { background: @ink-muted@; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; background: none; border: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QMenu {
    background: @surface-raised@; color: @ink@; border: 1px solid @line-strong@; padding: 4px;
}
QMenu::item { padding: 6px 18px; border-radius: 4px; }
QMenu::item:selected { background: @selection@; color: @ink-strong@; }
QMenu::separator { height: 1px; background: @line@; margin: 4px 6px; }
QMessageBox, QDialog { background: @surface@; }
QTableCornerButton::section { background: @surface-sunken@; border: 0; }
"""


def qss() -> str:
    out = _QSS
    for k, v in theme.p.items():
        out = out.replace(f"@{k}@", v)
    return out


def make_palette() -> QPalette:
    p = theme.p
    pal = QPalette()
    def col(k: str) -> QColor:
        return QColor(p[k])
    pal.setColor(QPalette.ColorRole.Window, col("surface"))
    pal.setColor(QPalette.ColorRole.WindowText, col("ink"))
    pal.setColor(QPalette.ColorRole.Base, col("surface-raised"))
    pal.setColor(QPalette.ColorRole.AlternateBase, col("surface-sunken"))
    pal.setColor(QPalette.ColorRole.Text, col("ink"))
    pal.setColor(QPalette.ColorRole.Button, col("surface-raised"))
    pal.setColor(QPalette.ColorRole.ButtonText, col("ink-strong"))
    pal.setColor(QPalette.ColorRole.Highlight, col("selection"))
    pal.setColor(QPalette.ColorRole.HighlightedText, col("ink-strong"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, col("surface-raised"))
    pal.setColor(QPalette.ColorRole.ToolTipText, col("ink-strong"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, col("ink-muted"))
    pal.setColor(QPalette.ColorRole.Link, col("grid-blue"))
    pal.setColor(QPalette.ColorRole.BrightText, col("alarm-fill"))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, col("offline-ink"))
    return pal


def apply_to_app() -> None:
    app = QApplication.instance()
    if app is None:
        return
    app.setPalette(make_palette())
    app.setStyleSheet(qss())

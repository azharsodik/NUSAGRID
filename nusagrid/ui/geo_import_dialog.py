"""Dialog "Impor lokasi dan rute": ringkasan rencana impor geografis sebelum diterapkan."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout

from ..core.geo_match import GeoImportPlan
from .widgets import Label, TextButton, VScroll


class GeoImportDialog(QDialog):
    """Ringkasan `GeoImportPlan` dengan tombol "Terapkan" dan "Batal". Peringatan pembacaan berkas (mis. koordinat
    tidak sah) tampil di area tersendiri yang dapat digulir; `warnings` None bila tidak ada peringatan."""

    def __init__(self, plan: GeoImportPlan, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Impor lokasi dan rute")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        self.summary = Label("\n".join(plan.summary_lines()), "body", wrap=True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)  # nama dari berkas tidak ditafsirkan sebagai HTML
        # ringkasan bisa lebih tinggi dari layar; digulir supaya tidak ada baris yang terpotong diam-diam
        self.summary_scroll = VScroll()
        self.summary_scroll.setMinimumHeight(160)
        self.summary_scroll.lay.addWidget(self.summary)
        self.summary_scroll.lay.addStretch(1)
        lay.addWidget(self.summary_scroll, 1)

        self.warnings = None
        if plan.warnings:
            lay.addWidget(Label(f"Peringatan ({len(plan.warnings)})", "overline"))
            self.warnings = QPlainTextEdit("\n".join(plan.warnings))
            self.warnings.setReadOnly(True)
            self.warnings.setFixedHeight(120)
            lay.addWidget(self.warnings)

        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel_btn = TextButton("Batal", None, "secondary")
        self.apply_btn = TextButton("Terapkan", None, "primary")
        for b, label in ((self.cancel_btn, "Batal"), (self.apply_btn, "Terapkan")):
            b.setText(label)  # TextButton menggambar sendiri; ini hanya supaya text() terisi
            row.addWidget(b)
        self.cancel_btn.clicked.connect(self.reject)
        self.apply_btn.clicked.connect(self.accept)
        lay.addLayout(row)

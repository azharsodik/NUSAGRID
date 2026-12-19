"""Perubahan model yang diusulkan sebuah temuan: operasi tunggal dan kumpulannya (patch).

Detektor hanya membuat Patch; model berubah hanya lewat Document.apply_patches, yang memeriksa nilai lama
setiap operasi dan menerapkan semuanya dalam satu perintah undo.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..fmt import code, kv_text
from .constants import KIND_NAME


@dataclass(frozen=True)
class Op:
    action: str  # set | add | del
    kind: str
    id: str
    field: str = ""
    old: object = None
    new: object = None
    # add: kamus elemen (bentuk asdict) yang dibuat; del: salinan elemen yang dihapus, hanya untuk tampilan
    element: Optional[dict] = None


@dataclass(frozen=True)
class Patch:
    label: str
    ops: tuple


def _val(v) -> str:
    if v is None:
        return "kosong"
    if isinstance(v, float):
        return f"{v:g}".replace(".", ",")
    return str(v)


def describe_op(op: Op) -> str:
    name = KIND_NAME.get(op.kind, op.kind)
    if op.action == "add":
        return f"Tambah {name.lower()} {op.id}"
    if op.action == "del":
        return f"Hapus {name.lower()} {op.id}"
    ident = code(op.id) if op.kind == "bus" else op.id
    if op.kind == "bus" and op.field == "kv":
        return f"{name} {ident}: Tegangan {kv_text(op.old)} → {kv_text(op.new)} kV"
    return f"{name} {ident}: {op.field} {_val(op.old)} → {_val(op.new)}"

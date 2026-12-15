"""Token desain NUSAGRID untuk aplikasi Python (mis. PySide6/Qt).

Dibuat otomatis dari tokens.json; jangan diubah tangan. Sumber kebenaran tetap tokens.json.
Warna status selalu dipasangkan dengan bentuk dan kata (lihat docs/01-Panduan-UI.md), bukan warna saja.
"""

LIGHT = {'navy': '#12304A',
 'grid-blue': '#1677A8',
 'energy-cyan': '#22A6B3',
 'cloud-white': '#F4F7F9',
 'graphite': '#243746',
 'surface': '#F4F7F9',
 'surface-raised': '#FFFFFF',
 'surface-sunken': '#E8EEF2',
 'ink': '#243746',
 'ink-strong': '#12304A',
 'ink-muted': '#566774',
 'line': '#D5DEE5',
 'line-strong': '#7F919F',
 'action': '#12304A',
 'action-hover': '#0A2134',
 'on-action': '#FFFFFF',
 'selection': '#DDEEF8',
 'ok-ink': '#135E88',
 'ok-bg': '#E2F0F9',
 'caution-fill': '#E6A000',
 'on-caution': '#2B1B00',
 'caution-ink': '#7A4C00',
 'caution-bg': '#FFF3D4',
 'alarm-fill': '#C8281C',
 'alarm-ink': '#A31F16',
 'alarm-bg': '#FDE8E6',
 'offline-fill': '#84929E',
 'offline-ink': '#55636F',
 'offline-bg': '#ECEFF2',
 'kv-500': '#4B2E83',
 'kv-275': '#2F4F9E',
 'kv-150': '#0B7FB0',
 'kv-70': '#0E8579',
 'kv-20': '#9A5B2E',
 'kv-lv': '#677682',
 'gen-coal': '#3E4750',
 'gen-gas': '#E07A2F',
 'gen-diesel': '#7A4B33',
 'gen-hydro': '#1F6FB2',
 'gen-geothermal': '#B04A3A',
 'gen-solar': '#F2C12E',
 'gen-wind': '#7CC6E3',
 'gen-bio': '#5E9A3A',
 'gen-nuclear': '#C2477A',
 'gen-bess': '#7B5CC0',
 'focus-ring': '#1677A8',
 'ok-fill': '#1677A8',
 'gen-import': '#22A6B3',
 'gen-other': '#677682'}

DARK = {'navy': '#1C4466',
 'grid-blue': '#5AAEDD',
 'energy-cyan': '#2EC0CD',
 'cloud-white': '#F4F7F9',
 'graphite': '#243746',
 'surface': '#0B1724',
 'surface-raised': '#11253A',
 'surface-sunken': '#07111B',
 'ink': '#E2EAF0',
 'ink-strong': '#FFFFFF',
 'ink-muted': '#9CB0C1',
 'line': '#213A52',
 'line-strong': '#5A7893',
 'action': '#2EC0CD',
 'action-hover': '#62D4DE',
 'on-action': '#04131D',
 'selection': '#16405F',
 'ok-ink': '#9ED2F2',
 'ok-bg': '#10324D',
 'caution-fill': '#F2B32A',
 'on-caution': '#2B1B00',
 'caution-ink': '#F7CF73',
 'caution-bg': '#3A2C0A',
 'alarm-fill': '#F05A4D',
 'alarm-ink': '#FFA39A',
 'alarm-bg': '#451A17',
 'offline-fill': '#63778A',
 'offline-ink': '#A9B8C5',
 'offline-bg': '#1B2B3A',
 'kv-500': '#B09DF0',
 'kv-275': '#8FA9F2',
 'kv-150': '#5CC0EA',
 'kv-70': '#4FD1BE',
 'kv-20': '#E3A574',
 'kv-lv': '#A3B1BC',
 'gen-coal': '#8D98A3',
 'gen-gas': '#F29A5C',
 'gen-diesel': '#C28E6E',
 'gen-hydro': '#5EA6E3',
 'gen-geothermal': '#E07E6C',
 'gen-solar': '#F6D15C',
 'gen-wind': '#9AD6EC',
 'gen-bio': '#8CC86A',
 'gen-nuclear': '#E883AA',
 'gen-bess': '#A88EE6',
 'focus-ring': '#5AAEDD',
 'ok-fill': '#5AAEDD',
 'gen-import': '#2EC0CD',
 'gen-other': '#A3B1BC'}

SPACING_PX = {'space-1': 4,
 'space-2': 8,
 'space-3': 12,
 'space-4': 16,
 'space-5': 24,
 'space-6': 32,
 'space-7': 48,
 'space-8': 64}

RADIUS_PX = {'radius-sm': 4, 'radius-md': 8, 'radius-lg': 12, 'radius-pill': 999}

STROKE_PX = {'stroke-hairline': 1.0,
 'stroke-icon': 1.5,
 'stroke-kv-500': 4.0,
 'stroke-kv-275': 3.5,
 'stroke-kv-150': 3.0,
 'stroke-kv-70': 2.5,
 'stroke-kv-20': 2.0,
 'stroke-kv-lv': 1.5}

TYPE_SCALE = {'display': {'family': 'sans', 'size_px': 56, 'line_px': 60, 'weight': 800, 'letter_spacing': '-0.02em'},
 'h1': {'family': 'sans', 'size_px': 36, 'line_px': 44, 'weight': 700, 'letter_spacing': '-0.01em'},
 'h2': {'family': 'sans', 'size_px': 28, 'line_px': 36, 'weight': 700, 'letter_spacing': '-0.005em'},
 'h3': {'family': 'sans', 'size_px': 21, 'line_px': 28, 'weight': 600, 'letter_spacing': '0'},
 'h4': {'family': 'sans', 'size_px': 17, 'line_px': 24, 'weight': 600, 'letter_spacing': '0'},
 'body-lg': {'family': 'sans', 'size_px': 17, 'line_px': 28, 'weight': 400, 'letter_spacing': '0'},
 'body': {'family': 'sans', 'size_px': 15, 'line_px': 24, 'weight': 400, 'letter_spacing': '0'},
 'body-sm': {'family': 'sans', 'size_px': 13, 'line_px': 20, 'weight': 400, 'letter_spacing': '0'},
 'label': {'family': 'sans', 'size_px': 13, 'line_px': 16, 'weight': 600, 'letter_spacing': '0'},
 'overline': {'family': 'sans', 'size_px': 11, 'line_px': 16, 'weight': 700, 'letter_spacing': '0.12em'},
 'data-xl': {'family': 'sans', 'size_px': 28, 'line_px': 32, 'weight': 600, 'letter_spacing': '-0.01em'},
 'data': {'family': 'mono', 'size_px': 13, 'line_px': 20, 'weight': 400, 'letter_spacing': '0'},
 'data-sm': {'family': 'mono', 'size_px': 11, 'line_px': 14, 'weight': 500, 'letter_spacing': '0'}}

FONT_SANS = '"Plus Jakarta Sans", Aptos, "Segoe UI", system-ui, sans-serif'
FONT_MONO = '"JetBrains Mono", "Cascadia Mono", Consolas, ui-monospace, monospace'

# Tebal garis dan warna per level tegangan (diagram satu garis)
KV_LEVELS = ["kv-500", "kv-275", "kv-150", "kv-70", "kv-20", "kv-lv"]


def palette(theme: str = "light") -> dict:
    """Kembalikan kamus warna untuk tema 'light' atau 'dark'."""
    if theme not in ("light", "dark"):
        raise ValueError("tema harus 'light' atau 'dark'")
    return LIGHT if theme == "light" else DARK


def kv_style(level: str, theme: str = "light") -> tuple:
    """(warna, tebal px) untuk level tegangan, mis. kv_style('kv-150')."""
    p = palette(theme)
    return p[level], STROKE_PX["stroke-" + level]

# Fixture MATPOWER

Berkas kasus diunduh pada 2026-12-15 dari
`https://raw.githubusercontent.com/MATPOWER/matpower/master/data/<nama>.m`
dan disalin tanpa perubahan:

- `case14.m` (IEEE 14 bus)
- `case_ieee30.m` (IEEE 30 bus)
- `case118.m` (IEEE 118 bus)

Lisensi: MATPOWER, BSD-3-Clause.

## Mengapa `case_ieee30.m`, bukan `case30.m`

`case30.m` di MATPOWER adalah varian Alsac-Stott yang VM-nya semua 1,0 dan VA-nya 0, jadi tidak
punya solusi tercatat untuk dibandingkan. `case_ieee30.m` membawa solusi tercatat IEEE 30 bus.

// Membuat network_golden.json dari kode prototipe (prototype_model.js) sebagai acuan uji Python.
// Jalankan: node gen_golden.js > network_golden.json
const m = require('./prototype_model.js');
const fs = require('fs');

// Disalin dari framework/common.js dan source/network/comp.js (prototipe)
const fm = (x, d = 0) => { if (x === null || x === undefined || isNaN(x)) return '–'; const s = Math.abs(x).toFixed(d); const a = s.split('.'); const i = a[0].replace(/\B(?=(\d{3})+(?!\d))/g, '.'); return (x < 0 && +s !== 0 ? '−' : '') + i + (a[1] ? ',' + a[1] : ''); };
const parseNum = (s) => { s = String(s == null ? '' : s).trim().replace(/\s/g, ''); if (s === '') return null; let t = s; if (t.indexOf(',') >= 0) t = t.replace(/\./g, '').replace(',', '.'); else if (/^\d{1,3}(\.\d{3})+$/.test(t)) t = t.replace(/\./g, ''); const n = +t; return isFinite(n) ? n : NaN; };

const years = [2026, 2030, 2035];
const cases = {};
function add(name, f) {
  const M = m.initModel();
  f(M);
  const res = {};
  for (const y of years) res[y] = { issues: m.validate(M, y), components: m.components(M, y) };
  cases[name] = { model: M, results: res };
}
const bus = (M, id) => M.buses.find(b => b.id === id);
const line = (M, id) => M.lines.find(l => l.id === id);
const gen = (M, id) => M.gens.find(g => g.id === id);

add('dasar', M => {});
add('bus_terpencil', M => { M.buses.push({ id: 'n1', nm: 'Bus baru 1', kv: 150, tp: 'PQ', cod: 2026, x: 700, y: 100, w: 100, site: 'n1', lat: 0, lon: 110 }); });
add('nama_ganda', M => { bus(M, 'smb').nm = 'GI Sanggau'; bus(M, 'stg').nm = '  gi sanggau '; });
add('saluran_tanpa_data', M => { const l = line(M, 'L-03'); l.r = null; l.x = null; l.rate = null; l.len = 0; });
add('saluran_kv_beda_bus', M => { line(M, 'L-01').kv = 275; });
add('saluran_antar_kv', M => { line(M, 'L-01').b = 'sg2'; });
add('trafo_cacat', M => { M.trafos[0].mva = null; M.trafos[0].vk = null; M.trafos[1].b = 'ses'; M.trafos[1].a = 'sg2'; });
add('trafo_satu_kv', M => { M.trafos[0].b = 'sg2'; });
add('pembangkit_cacat', M => { gen(M, 'G-01').mw = 0; gen(M, 'G-02').cod = 2005; gen(M, 'G-03').ret = 2005; gen(M, 'G-05').mw = null; });
add('faktor_daya', M => { M.loads[0].pf = 0.8; M.loads[1].pf = 0.5; M.loads[2].pf = 0.85; });
add('pulau_tanpa_slack', M => { bus(M, 'ktp').tp = 'PQ'; bus(M, 'ptb').tp = 'PV'; });
add('pulau_tanpa_pembangkit', M => { M.gens = M.gens.filter(g => g.bus !== 'ptb'); });
add('tanpa_rencana', M => { M.lines.forEach(l => { l.cod = Math.min(l.cod, 2026); }); M.trafos.forEach(t => { t.cod = Math.min(t.cod, 2026); }); M.gens.forEach(g => { g.cod = Math.min(g.cod, 2026); }); M.caps.forEach(c => { c.cod = 2022; }); M.buses.forEach(b => { b.cod = Math.min(b.cod, 2018); }); });
add('semua_terputus', M => { M.lines = []; M.trafos = []; });
add('gabungan', M => {
  M.buses.push({ id: 'n1', nm: 'GI Sanggau', kv: 20, tp: 'PQ', cod: 2030, x: 700, y: 100, w: 100, site: 'n1', lat: 0, lon: 110 });
  line(M, 'L-02').r = 0; line(M, 'L-04').kv = 70; M.trafos[0].mva = 0; gen(M, 'G-10').mw = null; M.loads[3].pf = 0.7;
  bus(M, 'pnk').tp = 'PQ'; M.gens.push({ id: 'G-25', nm: 'PLTS X', tp: 'solar', mw: 10, cod: 2000, ret: 2001, bus: 'sgg' });
});
add('dua_pulau_seri', M => {
  // dua pulau tanpa beban sama sekali: urutan pulau mengikuti indeks akar
  M.loads = []; M.lines = M.lines.filter(l => ['L-01', 'L-03'].includes(l.id));
});

const fmVals = [0, 0.5, 1.5, 2.5, -0.5, 1234.5, 1234567.891, -1234.5, 0.005, 1.005, 2.675, 1e-7, -1e-7, 999.995, 123456789, 0.1 + 0.2, 757.4 * 0.4, 1.225 * 100, 12.5, 100, 0.125, 0.375, 99.5, 1e15, 1e-10, 3.14159, -0.004, 5, 1578, 302.96];
const fmCases = [];
for (const v of fmVals) for (const d of [0, 1, 2, 3, 4]) fmCases.push({ v, d, out: fm(v, d) });
const numStr = ['', ' ', '12', '12,5', '1.234', '1.234,5', '1.234.567', '1234.5', '0.5', '.5', '5.', '-3,2', '1e3', '1,2,3', 'abc', '12 000', '1 234,5', '1.23', '12.345', '0,5', '1.000.000,25', '--1', '+5', '1.2.3', '1..2', '2026', '-0', '1,', ',5', '1.5e2', '١٢', '0.119', '0.001', '10.119', '00.123'];
const parseCases = numStr.map(s => { const r = parseNum(s); return { s, out: Number.isNaN(r) ? 'NaN' : r }; });

process.stdout.write(JSON.stringify({ years, cases, fm: fmCases, parse: parseCases }, null, 1));

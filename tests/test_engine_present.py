"""Model tampilan hasil aliran daya (engine/present.py): kartu, neraca, pulau, spanduk, kalimat status, dasar perhitungan.

Teks yang dibaca pengguna disusun di sini, bukan di Qt, sehingga bunyi dan angkanya diuji tanpa layar.
"""
import re
from datetime import datetime, timezone

from engine_cases import mini

from nusagrid.core.model import Bus, Gen, Line, Load
from nusagrid.core.sample import init_model
from nusagrid.engine import PowerFlowOptions, present as pr, run_power_flow


def partial_net():
    """Pulau (a, b, c) tidak konvergen karena beban 4000 MW; pulau (s, t) terhitung."""
    net = mini()
    net.loads[0].mw = 4000.0
    net.buses += [Bus("s", "GI S", 150, "Slack", 2000), Bus("t", "GI T", 150, "PQ", 2000)]
    net.lines.append(Line("L-2", "s", "t", 150, 10.0, "hawk", 0.1, 0.4, 200.0, 2000, 1))
    net.gens.append(Gen("G-9", "PLTU S", "coal", 100.0, 2000, None, "s"))
    net.loads.append(Load("D-2", "Beban T", "t", 20.0, 0.95))
    return net


# ------------------------------------------------------------------ kartu hasil
def test_empat_kartu_model_contoh_2026():
    cards = pr.cards(run_power_flow(init_model(), 2026))
    assert cards == [
        ("Rugi sistem", "22,0", "MW", "ok", "Informasi", "2,9 % dari beban"),  # R trafo tipikal 0,3 % (spec §18.2)
        ("Tegangan minimum", "0,904", "pu", "caution", "Waspada", "GI Sintang, batas 0,950 pu"),
        ("Pembebanan maks.", "53", "%", "ok", "Normal", "L-08, batas 100 %"),
        ("Pelanggaran", "1", "item", "caution", "Perlu ditinjau", "Tegangan dan pembebanan"),
    ]


def test_kartu_sistem_sehat_normal_semua_dan_nol_pelanggaran():
    cards = pr.cards(run_power_flow(mini(), 2026))
    assert [c[0] for c in cards] == ["Rugi sistem", "Tegangan minimum", "Pembebanan maks.", "Pelanggaran"]
    assert cards[1][3] == cards[2][3] == cards[3][3] == "ok"
    assert cards[3][1:] == ("0", "item", "ok", "Normal", "Tegangan dan pembebanan")


def test_persentase_rugi_adalah_rugi_dibagi_beban_pulau_terhitung():
    net = mini()
    net.loads[0].mw = 1.0  # beban kecil membuat pembagi yang keliru terlihat jelas
    res = run_power_flow(net, 2026)
    isl = res.islands[0]
    expected = f"{isl.loss_mw / isl.load_mw * 100:.1f}".replace(".", ",")
    assert pr.cards(res)[0][5] == f"{expected} % dari beban"


def test_kartu_pelanggaran_galat_bila_ada_temuan_tingkat_galat():
    net = mini()
    net.lines[0].rate = 40.0  # beban 60 MW melampaui rating: pembebanan di atas 100 persen
    cards = pr.cards(run_power_flow(net, 2026))
    assert cards[2][3] == "alarm" and cards[2][4] == "Galat" and cards[3][3] == "alarm" and cards[3][4] == "Ada galat"


def test_kartu_pembebanan_tanpa_cabang_berating_ditulis_strip():
    net = mini()
    net.buses, net.trafos = net.buses[:2], []
    net.gens, net.caps, net.lines[0].rate = net.gens[:1], [], None
    cards = pr.cards(run_power_flow(net, 2026))
    assert cards[2] == ("Pembebanan maks.", "–", "%", "offline", "Tanpa rating", "Tidak ada cabang berating")


def test_kartu_kosong_bila_tidak_ada_bus_terhitung():
    blocked = mini()
    blocked.trafos[0].vk = None
    res = run_power_flow(blocked, 2026)
    assert res.status == "blocked" and pr.cards(res) == []
    no_slack = mini()
    no_slack.buses[0].tp = "PQ"
    res = run_power_flow(no_slack, 2026)
    assert res.status == "partial" and pr.cards(res) == []


# ------------------------------------------------------------------ neraca dan pulau
def test_neraca_hanya_dari_pulau_terhitung_dan_beban_tak_terlayani_terpisah():
    res = run_power_flow(partial_net(), 2026)
    rows = dict((r[0], r[1:]) for r in pr.balance_rows(res))
    assert rows["Beban"] == ("20,0", "MW") and rows["Tidak terlayani"] == ("4.000,0", "MW")
    assert [r[0] for r in pr.balance_rows(res)][:6] == [
        "Beban", "Beban reaktif", "Pembangkitan", "Pembangkitan reaktif", "Rugi", "Rugi reaktif"
    ]
    assert "Tidak terlayani" not in dict((r[0], r[1:]) for r in pr.balance_rows(run_power_flow(mini(), 2026)))


def test_neraca_sistem_penuh_mengikuti_hasil_mesin():
    res = run_power_flow(init_model(), 2026)
    rows = dict((r[0], r[1]) for r in pr.balance_rows(res))
    assert (rows["Beban"], rows["Pembangkitan"], rows["Rugi"]) == ("757,5", "779,5", "21,95")  # R trafo tipikal 0,3 % (spec §18.2)


def test_baris_pulau_menyebut_slack_dan_status():
    rows = pr.island_rows(run_power_flow(init_model(), 2026))
    assert [r.title for r in rows] == ["Pulau 1, 8 bus, slack PNK", "Pulau 2, 1 bus, slack KTP", "Pulau 3, 1 bus, slack PTB"]
    assert rows[0].detail == "Beban 621,1 MW, bangkit 643,1 MW, rugi 21,95 MW"  # R trafo tipikal 0,3 % (spec §18.2)
    assert all((r.tone, r.tone_label) == ("ok", "Konvergen") for r in rows)
    assert [r.slack for r in rows] == ["pnk", "ktp", "ptb"]


def test_baris_pulau_untuk_pulau_gagal_menunjuk_beban_tak_terlayani():
    rows = pr.island_rows(run_power_flow(partial_net(), 2026))
    bad, good = rows
    assert (bad.tone, bad.tone_label, bad.detail) == ("alarm", "Tidak konvergen", "Beban 4.000,0 MW tidak terlayani")
    assert bad.slack == "a" and good.slack == "s"  # pulau gagal pun dapat dibuka pada bus slack-nya untuk diperiksa
    assert good.tone == "ok" and good.title.startswith("Pulau 2, 2 bus")
    no_slack = mini()
    no_slack.buses[0].tp = "PQ"
    row = pr.island_rows(run_power_flow(no_slack, 2026))[0]
    assert (row.tone, row.tone_label, row.slack) == ("caution", "Tanpa slack", None) and row.title == "Pulau 1, 3 bus"
    no_gen = mini()
    no_gen.gens = []
    assert pr.island_rows(run_power_flow(no_gen, 2026))[0].tone_label == "Tanpa pembangkit"


# ------------------------------------------------------------------ spanduk dan kalimat status
def test_spanduk_menurut_keadaan():
    ok = run_power_flow(mini(), 2026)
    assert pr.banner(ok, False) is None
    tone, text = pr.banner(ok, True)
    assert tone == "caution" and "berubah sejak hasil ini dihitung" in text
    blocked = mini()
    blocked.trafos[0].vk = None
    assert pr.banner(run_power_flow(blocked, 2026), False)[0] == "alarm"
    tone, text = pr.banner(run_power_flow(partial_net(), 2026), False)
    assert tone == "caution" and text.startswith("3 bus pada 1 pulau tidak terhitung, beban 4.000,0 MW tidak terlayani.")
    assert pr.banner(run_power_flow(partial_net(), 2026), True)[0] == "caution"  # usang didahulukan


def test_kalimat_status_tiga_keadaan():
    assert pr.headline(run_power_flow(init_model(), 2026)) == "Aliran daya 2026: rugi 22,0 MW, tegangan minimum 0,904 pu, 1 pelanggaran."  # R trafo tipikal 0,3 % (spec §18.2)
    assert pr.headline(run_power_flow(mini(), 2030)).endswith(", tanpa pelanggaran.")
    assert pr.headline(run_power_flow(partial_net(), 2026)) == (
        "Aliran daya 2026: sebagian pulau tidak terhitung (3 bus, beban 4.000,0 MW tidak terlayani)."
    )
    blocked = mini()
    blocked.trafos[0].vk = None
    assert pr.headline(run_power_flow(blocked, 2026)).startswith("Aliran daya tidak dijalankan")


# ------------------------------------------------------------------ keabsahan hasil
def test_hasil_sah_hanya_bila_model_varian_dan_tingkat_beban_sama():
    net = init_model()
    res = run_power_flow(net, 2030, PowerFlowOptions(level=0.8))
    assert pr.is_current(res, net, 2030, 0.8) and pr.is_current(res, net.clone(), 2030, 0.8)
    assert not pr.is_current(res, net, 2035, 0.8) and not pr.is_current(res, net, 2030, 1.0)
    changed = net.clone()
    changed.loads[0].mw += 1.0
    assert not pr.is_current(res, changed, 2030, 0.8)
    assert not pr.is_current(None, net, 2030, 0.8)


# ------------------------------------------------------------------ dasar perhitungan
def test_dasar_perhitungan_memuat_unsur_keterlacakan():
    now = datetime(2026, 12, 5, 6, 45, tzinfo=timezone.utc)
    res = run_power_flow(init_model(), 2030, PowerFlowOptions(level=0.8), engine="native", now=now)  # mesin bawaan kini pandapower
    rows = {c: (v, mono) for c, v, mono in pr.basis_rows(res)}
    assert list(rows) == [
        "Mesin hitung", "Metode", "Cek silang", "Toleransi dan iterasi", "Basis daya", "Varian dan beban", "Dihitung", "Sidik model", "Validasi mesin"
    ]
    assert rows["Mesin hitung"][0] == "NUSAGRID Newton-Raphson (native) versi 0.1.0"
    assert rows["Toleransi dan iterasi"][0] == "1,0e-8 pu, paling banyak 30 iterasi per strategi"
    assert rows["Basis daya"][0] == "100 MVA"
    assert re.fullmatch(r"2030, beban 80 %, faktor pertumbuhan 1,\d{3}", rows["Varian dan beban"][0])
    assert rows["Dihitung"][0] == now.astimezone().strftime("%d-%m-%Y %H:%M")
    assert re.fullmatch(r"[0-9a-f]{12}", rows["Sidik model"][0]) and rows["Sidik model"][1] is True
    assert "pandapower" in rows["Validasi mesin"][0]
    asm = pr.assumptions(res)
    assert asm and all(isinstance(a, str) and a for a in asm)


def test_format_pembantu():
    assert pr.sci(1e-8) == "1,0e-8" and pr.sci(5.5e-14) == "5,5e-14" and pr.sci(2e-3) == "2,0e-3"
    assert pr.local_time("tidak valid") == "tidak valid"
    assert pr.local_time("2026-12-05T06:45:00+00:00") == datetime(2026, 12, 5, 6, 45, tzinfo=timezone.utc).astimezone().strftime("%d-%m-%Y %H:%M")


# ------------------------------------------------------------------ tabel pembangkit dan cek silang
def test_gen_table_menandai_batas():
    import dataclasses

    res = run_power_flow(mini(), 2026, engine="native")
    g = next(iter(res.gens.values()))
    g.q_min, g.q_max, g.at_q_limit = -3.0, 5.0, "max"
    free = dataclasses.replace(g, id="G-BEBAS", q_min=float("-inf"), q_max=float("inf"), at_q_limit="")
    res.gens[free.id] = free
    t = pr.gen_table(res)
    assert [c.title for c in t.columns] == ["Pembangkit", "P", "Q", "Q min", "Q maks", "Batas"]
    row = next(r for r in t.rows if r.id == g.id)
    assert row.kind == "gen" and row.status == "caution"
    assert row.cells[0].text == g.id and row.cells[4].text == "5,0" and row.cells[3].text == "−3,0"
    assert row.cells[5].text == "Q maks" and row.cells[5].status == "caution" and row.cells[4].status == "caution"
    g.at_q_limit = "min"
    t2 = pr.gen_table(res)
    row2 = next(r for r in t2.rows if r.id == g.id)
    assert row2.cells[5].text == "Q min" and row2.cells[3].status == "caution" and row2.cells[4].status == "ok"
    r = next(r for r in t2.rows if r.id == "G-BEBAS")  # tanpa batas: batas tak hingga ditulis tanda hubung, sel Batas kosong
    assert (r.cells[3].text, r.cells[4].text, r.cells[5].text) == ("–", "–", "")
    assert r.cells[5].status == "ok" and r.status == "ok"


def test_batas_q_hanya_untuk_pembangkit_pengatur_bus_pv():
    """Batas Q pembangkit di bus slack tidak diberlakukan, jadi tidak dihitung, tidak tampil (tanda hubung), tidak
    dicatat sebagai nilai tipikal (daya pengenal, Q min, Q maks), dan tidak dihitung pada asumsi. Pembangkit PV tetap."""
    res = run_power_flow(init_model(), 2026, engine="native")
    t = pr.gen_table(res)
    pf18 = {i.id: i.det for i in res.issues if i.rule == "PF18" and i.k == "gen"}
    slack = [g for g in res.gens.values() if g.slack]
    assert {g.id for g in slack} >= {"G-01", "G-04"}  # PLTU A, PLTD Ketapang
    for g in slack:
        assert (g.q_min, g.q_max, g.at_q_limit) == (float("-inf"), float("inf"), "")
        row = next(r for r in t.rows if r.id == g.id)
        assert (row.cells[3].text, row.cells[4].text, row.cells[5].text) == ("–", "–", "")
        assert g.id not in pf18
    pv = res.gens["G-02"]  # PLTU B, pengatur di bus PV tanpa data batas Q dan daya pengenal
    assert pv.vset is not None and not pv.slack
    assert pv.q_min < 0 < pv.q_max and pv.q_max != float("inf")
    row = next(r for r in t.rows if r.id == "G-02")
    assert row.cells[3].text != "–" and row.cells[4].text != "–"
    assert all(f in pf18["G-02"] for f in ("daya pengenal", "Q min", "Q maks"))
    n_pv = sum(
        1 for g in res.gens.values()
        if g.q_max != float("inf") and g.id in pf18 and "Q maks" in pf18[g.id]
    )
    text = next(a for a in res.meta["assumptions"] if "Batas daya reaktif" in a)
    assert f"; {n_pv} pembangkit memakai batas tipikal" in text and n_pv == 4


def test_gen_table_baris_di_batas_lebih_dulu():
    """Tabel dibatasi jumlah barisnya di antarmuka: pembangkit pada batas Q diurutkan paling atas."""
    import dataclasses

    res = run_power_flow(mini(), 2026, engine="native")
    g = next(iter(res.gens.values()))
    for k in range(5):
        res.gens[f"A-{k}"] = dataclasses.replace(g, id=f"A-{k}", at_q_limit="")
    res.gens["Z-MIN"] = dataclasses.replace(g, id="Z-MIN", q_min=-1.0, q_max=2.0, at_q_limit="min")
    res.gens["Y-MAX"] = dataclasses.replace(g, id="Y-MAX", q_min=-1.0, q_max=2.0, at_q_limit="max")
    ids = [r.id for r in pr.gen_table(res).rows]
    assert ids[:2] == ["Y-MAX", "Z-MIN"]
    assert ids[2:] == sorted(ids[2:])  # sisanya tetap urut id


def test_baris_dasar_cek_silang():
    res = run_power_flow(mini(), 2026, engine="native")

    def cc():
        return {caption: value for caption, value, _mono in pr.basis_rows(res)}["Cek silang"]

    res.meta["crosscheck"] = None
    assert cc() == "tidak dijalankan"
    res.meta.pop("crosscheck")
    assert cc() == "tidak dijalankan"
    res.meta["crosscheck"] = {"ok": True, "dv_pu": 3.2e-9, "dva_deg": 1e-8, "bus": "a"}
    assert cc() == "cocok (|ΔV| maks. 3,2e-9 pu)"
    res.meta["crosscheck"] = {"ok": True}  # tanpa selisih terukur
    assert cc() == "cocok"
    res.meta["crosscheck"] = {"ok": False, "dv_pu": 1e-3, "dva_deg": 0.1, "bus": "b"}
    assert cc() == "tidak cocok di " + pr.code("b")
    res.meta["crosscheck"] = {"ok": False, "dv_pu": 1e-3, "dva_deg": 0.1, "bus": None}
    assert cc() == "tidak cocok"
    res.meta["crosscheck"] = {"ok": False, "dv_pu": None, "dva_deg": None, "bus": "b", "reason": "native tidak konvergen"}
    assert cc() == "tidak dapat dipastikan (native tidak konvergen)"


def test_hasil_usang_bila_opsi_batas_q_berbeda():
    net = mini()
    res = run_power_flow(net, 2026, PowerFlowOptions(enforce_q_limits=False), engine="native")
    assert pr.is_current(res, net, 2026, 1.0, {"enforce_q_limits": False})
    assert not pr.is_current(res, net, 2026, 1.0, {"enforce_q_limits": True})
    assert pr.is_current(res, net, 2026, 1.0)  # opsi tidak diperiksa bila tidak diberikan


def test_hasil_usang_bila_opsi_kontrol_berubah():
    net = mini()
    keys = ("enforce_q_limits", "tap_control", "shunt_control", "distributed_slack")
    opt = PowerFlowOptions(enforce_q_limits=False, tap_control=True, shunt_control=False, distributed_slack=True)
    res = run_power_flow(net, 2026, opt, engine="native")
    same = {k: getattr(opt, k) for k in keys}
    assert pr.is_current(res, net, 2026, 1.0, same)
    for k in keys:
        assert not pr.is_current(res, net, 2026, 1.0, dict(same, **{k: not same[k]})), k
    # hasil lama tanpa kunci kontrol pada metadata dibandingkan dengan nilai bawaan opsi
    old = run_power_flow(net, 2026, engine="native")
    for k in ("tap_control", "shunt_control", "distributed_slack"):
        old.meta["options"].pop(k)
    assert pr.is_current(old, net, 2026, 1.0, {"enforce_q_limits": True, "tap_control": True, "shunt_control": True, "distributed_slack": False})
    assert not pr.is_current(old, net, 2026, 1.0, {"distributed_slack": True})


def test_tabel_shunt_di_halaman_dan_ekspor():
    from nusagrid.core.model import Cap
    from nusagrid.engine.export import result_tables

    net = mini()
    net.caps[0].steps, net.caps[0].step = 4, 3
    net.caps.append(Cap("K-9", "Shunt rencana", "b", 5.0, 2040))
    res = run_power_flow(net, 2026, engine="native")
    t = pr.shunt_table(res)
    assert [c.title for c in t.columns] == ["Shunt", "Bus", "Q", "Tingkat"]
    (row,) = t.rows
    sh = res.shunts["K-1"]
    assert (row.kind, row.id, row.status) == ("cap", "K-1", "ok")
    assert [c.text for c in row.cells] == ["K-1", pr.code("b"), pr.fm(sh.q_mvar, 1), "3 dari 4"]
    assert "," in row.cells[2].text  # koma desimal
    tables = result_tables(res, net)
    assert [x.key for x in tables] == ["Bus", "Saluran", "Trafo", "Pembangkit", "Shunt", "Pulau", "Temuan"]
    shunt = next(x for x in tables if x.key == "Shunt")
    head = [c.header for c in shunt.cols]
    assert head == [
        "ID", "Nama", "Bus", "Mvar per tingkat", "Jumlah tingkat", "Tingkat aktif", "Q (Mvar)", "Kendali otomatis",
        "Temuan", "Keterangan",
    ]
    rows = {r[0]: dict(zip(head, r)) for r in shunt.rows}
    assert set(rows) == {"K-1", "K-9"}
    k1 = rows["K-1"]
    assert (k1["Bus"], k1["Mvar per tingkat"], k1["Jumlah tingkat"], k1["Tingkat aktif"]) == (pr.code("b"), 10.0, 4, 3)
    assert k1["Q (Mvar)"] == round(sh.q_mvar, 2) and k1["Kendali otomatis"] == "Tidak" and k1["Keterangan"] == ""
    k9 = rows["K-9"]
    assert k9["Q (Mvar)"] is None and k9["Tingkat aktif"] is None and k9["Keterangan"].startswith("Shunt ini baru beroperasi")


# ---------------------------------------------------------------- topologi tahap 4: trafo tiga belitan
def test_tabel_cabang_trafo3_per_belitan():
    """Tabel cabang memuat satu baris per belitan, berlabel "T3-01 (HV)" dan seterusnya, dengan bus belitan itu
    sendiri sebagai ujung; bus bintang internal tidak pernah tampil. Urut menurut pembebanan, terberat lebih dulu."""
    from engine_cases import topo_net

    res = run_power_flow(topo_net(), 2026, PowerFlowOptions(enforce_q_limits=False), engine="native")
    t = pr.branch_table(res)
    assert [c.title for c in t.columns] == ["Cabang", "Ujung", "P", "Muat"]
    rows = {r.cells[0].text: r for r in t.rows}
    assert set(rows) == {"L-01", "T3-01 (HV)", "T3-01 (MV)", "T3-01 (LV)"}
    for side, bus in (("hv", "H"), ("mv", "M"), ("lv", "L")):
        br = res.branches[f"trafo3:T3-01:{side}"]
        row = rows[f"T3-01 ({side.upper()})"]
        assert (row.kind, row.id, row.status) == ("trafo3", "T3-01", br.status)
        assert [c.text for c in row.cells] == [
            f"T3-01 ({side.upper()})", pr.code(bus), pr.fm(abs(max(br.p_from_mw, br.p_to_mw)), 1), pr.fm(br.loading_pct, 0)
        ]
        assert row.cells[3].status == br.status
    line = rows["L-01"]
    assert line.cells[1].text == "A–H" and (line.kind, line.id) == ("line", "L-01")
    loads = [float(r.cells[3].text.replace(",", ".")) for r in t.rows]
    assert loads == sorted(loads, reverse=True)
    text = " ".join(c.text for r in t.rows for c in r.cells) + " ".join(r.tip for r in t.rows)
    assert "*" not in text
    # kartu pembebanan maks. menyebut belitan dengan labelnya, bukan kunci internal trafo3:<id>:<belitan>
    card = next(c for c in pr.cards(res) if c[0] == "Pembebanan maks.")
    assert card[5].startswith("T3-01 (") and not any(f":{s}" in card[5] for s in ("hv", "mv", "lv"))


def test_tabel_cabang_tanpa_rating_di_bawah_dan_tanpa_topologi():
    net = mini()
    net.lines[0].rate = None
    res = run_power_flow(net, 2026, engine="native")
    t = pr.branch_table(res)
    assert [(r.kind, r.id) for r in t.rows] == [("trafo", "T-1"), ("line", "L-1")]
    assert t.rows[-1].cells[3].text == "–" and t.rows[-1].cells[1].text == "A–B"

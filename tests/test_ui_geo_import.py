"""Impor lokasi dan rute dari KML/GeoJSON lewat popover Impor: baris menu, dialog ringkasan, dan alur FileActions."""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QScrollArea

from conftest import pump
from nusagrid.core.geo_match import GeoImportPlan
from nusagrid.core.route import site_coords
from nusagrid.ui.file_actions import IMPORT_FILTERS, IMPORT_ROWS
from nusagrid.ui.geo_import_dialog import GeoImportDialog

TITLE = "Lokasi dan rute (KML/GeoJSON)"


# ---------------------------------------------------------------- pembantu
def placemark(name, lat, lon):
    return f"<Placemark><name>{name}</name><Point><coordinates>{lon},{lat},0</coordinates></Point></Placemark>"


def kml_file(tmp_path, *placemarks, name="lokasi.kml", prolog=""):
    path = tmp_path / name
    path.write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>{prolog}<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
        + "".join(placemarks) + "</Document></kml>", encoding="utf-8")
    return str(path)


def write_kml(tmp_path, pontianak):
    """Satu Point untuk GI Pontianak model contoh."""
    return kml_file(tmp_path, placemark("GI Pontianak 150 kV", *pontianak))


def watch(win, monkeypatch, confirm=None):
    """Ganti semua dialog; hasilnya rekaman pemanggilan. confirm=None: konfirmasi tidak boleh dipanggil."""
    seen = {"warn": [], "info": [], "plan": []}

    def ask(plan):
        assert confirm is not None, "tidak boleh sampai konfirmasi"
        seen["plan"].append(plan)
        return confirm

    monkeypatch.setattr(win.files, "confirm_geo_import", ask)
    monkeypatch.setattr(win.files, "warn", lambda title, text, details="": seen["warn"].append((title, text)))
    monkeypatch.setattr(win.files, "show_geo_info", lambda text, details: seen["info"].append((text, details)))
    return seen


def state_of(win):
    return win.doc.net, len(win.doc.past)


# ---------------------------------------------------------------- menu
def test_baris_impor_aktif():
    assert IMPORT_ROWS[7][0] == TITLE and IMPORT_ROWS[7][2] is True
    assert IMPORT_ROWS[7][1] == ".kml, .kmz, .geojson: lokasi GI dan rute saluran ke model ini"
    assert IMPORT_FILTERS[7] == "Lokasi dan rute (*.kml *.kmz *.geojson *.json);;Semua berkas (*)"


def test_baris_impor_membuka_dialog_berkas(win, monkeypatch):
    asked, imported = [], []
    path = os.path.join("x", "lokasi.kml")
    monkeypatch.setattr(win.files, "ask_path_open",
                        lambda title, filt, multiple=False: asked.append((title, filt, multiple)) or path)
    monkeypatch.setattr(win.files, "import_geo_to", lambda p: imported.append(p))
    monkeypatch.setattr(win.files, "import_paths", lambda p: imported.append("salah jalur"))
    win.files.do_import(7)
    assert asked == [("Impor lokasi dan rute", IMPORT_FILTERS[7], False)] and imported == [path]


def test_dialog_berkas_dibatalkan(win, monkeypatch):
    monkeypatch.setattr(win.files, "ask_path_open", lambda *a, **k: "")
    monkeypatch.setattr(win.files, "import_geo_to", lambda p: (_ for _ in ()).throw(AssertionError(p)))
    win.files.do_import(7)


# ---------------------------------------------------------------- alur impor
def test_impor_kml_diterapkan_dan_bisa_diundo(win, tmp_path, monkeypatch):
    path = write_kml(tmp_path, pontianak=(-0.05, 109.30))
    seen = watch(win, monkeypatch, confirm=True)
    before = site_coords(win.doc.net)["pnk"]
    n = len(win.doc.past)
    assert win.files.import_geo_to(path)
    assert len(seen["plan"]) == 1 and not seen["warn"] and not seen["info"]
    assert len(win.doc.past) == n + 1 and win.doc.past[-1].txt == "Impor lokasi dan rute lokasi.kml"
    assert win.doc.message == "Impor lokasi dan rute selesai: 1 GI, 0 saluran."
    assert site_coords(win.doc.net)["pnk"] == (-0.05, 109.30)
    win.doc.undo()
    assert site_coords(win.doc.net)["pnk"] == before


def test_impor_rute_dihitung_per_saluran(win, tmp_path, monkeypatch):
    path = kml_file(tmp_path, "<Placemark><name>L-01</name><LineString><coordinates>"
                              "109.34,-0.03 109.1,0.5 108.99,0.91</coordinates></LineString></Placemark>")
    watch(win, monkeypatch, confirm=True)
    assert win.files.import_geo_to(path)
    assert win.doc.message == "Impor lokasi dan rute selesai: 0 GI, 1 saluran."
    assert win.doc.net.get("line", "L-01").route == ((0.5, 109.1),)


def test_impor_dibatalkan_tidak_mengubah_model(win, tmp_path, monkeypatch):
    path = write_kml(tmp_path, pontianak=(-0.05, 109.30))
    watch(win, monkeypatch, confirm=False)
    net, n = state_of(win)
    assert not win.files.import_geo_to(path)
    assert win.doc.net is net and len(win.doc.past) == n
    assert win.doc.message == "Impor dibatalkan."


def test_impor_berkas_rusak_tidak_mengubah_model(win, tmp_path, monkeypatch):
    path = kml_file(tmp_path, placemark("Pontianak", -0.05, 109.30), name="rusak.kml",
                    prolog='<!DOCTYPE kml [<!ENTITY a "b">]>')
    seen = watch(win, monkeypatch)
    net, n = state_of(win)
    assert not win.files.import_geo_to(path)
    assert seen["warn"] == [("Impor lokasi dan rute gagal", "Berkas KML memuat deklarasi DOCTYPE yang tidak didukung.")]
    assert win.doc.net is net and len(win.doc.past) == n
    assert win.doc.message == "Impor lokasi dan rute gagal: rusak.kml"


def test_impor_tanpa_kecocokan(win, tmp_path, monkeypatch):
    path = kml_file(tmp_path, placemark("Entah Di Mana", 1.0, 110.0), placemark("Kutub", 95.0, 110.0))
    seen = watch(win, monkeypatch)
    net, n = state_of(win)
    assert not win.files.import_geo_to(path)
    (text, details), = seen["info"]
    assert text == "Tidak ada GI atau saluran yang cocok."
    assert "0 GI cocok, 0 akan ditimpa." in details and "Tidak cocok (1): Entah Di Mana." in details
    assert "Kutub: koordinat tidak sah, dilewati." in details
    assert win.doc.net is net and len(win.doc.past) == n
    assert win.doc.message == "Impor lokasi dan rute: tidak ada GI atau saluran yang cocok."


def test_impor_tanpa_perubahan(win, tmp_path, monkeypatch):
    lat, lon = site_coords(win.doc.net)["pnk"]
    path = write_kml(tmp_path, pontianak=(lat, lon))
    seen = watch(win, monkeypatch)
    net, n = state_of(win)
    assert not win.files.import_geo_to(path)
    same = "Tidak ada perubahan: lokasi dan rute di berkas sudah sama dengan model."
    (text, details), = seen["info"]
    assert text == same and "1 GI cocok, 0 akan ditimpa." in details
    assert win.doc.net is net and len(win.doc.past) == n and win.doc.message == same


# ---------------------------------------------------------------- dialog ringkasan
def a_plan(**kw):
    return GeoImportPlan(sites={"pnk": (0.0, 109.0)}, site_matches=2, unmatched=["X"], **kw)


def test_dialog_ringkasan(qapp_session):
    plan = a_plan()
    d = GeoImportDialog(plan)
    assert d.windowTitle() == "Impor lokasi dan rute" and "2 GI cocok, 0 akan ditimpa." in d.summary.text()
    assert d.summary.text() == "\n".join(plan.summary_lines()) and d.summary.wordWrap()
    assert d.apply_btn.text() == "Terapkan" and d.cancel_btn.text() == "Batal"
    assert d.warnings is None


def test_dialog_memuat_peringatan(qapp_session):
    notes = ["Kutub: koordinat tidak sah, dilewati.", "2 Polygon dilewati."]
    d = GeoImportDialog(a_plan(warnings=notes))
    assert d.warnings.toPlainText() == "\n".join(notes) and d.warnings.isReadOnly()


def test_dialog_tidak_menafsirkan_nama_sebagai_html(qapp_session):
    d = GeoImportDialog(GeoImportPlan(unmatched=["<b>Tebal</b>"]))
    assert d.summary.textFormat() == Qt.TextFormat.PlainText


def test_tombol_dialog(qapp_session):
    d = GeoImportDialog(a_plan())
    d.apply_btn.click()
    assert d.result() == QDialog.DialogCode.Accepted
    d = GeoImportDialog(a_plan())
    d.cancel_btn.click()
    assert d.result() == QDialog.DialogCode.Rejected


def test_konfirmasi_membuka_dialog(win, monkeypatch):
    opened = []

    def fake_exec(self):
        opened.append(self.summary.text())
        return QDialog.DialogCode.Accepted if len(opened) == 1 else QDialog.DialogCode.Rejected

    monkeypatch.setattr(GeoImportDialog, "exec", fake_exec)
    assert win.files.confirm_geo_import(a_plan()) is True
    assert win.files.confirm_geo_import(a_plan()) is False
    assert len(opened) == 2
    pump()


def test_ringkasan_panjang_dapat_digulir(qapp_session):
    names = [f"Titik survei lapangan dengan nama panjang nomor {i}" for i in range(99)]
    plan = GeoImportPlan(unmatched=names, ambiguous=names, duplicates=names,
                         filled_from_route=[f"G{i:03d}" for i in range(500)], warnings=["2 Polygon dilewati."])
    d = GeoImportDialog(plan)
    d.show()
    pump()
    assert isinstance(d.summary_scroll, QScrollArea) and d.summary_scroll.widgetResizable()
    assert d.summary_scroll.widget().isAncestorOf(d.summary)
    assert d.summary_scroll.verticalScrollBar().maximum() > 0
    assert d.summary.height() >= d.summary.heightForWidth(d.summary.width())  # tidak terpotong
    assert d.apply_btn.isVisible() and d.rect().contains(d.apply_btn.geometry())
    d.close()


# ---------------------------------------------------------------- ekspor KML
def test_ekspor_kml_dengan_hasil_aliran_daya(win, tmp_path):
    from nusagrid.ui.file_actions import EXPORT_ROWS, RESULT_EXPORT_ROWS, STUDY_EXPORT_ROW

    assert EXPORT_ROWS[9] == ("KML (Google Earth)", "Titik GI dan rute saluran, dengan hasil studi bila sah", True)
    assert EXPORT_ROWS[3] == ("GeoJSON (GIS)", "Titik GI dan rute saluran, dengan hasil studi bila sah", True)
    assert RESULT_EXPORT_ROWS == (6, 7) and STUDY_EXPORT_ROW == 8
    p = str(tmp_path / "tanpa.kml")
    assert win.files.export_kml_to(p)
    assert "status_hasil" not in open(p, encoding="utf-8").read()
    win.state.run_power_flow()
    pump()
    assert win.state.canvas_view() is not None
    p = str(tmp_path / "jaringan.kml")
    assert win.files.export_kml_to(p)
    text = open(p, encoding="utf-8").read()
    assert "status_hasil" in text and "NUSAGRID jaringan" in text
    assert win.doc.message == f"Ekspor KML: {p}"
    g = str(tmp_path / "jaringan.geojson")
    assert win.files.export_geojson_to(g)
    assert "status_hasil" in open(g, encoding="utf-8").read()


def test_baris_ekspor_kml_membuka_dialog_simpan(win, monkeypatch, tmp_path):
    asked = []
    target = str(tmp_path / "keluar")

    def ask(title, name, filt):
        asked.append((title, name, filt))
        return target

    monkeypatch.setattr(win.files, "ask_path_save", ask)
    win.files.do_export(9)
    assert asked and asked[0][1].endswith(".kml") and "KML" in asked[0][2]
    assert os.path.exists(target + ".kml")

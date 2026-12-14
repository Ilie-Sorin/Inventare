"""Tipuri de bunuri și datele proprii ale bunului (echipament, serie proprie)."""
import json
from datetime import date
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader
from sqlalchemy import select

from inventar.domain import date_bunuri
from inventar.domain import propuneri_casare as pc
from inventar.domain.centralizatoare import centralizator
from inventar.domain.comun import EroareValidare
from inventar.domain.filtre import descriere
from inventar.domain.generare import Perimetru, blocheaza, genereaza
from inventar.domain.nomenclatoare import creeaza_nomenclator, modifica_nomenclator, seteaza_activ_nomenclator
from inventar.drepturi import AccesInterzis
from inventar.importuri import date_bunuri as import_date
from inventar.importuri.sincronizare import CAMPURI
from inventar.models import Bun, Inventar, InventarLinie, Jurnal, TipBun
from inventar.tiparire import tipareste_liste
from inventar.tiparire_document import tipareste_document
from inventar.tiparire_propunere import exporta_propunere, tipareste_propunere
from tests.conftest import CONSULTARE, OPERATOR

D = date(2025, 11, 28)


@pytest.fixture
def lume(session, persoana, bunuri, initial):
    ana = persoana("POP ANA")
    m1, m2, m3 = bunuri("1", "2", "3", pret="100.00", serie="CONT-1")
    [o1] = bunuri("4", categorie="OI", cont="303.02", pret="10.00")
    initial(date(2025, 1, 1), [(m1, ana), (m2, ana), (m3, ana), (o1, ana)])
    mobilier = creeaza_nomenclator(session, OPERATOR, TipBun, "MOB", "Mobilier")
    imprimante = creeaza_nomenclator(session, OPERATOR, TipBun, "IMPR", "Imprimante")
    return {"ana": ana, "m1": m1, "m2": m2, "m3": m3, "o1": o1, "mobilier": mobilier, "imprimante": imprimante}


def _actiuni(session) -> list[str]:
    return list(session.scalars(select(Jurnal.actiune).order_by(Jurnal.id)))


def test_nomenclatorul_tipurilor(session, lume):
    modifica_nomenclator(session, OPERATOR, TipBun, lume["mobilier"].id, "MOB", "Mobilier birou")
    seteaza_activ_nomenclator(session, OPERATOR, TipBun, lume["mobilier"].id, False)
    actiuni = _actiuni(session)
    assert {"TIP_BUN_CREAT", "TIP_BUN_MODIFICAT", "TIP_BUN_DEZACTIVAT"} <= set(actiuni)
    with pytest.raises(EroareValidare, match="există deja"):
        creeaza_nomenclator(session, OPERATOR, TipBun, "impr", "Altceva")


def test_modificare_si_serie_efectiva(session, lume):
    m1 = lume["m1"]
    date_bunuri.modifica(session, OPERATOR, m1.id, lume["imprimante"].id, "  HP  LaserJet M404 ", " SN-9 ")
    assert (m1.tip_id, m1.echipament, m1.serie_proprie) == (lume["imprimante"].id, "HP LaserJet M404", "SN-9")
    assert m1.serie_efectiva == "SN-9" and lume["m2"].serie_efectiva == "CONT-1"
    detalii = json.loads(session.scalars(select(Jurnal.detalii_json)
                                         .where(Jurnal.actiune == "BUN_DATE_PROPRII_MODIFICATE")).one())
    assert detalii["serie_proprie"] == [None, "SN-9"]
    # Golirea câmpurilor din fișă.
    date_bunuri.modifica(session, OPERATOR, m1.id, None, "", "")
    assert (m1.tip_id, m1.echipament, m1.serie_proprie) == (None, None, None) and m1.serie_efectiva == "CONT-1"
    with pytest.raises(AccesInterzis):
        date_bunuri.modifica(session, CONSULTARE, m1.id, None, "X", None)
    # Sincronizarea cu contabilitatea nu atinge datele proprii.
    assert not set(CAMPURI) & {"tip_id", "echipament", "serie_proprie"}


def test_tip_dezactivat(session, lume):
    m1, mobilier = lume["m1"], lume["mobilier"]
    date_bunuri.modifica(session, OPERATOR, m1.id, mobilier.id, None, None)
    seteaza_activ_nomenclator(session, OPERATOR, TipBun, mobilier.id, False)
    # Bunul care îl are îl păstrează; altul nu îl mai poate primi.
    date_bunuri.modifica(session, OPERATOR, m1.id, mobilier.id, "Birou", None)
    with pytest.raises(EroareValidare, match="dezactivat"):
        date_bunuri.modifica(session, OPERATOR, lume["m2"].id, mobilier.id, None, None)


def test_instantaneu_filtre_si_centralizator(session, lume):
    m1, m2 = lume["m1"], lume["m2"]
    date_bunuri.modifica(session, OPERATOR, m1.id, lume["imprimante"].id, "HP M404", "SN-9")
    date_bunuri.modifica(session, OPERATOR, m2.id, lume["mobilier"].id, None, None)
    inv = genereaza(session, OPERATOR, D, Perimetru())
    # Perimetrul de generare nu primește cheia „tipuri” (textul rămâne cel de dinainte).
    assert "tipuri" not in inv.perimetru_json
    with pytest.raises(EroareValidare, match="listări"):
        genereaza(session, OPERATOR, D, Perimetru(tipuri=(1,)))

    linie = session.scalar(select(InventarLinie).where(InventarLinie.bun_id == m1.id))
    assert (linie.serie, linie.echipament, linie.tip) == ("SN-9", "HP M404", "Imprimante")
    assert session.scalar(select(InventarLinie.serie).where(InventarLinie.bun_id == lume["m3"].id)) == "CONT-1"

    def numere(filtru):
        from inventar.domain.filtre import conditii
        return sorted(session.scalars(select(InventarLinie.nr_inventar).where(
            InventarLinie.inventar_id == inv.id, *conditii(filtru))))
    assert numere(Perimetru(tipuri=(lume["imprimante"].id,))) == ["1"]
    assert numere(Perimetru(tipuri=(0,))) == ["3", "4"]  # fără tip
    assert numere(Perimetru(tipuri=(0, lume["mobilier"].id))) == ["2", "3", "4"]
    assert descriere(session, Perimetru(tipuri=(0, lume["mobilier"].id))) == "Tipuri: Mobilier, fără tip"

    randuri = centralizator(session, inv.id, "tipuri")
    detalii = [(r.tip, r.eticheta, r.numar) for r in randuri if r.tip in ("grup", "total")]
    assert detalii == [("grup", "Fără tip", None), ("grup", "Imprimante", None), ("grup", "Mobilier", None),
                       ("total", "TOTAL GENERAL", 4)]


def test_modificarea_marcheaza_inventarele(session, lume):
    generat = genereaza(session, OPERATOR, D, Perimetru())
    blocat = genereaza(session, OPERATOR, D, Perimetru(categorii=("MF",)))
    blocheaza(session, OPERATOR, blocat.id)
    fara_bun = genereaza(session, OPERATOR, D, Perimetru(categorii=("OI",)))
    date_bunuri.modifica(session, OPERATOR, lume["m1"].id, None, None, "SN-1")
    assert (generat.stare, blocat.stare, fara_bun.stare) == ("NEACTUALIZAT", "BLOCAT", "GENERAT")
    # Redenumirea unui tip: doar inventarele care îl conțin.
    date_bunuri.modifica(session, OPERATOR, lume["o1"].id, lume["mobilier"].id, None, None)
    regenerat = genereaza(session, OPERATOR, date(2025, 12, 1), Perimetru())
    modifica_nomenclator(session, OPERATOR, TipBun, lume["mobilier"].id, "MOB", "Mobilă")
    assert session.get(Inventar, regenerat.id).stare == "NEACTUALIZAT"


def test_lista_si_bonul_tiparesc_echipamentul_si_seria_proprie(session, lume, tmp_path):
    date_bunuri.modifica(session, OPERATOR, lume["m1"].id, None, "HP LaserJet M404", "SN-PROPRIU")
    inv = genereaza(session, OPERATOR, D, Perimetru())
    text = "\n".join(p.extract_text() for p in PdfReader(BytesIO(
        tipareste_liste(session, OPERATOR, inv.id, "MF", tmp_path)[1])).pages)
    assert "HP LaserJet M404, seria SN-PROPRIU" in text and "seria CONT-1" in text

    from inventar.models import Document
    doc = session.scalar(select(Document).where(Document.tip == "INITIAL"))
    doc.tip = "INTRARE"  # bonul se tipărește doar pentru INTRARE / TRANSFER / IESIRE
    session.commit()
    text = "\n".join(p.extract_text() for p in PdfReader(BytesIO(
        tipareste_document(session, OPERATOR, doc.id)[1])).pages)
    assert "HP LaserJet M404, seria SN-PROPRIU" in text


def _fisier(randuri: list[list], antet=("Nr. inventar", "Tip", "Echipament", "Serie proprie")) -> bytes:
    carte = Workbook()
    foaie = carte.active
    foaie.append(list(antet))
    for r in randuri:
        foaie.append(r)
    continut = BytesIO()
    carte.save(continut)
    return continut.getvalue()


def test_export_excel(session, lume):
    date_bunuri.modifica(session, OPERATOR, lume["m1"].id, lume["mobilier"].id, "Birou", "S1")
    carte = load_workbook(BytesIO(import_date.exporta(session, CONSULTARE)))
    randuri = list(carte["Bunuri"].iter_rows(values_only=True))
    assert randuri[0] == import_date.COLOANE
    assert randuri[1][0] == "1" and randuri[1][5] == "POP ANA" and randuri[1][6:] == ("Mobilier", "Birou", "S1")
    assert len(randuri) == 5
    assert [r[1] for r in carte["Tipuri"].iter_rows(min_row=2, values_only=True)] == ["Imprimante", "Mobilier"]
    assert "EXPORT_DATE_BUNURI" in _actiuni(session)


def test_import_analiza_si_aplicare(session, lume):
    m1, m2, m3 = lume["m1"], lume["m2"], lume["m3"]
    date_bunuri.modifica(session, OPERATOR, m3.id, None, "Vechi", None)
    inv = genereaza(session, OPERATOR, D, Perimetru())
    continut = _fisier([
        [1.0, "impr", "HP M404", 12345.0],      # număr ca float, tip după cod, serie numerică
        ["2", "Mobilier", None, None],          # doar tipul
        ["3", None, None, None],                # celule goale: neschimbat
        ["999", None, "X", None],               # bun inexistent
        ["2", None, "Y", None],                 # dublură
        ["4", "Necunoscut", None, None],        # tip inexistent
    ])
    analiza = import_date.analizeaza(session, OPERATOR, continut)
    assert analiza.coloane == ["Tip", "Echipament", "Serie proprie"]
    assert analiza.neschimbate == 1
    assert [e.split(":")[0] for e in analiza.erori] == ["Rândul 5", "Rândul 6", "Rândul 7"]
    assert {s.nr_inventar: s.campuri for s in analiza.schimbari} == {
        "1": {"Tip": ("", "Imprimante"), "Echipament": ("", "HP M404"), "Serie proprie": ("", "12345")},
        "2": {"Tip": ("", "Mobilier")},
    }
    assert m1.tip_id is None  # analiza nu salvează

    n = import_date.aplica(session, OPERATOR, {s.bun_id: s.nou for s in analiza.schimbari})
    assert n == 2
    assert (m1.tip_id, m1.echipament, m1.serie_proprie) == (lume["imprimante"].id, "HP M404", "12345")
    assert (m2.tip_id, m3.echipament) == (lume["mobilier"].id, "Vechi")
    assert inv.stare == "NEACTUALIZAT"
    assert "DATE_BUNURI_IMPORTATE" in _actiuni(session)


def test_import_atomic_si_fisiere_gresite(session, lume):
    seteaza_activ_nomenclator(session, OPERATOR, TipBun, lume["mobilier"].id, False)
    schimbari = {lume["m1"].id: date_bunuri.DateProprii(None, "A", None),
                 lume["m2"].id: date_bunuri.DateProprii(lume["mobilier"].id, None, None)}
    with pytest.raises(EroareValidare, match="dezactivat"):
        import_date.aplica(session, OPERATOR, schimbari)
    assert session.get(Bun, lume["m1"].id).echipament is None
    with pytest.raises(EroareValidare, match="Nr. inventar"):
        import_date.analizeaza(session, OPERATOR, _fisier([["1"]], antet=("Nr. inventar", "Denumire")))
    with pytest.raises(EroareValidare, match="Excel"):
        import_date.analizeaza(session, OPERATOR, b"nu e excel")
    with pytest.raises(AccesInterzis):
        import_date.analizeaza(session, CONSULTARE, _fisier([]))
    # O coloană lipsă din fișier nu atinge acel câmp.
    date_bunuri.modifica(session, OPERATOR, lume["m1"].id, None, "Păstrat", "S")
    analiza = import_date.analizeaza(session, OPERATOR, _fisier([["1", "SN-NOU"]], antet=("Nr. inventar", "Serie proprie")))
    assert analiza.schimbari[0].nou == date_bunuri.DateProprii(None, "Păstrat", "SN-NOU")


def test_propunere_pe_tipuri(session, lume, tmp_path):
    from inventar.domain.comisii import MembruNou, creeaza_comisie
    creeaza_comisie(session, OPERATOR, None, date(2025, 1, 1), None, [MembruNou("PREȘ", "PRESEDINTE")])
    date_bunuri.modifica(session, OPERATOR, lume["m1"].id, lume["mobilier"].id, "Birou", "S1")
    date_bunuri.modifica(session, OPERATOR, lume["m3"].id, lume["imprimante"].id, None, None)
    p = pc.creeaza(session, OPERATOR, date(2025, 6, 30), "MF")
    pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m1"].id, lume["m2"].id, lume["m3"].id])
    randuri = pc.randuri(session, p)
    assert [(nume, [r.nr_inventar for r in g]) for nume, g in pc.pe_tipuri(randuri)] == [
        ("Imprimante", ["3"]), ("Mobilier", ["1"]), ("Fără tip", ["2"])]

    text = "\n".join(pg.extract_text() for pg in PdfReader(BytesIO(
        tipareste_propunere(session, OPERATOR, p.id, tmp_path, pe_tipuri=True)[1])).pages)
    assert "Total Imprimante" in text and "Total Fără tip" in text and "Birou, seria S1" in text
    simplu = "\n".join(pg.extract_text() for pg in PdfReader(BytesIO(
        tipareste_propunere(session, OPERATOR, p.id, tmp_path)[1])).pages)
    assert "Total Imprimante" not in simplu and "Birou, seria S1" in simplu

    foaie = load_workbook(BytesIO(exporta_propunere(session, OPERATOR, p.id, pe_tipuri=True)[1])).active
    coloana_b = [r[1] for r in foaie.iter_rows(min_row=5, values_only=True)]
    assert coloana_b == ["Imprimante", "BUN 3", "Total Imprimante", "Mobilier", "BUN 1", "Total Mobilier",
                         "Fără tip", "BUN 2", "Total Fără tip", "TOTAL"]

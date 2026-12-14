import json
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from inventar.domain import propuneri_casare as pc
from inventar.domain.comisii import MembruNou, creeaza_comisie
from inventar.domain.comun import EroareValidare
from inventar.domain.setari import salveaza_setari
from inventar.drepturi import AccesInterzis
from inventar.models import Document, Jurnal, LinieDocument
from tests.conftest import ADMIN_CLI, CONSULTARE, OPERATOR


@pytest.fixture
def lume(session, persoana, bunuri, initial):
    ana = persoana("POP ANA")
    ion = persoana("ION POP", locatie="dorohoi")
    m1, m2 = bunuri("100", "101", pret="1200.00", data_pif=date(2020, 1, 15), durata_normala=Decimal("4"),
                    data_amortizare_integrala=date(2024, 1, 15))
    [m3] = bunuri("102", pret="1200.00", data_pif=date(2023, 6, 10), durata_normala=Decimal("4"),
                  data_amortizare_integrala=date(2027, 6, 10))
    [o1] = bunuri("200", categorie="OI", cont="303.02", pret="50.00")
    [iesit] = bunuri("103")
    initial(date(2025, 1, 1), [(m1, ana), (m2, ana), (m3, ion), (o1, ana), (iesit, ion)])
    doc = Document(tip="IESIRE", numar="1", data=date(2025, 2, 1), stare="VALIDAT", creat_la=datetime.now())
    session.add(doc)
    session.add(LinieDocument(document=doc, bun=iesit, persoana_de_la=ion))
    session.commit()
    creeaza_comisie(session, OPERATOR, None, date(2025, 1, 1), None, [
        MembruNou("PREȘEDINTE A", "PRESEDINTE"), MembruNou("SECRETAR B", "SECRETAR"), MembruNou("MEMBRU C", "MEMBRU")])
    return {"ana": ana, "ion": ion, "m1": m1, "m2": m2, "m3": m3, "o1": o1, "iesit": iesit}


def test_amortizare_liniara(lume):
    m3 = lume["m3"]  # 1200 lei pe 48 de luni, pus în funcțiune în iunie 2023 → 25 lei / lună, din iulie
    assert pc.amortizare_calculata(m3, date(2023, 6, 30)) == Decimal("0.00")
    assert pc.amortizare_calculata(m3, date(2023, 7, 1)) == Decimal("25.00")
    assert pc.amortizare_calculata(m3, date(2025, 6, 30)) == Decimal("600.00")
    # Data amortizării integrale a trecut: amortizarea e toată valoarea.
    assert pc.amortizare_calculata(lume["m1"], date(2025, 3, 1)) == Decimal("1200.00")
    assert pc.amortizare_calculata(m3, date(2030, 1, 1)) == Decimal("1200.00")
    # Fără durată sau fără data PIF nu se poate calcula.
    assert pc.amortizare_calculata(lume["iesit"], date(2025, 3, 1)) is None


def test_creare_adaugare_si_reguli(session, lume):
    p = pc.creeaza(session, OPERATOR, date(2025, 3, 1), "MF", "  uzură  ")
    assert p.stare == "CIORNA" and p.explicatie == "uzură"
    assert pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m1"].id, lume["m2"].id]) == 2
    assert pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m1"].id]) == 0  # deja în propunere: ignorat
    with pytest.raises(EroareValidare, match="200"):  # OI într-o propunere MF
        pc.adauga_bunuri(session, OPERATOR, p.id, [lume["o1"].id])
    with pytest.raises(EroareValidare, match="103"):  # ieșit din evidență
        pc.adauga_bunuri(session, OPERATOR, p.id, [lume["iesit"].id])
    # Un bun nu poate fi în două propuneri deschise.
    alta = pc.creeaza(session, OPERATOR, date(2025, 3, 2), "MF")
    with pytest.raises(EroareValidare, match=f"propunerea nr. {p.id}"):
        pc.adauga_bunuri(session, OPERATOR, alta.id, [lume["m1"].id, lume["m3"].id])
    assert alta.linii == []  # atomic: nici m3 nu s-a adăugat
    pc.elimina_bun(session, OPERATOR, p.id, lume["m2"].id)
    assert [l.bun.nr_inventar for l in p.linii] == ["100"]
    with pytest.raises(AccesInterzis):
        pc.creeaza(session, CONSULTARE, date(2025, 3, 1), "MF")


def test_adaugare_dupa_numere(session, lume):
    p = pc.creeaza(session, OPERATOR, date(2025, 3, 1), "MF")
    assert pc.adauga_dupa_numere(session, OPERATOR, p.id, "100, 101\n 102") == 3
    with pytest.raises(EroareValidare, match="999"):
        pc.adauga_dupa_numere(session, OPERATOR, p.id, "999")
    with pytest.raises(EroareValidare):
        pc.adauga_dupa_numere(session, OPERATOR, p.id, "  ")


def test_randuri_cu_gestiunea_si_amortizarea(session, lume):
    p = pc.creeaza(session, OPERATOR, date(2025, 6, 30), "MF")
    pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m3"].id, lume["m1"].id])
    randuri = pc.randuri(session, p)
    assert [(r.nr_inventar, r.gestiune, r.locatie, r.amortizare, r.an_pif) for r in randuri] == [
        ("100", "POP ANA", "Botosani", Decimal("1200.00"), 2020),
        ("102", "ION POP", "Dorohoi", Decimal("600.00"), 2023),
    ]


def test_finalizare_copiaza_comisia_si_valorile(session, lume):
    salveaza_setari(session, ADMIN_CLI, {"sef_administratie": "ȘEF X"})
    p = pc.creeaza(session, OPERATOR, date(2025, 6, 30), "MF")
    with pytest.raises(EroareValidare, match="niciun bun"):
        pc.finalizeaza(session, OPERATOR, p.id)
    pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m3"].id])
    pc.finalizeaza(session, OPERATOR, p.id)
    assert p.stare == "FINALIZATA" and p.sef_administratie == "ȘEF X"
    assert json.loads(p.comisie_json) == [{"nume": "PREȘEDINTE A", "calitate": "PRESEDINTE"},
                                          {"nume": "SECRETAR B", "calitate": "SECRETAR"},
                                          {"nume": "MEMBRU C", "calitate": "MEMBRU"}]
    assert (p.linii[0].pret, p.linii[0].amortizare) == (Decimal("1200.00"), Decimal("600.00"))
    # După finalizare nu se mai schimbă nimic, iar valorile rămân cele de la finalizare.
    with pytest.raises(EroareValidare):
        pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m1"].id])
    with pytest.raises(EroareValidare):
        pc.elimina_bun(session, OPERATOR, p.id, lume["m3"].id)
    lume["m3"].pret = Decimal("9999.00")
    session.commit()
    assert pc.randuri(session, p)[0].pret == Decimal("1200.00")
    salveaza_setari(session, ADMIN_CLI, {"sef_administratie": "ALT ȘEF"})
    assert pc.semnatari(session, p)[0] == "ȘEF X"
    actiuni = list(session.scalars(select(Jurnal.actiune).where(Jurnal.actiune.like("PROPUNERE_CASARE_%")).order_by(Jurnal.id)))
    assert actiuni == ["PROPUNERE_CASARE_CREATA", "PROPUNERE_CASARE_BUNURI_ADAUGATE", "PROPUNERE_CASARE_FINALIZATA"]


def test_finalizare_fara_comisie_de_casare(session, persoana, bunuri, initial):
    ana = persoana("POP ANA")
    [m] = bunuri("1")
    initial(date(2025, 1, 1), [(m, ana)])
    p = pc.creeaza(session, OPERATOR, date(2025, 3, 1), "MF")
    pc.adauga_bunuri(session, OPERATOR, p.id, [m.id])
    with pytest.raises(EroareValidare, match="comisie de casare"):
        pc.finalizeaza(session, OPERATOR, p.id)


def test_anulare_elibereaza_bunurile(session, lume):
    p = pc.creeaza(session, OPERATOR, date(2025, 3, 1), "MF")
    pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m1"].id])
    pc.finalizeaza(session, OPERATOR, p.id)
    with pytest.raises(EroareValidare, match="Motivul"):
        pc.anuleaza(session, OPERATOR, p.id, " ")
    pc.anuleaza(session, OPERATOR, p.id, "respinsă")
    assert p.stare == "ANULATA" and p.motiv_anulare == "respinsă"
    alta = pc.creeaza(session, OPERATOR, date(2025, 3, 2), "MF")
    assert pc.adauga_bunuri(session, OPERATOR, alta.id, [lume["m1"].id]) == 1
    with pytest.raises(EroareValidare):
        pc.anuleaza(session, OPERATOR, p.id, "din nou")


def test_starea_casarii_dupa_sincronizare(session, lume):
    p = pc.creeaza(session, OPERATOR, date(2025, 3, 1), "MF")
    pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m1"].id, lume["m2"].id])
    assert [r.casare for r in pc.randuri(session, p)] == [None, None]
    lume["m1"].nr_doc_casare, lume["m1"].data_casare = "7", date(2025, 5, 2)
    session.commit()
    assert [r.casare for r in pc.randuri(session, p)] == ["casat nr. 7 / 02.05.2025", None]


def test_bunurile_gestiunii_pentru_alegere(session, lume):
    p = pc.creeaza(session, OPERATOR, date(2025, 3, 1), "MF")
    alta = pc.creeaza(session, OPERATOR, date(2025, 3, 1), "MF")
    pc.adauga_bunuri(session, OPERATOR, alta.id, [lume["m2"].id])
    rezultat = pc.bunuri_gestiunii(session, p, lume["ana"].id)
    # Doar MF (propunerea e MF); m2 e deja în altă propunere deschisă.
    assert [(b.nr_inventar, ocupat) for b, ocupat in rezultat] == [("100", None), ("101", alta.id)]

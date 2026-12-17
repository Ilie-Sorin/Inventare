import json
from datetime import date
from io import BytesIO

import pytest
from openpyxl import Workbook

from inventar.models import Bun, Inventar, TipBun


@pytest.fixture
def lume(client, creeaza, persoana, bunuri, initial):
    ana = persoana("POP ANA")
    b1, b2 = bunuri("101", "102", pret="300.00", serie="CONT-1")
    initial(date(2025, 1, 1), [(b1, ana), (b2, ana)])
    creeaza("op", rol="OPERATOR")
    creeaza("cons", rol="CONSULTARE")
    client.post("/autentificare", data={"username": "op", "parola": "parola123456"})
    return {"ana": ana, "b1": b1, "b2": b2}


def test_tipuri_fisa_si_situatie(client, session, lume):
    assert client.post("/nomenclatoare/tipuri/nou", data={"cod": "IMPR", "denumire": "Imprimante"}).status_code == 302
    tip = session.query(TipBun).one()
    assert "Imprimante" in client.get("/nomenclatoare/tipuri").get_data(as_text=True)

    b1 = lume["b1"]
    r = client.post(f"/bunuri/{b1.id}/date-proprii", data={"tip_id": tip.id, "echipament": "HP M404",
                                                           "serie_proprie": "SN-9"})
    assert r.status_code == 302
    session.refresh(b1)
    assert (b1.tip_id, b1.echipament, b1.serie_proprie) == (tip.id, "HP M404", "SN-9")
    fisa = client.get(f"/bunuri/{b1.id}").get_data(as_text=True)
    assert 'value="HP M404"' in fisa and "din contabilitate: CONT-1" in fisa

    pagina = client.get(f"/bunuri?tip_id={tip.id}").get_data(as_text=True)
    assert "101" in pagina and ">102<" not in pagina and "HP M404, seria SN-9" in pagina
    pagina = client.get("/bunuri?tip_id=0").get_data(as_text=True)
    assert ">102<" in pagina and ">101<" not in pagina
    assert ">101<" in client.get("/bunuri?q=SN-9").get_data(as_text=True)
    assert ">101<" in client.get("/bunuri?q=m404").get_data(as_text=True)


def test_import_excel(client, session, lume):
    client.post("/nomenclatoare/tipuri/nou", data={"cod": "MOB", "denumire": "Mobilier"})
    assert client.get("/bunuri/date-proprii/export.xlsx").status_code == 200
    carte = Workbook()
    carte.active.append(["Nr. inventar", "Tip", "Echipament", "Serie proprie"])
    carte.active.append(["101", "Mobilier", "Birou", None])
    continut = BytesIO()
    carte.save(continut)
    r = client.post("/bunuri/date-proprii/previzualizare",
                    data={"fisier": (BytesIO(continut.getvalue()), "bunuri.xlsx")}, content_type="multipart/form-data")
    pagina = r.get_data(as_text=True)
    assert "1 bunuri de actualizat" in pagina and "Birou" in pagina
    schimbari = json.dumps({lume["b1"].id: [session.query(TipBun).one().id, "Birou", None]})
    r = client.post("/bunuri/date-proprii/aplicare", data={"schimbari": schimbari})
    assert r.status_code == 302
    assert session.get(Bun, lume["b1"].id).echipament == "Birou"
    r = client.post("/bunuri/date-proprii/aplicare", data={"schimbari": "nu e json"}, follow_redirects=True)
    assert "nu sunt valide" in r.get_data(as_text=True)


def test_consultare_nu_modifica(client, lume):
    client.get("/deconectare")
    client.post("/autentificare", data={"username": "cons", "parola": "parola123456"})
    assert client.get("/bunuri/date-proprii/export.xlsx").status_code == 200
    assert client.post(f"/bunuri/{lume['b1'].id}/date-proprii", data={"echipament": "X"}).status_code == 403
    assert 'name="echipament"' not in client.get(f"/bunuri/{lume['b1'].id}").get_data(as_text=True)


def test_listari_pe_tipuri(client, session, lume):
    client.post("/nomenclatoare/tipuri/nou", data={"cod": "MOB", "denumire": "Mobilier"})
    tip = session.query(TipBun).one()
    client.post(f"/bunuri/{lume['b1'].id}/date-proprii", data={"tip_id": tip.id})
    client.post("/inventare/nou", data={"data": "2025-11-28", "confirmat": "1"})
    inv = session.query(Inventar).one()
    pagina = client.get(f"/inventare/{inv.id}/listari?centralizator=tipuri&tipuri={tip.id}").get_data(as_text=True)
    assert "Tipuri: Mobilier" in pagina and "Centralizator pe tipuri de bunuri" in pagina
    r = client.get(f"/inventare/{inv.id}/export.xlsx?tipuri=0")
    assert r.status_code == 200

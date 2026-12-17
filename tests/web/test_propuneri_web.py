from datetime import date

import pytest
from sqlalchemy import select

from inventar.models import Comisie, PropunereCasare


@pytest.fixture
def lume(client, creeaza, persoana, bunuri, initial):
    ana = persoana("POP ANA")
    b1, b2 = bunuri("101", "102", pret="300.00")
    [o1] = bunuri("201", categorie="OI", cont="303.02", pret="20.00")
    initial(date(2025, 1, 1), [(b1, ana), (b2, ana), (o1, ana)])
    creeaza("op", rol="OPERATOR")
    creeaza("cons", rol="CONSULTARE")
    client.post("/autentificare", data={"username": "op", "parola": "parola123456"})
    return {"ana": ana, "b1": b1, "b2": b2}


def test_flux_complet(client, session, lume):
    # Comisia de casare, din ecranul comisiilor (opțiunea „0”).
    r = client.post("/comisii/nou", data={"locatie_id": 0, "valabil_de_la": "2025-01-01", "presedinte": "PREȘ",
                                          "secretar": "SECR", "membri": "M1\nM2"})
    assert r.status_code == 302
    comisie = session.scalar(select(Comisie).where(Comisie.locatie_id.is_(None)))
    assert [m.calitate for m in comisie.membri] == ["PRESEDINTE", "SECRETAR", "MEMBRU", "MEMBRU"]
    assert "Comisia de casare" in client.get("/comisii").get_data(as_text=True)

    r = client.post("/propuneri-casare/nou", data={"data": "2025-06-30", "categorie": "MF", "explicatie": "uzură"})
    url = r.headers["Location"]
    p = session.scalar(select(PropunereCasare))
    fragment = client.get(f"{url}/gestiune?persoana_id={lume['ana'].id}").get_data(as_text=True)
    assert "101" in fragment and "102" in fragment and "201" not in fragment  # doar MF
    client.post(f"{url}/adauga", data={"bun_id": [lume["b1"].id]})
    client.post(f"{url}/adauga", data={"numere": "102"})
    pagina = client.get(url).get_data(as_text=True)
    assert "600,00" in pagina and "POP ANA" in pagina and "PREȘ (președinte)" in pagina

    r = client.post(f"{url}/adauga", data={"numere": "999"}, follow_redirects=True)
    assert "Numere de inventar inexistente: 999" in r.get_data(as_text=True)
    client.post(f"{url}/elimina/{lume['b2'].id}")
    client.post(f"{url}/finalizeaza")
    session.refresh(p)
    assert p.stare == "FINALIZATA" and len(p.linii) == 1

    r = client.get(f"{url}/pdf")
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    r = client.get(f"{url}/excel")
    assert r.status_code == 200 and r.data[:2] == b"PK"
    lista = client.get("/propuneri-casare?stare=FINALIZATA").get_data(as_text=True)
    assert "finalizată" in lista and "uzură" in lista

    r = client.post(f"{url}/anuleaza", data={"motiv": "respinsă"})
    session.refresh(p)
    assert p.stare == "ANULATA"
    r = client.get(f"{url}/pdf", follow_redirects=True)
    assert "anulată nu se mai tipărește" in r.get_data(as_text=True)


def test_consultare_doar_vede(client, session, lume):
    client.post("/propuneri-casare/nou", data={"data": "2025-06-30", "categorie": "MF"})
    p = session.scalar(select(PropunereCasare))
    client.post("/autentificare", data={"username": "cons", "parola": "parola123456"})
    pagina = client.get(f"/propuneri-casare/{p.id}").get_data(as_text=True)
    assert "Adaugă după numărul" not in pagina and "Finalizează" not in pagina
    assert client.post(f"/propuneri-casare/{p.id}/adauga", data={"numere": "101"}).status_code == 403
    assert client.get("/propuneri-casare/nou").status_code == 403
    assert client.get(f"/propuneri-casare/{p.id}/excel").status_code == 200


def test_setari_propuneri(client, creeaza, app):
    from io import BytesIO
    from PIL import Image
    creeaza("admin")
    client.post("/autentificare", data={"username": "admin", "parola": "parola123456"})
    pagina = client.get("/admin/setari").get_data(as_text=True)
    assert "Antet propuneri de casare" in pagina and "Sigla din dreapta" in pagina
    imagine = BytesIO()
    Image.new("RGB", (4, 4)).save(imagine, format="PNG")
    imagine.seek(0)
    r = client.post("/admin/setari", data={"incarca": "1", "cheie": "sigla_propuneri_stanga",
                                           "sigla": (imagine, "s.png")}, content_type="multipart/form-data")
    assert r.status_code == 302
    assert client.get("/admin/sigla/sigla_propuneri_stanga").status_code == 200
    assert client.get("/admin/sigla/necunoscuta").status_code == 404

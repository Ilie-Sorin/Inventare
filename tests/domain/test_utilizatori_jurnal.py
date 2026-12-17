import json

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DatabaseError

from inventar import jurnal
from inventar.drepturi import AccesInterzis, Actor
from inventar.models import Jurnal
from inventar.utilizatori import EroareUtilizator, autentifica, creeaza_utilizator


def _intrari(session) -> list[Jurnal]:
    return list(session.scalars(select(Jurnal).order_by(Jurnal.id)))


def test_creare_utilizator_scrie_in_jurnal(session, creeaza):
    u = creeaza("ion", rol="OPERATOR")
    [intrare] = _intrari(session)
    assert intrare.actiune == "UTILIZATOR_CREAT"
    assert intrare.obiect_id == u.id
    assert json.loads(intrare.detalii_json) == {"username": "ion", "rol": "OPERATOR"}


def test_doar_adminul_creeaza_utilizatori(session):
    operator = Actor(utilizator_id=1, username="op", rol="OPERATOR")
    with pytest.raises(AccesInterzis):
        creeaza_utilizator(session, operator, "x", "parola123456", "CONSULTARE")


@pytest.mark.parametrize("username, parola, rol", [
    ("", "parola123456", "ADMIN"),
    ("ion", "scurta", "ADMIN"),
    ("ion", "parola123456", "SEF"),
])
def test_creare_invalida(session, username, parola, rol):
    with pytest.raises(EroareUtilizator):
        creeaza_utilizator(session, Actor(None, "t", "ADMIN"), username, parola, rol)


def test_username_duplicat(creeaza):
    creeaza("ion")
    with pytest.raises(EroareUtilizator):
        creeaza("ion")


def test_autentificare_reusita_si_esuata(session, creeaza):
    creeaza("ion")
    assert autentifica(session, "ion", "parola123456", "10.0.0.1") is not None
    assert autentifica(session, "ion", "gresit", "10.0.0.1") is None
    assert autentifica(session, "nimeni", "parola123456", "10.0.0.1") is None
    intrari = _intrari(session)[1:]
    assert [(i.actiune, i.rezultat, i.username) for i in intrari] == [
        ("AUTENTIFICARE", "OK", "ion"),
        ("AUTENTIFICARE", "ESEC", "ion"),
        ("AUTENTIFICARE", "ESEC", "nimeni"),
    ]
    assert all(i.ip == "10.0.0.1" for i in intrari)


def test_cont_inactiv_nu_se_autentifica(session, creeaza):
    u = creeaza("ion")
    u.activ = False
    session.commit()
    assert autentifica(session, "ion", "parola123456", None) is None
    assert json.loads(_intrari(session)[-1].detalii_json) == {"motiv": "cont inactiv"}


def test_jurnalul_nu_se_modifica_si_nu_se_sterge(session):
    jurnal.scrie(session, Actor(None, "t", "ADMIN"), "TEST")
    session.commit()
    with pytest.raises(DatabaseError):
        session.execute(update(Jurnal).values(actiune="ALTCEVA"))
    session.rollback()
    with pytest.raises(DatabaseError):
        session.execute(delete(Jurnal))
    session.rollback()
    assert [i.actiune for i in _intrari(session)] == ["TEST"]


def test_jurnalul_intra_in_tranzactia_apelantului(session):
    jurnal.scrie(session, Actor(None, "t", "ADMIN"), "TEST", detalii={"text": "ăîșțâ"})
    session.rollback()
    assert _intrari(session) == []


def test_ramane_mereu_un_admin_activ(session, creeaza):
    from inventar.utilizatori import modifica_utilizator

    admin = creeaza("admin")
    with pytest.raises(EroareUtilizator, match="cel puțin un administrator"):
        modifica_utilizator(session, Actor(admin.id, "admin", "ADMIN"), admin.id, "OPERATOR", True, None)
    al_doilea = creeaza("admin2")
    modifica_utilizator(session, Actor(admin.id, "admin", "ADMIN"), al_doilea.id, "ADMIN", False, None)
    assert not al_doilea.activ


def test_parole(session, creeaza):
    from inventar.utilizatori import reseteaza_parola, schimba_parola_proprie

    u = creeaza("ion", rol="OPERATOR")
    actor = Actor(u.id, "ion", "OPERATOR")
    with pytest.raises(EroareUtilizator, match="greșită"):
        schimba_parola_proprie(session, actor, "gresit", "parolanoua123")
    schimba_parola_proprie(session, actor, "parola123456", "parolanoua123")
    assert autentifica(session, "ion", "parolanoua123", None)
    with pytest.raises(AccesInterzis):
        reseteaza_parola(session, actor, u.id, "altaparola12")
    reseteaza_parola(session, Actor(None, "t", "ADMIN"), u.id, "altaparola12")
    assert autentifica(session, "ion", "altaparola12", None)


def test_parola_prea_scurta(session, creeaza):
    from inventar.utilizatori import LUNGIME_MINIMA_PAROLA, reseteaza_parola

    assert LUNGIME_MINIMA_PAROLA == 12
    with pytest.raises(EroareUtilizator, match="12 caractere"):
        creeaza("ion", parola="a" * 11)
    u = creeaza("ion", parola="a" * 12)
    with pytest.raises(EroareUtilizator, match="12 caractere"):
        reseteaza_parola(session, Actor(None, "t", "ADMIN"), u.id, "scurta")


def _gresite(session, nume, n=5):
    for _ in range(n):
        assert autentifica(session, nume, "gresit", None) is None


def test_blocare_dupa_cinci_parole_gresite(session, creeaza):
    from inventar.utilizatori import ContBlocat

    creeaza("ion")
    _gresite(session, "ion", 4)
    assert autentifica(session, "ion", "parola123456", None) is not None  # reușita resetează numărătoarea
    _gresite(session, "ion", 5)
    # Cât e blocat, nici parola corectă nu intră.
    with pytest.raises(ContBlocat) as e:
        autentifica(session, "ion", "parola123456", None)
    assert e.value.minute == 15
    assert json.loads(_intrari(session)[-1].detalii_json) == {"motiv": "blocat temporar"}
    # Alt cont nu e afectat.
    creeaza("ana")
    assert autentifica(session, "ana", "parola123456", None) is not None


def test_blocarea_expira_si_nu_se_prelungeste(session, creeaza):
    from datetime import datetime, timedelta

    from inventar.utilizatori import ContBlocat, blocat_pana_la

    creeaza("ion")
    _gresite(session, "ion")
    for _ in range(3):
        with pytest.raises(ContBlocat):
            autentifica(session, "ion", "gresit", None)
    pana_la = blocat_pana_la(session, "ion")
    acum = datetime.now()
    assert acum + timedelta(minutes=14) < pana_la <= acum + timedelta(minutes=15)
    assert blocat_pana_la(session, "ion", pana_la + timedelta(seconds=1)) is None


def test_nume_inexistent_se_blocheaza_la_fel(session):
    from inventar.utilizatori import ContBlocat

    _gresite(session, "nimeni")
    with pytest.raises(ContBlocat):
        autentifica(session, "nimeni", "orice", None)


def test_resetarea_de_catre_admin_deblocheaza(session, creeaza):
    from inventar.utilizatori import reseteaza_parola

    u = creeaza("ion")
    _gresite(session, "ion")
    reseteaza_parola(session, Actor(None, "t", "ADMIN"), u.id, "parolanoua123")
    assert autentifica(session, "ion", "parolanoua123", None) is not None

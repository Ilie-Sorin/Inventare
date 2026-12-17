"""Servicii pentru conturile de utilizator: autentificare, creare, drepturi, parole."""
import json
import math
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from inventar import jurnal
from inventar.domain.comun import EroareValidare
from inventar.drepturi import Actor, cere_rol
from inventar.models import ROLURI, Jurnal, Persoana, Utilizator

LUNGIME_MINIMA_PAROLA = 12

# Blocarea după încercări eșuate: după atâtea parole greșite în fereastra dată,
# numele de utilizator nu mai e acceptat până iese din fereastră cea mai veche
# dintre ele. Se aplică și numelor inexistente, ca blocarea să nu dezvăluie
# ce conturi există.
INCERCARI_ESUATE_MAXIME = 5
FEREASTRA_BLOCARE = timedelta(minutes=15)
MOTIV_DATE_GRESITE = "date greșite"
MOTIV_BLOCAT = "blocat temporar"

# Hash calculat o singură dată, folosit când utilizatorul nu există, ca timpul
# de răspuns să nu dezvăluie ce nume de utilizator sunt valide.
_HASH_FALS = generate_password_hash("parola-inexistenta")


class EroareUtilizator(EroareValidare):
    pass


def actor_pentru(utilizator: Utilizator, ip: str | None) -> Actor:
    return Actor(utilizator_id=utilizator.id, username=utilizator.username, rol=utilizator.rol, ip=ip)


class ContBlocat(Exception):
    """Prea multe parole greșite; `minute` = cât mai durează blocarea."""

    def __init__(self, minute: int) -> None:
        super().__init__(f"Prea multe încercări eșuate. Încercați din nou peste {minute} minute.")
        self.minute = minute


def blocat_pana_la(session: Session, username: str, acum: datetime | None = None) -> datetime | None:
    """Până când e blocat numele, după jurnal; None dacă nu e blocat.

    Se numără doar parolele greșite de după ultima autentificare reușită și de
    după ultima resetare de parolă făcută de administrator (așa poate el
    debloca un cont înainte de expirare). Încercările făcute cât timp contul e
    blocat nu se numără, ca blocarea să nu se prelungească la nesfârșit.
    """
    acum = acum or datetime.now()
    username = username.strip()[:64]
    intrari = session.execute(
        select(Jurnal.la, Jurnal.actiune, Jurnal.rezultat, Jurnal.detalii_json, Jurnal.username, Jurnal.obiect_id)
        .where(Jurnal.la >= acum - FEREASTRA_BLOCARE,
               Jurnal.actiune.in_(("AUTENTIFICARE", "PAROLA_RESETATA")))
        .order_by(Jurnal.id)
    ).all()
    utilizator_id = session.scalar(select(Utilizator.id).where(Utilizator.username == username))
    esecuri: list[datetime] = []
    for la, actiune, rezultat, detalii, nume, obiect_id in intrari:
        if actiune == "PAROLA_RESETATA":
            if utilizator_id is not None and obiect_id == utilizator_id:
                esecuri = []
        elif nume == username:
            if rezultat == "OK":
                esecuri = []
            elif json.loads(detalii or "{}").get("motiv") == MOTIV_DATE_GRESITE:
                esecuri.append(la)
    if len(esecuri) < INCERCARI_ESUATE_MAXIME:
        return None
    return esecuri[-INCERCARI_ESUATE_MAXIME] + FEREASTRA_BLOCARE


def autentifica(session: Session, username: str, parola: str, ip: str | None) -> Utilizator | None:
    """Utilizatorul autentificat sau None; ContBlocat dacă numele e blocat temporar."""
    username = username.strip()
    utilizator = session.scalar(select(Utilizator).where(Utilizator.username == username))
    actor_esec = Actor(utilizator_id=utilizator.id if utilizator else None, username=username[:64], rol="", ip=ip)
    acum = datetime.now()
    pana_la = blocat_pana_la(session, username, acum)
    if pana_la is not None:
        # Parola nu se mai verifică deloc: cât timp e blocat, nici cea corectă nu intră.
        jurnal.scrie(session, actor_esec, "AUTENTIFICARE", detalii={"motiv": MOTIV_BLOCAT}, rezultat="ESEC")
        session.commit()
        raise ContBlocat(max(1, math.ceil((pana_la - acum).total_seconds() / 60)))
    parola_ok = check_password_hash(utilizator.parola_hash if utilizator else _HASH_FALS, parola)
    if utilizator and parola_ok and utilizator.activ:
        jurnal.scrie(session, actor_pentru(utilizator, ip), "AUTENTIFICARE")
        session.commit()
        return utilizator
    motiv = "cont inactiv" if utilizator and parola_ok else MOTIV_DATE_GRESITE
    jurnal.scrie(session, actor_esec, "AUTENTIFICARE", detalii={"motiv": motiv}, rezultat="ESEC")
    session.commit()
    return None


def deconecteaza(session: Session, actor: Actor) -> None:
    jurnal.scrie(session, actor, "DECONECTARE")
    session.commit()


def creeaza_utilizator(session: Session, actor: Actor, username: str, parola: str, rol: str) -> Utilizator:
    cere_rol(actor, "ADMIN")
    username = username.strip()
    if not username:
        raise EroareUtilizator("Numele de utilizator este obligatoriu.")
    if rol not in ROLURI:
        raise EroareUtilizator(f"Rol necunoscut: {rol}.")
    if len(parola) < LUNGIME_MINIMA_PAROLA:
        raise EroareUtilizator(f"Parola trebuie să aibă cel puțin {LUNGIME_MINIMA_PAROLA} caractere.")
    if session.scalar(select(Utilizator.id).where(Utilizator.username == username)):
        raise EroareUtilizator(f"Utilizatorul „{username}” există deja.")
    utilizator = Utilizator(username=username, parola_hash=generate_password_hash(parola), rol=rol, activ=True)
    session.add(utilizator)
    session.flush()
    jurnal.scrie(session, actor, "UTILIZATOR_CREAT", "utilizator", utilizator.id, {"username": username, "rol": rol})
    session.commit()
    return utilizator


def _verifica_parola(parola: str) -> None:
    if len(parola) < LUNGIME_MINIMA_PAROLA:
        raise EroareUtilizator(f"Parola trebuie să aibă cel puțin {LUNGIME_MINIMA_PAROLA} caractere.")


def _admini_activi_ramasi(session: Session, exclude_id: int) -> int:
    return len(list(session.scalars(
        select(Utilizator.id).where(Utilizator.rol == "ADMIN", Utilizator.activ.is_(True), Utilizator.id != exclude_id)
    )))


def modifica_utilizator(session: Session, actor: Actor, utilizator_id: int, rol: str, activ: bool,
                        persoana_id: int | None) -> Utilizator:
    cere_rol(actor, "ADMIN")
    utilizator = session.get(Utilizator, utilizator_id)
    if utilizator is None:
        raise EroareUtilizator("Utilizatorul nu există.")
    if rol not in ROLURI:
        raise EroareUtilizator(f"Rol necunoscut: {rol}.")
    if persoana_id is not None and session.get(Persoana, persoana_id) is None:
        raise EroareUtilizator("Persoana aleasă nu există.")
    # Aplicația nu trebuie să rămână fără niciun administrator activ.
    pierde_admin = utilizator.rol == "ADMIN" and utilizator.activ and (rol != "ADMIN" or not activ)
    if pierde_admin and _admini_activi_ramasi(session, utilizator.id) == 0:
        raise EroareUtilizator("Trebuie să rămână cel puțin un administrator activ.")
    schimbari = {}
    for camp, nou in {"rol": rol, "activ": activ, "persoana_id": persoana_id}.items():
        vechi = getattr(utilizator, camp)
        if vechi != nou:
            schimbari[camp] = [vechi, nou]
            setattr(utilizator, camp, nou)
    if schimbari:
        jurnal.scrie(session, actor, "UTILIZATOR_MODIFICAT", "utilizator", utilizator.id,
                     {"username": utilizator.username, **schimbari})
    session.commit()
    return utilizator


def reseteaza_parola(session: Session, actor: Actor, utilizator_id: int, parola_noua: str) -> None:
    cere_rol(actor, "ADMIN")
    utilizator = session.get(Utilizator, utilizator_id)
    if utilizator is None:
        raise EroareUtilizator("Utilizatorul nu există.")
    _verifica_parola(parola_noua)
    utilizator.parola_hash = generate_password_hash(parola_noua)
    jurnal.scrie(session, actor, "PAROLA_RESETATA", "utilizator", utilizator.id, {"username": utilizator.username})
    session.commit()


def schimba_parola_proprie(session: Session, actor: Actor, parola_veche: str, parola_noua: str) -> None:
    utilizator = session.get(Utilizator, actor.utilizator_id)
    if utilizator is None or not check_password_hash(utilizator.parola_hash, parola_veche):
        raise EroareUtilizator("Parola actuală este greșită.")
    _verifica_parola(parola_noua)
    utilizator.parola_hash = generate_password_hash(parola_noua)
    jurnal.scrie(session, actor, "PAROLA_SCHIMBATA", "utilizator", utilizator.id)
    session.commit()

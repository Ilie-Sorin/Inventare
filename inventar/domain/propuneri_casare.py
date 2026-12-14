"""Propunerile de casare: liste de bunuri propuse pentru scoatere din funcțiune (MF) sau declasare (OI).

O propunere e pentru toată unitatea și pentru o singură categorie. Nu mută bunurile: ele rămân
la gestiuni și pe liste până la sincronizarea cu casarea din contabilitate (IESIRE).
Stări: CIORNA → FINALIZATA; oricare se poate anula, cu motiv. La finalizare se fixează prețul,
amortizarea, comisia de casare și șeful administrației, ca documentul semnat să nu se mai schimbe.
"""
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from inventar import jurnal
from inventar.domain.comisii import comisie_la
from inventar.domain.comun import EroareValidare, curata_text, text_optional
from inventar.domain.documente import rezerva_scrierea
from inventar.domain.incadrare import incadrare_la
from inventar.domain.setari import citeste_setari
from inventar.domain.stoc import ORICAND, bunuri_la_persoana, detinatori_la
from inventar.drepturi import Actor, cere_rol
from inventar.formatare import data as data_ro
from inventar.models import CATEGORII, Bun, LiniePropunereCasare, Persoana, PropunereCasare

DESCHISE = ("CIORNA", "FINALIZATA")
CENT = Decimal("0.01")


def amortizare_calculata(bun: Bun, la: date) -> Decimal | None:
    """Amortizare liniară, din luna următoare punerii în funcțiune până la luna datei `la` inclusiv.

    Dacă data amortizării integrale a trecut, amortizarea e toată valoarea (exportul contabil
    nu conține amortizarea cumulată, de aceea se calculează aici).
    """
    if bun.data_amortizare_integrala and bun.data_amortizare_integrala <= la:
        return bun.pret
    if not bun.data_pif or not bun.durata_normala or bun.durata_normala <= 0:
        return None
    luni_totale = int((bun.durata_normala * 12).to_integral_value(ROUND_HALF_UP))
    luni = (la.year - bun.data_pif.year) * 12 + la.month - bun.data_pif.month
    luni = max(0, min(luni, luni_totale))
    return (bun.pret * luni / luni_totale).quantize(CENT, ROUND_HALF_UP)


def _propunere(session: Session, propunere_id: int, doar_ciorna: bool = False) -> PropunereCasare:
    propunere = session.get(PropunereCasare, propunere_id)
    if propunere is None:
        raise EroareValidare("Propunerea nu există.")
    if doar_ciorna and propunere.stare != "CIORNA":
        raise EroareValidare("Propunerea nu mai este ciornă și nu se mai poate modifica.")
    return propunere


def creeaza(session: Session, actor: Actor, data: date, categorie: str, explicatie: str | None = None
            ) -> PropunereCasare:
    cere_rol(actor, "OPERATOR")
    if categorie not in CATEGORII:
        raise EroareValidare("Categoria trebuie să fie MF sau OI.")
    propunere = PropunereCasare(data=data, categorie=categorie, explicatie=text_optional(explicatie),
                                stare="CIORNA", creat_de=actor.utilizator_id, creat_la=datetime.now())
    session.add(propunere)
    session.flush()
    jurnal.scrie(session, actor, "PROPUNERE_CASARE_CREATA", "propunere_casare", propunere.id,
                 {"data": data, "categorie": categorie, "explicatie": propunere.explicatie})
    session.commit()
    return propunere


def propuneri_deschise(session: Session, bun_ids: list[int]) -> dict[int, int]:
    """{bun_id: id-ul propunerii deschise (ciornă sau finalizată) în care se află}."""
    if not bun_ids:
        return {}
    return dict(session.execute(
        select(LiniePropunereCasare.bun_id, LiniePropunereCasare.propunere_id)
        .join(PropunereCasare, PropunereCasare.id == LiniePropunereCasare.propunere_id)
        .where(PropunereCasare.stare.in_(DESCHISE), LiniePropunereCasare.bun_id.in_(bun_ids))
    ).all())


def adauga_bunuri(session: Session, actor: Actor, propunere_id: int, bun_ids: list[int]) -> int:
    """Adaugă toate bunurile sau niciunul; cele aflate deja în propunere se ignoră. Întoarce câte s-au adăugat."""
    cere_rol(actor, "OPERATOR")
    rezerva_scrierea(session)  # doi operatori nu pot pune simultan același bun în două propuneri
    propunere = _propunere(session, propunere_id, doar_ciorna=True)
    existente = {linie.bun_id for linie in propunere.linii}
    noi = [i for i in dict.fromkeys(bun_ids) if i not in existente]
    bunuri = {b.id: b for b in session.scalars(select(Bun).where(Bun.id.in_(noi)))}
    if len(bunuri) != len(noi):
        raise EroareValidare("Unele bunuri nu există.")
    erori = []
    detinatori = detinatori_la(session, ORICAND, noi)
    ocupate = propuneri_deschise(session, noi)
    for i in noi:
        b = bunuri[i]
        if b.categorie != propunere.categorie:
            erori.append(f"{b.nr_inventar}: este {b.categorie}, iar propunerea e {propunere.categorie}")
        elif i in detinatori and detinatori[i] is None:
            erori.append(f"{b.nr_inventar}: a ieșit din evidență")
        elif i in ocupate:
            erori.append(f"{b.nr_inventar}: este deja în propunerea nr. {ocupate[i]}")
    if erori:
        session.rollback()
        raise EroareValidare("Nu s-a adăugat nimic. " + "; ".join(erori) + ".")
    for i in noi:
        propunere.linii.append(LiniePropunereCasare(bun_id=i))
    if noi:
        jurnal.scrie(session, actor, "PROPUNERE_CASARE_BUNURI_ADAUGATE", "propunere_casare", propunere.id,
                     {"nr_inventar": [bunuri[i].nr_inventar for i in noi]})
    session.commit()
    return len(noi)


def adauga_dupa_numere(session: Session, actor: Actor, propunere_id: int, text: str) -> int:
    """Numerele de inventar se pot separa prin spații, virgule, punct și virgulă sau rânduri noi."""
    numere = [n for n in re.split(r"[\s,;]+", text or "") if n]
    if not numere:
        raise EroareValidare("Introduceți cel puțin un număr de inventar.")
    gasite = dict(session.execute(select(Bun.nr_inventar, Bun.id).where(Bun.nr_inventar.in_(numere))).all())
    lipsa = [n for n in numere if n not in gasite]
    if lipsa:
        raise EroareValidare("Numere de inventar inexistente: " + ", ".join(lipsa) + ".")
    return adauga_bunuri(session, actor, propunere_id, [gasite[n] for n in numere])


def elimina_bun(session: Session, actor: Actor, propunere_id: int, bun_id: int) -> None:
    cere_rol(actor, "OPERATOR")
    propunere = _propunere(session, propunere_id, doar_ciorna=True)
    linie = next((l for l in propunere.linii if l.bun_id == bun_id), None)
    if linie is None:
        raise EroareValidare("Bunul nu este în propunere.")
    propunere.linii.remove(linie)
    jurnal.scrie(session, actor, "PROPUNERE_CASARE_BUN_ELIMINAT", "propunere_casare", propunere.id,
                 {"nr_inventar": linie.bun.nr_inventar})
    session.commit()


def _membri(session: Session, data: date) -> list[dict]:
    comisie = comisie_la(session, None, data)
    return [{"nume": m.nume, "calitate": m.calitate} for m in comisie.membri] if comisie else []


def finalizeaza(session: Session, actor: Actor, propunere_id: int) -> None:
    cere_rol(actor, "OPERATOR")
    rezerva_scrierea(session)
    propunere = _propunere(session, propunere_id, doar_ciorna=True)
    if not propunere.linii:
        raise EroareValidare("Propunerea nu conține niciun bun.")
    membri = _membri(session, propunere.data)
    if not membri:
        raise EroareValidare(f"Nu există o comisie de casare valabilă la {data_ro(propunere.data)}. "
                             "Se definește în Nomenclatoare → Comisii.")
    detinatori = detinatori_la(session, ORICAND, [l.bun_id for l in propunere.linii])
    # Absent din rezultat = nerepartizat (nu e ieșit); None = ieșit.
    iesite = [l.bun.nr_inventar for l in propunere.linii if l.bun_id in detinatori and detinatori[l.bun_id] is None]
    if iesite:
        raise EroareValidare("Bunuri ieșite între timp din evidență: " + ", ".join(iesite) + ".")
    for linie in propunere.linii:
        linie.pret = linie.bun.pret
        linie.amortizare = amortizare_calculata(linie.bun, propunere.data) if propunere.categorie == "MF" else None
    propunere.stare = "FINALIZATA"
    propunere.finalizat_de, propunere.finalizat_la = actor.utilizator_id, datetime.now()
    propunere.sef_administratie = citeste_setari(session).get("sef_administratie") or None
    propunere.comisie_json = json.dumps(membri, ensure_ascii=False)
    jurnal.scrie(session, actor, "PROPUNERE_CASARE_FINALIZATA", "propunere_casare", propunere.id,
                 {"bunuri": len(propunere.linii), "total": sum((l.pret for l in propunere.linii), Decimal(0))})
    session.commit()


def anuleaza(session: Session, actor: Actor, propunere_id: int, motiv: str) -> None:
    """Anularea eliberează bunurile: pot intra într-o propunere nouă."""
    cere_rol(actor, "OPERATOR")
    propunere = _propunere(session, propunere_id)
    if propunere.stare == "ANULATA":
        raise EroareValidare("Propunerea este deja anulată.")
    motiv = curata_text(motiv)
    if not motiv:
        raise EroareValidare("Motivul anulării este obligatoriu.")
    stare_veche = propunere.stare
    propunere.stare, propunere.motiv_anulare = "ANULATA", motiv
    propunere.anulat_de, propunere.anulat_la = actor.utilizator_id, datetime.now()
    jurnal.scrie(session, actor, "PROPUNERE_CASARE_ANULATA", "propunere_casare", propunere.id,
                 {"stare_anterioara": stare_veche, "motiv": motiv})
    session.commit()


@dataclass
class RandPropunere:
    bun_id: int
    nr_inventar: str
    denumire: str
    um: str
    cont: str
    pret: Decimal
    amortizare: Decimal | None
    an_pif: int | None
    gestiune: str | None
    locatie: str | None
    casare: str | None  # „casat nr. 7 / 02.05.2025”, „ieșit din evidență” sau None
    serie: str | None = None  # seria proprie sau, în lipsă, cea din contabilitate
    echipament: str | None = None
    tip: str | None = None


def _casare(bun: Bun, detinator: int | None, are_miscari: bool) -> str | None:
    if bun.nr_doc_casare or bun.data_casare:
        return "casat " + " / ".join(x for x in (f"nr. {bun.nr_doc_casare}" if bun.nr_doc_casare else "",
                                                  data_ro(bun.data_casare)) if x)
    if are_miscari and detinator is None:
        return "ieșit din evidență"
    return None


def randuri(session: Session, propunere: PropunereCasare) -> list[RandPropunere]:
    """Rândurile pentru ecran, PDF și Excel, în ordinea numerelor de inventar.

    Gestiunea și locația sunt cele de la data propunerii; prețul și amortizarea, cele fixate la
    finalizare (la ciornă se calculează acum).
    """
    ids = [l.bun_id for l in propunere.linii]
    la_data = detinatori_la(session, propunere.data, ids)
    acum = detinatori_la(session, ORICAND, ids)
    persoane = {p.id: p for p in session.scalars(select(Persoana).where(Persoana.id.in_(
        [i for i in la_data.values() if i])))}
    locatii: dict[int, str | None] = {}
    for pid in persoane:
        incadrare = incadrare_la(session, pid, propunere.data)
        locatii[pid] = incadrare.locatie.denumire if incadrare else None
    rezultat = []
    for linie in sorted(propunere.linii, key=lambda l: (len(l.bun.nr_inventar), l.bun.nr_inventar)):
        b = linie.bun
        finalizata = linie.pret is not None
        pid = la_data.get(b.id)
        rezultat.append(RandPropunere(
            b.id, b.nr_inventar, b.denumire, b.um, b.cont.simbol,
            linie.pret if finalizata else b.pret,
            (linie.amortizare if finalizata else amortizare_calculata(b, propunere.data))
            if propunere.categorie == "MF" else None,
            b.data_pif.year if b.data_pif else None,
            persoane[pid].nume if pid else None, locatii.get(pid) if pid else None,
            _casare(b, acum.get(b.id), b.id in acum),
            b.serie_efectiva, b.echipament, b.tip.denumire if b.tip else None,
        ))
    return rezultat


FARA_TIP = "Fără tip"


def pe_tipuri(randuri_propunere: list[RandPropunere]) -> list[tuple[str, list[RandPropunere]]]:
    """Gruparea opțională pe tipuri (alfabetic, „Fără tip” la sfârșit); în grup rămâne ordinea numerelor."""
    grupuri: dict[str, list[RandPropunere]] = {}
    for r in randuri_propunere:
        grupuri.setdefault(r.tip or FARA_TIP, []).append(r)
    return sorted(grupuri.items(), key=lambda g: (g[0] == FARA_TIP, g[0].casefold()))


def semnatari(session: Session, propunere: PropunereCasare) -> tuple[str, list[dict]]:
    """(șeful administrației, membrii comisiei): copia de la finalizare sau, la ciornă, cei de acum."""
    if propunere.stare == "CIORNA":
        return citeste_setari(session).get("sef_administratie", ""), _membri(session, propunere.data)
    return propunere.sef_administratie or "", json.loads(propunere.comisie_json or "[]")


def bunuri_gestiunii(session: Session, propunere: PropunereCasare, persoana_id: int
                     ) -> list[tuple[Bun, int | None]]:
    """Bunurile gestiunii la data propunerii, din categoria ei, cu propunerea deschisă în care se află deja."""
    bunuri = [b for b in bunuri_la_persoana(session, persoana_id, propunere.data)
              if b.categorie == propunere.categorie]
    ocupate = propuneri_deschise(session, [b.id for b in bunuri])
    return [(b, ocupate.get(b.id)) for b in bunuri]

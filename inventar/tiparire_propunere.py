"""Tipărirea și exportul unei propuneri de casare (serviciu: verifică rolul și scrie în jurnal)."""
from pathlib import Path

from sqlalchemy.orm import Session

from inventar import jurnal
from inventar.domain import propuneri_casare as pc
from inventar.domain.comun import EroareValidare
from inventar.domain.setari import citeste_setari
from inventar.drepturi import Actor, cere_rol
from inventar.export.excel import propunere_casare_xlsx
from inventar.formatare import data as data_ro
from inventar.formatare import detalii_bun
from inventar.models import PropunereCasare
from inventar.pdf.comun import nume_fisier
from inventar.pdf.propuneri_casare import TITLURI, DocumentPropunere, RandPdf, deseneaza_propunere


def _propunere(session: Session, propunere_id: int) -> PropunereCasare:
    propunere = session.get(PropunereCasare, propunere_id)
    if propunere is None:
        raise EroareValidare("Propunerea nu există.")
    if propunere.stare == "ANULATA":
        raise EroareValidare("O propunere anulată nu se mai tipărește și nu se exportă.")
    return propunere


def _nume(propunere: PropunereCasare, extensie: str) -> str:
    return nume_fisier("Propunere_casare", propunere.categorie, str(propunere.id),
                       propunere.data.isoformat())[:-4] + extensie


def _sigla(director: Path, setari: dict, cheie: str) -> Path | None:
    return director / setari[cheie] if setari.get(cheie) else None


def _rand_pdf(r: pc.RandPropunere) -> RandPdf:
    return RandPdf(r.denumire, r.nr_inventar, r.um, r.pret, r.amortizare, r.an_pif,
                   detalii_bun(r.echipament, r.serie))


def tipareste_propunere(session: Session, actor: Actor, propunere_id: int, director_instanta: Path,
                        pe_tipuri: bool = False) -> tuple[str, bytes]:
    cere_rol(actor, "CONSULTARE")
    propunere = _propunere(session, propunere_id)
    setari = citeste_setari(session)
    sef, membri = pc.semnatari(session, propunere)
    randuri = pc.randuri(session, propunere)
    continut = deseneaza_propunere(DocumentPropunere(
        propunere.categorie, propunere.id, propunere.data, propunere.stare == "CIORNA",
        [r for r in setari.get("propuneri_antet", "").splitlines()],
        [r for r in setari.get("propuneri_subsol", "").splitlines()],
        _sigla(director_instanta, setari, "sigla_propuneri_stanga"),
        _sigla(director_instanta, setari, "sigla_propuneri_dreapta"),
        sef, membri, [_rand_pdf(r) for r in randuri],
        [(nume, [_rand_pdf(r) for r in grup]) for nume, grup in pc.pe_tipuri(randuri)] if pe_tipuri else None,
    ))
    nume = _nume(propunere, ".pdf")
    jurnal.scrie(session, actor, "PDF_PROPUNERE_CASARE", "propunere_casare", propunere.id,
                 {"fisier": nume, "bunuri": len(randuri), "stare": propunere.stare, "pe_tipuri": pe_tipuri})
    session.commit()
    return nume, continut


def exporta_propunere(session: Session, actor: Actor, propunere_id: int, pe_tipuri: bool = False
                      ) -> tuple[str, bytes]:
    cere_rol(actor, "CONSULTARE")
    propunere = _propunere(session, propunere_id)
    randuri = pc.randuri(session, propunere)
    titlu = " ".join(TITLURI[propunere.categorie])
    stare = "ciornă" if propunere.stare == "CIORNA" else "finalizată"
    continut = propunere_casare_xlsx(randuri, propunere.categorie, titlu,
                                     f"Propunerea nr. {propunere.id} din {data_ro(propunere.data)} ({stare})",
                                     pc.pe_tipuri(randuri) if pe_tipuri else None)
    nume = _nume(propunere, ".xlsx")
    jurnal.scrie(session, actor, "EXPORT_PROPUNERE_CASARE", "propunere_casare", propunere.id,
                 {"fisier": nume, "bunuri": len(randuri), "pe_tipuri": pe_tipuri})
    session.commit()
    return nume, continut

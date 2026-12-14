"""Export / import Excel al datelor proprii ale bunurilor: tip, echipament, serie proprie.

Pentru câteva mii de bunuri, completarea în Excel e mai rapidă decât din fișa fiecăruia.
Potrivirea se face după numărul de inventar; o celulă goală lasă valoarea neschimbată
(ștergerea se face din fișa bunului), iar o coloană lipsă din fișier nu atinge acel câmp.
Nimic nu se salvează fără confirmare.
"""
from dataclasses import dataclass, field
from io import BytesIO

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from inventar import jurnal
from inventar.domain.comun import EroareValidare
from inventar.domain.date_bunuri import DateProprii, aplica_pe_bun, curata, marcheaza_inventarele, verifica_tip
from inventar.domain.normalizare import nr_inventar_optional
from inventar.domain.stoc import ORICAND, ultimele_miscari
from inventar.drepturi import Actor, cere_rol
from inventar.models import Bun, Cont, Persoana, TipBun

COLOANE = ("Nr. inventar", "Categorie", "Cont", "Denumire (contabilitate)", "Serie (contabilitate)", "Gestiune",
           "Tip", "Echipament", "Serie proprie")
_ANTET_NR = {"nr. inventar", "nr inventar", "nr.inventar", "număr inventar", "codinv"}
_ANTET_TIP = {"tip", "tip bun", "tipul"}
_ANTET_ECHIPAMENT = {"echipament", "nume echipament", "denumire echipament"}
_ANTET_SERIE = {"serie proprie", "seria proprie", "serial", "serial number", "s/n"}


@dataclass(frozen=True)
class Schimbare:
    bun_id: int
    nr_inventar: str
    denumire: str
    rand: int
    nou: DateProprii
    campuri: dict[str, tuple[str, str]]  # eticheta → (vechi, nou), pentru afișare


@dataclass
class Analiza:
    schimbari: list[Schimbare] = field(default_factory=list)
    neschimbate: int = 0
    erori: list[str] = field(default_factory=list)
    coloane: list[str] = field(default_factory=list)  # câmpurile găsite în fișier


def exporta(session: Session, actor: Actor, include_iesite: bool = False) -> bytes:
    """Un rând pe bun, cu gestiunea de acum; implicit fără bunurile ieșite din evidență."""
    cere_rol(actor, "CONSULTARE")
    miscari = ultimele_miscari(ORICAND)
    interogare = (
        select(Bun, Cont.simbol, Persoana.nume, TipBun.denumire)
        .join(Cont, Cont.id == Bun.cont_id)
        .outerjoin(TipBun, TipBun.id == Bun.tip_id)
        .outerjoin(miscari, miscari.c.bun_id == Bun.id)
        .outerjoin(Persoana, Persoana.id == miscari.c.persoana_id)
        .order_by(Bun.categorie, Cont.simbol, Bun.nr_inventar)
    )
    if not include_iesite:
        interogare = interogare.where(or_(miscari.c.bun_id.is_(None), miscari.c.persoana_id.is_not(None)))
    randuri = session.execute(interogare).all()

    carte = Workbook()
    foaie = carte.active
    foaie.title = "Bunuri"
    foaie.append(list(COLOANE))
    for celula in foaie[1]:
        celula.font = Font(bold=True)
    gri = PatternFill("solid", fgColor="E7E6E6")
    for bun, cont, gestiune, tip in randuri:
        foaie.append([bun.nr_inventar, bun.categorie, cont, bun.denumire, bun.serie or "", gestiune or "",
                      tip or "", bun.echipament or "", bun.serie_proprie or ""])
        rand = foaie.max_row
        foaie.cell(rand, 1).number_format = "@"
        # Coloanele gri vin din contabilitate / evidență și nu se importă.
        for coloana in range(1, 7):
            foaie.cell(rand, coloana).fill = gri
    foaie.freeze_panes = "B2"
    foaie.auto_filter.ref = foaie.dimensions
    for litera, latime in zip("ABCDEFGHI", (13, 9, 14, 45, 20, 32, 22, 32, 22)):
        foaie.column_dimensions[litera].width = latime

    tipuri = carte.create_sheet("Tipuri")
    tipuri.append(["Cod", "Denumire (de scris în coloana Tip)"])
    for celula in tipuri[1]:
        celula.font = Font(bold=True)
    for t in session.scalars(select(TipBun).where(TipBun.activ.is_(True)).order_by(TipBun.denumire)):
        tipuri.append([t.cod, t.denumire])
    tipuri.column_dimensions["A"].width = 16
    tipuri.column_dimensions["B"].width = 40

    jurnal.scrie(session, actor, "EXPORT_DATE_BUNURI", detalii={"randuri": len(randuri),
                                                                 "inclusiv_iesite": include_iesite})
    session.commit()
    continut = BytesIO()
    carte.save(continut)
    return continut.getvalue()


def _citeste(continut: bytes) -> tuple[dict[str, int], list[tuple]]:
    try:
        carte = load_workbook(BytesIO(continut), read_only=True, data_only=True)
        randuri = list(carte.worksheets[0].iter_rows(values_only=True))
    except Exception as e:  # openpyxl ridică tipuri felurite pe fișiere deteriorate
        raise EroareValidare("Fișierul nu este un document Excel (.xlsx) valid.") from e
    if not randuri:
        raise EroareValidare("Fișierul este gol.")
    antet = [str(c).strip().lower() if c is not None else "" for c in randuri[0]]
    coloane = {}
    for cheie, nume in (("nr", _ANTET_NR), ("tip", _ANTET_TIP), ("echipament", _ANTET_ECHIPAMENT),
                        ("serie_proprie", _ANTET_SERIE)):
        pozitie = next((i for i, c in enumerate(antet) if c in nume), None)
        if pozitie is not None:
            coloane[cheie] = pozitie
    if "nr" not in coloane or len(coloane) == 1:
        raise EroareValidare("Fișierul trebuie să aibă pe primul rând coloana „Nr. inventar” și cel puțin una "
                             "dintre „Tip”, „Echipament”, „Serie proprie” (folosiți fișierul exportat din aplicație).")
    return coloane, randuri[1:]


def _celula(rand: tuple, pozitie: int | None) -> str | None:
    if pozitie is None or pozitie >= len(rand):
        return None
    return nr_inventar_optional(rand[pozitie])


def _tip_dupa_text(tipuri: list[TipBun], text: str) -> TipBun | None:
    cheie = text.casefold()
    return next((t for t in tipuri if t.denumire.casefold() == cheie or t.cod.casefold() == cheie), None)


def analizeaza(session: Session, actor: Actor, continut: bytes) -> Analiza:
    """Compară fișierul cu baza; nu modifică nimic."""
    cere_rol(actor, "OPERATOR")
    coloane, randuri = _citeste(continut)
    bunuri = {b.nr_inventar: b for b in session.scalars(select(Bun))}
    tipuri = list(session.scalars(select(TipBun)))
    denumiri_tip = {t.id: t.denumire for t in tipuri}
    etichete = {"tip": "Tip", "echipament": "Echipament", "serie_proprie": "Serie proprie"}
    analiza = Analiza(coloane=[etichete[c] for c in coloane if c != "nr"])
    vazute: set[str] = set()
    for nr_rand, rand in enumerate(randuri, start=2):
        if all(c is None or str(c).strip() == "" for c in rand):
            continue
        nr = _celula(rand, coloane["nr"])
        if nr is None:
            analiza.erori.append(f"Rândul {nr_rand}: numărul de inventar lipsește.")
            continue
        bun = bunuri.get(nr)
        if bun is None:
            analiza.erori.append(f"Rândul {nr_rand}: nu există bunul cu nr. de inventar {nr}.")
            continue
        if nr in vazute:
            analiza.erori.append(f"Rândul {nr_rand}: nr. de inventar {nr} apare de două ori în fișier.")
            continue
        vazute.add(nr)

        tip_id = bun.tip_id
        text_tip = _celula(rand, coloane.get("tip"))
        if text_tip:
            tip = _tip_dupa_text(tipuri, text_tip)
            if tip is None:
                analiza.erori.append(f"Rândul {nr_rand}: tipul „{text_tip}” nu există în nomenclator.")
                continue
            if not tip.activ and tip.id != bun.tip_id:
                analiza.erori.append(f"Rândul {nr_rand}: tipul „{tip.denumire}” este dezactivat.")
                continue
            tip_id = tip.id
        nou = curata(tip_id, _celula(rand, coloane.get("echipament")) or bun.echipament,
                     _celula(rand, coloane.get("serie_proprie")) or bun.serie_proprie)
        vechi = DateProprii.ale(bun)
        if nou == vechi:
            analiza.neschimbate += 1
            continue
        campuri = {}
        if nou.tip_id != vechi.tip_id:
            campuri["Tip"] = (denumiri_tip.get(vechi.tip_id, ""), denumiri_tip[nou.tip_id])
        if nou.echipament != vechi.echipament:
            campuri["Echipament"] = (vechi.echipament or "", nou.echipament or "")
        if nou.serie_proprie != vechi.serie_proprie:
            campuri["Serie proprie"] = (vechi.serie_proprie or "", nou.serie_proprie or "")
        analiza.schimbari.append(Schimbare(bun.id, bun.nr_inventar, bun.denumire, nr_rand, nou, campuri))
    return analiza


def aplica(session: Session, actor: Actor, schimbari: dict[int, DateProprii]) -> int:
    """Atomic: dacă un bun sau un tip nu mai e în regulă, nu se salvează nimic."""
    cere_rol(actor, "OPERATOR")
    efectuate = []
    try:
        for bun_id, date_noi in schimbari.items():
            bun = session.get(Bun, bun_id)
            if bun is None:
                raise EroareValidare(f"Bunul cu ID {bun_id} nu există.")
            date_noi = curata(date_noi.tip_id, date_noi.echipament, date_noi.serie_proprie)
            verifica_tip(session, date_noi.tip_id, bun.tip_id)
            modificari = aplica_pe_bun(bun, date_noi)
            if modificari:
                efectuate.append({"bun_id": bun.id, "nr_inventar": bun.nr_inventar, **modificari})
    except Exception:
        session.rollback()
        raise
    if efectuate:
        marcheaza_inventarele(session, actor, [e["bun_id"] for e in efectuate],
                              "importul datelor proprii ale bunurilor")
    jurnal.scrie(session, actor, "DATE_BUNURI_IMPORTATE", detalii={"nr": len(efectuate), "schimbari": efectuate})
    session.commit()
    return len(efectuate)

"""Datele proprii ale bunului: tipul, numele echipamentului și seria proprie.

Sunt singurele date ale bunului ținute în aplicație (restul vine din contabilitate, §7.1);
sincronizarea nu le atinge. Ajung în instantaneu (seria, echipamentul, tipul), deci o
modificare marchează NEACTUALIZAT inventarele GENERAT care conțin bunul.
"""
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from inventar import jurnal
from inventar.domain.comun import EroareValidare, aplica_modificari, text_optional
from inventar.domain.neactualizare import marcheaza_cu_linii
from inventar.drepturi import Actor, cere_rol
from inventar.models import Bun, InventarLinie, TipBun


@dataclass(frozen=True)
class DateProprii:
    tip_id: int | None
    echipament: str | None
    serie_proprie: str | None

    @classmethod
    def ale(cls, bun: Bun) -> "DateProprii":
        return cls(bun.tip_id, bun.echipament, bun.serie_proprie)


def curata(tip_id: int | None, echipament: str | None, serie_proprie: str | None) -> DateProprii:
    return DateProprii(tip_id or None, text_optional(echipament), text_optional(serie_proprie))


def verifica_tip(session: Session, tip_id: int | None, curent: int | None) -> None:
    """Un tip dezactivat nu se mai alege, dar bunurile care îl au deja îl păstrează."""
    if tip_id is None:
        return
    tip = session.get(TipBun, tip_id)
    if tip is None:
        raise EroareValidare("Tipul ales nu există.")
    if not tip.activ and tip_id != curent:
        raise EroareValidare(f"Tipul „{tip.denumire}” este dezactivat.")


def aplica_pe_bun(bun: Bun, date_noi: DateProprii) -> dict[str, list[Any]]:
    """Fără commit și fără jurnal: le face apelantul (o modificare sau un import întreg)."""
    return aplica_modificari(bun, {"tip_id": date_noi.tip_id, "echipament": date_noi.echipament,
                                   "serie_proprie": date_noi.serie_proprie})


def marcheaza_inventarele(session: Session, actor: Actor, bun_ids: list[int], motiv: str) -> None:
    # Pe bucăți: SQLite are o limită a numărului de parametri dintr-o interogare.
    for i in range(0, len(bun_ids), 500):
        marcheaza_cu_linii(session, actor, motiv, InventarLinie.bun_id.in_(bun_ids[i:i + 500]))


def modifica(session: Session, actor: Actor, bun_id: int, tip_id: int | None, echipament: str | None,
             serie_proprie: str | None) -> Bun:
    cere_rol(actor, "OPERATOR")
    bun = session.get(Bun, bun_id)
    if bun is None:
        raise EroareValidare("Bunul nu există.")
    date_noi = curata(tip_id, echipament, serie_proprie)
    verifica_tip(session, date_noi.tip_id, bun.tip_id)
    schimbari = aplica_pe_bun(bun, date_noi)
    if schimbari:
        jurnal.scrie(session, actor, "BUN_DATE_PROPRII_MODIFICATE", "bun", bun.id,
                     {"nr_inventar": bun.nr_inventar, **schimbari})
        marcheaza_inventarele(session, actor, [bun.id], f"datele proprii ale bunului {bun.nr_inventar}")
    session.commit()
    return bun


def tipuri_active(session: Session) -> list[TipBun]:
    return list(session.scalars(select(TipBun).where(TipBun.activ.is_(True)).order_by(TipBun.denumire)))

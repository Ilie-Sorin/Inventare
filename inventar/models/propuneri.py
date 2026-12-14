"""Propunerile de casare (scoatere din funcțiune / declasare), pe toată unitatea, separat MF și OI."""
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Index, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from inventar.extensions import db
from inventar.models.bunuri import Bun

STARI_PROPUNERE = ("CIORNA", "FINALIZATA", "ANULATA")


class PropunereCasare(db.Model):
    __tablename__ = "propunere_casare"
    __table_args__ = (
        CheckConstraint("categorie IN ('MF', 'OI')", name="categorie"),
        CheckConstraint("stare IN ('CIORNA', 'FINALIZATA', 'ANULATA')", name="stare"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    data: Mapped[date]
    categorie: Mapped[str] = mapped_column(String(2))
    explicatie: Mapped[str | None] = mapped_column(String(1000))
    stare: Mapped[str] = mapped_column(String(16), default="CIORNA")
    creat_de: Mapped[int | None] = mapped_column(ForeignKey("utilizator.id"))
    creat_la: Mapped[datetime]
    finalizat_de: Mapped[int | None] = mapped_column(ForeignKey("utilizator.id"))
    finalizat_la: Mapped[datetime | None]
    anulat_de: Mapped[int | None] = mapped_column(ForeignKey("utilizator.id"))
    anulat_la: Mapped[datetime | None]
    motiv_anulare: Mapped[str | None] = mapped_column(String(1000))
    # Copiate la finalizare, ca propunerea semnată să nu se schimbe când se schimbă comisia sau setarea.
    sef_administratie: Mapped[str | None] = mapped_column(String(200))
    comisie_json: Mapped[str | None] = mapped_column(Text)

    linii: Mapped[list["LiniePropunereCasare"]] = relationship(
        back_populates="propunere", order_by="LiniePropunereCasare.id", cascade="all, delete-orphan"
    )


class LiniePropunereCasare(db.Model):
    __tablename__ = "linie_propunere_casare"
    __table_args__ = (
        UniqueConstraint("propunere_id", "bun_id"),
        Index("ix_linie_propunere_casare_bun", "bun_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    propunere_id: Mapped[int] = mapped_column(ForeignKey("propunere_casare.id"))
    bun_id: Mapped[int] = mapped_column(ForeignKey("bun.id"))
    # Null cât timp propunerea e ciornă (se calculează la afișare); fixate la finalizare.
    pret: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))
    amortizare: Mapped[Decimal | None] = mapped_column(Numeric(15, 2))

    propunere: Mapped[PropunereCasare] = relationship(back_populates="linii")
    bun: Mapped[Bun] = relationship()

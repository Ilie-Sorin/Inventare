from datetime import date
from io import BytesIO

from openpyxl import load_workbook
from PIL import Image
from pypdf import PdfReader
import pytest
from sqlalchemy import select

from inventar.domain import propuneri_casare as pc
from inventar.domain.comun import EroareValidare
from inventar.domain.setari import salveaza_setari, salveaza_sigla
from inventar.models import Jurnal
from inventar.tiparire_propunere import exporta_propunere, tipareste_propunere
from tests.conftest import ADMIN_CLI, CONSULTARE, OPERATOR
from tests.domain.test_propuneri_casare import lume  # noqa: F401 — fixture


def _text(continut: bytes) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(BytesIO(continut)).pages)


def test_pdf_mf_finalizata(session, lume, tmp_path):
    salveaza_setari(session, ADMIN_CLI, {
        "sef_administratie": "ȘEFUL ADMINISTRAȚIEI",
        "propuneri_antet": "Ministerul Finanțelor\nAgenția Națională de Administrare Fiscală",
        "propuneri_subsol": "Adresa: Piața Revoluției Nr. 5\nTel: 0231"})
    imagine = tmp_path / "s.png"
    Image.new("RGB", (40, 40), "navy").save(imagine)
    for cheie in ("sigla_propuneri_stanga", "sigla_propuneri_dreapta"):
        salveaza_sigla(session, ADMIN_CLI, imagine.read_bytes(), tmp_path, cheie)
    p = pc.creeaza(session, OPERATOR, date(2025, 6, 30), "MF")
    pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m1"].id, lume["m3"].id])
    pc.finalizeaza(session, OPERATOR, p.id)

    nume, continut = tipareste_propunere(session, CONSULTARE, p.id, tmp_path)
    assert nume == f"Propunere_casare_MF_{p.id}_2025-06-30.pdf"
    text = _text(continut)
    assert "LISTĂ PROPUNERI SCOATERE DIN FUNCȚIUNE MIJLOACE FIXE" in text
    assert "Ministerul Finanțelor" in text and "Piața Revoluției" in text
    assert "2400,00" in text and "1800,00" in text  # total valoare, total amortizare (1200 + 600)
    assert "ȘEF ADMINISTRAȚIE" in text and "ȘEFUL ADMINISTRAȚIEI" in text
    assert "Președinte" in text and "SECRETAR B" in text and "MEMBRU C" in text
    assert "CIORNĂ" not in text and "Pagina" not in text  # o singură pagină


def test_pdf_oi_ciorna_si_mai_multe_pagini(session, lume, bunuri, initial, tmp_path):
    p = pc.creeaza(session, OPERATOR, date(2025, 6, 30), "OI")
    multe = bunuri(*[str(300 + i) for i in range(60)], categorie="OI", cont="303.02", pret="10.00")
    initial(date(2025, 1, 2), [(b, lume["ana"]) for b in multe])
    pc.adauga_bunuri(session, OPERATOR, p.id, [lume["o1"].id] + [b.id for b in multe])
    text = _text(tipareste_propunere(session, OPERATOR, p.id, tmp_path)[1])
    assert "de declasare a unor bunuri materiale de natura Obiectelor de Inventar" in text
    assert "pentru anul" not in text and "Amortizare" not in text
    assert "CIORNĂ" in text and "650,00" in text and "Pagina 1 din 2" in text


def test_excel_si_anulata(session, lume):
    p = pc.creeaza(session, OPERATOR, date(2025, 6, 30), "MF")
    pc.adauga_bunuri(session, OPERATOR, p.id, [lume["m3"].id])
    nume, continut = exporta_propunere(session, CONSULTARE, p.id)
    assert nume.endswith(".xlsx")
    foaie = load_workbook(BytesIO(continut)).active
    assert foaie["B5"].value == "BUN 102" and foaie["H5"].value == 600 and foaie["K5"].value == "ION POP"
    assert foaie["B6"].value == "TOTAL" and foaie["G6"].value == 1200
    actiuni = list(session.scalars(select(Jurnal.actiune).where(Jurnal.actiune == "EXPORT_PROPUNERE_CASARE")))
    assert actiuni == ["EXPORT_PROPUNERE_CASARE"]
    pc.anuleaza(session, OPERATOR, p.id, "greșit")
    with pytest.raises(EroareValidare):
        exporta_propunere(session, CONSULTARE, p.id)

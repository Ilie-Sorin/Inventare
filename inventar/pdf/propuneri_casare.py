"""Lista de propuneri de casare: A4 portret, după modelele din docs/exemple (Propuneri scoatere din funcțiune).

Antetul cu cele două sigle și subsolul cu adresa apar doar pe prima pagină, ca în modelul Word
(antet de primă pagină). Pe mai multe pagini se adaugă „Pagina X din Y”, iar capul de tabel se repetă.
"""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from inventar.formatare import data as data_ro
from inventar.formatare import suma
from inventar.pdf.comun import (FONT, FONT_BOLD, FONT_BOLD_ITALIC, FONT_ING, FONT_ING_BOLD, canvas_numerotat,
                                inregistreaza_fonturi)

TITLURI = {
    "MF": ["LISTĂ PROPUNERI SCOATERE DIN FUNCȚIUNE MIJLOACE FIXE"],
    "OI": ["Listă de propuneri", "de declasare a unor bunuri materiale de natura Obiectelor de Inventar"],
}
CALITATI = {"PRESEDINTE": "Președinte", "SECRETAR": "Secretar", "MEMBRU": "Membri"}
LATIME = 540  # tabelul din model trece de marginile textului; păstrăm aceeași lățime
MARGINE = (A4[0] - LATIME) / 2


@dataclass
class RandPdf:
    denumire: str
    nr_inventar: str
    um: str
    pret: Decimal
    amortizare: Decimal | None
    an_pif: int | None
    detalii: str = ""  # echipament, seria


@dataclass
class DocumentPropunere:
    categorie: str
    numar: int
    data: date
    ciorna: bool
    antet: list[str]
    subsol: list[str]
    sigla_stanga: Path | None
    sigla_dreapta: Path | None
    sef_administratie: str
    membri: list[dict]  # {"nume", "calitate"}, în ordinea comisiei
    randuri: list[RandPdf] = field(default_factory=list)
    # Opțional: aceleași rânduri grupate pe tipuri de bunuri, cu subtotal pe fiecare tip.
    grupuri: list[tuple[str, list[RandPdf]]] | None = None


def _stiluri() -> dict[str, ParagraphStyle]:
    baza = ParagraphStyle("baza", fontName=FONT, fontSize=9, leading=11)
    return {
        "antet1": ParagraphStyle("antet1", parent=baza, fontName=FONT_BOLD, fontSize=12, leading=16),
        "antet": ParagraphStyle("antet", parent=baza, fontName=FONT_BOLD, fontSize=8.5, leading=12),
        "nr": ParagraphStyle("nr", parent=baza, alignment=TA_RIGHT, fontSize=9.5),
        "titlu": ParagraphStyle("titlu", parent=baza, fontName=FONT_BOLD, fontSize=12, leading=16,
                                alignment=TA_CENTER),
        "celula": ParagraphStyle("celula", parent=baza, fontName=FONT_ING, fontSize=8, leading=9.5),
        "cap": ParagraphStyle("cap", parent=baza, fontName=FONT_ING_BOLD, fontSize=7.5, leading=9,
                              alignment=TA_CENTER),
        "sef": ParagraphStyle("sef", parent=baza, fontName=FONT_BOLD, fontSize=10, leftIndent=36),
        "nume_sef": ParagraphStyle("nume_sef", parent=baza, fontSize=9.5, leftIndent=36),
        "comisie": ParagraphStyle("comisie", parent=baza, fontSize=9.5, leading=13),
    }


def _imagine(cale: Path | None, latime: float, inaltime: float) -> Image | str:
    """Sigla încape în caseta dată, cu proporțiile păstrate."""
    if not cale or not cale.exists():
        return ""
    w, h = ImageReader(str(cale)).getSize()
    scara = min(latime / w, inaltime / h)
    return Image(str(cale), width=w * scara, height=h * scara)


def _antet(doc: DocumentPropunere, s: dict) -> Table:
    randuri = [r for r in doc.antet]
    text = [Paragraph(escape(r), s["antet1"] if i == 0 else s["antet"]) for i, r in enumerate(randuri)]
    tabel = Table([[_imagine(doc.sigla_stanga, 66, 66), text, _imagine(doc.sigla_dreapta, 150, 52)]],
                  colWidths=[78, 290, 172])
    tabel.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("VALIGN", (1, 0), (1, 0), "BOTTOM"),
        ("ALIGN", (2, 0), (2, 0), "RIGHT"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    return tabel


def _tabel(doc: DocumentPropunere, s: dict) -> Table:
    mf = doc.categorie == "MF"
    # Rândurile capului de tabel sunt rupte explicit, ca în model (coloanele sunt înguste).
    cap = ["Nr.<br/>crt.", "Denumire produs", "Nr. Inv.", "U.M.", "Preț<br/>unitar", "Canti-<br/>tatea",
           "Valoa-<br/>rea"]
    cap += ["Amortizare<br/>calculată", "Anul<br/>punerii în<br/>funcțiune"] if mf else ["Anul punerii<br/>în funcțiune"]
    # Lățimile coloanelor din modelele Word (în twips), aduse la lățimea tabelului.
    twips = [472, 4206, 851, 567, 850, 688, 1013, 1073, 1086] if mf else [567, 4111, 851, 567, 850, 688, 1155, 1276]
    latimi = [t * LATIME / sum(twips) for t in twips]

    def rand_bun(i: int, r: RandPdf) -> list:
        denumire = escape(r.denumire)
        if r.detalii:
            denumire += f"<br/><font size='6.5'><i>{escape(r.detalii)}</i></font>"
        rand = [str(i), Paragraph(denumire, s["celula"]), r.nr_inventar, r.um,
                suma(r.pret, separator_mii=False), "1", suma(r.pret, separator_mii=False)]
        if mf:
            rand.append(suma(r.amortizare, separator_mii=False))
        rand.append(str(r.an_pif) if r.an_pif else "")
        return rand

    def rand_total(eticheta: str, randuri: list[RandPdf]) -> list:
        total = suma(sum((r.pret for r in randuri), Decimal(0)), separator_mii=False)
        if mf:
            amortizare = sum((r.amortizare or Decimal(0) for r in randuri), Decimal(0))
            return ["", eticheta, "", "", "", "", total, suma(amortizare, separator_mii=False), ""]
        return ["", eticheta, "", "", "", "", total, ""]

    date_tabel: list = [[Paragraph(c, s["cap"]) for c in cap]]
    stil_grupuri: list = []
    if doc.grupuri:
        i = 0
        for nume, randuri in doc.grupuri:
            n = len(date_tabel)
            date_tabel.append([nume] + [""] * (len(cap) - 1))
            stil_grupuri += [("SPAN", (0, n), (-1, n)), ("ALIGN", (0, n), (-1, n), "LEFT"),
                             ("FONT", (0, n), (-1, n), FONT_ING_BOLD, 8.5),
                             ("BACKGROUND", (0, n), (-1, n), colors.HexColor("#fafafa"))]
            for r in randuri:
                i += 1
                date_tabel.append(rand_bun(i, r))
            n = len(date_tabel)
            date_tabel.append(rand_total(f"Total {nume}", randuri))
            stil_grupuri += [("FONT", (0, n), (-1, n), FONT_ING_BOLD, 8)]
    else:
        date_tabel += [rand_bun(i, r) for i, r in enumerate(doc.randuri, start=1)]
    date_tabel.append(rand_total("TOTAL", doc.randuri))

    stil = [
        ("FONT", (0, 1), (-1, -1), FONT_ING, 8), ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#9a9a9a")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f2f2f2")),
        ("ALIGN", (0, 1), (0, -1), "RIGHT"), ("FONT", (0, 1), (0, -2), FONT_ING_BOLD, 8),
        ("ALIGN", (2, 1), (2, -1), "RIGHT"), ("ALIGN", (4, 1), (6, -1), "RIGHT"),
        ("ALIGN", (-1, 1), (-1, -1), "CENTER"),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f2f2f2")),
        ("FONT", (0, -1), (-1, -1), FONT_ING_BOLD, 8.5),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]
    if mf:
        stil += [("ALIGN", (7, 1), (7, -1), "RIGHT"), ("ALIGN", (1, -1), (1, -1), "CENTER")]
    else:
        # Ca în modelul OI: „TOTAL” aliniat la dreapta peste coloanele 1–5, totalul cursiv.
        stil += [("SPAN", (1, -1), (5, -1)), ("ALIGN", (1, -1), (5, -1), "RIGHT"),
                 ("FONT", (1, -1), (5, -1), FONT_ING, 8.5), ("FONT", (6, -1), (6, -1), FONT_BOLD_ITALIC, 8.5)]
    tabel = Table(date_tabel, colWidths=latimi, repeatRows=1)
    tabel.setStyle(TableStyle(stil + stil_grupuri))
    return tabel


def _semnaturi(doc: DocumentPropunere, s: dict) -> KeepTogether:
    linie, linie_comisie = "_" * 30, "_" * 22
    elemente: list = [Spacer(1, 18), Paragraph("ȘEF ADMINISTRAȚIE,", s["sef"])]
    if doc.sef_administratie:
        elemente.append(Paragraph(escape(doc.sef_administratie), s["nume_sef"]))
    elemente += [Spacer(1, 14), Paragraph(linie, s["nume_sef"]), Spacer(1, 22)]

    randuri, eticheta_anterioara = [], None
    for m in doc.membri:
        eticheta = CALITATI.get(m["calitate"], "")
        randuri.append([eticheta if eticheta != eticheta_anterioara else "", m["nume"], linie_comisie])
        eticheta_anterioara = eticheta
    if not randuri:  # fără comisie: rămân titlurile, de completat de mână
        randuri = [[eticheta, "", linie_comisie] for eticheta in CALITATI.values()]
    comisie = Table([[Paragraph(escape(c), s["comisie"]) for c in r] for r in randuri],
                    colWidths=[75, 180, 135], hAlign="LEFT", rowHeights=26)
    comisie.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "BOTTOM")]))
    exterior = Table([["", comisie]], colWidths=[150, 390], hAlign="LEFT")
    exterior.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    elemente.append(exterior)
    return KeepTogether(elemente)


def deseneaza_propunere(doc: DocumentPropunere) -> bytes:
    inregistreaza_fonturi()
    s = _stiluri()
    titlu_pdf = f"{' '.join(TITLURI[doc.categorie])} nr. {doc.numar} din {data_ro(doc.data)}"

    def subsol(c: Canvas, numar: int, total: int) -> None:
        if numar == 1 and doc.subsol:
            c.setFont(FONT, 8)
            y = 34 + 10 * (len(doc.subsol) - 1)
            for rand in doc.subsol:
                c.drawString(A4[0] * 0.585, y, rand)
                y -= 10
        if total > 1:
            c.setFont(FONT, 7.5)
            c.drawString(MARGINE, 18, f"Pagina {numar} din {total}")

    continut = BytesIO()
    sablon = SimpleDocTemplate(continut, pagesize=A4, leftMargin=MARGINE, rightMargin=MARGINE, topMargin=30,
                               bottomMargin=40 + 10 * max(len(doc.subsol), 1), title=titlu_pdf)
    nr = "Nr. ____ / ______________"
    if doc.ciorna:
        nr = f"<font color='#b00000'>CIORNĂ — propunerea nr. {doc.numar} nu este finalizată</font>&nbsp;&nbsp;&nbsp;" + nr
    poveste: list = [_antet(doc, s), Spacer(1, 18), Paragraph(nr, s["nr"]), Spacer(1, 22)]
    poveste += [Paragraph(escape(r), s["titlu"]) for r in TITLURI[doc.categorie]]
    poveste += [Spacer(1, 14), _tabel(doc, s), _semnaturi(doc, s)]
    sablon.build(poveste, canvasmaker=canvas_numerotat(subsol))
    return continut.getvalue()

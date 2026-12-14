"""Situația bunurilor la o dată, fișa bunului și datele lui proprii (tip, echipament, serie)."""
import json
from datetime import date
from io import BytesIO

from flask import Blueprint, flash, redirect, render_template, request, send_file, url_for
from flask_login import login_required
from flask_wtf import FlaskForm
from flask_wtf.file import FileAllowed, FileField, FileRequired
from sqlalchemy import func, or_, select
from wtforms import SubmitField

from inventar.domain import date_bunuri
from inventar.domain.comun import EroareValidare
from inventar.domain.incadrare import incadrari_la
from inventar.domain.stoc import detinatori_la, ultimele_miscari
from inventar.extensions import db
from inventar.importuri import date_bunuri as import_date_bunuri
from inventar.models import Activitate, Bun, Cont, Document, LinieDocument, Locatie, Persoana, TipBun
from inventar.web import actor_curent, arata_eroare, rol_necesar
from inventar.web.formulare import optiuni

bp = Blueprint("bunuri", __name__)

PE_PAGINA = 100
STARI = {"la_persoane": "La persoane", "nerepartizate": "Nerepartizate", "iesite": "Ieșite", "toate": "Toate"}


@bp.route("/bunuri")
@login_required
def situatie():
    f = request.args
    data = f.get("data", type=date.fromisoformat) or date.today()
    stare = f.get("stare") if f.get("stare") in STARI else "la_persoane"
    pagina = max(f.get("pagina", 1, type=int), 1)

    miscari = ultimele_miscari(data)
    incadrari = incadrari_la(data).subquery()
    interogare = (
        select(Bun, Persoana, Locatie.denumire, Activitate.denumire)
        .join(Cont, Cont.id == Bun.cont_id)
        .outerjoin(miscari, miscari.c.bun_id == Bun.id)
        .outerjoin(Persoana, Persoana.id == miscari.c.persoana_id)
        .outerjoin(incadrari, incadrari.c.persoana_id == miscari.c.persoana_id)
        .outerjoin(Locatie, Locatie.id == incadrari.c.locatie_id)
        .outerjoin(Activitate, Activitate.id == incadrari.c.activitate_id)
    )
    if stare == "la_persoane":
        interogare = interogare.where(miscari.c.persoana_id.is_not(None))
    elif stare == "nerepartizate":
        interogare = interogare.where(miscari.c.bun_id.is_(None))
    elif stare == "iesite":
        interogare = interogare.where(miscari.c.bun_id.is_not(None), miscari.c.persoana_id.is_(None))
    if f.get("locatie_id", type=int):
        interogare = interogare.where(incadrari.c.locatie_id == f.get("locatie_id", type=int))
    if f.get("activitate_id", type=int):
        interogare = interogare.where(incadrari.c.activitate_id == f.get("activitate_id", type=int))
    if f.get("persoana_id", type=int):
        interogare = interogare.where(miscari.c.persoana_id == f.get("persoana_id", type=int))
    if f.get("categorie") in ("MF", "OI"):
        interogare = interogare.where(Bun.categorie == f.get("categorie"))
    if f.get("sintetic"):
        interogare = interogare.where(Cont.sintetic == f.get("sintetic"))
    tip_id = f.get("tip_id", type=int)
    if tip_id is not None and f.get("tip_id") != "":
        interogare = interogare.where(Bun.tip_id == tip_id if tip_id else Bun.tip_id.is_(None))
    if f.get("q", "").strip():
        text = f.get("q").strip()
        interogare = interogare.where(or_(
            Bun.nr_inventar == text, Bun.denumire.ilike(f"%{text}%"), Bun.echipament.ilike(f"%{text}%"),
            Bun.serie.ilike(f"%{text}%"), Bun.serie_proprie.ilike(f"%{text}%"),
        ))

    filtrate = interogare.subquery()
    numar, valoare = db.session.execute(select(func.count(), func.coalesce(func.sum(filtrate.c.pret), 0))).one()
    randuri = db.session.execute(
        interogare.order_by(Persoana.nume, Bun.categorie, Cont.simbol, Bun.nr_inventar)
        .limit(PE_PAGINA).offset((pagina - 1) * PE_PAGINA)
    ).all()
    return render_template(
        "bunuri/situatie.html", randuri=randuri, numar=numar, valoare=valoare, data=data, stare=stare,
        stari=STARI, filtre=f, pagina=pagina, pagini=max((numar + PE_PAGINA - 1) // PE_PAGINA, 1),
        locatii=optiuni(Locatie, doar_active=False), activitati=optiuni(Activitate, doar_active=False),
        tipuri=optiuni(TipBun, doar_active=False),
        persoane=[(p.id, p.nume) for p in db.session.scalars(select(Persoana).order_by(Persoana.nume))],
        sintetice=list(db.session.scalars(select(Cont.sintetic).distinct().order_by(Cont.sintetic))),
    )


@bp.route("/bunuri/<int:bun_id>")
@login_required
def fisa(bun_id: int):
    bun = db.get_or_404(Bun, bun_id)
    azi = date.today()
    detinatori = detinatori_la(db.session, azi, [bun.id])
    detinator = db.session.get(Persoana, detinatori[bun.id]) if detinatori.get(bun.id) else None
    stare = "nerepartizat" if bun.id not in detinatori else ("iesit" if detinator is None else "la_persoana")
    istoric = db.session.execute(
        select(LinieDocument, Document).join(Document, Document.id == LinieDocument.document_id)
        .where(LinieDocument.bun_id == bun.id).order_by(Document.data, Document.id)
    ).all()
    return render_template("bunuri/fisa.html", bun=bun, detinator=detinator, stare=stare, istoric=istoric, azi=azi,
                           tipuri=optiuni(TipBun, curent_id=bun.tip_id))


@bp.route("/bunuri/<int:bun_id>/date-proprii", methods=["POST"])
@rol_necesar("OPERATOR")
def salveaza_date_proprii(bun_id: int):
    try:
        date_bunuri.modifica(db.session, actor_curent(), bun_id, request.form.get("tip_id", type=int),
                             request.form.get("echipament"), request.form.get("serie_proprie"))
    except EroareValidare as e:
        arata_eroare(e)
    else:
        flash("Datele proprii ale bunului au fost salvate.", "success")
    return redirect(url_for(".fisa", bun_id=bun_id))


class FormularDateBunuri(FlaskForm):
    fisier = FileField("Fișierul Excel completat (.xlsx)",
                       validators=[FileRequired("Alegeți un fișier."), FileAllowed(["xlsx"], "Doar fișiere .xlsx.")])
    trimite = SubmitField("Încarcă și compară")


@bp.route("/bunuri/date-proprii")
@login_required
def date_proprii():
    return render_template("bunuri/date_proprii.html", form=FormularDateBunuri(), analiza=None)


@bp.route("/bunuri/date-proprii/export.xlsx")
@login_required
def date_proprii_export():
    continut = import_date_bunuri.exporta(db.session, actor_curent(), include_iesite=request.args.get("iesite") == "1")
    return send_file(BytesIO(continut), as_attachment=True, download_name=f"bunuri_tip_serie_{date.today():%Y-%m-%d}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/bunuri/date-proprii/previzualizare", methods=["POST"])
@rol_necesar("OPERATOR")
def date_proprii_previzualizare():
    form = FormularDateBunuri()
    if not form.validate_on_submit():
        return render_template("bunuri/date_proprii.html", form=form, analiza=None)
    try:
        analiza = import_date_bunuri.analizeaza(db.session, actor_curent(), form.fisier.data.read())
    except EroareValidare as e:
        arata_eroare(e)
        return render_template("bunuri/date_proprii.html", form=form, analiza=None)
    # Fișierul nu se păstrează: la confirmare se trimit valorile noi, care se reverifică.
    schimbari = json.dumps({s.bun_id: [s.nou.tip_id, s.nou.echipament, s.nou.serie_proprie]
                            for s in analiza.schimbari}, ensure_ascii=False)
    return render_template("bunuri/date_proprii.html", form=FormularDateBunuri(), analiza=analiza,
                           schimbari=schimbari)


@bp.route("/bunuri/date-proprii/aplicare", methods=["POST"])
@rol_necesar("OPERATOR")
def date_proprii_aplicare():
    try:
        schimbari = {
            int(k): date_bunuri.DateProprii(int(v[0]) if v[0] else None, v[1] and str(v[1]), v[2] and str(v[2]))
            for k, v in json.loads(request.form.get("schimbari", "{}")).items()
        }
    except (ValueError, TypeError, AttributeError, IndexError):
        flash("Datele de confirmare nu sunt valide; încărcați din nou fișierul.", "danger")
        return redirect(url_for(".date_proprii"))
    try:
        n = import_date_bunuri.aplica(db.session, actor_curent(), schimbari)
    except EroareValidare as e:
        arata_eroare(e)
        return redirect(url_for(".date_proprii"))
    flash(f"Bunuri actualizate: {n}.", "success")
    return redirect(url_for(".situatie"))

"""Propunerile de casare: listă, ciornă (alegerea bunurilor), finalizare, anulare, PDF, Excel."""
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from flask import Blueprint, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import login_required
from flask_wtf import FlaskForm
from sqlalchemy import func, select
from wtforms import DateField, SelectField, SubmitField, TextAreaField
from wtforms.validators import DataRequired, Optional

from inventar import tiparire_propunere
from inventar.domain import propuneri_casare as pc
from inventar.domain.comun import EroareValidare
from inventar.extensions import db
from inventar.models import CATEGORII, STARI_PROPUNERE, LiniePropunereCasare, Persoana, PropunereCasare
from inventar.web import actor_curent, arata_eroare, rol_necesar
from inventar.web.formulare import OBLIGATORIU

bp = Blueprint("propuneri", __name__)

DENUMIRI_CATEGORIE = {"MF": "Mijloace fixe", "OI": "Obiecte de inventar"}
DENUMIRI_STARE = {"CIORNA": "ciornă", "FINALIZATA": "finalizată", "ANULATA": "anulată"}


@bp.app_context_processor
def denumiri():
    return {"DENUMIRI_STARE_PROPUNERE": DENUMIRI_STARE}


class FormularPropunere(FlaskForm):
    data = DateField("Data", validators=[DataRequired(OBLIGATORIU)], default=date.today)
    categorie = SelectField("Categoria", choices=list(DENUMIRI_CATEGORIE.items()))
    explicatie = TextAreaField("Explicație (opțional)", validators=[Optional()], render_kw={"rows": 2})
    trimite = SubmitField("Creează ciorna")


@bp.route("/propuneri-casare")
@login_required
def lista():
    categorie = request.args.get("categorie") if request.args.get("categorie") in CATEGORII else None
    stare = request.args.get("stare") if request.args.get("stare") in STARI_PROPUNERE else None
    interogare = (select(PropunereCasare, func.count(LiniePropunereCasare.id))
                  .outerjoin(LiniePropunereCasare).group_by(PropunereCasare.id)
                  .order_by(PropunereCasare.data.desc(), PropunereCasare.id.desc()))
    if categorie:
        interogare = interogare.where(PropunereCasare.categorie == categorie)
    if stare:
        interogare = interogare.where(PropunereCasare.stare == stare)
    return render_template("propuneri/lista.html", propuneri=db.session.execute(interogare).all(),
                           categorie=categorie, stare=stare, categorii=DENUMIRI_CATEGORIE)


@bp.route("/propuneri-casare/nou", methods=["GET", "POST"])
@rol_necesar("OPERATOR")
def nou():
    form = FormularPropunere()
    if form.validate_on_submit():
        try:
            p = pc.creeaza(db.session, actor_curent(), form.data.data, form.categorie.data, form.explicatie.data)
        except EroareValidare as e:
            arata_eroare(e)
        else:
            return redirect(url_for(".detalii", propunere_id=p.id))
    return render_template("propuneri/nou.html", form=form)


@bp.route("/propuneri-casare/<int:propunere_id>")
@login_required
def detalii(propunere_id: int):
    propunere = db.get_or_404(PropunereCasare, propunere_id)
    randuri = pc.randuri(db.session, propunere)
    sef, membri = pc.semnatari(db.session, propunere)
    gestiuni = []
    if propunere.stare == "CIORNA":
        gestiuni = db.session.scalars(select(Persoana).where(Persoana.activ.is_(True)).order_by(Persoana.nume)).all()
    return render_template(
        "propuneri/detalii.html", propunere=propunere, randuri=randuri, sef=sef, membri=membri, gestiuni=gestiuni,
        categorii=DENUMIRI_CATEGORIE, total=sum((r.pret for r in randuri), Decimal(0)),
        total_amortizare=sum((r.amortizare or Decimal(0) for r in randuri), Decimal(0)),
    )


@bp.route("/propuneri-casare/<int:propunere_id>/gestiune")
@rol_necesar("OPERATOR")
def bunuri_gestiune(propunere_id: int):
    """Fragment htmx: bunurile gestiunii alese, cu căsuțe de bifat."""
    propunere = db.get_or_404(PropunereCasare, propunere_id)
    persoana_id = request.args.get("persoana_id", type=int)
    bunuri = pc.bunuri_gestiunii(db.session, propunere, persoana_id) if persoana_id else []
    return render_template("propuneri/_bunuri_gestiune.html", propunere=propunere, bunuri=bunuri,
                           persoana_id=persoana_id)


def _inapoi(propunere_id: int):
    return redirect(url_for(".detalii", propunere_id=propunere_id))


@bp.route("/propuneri-casare/<int:propunere_id>/adauga", methods=["POST"])
@rol_necesar("OPERATOR")
def adauga(propunere_id: int):
    try:
        if "numere" in request.form:
            numar = pc.adauga_dupa_numere(db.session, actor_curent(), propunere_id, request.form["numere"])
        else:
            ids = request.form.getlist("bun_id", type=int)
            if not ids:
                raise EroareValidare("Nu ați bifat niciun bun.")
            numar = pc.adauga_bunuri(db.session, actor_curent(), propunere_id, ids)
    except EroareValidare as e:
        arata_eroare(e)
    else:
        flash(f"Bunuri adăugate: {numar}.", "success")
    return _inapoi(propunere_id)


@bp.route("/propuneri-casare/<int:propunere_id>/elimina/<int:bun_id>", methods=["POST"])
@rol_necesar("OPERATOR")
def elimina(propunere_id: int, bun_id: int):
    try:
        pc.elimina_bun(db.session, actor_curent(), propunere_id, bun_id)
    except EroareValidare as e:
        arata_eroare(e)
    return _inapoi(propunere_id)


@bp.route("/propuneri-casare/<int:propunere_id>/finalizeaza", methods=["POST"])
@rol_necesar("OPERATOR")
def finalizeaza(propunere_id: int):
    try:
        pc.finalizeaza(db.session, actor_curent(), propunere_id)
    except EroareValidare as e:
        arata_eroare(e)
    else:
        flash("Propunerea a fost finalizată.", "success")
    return _inapoi(propunere_id)


@bp.route("/propuneri-casare/<int:propunere_id>/anuleaza", methods=["POST"])
@rol_necesar("OPERATOR")
def anuleaza(propunere_id: int):
    try:
        pc.anuleaza(db.session, actor_curent(), propunere_id, request.form.get("motiv", ""))
    except EroareValidare as e:
        arata_eroare(e)
    else:
        flash("Propunerea a fost anulată.", "success")
    return _inapoi(propunere_id)


@bp.route("/propuneri-casare/<int:propunere_id>/pdf")
@login_required
def pdf(propunere_id: int):
    try:
        nume, continut = tiparire_propunere.tipareste_propunere(db.session, actor_curent(), propunere_id,
                                                                Path(current_app.instance_path),
                                                                pe_tipuri=request.args.get("tipuri") == "1")
    except EroareValidare as e:
        arata_eroare(e)
        return _inapoi(propunere_id)
    return send_file(BytesIO(continut), mimetype="application/pdf", download_name=nume, as_attachment=False)


@bp.route("/propuneri-casare/<int:propunere_id>/excel")
@login_required
def excel(propunere_id: int):
    try:
        nume, continut = tiparire_propunere.exporta_propunere(db.session, actor_curent(), propunere_id,
                                                              pe_tipuri=request.args.get("tipuri") == "1")
    except EroareValidare as e:
        arata_eroare(e)
        return _inapoi(propunere_id)
    return send_file(BytesIO(continut), download_name=nume, as_attachment=True,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

"""Santé — les pas, les exercices et le poids de la montre (/sante).

Demande du propriétaire (25/12/2026) : « connecter l'app à Samsung Health ».
Le chemin : la montre → Samsung Health → Santé Connect (le carnet de santé
d'Android) → l'app Android (SantePlugin.kt) → `POST /sante/synchro`. Un site
web n'a pas le droit d'y lire : la connexion ne se fait que dans l'app
Android, mais ce qu'elle a envoyé se voit partout.

Règles (détail dans core/sante.py) :
  - rien n'est accepté sans l'accord enregistré par `/sante/lier` (409) ;
  - un exercice est proposé, puis ajouté au cardio ou ignoré par un geste ;
  - le poids ne se recopie que s'il a été coché, et n'écrase jamais une
    pesée saisie ;
  - rien de tout cela n'est envoyé au coach IA ni aux publicités.
"""
import logging

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from core.data import (
    SanteIndisponible, append_exo_rows, delete_body_weight, delete_exo_rows, delier_montre,
    effacer_sante, enregistrer_exercices_sante, enregistrer_jours_sante, get_hist, get_profile,
    heures_des_series,
    lier_montre, lire_liaison, list_body_weight, list_exercices_sante, list_jours_sante,
    marquer_exercice_sante, noter_synchro, upsert_body_weight, _uid,
)
from core.dates import today_paris
from core.limiter import limiter
from core.partage import verrou
from core.poids_profil import suivre_la_derniere_pesee
from core.sante import (
    a_enregistrer, a_proposer, est_la_ligne, lire_exercices, lire_pas, lire_pesees,
    ligne_historique, quand, resume_pas,
)
from core.sante_muscu import jours_utiles, reconnues

logger = logging.getLogger(__name__)

bp = Blueprint("sante", __name__)


def _erreur(quoi: str, e: Exception):
    logger.error("sante %s FAILED: %s", quoi, e)
    return render_template("error.html", code=503,
                           message="Ça n'a pas marché, rien n'est perdu. Réessaie dans un instant."), 503


def _en_attente(exercices: list) -> tuple[list, dict]:
    """(exercices à proposer, {id: (date, séance)} de la musculation reconnue)."""
    if not exercices:
        return [], {}
    muscu = reconnues(exercices, heures_des_series(jours_utiles(exercices)))
    return [e for e in a_proposer(exercices, get_hist()) if e["id"] not in muscu], muscu


@bp.route("/sante")
def index():
    contexte = {"dispo": True, "liaison": None, "pas": None, "proposes": []}
    try:
        liaison = lire_liaison()
        exercices, jours = list_exercices_sante(), list_jours_sante()
        proposes, muscu = _en_attente(exercices)
        contexte.update(
            liaison=liaison, pas=resume_pas(jours, today_paris()), proposes=proposes,
            muscu=max(muscu.values(), default=None),
            synchro=quand((liaison or {}).get("synchro_le")),
            donnees=bool(liaison or exercices or jours))
    except SanteIndisponible:
        contexte["dispo"] = False
    return render_template("sante.html", active="plus", **contexte)


@bp.route("/sante/lier", methods=["POST"])
@limiter.limit("20 per hour")
def lier():
    """L'accord, donné dans l'app après l'autorisation d'Android."""
    corps = request.get_json(silent=True) or {}
    if corps.get("accord") is not True:
        return jsonify(ok=False, error="accord"), 400
    try:
        lier_montre(corps.get("poids") is True)
    except SanteIndisponible:
        return jsonify(ok=False, error="indisponible"), 503
    return jsonify(ok=True)


def _recopier_pesees(pesees: list, jours: dict) -> int:
    """Ajoute à la courbe les pesées des jours qui n'en ont pas. Une pesée
    déjà recopiée puis supprimée ne revient pas."""
    saisies = {p["date"] for p in list_body_weight(limit=400)}
    nouvelles = [p for p in pesees
                 if p["date"] not in saisies and not jours.get(p["date"], {}).get("poids_kg")]
    if nouvelles:
        # La trace d'abord : si la suite échoue, il manque une pesée, au lieu
        # d'une pesée que « tout effacer » ne saurait pas reconnaître.
        enregistrer_jours_sante(nouvelles)
        for p in nouvelles:
            upsert_body_weight(p["date"], p["poids_kg"])
        suivre_la_derniere_pesee()
    return len(nouvelles)


@bp.route("/sante/synchro", methods=["POST"])
@limiter.limit("60 per hour")
def synchro():
    """Reçoit ce que le téléphone a lu. Tout est revérifié ici."""
    corps = request.get_json(silent=True)
    if not isinstance(corps, dict):
        return jsonify(ok=False, error="format"), 400
    try:
        with verrou("sante", _uid()):
            liaison = lire_liaison()
            if not liaison:
                return jsonify(ok=False, error="non_lie"), 409
            aujourdhui = today_paris()
            jours = {str(j["date"])[:10]: j for j in list_jours_sante()}
            pas = [p for p in lire_pas(corps.get("pas"), aujourdhui)
                   if jours.get(p["date"], {}).get("pas") != p["pas"]]
            enregistrer_jours_sante(pas)
            connus = list_exercices_sante()
            ecrits = a_enregistrer(lire_exercices(corps.get("exercices"), aujourdhui), connus)
            enregistrer_exercices_sante(ecrits)
            pesees = (_recopier_pesees(lire_pesees(corps.get("pesees"), aujourdhui), jours)
                      if liaison.get("poids") else 0)
            noter_synchro()
            anciens = {c["source_id"] for c in connus}
            nouveaux = 0
            if any(e["source_id"] not in anciens for e in ecrits):
                nouveaux = sum(1 for p in _en_attente(list_exercices_sante())[0]
                               if p["source_id"] not in anciens)
    except SanteIndisponible:
        return jsonify(ok=False, error="indisponible"), 503
    except Exception as e:
        logger.error("sante synchro FAILED: %s", e)
        return jsonify(ok=False, error="serveur"), 503
    return jsonify(ok=True, nouveaux=nouveaux, pesees=pesees, change=bool(pas or ecrits or pesees))


def _ajouter(choisis) -> None:
    """Ajoute au cardio les exercices proposés que `choisis` retient. La liste
    est relue sous verrou : un double appui n'ajoute pas deux fois."""
    with verrou("sante", _uid()):
        a_faire = [e for e in _en_attente(list_exercices_sante())[0] if choisis(e)]
        poids = (get_profile() or {}).get("poids_kg") if a_faire else 0
        for ex in reversed(a_faire):        # du plus ancien au plus récent
            ligne = ligne_historique(ex, poids)
            serie = append_exo_rows(ligne["Date"], ligne["Séance"], ligne["Exercice"], [ligne])
            marquer_exercice_sante(ex["id"], "ajoute", serie)


@bp.route("/sante/exercices/<int:exercice_id>/ajouter", methods=["POST"])
@limiter.limit("60 per minute")
def ajouter(exercice_id):
    try:
        _ajouter(lambda e: e["id"] == exercice_id)
    except Exception as e:
        return _erreur("ajouter", e)
    return redirect(url_for("sante.index") + "#exercices")


@bp.route("/sante/exercices/ajouter-tout", methods=["POST"])
@limiter.limit("10 per minute")
def ajouter_tout():
    try:
        _ajouter(lambda e: True)
    except Exception as e:
        return _erreur("ajouter_tout", e)
    return redirect(url_for("sante.index") + "#exercices")


@bp.route("/sante/exercices/<int:exercice_id>/ignorer", methods=["POST"])
@limiter.limit("60 per minute")
def ignorer(exercice_id):
    try:
        with verrou("sante", _uid()):
            if any(e["id"] == exercice_id and e["etat"] == "propose" for e in list_exercices_sante()):
                marquer_exercice_sante(exercice_id, "ignore")
    except Exception as e:
        return _erreur("ignorer", e)
    return redirect(url_for("sante.index") + "#exercices")


def _tout_effacer() -> None:
    """Retire tout ce qui est venu de la montre, y compris les cardios et les
    pesées qu'elle a ajoutés. Une ligne modifiée depuis reste : elle n'est
    plus celle de la montre."""
    historique = get_hist()
    for ex in list_exercices_sante():
        ligne = next((r for r in historique if est_la_ligne(r, ex)), None)
        if ligne:
            delete_exo_rows(ligne["Date"], ligne["Séance"], ligne["Exercice"], serie=ligne["Série"])
    saisies = {p["date"]: p["poids_kg"] for p in list_body_weight(limit=400)}
    recopiees = [j for j in list_jours_sante() if j.get("poids_kg")
                 and abs(saisies.get(str(j["date"])[:10], 0) - float(j["poids_kg"])) < 0.05]
    for j in recopiees:
        delete_body_weight(str(j["date"])[:10])
    if recopiees:
        suivre_la_derniere_pesee()
    effacer_sante()


@bp.route("/sante/deconnecter", methods=["POST"])
@limiter.limit("10 per minute")
def deconnecter():
    try:
        with verrou("sante", _uid()):
            if request.form.get("effacer") == "1":
                _tout_effacer()
            else:
                delier_montre()
    except Exception as e:
        return _erreur("deconnecter", e)
    return redirect(url_for("sante.index"))

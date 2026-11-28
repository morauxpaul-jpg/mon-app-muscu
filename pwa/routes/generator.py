"""Blueprint générateur de programme IA — feature VIP.

Flow :
  GET  /generator           : formulaire (objectif, niveau, fréquence, matériel,
                              contraintes, durée). VIP only (paywall sinon).
  POST /generator/generate  : construit un prompt structuré et lance l'appel à
                              Claude EN TÂCHE DE FOND (core/taches_ia.py) ; répond
                              le programme si l'IA finit en 2 s, sinon 202 + un
                              identifiant de tâche.
  GET  /generator/tache/<id>: état de la tâche — 202 tant qu'elle tourne, puis le
                              programme parsé et validé (ou l'erreur).
  POST /generator/apply     : re-valide le programme reçu et l'enregistre via
                              save_prog (même chemin sûr que l'import).

Anti-coût : quota quotidien (events `program_generated`) + backstop Flask-Limiter.
Le parseur `parse_and_validate` est une fonction PURE (sans I/O) → testable.
"""
import json
import logging

from flask import Blueprint, current_app, render_template, request, jsonify, redirect, url_for, g

from core.data import get_prog, save_prog_body
from core.programmes_dossiers import ajouter_a_cote, refus_ajout, remplacer_programme_en_cours
from core.programme_entrees import MAX_SEANCES
from core.dates import DAYS_FR, today_paris_str
from core.db import _env
from core import db as core_db
from core.limiter import limiter
from core.analytics import compter, track, paywall
from core.exercises_data import EXERCISES_INFO
from core.muscu import MUSCLE_LIST
from core import ia, taches_ia

logger = logging.getLogger(__name__)

bp = Blueprint("generator", __name__)

MODEL = ia.MODEL
# Le programme en JSON, plus la place de réfléchir à l'effort « medium »
# (core/ia.py). Sous Haiku 4.5 : 2 600, sans réflexion et avec un découpage
# plus court du même texte.
MAX_TOKENS = 12000
TIMEOUT_IA = 90  # s : au-delà, l'appel est abandonné (la tâche rend une erreur)
WEEKLY_GEN_QUOTA = 3  # générations / semaine glissante (7 j) / VIP — protège le coût API

_MUSCLES_SET = {m.lower() for m in MUSCLE_LIST}

OBJECTIFS = ["Prise de masse", "Force", "Sèche / perte de gras", "Endurance", "Remise en forme"]
NIVEAUX = ["Débutant", "Intermédiaire", "Avancé"]
LIEUX = ["Salle de sport", "Maison (haltères)", "Maison (poids du corps)"]

# Activités cardio proposées — alignées sur routes.cardio.ACTIVITES (le formulaire
# /cardio et l'historique « CARDIO:Type » utilisent exactement ces libellés).
from core.cardio_activites import ACTIVITES as _CARDIO_ACTIVITES  # noqa: E402
CARDIO_TYPES = [name for name, _icon, _met in _CARDIO_ACTIVITES if name != "Autre"]
_CARDIO_TYPES_SET = {t.lower() for t in CARDIO_TYPES}

# Où placer le cardio dans la semaine.
CARDIO_PLACEMENTS = {
    "complement": "en fin de séance de musculation (le même jour)",
    "dedie": "sur des jours dédiés, distincts des séances de musculation",
    "mixte": "un mix : certains cardios en fin de séance, d'autres sur des jours dédiés",
}


# ────────────────────────────────────────────────────────────────
# Validation (fonction pure — testée)
# ────────────────────────────────────────────────────────────────
def _clean_muscle(raw: str) -> str:
    """Normalise un libellé muscle (éventuellement composé « Pecs,Triceps »).
    Garde les tokens reconnus ; si aucun, renvoie « Autre »."""
    parts = [p.strip() for p in str(raw or "").replace("/", ",").split(",") if p.strip()]
    kept = []
    for p in parts:
        match = next((m for m in MUSCLE_LIST if m.lower() == p.lower()), None)
        if match and match not in kept:
            kept.append(match)
    return ",".join(kept) if kept else "Autre"


def _clean_cardio(raw) -> list:
    """Normalise la liste des séances cardio générées par l'IA.

    Chaque entrée valide → {"activite","duree","jours"} :
      - activite : un libellé de CARDIO_TYPES (sinon l'entrée est ignorée) ;
      - duree    : minutes, borné 10..120 (défaut 30) ;
      - jours    : sous-ensemble de DAYS_FR (dédoublonné, ordre semaine).
    Renvoie [] si rien d'exploitable. Tolérant : accepte aussi une seule
    entrée (dict) au lieu d'une liste.
    """
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        act_raw = str(c.get("activite") or c.get("type") or "").strip()
        activite = next((t for t in CARDIO_TYPES if t.lower() == act_raw.lower()), None)
        if not activite:
            continue
        try:
            duree = int(c.get("duree") or c.get("duree_min") or 30)
        except (TypeError, ValueError):
            duree = 30
        duree = max(10, min(120, duree))
        raw_jours = c.get("jours") if isinstance(c.get("jours"), list) else []
        jours = [d for d in DAYS_FR if d in {str(j).strip() for j in raw_jours}]
        out.append({"activite": activite, "duree": duree, "jours": jours})
        if len(out) >= 7:
            break
    return out


def parse_and_validate(raw) -> dict:
    """Parse + valide un programme généré (texte JSON ou dict déjà parsé).

    Retourne un dict normalisé :
        {"name": str, "notes": str,
         "seances": {nom: [{"name","sets","muscle","reps"}]},
         "planning": {jour_fr: nom_seance},
         "cardio": [{"activite","duree","jours"}]}

    Lève ValueError si la structure est inexploitable. Tolérant aux blocs de
    code Markdown (```json … ```) qu'un LLM ajoute parfois.
    """
    if isinstance(raw, (dict, list)):
        data = raw
    else:
        text = str(raw or "").strip()
        if text.startswith("```"):
            # Retire la 1ère ligne (```json) et la dernière (```).
            lines = text.split("\n")
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        if not text:
            raise ValueError("réponse vide")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(f"JSON invalide : {e}")

    if not isinstance(data, dict):
        raise ValueError("le programme doit être un objet JSON")

    raw_seances = data.get("seances")
    if not isinstance(raw_seances, dict) or not raw_seances:
        raise ValueError("aucune séance dans le programme")

    seances: dict = {}
    for sname, exos in raw_seances.items():
        name = str(sname or "").strip()[:60]
        if not name or name.startswith("_") or not isinstance(exos, list):
            continue
        cleaned = []
        for e in exos:
            if not isinstance(e, dict):
                continue
            ex_name = str(e.get("name") or "").strip()[:80]
            if not ex_name:
                continue
            try:
                sets = int(e.get("sets") or 3)
            except (TypeError, ValueError):
                sets = 3
            sets = max(1, min(8, sets))
            reps = str(e.get("reps") or "").strip()[:20]
            try:
                rest = int(e.get("rest_seconds") or e.get("repos") or 90)
            except (TypeError, ValueError):
                rest = 90
            cleaned.append({
                "name": ex_name,
                "sets": sets,
                "muscle": _clean_muscle(e.get("muscle")),
                "reps": reps,
                "rest_seconds": max(30, min(300, rest)),
            })
        if cleaned:
            seances[name] = cleaned[:12]
        if len(seances) >= 6:
            break

    if not seances:
        raise ValueError("aucune séance valide après nettoyage")

    # Planning : ne garde que les jours FR connus pointant vers une séance réelle.
    raw_planning = data.get("planning") if isinstance(data.get("planning"), dict) else {}
    planning = {d: "" for d in DAYS_FR}
    for d in DAYS_FR:
        val = str(raw_planning.get(d, "") or "").strip()
        if val in seances:
            planning[d] = val
    # Filet : si le LLM n'a fourni aucun planning exploitable, répartit en cyclique.
    if not any(planning.values()):
        from core.catalog import planning_for
        planning = planning_for(len(seances), list(seances.keys()))

    name = str(data.get("name") or "Programme IA").strip()[:80] or "Programme IA"
    notes = str(data.get("notes") or "").strip()[:600]
    cardio = _clean_cardio(data.get("cardio"))
    return {"name": name, "notes": notes, "seances": seances,
            "planning": planning, "cardio": cardio}


# ────────────────────────────────────────────────────────────────
# Prompt
# ────────────────────────────────────────────────────────────────
def _known_exercises() -> str:
    """Liste des exercices reconnus par l'app (illustrations + substitutions)."""
    return ", ".join(sorted(EXERCISES_INFO.keys()))


def _cardio_prompt_block(params: dict) -> tuple:
    """Retourne (bloc_regles, bloc_schema) à insérer si du cardio est demandé.
    Renvoie ("", "") si le cardio n'est pas activé."""
    if not params.get("cardio"):
        return "", ""
    types = params.get("cardio_types") or []
    if types:
        types_txt = "impérativement parmi : " + ", ".join(types)
    else:
        types_txt = ("libre parmi : " + ", ".join(CARDIO_TYPES)
                     + " (choisis les plus adaptés à l'objectif et au lieu)")
    placement = CARDIO_PLACEMENTS.get(params.get("cardio_placement"), CARDIO_PLACEMENTS["dedie"])
    freq = params.get("cardio_freq") or 2
    regles = (
        f"- Ajoute AUSSI du cardio : {freq} séance(s) de cardio par semaine, "
        f"placées {placement}.\n"
        f"- Type(s) de cardio à utiliser : {types_txt}.\n"
        "- Pour chaque cardio : une durée réaliste en minutes (10 à 90) et le(s) "
        "jour(s) de la semaine en français.\n"
        "- Le cardio s'AJOUTE à la musculation : ne réduis pas le nombre de séances "
        "de musculation demandé.\n"
    )
    schema = (
        ',\n  "cardio": [\n'
        '    {"activite": "Natation", "duree": 30, "jours": ["Mercredi", "Samedi"]}\n'
        "  ]"
    )
    return regles, schema


def _build_prompt(params: dict) -> str:
    cardio_regles, cardio_schema = _cardio_prompt_block(params)
    return (
        "Tu es un coach de musculation expert. Génère un programme d'entraînement "
        "personnalisé et COHÉRENT à partir des informations ci-dessous.\n\n"
        f"- Objectif : {params['objectif']}\n"
        f"- Niveau : {params['niveau']}\n"
        f"- Fréquence : {params['frequence']} séances par semaine\n"
        f"- Lieu / matériel : {params['lieu']}\n"
        f"- Durée souhaitée par séance : {params['duree']} min\n"
        f"- Contraintes / blessures / préférences : {params['contraintes'] or 'aucune'}\n\n"
        "RÈGLES STRICTES :\n"
        f"- Produis EXACTEMENT {params['frequence']} séance(s) distincte(s) "
        "(ou un split cyclé cohérent réparti sur ces jours).\n"
        "- Pour chaque exercice : un nombre de séries réaliste (3 à 5), une "
        "fourchette de répétitions adaptée à l'objectif, et un temps de repos "
        "en secondes (60 à 180 selon l'exercice et l'objectif).\n"
        "- Le champ \"muscle\" DOIT être l'un de ces libellés (ou une combinaison "
        "séparée par des virgules) : " + ", ".join(MUSCLE_LIST) + ".\n"
        "- Privilégie autant que possible des exercices de cette liste connue (pour "
        "les illustrations) : " + _known_exercises() + ".\n"
        "- Adapte le matériel au lieu indiqué (pas de machine de salle si « maison »).\n"
        + cardio_regles +
        "\nRÉPONDS UNIQUEMENT avec un objet JSON valide, sans texte avant ni après, "
        "au format EXACT suivant :\n"
        "{\n"
        '  "name": "Nom court du programme",\n'
        '  "notes": "2-3 phrases : logique du programme et conseil de progression",\n'
        '  "seances": {\n'
        '    "Nom de séance": [\n'
        '      {"name": "Nom exercice", "sets": 4, "reps": "8-12", "rest_seconds": 90, "muscle": "Pecs,Triceps"}\n'
        "    ]\n"
        "  },\n"
        '  "planning": {"Lundi": "Nom de séance", "Mardi": "", ...}'
        + cardio_schema + "\n"
        "}\n"
        "Les jours du planning doivent être en français (Lundi…Dimanche), valeur "
        "vide pour un jour de repos."
    )


# ────────────────────────────────────────────────────────────────
# Quota
# ────────────────────────────────────────────────────────────────
def _evenements_recents(user_id: str, event: str, jours: float) -> int:
    """Nb d'événements `event` de ce compte sur les `jours` derniers jours
    (table events, `core.analytics.compter`)."""
    return compter(user_id, event, jours)


def _gen_used_week(user_id: str) -> int:
    """Générations réussies sur les 7 derniers jours."""
    return _evenements_recents(user_id, "program_generated", 7)


# ────────────────────────────────────────────────────────────────
# Routes
# ────────────────────────────────────────────────────────────────
@bp.route("/generator")
def index():
    if not getattr(g, "is_vip_full", False):
        return paywall("Générateur de programme IA")
    track("program_generator_viewed")
    return render_template(
        "generator.html", active="plus",
        objectifs=OBJECTIFS, niveaux=NIVEAUX, lieux=LIEUX,
        cardio_types=CARDIO_TYPES,
        quota_remaining=max(0, WEEKLY_GEN_QUOTA - _gen_used_week(g.user_id)),
        quota_limit=WEEKLY_GEN_QUOTA,
        max_seances=MAX_SEANCES,
    )


@bp.route("/generator/generate", methods=["POST"])
@limiter.limit("10 per hour")
def generate():
    if not getattr(g, "is_vip_full", False):
        return jsonify({"error": "Réservé aux membres PRO."}), 403

    user_id = g.user_id
    # Un deuxième tap pendant qu'une génération tourne la rejoint, au lieu
    # d'en lancer une seconde (et de brûler une place du quota).
    deja = taches_ia.en_cours(user_id, "programme")
    if deja:
        corps, code = taches_ia.reponse(deja, user_id)
        return jsonify(corps), code

    # Vérifier ET réserver d'un seul geste : compté après l'appel, le quota
    # laissait passer des générations lancées en parallèle (audit du 03/10, M8).
    # La place est rendue par la tâche elle-même, quand elle se termine.
    from core.quota import liberer, reserver
    if not reserver("generateur", user_id, lambda: _gen_used_week(user_id), WEEKLY_GEN_QUOTA):
        return jsonify({
            "error": f"Limite hebdomadaire atteinte ({WEEKLY_GEN_QUOTA}/semaine). Reviens dans quelques jours.",
        }), 429
    params = _lire_params(request.get_json(silent=True) or {})
    try:
        tid = taches_ia.lancer(user_id, "programme", _travail_generation(user_id, params),
                               current_app._get_current_object())
    except Exception:
        liberer("generateur", user_id)
        raise
    corps, code = taches_ia.reponse(tid, user_id)
    return jsonify(corps), code


@bp.route("/generator/tache/<tid>")
@limiter.limit("120 per minute")
def tache(tid):
    """Où en est la génération ? 202 tant qu'elle tourne (la page réinterroge),
    puis le résultat définitif. Une tâche d'un autre compte est introuvable."""
    if not getattr(g, "is_vip_full", False):
        return jsonify({"error": "Réservé aux membres PRO."}), 403
    etat = taches_ia.lire(str(tid)[:64], g.user_id)
    if etat is None:
        return jsonify({"error": "Génération introuvable (le serveur a peut-être redémarré). "
                                 "Relance-la : ton quota n'a pas été entamé."}), 404
    corps, code = etat
    return jsonify(corps), code


def _lire_params(f: dict) -> dict:
    """Paramètres du formulaire, bornés et nettoyés."""
    # Types de cardio demandés : on ne garde que les libellés reconnus.
    raw_ctypes = f.get("cardio_types") if isinstance(f.get("cardio_types"), list) else []
    cardio_types = [t for t in CARDIO_TYPES if t.lower() in {str(x).strip().lower() for x in raw_ctypes}]
    placement = str(f.get("cardio_placement") or "dedie").strip()
    if placement not in CARDIO_PLACEMENTS:
        placement = "dedie"
    return {
        "objectif": str(f.get("objectif") or "").strip()[:40] or "Prise de masse",
        "niveau": str(f.get("niveau") or "").strip()[:30] or "Intermédiaire",
        "frequence": max(2, min(6, int(f.get("frequence") or 3) if str(f.get("frequence") or "").isdigit() else 3)),
        "lieu": str(f.get("lieu") or "").strip()[:40] or "Salle de sport",
        "duree": max(20, min(120, int(f.get("duree") or 60) if str(f.get("duree") or "").isdigit() else 60)),
        "contraintes": str(f.get("contraintes") or "").strip()[:400],
        "cardio": bool(f.get("cardio")),
        "cardio_types": cardio_types,
        "cardio_placement": placement,
        "cardio_freq": max(1, min(4, int(f.get("cardio_freq") or 2) if str(f.get("cardio_freq") or "").isdigit() else 2)),
    }


def _appeler_ia(prompt: str, max_tokens: int = MAX_TOKENS):
    """(texte, None) ou (None, (corps d'erreur, code HTTP)). Tourne hors requête
    (tâche de fond) : ni `request`, ni `g`, ni `jsonify` ici. Le détail d'une
    panne (fournisseur, clé, crédit) reste dans les logs, comme pour le coach."""
    indispo = ({"error": "La génération de programme est momentanément "
                         "indisponible. Réessaie plus tard."}, 503)
    api_key = _env("ANTHROPIC_API_KEY")
    if not api_key:
        logger.error("clé IA absente de l'environnement : générateur indisponible")
        return None, indispo
    try:
        import anthropic  # type: ignore
    except ImportError:
        logger.error("paquet anthropic absent : générateur indisponible")
        return None, indispo
    try:
        client = anthropic.Anthropic(api_key=api_key, timeout=TIMEOUT_IA)
        response = client.messages.create(
            **ia.options("medium"), max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        parts = ia.textes("générateur", response)
        if parts is None:
            return None, ({"error": "Cette demande n'a pas pu être traitée. Reformule tes "
                                    "contraintes et réessaie — ton quota n'a pas été entamé."}, 422)
        return "\n".join(parts).strip(), None
    except Exception as e:
        err_msg = str(e)[:300]
        logger.error("/generator anthropic FAILED (%s): %s", type(e).__name__, err_msg)
        lower = err_msg.lower()
        if "overloaded" in lower or "rate" in lower:
            msg = "Le générateur est très sollicité. Réessaie dans quelques secondes."
        else:
            msg = ("La génération de programme est momentanément indisponible. "
                   "Réessaie plus tard — ton quota n'a pas été entamé.")
        return None, ({"error": msg}, 502)


def _travail_generation(user_id: str, params: dict):
    """La génération elle-même, exécutée en tâche de fond. Rend (corps, code)
    et rend toujours la place réservée dans le quota en finissant."""
    def travail():
        from core.quota import liberer
        try:
            raw, erreur = _appeler_ia(_build_prompt(params))
            if erreur:
                return erreur
            try:
                program = parse_and_validate(raw)
            except ValueError as e:
                logger.error("/generator parse FAILED: %s | raw=%s", e, raw[:200])
                return {"error": "L'IA a renvoyé un programme illisible. Réessaie."}, 502
            track("program_generated", {
                "objectif": params["objectif"], "niveau": params["niveau"],
                "frequence": params["frequence"], "seances": len(program["seances"]),
                "cardio": len(program.get("cardio") or []),
            }, user_id=user_id, tier="vip")
            # L'événement vient d'être écrit (synchrone) : le compte l'inclut.
            return {"ok": True, "program": program,
                    "quota_remaining": max(0, WEEKLY_GEN_QUOTA - _gen_used_week(user_id))}, 200
        finally:
            liberer("generateur", user_id)
    return travail


# ── Refaire une seule séance ────────────────────────────────────
# Un exercice qui ne convient pas obligeait à tout régénérer — et à brûler
# une des trois générations de la semaine (audit du 03/10). Une séance coûte
# peu de jetons : quota à part, par jour.
SEANCE_QUOTA_JOUR = 10
MAX_TOKENS_SEANCE = 4000  # une séance ; 900 sous Haiku 4.5 (voir MAX_TOKENS)


def _prompt_seance(params: dict, program: dict, seance: str, consigne: str) -> str:
    autres = "; ".join(f"{n} : " + ", ".join(e["name"] for e in exos)
                       for n, exos in program["seances"].items() if n != seance) or "aucune"
    actuelle = ", ".join(f"{e['name']} {e['sets']}×{e['reps']}" for e in program["seances"][seance])
    return (
        "Tu es un coach de musculation expert. Dans le programme ci-dessous, refais "
        f"UNIQUEMENT la séance « {seance} », en gardant son rôle dans la semaine.\n\n"
        f"- Objectif : {params['objectif']} · Niveau : {params['niveau']} · "
        f"Lieu : {params['lieu']} · Durée : {params['duree']} min\n"
        f"- Contraintes : {params['contraintes'] or 'aucune'}\n"
        f"- Séance actuelle : {actuelle}\n"
        f"- Autres séances (à ne pas dupliquer) : {autres}\n"
        f"- Demande de l'utilisateur : {consigne or 'propose une alternative équivalente'}\n\n"
        "Même format d'exercice que le programme : séries 3 à 5, fourchette de reps, "
        "repos 60 à 180 s, champ \"muscle\" parmi : " + ", ".join(MUSCLE_LIST) + ". "
        "Privilégie ces exercices connus : " + _known_exercises() + ".\n"
        "RÉPONDS UNIQUEMENT avec un objet JSON : "
        '{"exercices": [{"name": "…", "sets": 4, "reps": "8-12", "rest_seconds": 90, "muscle": "Pecs"}]}'
    )


@bp.route("/generator/seance", methods=["POST"])
@limiter.limit("20 per hour")
def regenerer_seance():
    if not getattr(g, "is_vip_full", False):
        return jsonify({"error": "Réservé aux membres PRO."}), 403
    f = request.get_json(silent=True) or {}
    try:
        program = parse_and_validate(f.get("program"))
    except ValueError:
        return jsonify({"error": "Programme illisible. Régénère-le en entier."}), 400
    seance = str(f.get("seance") or "")
    if seance not in program["seances"]:
        return jsonify({"error": "Séance introuvable."}), 400
    params = _lire_params(f.get("params") if isinstance(f.get("params"), dict) else {})
    consigne = str(f.get("consigne") or "").strip()[:200]

    from core.quota import liberer, reserver
    user_id = g.user_id
    if not reserver("generateur-seance", user_id,
                    lambda: _evenements_recents(user_id, "seance_regenerated", 1), SEANCE_QUOTA_JOUR):
        return jsonify({"error": f"Limite atteinte ({SEANCE_QUOTA_JOUR} séances refaites par jour)."}), 429

    def travail():
        try:
            raw, erreur = _appeler_ia(_prompt_seance(params, program, seance, consigne), MAX_TOKENS_SEANCE)
            if erreur:
                return erreur
            try:
                texte = raw.strip()
                if texte.startswith("```"):
                    texte = "\n".join(l for l in texte.split("\n") if not l.strip().startswith("```"))
                exos = json.loads(texte).get("exercices")
                nouvelle = parse_and_validate({"seances": {seance: exos}})["seances"][seance]
            except (ValueError, AttributeError, TypeError):
                logger.error("/generator/seance parse FAILED | raw=%s", (raw or "")[:200])
                return {"error": "L'IA a renvoyé une séance illisible. Réessaie."}, 502
            track("seance_regenerated", {"seance": seance, "exos": len(nouvelle)},
                  user_id=user_id, tier="vip")
            return {"ok": True, "seance": seance, "exercices": nouvelle}, 200
        finally:
            liberer("generateur-seance", user_id)

    try:
        tid = taches_ia.lancer(user_id, "seance", travail, current_app._get_current_object())
    except Exception:
        liberer("generateur-seance", user_id)
        raise
    corps, code = taches_ia.reponse(tid, user_id)
    return jsonify(corps), code


@bp.route("/generator/apply", methods=["POST"])
@limiter.limit("20 per hour")
def apply():
    if not getattr(g, "is_vip_full", False):
        return paywall("Générateur de programme IA", 403)
    raw = request.form.get("program") or ""
    try:
        program = parse_and_validate(raw)
    except ValueError:
        return redirect(url_for("generator.index") + "?err=apply")

    new_prog: dict = {}
    for sname, exos in program["seances"].items():
        # Les reps ET le repos générés sont conservés : c'est la prescription
        # qui fait la valeur d'un programme (affichée en cible dans la séance).
        new_prog[sname] = [{
            "name": e["name"], "sets": e["sets"], "muscle": e["muscle"],
            "reps": e.get("reps") or "", "rest_seconds": e.get("rest_seconds") or 90,
        } for e in exos]
    if request.form.get("mode") == "add":
        # En plus du programme en cours : nouveau dossier, planning intact.
        # Le cardio généré n'est pas planifié (il prendrait des jours).
        old = get_prog()
        refus = refus_ajout(old, new_prog, True)
        if refus:
            return redirect(url_for("generator.index") + "?err=" + refus)
        save_prog_body(ajouter_a_cote(old, new_prog, program["name"]))
        track("program_adopted", {"name": program["name"], "seances": len(program["seances"]),
                                  "mode": "add"})
        return redirect(url_for("programme.programme") + "?program_added=1#mes-programmes")
    extra = {"_cardio": program["cardio"]} if program.get("cardio") else {}
    # Remplace le programme EN COURS ; les autres dossiers (« Maison »,
    # « Vacances »…) et les données personnelles restent. Avant, adopter
    # réécrivait tout le corps du blob et les effaçait tous.
    save_prog_body(remplacer_programme_en_cours(
        get_prog(), new_prog, dict(program["planning"]), program["name"],
        today_paris_str(), extra))

    track("program_adopted", {"name": program["name"], "seances": len(program["seances"]),
                              "cardio": len(program.get("cardio") or [])})
    return redirect(url_for("programme.programme") + "?program_changed=1")

"""Blueprint coach — assistant IA musculation via Claude Haiku.

- /coach     : page chat (GET)
- /coach/ask : endpoint JSON (POST) → appelle l'API Anthropic

Accès réservé VIP (vip_wall pour les free). Quota : 15 messages/jour/user
via profiles.coach_quota_date + profiles.coach_quota_count (reset
automatique à chaque nouveau jour) — protège le coût API Anthropic.
"""
import json
import logging
import os
import threading

from flask import (
    Blueprint, Response, render_template, request, jsonify, redirect, url_for,
    g, stream_with_context,
)

from core import db, ia

from core.data import (
    get_prog, get_hist, get_profile, save_profile, get_onboarding,
    list_coach_messages, clear_coach_messages,
    list_coach_conversations, delete_coach_conversation,
)
from core.dates import DAYS_FR, MONTHS_FR, logical_today_paris, today_paris_str
from core.db import _env
from core.limiter import limiter
from core import catalog
from core.coach_progression import progression_par_exercice
from core.analytics import track, paywall
from core import coach_memory
from core.sante import vient_de_la_montre

logger = logging.getLogger(__name__)

bp = Blueprint("coach", __name__)

DAILY_QUOTA = 15  # quota VIP/jour — aligné sur la page Premium (« 15 msg/jour »)
# L'essai (vip_until : parrainage, promo) ouvre maintenant le coach, avec un
# quota réduit. Il ouvrait la nutrition et les stats — qui montrent leur
# valeur au bout de plusieurs jours — et fermait le coach, la seule chose que
# personne d'autre n'a (audit du 03/10, profil 6).
ESSAI_QUOTA = 5


def _coach_ouvert() -> bool:
    return bool(getattr(g, "is_vip_full", False) or getattr(g, "is_vip", False))


def _limite() -> int:
    return DAILY_QUOTA if getattr(g, "is_vip_full", False) else ESSAI_QUOTA
MODEL = ia.MODEL
# 500 tokens coupaient toute réponse un peu construite en plein milieu — le
# défaut le plus visible du coach. La réponse étant désormais affichée au fil
# de l'eau, une réponse plus longue ne fait pas attendre davantage. 1 400 sous
# Haiku 4.5 ; il faut maintenant aussi la place de réfléchir (core/ia.py).
MAX_TOKENS = 4000
# Refus de sécurité du modèle (core/ia.py) : la question n'est pas comptée.
REFUS = "Je ne peux pas répondre à cette question. Reformule-la autrement."

# Une réponse en flux tient un fil du serveur pendant toute sa durée (5 à 20 s).
# Sans plafond, une rafale de questions pouvait occuper les 16 fils d'une
# instance et faire attendre une simple page à tous les autres (audit du
# 03/10, I11). Au-delà, la question reçoit « réessaie dans un instant » et son
# quota est rendu. Par instance : chacune protège ses propres fils.
def _flux_max() -> int:
    try:
        return max(1, int(os.getenv("COACH_FLUX_MAX") or 6))
    except ValueError:
        return 6


_FLUX = threading.BoundedSemaphore(_flux_max())
FLUX_PLEIN = "Le coach répond déjà à beaucoup de monde. Réessaie dans quelques secondes."

SYSTEM_PROMPT_TMPL = (
    "Tu es le coach IA intégré à l'application Muscu Tracker PRO (PWA Flask). "
    "Tu réponds en français, concis et pratique. Tu connais le programme, "
    "l'historique et l'app elle-même — profite de cette double connaissance.\n"
    "Tu ne donnes JAMAIS de conseils médicaux — renvoie vers un "
    "professionnel de santé si besoin. Tu es encourageant mais honnête.\n\n"
    "## ONGLETS DE L'APP (tu peux rediriger l'utilisateur avec des liens)\n"
    "- [Accueil](/accueil) : dashboard, planning de la semaine, streak, stats\n"
    "- [Séance](/seance) : reprendre la séance du jour\n"
    "- [Progrès](/progres) : calendrier mensuel, volume hebdo, body map, hall of fame, zoom par exercice\n"
    "- [Programme](/programme) : gérer ses séances, ses programmes et le planning hebdo\n"
    "- [Plus](/plus) : hub → Programme, Gestion, Tutoriel\n"
    "- [Gestion](/gestion) : paramètres, export/import, notifications, reset\n\n"
    "## LIENS SPÉCIAUX (utilise-les quand pertinent)\n"
    "- Pour proposer un programme du catalogue → lien [nom](/programme?apply=ID) "
    "où ID est l'identifiant du programme. Cela ouvre l'onglet Programme sur la section "
    "'Changer de programme' avec le bon programme pré-sélectionné et surligné.\n"
    "- Pour aider à ajouter une séance précise → lien [nom](/programme#planning) vers le planning.\n\n"
    "## CATALOGUE DES PROGRAMMES DISPONIBLES\n"
    "{catalog_list}\n\n"
    "{memory_block}"
    "## CONTEXTE UTILISATEUR\n"
    "- Date du jour : {aujourdhui}\n"
    "- Prénom : {prenom}\n"
    "- Âge : {age}\n"
    "- Poids : {poids}\n"
    "- Taille : {taille}\n"
    "- Niveau : {niveau}\n"
    "- Objectif : {objectif}\n"
    "- Équipement : {equipement}\n\n"
    "## PROGRAMME ACTUEL\n"
    "{programme_detail}\n\n"
    "## 14 DERNIÈRES SÉANCES\n"
    "{dernieres_seances}\n\n"
    "## PROGRESSION PAR EXERCICE (ses 4 dernières séances, la plus récente d'abord)\n"
    "{progression}\n\n"
    "## RÈGLES DE FORMULATION\n"
    "- Utilise du markdown : **gras**, listes à puce, titres avec ##.\n"
    "- Quand tu mentionnes un programme du catalogue, fais-en un lien cliquable "
    "[Titre du programme](/programme?apply=ID) pour que l'utilisateur puisse y aller en un clic.\n"
    "- Quand tu suggères de consulter une section de l'app, mets un lien [nom onglet](/chemin).\n"
    "- Reste bref : 3-6 phrases max par réponse, sauf si l'utilisateur demande un plan détaillé.\n"
    "- Pas d'emoji : l'app n'en affiche plus nulle part.\n"
    "- Chiffres : ne cite une charge, des reps ou une date que s'ils figurent "
    "tels quels dans les données ci-dessus. Pour l'évolution d'un exercice, lis "
    "sa ligne dans « PROGRESSION PAR EXERCICE » : chaque charge y porte sa date."
)

def _date_du_jour():
    """« mercredi 15 octobre 2026 ». Sans elle, le modèle devinait la date :
    il annonçait « presque un mois sans séance » neuf jours après la
    dernière (retour du 14/10)."""
    d = logical_today_paris()
    return f"{DAYS_FR[d.weekday()].lower()} {d.day} {MONTHS_FR[d.month - 1].lower()} {d.year}"


SUGGESTIONS = [
    "Comment progresser au développé couché ?",
    "Mon programme est-il adapté ?",
    "J'ai mal à l'épaule, que faire ?",
    "Combien de protéines par jour ?",
]


def _catalog_list_for_prompt():
    """Liste compacte des programmes du catalogue pour le system prompt.

    Format : `- ID : Titre — sous-titre (niveau, X séances)`
    """
    try:
        items = catalog.list_programs() or []
    except Exception as e:
        logger.error("coach catalog list FAILED: %s", e)
        return "(catalogue indisponible)"
    lines = []
    for p in items:
        lines.append(
            f"- `{p['id']}` : {p['title']} — {p['subtitle']} "
            f"({p['nb_seances']} séances, {p['duration']})"
        )
    return "\n".join(lines) or "(vide)"


def _programme_detail(prog):
    """Programme actuel : jours, exercices, et la PRESCRIPTION (séries ×
    reps, repos). Sans les reps cibles, le coach ne voyait qu'une liste de
    noms (« Squat (5 séries) ») et ne pouvait rien dire d'un 5 × 5 (audit du
    03/10, I9)."""
    if not prog:
        return "Aucun programme défini."
    seances = {k: v for k, v in prog.items() if not k.startswith("_")}
    if not seances:
        return "Aucun programme défini."
    from core.dates import logical_today_paris
    from core.rotation import planning_semaine, rotation_de
    # Cette semaine-ci : avec une rotation, les jours d'une séance changent
    # d'une semaine à l'autre.
    planning = planning_semaine(prog, logical_today_paris())
    seance_to_days = {}
    for day, sname in planning.items():
        if sname:
            seance_to_days.setdefault(sname, []).append(day)
    name = prog.get("_name") or "Programme personnalisé"
    lines = [f"Nom : {name}"]
    from core.dates import continuous_week
    from core.decharge import semaine_allegee
    if semaine_allegee(prog, continuous_week(logical_today_paris())):
        lines.append("Semaine allégée en cours (acceptée par l'utilisateur) : moitié des séries, "
                     "charges −10 %, loin de l'échec. Ne pas l'inciter à charger cette semaine.")
    rot = rotation_de(prog)
    if rot:
        lines.append("Rotation : " + " → ".join(rot)
                     + " (les séances s'enchaînent dans cet ordre, d'une semaine à l'autre ;"
                     " jours ci-dessous = cette semaine)")
    for sname, exos in seances.items():
        days = seance_to_days.get(sname, [])
        day_str = ", ".join(days) if days else "non planifiée"
        exo_details = []
        for e in (exos or [])[:8]:
            ename = e.get("name") or "?"
            sets = e.get("sets") or 3
            presc = f"{sets} × {e['reps']}" if e.get("reps") else f"{sets} séries"
            if e.get("rest_seconds"):
                presc += f", repos {int(e['rest_seconds'])} s"
            exo_details.append(f"  - {ename} ({presc})")
        lines.append(f"\n{sname} ({day_str}) :")
        lines.extend(exo_details if exo_details else ["  (aucun exercice)"])
    return "\n".join(lines)


def _dernieres_seances(hist, bilans=None):
    """14 dernières séances, date décroissante : par exercice le nombre de
    séries, la meilleure charge et le RPE moyen ; le cardio à part (minutes,
    km — il arrivait comme « CARDIO:Course 1s @5kg » et gonflait le volume) ;
    et le bilan noté par l'utilisateur quand il existe (audit du 03/10, I9)."""
    if not hist:
        return "Aucune séance enregistrée."
    bilans = bilans or {}
    by_date_seance = {}
    for r in hist:
        d = r.get("Date") or ""
        s = r.get("Séance") or ""
        exo = r.get("Exercice") or ""
        if not d or s == "" or exo == "SESSION":
            continue
        # Donnée de santé lue sur la montre : elle ne part pas chez un tiers
        # (promesse de la page Santé et de la politique de confidentialité).
        if vient_de_la_montre(r):
            continue
        entry = by_date_seance.setdefault((d, s), {"exos": {}, "vol": 0, "cardio": []})
        try:
            reps = int(r.get("Reps") or 0)
            poids = float(r.get("Poids") or 0)
        except (TypeError, ValueError):
            reps, poids = 0, 0
        if reps <= 0:
            continue
        if exo.startswith("CARDIO:"):
            km = f", {poids:g} km" if poids > 0 else ""
            entry["cardio"].append(f"{exo.split(':', 1)[1]} {reps} min{km}")
            continue
        e = entry["exos"].setdefault(exo, {"sets": 0, "best": 0, "rpe": []})
        e["sets"] += 1
        e["best"] = max(e["best"], poids)
        if r.get("RPE"):
            e["rpe"].append(float(r["RPE"]))
        entry["vol"] += int(reps * poids)
    if not by_date_seance:
        return "Aucune séance récente."
    items = sorted(by_date_seance.items(), key=lambda kv: kv[0][0], reverse=True)[:14]
    lines = []
    for (d, s), e in items:
        parts = []
        # Tous les exercices : à 6, le 7e d'une séance n'arrivait jamais (26/10).
        for ename, x in e["exos"].items():
            best = f" @{x['best']:g}kg" if x["best"] > 0 else ""
            rpe = f" RPE {sum(x['rpe']) / len(x['rpe']):.1f}" if x["rpe"] else ""
            parts.append(f"{ename} {x['sets']}s{best}{rpe}")
        parts += [f"cardio {c}" for c in e["cardio"]]
        ligne = f"- {d} · {s} (vol {e['vol']}kg) : {', '.join(parts)}"
        b = bilans.get((d, s))
        if b:
            note = f"{b['rating']}/5" if b.get("rating") else ""
            com = f" « {b['comment'][:120]} »" if b.get("comment") else ""
            if note or com:
                ligne += f" — bilan {note}{com}".rstrip()
        lines.append(ligne)
    return "\n".join(lines)


def _bilans_par_seance():
    """{(date, séance): bilan} — best-effort : sans la table, pas de bilans."""
    try:
        from core.data import list_session_notes
        return {(n["date"], n["seance"]): n for n in (list_session_notes() or [])}
    except Exception as e:
        logger.warning("coach bilans indisponibles: %s", e)
        return {}


def _check_and_bump_quota(profile):
    """Retourne (allowed: bool, count_after: int, limit: int).

    Reset automatique à chaque changement de jour. Si allowed, incrémente
    déjà le compteur et le persiste avant l'appel à l'API. En cas d'échec
    API, l'appelant doit appeler _revert_quota(profile) pour ne pas faire
    payer un message qui n'a jamais abouti.
    """
    # Lecture ET écriture sous verrou, sur le profil relu : `profile` a été lu
    # plus tôt, et deux messages envoyés ensemble écrivaient le même compteur
    # (audit du 03/10, M8). save_profile invalide le cache : le suivant relit.
    from core.quota import verrou
    with verrou("coach", getattr(g, "user_id", "") or ""):
        try:
            profile = get_profile() or profile
        except Exception:
            pass
        today = today_paris_str()
        q_date = str(profile.get("coach_quota_date") or "")
        q_count = int(profile.get("coach_quota_count") or 0)
        if q_date != today:
            q_count = 0  # nouveau jour → reset
        limite = _limite()
        if q_count >= limite:
            return False, q_count, limite
        q_count += 1
        try:
            save_profile({"coach_quota_date": today, "coach_quota_count": q_count})
        except Exception as e:
            logger.error("coach save_profile quota FAILED: %s", e)
        return True, q_count, limite


def _revert_quota():
    """Décrémente le compteur de 1 (si > 0) après un échec API."""
    try:
        profile = get_profile() or {}
        today = today_paris_str()
        q_date = str(profile.get("coach_quota_date") or "")
        q_count = int(profile.get("coach_quota_count") or 0)
        if q_date == today and q_count > 0:
            save_profile({"coach_quota_date": today, "coach_quota_count": q_count - 1})
    except Exception as e:
        logger.error("coach revert_quota FAILED: %s", e)


def _quota_remaining(profile):
    today = today_paris_str()
    q_date = str(profile.get("coach_quota_date") or "")
    q_count = int(profile.get("coach_quota_count") or 0)
    if q_date != today:
        q_count = 0
    return max(0, _limite() - q_count)


def _title_from_message(msg: str) -> str:
    """Titre court d'une conversation à partir du 1er message."""
    t = " ".join((msg or "").split())
    if not t:
        return "Nouvelle conversation"
    return (t[:40].rstrip() + "…") if len(t) > 40 else t


@bp.route("/coach")
def index():
    if not _coach_ouvert():
        return paywall("Coach IA")
    try:
        profile = get_profile() or {}
        onboarding = get_onboarding() or {}
    except Exception as e:
        logger.error("/coach load profile/onboarding FAILED: %s", e)
        profile, onboarding = {}, {}
    # Liste des conversations pour la sidebar (drawer).
    try:
        conversations = list_coach_conversations(50) or []
    except Exception as e:
        logger.error("/coach load conversations FAILED: %s", e)
        conversations = []
    # ?c=<id> reprend une conversation ; sinon, nouveau chat vide par défaut.
    conv_id = str(request.args.get("c") or "").strip()
    messages = []
    active_conversation = None
    if conv_id and any(str(c.get("id")) == conv_id for c in conversations):
        active_conversation = conv_id
        try:
            messages = list_coach_messages(conversation_id=conv_id, limit=100) or []
        except Exception as e:
            logger.error("/coach load conv messages FAILED: %s", e)
            messages = []
    prenom = (onboarding.get("prenom") or profile.get("prenom") or "").strip()
    remaining = _quota_remaining(profile)
    prefill = (request.args.get("q") or "").strip()[:500]
    return render_template(
        "coach.html",
        active="plus",
        prenom=prenom or "l'athlète",
        suggestions=SUGGESTIONS,
        quota_remaining=remaining,
        quota_limit=_limite(),
        messages=messages,
        conversations=conversations,
        active_conversation=active_conversation,
        prefill=prefill,
    )


@bp.route("/coach/clear", methods=["POST"])
@limiter.limit("10 per minute")
def clear():
    if not _coach_ouvert():
        return redirect(url_for("accueil.index"))
    try:
        clear_coach_messages()
    except Exception as e:
        logger.error("/coach/clear FAILED: %s", e)
    return redirect(url_for("coach.index"))


@bp.route("/coach/conversation/delete", methods=["POST"])
@limiter.limit("20 per minute")
def delete_conversation():
    if not _coach_ouvert():
        return jsonify({"error": "réservé aux membres PRO"}), 403
    payload = request.get_json(silent=True) or {}
    conv_id = str(payload.get("conversation_id") or "").strip()
    if not conv_id:
        return jsonify({"error": "conversation_id manquant"}), 400
    try:
        delete_coach_conversation(conv_id)
    except Exception as e:
        logger.error("/coach/conversation/delete FAILED: %s", e)
        return jsonify({"error": "suppression échouée"}), 500
    return jsonify({"ok": True})


def _wants_stream() -> bool:
    """Le client demande un flux (Accept: text/event-stream)."""
    return "text/event-stream" in (request.headers.get("Accept") or "")


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _persist_turn(user_id, message, reply, conversation_id, profile, api_key):
    """Enregistre le tour de conversation et met à jour la mémoire du coach.

    Appelé APRÈS que la réponse a été envoyée : ni l'écriture en base ni le
    résumé de mémoire n'allongent l'attente de l'utilisateur.
    """
    new_conversation = False
    conversation_title = None
    if not conversation_id:
        try:
            conversation_title = _title_from_message(message)
            conversation_id = db.create_coach_conversation(user_id, conversation_title)
            new_conversation = bool(conversation_id)
        except Exception as e:
            logger.error("coach create conversation FAILED: %s", e)
            conversation_id = None
    try:
        db.insert_coach_message(user_id, "user", message, conversation_id)
        db.insert_coach_message(user_id, "assistant", reply, conversation_id)
        if conversation_id:
            db.touch_coach_conversation(user_id, conversation_id)
    except Exception as e:
        logger.error("coach persist FAILED: %s", e)

    # Mémoire : on repart de l'historique complet de la conversation.
    try:
        history = db.list_coach_messages(user_id, conversation_id, limit=20) if conversation_id else []
        if coach_memory.should_update(history):
            import anthropic  # type: ignore
            note = coach_memory.build_summary(
                anthropic.Anthropic(api_key=api_key), MODEL,
                coach_memory.get_memory(profile), history)
            if note and note != coach_memory.get_memory(profile):
                db.save_profile(user_id, {"coach_memory": note})
    except Exception as e:
        logger.warning("coach memory update FAILED: %s", e)

    return conversation_id, conversation_title, new_conversation


def _stream_reply(api_key, system_prompt, api_messages, message,
                  conversation_id, limit, count_after, profile):
    """Réponse envoyée au fil de l'eau (Server-Sent Events).

    Le coach mettait 3 à 8 secondes à afficher quoi que ce soit : on regardait
    un point clignoter sans savoir si ça marchait. Ici le texte arrive mot à
    mot, comme dans n'importe quel assistant moderne.
    """
    import anthropic  # type: ignore
    user_id = g.user_id

    def generate():
        if not _FLUX.acquire(blocking=False):
            logger.warning("/coach/ask : %d flux déjà ouverts, question refusée", _flux_max())
            _revert_quota_for(user_id)
            yield _sse("error", {"error": FLUX_PLEIN})
            return
        try:
            yield from _repondre()
        finally:
            _FLUX.release()

    def _repondre():
        chunks = []
        try:
            client = anthropic.Anthropic(api_key=api_key)
            with client.messages.stream(
                **ia.options("low"),
                max_tokens=MAX_TOKENS,
                system=system_prompt,
                messages=api_messages,
            ) as stream:
                for text in stream.text_stream:
                    if text:
                        chunks.append(text)
                        yield _sse("delta", {"text": text})
                final = stream.get_final_message()
        except Exception as e:
            err_type = type(e).__name__
            logger.error("/coach/ask stream FAILED (%s): %s", err_type, str(e)[:300])
            _revert_quota_for(user_id)
            yield _sse("error", {"error": _user_error(str(e))})
            return

        ia.journaliser("coach", final)
        if ia.refuse("coach", final):
            # Un refus peut tomber en cours de réponse : `retirer` efface
            # le début déjà affiché, qui n'est pas gardé non plus.
            _revert_quota_for(user_id)
            yield _sse("error", {"error": REFUS, "retirer": True})
            return

        reply = "".join(chunks).strip()
        if not reply:
            _revert_quota_for(user_id)
            yield _sse("error", {"error": "Réponse vide, réessaie."})
            return

        conv_id, title, is_new = _persist_turn(
            user_id, message, reply, conversation_id, profile, api_key)
        yield _sse("done", {
            "conversation_id": conv_id,
            "conversation_title": title,
            "new_conversation": is_new,
            "quota_remaining": max(0, limit - count_after),
            "quota_limit": limit,
        })

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",   # pas de tampon côté proxy
            "Connection": "keep-alive",
        },
    )


def _user_error(err_msg: str) -> str:
    """Message affichable. Les détails (fournisseur, hébergeur, clé) restent
    dans les logs : ils n'apprennent rien à l'utilisateur et font amateur."""
    lower = (err_msg or "").lower()
    if "authentication" in lower or ("invalid" in lower and "api" in lower):
        return "Le coach est momentanément indisponible. Réessaie dans un instant."
    if "credit" in lower or "billing" in lower or "quota" in lower:
        return "Le coach est momentanément indisponible. Réessaie plus tard."
    if "overloaded" in lower or "rate" in lower:
        return "Le coach est très sollicité. Réessaie dans quelques secondes."
    return "Le coach n'a pas pu répondre. Réessaie dans un instant."


def _revert_quota_for(user_id):
    """Comme _revert_quota, mais utilisable hors contexte de requête."""
    try:
        profile = db.get_profile(user_id) or {}
        today = today_paris_str()
        if str(profile.get("coach_quota_date") or "") == today:
            count = int(profile.get("coach_quota_count") or 0)
            if count > 0:
                db.save_profile(user_id, {"coach_quota_date": today,
                                          "coach_quota_count": count - 1})
    except Exception as e:
        logger.error("coach revert_quota (stream) FAILED: %s", e)


@bp.route("/coach/ask", methods=["POST"])
@limiter.limit("30 per minute")
def ask():
    if not _coach_ouvert():
        return jsonify({"error": "Coach IA réservé aux membres PRO."}), 403
    payload = request.get_json(silent=True) or {}
    message = (payload.get("message") or "").strip()
    if not message:
        return jsonify({"error": "message vide"}), 400
    if len(message) > 1500:
        message = message[:1500]
    # str() : le client renvoie ce qu'on lui a donné, et rien ne garantit que
    # ce soit une chaîne (un id numérique faisait planter la route).
    conversation_id = str(payload.get("conversation_id") or "").strip() or None

    # _env() strip les guillemets et `=` parasites souvent injectés par Railway
    api_key = _env("ANTHROPIC_API_KEY")
    if not api_key:
        # Le détail va dans les logs, où il sert à celui qui peut agir.
        # À l'utilisateur, nommer la variable et son fournisseur ne dit que
        # comment l'app est hébergée — il ne peut pas la poser lui-même.
        logger.error("clé IA absente de l'environnement : coach indisponible")
        return jsonify({"error": "Le coach est momentanément indisponible. "
                                 "Réessaie plus tard."}), 503

    try:
        import anthropic  # type: ignore
    except ImportError:
        return jsonify({"error": "Bibliothèque anthropic absente."}), 503

    # Contexte utilisateur
    try:
        profile = get_profile() or {}
        onboarding = get_onboarding() or {}
        prog = get_prog() or {}
        hist = get_hist() or []
    except Exception as e:
        logger.error("/coach/ask context load FAILED: %s", e)
        profile, onboarding, prog, hist = {}, {}, {}, []

    # Quota (persisté).
    allowed, count_after, limit = _check_and_bump_quota(profile)
    if not allowed:
        return jsonify({
            "error": f"Limite quotidienne atteinte : {limit}/{limit} messages utilisés aujourd'hui. Reviens demain.",
            "quota_remaining": 0,
            "quota_limit": limit,
        }), 429
    track("coach_message", {"count_today": count_after})

    prenom = (onboarding.get("prenom") or "l'athlète").strip() or "l'athlète"
    niveau = onboarding.get("niveau") or "non précisé"
    objectif = onboarding.get("objectif") or "non précisé"
    equipement = onboarding.get("equipement") or "non précisé"
    if isinstance(equipement, list):
        equipement = ", ".join(str(x) for x in equipement) or "non précisé"
    age = onboarding.get("age") or profile.get("age")
    age_str = f"{age} ans" if age else "non précisé"
    poids = profile.get("poids_kg")
    poids_str = f"{poids} kg" if poids else "non précisé"
    taille = profile.get("taille_cm")
    taille_str = f"{taille} cm" if taille else "non précisé"

    system_prompt = SYSTEM_PROMPT_TMPL.format(
        aujourdhui=_date_du_jour(),
        memory_block=coach_memory.format_for_prompt(coach_memory.get_memory(profile)),
        prenom=prenom,
        age=age_str,
        poids=poids_str,
        taille=taille_str,
        niveau=niveau,
        objectif=objectif,
        equipement=equipement,
        programme_detail=_programme_detail(prog),
        dernieres_seances=_dernieres_seances(hist, _bilans_par_seance()),
        progression=progression_par_exercice(hist),
        catalog_list=_catalog_list_for_prompt(),
    )

    # Historique (10 derniers) de CETTE conversation comme contexte. Un
    # nouveau chat (conversation_id absent) démarre sans contexte antérieur.
    history = []
    if conversation_id:
        try:
            history = list_coach_messages(conversation_id=conversation_id, limit=10) or []
        except Exception as e:
            logger.error("/coach/ask history load FAILED: %s", e)
            history = []
    api_messages = [
        {"role": m["role"], "content": m["content"]}
        for m in history
        if m.get("role") in ("user", "assistant") and m.get("content")
    ]
    api_messages.append({"role": "user", "content": message})

    if _wants_stream():
        return _stream_reply(api_key, system_prompt, api_messages, message,
                             conversation_id, limit, count_after, profile)

    try:
        client = anthropic.Anthropic(api_key=api_key)
        response = client.messages.create(
            **ia.options("low"),
            max_tokens=MAX_TOKENS,
            system=system_prompt,
            messages=api_messages,
        )
        reply_parts = ia.textes("coach", response)
        if reply_parts is None:
            _revert_quota()
            return jsonify({"error": REFUS}), 422
        reply = "\n".join(reply_parts).strip() or "Désolé, je n'ai pas pu répondre."
    except Exception as e:
        # L'appel API a échoué : on reverse l'incrément de quota pour ne pas
        # faire payer un message qui n'a jamais abouti.
        _revert_quota()
        # On log le détail côté serveur et on renvoie un message parlant au
        # client pour faciliter le debug (sans fuiter la clé API).
        logger.error("/coach/ask anthropic FAILED (%s): %s",
                     type(e).__name__, str(e)[:300])
        return jsonify({"error": _user_error(str(e))}), 502

    # Conversation créée et tour persisté APRÈS l'appel API (pas de
    # conversation vide si l'IA échoue), mémoire mise à jour au passage.
    conversation_id, conversation_title, new_conversation = _persist_turn(
        g.user_id, message, reply, conversation_id, profile, api_key)

    return jsonify({
        "reply": reply,
        "conversation_id": conversation_id,
        "conversation_title": conversation_title,
        "new_conversation": new_conversation,
        "quota_remaining": max(0, limit - count_after),
        "quota_limit": limit,
    })

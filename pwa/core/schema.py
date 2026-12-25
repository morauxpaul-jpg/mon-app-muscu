"""Les colonnes que le code attend en base, et leur contrôle au démarrage.

Audit du 06/10 (C1) : la migration v29 (`profiles.vip_until`, `referral_code`,
`referred_by`) n'avait jamais été appliquée en production. Pendant des mois,
l'essai PRO et le parrainage n'ont pas existé, alors que l'onglet Plus les
promettait. Rien ne l'a signalé : chaque lecture d'une colonne absente était
journalisée puis ignorée, et la fausse base des tests acceptait n'importe quel
nom de colonne.

Ce module ferme les deux trous :

* `ATTENDU` est le schéma que le code suppose (relevé en production le 09/10,
  v29 comprise). La fausse base des tests le fait respecter
  (`tests/conftest.py`) et `tests/test_schema.py` vérifie que chaque colonne
  ajoutée par une migration du dépôt y figure.
* `verifier()` interroge la vraie base au démarrage (une requête par table,
  davantage seulement s'il manque quelque chose) ; un manque est journalisé en
  ERREUR et affiché sur /admin, au lieu de désactiver une fonction en silence.
"""
import logging
import re
import threading
import time

logger = logging.getLogger(__name__)

# Une nouvelle migration qui ajoute une colonne l'ajoute ICI aussi
# (tests/test_schema.py le vérifie).
ATTENDU = {
    "history": (
        "id", "user_id", "semaine", "seance", "exercice", "serie", "reps", "poids",
        "remarque", "muscle", "date", "created_at",
        "session_id", "rpe",                                   # v34
        "exercise_id",                                         # v42
        "type_serie",                                          # v43
        "duree_min", "distance", "calories", "vitesse",        # v44
    ),
    "programs": ("user_id", "data", "updated_at", "version"),  # version : v32
    "profiles": (
        "id", "created_at", "display_name", "niveau", "objectif", "frequence",
        "equipement", "morphologie", "onboarding_done", "prenom",
        "poids_kg", "taille_cm", "age", "sexe", "activite", "objectif_nutrition",
        "tdee", "calories_cible",                              # v23
        "tier", "coach_quota_date", "coach_quota_count",       # v24
        "stripe_customer_id",                                  # v27
        "referral_code", "referred_by", "vip_until",           # v29
        "newsletter_opt_in", "newsletter_opt_in_at", "newsletter_email",  # v31
        "coach_memory",                                        # v36
        "seances_masquees",                                    # v52
    ),
    "onboarding": ("user_id", "prenom", "age", "sexe", "niveau", "frequence",
                   "objectif", "equipement", "completed_at"),
    "nutrition": ("id", "user_id", "date", "meal_type", "calories", "protein",
                  "carbs", "fat", "note", "created_at",
                  "grams", "food"),                            # v40
    "coach_messages": ("id", "user_id", "role", "content", "created_at",
                       "conversation_id"),                     # v26
    "coach_conversations": ("id", "user_id", "title", "created_at", "updated_at"),
    "events": ("id", "user_id", "event", "props", "tier", "created_at"),
    "push_subscriptions": ("id", "user_id", "endpoint", "p256dh", "auth", "created_at",
                           "last_reactivation_at", "reactivation_count"),  # v34
    "body_weight": ("id", "user_id", "date", "poids_kg", "created_at"),
    "session_notes": ("id", "user_id", "date", "seance", "rating", "comment",
                      "created_at", "updated_at", "duration_min"),  # v35
    "reglages": ("user_id", "auto_rest_timer", "auto_prefill_weight", "show_rpe",
                 "show_overload_hint", "notifications", "reminder_hour",
                 "recap_hebdo", "updated_at",                  # v45
                 "notifs_amis"),                               # v54
    "calques_seance": ("user_id", "seance", "date", "extras", "brouillon",
                       "substituts", "ordre", "updated_at"),   # v46
    "etat_compte": ("user_id", "badges", "record_serie", "defis_faits", "defis_gagnes",
                    "upsell_vu", "debrief_gratuit", "decharge_semaine",
                    "decharge_ignoree", "plats_semaine", "nutrition_perso",
                    "updated_at", "reglages_machines"),        # v47, v51
    "aliments_perso": ("id", "user_id", "nom", "food", "recette",
                       "created_at", "updated_at"),            # v49
    "photos_corps": ("id", "user_id", "date", "angle", "chemin", "miniature",
                     "octets", "created_at"),                  # v50
    "amities": ("id", "demandeur", "destinataire", "etat", "created_at",
                "acceptee_le"),                                # v52
    "fil_seances": ("id", "user_id", "session_id", "date", "seance", "duree_min",
                    "tonnage", "records", "created_at"),       # v52
    "encouragements": ("id", "auteur", "destinataire", "session_id",
                       "created_at"),                          # v52
    "defis": ("id", "createur", "type", "exercice", "semaines", "debut", "fin",
              "created_at"),                                   # v53
    "defis_participants": ("id", "defi_id", "user_id", "etat", "created_at",
                           "repondu_le"),                      # v53
    "sante_liaison": ("user_id", "poids", "accord_le", "synchro_le"),   # v55
    "sante_jours": ("user_id", "date", "pas", "poids_kg", "updated_at"),  # v55
    "sante_exercices": ("id", "user_id", "source_id", "activite", "libelle", "date",
                        "debut", "fin", "duree_min", "distance_km", "calories",
                        "fc_moy", "etat", "serie", "created_at"),        # v55
    # Vues (lecture seule, côté serveur)
    "user_last_activity": ("user_id", "last_date"),            # v37, v44
    "admin_history_stats": ("total_rows", "total_tonnage", "total_seances",
                            "active_7d", "active_30d"),        # v39, v44
}

REVERIFIER_APRES = 600.0   # /admin relance le contrôle au-delà (secondes)

_etat = {"verifie": False, "absentes": {}, "inconnues": [], "quand": 0.0}
_verrou = threading.Lock()


def _code_erreur(e) -> str:
    texte = str(e).upper()
    for code in ("42703", "PGRST204", "42P01", "PGRST205"):
        if code in texte:
            return code
    if "DOES NOT EXIST" in texte:
        return "42703"
    return ""


_MOTIFS = (
    (re.compile(r'column [\\"]*(?:(\w+)[\\"]*\.)?[\\"]*(\w+)[\\"]* does not exist', re.I),
     lambda m: (m.group(1), m.group(2))),
    (re.compile(r"could not find the '(\w+)' column of '(\w+)'", re.I), lambda m: (m.group(2), m.group(1))),
    (re.compile(r'relation [\\"]*(?:\w+\.)?(\w+)[\\"]* does not exist', re.I), lambda m: (m.group(1), "(table)")),
    (re.compile(r"could not find the table '(?:\w+\.)?(\w+)'", re.I), lambda m: (m.group(1), "(table)")),
)


def signaler_absence(table: str, colonne: str = "(table)") -> None:
    """Ajoute un manque constaté EN COURS DE ROUTE à l'alerte de /admin, et le
    journalise une fois (ERREUR). Les replis « base en retard » le cachaient :
    la v29 a manqué des mois sans que rien ne s'affiche (audit du 06/10, 4.3)."""
    with _verrou:
        deja = colonne in _etat["absentes"].get(table, [])
        if not deja:
            _etat["absentes"] = {**_etat["absentes"],
                                 table: [*_etat["absentes"].get(table, []), colonne]}
    if not deja:
        logger.error("schéma : %s absente en base, constaté en cours de route. "
                     "Migration oubliée : la fonction qui en dépend ne marche pas.",
                     f"table {table}" if colonne == "(table)" else f"{table}.{colonne}")


def signaler(e, table: str | None = None) -> bool:
    """Vrai si l'erreur est un nom inconnu de la base (colonne ou table) ; le
    manque est alors signalé. Ne lève jamais : appelée depuis des replis."""
    try:
        if not _code_erreur(e):
            return False
        texte = str(e)
        for motif, extraire in _MOTIFS:
            m = motif.search(texte)
            if m:
                t, c = extraire(m)
                signaler_absence(t or table or "?", c)
                return True
        signaler_absence(table or "?", "?")
        return True
    except Exception:  # pragma: no cover - filet
        return False


def verifier(client) -> dict:
    """Compare la base à `ATTENDU`. Rend {"absentes": {table: [colonnes]},
    "inconnues": [tables qu'on n'a pas pu interroger]}.

    Une table manquante est notée `["(table)"]`. Une erreur qui n'est pas un
    nom inconnu (réseau, délai) ne compte pas comme un manque : la table passe
    en « inconnue », pour ne pas crier à la migration oubliée sur une panne."""
    absentes, inconnues = {}, []
    for table, colonnes in ATTENDU.items():
        try:
            client.table(table).select(",".join(colonnes)).limit(1).execute()
            continue
        except Exception as e:
            code = _code_erreur(e)
            if code in ("42P01", "PGRST205"):
                absentes[table] = ["(table)"]
                continue
            if not code:
                inconnues.append(table)
                continue
        manquent = []
        for c in colonnes:
            try:
                client.table(table).select(c).limit(1).execute()
            except Exception as e:
                if _code_erreur(e):
                    manquent.append(c)
        if manquent:
            absentes[table] = manquent
    return {"absentes": absentes, "inconnues": inconnues}


def _texte(absentes: dict) -> str:
    return ", ".join(f"{t}.{c}" if c != "(table)" else f"table {t}"
                     for t, cols in sorted(absentes.items()) for c in cols)


def enregistrer(resultat: dict) -> dict:
    with _verrou:
        _etat.update(verifie=True, quand=time.time(),
                     absentes=dict(resultat.get("absentes") or {}),
                     inconnues=list(resultat.get("inconnues") or []))
    if _etat["absentes"]:
        logger.error("schéma : colonnes absentes en base — %s. Migration oubliée : "
                     "les fonctions qui en dépendent ne marchent pas.", _texte(_etat["absentes"]))
    elif _etat["inconnues"]:
        logger.warning("schéma : contrôle incomplet, tables injoignables : %s",
                       ", ".join(_etat["inconnues"]))
    else:
        logger.info("schéma : %d tables et vues vérifiées, rien ne manque", len(ATTENDU))
    return etat()


def etat() -> dict:
    """{"verifie", "absentes", "alerte"} — affiché sur /admin."""
    with _verrou:
        absentes = dict(_etat["absentes"])
        verifie = _etat["verifie"]
    alerte = ""
    if absentes:
        alerte = ("Colonnes absentes en base : " + _texte(absentes) +
                  ". Une migration n'a pas été appliquée ; les fonctions qui en "
                  "dépendent ne marchent pas.")
    return {"verifie": verifie, "absentes": absentes, "alerte": alerte}


def verifier_et_enregistrer(get_client) -> dict:
    """Contrôle complet, sans jamais lever : l'app doit démarrer quoi qu'il arrive."""
    try:
        client = get_client()
    except Exception as e:
        logger.info("schéma : pas de base configurée, contrôle ignoré (%s)", type(e).__name__)
        return etat()
    try:
        return enregistrer(verifier(client))
    except Exception as e:  # pragma: no cover - filet
        logger.warning("schéma : contrôle impossible (%s)", type(e).__name__)
        return etat()


def verifier_au_demarrage(get_client) -> threading.Thread:
    """Lance le contrôle en tâche de fond : ~21 requêtes, le démarrage n'attend pas."""
    t = threading.Thread(target=verifier_et_enregistrer, args=(get_client,),
                         name="controle-schema", daemon=True)
    t.start()
    return t


def etat_a_jour(get_client) -> dict:
    """Pour /admin : relance le contrôle s'il date de plus de REVERIFIER_APRES,
    pour qu'une migration appliquée depuis le démarrage efface l'alerte."""
    with _verrou:
        vieux = (time.time() - _etat["quand"]) > REVERIFIER_APRES
    if vieux:
        return verifier_et_enregistrer(get_client)
    return etat()


def reinitialiser() -> None:
    """Tests."""
    with _verrou:
        _etat.update(verifie=False, absentes={}, inconnues=[], quand=0.0)

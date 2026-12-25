"""Muscu Tracker PRO — version PWA (Flask).

Phase 3 : multi-user via Supabase. L'authentification est gérée par
routes/auth.py (Google OAuth + bridge), et un `before_request` global
bloque l'accès aux pages protégées tant que la session Flask n'a pas de
`user_id`. Les routes lisent leurs données via `core.data` qui reprend
ce `user_id` dans `flask.g`.
"""
import hashlib
import logging
import os
import re
import secrets
import sys
import time
from datetime import timedelta

from flask import Flask, render_template, send_from_directory, session, g, redirect, url_for, request, abort, make_response, Response

from core.limiter import limiter

from routes.accueil import bp as accueil_bp
from routes.seance import bp as seance_bp
from routes.seance_fin import bp as seance_fin_bp
from routes.seance_cardio import bp as seance_cardio_bp
from routes.seance_exo import bp as seance_exo_bp
from routes.corps import bp as corps_bp
from routes.programme import bp as programme_bp
from routes.progres import bp as progres_bp
from routes.gestion import bp as gestion_bp
from routes.auth import bp as auth_bp
from routes.onboarding import bp as onboarding_bp
from routes.cardio import bp as cardio_bp
from routes.nutrition import bp as nutrition_bp
from routes.nutrition_recettes import bp as nutrition_recettes_bp
from routes.coach import bp as coach_bp
from routes.coach_seance import bp as coach_seance_bp
from routes.premium import bp as premium_bp
from routes.billing import bp as billing_bp
from routes.admin import bp as admin_bp
from routes.generator import bp as generator_bp
from routes.share import bp as share_bp
from routes.parrainage import bp as parrainage_bp
from routes.amis import bp as amis_bp
from routes.defis import bp as defis_bp
from routes.sante import bp as sante_bp
from routes.push import bp as push_bp
from routes.csp import bp as csp_bp

from core import db as core_db
from core.admin_acces import est_admin

# Logging structuré — remplace print() un peu partout dans le code.
# Railway range en « error » tout ce qui sort sur la sortie d'erreur : avec un
# seul flux, le moindre INFO y passait et une vraie erreur ne se filtrait plus
# (audit du 06/10, m5). INFO et DEBUG vont donc sur la sortie standard,
# WARNING et au-delà sur la sortie d'erreur.
class _SousLeNiveau(logging.Filter):
    def __init__(self, niveau):
        super().__init__()
        self.niveau = niveau

    def filter(self, record):
        return record.levelno < self.niveau


_journal_format = logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s")
_journal_sortie = logging.StreamHandler(sys.stdout)
_journal_sortie.addFilter(_SousLeNiveau(logging.WARNING))
_journal_erreurs = logging.StreamHandler(sys.stderr)
_journal_erreurs.setLevel(logging.WARNING)
for _h in (_journal_sortie, _journal_erreurs):
    _h.setFormatter(_journal_format)
logging.basicConfig(level=logging.INFO, handlers=[_journal_sortie, _journal_erreurs])
# Chaque requête vers Supabase écrivait une ligne INFO « HTTP Request: GET
# …&user_id=eq.<uuid> » : des centaines par séance, et l'identifiant de chaque
# compte dans les journaux. httpx et httpcore servent supabase, httpx2 et
# httpcore2 anthropic 1.x. Les WARNING et ERROR passent toujours.
for _nom in ("httpx", "httpcore", "httpx2", "httpcore2"):
    logging.getLogger(_nom).setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Monitoring d'erreurs (Sentry) — actif uniquement si SENTRY_DSN est défini.
# Sans la variable, zéro impact. send_default_pii=False : jamais d'emails ni
# de cookies dans les rapports.
_sentry_dsn = (os.getenv("SENTRY_DSN") or "").strip()
if _sentry_dsn:
    try:
        import sentry_sdk
        sentry_sdk.init(dsn=_sentry_dsn, traces_sample_rate=0, send_default_pii=False)
        logger.info("Sentry actif (monitoring erreurs)")
    except Exception as _e:  # sdk absent ou DSN invalide : on boot quand même
        logger.error("Sentry init FAILED: %s", _e)

app = Flask(__name__, static_folder="static", template_folder="templates")


@app.before_request
def _chrono_debut():
    """Premier crochet enregistré, donc premier exécuté : le total compte aussi
    le limiteur de débit et la vérification de session (cf. _chronometrer)."""
    from core import chrono
    chrono.debut()


# Railway (comme tout PaaS) place un reverse-proxy devant gunicorn. Sans
# ProxyFix :
#   - request.remote_addr = l'IP DU PROXY → le rate-limit « 60/min par IP »
#     devient un compteur GLOBAL partagé par tous les utilisateurs ;
#   - request.url_root est en http:// → les URLs de retour Stripe aussi.
# x_for/x_proto/x_host = 1 : on ne fait confiance qu'au proxy le plus proche.
from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config["PREFERRED_URL_SCHEME"] = "https"

# Rate limiter global — protège les routes POST contre les clics compulsifs.
# default_limits s'applique à toutes les routes ; sur-limite ajoutée avec
# @limiter.limit(...) pour les actions sensibles dans les blueprints.
limiter.init_app(app)
# Les fichiers statiques ne consomment pas le quota : une page = ~10 requêtes
# CSS/JS/SVG, qui épuisaient la limite « 60/min » avant toute action utile.
limiter.exempt(app.view_functions["static"]) if "static" in app.view_functions else None
# Trace au boot le backend du rate-limiter : "redis" = partagé entre workers
# et persistant ; "memory" = par worker, remis à zéro à chaque déploiement.
from core.limiter import _storage_uri as _rl_storage  # noqa: E402
logger.info(
    "Rate limiter backend: %s",
    "redis (partagé)" if str(_rl_storage).startswith(("redis://", "rediss://")) else "memory (par worker)",
)

# Secret_key : obligatoire pour signer le cookie de session Flask. Doit être
# défini en prod via la variable d'env FLASK_SECRET_KEY sur Railway.
_flask_secret = os.getenv("FLASK_SECRET_KEY")
# En prod, une clé par défaut connue = cookies de session forgeables (n'importe
# qui peut se faire passer pour n'importe quel user_id). On refuse de démarrer
# plutôt que de servir une app ouverte. En local (pas de marqueur Railway), on
# garde une clé de dev pour ne pas gêner le développement.
_IS_PROD = bool(os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_PROJECT_ID"))
if not _flask_secret:
    if _IS_PROD:
        raise RuntimeError(
            "FLASK_SECRET_KEY absente en production : les cookies de session "
            "seraient forgeables. Définis-la dans les variables Railway."
        )
    logger.critical(
        "FLASK_SECRET_KEY absente — clé de DEV utilisée. Sessions instables en "
        "multi-worker ; à définir avant tout déploiement."
    )
app.secret_key = _flask_secret or "dev-insecure-change-me"
# Identifiants AdMob vérifiés une fois au démarrage (journal CRITIQUE si les
# pubs sont coupées faute de vrais identifiants en production).
from core.admob import verifier_au_demarrage as _verifier_admob  # noqa: E402
_admob_ids = _verifier_admob(_IS_PROD)
# Stockage de l'état partagé (cache, verrous, tâches IA) : Redis ou mémoire.
# Journal ERREUR si plusieurs processus tournent sans Redis (core/partage.py).
from core.partage import verifier_au_demarrage as _verifier_partage  # noqa: E402
_verifier_partage()
# Colonnes attendues par le code, vérifiées en base en tâche de fond : une
# migration oubliée (la v29 l'a été des mois) est journalisée en ERREUR et
# affichée sur /admin au lieu de désactiver une fonction en silence.
from core.schema import verifier_au_demarrage as _verifier_schema  # noqa: E402
_verifier_schema(core_db.get_client)
app.permanent_session_lifetime = timedelta(days=30)
# Revalidation du tier VIP depuis la base (cf. before_request). TTL asymétrique :
#   - un VIP confirmé est re-vérifié peu souvent (évite de marteler la DB) ;
#   - un FREE est re-vérifié fréquemment, pour qu'un passage VIP (grant admin OU
#     achat Stripe) se propage en quelques secondes à la session du user, même
#     sur un autre appareil — sans attendre la reconnexion.
VIP_CACHE_TTL = 120       # secondes — re-check d'un VIP confirmé
FREE_RECHECK_TTL = 15     # secondes — re-check d'un FREE (capte vite l'upgrade)
# Existence du compte auth (session d'un compte supprimé, sur un autre
# appareil) : un appel à l'API auth. Toutes les 2 min, il tombait sur presque
# chaque « Série faite » d'une séance (audit du 06/10, I-2).
AUTH_CHECK_TTL = 600      # secondes
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=_IS_PROD or bool(_flask_secret),  # HTTPS-only en prod
    # Taille max d'une requête (uploads import JSON inclus) — évite qu'un
    # fichier énorme sature la mémoire du worker gunicorn.
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,  # 5 Mo
)

app.register_blueprint(auth_bp)
app.register_blueprint(accueil_bp)
app.register_blueprint(seance_bp)
app.register_blueprint(seance_fin_bp)
app.register_blueprint(seance_cardio_bp)
app.register_blueprint(seance_exo_bp)
app.register_blueprint(corps_bp)
app.register_blueprint(programme_bp)
app.register_blueprint(progres_bp)
app.register_blueprint(gestion_bp)
app.register_blueprint(onboarding_bp)
app.register_blueprint(cardio_bp)
app.register_blueprint(nutrition_bp)
app.register_blueprint(nutrition_recettes_bp)
app.register_blueprint(coach_bp)
app.register_blueprint(coach_seance_bp)
app.register_blueprint(premium_bp)
app.register_blueprint(billing_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(generator_bp)
app.register_blueprint(share_bp)
app.register_blueprint(parrainage_bp)
app.register_blueprint(amis_bp)
app.register_blueprint(defis_bp)
app.register_blueprint(sante_bp)
app.register_blueprint(push_bp)
app.register_blueprint(csp_bp)


# ────────────────────────────────────────────────────────────────
# Auth gate — toutes les routes sauf celles listées nécessitent user_id
# ────────────────────────────────────────────────────────────────
# /faq et /confidentialite sont publics : les stores (Play/App Store) exigent
# une URL de politique de confidentialité consultable sans compte.
# /billing/webhook : appelé par Stripe (pas de session) → public, sécurisé par
# la signature Stripe et exempté de CSRF (cf. _CSRF_EXEMPT_PATHS).
_PUBLIC_PATHS = {"/", "/robots.txt", "/login", "/auth/bridge", "/auth/session", "/auth/debug", "/manifest.json", "/service-worker.js", "/faq", "/confidentialite", "/mentions-legales", "/cgv", "/.well-known/assetlinks.json", "/billing/webhook", "/tasks/reactivation", "/tasks/reminders", "/csp/rapport"}


@app.before_request
def _require_login():
    path = request.path or "/"
    if path.startswith("/static/"):
        return None
    if path in _PUBLIC_PATHS:
        return None
    user_id = session.get("user_id")
    if not user_id:
        return redirect(url_for("landing"))
    g.user_id = user_id
    g.email = session.get("email", "")

    # Phase 5 : statut VIP disponible partout via g.is_vip. Lu depuis
    # profiles.tier ∈ {'free','vip'}. Mis en cache session avec un TTL court :
    # la session est un cookie 30 j, donc sans revalidation un user promu VIP
    # par l'admin resterait « free » jusqu'à reconnexion. On re-lit la base
    # toutes les VIP_CACHE_TTL s pour propager les changements de tier.
    cached_vip = session.get("is_vip")
    cached_full = session.get("is_vip_full")
    checked_at = session.get("is_vip_ts", 0)
    # TTL asymétrique : un FREE est re-vérifié vite (pour capter un upgrade
    # admin/Stripe), un VIP confirmé l'est rarement (économise les appels DB).
    ttl = VIP_CACHE_TTL if cached_vip else FREE_RECHECK_TTL
    # Un essai qui vient de finir est revérifié tout de suite, sans attendre
    # le TTL long des VIP.
    essai_fini = (cached_vip and not cached_full and session.get("vip_until")
                  and not core_db.vip_until_active(session.get("vip_until")))
    if cached_vip is None or cached_full is None or essai_fini or (time.time() - checked_at) > ttl:
        # La vérification d'existence du compte auth (API auth, plus coûteuse)
        # reste sur la cadence LENTE : inutile de la refaire toutes les
        # FREE_RECHECK_TTL s. Elle invalide les sessions d'un compte supprimé
        # (un cookie encore valide sur un AUTRE appareil pourrait sinon recréer
        # des données orphelines via l'onboarding).
        if (time.time() - session.get("auth_check_ts", 0)) > AUTH_CHECK_TTL:
            try:
                if not core_db.auth_user_exists(user_id):
                    session.clear()
                    return redirect(url_for("landing"))
                session["auth_check_ts"] = time.time()
            except Exception:
                # Erreur transitoire (API auth indisponible) : on ne déconnecte pas.
                pass
        try:
            profile = core_db.get_profile(user_id) or {}
            # is_vip_full = PAYANT (tier 'vip') → accès complet.
            # is_vip = full OU essai à durée limitée (vip_until : parrainage,
            # promo) → accès restreint (Nutrition + stats détaillées seulement,
            # cf. gates `g.is_vip_full`).
            is_paid = (profile.get("tier") or "free").strip().lower() == "vip"
            cached_full = is_paid
            cached_vip = is_paid or core_db.vip_until_active(profile.get("vip_until"))
            # Fin de l'essai, pour l'afficher (« encore 5 h ») et le clore à l'heure.
            session["vip_until"] = (profile.get("vip_until")
                                    if cached_vip and not is_paid else None)
        except Exception:
            # En cas d'erreur DB transitoire, on garde la valeur connue plutôt
            # que de rétrograder à tort en free.
            cached_vip = bool(cached_vip) if cached_vip is not None else False
            cached_full = bool(cached_full) if cached_full is not None else False
        session["is_vip"] = cached_vip
        session["is_vip_full"] = cached_full
        session["is_vip_ts"] = time.time()
    g.is_vip = bool(cached_vip)
    g.is_vip_full = bool(cached_full)

    # Phase 4 : gate onboarding. Les routes /onboarding/* et /logout sont
    # exemptées pour éviter la boucle de redirection. /premium, /faq et
    # /confidentialite aussi : la carte « Plus de programmes PRO » de
    # l'onboarding pointe vers les offres, et ces pages de présentation
    # ne nécessitent aucune donnée utilisateur.
    if path.startswith("/onboarding") or path in ("/logout", "/premium", "/faq", "/confidentialite",
                                                  "/mentions-legales", "/cgv"):
        return None
    # Cache le flag en session pour éviter un hit DB à chaque requête
    if not session.get("onboarded"):
        try:
            onboarding = core_db.get_onboarding(user_id)
        except Exception:
            onboarding = {}
        if not onboarding:
            # Fix bug Phase 4 : un user pré-Phase 4 (qui a déjà un programme
            # ou de l'historique) ne doit JAMAIS voir l'onboarding — sinon
            # il risque d'écraser ses données. On crée une row minimale et
            # on le laisse passer.
            try:
                has_prog = bool(core_db.get_prog(user_id))
                has_hist = bool(core_db.get_hist(user_id))
            except Exception:
                has_prog = has_hist = False
            if has_prog or has_hist:
                try:
                    core_db.save_onboarding(user_id, {"prenom": ""})
                except Exception:
                    pass
                session["onboarded"] = True
                return None
            return redirect(url_for("onboarding.index"))
        session["onboarded"] = True
    return None


# ────────────────────────────────────────────────────────────────
# Protection CSRF — token par session, auto-injecté côté client.
# Kill-switch : poser CSRF_DISABLED=1 dans l'env désactive tout (filet de
# sécurité si un cas non prévu bloquait des actions en prod).
# ────────────────────────────────────────────────────────────────
_CSRF_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# /auth/session = handshake de login (pas encore de session Flask, déjà protégé
# par la vérification du JWT Supabase). Exempté.
# /csp/rapport : posté par le navigateur lui-même (routes/csp.py).
_CSRF_EXEMPT_PATHS = {"/auth/session", "/billing/webhook", "/tasks/reactivation", "/tasks/reminders",
                      "/csp/rapport"}


def _csrf_enabled() -> bool:
    return os.getenv("CSRF_DISABLED", "").strip().lower() not in ("1", "true", "yes", "on")


def _get_or_create_csrf() -> str:
    tok = session.get("_csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        session["_csrf"] = tok
    return tok


@app.before_request
def _csrf_protect():
    if not _csrf_enabled():
        return None
    if request.method not in _CSRF_METHODS:
        return None
    path = request.path or "/"
    if path.startswith("/static/") or path in _CSRF_EXEMPT_PATHS:
        return None
    # Les requêtes non authentifiées mutantes sont soit exemptées (login),
    # soit déjà bloquées par l'auth gate — pas de token à vérifier ici.
    if not session.get("user_id"):
        return None
    # Le jeton est posé dès /auth/session (login) : une session authentifiée
    # en a toujours un. Plus d'exemption « première requête ».
    expected = _get_or_create_csrf()
    sent = (request.form.get("_csrf")
            or request.headers.get("X-CSRFToken")
            or request.headers.get("X-CSRF-Token")
            or "")
    if not sent or not secrets.compare_digest(str(sent), str(expected)):
        logger.warning("CSRF refusé sur %s (sent=%s)", path, bool(sent))
        abort(400)
    return None


# Content-Security-Policy : voir core/csp.py (bloquante depuis l'audit du
# 06/10, m6). Les gabarits marquent leurs <script> avec {{ csp_nonce() }}.
from core import csp as core_csp  # noqa: E402

app.jinja_env.globals["csp_nonce"] = core_csp.jeton


# Déclaré AVANT les autres : Flask exécute les after_request dans l'ordre
# inverse, et la compression doit passer en dernier, une fois la page
# entièrement écrite (assets versionnés compris).
@app.after_request
def _compression(response):
    if os.getenv("COMPRESSION_DISABLED", "").strip().lower() in ("1", "true", "yes", "on"):
        return response
    from core.compression import compresser
    return compresser(request, response)


@app.after_request
def _chronometrer(response):
    """Server-Timing (base, Redis, total) et journal des requêtes lentes :
    « Série faite » met 2 s en production sans cause isolée (audit du 06/10, I-2)."""
    from core import chrono
    return chrono.terminer(response, request.method, request.path)


@app.after_request
def _security_headers(response):
    """Durcissement défensif. Anti-clickjacking, anti-MIME-sniffing, referrer,
    permissions, et CSP (core/csp.py)."""
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    # camera=(self) : le scan de code-barres (Nutrition) ouvre la caméra depuis
    # notre propre page. geolocation=(self) : le suivi GPS de /cardio — avec
    # geolocation=(), le navigateur refusait la position avant même de poser
    # la question. Les iframes tierces restent bloquées, comme le micro.
    response.headers.setdefault("Permissions-Policy", "geolocation=(self), camera=(self), microphone=()")
    # HTTPS seulement, retenu un an par le navigateur (audit du 18/10, m6).
    # En production uniquement : en local, l'app tourne en HTTP.
    if _IS_PROD:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")

    # Domaine Supabase autorisé en connect-src (auth/OAuth) — lu depuis l'env.
    try:
        supa = core_db._env("SUPABASE_URL")
    except Exception:
        supa = ""
    return core_csp.poser_entetes(response, supa)


# Marqueur ajouté au User-Agent par la coquille Capacitor
# (capacitor.config.json → android.appendUserAgent). C'est le seul signal
# fiable AVANT le rendu : le JavaScript, lui, arrive après la peinture, donc
# un prix aurait le temps d'apparaître une fraction de seconde.
NATIVE_UA_MARKER = "MuscuTrackerApp"
# …sauf que le service worker redemande les pages sans ce marqueur : Android
# ne le lui donne pas. static/js/coquille.js pose alors ce cookie. Le cookie
# de l'app et celui de Chrome sont séparés : le web n'est pas concerné.
NATIVE_COOKIE = "coquille"


def _is_native_app() -> bool:
    """True dans l'application Android/iOS, False sur le web et la PWA."""
    try:
        return (NATIVE_UA_MARKER in (request.headers.get("User-Agent") or "")
                or request.cookies.get(NATIVE_COOKIE) == "1")
    except Exception:
        return False


def _hide_native_billing() -> bool:
    """True s'il faut retirer tarifs et boutons d'achat du rendu natif.

    Google Play interdit de vendre un bien numérique consommé dans l'app
    autrement que par Play Billing — mentionner un prix suffit à tomber sous
    la règle. Mais cette règle ne lie que les apps DISTRIBUÉES par Play : un
    APK installé à la main n'y est pas soumis, et masquer le parcours n'y
    protège de rien — ça laisse juste l'utilisateur devant une porte fermée.

    D'où l'interrupteur, éteint par défaut. ⚠ À poser à 1 sur Railway AVANT
    tout dépôt sur le Play Store, sinon rejet à la revue.
    """
    if os.getenv("HIDE_NATIVE_BILLING", "").strip().lower() not in ("1", "true", "yes", "on"):
        return False
    return _is_native_app()



@app.template_filter("duree_cardio")
def _duree_cardio(minutes):
    """« 25 min 30 s » (core/seance_cardio.py)."""
    from core.cardio_duree import format_duree
    return format_duree(minutes)


@app.template_filter("fr")
def _nombre_fr(x, signe=False):
    """« 1 234,5 », « +1,4 » (core/exercise_stats.py)."""
    from core.exercise_stats import nombre_fr
    return nombre_fr(x, signe)


@app.template_filter("jour_mois")
def _jour_mois(iso):
    """« 2026-05-04 » → « 4 mai »."""
    from core.accueil_resume import MOIS_COURTS
    try:
        a, m, j = (int(x) for x in str(iso)[:10].split("-"))
        return f"{j} {MOIS_COURTS[m - 1]}"
    except (ValueError, IndexError):
        return str(iso or "")


@app.template_filter("sans_prive")
def _sans_prive(dictionnaire):
    """Retire les clés préfixées `_` avant de sérialiser pour le navigateur.

    Le contexte d'un exercice sert deux publics : le gabarit Jinja, qui rend
    la page, et Alpine, qui reçoit le même dict en JSON dans un attribut
    HTML. Tout ce que seul Jinja utilise n'a rien à faire dans la page — la
    liste des variantes pèse plus lourd que le reste de la carte réunie.
    """
    if not isinstance(dictionnaire, dict):
        return dictionnaire
    return {c: v for c, v in dictionnaire.items() if not str(c).startswith("_")}


@app.context_processor
def _inject_user():
    # is_vip / is_premium = payant OU essai (vip_until) : ouvre Nutrition et
    # les stats. is_vip_full = payant seulement : Coach, générateur… et tout ce
    # qui DIT « tu es PRO ». is_trial = l'essai seul — il voit le temps restant
    # et les boutons d'achat, au lieu de « Débloqué à vie » sans rien à payer.
    # Tout est déjà résolu et caché en session par le before_request — on le
    # réutilise au lieu de refaire un get_profile() en DB à chaque rendu de page.
    uid = session.get("user_id")
    premium = bool(uid) and bool(session.get("is_vip", False))
    premium_full = bool(uid) and bool(session.get("is_vip_full", False))
    trial = premium and not premium_full
    return {
        "current_user_email": session.get("email", ""),
        "is_authenticated": bool(uid),
        "is_premium": premium,
        "is_vip": premium,
        "is_vip_full": premium_full,
        "is_trial": trial,
        "trial_left": core_db.essai_restant(session.get("vip_until")) if trial else None,
        "is_admin": est_admin(session),
        "is_native": _is_native_app(),
        # Empreinte du compte, gardée par le téléphone qui a connecté la
        # montre : un autre compte ouvert dessus ne reçoit rien (sante.js).
        "compte_local": hashlib.sha256(f"sante:{uid}".encode()).hexdigest()[:16] if uid else "",
        "hide_billing": _hide_native_billing(),
        "csrf_token": _get_or_create_csrf() if uid else "",
        # IDs AdMob (app native Capacitor, comptes Free uniquement). En
        # production, sans vrais identifiants les pubs sont COUPÉES (vides) au
        # lieu d'afficher des pubs de test qui ne rapportent rien (core/admob.py).
        "admob_banner_id": _admob_ids["banner"],
        "admob_interstitial_id": _admob_ids["interstitial"],
    }


# ────────────────────────────────────────────────────────────────
# Landing page publique + page "Plus"
# ────────────────────────────────────────────────────────────────


@app.route("/")
def landing():
    ref = (request.args.get("ref") or "").strip()[:32]
    # Lien d'ami (v52) : `?ref=CODE&ami=1`, le lien de parrainage plus la
    # demande d'ami. Déjà connecté : la page Amis propose d'envoyer la demande.
    ami = bool(ref) and request.args.get("ami") == "1"
    if session.get("user_id"):
        if ami:
            return redirect(url_for("amis.index", code=ref))
        return redirect(url_for("accueil.index"))
    resp = make_response(render_template("landing.html"))
    # Parrainage : mémorise le code ?ref= dans un cookie qui survit au round-trip
    # OAuth Google. Crédité plus tard à l'onboarding du filleul.
    if ref:
        resp.set_cookie("pending_ref", ref, max_age=30 * 24 * 3600,
                        samesite="Lax", httponly=True,
                        secure=bool(os.getenv("FLASK_SECRET_KEY")))
    if ami:
        resp.set_cookie("pending_ami", ref, max_age=30 * 24 * 3600,
                        samesite="Lax", httponly=True,
                        secure=bool(os.getenv("FLASK_SECRET_KEY")))
    return resp


@app.route("/plus")
def plus():
    # Membre PRO : ce que l'abonnement lui a apporté ce mois-ci (core/bilan_pro.py).
    bilan = None
    if getattr(g, "is_vip_full", False):
        try:
            from core.bilan_pro import bilan_mois
            from core.dates import logical_today_paris
            from core.data import get_hist as _hist_affiche
            bilan = bilan_mois(g.user_id, _hist_affiche(), logical_today_paris())
        except Exception as e:
            logger.warning("bilan PRO FAILED: %s", e)
    return render_template("plus.html", active="plus", bilan=bilan)


@app.route("/plaques")
def plaques():
    # Calculateur de disques — 100% client-side, aucune donnée.
    return render_template("plaques.html", active="plus")


@app.route("/faq")
def faq():
    # FAQ statique : confidentialité, sécurité, données, IA…
    return render_template("faq.html", active="plus")


@app.route("/confidentialite")
def confidentialite():
    # Politique de confidentialité — publique (exigence stores).
    return render_template("confidentialite.html", active="plus")


# Mentions légales et CGV — publiques : on doit pouvoir les lire avant de
# créer un compte ou de payer (audit du 30/09, I12).
@app.route("/mentions-legales")
def mentions_legales():
    from core.legal import infos_editeur
    return render_template("mentions_legales.html", active="plus", editeur=infos_editeur())


@app.route("/cgv")
def cgv():
    from core.legal import infos_editeur
    return render_template("cgv.html", active="plus", editeur=infos_editeur())


# ────────────────────────────────────────────────────────────────
# Manifest et service worker servis depuis la racine pour scope /
# ────────────────────────────────────────────────────────────────
# Les robots d'indexation recevaient la page de connexion (302) : seules les
# pages publiques sont à indexer (audit du 18/10, m10).
_ROBOTS = """User-agent: *
Allow: /$
Allow: /faq
Allow: /confidentialite
Allow: /mentions-legales
Allow: /cgv
Disallow: /
"""


@app.route("/robots.txt")
def robots():
    return Response(_ROBOTS, mimetype="text/plain")


@app.route("/manifest.json")
def manifest():
    return send_from_directory("static", "manifest.json", mimetype="application/manifest+json")


_SW_VERSION_RE = re.compile(r'(const CACHE_VERSION\s*=\s*")([^"]*)(")')


def _sw_build_suffix() -> str:
    """Identifiant de build injecté dans CACHE_VERSION : Railway expose le SHA
    du commit déployé → chaque déploiement invalide le cache du SW sans
    avoir à bumper la constante à la main (source classique d'oubli)."""
    sha = (os.getenv("RAILWAY_GIT_COMMIT_SHA") or os.getenv("SOURCE_COMMIT") or "").strip()
    return sha[:8]


# Chaque déploiement change l'URL de ses JS et CSS (« ?v=<build> »). Le
# service worker les sert cache d'abord : sans ce suffixe, la première page
# après un déploiement recevait le NOUVEAU HTML avec l'ANCIEN JavaScript — une
# séance pouvait s'ouvrir cassée (fonctions appelées par le gabarit absentes
# du script), le temps que le SW se mette à jour. Localement, sans SHA, le
# démarrage du process sert d'identifiant.
_ASSET_BUILD = _sw_build_suffix() or str(int(time.time()))
_ASSET_RE = re.compile(r'((?:src|href)=")(/static/[^"?#]+\.(?:js|css))(")')


@app.after_request
def _versionner_les_assets(response):
    if (response.mimetype == "text/html" and not response.direct_passthrough
            and response.status_code == 200):
        html = response.get_data(as_text=True)
        nouveau = _ASSET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}?v={_ASSET_BUILD}{m.group(3)}", html)
        if nouveau != html:
            response.set_data(nouveau)
    return response


@app.route("/service-worker.js")
def service_worker():
    path = os.path.join(app.root_path, "static", "service-worker.js")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    suffix = _sw_build_suffix()
    if suffix:
        text = _SW_VERSION_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}-{suffix}{m.group(3)}", text, count=1)
    response = make_response(text)
    response.mimetype = "application/javascript"
    response.headers["Service-Worker-Allowed"] = "/"
    # Le navigateur revalide le SW lui-même ; on interdit juste un cache
    # intermédiaire de servir une ancienne version après un déploiement.
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.route("/.well-known/assetlinks.json")
def assetlinks():
    """Digital Asset Links — requis par le TWA Android (Play Store) pour
    prouver que l'app possède ce domaine (sinon la barre d'URL Chrome reste
    visible). Configuration via env :
      - TWA_SHA256_FINGERPRINT : empreinte SHA-256 du certificat de signature
        (Play Console → Signature de l'application), plusieurs possibles
        séparées par des virgules.
      - TWA_PACKAGE_NAME : nom de package Android (défaut com.muscutracker.fit).
    Tant que l'empreinte n'est pas configurée → 404 (pas de fichier vide)."""
    from flask import jsonify
    fingerprints = [f.strip().upper() for f in (os.getenv("TWA_SHA256_FINGERPRINT") or "").split(",") if f.strip()]
    if not fingerprints:
        abort(404)
    package = (os.getenv("TWA_PACKAGE_NAME") or "com.muscutracker.fit").strip()
    return jsonify([{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {
            "namespace": "android_app",
            "package_name": package,
            "sha256_cert_fingerprints": fingerprints,
        },
    }])


# ────────────────────────────────────────────────────────────────
# Error handlers globaux — jamais de trace Flask blanche pour l'user.
# ────────────────────────────────────────────────────────────────
@app.errorhandler(400)
def handle_400(e):
    return render_template(
        "error.html",
        code=400,
        message="Requête invalide ou expirée (jeton de sécurité). Recharge la page et réessaie.",
    ), 400


@app.errorhandler(404)
def handle_404(e):
    return render_template(
        "error.html",
        code=404,
        message="Page introuvable.",
    ), 404


@app.errorhandler(500)
def handle_500(e):
    logger.error("500 on %s: %s", request.path, e)
    return render_template(
        "error.html",
        code=500,
        message="Erreur serveur. Réessaie dans quelques secondes.",
    ), 500


@app.errorhandler(413)
def handle_413(e):
    return render_template(
        "error.html",
        code=413,
        message="Fichier trop volumineux (5 Mo max).",
    ), 413


@app.errorhandler(429)
def handle_429(e):
    return render_template(
        "error.html",
        code=429,
        message="Tu cliques un peu trop vite — attends quelques secondes et réessaie.",
    ), 429


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)

"""Fixtures de test — fake Supabase en mémoire.

Permet de tester les routes Flask (logique semaine, sauvegarde, suppression
de compte…) sans base réelle : on stubbe le module `supabase` AVANT l'import
de l'app, puis on injecte un faux client requêtable via core.db.use_client().

Lancer : cd pwa && python -m pytest tests -q
"""
import copy
import sys
import types
from pathlib import Path

# pwa/ doit être importable (core, routes, app)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Stub du paquet supabase avant tout import de core.db
_supabase_stub = types.ModuleType("supabase")


class _StubClient:  # pragma: no cover - jamais instancié
    pass


def _stub_create_client(url, key):
    raise RuntimeError("create_client ne doit pas être appelé dans les tests")


_supabase_stub.Client = _StubClient
_supabase_stub.create_client = _stub_create_client
sys.modules.setdefault("supabase", _supabase_stub)

import pytest  # noqa: E402


# ── Fake Supabase ────────────────────────────────────────────────


class FakeResponse:
    def __init__(self, data, count=None):
        self.data = data
        self.count = count


class FakeQuery:
    def __init__(self, db, table):
        self._db = db
        self._table = table
        self._filters = []
        self._op = "select"
        self._payload = None
        self._order_col = None
        self._order_desc = False
        self._limit = None
        self._maybe_single = False
        self._on_conflict = None
        self._range = None
        self._colonnes = None

    # builders
    def select(self, *args, **_kwargs):
        """PostgREST ne renvoie QUE les colonnes demandées.

        Une fausse base qui ignore la liste laisse passer un code qui lit une
        colonne qu'il n'a pas demandée — et ça ne se voit qu'en production.
        On projette donc, comme le vrai.

        Une colonne qui n'existe pas en base est refusée, comme PostgREST le
        fait, d'après le schéma de production (`core/schema.py`) : voir
        `_verifier_colonnes`. Avant, elle ressortait à `None`, et l'essai PRO
        passait tous ses tests alors que sa colonne manquait en production
        (audit du 06/10, C1).
        """
        self._op = "select"
        spec = str(args[0]) if args and args[0] else "*"
        # Les formes imbriquées (`table(col)`) ou renommées (`alias:col`)
        # dépassent ce que cette fausse base sait faire : on ne projette pas.
        if spec != "*" and not any(c in spec for c in "(:*"):
            self._colonnes = [c.strip() for c in spec.split(",") if c.strip()]
        return self

    def delete(self):
        self._op = "delete"
        return self

    def insert(self, payload):
        self._op = "insert"
        self._payload = copy.deepcopy(payload)   # envoyé en JSON : la base n'en garde qu'une copie
        return self

    def upsert(self, payload, **kwargs):
        self._op = "upsert"
        self._payload = copy.deepcopy(payload)   # envoyé en JSON : la base n'en garde qu'une copie
        self._on_conflict = kwargs.get("on_conflict")
        self._ignorer = bool(kwargs.get("ignore_duplicates"))
        return self

    def update(self, payload):
        self._op = "update"
        self._payload = copy.deepcopy(payload)   # envoyé en JSON : la base n'en garde qu'une copie
        return self

    def eq(self, col, val):
        self._filters.append(("eq", col, val))
        return self

    def gte(self, col, val):
        self._filters.append(("gte", col, val))
        return self

    def in_(self, col, vals):
        self._filters.append(("in", col, list(vals)))
        return self

    def lte(self, col, val):
        self._filters.append(("lte", col, val))
        return self

    def order(self, col, desc=False):
        self._order_col = col
        self._order_desc = desc
        return self

    def limit(self, n):
        self._limit = n
        return self

    def maybe_single(self):
        self._maybe_single = True
        return self

    def range(self, start, end):
        """Pagination PostgREST (bornes incluses)."""
        self._range = (int(start), int(end))
        return self

    # exec
    # Tables dont la clé primaire est un uuid en production. La fausse base
    # doit produire le même TYPE, sinon un code correct échoue ici (ou pire,
    # un code cassé passe) à cause d'une comparaison int/str.
    _UUID_PK = {"coach_conversations"}

    # Valeur par défaut de `max-rows` côté PostgREST/Supabase.
    MAX_ROWS = 1000

    # Index uniques de production (migration v41) : la fausse base les fait
    # respecter, sinon un code qui double une série passerait ici et
    # échouerait en production — ou l'inverse, un code qui suppose l'index
    # ne serait jamais confronté à son refus.
    UNIQUE = {"history": ("user_id", "date", "seance", "exercice", "serie"),
              "photos_corps": ("user_id", "date", "angle"),            # v50
              "fil_seances": ("user_id", "session_id"),                # v52
              "encouragements": ("auteur", "session_id"),              # v52
              "amities": ("demandeur", "destinataire"),                # v52, paire sans ordre
              "defis_participants": ("defi_id", "user_id"),            # v53
              "sante_exercices": ("user_id", "source_id")}             # v55

    # Index sur une expression : (least, greatest) — A→B et B→A sont la même paire.
    PAIRE_SANS_ORDRE = {"amities"}

    def _cle_unique(self, row):
        cols = self.UNIQUE.get(self._table)
        if not cols or any(row.get(c) is None for c in cols):
            return None  # NULL n'entre jamais en collision (comme PostgreSQL)
        cle = tuple(row.get(c) for c in cols)
        return tuple(sorted(cle)) if self._table in self.PAIRE_SANS_ORDRE else cle

    def _verifier_unicite(self, rows):
        vues = set()
        for r in rows:
            k = self._cle_unique(r)
            if k is None:
                continue
            if k in vues:
                raise Exception("{'code': '23505', 'message': 'duplicate key value violates "
                                "unique constraint \"history_serie_unique\"'}")
            vues.add(k)

    def _apply_defaults(self, row):
        """Valeurs par défaut du schéma SQL (migration v32 : programs.version)."""
        if self._table == "programs":
            row.setdefault("version", 1)

    def _next_pk(self):
        if self._table in self._UUID_PK:
            import uuid as _uuid
            return str(_uuid.uuid4())
        return self._db.next_id()

    def _match(self, row):
        for op, col, val in self._filters:
            cur = row.get(col)
            if op == "eq" and cur != val:
                return False
            if op == "in" and cur not in val:
                return False
            if op == "gte" and not (cur is not None and str(cur) >= str(val)):
                return False
            if op == "lte" and not (cur is not None and str(cur) <= str(val)):
                return False
        return True

    def _verifier_colonnes(self):
        """Refuse un nom de colonne absent du schéma de production, avec les
        codes de PostgREST : 42703 en lecture, filtre ou tri ; PGRST204 en
        écriture (les replis du code reconnaissent ces deux formes)."""
        from core.schema import ATTENDU
        connues = ATTENDU.get(self._table)
        if connues is None or getattr(self._db, "schema_libre", False):
            return
        lues = list(self._colonnes or [])
        lues += [col for _op, col, _v in self._filters]
        if self._order_col:
            lues.append(self._order_col)
        if self._on_conflict:
            lues += [c.strip() for c in self._on_conflict.split(",")]
        for c in lues:
            if c not in connues:
                raise Exception("{'code': '42703', 'details': None, 'hint': None, "
                                f"'message': 'column {self._table}.{c} does not exist'}}")
        if self._op in ("insert", "upsert", "update"):
            payload = self._payload if isinstance(self._payload, list) else [self._payload or {}]
            for p in payload:
                for c in p:
                    if c not in connues:
                        raise Exception("{'code': 'PGRST204', 'details': None, 'hint': None, "
                                        f"'message': \"Could not find the '{c}' column of "
                                        f"'{self._table}' in the schema cache\"}}")

    def execute(self):
        """Comme PostgREST, la réponse est du JSON neuf : modifier une liste
        lue ne modifie pas la base. Sans cette copie, une valeur changée en
        place « s'écrivait » toute seule dans la fausse base, et l'état du
        compte perdu en production passait tous les tests (audit du 18/10, C1)."""
        reponse = self._executer()
        reponse.data = copy.deepcopy(reponse.data)
        return reponse

    def _executer(self):
        self._verifier_colonnes()
        rows = self._db.tables.setdefault(self._table, [])
        if self._op == "insert":
            payload = self._payload if isinstance(self._payload, list) else [self._payload]
            # PostgREST renvoie les lignes INSÉRÉES (avec leur id généré) :
            # plusieurs appels s'en servent (création de conversation, save_hist).
            inserted = []
            for p in payload:
                p = dict(p)
                p.setdefault("id", self._next_pk())
                self._apply_defaults(p)
                inserted.append(p)
            self._verifier_unicite(rows + inserted)   # tout ou rien, comme un INSERT
            rows.extend(inserted)
            return FakeResponse([dict(p) for p in inserted])
        if self._op == "upsert":
            payload = self._payload if isinstance(self._payload, list) else [self._payload]
            key = self._on_conflict or ("id" if self._table == "profiles" else "user_id")
            keys = [k.strip() for k in key.split(",")]
            cols = self.UNIQUE.get(self._table)
            if cols and tuple(keys) != cols:
                # PostgreSQL : ON CONFLICT doit viser un index unique existant.
                pass
            written = []
            for p in payload:
                p = dict(p)
                existing = next((r for r in rows
                                 if all(r.get(k) == p.get(k) for k in keys)), None)
                if existing and getattr(self, "_ignorer", False):
                    continue   # ON CONFLICT DO NOTHING : rien n'est renvoyé
                if existing:
                    existing.update(p)
                    written.append(dict(existing))
                else:
                    p.setdefault("id", p.get("id") or self._next_pk())
                    self._apply_defaults(p)
                    rows.append(p)
                    written.append(dict(p))
            return FakeResponse(written)
        matched = [r for r in rows if self._match(r)]
        if self._op == "delete":
            self._db.tables[self._table] = [r for r in rows if not self._match(r)]
            return FakeResponse(matched)
        if self._op == "update":
            avant = [dict(r) for r in matched]
            for r in matched:
                r.update(self._payload or {})
            try:
                self._verifier_unicite(rows)
            except Exception:
                for r, a in zip(matched, avant):   # UPDATE refusé en bloc
                    r.clear()
                    r.update(a)
                raise
            return FakeResponse(matched)
        # select
        if self._order_col:
            matched = sorted(matched, key=lambda r: r.get(self._order_col) or 0,
                             reverse=self._order_desc)
        if self._limit is not None:
            matched = matched[: self._limit]
        # PostgREST plafonne les réponses à `max-rows` SANS le signaler : au-delà,
        # la liste est simplement tronquée. Le reproduire ici est le seul moyen
        # qu'un test remarque une lecture non paginée (sinon la fausse base
        # renvoie tout, et le bug n'apparaît qu'en production, une fois
        # l'historique assez long).
        if self._range is not None:
            start, end = self._range
            matched = matched[start:end + 1][:self.MAX_ROWS]
        else:
            matched = matched[:self.MAX_ROWS]
        if self._colonnes is not None:
            matched = [{c: r.get(c) for c in self._colonnes} for r in matched]
        if self._maybe_single:
            return FakeResponse(matched[0] if matched else None)
        return FakeResponse(matched)


class FakeAdmin:
    def __init__(self):
        self.deleted_users = []

    def delete_user(self, uid):
        self.deleted_users.append(uid)

    def get_user_by_id(self, uid):
        if uid in self.deleted_users:
            raise Exception("User not found")
        return types.SimpleNamespace(user=types.SimpleNamespace(id=uid))

    def list_users(self, page=None, per_page=None):
        return []


class FakeAuth:
    def __init__(self):
        self.admin = FakeAdmin()


class FakeDossier:
    """Un dossier de Supabase Storage : {chemin: octets}. `pannes` fait
    échouer l'opération nommée (upload, download, remove)."""
    def __init__(self, store, pannes):
        self._store, self._pannes = store, pannes

    def _peut(self, op):
        if op in self._pannes:
            raise Exception(f"storage {op} indisponible")

    def upload(self, path, file, file_options=None):
        self._peut("upload")
        if path in self._store:
            raise Exception("The resource already exists")
        self._store[path] = bytes(file)
        return types.SimpleNamespace(path=path)

    def download(self, path, options=None):
        self._peut("download")
        if path not in self._store:
            raise Exception("Object not found")
        return self._store[path]

    def remove(self, paths):
        self._peut("remove")
        return [{"name": p} for p in paths if self._store.pop(p, None) is not None]


class FakeStorage:
    def __init__(self):
        self.dossiers = {}
        self.pannes = set()

    def from_(self, nom):
        return FakeDossier(self.dossiers.setdefault(nom, {}), self.pannes)


class FakeSupabase:
    def __init__(self):
        self.tables = {}
        self.auth = FakeAuth()
        self.storage = FakeStorage()
        self._id = 0

    def next_id(self):
        self._id += 1
        return self._id

    def table(self, name):
        return FakeQuery(self, name)


# ── Fixtures ─────────────────────────────────────────────────────

USER_ID = "u-test-0001"
CSRF = "test-csrf-token"


@pytest.fixture(autouse=True)
def quota_neuf():
    """Chaque test repart avec son quota de requêtes complet.

    Le limiteur est **process-wide** et compte par route : les 60 requêtes par
    minute de `/accueil` étaient partagées par TOUS les tests d'une exécution.
    Ajouter huit tests sur cette page suffisait à dépasser le seuil — et ce
    sont des tests voisins, écrits des mois plus tôt, qui recevaient un 429 et
    tombaient. Un échec qui désigne le mauvais coupable est pire qu'un échec.

    On remet le compteur à zéro plutôt que de désactiver le limiteur : un test
    qui voudrait vérifier qu'une route se bride peut toujours le faire, en
    envoyant lui-même sa rafale.
    """
    from core.limiter import limiter
    try:
        limiter.reset()
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def partage_neuf():
    """État partagé (`core/partage.py`) vierge à chaque test.

    `PARTAGE_TEST` choisit le stockage de TOUTE la suite : vide = mémoire du
    processus (défaut), `fakeredis` = un Redis simulé neuf par test, ou une URL
    `redis://…` = un vrai serveur, vidé avant chaque test. La CI rejoue la
    suite en `fakeredis` : cache, verrous, quotas et tâches IA y passent par
    Redis comme en production à plusieurs instances.
    """
    import os
    from core import partage
    choix = os.getenv("PARTAGE_TEST", "")
    if choix == "fakeredis":
        import fakeredis
        partage.utiliser(fakeredis.FakeRedis(decode_responses=True))
    elif choix.startswith(("redis://", "rediss://")):
        import redis
        client = redis.Redis.from_url(choix, decode_responses=True)
        client.flushdb()
        partage.utiliser(client)
    else:
        partage.utiliser(None)
    partage.reinitialiser()
    # Un manque de colonne signalé par un test (base en retard simulée) ne
    # doit pas allumer l'alerte de /admin du test suivant.
    from core import schema
    schema.reinitialiser()
    yield


def prog_lu(user_id=USER_ID):
    """Le programme tel que l'app le lit : depuis la v47, badges, défis,
    plats et cibles nutrition vivent dans `etat_compte` et y sont superposés
    (core/db_etat.py). Lire `programs.data` à la main ne les voit plus."""
    import core.db as core_db
    core_db.vider_cache()
    return core_db.get_prog(user_id)


@pytest.fixture()
def fake_db():
    import core.db as core_db
    fake = FakeSupabase()
    core_db.use_client(fake)
    import core.db_calques as db_calques
    import core.db_reglages as db_reglages
    db_reglages._oublier_absence()  # tables `reglages` et `calques_seance`
    db_calques._oublier_absence()   # présentes par défaut
    import core.db_etat as db_etat
    db_etat._oublier_absence()
    core_db._data_cache.clear()
    core_db._prog_base.clear()
    yield fake
    core_db.use_client(None)
    core_db._data_cache.clear()
    core_db._prog_base.clear()


@pytest.fixture()
def client(fake_db):
    import app as appmod
    appmod.app.config["TESTING"] = True
    return appmod.app.test_client()


@pytest.fixture()
def logged_in(client):
    """Session authentifiée + onboardée + VIP PAYANT (is_vip_full) — cache frais
    → pas de hit DB."""
    import time
    with client.session_transaction() as s:
        s["user_id"] = USER_ID
        s["email"] = "test@example.com"
        s["fournisseurs"] = ["google"]
        s["onboarded"] = True
        s["is_vip"] = True
        s["is_vip_full"] = True
        s["is_vip_ts"] = time.time()
        s["_csrf"] = CSRF
    return client

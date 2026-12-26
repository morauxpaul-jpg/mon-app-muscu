"""Santé — les tables de la montre (v55) : accord, pas du jour, exercices.

Le client porte la clé service_role : chaque requête filtre par `user_id`.

Base en retard (tables absentes) : `SanteIndisponible`. La page le dit, le
reste de l'app n'en sait rien ; le manque est signalé à /admin.
"""
import datetime as _dt

from core.db_base import _fetch_all, get_client
from core.hist import CARDIO_PREFIX

TABLE_LIAISON = "sante_liaison"
TABLE_JOURS = "sante_jours"
TABLE_EXERCICES = "sante_exercices"
COLONNES_EXERCICES_SANTE = ("id, source_id, activite, libelle, date, debut, fin, duree_min, "
                            "distance_km, calories, fc_moy, etat, serie")


class SanteIndisponible(Exception):
    """Les tables manquent (migration v55 pas encore passée)."""


def _maintenant() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def _sante(faire):
    try:
        return faire()
    except Exception as e:
        from core.schema import signaler
        msg = str(e).lower()
        if "sante_" in msg and any(m in msg for m in (
                "does not exist", "42p01", "pgrst205", "schema cache")) and signaler(e):
            raise SanteIndisponible() from e
        raise


def lire_liaison(user_id: str) -> dict | None:
    r = _sante(lambda: get_client().table(TABLE_LIAISON).select("poids, accord_le, synchro_le")
               .eq("user_id", user_id).limit(1).execute())
    return (r.data or [None])[0]


def lier_montre(user_id: str, poids: bool) -> None:
    """Enregistre l'accord. Redonné, il remplace le précédent, date comprise."""
    _sante(lambda: get_client().table(TABLE_LIAISON).upsert(
        {"user_id": user_id, "poids": bool(poids), "accord_le": _maintenant()},
        on_conflict="user_id").execute())


def noter_synchro(user_id: str) -> None:
    get_client().table(TABLE_LIAISON).update({"synchro_le": _maintenant()}) \
        .eq("user_id", user_id).execute()


def list_jours_sante(user_id: str, depuis: str = "2000-01-01") -> list[dict]:
    return _sante(lambda: _fetch_all(lambda: (
        get_client().table(TABLE_JOURS).select("date, pas, poids_kg")
        .eq("user_id", user_id).gte("date", depuis).order("date"))))


def enregistrer_jours_sante(user_id: str, jours: list[dict]) -> None:
    """Une ligne par jour ; seules les colonnes envoyées changent (les pas
    n'effacent pas la pesée du jour, ni l'inverse)."""
    if jours:
        maintenant = _maintenant()
        get_client().table(TABLE_JOURS).upsert(
            [{"user_id": user_id, "updated_at": maintenant, **j} for j in jours],
            on_conflict="user_id,date").execute()


def list_exercices_sante(user_id: str, jours: list[str] | None = None) -> list[dict]:
    """Tous les exercices reçus, ou seulement ceux de ces jours."""
    def requete():
        q = get_client().table(TABLE_EXERCICES).select(COLONNES_EXERCICES_SANTE).eq("user_id", user_id)
        return (q if jours is None else q.in_("date", jours)).order("id")
    lignes = _sante(lambda: _fetch_all(requete))
    for r in lignes:       # PostgreSQL rend un `numeric` en nombre ou en texte
        r["duree_min"], r["distance_km"] = float(r["duree_min"]), float(r["distance_km"])
    return lignes


def heures_des_series(user_id: str, jours: list[str]) -> list[dict]:
    """Quand chaque série de musculation de ces jours a été notée."""
    if not jours:
        return []
    lignes = _fetch_all(lambda: (
        get_client().table("history").select("date, seance, exercice, created_at")
        .eq("user_id", user_id).in_("date", jours).order("id")))
    return [r for r in lignes if not str(r["exercice"]).startswith(CARDIO_PREFIX)]


def enregistrer_exercices_sante(user_id: str, exercices: list[dict]) -> None:
    if exercices:
        get_client().table(TABLE_EXERCICES).upsert(
            [{"user_id": user_id, **x} for x in exercices],
            on_conflict="user_id,source_id").execute()


def marquer_exercice_sante(user_id: str, exercice_id: int, etat: str, serie: int | None = None) -> None:
    get_client().table(TABLE_EXERCICES).update({"etat": etat, "serie": serie}) \
        .eq("user_id", user_id).eq("id", int(exercice_id)).execute()


def delier_montre(user_id: str) -> None:
    """Retire l'accord : plus rien n'est accepté du téléphone."""
    _sante(lambda: get_client().table(TABLE_LIAISON).delete().eq("user_id", user_id).execute())


def effacer_sante(user_id: str) -> None:
    for table in (TABLE_EXERCICES, TABLE_JOURS, TABLE_LIAISON):
        _sante(lambda t=table: get_client().table(t).delete().eq("user_id", user_id).execute())


def export_sante(user_id: str) -> dict:
    return {"accord": lire_liaison(user_id), "jours": list_jours_sante(user_id),
            "exercices": list_exercices_sante(user_id)}

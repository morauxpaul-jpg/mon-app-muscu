"""La séance de musculation que la montre a suivie, retrouvée dans l'app.

L'app note déjà les séries : cette séance-là ne se propose pas en cardio, elle
compterait deux fois. Ce que la montre sait en plus (calories, fréquence
cardiaque) s'affiche dans le bilan de la séance, et nulle part ailleurs.

Le type envoyé ne suffit pas : Samsung Health range « Machines de
musculation » dans Santé Connect sous un type sans nom (26/12/2026, 72 min
proposées en « Autre »). L'heure des séries tranche : trois séries notées
pendant l'exercice, c'est la musculation. Sans Flask ni base.
"""
from datetime import date, timedelta

from core.sante import MUSCU, lire_instant

SERIES_MIN = 3                    # une série corrigée le soir ne suffit pas
MARGE = timedelta(minutes=10)     # montre arrêtée avant de noter les dernières séries


def a_reconnaitre(ex: dict) -> bool:
    """Musculation annoncée, ou exercice dont le type ne dit rien. Un « Autre »
    ajouté au cardio y reste : c'est la réponse de l'utilisateur."""
    if ex.get("etat") == "ajoute":
        return False
    return ex["activite"] == MUSCU or (ex["activite"] == "Autre" and not ex.get("libelle"))


def jours_utiles(exercices: list) -> list[str]:
    """Les jours d'historique à lire : celui de l'exercice et la veille, où
    l'app range une séance faite après minuit."""
    jours = {date.fromisoformat(str(e["date"])[:10]) for e in exercices if a_reconnaitre(e)}
    return sorted({(j - timedelta(days=n)).isoformat() for j in jours for n in (0, 1)})


def seance_de(ex: dict, series: list) -> tuple | None:
    """(date, séance) de l'app que cet exercice a suivie, ou None.
    `series` : [{date, seance, created_at}], sans le cardio."""
    debut, fin = lire_instant(ex["debut"]), lire_instant(ex["fin"])
    if not (a_reconnaitre(ex) and debut and fin):
        return None
    pendant, du_jour = {}, set()
    for s in series:
        cle, t = (str(s["date"])[:10], s["seance"]), lire_instant(s.get("created_at"))
        if cle[0] == str(ex["date"])[:10]:
            du_jour.add(cle)
        if t and debut <= t <= fin + MARGE:
            pendant[cle] = pendant.get(cle, 0) + 1
    annoncee = ex["activite"] == MUSCU
    if pendant:
        cle = max(sorted(pendant), key=pendant.get)
        if annoncee or pendant[cle] >= SERIES_MIN:
            return cle
    # Séries notées après coup : la seule séance du jour est la bonne.
    return next(iter(du_jour)) if annoncee and len(du_jour) == 1 else None


def reconnues(exercices: list, series: list) -> dict:
    """{id de l'exercice: (date, séance)}."""
    trouvees = {e["id"]: seance_de(e, series) for e in exercices}
    return {i: cle for i, cle in trouvees.items() if cle}


def mesures(exercices: list, series: list, jour: str, seance: str) -> dict | None:
    """Ce que la montre a mesuré pendant cette séance, ou None. Plusieurs
    enregistrements (montre arrêtée puis relancée) s'additionnent ; la
    fréquence cardiaque est la moyenne pondérée par la durée."""
    siens = [e for e in exercices if seance_de(e, series) == (jour, seance)]
    calories = sum(int(e.get("calories") or 0) for e in siens)
    avec_fc = [(float(e["duree_min"]), int(e["fc_moy"])) for e in siens if e.get("fc_moy")]
    duree = sum(d for d, _ in avec_fc)
    fc = round(sum(d * f for d, f in avec_fc) / duree) if duree else 0
    return {"calories": calories, "fc_moy": fc} if calories or fc else None

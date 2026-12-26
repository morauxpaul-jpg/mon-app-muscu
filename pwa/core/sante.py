"""Santé : ce que la montre range dans Santé Connect, lu par l'app Android.

Le téléphone envoie des pas par jour, des exercices et des pesées
(android/…/SantePlugin.kt). Ce module, sans Flask ni base, décide de ce qui
est recevable et de la forme que ça prend. Les choix :

* **Un exercice est proposé, pas ajouté.** Samsung Health enregistre tout
  seul une marche de dix minutes. Ajoutée d'office, elle compterait comme
  une séance : régularité, défis entre amis, badges.
* **La musculation n'est jamais proposée** : l'app la suit déjà, série par
  série. Ses calories vont au bilan de la séance (core/sante_muscu.py).
* **Un même exercice peut arriver deux fois**, par deux apps (Samsung Health
  et Basic-Fit) : deux créneaux qui se recouvrent sont le même exercice.
* **La dépense de la montre ne touche pas la cible calorique** : le facteur
  d'activité du profil la compte déjà (core/nutrition_cibles.py).
"""
from datetime import date, datetime, timedelta, timezone

from core.cardio_activites import ACTIVITES_MAP, KM_BASED_ACTIVITES, _estimate_calories
from core.cardio_duree import reps_de
from core.dates import PARIS_TZ, continuous_week
from core.seance_cardio import completer_mesures

JOURS_MAX = 40              # Santé Connect ne donne que 30 jours en arrière
EXERCICES_MAX = 200
PAS_MAX = 200000
RECOUVREMENT = 0.5          # part du plus court créneau au-delà de laquelle c'est le même
MARQUE = "Import montre"    # dans la remarque de la ligne d'historique

# Types d'exercice de Santé Connect (ExerciseSessionRecord.EXERCISE_TYPE_*).
# Ici plutôt que dans l'app Android : un type mal rangé se corrige alors sans
# réinstaller d'APK. (activité de l'app, nom précis quand il en dit plus)
TYPES = {
    2: ("Autre", "Badminton"), 5: ("Autre", "Basket"), 8: ("Vélo", ""),
    9: ("Vélo", "Vélo d'appartement"), 11: ("Autre", "Boxe"), 16: ("Autre", "Danse"),
    25: ("Elliptique", ""), 32: ("Autre", "Golf"), 35: ("Autre", "Handball"),
    36: ("HIIT", ""), 37: ("Marche", "Randonnée"), 39: ("Autre", "Patinage"),
    44: ("Autre", "Arts martiaux"), 48: ("Autre", "Pilates"), 51: ("Autre", "Escalade"),
    53: ("Rameur", "Aviron"), 54: ("Rameur", ""), 55: ("Autre", "Rugby"),
    56: ("Course", ""), 57: ("Course", "Tapis"), 60: ("Autre", "Roller"),
    61: ("Autre", "Ski"), 62: ("Autre", "Snowboard"), 64: ("Autre", "Football"),
    66: ("Autre", "Squash"), 68: ("Montée d'escaliers", ""), 69: ("Montée d'escaliers", ""),
    73: ("Natation", "Eau libre"), 74: ("Natation", ""), 75: ("Autre", "Tennis de table"),
    76: ("Autre", "Tennis"), 78: ("Autre", "Volley"), 79: ("Marche", ""),
    83: ("Autre", "Yoga"),
}
MUSCU = "Musculation"
TYPES_MUSCU = {13, 70, 81}  # callisthénie, musculation, haltérophilie
ECARTES = {33, 71}          # respiration guidée, étirements : pas un cardio


def _nombre(v, plafond) -> float:
    """Nombre fini entre 0 et `plafond`, sinon 0 : une valeur absurde est une
    valeur absente."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 0.0
    return float(v) if 0 <= v <= plafond else 0.0   # NaN et infini échouent


def _jour(v, aujourdhui: date):
    """La date si elle est lisible, récente et pas à venir, sinon None."""
    try:
        d = date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None
    return d if aujourdhui - timedelta(days=JOURS_MAX) <= d <= aujourdhui else None


def lire_instant(v):
    """Instant ISO (« 2026-12-24T09:30:00Z ») en UTC, ou None."""
    try:
        t = datetime.fromisoformat(str(v or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone(timezone.utc) if t.tzinfo else None


def _liste(v, maximum) -> list:
    return [x for x in v[:maximum] if isinstance(x, dict)] if isinstance(v, list) else []


def lire_pas(brut, aujourdhui: date) -> list[dict]:
    """[{date, pas}] : un par jour, dates et valeurs vérifiées."""
    out = {}
    for x in _liste(brut, JOURS_MAX + 5):
        d, pas = _jour(x.get("date"), aujourdhui), int(_nombre(x.get("pas"), PAS_MAX))
        if d and pas:
            out[d.isoformat()] = pas
    return [{"date": d, "pas": p} for d, p in sorted(out.items())]


def lire_pesees(brut, aujourdhui: date) -> list[dict]:
    """[{date, poids_kg}] : la dernière pesée reçue pour chaque jour."""
    out = {}
    for x in _liste(brut, EXERCICES_MAX):
        d, kg = _jour(x.get("date"), aujourdhui), round(_nombre(x.get("kg"), 499), 1)
        if d and kg >= 20:
            out[d.isoformat()] = kg
    return [{"date": d, "poids_kg": kg} for d, kg in sorted(out.items())]


def lire_exercices(brut, aujourdhui: date) -> list[dict]:
    """Les exercices recevables, dans la forme de la table `sante_exercices`."""
    out = []
    for x in _liste(brut, EXERCICES_MAX):
        type_ = x.get("type")
        jour = _jour(x.get("date"), aujourdhui)
        debut, fin = lire_instant(x.get("debut")), lire_instant(x.get("fin"))
        source_id = str(x.get("id") or "").strip()[:200]
        if type_ in ECARTES or not (jour and debut and fin and source_id):
            continue
        duree = round((fin - debut).total_seconds() / 60.0, 4)
        if not 1 <= duree <= 1440:
            continue
        activite, libelle = (MUSCU, "") if type_ in TYPES_MUSCU else TYPES.get(type_, ("Autre", ""))
        # Ailleurs, la « distance » de l'app compte des rounds ou des étages :
        # des kilomètres y seraient faux.
        km = _nombre(x.get("distance_m"), 1_000_000) / 1000 if activite in KM_BASED_ACTIVITES else 0
        out.append({
            "source_id": source_id, "activite": activite, "libelle": libelle,
            "date": jour.isoformat(), "debut": debut.isoformat(), "fin": fin.isoformat(),
            "duree_min": duree, "distance_km": round(km, 2),
            "calories": int(round(_nombre(x.get("calories"), 30000))),
            "fc_moy": int(round(_nombre(x.get("fc_moy"), 250))), "etat": "propose",
        })
    return out


def meme_creneau(a: dict, b: dict) -> bool:
    """Deux exercices qui se recouvrent sur plus de la moitié du plus court. Une
    course au milieu de la musculation n'en est pas un double."""
    if (a["activite"] == MUSCU) != (b["activite"] == MUSCU):
        return False
    a1, a2, b1, b2 = (lire_instant(x) for x in (a["debut"], a["fin"], b["debut"], b["fin"]))
    if not (a1 and a2 and b1 and b2):
        return False
    commun = (min(a2, b2) - max(a1, b1)).total_seconds()
    return commun > RECOUVREMENT * min((a2 - a1).total_seconds(), (b2 - b1).total_seconds())


def a_enregistrer(recus: list, connus: list) -> list[dict]:
    """Ce qu'il faut écrire : les exercices nouveaux, et ceux encore proposés
    dont les mesures ont changé (la fréquence cardiaque arrive parfois après).
    Un exercice déjà ajouté ou ignoré ne revient pas."""
    par_id = {c["source_id"]: c for c in connus}
    gardes, out = list(connus), []
    for x in recus:
        connu = par_id.get(x["source_id"])
        if connu:
            mesures = ("duree_min", "distance_km", "calories", "fc_moy", "activite")
            if connu.get("etat") == "propose" and any(connu.get(m) != x[m] for m in mesures):
                out.append(x)
            continue
        if any(meme_creneau(x, g) for g in gardes):
            continue
        gardes.append(x)
        par_id[x["source_id"]] = {**x, "etat": "ajoute"}   # deux fois dans le même envoi
        out.append(x)
    return out


def _cardio_connu(historique: list, ajoutes: list) -> dict:
    """{(date, activité): [durées]} des cardios de l'historique, sauf ceux que
    la montre y a mis : deux marches de 30 minutes le même jour sont deux
    exercices, ajouter la première ne doit pas cacher la seconde."""
    comptees = {(str(a["date"])[:10], a["activite"], a.get("serie")) for a in ajoutes}
    out = {}
    for r in historique or []:
        exo, jour = str(r.get("Exercice") or ""), str(r.get("Date") or "")[:10]
        if not exo.startswith("CARDIO:"):
            continue
        if vient_de_la_montre(r) and (jour, exo[7:], int(r.get("Série") or 0)) in comptees:
            continue
        duree = r.get("Duree") if r.get("Duree") is not None else r.get("Reps")
        out.setdefault((jour, exo[7:]), []).append(float(duree or 0))
    return out


def a_proposer(exercices: list, historique: list) -> list[dict]:
    """Les exercices en attente, le plus récent d'abord, sans ceux déjà dans
    l'historique (saisis à la main, au GPS, importés) : même jour, même
    activité, durée à deux minutes près. Une ligne n'en cache qu'un."""
    connu = _cardio_connu(historique, [e for e in exercices if e.get("etat") == "ajoute"])
    out = []
    attente = [e for e in exercices if e.get("etat") == "propose" and e["activite"] != MUSCU]
    for p in sorted(attente, key=lambda e: str(e["debut"])):
        durees = connu.get((str(p["date"])[:10], p["activite"]), [])
        proche = next((d for d in durees if abs(d - float(p["duree_min"])) <= 2), None)
        if proche is None:
            out.append(p)
        else:
            durees.remove(proche)
    return out[::-1]


def ligne_historique(ex: dict, poids_profil) -> dict:
    """L'exercice dans la forme que `append_exo_rows` attend, comme une saisie
    de la page Cardio. Sans calories mesurées, elles sont estimées."""
    activite, duree = ex["activite"], float(ex["duree_min"])
    km, vitesse = completer_mesures(activite, duree, float(ex.get("distance_km") or 0), 0)
    calories = int(ex.get("calories") or 0)
    if not calories:
        calories = _estimate_calories(ACTIVITES_MAP[activite][1], duree, float(poids_profil or 0))
    jetons = [f"FC:{ex['fc_moy']}" if ex.get("fc_moy") else "",
              f"Cal:{calories}" if calories else "",
              f"Vit:{vitesse:g}" if vitesse > 0 else "",
              MARQUE + (f" · {ex['libelle']}" if ex.get("libelle") else "")]
    jour = date.fromisoformat(str(ex["date"])[:10])
    return {
        "Semaine": continuous_week(jour), "Séance": f"Cardio {activite}",
        "Exercice": f"CARDIO:{activite}", "Série": 1, "Reps": reps_de(duree), "Duree": duree,
        "Poids": km, "Remarque": " | ".join(j for j in jetons if j), "Muscle": "Cardio",
        "Date": jour.isoformat(),
    }


def vient_de_la_montre(ligne: dict) -> bool:
    return MARQUE in str(ligne.get("Remarque") or "")


def est_la_ligne(ligne: dict, ex: dict) -> bool:
    """Cette ligne d'historique est-elle celle que cet exercice a créée ?"""
    return (ex.get("etat") == "ajoute" and vient_de_la_montre(ligne)
            and str(ligne.get("Date") or "")[:10] == str(ex["date"])[:10]
            and ligne.get("Exercice") == f"CARDIO:{ex['activite']}"
            and int(ligne.get("Série") or 0) == int(ex.get("serie") or 0))


def quand(instant) -> str:
    """« 25/12 à 09:41 », à l'heure de Paris ; vide si jamais synchronisé."""
    t = lire_instant(instant)
    return t.astimezone(PARIS_TZ).strftime("%d/%m à %H:%M") if t else ""


def resume_pas(jours: list, aujourdhui: date) -> dict:
    """Les pas du jour, les sept derniers jours et leur moyenne (jours
    mesurés seulement : un jour sans montre n'est pas un jour à zéro)."""
    pas = {str(j["date"])[:10]: int(j["pas"]) for j in jours if j.get("pas")}
    semaine = [aujourdhui - timedelta(days=i) for i in range(6, -1, -1)]
    valeurs = [pas.get(d.isoformat(), 0) for d in semaine]
    haut = max(valeurs) or 1
    mesures = [v for v in valeurs[:-1] if v]     # aujourd'hui n'est pas fini
    return {
        "aujourdhui": valeurs[-1],
        "barres": [{"jour": "LMMJVSD"[d.weekday()], "date": d.isoformat(), "pas": v,
                    "haut": round(100 * v / haut), "actuel": d == aujourdhui}
                   for d, v in zip(semaine, valeurs)],
        "moyenne": round(sum(mesures) / len(mesures)) if mesures else 0,
        "vide": not any(valeurs),
    }

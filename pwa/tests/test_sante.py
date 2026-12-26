"""Santé : pas, exercices et poids de la montre (page /sante, migration v55).

Ce que ces tests tiennent, dans l'ordre de ce qui coûterait le plus cher :
rien n'entre sans accord ; un exercice n'est jamais ajouté tout seul ni deux
fois ; une pesée saisie n'est jamais écrasée ; rien de la montre ne part au
coach IA ; tout s'efface ; et sans la migration, l'app marche comme avant.
"""
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import CSRF, USER_ID, FakeSupabase
from core import sante
from core.dates import today_paris

PWA = Path(__file__).resolve().parents[1]
JOUR = date(2026, 12, 24)
UA_NATIF = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/120 MuscuTrackerApp/1"}


def _ex(id_="a", type_=56, jour=JOUR, heure=9, duree=30, **k):
    debut = datetime(jour.year, jour.month, jour.day, heure, tzinfo=timezone.utc)
    return {"id": id_, "type": type_, "date": jour.isoformat(), "debut": debut.isoformat(),
            "fin": (debut + timedelta(minutes=duree)).isoformat(),
            "distance_m": 5000, "calories": 320.4, "fc_moy": 148, **k}


# ── Ce qui est recevable ─────────────────────────────────────────


def test_les_types_menent_a_des_activites_que_lapp_connait():
    from core.cardio_activites import ACTIVITES_MAP
    assert {a for a, _ in sante.TYPES.values()} <= set(ACTIVITES_MAP)
    assert not set(sante.TYPES) & (sante.ECARTES | sante.TYPES_MUSCU)


def test_course_marche_et_natation_arrivent_avec_leurs_mesures():
    lus = sante.lire_exercices([_ex("c", 56), _ex("m", 79), _ex("n", 74)], JOUR)
    assert [e["activite"] for e in lus] == ["Course", "Marche", "Natation"]
    assert lus[0] == {"source_id": "c", "activite": "Course", "libelle": "", "date": "2026-12-24",
                      "debut": "2026-12-24T09:00:00+00:00", "fin": "2026-12-24T09:30:00+00:00",
                      "duree_min": 30.0, "distance_km": 5.0, "calories": 320, "fc_moy": 148, "etat": "propose"}


def test_la_musculation_est_gardee_mais_jamais_proposee():
    """Gardée pour le bilan de la séance (tests/test_sante_muscu.py)."""
    lus = sante.lire_exercices([_ex(f"x{t}", t) for t in (13, 33, 70, 71, 81)], JOUR)
    assert [(e["source_id"], e["activite"]) for e in lus] == [
        ("x13", "Musculation"), ("x70", "Musculation"), ("x81", "Musculation")]
    assert sante.a_proposer([{**e, "id": 1} for e in lus], []) == []


def test_une_course_pendant_la_musculation_nest_pas_un_doublon():
    recus = sante.lire_exercices([_ex("muscu", 70, heure=9, duree=70), _ex("course", 56, heure=9, duree=10)], JOUR)
    assert [e["source_id"] for e in sante.a_enregistrer(recus, [])] == ["muscu", "course"]


def test_un_type_inconnu_devient_autre():
    assert sante.lire_exercices([_ex("x", 9999)], JOUR)[0]["activite"] == "Autre"


def test_des_etages_ne_deviennent_pas_des_kilometres():
    """Pour les escaliers et le HIIT, la « distance » de l'app est un compte."""
    lus = sante.lire_exercices([_ex("e", 68), _ex("h", 36)], JOUR)
    assert [(e["activite"], e["distance_km"]) for e in lus] == [("Montée d'escaliers", 0), ("HIIT", 0)]


@pytest.mark.parametrize("abime", [
    {"debut": "hier"}, {"fin": "2026-12-24T08:00:00Z"}, {"id": ""}, {"date": "2027-01-01"},
    {"date": "2026-01-01"}, {"debut": "2026-12-24T09:00:00"},          # sans fuseau
])
def test_un_exercice_abime_est_ecarte(abime):
    assert sante.lire_exercices([{**_ex(), **abime}], JOUR) == []


def test_des_mesures_absurdes_valent_une_mesure_absente():
    e = sante.lire_exercices([_ex(distance_m=float("nan"), calories=-3, fc_moy="148")], JOUR)[0]
    assert (e["distance_km"], e["calories"], e["fc_moy"]) == (0, 0, 0)


@pytest.mark.parametrize("brut", [None, "x", 3, {"a": 1}, [None, "x", 3], [{}]])
def test_un_envoi_malforme_ne_fait_pas_derreur(brut):
    assert sante.lire_pas(brut, JOUR) == []
    assert sante.lire_exercices(brut, JOUR) == []
    assert sante.lire_pesees(brut, JOUR) == []


def test_les_pas_sont_verifies():
    lus = sante.lire_pas([{"date": "2026-12-24", "pas": 8123}, {"date": "2026-12-25", "pas": 9},
                          {"date": "2026-12-23", "pas": 10 ** 9}, {"date": "2026-12-22", "pas": True}], JOUR)
    assert lus == [{"date": "2026-12-24", "pas": 8123}]


# ── Les doublons ─────────────────────────────────────────────────


def _ligne(x, **k):
    return {**sante.lire_exercices([x], JOUR)[0], "id": 1, "etat": "propose", "serie": None, **k}


def test_la_meme_seance_ecrite_par_deux_apps_nentre_quune_fois():
    a, b = _ex("samsung", 56, heure=9, duree=60), _ex("autre-app", 8, heure=9, duree=55)
    ecrits = sante.a_enregistrer(sante.lire_exercices([a, b], JOUR), [])
    assert [e["source_id"] for e in ecrits] == ["samsung"]


def test_deux_exercices_qui_se_suivent_restent_deux():
    ecrits = sante.a_enregistrer(sante.lire_exercices([_ex("a", heure=9), _ex("b", heure=10)], JOUR), [])
    assert len(ecrits) == 2


def test_un_exercice_ajoute_ou_ignore_ne_revient_pas():
    lus = sante.lire_exercices([_ex(fc_moy=150)], JOUR)
    for etat in ("ajoute", "ignore"):
        assert sante.a_enregistrer(lus, [_ligne(_ex(), etat=etat)]) == []


def test_un_exercice_propose_suit_les_mesures_arrivees_apres():
    connu = [_ligne(_ex(fc_moy=0))]
    assert sante.a_enregistrer(sante.lire_exercices([_ex(fc_moy=150)], JOUR), connu)[0]["fc_moy"] == 150
    assert sante.a_enregistrer(sante.lire_exercices([_ex(fc_moy=0)], JOUR), connu) == []


def _hist(activite="Course", duree=30.5, serie=1, remarque=""):
    return {"Date": "2026-12-24", "Séance": f"Cardio {activite}", "Exercice": f"CARDIO:{activite}",
            "Série": serie, "Reps": round(duree), "Duree": duree, "Remarque": remarque}


def test_un_cardio_deja_saisi_nest_pas_propose():
    ex = [_ligne(_ex())]
    assert sante.a_proposer(ex, [_hist()]) == []
    assert sante.a_proposer(ex, [_hist(duree=45)]) == ex
    assert sante.a_proposer(ex, [_hist("Marche")]) == ex


def test_deux_marches_egales_le_meme_jour_sont_deux_exercices():
    """Aller et retour du travail : ajouter la première ne cache pas la seconde."""
    a = _ligne(_ex("a", 79, heure=8), id=1, etat="ajoute", serie=1)
    b = _ligne(_ex("b", 79, heure=18), id=2)
    assert sante.a_proposer([a, b], [_hist("Marche", 30, 1, "Cal:120 | Import montre")]) == [b]


def test_une_ligne_saisie_ne_cache_quun_exercice():
    a, b = _ligne(_ex("a", 79, heure=8), id=1), _ligne(_ex("b", 79, heure=18), id=2)
    assert sante.a_proposer([a, b], [_hist("Marche", 30)]) == [b]


# ── Les pas, à l'affichage ───────────────────────────────────────


def test_la_moyenne_ignore_aujourdhui_et_les_jours_sans_mesure():
    r = sante.resume_pas([{"date": "2026-12-24", "pas": 1000}, {"date": "2026-12-23", "pas": 8000},
                          {"date": "2026-12-21", "pas": 10000}, {"date": "2026-11-01", "pas": 5}], JOUR)
    assert (r["aujourdhui"], r["moyenne"]) == (1000, 9000)
    assert [b["haut"] for b in r["barres"]] == [0, 0, 0, 100, 0, 80, 10]


# ── Les routes ───────────────────────────────────────────────────

AUJ = today_paris()


def _post(client, url, **corps):
    return client.post(url, json=corps, headers={"X-CSRFToken": CSRF})


def _lier(client, poids=False):
    assert _post(client, "/sante/lier", accord=True, poids=poids).status_code == 200


def _envoi(**k):
    return {"pas": [{"date": AUJ.isoformat(), "pas": 6400}],
            "exercices": [_ex("course", 56, AUJ, heure=0, duree=30)], "pesees": [], **k}


def _histo(fake_db):
    return [r for r in fake_db.tables.get("history", []) if r["user_id"] == USER_ID]


def test_rien_nentre_sans_accord(fake_db, logged_in):
    r = _post(logged_in, "/sante/synchro", **_envoi())
    assert (r.status_code, r.get_json()["error"]) == (409, "non_lie")
    assert not fake_db.tables.get("sante_jours") and not fake_db.tables.get("sante_exercices")


def test_laccord_doit_etre_explicite(fake_db, logged_in):
    for corps in ({}, {"accord": "oui"}, {"accord": 1}):
        assert _post(logged_in, "/sante/lier", **corps).status_code == 400
    assert not fake_db.tables.get("sante_liaison")


def test_un_exercice_est_propose_puis_ajoute_une_seule_fois(fake_db, logged_in):
    _lier(logged_in)
    r = _post(logged_in, "/sante/synchro", **_envoi()).get_json()
    assert (r["nouveaux"], r["change"]) == (1, True)
    assert _histo(fake_db) == [], "un exercice s'est ajouté sans geste"
    page = logged_in.get("/sante").get_data(as_text=True)
    assert "6 400" in page and "Course" in page and "320 kcal" in page

    # Le même envoi ne change plus rien.
    r = _post(logged_in, "/sante/synchro", **_envoi()).get_json()
    assert (r["nouveaux"], r["change"]) == (0, False)

    id_ = fake_db.tables["sante_exercices"][0]["id"]
    for _ in range(2):      # double appui
        assert logged_in.post(f"/sante/exercices/{id_}/ajouter", data={"_csrf": CSRF}).status_code == 302
    lignes = _histo(fake_db)
    assert len(lignes) == 1
    assert (lignes[0]["exercice"], float(lignes[0]["distance"])) == ("CARDIO:Course", 5.0)
    # Calories et vitesse ont leur colonne depuis la v44 ; la marque reste.
    assert (lignes[0]["remarque"], lignes[0]["calories"]) == ("FC:148 | Import montre", 320)
    # Ajouté : plus proposé, même après une nouvelle lecture.
    assert _post(logged_in, "/sante/synchro", **_envoi()).get_json()["nouveaux"] == 0
    assert "Rien en attente" in logged_in.get("/sante").get_data(as_text=True)


def test_ignorer_ne_revient_pas_et_nentre_pas(fake_db, logged_in):
    _lier(logged_in)
    _post(logged_in, "/sante/synchro", **_envoi())
    id_ = fake_db.tables["sante_exercices"][0]["id"]
    logged_in.post(f"/sante/exercices/{id_}/ignorer", data={"_csrf": CSRF})
    logged_in.post("/sante/exercices/ajouter-tout", data={"_csrf": CSRF})
    _post(logged_in, "/sante/synchro", **_envoi())
    assert _histo(fake_db) == []
    assert fake_db.tables["sante_exercices"][0]["etat"] == "ignore"


def test_tout_ajouter_garde_deux_marches_egales(fake_db, logged_in):
    _lier(logged_in)
    hier = AUJ - timedelta(days=1)
    _post(logged_in, "/sante/synchro", **_envoi(exercices=[
        _ex("aller", 79, hier, 8), _ex("retour", 79, hier, 18)]))
    logged_in.post("/sante/exercices/ajouter-tout", data={"_csrf": CSRF})
    assert sorted(r["serie"] for r in _histo(fake_db)) == [1, 2]


def test_lexercice_dun_autre_compte_est_hors_de_portee(fake_db, logged_in):
    fake_db.table("sante_exercices").insert({"user_id": "autre", **sante.lire_exercices(
        [_ex("z", jour=AUJ, heure=0)], AUJ)[0]}).execute()
    id_ = fake_db.tables["sante_exercices"][0]["id"]
    for geste in ("ajouter", "ignorer"):
        logged_in.post(f"/sante/exercices/{id_}/{geste}", data={"_csrf": CSRF})
    assert fake_db.tables["sante_exercices"][0]["etat"] == "propose" and _histo(fake_db) == []


# ── Le poids ─────────────────────────────────────────────────────


def _poids(fake_db):
    return {r["date"]: float(r["poids_kg"]) for r in fake_db.tables.get("body_weight", [])}


def _pesees(**k):
    return _envoi(exercices=[], pesees=[{"date": (AUJ - timedelta(days=int(j[1:]))).isoformat(), "kg": kg}
                                        for j, kg in k.items()])


def test_le_poids_ne_se_recopie_que_si_la_case_est_cochee(fake_db, logged_in):
    _lier(logged_in, poids=False)
    _post(logged_in, "/sante/synchro", **_pesees(j0=81.2))
    assert _poids(fake_db) == {}


def test_une_pesee_saisie_nest_pas_ecrasee_et_le_profil_suit(fake_db, logged_in):
    hier = (AUJ - timedelta(days=1)).isoformat()
    fake_db.table("profiles").insert({"id": USER_ID, "poids_kg": 85}).execute()
    fake_db.table("body_weight").insert({"user_id": USER_ID, "date": hier, "poids_kg": 85.0}).execute()
    _lier(logged_in, poids=True)
    assert _post(logged_in, "/sante/synchro", **_pesees(j1=70, j0=81.2)).get_json()["pesees"] == 1
    assert _poids(fake_db) == {hier: 85.0, AUJ.isoformat(): 81.2}
    assert float(fake_db.tables["profiles"][0]["poids_kg"]) == 81.2


def test_une_pesee_recopiee_puis_supprimee_ne_revient_pas(fake_db, logged_in):
    _lier(logged_in, poids=True)
    _post(logged_in, "/sante/synchro", **_pesees(j0=81.2))
    logged_in.post("/progres/poids/delete", data={"_csrf": CSRF, "date": AUJ.isoformat()})
    _post(logged_in, "/sante/synchro", **_pesees(j0=81.2))
    assert _poids(fake_db) == {}


# ── Arrêter, effacer, emporter ───────────────────────────────────


def _tout_remplir(fake_db, client):
    _lier(client, poids=True)
    _post(client, "/sante/synchro", **{**_envoi(), "pesees": [{"date": AUJ.isoformat(), "kg": 81.2}]})
    client.post("/sante/exercices/ajouter-tout", data={"_csrf": CSRF})
    client.post("/cardio/save", data={"_csrf": CSRF, "date": AUJ.isoformat(), "activite": "Course",
                                      "duree_min": "50"})
    assert len(_histo(fake_db)) == 2


def test_deconnecter_garde_les_donnees_et_ferme_la_porte(fake_db, logged_in):
    _tout_remplir(fake_db, logged_in)
    logged_in.post("/sante/deconnecter", data={"_csrf": CSRF})
    assert _post(logged_in, "/sante/synchro", **_envoi()).status_code == 409
    assert len(_histo(fake_db)) == 2 and fake_db.tables["sante_jours"]


def test_tout_effacer_ne_touche_que_ce_qui_vient_de_la_montre(fake_db, logged_in):
    _tout_remplir(fake_db, logged_in)
    logged_in.post("/sante/deconnecter", data={"_csrf": CSRF, "effacer": "1"})
    restantes = _histo(fake_db)
    assert [r["remarque"] for r in restantes if "montre" in r["remarque"]] == []
    assert len(restantes) == 1, "le cardio saisi à la main est parti avec"
    assert _poids(fake_db) == {}
    assert not any(fake_db.tables.get(t) for t in ("sante_liaison", "sante_jours", "sante_exercices"))


def test_lexport_et_la_suppression_du_compte_couvrent_la_sante(fake_db, logged_in, monkeypatch):
    import core.stripe_client as sc
    monkeypatch.setattr(sc, "client", lambda: None)
    _tout_remplir(fake_db, logged_in)
    d = json.loads(logged_in.get("/gestion/export").data)["sante"]
    assert d["jours"][0]["pas"] == 6400 and d["exercices"][0]["activite"] == "Course" and d["accord"]["accord_le"]
    logged_in.post("/gestion/delete-account", data={"_csrf": CSRF, "confirm": "yes"})
    assert not any(fake_db.tables.get(t) for t in ("sante_liaison", "sante_jours", "sante_exercices"))


# ── Rien au coach IA ─────────────────────────────────────────────


def test_le_coach_ne_recoit_pas_les_exercices_de_la_montre():
    from routes.coach import _dernieres_seances
    montre, main = _hist(remarque="FC:148 | Import montre"), _hist("Vélo", 40)
    assert "Course" not in _dernieres_seances([montre, main])
    assert "Vélo" in _dernieres_seances([montre, main])
    assert _dernieres_seances([montre]) == "Aucune séance récente."


# ── La page ──────────────────────────────────────────────────────


def test_la_page_web_explique_et_ne_charge_pas_le_lecteur(fake_db, logged_in):
    html = logged_in.get("/sante").get_data(as_text=True)
    assert "application Android" in html and "sante.js" not in html
    assert "Santé (pas, montre)" in logged_in.get("/plus").get_data(as_text=True)


def test_lapp_android_charge_le_lecteur_avec_lempreinte_du_compte(fake_db, logged_in):
    html = logged_in.get("/sante", headers=UA_NATIF).get_data(as_text=True)
    assert "sante.js" in html and 'id="sa-connecter"' in html
    assert 'data-compte="' in html and USER_ID not in html.split("data-compte")[1][:40]


class _SansV55(FakeSupabase):
    def table(self, nom):
        if nom.startswith("sante_"):
            raise Exception("{'code': 'PGRST205', 'message': \"Could not find the table "
                            f"'public.{nom}' in the schema cache\"}}")
        return super().table(nom)


def test_sans_la_migration_la_page_le_dit_et_le_reste_marche(client, logged_in):
    import core.db as core_db
    core_db.use_client(_SansV55())
    assert "arrive bientôt" in logged_in.get("/sante").get_data(as_text=True)
    assert _post(logged_in, "/sante/lier", accord=True).status_code == 503
    assert _post(logged_in, "/sante/synchro", **_envoi()).status_code == 503
    assert logged_in.get("/accueil").status_code == 200
    assert json.loads(logged_in.get("/gestion/export").data)["sante"] == {}


def test_la_politique_de_confidentialite_en_parle(client):
    html = client.get("/confidentialite").get_data(as_text=True)
    assert "Santé Connect" in html and "jamais utilisées pour la publicité" in html


# ── La coquille Android ──────────────────────────────────────────

ANDROID = PWA.parent / "android/app/src/main"


def _natif(nom):
    return (ANDROID / "java/com/muscutracker/fit" / nom).read_text(encoding="utf-8")


def test_lapp_ne_demande_que_de_lire_et_seulement_ce_quelle_lit():
    """Google refuse une autorisation de santé sans usage. Chaque ligne du
    manifeste doit servir dans le lecteur, et aucune n'écrit."""
    import re
    manifeste = (ANDROID / "AndroidManifest.xml").read_text(encoding="utf-8")
    demandees = set(re.findall(r'android\.permission\.health\.(\w+)"', manifeste))
    assert demandees == {"READ_STEPS", "READ_EXERCISE", "READ_DISTANCE", "READ_TOTAL_CALORIES_BURNED",
                         "READ_HEART_RATE", "READ_WEIGHT"}
    lecteur = _natif("LecteurSante.kt")
    assert len(re.findall(r"getReadPermission\(", lecteur)) == len(demandees)
    assert "getWritePermission" not in lecteur and "insertRecords" not in lecteur


def test_la_page_et_le_module_android_parlent_des_memes_choses():
    """Rien ne relie les deux à la compilation : un nom changé d'un côté
    laisserait une page muette, et l'APK ne se corrige pas à distance."""
    import re
    js = (PWA / "static/js/sante.js").read_text(encoding="utf-8")
    module, lecteur = _natif("SantePlugin.kt"), _natif("LecteurSante.kt")
    assert '@CapacitorPlugin(name = "Sante")' in module and "Plugins.Sante" in js
    assert set(re.findall(r"\bSante\.(\w+)\(", js)) == set(
        re.findall(r"@PluginMethod\s+fun (\w+)\(", module)) == {"etat", "demander", "lire", "ouvrir", "retirer"}
    for cle in ("pas", "exercices", "pesees"):
        assert f"lu.{cle}" in js and f'.put("{cle}"' in lecteur
    for champ in ("id", "type", "date", "debut", "fin", "distance_m", "calories", "fc_moy", "kg"):
        assert f'"{champ}"' in lecteur
    principale = _natif("MainActivity.java")
    assert principale.index("registerPlugin(SantePlugin.class)") < principale.index("super.onCreate(")


def test_revenir_de_la_fenetre_dautorisation_ne_montre_pas_de_pub():
    assert "MainApplication.sansPubAuRetour = true" in _natif("SantePlugin.kt")
    assert "if (!sansPub && " in _natif("MainApplication.java")

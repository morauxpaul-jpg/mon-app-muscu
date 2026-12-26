"""La musculation suivie par la montre (retour du propriétaire, 26/12/2026).

Samsung Health envoie « Machines de musculation » sous un type sans nom : la
séance était proposée en « Autre », et l'ajouter l'aurait comptée deux fois.
Elle se reconnaît à l'heure des séries, et ses mesures vont au bilan.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import CSRF, USER_ID
from core import sante, sante_muscu
from core.dates import today_paris

JOUR = today_paris() - timedelta(days=1)          # une séance d'hier : finie
MIDI = datetime(JOUR.year, JOUR.month, JOUR.day, 12, tzinfo=timezone.utc)


def _ex(id_="muscu", type_=0, debut=0, duree=72, **k):
    a = MIDI + timedelta(minutes=debut)
    return {"id": id_, "type": type_, "date": JOUR.isoformat(), "debut": a.isoformat(),
            "fin": (a + timedelta(minutes=duree)).isoformat(),
            "distance_m": 0, "calories": 561, "fc_moy": 114, **k}


def _connu(brut, id_=1, etat="propose"):
    return {**sante.lire_exercices([brut], today_paris())[0], "id": id_, "etat": etat}


def _series(*minutes, seance="Push 1", jour=JOUR):
    return [{"date": jour.isoformat(), "seance": seance, "exercice": f"Exo {i}",
             "created_at": (MIDI + timedelta(minutes=m)).isoformat()} for i, m in enumerate(minutes)]


CLE = (JOUR.isoformat(), "Push 1")


# ── Reconnaître ──────────────────────────────────────────────────


def test_un_type_inconnu_pendant_les_series_est_la_musculation():
    assert sante_muscu.seance_de(_connu(_ex()), _series(3, 20, 40, 65)) == CLE


@pytest.mark.parametrize("series", [
    [], _series(3, 20),                        # deux séries ne suffisent pas
    _series(-60, -50, -40, 200),               # la séance était avant
])
def test_un_autre_sans_series_autour_reste_un_autre(series):
    assert sante_muscu.seance_de(_connu(_ex()), series) is None


def test_un_exercice_nomme_nest_jamais_la_musculation():
    for type_ in (57, 76, 83):                 # tapis, tennis, yoga
        assert sante_muscu.seance_de(_connu(_ex(type_=type_)), _series(3, 20, 40)) is None


def test_un_autre_deja_ajoute_au_cardio_y_reste():
    assert sante_muscu.seance_de(_connu(_ex(), etat="ajoute"), _series(3, 20, 40)) is None


def test_la_musculation_annoncee_se_passe_des_heures():
    """Séries notées après coup : la seule séance du jour est la bonne."""
    ex = _connu(_ex(type_=70))
    assert sante_muscu.seance_de(ex, _series(300, 301)) == CLE
    assert sante_muscu.seance_de(ex, _series(300) + _series(400, seance="Pull")) is None
    assert sante_muscu.seance_de(ex, _series(10) + _series(400, 410, seance="Pull")) == CLE


def test_une_seance_apres_minuit_est_rangee_la_veille():
    veille = JOUR - timedelta(days=1)
    ex = _connu(_ex())
    assert veille.isoformat() in sante_muscu.jours_utiles([ex])
    assert sante_muscu.seance_de(ex, _series(3, 20, 40, jour=veille)) == (veille.isoformat(), "Push 1")


def test_la_montre_relancee_sadditionne():
    exs = [_connu(_ex("a", duree=20, calories=100, fc_moy=100), 1),
           _connu(_ex("b", debut=30, duree=40, calories=300, fc_moy=130), 2)]
    assert sante_muscu.mesures(exs, _series(2, 8, 15, 35, 50, 60), *CLE) == {"calories": 400, "fc_moy": 120}
    assert sante_muscu.mesures(exs, _series(2, 8, 15, 35, 50, 60), JOUR.isoformat(), "Pull") is None


def test_sans_mesure_rien_a_montrer():
    assert sante_muscu.mesures([_connu(_ex(calories=0, fc_moy=0))], _series(3, 20, 40), *CLE) is None


# ── Dans l'app ───────────────────────────────────────────────────


def _seance_faite(fake_db, user_id=USER_ID):
    for i, s in enumerate(_series(3, 20, 40, 65)):
        fake_db.table("history").insert({
            **s, "user_id": user_id, "semaine": 1, "serie": i + 1, "reps": 8, "poids": 60,
            "remarque": "", "muscle": "Pecs"}).execute()


def _recevoir(client, *exercices):
    entetes = {"X-CSRFToken": CSRF}
    client.post("/sante/lier", json={"accord": True}, headers=entetes)
    return client.post("/sante/synchro", headers=entetes,
                       json={"pas": [], "exercices": list(exercices), "pesees": []}).get_json()


def _bilan(client, seance="Push 1"):
    return client.get("/seance", query_string={
        "mode": "libre", "name": seance, "date": JOUR.isoformat()}).get_data(as_text=True)


@pytest.mark.parametrize("type_", [0, 70])
def test_la_musculation_va_au_bilan_et_pas_au_cardio(fake_db, logged_in, type_):
    _seance_faite(fake_db)
    course = _ex("course", 57, 73, 9, distance_m=1390, calories=114, fc_moy=169)
    assert _recevoir(logged_in, _ex(type_=type_), course)["nouveaux"] == 1

    page = logged_in.get("/sante").get_data(as_text=True)
    assert "Tapis" in page and "Ajouter Autre" not in page and "Ajouter Musculation" not in page
    assert f'/seance?date={JOUR.isoformat()}">Push 1,' in page
    logged_in.post("/sante/exercices/ajouter-tout", data={"_csrf": CSRF})
    cardios = [r["exercice"] for r in fake_db.tables["history"] if r["exercice"].startswith("CARDIO:")]
    assert cardios == ["CARDIO:Course"]

    bilan = _bilan(logged_in)
    assert "561 kcal" in bilan and "114 bpm en moyenne" in bilan
    assert 'id="bilan-montre"' not in _bilan(logged_in, "Pull")


def test_un_autre_deja_ignore_saffiche_quand_meme_au_bilan(fake_db, logged_in):
    """Le cas du propriétaire : il l'avait ignoré avant ce correctif."""
    _seance_faite(fake_db)
    _recevoir(logged_in, _ex())
    fake_db.tables["sante_exercices"][0]["etat"] = "ignore"
    assert "561 kcal" in _bilan(logged_in)


def test_le_bilan_ne_montre_que_ses_propres_mesures(fake_db, logged_in):
    _seance_faite(fake_db)
    fake_db.table("sante_exercices").insert({
        **sante.lire_exercices([_ex()], today_paris())[0], "user_id": "autre"}).execute()
    assert 'id="bilan-montre"' not in _bilan(logged_in)


def test_une_panne_de_la_montre_ne_prive_pas_de_la_seance(fake_db, logged_in, monkeypatch):
    _seance_faite(fake_db)
    _recevoir(logged_in, _ex())
    from core import data

    def panne(*_a):
        raise RuntimeError("base injoignable")
    monkeypatch.setattr(data, "heures_des_series", panne)
    page = _bilan(logged_in)
    assert "Exo 0" in page and 'id="bilan-montre"' not in page


def test_une_seance_en_cours_nattend_pas_la_montre(fake_db, logged_in, monkeypatch):
    from core import data
    lectures = []
    monkeypatch.setattr(data, "list_exercices_sante", lambda *a: lectures.append(a) or [])
    logged_in.get("/seance", query_string={"mode": "libre", "name": "Push 1", "date": today_paris().isoformat()})
    assert lectures == []


def test_lia_ne_recoit_pas_les_mesures_de_la_montre():
    """Promis dans la politique de confidentialité."""
    pwa = Path(sante.__file__).parents[1]
    fichiers = [pwa / "core/debrief.py", pwa / "routes/seance_fin.py", pwa / "routes/coach.py",
                *(pwa / "core").glob("coach_*.py")]
    assert len(fichiers) > 4
    for f in fichiers:
        texte = f.read_text(encoding="utf-8")
        assert "mesures_montre" not in texte and "sante_muscu" not in texte, f.name

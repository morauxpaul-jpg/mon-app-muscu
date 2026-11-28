"""Ajouter un programme EN PLUS du sien (demande du propriétaire, 28/11).

« Je voudrais ajouter un deuxième programme, déjà présent dans les
programmes, en plus de mon programme ; de même pour la génération. »
Avant : le catalogue ne savait que Remplacer (le programme en cours part)
ou Fusionner (ses séances tombent DANS le programme en cours), et le
générateur que Adopter (remplace). Désormais `mode=add` range le nouveau
programme dans son propre dossier, sans toucher au programme en cours, à
son planning, son nom, son origine, son cardio ni sa rotation.
"""
import json
import time

import pytest

from conftest import CSRF, USER_ID
from core.programme_entrees import MAX_SEANCES
from core.programmes_dossiers import ajouter_a_cote, refus_ajout

PLANNING = {"Lundi": "Push", "Mercredi": "Pull", "Vendredi": "Legs"}


def _mien():
    return {"Push": [{"name": "Développé couché", "sets": 3, "muscle": "Pecs"}],
            "Pull": [{"name": "Rowing", "sets": 3, "muscle": "Dos"}],
            "Legs": [{"name": "Squat", "sets": 4, "muscle": "Quadriceps"}],
            "_programmes": [{"id": "p_mien", "name": "Mon PPL"}],
            "_seance_prog": {"Push": "p_mien", "Pull": "p_mien", "Legs": "p_mien"},
            "_planning": dict(PLANNING),
            "_name": "Mon PPL", "_origin": "ppl_4j", "_started_at": "2026-10-01",
            "_rotation": ["Push", "Pull", "Legs"],
            "_cardio": [{"activite": "Course", "duree": 30, "jours": ["Mardi"]}],
            "_settings": {}}


# ── La règle ─────────────────────────────────────────────────────


def test_ajouter_a_cote_garde_tout_le_programme_en_cours():
    body = ajouter_a_cote(_mien(), {"Full A": [{"name": "Squat"}], "Full B": []}, "Full Body")
    assert {"Push", "Pull", "Legs", "Full A", "Full B"} <= set(body)
    assert body["_planning"] == PLANNING, "le planning ne bouge pas"
    for k in ("_name", "_origin", "_started_at", "_rotation", "_cardio"):
        assert body[k] == _mien()[k], k
    noms = [p["name"] for p in body["_programmes"]]
    assert noms == ["Mon PPL", "Full Body"]
    nouvel_id = body["_programmes"][1]["id"]
    assert body["_seance_prog"] == {"Push": "p_mien", "Pull": "p_mien", "Legs": "p_mien",
                                    "Full A": nouvel_id, "Full B": nouvel_id}


def test_un_nom_de_seance_ou_de_programme_deja_pris_est_suffixe():
    body = ajouter_a_cote(_mien(), {"Push": [{"name": "Pompes"}]}, "Mon PPL")
    assert body["Push"] == [{"name": "Développé couché", "sets": 3, "muscle": "Pecs"}]
    assert body["Push 2"] == [{"name": "Pompes"}]
    assert [p["name"] for p in body["_programmes"]] == ["Mon PPL", "Mon PPL 2"]


def test_un_compte_sans_seance_ne_garde_pas_son_dossier_vide():
    body = ajouter_a_cote({"_planning": {}}, {"Full A": []}, "Full Body")
    assert [p["name"] for p in body["_programmes"]] == ["Full Body"]


def test_refus_ajout():
    assert refus_ajout(_mien(), {"A": []}, pro=True) is None
    assert refus_ajout(_mien(), {"A": []}, pro=False) == "pro", "multi-programmes = PRO"
    assert refus_ajout({}, {"A": []}, pro=False) is None, "un premier programme reste gratuit"
    trop = {f"S{i}": [] for i in range(MAX_SEANCES - 2)}
    assert refus_ajout(_mien(), trop, pro=True) == "trop"


# ── Par les routes ───────────────────────────────────────────────


@pytest.fixture()
def membre(fake_db):
    fake_db.table("profiles").insert({"id": USER_ID, "tier": "vip"}).execute()
    fake_db.table("programs").insert({"user_id": USER_ID, "data": _mien()}).execute()
    return fake_db


def _data(fake):
    return fake.tables["programs"][0]["data"]


def test_ajouter_un_programme_du_catalogue(membre, logged_in):
    r = logged_in.post("/programme/change-program", data={
        "_csrf": CSRF, "programme_id": "fb_deb_3j", "mode": "add", "confirm": "yes"})
    assert r.status_code == 302 and "program_added=1" in r.headers["Location"]
    d = _data(membre)
    assert {"Push", "Pull", "Legs", "Full Body A"} <= set(d)
    assert d["_planning"] == PLANNING
    assert d["_name"] == "Mon PPL" and d["_origin"] == "ppl_4j"
    assert len(d["_programmes"]) == 2
    nouvel_id = d["_programmes"][1]["id"]
    assert d["_seance_prog"]["Full Body A"] == nouvel_id
    assert d["_seance_prog"]["Push"] == "p_mien"


def test_la_seance_ajoutee_se_choisit_dans_l_onglet_seance(membre, logged_in):
    logged_in.post("/programme/change-program", data={
        "_csrf": CSRF, "programme_id": "fb_deb_3j", "mode": "add", "confirm": "yes"})
    html = logged_in.get("/seance").get_data(as_text=True)
    assert "Mon PPL" in html and "Full Body A" in html


def test_ajouter_sans_confirmation_ne_fait_rien(membre, logged_in):
    logged_in.post("/programme/change-program", data={
        "_csrf": CSRF, "programme_id": "fb_deb_3j", "mode": "add"})
    assert "Full Body A" not in _data(membre)


def test_ajouter_est_reserve_au_pro_quand_on_a_deja_un_programme(membre, logged_in):
    with logged_in.session_transaction() as s:
        s.update(is_vip=False, is_vip_full=False, is_vip_ts=time.time())
    membre.tables["profiles"][0]["tier"] = "free"
    r = logged_in.post("/programme/change-program", data={
        "_csrf": CSRF, "programme_id": "fb_deb_3j", "mode": "add", "confirm": "yes"})
    assert r.status_code == 403
    assert "Full Body A" not in _data(membre)


def test_trop_de_seances_ne_touche_a_rien(fake_db, logged_in):
    data = {f"S{i}": [] for i in range(MAX_SEANCES - 1)}
    fake_db.table("programs").insert({"user_id": USER_ID, "data": data}).execute()
    r = logged_in.post("/programme/change-program", data={
        "_csrf": CSRF, "programme_id": "fb_deb_3j", "mode": "add", "confirm": "yes"})
    assert "seance=trop" in r.headers["Location"]
    assert "Full Body A" not in _data(fake_db)


def test_ajouter_un_programme_genere(membre, logged_in):
    program = {"name": "Programme IA", "planning": {"Mardi": "Haut"},
               "seances": {"Haut": [{"name": "Développé couché", "sets": 4,
                                     "reps": "8-12", "rest_seconds": 120, "muscle": "Pecs"}]},
               "cardio": [{"activite": "Vélo", "duree": 20, "jours": ["Jeudi"]}]}
    r = logged_in.post("/generator/apply", data={
        "_csrf": CSRF, "program": json.dumps(program), "mode": "add"})
    assert r.status_code == 302 and "program_added=1" in r.headers["Location"]
    d = _data(membre)
    assert {"Push", "Pull", "Legs", "Haut"} <= set(d)
    assert d["_planning"] == PLANNING, "le planning généré n'écrase pas le mien"
    assert d["_cardio"] == _mien()["_cardio"], "le cardio généré n'est pas planifié"
    assert [p["name"] for p in d["_programmes"]] == ["Mon PPL", "Programme IA"]
    assert d["Haut"][0]["reps"] == "8-12" and d["Haut"][0]["rest_seconds"] == 120
    ev = [e for e in membre.tables.get("events", []) if e.get("event") == "program_adopted"]
    assert ev and ev[-1]["props"]["mode"] == "add"


def test_adopter_remplace_toujours(membre, logged_in):
    """Le bouton d'avant garde son sens."""
    program = {"name": "Programme IA", "planning": {"Mardi": "Haut"},
               "seances": {"Haut": [{"name": "Dips", "sets": 3, "muscle": "Pecs"}]}}
    logged_in.post("/generator/apply", data={"_csrf": CSRF, "program": json.dumps(program)})
    d = _data(membre)
    assert "Push" not in d and "Haut" in d


def test_generateur_trop_de_seances(fake_db, logged_in):
    data = {f"S{i}": [] for i in range(MAX_SEANCES)}
    fake_db.table("programs").insert({"user_id": USER_ID, "data": data}).execute()
    program = {"name": "IA", "planning": {}, "seances": {"Haut": [{"name": "Dips", "sets": 3}]}}
    r = logged_in.post("/generator/apply", data={
        "_csrf": CSRF, "program": json.dumps(program), "mode": "add"})
    assert "err=trop" in r.headers["Location"]
    assert "Haut" not in _data(fake_db)
    html = logged_in.get("/generator?err=trop").get_data(as_text=True)
    assert "Trop de séances" in html


def test_les_pages_montrent_les_boutons(membre, logged_in):
    html = logged_in.get("/programme").get_data(as_text=True)
    assert "Ajouter un programme du catalogue" in html
    assert "Ajouter en plus" in html
    assert "Programme ajouté" in logged_in.get("/programme?program_added=1").get_data(as_text=True)
    assert "Ajouter en plus de mon programme" in logged_in.get("/generator").get_data(as_text=True)

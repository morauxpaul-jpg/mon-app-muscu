"""Ajouter un programme en plus du sien, dans un vrai navigateur (28/11).

Depuis « Mes programmes », « Ajouter un programme du catalogue » ouvre le
catalogue en mode « Ajouter en plus » ; on lit le détail des séances, on
ajoute. Depuis le générateur, « Ajouter en plus de mon programme ». Dans
les deux cas, le programme « Push » et son planning restent.
"""
import json
import urllib.request

import pytest

sync_api = pytest.importorskip("playwright.sync_api")


def _contexte(navigateur):
    ctx = navigateur.new_context(viewport={"width": 390, "height": 844}, locale="fr-FR")
    ctx.add_init_script("localStorage.setItem('tutoSeen','true');")
    return ctx


def _espionner(pg):
    erreurs = []
    pg.on("console", lambda m: erreurs.append(m.text[:200])
          if ("Alpine" in m.text or "Content Security Policy" in m.text) else None)
    pg.on("pageerror", lambda e: erreurs.append("pageerror: " + str(e)[:200]))
    return erreurs


def _programme(serveur):
    with urllib.request.urlopen(serveur + "/test-programme") as r:
        return json.loads(r.read())


def test_ajouter_un_programme_du_catalogue(serveur, navigateur):
    ctx = _contexte(navigateur)
    pg = ctx.new_page()
    erreurs = _espionner(pg)
    pg.goto(serveur + "/test-vierge?pro=1")
    pg.goto(serveur + "/programme")

    pg.get_by_role("button", name="Ajouter un programme du catalogue").click()
    catalogue = pg.locator("#change-program")
    sync_api.expect(catalogue).to_be_visible()
    sync_api.expect(catalogue.locator("label.primary")).to_have_text("Ajouter en plus")

    carte = pg.locator("#catalog-fb_deb_3j")
    carte.get_by_role("button", name="Détail des séances").click()
    sync_api.expect(carte.locator(".catalog-detail")).to_contain_text("Full Body A")

    carte.get_by_role("button", name="Ajouter ce programme").click()
    sync_api.expect(carte.locator(".confirm-label")).to_contain_text("en plus du tien")
    carte.get_by_role("button", name="Confirmer").click()
    pg.wait_for_url("**program_added=1**")
    sync_api.expect(pg.locator(".prog-ajoute")).to_be_visible()

    d = _programme(serveur)
    assert "Push" in d and "Full Body A" in d
    assert set(d["_planning"].values()) == {"Push"}, "le planning ne change pas"
    assert len(d["_programmes"]) == 2

    # Les deux programmes se choisissent dans l'onglet Séance.
    pg.goto(serveur + "/seance")
    sync_api.expect(pg.get_by_text("Full Body A").first).to_be_visible()
    assert erreurs == []
    ctx.close()


def test_ajouter_un_programme_genere(serveur, navigateur):
    ctx = _contexte(navigateur)
    pg = ctx.new_page()
    erreurs = _espionner(pg)
    pg.goto(serveur + "/test-vierge?pro=1")
    pg.goto(serveur + "/generator")
    pg.get_by_role("button", name="Générer mon programme").click()
    pg.wait_for_selector("text=Programme de test", timeout=20000)
    pg.get_by_role("button", name="Ajouter en plus de mon programme").click()
    pg.wait_for_url("**program_added=1**")

    d = _programme(serveur)
    assert "Push" in d and "Haut du corps" in d
    assert set(d["_planning"].values()) == {"Push"}
    assert [p["name"] for p in d["_programmes"]][-1] == "Programme de test"
    assert erreurs == []
    ctx.close()

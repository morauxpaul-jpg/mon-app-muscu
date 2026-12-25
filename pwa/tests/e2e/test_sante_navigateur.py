"""Page Santé dans l'app Android, jouée au navigateur.

Santé Connect n'existe que sur un téléphone : son module est simulé ici
(mêmes noms, mêmes formes que android/…/SantePlugin.kt). Tout le reste est
réel : le script, la CSP, le jeton anti-CSRF, le serveur.
"""
import pytest

sync_api = pytest.importorskip("playwright.sync_api")

UA = "Mozilla/5.0 (Linux; Android 14; SM-S911B) AppleWebKit/537.36 Chrome/120 Mobile MuscuTrackerApp/1"

FAUX_MODULE = """
(() => {
  const lireEtat = () => JSON.parse(localStorage.getItem('faux_hc') || '{"dispo":"ok","accordees":[]}');
  const ecrire = (e) => localStorage.setItem('faux_hc', JSON.stringify(e));
  const jour = (n) => { const d = new Date(Date.now() - n * 864e5); return d.toLocaleDateString('sv-SE'); };
  window.Capacitor = { isNativePlatform: () => true, Plugins: { Sante: {
    etat: async () => lireEtat(),
    demander: async (o) => {
      const refus = localStorage.getItem('faux_refus') === '1';
      const e = { dispo: 'ok', accordees: refus ? [] : ['pas', 'exercices'].concat(o.poids ? ['poids'] : []) };
      ecrire(e); return e;
    },
    lire: async (o) => {
      const debut = new Date(Date.now() - 26 * 3600e3), fin = new Date(+debut + 42 * 60e3);
      return {
        pas: [{ date: jour(0), pas: 7421 }, { date: jour(1), pas: 11080 }, { date: jour(2), pas: 5230 }],
        exercices: [{ id: 'hc-1', type: 56, date: jour(2), debut: debut.toISOString(), fin: fin.toISOString(),
                      distance_m: 7100, calories: 512, fc_moy: 151 }],
        pesees: o.poids ? [{ date: jour(0), kg: 79.4 }] : [],
      };
    },
    ouvrir: async () => {}, retirer: async () => { ecrire({ dispo: 'ok', accordees: [] }); },
  } } };
})();
"""


@pytest.fixture()
def telephone(serveur, navigateur):
    ctx = navigateur.new_context(viewport={"width": 390, "height": 844}, locale="fr-FR", user_agent=UA)
    ctx.add_init_script("localStorage.setItem('tutoSeen','true'); localStorage.setItem('notifPrompted','1');")
    ctx.add_init_script(FAUX_MODULE)
    pg = ctx.new_page()
    pg.erreurs = []
    pg.on("console", lambda m: pg.erreurs.append(m.text)
          if ("Alpine" in m.text or "Content Security Policy" in m.text) else None)
    pg.on("pageerror", lambda e: pg.erreurs.append(str(e)))
    pg.goto(serveur + "/test-vierge")
    pg.goto(serveur + "/test-login?vip=1&to=/sante")
    yield pg
    assert pg.erreurs == []
    ctx.close()


def test_connecter_ajouter_puis_tout_effacer(serveur, telephone):
    pg = telephone
    pg.locator("#sa-poids").check()
    with pg.expect_navigation():
        pg.locator("#sa-connecter").click()
    pg.wait_for_selector("#sa-actualiser", state="visible")
    assert pg.locator("#sa-connecter").is_hidden()
    assert pg.locator(".sa-chiffre").inner_text() == "7 421"
    assert "7,1 km" in pg.locator(".sa-exo-detail").inner_text()

    pg.get_by_role("button", name="Ajouter Course").click()
    pg.wait_for_selector("text=Rien en attente")
    pg.goto(serveur + "/progres/corps")
    assert "79,4 kg" in pg.locator("#poids").inner_text()

    pg.goto(serveur + "/sante")
    pg.locator(".sa-effacer summary").click()
    pg.get_by_role("button", name="Oui, tout effacer").click()
    pg.wait_for_selector("#sa-connecter", state="visible")
    assert pg.locator("#pas").count() == 0
    assert pg.evaluate("localStorage.getItem('sante_compte')") is None
    pg.goto(serveur + "/progres/corps")
    assert "79,4 kg" not in pg.locator("#poids").inner_text()


def test_refuser_lautorisation_ne_connecte_rien(telephone):
    pg = telephone
    pg.evaluate("localStorage.setItem('faux_refus', '1')")
    pg.locator("#sa-connecter").click()
    pg.wait_for_selector("text=Android n'a pas donné l'autorisation")
    assert pg.locator("#sa-reglages").is_visible()
    pg.reload()
    pg.wait_for_selector("#sa-connecter", state="visible")
    assert pg.locator("#pas").count() == 0


def test_une_app_trop_ancienne_le_dit(serveur, telephone):
    pg = telephone
    pg.context.add_init_script("delete window.Capacitor.Plugins.Sante;")
    pg.goto(serveur + "/sante")
    pg.wait_for_selector("text=Ta version de l'application est trop ancienne")


def test_lapp_est_reconnue_meme_si_le_service_worker_perd_son_nom(serveur, navigateur):
    """Le vrai téléphone (25/12/2026) : la page connaît le nom de l'app, mais
    les demandes du service worker partent avec celui de Chrome. Le bouton de
    connexion manquait. Ici le réseau n'annonce jamais l'app, la page si."""
    ctx = navigateur.new_context(viewport={"width": 390, "height": 844}, locale="fr-FR",
                                 user_agent=UA.replace(" MuscuTrackerApp/1", ""))
    ctx.add_init_script("localStorage.setItem('tutoSeen','true'); localStorage.setItem('notifPrompted','1');"
                        f"Object.defineProperty(navigator, 'userAgent', {{ get: () => '{UA}' }});")
    ctx.add_init_script(FAUX_MODULE)
    pg = ctx.new_page()
    pages = []
    pg.on("request", lambda r: pages.append(r.url) if r.is_navigation_request() else None)
    pg.goto(serveur + "/test-vierge")
    pg.goto(serveur + "/test-login?vip=1&to=/sante")
    pg.wait_for_selector("#sa-connecter", state="visible")
    pages.clear()
    pg.goto(serveur + "/sante")
    pg.wait_for_selector("#sa-connecter", state="visible")
    pg.wait_for_timeout(500)
    assert len(pages) == 1, "une fois reconnue, la page ne se recharge plus"
    ctx.close()


def test_un_navigateur_ne_se_fait_pas_passer_pour_lapp(serveur, navigateur):
    ctx = navigateur.new_context(locale="fr-FR")
    pg = ctx.new_page()
    pg.goto(serveur + "/test-login?vip=1&to=/sante")
    assert pg.locator("#sa-connecter").count() == 0
    assert "coquille=1" not in pg.evaluate("document.cookie")
    ctx.close()

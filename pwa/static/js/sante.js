/*
 * Santé : lit Santé Connect dans l'app Android et l'envoie au serveur.
 *
 * Chargé par base.html dans l'app Android seulement. Sur le web, et dans une
 * app trop ancienne pour avoir le module « Sante », il ne lit rien.
 *
 * Deux verrous avant toute lecture : le serveur a l'accord du compte
 * (sinon 409), et CE téléphone a été connecté par CE compte. Sans le second,
 * un ami qui se connecte à son compte sur le même téléphone recevrait les
 * pas du propriétaire. Le compte est reconnu par une empreinte, pas par son
 * identifiant.
 */
(function () {
  "use strict";

  var CLE = "sante_compte", CLE_QUAND = "sante_synchro", CLE_POIDS = "sante_poids";
  var PAUSE = 15 * 60 * 1000;       // entre deux lectures, en changeant de page
  var PAUSE_PAGE = 60 * 1000;       // sur la page Santé
  var JOURS = 30;                   // Santé Connect n'en donne pas plus
  var JOURS_AUTO = 7;               // en changeant de page : la montre rattrape vite

  var script = document.currentScript;
  var compte = (script && script.getAttribute("data-compte")) || "";
  var C = window.Capacitor;
  if (!compte || !C || typeof C.isNativePlatform !== "function" || !C.isNativePlatform()) return;
  var Sante = C.Plugins && C.Plugins.Sante;
  var carte = document.getElementById("sa-tel");

  function lire(cle) { try { return localStorage.getItem(cle); } catch (e) { return null; } }
  function noter(cle, v) {
    try { v === null ? localStorage.removeItem(cle) : localStorage.setItem(cle, v); } catch (e) {}
  }
  function connecte() { return lire(CLE) === compte; }
  function oublier() { noter(CLE, null); noter(CLE_QUAND, null); noter(CLE_POIDS, null); }

  function envoyer(url, donnees) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(donnees),
    });
  }

  // ── Lecture puis envoi ───────────────────────────────────────────
  function synchroniser(jours) {
    noter(CLE_QUAND, String(Date.now()));
    return Sante.lire({ jours: jours, poids: lire(CLE_POIDS) === "1" }).then(function (lu) {
      return envoyer("/sante/synchro", {
        pas: lu.pas || [], exercices: lu.exercices || [], pesees: lu.pesees || [],
      });
    }).then(function (r) {
      if (r.status === 409) { oublier(); throw new Error("non_lie"); }
      if (!r.ok) throw new Error("serveur");
      return r.json();
    }).catch(function (e) {
      // Un échec ne bloque pas le prochain essai pendant un quart d'heure.
      noter(CLE_QUAND, null);
      throw e;
    });
  }

  function trop_tot(pause) {
    var t = Number(lire(CLE_QUAND) || 0);
    return t > 0 && Date.now() - t < pause && Date.now() >= t;
  }

  // ── Les autres pages : en silence ────────────────────────────────
  if (!carte) {
    if (!Sante || !connecte() || trop_tot(PAUSE)) return;
    if (location.pathname.indexOf("/seance") === 0) return;   // rien pendant la saisie
    synchroniser(JOURS_AUTO).then(function (r) {
      if (r.nouveaux > 0 && window.showToast) {
        window.showToast(r.nouveaux > 1
          ? r.nouveaux + " exercices de ta montre à ajouter : Plus › Santé"
          : "1 exercice de ta montre à ajouter : Plus › Santé");
      }
    }).catch(function () {});
    return;
  }

  // ── La page Santé ────────────────────────────────────────────────
  var etat = document.getElementById("sa-etat");
  var reglages = document.getElementById("sa-reglages");

  function montrer(nom) {
    carte.querySelectorAll("[data-sa]").forEach(function (b) {
      b.hidden = b.getAttribute("data-sa") !== nom;
    });
  }
  function dire(texte, ko) {
    etat.textContent = texte;
    etat.classList.toggle("sa-ko", !!ko);
  }

  if (!Sante) { montrer("maj"); return; }

  function utile(accordees) {
    return accordees.indexOf("pas") !== -1 || accordees.indexOf("exercices") !== -1;
  }

  function actualiser(force) {
    if (!force && trop_tot(PAUSE_PAGE)) return Promise.resolve();
    dire("Lecture de la montre…");
    return synchroniser(JOURS).then(function (r) {
      dire("À jour.");
      if (force || r.change) location.reload();
    }).catch(function (e) {
      if (e && e.message === "non_lie") { montrer("connecter"); dire(""); return; }
      dire("La lecture n'a pas marché. Vérifie ta connexion, puis réessaie.", true);
    });
  }

  function regarder() {
    return Sante.etat().then(function (r) {
      reglages.hidden = true;
      if (r.dispo === "installer") { montrer("installer"); return; }
      if (r.dispo !== "ok") { montrer("non"); return; }
      if (carte.getAttribute("data-lie") !== "1" || !connecte()) { montrer("connecter"); return; }
      montrer("connecte");
      if (!utile(r.accordees || [])) {
        reglages.hidden = false;
        dire("Android ne laisse plus l'app lire tes pas ni tes exercices. Redonne l'autorisation dans Santé Connect.", true);
        return;
      }
      return actualiser(false);
    }).catch(function () {
      montrer("non");
    });
  }

  function connecter() {
    var bouton = document.getElementById("sa-connecter");
    var poids = document.getElementById("sa-poids").checked;
    bouton.disabled = true;
    dire("");
    Sante.demander({ poids: poids }).then(function (r) {
      if (!utile(r.accordees || [])) {
        reglages.hidden = false;
        dire("Android n'a pas donné l'autorisation. Si la fenêtre ne s'ouvre plus, autorise Muscu Tracker dans Santé Connect.", true);
        return;
      }
      poids = poids && r.accordees.indexOf("poids") !== -1;
      return envoyer("/sante/lier", { accord: true, poids: poids }).then(function (rep) {
        if (!rep.ok) throw new Error("serveur");
        noter(CLE, compte);
        noter(CLE_POIDS, poids ? "1" : null);
        carte.setAttribute("data-lie", "1");
        return actualiser(true);
      });
    }).catch(function () {
      dire("La connexion n'a pas marché. Réessaie dans un instant.", true);
    }).then(function () { bouton.disabled = false; });
  }

  document.getElementById("sa-connecter").addEventListener("click", connecter);
  document.getElementById("sa-actualiser").addEventListener("click", function () { actualiser(true); });
  document.getElementById("sa-installer").addEventListener("click", function () { Sante.ouvrir(); });
  reglages.addEventListener("click", function () { Sante.ouvrir(); });

  // Déconnecter retire aussi l'autorisation d'Android. Sans attendre : le
  // formulaire part, et le serveur refuse déjà tout sans l'accord.
  document.querySelectorAll(".sa-stop").forEach(function (f) {
    f.addEventListener("submit", function () {
      if (connecte()) { try { Sante.retirer().catch(function () {}); } catch (e) {} }
      oublier();
    });
  });

  // Retour de Santé Connect ou du Play Store : l'état a pu changer.
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && !document.getElementById("sa-connecter").disabled) regarder();
  });

  regarder();
})();

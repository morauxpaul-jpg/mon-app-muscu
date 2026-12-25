/*
 * Dit au serveur que la page est ouverte dans l'app Android.
 *
 * La coquille ajoute « MuscuTrackerApp/1 » à son User-Agent, mais le service
 * worker refait la demande de chaque page SANS lui : Android ne le donne pas
 * aux service workers. Dès la deuxième page, le serveur croyait donc parler à
 * un navigateur, et la page Santé n'offrait plus de connecter la montre
 * (vu sur le téléphone du propriétaire, 25/12/2026). Un cookie, lui, passe.
 *
 * Chargé dans <head>, sans defer : si la page a été rendue pour le web, elle
 * est redemandée avant de s'afficher. Une seule fois, puisque le cookie est là.
 */
(function () {
  "use strict";
  var NOM = "coquille=1";
  if (navigator.userAgent.indexOf("MuscuTrackerApp") === -1) return;
  function pose() { return document.cookie.split("; ").indexOf(NOM) !== -1; }
  var deja = pose();
  // Reposé à chaque page : un an à partir de la dernière visite.
  document.cookie = NOM + "; path=/; max-age=31536000; samesite=lax"
    + (location.protocol === "https:" ? "; secure" : "");
  var script = document.currentScript;
  var rendue = script && script.getAttribute("data-native") === "1";
  if (!deja && !rendue && pose()) location.reload();
})();

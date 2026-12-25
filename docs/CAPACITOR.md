# Coquille native Capacitor (Android → Play Store, iOS plus tard)

## Architecture

La coquille (`android/`, config `capacitor.config.json`) est une app Android
native minimale dont la webview charge **l'URL de prod Railway**. Le code
applicatif reste 100 % dans `pwa/` : un déploiement Railway met à jour l'app
chez tout le monde sans repasser par le Play Store.

Ce que la coquille apporte par rapport à la PWA :
- **AdMob** (bandeaux + interstitiels vidéo) pour les comptes Free ;
- présence sur le Play Store (et l'App Store plus tard, même coquille) ;
- à terme : push natives (FCM), Play Billing pour le Premium.

## Pubs (déjà câblées côté web)

- `pwa/static/js/ads.js` : ne fait RIEN sur le web/PWA. Dans l'app native,
  pour les comptes Free uniquement :
  - bandeau sur Accueil / Progrès / Plus (jamais pendant la séance) ;
  - interstitiel à l'arrivée sur l'accueil après « Terminer la séance »,
    max 1 toutes les 4 h.
- IDs d'annonces (variables Railway, sinon IDs de TEST Google) :
  - `ADMOB_BANNER_ID` — bloc « bannière » AdMob ;
  - `ADMOB_INTERSTITIAL_ID` — bloc « interstitiel ».
- ID d'application AdMob (différent !) : dans
  `android/app/src/main/AndroidManifest.xml` (meta-data
  `com.google.android.gms.ads.APPLICATION_ID`) — actuellement l'ID de test,
  à remplacer avant la prod.

## Login Google natif (code en place — reste la config Google + le build)

Google **interdit** son OAuth dans les webviews intégrées (erreur
`403 disallowed_useragent`). Le flux web (supabase-js → accounts.google.com)
marche en Chrome/PWA mais **PAS dans l'app Capacitor**.

**Côté code (fait, 2026-06-15)** : `templates/login.html` détecte l'app native
(`Capacitor.isNativePlatform()`) et bascule sur le **Google Sign-In natif** via
le plugin `@capgo/capacitor-social-login` :
`SocialLogin.initialize({ google: { webClientId } })` → `SocialLogin.login(...)`
(avec nonce SHA-256) → `supabase.auth.signInWithIdToken({ provider:'google', token, nonce })`
→ POST `/auth/session` (même bridge JWT que le web). Sur le web, `Capacitor` est
absent → flux OAuth classique inchangé. Aucun changement backend (le JWT Supabase
est validé comme avant).

**Reste à faire (config + build, côté toi)** :
1. **Google Cloud Console** :
   - récupérer l'**ID client OAuth Web** existant (celui déjà utilisé par
     Supabase) → le poser sur Railway dans `GOOGLE_WEB_CLIENT_ID` ;
   - créer un **ID client OAuth Android** : type Android, package
     `com.muscutracker.fit`, empreinte **SHA-1** de la keystore de signature
     (debug pour tester, release pour publier — `keytool -list -v -keystore …`).
2. **Supabase** → Auth → Providers → Google : vérifier que le client Web est
   bien le « Authorized Client ID » (sinon l'idToken sera rejeté).
3. **Build** : `npm install` (récupère le plugin) → `npx cap sync android` →
   tester sur téléphone. Le plugin lit `GOOGLE_WEB_CLIENT_ID` au runtime (servi
   par Flask), donc rien à hardcoder dans la coquille.

⚠️ Tant que `GOOGLE_WEB_CLIENT_ID` n'est pas posé **et** que l'ID client Android
n'existe pas dans Google Cloud, le bouton natif affichera une erreur — ne pas
publier avant d'avoir testé la connexion sur un vrai téléphone.

## Ce qu'il faut sur le PC pour compiler

1. **Android Studio** (https://developer.android.com/studio) — installe aussi
   le SDK et Java.
2. `npm ci` à la racine du repo, **avant chaque compilation** : l'enveloppe
   Android est figée le jour où l'on compile, elle ne se met pas à jour seule.
3. `npm audit --omit=dev` doit répondre « found 0 vulnerabilities ». Sinon,
   monter le paquet en cause avant de compiler. L'app 1.0.7 est partie avec
   Capacitor 7.6.6 et sa faille GHSA-rvm3-566m-v7fv (une page extérieure
   affichée comme si elle était l'app) ; la 1.0.8 est en 7.6.11.
4. L'icône et l'écran de démarrage sont figés dans l'APK eux aussi. Après un
   changement de logo : `cd pwa && python tools/dessiner_icone.py`, puis
   recompiler. La 1.0.9 est la première avec l'haltère vert.

## Workflow de build

```bash
# 1. Mettre l'URL de prod dans capacitor.config.json → server.url
# 2. Synchroniser la config/plugins vers le projet Android :
npx cap sync android
# 3. Ouvrir dans Android Studio :
npx cap open android
# 4. Tester sur un téléphone branché (Run ▶), puis générer l'AAB :
#    Build → Generate Signed Bundle / APK → Android App Bundle
#    (créer une keystore au premier build — LA SAUVEGARDER hors du repo)
```

L'AAB s'uploade ensuite sur Play Console — voir `docs/PLAY_STORE.md` pour la
fiche, les déclarations (confidentialité, suppression de compte, data safety,
et désormais : « contient des publicités » = OUI).

## Montre : Santé Connect (app 1.0.7)

- `SantePlugin.kt` (pont avec la page), `LecteurSante.kt` (lecture),
  `ConfidentialiteActivity.java` (page exigée par Santé Connect). En Kotlin :
  la bibliothèque de Google ne s'appelle pas autrement.
- Bibliothèque `androidx.health.connect:connect-client:1.1.0-alpha10`, calée
  sur compileSdk 35. Android 8 au minimum pour lire la montre ; l'app, elle,
  s'installe toujours dès Android 6.
- **Installer la mise à jour** : signer avec la **même keystore** que l'app
  déjà sur le téléphone, sinon Android refuse de la remplacer et la connexion
  Google ne marche plus (empreinte SHA-1).

À vérifier sur un vrai téléphone, montre appairée :
- [ ] Samsung Health → Paramètres → Santé Connect : pas et exercices autorisés
- [ ] Plus → Santé → « J'accepte, connecter ma montre » : la fenêtre d'Android
      s'ouvre, son lien de confidentialité mène à la page du site
- [ ] Les pas du jour sont ceux de Samsung Health, à la synchronisation près
- [ ] Une course de la montre est proposée avec la bonne durée, la bonne
      distance et ses calories ; ajoutée, elle est dans l'historique une fois
- [ ] Refuser l'autorisation, puis la redonner par « Ouvrir Santé Connect »
- [ ] Compte gratuit : pas de pub plein écran au retour de la fenêtre
- [ ] « Déconnecter » : l'app n'a plus d'autorisation dans Santé Connect

## Checklist avant publication

- [ ] `capacitor.config.json` → `server.url` = domaine de prod
- [ ] `GOOGLE_WEB_CLIENT_ID` posé sur Railway + ID client OAuth Android créé (SHA-1)
- [ ] Login Google natif testé sur téléphone (le code est en place, cf. section)
- [ ] Compte AdMob créé, app déclarée → remplacer l'APPLICATION_ID du manifest
- [ ] Blocs d'annonces créés → `ADMOB_BANNER_ID` / `ADMOB_INTERSTITIAL_ID`
      sur Railway
- [ ] AdMob : déclarer l'app dans Play Console liée (app-ads.txt si demandé)
- [ ] Tester le parcours pub : fin de séance → interstitiel ; bandeau présent
      sur l'accueil en Free, absent en VIP

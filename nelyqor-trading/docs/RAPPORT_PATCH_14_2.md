# PATCH 14.2 — Face ID (clés d'accès), mises à jour simplifiées, corrections d'authentification

Aucune stratégie, aucun seuil, aucun portefeuille ni aucune donnée d'apprentissage n'est modifié. Le mode réel reste
désactivé et garde toutes ses protections (Face ID n'est **pas** accepté pour activer le réel, liquider ou rapprocher un
flux réel : la phrase de signature reste exigée). Rien n'est déployé automatiquement.

## 1. Fonctionnement pour le propriétaire

1. Réglages › **Sécurité et Face ID** › « Configurer Face ID… » : mot de passe + code à 6 chiffres + phrase de
   signature (authentification forte, une seule fois par appareil), puis Face ID.
2. Mise à jour : « Installer la mise à jour » → version, date et liste des modifications → **Confirmer avec Face ID**.
3. Le serveur vérifie, installe, affiche la progression ; « installée et vérifiée » n'apparaît que lorsque l'agent de
   l'hôte a constaté le succès de **cette** demande (version en service = version demandée).
4. Même procédure pour « Revenir à la version précédente ».
5. Secours conservé : « Utiliser le mot de passe et la phrase » (ancienne méthode, inchangée côté serveur).

## 2. Modèle de sécurité (audit de l'existant et choix)

Existant (conservé) : l'iPhone signe en HMAC avec une clé dérivée de la **phrase de signature** (jamais envoyée) ; le
moteur PUIS l'agent de l'hôte revérifient avec `secrets/owner_command_key`, que l'API ne possède pas.

Ajout, sans validation « API seulement » :

| Élément | Garantie |
|---|---|
| Inscription d'une clé | l'empreinte SHA-256 de la clé publique, **extraite sur l'iPhone** de la réponse de l'authentificateur, est signée par la phrase du propriétaire (`passkey_enroll`). Le moteur et l'agent revérifient cette signature **à chaque utilisation** : une API compromise ne peut ni inscrire sa clé ni en substituer une. |
| Autorisation | objet canonique `{action, commit, ts, nonce, defi, rp_id}` ; son SHA-256 est le défi WebAuthn signé après Face ID. Action et commit exacts, 5 min, nonce unique (moteur et agent), refus après une révocation (arrêt d'urgence). |
| Vérifications (API, moteur, agent) | type `webauthn.get`, défi, origine HTTPS exacte, empreinte du RP ID, présence ET vérification de l'utilisateur (`userVerification: required`), signature ES256, compteur de signatures. |
| API | première barrière seulement : défis à usage unique, vérification par **py_webauthn** (Duo Labs, maintenu). |
| Agent de l'hôte | relit le registre du moteur mais ne fait confiance qu'aux inscriptions signées par la phrase (clé de l'hôte) ; garde ses propres révocations et compteurs ; exige que l'action autorisée corresponde (installer ≠ revenir). |
| Biométrie | aucune donnée biométrique côté serveur : Face ID déverrouille la clé privée **dans** l'iPhone. |

Conservé tel quel : commits de `origin/main` seulement, tests GitHub exigés, sauvegarde vérifiée, intégrité, contrôles
de santé, retour automatique, journal des versions, verrou anti-double installation, anti-rejeu.

## 3. Récupération (identifiants indisponibles)

- Appareil perdu : révoquer depuis un autre appareil (Face ID) ou avec mot de passe + code + phrase.
- Depuis le serveur : `docker compose exec engine python scripts/passkeys_admin.py lister | revoquer <id|tout>` et
  `sudo python3 -I scripts/passkeys_admin.py revoquer-hote <id|tout>` (mémoire de l'agent).
- Révocation totale : changer la phrase (`scripts/set_password.py --phrase-seule`, redémarrer le moteur) — toutes les
  inscriptions signées avec l'ancienne phrase deviennent invalides pour le moteur ET l'agent.

## 4. Problèmes signalés : analyse et corrections

- **« Signature invalide »** : aucune erreur de calcul trouvée dans le code (signature JavaScript identique à Python,
  test existant). La cause est donc une phrase qui ne produit pas la clé du serveur (casse, accents, espaces, saisie
  automatique de l'iPhone) ou un sel/clé régénéré. Corrections : phrase normalisée (Unicode NFC) sur l'iPhone et au
  réglage serveur ; message précis ; bouton **« Vérifier ma phrase de signature »** (aucun effet, vérifié par le
  moteur) ; champ de phrase sans correction automatique. Avec Face ID, la phrase n'est plus demandée à chaque mise à jour.
- **Double authentification** : un code déjà utilisé (par exemple à la connexion, dans la même fenêtre de 30 s) est
  refusé par l'anti-rejeu, avec un message générique trompeur. Les refus sont maintenant précis — code requis, code
  déjà utilisé (attendre le suivant), second facteur bloqué, trop de tentatives — **sans nouvel oracle** : mot de
  passe faux et code faux restent indiscernables.
- **Session pendant l'installation** : le suivi tolère le redémarrage du serveur (erreurs réseau → nouvelles tentatives),
  la session est persistée ; le résultat affiché est celui de la demande exacte.
- **Messages** : erreurs de validation (422) nommant le champ en clair (jamais sa valeur) ; causes Face ID précises
  (annulé, révoqué, défi expiré, autre domaine…). Aucun mot de passe, phrase ou clé n'est affiché ni journalisé.

## 5. Tests

Automatisés (`tests/test_patch14_2_passkeys.py`, authentificateur logiciel au format Face ID) : inscription et
utilisation, réussite et refus, rejeu, signature invalide, commit modifié après autorisation, action modifiée,
installation non autorisée, révocation (moteur, hôte, Face ID, phrase), récupération serveur, installation et retour
arrière par l'agent réel (`mise_a_jour.sh`, Docker simulé), méthode de secours, conservation des portefeuilles, ECDSA
Python pur = `cryptography`, même défi et même clé côté JavaScript ; API avec py_webauthn (recette GitHub).

Navigateur réel : Chrome sans interface avec un authentificateur virtuel (WebAuthn CTAP2) — inscription, autorisation
vérifiée par le vérificateur du moteur/agent, annulation de la vérification de l'utilisateur. **Aucun essai n'a été
fait sur un iPhone physique** : à faire par le propriétaire (Safari et application installée, iOS 16+) avant de
considérer Face ID comme validé ; d'ici là, la méthode de secours reste disponible.

## 6. Limites connues

- Nécessite `NELYQOR_DOMAIN` (RP ID = domaine de la PWA) ; un changement de domaine invalide les clés (à réinscrire).
- ES256 uniquement (format des clés d'accès Apple).
- Une clé d'accès synchronisée par le trousseau iCloud est utilisable sur les autres appareils Apple du même compte
  iCloud : la sécurité du compte iCloud fait partie du modèle.
- L'agent fait confiance au moteur pour **publier** une révocation faite depuis l'iPhone ; une révocation sur l'hôte
  (`revoquer-hote`) ou un changement de phrase ne dépend pas du moteur.

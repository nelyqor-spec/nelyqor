# NELYQOR TRADING — Rapport d'audit phase 8 : mise en service et validation prospective

Date : 28/11/2026. Branche de travail `claude/new-session-cv44ga` ; `main` contient les fusions des PR n° 1 et n° 3.

**Règles respectées pendant toute la phase** :
- aucun argent réel, aucun ordre réel, aucun emprunt, aucun dépôt ni retrait ;
- aucune dépense : aucun serveur commandé ;
- aucune activation du trading réel ;
- aucune promesse de rentabilité ;
- aucune nouvelle recherche historique ;
- générations v1, v2, v3 et E1 intactes.

Le Short reste exclusivement expérimental.

**Les quatre états à ne pas confondre** :

| | État au 28/11/2026 |
|---|---|
| **Développement** | **terminé** pour le périmètre de la phase 8 : WebSocket horodaté, bilan financier, apprentissage en ombre, compte sécurisé (double authentification, appareils), sauvegardes externalisées, mises à jour avec retour arrière, documentation (§ 2 à § 6 bis). Testé hors ligne et en CI. Les ajouts du § 6 bis ont passé une contre-expertise indépendante (§ 6 ter) et sont fusionnés dans `main` (PR n° 4) |
| **Installation réellement effectuée** | **aucune** sur un serveur définitif : il faut votre choix de machine et votre éventuelle commande (§ 4) |
| **Simulation opérationnelle** | **en partie** : les évaluations prospectives automatiques tournent sur `main` depuis la reprise du 28/11 (§ 1 ter : v1, v2, v3 et E1 valides, rejeu 0 divergence). La **simulation permanente 24 h/24 du robot** (comptes de 100 €) démarrera sur le serveur définitif, pas encore commandé |
| **Rentabilité financière** | **à démontrer** : quelques jours de données prospectives seulement ; critères fixés à 6 et 12 mois ; aucune conclusion possible |

---

## 1. Fusion et mise en service des évaluations prospectives

1. **Vérifications avant la fusion** (tête d90808f) :
   - checks de la PR verts ;
   - 717 tests ;
   - sécurité des workflows : seul réglage du drapeau du réel, `"false"` ;
   - empreintes figées vertes ;
   - `main` ancêtre direct de la branche.
2. **Fusion** de la PR n° 1 par « merge commit » : **818f421** (28/11, 09:13 UTC), après votre autorisation explicite.
3. **Pré-remplissage** des données (`nelyqor-donnees` sur `main`) : ✅ run 46129551977 : **COMPLET**. 423 marchés EUR, dont 392 à jour (93 %) ; 160 avec au moins 1 000 jours d'historique ; 259 Mo.
4. **Premier import du journal** : ❌ run 46134632301 (`seed_run_id=46121817643`, `force`) : **v3 INVALIDE**, 6 divergences de rejeu.
   - v1, v2 et E1 sont valides ; chaînes intactes.
   - L'archive n'a **pas** été créée ; l'issue n° 2 a été ouverte automatiquement.
   - Aucun nouvel import n'a été lancé.
   - **Cause trouvée** (§ 1 bis) : défaut du téléchargeur des bougies, corrigé ; reprise réussie (§ 1 ter).
5. **Planification** : actifs sur `main` depuis la fusion :
   - `nelyqor-prospective` (02:17 et 14:43 UTC) ;
   - `nelyqor-events` (horaire) ;
   - `nelyqor-microstructure` (09:37).

   Avant la reprise, une évaluation planifiée échouait **sans dommage** (archive non écrite, commentaire sur
   l'issue n° 2). Les créneaux ainsi manqués sont comptés, jamais reconstitués.
6. **Prédictions manquées** : jamais reconstituées. Les créneaux d'avant la fusion sont comptés et publiés comme
   manqués.

## 1 bis. Défaut des données trouvé à la mise en service (N11)

- **Diagnostic des caches** (`nelyqor-diag-donnees`, run 46135687867), comparaison bougie par bougie :
  - 434 marchés de chaque côté, aucun présent d'un seul côté ;
  - 19 bougies seulement ont des valeurs différentes ;
  - mais **430 marchés présentent des trous** : 4 750 bougies absentes du cache de `main` et 4 800 de celui de la
    branche, dont 732 sur les 30 derniers jours. Pour BTC, ETH, SOL, XRP et ADA, exactement **18** de chaque côté.
- **Sonde des bornes de l'API** (run 46136440611) :
  - `start` porte sur l'ouverture de la bougie ;
  - **`end` porte sur sa clôture** : avec `end = t+5h−1`, l'API renvoie les heures 0 à 3 ; avec `end = t+5h`, 0 à 4.
- **Cause** : le téléchargeur demandait `end = limite − 1 ms`. Il **perdait la dernière bougie de chaque fenêtre de
  1 440 bougies**, soit 18 par marché sur 1 100 jours.
  - Les deux caches, téléchargés à des dates différentes, ont perdu des bougies **différentes**, dont celles des
    5/11 et 8/11, dans la période d'historique utilisée par v3 pour ses décisions des 27 et 28/11.
  - Les mises à jour quotidiennes ne sont pas touchées.
  - Le faux Bitvavo des tests supposait des bornes inclusives, ce qui masquait le défaut.
- **Correction** (branche, commit f563052) :
  - `end` = clôture de la dernière bougie de la fenêtre ;
  - faux Bitvavo aligné sur la sémantique réelle ;
  - test `test_no_candle_lost_at_window_boundaries`. L'ancien test échouait lui aussi avec la sémantique réelle :
    2 994 bougies au lieu de 3 000.
- **Données de reprise** : export vérifiable du cache **exact** de l'évaluation 46121817643.
  - Run `nelyqor-export-donnees` **46136919562**, artefact `donnees-marche-46121817643`.
  - 328 Mo, empreinte `sha256:73b227e3…`, valable jusqu'au 26/02/2027.
  - Les trous de ce cache ne sont **pas** comblés (≈ 0,07 % des bougies), pour préserver le rejeu exact des décisions
    déjà enregistrées. C'est une limite documentée (N12).
- Aucune génération figée n'a été modifiée, et aucune prédiction n'a été reconstituée.

## 1 ter. Reprise sur `main` : validée (28/11)

Après votre autorisation, la PR n° 3 (phase 8) a été fusionnée (**d2d67c5**) une fois vérifiés : 744 tests, CI de
déploiement et d'incidents verte, sécurité des workflows, empreintes figées, aucun fichier figé modifié. Ensuite :

| Étape | Run | Résultat |
|---|---|---|
| Reprise des données (`seed_data_run_id = 46136919562`) | 46150255747 | ✅ empreinte sha256 vérifiée, cache exact extrait **sans modification**, enregistré sur `main`. « INCOMPLET » attendu : ce cache date de l'évaluation du 27-28/11 et la fraîcheur se mesure à moins de 3 h ; la mise à jour incrémentale de l'évaluation suivante l'a complété (+6 bougies par marché) |
| Import du journal (`seed_run_id = 46121817643`, `force`) | 46150465037 | ✅ **aucun problème détecté** : v1 valide ; v2 valide (56 lignes, chaîne intacte) ; **v3 valide, rejeu 0 divergence** (126 lignes) ; E1 valide (15 lignes) |
| Archive durable | même run | ✅ branche `prospective-journal` **créée** (ajout seul) |
| Planification | `nelyqor-events` 46150737631, microstructure 46135272552 | ✅ vertes sur `main` ; la prochaine évaluation planifiée (14:43 UTC) sera la première à repartir seule de l'archive |

Créneaux manqués : publiés, jamais reconstitués. Pour v3, 252 décisions sur 378 sont comptées manquées depuis le
27/11 00:00 : l'évaluation est quotidienne et les jours d'échec ne sont pas rattrapés.

## 2. Fiabilité des données : WebSocket Bitvavo horodaté par l'échange

**Problème** (phase 7) : `/ticker/book`, la source de prix du moteur, ne porte aucun horodatage de l'échange.

**Réalisé** (`backend/market_data/ws_feed.py`) :
- Le moteur suit, sur le WebSocket public, le carnet des marchés détenus et des 30 plus liquides :
  - instantané REST, puis mises à jour avec contrôle de nonce ;
  - horodatage de l'échange en nanosecondes, converti en millisecondes ;
  - retard corrigé du décalage d'horloge mesuré sur `/v2/time`.
- Diagnostic par marché :

  | Statut | Signification | Effet sur le moteur |
  |---|---|---|
  | `ok` | flux vivant, carnet synchronisé, mise à jour récente | — |
  | `immobile` | flux vivant ailleurs, carnet synchronisé, REST concordant | aucun : c'est un marché calme, pas une panne |
  | `desynchro` | rupture de nonce ou reconnexion non encore résorbée | entrée **refusée** |
  | `incoherent` | désaccord REST / WS au-delà de 50 pb pendant plus de 30 s | entrée **refusée** |
  | `retard` | l'échange envoie des données en retard de plus de 5 s | entrée **refusée** |
  | `flux_coupe` | aucun message depuis plus de 15 s | **repli sur les règles REST** et alerte unique après 1 min |

- Le flux ne s'active que contre l'API officielle. `NELYQOR_WS_FEED=0` le désactive.
- La source de prix reste le REST : le comportement déjà validé ne change pas.
- Après un instantané en échec, un nouvel essai attend au moins 5 s, pour ne pas épuiser la limite d'API.

**Tests** :
- **hors ligne** (`tests/test_phase8_ws_feed.py`, 18 tests) :
  - fraîcheur et latence, unités de temps ;
  - trous de nonce, instantané en échec, reconnexion ;
  - messages invalides ;
  - marché immobile ou flux coupé ;
  - désaccord avec le REST, retard de l'échange ;
  - horloge ;
  - intégration au moteur ;
- **vrai flux Bitvavo** (workflow `nelyqor-ws-check`, run 46130158690, runner GitHub, 8 min, API publique) :
  **8 critères sur 8 tenus**.

| Mesure réelle | Résultat |
|---|---|
| Synchronisation initiale des 30 marchés | 8,5 s |
| Retard échange → réception (médiane / p90 / p99 / max) | **52 / 53 / 58 / 101 ms** |
| Décalage d'horloge mesuré (5 mesures) | 2 à 6 ms |
| Régime établi (21 relevés × 30 marchés) | 630 « ok », 0 désynchronisé, 0 incohérent |
| 3 reconnexions forcées | resynchronisées en 7,8 s, 9,3 s et 8,8 s |
| Coupure simulée du flux | détectée en **5,0 s** (« flux_coupe ») ; reprise en 12,5 s |
| Ruptures de nonce / instantanés en échec / messages invalides | 0 / 0 / 0 (sur 66 065 messages) |
| Resynchronisations | 150, soit 30 marchés × 5 connexions (attendu) |

**Limite honnête** : pendant ce run réel, aucun des 30 marchés suivis n'est resté immobile, car ce sont les plus
liquides. La distinction « marché immobile / flux défaillant » est **prouvée hors ligne**, pas encore observée en
conditions réelles. Le runner GitHub n'est pas le serveur définitif.

## 3. Simulation financière permanente (`backend/learning/bilan.py`)

**Fonctionnement** :
- Le moteur calcule chaque heure un bilan, publié dans la copie d'affichage et lisible par `/api/bilan`.
- Le calcul se fait uniquement depuis le **journal réel**, en lecture seule.
- Une mesure impossible est publiée « non mesurable », avec sa raison, et jamais inventée.

**Indicateurs mesurés** :
- rendement brut, net après frais, et net après coût d'hébergement (pro rata, 7,19 €/mois par défaut) ;
- frais de transaction ; coûts d'exécution (écart avec le prix de référence de l'intention) ;
- baisse maximale du capital ; nombre de fills et d'allers-retours fermés ;
- qualité des décisions par stratégie : taux de réussite, espérance nette, gain moyen, perte moyenne ;
- fiabilité des prédictions (score de Brier) ;
- références passives : 100 € conservés, achat passif de BTC-EUR.

**Comptes expérimentaux de 100 € fictifs** : ce sont les comptes prospectifs des générations v1, v2, v3 et E1
(GitHub Actions, `scripts/suivi_prospectif.py`), plus le compte de simulation du moteur sur le serveur.

**Limites** :
- Les coûts d'exécution des ordres au marché ne sont pas mesurables : aucun prix de référence n'est enregistré
  (registre N5).
- La table `predictions` du moteur n'est pas alimentée (N6). La fiabilité des prédictions des générations est suivie
  par le tableau prospectif.

## 4. Apprentissage autonome en ombre (`backend/learning/apprentissage.py`)

**Existant avant la phase 8** :
- un registre de modèles (candidat → simulation → validé → actif), qui exige une preuve pour toute promotion ;
- le laboratoire `run_lab.py` : walk-forward sur l'historique, **non relancé** (aucune recherche historique).

**Ajouté** :
1. **Apprendre** : pour chaque stratégie, le robot estime l'espérance nette par aller-retour fermé, frais compris.
   Le rétrécissement bayésien fait que quelques transactions ont peu d'effet.
2. **Proposer** : un multiplicateur de taille entre **×0,5 et ×1,5** par stratégie.
   - Les stratégies gagnantes reçoivent plus, les perdantes moins.
   - Il n'y a ni nombre minimal ou maximal de transactions, ni objectif quotidien.
   - Les plafonds du Guardian restent au-dessus.
3. **Tester en ombre** :
   - la proposition est figée (empreinte sha256) et n'est **jamais appliquée** au compte simulé ;
   - elle n'est évaluée que sur les transactions **postérieures** à sa création, donc des données inédites ;
   - une nouvelle proposition est figée chaque semaine.
4. **Promouvoir** : critère fixé à l'avance.
   - Il faut que la borne basse de l'IC95 (bootstrap par blocs) de la différence journalière ombre − réel soit
     **> 0**, et que la baisse maximale ne soit pas aggravée de plus de 5 points.
   - Le statut maximal est « valide » au registre. **L'activation reste votre décision.**

Tests : `tests/test_phase8_apprentissage.py` (9 tests).
- Le robot apprend dans les deux sens.
- L'inédit seul compte ; une tendance inversée n'est pas promue.
- Le laboratoire n'active jamais une proposition ; une proposition altérée est refusée.
- La base du moteur n'est jamais modifiée par le script ; le calcul est suspendu en disque critique.

## 5. Serveur définitif et iPhone : préparé, **pas encore installé**

- **Hébergement** (`docs/INFRASTRUCTURE.md`, prix à revérifier dans la console avant de commander) :
  1. votre PC Linux, s'il est déjà allumé en permanence : ≈ 2 à 7 €/mois d'électricité ;
  2. **Hetzner CX23** (Allemagne, 2 vCPU, 4 Go) : ≈ **7,19 € TTC/mois**, recommandé pour le 24 h/24 ;
  3. plans B : Hetzner CAX11, OVHcloud VPS-1 ;
  4. Oracle Always Free : bac à sable seulement.
- **Installation accompagnée** :
  - `docs/GUIDE_PROPRIETAIRE.md` (langage simple) ;
  - `docs/INSTALLATION.md` (commandes exactes) ;
  - `scripts/install_serveur.sh`.
- **Vérifications sur le serveur** : `docs/VERIFICATION_SERVEUR.md`, 23 points (dont 19 à 23 : compte, appareils, sauvegarde externalisée, mise à jour), tous **« à faire »** :
  - Docker et démarrage automatique ;
  - pare-feu et SSH, connexions sécurisées, HTTPS ou Tailscale ;
  - redémarrage après incident ; sauvegarde et restauration ;
  - alertes ; horloge ;
  - données Bitvavo REST et WebSocket ;
  - CPU et mémoire, vitesse réelle d'analyse ;
  - disque ; bilan.

  Aucun de ces points n'est déclaré validé.
- **Recette iPhone** : `docs/RECETTE_IPHONE.md`, **37 étapes**. Les étapes 31 à 33, nouvelles, vérifient que le robot
  continue téléphone éteint et application fermée, et que les alertes arrivent sur l'écran verrouillé. **À faire
  avec vous.**

## 6 bis. Compte sécurisé, plusieurs appareils, sauvegardes externalisées, mises à jour (exigences du 28/11)

Tout est conçu **dans l'architecture existante** : l'API reste sans accès au moteur ni aux clés ; aucun nouveau
secret Docker ; aucune génération figée touchée.

1. **Compte propriétaire** (N13) :
   - **identifiant** + mot de passe scrypt. L'identifiant est la 2e ligne facultative du secret existant, donc les
     installations actuelles restent compatibles ;
   - **double authentification TOTP** (RFC 6238, vecteurs officiels testés, bibliothèque standard) : anti-rejeu,
     tolérance d'un pas d'horloge, activation en 2 temps (le code de l'application prouve l'enregistrement) ;
   - **10 codes de récupération** à usage unique, stockés en empreinte seulement ;
   - exigée à la connexion **et** pour l'activation du réel et la liquidation ;
   - un code manquant ou faux reçoit le même message qu'un mauvais mot de passe et compte comme un échec
     (verrouillage par adresse inchangé) ;
   - défaut **R6 corrigé** au passage (phrase de signature ≠ mot de passe en vigueur ; écriture atomique).
2. **Accès synchronisé depuis plusieurs appareils** (N14) :
   - toutes les données vivent sur le serveur, donc chaque appareil voit le même robot en direct ;
   - les sessions par appareil sont enregistrées dans `api.db` (identifiant en sha256) et survivent au redémarrage
     de l'API ;
   - un nouveau mot de passe les ferme toutes ;
   - liste et déconnexion d'un appareil, ou de tous les autres, depuis l'application ;
   - `revoquer_acces.sh --sessions / --2fa` sur le serveur (téléphone et codes perdus).
3. **Sauvegardes automatiques, chiffrées, externalisées** (N15) :
   - copie nocturne hors du serveur des seuls fichiers chiffrés et authentifiés, vers une destination **choisie par
     vous** : stockage en ligne via rclone, NAS par SSH ou disque monté ;
   - le dernier jeu est **relu depuis la destination** et contrôlé (identique, sha256, HMAC) ;
   - alerte en cas d'échec ; rappel hebdomadaire tant que rien n'est configuré.
4. **Mises à jour sans réinstallation ni perte** et **retour à une version précédente** (N16, `scripts/mise_a_jour.sh`) :
   - sauvegarde vérifiée d'abord, et conservation de l'image en service ;
   - construction avant tout arrêt, puis contrôle de santé ;
   - **retour automatique** si la nouvelle version n'est pas saine ;
   - retour manuel (`--revenir`, avec ou sans les données d'avant la mise à jour) ;
   - refus d'une version qui activerait le réel par défaut ou qui n'est pas sur `main`.
5. **Preuves** :
   - `tests/test_phase8_compte.py` (21) ;
   - `tests/test_phase8_externalisation.py` (5), sauvegarde planifiée de la phase 7 complétée ;
   - `tests/test_phase8_mise_a_jour.py` (6 scénarios, vrai dépôt git, Docker simulé) ;
   - parcours réel dans Chromium au format iPhone 13 : activation, codes affichés, 2e appareil refusé sans code puis
     admis avec un code de récupération, révocation effective ;
   - suite complète : **776 tests**, ruff, mypy.
6. **Non validé sur machine réelle** : lignes 19 à 23 de `docs/VERIFICATION_SERVEUR.md` et étapes 34 à 37 de la
   recette iPhone. Elles sont **à faire** : Safari réel, app « Mots de passe », vraie destination externe, vraie
   mise à jour Docker.

Guide du propriétaire : `docs/SAUVEGARDES.md`.

## 6 ter. Contre-expertise indépendante avant fusion (28/11)

À votre demande, un relecteur distinct, sans contexte préalable, a examiné en lecture seule tout le § 6 bis
(d2d67c5..ff02093). Il a fait des essais concrets, dont 8 requêtes simultanées et des scénarios Docker.

**Résultat** : **aucun P0**, aucun contournement de la double authentification ; **2 P1** et **10 P2**, tous corrigés
avec un test de non-régression (`docs/REGISTRE_DEFAUTS.md`, C8-1 à C8-12 ; C8-13 accepté et documenté) :
- **P1, mise à jour** : le contrôle de santé pouvait lire le battement de l'ANCIEN moteur et valider une version
  défaillante. Il exige maintenant un battement écrit après le démarrage du nouveau moteur et 4 succès consécutifs.
  Une version qui tombe après une minute est retirée automatiquement (test).
- **P1, externalisation** : un NAS figé pouvait bloquer toutes les sauvegardes suivantes sans alerte. Corrigé par
  des délais SSH, une durée bornée à 30 min, une limite systemd de 2 h et une alerte.
- **P2** :
  - double authentification : rejeu simultané, force brute distribuée, oracle temporel, confirmation sans limite ;
  - secrets écrits brièvement lisibles ;
  - externalisation : copies tronquées jamais refaites, rétention rclone récursive, destination injectable ;
  - mise à jour : drapeau du réel codé en dur non détecté, construction modifiant le code en service, mauvaise
    sauvegarde au retour ciblé.

**Preuves après corrections** (d18f309) :

| Contrôle | Run | Résultat |
|---|---|---|
| Tests, ruff, mypy, empreintes figées | 46155055257 | ✅ 792 tests |
| Déploiement en Docker réel + recette PWA Chromium | 46155055244 | ✅ **105 / 0 / 0**, dont 4 nouveaux contrôles de sessions (survie au redémarrage de l'API, 2 appareils listés, révocation effective, identifiant absent en clair de `api.db`) ; PWA 44/44 |
| Incidents en Docker réel | 46155055301 | ✅ |

Aucun fichier figé n'a été modifié depuis `main`. Le drapeau du réel n'apparaît que dans les contrôles et les tests.

## 6. Registre des défauts (`docs/REGISTRE_DEFAUTS.md`)

Réorganisé en 6 catégories, avec priorité et critère de validation pour chaque point :
1. anomalies corrigées à retester sur le serveur ;
2. défauts persistants ;
3. limitations techniques ;
4. améliorations financières ;
5. risques potentiels ;
6. ergonomie.

**Tous les P0** (sécurité et fiabilité de la simulation) sont **traités ou atténués**. Leur validation finale se fait
sur le serveur.

**Mission de corrections après la phase 8** :
- P1 :
  - R5 : verrouillage SSH ;
  - N2 : alerte si une proposition d'apprentissage est altérée ;
  - N5 : coût d'exécution des ordres au marché ;
  - N8 : bilan affiché dans l'application ;
- puis P2 : R4, N6, N7, N9, N10, R14.

## 7. Tests et preuves CI

| Contrôle | Run | Résultat |
|---|---|---|
| Tests, ruff, mypy, empreintes (phase 8) | `nelyqor-trading` sur la branche | ✅ 744 tests en local sur f563052 ; CI verte sur chaque commit de code poussé (dernier relevé : 01157ff) |
| Contrôle de déploiement (vrai Dockerfile, recette PWA Chromium) | 46130630709 (659858d) | ✅ |
| Contrôles d'incidents (vraie pile Docker) | 46130630723 (659858d) | ✅ |
| Flux WebSocket réel | 46130158690 | ✅ 8 critères sur 8 |
| Pré-remplissage sur `main` | 46129551977 | ✅ COMPLET |
| Import du journal sur `main` | 46134632301 | ❌ v3 INVALIDE (cause N11, § 1 bis) |
| Diagnostic des caches / sonde des bornes | 46135687867 / 46136440611 | cause établie |
| Export du cache exact | 46136919562 | ✅ artefact vérifiable |
| Fusion PR n° 3 (d2d67c5) : déploiement / incidents / CI | 46137259482 / 46137259492 / 46137325231 | ✅ |
| Reprise des données sur `main` | 46150255747 | ✅ sha256 vérifié |
| Import du journal sur `main` | 46150465037 | ✅ v1, v2, v3, E1 valides ; rejeu 0 divergence ; archive créée |
| Compte, appareils, sauvegardes, mises à jour (§ 6 bis) | local | ✅ 776 tests (CI de la branche à chaque poussée) |

## 8. Coûts

| Poste | Coût |
|---|---|
| Phase 8 (GitHub Actions, dépôt public) | **0 €** |
| Serveur recommandé | ≈ 7,19 € TTC/mois, **non commandé** |
| Alertes ntfy, Tailscale, Let's Encrypt | 0 € |

## 9. Limites

1. Aucun serveur définitif ; aucune vérification réelle sur machine ni sur iPhone.
2. Exécution d'ordres réels jamais vérifiée (aucune transaction).
3. Rentabilité non démontrée : quelques jours de prospectif.
4. Le WebSocket n'est qu'un garde-fou : la source de prix reste le REST. La couverture se limite aux marchés détenus
   et aux 30 plus liquides.
5. L'apprentissage ne porte que sur la taille des positions ; il n'est jamais appliqué sans votre décision.

## 10. Vos prochaines manipulations

**La procédure est interrompue : votre intervention est nécessaire** (décisions et dépense qui vous reviennent).

Objectif : **simulation permanente le 1er décembre**. C'est encore possible si la machine est disponible le 30/11 :
l'installation guidée prend environ 1 h, les vérifications et la recette environ 2 h.

**Manipulation 1** : faite. Fusion autorisée le 28/11 et réalisée après la contre-expertise et une CI entièrement
verte (§ 6 ter).

**Manipulation 2** (votre décision et votre dépense) : choisir la machine (`docs/GUIDE_PROPRIETAIRE.md`, § 2 ;
recommandé : Hetzner CX23, ≈ 7,19 € TTC/mois, à revérifier) et la commander **vous-même**, puis me prévenir. Rien
n'est commandé sans vous.

**Manipulation 3** (gratuite, votre choix) : choisir la **destination des sauvegardes externes**
(`docs/SAUVEGARDES.md`, § 2). Exemple : un stockage en ligne déjà à vous, avec ses 15 Go gratuits.

**Ensuite, ensemble** :
1. l'installation ;
2. le mot de passe, l'identifiant et la phrase de signature, saisis par vous seul ;
3. l'activation de la double authentification ;
4. les 23 vérifications de `docs/VERIFICATION_SERVEUR.md` ;
5. la recette iPhone en 37 étapes.

La simulation permanente ne sera déclarée opérationnelle qu'une fois tout cela vert, **en simulation uniquement**.
Les phases 9 et 10 amélioreront ensuite l'intelligence financière (registre : N5, N6, N7…), toujours en ombre et
validées sur des données inédites.

**Pendant ce temps, sans vous** : les évaluations prospectives planifiées continuent sur `main`.
- Le garde de rattrapage saute toute évaluation planifiée moins de 20 h après une réussite. L'import de 13:41 UTC en
  est une, donc les créneaux du 28/11 à 14:43 et du 29/11 à 02:17 sont sautés.
- La **première évaluation entièrement automatique** est celle du **29/11 à 14:43 UTC**.
- Je la vérifierai et je fermerai l'issue n° 2 si elle est verte.

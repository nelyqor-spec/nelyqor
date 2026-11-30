# PATCH 14 — Analyse haute fréquence, Opportunity Radar et corrections complémentaires

Ce rapport distingue ce qui est **terminé et vérifié**, **partiel**, **non réalisable** et ce qui **demande une validation du
propriétaire**. Aucune rentabilité n'est annoncée sans preuve statistique. Le trading réel reste désactivé, et aucune
stratégie existante n'a été modifiée.

## 1. Audit initial (vérifié dans le code, avant modification)

| Élément | Fonctionnement réel constaté |
|---|---|
| Récupération des cours | REST `/ticker/book` (meilleur prix seulement), une fois par itération de la boucle principale : environ toutes les 5 s, plus la durée du cycle. Volumes 24 h toutes les 60 s. |
| WebSocket | Canal `book` (carnet complet, horodaté par l'échange) pour 30 marchés au plus : positions détenues, puis marchés les plus liquides. Servait **uniquement** à l'horodatage et au contrôle de fraîcheur. **Aucun canal de transactions.** |
| Analyses et décisions | Toutes les **60 s**, sur des bougies **1 h clôturées** (historique de 3 000 bougies, rafraîchi quand la dernière a 2 h). |
| Surveillance des positions | Gestion et protections toutes les 60 s. Stops du simulateur vérifiés toutes les ~5 s. Stops réels hébergés chez Bitvavo. Revue immédiate après une exécution hors cycle (PATCH 6 et 13). |
| Temporalités | 1 h (décisions). Graphiques de la fiche : 1 min à 1 j (PATCH 10). **Pas de 10 min ni de 30 min, pas d'analyse à la seconde.** |
| Ressources du serveur | Non mesurables depuis cet environnement (pas d'accès au VPS). Limites Docker : news 0,5 CPU / 700 Mo ; laboratoire 0,5 CPU / 900 Mo. |
| Patchs 1 à 13 | Suite de non-régression complète réussie avant le début du patch (956 réussis, 1 ignoré). |
| Double authentification | **Déjà présente** (PATCH 8.9) : TOTP compatible iPhone (app Mots de passe, Google Authenticator…), codes de récupération, limitation des tentatives, activation volontaire. Couverte par `tests/test_phase8_compte.py`. Inchangée. |
| Sauvegardes | **Déjà présentes** : chiffrées, authentifiées, vérifiées (`backup.sh`, `sauvegarde_auto.sh`) ; restauration (`restore.sh`) testée en environnement isolé ; externalisation (`externaliser_sauvegardes.sh`) vers un disque, un serveur SSH ou un stockage rclone. **La destination n'est pas configurée : c'est au propriétaire de la choisir** (voir §8). |
| Déconnexions iPhone | Cause trouvée : au relancement de l'application pendant le redémarrage d'une mise à jour, l'échec de `/api/session` (serveur injoignable) affichait **l'écran de connexion** alors que la session restait valide. Corrigé (§4). |

## 2. Fréquences avant et après

| | Avant | Après |
|---|---|---|
| Cours (REST) | ~5 s | ~5 s (inchangé, sert de secours) |
| Carnet d'ordres (WebSocket) | temps réel, horodatage seulement | temps réel, **analysé chaque seconde** |
| Transactions publiques | aucune | **temps réel** (canal `trades`) : volumes acheteurs et vendeurs, cadence |
| Analyse financière et graphique | 60 s (1 h) | **chaque seconde** (30 marchés au plus) **+** les 60 s / 1 h existantes, conservées |
| Temporalités | 1 h | **1, 5, 10, 30 min et 1 h** construites sur données réelles, plus le 1 h existant |
| Surveillance des positions | 60 s (+ hors cycle) | **chaque seconde** : un franchissement du stop déclenche la revue dans la boucle principale (≤ 5 s) |
| Décision événementielle | — | chaque seconde (marchés sous surveillance renforcée) |

La fréquence d'analyse n'est pas une fréquence de transaction : une seule position par marché, pause de 15 min après une
sortie, budget plafonné.

## 3. Nouveautés réalisées

### 3.1 Analyse haute fréquence — `backend/analyse/haute_frequence.py` (TERMINÉ, testé)
- Par seconde et par marché :
  - variations 1 s, 10 s, 60 s et 5 min, accélération, volatilité ;
  - pression acheteuse sur 30 s (volumes réels selon le côté de l'agresseur) et cadence des transactions ;
  - déséquilibre des 5 meilleurs niveaux du carnet, liquidité à ±1 %, spread ;
  - supports et résistances sur 1 h ;
  - tendances 1, 5, 10, 30 min et 1 h.
- Bougies 5, 10, 30 et 60 min **agrégées à partir des minutes réelles**, alignées sur l'heure UTC. Une minute sans
  transaction n'est jamais comblée (le nombre de minutes présentes est publié). Les périodes clôturées sont distinguées de
  la période en formation.
- Pas d'analyse sur des données périmées : carnet de plus de 10 s, analyse refusée.
- **Mesures** : délai échange → réception (médian, p95), durée d'analyse (médiane, p99), nombre de transactions reçues.
  Publiées toutes les 5 s, visibles sur l'iPhone.
- **Consommation mesurée** (30 marchés, 24 h de minutes et 5 000 transactions par marché) : **4 ms par seconde en
  médiane, 53 ms au p99** (recalcul au changement de minute). La première version mesurait 633 ms : elle a été optimisée
  (agrégats recalculés une fois par minute, compteurs par seconde). Mémoire du processus de mesure : environ 56 Mo au
  maximum.
- **Requêtes API** : une requête REST d'historique 1 min par marché suivi, une seule fois, au plus une par seconde.
  Le reste passe par le WebSocket.

### 3.2 Opportunity Radar — `backend/radar/radar.py` (TERMINÉ pour les sources ci-dessous, testé sur formats documentés)
- Service **isolé** : il tourne dans le conteneur « news », sans accès au moteur ni aux clés. Il lit les données toutes les
  5 min et publie un fichier lu en LECTURE SEULE par l'API (affichage). **Le moteur ne le lit pas** : règle du propriétaire
  « ne pas connecter les actualités aux décisions actives sans validation préalable » (tests d'isolation existants).
- **Sources autorisées** : API publiques officielles, sans clé, de **Bitvavo, Binance, Coinbase, Kraken et Crypto.com**
  (listes de marchés et leur état : ouvert, pré-ouverture ou enchère) ; annonces dans les actualités déjà collectées ;
  CoinGecko gratuit (capitalisation et offre, quand disponibles).
- **Fiabilité** : « officielle » (API ou domaine de la plateforme), « presse », « rumeur ». Une rumeur n'est jamais utilisée
  pour trader. La première exécution sert de **référence** : rien n'est déclaré « nouveau » à tort.
- Risque et confiance : **échelles expérimentales non calibrées**, avec leurs raisons. Potentiel « indéterminé » et
  incertitude « très élevée » : rien n'est inventé.
- Le **moteur** détecte lui-même, via l'API Bitvavo, les nouvelles cotations Bitvavo (marché apparu après la mise en
  service) et les place sous **surveillance renforcée** pendant 72 h. Ces marchés passent en priorité dans le WebSocket,
  donc dans l'analyse à la seconde.
- Les annonces de cotation des **autres plateformes** (Binance, Coinbase…) pour une crypto négociable sur Bitvavo sont
  **affichées** dans le Radar, mais **ne déclenchent pas** la surveillance de la stratégie : ce branchement attend votre
  validation explicite (§8).

### 3.3 Stratégie événementielle — `backend/strategies/evenementiel.py` (TERMINÉE en mode observation ; simulation activable)
- Isolée : **budget propre** (10 % du capital au plus, 5 % par opération), comptabilité et journal propres. Aucune autre
  stratégie n'est modifiée ni ne partage ses positions. Une seule position par marché.
- **Entrée**, toutes les conditions requises :
  - élan 60 s d'au moins +1,5 %, accélération, pression acheteuse d'au moins 62 % ;
  - cadence des transactions au moins 2 fois la normale ;
  - carnet déséquilibré à l'achat, spread d'au plus 80 pb, profondeur d'au moins 20 fois le montant ;
  - tendance 5 min non baissière, hausse sur 5 min d'au plus 25 % ;
  - **coûts estimés d'au plus 1/3 de l'élan** (sinon refus motivé : espérance nette insuffisante).
- **Sortie** :
  - stop initial à −3 % et stop suiveur ;
  - vente de la moitié à +4 %, puis stop remonté au prix d'entrée plus les frais ;
  - sortie sur essoufflement, au bout de 2 h, ou sans données depuis 30 s (prudence) ;
  - pause de 15 min avant toute nouvelle entrée sur le marché.
- Glissement modélisé selon la profondeur ; aucune vente n'est supposée exécutée au prix voulu.
- **Modes** :
  - observation (**défaut**) : exécutions virtuelles au carnet réel ;
  - simulation : portefeuille fictif, via le Guardian et les protections. Les ventes partielles y sont désactivées pour que
    la comptabilité reste identique à celle du moteur ;
  - arrêt.
  - **Le réel n'est pas câblé** : la valeur « reel » est refusée par le moteur et par l'API.
- **Journal d'apprentissage** (table `opportunites`) : chaque opportunité, exploitée ou non, avec ses conditions, ses
  raisons, les prix d'entrée et de sortie, le résultat et les frais. Conservé, et restauré après un redémarrage.

### 3.4 Interface iPhone (TERMINÉ, design conservé)
- Onglet IA → **Opportunity Radar** :
  - mode de la stratégie ;
  - budget, engagé, opérations, résultat net ;
  - surveillance renforcée ;
  - cotations détectées : compte à rebours, risque, confiance, potentiel et incertitude, disponibilité sur Bitvavo, raisons,
    sources ;
  - historique des opportunités ;
  - mesures de l'analyse à la seconde.
- Notifications (système existant, avec suppression des doublons) : nouvelle cotation, opportunité, achat, vente.

## 4. Corrections

| Problème | État |
|---|---|
| Déconnexion au relancement pendant une mise à jour | **Corrigé** : seul un refus 401 affiche la connexion ; une panne passagère est réessayée (2 à 30 s) avec un message clair. |
| Message d'expiration de session | **Ajouté** : « Votre session a expiré (2 h sans activité ou 12 h depuis la connexion) ». Les durées de session sont **inchangées** (aucun affaiblissement). |
| Retour à la version précédente depuis l'iPhone | **Ajouté** : bouton dans Réglages → Mises à jour, même procédure (mot de passe, code, signature). L'agent n'accepte que la version d'où vient la dernière mise à jour réussie et utilise l'image conservée (`--revenir`). |
| Libellés « Génération … » coupés, textes qui débordent | **Corrigé** (CSS : retour à la ligne, largeurs minimales). |
| iPhone SE (320 px) : la page Réglages s'élargissait (avertissement non sécable) et la barre d'onglets sortait de l'écran | **Corrigé**, découvert par la recette iPhone automatisée : barre d'onglets contenue dans l'écran, avertissements à la ligne. Recette rejouée en local sur iPhone SE, 14 et 15 Pro Max : six onglets sans débordement. |
| Rachat immédiat après une sortie (stratégie événementielle) | **Défaut trouvé par les tests, corrigé** : pause de 15 min. |
| Statuts « Non sécurisé » (PUMP, TIA) | **Résolus par les patchs 11 et 13** : PUMP vendue est retirée des positions ; TIA est affichée « Vente impossible sous le minimum : position résiduelle NON protégée », avec sa raison exacte, sous surveillance et en procédure de récupération. Aucun statut « protégé » sans stop effectif. Rien de plus à modifier. |
| Rafraîchissement du cache après mise à jour | Vérifié : numéro de version de l'application 20261206-1, coquille sans cache (Caddy). |

## 5. Tests

- `tests/test_patch14_radar_hf.py` (15 tests) :
  - temporalités et bougie en formation ;
  - minutes absentes non comblées, ordre des transactions ;
  - métriques à la seconde et refus des données périmées ;
  - entrée motivée, vente partielle, stop suiveur, journal ;
  - refus sans bruit, hausse épuisée, essoufflement ;
  - chute brutale et illiquidité (glissement), données absentes ;
  - mode simulation et budget isolé ;
  - formats des cinq plateformes, fiabilité, référence initiale, nouvelle cotation officielle, source en panne ;
  - annonces sans invention ;
  - moteur : mode réel refusé, nouvelle cotation détectée, annonce du radar NON lue par le moteur, redémarrage ;
  - analyse à partir du carnet WebSocket, publication des mesures ;
  - API (authentification, mode « reel » refusé) ;
  - iPhone (reconnexion, retour arrière, libellés) ;
  - étude historique sans anticipation.
- **Résultats** : 971 tests locaux réussis, 1 ignoré (modèle de traduction réel, vérifié sur GitHub). Sur GitHub : tests du
  robot, recette Docker complète avec la recette iPhone (118 contrôles), contrôle d'incidents, flux WebSocket et
  traduction, tous réussis.
- **Non-régression** : tous les tests précédents (patchs 1 à 13, authentification, double authentification, mises à jour,
  sauvegardes et restauration, protections, réel verrouillé, affichage).
- **Étude historique** (`scripts/etude_evenementielle.py`, workflow GitHub `nelyqor-etude-evenementielle`) : nouvelles
  cotations Bitvavo des 540 derniers jours, 72 h de bougies 1 min réelles, deux moitiés chronologiques, critère fixé à
  l'avance. **Résultat (exécution GitHub du 30/11/2026) : NON VALIDÉE.**

  | | 1re moitié | 2de moitié | Total |
  |---|---|---|---|
  | Opérations | 539 | 981 | 1 520 (114 cotations) |
  | Gagnantes | 91 (17 %) | 169 (17 %) | 260 (17 %) |
  | Rendement moyen net par opération | −1,98 % | −1,97 % | **−1,97 %** (IC 95 % : −2,08 % à −1,87 %) |
  | Facteur de profit | 0,10 | 0,09 | 0,09 |

  La version « minute » des règles **perd nettement et de façon stable** sur les nouvelles cotations, après frais et
  glissement. La stratégie **reste en observation** : elle ne doit pas être passée en simulation active sur cette base.
  L'historique public ne permet de tester que cette version : le carnet et le côté des transactions ne sont pas publiés
  historiquement. La version « seconde » (filtres pression, carnet, cadence) ne pourra être jugée qu'en observation
  prospective.

## 6. Limites techniques et fonctionnalités non réalisables

- **X (Twitter)** : l'API n'est pas gratuite. Non intégré (aucun contournement).
- **Google News** : non intégré dans ce patch. Les annonces passent par les sources d'actualité existantes.
- **Tokenomics détaillées, répartition des jetons, déblocages futurs** : aucune source gratuite fiable. Affichés « non
  disponibles », jamais inventés. La capitalisation et l'offre viennent de CoinGecko quand c'est possible (correspondance
  par symbole, qui peut être ambiguë et est signalée comme telle).
- **Date et heure de lancement** : retenues seulement si elles figurent explicitement dans l'annonce, sinon « date non
  annoncée ».
- **Analyse « chaque seconde »** : pour les 30 marchés suivis par le WebSocket (limite existante). Les autres marchés
  gardent l'analyse REST et 1 h.
- **Exécution à la seconde en mode simulation** : les ordres de la stratégie sont exécutés par la boucle principale
  (≤ 5 s), jamais par la tâche d'analyse (pas de concurrence d'accès au portefeuille).
- **Réel pour la stratégie événementielle** : non câblé. Il faudra une validation statistique (étude historique, puis
  observation prospective suffisante) et une décision du propriétaire, avec les verrous existants du réel.
- **Laboratoire** : le journal des opportunités est conservé et exploitable, mais l'évaluation automatique par le
  laboratoire isolé n'est pas encore branchée (partiel).
- **Ressources du VPS** : non mesurées sur le serveur réel (pas d'accès). Mesures faites en local (§3.1).

## 7. Risques résiduels
- Nouvelles cotations : volatilité extrême, liquidité faible, gaps. Les règles sont des **heuristiques non validées**.
- Sources tierces : format ou disponibilité qui changent. Une source en panne n'arrête pas les autres et est signalée.
- Ambiguïté des symboles (CoinGecko, annonces) : signalée et jamais utilisée pour trader. Seules les annonces
  « officielles » mettent un marché sous surveillance.

## 8. Interventions du propriétaire
1. **Destination des sauvegardes externalisées** (non configurée) : disque externe, serveur SSH ou stockage en ligne via
   rclone (offres gratuites suffisantes). Une ligne dans `secrets/backup_remote` (voir `docs/SAUVEGARDES.md`). C'est
   peut-être un nouveau compte (ex. Google Drive ou Backblaze B2 gratuits) ; rien n'est créé ni payé automatiquement.
2. **Mode de la stratégie événementielle** : observation par défaut. Passage en simulation depuis l'iPhone (Radar) quand
   vous le souhaitez.
3. **Double authentification** : déjà disponible ; à activer dans Réglages si ce n'est pas fait.
4. **Validation à décider** : autoriser (ou non) le moteur à placer sous surveillance une crypto négociable sur Bitvavo
   lorsqu'une cotation **officielle** est annoncée sur une autre plateforme (lecture du fichier du radar par le moteur).
   Non activé, conformément à votre règle sur les actualités.

## 9. Déploiement et retour arrière
- Après **autorisation** de fusion dans main et réussite des tests GitHub sur main : iPhone → Réglages → Mises à jour →
  « Installer la mise à jour ». Ou au terminal : `sudo scripts/mise_a_jour.sh --appliquer`.
- Après le déploiement, la base reçoit automatiquement la nouvelle table `opportunites` (migration v3, rien n'est
  effacé), et le service news lance le radar.
- **Retour arrière** : iPhone → Réglages → Mises à jour → « Revenir à la version précédente », ou au terminal
  `sudo scripts/mise_a_jour.sh --revenir`. Les anciennes versions ignorent la table ajoutée.
- **Désactivation sans retour arrière** :
  - stratégie : mode « Arrêt » (Radar) ;
  - radar : `NELYQOR_RADAR=0` dans l'environnement du service news ;
  - analyse à la seconde : `NELYQOR_WS_FEED=0` (coupe aussi le carnet WebSocket, repli REST).

## 10. Correction du PATCH 14 : temporalités 3 / 5 / 10 min et recherche d'une meilleure configuration

**Changement.** Les temporalités décisionnelles de l'analyse haute fréquence sont maintenant **3, 5, 10, 30 min et 1 h**. Les
bougies 1 min réelles restent la matière première, et l'analyse chaque seconde, les WebSockets et l'Opportunity Radar sont
conservés. Aucune stratégie historique n'est modifiée. La stratégie événementielle reste **en observation**.

**Méthode (contre le surapprentissage).**
- 4 unités de temps × 3 variantes **fixées à l'avance**, sans recherche de paramètres :
  - **base** : règles actuelles, seuils proportionnels à √n ;
  - **atr** : stops adaptés à la volatilité réelle ;
  - **atr+mtf** : idem, avec confirmation par les tendances 30 min et 1 h et refus des entrées tardives.
- Mêmes données pour toutes les configurations : 114 nouvelles cotations Bitvavo, 72 h de bougies 1 min réelles chacune.
- Sélection sur les **60 % les plus anciennes** ; vérification sur les **40 % les plus récentes, inédites**.
- Sans anticipation : signal sur bougie clôturée, entrée à l'ouverture suivante. Frais 0,25 % par ordre, glissement 0,5 % par
  ordre.

**Résultats (GitHub Actions, 30/11/2026)** — variante la moins mauvaise de chaque unité, « étude → inédites » :

| Unité | Variante | Opérations | Rendement net moyen / opération | Gagnantes | Facteur de profit | Durée moyenne | Retard d'entrée | Faux signaux | Retournements brutaux | Sorties prématurées | Perte max. cumulée |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 min (référence) | atr+mtf | 303 → 353 | −1,89 % → −1,80 % | 20 % → 20 % | 0,17 → 0,18 | 12 min | +1,9 % | 20 % | 34 % → 33 % | 36 % → 44 % | −5,7 → −6,4 |
| 3 min | atr+mtf | 104 → 129 | −1,78 % → **−2,81 %** | 27 % → 19 % | 0,37 → 0,19 | 29 min | +3,4 % | 22 % | 26 % → 14 % | 52 % → 44 % | −1,8 → −3,6 |
| 5 min | atr | 106 → 141 | −2,27 % → −2,76 % | 31 % → 23 % | 0,35 → 0,28 | 49 min | +5,5 % | 14 % → 27 % | 18 % → 11 % | 54 % → 55 % | −2,4 → −3,9 |
| 10 min | base | 63 → 69 | −1,82 % → −1,96 % | 24 % → 26 % | 0,09 | 15 min | +7,5 % | 68 % | 67 % → 58 % | 59 % → 49 % | −1,1 → −1,4 |

Les 12 configurations détaillées (variantes base, atr et atr+mtf pour chaque unité) sont dans le journal du workflow
`nelyqor-etude-evenementielle` et dans `reports/etude_evenementielle.json`. Les intervalles de confiance à 95 % sont tous
**entièrement négatifs**. Le glissement modélisé, environ 1 % par aller-retour, s'ajoute aux 0,5 % de frais : coût moyen de
1,48 % par opération, identique pour toutes les unités.

**Causes du déficit (mesurées).**
1. **Le signal lui-même est perdant avant frais** : le rendement brut moyen est négatif dans les 12 configurations (−0,3 % à
   −3,5 %). Après une hausse soudaine, une nouvelle cotation tend à **reculer** plutôt qu'à continuer. Le problème vient de
   l'idée « acheter la poursuite d'un pic », pas de l'unité de temps.
2. **Entrées tardives** : à l'ouverture qui suit la bougie du signal, le prix est déjà +1,9 % (1 min) à +7,5 % (10 min) au-dessus
   de son ouverture. Plus l'unité est longue, plus l'entrée est tardive.
3. **Retournements brutaux** : 11 % à 67 % des sorties se font sous le stop, à cause de gaps. Les stops fondés sur la
   volatilité (atr) les réduisent nettement sans rendre la stratégie positive.
4. **Frais et glissement** : environ 1,5 % par opération, ce qui exige un mouvement net bien supérieur à ce que le signal
   délivre.
5. **Sorties prématurées** : 36 % à 62 % des opérations voient le prix monter encore d'au moins 5 % dans l'heure suivant la
   sortie. Mais élargir les stops augmente les pertes (variante atr : pertes moyennes plus élevées).
6. **Confirmation multi-temporelle** : elle réduit le nombre d'opérations et la perte maximale cumulée, mais pas l'espérance
   (3 min : −1,78 % sur l'étude puis −2,81 % sur les données inédites, donc **instable**).

**Conclusion.**
- Aucune configuration n'est rentable. La règle fixée à l'avance a retenu « 1 min / base » (meilleure borne basse sur
  l'étude), **non validée** sur les données inédites.
- Le meilleur compromis rapidité / risque reste **1 min atr+mtf** (le moins perdant et le plus stable entre étude et
  inédites), mais il est **perdant** (environ −1,8 % par opération).
- Les bougies de 3, 5 et 10 min **n'améliorent pas** la rentabilité : elles retardent l'entrée et rendent les résultats moins
  stables.
- La stratégie **reste en observation**. Aucun passage en simulation active, aucun réel.
- Prochaine piste à étudier, uniquement au laboratoire et à valider : l'historique suggère un retour en arrière après les
  pics. Une hypothèse inverse (ne pas acheter les pics, ou n'entrer qu'après un repli confirmé) serait une **nouvelle**
  stratégie, à évaluer selon le même protocole.
- Limite : seule la version « bougies » des règles est testable sur l'historique public (pas de carnet ni de côté des
  transactions). Les filtres à la seconde ne peuvent être jugés qu'en observation prospective.

## 11. Correction complémentaire : anticiper les points d'entrée (trois méthodes à la seconde)

**Ajout** : `backend/strategies/anticipation.py`. Le module détecte, chaque seconde et sans attendre la clôture d'une
bougie, l'accumulation d'acheteurs (pression acheteuse sur 30 s), la cadence inhabituelle des transactions, le volume de la
minute par rapport à la normale, l'élan naissant (10 s / 60 s / 5 min), le franchissement de la résistance des 30 dernières
minutes, et le premier repli après une impulsion. Il compare trois méthodes indépendantes, fixées à l'avance :

- **avant l'accélération** ;
- **accélération confirmée** ;
- **repli puis reprise**.

Les règles de sortie sont communes aux trois :
- stop selon la volatilité réelle (2,5 σ, entre 1,5 % et 8 %) ;
- stop suiveur 3 σ ;
- vente de la moitié à +4 % ;
- durée maximale 2 h.

La taille dépend du risque : 0,5 % du capital risqué par opération, plafond 5 %, multipliée par la confiance statistique.
Cette confiance est **nulle tant qu'aucune méthode n'est validée**.

Le moteur applique les trois méthodes aux marchés sous surveillance renforcée, **en observation seulement** :
- exécutions virtuelles à la première transaction réelle survenue au moins 2 s après la décision ;
- journal `opportunites` (origine `anticipation/<méthode>`), affiché dans le Radar ;
- aucun ordre, aucun portefeuille, aucune stratégie active modifiée.

**Étude** (`scripts/etude_anticipation.py`, workflow `nelyqor-etude-anticipation`, 30/11/2026) :
- données : **transactions publiques réelles** de Bitvavo agrégées à la seconde (prix, quantité, côté acheteur ou
  vendeur) ;
- échantillon : 115 nouvelles cotations, 5 105 heures couvertes sans interruption depuis l'ouverture ;
- répartition : étude sur les 60 % des cotations les plus anciennes, vérification sur les 40 % les plus récentes ;
- coûts : frais 0,25 % et glissement 0,5 % par ordre ;
- aucune anticipation : test automatique qui modifie le futur et vérifie que les décisions passées ne changent pas.

| Méthode | Opérations | Net moyen / opération | IC 95 % | Facteur de profit | Gagnantes | Brut avant coûts | Avance dans le mouvement* | Achats au sommet | Potentiel max. 60 min | Faux signaux | Sorties prématurées |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Avant l'accélération | 473 → 348 | −1,78 % → −1,42 % | entièrement < 0 | 0,12 → 0,23 | 13 % → 20 % | −0,29 % → +0,07 % | 0,59 → 0,53 | 24 % → 17 % | +1,9 % → +3,3 % | 23 % → 22 % | 15 % → 28 % |
| Accélération confirmée | 332 → 339 | −1,64 % → −1,65 % | entièrement < 0 | 0,18 → 0,18 | 18 % → 19 % | −0,15 % → −0,16 % | 0,60 → 0,57 | 14 % → 12 % | +3,8 % → +4,2 % | 33 % → 39 % | 26 % → 37 % |
| Repli puis reprise | 208 → 240 | −1,82 % → −1,86 % | entièrement < 0 | 0,30 → 0,31 | 34 % → 30 % | −0,34 % → −0,38 % | 0,59 → 0,61 | 5 % → 6 % | +7,0 % → +7,1 % | 29 % → 33 % | 59 % → 51 % |

\* 0 = entrée au plus bas des 30 minutes précédentes, 1 = entrée au plus haut de l'heure suivante.

Les cases donnent « étude → inédites ». Le coût moyen (frais + glissement) est de 1,48 % par opération pour les trois
méthodes. Avec la taille selon le risque (5 % du capital par opération au plus), le résultat cumulé est négatif pour les
trois.

**Constats.**
1. **Les entrées sont plus précoces qu'avec les bougies** (achats au sommet ramenés à 5–24 %), mais elles se situent encore
   au milieu du mouvement (avance ≈ 0,55–0,6). Le signal brut ne vaut presque rien : de −0,4 % à +0,07 % avant frais.
2. **Les coûts dominent** : environ 1,5 % par aller-retour. Aucune méthode ne dégage un mouvement net suffisant.
   « Avant l'accélération » a un brut proche de zéro, mais son potentiel moyen (+2 à +3 %) est trop faible pour couvrir
   les coûts.
3. **Repli puis reprise** est la méthode la plus « sûre » sur le point d'entrée (5–6 % d'achats au sommet, potentiel
   +7 %, facteur de profit le plus élevé 0,30–0,31, le plus stable), mais elle reste perdante.
4. **Retournements brutaux élevés** (44–71 % des sorties sous le stop) : les transactions des nouvelles cotations sont
   espacées et les prix sautent les stops serrés.
5. Le carnet d'ordres historique n'est pas publié par Bitvavo : le **déséquilibre du carnet** n'a pas pu être testé sur
   l'historique. C'est la seule information encore inexploitée, d'où l'**observation prospective** mise en place.

**Conclusion.**
- **Aucune méthode n'est rentable ni validée** (choix sur l'étude : « accélération confirmée », non validée sur les
  données inédites).
- Meilleur compromis entre risque et qualité d'entrée : **repli puis reprise**, mais **perdant**.
- Les trois méthodes restent en **observation**, avec une taille réelle nulle. La stratégie événementielle reste en
  observation et le trading réel reste désactivé.
- Une validation exigera, en observation prospective, au moins 30 opérations par méthode avec une borne basse de l'IC à
  95 % > 0 après frais et glissement réels.

## 12. Sorties dynamiques, vente préventive et réinvestissement (corrections complémentaires)

**Modifications.**
- `backend/execution/sortie_dynamique.py` réévalue **chaque seconde toutes les positions ouvertes**, quelle que soit leur
  stratégie.
- **Indicateurs de retournement** (score de 0 à 7) :
  - vendeurs dominants ;
  - baisse marquée sur 60 s ;
  - accélération baissière sur 10 s et 60 s ;
  - tendance 5 min négative ;
  - carnet déséquilibré à la vente ;
  - prix sous le support ;
  - bougies 3 et 5 min baissières.
- **Décisions possibles** : conserver, patienter (repli isolé : **jamais de vente sur une simple baisse**), remonter le stop,
  réduire de moitié, vendre.
  - Vente seulement si le retournement est **confirmé** : 4 signaux ou plus pendant au moins 3 s, et prix au moins 1 σ
    sous le plus haut.
  - Réduction de moitié seulement si les deux moitiés respectent le **minimum de Bitvavo**, sans jamais racheter pour
    l'atteindre.
  - Stop **jamais abaissé**, et resserré seulement pour protéger un gain déjà acquis.
  - Une seule recommandation de vente par position : **verrou anti-doublon**.
- **Réinvestissement** (`Rachat`) : après une vente, le marché passe sous surveillance renforcée (WebSocket conservé). Le
  rachat exige toutes ces conditions :
  - stabilisation : aucun nouveau plus bas depuis 2 min ;
  - reprise d'au moins +1 % depuis le creux ;
  - retour des acheteurs (pression acheteuse d'au moins 55 %) ;
  - élan positif sur 10 s et 60 s ;
  - carnet non vendeur ;
  - prix de rachat **inférieur au prix de vente d'au moins l'aller-retour de frais et de glissement (1,5 %)**.

  Au plus 2 cycles vente-rachat par position.
- **Exposition globale** : positions en retournement, et part des marchés analysés en baisse avec vendeurs dominants
  (corrélation, tendance générale). Le module produit une **recommandation** (réduire, maintenir ou exposition possible) ;
  les limites financières existantes sont inchangées.
- **Apprentissage** : une fiche par vente, enregistrée dans la table `opportunites` (origine `apprentissage_vente`), avec :
  - prix et raisons de la vente ;
  - évolution du cours après 5 min, 30 min, 1 h, 4 h et 24 h ;
  - pertes évitées et bénéfices manqués ;
  - faux signal ;
  - rachat éventuel et gain en quantité du cycle, ou avantage face à la conservation.
- **Mode : OBSERVATION seulement.** Aucune vente ni aucun rachat n'est exécuté et aucune protection réelle n'est modifiée.
  Les décisions sont journalisées : chaque vente ou réduction, les autres changements au plus une fois par minute. Elles
  sont comparées au résultat réel des règles actuelles et affichées dans le Radar.

**Étude** (`scripts/etude_sorties_dynamiques.py`, 30/11/2026) :
- transactions publiques réelles de Bitvavo à la seconde, nouvelles cotations ;
- **mêmes entrées** pour les trois configurations : trois méthodes d'anticipation, plus des entrées **aléatoires** pour
  juger les sorties indépendamment de la qualité des entrées ;
- étude sur 60 % des cotations, vérification sur les 40 % inédites ;
- exécution à la première transaction au moins 2 s après la décision, frais et glissement inclus ;
- critère « carnet » non testable sur l'historique.

Toutes entrées confondues, « étude → inédites » :

| Configuration | Opérations | Net moyen / opération | Écart avec l'actuel (IC 95 %) | Facteur de profit | Perte max. cumulée | Bénéfices préservés (gain max ≥ 2 %) | Frais supplémentaires | Rachats (perdants) |
|---|---|---|---|---|---|---|---|---|
| Sorties actuelles | 2 021 → 1 694 | −1,74 % → −1,63 % | — | 0,18 → 0,25 | −35,2 → −27,5 | +0,61 % → +0,82 % | — | — |
| **Sorties dynamiques** | idem | **−1,65 % → −1,47 %** | **+0,09 pt [+0,03 ; +0,15] → +0,15 pt [+0,03 ; +0,28]** | 0,15 → 0,25 | **−33,4 → −25,0** | +0,17 % → +0,56 % | −0,01 pt (moins d'ordres) | — |
| Dynamiques + rachat | idem | −2,03 % → −1,81 % | −0,29 pt [−0,39 ; −0,19] → −0,18 pt [−0,32 ; −0,04] | 0,14 → 0,22 | −41,1 → −30,7 | +0,03 % → +0,32 % | +0,12 à +0,13 pt | 519 → 457 (88 % → 85 % perdants) |

Après une vente dynamique (31 à 33 % des positions) :
- le cours continue en moyenne de baisser : −0,3 % après 1 h, −0,8 % après 4 h, −2 % à −5 % après 24 h ;
- pertes évitées dans l'heure : 1,7 % à 2,1 % en moyenne ;
- bénéfices manqués dans l'heure : 1,4 % à 1,8 % en moyenne ;
- faux signaux de retournement : 20 % à 24 % des ventes.

**Conclusions.**
1. Les **sorties dynamiques améliorent légèrement mais significativement** le résultat : environ +0,1 à +0,15 point par
   opération, avec un IC à 95 % positif sur l'étude **et** sur les données inédites. Elles réduisent aussi la perte
   maximale cumulée (−5 à −9 %) et ne coûtent pas de frais supplémentaires. En contrepartie, elles **coupent une partie
   des gagnants** (bénéfices préservés plus faibles, moins d'opérations gagnantes).
2. Elles **ne rendent pas les stratégies rentables** : le résultat net reste négatif, car le défaut vient des entrées et des
   coûts, pas des sorties.
3. Le **réinvestissement est défavorable** : 85 à 88 % des rachats perdent, il ajoute des frais et aggrave la perte
   maximale. Il reste **désactivé**, en observation seulement.
4. Prochaine étape, sous réserve de l'autorisation du propriétaire : confirmer en observation prospective sur les positions
   réelles du portefeuille fictif, avec le carnet en direct (critère non testé historiquement). Aucune activation
   automatique.

**Limites restantes.**
- Le carnet d'ordres historique est indisponible.
- L'étude porte sur de nouvelles cotations, très volatiles, et pas sur les stratégies historiques du moteur, qui opèrent
  sur des bougies de 4 h.
- La sortie réelle utilisée dans la comparaison en direct est approchée par le dernier bid connu.
- Un seul cycle de rachat est suivi en direct (deux dans l'étude).
- Les fiches à 24 h exigent que le marché reste suivi par le WebSocket : sinon l'horizon est noté « non disponible ».

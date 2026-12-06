# Patch 17 — Stabilité et optimisation : rapport

**Base** : version officielle 2026.12.0, commit `a0c5a14` (`main`). Aucun commit plus récent sur `main` au démarrage.
**Branche** : `claude/patch-17-stabilite`. **Rien n'est fusionné ni déployé.**

Garde-fous respectés :
- trading réel désactivé ; aucun ordre réel ;
- stratégies, seuils financiers, minimums et protections inchangés ;
- aucune donnée supprimée ; fichiers figés non modifiés.

## 0. Complément urgent P0 — application bloquée (constats du 6 décembre 2026)

Symptômes signalés : Accueil et Marchés bloqués sur les animations de chargement, graphique BTC-EUR indisponible même
en 4 h, historique non téléchargé, demandes prioritaires sans effet, « données de marché périmées » malgré un moteur
actif.

### 0.1 Méthode : reproduire avant de corriger

`scripts/banc_vps.py` monte une pile proche du VPS, sans aucun accès à Bitvavo :
- le moteur principal tourne **en temps réel** : 120 marchés synthétiques, 120 ms de latence par requête, 30 jours
  d'historique (un instantané par minute), dans un processus à part sur 2 cœurs ;
- la **vraie API** tourne avec uvicorn sur 1 cœur et lit la même base d'affichage ;
- le magasin des graphiques est rempli : BTC-EUR depuis 2019.

Chaque route des onglets est mesurée seule, puis avec 4 utilisateurs simultanés pendant 60 s.
`scripts/scenarios_pwa_vps.cjs` rejoue les gestes réels sur iPhone 13 émulé, sur cette pile.
`scripts/mesure_graphiques.py` mesure le service des graphiques. Toutes les mesures « avant » portent sur
`a0c5a14` (2026.12.0) ; les mesures « après » sont prises sur le même banc.

### 0.2 Causes réelles

| # | Cause | Preuve | Correction |
|---|---|---|---|
| P0-1 | **Courbe du capital quadratique** : la jointure sur la sous-requête agrégée (sans index) compare chaque instantané à chaque intervalle. `/api/portefeuilles` en dépend, et l'Accueil l'attend. | Avec 30 jours d'instantanés : 13 s sur 24 h, plus de 80 s sur 7 j, plus de 200 s sur « max ». La rétention est de 730 jours, donc la lenteur augmente chaque jour. | Requête `IN (SELECT MAX(ts) …)` : **4 ms**. Les points sont strictement identiques à l'ancienne requête (vérifié sur le banc et par test contre une référence indépendante). |
| P0-2 | **La lecture lente de l'API bloquait le moteur.** La base d'affichage est en journal DELETE, partagée en lecture seule. Pendant la requête de P0-1, l'API tenait le verrou ; le moteur attendait **10 s à chaque publication**, puis échouait (« database is locked »). L'affichage restait alors figé sur un ancien battement de cœur. **C'est la cause de « Données de marché périmées » alors que le moteur tourne.** | 46 à 47 publications refusées en quelques minutes. Cycles du moteur : 24 sur 33 au-dessus de 5 s (jusqu'à 36 s), contre 0,13 s normalement. | Le moteur attend au plus **250 ms**, puis republie au cycle suivant. Une lecture de l'API de plus de **3 s est interrompue** et renvoie une erreur 503 explicite (« nouvel essai automatique »), au lieu de garder la base occupée. |
| P0-3 | **Toutes les requêtes de l'API passent par une connexion SQLite verrouillée.** Une requête lente fait donc patienter toutes les autres, onglets compris. | En charge, **toutes** les routes dépassent 30 s, avec 32 échecs en 60 s. Le Statut attend 20 s derrière les Portefeuilles. | Corrigé par P0-1 et P0-2 : plus aucune lecture longue, et un plafond de 3 s. |
| P0-4 | **Demandes prioritaires des graphiques lues seulement au début d'un cycle**, qui peut durer jusqu'à 15 min (budget de 3 × 300 s). Elles sont aussi traitées après les quatre unités complètes du marché en cours. | Une demande déposée pendant un cycle n'est **toujours pas servie après 180 s**. | Les demandes sont vérifiées **avant chaque requête**. Une passe rapide (1 requête par unité, soit les 1440 dernières bougies) rend le graphique affichable, puis l'historique complet suit. Le téléchargement interrompu reprend au cycle suivant. Demande servie en **1,0 s**. |
| P0-5 | **Quota de Bitvavo partagé par l'adresse IP** (1000 unités par minute). Les services graphiques, essai et laboratoire peuvent l'épuiser au détriment du moteur, dont les requêtes publiques ne sont pas signées. | Le service graphiques consomme à lui seul environ 27 % du quota, avec une latence de 80 ms. | Les services secondaires s'arrêtent dès qu'il reste moins de 400 unités (graphiques, laboratoire) ou de 300 (essai). Le moteur garde sa réserve de 100. La stratégie et le rythme d'analyse ne changent pas. |
| P0-6 | **Application** : aucun délai maximal sur les requêtes ; un Accueil « tout ou rien » (une seule route lente bloque toute la page) ; un graphique indisponible exigeait d'appuyer sur « Réessayer » ; aucune relance automatique après une erreur. | Avant : affichage initial de 13,8 s ; Réglages en chargement infini (plus de 20 s) ; graphique non affiché en 20 s. | Délai maximal de 15 s par requête (20 s pour un graphique), avec un message clair. Nouvel essai automatique après 2, 3, 5 puis 8 s, et immédiatement au retour du réseau. Les Portefeuilles ne retardent plus l'Accueil de plus de 3 s. Le graphique est relu toutes les 2 s pendant le téléchargement prioritaire, avec un message explicite au-delà de 3 min. Un graphique déjà consulté s'affiche depuis la mémoire. |
| P0-7 | **Flux en direct** : une connexion WebSocket « ouverte » mais muette après une coupure (fréquent sur iPhone) n'était jamais refermée. **Service Worker** : un réseau muet laissait un écran blanc. | Analyse du code. | Le flux est refermé et rouvert après 35 s sans message (le serveur envoie un signe de vie toutes les 15 s), et rouvert dès le retour du réseau. Le Service Worker affiche la copie en cache après 6 s sans réponse. |

**Vérifiés et écartés comme cause :**
- **Service Worker et versions** : réseau d'abord, aucune donnée `/api/` en cache. Le numéro de version des fichiers
  passe à `20261206-18`, pour que l'iPhone recharge le nouveau code.
- **Migrations** : aucune migration n'est ajoutée par ce patch.
- **Écriture des fichiers de prix en direct** (`direct.json`) : 34 ms de CPU par seconde pour 380 marchés, ce qui est
  négligeable.

### 0.3 Mesures avant et après (même banc, mêmes données)

| Mesure | 2026.12.0 | Patch 17 | Objectif |
|---|---|---|---|
| `/api/portefeuilles` (Accueil), seul | aucune réponse en 30 s (80 s mesurées) | **16 ms** | — |
| `/api/status`, seul | 20 s (bloqué derrière la précédente) | **3 ms** | — |
| Toutes les routes, 4 clients pendant 60 s | toutes au-delà de 30 s, 32 échecs | p95 ≤ **103 ms**, 0 échec | — |
| Publications de l'affichage refusées | 46 | **0** | — |
| Cycles du moteur de plus de 5 s | 24 sur 33 (jusqu'à 36 s) | 12 sur 201 (cycles de décision, au plus 8,7 s ; médiane 0,16 s) | — |
| Affichage initial (connexion → Accueil) | 13,8 s | **0,6 s** | < 2 s |
| Navigation entre onglets | Réglages : chargement infini (plus de 20 s) | **38 à 129 ms** | < 300 ms |
| Graphique déjà téléchargé, première ouverture | non affiché en 20 s | **0,1 à 0,45 s** | — |
| Graphique déjà en mémoire | — | **58 ms** (profil navigateur : 57 ms) | < 1 s |
| Graphique jamais téléchargé | « Réessayer dans une minute », manuel | **affiché tout seul 6,7 s après l'ouverture**, dont 4 s de téléchargement simulé | — |
| Demande prioritaire pendant un cycle | non servie après 180 s | **1,0 s** | — |
| Accueil avec `/api/portefeuilles` bloquée | page bloquée | **0,1 s** (courbe signalée indisponible) | — |
| Coupure réseau de 15 s | — | message explicite, **reprise immédiate** au retour | reconnexion automatique |
| Redémarrage de l'API (10 s d'arrêt) | — | **reprise 10,1 s après**, sans aucun clic | reconnexion automatique |
| Erreurs JavaScript, chargements infinis | — | **0, 0** | aucun |

**Actualisation des cours à la seconde** : la chaîne du flux en direct (Bitvavo → service graphiques → API →
application) est inchangée. Le service écrit au plus une fois par seconde, et l'API relit toutes les 0,25 s. Elle n'a
pas pu être mesurée contre le vrai Bitvavo, inaccessible dans l'environnement de développement.

### 0.4 Tests

`tests/test_patch17_p0.py` contient 13 tests. Ils vérifient :
- que la courbe est identique à une référence indépendante et prend moins de 2 s avec 30 jours d'historique ;
- que le moteur n'attend jamais plus de 1,5 s quand un lecteur tient la base ;
- qu'une lecture trop longue est interrompue ;
- que l'API renvoie une erreur 503 explicite ;
- qu'une demande prioritaire est servie en moins de 5 s pendant un cycle ;
- que les services secondaires cèdent le quota au moteur ;
- les garde-fous de l'application : délai maximal, nouvel essai, Accueil, graphique, flux en direct, Service Worker.

## 1. Défauts trouvés, causes réelles, corrections

### 1.1 « Données de marché périmées » alors que le moteur est actif

Le moteur publie un battement de cœur avec `data_ok`. L'API en déduisait `moteur_perime`, et l'application affichait « DONNÉES DE MARCHÉ PÉRIMÉES (moteur actif) ». Quatre causes distinctes ont été trouvées.

| # | Cause réelle | Effet visible | Correction | Fichiers |
|---|---|---|---|---|
| D1 | Les carnets (prix) n'étaient relus que dans la partie rapide du cycle. Pendant la relecture des bougies du cycle de décision (une requête REST par marché, jusqu'à 70 marchés, plus l'historique long au premier démarrage), aucun prix n'était relu. La vigie publiait `data_ok=false` après 15 s. | Bandeau « périmées » pendant chaque long cycle, alors que Bitvavo répondait | Carnets relus au plus toutes les 5 s pendant ce travail (mêmes effets qu'un cycle rapide, stops papier compris). L'heure de fraîcheur est celle de la **réception**, plus celle du début du cycle. | `backend/runner.py` (`_prix_pendant_long_travail`, `refresh_tickers`, `refresh_candles`) |
| D2 | Un seul marché en échec à la lecture des bougies (marché suspendu ou retiré, 404, 429 après tentatives) faisait échouer **tout** le cycle de décision. Le cycle était réessayé toutes les 5 s, et le Guardian se mettait en pause après 5 échecs. | Faux « périmées » persistant, robot en pause sans raison de marché | Le marché en échec est ignoré pour ce cycle ; ses bougies restent en retard, donc `decide` le refuse (« bougies horaires en retard »). Si **tous** les marchés échouent, l'erreur remonte comme avant (vraie panne). Compteur `erreurs_bougies`. | `backend/runner.py` |
| D3 | `idle_tick` publiait `data_ok=false` après **toute** erreur de boucle, même une erreur de calcul avec des prix reçus à l'instant. | Une erreur interne était affichée comme une panne de données | La fraîcheur réelle est publiée. L'erreur est publiée **à part** (`derniere_erreur` : type et heure seulement, jamais le message qui pourrait contenir un secret). | `backend/runner.py` (`step`, `idle_tick`, `donnees_fraiches`) |
| D4 | Seuils incohérents : 15 s côté moteur, 120 s côté API. Aucune distinction entre moteur vivant, flux connecté et données fraîches. | Messages contradictoires | `/api/status` expose trois états distincts : `moteur_vivant` ; `flux_temps_reel` (WebSocket connecté, vivant, âge du dernier message, reconnexions) ; `etat_donnees` (`fraiches`, `perimees`, `carnets_en_echec`, `flux_fige`, `moteur_silencieux`) avec `donnees_age_s`. L'âge est recalculé à l'heure de la requête : rien n'est présenté comme frais sans preuve. Le bandeau et la carte « État du robot » donnent la cause exacte. | `backend/api/app.py`, `frontend/app.js`, `frontend/vue.js` |

Les vraies pannes restent signalées immédiatement : coupure réseau, Bitvavo en erreur, flux figé, moteur silencieux. Les tests de `deploy_check.sh` et `incident_check.sh` qui exigent `data_ok=false` dans ces cas restent valables.

### 1.2 Fluidité de l'application (iPhone)

| # | Cause réelle | Effet | Correction | Fichiers |
|---|---|---|---|---|
| F1 | Chaque graphique de portefeuille recevait un identifiant **nouveau** à chaque rendu (`pf1`, `pf2`…). Le HTML n'était donc jamais « inchangé ». | Accueil reconstruit en entier toutes les 30 s : saccades, graphiques redessinés, dépliants refermés | Identifiant stable (empreinte du contenu) | `frontend/app.js` |
| F2 | La table des géométries (`GEO`) n'était jamais vidée. | Fuite mémoire continue, application ouverte | Purge après chaque rendu | `frontend/app.js` |
| F3 | Le rafraîchissement de fond affichait d'abord le cache avec « Données d'il y a 30 s — actualisation… », puis reconstruisait une **deuxième** fois. | 2 reconstructions et un bandeau clignotant toutes les 30 s | Le fond relit les données **puis** met à jour en place : seules les cartes modifiées sont remplacées | `frontend/app.js` (`remplacerModifie`) |
| F4 | Les minuteries tournaient application cachée (iPhone verrouillé, autre application). | Requêtes, batterie et données consommées pour rien | Rien en arrière-plan ; relecture immédiate au retour après plus de 20 s | `frontend/app.js` |
| F5 | La liste des marchés plafonnait à 8 décimales. | Un jeton à 0,0000006 € s'affichait « 0,00000060 € » (2 chiffres) | Même règle que les fiches : au moins 4 chiffres significatifs | `frontend/app.js` |

### 1.3 Bouton STOP

| # | Cause réelle | Effet | Correction |
|---|---|---|---|
| S1 | Le bouton flottant STOP n'était relié qu'après un **premier rendu réussi** de la page. | Si la première page échouait (serveur en redémarrage, erreur API), STOP ne faisait rien | Relié dès le démarrage, la commande est une fonction de module |

La confirmation unique, la priorité de l'arrêt d'urgence et l'attente de la confirmation du moteur sont inchangées. L'arrêt d'urgence SSH par fichier reste disponible.

### 1.4 Version affichée et version réellement en service

| # | Cause réelle | Correction |
|---|---|---|
| V1 | L'image Docker ignorait son commit : la version affichée venait du dépôt, qui peut être en avance sur l'image (construction échouée, retour arrière). | `Dockerfile` : `ARG/ENV NELYQOR_COMMIT` ; `scripts/mise_a_jour.sh` passe le commit exact à la construction. `/api/health` et le diagnostic affichent le commit **de l'image**, et signalent un écart avec le dépôt. |

### 1.5 Phrase secrète de confirmation

Voir `docs/PHRASE_CONFIRMATION.md` et `scripts/reinitialiser_phrase.sh` (section 4).

## 2. Ajouts

- **Diagnostic intégré** (Réglages › Serveur › « Diagnostic technique… », endpoint `/api/diagnostic`) :
  - version et commit en service, et cohérence avec le dépôt ;
  - moteur principal : vivant, dernier cycle, dernière erreur, disque ;
  - données : fraîcheur, âge, seuil ; Bitvavo : REST, flux figé, WebSocket et reconnexions ;
  - moteur d'essai : isolé, à jour ou périmé ;
  - protections : non protégées, alertes `arret_protection` sur 24 h ;
  - ressources du serveur ; réel autorisé ou non ; dernières alertes.

  Liste blanche de champs : aucun mot de passe, aucune clé, aucune phrase, aucune adresse IP (test dédié).
- **Outils de mesure** :
  - `scripts/mesure_moteur.py` : cycle rapide, cycle de décision, blocage de la boucle, fraîcheur vue par la vigie, latence réseau simulée ;
  - `scripts/endurance_pwa.cjs` : reconstructions, requêtes au premier plan et en arrière-plan, tâches longues, mémoire ;
  - `scripts/audit_boutons_pwa.cjs` : chaque bouton de chaque onglet est pressé, effet et erreurs JS relevés.

## 3. Mesures avant / après

### 3.1 Moteur principal

120 marchés synthétiques, 250 ms de latence par requête REST, vraie vigie (toutes les secondes).

| Mesure | Avant | Après |
|---|---|---|
| Battements de la vigie « données périmées » pendant des cycles normaux | 2 / 31 | **0 / 31** |
| Cycle de décision | 13,1 s | 13,5 s (carnets relus pendant le cycle) |
| Blocage maximal de la boucle asyncio | 0,67 s | 0,62 s |
| Cycle rapide (médiane) | 0,26 s | 0,26 s |

250 marchés sans latence réseau (pire cas de calcul) : décision 2,2 à 7,1 s, mémoire 135 Mo. Sur le serveur réel, la boucle rend la main à chaque requête réseau : le blocage mesuré avec latence ne dépasse pas 0,67 s.

### 3.2 Application

iPhone 13 émulé, processeur ÷ 4, données de démonstration. Accueil ouvert 2 min, puis 1 min caché.

| Mesure | Avant | Après |
|---|---|---|
| Reconstructions complètes de la page | 8 | **0** |
| Requêtes / min au premier plan | 20 | **10** |
| Requêtes / min application cachée | 20 | **0** |
| Tâches longues (> 50 ms) | 4 | **0** |
| Mémoire JS | 3,7 → 3,6 Mo | 3,8 → 3,5 Mo |

Navigation entre onglets (`scripts/perf_pwa.cjs`, 4G simulée) : aucune régression. Réaction à la pression : 2 à 13 ms avant comme après. Contenu affiché : 11 à 106 ms ; les premières visites d'Actualités et de Réglages restent vers 500 ms, ce qui correspond à la latence réseau simulée (requêtes réelles).

Audit des boutons (`scripts/audit_boutons_pwa.cjs`, données de démonstration) :
- 133 boutons visibles sur les 6 onglets ; 75 pressés sur page fraîche (les autres sont dans des sections repliées ou des listes qui changent pendant l'audit) ;
- **aucune erreur JavaScript** ;
- seuls « sans effet » : les filtres déjà sélectionnés (Tous, Toutes, profil Équilibré), ce qui est normal.

Les deux premières versions du script signalaient des faux défauts, corrigés dans le script lui-même :
- un bouton déjà marqué était repressé ;
- les sections repliées étaient incluses.

## 4. Procédure de réinitialisation de la phrase

Procédure complète dans `docs/PHRASE_CONFIRMATION.md`. En bref, depuis votre ordinateur :

```bash
ssh <utilisateur>@<serveur>
cd /opt/nelyqor/nelyqor-trading
sudo scripts/reinitialiser_phrase.sh --verifier   # aucun changement
sudo scripts/reinitialiser_phrase.sh              # saisie masquée, deux fois
```

Puis, sur l'iPhone :
1. Réglages › Sécurité et Face ID › « Vérifier ma phrase de signature… » ;
2. réinscrire Face ID (« Configurer Face ID… »).

Pour revenir à l'ancienne phrase : `sudo scripts/reinitialiser_phrase.sh --annuler`.

Ce que garantit le script :
- la phrase actuelle n'est jamais affichée : le serveur ne la connaît pas ;
- la nouvelle phrase n'est écrite nulle part en clair, ni sur disque, ni dans un journal, ni dans GitHub ;
- l'obligation de confirmation reste entière ;
- Face ID reste refusé pour le réel et la liquidation.

Le test `tests/test_patch17_phrase.py` exécute le vrai script et la vraie saisie.

## 5. Tests

Voir le rapport de livraison (résultats exacts, CI, commit final). Nouveaux tests :

| Fichier | Couverture |
|---|---|
| `tests/test_patch17_fraicheur.py` | D1–D4 ; 4 tests échouent sur l'ancien moteur et passent sur le nouveau |
| `tests/test_patch17_diagnostic.py` | Diagnostic sans secret ; incohérence de version ; session obligatoire ; commit de l'image |
| `tests/test_patch17_phrase.py` | Réinitialisation, annulation, refus sans modification, aucune phrase écrite, root obligatoire |
| `tests/test_patch17_front.py` | Prix très bas, STOP, arrière-plan, identifiants stables, mise à jour en place |

## 6. Points non résolus et limites

- Les mesures du moteur sont faites sur un univers **synthétique**, faute d'accès à Bitvavo dans l'environnement de développement. La latence réelle du serveur n'est connue qu'après installation ; le diagnostic l'affichera.
- Le calcul de la décision reste synchrone : 2 à 7 s de calcul pur pour 250 marchés sans réseau. Le moteur suit environ 70 marchés : l'impact mesuré avec latence réseau est inférieur à 0,7 s.
- La fraîcheur publiée est celle des carnets REST de **tous** les marchés. Le WebSocket ne couvre qu'une partie des marchés (positions et plus échangés) ; il est affiché à part et ne rend jamais « fraîches » des données REST anciennes.
- Après une réinitialisation de la phrase, les clés Face ID doivent être réinscrites. C'est voulu : leur inscription était signée par l'ancienne phrase.
- L'audit automatique des boutons utilise les données de démonstration. Les boutons dont l'effet dépend du serveur réel (mise à jour, Face ID, sauvegardes) sont couverts par leurs tests dédiés, pas par ce parcours.
- **Graphiques** : la précision des prix très bas est corrigée, et le zoom et la période sont conservés pendant les rafraîchissements, car le graphique n'est plus reconstruit. En revanche, les bougies en double, les trous et les lignes droites n'ont **pas** fait l'objet d'un audit approfondi côté serveur : aucun comblement artificiel n'a été ajouté, et un trou réel de données reste visible. À vérifier sur données réelles après installation.
- **Portefeuille et moteurs** : la cohérence capital, positions, P&L et frais n'a pas été réauditée en profondeur dans ce patch ; les tests existants de comptabilité passent. L'isolation du moteur d'essai, les protections et le journal `arret_protection` sont exposés par le diagnostic. Aucune stratégie ni règle financière n'a été modifiée, et le capital et l'historique n'ont pas été touchés.

# Patch 17 — Stabilité et optimisation : rapport

**Base** : version officielle 2026.12.0, commit `a0c5a14` (`main`). Aucun commit plus récent sur `main` au démarrage.
**Branche** : `claude/patch-17-stabilite`. **Rien n'est fusionné ni déployé.**

Garde-fous respectés :
- trading réel désactivé ; aucun ordre réel ;
- stratégies, seuils financiers, minimums et protections inchangés ;
- aucune donnée supprimée ; fichiers figés non modifiés.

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

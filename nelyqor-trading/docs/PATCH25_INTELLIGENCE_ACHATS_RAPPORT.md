# PATCH 25 — Intelligence des achats et gestion automatique du risque

Branche : `claude/patch25-risque-auto`. Rien n'est fusionné ni déployé. Le trading réel reste désactivé.
Le portefeuille de 500 € n'est pas réinitialisé et l'apprentissage existant est conservé. La branche d'audit et
d'exports de Codex n'est pas intégrée.

## 1. Résumé

| Constat | Cause établie | Correction |
|---|---|---|
| Aucun achat depuis le nouveau départ | La garde (≥ 20 cycles PAR marché ET t ≥ seuil corrigé ≈ 3,9) n'est presque jamais franchie ; **sur 2 ans de données réelles, les signaux des six stratégies perdent en moyenne −0,78 % net par position (−0,73 % sur la période inédite), même avant frais pour 5 sur 6** : la garde refuse à juste titre | Garde principale **inchangée** ; mode expérimental borné construit et testé, **non activable** car perdant sur données inédites |
| « historique insuffisant (< 20 cycles) » | Les stratégies produisent peu de cycles par marché (quelques-uns à quelques dizaines sur 125 jours) ; le départ n'a **pas** effacé les bougies | Mutualisation bayésienne prudente entre marchés (laboratoire + mode expérimental) |
| 26 hausses sans déclenchement | Les six stratégies décident sur des bougies d'une heure ; une hausse de quelques dizaines de minutes ne produit pas de signal horaire | Règles de détection précoce multi-horizons, **au laboratoire** (non branchées) |
| 7 « latences excessives » | Mauvaise attribution : l'attente derrière le cycle de 60 s était classée avant le vrai motif | Classement corrigé, anciennes entrées reclassées, latence mesurée par étape |
| Statistiques du journal mêlant avant/après départ | Le journal est conservé au départ (voulu) mais n'était pas daté par période | Bilans séparés « avant départ » / « depuis le départ » |
| Profils manuels | Demande du propriétaire | Remplacés par la gestion automatique du risque, migration sans perte |

## 2. Période exacte des statistiques du journal des opportunités manquées

Le journal (`opportunites_manquees_etat`) est **conservé** par le nouveau départ (Patch 24 : on ne supprime pas
l'apprentissage). Les 110 mouvements classés et leurs causes couvraient donc **toute la vie du journal**, avant et après
le départ du 7 décembre. Le journal garde les 300 dernières entrées classées ; les compteurs sont cumulés.

Correction : `resume(depart_ms)` publie désormais `periodes.avant_depart` et `periodes.depuis_depart`, en prenant la
date du départ dans `nouveau_depart.ts_ms`. Après installation, l'application affichera les deux bilans séparément.
Les chiffres exacts par période ne peuvent être lus que sur le serveur (la base de production n'est pas accessible
d'ici, et rien n'a été inventé).

## 3. Audit de la garde mathématique

Conditions cumulées avant tout achat (moteur principal, inchangées par ce patch) :

1. au moins 250 bougies horaires ;
2. un signal d'entrée de l'une des 6 stratégies sur la série glissante (rafraîchie toutes les 5 min) ;
3. au moins **20 cycles complets terminés** de CETTE stratégie sur CE marché (historique horaire de 3000 bougies, soit
   environ 125 jours) ;
4. une espérance nette positive après frais, écart et glissement ;
5. **t ≥ max(2, seuil de Bonferroni)**, avec 6 stratégies × 165 marchés = 990 hypothèses, soit un seuil ≈ 3,89
   (α = 10 %) ;
6. un dimensionnement J(f) > 0 (croissance logarithmique − λ·CVaR − γ·incertitude), un montant ≥ au minimum
   protégeable, une perte au stop ≤ budget ;
7. le comparateur acheter / acheter limite / attendre, avec la même exigence k ;
8. les invariants, le stop sous le prix vivant, les contrôles préalables et le Guardian.

**Constat chiffré** : le seuil t ≈ 3,9 sur 20 à 40 cycles exige une espérance nette de l'ordre de 0,6 à 0,9 écart-type
par position (t = μ/σ·√n). Les rendements de cycles des stratégies sur cryptomonnaies sont très dispersés : un tel
rapport n'apparaît pratiquement jamais. Les conditions 3 et 5 cumulées rendent les achats **excessivement rares par
construction**. Avec un seuil aussi élevé, la valeur k = 2 des anciens profils n'avait plus aucun effet.

**Le départ a-t-il effacé l'historique ?** Non. `depart.py` conserve les marchés et les bougies ; seuls le journal
comptable fictif et les positions repartent de 500 €. Le refus « < 20 cycles » vient du faible nombre de cycles
produits par marché, pas d'une perte de données.

**Choix retenu** : ne PAS abaisser le seuil du moteur principal (contrainte : aucun affaiblissement non justifié). Deux
voies sont étudiées et testées (§ 6) :

- **Garde bayésienne mutualisée** (`backend/portfolio/garde_bayes.py`, pur, laboratoire). Modèle normal hiérarchique :
  les espérances par marché d'une même stratégie suivent une loi commune N(μ0, τ²) estimée sur les AUTRES marchés
  (DerSimonian-Laird). Un plancher prudent τ² ≥ σ²/50 garantit que la loi commune ne vaut jamais plus de 50 cycles du
  marché. La borne basse a posteriori doit être > 0 avec z de Bonferroni sur les 6 stratégies seulement (≈ 2,13), avec
  au moins 100 cycles et 5 marchés dans la loi commune.
- **Mode expérimental** (§ 5), qui utilise la même mutualisation avec une probabilité a posteriori ≥ 80 %, pour de
  très petites positions marquées.

## 4. Les six stratégies et les 26 hausses sans déclenchement

Les stratégies (`base.py`, figé) lisent des bougies d'une heure : canaux de 48 h, moyennes 50/200, chute de 12 % pour
le rebond, etc. Depuis le patch 23, la série horaire est **glissante**, recalculée à chaque clôture de 5 min. Le signal
ne peut donc pas changer entre deux clôtures de 5 min : une réévaluation réactive plus fréquente ne crée aucun
nouveau signal. Une hausse rapide est souvent terminée avant qu'une condition horaire soit remplie, ou ne remplit
jamais ces conditions (« aucun signal »).

Étudiées au laboratoire (`backend/strategies/detection_precoce.py`, paramètres **pré-enregistrés**, aucune n'est
active) :

| Règle | Idées couvertes |
|---|---|
| `acceleration` | accélération progressive (15 min < 30 min < 1 h, normalisée par la volatilité), confirmation par le volume, cassure de la résistance des 4 h, au-dessus de la tendance longue, momentum relatif au BTC |
| `reprise_consolidation` | compression de volatilité puis sortie par le haut avec volume |
| `retournement_precoce` | sortie de survente du RSI 15 min, plus bas ascendant, pression acheteuse approchée par la position de la clôture |

Horizons 15 min, 30 min, 1 h et 4 h, construits à partir des seules bougies de 15 min clôturées. L'historique public
de Bitvavo ne fournit pas de sens des transactions sur deux ans : la « pression acheteuse » est approchée par la
position de la clôture, jamais inventée. Les horizons de 1, 5 et 10 min existent dans le moteur (21 horizons causaux,
patch 15) mais un historique de deux ans en 1 min n'est pas téléchargeable dans le budget de l'étude ; ils ne sont pas
testés ici.

Un test vérifie la causalité (valeur à t identique sur les données tronquées à t) et que ces règles ne sont pas
branchées au moteur.

## 5. Réactivité : les 7 « latences excessives »

`classer_cause` classait « latence » dès qu'un mouvement attendait plus de 1 s, **avant** de regarder le vrai résultat
(aucun signal, refus de la garde…). L'attente venait surtout du verrou de décision tenu par le cycle de 60 s, soit
1,4 à 2,2 s de `manage_positions` + `decide()`. Un mouvement arrivé pendant ce cycle attendait, puis était souvent
refusé pour une autre raison.

Corrections :

- le motif réel passe d'abord ; « latence » n'est retenu que si rien d'autre n'explique ;
- les entrées anciennes (version 1) sont reclassées au redémarrage et la cause d'origine est conservée
  (`cause_avant_patch25`) ;
- la latence est décomposée et publiée dans `reactivite.etapes_ms` (médiane, p95, p99) :
  - réception (échange → serveur),
  - file d'attente,
  - attente du cycle de décision,
  - indicateurs,
  - signal et décision,
  - contrôles préalables,
  - Guardian et exécution fictive.

Le moteur réactif fonctionne bien entre les cycles. Un test de bout en bout (mouvement de +2 % en 5 s) achète
pendant le mouvement et publie toutes les étapes.

**WebSocket au-delà de 30 marchés** : le nombre de marchés suivis est maintenant réglable par `NELYQOR_WS_MARCHES`,
borné à 100, avec un **défaut de 30 inchangé**. Chaque resynchronisation coûte un instantané REST (1 point de poids ;
limite publique 1000/min). Recommandation : essayer 60 marchés sur le serveur, après autorisation, en surveillant les
resynchronisations et la RAM. Aucun changement par défaut sans validation.

## 6. Mode expérimental (désactivé par défaut)

`backend/portfolio/experimental.py` :

- **Simulation seulement**, activé par une commande signée du propriétaire (`POST /api/control/experimental`, avec
  confirmation ; l'arrêt est libre). Audit journalisé. **L'activation est refusée (409) tant que le laboratoire n'a pas
  publié `experimental_valide`** : mesurée sur données réelles, la règle perd (§ 8.3).
- **Uniquement** pour un signal refusé par la seule garde statistique (< 20 cycles ou t sous le seuil). Une espérance
  négative sur 20 cycles ou plus, un filtre, une position existante (pas de renforcement), un stop invalide ou un
  refus du Guardian ne sont jamais contournés.
- Il faut une espérance a posteriori mutualisée positive avec une probabilité ≥ 80 %.
- **Petite position** : le minimum de Bitvavo ou le minimum protégeable par un stop, × 1 (probabilité 80 %) à × 2
  (95 % ou plus).
- Budget expérimental ≤ 10 % du capital fictif, ≤ 3 positions, perte au stop ≤ 1 % du capital.
- Même chemin d'ordre que tout achat : invariants propres, stop sous le prix vivant, baleines, contrôles, **Guardian**,
  stop posé.
- Toujours classé **après** les opportunités validées par la garde principale.
- Marquage distinct : méthode « mode expérimental (PATCH 25) », `details.experimental`, `position_meta.experimental`,
  et un journal dédié `experimental_journal_simulation`.
- Analyse après frais : `GET /api/experimental` rattache chaque position à son cycle d'achat-vente réel de la
  simulation. Il affiche « trop peu de positions pour conclure » tant que moins de 30 positions sont clôturées.
- Un seul portefeuille principal. Aucun achat n'est créé sans signal d'une stratégie active.

Coût mesuré (165 marchés synthétiques, `scripts/mesure_moteur.py`) :

| | sans mode expérimental | avec mode expérimental |
|---|---|---|
| cycle de décision | 1,34 à 1,89 s | 1,48 à 1,81 s |
| blocage max de la boucle | 0,12 s | 0,15 s |
| RAM (RSS) | 144 Mo | 144 Mo |

La mutualisation est mise à jour par lots de 5 marchés par cycle de décision ; elle est complète après environ 33 min.

## 7. Gestion automatique du risque (suppression des profils)

Les profils Prudent, Équilibré, Dynamique et Agressif ne sont plus sélectionnables. Pour CHAQUE opportunité,
`risque_auto.profil_pour` déduit la taille et la prise de risque de trois mesures :

- le score de risque (volatilité, liquidité, régime, anomalie, incertitude) ;
- la solidité statistique (t au-delà du seuil) ;
- le rendement attendu après frais.

L'enveloppe va de Prudent à Équilibré, jamais au-delà. Une opportunité plus risquée reçoit un plafond, une part de
Kelly et une perte maximale plus faibles. Un risque faible ne suffit pas : la taille n'est pleine que si l'espérance
nette atteint deux coûts aller-retour (sinon facteur de 0,25 à 1). L'exigence statistique n'est jamais abaissée. Le
mode réel garde ses paramètres d'origine.

- **Interface** : la carte « Gestion automatique du risque » remplace le sélecteur.
- **API** : `POST /api/control/profil` répond 410, et l'ancienne commande `set_profile` est refusée sans effet.
- **Migration** (`migrer_profil`, idempotente) : l'ancien choix est conservé, avec une ligne d'historique et d'audit.
  Aucune position, aucun stop et aucune protection n'est modifié.

## 8. Résultats des tests

### 8.1 Trois natures de tests, distinguées

| Nature | Contenu | Statut |
|---|---|---|
| Synthétique | 18 tests du patch 25 (propriétés de la gestion du risque, garde bayésienne, causalité de la détection précoce, journal, latence, mode expérimental, API) + suite complète | voir 8.5 |
| Historique et inédit | `scripts/etude_patch25.py` sur données **réelles** publiques de Bitvavo | voir 8.2 à 8.4 |
| Prospectif | aucun : rien n'est déployé ; le mode expérimental n'est pas activable (§ 8.4) | non réalisé |

GitHub Actions refuse de démarrer sur la branche depuis le 7 décembre à 19 h 24 (« startup_failure », aucune tâche
lancée, aucun message d'erreur exploitable). L'étude a donc été exécutée dans la session de développement, avec la
même commande que le workflow `nelyqor-etude-patch25.yml`, après ajout de `api.bitvavo.com` (API publique, sans clé)
au réseau de cet environnement de développement. Le serveur n'est pas concerné. Résultats bruts :
`reports/patch25/etude_patch25.json` et `.txt`.

Données : 30 marchés EUR liquides, bougies 1 h du 18/12/2024 au 07/12/2026 (environ 17 400 par marché). Bougies
15 min : les 30 marchés (environ 69 800 par marché, du 10/12/2024 au 07/12/2026). Période **historique** = 70 % premiers
(jusqu'au 05/05/2026), période **inédite** = 30 % suivants, jamais utilisés pour régler quoi que ce soit. Coûts : frais
taker, demi-écart et glissement à chaque ordre.

### 8.2 Constat central : il n'y a pas d'avantage à saisir dans les signaux actuels

Résultat net par position de TOUS les signaux des six stratégies, sans aucune garde (cycle complet réel : entrée,
stop, invalidation, durée maximale) :

| Stratégie | Historique : n | net moyen | brut (avant frais) | Inédit : n | net moyen | brut |
|---|---:|---:|---:|---:|---:|---:|
| Momentum | 5 416 | −0,74 % | −0,25 % | 2 131 | −0,70 % | −0,20 % |
| Breakout | 3 662 | −0,63 % | −0,14 % | 1 555 | −0,80 % | −0,30 % |
| Mean Reversion | 1 909 | −0,84 % | −0,34 % | 953 | −1,02 % | −0,52 % |
| Trend Following | 2 144 | −1,00 % | −0,50 % | 868 | −0,36 % | +0,14 % |
| Swing | 1 506 | −1,27 % | −0,77 % | 582 | −1,08 % | −0,59 % |
| **Rebound** | 451 | **+0,50 %** | +1,01 % | 125 | **+0,74 %** | +1,24 % |
| **Ensemble** | 15 088 | **−0,78 %** (t = −24) | −0,28 % | 6 214 | **−0,73 %** (t = −14) | |

Cinq stratégies sur six perdent en moyenne **même avant frais**. Acheter tous les signaux aurait coûté environ 118
unités de rendement cumulé sur la période historique et 45 sur la période inédite. **L'inactivité du robot n'est pas
une panne : la garde refuse à juste titre des signaux sans avantage.** Rebound est la seule exception (positive sur les
deux périodes). Ses signaux sont toutefois trop rares par marché pour franchir la garde ; c'est la piste à suivre (§ 9).

Entonnoir de la garde actuelle (historique) : 15 088 signaux, dont 6 478 refusés pour moins de 20 cycles, 7 957 pour
une espérance nette ≤ 0, 653 pour t sous le seuil, et 0 accepté. Sur la période inédite : 1 843, 3 984, 387 et 0.
Le motif « moins de 20 cycles » vu dans l'application est donc réel, mais même avec plus d'historique, la majorité des
signaux serait refusée pour espérance négative.

### 8.3 Gardes comparées (mêmes signaux, mêmes données)

| Garde | Définition | Historique : acceptés (net moyen) | Inédit : acceptés (net moyen) |
|---|---|---|---|
| G0 | actuelle (Bonferroni sur 6 × 165) | 0 | 0 |
| G0b | Bonferroni sur 6 × 30 | 0 | 0 |
| G1 | Bonferroni sur les signaux actifs | 0 | 0 |
| G2 | bayes mutualisée, z = 2,13 | 0 | 0 |
| G2b | idem, mutualisation plus forte (200) | 0 | 0 |
| G3 | bayes par classe de volatilité | 13 (−0,78 %, 10 faux) | 0 |
| EXP | règle expérimentale (P > 80 %) | 47 (−2,27 %, 41 faux) | **32 (−3,98 %, 31 faux)** |
| TOUS | aucune garde | 15 088 (−0,78 %) | 6 214 (−0,73 %) |

- Les gardes prudentes (G0 à G2b) n'acceptent **rien**, ce qui est le bon résultat ici : il n'y avait rien de rentable
  à accepter.
- La règle **expérimentale** sélectionne des signaux **pires que la moyenne** (−4 % par position sur la période inédite,
  31 perdantes sur 32). Un marché dont les cycles récents « semblent » bons est souvent en fin de mouvement : c'est un
  effet de sélection. La mutualisation ne compense pas un ensemble de stratégies sans avantage.

Détection précoce (15 min, 30 marchés) : tous signaux confondus, −0,82 % net par position en historique (12 694
signaux) et −0,76 % en inédit (5 405) ; les trois règles sont négatives avant frais. Elles déclenchent même MOINS
souvent que les six stratégies pendant les hausses réelles : sur 10 906 hausses (≥ 3 % plus les coûts en 3 h), 5 % ont
un signal précoce et 19 % un signal des six stratégies. Sur 1 h, 82 % des 5 208 hausses n'ont aucun signal. Aucune garde n'accepte de signal sur la période inédite.
**Ces règles ne sont pas meilleures que les six stratégies et restent au laboratoire.**

### 8.4 Portefeuille fictif de 500 € : anciens profils et gestion automatique

Même enchaînement de signaux, même garde, dimensionnement selon la méthode (capital final et nombre de transactions) :

| Garde | Méthode | Historique | Inédit | Perte max (inédit) |
|---|---|---|---|---|
| G0 à G2b | les 5 méthodes | 500,00 € (0) | 500,00 € (0) | 0 |
| G3 | Prudent | 500,00 € (0) | 500,00 € (0) | 0 |
| G3 | Équilibré | 494,19 € (10) | 500,00 € (0) | 0 |
| G3 | Dynamique | 492,81 € (10) | 500,00 € (0) | 0 |
| G3 | Agressif | 494,18 € (10) | 500,00 € (0) | 0 |
| G3 | **Automatique** | **497,78 € (8)** | 500,00 € (0) | 0 |
| EXP | Prudent | 500,00 € (0) | 500,00 € (0) | 0 |
| EXP | Équilibré | 480,85 € (39) | 476,59 € (27) | 4,7 % |
| EXP | Dynamique | 475,65 € (40) | 459,45 € (27) | 8,1 % |
| EXP | Agressif | 466,26 € (42) | 438,44 € (30) | 12,3 % |
| EXP | **Automatique** | **489,70 € (32)** | **485,07 € (24)** | **3,0 %** |

Quand des signaux mauvais passent, la gestion automatique perd **moins que** Équilibré, Dynamique et Agressif : elle
réduit la taille des opportunités risquées ou peu rentables. Seul Prudent perd moins, parce que ses montants tombent
sous le minimum de 5 € et qu'il n'achète rien. **Aucune méthode de dimensionnement ne transforme des signaux perdants
en gains** ; la taille limite seulement les dégâts. Rappel : plus d'achats n'est pas une amélioration (§ 8.3, EXP).

### 8.5 Contrôles techniques

- **Suite Python complète** : 1 657 réussis, 3 échecs sur 1 662. Les 3 échecs venaient d'anciens tests qui
  supposaient les profils manuels (`test_patch6_protection` ×2, `test_patch23_refus`) ; ils ont été corrigés et leurs
  fichiers passent (54 tests). **Nouvelle exécution complète : 1 660 réussis, 0 échec** (1 ignoré, 1 échec attendu
marqué).
- `ruff` et `mypy` : sans erreur (160 fichiers).
- **Performance**, 165 marchés : cycle de décision 1,3 à 1,9 s, blocage max de la boucle 0,12 à 0,15 s, RAM 144 Mo,
  avec ou sans mode expérimental. Étude complète : 516 Mo, moins d'une minute.
- **Latence réactive** (test de bout en bout synthétique) : réception 40 ms (simulée) ; décision et contrôles en
  quelques millisecondes ; toutes les étapes sont publiées. Les valeurs réelles de production apparaîtront dans
  « Réactivité » après installation.
- Les tests Docker et les workflows CI n'ont pas pu tourner (GitHub Actions bloqué au démarrage, voir 8.1).

## 9. Recommandations

1. **Fusionner** la gestion automatique du risque, le journal corrigé, la latence par étape et le réglage WebSocket
   (défaut inchangé). Aucun de ces changements ne fait acheter davantage ; ils corrigent des mesures et la taille.
2. **Ne pas activer** le mode expérimental. Son activation est désormais refusée tant que le laboratoire n'a pas
   publié `experimental_valide` ; sur données réelles, sa règle perd après frais.
3. **Ne pas abaisser la garde.** Elle protège le capital fictif contre des signaux mesurés comme perdants.
4. **Prochaine étape utile** : travailler l'**avantage des signaux** plutôt que la garde. Rebound est la seule piste
   positive sur les deux périodes. On peut la préciser au laboratoire avec des paramètres pré-enregistrés, puis la
   suivre en **prospectif** quelques semaines avant toute activation.
5. **WebSocket** : essayer 60 marchés (`NELYQOR_WS_MARCHES=60`) seulement après autorisation, en surveillant la RAM et
   les resynchronisations.
6. Comprendre la panne de démarrage de GitHub Actions (quota ou réglage du dépôt), puis relancer CI et Docker avant
   toute fusion.

Aucun déploiement n'a été effectué. Le serveur, les clés, les 500 € et l'apprentissage existant sont intacts.

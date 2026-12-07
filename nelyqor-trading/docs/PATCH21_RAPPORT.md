# PATCH 21 — Garde-fous du Patch 19 mesurés, surveillance des baleines, optimisation des stratégies expérimentales

Statut : **livré pour revue sur la PR #18, non fusionné, non déployé**. Le trading réel reste désactivé. Aucune donnée de
production n'a été lue, modifiée ou réinitialisée : toutes les mesures utilisent l'API **publique** de Bitvavo dans la CI
GitHub et des bases jetables.

## 1. Les garde-fous du Patch 19 bloquent-ils des achats cohérents ?

### Protocole

`scripts/refus_patch19.py`, workflow `nelyqor-refus-patch19` (CI run `47764963326`, commit `911c68f`) :

- **Code comparé** : le moteur de `main` (`301adb6`, avant le Patch 19) et celui de la branche (après le Patch 19).
- **Données** : 24 marchés EUR, bougies 1 h réelles de Bitvavo.
  - Fenêtre : 90 jours (01/09/2026 → 30/11/2026).
  - Historique de décision : 3000 bougies, comme le moteur.
- **Points évalués** : chaque heure où au moins une stratégie active émet un signal (environ 140 à 250 heures par marché).
- **Configurations** : 5 profils (origine, prudent, équilibré, dynamique, agressif) × 2 capitaux fictifs (100 € et 1000 €).
- **Appariement** : 93 360 propositions comparées une à une (marché, heure, stratégie, profil, capital), aucune non appariée.
- **Comptage** : pour chaque proposition, l'étape du moteur qui l'a refusée.
- **Garde-fou final** : `invariants_achat` (branche seulement) est appliqué en plus aux achats acceptés.
- **Seuil t** : corrigé pour 40 marchés examinés (3,34), donc **moins exigeant** que le seuil du moteur en service (3,95 pour 434 marchés). Ce choix est volontaire : davantage de candidats atteignent ainsi les garde-fous du Patch 19, ce qui rend le test plus sévère pour eux.

Deux modes, présentés séparément :

1. **Réel** : le moteur tel qu'il est.
2. **Contrefactuel de laboratoire** : on considère le seuil t comme franchi pour toute proposition à espérance nette **positive**.
   - But : observer ce que les garde-fous situés **après** le filtre statistique feraient de candidats plausibles.
   - Aucun seuil n'est modifié dans le moteur ; le remplacement n'existe que dans le processus de mesure.

### Résultats (mêmes données, mêmes heures, 46 680 propositions par mode et par version)

| Étape qui refuse | Réel avant | Réel après | Contrefactuel avant | Contrefactuel après |
|---|---|---|---|---|
| Moins de 20 cycles passés (historique) | 13 160 | 13 160 | 13 160 | 13 160 |
| Espérance nette ≤ 0 après frais | 28 790 | 28 790 | 28 790 | 28 790 |
| t sous le seuil corrigé | 4 730 | 4 730 | — | — |
| Objectif J (rester en euros) | — | — | 3 656 | 3 656 |
| **Budget de risque de l'arrondi (Patch 19)** | — | — | — | **141** |
| Comparateur (attendre) | — | — | 605 | 464 |
| Taille sous le minimum / plafonds | — | — | 469 | 469 |
| Perte au stop, stop invalide, invariants (Patch 19) | — | 0 | — | 0 |
| **Achats** | **0** | **0** | **0** | **0** |

### Lecture

- **Aucun achat n'est bloqué par le Patch 19** : 0 achat avant, 0 après, dans les deux modes.
- **Mode réel** : les garde-fous du Patch 19 ne refusent **rien**. Aucune proposition ne les atteint, car tout est refusé avant eux :
  - espérance nette négative après frais : 62 % ;
  - historique insuffisant : 28 % ;
  - t insuffisant : 10 %.
- **Mode contrefactuel** : le seul garde-fou du Patch 19 qui intervient est le budget de risque de l'arrondi, avec 141 refus.
  - Ces 141 propositions étaient **toutes** refusées par le comparateur dans la version d'avant (transition « comparateur → budget de risque »). Le Patch 19 les refuse simplement plus tôt, pour un autre motif.
  - Aucune n'était un achat avant.
  - Répartition : profils avec arrondi seulement (équilibré 29, dynamique 47, agressif 65), surtout avec 100 € (114 sur 141).
- **Conclusion** : les garde-fous du Patch 19 ne bloquent pas systématiquement les achats cohérents ; sur ces données, ils n'en bloquent **aucun**.
  - L'absence d'achats vient des filtres statistiques antérieurs (espérance, historique, t), cohérente avec les études précédentes : A2 = 0 trade au Patch 19.
  - Aucun seuil n'a été modifié pour provoquer des achats.

### Limites

- Évaluation sans état : portefeuille vide à chaque heure, aucune position, aucune exécution.
- Ne sont pas couverts : la trésorerie engagée, le classement entre marchés et le Guardian.
- Écart achat/vente fixé à 3 points de base de part et d'autre de la clôture (les carnets historiques n'existent pas).
- Heures présélectionnées par les signaux calculés sur la série complète ; le moteur recalcule ensuite tout sur la fenêtre tronquée.

## 2. Surveillance des baleines

### Ce qui existait

Le module demandé **n'existait pas** dans le dépôt (constat déjà fait au Patch 20). Il est créé ici : `backend/baleines/surveillance.py`.

### Ce que le module observe (données publiques et réelles de Bitvavo, déjà reçues par le moteur)

1. **Gros ordres exécutés.**
   - Les transactions publiques du WebSocket sont regroupées en **ordres** : même côté, horodatages à 2 ms près. Un ordre au marché qui consomme plusieurs niveaux du carnet produit plusieurs transactions.
   - Un ordre est qualifié de « baleine » si son montant atteint au moins le plus grand de deux seuils :
     - 10 000 € ;
     - le 99,5e centile des 4000 ordres **précédents** du même marché (seuil causal, recalculé chaque minute).
   - Tant que 300 ordres n'ont pas été observés sur le marché, le seuil vaut 50 000 € (« en apprentissage », affiché comme tel).
2. **Murs du carnet.**
   - Niveaux situés à moins de 2 % du milieu, d'un montant au moins égal à max(25 000 €, 8 × la médiane des niveaux voisins).
   - Apparition, durée, retrait ou consommation sont journalisés.
   - Un mur retiré avant d'être atteint est un **fait**, pas une preuve de manipulation.
3. **Pression des baleines** par marché, sur 15 min, 1 h et 24 h : montants achetés, vendus, solde, part du volume total.
   - État sur 1 h : accumulation (solde ≥ +60 % du volume baleine, au moins 3 ordres), distribution (≤ −60 %), neutre ou insuffisant.
   - Ces seuils sont des **hypothèses fixées avant l'étude**, non des réglages validés.

Ce que le module ne fait pas : il ne fournit aucune identité, aucun portefeuille, aucune donnée de la blockchain ni d'autres plateformes. Il n'invente aucune donnée : sans transaction, l'état est « insuffisant ».

### Coût

- O(1) par transaction et O(50) par mise à jour du carnet.
- Seuils recalculés pour au plus 20 marchés par seconde.
- Mémoire : environ 16 ko par marché pour l'historique des montants.

### Persistance

- Publication bornée toutes les 5 s (clé `baleines`) : 200 derniers événements, 100 dernières décisions comparées.
- Au redémarrage, le journal et les décisions sont repris et les fenêtres glissantes reconstruites ; rien n'est supprimé.

### Intégration expérimentale aux décisions du robot (`MODES`)

| Mode | Effet |
|---|---|
| **observation** (défaut) | Le contexte des baleines est ajouté à la trace de chaque achat proposé. Si le filtre l'aurait refusé, le fait est noté pour comparaison. **Aucun effet sur la décision.** |
| filtre_simulation | En **simulation seulement**, un achat est **refusé** si le marché est en distribution sur 1 h (motif journalisé). |
| arret | Plus aucune analyse. |

Garanties (couvertes par les tests) :

- Le module ne peut que **refuser** : il ne déclenche, n'avance ni n'agrandit jamais un achat.
- Le réel n'est **jamais** filtré.
- Sans données, il ne refuse jamais.
- Le mode se change par une commande du propriétaire, journalisée dans l'audit. « reel » est refusé par l'API (422) et par le moteur.

### Onglet « Baleines »

Nouvel onglet dans la barre de navigation, entre Stratégies et IA. Il contient :

- le choix du mode ;
- la pression par marché (15 min / 1 h / 24 h, seuil, plus gros ordre, murs) ;
- le journal ;
- les décisions du robot comparées ;
- les limites.

Contrôle iPhone (`scripts/verifier_iphone_patch21.cjs`, Playwright, iPhone SE / 13 / 15 Pro Max, zoom 100 % et 130 %) :

- Le premier passage a détecté un **défaut réel** : les libellés « 15 min » / « 24 h » étaient écrasés en texte vertical. Corrigé.
- Après correction : **30 contrôles, 0 défaut, 0 erreur JavaScript**.
- Le contrôle du Patch 19 sur les autres pages : 102 contrôles, 0 défaut.
- Limite : à 130 % de taille de texte, certains libellés d'onglets sont abrégés par « … » (« Stratégies » et « Réglages » l'étaient déjà avant ; s'y ajoutent « Baleines » et « Marchés » sur certains modèles). Les icônes restent visibles et la zone tactile fait au moins 62 px de haut.

### Étude de la valeur des signaux de baleines (transactions réelles)

`scripts/etude_baleines.py`, workflow `nelyqor-etude-baleines` (CI run `47765835074`, succès) :

- **Données** : transactions publiques **réelles** de Bitvavo, 8 marchés, 21 jours (16/11/2026 → 07/12/2026).
  - 3 249 238 transactions, regroupées en 1 644 627 ordres.
  - 8 865 ordres « baleine » avec le seuil causal du module.
  - Seuil médian : 70 345 € (BTC), 45 966 € (ETH), 10 000 € (BCH, DOGE : plancher).
- **Méthode** : un état sur 1 h par heure et par marché, comparé au rendement des 1 h, 4 h et 24 h **suivantes**.
  - Comparaison faite contre la moyenne de toutes les heures.
  - Intervalle de confiance à 90 % par rééchantillonnage des journées.
  - Coût aller-retour : 0,90 %.

| Horizon | État | Heures | Rendement brut | Net d'un achat | Écart à la référence | IC90 de l'écart |
|---|---|---|---|---|---|---|
| 1 h | accumulation | 128 | −0,07 % | −0,97 % | −0,04 % | [−0,20 ; +0,07] |
| 1 h | distribution | 99 | −0,09 % | −0,99 % | −0,06 % | [−0,21 ; +0,04] |
| 4 h | accumulation | 128 | −0,35 % | −1,25 % | −0,23 % | [−0,77 ; +0,06] |
| 4 h | distribution | 99 | −0,01 % | −0,91 % | +0,10 % | [−0,41 ; +0,35] |
| 24 h | accumulation | 120 | −1,42 % | −2,32 % | −0,58 % | [−3,33 ; +0,19] |
| 24 h | distribution | 93 | −0,85 % | −1,75 % | −0,01 % | [−2,66 ; +1,06] |

Référence (toutes heures) : −0,03 % à 1 h, −0,11 % à 4 h, −0,84 % à 24 h (période baissière).

**Résultat négatif, présenté tel quel** : aucun état n'a de valeur prédictive mesurable.

- Tous les intervalles de confiance contiennent zéro.
- Les écarts n'ont pas le sens attendu : après une **accumulation**, le marché fait **moins bien** que la moyenne ; après une **distribution**, pas plus mal.
- Aucun état ne rend un achat rentable après frais.
- 75 % des heures sont « insuffisantes » : trop peu d'ordres baleine pour conclure. C'est le cas surtout pour BCH, DOGE et LINK, où presque toutes les heures le sont.

**Filtre appliqué aux stratégies expérimentales** (528 trades sur 15 min dans la même période) :

| Groupe | Trades | Espérance nette | Gagnants | IC90 |
|---|---|---|---|---|
| Tous | 528 | −0,89 % | 20 % | [−1,13 ; −0,62] |
| Refusés par le filtre (distribution) | 17 | −0,97 % | 18 % | [−1,15 ; −0,78] |
| Conservés | 511 | −0,89 % | 21 % | [−1,14 ; −0,61] |
| Pris en accumulation | 17 | −0,23 % | 53 % | [−1,03 ; +0,51] |

Le filtre n'écarte que 3 % des trades et ne change pas l'espérance (−0,89 % → −0,89 %). Les 17 trades pris en accumulation font mieux, mais l'échantillon est trop petit (IC90 de −1,03 % à +0,51 %) : c'est une piste à revoir quand plus de données seront disponibles, pas une preuve.

**Décision proposée** : garder le module en **observation** (valeur par défaut). L'étude hebdomadaire (mercredi 04:41 UTC) accumule les données ; le mode filtre_simulation reste un choix manuel de laboratoire. Aucune activation n'est justifiée par ces résultats.

Limites :

- 21 jours seulement, sur une période baissière.
- Une seule plateforme : les gros ordres passés ailleurs sont invisibles.
- Un ordre « baleine » est reconstitué à partir des transactions, sans identité : plusieurs petits ordres simultanés peuvent être confondus avec un seul.
- L'historique des carnets n'existe pas : les murs ne sont pas étudiés rétrospectivement. Ils sont seulement journalisés en direct.

## 3. Optimisation des 8 stratégies expérimentales (laboratoire)

`scripts/optimisation_patch21.py`, workflow `nelyqor-optimisation-patch21` (CI run `47766162903`, succès) :

- **Données** : bougies réelles de Bitvavo sur 24 marchés.
  - 15 min et 1 h : jusqu'à 730 jours téléchargés. Un marché est retenu s'il a au moins 8000 bougies 15 min et 2000 bougies 1 h.
  - 4 h : construites à partir de groupes **complets** de bougies 1 h.
  - Fenêtres de test : 25/09/2025 → 07/12/2026, en 4 tranches.
- **Grille** : jusqu'à 96 configurations par stratégie, combinant :
  - l'unité : 15 min, 1 h, 4 h ;
  - 2 réglages propres à la stratégie ;
  - la durée maximale : ×1 ou ×3 ;
  - la sortie : standard ou stop suiveur activé ;
  - l'ordre d'entrée : marché ou limite ;
  - le filtre de régime : aucun ou sélection.
- **Coûts** : frais preneur ou faiseur, demi-écart 0,10 % et glissement 0,10 %. Le stop franchi à l'entrée est rejeté.
- **Procédure sans regard vers l'avenir** (*walk-forward*) :
  - 40 % des données servent à l'apprentissage initial, puis 4 fenêtres de test successives.
  - Avant chaque fenêtre, la procédure choisit la configuration dont la **borne basse** (moyenne − 1 erreur type) est la meilleure. Elle n'utilise que des trades terminés, avec au moins 100 trades sur au moins 30 jours.
  - Si aucune borne basse n'est positive, la procédure **reste en euros**.

### Résultat : la procédure reste en euros dans les 4 fenêtres, pour les 7 stratégies et pour la sélection globale (0 trade hors échantillon)

| Stratégie | Configs testées | Configs à espérance > 0 | IC90 > 0 | Meilleure a posteriori (non sélectionnable) |
|---|---|---|---|---|
| break_retest | 55 | 0 | 0 | −0,09 % (136 trades) |
| liquidity_sweep | 76 | 3 | 0 | +0,10 % (159 trades, 4 h, suiveur, limite) |
| vwap_pullback | 92 | 6 | 0 | +0,13 % (124 trades, 4 h, suiveur, limite) |
| opening_range | 64 | 0 | 0 | −0,59 % (1081 trades) |
| volume_profile | 96 | 0 | 0 | −0,67 % (1874 trades) |
| mean_reversion_pro | 20 | 0 | 0 | −0,63 % (353 trades) |
| momentum_squeeze | 80 | 10 | 0 | +1,05 % (125 trades, 4 h, vol ≥ 2, ×3, suiveur, limite) |
| paires | — | — | — | non réoptimisée (voir ci-dessous) |

« Configs testées » compte les configurations qui ont produit au moins un trade.

### Lecture

- **Aucune configuration n'est validée.** Sur les 19 configurations positives a posteriori, aucune n'a un intervalle de confiance au-dessus de zéro, et aucune n'aurait été choisie **à l'avance** par la procédure.
- La « meilleure a posteriori » est le meilleur résultat parmi ~600 essais, choisi après coup : c'est exactement le biais que la procédure évite. Le +1,05 % de momentum_squeeze en 4 h est donc une **piste**, pas un résultat.
- Tendance cohérente : les variantes moins mauvaises sont en 4 h, avec un ordre limite (frais faiseur) et un stop suiveur. Les coûts pèsent moins sur des mouvements plus amples.
- **paires** n'est pas dans cette grille : elle nécessite deux marchés et une estimation de cointégration propre à chaque couple. Son résultat reste celui du Patch 20 : −1,24 % par trade, la plus mauvaise des huit. Sa variante longue/courte reste théorique (vente à découvert).

**Les 8 stratégies restent au laboratoire, désactivées, absentes du moteur principal.** `pro.py` est inchangé : ses empreintes pré-enregistrées sont toujours vérifiées par les tests. Aucune activation n'est proposée.

## 4. Tests et contrôles

| Contrôle | Résultat |
|---|---|
| Suite complète (CI `nelyqor-trading` run `47766781201`, commit `249bfe7`) | **1516 réussis**, 8 ignorés, 1 échec attendu (xfail préexistant), 0 échec |
| Suite complète en local | réussie (code de sortie 0) |
| Nouveaux tests `tests/test_patch21_baleines.py` | 14/14 |
| ruff | aucune erreur |
| mypy | aucune erreur (148 fichiers) |
| deploy-check (Docker, séparation des services) | succès |
| achats-bitvavo, courbes-bitvavo (données réelles) | succès |
| incident-check | succès |
| refus-patch19, étude des baleines, optimisation | succès |
| iPhone (Playwright) Patch 21 / Patch 19 | 30 / 102 contrôles, 0 défaut, 0 erreur JS |

Les nouveaux tests couvrent :

- le regroupement des transactions en ordres ;
- le seuil causal ;
- la pression et les murs ;
- les données invalides ;
- les trois modes, y compris « jamais en réel » et « jamais sans données » ;
- la persistance et la reprise après redémarrage ;
- l'intégration au moteur : l'observation n'empêche pas l'achat, le filtre le refuse en simulation ;
- l'API (401, 422, CSRF 403) ;
- la présence de l'onglet ;
- l'étude et l'optimisation sur données synthétiques.

## 5. Sécurité

- Trading réel : désactivé ; `NELYQOR_REAL_TRADING_ALLOWED: "false"` dans tous les nouveaux workflows.
- Aucun ordre réel, aucune clé, aucun accès serveur modifié, aucun déploiement VPS, aucune fusion.
- Aucune donnée de production lue ou modifiée ; aucune réinitialisation.
- Les 8 stratégies restent désactivées et absentes du moteur. `pro.py` n'est pas modifié : l'empreinte pré-enregistrée du Patch 20 reste valide.
- Le filtre des baleines est en observation par défaut. Il ne peut que refuser, et seulement en simulation.
- Fichiers gelés : non modifiés.

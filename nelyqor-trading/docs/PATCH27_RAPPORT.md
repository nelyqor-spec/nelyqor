# PATCH 27 — Mode expérimental, nouvelles stratégies et apprentissage

Branche : `claude/patch27-experimental` (depuis `main` e6ddcf1, Patchs 25 et 26 inclus). **Rien n'est fusionné ni
déployé.** Le trading réel reste désactivé. Le portefeuille fictif de 500 €, ses transactions et l'apprentissage ne
sont pas modifiés.

## 1. Résumé honnête

* **Aucune stratégie n'est rentable ou validée.** Les stratégies ouvertes aux achats expérimentaux, MS_moyen et MS_pre,
  restent **déficitaires au laboratoire**. Les références ci-dessous sont reprises telles quelles et affichées dans
  l'application :
  * MS_moyen : −37,86 €
  * MS_pre : −40,06 €
  * MS_court : −95,37 €
  * M1 : −300,46 €
  * M2 : −318,10 €
* **Étude du laboratoire de ce patch, pré-enregistrée, sur des bougies 1 h réelles de Bitvavo** (§ 6).
  * Les six indicateurs testés séparément (RSI, MACD, MFI, OBV, stochastique, Bollinger) **perdent tous après frais**,
    qu'ils soient bruts ou alignés sur la tendance supérieure.
  * Les huit méthodes de sortie perdent aussi, sur les trois jeux de données (récent, historique 2020–2024, 50 autres
    marchés).
  * Rien n'est proposé au moteur.
* **V1, V2, V3 et V4 : définitions introuvables.**
  * J'ai cherché dans tout le dépôt, l'historique Git et toutes les branches distantes accessibles.
  * Ni la définition ni les résultats de ces quatre variantes n'y figurent (ni « reconnaissance de structure enrichie »,
    ni « multi-horizon impulsif à stop adaptatif », ni l'étude sur 71 marchés).
  * Ils proviennent probablement de la branche d'audit et d'exports de Codex, que je n'ai pas intégrée, conformément à
    votre consigne.
  * **V2 n'a donc pas été implémentée** : je ne l'ai pas reconstruite de mémoire, ce qui reviendrait à l'inventer.
  * **Il me faut la source exacte** (fichier, commit ou export) pour l'intégrer.
  * Le module de reconnaissance de structure (§ 4) est une OBSERVATION nouvelle, pas V2.

## 2. Mode expérimental : une autorisation distincte et encadrée

| Élément | Règle |
|---|---|
| Activation | Par vous seul, depuis l'application, avec une confirmation explicite. En **simulation seulement** (refus 409 en mode réel). |
| Garde principale | **Inchangée** : la garde statistique du moteur principal n'est ni supprimée ni affaiblie. La règle de mutualisation du Patch 25 reste soumise à la validation du laboratoire et **n'est pas ouverte** par votre autorisation. |
| Stratégies autorisées aux achats | MS_moyen, MS_pre, avec les définitions **exactes** du laboratoire (`backend/essai/methodes.py`). |
| Exposition expérimentale totale | ≤ 10 % du portefeuille (Patch 25 et Patch 27 confondus), 3 positions au plus, une position par stratégie. |
| Montant | Automatique, selon le risque : 0,5 % du capital perdu au stop (0,25 % si la position est corrélée à plus de 0,8 avec une position expérimentale ouverte). Il est plafonné par le budget restant et par 0,5 % du volume sur 24 h. |
| Contrôles avant achat | Minimum d'ordre Bitvavo frais compris, minimum protégeable par un stop, écart achat/vente ≤ 0,4 %, perte au stop ≤ 1 % du capital. |
| Stop | Posé à chaque achat, au niveau du laboratoire (−3·σ·√16), sous le prix vivant. **Jamais abaissé.** |
| Sorties | Stop natif, durée maximale (24 h pour MS_pre, 7 jours pour MS_moyen), potentiel épuisé (règle `maintenir` du laboratoire). Évaluées aux clôtures 15 min. Sans données, aucune sortie de stratégie : le stop reste posé. |
| Données | Bougies 15 min **clôturées** de Bitvavo, horodatées à la réception. Si moins de 8 marchés sont à jour : **aucun achat** (« données périmées »). Les carnets sont relus avant soumission, et le Guardian refuse les prix périmés. |
| Chemin d'exécution | Identique à tout achat : classement **après** les opportunités validées, invariants, stop sous le marché, Guardian, puis ordre fictif. |
| Marquage | Positions marquées « expérimental », journal distinct (`strategies_experimentales_journal`), registre par stratégie. |

L'arrêt du mode est toujours possible, sans confirmation.

Fichiers concernés :
* `backend/portfolio/strategies_experimentales.py` (nouveau) ;
* `backend/runner.py` : autorisation, candidats, suivi des sorties et carence, invariants, journal ;
* `backend/portfolio/decision.py` : règle de sortie des stratégies expérimentales ;
* `backend/api/app.py` : `autorisation_proprietaire`, registre ;
* `frontend/app.js` : carte « Mode expérimental (simulation) ».

## 3. Correction de `backend/analyse/refus_suivi.py`

**Défaut constaté** : un refus était jugé « à l'horizon le plus long observé ». Les refus encore récents étaient donc
jugés à 5, 15 ou 60 minutes, et les refus anciens à 240 minutes. Les classements mélangeaient ainsi des horizons
différents.

**Correction** :
* Un horizon unique est fixé à l'avance (240 min) pour tous les refus. Un refus est classé « bon refus »,
  « mauvais refus » ou « non évaluable » (donnée manquante). Les non-évaluables n'alimentent aucune moyenne.
* Les résultats sont calculés après frais, aux prix exécutables.
* Les synthèses sont publiées par motif, par raison exacte et par stratégie.
* La nouvelle occurrence d'un même marché et d'une même stratégie est reliée au refus précédent (écart de prix), pour
  repérer de nouvelles opportunités après une reconsolidation.

**Migration de la version 1** :
* Les cumuls v1, faussés, sont **archivés et marqués non fiables**. Ils ne sont pas supprimés.
* Les signaux conservés sont rejugés.
* Rien n'entraîne de modèle : les cumuls sont des constats.

## 4. Reconnaissance de la structure du marché (observation)

Le nouveau module `backend/analyse/structure.py` décrit la situation à la dernière bougie 1 h clôturée.

* **Situations** : tendance 1 h et 4 h (4 h construite uniquement à partir de bougies clôturées) et leur alignement,
  range ou consolidation.
* **Événements** : repli dans une tendance, cassure (avec ou sans volume), impulsion, fausse cassure, essoufflement,
  rebond après une chute, retournement possible.
* **Niveaux** : supports et résistances proches.

Le module est causal (testé). Son résultat est enregistré avec chaque signal expérimental. Il **n'autorise aucun achat** :
son utilité financière n'est pas démontrée.

## 5. Analyse d'apprentissage des positions clôturées (observation)

Le nouveau module `backend/analyse/apprentissage_trades.py` est publié une fois par heure dans
`apprentissage_transactions`. Il complète le retour d'expérience existant et lit les bougies réelles autour de chaque
position.

**Classement** :
* achat réussi ou perdant ;
* vente prématurée : +2 % après frais dans les 24 h suivant la vente ;
* vente tardive : un gain net de 1,5 % était disponible, puis la position a fini en perte ;
* mauvais moment d'entrée ;
* frais excessifs ;
* stratégie inadaptée (achat contre une tendance baissière).

**Règles d'interprétation** :
* **Une perte sans motif identifiable est une « perte dans l'aléa », pas une erreur.**
* Des bougies manquantes rendent l'analyse « non évaluable » : aucun motif n'est inventé.
* Aucune stratégie active n'est modifiée automatiquement.

## 6. Étude de laboratoire (`scripts/etude_patch27.py`, `reports/patch27/`)

**Pré-enregistrement** :
* Paramètres standards, aucun réglage après lecture des résultats.
* Coûts : frais 0,25 % par ordre, demi-écart estimé, glissement de 10 points de base, latence d'une bougie.
* Critère de succès : gain net moyen > 0 avec t > 3,02 (Bonferroni sur 20 configurations), à la fois sur TEST_A et sur
  TEST_B.

**Jeux de données** :
* DEV : 30 marchés, période récente ;
* TEST_A : mêmes marchés, avant le 2024-12-08 ;
* TEST_B : 50 autres marchés.

### Indicateurs testés séparément (stop actuel de 2,5 ATR)

| Configuration | DEV : net moyen (t) | TEST_A : net moyen (t) | TEST_B : net moyen (t) |
|---|---|---|---|
| RSI | −0,99 % (−4,3) | −1,03 % (−5,4) | −0,93 % (−4,9) |
| RSI aligné | −1,22 % (−2,4) | −0,84 % (−2,0) | −0,56 % (−0,7) |
| MACD | −1,01 % (−7,0) | −0,68 % (−6,0) | −0,99 % (−8,8) |
| MACD aligné | −1,05 % (−5,5) | −0,61 % (−4,3) | −0,83 % (−5,6) |
| MFI | −1,03 % (−6,8) | −0,82 % (−6,5) | −1,06 % (−8,6) |
| MFI aligné | −1,18 % (−5,0) | −0,78 % (−4,8) | −0,94 % (−4,2) |
| OBV | −1,02 % (−7,2) | −0,70 % (−6,5) | −0,94 % (−7,7) |
| OBV aligné | −1,13 % (−6,4) | −0,60 % (−4,4) | −0,75 % (−4,8) |
| Stochastique | −1,05 % (−7,0) | −0,79 % (−6,4) | −1,11 % (−9,2) |
| Stochastique aligné | −1,21 % (−5,2) | −0,56 % (−3,5) | −1,02 % (−5,1) |
| Bollinger | −0,92 % (−5,3) | −0,74 % (−6,1) | −1,02 % (−7,6) |
| Bollinger aligné | −0,88 % (−3,9) | −0,59 % (−4,2) | −0,76 % (−4,2) |

### Sorties comparées

Les entrées sont les mêmes pour toutes les sorties : les six indicateurs alignés, mis en commun.

| Sortie | DEV | TEST_A | TEST_B |
|---|---|---|---|
| Stop 2 ATR | −1,02 % | −0,70 % | −0,89 % |
| Stop 2,5 ATR (actuel) | −1,09 % | −0,65 % | −0,85 % |
| Stop 3 ATR | −1,12 % | −0,64 % | −0,87 % |
| Suiveur activé | −1,01 % | −0,82 % | −0,97 % |
| Sécurisation au prix de revient frais compris | −0,98 % | −0,79 % | −0,94 % |
| Essoufflement | −1,00 % | −0,85 % | −1,06 % |
| Heikin Ashi (signal seulement, exécution aux prix réels) | −0,90 % | −0,89 % | −1,04 % |
| Invalidation de tendance (EMA 50) | −0,92 % | −0,79 % | −0,96 % |

### Budgets de risque

Portefeuille fictif de 500 €, exposition plafonnée à 10 %, minimum de 5 € frais compris, sans levier. Entrées
« alignées », stop de 2,5 ATR.

| Budget par position | DEV | TEST_A | TEST_B |
|---|---|---|---|
| 0,25 % | −170 € (perte max −35 %) | −214 € (−49 %) | −302 € (−62 %) |
| 0,50 % | −182 € (−38 %) | −221 € (−51 %) | −307 € (−67 %) |
| 0,75 % | −187 € (−39 %) | −231 € (−54 %) | −307 € (−68 %) |
| 1,00 % | −184 € (−39 %) | −241 € (−56 %) | −323 € (−72 %) |

**Lecture des résultats** :
* Chaque position perd en moyenne 0,6 à 1,1 % après frais.
* Un aller-retour coûte à lui seul environ 0,8 % (frais, écart, glissement). Aucun de ces signaux classiques ne
  rapporte assez pour couvrir ce coût.
* Le budget de risque ne change pas le signe du résultat : il ne fait que l'amplifier.

**Conclusion** : aucune configuration n'a d'avantage démontré, et rien n'est proposé au moteur.

**Limites** :
* Seules les bougies 1 h sont étudiées.
* Les horizons 1, 5, 10 et 30 min et les impulsions à l'intérieur d'une bougie ne sont pas étudiés : l'historique
  minute disponible localement ne couvre pas assez de marchés et de mois.
* L'étude des 15 min de MS n'a pas été refaite : les références du laboratoire (§ 1) restent celles qui font foi.

Le workflow `nelyqor-etude-patch27` relance l'étude sur des données téléchargées en CI.

## 7. Vérifications

* Tests Python : suite complète (voir le résultat dans le message de livraison). 15 nouveaux tests dans
  `tests/test_patch27.py`, plus 3 tests de non-régression du suivi des refus.
* Qualité du code : ruff et mypy (164 fichiers) sans erreur.
* GitHub Actions et Docker (deploy-check, incident-check, recette) : sur la branche poussée, avant toute fusion.
* Version de la coquille iPhone : `20261207-27`. Le service worker force le rechargement de la nouvelle interface ; les
  notifications sont inchangées.
* Sécurité :
  * aucune clé ni secret ajouté ;
  * aucune modification du VPS ni des accès ;
  * la commande d'activation exige une session, le jeton CSRF et une confirmation ;
  * une valeur d'autorisation inconnue est refusée par le moteur.
* Performance :
  * au plus 13 requêtes publiques de bougies 15 min par quart d'heure, seulement quand le mode est autorisé ou qu'une
    position expérimentale est ouverte ;
  * aucun calcul supplémentaire si le mode est désactivé (par défaut).

## 8. Ce qui reste à décider par vous

1. **La source de V1 à V4** (fichier, commit ou export), pour intégrer V2 sans rien inventer.
2. **L'activation du mode expérimental** dans l'application. Il est **désactivé par défaut** ; cette branche ne
   l'active pas.
3. **La fusion de la branche**, après lecture de ce rapport et vérification des contrôles CI.

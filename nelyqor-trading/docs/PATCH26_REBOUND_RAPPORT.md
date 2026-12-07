# PATCH 26 — Optimisation approfondie de la stratégie Rebound : rapport final

Branche : `claude/patch26-rebound` (créée depuis `claude/patch25-risque-auto`, non fusionnée). Rien n'est fusionné
ni déployé. Le trading réel reste désactivé. Le portefeuille fictif de 500 €, l'apprentissage existant et la gestion
automatique du risque sont inchangés. Aucun profil manuel n'est réintroduit.

## 1. Conclusion en bref

| Question | Réponse chiffrée |
|---|---|
| Rebound est-il rentable sur des données réellement inédites ? | **Non.** Net par position : **−0,91 %** (historique 2020-2024, 1 423 positions) et **−0,82 %** (50 autres marchés, 3 484 positions, t = −2,34). C'est même négatif **avant frais** (brut −0,42 % et −0,32 %). |
| Une des 70 variantes testées fait-elle mieux ? | **Non.** La variante retenue avant le test (RE + sortie « essoufflement suiveur ») perd **−0,62 %** et **−0,64 %**. Le critère de succès pré-enregistré **échoue**. Sur les 50 autres marchés, **0 configuration sur 70** est positive. |
| Pourquoi Rebound était-il positif aux patchs 24-25 ? | Effet de **période** et de **sélection des marchés**. Sur 2024-2026, les 30 marchés étudiés étaient positifs. Sur la même période, les 50 autres marchés sont négatifs : −0,89 % en 2025, −1,16 % en 2026. Or ces 30 marchés avaient été choisis d'après leur volume actuel, ce qui revient à garder les « survivants ». |
| La garde statistique bloque-t-elle à tort ? | **Non.** Elle bloque d'abord par manque d'historique : au plus 16 cycles du même marché en 3 000 h, pour 20 exigés. Les gardes mutualisées, testées pas à pas, ne débloquent que des positions **perdantes** sur données inédites. |
| Intégration dans le moteur fictif ? | **Aucune.** Aucune variante n'est assez solide. Le module reste au laboratoire, désactivé, sans aucun effet sur le moteur. |

Ce résultat est négatif mais il est utile. Il confirme que l'inactivité actuelle sur Rebound protège le capital
fictif. Il montre aussi que le résultat positif des patchs précédents ne se généralise pas.

## 2. Méthode et données (exclusivement Bitvavo, API publique, données réelles)

| Jeu | Marchés | Période | Usage |
|---|---|---|---|
| DEV | 30 marchés EUR des patchs 20-25 | 2024-12-08 → 2026-12-07 (23,5 mois) | Conception et **sélection** uniquement. Ces données avaient déjà été vues. |
| TEST_A (inédit temporel) | les mêmes 30 marchés | **2020-05-12 → 2024-12-07** (38 mois en moyenne par marché) | Évaluation unique ; jamais utilisé auparavant. |
| TEST_B (inédit transversal) | **50 autres marchés EUR** (hors cryptomonnaies stables), classés par volume | 2020-05 → 2026-12 (27 mois en moyenne) | Évaluation unique ; jamais évalué pour Rebound. |

- Les données sont des bougies 1 h téléchargées par `scripts/download_candles.py` (validation, manifeste, sha256).
- Le contexte 4 h est calculé à partir de ces bougies 1 h, sans utiliser de bougie 4 h incomplète.
- Les bougies 15 min ne servent qu'au jeu DEV (voir la limite au §9).
- L'étude du moment d'entrée utilise **3 888 fenêtres de bougies 1 min réelles** : 1 252 + 2 121 + 515.

**Pré-enregistrement.** Les choses suivantes ont été figées dans le code **avant** la première évaluation sur
TEST_A et TEST_B :
- les seuils des variantes, fixés sur les tiers observés sur DEV ;
- la règle de sélection : la plus haute borne basse de l'IC95 sur DEV, avec au moins 100 positions ;
- le critère de succès : net > 0 sur TEST_A **et** sur TEST_B, et t ≥ 2 sur les deux réunis.

Les fichiers concernés sont `backend/strategies/rebond.py` (`VARIANTES`) et `scripts/etude_patch26.py`. Un test vérifie
que les seuils ne changent pas.

**Coûts, toujours inclus :**
- frais taker de 0,25 % par ordre ;
- glissement de 0,10 % par ordre ;
- demi-écart = max(0,05 % ; écart estimé du marché par la méthode Abdi-Ranaldo 2017, à partir des prix haut, bas et
  clôture). Cela évite de sous-estimer les coûts sur les petits marchés ;
- latence d'une bougie : l'achat se fait à l'ouverture qui suit le signal ;
- robustesse vérifiée en conditions dégradées : frais ×1,6, écart ×3, glissement ×3, latence +1.

**Statistiques :**
- le t est calculé avec des erreurs regroupées par jour, car les rebonds d'un même krach sont corrélés ;
- IC95 par bootstrap en tirant des semaines entières ;
- Sharpe dégonflé (Bailey et López de Prado) sur les 70 essais ;
- probabilité de sur-apprentissage (PBO, méthode CSCV) sur 10 blocs temporels ;
- analyses par année ;
- part des marchés positifs ;
- résultat après retrait des 5 meilleures positions.

## 3. Variantes étudiées (11 signaux × 7 sorties = 77 configurations)

### Signaux

Toutes les variantes, sauf R0_8 et R15, ne font qu'**ajouter des confirmations** au signal d'origine. Un test vérifie
qu'aucune ne crée d'entrée hors de ce signal.

| Code | Idée |
|---|---|
| R0 | Rebound d'origine : chute de 12 % ou plus sur 24 h, puis stabilisation sur 3 bougies. Identique bit à bit à `base.Rebound`. |
| R0_8 / R0_16 | Chute minimale de 8 % / 16 %. |
| RA | Fin de baisse : la clôture repasse au-dessus de sa moyenne exponentielle courte et la vente ralentit. |
| RB | Pression acheteuse : volume relatif ≥ 0,8 et clôtures dans la moitié haute des bougies. |
| RC | Capitulation : pic de volume ≥ 5,5 fois la moyenne pendant la chute. |
| RD | Contexte 4 h haussier : 4 h en hausse et plus bas relevé. |
| RT | Rebond confirmé mais non tardif : entre 0,75 et 3 ATR au-dessus du plus bas. |
| RE | RA + RB + RC. |
| RF | Chute de 16 % + fin de baisse. |
| R15 | Détection sur bougies 15 min (plus précoce), confirmée non tardive. |

### Sorties

- standard (règle du moteur) ;
- stop suiveur activé ;
- sécurisation au prix de revient + suiveur ;
- essoufflement + suiveur ;
- vente partielle à +2 R ;
- durée maximale de 24 h ;
- durée maximale de 96 h.

Le stop n'est jamais baissé.

## 4. Résultats chiffrés (net par position, frais et coûts compris)

| Configuration | DEV n / net / t | TEST_A n / net / t | TEST_B n / net / t |
|---|---|---|---|
| **R0 d'origine** | 614 / **+0,45 %** / 0,62 | 1 423 / **−0,91 %** / −1,18 | 3 484 / **−0,82 %** / −2,34 |
| R0_8 | 2 332 / −0,65 % | 4 223 / −0,81 % | 8 862 / −0,99 % (t −4,81) |
| R0_16 | 202 / +1,40 % | 586 / −1,42 % | 1 428 / −1,15 % |
| RA | 362 / +0,29 % | 810 / −1,01 % | 2 115 / −1,09 % |
| RB | 358 / +1,93 % (t 2,34) | 923 / −0,54 % | 1 825 / −0,88 % |
| RC | 419 / +1,18 % | 899 / −0,87 % | 2 003 / −0,64 % |
| RD | 413 / +0,41 % | 1 020 / −0,97 % | 2 413 / −1,14 % |
| RT | 495 / +1,15 % | 1 210 / −0,93 % | 2 689 / −0,73 % |
| RE | 185 / +2,06 % (t 2,40) | 383 / −0,59 % | 777 / −1,35 % |
| RF | 97 / +1,51 % | 371 / −1,24 % | 895 / −1,63 % |
| **RE + essoufflement suiveur (sélection)** | 188 / **+3,30 %** / 2,78 | 391 / **−0,62 %** / −0,67 | 809 / **−0,64 %** / −1,11 |
| R15 (15 min, sortie standard) | 887 / −0,04 % | — (voir §9) | — |

### Configuration retenue sur DEV

- 74,5 % de positions gagnantes ;
- facteur de profit 3,34 ;
- 93 % des marchés positifs ;
- **Sharpe dégonflé 0,97**.

Hors échantillon, il ne reste presque rien :
- TEST_A : 55 % de gagnantes, facteur de profit 0,84, 41 % des marchés positifs ;
- TEST_B : 49 % de gagnantes, facteur de profit 0,85.

Sur TEST_A et TEST_B réunis : 1 200 positions, **−0,63 %**, t = −1,14. **Échec du critère pré-enregistré.**

La PBO mesurée sur DEV vaut **0,43**. Il y a donc 43 % de chances que la meilleure configuration sur une moitié de
DEV soit sous la médiane sur l'autre moitié. Le classement des variantes sur DEV relevait donc en bonne partie du
bruit. Le Sharpe dégonflé élevé ne protégeait pas contre un **changement de régime** : il corrige le nombre d'essais,
pas la non-stationnarité.

Sur l'ensemble des données inédites :
- seules **11 configurations sur 70** sont positives sur TEST_A, toutes avec t < 1 : par exemple RF + 96 h à +1,69 %
  (n = 342) et RE + 96 h à +1,01 % ;
- **0 sur 70** est positive sur TEST_B ;
- aucune configuration n'est positive sur les deux jeux à la fois avec un nombre de positions suffisant.

### Par année (R0 d'origine)

| Jeu | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|
| TEST_A | −1,64 % | −0,33 % | −3,47 % | +0,52 % | +1,45 % | — | — |
| TEST_B | −3,29 % | −0,97 % | −2,84 % | +0,95 % | +0,97 % | −0,89 % | −1,16 % |
| DEV | — | — | — | — | −1,48 % | +0,56 % | +1,03 % |

Rebound ne gagne que dans certains régimes (2023-2024, et 2025-2026 sur les 30 grands marchés seulement) et perd
nettement en marché baissier (2022 : −3,5 %). Rien dans les variantes ne permet d'identifier ce régime **à
l'avance**. Le filtre « contexte 4 h » n'y parvient pas non plus.

### Robustesse

| Configuration | Conditions dégradées | Latence +1 bougie |
|---|---|---|
| R0 | −1,88 % (TEST_A), −2,31 % (TEST_B, t −7,3) | −0,77 % (TEST_A), −0,93 % (TEST_B) |
| Sélection | −1,64 % (TEST_A), −1,78 % (TEST_B) | — |

## 5. Distinguer les vrais rebonds des fausses hausses

Un « vrai rebond » est ici une position nette positive.

| Jeu | Signaux | Part de vrais rebonds |
|---|---|---|
| DEV | 614 | 50,3 % |
| TEST_A | 1 423 | 39,1 % |
| TEST_B | 3 484 | 36,7 % |

Précision de chaque filtre (part de vrais rebonds parmi les signaux gardés) :

| Filtre | DEV | TEST_A | TEST_B |
|---|---|---|---|
| clôture au-dessus de la moyenne courte | 61,2 % | 40,1 % | 34,3 % |
| volume relatif ≥ 0,8 | 56,2 % | 40,0 % | 39,4 % |
| capitulation ≥ 5,5 | 55,0 % | 40,3 % | 38,3 % |
| confirmation 0,75-3 ATR | 56,9 % | 40,7 % | 39,0 % |
| contexte 4 h | 50,0 % | 38,4 % | 34,5 % |
| chute ≥ 16 % | 59,3 % | 41,4 % | 40,1 % |

Sur les données inédites, aucun filtre ne gagne plus de **3 points** de précision. Plusieurs en perdent : la clôture
au-dessus de la moyenne et le contexte 4 h. Les positions gardées restent négatives dans tous les cas. **Avec les
seules bougies (prix et volume), on ne sait pas distinguer de façon fiable un vrai rebond d'une fausse hausse.** Les
données de carnet d'ordres et de transactions historiques ne sont pas disponibles en archive. Elles n'ont pas été
inventées.

## 6. Entrées, sorties et montants

### Moment d'entrée (bougies 1 min réelles)

Le gain est mesuré par rapport à l'achat à l'ouverture de l'heure, frais compris.

| Méthode | TEST_A | TEST_B | DEV |
|---|---|---|---|
| attendre la 1re bougie 5 min haussière | +0,03 % | −0,01 % | +0,06 % |
| attendre 10 min | +0,08 % | −0,03 % | −0,04 % |

Pour les deux méthodes d'attente, c'est un effet nul. Acheter plus tard ou plus tôt dans l'heure ne change rien.

**Ordre limité à −0,5 % pendant 60 min (frais de faiseur) :**
- quand l'ordre est rempli, l'entrée s'améliore d'environ +0,74 % ;
- mais il reste non rempli dans 23 % (TEST_A) à 34 % (DEV) des cas ;
- or ces positions manquées étaient justement les meilleures : +1,5 %, +1,3 % et +3,3 % en moyenne (TEST_A, TEST_B,
  DEV) ;
- par signal, le résultat reste négatif : −0,66 % (TEST_A) et −0,75 % (TEST_B), contre −0,88 % et −1,02 % en
  référence.

C'est le phénomène de sélection adverse. L'ordre limité réduit la perte sans la rendre positive.

### Sorties dynamiques et sécurisation progressive

Aucune sortie ne rend Rebound positif sur les données inédites. Pour R0 sur TEST_A :

| Sortie | Net |
|---|---|
| standard | −0,91 % |
| suiveur activé | −1,25 % |
| sécurisation + suiveur | −1,17 % |
| essoufflement + suiveur | −1,19 % |
| partiel | −0,98 % |
| 24 h | −0,25 % |
| 96 h | −0,02 % |

Le résultat se dégrade avec les sorties précoces. Il redevient presque nul avec une détention longue, sans gain
démontré.

### Montant adapté au risque (portefeuille fictif de 500 €, simulation chronologique, une position par marché)

| Stratégie / jeu | 10 % fixe | perte au stop 1 % | adaptatif (garde mutualisée ≥ 80 %) |
|---|---|---|---|
| R0, TEST_A | 143,48 € (baisse max 79 %) | 218,26 € (66 %) | 481,91 € (14 positions) |
| R0, TEST_B | 181,28 € (71 %) | 207,44 € (63 %) | 479,58 € (31 positions) |
| Sélection, TEST_A | 377,80 € (39 %) | 411,40 € (31 %) | 500,00 € (0 position) |
| Sélection, TEST_B | 207,13 € (61 %) | 278,47 € (47 %) | 503,10 € (15 positions) |
| Sélection, DEV (déjà vu) | 704,30 € | 690,90 € | 481,99 € |

Dimensionner le montant selon le risque réduit la pire perte par position, qui reste sous 5,51 € contre 14 €
environ. Il réduit aussi les baisses maximales. Mais **aucun dimensionnement ne transforme une espérance négative en
gain**. La seule façon de préserver les 500 € avec ces signaux est de ne pas les acheter.

## 7. La garde statistique : pourquoi Rebound reste bloqué, et faut-il la changer ?

Walk-forward : chaque décision n'utilise que les positions déjà clôturées.

- **Cause du blocage.** Rebound ne se déclenche qu'environ **10,3 fois par an et par marché**. Sur les 3 000 h
  (125 jours) de la garde du moteur, un marché compte au mieux **4 cycles** (médiane DEV), **16 au maximum**. Les
  20 cycles exigés ne sont jamais atteints : 0 % des signaux sur DEV.
- **Même avec assez de cycles, le seuil serait hors d'atteinte.** Le seuil t ≥ 3,8 corrige les tests multiples sur
  stratégies × marchés. Avec l'espérance et la dispersion observées sur DEV, il faudrait **4 460 cycles sur un même
  marché**, soit environ 430 ans de signaux. Le blocage n'est pas un réglage trop sévère. Il traduit le fait qu'un
  avantage de +0,45 % noyé dans une dispersion d’environ 8 % par position ne peut pas être démontré sur un seul
  marché.
- **Validation spécifique testée** : loi commune hiérarchique entre marchés, sur toute la volatilité ou par classe
  de volatilité comparable, a posteriori ≥ 90 % ou ≥ 80 %.

  | Garde | DEV | TEST_A | TEST_B |
  |---|---|---|---|
  | mutualisée ≥ 80 % (R0) | 7 positions, +1,10 % | 14, **−6,22 %** | 31, **−2,60 %** |
  | par classe de volatilité ≥ 90 % (R0) | 64, +1,67 % | 3, −2,94 % | 20, −2,21 % |
  | mutualisée (sélection) | 76-79, +0,3 à +0,5 % | 0 | 10-15, −1,2 à −1,6 % |

  La mutualisation accepte donc des positions **perdantes** dès que l'on quitte la période de conception. Elle
  ouvre surtout après une série de rebonds réussis, juste avant que le régime ne change.
- **Décision.** La garde actuelle est **conservée sans modification** : ni seuil, ni 20 cycles, ni t ne changent. Le
  mode expérimental du patch 25 reste désactivé et soumis à la validation du laboratoire. Aucune validation
  spécifique à Rebound n'est proposée : sur les données inédites, elle n'aurait laissé passer que des pertes.
  « Ne pas bloquer inutilement » est respecté au sens où **aucune opportunité statistiquement intéressante n'a été
  trouvée** sur ces données.

## 8. Intégration au moteur fictif

**Non faite, volontairement.** Aucune variante ne satisfait le critère pré-enregistré. Le module
`backend/strategies/rebond.py` est un module de laboratoire :
- il n'est importé ni par le moteur, ni par le registre, ni par l'API ;
- aucune configuration n'est modifiée ;
- aucun achat n'est créé.

La garde, le risque automatique, les 500 € fictifs et tout l'historique d'apprentissage sont intacts.

Une piste reste ouverte, mais elle n'est pas démontrée : les détentions plus longues (96 h) sur chute profonde ont été
positives sur TEST_A (RF : +1,69 %, n = 342, t < 1), mais négatives sur TEST_B. Elle ne justifie qu'une **observation
prospective sans achat**, par exemple une journalisation des signaux, si le propriétaire le souhaite. Elle ne
justifie pas une intégration.

## 9. Biais vérifiés et limites

**Biais contrôlés :**
- **Sur-apprentissage** : sélection sur DEV seulement, évaluation unique, Sharpe dégonflé, PBO. La sélection s'est
  bien effondrée hors échantillon ; le protocole a fonctionné.
- **Contamination** : la période « inédite » du patch 25 est traitée comme vue. TEST_A s'arrête au 2024-12-07, avant
  toute donnée exploitée auparavant.
- **Survivance** : les 30 marchés ont été choisis sur leur volume actuel. TEST_B la met en évidence : sur la même
  période 2025-2026, ces marchés gagnent alors que les 50 autres perdent. Les 50 marchés de TEST_B sont eux aussi
  choisis sur leur volume actuel, ce qui joue plutôt en faveur de Rebound. Le résultat négatif n'en est que plus
  net.
- **Coûts** : l'écart est estimé pour chaque marché et majoré si besoin. Avec des coûts dégradés, tout est encore plus
  négatif.
- **Corrélation** : les erreurs sont regroupées par jour et le bootstrap tire des semaines. Les t naïfs seraient plus
  flatteurs.
- **Causalité** : les tests vérifient qu'un futur modifié ne change aucun signal passé, pour chacune des
  11 variantes.

**Limites :**
- Horizons 1, 5 et 10 min : ils ne servent qu'au moment d'entrée. Les signaux eux-mêmes sur 1 min et 5 min n'ont pas
  été étudiés sur des années : volumes de données trop lourds, et l'étude d'entrée ne montre aucun gain à exploiter.
- R15 sur l'historique ancien : le téléchargement 15 min antérieur à 2024-12 a été interrompu pour tenir les délais
  (1 marché seulement). Sur DEV, R15 est nul : −0,04 %, n = 887.
- **Aucun résultat ne garantit l'avenir.** Ces chiffres sont des simulations historiques sur données réelles, pas une
  promesse de rentabilité.

## 10. Vérifications, CI, Docker

| Vérification | Résultat |
|---|---|
| Suite Python complète | **1 684 réussis**, 1 ignoré, 1 échec attendu (xfail), 0 échec |
| Nouveaux tests `tests/test_patch26_rebond.py` | 24 réussis (identité avec l'origine, causalité ×11, pré-enregistrement, écart Abdi-Ranaldo, t regroupé, PBO, portefeuille) |
| Analyse statique | ruff propre, mypy propre (161 fichiers) |
| GitHub Actions bloqué (patch 25) | **Résolu.** Les vérifications Docker et PWA testaient encore les profils manuels supprimés au patch 25 (4 échecs). Elles vérifient maintenant la gestion automatique (refus 410 des profils, refus 409 du mode expérimental sans validation du laboratoire). Sur le commit `5132f21` : `nelyqor-deploy-check` réussi, `nelyqor-trading` réussi. |
| Reproduction | `.github/workflows/nelyqor-etude-patch26.yml` (déclenchement manuel ou à la poussée) ; résultats bruts dans `reports/patch26/etude_patch26.json` et `.txt` |

Commande de reproduction locale :

```
python scripts/etude_patch26.py --dev DIR_DEV --ancien DIR_ANCIEN --autres DIR_AUTRES \
  --marches-vus "<30 marchés>" --marches-autres "<50 marchés>" --timing --out reports/patch26
```

## 11. Fichiers

- `backend/strategies/rebond.py` : variantes pré-enregistrées, caractéristiques causales, estimation de l'écart (laboratoire, inactif).
- `scripts/etude_patch26.py` : étude complète (sélection, évaluation inédite, robustesse, gardes, portefeuille, discrimination, entrée en 1 min).
- `tests/test_patch26_rebond.py` : tests.
- `.github/workflows/nelyqor-etude-patch26.yml` : reproduction en CI.
- `reports/patch26/` : résultats chiffrés.
- Aucun fichier gelé modifié (`base.py`, `research/*`, `events/*`, etc.).

## 12. Décision demandée au propriétaire

1. Prendre acte que Rebound et ses 76 autres configurations n'ont **pas d'avantage démontré** sur données inédites,
   et laisser la garde et le moteur **inchangés** (recommandé).
2. Optionnel : autoriser une observation prospective des signaux RF à 96 h, **sans achat**.
3. Fusion des branches des patchs 25 et 26 : uniquement sur votre autorisation explicite.

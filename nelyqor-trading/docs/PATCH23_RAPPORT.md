# PATCH 23 — Corrections complémentaires avant le nouveau départ à 500 €

Statut : **développé et testé, non fusionné, non déployé**.

- Aucune réinitialisation n'a été effectuée.
- Le trading réel reste désactivé.
- Aucun seuil, aucune stratégie active et aucune protection financière n'a été modifié.
- Les nouveautés touchant aux décisions sont des **observations** (laboratoire).

## 1. Analyse des bougies et réactivité

### Constat dans le code

| Élément | Unité réellement utilisée |
|---|---|
| Décisions d'achat (`DecisionEngine.evaluate_entry`) | bougies **1 h** uniquement |
| Décisions de vente (`evaluate_exit`) | bougies **1 h** uniquement |
| Stops simulés natifs | déclenchés **dans l'heure**, au prix courant |
| Horizons courts (`strategies/horizons.py`, boucle 1 s, `observation_horizons`) | **observation seulement** |

La boucle de décision tourne toutes les 60 s. Les signaux, eux, ne changent qu'à la clôture horaire : le cache des cycles est indexé par la dernière bougie 1 h clôturée.

### Étude de laboratoire sur données réelles Bitvavo

Script `scripts/etude_intrahoraire.py`, workflow `nelyqor-etude-intrahoraire`, exécution du 7 décembre 2026 (succès).

**Données téléchargées** (8 marchés : BTC, ETH, SOL, XRP, ADA, DOGE, LINK, AVAX) :

| Unité | Profondeur | Volume par marché |
|---|---|---|
| 1 h | 400 jours | environ 9 590 bougies |
| 30 min | 120 jours | environ 5 750 bougies |
| 15 min | 120 jours | environ 11 500 bougies |
| 5 min | 60 jours | environ 17 000 bougies |
| 1 min | 21 jours | 13 600 à 30 100 bougies |

Les bougies de 10 min sont agrégées depuis celles de 5 min, en groupes complets uniquement.

**Protocole :**

- mêmes 6 stratégies actives et mêmes paramètres que le moteur ;
- exécution réaliste : latence d'une bougie, frais preneur 0,25 % par ordre, demi-écart 0,10 %, glissement 0,10 % ;
- **causalité** : bougies courtes clôturées seulement ; une bougie 1 h / 4 h / 24 h n'est utilisée qu'après sa clôture ;
- deux variantes : signal seul, ou signal filtré par la tendance (clôture > moyenne exponentielle 20) en 1 h, 4 h **et** 24 h ;
- validation chronologique : 60 % des jours pour choisir (borne basse moyenne − 1 erreur type > 0, au moins 30 positions), 40 % suivants pour juger.

**Résultat** : les **72 configurations** donnent une espérance nette **négative** après coûts.

- En 1, 5, 10, 15 et 30 min : environ −0,85 % à −1,3 % par position. Le t de Student est très négatif (jusqu'à −100 en 1 min), donc ce n'est pas un hasard d'échantillon.
- Le filtre de tendance 1 h / 4 h / 24 h réduit fortement le nombre de positions sans rendre l'espérance positive.
- **Aucune configuration n'est retenue** par la période de choix.

| Unité | Exemple (momentum, signal seul) — période de jugement |
|---|---|
| 1 min | 1 028 positions, −0,903 % par position |
| 5 min | 718 positions, −0,958 % |
| 15 min | 454 positions, −0,968 % |
| 30 min | 207 positions, −1,101 % |
| 1 h | 438 positions, −0,691 % |

**Lecture :**

- Le coût d'un aller-retour (environ 0,7 % avec frais, écart et glissement) dépasse le mouvement moyen capté sur 1 à 30 min.
- Ces stratégies ont été conçues pour l'horaire. Les appliquer telles quelles à des bougies courtes multiplie les entrées sans améliorer leur qualité.
- Limite : sur 1 min, Bitvavo omet les minutes sans échange, d'où des trous (jusqu'à 16 650 pour DOGE). Les résultats 1 min sont donc indicatifs.

**Décision : rien n'est activé.** Le moteur continue de décider sur bougies 1 h clôturées.

Tester des stratégies conçues pour l'intrahoraire serait un nouveau chantier de laboratoire. Il ne pourrait passer en simulation qu'avec votre autorisation, après une validation hors échantillon positive.

## 2. Absence d'achats : k = 1 du mode agressif et seuil 3,95

Le seuil statistique réellement appliqué est le plus élevé de deux valeurs (`decision.py`) :

```
seuil_t = max(k du profil, seuil corrigé des tests multiples)
seuil corrigé = quantile normal de 1 − 0,10 / (stratégies × marchés surveillés)
```

| Stratégies × marchés | Hypothèses m | Seuil corrigé |
|---|---|---|
| 6 × 434 (surveillés, cas actuel) | 2 604 | **3,95** |
| 6 × 171 (éligibles, information) | 1 026 | 3,73 |
| 6 × 40 | 240 | 3,34 |

Avec 434 marchés, **le k = 1 du profil agressif n'a aucun effet sur l'exigence statistique**. C'est voulu :

- le profil règle la taille, la réserve et le risque, jamais le niveau de preuve ;
- avec k = 1, un signal **sans aucun avantage** passerait le test une fois sur six (P(t ≥ 1) = 15,9 %), soit environ 5 faux signaux par cycle sur 31 ;
- avec 3,95, la probabilité est de 0,004 %.

Le seuil **n'a pas été modifié**. Le seuil effectif est désormais publié et affiché dans le profil (« Seuil t réellement appliqué »), avec son explication.

**Pour information (laboratoire, non appliqué).** Compter m sur les seuls marchés éligibles abaisserait le seuil à 3,73. La méthode resterait statistiquement défendable, car seuls les marchés éligibles sont réellement testés. Mais ce serait un changement de protection financière : il nécessite votre décision explicite.

### Ordre des refus dans `evaluate_entry`

1. configuration non renouvelée depuis le dernier achat de la stratégie ;
2. moins de 20 cycles complets passés ;
3. espérance nette ≤ 0 après frais ;
4. t < seuil effectif (3,95) ;
5. profil : régime baissier ou risque au-delà du profil ;
6. puis dimensionnement, budget de risque, comparateur, minimums, garde-fou et filtre des baleines.

## 3. Suivi expérimental des signaux refusés

Nouveau module `backend/analyse/refus_suivi.py`, en observation seulement (simulation). Il n'a aucun effet sur les décisions.

**Enregistré pour chaque signal refusé :**

- marché, date et heure ;
- prix d'achat disponible (meilleure offre de vente) ;
- stratégie ;
- indicateurs connus à la décision : t, seuil, espérance nette, écart type, nombre de cycles, coût aller-retour, écart de prix, régime, risque ;
- motif et raison exacte.

**Ensuite :**

- **Relevés** : prix de vente disponible (meilleure offre d'achat) à **5, 15, 30, 60 et 240 min**. Chaque prix est relevé au moment où il est observé, jamais reconstitué. Un horizon manqué (moteur arrêté) reste « non observé ».
- **Résultat hypothétique** : `vente × (1 − 0,1 %) × (1 − frais) / (achat × (1 + 0,1 %) × (1 + frais)) − 1`. L'écart de prix est compris.
- **Classement** à 240 min : **bon refus** (net ≤ 0) ou **opportunité potentiellement manquée** (net > 0). Cumul par motif : part manquée et résultat moyen par horizon.
- **Bornes** : un signal n'est compté qu'une fois par bougie (pas à chaque minute). Au plus 600 signaux détaillés sont gardés ; le cumul par motif est conservé.
- **Accès** : API `/api/robot/refus` et carte « Suivi expérimental des refus » (onglet Stratégies).

Il s'agit d'une sortie à horizon fixe, sans stop : ce n'est pas le résultat qu'aurait eu la stratégie. Le suivi sert à juger les **motifs** (par exemple « le seuil 3,95 fait-il manquer des gains après frais ? ») sur un cumul suffisant, pas des signaux isolés.

## 4. Fin de « Autre motif »

**Cause :** les fragments de classement dataient d'avant les Patchs 15 à 21. Les textes actuels du moteur ne les contenaient plus, d'où leur regroupement sous « Autre motif » :

- « cycles complets passés » ;
- « espérance nette du cycle complet négative » ;
- « avantage net non démontré » ;
- « configuration non renouvelée » ;
- « préfère rester en euros » ;
- « au-dessus du budget de risque » ;
- textes du garde-fou ; etc.

**Catégories des refus :**

- rentabilité insuffisante ;
- seuil statistique ;
- historique insuffisant ;
- risque ;
- exposition ;
- trésorerie ;
- montant minimum ;
- liquidité ;
- frais et exécution ;
- frais ;
- données ;
- filtre ;
- profil ;
- régime ;
- renouvellement ;
- état du robot.

**Garanties :**

- **31 textes réels** du moteur sont testés, chacun avec sa catégorie ; aucun ne tombe en « autre ».
- Les raisons informatives (montant réduit, montant porté au minimum) ne sont jamais retenues comme motif.
- Un texte inconnu est affiché **tel quel** (« Autre condition : … »), jamais résumé en « Autre motif ».

### Pourquoi 171 cryptomonnaies sur 434

Seuls les marchés éligibles sont analysés. Les causes de non-éligibilité (`check_eligibility` et moteur) sont maintenant décomptées par **cause principale**, avec le nombre total de marchés touchés par chaque cause. L'affichage se trouve dans l'onglet Stratégies (« Pourquoi les autres ne sont pas analysés »).

| Cause | Seuil |
|---|---|
| Volume sur 24 h sous le minimum | 50 000 € |
| Écart achat/vente trop large | 80 points de base (0,8 %) |
| Données périmées, horodatage incohérent, bougies en retard | 15 s |
| Carnet indisponible ou croisé ; flux WebSocket désynchronisé | — |
| Anomalie, marché suspendu, cotation hors euro | — |
| Analyse ou gestion de position en échec ce cycle | — |

Le décompte réel par cause s'affichera dès le premier cycle après déploiement. L'API publique de Bitvavo n'était pas joignable depuis l'environnement de développement pour le chiffrer ici.

D'après la structure du marché, la majorité des exclusions vient du volume sur 24 h et de l'écart de prix des petites cryptomonnaies. Ce sont des protections de liquidité : elles n'ont **pas** été modifiées.

## 5. Incohérences financières

| Affiché | Origine établie | Correction |
|---|---|---|
| Capital initial 500 € | capital de départ **+ apports** (100 € + 400 € avant le Patch 22) | « Capital engagé : 500 € (départ 100 € + apports 400 €) » |
| Capital actuel 470,89 € | valorisation `/api/portefeuilles` | même valorisation partout |
| Variation −29,11 € | `/api/portefeuilles`, calculée à un instant | prise dans **la même réponse** que le résultat total |
| Résultat total −29,41 € | `/api/portfolio`, autre requête, autre instant, cours différents (écart 0,30 €) | identique à la variation |
| Rendement +2,17 % | rendement pondéré des **2 000 derniers instantanés** (environ 33 h) | **deux rendements nommés**, sur tout l'historique |

**Nouveaux calculs :**

- **Rendement simple depuis le départ** = résultat ÷ capital engagé (ici −29,11 / 500 = **−5,82 %**).
- **Rendement pondéré dans le temps** :
  - couvre **tout** l'historique : dernier instantané de chaque heure, plus ceux qui encadrent chaque apport ;
  - se termine par la valorisation affichée ;
  - neutralise les apports ;
  - un apport plus récent que le dernier instantané n'est jamais compté comme un gain.
- Définitions publiées par l'API (`definitions`) et rappelées sous les montants ; source de la valorisation indiquée (instantané du moteur ou recalcul).

Tests : `tests/test_patch23_finances.py` reproduit 500 € / 470,89 € / −29,11 €, l'ancien +2,17 % sur 33 h et le nouveau calcul.

**Limite connue :** la courbe du capital reste construite à partir des instantanés réels du moteur (aucun point inventé). Son dernier point peut donc précéder d'au plus une minute la valorisation recalculée affichée au-dessus.

## 6. Apprentissage : pertes « normales » et réévaluation

**Constat :** une perte est « normale » si son écart à l'espérance annoncée reste au-dessus de −2 écarts-types. Avec la forte dispersion des cryptomonnaies, presque toute perte isolée l'est. Ainsi, 155 pertes sur 200 peuvent être « normales » une à une alors que l'ensemble révèle une espérance négative.

**Ajout** : réévaluation statistique par stratégie sur **toutes** les transactions terminées (`retour.reevaluation`).

**Indicateurs :**

- fréquence des gains, gain moyen, perte moyenne ;
- part des frais, résultat net ;
- espérance nette réalisée, son erreur type et son t ;
- écart à l'espérance annoncée lors des achats ;
- plus longue série de pertes, avec sa **probabilité exacte** si les transactions étaient indépendantes.

**Déclencheurs** de « réévaluation recommandée » (au moins 10 transactions) :

- espérance réalisée négative avec t ≤ −2 ;
- résultats inférieurs à l'annonce de 2 erreurs types ou plus ;
- série de 4 pertes ou plus de probabilité inférieure à 5 %.

**Aucune stratégie n'est modifiée automatiquement.** Le signalement apparaît dans les leçons et dans « Réévaluation statistique par stratégie » (onglet Stratégies). Toute modification exige votre validation et une confirmation hors échantillon au laboratoire.

## 7. Préparation du nouveau départ (non appliqué)

**Conservé lors de `mise_a_jour.sh --appliquer --nouveau-depart` :**

- Patch 22 inchangé : sauvegarde chiffrée vérifiée, archive SQLite intégrale (transactions, ordres, décisions, connaissances), remise à zéro unique, double verrou.
- **Nouveau** — le bilan de la période qui s'achève est calculé dans la même transaction, **avant** toute suppression, puis conservé sous `performances_avant_depart`. Il comprend : capital engagé, capital final, résultat, rendement simple, frais, exécutions, achats, ventes, retour d'expérience et réévaluation.
- L'écran Capital l'affiche dans une carte « Période précédente », jamais additionnée à la nouvelle.
- **Nouveau** — les journaux du moteur et de l'API (`docker compose logs`) sont enregistrés dans `/var/lib/nelyqor/journaux-avant-<id>-<date>.log.gz` **avant** l'arrêt et la recréation des conteneurs. Docker les effacerait sinon.
- Le suivi des refus et l'apprentissage persistant sont des connaissances du laboratoire : ils sont conservés.

## 8. Performances (CPU, mémoire, réseau)

Mesure `scripts/mesure_moteur.py --marches 434 --cycles 3` (434 marchés synthétiques, même machine), sur `main` avant ce patch (1a8f86d) puis avec le patch :

| Mesure | Avant | Après |
|---|---|---|
| Cycle de décision (3 cycles) | 1,67 / 1,32 / 1,29 s | 1,49 / 1,43 / 1,58 s |
| Cycle rapide (médiane / maximum) | 0,026 / 0,104 s | 0,030 / 0,091 s |
| Blocage maximal de la boucle asyncio | 0,51 s | 0,59 s |
| Mémoire résidente | 149,0 Mo | 148,4 Mo |
| Vigie « données périmées » | 0/5 | 0/5 |

Les écarts sont de l'ordre du bruit de mesure ; l'empreinte mémoire est inchangée.

Écriture du suivi des refus : un état JSON borné (au plus 600 signaux) une fois par cycle de décision, soit une fois par minute.

**Réseau :**

- aucun appel réseau supplémentaire ;
- le suivi des refus utilise les meilleurs prix déjà reçus par le flux en direct ;
- les requêtes de l'accueil sont inchangées : le résultat est simplement pris dans la réponse déjà chargée.

## 9. Tests et intégration continue

| Fichier | Contenu |
|---|---|
| `tests/test_patch23_refus.py` (41 tests) | catégories des 31 textes réels, raisons informatives, texte inconnu, causes de non-éligibilité, suivi des refus (dédoublonnage, absence de données futures, frais, hors délai, stockage borné), seuil effectif publié par le moteur |
| `tests/test_patch23_finances.py` | reproduction des chiffres observés, cohérence des deux API, apport récent neutralisé, libellés |
| `tests/test_patch23_apprentissage.py` | probabilité exacte des séries (contrôle Monte-Carlo), 155 pertes normales sur 200, stratégie rentable, série improbable, publication sans modification |
| `tests/test_patch23_depart.py` | anciennes performances calculées avant suppression, affichage séparé, capital par défaut |
| `tests/test_patch22_nouveau_depart.py` | étendu : journaux conservés avant l'arrêt |

Les résultats complets de la suite locale, de ruff, de mypy et de l'intégration continue figurent dans le compte rendu final.

## Ce qui reste soumis à votre décision

1. Fusion de ce patch dans `main`.
2. Déploiement sur le VPS avec `--nouveau-depart` (réinitialisation unique à 500 €).
3. Éventuellement : compter le seuil des tests multiples sur les marchés **éligibles** (3,73 au lieu de 3,95). Ce serait un changement de protection financière, **non appliqué**.
4. Éventuellement : un chantier de laboratoire sur des stratégies conçues pour l'intrahoraire. Les stratégies actuelles appliquées aux bougies courtes sont nettement perdantes.

# PATCH 20 (complément) — Stratégies professionnelles et microstructure du marché

Statut : **laboratoire uniquement, pour revue**. Les 8 stratégies sont **expérimentales et désactivées par défaut** (`ACTIVES_PAR_DEFAUT = False`), absentes de `build_strategies`, jamais lues par le moteur. Aucune stratégie active n'est modifiée. Le trading réel reste désactivé. Rien n'est fusionné ni mis en service.

## 0. Point de départ et prérequis manquant

- Base : branche `claude/new-session-cv44ga` (Patch 19, **non encore fusionné**, PR #18) : le Patch 20 réutilise le simulateur et l'étude du Patch 19. Les deux sont donc dans la même PR.
- **Le module de « surveillance des baleines et des gros traders » n'existe pas dans le dépôt** (aucune occurrence de code ; il n'a pas été livré dans cette branche ni sur `main`). Le croisement demandé avec ce module **n'a pas pu être réalisé**. À la place, l'étude utilise une approximation mesurable : les **grosses transactions publiques réelles** de Bitvavo (≥ 99,5e centile des montants en euros des 7 jours précédents, seuil causal). Ce n'est pas une identification de baleines (aucune identité, aucun portefeuille).

## 1. Audit des stratégies existantes (avant création)

| Existant | Rôle / état | Recoupement avec les 8 approches |
|---|---|---|
| `base.py` : momentum, breakout, mean_reversion, trend_following, swing, rebound | **actives** dans le moteur (6 stratégies, filtre t ≥ 3,95) | breakout ≈ cassure sans retest ; mean_reversion (z-score + ADX + régime latéral) ≈ retour à la moyenne |
| `court_terme.py` (Patch 5) : rebond_confirme, repli_haussier, fausse_cassure, cassure_volume | candidates, hors moteur | fausse_cassure ≈ **liquidity sweep sans confirmation de structure** ; cassure_volume ≈ cassure **sans retest** ; repli_haussier ≈ repli en tendance (RSI, pas VWAP) |
| `horizons.py` (Patch 15) : 9 règles court / moyen / long | observation | moyen_retour_moyenne_range ≈ retour à la moyenne en range ; court_volume_soutenu utilise une VWAP 24 h glissante |
| `anticipation.py`, `adaptative.py`, `adaptatif_direct.py` (Patch 14) | observation, transactions à la seconde | pression acheteuse, cadence : proches du flux d'ordres, mais en direct uniquement |
| `bollinger.py` (Patch 19) | expérimental, désactivé | **opposé** au retour à la moyenne (achète la cassure HAUTE) |
| `models/regime.py` (gelé) | haussier, baissier, latéral, volatil, anomalie | pas de régime « compression » : ajouté dans `regime_pro.py` sans toucher au fichier gelé |

Les recoupements sont **mesurés** sur données réelles par l'étude (§5, « Doublons »). Aucune stratégie existante n'a été modifiée ni supprimée.

## 2. Ce qui a été ajouté

| Fichier | Contenu |
|---|---|
| `backend/strategies/pro.py` | 8 stratégies, conditions d'entrée / sortie / invalidation documentées dans l'en-tête ; stop STRUCTUREL ; sélection par régime PRÉ-ENREGISTRÉE ; outils : profil de volume, flux des transactions, écart de paire, séances avec changements d'heure |
| `backend/models/regime_pro.py` | régime causal : haussier, baissier, consolidation, compression, volatilité excessive, indéterminé |
| `backend/strategies/cycle.py` | `stop_mode="signal"` : stop fourni par la stratégie, borné 0,5–5 ATR sous la clôture ; **règle du moteur inchangée** (test) |
| `scripts/etude_patch20.py`, `.github/workflows/nelyqor-etude-patch20.yml` | étude comparative sur données réelles (CI) |
| `reports/patch20/preenregistrement.json` | gel des règles (date, empreintes SHA-256, sélection, grilles) pour l'évaluation **prospective** |
| `tests/test_patch20.py` | 21 tests (§6) |

### Conditions (résumé ; détail dans l'en-tête de `pro.py`)

| # | Stratégie | Entrée | Sortie / invalidation | Stop |
|---|---|---|---|---|
| 1 | break_retest | résistance H1/H4/jour (bougies clôturées) cassée par 2 clôtures + volume ; retest ≤ 0,25 ATR puis bougie de rejet | clôture < niveau − 0,5 ATR | min(retest, niveau) − 0,25 ATR |
| 2 | liquidity_sweep | plus bas sous le creux de référence, réintégration, puis clôture au-dessus du plus haut de structure (changement de structure) | 2 clôtures sous le creux réintégré | sous le balayage − 0,25 ATR |
| 3 | vwap_pullback | tendance H1 (EMA 50 > 200) et prix au-dessus du VWAP du jour ; repli contrôlé vers le VWAP ; reprise avec volume | 2 clôtures sous le VWAP | bas du repli − 0,25 ATR |
| 4 | opening_range | plages Asie / Europe / États-Unis (heure locale, changements d'heure) ; plage comprimée ; première clôture au-dessus avec volume | clôture < milieu de plage | bas de plage |
| 5 | volume_profile | rejet de la VAL (zone de valeur 70 %) ; variantes flux réel : delta > 0, CVD montant, absorption ; grosses transactions nettes acheteuses | clôture ≥ POC ou 2 clôtures < VAL − 0,5 ATR | plus bas − 0,25 ATR |
| 6 | mean_reversion_pro | range identifié (ADX H1 < 20, largeur Bollinger entre 20e et 80e centiles, pente faible) ; Bollinger ET Keltner basses franchies, RSI < 30 ; clôture suivante en hausse | retour à la SMA 20 ; **protection tendance** ADX H1 > 30 | 3 plus bas − 0,5 ATR |
| 7 | momentum_squeeze | Bollinger dans Keltner ≥ 6 bougies, sortie de compression, cassure du haut de compression avec volume | clôture < EMA 20 (ou suiveur de volatilité) | bas de compression − 0,25 ATR |
| 8 | paires | β, α, ADF et z estimés sur 30 jours PASSÉS ; cointégration ADF ≤ −3, corrélation ≥ 0,6 ; z < −2 → achat de A seulement | z > −0,5 ou **rupture** (corrélation < 0,4, cointégration perdue, z < −4) | 3 ATR |

Achat au comptant seulement. La variante **longue/courte des paires est théorique** (vente à découvert, coûts d'emprunt non modélisés) : calculée à part, jamais exécutable.

### Sélection par régime (pré-enregistrée avant toute mesure)

| Régime | Stratégies autorisées |
|---|---|
| haussier | break_retest, vwap_pullback, momentum_squeeze, opening_range |
| compression | momentum_squeeze, opening_range, break_retest |
| consolidation | mean_reversion_pro, liquidity_sweep, volume_profile, paires |
| baissier, volatilité excessive, indéterminé | **aucune (rester en euros)** |

## 3. Protocole de validation

| Élément | Valeur |
|---|---|
| Données | API **publique** Bitvavo : bougies 15 min (≈ 69 800 par marché) et 1 h, **24 marchés EUR**, du 06/12/2024 au 06/12/2026 ; transactions réelles de 8 marchés du 15/11 au 06/12/2026 (BTC 1,73 M, SOL 408 k, ETH 359 k, XRP 339 k, ADA 223 k, LINK 92 k, DOGE 59 k, BCH 24 k) ; aucun carnet historique |
| Lacunes | bougies 15 min absentes jamais interpolées (ex. BTC 18, DOGE 354, LTC 1158, DOT 2452) ; trou → entrée indéterminée |
| Séparation | date unique **18/02/2026 13:00 UTC** : calibration avant, **validation après (≈ 9,5 mois)** |
| Réglage | petite grille par stratégie (2 à 3 valeurs, `GRILLE`), choix sur la calibration seulement ; résultat jugé en validation |
| Exécution | signal à la clôture, **ouverture suivante** (latence 15 min) ; frais preneur 0,25 % ; demi-écart 0,10 % et glissement 0,10 % par ordre ; stop structurel borné 0,5–5 ATR ; stop d'abord dans une bougie ambiguë ; saut d'ouverture sous le stop exécuté à l'ouverture |
| Robustesse | conditions dégradées : frais × 1,6, écart et glissement × 3, latence + 1 bougie |
| Portefeuille | 1 000 €, minimum d'ordre 5 € (minimum protégeable), une position par marché, exposition ≤ 90 %, position ≤ 35 % ; notionnel 10 % et **risque comparable** (0,5 % du capital au stop) |
| Indépendance | trades ET journées distinctes ; IC 90 % par bootstrap des **journées** ; < 100 signalé |
| Biais rétrospectif | tests de causalité (§6) : les signaux jusqu'à t sont identiques quand les données après t sont retirées, pour chaque stratégie, le régime et les unités supérieures |
| Prospectif | règles figées le **06/12/2026 23:22 UTC** (`preenregistrement.json`, empreintes SHA-256 vérifiées par un test) ; les signaux postérieurs sont évalués à part : **0 à ce jour** (aucun temps réel écoulé) ; exécution hebdomadaire prévue une fois le fichier sur la branche par défaut |
| Références | robot actuel (A1 = ses 6 stratégies, tous signaux ; A2 = avec son filtre statistique t ≥ 3,95), liquidités, achat-conservation (panier équipondéré des 24 marchés et BTC seul, frais compris) |
| Exécution CI | run `47715886545` (commit `fe44b6a`), 149 s de calcul |

## 4. Résultats

**Conclusion principale : aucune des 8 stratégies, aucune combinaison et aucune variante n'a d'espérance positive après frais en validation.** Tous les intervalles de confiance à 90 % sont sous zéro, sauf trois échantillons trop petits (break_retest filtré par régime, paires filtrées par régime : borne haute à peine au-dessus de 0). Les espérances par trade (−0,63 % à −1,24 %) sont du même ordre que le coût aller-retour (≈ 0,9 %) : ces signaux n'apportent pas d'avantage mesurable au-delà des coûts sur des unités 15 min et 1 h.

### 4.1 Chaque stratégie seule (validation, paramètres choisis en calibration)

| Stratégie | Trades | Journées | ≥ 100 | Espérance nette | IC 90 % | Gagnants | Faux signaux | Risque comparable : rendement / perte max | Notionnel : rendement / perte max | Calibration |
|---|---|---|---|---|---|---|---|---|---|---|
| break_retest (niveau jour) | 131 | 72 | **non** | −0,66 % | −1,22 … −0,03 % | 14 % | 50 % | −22,5 % / −23,9 % | −8,4 % / −8,9 % | 173 / −0,51 % |
| liquidity_sweep | 1951 | 258 | oui | −0,90 % | −1,10 … −0,69 % | 26 % | 44 % | −92,7 % / −92,8 % | −80,4 % / −80,8 % | 3238 / −1,07 % |
| vwap_pullback | 1555 | 239 | oui | −0,86 % | −1,03 … −0,68 % | 17 % | 54 % | −91,5 % / −91,5 % | −71,0 % / −71,0 % | 2109 / −0,98 % |
| opening_range | 1121 | 189 | oui | −0,96 % | −1,09 … −0,81 % | 16 % | 57 % | −86,9 % / −86,9 % | −65,0 % / −65,0 % | 1623 / −1,00 % |
| volume_profile | 10 426 | 292 | oui | −0,89 % | −0,91 … −0,86 % | 13 % | 76 % | −98,6 % / −98,6 % | −95,0 % / −95,0 % | 16 634 / −0,91 % |
| mean_reversion_pro | 59 | 41 | **non** | −0,95 % | −1,15 … −0,74 % | 19 % | 76 % | −15,1 % / −15,6 % | −5,4 % / −5,7 % | 119 / −0,85 % |
| momentum_squeeze | 653 | 228 | oui | −0,89 % | −1,03 … −0,74 % | 15 % | 60 % | −69,8 % / −70,2 % | −44,0 % / −44,4 % | 873 / −0,94 % |
| paires (jambe acheteuse) | 435 | 146 | oui | −1,24 % | −1,62 … −0,86 % | 28 % | 34 % | −42,2 % / −42,7 % | −32,6 % / −33,5 % | 681 / −0,57 % |

« Faux signaux » = trades jamais passés en gain net, même un instant. Sorties au stop suivies d'un rebond de +1 ATR dans les 24 h : 73 à 88 % selon la stratégie, signe de stops structurels proches du bruit en 15 min.

**Conditions dégradées** : l'espérance double environ (−1,86 % à −2,42 % par trade) ; aucune stratégie ne résiste.

### 4.2 Sélection par régime et combinaisons (validation)

| Variante | Trades | Espérance | IC 90 % | Risque comparable : rendement / perte max | Notionnel : rendement / perte max |
|---|---|---|---|---|---|
| Sélection par régime (pré-enregistrée) | 4495 | −0,91 % | −0,98 … −0,82 % | −98,6 % / −98,6 % | −95,0 % / −95,0 % |
| Toutes simultanément | 16 331 | −0,90 % | −0,95 … −0,85 % | −98,6 % / −98,6 % | −95,0 % / −95,0 % |
| Sélection + unités supérieures (H4, jour) | 1694 | −0,79 % | −0,93 … −0,63 % | −94,4 % / −94,4 % | −69,8 % / −69,8 % |
| Meilleure stratégie isolée filtrée par régime : momentum_squeeze | 266 | −0,69 % | −0,94 … −0,45 % | −36,6 % / −36,6 % | −16,9 % / −16,9 % |
| vwap_pullback filtrée par régime | 772 | −0,71 % | −0,92 … −0,48 % | −70,1 % / −70,2 % | −41,9 % / −42,0 % |

La sélection par régime **réduit le nombre de trades** (16 331 → 4 495) et donc les frais et les pertes absolues par stratégie, mais elle **n'améliore pas l'espérance par trade**. Aucun régime n'a d'espérance positive pour aucune stratégie. Les meilleurs cas, haussier pour vwap_pullback (−0,67 %) et compression ou haussier pour squeeze (−0,69 %), restent négatifs.

### 4.3 Comparaison avec le robot actuel, les liquidités et l'achat-conservation (même période de validation)

| Référence | Rendement | Perte max |
|---|---|---|
| **Liquidités (rester en euros)** | **0,00 %** | **0,00 %** |
| Robot actuel A2 (avec son filtre statistique) | **0 trade** = 0,00 % | 0,00 % |
| Robot actuel A1 (tous ses signaux, sans filtre) | −94,9 % (risque comparable) ; espérance −0,91 %, 6 864 trades | −94,9 % |
| Achat-conservation, panier équipondéré des 24 marchés | −14,5 % | — |
| Achat-conservation BTC | −26,4 % | −50,7 % |
| Meilleure nouvelle variante (mean_reversion_pro, 59 trades, notionnel) | −5,4 % | −5,7 % |

La période de validation (février à décembre 2026) a été **baissière** : BTC −26 %, panier −15 %. Une stratégie acheteuse y est désavantagée ; la conclusion devra être revérifiée sur d'autres régimes (le prospectif le fera). Mais les espérances de la **calibration** (déc. 2024 → fév. 2026, période plus haussière) sont **elles aussi toutes négatives** (−0,51 % à −1,07 %). Le résultat ne tient donc pas seulement à la baisse.

Sur cette période, **le robot actuel, avec son filtre, n'aurait rien acheté, ce qui revient à rester en euros. Aucune nouvelle stratégie ne fait mieux.** Le filtre statistique du moteur est ici une protection, pas un défaut.

### 4.4 Paires longue/courte (théorique, non exécutable)

435 trades en validation, espérance −0,91 %, 20 % de gagnants, sans compter les coûts d'emprunt. Même sans contrainte de vente à découvert, la valeur relative n'est pas rentable après frais avec ces règles.

## 5. Doublons, flux réel et prospectif

### Doublons mesurés (données réelles, run `47757119023` ; données décalées de quelques heures, résultats quasi identiques, ex. liquidity_sweep 1946 trades, −0,89 %)

| Nouvelle stratégie | Stratégie existante | Signaux nouveaux / existants | Part des nouveaux déjà émis | Part des existants repris |
|---|---|---|---|---|
| liquidity_sweep (15 min, ± 1 h) | fausse_cassure (Patch 5) | 5492 / 2547 | 2 % | 6 % |
| break_retest (15 min, ± 4 h) | cassure_volume (Patch 5) | 318 / 750 | 20 % | 12 % |
| vwap_pullback (15 min, ± 1 h) | repli_haussier (Patch 5) | 6518 / 4642 | 1 % | 1 % |
| mean_reversion_pro (1 h, ± 3 h) | mean_reversion du **moteur** | 12 / 2273 | **100 %** | 1 % |
| mean_reversion_pro (1 h, ± 3 h) | retour à la moyenne en range (horizons) | 12 / 232 | 42 % | 2 % |
| (Bollinger patch 19) | — | — | stratégie opposée | — |

Lecture : les nouvelles stratégies sont **peu redondantes** en signaux avec l'existant, sauf mean_reversion_pro. Ses rares signaux en 1 h sont **tous** déjà émis par la mean_reversion du moteur : c'est une version plus restrictive (Keltner, RSI, range strict), pas une nouvelle source de signaux. Ne pas la conserver en double.

### Flux réel (transactions Bitvavo, 15/11 → 06/12/2026, 8 marchés)

| Variante | Trades | Journées | Espérance | IC 90 % |
|---|---|---|---|---|
| profil de volume seul (même période) | 339 | 19 | −0,90 % | −1,08 … −0,70 % |
| + delta > 0, CVD montant, absorption | 26 | 12 | −1,17 % | −1,53 … −0,75 % |
| + grosses transactions nettes acheteuses | 122 | 19 | −0,83 % | −1,10 … −0,50 % |

Trois semaines seulement : **aucune conclusion**, il y a moins de 100 occurrences et moins de 20 journées. La confirmation par le flux ne transforme pas un signal perdant en signal gagnant sur cet échantillon. La collecte doit continuer en prospectif.

### Prospectif

0 signal postérieur au gel (06/12/2026 23:22 UTC) au moment du rapport. L'évaluation hebdomadaire (`nelyqor-etude-patch20`, lundi 03:17 UTC) ne démarrera qu'une fois le fichier de préenregistrement présent sur la branche par défaut, c'est-à-dire après votre autorisation de fusion. Si une règle est modifiée, il faut un nouveau gel ; le test d'empreinte l'impose.

## 5 bis. Recommandation

- Ne **pas** activer ces stratégies, ni en simulation ni en réel : aucun avantage net n'est démontré, ni en calibration, ni en validation, ni en conditions dégradées.
- Conserver le filtre statistique actuel du moteur. Sur la période, il est équivalent à rester en euros, ce qui est la meilleure référence mesurée.
- Pistes qui ne présument d'aucune rentabilité, à faire seulement sur autorisation :
  - collecter les carnets et transactions en continu pour tester le flux d'ordres sur plusieurs mois ;
  - étudier des horizons plus longs, où le coût aller-retour pèse moins par trade ;
  - mesurer le gain des ordres limités (frais de 0,15 % au lieu de 0,25 %).

## 6. Tests et contrôles

| Contrôle | Résultat |
|---|---|
| Suite Python complète | **1509 réussis**, 1 ignoré, 1 échec attendu (xfail), **0 échec** |
| `tests/test_patch20.py` (21 tests) | désactivation et absence du moteur ; **causalité** de chaque stratégie (signaux, sorties et stops identiques après troncature des données futures, 3 coupes) ; paires causales, pas de signal sans partenaire ni avant 30 jours d'historique ; coût des 4 ordres de la paire théorique ; stop structurel borné, règle du moteur inchangée ; séances Europe et États-Unis avec changement d'heure, Asie sans changement, week-end exclu ; unité supérieure connue seulement à sa clôture ; régime causal ; sélection « euros » en baisse et en volatilité ; flux sans transactions = aucun signal (rien n'est inventé) ; bougies partielles du flux = inconnues ; profil de volume ; préenregistrement conforme au module (empreintes) ; étude de bout en bout sur données synthétiques |
| ruff, mypy | propres |
| CI | étude Patch 20 sur données réelles ✅ (run `47715886545`) ; autres contrôles : voir la PR |

## 7. Limites (non contournées)

- **Carnet d'ordres** : aucun historique public. Les déséquilibres du carnet ne sont **pas** testés rétrospectivement et ne sont jamais reconstitués. Seule une collecte prospective (service en direct) le permettra.
- **Transactions** : disponibles seulement sur la courte période collectée par la CI. Les variantes flux, CVD, absorption et grosses transactions n'ont donc que peu d'occurrences : aucune conclusion possible.
- **VWAP** : calculée sur les bougies (prix typique × volume), pas sur les transactions.
- **Actualités et risques** : aucun historique horodaté vérifiable. Non testés rétrospectivement ; le filtre d'actualités existant du moteur n'est pas modifié.
- **21 horizons** : la confirmation « unités supérieures » de l'étude (H4 et jour au-dessus de leur EMA 50) est une approximation. Ce ne sont **pas** les 21 horizons du moteur d'essai.
- **Robot actuel** : A2 reproduit son filtre statistique, pas son classement, son dimensionnement ni ses filtres en direct. Il ne s'agit pas d'une reproduction complète.
- **Hypothèses de simulation** : écart et glissement fixes ; ordre intra-bougie inconnu (stop supposé d'abord) ; perte maximale mesurée sur le capital réalisé.
- **Sélection par régime** : définie a priori. Elle n'a été ni optimisée ni corrigée après coup.

## 8. Sécurité

- Les stratégies ne sont ni actives ni branchées sur le moteur. Aucune stratégie active n'est modifiée.
- Pas de clé, pas d'ordre, pas de base de production : la CI lit seulement l'API publique.
- Trading réel désactivé (`NELYQOR_REAL_TRADING_ALLOWED=false`).
- Aucune fusion ni mise en service sans votre autorisation.

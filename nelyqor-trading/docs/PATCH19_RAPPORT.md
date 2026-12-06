# PATCH 19 — Corrections financières, interface iPhone et essai Bollinger

Statut : **livré pour revue, non fusionné, non déployé**. Le trading réel reste désactivé.

## 0. Point de départ et configuration reproductible

| Élément | Valeur |
|---|---|
| Révision de départ | `301adb6`, fusion de la PR #17 (Patch 18), dernière version fusionnée sur `main`, vérifiée avant de commencer |
| Branche | `claude/new-session-cv44ga` |
| AGENTS.md / CLAUDE.md | **absents du dépôt** : aucune consigne de ce type n'a pu être lue. Les modifications existantes ont été préservées (fichiers gelés non touchés, voir §8) |
| Python | 3.13 (CI) ; `requirements.lock` |
| Données | API **publique** Bitvavo, bougies 1 h, 730 jours, 24 marchés, téléchargées par la CI (`nelyqor-etude-patch19.yml`) ; aucune clé, aucune base de production |
| Reproduire les études | `python scripts/download_candles.py --interval 1h --days 730 --markets …` puis `python scripts/etude_patch19.py` et `python scripts/etude_bollinger.py` (protocole dans l'en-tête des scripts) |
| Version des règles | `VERSION_REGLES_DECISION = "patch19-1"` (`backend/runner.py`), enregistrée dans chaque nouvel instantané d'achat |

## 1. Diagnostic financier du cas BCH (P0)

Cas affiché : 3,20 € → 5,46 € ; espérance +0,47 % ; t 0,29 ; objectif +0,10 % ; risque au stop −6,86 % ; ratio 1:0,01.

| Constat | Statut | Cause |
|---|---|---|
| Montant 3,20 € porté à 5,46 € | **Confirmé (défaut)** | `size_buy` arrondissait au minimum protégeable en ne vérifiant que les plafonds « durs » et la perte de stress. Le montant avait été **réduit** par le plafond de risque (score de risque, règle 45/100, confiance) et par l'optimiseur (Kelly fractionné, incertitude) ; l'arrondi annulait silencieusement ces réductions (+71 %). |
| Objectif +0,10 % | **Confirmé (défaut de formule)** | `objectifs_prix` calculait `dernier × (1 + q75_net)` alors que `q75` est déjà **net** des frais aller-retour, puis l'interface déduisait encore les frais de vente : coût compté **deux fois**, objectif sous-estimé d'environ un coût aller-retour (≈ 0,6–0,7 %). |
| Ratio 1:0,01 | **Confirmé (présentation trompeuse)** | Le ratio comparait un quantile q75 (objectif indicatif) à la perte **totale** au stop. Ce n'est pas le critère d'achat (le critère est espérance > 0 et t ≥ seuil). Il est maintenant libellé « Rapport objectif / perte (indicatif, pas un critère d'achat) ». |
| Quantité | Clarifié | Les scénarios de la fiche utilisent la position **cumulée** (quantité et coût moyen), l'objectif **enregistré à l'achat** et le stop **courant** ; la fiche le dit désormais explicitement. |
| Variation du marché / rendement | Vérifié, non modifié | Les scénarios sont calculés sur le coût de la position **frais d'achat inclus** et déduisent les frais de vente : ils diffèrent donc de la simple variation du prix d'un coût aller-retour (≈ 0,5 % de frais + écart et glissement). Le paragraphe sous les cartes le précise. |
| t = 0,29 à l'achat | **Hypothèse, non confirmable** | Avec le code actuel, `decide` exige t ≥ k (k = `seuil_tests_multiples(6 × 434)` ≈ 3,95) : un achat à t = 0,29 est **impossible**. La valeur affichée provient de `od.t_statistique` enregistré à l'achat ; la cause la plus probable est une version antérieure des règles (avant le seuil corrigé du Patch 18) ou une autre voie d'entrée. **Les journaux de production ne sont pas accessibles depuis cet environnement** : la cause ne peut pas être prouvée. Le patch ajoute un garde-fou (`invariants_achat`) qui refuse désormais toute proposition à t < seuil, quelle qu'en soit l'origine. |
| Indicateurs à l'achat / recalculés | Clarifié | La fiche montre les valeurs de l'**instantané d'achat** (espérance, t, seuil t exigé, perte estimée, budget, contrainte de taille) avec la version des règles et l'horodatage ; un achat antérieur affiche « version non enregistrée (achat antérieur au patch 19) ». L'historique n'est **pas** réécrit. |

Remarque : la voie `_entree_horizon` (stratégies d'horizon) est **inactive** (`STRATEGIES_AUTORISEES` vide). Si elle était réactivée, elle dimensionne jusqu'à 35 % du capital sans budget de risque : à revoir avant toute activation (non modifiée ici, hors périmètre et sans autorisation).

## 2. Cohérence du risque (P0)

Corrections (`backend/portfolio/decision.py`, `backend/portfolio/sizing.py`, `backend/runner.py`) :

1. **Budget de risque de l'arrondi** (`budget_risque_arrondi`) : montant maximal tel que (a) montant ≤ plafond de risque (score, 45/100, confiance), (b) fraction ≤ **½ Kelly plein**, (c) objectif J (log-croissance − λ CVaR − γ × incertitude) **strictement positif**. 0 si moins de 20 issues ou espérance ≤ 0.
2. `size_buy(…, budget_arrondi=…)` : l'arrondi vers le haut n'a lieu que si le minimum tient dans ce budget **et** dans le plafond de risque ; sinon **achat refusé** avec la raison « minimum X € au-dessus du budget de risque Y € (plafond de risque, ½ Kelly, objectif J > 0) : achat refusé, aucun arrondi vers le haut ». Contrainte liante : `budget_risque`.
3. **Revérification finale** après tout ajustement : perte estimée au stop (`perte_au_stop` : frais d'achat et de vente, demi-écart et glissement des deux ordres) × montant final, comparée au budget de perte du profil (capital × perte de stress maximale). Dépassement → refus explicite. Stop non situé sous le prix d'entrée → refus.
4. **Garde-fou final** `invariants_achat` dans `decide`, juste avant `_check` : espérance > 0, t ≥ seuil, perte au stop ≤ budget, 0 < stop < prix de référence. Violation → refus journalisé (`log.error`), décision enregistrée « incohérence : … ».
5. **Protection** : le statut de protection expose `stop_souhaite` (moteur), `declencheur` (stop accepté par l'échange) et `quantite_detenue` / `quantite_couverte`, pour contrôler les alertes `arret_protection`.

Cas BCH rejoué (test `test_patch19.py`) : avec un plafond de risque de 4,40 € (< 5,46 €), l'achat est **refusé** au lieu d'être porté à 5,46 €.

Aucun seuil financier n'a été abaissé ; aucune protection n'est affaiblie ; les règles d'achat ne sont pas assouplies (le patch ne peut que refuser davantage dans les cas incohérents).

## 3. Stop suiveur / sécurisation des frais — étude sur données réelles (§3 et §4 de la demande)

`backend/strategies/cycle.py` (non gelé) reçoit des variantes **de laboratoire** (`suiveur_active`, `securise`, `securise_suiveur`, stop « structure ») ; la règle `standard` est **inchangée** (vérifié par un test). Le stop relevé à une clôture ne s'applique qu'à partir de la bougie **suivante** ; il n'est jamais redescendu.

Étude `scripts/etude_patch19.py`, CI run `47710898789` (commit `5ea0050`), 24 marchés, 6 stratégies actuelles, 1 h, 730 jours, calibration 60 % / validation 40 % **chronologique**, bootstrap par grappes, comparaison **appariée** par signal :

| Variante | Validation : moyenne nette | Écart apparié vs règle actuelle | IC 90 % |
|---|---|---|---|
| standard (règle actuelle) | −0,913 % (n = 6908) | — | — |
| securise_des_1.5atr (choisie en calibration) | −0,936 % | −0,016 % | −0,055 … +0,022 % |
| suiveur_active_2atr_des_1atr (meilleure en validation, non sélectionnable a posteriori) | −0,884 % | +0,023 % | −0,025 … +0,071 % |

**Aucune variante n'est confirmée hors échantillon.** Les sorties prématurées sont fréquentes (ex. 530 sur 1363 pour la variante choisie). Gains rendus avec la règle actuelle : 23,7 % des cycles ont atteint +3 % ; 6,7 % ont atteint +3 % puis ont clôturé en perte ; 2,4 % ont atteint +5 % puis ont clôturé en perte.

**Décision : le stop principal du moteur n'est pas modifié** (pas de stop suiveur en production). Implémenter un suiveur sans avantage démontré reviendrait à présumer une amélioration.

## 4. Stratégie Bollinger expérimentale

`backend/strategies/bollinger.py` — **désactivée par défaut** (`ACTIVE_PAR_DEFAUT = False`), absente de `build_strategies` : elle ne peut pas être utilisée par le moteur sans modification de code et autorisation.

- SMA 20, ±2 écarts-types de **population** (ddof = 0), sur **clôtures de bougies clôturées**.
- Entrée : clôture(t) > bande haute(t) **et** clôture(t−1) ≤ bande haute(t−1) ; exécution à l'**ouverture de t + 1** avec frais, demi-écart et glissement.
- Pas de signal si la fenêtre contient une valeur manquante ou une **rupture de grille** (aucune interpolation).
- Filtre « moyenne montante » testé **séparément** ; cassure baissière, retour confirmé sous la moyenne, RSI, MACD = sorties comparées ; aucune vente à découvert ; pas de Take Profit fixe.
- Stop initial ATR ou structure (plus bas de N bougies − 0,5 ATR, borné entre 1 et 4 ATR), toujours **sous l'entrée** ; dimensionnement par la distance au stop (risque comparable) ; suiveur selon la volatilité, jamais redescendu.
- Les paramètres (20, 2, multiples d'ATR) sont des **hypothèses expérimentales**.

## 5. Backtest A / B / C / D (données réelles Bitvavo)

Script `scripts/etude_bollinger.py`, même CI run. Portefeuille de 1000 € ; deux dimensionnements : notionnel (10 % par trade) et **risque comparable** (0,5 % du capital perdu au stop) ; minimum d'ordre 5 €, arrondi au centime, exposition ≤ 90 %, position ≤ 35 %, une position par marché ; écart 0,10 % et glissement 0,10 % par ordre, frais 0,25 % ; ordre intra-bougie inconnu → **stop d'abord** (prudent) ; stop franchi à l'ouverture → exécution au prix d'ouverture (saut). Paramètres B/C choisis sur la **calibration seulement** (24 combinaisons pour B, 3 pour C) ; aucun choix a posteriori parmi les 21 horizons.

Résultats sur la **période de validation** (40 % la plus récente de chaque marché) :

| Variante | Trades | Espérance nette / trade | Gagnants | Notionnel : rendement / perte max | Risque comparable : rendement / perte max | Frais et coûts € | Bénéfices rendus moyens | Rebond après sortie au stop |
|---|---|---|---|---|---|---|---|---|
| A1 règles actuelles, tous signaux | 6881 | −0,91 % | 23 % | −94,1 % / −94,3 % | −95,0 % / −95,0 % | 886,96 | +3,43 % | 63 % |
| A2 règles actuelles + filtre statistique du moteur (t ≥ 3,95) | **0** | — | — | 0 % | 0 % | 0 | — | — |
| B Bollinger + protection volatilité | 1414 | −0,87 % | 30 % | −55,7 % / −57,8 % | −60,6 % / −61,9 % | 705,18 | +4,22 % | 62 % |
| C B + sécurisation des frais | 1475 | −0,86 % | 25 % | −59,3 % / −60,7 % | −66,4 % / −67,1 % | 741,25 | +3,90 % | 63 % |
| D retour confirmé sous la moyenne | 1586 | −0,69 % | 23 % | −58,7 % / −59,5 % | −63,8 % / −64,1 % | 791,62 | +4,03 % | 65 % |
| B + moyenne montante | 1170 | −0,85 % | 30 % | −48,8 % / −49,7 % | −55,5 % / −57,3 % | 679,75 | +4,28 % | 61 % |
| B + stop structure | 1327 | −0,81 % | 34 % | −48,3 % / −50,5 % | −50,5 % / −52,9 % | 673,30 | +4,39 % | 63 % |
| D cassure baissière | 1147 | −0,93 % | 20 % | −43,9 % / −44,0 % | −40,1 % / −40,9 % | 581,79 | +6,52 % | 63 % |
| B sortie RSI | 1632 | −0,83 % | 23 % | −58,9 % / −60,2 % | −68,2 % / −68,7 % | 819,03 | +3,61 % | 65 % |
| B sortie MACD | 1745 | −0,85 % | 25 % | −66,6 % / −68,2 % | −75,4 % / −76,3 % | 841,97 | +3,10 % | 62 % |

Paramètres retenus en calibration : B = bande k 2,5 ; stop 3 ATR ; suiveur 3 ATR activé à +2 ATR ; C = idem + sécurisation à +2 ATR. Score de calibration (rendement à risque comparable) : B −76,3 %, C −78,8 % — déjà **négatifs en calibration**.

### Lecture honnête

- **Toutes** les variantes ont une espérance nette **négative** après frais en validation. Aucune ne peut être recommandée.
- Bollinger (B, C, D) perd **moins** que l'ensemble des signaux bruts des règles actuelles (A1), surtout parce qu'elle trade beaucoup moins (≈ 1 400 contre ≈ 6 900 trades : frais divisés). Ce n'est **pas** une preuve d'avantage : l'espérance par trade reste comprise entre −0,69 % et −0,93 %, l'ordre de grandeur du coût aller-retour.
- **A2 = 0 trade** : sur la période de validation, aucun signal des stratégies actuelles ne franchit le filtre statistique du moteur (t ≥ 3,95 sur 3000 bougies). C'est cohérent avec le comportement observé en production (très peu d'achats) et avec la section « qualité des entrées » vide de l'étude précédente (aucune entrée à t ≥ 2). **Le robot réel, tel que filtré, n'aurait rien acheté ; la comparaison B/C/D contre A2 est donc « pertes Bollinger » contre « capital intact ».**
- Les sorties au stop sont suivies d'un rebond (+1 ATR sur 24 h) dans 61–65 % des cas, quelle que soit la variante : indice de stops proches du bruit, mais aucun réglage testé ne le corrige hors échantillon.
- Toutes les variantes sont **aussi négatives en calibration** (−0,79 % à −1,44 % par trade) : le réglage choisit « la moins mauvaise » combinaison, pas une combinaison rentable.

Détail validation (CI run `47713087394`, commit `6f3250c`, résultats identiques au run précédent) — trades / espérance nette par régime BTC (tendance 30 jours) et sur **BCH-EUR** (trades / espérance / gagnants) :

| Variante | Calibration | t (validation) | Espérance en R | Haussier | Neutre | Baissier | BCH-EUR |
|---|---|---|---|---|---|---|---|
| A1 règles actuelles | 10170 / −0,87 % | −20,2 | −0,30 R | 2014 / −0,66 % | 3458 / −0,91 % | 1409 / −1,27 % | 266 / −0,60 % / 29 % |
| B Bollinger | 1930 / −1,09 % | −7,8 | −0,26 R | 445 / −0,52 % | 731 / −1,08 % | 238 / −0,87 % | 45 / −0,64 % / 27 % |
| C B + sécurisation | 1990 / −1,07 % | −8,3 | −0,27 R | 464 / −0,56 % | 767 / −1,07 % | 244 / −0,80 % | 45 / −0,42 % / 27 % |
| D sous la moyenne | 2165 / −0,79 % | −6,0 | −0,21 R | 490 / −0,59 % | 834 / −0,66 % | 262 / −0,99 % | 46 / −0,39 % / 30 % |
| B moyenne montante | 1601 / −0,99 % | −6,9 | −0,26 R | 379 / −0,53 % | 575 / −1,06 % | 216 / −0,85 % | 35 / −0,36 % / 31 % |
| B stop structure | 1810 / −1,13 % | −6,4 | −0,22 R | 402 / −0,31 % | 691 / −1,02 % | 234 / −1,04 % | 43 / −0,87 % / 30 % |
| D cassure baissière | 1660 / −1,44 % | −4,6 | −0,27 R | 305 / −0,01 % | 618 / −1,02 % | 224 / −1,96 % | 37 / −0,13 % / 14 % |
| B sortie RSI | 2181 / −0,81 % | −9,6 | −0,26 R | 516 / −0,60 % | 853 / −0,97 % | 263 / −0,86 % | 49 / −0,81 % / 22 % |
| B sortie MACD | 2372 / −0,86 % | −11,1 | −0,27 R | 564 / −0,70 % | 911 / −0,98 % | 270 / −0,72 % | 51 / −0,82 % / 25 % |

Aucun régime ni BCH-EUR ne montre d'espérance positive. Les écarts entre variantes sur BCH (35 à 51 trades) ne sont pas significatifs.

Données : 24 marchés EUR (BTC, ETH, SOL, XRP, ADA, DOGE, LTC, DOT, LINK, AVAX, NEAR, BCH, TRX, XLM, ATOM, UNI, AAVE, SHIB, ETC, HBAR, ALGO, FIL, INJ, TAO), du 06/12/2024 au 06/12/2026, bougies 1 h ; validation à partir du 13–19/02/2026 selon le marché. **Lacunes** (bougies absentes, jamais interpolées) : 17–28 pour la plupart des marchés, BCH-EUR 133, UNI 157, ALGO 139, INJ 142, ATOM 359, FIL 648, ETC 1493 (ETC-EUR a 13 % de bougies en moins : résultats de ce marché moins fiables).

### Ce qui n'est PAS prétendu

- A2 reproduit le **filtre statistique** du moteur, **pas** son classement entre opportunités, son dimensionnement (log-croissance, Kelly), ses filtres de liquidité et d'écart en direct ni ses actualités. Il ne s'agit donc **pas** d'une reproduction fidèle du robot complet ; la comparaison porte sur les règles de signal et de sortie (`cycle.simuler`, la fonction que le moteur utilise lui-même pour estimer).
- Écart et glissement fixes au lieu du carnet réel ; bougies 1 h (ordre intra-bougie inconnu) ; perte maximale mesurée sur le capital réalisé.

## 6. Interface iPhone (P1)

| Défaut | Cause | Correction |
|---|---|---|
| Textes verticaux (onglet Analyse, détails) | `ln("", …)` plaçait le libellé dans la colonne d'icône de 22 px de la grille `.drow` | `ln` insère une icône vide `<i aria-hidden="true">` ; `.drow > span { min-width:0; overflow-wrap }` |
| Contenu sous l'heure / barre système | `html, body { overflow-x: hidden }` (Patch 18) cassait `position: sticky` de `#top` | `@supports (overflow-x: clip) { html, body { overflow-x: clip } }` ; variables `--sat/--sab/--sal/--sar` = `env(safe-area-inset-*)` |
| Collisions Entrée / Objectif / Stop | étiquettes placées au prix exact | `placerEtiquettes` (`courbe.js`) écarte les **étiquettes** d'au moins 18 px ; les **lignes** restent au prix réel |
| Textes écrasés en grande taille | grilles et flex sans `min-width: 0` | `minmax(0,1fr)`, `flex-wrap`, `auto-fit minmax(min(100%,104px),1fr)` |
| Libellés | — | « Meilleur scénario » → **« Objectif statistique indicatif »** ; « Pire scénario » → **« Perte estimée au stop »** |

Conservés : 11 périodes graphiques, 21 horizons internes, courbes de style CMC et actualisation, portefeuille, historique, notifications.

Vérification `scripts/verifier_iphone_patch19.cjs` (Playwright, iPhone SE / 13 / 15 Pro Max, zoom 100 % et 130 %, zones de sécurité émulées, position BCH d'**affichage** injectée dans le navigateur de test uniquement) : **102 contrôles, 0 défaut, 0 erreur JavaScript** ; 11 périodes présentes et activables (34 px). Limite : émulation Chromium, pas un vrai Safari iOS ; la recette sur iPhone reste à faire par le propriétaire.

## 7. Tests et contrôles

| Contrôle | Résultat |
|---|---|
| Suite Python complète (`pytest tests/`, `NELYQOR_ROLE=lab`) | **1488 réussis**, 1 ignoré, 1 échec attendu (xfail), **0 échec** (280 s) |
| `tests/test_patch19.py` (19 tests) | réussis : arrondi BCH refusé/accepté selon le budget ; budget ≤ ½ Kelly et J > 0 ; invariants ; objectif net exact ; perte au stop ; prix de revient frais compris ; stop jamais redescendu ; stop relevé à une clôture non appliqué dans la même bougie ; règle standard inchangée ; Bollinger désactivée, écart-type de population, pas de données futures, rupture → pas de signal, pente = filtre seulement, stop sous l'entrée ; placement des étiquettes ; libellés ; zones de sécurité |
| Échecs rencontrés pendant le patch | 2 tests existants (`test_patch9_positions` : anciens libellés ; `test_pwa_phase7` : `env(safe-area-inset-top)` exigé sans repli) — **corrigés** (libellés mis à jour ; repli CSS retiré). Aucun échec préexistant restant |
| `ruff check` / `mypy backend` | propres (144 fichiers) |
| `node --check` sur tout le frontend | OK |
| Playwright iPhone (`verifier_iphone_patch19.cjs`) | 102 contrôles, 0 défaut, 0 erreur JS |
| CI GitHub du commit `6f3250c` | `nelyqor-trading` ✅, `nelyqor-deploy-check` (Docker) ✅, `nelyqor-achats-bitvavo` (Bitvavo réel public) ✅, `nelyqor-etude-patch19` ✅ ; `diagnostic-moteur` et `incident-check` : voir la PR |
| Bloqué | artefacts CI non téléchargeables depuis le conteneur (hôte de stockage refusé par le proxy) : résultats lus dans les journaux ; Bitvavo inaccessible depuis le conteneur (CI seulement) ; vrai Safari iOS non disponible |

### Performances avant / après (banc local `banc_vps.py`, 40 marchés simulés, mêmes paramètres et même âge des processus)

| Mesure | `main` 301adb6 | branche | Écart |
|---|---|---|---|
| CPU moteur au repos / sous charge API | 0,9 % / 0,9 % | 0,8 % / 1,1 % | bruit de mesure |
| CPU API sous charge (60 s, clients simultanés) | 109,5 % | 109,2 % | identique |
| RAM moteur / API (RSS) | 142 / 142 Mo | 140 / 141 Mo | identique |
| Octets d'un chargement complet de l'application (API) | 153 878 | 153 047 | identique (données du banc) |
| Latence médiane / p95 `/api/portfolio` sous charge | 29 / 48 ms | 28 / 45 ms | identique |
| Fichiers frontend modifiés (brut / gzip) | 281 606 / 82 584 o | 285 590 / 84 110 o | +4,0 ko / **+1,5 ko** compressés |
| Erreurs HTTP | 0 | 0 | — |

Le calcul supplémentaire du budget de risque (dichotomie de 40 itérations) ne s'exécute que pour un achat candidat déjà accepté par les filtres : impact non mesurable sur le banc. Réseau Bitvavo : aucune requête supplémentaire.

## 8. Fichiers modifiés

- `backend/portfolio/decision.py`, `backend/portfolio/sizing.py`, `backend/runner.py` — risque, objectif, instantané, invariants.
- `backend/strategies/cycle.py` — variantes de laboratoire (règle standard inchangée).
- `backend/strategies/bollinger.py` (nouveau, désactivé).
- `scripts/etude_patch19.py`, `scripts/etude_bollinger.py`, `scripts/verifier_iphone_patch19.cjs` (nouveaux), `.github/workflows/nelyqor-etude-patch19.yml` (nouveau, laboratoire, sans clé).
- `frontend/app.js`, `app.css`, `courbe.js`, `position.js`, `index.html`, `sw.js`, `passkey.js` (version de cache `20261206-21`).
- `tests/test_patch19.py` (nouveau) ; `tests/test_maj_strategies.py`, `tests/test_patch9_positions.py` (adaptés aux nouveaux libellés et au nouveau champ).
- Fichiers gelés (`backend/research`, `backend/events`, `strategies/base.py`, `data/resample.py`, `data/store.py`, `features/indicators.py`, `models/regime.py`, `scripts/research_phase*`, `scripts/prospective*`, `reports/prospective`) : **non modifiés**.

## 9. Sécurité et trading réel

- `NELYQOR_REAL_TRADING_ALLOWED: false` dans les workflows ; aucun changement de la logique d'activation du trading réel ; aucune clé, aucun mot de passe, aucun accès serveur modifié.
- Aucun ordre réel, aucun déploiement VPS, aucune fusion. Aucune donnée de production lue ou modifiée pour les essais (banc local et données publiques).
- Les nouvelles règles ne peuvent que **refuser** davantage d'achats incohérents ; elles ne forcent aucun achat et ne réinitialisent rien.

## 10. Limites et suites proposées (non faites sans autorisation)

- Cause exacte du t = 0,29 : nécessite le journal de production de l'achat BCH (ligne `achat` + version des règles).
- Aucune stratégie testée n'a d'espérance positive après frais en 1 h ; il serait plus utile d'étudier des horizons plus longs ou des coûts plus faibles (ordres limites) que d'ajouter des signaux.
- Bollinger reste désactivée ; son activation en simulation demanderait une validation et votre autorisation explicite.

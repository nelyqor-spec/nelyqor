# PATCH 16 — Consolidation des recherches de la semaine (25 nov. → 5 déc. 2026)

Source analysée intégralement : `Nelyqor_Recherches_Cumulatives_2026-12-05_19-50.pdf` (76 pages : registre des 2–3 déc.,
registre cumulatif initial, audit causal Codex, entrées Dote 11 à 22, annexes du 4 déc., bilans de nuit, R01 à R16).
Aucune stratégie n'est validée comme rentable ; ce document ne change pas cette conclusion. Trading réel désactivé.

## 0. Matériel reçu / manquant

| Élément | État dans cette session |
|---|---|
| PDF cumulatif 76 pages | **reçu et lu en entier** |
| `Nelyqor_Transmission_Claude_Patch16.zip` (87 fichiers) | **reçu** (second envoi) ; `TRANSMISSION_PATCH_16.md` lu (13 sections) ; archives contrôlées, rien exécuté hors copie jetable |
| `labo-final.diff` (SHA256 `0558ae30…` conforme) | appliqué sur `c8b1a70` en copie jetable : **arbre `6fed3e2be983…` identique**, `git diff --cached --check` propre |
| Suite Dote (annoncée 1 315 réussis / 2 ignorés) | **reproduite : 1 316 réussis / 1 ignoré** (Python 3.13.18, TZ=UTC). Écart = test « absence de rclone », exécuté ici (rclone absent) au lieu d'être ignoré. Même total, 0 échec. |
| Correctif Codex `041bbb0` (branche `codex/c8b-causalite`) | **toujours absent** : seul le rapport `AUDIT_CAUSALITE_C8B1_CORRECTIF.md` est fourni. Non comparé, non revendiqué. À demander à sa session d'origine. |
| Code du « momentum relatif / Ridge » du rapport Patch 15 (+200,20 €) | le rapport est fourni ; **le code et les artefacts qu'il cite (`reports/patch15/experiences_patch15*.json`) n'existent sur aucune branche ni dans la recherche de code GitHub** : la session qui les a produits ne les a pas poussés. Résultat **non reproductible** ; aucune reconstruction n'est présentée comme reproduction. |
| Données de marché | API Bitvavo inaccessible depuis ce conteneur ; l'étude réelle passe par la CI (bougies publiques). |

### 0.1 Intégration Dote sur `claude/new-session-cv44ga` (commit 7ab5049)

Diff appliqué en trois voies sur la tête de branche (Patch 15 + P0 du Patch 16 + laboratoire momentum) : **aucun
conflit**. Matrice des chevauchements :

| Fichier | Dote | Patch 16 (Claude) | Décision |
|---|---|---|---|
| `backend/runner.py` | pré-contrôle papier (stop avant entrée, désactivé par défaut), sorties événementielles rapprochées sur les fills (quantité vendue, reliquat protégé, UNKNOWN/ERREUR à vérifier, une intention par marché et par lot), horloge d'observation | classement des opportunités, coût exact, stop figé, rachat par stratégie, bougies en retard | **les deux conservés** : fonctions disjointes, fusion ligne à ligne sans conflit |
| `scripts/recherche_patch15.py` | baisse max en liquidation, ventes partielles, produit partiel ouvert | témoins corrigés (N08) | **les deux conservés** : complémentaires |
| `backend/research/signals.py` | `aggregate_daily(base_ms=…)` via `resample_ohlc_strict` | — | **rejeté** : fichier de recherche **figé** (phase 5). Défaut réel (pas estimé sur des bougies futures) consigné ; le test correspondant est un `xfail(strict=True)` qui échouera si le fichier figé change. `resample_strict.py` (nouveau) est conservé et utilisé par `etude15.preparer`. |
| `backend/research/etude15.py`, `portefeuille.py` (Patch 15, non figés) | horloge, cash causal, drawdown NAV/simultané, départage explicite, partiels, minimum net, fin de simulation, stop minimum | — | **retenus** |
| `backend/execution/simulator.py`, `engine.py` | stop papier, refus avant entrée | — | **retenus** (pas de chevauchement) |
| `backend/strategies/cycle.py`, `evenementiel.py`, `portfolio/observation.py`, `chaine.py` | limites calendaires, objectif limite causal, reprise et clôture événementielles, timing d'observation | — | **retenus** |

Suite combinée (Patch 15 + P0 + laboratoire momentum + Dote) : **1 347 réussis, 1 ignoré, 1 xfail attendu, 0 échec** ;
ruff et mypy (134 fichiers) propres.

## 1. Défauts techniques (section 3) : état du code contre recherches

| Défaut | Recherche (source PDF) | État `claude/new-session-cv44ga` | Reste à faire |
|---|---|---|---|
| Données futures | Codex/Dote p. 4, 18 ; 8 640 comparaisons Dote | ✅ 13 tests d'invariance au préfixe (`test_patch16_causalite.py`) + 2 nouveaux (momentum) | rejouer l'arbre Labo37 quand il sera transmis |
| Bougie clôturée mais non reçue (18 h 00 reçue 18 h 03) | p. 20, 33, 35 | ✅ Patch 16 : première réception conservée, révision comptée (`bougies_revisees`), lecture `received_ms ≤ décision` (`test_patch16_defauts.py`) | — |
| Données manquantes / contradictoires | p. 26 (segmentation), p. 33 (lot inversé rejeté dans les deux ordres) | 🟡 laboratoire : trou = NaN, doublons rejetés tous les deux (nouveau module) ; moteur actif : à auditer | delta « doublons du cache » de Dote à recevoir puis comparer |
| Achat financé par une vente non exécutée | p. 4, 18, 43 | 🟡 papier : la vente est remplie avant l'achat dans le même cycle ; à prouver par test dédié | test « vente refusée → achat non financé » |
| Dimensionnement sur prix futur | p. 2, 18 | ✅ P0 : réévaluation sur trésorerie restante ; décision sur bougies closes | — |
| Doublons d'achats / ventes (SENT ×3, ZEUS ×4) | p. 3, 23 | ✅ décision → intention → ordre → exécution (`intent_id` dans chaque décision d'achat et de vente ; test de bout en bout) | test SIGKILL réel (processus tué) |
| Désynchronisation au redémarrage | p. 5, 23 | ✅ 2 tests de reprise (`test_patch16_reprise.py`) | cas Dote « vente appliquée deux fois » (0,0001 BTC) à reproduire |
| Ordres UNKNOWN | p. 23 | ✅ UNKNOWN survit au redémarrage, jamais resoumis, achats bloqués ; NOT_PLACED libère la réservation (tests) | — |
| Ventes partielles / reliquats | p. 5, 6 | 🟡 | ne comptabiliser que les quantités exécutées : test partiel/intégral |
| Valorisation / drawdown NAV | p. 4, 6 (+10/−10/−10 simultanés) | 🟡 `backend/research/portefeuille.py` est figé ; le nouveau labo valorise aux exécutions | drawdown NAV agrégé par instant dans `backend/essai` (pas de modification des fichiers figés) |
| Départage alphabétique | p. 2, 4, 23, 24 | ✅ moteur actif : classement par avantage puis t (P0) ; ✅ labo : égalité en tête → abstention | égalités exactes du moteur actif : abstention ou RVOL24 causal (à décider, 100 permutations fixes) |
| Frais, spread, glissement | p. 42, 46 | ✅ `cout_aller_retour` exact (frais + demi-écart + glissement à chaque ordre) | — |
| Stop abaissé après perte de méta | p. 5 | ✅ P0 : stop reconstitué figé, jamais abaissé | — |
| Minima Bitvavo | p. 5 (420 marchés : 0/420 protégeables à 5,02 €, 418/420 à 6 €) | ✅ minimum protégeable (Patch 6) distinct du minimum d'achat, testé ; plus d'arrondi vers le haut quand une position existe | — |
| Alertes `arret_protection` VPS (05:12, 11:01, 11:13, 16:36) | p. 3, 29 | ⛔ cause inconnue ; pas d'accès aux journaux (VPS interdit) | export anonymisé en lecture seule par le propriétaire |

## 2. Registre des méthodes (gardées, écartées, à ne pas refaire)

| Méthode | Résultat rapporté | Statut | À ne pas refaire |
|---|---|---|---|
| 15 stratégies historiques (ancien momentum, breakout, swing, rebond, court/moyen/long) | toutes ≤ 0 en dégradé (p. 3) | **écartées** | rejeu des mêmes paramètres |
| Rotation 4 h (phases 1–5) | +82 % puis −49 % médiane corrigée (p. 2) | écartée | — |
| Momentum relatif (rapport Claude) | +200,20 € / 100 € ; XLM = 56,85 % ; dégradé +0,86 € ; 500 € dégradé −113,63 € | **base expérimentale**, non reproduite | conclure sans retirer XLM |
| Ridge | +161,29 € ; dégradé −38,16 € ; R04-22h : ne bat ni cash ni témoin | témoin secondaire | activer |
| Compression-reprise, logistique, arbre, forêt, boosting | négatifs (p. 4) | écartés | — |
| Rebond sur support | 204/216 sous le cash (p. 30) | **écarté** | multiplier les entrées |
| Volume soutenu | 60/60 sous le cash, même sans coûts (p. 37) | **écarté** | — |
| Filtre BTC 24 h | 1 fenêtre sur 2 (p. 41, 45) | écarté | filtre inverse choisi après coup |
| Filtre ATR / amplitude (1,5 × seuil) | ne bat pas le cash (p. 42) | écarté | — |
| Plafond de détention 1 h, pause de réentrée | non robustes (p. 27, 28) | diagnostics | — |
| Partage des égalités, RVOL24 | aucun gain robuste (p. 24) | diagnostics | — |
| Kraken comme substitut de prix | non validé (p. 25) | indicateur seulement | simuler un fill Bitvavo au prix Kraken |
| tsmom28 / accumulation (moyen terme) | gains mais baisse max −90 % / −63 % (p. 19) | moyen terme : étude séparée | reprendre leurs drawdowns |
| R01–R03 classements M1/M2/M3 | synthétique ; négatifs dans 6 régimes sur 7 | M1/M2 témoins ; M3 variante | score unique « gagnant universel » |
| R04 persistance P, adaptatif | négatifs partout | M1/M2 gardés | P comme verrou universel |
| R05–R07 sorties S1–S5, fréquence 5/10/15 min | aucune ne bat le cash ; la fréquence seule n'apporte rien | S1 (fixe) référence | augmenter la fréquence de vente |
| R08 filtre de coût passé | ≈ hasard | ablation | — |
| R09 prévision Ridge du net | zéro achat au seuil | diagnostic | — |
| R11 (réel 15 min, ADA/ETH/SOL/XRP, rotation 75 min) | −45 à −56 € / 100 € à 35 pb | variante mécanique **rejetée** | même rotation forcée |
| R12 politique B (maintien) | même P&L à 0 pb, moins d'ordres | **principe retenu** | — |
| R13 entrée sur reprise | négative | écartée | — |
| R14 horizon 15 min / 1 h / 2 h / 4 h | tous négatifs ; 15 min domine | — | allonger seul le signal |
| R15 sélection contre panier | avantage non robuste | — | — |
| R16 filtre BTC 4 h | ≈ hasard | écarté | — |

## 3. Ce que ce patch ajoute (laboratoire uniquement)

1. `backend/essai/momentum_relatif.py` : spécification R16 exacte (β/σ par MCO sur 60 barres, S, Z, M3, ABS, garde
   commune, **abstention sur égalité**, délai, détention, politiques A/B, témoin hasard apparié à graine fixée). Le
   moteur actif ne l'importe pas.
2. `backend/essai/temoins.py` : correction N08. L'ancien « achat_conservation_univers_egal » est un rééquilibrage
   quotidien sans frais ; ajout d'un vrai achat-conservation à quantités fixes et d'un rééquilibrage avec coûts.
   `scripts/recherche_patch15.py` publie désormais les trois, l'ancien avec sa nature réelle.
3. `scripts/etude_momentum_relatif.py` et workflow `nelyqor-etude-momentum-relatif` : protocole figé avant calcul.
   - **Tous** les blocs de 14 jours sur ~420 jours de bougies 15 min réelles, pas une sélection de fenêtres.
   - Fenêtres consommées exclues du verdict.
   - Trois bras : univers R11, univers large sans XLM, univers large avec XLM (attribution XLM chiffrée).
   - Coûts de 0 à 60 pb, capitaux 100 € et 500 € séparés.
   - Témoins : cash, achat-conservation à quantités fixes, hasard apparié.
   - Le seuil de verdict est fixé d'avance. Une « candidate » ne serait qu'une candidate à l'essai papier prospectif.
4. Tests : `tests/test_patch16_momentum_relatif.py` (10 tests). Ils couvrent :
   - l'invariance au futur ;
   - l'ajout de barres après la fin ;
   - le résidu β (exemple R01) ;
   - la garde et l'égalité ;
   - les trous sans imputation ;
   - les coûts à chaque exécution ;
   - la politique B identique à coût nul (R12) ;
   - le hasard déterministe ;
   - les trajectoires N08 (156,25/100 et 225/250).

## 4. Suite proposée (ordre)

1. **Recevoir le ZIP** (ou pousser l'arbre Dote 6fed3e2 / `labo-final.diff` sur une branche). Ensuite :
   - reproduire 1 315/2 ;
   - comparer diff par diff avec P0 (classement, coût, stop figé, rachat, retard) ;
   - ne garder qu'une implémentation par défaut.
2. Moteur actif : `recu_ms` par bougie, lien intent→order→fill, test vente refusée/achat non financé, UNKNOWN sans
   resoumission, quantités exécutées seulement, minimum protégeable par marché.
3. Lire le résultat de l'étude CI du momentum relatif. Si une variante passe le seuil figé, elle part en **essai papier
   isolé** (100 €/500 € séparés, une position, ≤ 10 % NAV, plafond 50 €, stop indépendant). Sinon elle est consignée
   comme négative.
4. Moyen terme (4 h–7 j) : étude séparée, secondaire.

## 5. Résultat de l'étude réelle du momentum relatif (CI, runs 47558660966 et 47559419847)

Bougies 15 min publiques Bitvavo, 420 jours, 30 blocs de 14 jours par bras, protocole figé avant calcul. Les fenêtres
consommées et les blocs incomplets sont exclus. 100 € fictifs ; 500 € donnent les mêmes signes.

| Bras | Méthode / politique | Coût 0 pb : médiane par bloc | Blocs > 0 | Coût 35 pb : médiane | Achats par bloc |
|---|---|---:|---:|---:|---:|
| ADA/ETH/SOL/XRP | M1/A | −7,03 € | 33 % | −69,40 € | 158 |
| ADA/ETH/SOL/XRP | M3/B (meilleure) | −5,56 € | 38 % | −60,29 € | 122 |
| large sans XLM | M1/A | −5,42 € | 35 % | −76,41 € | 195 |
| large sans XLM | M1/B | −5,42 € | 35 % | −71,10 € | 166 |
| large avec XLM | M2/A | −2,78 € | 30 % | −76,61 € | 200 |

Lecture :
- **Verdict figé : « non retenue » pour les 8 variantes.**
- Négatif **même sans frais** : le signal 15 min, sous cette forme, n'apporte aucun avantage avant coûts.
- À 35 pb, la rotation (130 à 200 achats par bloc de 14 jours) détruit 60 à 77 % du capital : ceci confirme R11.
- Le hasard apparié fait au moins aussi bien dans 71 à 100 % des blocs.
- La politique B (maintien) réduit les pertes d'environ 5 € par bloc sans les rendre positives : ceci confirme R12.
- XLM : −18,17 € cumulés sur 30 blocs (M1/A, 35 pb). XLM n'explique aucun gain ici.
- Décision : la **forme mécanique R11/R16 à 15 min est écartée** ; le module reste au laboratoire comme base de
  comparaison.
- Toute nouvelle variante devra réduire drastiquement la rotation (horizon de détention long, sortie sur invalidation)
  et battre le hasard apparié **avant** coûts.

## 6. Patch 16, suite : moteur d'essai, 21 horizons, momentum sélectif

**Moteur d'essai indépendant** (`backend/essai/moteur.py`) :
- un bras par méthode × capital (100 € et 500 €) ;
- chaque bras a sa propre base SQLite, son échange simulé, son Guardian, sa trésorerie, ses intentions, ses exécutions
  et son journal ;
- mêmes composants que le moteur principal : `ExecutionEngine`, `Guardian`, `ProtectionManager`, `Ledger` ;
- interfaces : `Methode.evaluer`, `MethodeClassement.classer`, `PolitiqueSortie.evaluer` et un `ContexteCausal` en
  lecture seule (bougies clôturées ET reçues) ;
- une seule implémentation pour l'historique et le direct (consommation d'`Instantane`) ;
- reprise après arrêt brutal à partir de la base du bras : stops reposés au niveau mémorisé, jamais plus bas ;
- départage déterministe non alphabétique (100 permutations testées) ;
- abstention si le minimum ou la protection n'est pas atteignable ;
- charge testée à 30, 60 et 100 marchés ;
- aucune importation par `runner.py` ni par l'API, donc aucune promotion automatique.

Paramètres R16 candidats appliqués par défaut :
- une position ;
- 10 % de la valeur ;
- plafond 50 € ;
- réserve 2 %.

Une deuxième position sur la même crypto (horizon différent) est **refusée** tant que le registre agrège les quantités
par crypto : elle reviendrait à un renforcement sous un seul stop. Le contrat l'autorise sans l'imposer.

**21 horizons** (`backend/essai/horizons.py`) :
- 1, 5, 10, 15, 20, 30, 40 et 50 min ; 1 à 12 h ; 24 h ;
- seaux UTC, clôturés ET reçus ;
- trou explicite (NaN) sans interpolation ; doublons contradictoires rejetés ;
- un horizon non multiple de la cadence source est **indisponible**. Depuis des bougies 15 min : 1, 5, 10, 20, 40 et
  50 min le sont ; il faut des bougies 1 min pour ces six horizons ;
- horizon de sélection, cadence de surveillance et durée de détention sont trois paramètres distincts.

**Momentum relatif sélectif multi-horizons « MS »** (`backend/essai/momentum_selectif.py`) :
- z-scores de rendement relatifs, normalisés par la volatilité 7 j, sur 1 h / 4 h / 12 h / 24 h ;
- entrée seulement au premier rang, avec seuil, accord sur la majorité des horizons (pas l'unanimité) et 24 h propre
  positif ;
- maintien tant que le score reste ≥ 0 (hystérésis), avec durée maximale ;
- stop −3σ√16 ; carence d'une heure après une sortie ;
- même code dans l'étude et dans le moteur d'essai (`MethodeMS` / `PolitiqueMS`).

M1 et M2 restent publiés comme références sur la même validation.

**Étude CI** (`scripts/etude_momentum_selectif.py`, workflow `nelyqor-etude-momentum-selectif`) :
- calibration sur la première moitié de l'historique, validation sur la seconde ;
- 12 variantes, une seule choisie sur la calibration ; les 12 sont publiées ;
- témoin : hasard apparié avant frais (mêmes instants, 1000 tirages).

Verdict figé :
- au moins 30 transactions ;
- avantage moyen > 0 ;
- p < 0,05 ;
- au moins 55 % des blocs positifs.

Le résultat net est publié séparément. Un avantage brut n'est pas une rentabilité.

### 6.1 Résultat de l'étude réelle MS (CI, run 47562279211)

Données :
- bougies 15 min publiques Bitvavo, 420 jours, soit 40 320 barres ;
- calibration sur les 210 premiers jours, validation sur les 210 suivants.

Les chiffres ci-dessous sont mesurés sur la validation, **avant frais**. Ce sont des moyennes par transaction. Le témoin
« univers » donne l'espérance du hasard apparié aux mêmes dates.

| Bras | Variante choisie en calibration | Transactions | MS brut | Univers | Avantage | p (hasard) | Blocs > 0 | Net à 35 pb |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| large sans XLM (verdict) | s0.5, 1 h–24 h, 48 h | 286 | −0,03 % | −0,09 % | +0,05 % | 0,27 | 47 % | −0,73 % |
| large avec XLM | s0.5, 1 h–24 h, 48 h | 292 | −0,00 % | −0,09 % | +0,07 % | 0,16 | 47 % | −0,70 % |
| ADA/ETH/SOL/XRP | s1, 1 h–24 h, 48 h | 83 | −0,03 % | −0,02 % | −0,03 % | 0,61 | 22 % | −0,73 % |

Les références M1 et M2 (R16, 0 pb, 100 €) sont mesurées sur la même validation. Toutes perdent, même sans frais :

| Référence | Large sans XLM | Large avec XLM | Univers R11 |
|---|---:|---:|---:|
| M1 | −4,48 € (2 994 achats) | −3,33 € (3 076 achats) | −25,35 € (2 425 achats) |
| M2 | −15,13 € (3 003 achats) | −28,82 € (3 069 achats) | −32,01 € (2 425 achats) |

Lecture :
- **Verdict figé : « avantage de sélection NON démontré avant frais ».** Les conditions p < 0,05 et « au moins 55 % des
  blocs positifs » ne sont pas remplies.
- La rotation baisse fortement : 3 à 20 transactions par 14 jours, contre 120 à 200 pour R11/R16, avec une détention
  médiane de 4 à 12 h. Le défaut de rotation est donc corrigé, mais l'avantage reste trop faible pour être distingué du
  hasard.
- Sur le bras large, 11 variantes sur 12 ont un avantage moyen positif. Ces avantages sont faibles (t ≤ 1,1) et non
  significatifs.
- La seule valeur p < 0,05 est celle de la variante s1.5, 4 h–24 h, 24 h max : 44 transactions, avantage +0,62 %,
  p = 0,031.
  - Elle n'a **pas** été choisie sur la calibration.
  - Elle est 1 parmi 12 : le seuil corrigé de Bonferroni serait 0,004.
  - Elle n'a que 44 transactions.
  - **Elle n'est donc pas retenue** : la retenir serait une sélection a posteriori.
  - Elle peut seulement servir d'hypothèse pré-enregistrée pour une prochaine fenêtre jamais consultée, avec ses
    paramètres figés dès maintenant.
- Net : toutes les variantes sont négatives à 35 pb par exécution. Aucune n'est présentée comme rentable.
- XLM : l'écart est faible (+0,02 % d'avantage avec XLM). XLM n'explique pas les résultats.

# PATCH 16 — Consolidation des recherches de la semaine (25 nov. → 5 déc. 2026)

Source analysée intégralement : `Nelyqor_Recherches_Cumulatives_2026-12-05_19-50.pdf` (76 pages : registre des 2–3 déc.,
registre cumulatif initial, audit causal Codex, entrées Dote 11 à 22, annexes du 4 déc., bilans de nuit, R01 à R16).
Aucune stratégie n'est validée comme rentable ; ce document ne change pas cette conclusion. Trading réel désactivé.

## 0. Matériel reçu / manquant

| Élément | État dans cette session |
|---|---|
| PDF cumulatif 76 pages | **reçu et lu en entier** |
| `Nelyqor_Transmission_Claude_Patch16.zip` (TRANSMISSION_PATCH_16.md, `labo-final.diff`, correctifs Dote, scripts R01–R16, preuves) | **non reçu** : seul le PDF est arrivé. Introuvable dans le conteneur et sur GitHub. |
| Arbre Dote `6fed3e2be983ce894151096eaa1fea3c82afdcea` (1 315 réussis / 2 ignorés) | absent du dépôt (`git cat-file` : objet inconnu) |
| Correctif Codex `041bbb0` (branche `codex/c8b-causalite`) | absent du dépôt |
| `PATCH15_RESULTATS_CONTRE_EXPERTISE.md` et le code « momentum relatif / Ridge » (+200,20 €) | **absents de toutes les branches** (recherche `git grep` sur les 13 branches distantes) : le script public `recherche_patch15.py` ne contient ni « momentum relatif » ni Ridge. Le résultat +200,20 € reste donc **non reproductible** ici aussi. |
| Données de marché | API Bitvavo inaccessible depuis ce conteneur ; l'étude réelle passe par la CI (bougies publiques). |

Conséquence : les correctifs de Dote (Labo37, cache, réception) ne peuvent pas être comparés ligne à ligne. Ils sont
consignés ci-dessous comme **contrats à respecter**, confrontés à l'état actuel du code, sans être superposés à l'aveugle.

## 1. Défauts techniques (section 3) : état du code contre recherches

| Défaut | Recherche (source PDF) | État `claude/new-session-cv44ga` | Reste à faire |
|---|---|---|---|
| Données futures | Codex/Dote p. 4, 18 ; 8 640 comparaisons Dote | ✅ 13 tests d'invariance au préfixe (`test_patch16_causalite.py`) + 2 nouveaux (momentum) | rejouer l'arbre Labo37 quand il sera transmis |
| Bougie clôturée mais non reçue (18 h 00 reçue 18 h 03) | p. 20, 33, 35 | 🟡 P0 refuse les bougies en retard de ≥ 2 h ; **pas encore** d'horodatage `received_ms` par bougie | ajouter `recu_ms` au cache, refuser `recu_ms > décision` (contrat Dote) |
| Données manquantes / contradictoires | p. 26 (segmentation), p. 33 (lot inversé rejeté dans les deux ordres) | 🟡 laboratoire : trou = NaN, doublons rejetés tous les deux (nouveau module) ; moteur actif : à auditer | delta « doublons du cache » de Dote à recevoir puis comparer |
| Achat financé par une vente non exécutée | p. 4, 18, 43 | 🟡 papier : la vente est remplie avant l'achat dans le même cycle ; à prouver par test dédié | test « vente refusée → achat non financé » |
| Dimensionnement sur prix futur | p. 2, 18 | ✅ P0 : réévaluation sur trésorerie restante ; décision sur bougies closes | — |
| Doublons d'achats / ventes (SENT ×3, ZEUS ×4) | p. 3, 23 | 🟡 renouvellement par stratégie (P0) ; identifiants intent/order/fill non liés de bout en bout | lien intent→order→fill + test SIGKILL (contrat Dote 18) |
| Désynchronisation au redémarrage | p. 5, 23 | ✅ 2 tests de reprise (`test_patch16_reprise.py`) | cas Dote « vente appliquée deux fois » (0,0001 BTC) à reproduire |
| Ordres UNKNOWN | p. 23 | 🟡 réconciliation Patch 15 ; NOT_PLACED / pause Guardian à vérifier | interdiction de resoumission UNKNOWN : test |
| Ventes partielles / reliquats | p. 5, 6 | 🟡 | ne comptabiliser que les quantités exécutées : test partiel/intégral |
| Valorisation / drawdown NAV | p. 4, 6 (+10/−10/−10 simultanés) | 🟡 `backend/research/portefeuille.py` est figé ; le nouveau labo valorise aux exécutions | drawdown NAV agrégé par instant dans `backend/essai` (pas de modification des fichiers figés) |
| Départage alphabétique | p. 2, 4, 23, 24 | ✅ moteur actif : classement par avantage puis t (P0) ; ✅ labo : égalité en tête → abstention | égalités exactes du moteur actif : abstention ou RVOL24 causal (à décider, 100 permutations fixes) |
| Frais, spread, glissement | p. 42, 46 | ✅ `cout_aller_retour` exact (frais + demi-écart + glissement à chaque ordre) | — |
| Stop abaissé après perte de méta | p. 5 | ✅ P0 : stop reconstitué figé, jamais abaissé | — |
| Minima Bitvavo | p. 5 (420 marchés : 0/420 protégeables à 5,02 €, 418/420 à 6 €) | 🟡 contrôles min/pas existants | refuser une entrée dont le stop protégé ne passerait pas le minimum (≥ 6 € indicatif, par marché) |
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

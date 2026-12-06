# NELYQOR TRADING — Audit complet du moteur (5 décembre 2026)

Branche auditée : `claude/new-session-cv44ga` (commit 4439d5e, contient `main`).

Méthode :
- lecture directe du code ;
- sondes exécutées sur le code réel (`scratchpad/sonde.py`, résultats ci-dessous) ;
- suite de tests complète (section 13).

Aucun fichier du moteur n'a été modifié, rien n'a été déployé, et le trading réel reste désactivé.

**Légende des états :**
- ✅ fonctionnelle et vérifiée ;
- 🟡 présente mais incomplète ;
- 🔵 présente mais non exploitée par le moteur ;
- ⛔ absente ;
- ❌ défectueuse.

---

## 0. Ce que le robot fait réellement aujourd'hui

Le robot contient **deux systèmes distincts** :

| | Moteur ACTIF (seul à passer des ordres, simulation) | Observateurs PATCH 14 (aucun ordre) |
|---|---|---|
| Fichiers | `backend/runner.py` `decide()` / `manage_positions()`, `backend/portfolio/decision.py`, `backend/strategies/base.py` | `backend/analyse/haute_frequence.py`, `strategies/adaptatif_direct.py`, `strategies/anticipation.py`, `execution/sortie_dynamique.py`, `strategies/evenementiel.py` |
| Données | bougies **1 h uniquement** (`runner.py:66`), carnet REST toutes les ~5 s | WebSocket : carnet + transactions, chaque seconde, **30 marchés au plus** (`ws_feed.py:77`) |
| Cadence de décision | une fois par **60 s** (`runner.py:2264`) ; le signal ne change qu'à la clôture horaire | chaque seconde / chaque minute clôturée |
| Stratégies | momentum, breakout, mean_reversion, trend_following, swing, rebound (paramètres « candidats, NON validés », `config/strategies.json`) | 3 méthodes d'anticipation, 5 configurations adaptatives, sorties dynamiques, événementiel |
| Effet sur le portefeuille | achète / vend dans le portefeuille simulé de 100 € | portefeuilles **virtuels** 100 € / 500 € et journaux ; **aucune influence** sur le moteur actif |

**Conclusion principale.** Toute l'intelligence « court terme » du PATCH 14 n'intervient pas dans les décisions réelles du portefeuille simulé :
- l'analyse à la seconde ;
- les temporalités 3 à 60 min ;
- les régimes ;
- les sorties dynamiques ;
- le rachat.

Elle est calculée, affichée et apprise en **observation**. Le moteur qui décide réellement est un moteur **horaire** :
- il réévalue ses positions une fois par minute sur des bougies de 1 h ;
- son stop est **fixe** (2,5 ATR à l'entrée, jamais remonté) ;
- sa sortie « thèse invalidée » est **bloquée pendant 3 heures**.

Ce découpage est volontaire, car aucune variante n'a démontré d'espérance nette positive : les études PATCH 14 concluent « rester en euros ». Il signifie cependant que le robot n'est **pas encore** le robot court terme réactif décrit dans votre vision.

---

## 1. Analyse permanente du marché

| Fonction | État | Preuve (fichier:ligne) | Constat |
|---|---|---|---|
| Analyse permanente | ✅ (moteur actif) | `runner.py:1715` | Tous les marchés EUR éligibles sont évalués à chaque cycle de 60 s. |
| Actualisation chaque seconde | 🔵 | `runner.py:836` `hf_seconde`, `haute_frequence.py:224` | L'actualisation se fait chaque seconde, mais seulement pour 30 marchés au plus (`ws_feed.py:77`). Le moteur actif ne lit pas ces photographies : il ne s'en sert que pour avancer la revue d'une position dont le stop est franchi (`runner.py:871`). |
| Détection des débuts de hausse, accélérations, corrections et retournements | 🔵 | `anticipation.py`, `sortie_dynamique.py` (score de retournement à 7 critères), `adaptative.py` `regime()` | Calculée en observation seulement. |
| Comportement historique propre à chaque crypto | 🟡 | `decision.py:63` `forward_outcomes` | Le moteur actif estime l'espérance de chaque stratégie à partir des signaux passés **du même marché** (≥ 20 signaux indépendants), mais uniquement sur des bougies de 1 h et un horizon fixe ≤ 24 h. |
| Volumes, liquidité, tendance, pression acheteuse ou vendeuse | 🟡 | `haute_frequence.py:186-215` | Pression, afflux, déséquilibre du carnet et liquidité sont mesurés chaque seconde, mais ne sont utilisés que par les observateurs. Le moteur actif n'utilise que le volume 24 h, le spread, la profondeur au meilleur niveau et les indicateurs horaires. |
| Classement des opportunités par potentiel réel | ❌ | `runner.py:1715` | Les marchés sont traités dans **l'ordre de la cote Bitvavo** (alphabétique), et la trésorerie est consommée par le premier achat accepté. Quand la trésorerie est limitée, une opportunité moins bonne mais placée plus tôt dans l'alphabet passe avant une meilleure. Le score `score_selection` (`adaptatif_direct.py:37`) ne sert qu'à choisir les 30 marchés du WebSocket. |

Anomalies secondaires :
- **Cercle de sélection du WebSocket** (`runner.py:2143`) : seuls les marchés déjà suivis reçoivent un score. Les marchés non suivis sont classés au volume, et un score ancien d'un marché sorti du suivi n'est jamais effacé.
- **Rafraîchissement limité** (`runner.py:2274`) : les bougies horaires ne sont relues que pour 20 marchés par cycle. Comme toutes les bougies horaires se clôturent en même temps, avec plus de 20 marchés éligibles les derniers ont plusieurs minutes de retard chaque heure.

## 2. Analyse des 21 horizons

Sonde exécutée (`haute_frequence.UNITES_MIN`) :
- horizons réellement calculés : **3, 5, 10, 30, 60 min** (observation) et **1 h** (moteur actif) ;
- horizons demandés absents : **1** (comme horizon décisionnel), **15, 20, 40, 50 min, 2 à 12 h et 24 h**, soit 17 des 21.

| Fonction | État | Constat |
|---|---|---|
| 1 min | 🟡 | Ces bougies sont la matière première de l'analyse haute fréquence, mais ne constituent plus un horizon de décision depuis la correction du PATCH 14. |
| 5, 10, 30 min, 1 h | 🔵 | Calculées et affichées (tendance « haussière / plate / baissière » sur 6 bougies), mais aucune décision du moteur actif ne les utilise. |
| 15, 20, 40, 50 min ; 2 à 12 h ; 24 h | ⛔ | Absentes du moteur. Les graphiques 4 h et 1 j de la fiche position (`runner.py:96`) servent uniquement à l'affichage. |
| Choix de l'unité selon l'opportunité | ⛔ | Aucun mécanisme ne choisit un horizon. Chaque stratégie active a un horizon d'estimation fixe : `min(24, max_bars)` heures (`decision.py:214`). |
| Influence réelle sur les décisions | ❌ pour le moteur actif | Seule la bougie de 1 h influence les décisions. |

L'historique ajoute une contrainte :
- seules 300 minutes de 1 min sont chargées au démarrage (`runner.py:1030`), et la mémoire est bornée à 24 h ;
- l'unité 60 min ne dispose donc que d'environ 5 bougies au démarrage ;
- un horizon de 12 ou 24 h exigerait les bougies horaires et journalières REST, déjà disponibles côté moteur actif.

## 3. Intelligence des achats

| Fonction | État | Constat |
|---|---|---|
| Quelle crypto | ❌ | Il n'y a pas de comparaison entre marchés : premier arrivé, premier servi (§1). |
| Quand acheter | 🟡 | Signal d'une stratégie sur la bougie horaire clôturée. Le délai va jusqu'à 60 min après le début du mouvement, plus 60 s. L'entrée anticipée à la seconde existe, mais seulement en observation. |
| Combien | ✅ | Le montant combine plusieurs bornes (`decision.py:255-330`) : fraction log-croissance/CVaR, Kelly fractionné, plafonds selon risque et confiance, décote de corrélation, montant minimal protégeable, minimums Bitvavo et plafonds du Guardian. |
| Hausse qui commence ou en fin de course | ⛔ (actif) / 🔵 (observation) | Le moteur actif ne mesure pas l'épuisement d'une hausse. `anticipation.py` le fait en observation. |
| Repli : opportunité ou retournement | 🟡 | Les stratégies `mean_reversion`, `rebound` et `swing` achètent des replis selon des règles fixes. Aucune distinction dynamique n'est faite en direct. |
| Potentiel suffisant face aux frais | 🟡 **coût sous-estimé** | `decision.py:209` ne compte qu'**un demi-spread** pour l'aller-retour, alors qu'acheter au ask puis revendre au bid coûte un spread complet, et ne compte **aucun glissement**. Sonde à 20 bps de spread : 0,602 % compté contre 0,702 % réel, soit une erreur d'environ 0,10 point par transaction, en faveur de l'achat. |
| Précipitation et excès de prudence | 🟡 | Le seuil exige une borne basse positive à k = 2 erreurs types, ce qui est prudent. Les profils (`profils.py`) peuvent réduire la taille au lieu de refuser. |

**Incohérence importante :**
- l'espérance qui justifie un achat suppose une **sortie à horizon fixe** (`forward_outcomes`, ≤ 24 h) ;
- la position est en réalité gérée autrement : stop fixe, sortie de thèse et durée maximale jusqu'à **500 h** pour trend_following (`config/strategies.json`) ;
- l'estimation ne mesure donc pas la transaction réellement exécutée.

## 4. Gestion du capital

| Fonction | État | Constat |
|---|---|---|
| Capital total, disponible, investi | ✅ | Journal des exécutions (`accounting/ledger.py`) : `value_eur`, `cash`, et `_exposure` augmenté des achats en attente (`runner.py:1823`, `1732`). |
| Résultats réalisés et latents, frais réels | ✅ | Frais prélevés exécution par exécution par le simulateur (`simulator.py:136`) et comptabilisés dans le journal. |
| Exposition par crypto | ✅ | `max_position_fraction` 35 %, exposition totale ≤ 90 %, réserve 10 % (`config/hard_limits.json`), contrôlée par le Guardian. |
| Pas de double comptage ni de surinvestissement | ✅ | Les achats en attente sont inclus dans l'exposition, avec au plus 3 achats actifs simultanés. Le renforcement d'une position perdante est refusé (`decision.py:286`). |
| Nouvelles opportunités contre positions détenues | 🟡 | `_consider_reallocation` (`runner.py:1832`) ne se déclenche que si l'achat est bloqué **faute de liquidités**. Il n'y a pas de comparaison permanente du type « la position détenue rapporte-t-elle encore plus qu'une alternative ? ». |
| 100 € et 500 € | 🟡 | Moteur actif : 100 € fictifs (`config.py:124`), soit 35 € au plus par position et 3 à 5 positions selon les minimums. 500 € : uniquement dans le portefeuille virtuel adaptatif et au laboratoire, et le moteur actif ne l'a jamais exécuté. Le portefeuille virtuel a fait **0 achat**, faute d'espérance apprise positive : c'est le comportement attendu. |

## 5. Surveillance des positions en direct

| Fonction | État | Constat |
|---|---|---|
| Réévaluation continue | 🟡 | Moteur actif : toutes les 60 s, sur bougie de 1 h. Le stop natif du simulateur est vérifié toutes les ~5 s sur le meilleur bid (`runner.py:491`). |
| Hausse qui continue, momentum qui faiblit, repli ou retournement | 🔵 | `sortie_dynamique.py` évalue chaque seconde toutes les positions détenues (`runner.py:866-873`), mais **n'agit pas** : il n'y a ni vente, ni stop modifié, seulement un journal et une comparaison. |
| Réallocation après frais | 🟡 | Voir §4 : seulement quand la trésorerie manque. |
| Influence sur la vente | ❌ (actif) | Les seules causes de vente du moteur actif sont : stop atteint, signal de sortie de la stratégie (après 3 h), durée maximale, ou réallocation (`decision.py:356-379`). |

## 6. Ventes et rachats

| Fonction | État | Constat |
|---|---|---|
| Sécuriser progressivement les gains | ⛔ (actif) / 🔵 (observation) | Le stop est **fixé à l'entrée et jamais relevé**. La méta n'est écrite qu'à l'achat (`runner.py:1772`). Les paramètres `atr_trail_mult`, `take_profit_partial_r` et `partial_fraction` de `config/strategies.json` **ne sont lus par aucun code du moteur**, seulement par les études. Le seuil de rentabilité et le verrouillage de 50 % du gain existent dans `sortie_dynamique.py`, en observation. |
| Essoufflement | 🔵 | Uniquement dans le score de retournement observé. |
| Éviter les ventes prématurées | ✅ | Pas de vente sur une simple baisse : confirmation de 3 s en observation, et seuls le stop ou le signal de sortie déclenchent une vente active. |
| Couper les pertes quand l'hypothèse est invalide | 🟡 | **Bloqué pendant 3 h** (`min_hold_bars=3`, `decision.py:368`, confirmé par la sonde). Seul le stop protège pendant cette période. Cela contredit « ne pas conserver artificiellement une position pendant une durée fixe ». |
| Rachat indépendant | 🔵 / ⛔ | Moteur actif : rien n'empêche ni n'organise un rachat. En particulier, **aucun délai après une vente** : `cooldown_bars` est défini mais jamais lu, donc un même signal peut racheter au cycle suivant. Le rachat observé (`sortie_dynamique.py`) n'apporte rien dans les études. |
| Objectifs adaptatifs | 🔵 | `objectifs_prix` (`decision.py:140`) n'est qu'informatif. |
| Protections d'urgence indépendantes | ✅ | Le stop natif est posé et relu (`_manage_one`), avec audit en fin de chaque cycle (`runner.py:1646`), notification si une position n'est pas protégée et procédure de récupération PATCH 13. Il est indépendant des décisions stratégiques. |

Anomalie : si la méta d'une position est perdue, le stop est **recalculé à chaque appel** depuis la dernière clôture moins 2,5 ATR (`runner.py:648`). Ce niveau peut **baisser** d'un cycle à l'autre, ce qui contredit « ne jamais abaisser une protection ». Le cas est rare : il faut un crash entre l'achat et l'écriture de la méta, ou une position importée.

## 7. Court terme (priorité principale)

| Point | Mesure réelle |
|---|---|
| Rapidité de décision, moteur actif | Signal horaire, donc jusqu'à 60 min de retard sur le mouvement, plus un cycle de 60 s, plus jusqu'à 20 marchés relus par cycle. Les ventes sur stop sont vérifiées toutes les ~5 s. |
| Rapidité, observateurs | Analyse ≈ 1 s (durée médiane publiée dans `haute_frequence.mesures`), décision adaptative à la minute clôturée, gestion des positions virtuelles à la seconde. |
| Qualité des entrées et sorties | Sans résultat probant : aucune configuration court terme n'a d'espérance nette positive après coûts (études PATCH 14 : 0,33 à 0,84 % de coût par ordre). |
| Rentabilité nette | **Non démontrée.** Aucune stratégie n'est déclarée rentable. |
| Occasions manquées | Pas mesurées pour le moteur actif. Le journal `opportunites` le fait pour les observateurs. |
| Achats et ventes trop rapprochés | Le moteur actif n'a **aucun délai de réentrée** (§6). Le minimum de 3 h de détention limite les allers-retours, mais d'une manière contraire à l'objectif. |

## 8. Moyen terme (priorité secondaire)

- 🟡 Le moteur actif est en pratique un moteur de moyen terme : bougies de 1 h et horizons de 48 à 500 h.
- ⛔ Il n'y a aucune adaptation automatique de l'horizon à l'opportunité.
- 🟡 Les données par position sont conservées dans la méta et l'archive d'ouverture (`runner.py:1058`) : stratégie, motif, stop, date d'entrée et règles de sortie. L'**horizon** n'est pas un champ distinct, il est implicite dans `max_bars`.
- Il n'y a pas de confusion entre court et moyen terme, simplement parce que le court terme n'est pas actif.

## 9. Momentum relatif (M1, M2) : compatibilité

- ⛔ Absent du moteur actif. Aucune comparaison à Bitcoin ni aucun classement transversal n'est fait en direct (aucune référence à BTC-EUR hors `research/`).
- **Compatibilité :**
  - Le simulateur transversal `backend/research/xsection_v4.py` (figé, vérifié par `tests/test_xsection_v4.py`) accepte une stratégie qui produit des **poids cibles par marché à chaque bougie**. C'est exactement la forme de M1, M2 et de leur combinaison. Le **laboratoire** est donc compatible sans modification des fichiers figés, via un nouveau script `scripts/etude_momentum_relatif.py`.
  - Le **moteur actif** n'est pas compatible en l'état : `DecisionEngine.evaluate_entry` évalue un marché à la fois. M1 et M2 exigent un **classement de tous les marchés au même instant**. Il faut une couche de classement placée **avant** la boucle `for mk, st in self.states.items()`, qui corrigerait aussi le défaut ❌ du §1.
  - La surveillance après achat et la distinction repli / retournement peuvent réutiliser `SuiviDynamique` (`sortie_dynamique.py`) et les photographies haute fréquence.
- Ces variantes ne sont pas validées financièrement, et rien n'est activé.

## 10. Apprentissage

| Élément | État | Où |
|---|---|---|
| Raisons de chaque achat et vente | ✅ | Table `decisions` (`runner.py:1510`), archive d'ouverture, journal `opportunites`. |
| Opportunités refusées | ✅ | `decisions` avec `hypothetical=1`, un enregistrement par cycle de 60 s. Volume élevé, purgé par `purge_history`. |
| Erreurs et réussites | ✅ (observateurs) / 🟡 (actif) | Table `apprentissage` (réussite ou échec, persistante). Pour le moteur actif, le bilan fait des allers-retours (`learning/bilan.py`). |
| Évolution après la vente (5 min à 24 h) | 🟡 | Fiches de `sortie_dynamique.py`, uniquement pour les marchés suivis par le WebSocket. |
| Performance par stratégie | ✅ | `learning/bilan.py` (moteur actif) et `persistance.statistiques` (observateurs). |
| Conservé après redémarrage | ✅ | Tests `test_patch14_persistance.py`. Exception volontaire : les signaux virtuels en cours ne sont pas repris. |
| Amélioration des décisions futures | 🟡 | L'apprentissage adaptatif conditionne les achats **virtuels** (n ≥ 30 et borne basse > 0). L'apprentissage « en ombre » du moteur actif (`learning/apprentissage.py`) ne s'applique jamais sans validation du propriétaire. C'est conforme à la règle, mais le moteur actif n'apprend donc rien en direct. |

## 11. Audit technique et financier

| Sujet | État | Constat |
|---|---|---|
| Données périmées ou manquantes | ✅ | Le Guardian refuse un achat au-delà de 15 s (`max_stale_ms`) et applique 120 s pour une sortie de protection. Il détecte aussi un flux figé (`runner.py:444`) et un carnet WebSocket incohérent (`WS_BLOCKING`). Les observateurs ignorent les données de plus de 10 s. |
| Biais temporels | ✅ | Bougie en cours exclue (`runner.py:504`), issues passées calculées uniquement sur des fenêtres terminées (`decision.py:63`), observateurs sur minutes clôturées seulement. |
| Biais du simulateur | 🟡 | Le carnet papier n'a **qu'un niveau**, celui du ticker REST : pas de profondeur et aucune latence. Une sortie sur stop s'exécute au bid observé toutes les ~5 s. C'est légèrement optimiste pour 500 € sur des marchés peu profonds, et négligeable pour 100 € sur des marchés liquides. |
| Calcul de rentabilité | ❌ partiel | Demi-spread au lieu d'un spread complet, et aucun glissement (§3). L'horizon d'estimation diffère de la gestion réelle (§3). |
| Achats et ventes en double | ✅ | Une seule entrée par marché et par cycle, intentions idempotentes (`execution/engine.py`), clé unique dans l'apprentissage. |
| Positions désynchronisées | ✅ | Journal relu, réconciliation du réel toutes les 5 min, ordres ouverts comparés au démarrage, fiches retirées après clôture (`runner.py:1546`). |
| Arrêts de protection | ✅ / ❌ | Pose, relecture et audit sont vérifiés. Défauts : stop jamais relevé, et cas « méta perdue » qui peut baisser le stop (§6). |
| Minimums Bitvavo | ✅ | Pris en compte par le simulateur, le dimensionnement et le montant minimal protégeable, sans renforcement pour atteindre un minimum (PATCH 13). |
| Frais, spread, glissement | 🟡 | Les frais sont réels dans le journal. Le spread et le glissement sont sous-estimés dans l'**estimation** d'entrée seulement. |
| Restauration après redémarrage | ✅ | Positions et méta (kv), simulateur rejoué (`_replay_paper_state`), stops reposés au cycle suivant, observateurs restaurés. |
| Détail mineur | 🟡 | L'observateur adaptatif exige 300 minutes **clôturées**, mais seules 300 sont chargées, dont la minute en cours. Le marché reste donc « données insuffisantes » une minute de plus (sonde : « 299 minutes < 300 »). |

## 12. Synthèse des états

| État | Fonctions |
|---|---|
| ✅ fonctionnelle et vérifiée | Dimensionnement et capital, absence de double comptage, protections d'urgence, données périmées, biais temporels, minimums Bitvavo, journal des décisions et refus, persistance, restauration |
| 🟡 incomplète | Comportement par crypto, rapidité, réallocation, ventes de thèse, coût d'entrée, 100 €/500 €, apprentissage appliqué, simulateur, horizon par position |
| 🔵 non exploitée | Analyse à la seconde, temporalités 3 à 60 min, anticipation, régimes, sorties dynamiques, rachat, pression et carnet, `court_terme.py` (études seulement) |
| ⛔ absente | Horizons 15, 20, 40, 50 min, 2 à 12 h et 24 h ; choix d'horizon ; stop suiveur et prise de gain partielle actifs ; délai de réentrée ; détection de fin de hausse active ; momentum relatif M1/M2 |
| ❌ défectueuse | Classement des opportunités (ordre alphabétique) ; coût aller-retour sous-estimé ; incohérence entre horizon estimé et gestion réelle ; paramètres de sortie configurés mais ignorés ; stop recalculable à la baisse si la méta est perdue ; sortie de thèse bloquée 3 h |

## 13. Tests réellement exécutés

- `pytest -q tests/` (rôle `lab`) sur 4439d5e : **1001 réussis, 1 ignoré**, 0 échec (4 min 07 s). Les commits fusionnés ensuite (dd722f1 et ses prédécesseurs) touchent seulement l'affichage des portefeuilles et ne changent aucun constat.
- Sonde `scratchpad/sonde.py` (exécutée), résultats :
  - horizons calculés `(3, 5, 10, 30, 60)` ;
  - horizons absents `[1, 15, 20, 40, 50, 120 … 720, 1440]` ;
  - coût aller-retour du moteur actif 0,6019 % contre 0,7019 % avec le spread complet (spread 20 bps) ;
  - `min_hold_bars` = 3 bougies de 1 h ;
  - observateur adaptatif avec 300 minutes chargées : « données insuffisantes, 299 minutes ».
- Vérifications par recherche dans le code :
  - `atr_trail_mult`, `take_profit_partial_r`, `partial_fraction`, `cooldown_bars`, `realloc_hysteresis` ne sont lus par aucun module du moteur actif ;
  - la méta `stop` n'est écrite qu'à l'achat (`runner.py:1009`, `1772`).

## 14. Plan d'amélioration par priorité

Rien de ce qui suit n'est appliqué. Chaque point nécessite votre validation. Toute nouvelle règle de décision passe d'abord par l'observation et le laboratoire.

**P0 — corrections sans changement de stratégie (sûres, à faire en premier)**
1. **Classement des opportunités** : évaluer tous les marchés, puis trier les propositions d'achat par borne basse d'espérance nette par euro de risque **avant** d'engager la trésorerie (`runner.py:1715-1776`). Cela corrige l'ordre alphabétique.
2. **Coût aller-retour exact** : spread complet et glissement plafonné, avec le même modèle que les études (`decision.py:209`). Effet : moins d'achats marginaux. Ce n'est pas un assouplissement.
3. **Stop jamais abaissé si la méta est perdue** : figer le stop recalculé dans la méta à la première lecture (`runner.py:644-648`).
4. **Délai de réentrée** : lire `cooldown_bars` (déjà configuré) après une vente sur le même marché.
5. Détail : 301 minutes chargées pour l'observateur adaptatif.

**P1 — gestion active des sorties (après comparaison en observation, que le code fait déjà)**

6. Activer, **sur validation**, un sous-ensemble des sorties dynamiques pour le moteur actif :
   - relèvement du stop au seuil de rentabilité, puis verrouillage d'une part du gain ;
   - stops **jamais abaissés** ;
   - protection d'urgence inchangée et indépendante.

   Les données d'observation accumulées (table `apprentissage`, source `sorties_dynamiques`) servent de preuve.
7. Remplacer le blocage fixe de 3 h par une invalidation de thèse évaluée dès l'entrée, avec confirmation (hystérésis) plutôt qu'une durée.
8. Aligner l'estimation sur la gestion réelle : simuler, sur les signaux passés, la **même** règle de sortie que celle appliquée en direct.

**P2 — horizons et court terme**

9. Ajouter les horizons manquants :
   - 15, 20, 40, 50 min à partir des bougies de 1 min ;
   - 2 à 12 h et 24 h à partir des bougies horaires déjà en base (agrégation causale, comme `xsection_v4.aggregate`).
10. Choisir l'horizon par opportunité : chaque configuration est évaluée par horizon, on retient l'horizon dont la borne basse nette est la meilleure, et l'horizon est enregistré dans la méta de la position.
11. Élargir le WebSocket au-delà de 30 marchés si la charge le permet (durée d'analyse mesurée aujourd'hui en millisecondes), et effacer les scores obsolètes.

**P3 — momentum relatif (recherche)**

12. Script de laboratoire M1, M2 et combinaison sur `xsection_v4` : sans lookahead, sur la même grille de coûts que les études PATCH 14, à 100 € et 500 €, avec découpage apprentissage / test.
13. En cas de preuve suffisante seulement, ajouter une couche de classement transversal dans le moteur, en observation d'abord (portefeuilles virtuels existants).

**À conserver** : Guardian, limites dures, protections natives, journal comptable, persistance, observateurs, minimums PATCH 13, séparation des services.

**À supprimer ou nettoyer** :
- paramètres de sortie morts dans `config/strategies.json`, ou les brancher (P1) ;
- `strategies/court_terme.py`, utilisé seulement par une étude : le garder comme référence de laboratoire, mais le documenter comme tel.

**À ajouter** : P0 à P3 ci-dessus.

Ces corrections ne promettent aucune rentabilité. Les études disponibles montrent qu'aucune configuration n'est aujourd'hui rentable après coûts. Les corrections P0 rendent le robot plus juste, sans le rendre plus actif.

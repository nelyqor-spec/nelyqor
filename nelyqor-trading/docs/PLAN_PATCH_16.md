# PATCH 16 — Plan : du moteur horaire au moteur court terme réel

Point de départ : la branche `claude/new-session-cv44ga`, qui contient maintenant le PATCH 15 (`claude/patch-15a-audit`) et le P0 du PATCH 16.

Règles qui valent pour toutes les étapes :
- trading réel désactivé ;
- aucun déploiement sans votre validation ;
- aucune activation automatique ;
- aucun seuil statistique abaissé pour provoquer des achats.

## 0. Comparaison avec le PATCH 15 (faite avant toute modification)

| Défaut de l'audit | Situation dans le PATCH 15 | Action PATCH 16 |
|---|---|---|
| Estimation à horizon fixe, différente de la gestion réelle | **Corrigé** (`strategies/cycle.py`, une même fonction pour le moteur et le laboratoire) | Conservé |
| Rachat immédiat sur un signal persistant | **Corrigé** (renouvellement de configuration, sans délai arbitraire) | Complété : mémoire **par stratégie** |
| Seuil t trop bas (tests multiples) | **Corrigé** (Bonferroni) | Conservé |
| Classement alphabétique des opportunités | Présent | **Corrigé (P0)** |
| Coût aller-retour sous-estimé | Corrigé dans les cycles, mais pas dans la thèse et l'affichage | **Corrigé (P0)**, formule unique `cout_aller_retour` |
| Stop reconstitué qui peut baisser | Présent | **Corrigé (P0)**, stop figé en base et en mémoire |
| 20 marchés relus par cycle, décisions sur données en retard | Présent | **Corrigé (P0)** |
| Stop jamais relevé, sortie bloquée 3 h, sorties dynamiques non exploitées | Présent ; variantes « suiveur / partiel / sans durée minimale » ajoutées **au laboratoire** | P1 |
| 21 horizons, choix d'horizon, court terme réel | 3 horizons (15 min, 1 h, 1 j) en observation ; positions par horizon préparées | P2 |
| Momentum relatif | Expériences au laboratoire (momentum temporel, rotation, conditionnement BTC) | P3 |
| Portefeuilles adaptatifs | **Arrêtés et archivés** (`ADAPTATIFS_ACTIFS = False`) | Remplacés par le moteur d'essai (§1) |

Vérifications demandées :
- **Causalité du simulateur** : invariance au préfixe des 6 stratégies, du régime et de l'estimation du cycle (`tests/test_patch16_causalite.py`). Aucun écart.
- **Reprise après crash** (`tests/test_patch16_reprise.py`) : positions, trésorerie, stop et protection identiques après redémarrage, sans aucun doublon. Avec méta perdue, le stop reconstitué reste figé et la protection n'est jamais abaissée.
- **Protections** : les tests des phases 6 et 13 et du PATCH 6 sont toujours verts.

Suite complète : 1 112 tests réussis, 1 ignoré.

## 1. Architecture commune : le moteur d'essai (simulation isolée)

Votre demande : les analyses doivent **décider réellement**, mais être éprouvées avant de toucher le portefeuille principal. D'où un **moteur d'essai**, qui tourne dans le processus moteur sur les mêmes données en direct que le portefeuille principal.

**Composants :**
- `backend/essai/portefeuille.py` :
  - un portefeuille simulé par méthode testée (100 € et 500 €) ;
  - comptabilité du **même** grand livre (`accounting/ledger.py`) ;
  - exécution par le **même** simulateur (`execution/simulator.py`) sur le carnet réel ;
  - **mêmes** contrôles du Guardian et mêmes minimums Bitvavo.

  À la différence des anciens portefeuilles adaptatifs, ce n'est pas une comptabilité parallèle simplifiée.
- `backend/essai/interfaces.py`, avec trois interfaces :
  - `Methode.evaluer(contexte) -> list[Intention]` : marché, horizon, montant demandé, thèse, invalidation, stop d'urgence ;
  - `MethodeClassement.classer(univers, t) -> list[(marché, score, horizon)]` : forme des méthodes transversales (M1, M2) ;
  - `PolitiqueSortie.evaluer(position, contexte) -> Decision` : conserver, relever le stop, réduire ou vendre. Le stop ne peut jamais être abaissé ; c'est imposé par l'interface et testé.
- **Contexte** : un objet en lecture seule fourni à chaque appel. Il contient :
  - les bougies des 21 horizons, clôturées uniquement ;
  - la photographie à la seconde (`analyse/haute_frequence.py`) ;
  - le capital, les positions et les coûts exacts (`cout_aller_retour`).
- **Registre des méthodes** : chaque méthode a un statut :
  - `laboratoire` : historique seulement ;
  - `essai` : moteur d'essai, en direct, en simulation ;
  - `candidate` : critères atteints, en attente de votre décision ;
  - `active` : portefeuille principal, en simulation.

  Le passage à `active` exige une **commande signée par le propriétaire**, comme les mises à jour.
- **Comparaison permanente** : pour chaque méthode d'essai et pour le portefeuille principal, le tableau publié contient :
  - résultat net, frais, nombre de positions, part gagnante, perte maximale ;
  - occasions refusées et évolution après la vente ;
  - allers-retours rapprochés.
- **Mêmes méthodes au laboratoire** : les interfaces sont appelées par `research/portefeuille.py` et `research/xsection_v4.py` sur l'historique, avec les mêmes `cycle.Regles`. Une méthode n'est donc écrite qu'**une fois**.

**Critères d'acceptation de l'architecture (A) :**
- A1 : une méthode de test contrôlée achète, surveille, relève son stop et vend dans le moteur d'essai, puis est rejouée au laboratoire. Les deux produisent les mêmes décisions sur les mêmes bougies (test de rejeu).
- A2 : le portefeuille principal ne change pas quand une méthode d'essai achète ou vend. Les comptabilités sont séparées : aucun euro transféré, aucune position partagée.
- A3 : après un crash, chaque portefeuille d'essai est reconstruit depuis son journal, sans doublon.
- A4 : le CPU ajouté est ≤ 20 % d'un cœur et la mémoire ≤ 300 Mo à 60 marchés. La mesure est publiée.

## 2. P1 — gestion intelligente des investissements

| # | Travail | Critère d'acceptation (mesurable) |
|---|---|---|
| P1.1 | **Surveillance permanente** : chaque position (principal et essai) est réévaluée à chaque seconde où le carnet WebSocket est frais (< 10 s), sinon à chaque cycle de 60 s. | Pour 100 % des positions détenues : âge de la dernière réévaluation ≤ 2 s quand le flux est frais, ≤ 70 s sinon. Délai p99 de la seconde d'analyse < 250 ms. Publié dans la santé du moteur. |
| P1.2 | **Sécurisation progressive** (`PolitiqueSortie`) : seuil de rentabilité, puis stop suiveur ATR ou part du gain verrouillée (variantes du PATCH 15 et des sorties dynamiques du PATCH 14). | **Laboratoire** : sur la période finale réservée, 100 € et 500 €, borne basse IC95 (bootstrap stationnaire) de la différence de résultat net contre la sortie standard > 0. En exécution dégradée, différence ≥ 0. **Essai** : 50 positions closes au moins, sans détérioration. **Invariant** : aucun stop abaissé (test sur 10 000 trajectoires aléatoires). |
| P1.3 | **Suppression du blocage de 3 h** : invalidation évaluée dès l'entrée, avec confirmation (hystérésis sur 2 évaluations consécutives) au lieu d'une durée. | Laboratoire : différence contre `min_hold = 3`, borne basse ≥ −0,05 % par position. Ventes sur invalidation suivies d'une reprise de plus de 1 % dans l'heure : pas davantage qu'avec `min_hold = 3`. Activation seulement après P1.2. |
| P1.4 | **Correction ou retournement** : score de retournement (7 critères du PATCH 14), étalonné sur les fiches « évolution après vente » (5 min à 24 h, table `apprentissage`). | Données hors échantillon, chronologiques. Décision « conserver pendant la correction » : espérance nette supérieure à la vente immédiate, borne basse > 0. Taux de faux « retournement » publié. |
| P1.5 | **Réallocation permanente** : la position détenue est comparée à la meilleure opportunité classée, après tous les frais. | Changement seulement si borne basse (gain nouveau − gain conservé) > coût du changement (2 allers-retours exacts). Aucun aller-retour A → B → A en moins de 6 h (test). Laboratoire : différence ≥ 0 contre l'absence de réallocation. |
| P1.6 | **Protections d'urgence indépendantes** : stop natif chez l'échange, posé et relu, audit en fin de cycle. | Toutes les politiques de sortie peuvent seulement **relever** le stop natif. Les tests d'invariant de protection des phases 6 et 13 restent verts. Panne d'une politique : le stop natif reste en place (test d'injection d'erreur). |

**Ordre** : P1.1 → P1.2 (essai) → P1.3 → P1.4 → P1.5.

Chaque élément passe par le laboratoire puis par le moteur d'essai. Il n'arrive dans le portefeuille principal qu'après votre accord.

## 3. P2 — le véritable moteur court terme

| # | Travail | Critère d'acceptation |
|---|---|---|
| P2.1 | **21 horizons**, construits de façon causale : 1, 5, 10, 15, 20, 30, 40, 50 min depuis les bougies de 1 min (WebSocket, plus 24 h d'historique REST) ; 1 à 12 h depuis les bougies horaires en base ; 24 h depuis les bougies journalières. | Invariance au préfixe sur les 21. Aucune bougie en formation marquée clôturée. Trous signalés, jamais comblés. Mémoire bornée (24 h de minutes par marché). |
| P2.2 | **Analyse chaque seconde** quand les données le permettent, sinon repli explicite (« données insuffisantes »). | Pour chaque marché suivi, part des secondes analysées et motif de chaque seconde manquée, publiés. Aucune décision sur une donnée de plus de 10 s. |
| P2.3 | **Choix de l'horizon par opportunité** : chaque méthode est évaluée par horizon. On retient l'horizon dont la borne basse nette (cycle complet, coûts exacts) est la meilleure. Le seuil est corrigé des tests multiples sur méthodes × horizons × marchés. | L'horizon retenu est enregistré dans la position (`positions_horizon.py`, 2 positions par crypto au plus, horizons distincts). Test : un horizon n'est jamais choisi sur une estimation de moins de 20 cycles. |
| P2.4 | **Surveillance élargie** du WebSocket de 30 à N marchés, N mesuré : on augmente par paliers (30, 60, 100) tant que les critères tiennent. | Analyse p99 < 250 ms, aucune tempête de resynchronisation (≤ 1 par marché et par heure), limites Bitvavo respectées (compteur de poids REST < 50 % du plafond). |
| P2.5 | **Décisions réelles en simulation** : les méthodes court terme achètent, surveillent, vendent et rachètent dans le moteur d'essai (§1). Rachat = nouvelle configuration indépendante, pas un délai. | Achats, ventes et rachats visibles avec leurs raisons. Allers-retours de moins de 15 min comptés et coûts publiés. Aucune vente et aucun rachat en double (identifiants d'intention). |
| P2.6 | **Moyen terme conservé** en priorité secondaire : le moteur horaire actuel reste actif. Une position garde sa stratégie, son motif, son horizon, sa protection et son historique propres. | Le moteur horaire n'a aucune régression (suite complète). Positions court et moyen terme distinctes, même sur une même crypto (`positions_horizon`), sans double vente. |

**Critère de passage d'une méthode court terme au portefeuille principal** (statut `candidate`) :
1. laboratoire : avantage net **robuste** sur la période finale réservée (borne basse > 0 après correction des tests multiples), y compris en exécution dégradée ;
2. moteur d'essai : au moins 100 positions closes, espérance nette par position avec borne basse > 0, perte maximale pas pire que celle du portefeuille principal ;
3. **votre autorisation explicite.**

Une méthode simplement « moins perdante » n'est jamais présentée comme rentable.

## 4. P3 — momentum relatif (M1, M2, combinaison)

- **Intégration sans reconstruire le moteur** : M1 (ajusté à Bitcoin), M2 (normalisé par la volatilité) et leur combinaison s'écrivent comme `MethodeClassement`. La persistance des hausses et la distinction repli / retournement s'écrivent comme `PolitiqueSortie`.
- Le moteur d'essai les exécute tels quels. Le laboratoire les rejoue avec `xsection_v4` et `research/portefeuille.py` (comptabilité 100 € / 500 €, minimums, coûts exacts).
- **Réception du dossier cumulatif** :
  - placer le code expérimental dans `backend/essai/methodes/` derrière ces interfaces, sans modifier les fichiers figés ;
  - enregistrer chaque variante dans le registre des essais (`docs/research/registre_essais.json`), qui comptabilise les tests multiples.
- **Critères :**
  - P3.1 : reproduction des résultats transmis sur les mêmes données, avec un écart ≤ 0,05 point par position ; tout écart plus grand est expliqué.
  - P3.2 : période finale réservée, mêmes règles que P2.
  - P3.3 : moteur d'essai, mêmes critères que P2.

  Aucune variante n'est considérée comme validée ni activée sans les trois, et sans votre accord.

## 5. Ordre de réalisation proposé

1. Architecture du moteur d'essai (critères A1 à A4), car elle porte tout le reste.
2. P1.1 (surveillance) et P1.2 (sécurisation) au laboratoire puis en essai.
3. P2.1 et P2.2 (21 horizons, analyse à la seconde), puis P2.3 (choix d'horizon).
4. P3, dès réception du dossier : les interfaces seront prêtes.
5. P1.3 à P1.5, P2.4 à P2.6, au fil des résultats.

Chaque étape fait l'objet d'un commit séparé avec ses tests. La suite complète passe à chaque étape.

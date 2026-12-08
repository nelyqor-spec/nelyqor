# PATCH 29 — Blocage des achats : audit, seuil, exploration contrôlée, apprentissage

Votre demande s'intitulait « PATCH 27 ». Ce numéro est déjà pris par le patch fusionné le 7 décembre (mode
expérimental), donc ce travail porte le numéro 29.

Branche : `claude/patch29-achats`, construite sur `claude/patch28-refus` (Patch 28, non fusionné). Le Patch 28 couvre
déjà deux corrections demandées ici :
* l'écart entre 65 hausses manquées au total et 71 dans le détail ;
* l'heure de prochaine analyse déjà dépassée.

**Rien n'est fusionné ni déployé.** Le trading réel reste désactivé. Le portefeuille de 500 € fictifs, son historique et
tout l'apprentissage sont conservés. Aucune stratégie n'est ajoutée et aucun seuil n'est abaissé.

## 1. Résumé

| Question | Réponse établie sur données réelles Bitvavo |
|---|---|
| Pourquoi le robot n'achète pas ? | La garde statistique refuse **tous** les signaux, et elle a raison : les six stratégies actives perdent après frais. Ce n'est ni un défaut technique, ni un double comptage des frais, ni le minimum d'ordre. |
| Les 26 refus statistiques (14 hausses) étaient-ils de bonnes occasions ? | Sur ~1 600 signaux réels comparables, ils perdent en moyenne **0,8 à 1,1 % par position** après frais (t de −2,1 à −4,5). 14 hausses sur 26 (53,8 %) ne sont pas distinguables du hasard. |
| Faut-il abaisser le seuil ? | **Non.** Aucun seuil plus bas, jusqu'à 0, n'est rentable sur les données inédites. Le seuil est conservé. |
| L'exploration contrôlée fonctionne-t-elle ? | Oui, mécaniquement : 77 et 132 achats fictifs en 60 jours. **Elle perd** : −8,11 € et −12,70 €. Elle reste **désactivée par défaut**, et seul vous pouvez l'activer. |
| Un signal valide déclenche-t-il un achat fictif ? | **Oui, de bout en bout** : garde, classement, invariants, Guardian, ordre fictif, remplissage, stop posé. Un test le démontre (`test_signal_valide_declenche_un_achat_fictif_de_bout_en_bout`). |

## 2. Audit du moteur d'achat

### Filtres, dans l'ordre où ils s'appliquent

1. **Éligibilité du marché** : statut, liquidité (≥ 50 000 € sur 24 h), écart achat/vente (≤ 0,8 %), données fraîches,
   flux WebSocket, anomalie, erreurs isolées, bougies en retard.
2. **Signal d'entrée** d'une stratégie active, lu sur la série glissante. Elle est recalculée à chaque clôture 5 min,
   donc sans attendre la clôture de l'heure.
3. **Signal non renouvelé** après un achat de la même stratégie.
4. **Signal obsolète** (nouveau, voir § 4).
5. **Garde statistique** :
   * au moins 250 bougies et 20 cycles complets ;
   * espérance nette positive ;
   * t ≥ seuil corrigé des tests multiples (3,95 pour 6 stratégies × 434 marchés).
6. **Filtres validés**, renforcement d'une position perdante, dimensionnement J(f).
7. **Minimum Bitvavo ou minimum protégeable** par un stop, budget de perte au stop, comparateur
   (marché / limite / attendre).
8. **Invariants**, stop sous le prix vivant, baleines (simulation), contrôles préalables, Guardian.

### Causes réelles des refus

Rejeu du vrai `DecisionEngine` sur 60 jours, sur 69 marchés :

* **Les 8 042 signaux sont tous refusés à l'étape 5 ou avant**, aucun n'atteignant le dimensionnement.
* Répartition sur ~22 000 signaux pris sur 20 mois :
  * espérance négative démontrée : 60 % ;
  * historique insuffisant : 33 % ;
  * seuil statistique non atteint : 7 %.
* Aucun signal n'a atteint le seuil, ni dans le rejeu ni dans l'étude.

### Frais, écart et glissement : double comptage ?

**Non.** Le coût est déduit **une seule fois**, dans la simulation des cycles (`cycle.simuler`) :
* frais preneur de 0,25 % par ordre ;
* demi-écart réel par ordre ;
* glissement de 0,10 % par ordre.

Les autres usages ne retirent rien à l'espérance :
* `cout_aller_retour` utilise la même formule, pour l'affichage et les objectifs ;
* la perte au stop et le minimum protégeable sont des bornes de risque.

Le glissement de 0,10 % est **prudent** pour des ordres de 5 à 60 €. Je l'ai donc testé à part (§ 3) : le retirer ne
change pas la conclusion.

### Les autres causes possibles écartées

* **Stratégies réellement en service.** Oui : elles produisent 6 000 à 9 000 signaux par jeu de données. Les
  stratégies expérimentales du Patch 27 (MS_moyen, MS_pre) n'achètent qu'avec votre autorisation, qui est désactivée par
  défaut.
* **Montant réduit sous le minimum.** Ce n'est pas la cause aujourd'hui, puisque aucun signal n'atteint le
  dimensionnement. Le mécanisme est correct :
  * en gestion automatique du risque, un montant d'au moins la moitié du minimum est porté au minimum, s'il reste dans
    le budget de risque ;
  * sinon l'achat est refusé avec un motif explicite, jamais forcé.
* **Journaux du moteur.** Chaque refus est publié avec son motif exact. Le Patch 28 distingue déjà les trois refus de la
  garde.

## 3. Le filtre statistique sur données réelles (`scripts/etude_patch29.py`)

**Pré-enregistrement.** Les règles sont dans l'en-tête du script et n'ont pas été ajustées après lecture.

**Méthode.**
* **Résultat réalisé de chaque signal** : le cycle complet du moteur (achat à l'ouverture suivante, stop de 2,5 ATR,
  invalidation, durée maximale, tous les coûts).
* **Garde au moment du signal** : statistiques connues à cette date seulement.

**Jeux de données.**
* DEV : 30 marchés principaux, 240 derniers jours ;
* TEST_A : mêmes marchés, de J−480 à J−240 ;
* TEST_B : 39 autres marchés, 240 derniers jours.

### Résultat réalisé par motif de refus

| Motif | DEV | TEST_A | TEST_B |
|---|---|---|---|
| Historique insuffisant | −0,66 % (n 1 992) | −1,06 % (n 2 343) | −0,74 % (n 2 914) |
| Espérance négative | −0,62 % (n 4 416) | −0,76 % (n 3 669) | −0,86 % (n 5 131) |
| **Seuil statistique non atteint** | **−0,84 %** (n 557, t −2,1) | **−1,12 %** (n 334, t −4,5) | **−1,11 %** (n 705, t −3,6) |
| Part gagnante (seuil non atteint) | 23,2 % | 24,9 % | 26,1 % |

### Seuils testés (signaux acceptés)

| Seuil t | DEV | TEST_A | TEST_B |
|---|---|---|---|
| 3,95 (moteur), 3,0 | 0 signal | 0 | 0 |
| 2,5 | 0 | 0 | 3 : −0,28 % |
| 2,0 | 0 | 4 : 0,00 % | 8 : −0,66 % |
| 1,645 | 0 | 11 : +0,08 % (t 0,1) | 11 : −1,18 % |
| 1,0 | 28 : −2,02 % | 33 : +0,98 % (t 1,65) | 56 : −1,77 % |
| 0 (espérance > 0 seulement) | 557 : −0,84 % | 334 : −1,12 % | 705 : −1,11 % |

**Règle de décision** : au moins 30 signaux, une moyenne positive et t > 2,45 sur les trois jeux. **Aucun seuil ne la
remplit : le seuil est conservé.**

**Le moteur surestime-t-il les risques ou sous-estime-t-il les gains ?** Non. Les signaux à espérance passée positive
perdent autant que les autres : le passé d'un marché ne prédit pas son prochain cycle.

### Sensibilité aux coûts

Résultat moyen des refus pour seuil statistique non atteint :

| Hypothèse de coûts | DEV | TEST_A | TEST_B |
|---|---|---|---|
| Coûts du moteur | −0,84 % | −1,12 % | −1,11 % |
| Sans glissement | −0,64 % | −0,81 % | −0,83 % |
| Frais faiseur 0,15 % et sans glissement | −0,51 % | −0,65 % | −0,61 % |
| **Avant tout coût** | −0,12 % | −0,09 % | −0,18 % |

Même sans aucun frais, ces signaux n'ont pas d'avantage. Les stratégies actives n'ont rien à capter.

## 4. Réactivité

**Ce qui existait déjà :**
* surveillance à la seconde (flux WebSocket, 30 marchés par défaut) ;
* réévaluation immédiate sur un mouvement ;
* décision complète chaque minute ;
* séries glissantes recalculées à chaque clôture 5 min : la décision n'attend pas la clôture horaire ;
* bougies 15 min pour les stratégies du Patch 27.

**Limite honnête.** Les six stratégies actives sont définies sur des bougies d'une heure (`base.py`, figé). Les faire
lire des bougies de 1 ou 30 minutes reviendrait à créer de nouvelles stratégies, ce que vous avez exclu. Les horizons
1, 5, 15, 30 et 60 min servent donc à **mesurer** (§ 6), pas à décider.

**Nouveau : signal obsolète.** L'espérance de la garde est mesurée sur des entrées faites à l'apparition du signal. Un
signal resté vrai plus de **3 bougies** est donc refusé (« achat trop tardif »).
* Cette protection ne peut que refuser.
* Elle s'applique à toutes les voies d'achat, y compris l'exploration.
* Son motif est publié à part (« Signal obsolète »).

## 5. Exploration contrôlée (simulation, désactivée par défaut)

Fichiers : `backend/portfolio/exploration.py` ; `decision.py` (`_tenter_exploration`) ; `runner.py` (contexte, journal,
invariants) ; API `GET /api/exploration` et `POST /api/control/exploration` (avec confirmation et protection CSRF) ;
carte « Exploration contrôlée » sur l'iPhone.

| Règle | Valeur |
|---|---|
| Motif accepté | **Seulement** « seuil statistique non atteint » : au moins 20 cycles, espérance nette positive, t sous le seuil |
| Jamais contournés | Historique insuffisant, espérance négative démontrée, signal obsolète ou non renouvelé, filtres, position ouverte, écart > 0,4 %, stop invalide, liquidité, données périmées, erreurs techniques, invariants, Guardian |
| Montant | Le plus petit montant permis entre 5 et 10 € (minimum Bitvavo ou protégeable par le stop) ; au-delà de 10 €, refus |
| Budget | 50 € au plus (et jamais plus de 10 % du capital fictif), toutes positions expérimentales confondues |
| Positions | 3 positions expérimentales simultanées au plus |
| Perte au stop | ≤ 1 % du capital fictif, frais compris |
| Marquage | Méthode « exploration contrôlée (PATCH 29) », `details.experimental.type = "exploration"`, journal `exploration_journal_simulation`, bilan après frais séparé |
| Classement | Toujours après les opportunités validées par la garde principale |

**Mesure sur données réelles** (§ 7) : 77 à 132 positions en 60 jours, 19 à 29 % de gagnantes, −8 à −13 €. Conforme au
§ 3 : environ −1 % par position.

**Recommandation** : n'activer l'exploration que pour **mesurer** en conditions réelles, en acceptant cette perte
fictive. Elle n'apporte aucune preuve de rentabilité, et le nombre d'achats ne mesure pas une amélioration.

## 6. Apprentissage des décisions (`backend/analyse/journal_decisions.py`)

**Ce qui est enregistré**, pour chaque opportunité acceptée ou refusée :
* le prix d'entrée exécutable (meilleure offre de vente) ;
* la raison exacte et son motif ;
* le prix vendable à 1, 5, 15, 30 et 60 min ;
* le résultat après frais à chaque horizon ;
* la qualité du point d'entrée : où se situe l'achat dans la fourchette de l'heure suivante, de 0 à 1 ;
* la qualité du point de sortie : sortie à 60 min comparée à la meilleure sortie de l'heure.

**Règles :**
* une entrée par marché, par stratégie et par heure ;
* un relevé n'utilise jamais un prix reçu avant son échéance ;
* les relevés en retard sont marqués et exclus des moyennes ;
* sans prix, l'entrée est « non évaluable » ;
* les cumuls sont conservés depuis l'origine et repris après redémarrage.

La sortie réelle des positions clôturées reste analysée par le module du Patch 27 (ventes prématurées ou tardives).

**Ce journal ne modifie aucune stratégie** : il sert à évaluer. Il est publié par `GET /api/journal_decisions` et sur la
carte « Apprentissage des décisions ».

## 7. Validation : ancien contre nouveau moteur, mêmes données réelles

* Rejeu horaire du vrai `DecisionEngine` (gestion automatique du risque, garde, dimensionnement, minimums, comparateur).
* 500 € fictifs, 60 derniers jours.
* Exécution à l'ouverture suivante, avec demi-écart, glissement et frais ; stop testé sur le plus bas.
* L'exploration est active dans le « nouveau » moteur pour la mesurer. Elle est désactivée par défaut en service.

| | DEV ancien | DEV nouveau | TEST_B ancien | TEST_B nouveau |
|---|---|---|---|---|
| Marchés | 30 | 30 | 39 | 39 |
| Signaux détectés | 3 090 | 2 815 | 4 952 | 4 475 |
| Signaux acceptés | 0 | 77 | 0 | 132 |
| Signaux refusés | 3 090 | 2 738 | 4 952 | 4 343 |
| Achats (dont exploration) | 0 | 77 (77) | 0 | 132 (132) |
| Ventes | 0 | 77 | 0 | 130 |
| Taux de réussite | — | 19,5 % | — | 29,2 % |
| **Bénéfice net après frais** | 0 € | **−8,11 €** | 0 € | **−12,70 €** |
| Perte maximale | 0 % | −2,1 % | 0 % | −2,7 % |
| Refus rentables / refus évalués | 260 / 1 346 | 237 / 1 218 | 474 / 1 922 | 412 / 1 702 |

**Lecture.**
* **Signaux en moins.** Le nouveau moteur détecte moins de signaux, car les signaux obsolètes sont écartés avant la
  garde.
* **Peu de refus étaient rentables.** Seuls 19 à 25 % des refus auraient été rentables, après tous les coûts.
* **Achat de bout en bout.** Il est démontré par un test du moteur complet. Un signal validé devient un ordre fictif ; il
  passe les invariants, les contrôles et le Guardian. Il est rempli, la position est ouverte et le stop est posé et
  réservé.

## 8. Interface

**« Observation » encore affiché après le choix de « Simulation ».**
* **Cause** : sur la carte de la stratégie événementielle, l'explication était écrite en dur.
* **Correction** :
  * le texte suit désormais le mode choisi ;
  * le mode **réellement appliqué** par le moteur est affiché à part ;
  * un écart entre l'interface et le moteur est signalé en rouge (« changement en attente de confirmation »).

**Correspondance entre l'interface et le moteur.**
* Le bouton sélectionné reflète le réglage enregistré ; la ligne « Mode appliqué par le moteur » vient de l'état
  publié par le moteur (`evenementiel.mode`), et tout écart entre les deux est signalé.
* L'exploration et le mode expérimental affichent l'état lu par le moteur.

**Version de la coquille iPhone** : `20261209-29`.

## 9. Tests et contrôles

**14 nouveaux tests** dans `tests/test_patch29.py` :
* âge et obsolescence du signal ;
* exploration :
  * absente par défaut ;
  * position de 5 à 10 € marquée ;
  * aucun autre refus contourné (historique, espérance négative, positions, budget, renforcement, écart,
    trésorerie) ;
  * montant et budget ;
  * invariants ;
  * commande et jamais en réel ;
  * API ;
* achat fictif de bout en bout ;
* journal :
  * relevés après frais, qualités, cumuls ;
  * aucun prix imputé ni antérieur ;
  * reprise après redémarrage ;
* texte du mode événementiel (exécuté avec node).

**Contrôles :**
* suite Python complète : toutes réussies, 1 ignorée, 1 en échec attendu ;
* ruff et mypy (167 fichiers) : sans erreur ;
* GitHub Actions et recette Docker : voir le message de livraison.

**Sécurité :**
* aucune clé ni aucun secret ajouté ;
* aucune modification du serveur ;
* l'activation de l'exploration exige une session, le jeton CSRF et une confirmation ;
* une valeur inconnue est refusée par le moteur.

## 10. Ce qui reste à décider par vous

* **L'exploration contrôlée** : l'activer pour mesurer, en acceptant une perte fictive d'environ 1 % par position, ou la
  laisser désactivée.
* **Le fond du problème** : obtenir des achats rentables exige des stratégies qui ont un avantage après frais. Les six
  stratégies actives n'en ont pas, même avant frais. Aucune nouvelle stratégie n'est ajoutée ici, conformément à votre
  consigne.
* **Fusion et déploiement** : seulement avec votre validation.
